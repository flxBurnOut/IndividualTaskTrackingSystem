"""Preserve the archive tree, including originals not yet in the catalogue."""
from pathlib import Path

from .resources import ResourceError, _digest, _plain_path, _native_path
from .library import ROOT_NAME, relative


def catalog(conn):
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='library_files'").fetchone():
        return {}
    rows = conn.execute('SELECT relative_path,sha256,size FROM library_files ORDER BY relative_path')
    result = {}
    for path, digest, size in rows:
        path = relative(path)
        prior = result.get(path.casefold())
        if prior and (prior['sha256'], prior['size']) != (digest, size):
            raise ResourceError('ORIGINAL_CONFLICT', '同一路径登记了不同内容，请先核对原文件。')
        result[path.casefold()] = {'path': path, 'sha256': digest, 'size': size, 'registered': True}
    return result


def inventory(root, registered):
    folder = _plain_path(_native_path(Path(root) / ROOT_NAME))
    entries = dict(registered)
    sources = {}
    if folder.exists():
        def fail(error):
            raise error
        for parent, dirs, files in folder.walk(on_error=fail):
            for name in dirs:
                _plain_path(parent / name)
            for name in files:
                path = _plain_path(parent / name, file=True)
                rel = relative(path.relative_to(folder).as_posix())
                digest, size = _digest(path)
                prior = registered.get(rel.casefold())
                if prior and (prior['sha256'], prior['size']) != (digest, size):
                    raise ResourceError('ORIGINAL_CONFLICT', '原文件与登记内容不同，请核对后重试。', {'path':rel})
                entries[rel.casefold()] = {'path':rel, 'sha256':digest, 'size':size, 'registered':bool(prior)}
                sources[digest] = path
    return sorted(entries.values(), key=lambda row:row['path'].casefold()), sources


def validated(manifest, assets, registered):
    originals = manifest.get('originals', [] if manifest['format'] == 'management-backup/1' else None)
    if not isinstance(originals, list) or len(originals) > 100000:
        raise ResourceError('INVALID_MANIFEST', '原文件目录清单无效。')
    known = {a['sha256']:a['size'] for a in assets}
    seen = set()
    for item in originals:
        if not isinstance(item, dict) or not isinstance(item.get('path'), str) or not isinstance(item.get('sha256'), str):
            raise ResourceError('INVALID_MANIFEST', '原文件记录不完整。')
        path = relative(item['path']).casefold()
        if path in seen or item['sha256'] not in known or known[item['sha256']] != item.get('size'):
            raise ResourceError('INVALID_MANIFEST', '原文件重复或其内容未纳入备份。')
        if type(item.get('registered')) is not bool or item['registered'] != (path in registered):
            raise ResourceError('INVALID_MANIFEST', '原文件登记状态与数据库不一致。')
        if path in registered and item['sha256'] != registered[path]['sha256']:
            raise ResourceError('INVALID_MANIFEST', '原文件内容与数据库登记不一致。')
        seen.add(path)
    if set(registered) - seen:
        raise ResourceError('INVALID_MANIFEST', '备份遗漏已登记的原文件。')
    return originals


def select_assets(c):
    import json
    found = {}
    for row in c.execute("SELECT data FROM entities WHERE type IN ('asset','artifact','bundle')"):
        d = json.loads(row[0])
        for item in [d, *d.get("entries", [])]:
            if item.get("sha256"):
                found[item["sha256"]] = item
    for row in c.execute('''SELECT m.sha256,m.size FROM material_chunks m JOIN material_catalog a ON a.key=m.material_key
        WHERE a.sha256 IN (SELECT json_extract(data,'$.sha256') FROM entities WHERE type IN ('asset','artifact'))'''):
        found[row[0]]={'sha256':row[0],'size':row[1],'path':'blobs/'+row[0]}
    return list(found.values())

