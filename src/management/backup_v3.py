"""Incremental snapshots with a portable, immutable SHA-256 object pool."""
from contextlib import closing, contextmanager, nullcontext
import hashlib
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid

from . import backup_originals
from .library import ROOT_NAME, relative
from .resources import (CHUNK_SIZE, SHA_PATTERN, ResourceError, _archive_path,
                        _connect_readonly, _digest, _native_path, _plain_path,
                        _read_json, _write_json)
from .runtime import OwnerLock

FORMAT = 'management-backup/3'
POOL = 'management-backup-pool/3'
MARKER = '.personal-management-backup.json'
SNAPSHOT_ID = re.compile(r'\d{8}-\d{6}-[0-9a-f]{32}\Z')


@contextmanager
def vault(base, *, create=False):
    base = _plain_path(base)
    if not base.is_dir():
        raise ResourceError('INVALID_DESTINATION', '请选择已有的备份目录。')
    marker = _plain_path(base / MARKER)
    if not create and not marker.is_file():
        raise ResourceError('INVALID_DESTINATION', '此目录没有 Backup v3 内容池标记。')
    lock = OwnerLock(_plain_path(base / '.personal-management-backup.lock'))
    if not lock.acquire():
        raise ResourceError('BACKUP_BUSY', '该备份目录正在使用，请稍后重试。')
    try:
        if not marker.exists() and create:
            if any(_plain_path(base / name).exists() for name in ('snapshots', 'objects')):
                raise ResourceError('INVALID_DESTINATION', '已有同名目录，请选择新的备份位置。')
            _write_json(marker, {'format': POOL})
        if _read_json(marker) != {'format': POOL}:
            raise ResourceError('INVALID_DESTINATION', '备份内容池标记无效。')
        for name in ('snapshots', 'objects'):
            folder = _plain_path(base / name)
            if create:
                folder.mkdir(exist_ok=True)
            if not folder.is_dir():
                raise ResourceError('INVALID_DESTINATION', '备份目录缺少内容池或快照目录。')
        yield base
    finally:
        lock.release()


def repository(path):
    path = _plain_path(path)
    if path.parent.name != 'snapshots' or not SNAPSHOT_ID.fullmatch(path.name):
        raise ResourceError('INVALID_MANIFEST', '请选取 snapshots 下完整的快照目录。')
    return _plain_path(path.parent.parent)


def access(path):
    path = _plain_path(path)
    if path.parent.name == 'snapshots' and not path.name.startswith('.'):
        return vault(repository(path))
    return nullcontext()




def validate_snapshot(path, manifest, assets, conn):
    if repository(path).joinpath(MARKER).is_symlink() or manifest.get('id') != path.name:
        raise ResourceError('INVALID_MANIFEST', '快照目录与清单不一致。')
    if _read_json(repository(path) / MARKER) != {'format': POOL}:
        raise ResourceError('INVALID_MANIFEST', '内容池标记无效。')
    sizes = {a['sha256']: a['size'] for a in assets}
    tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    required = backup_originals.select_assets(conn) if 'entities' in tables else []
    if manifest.get('cache_included') is True and 'material_chunks' in tables:
        required += backup_originals.cache_assets(conn)
    if any(sizes.get(item['sha256']) != item['size'] for item in required):
        raise ResourceError('INVALID_MANIFEST', '清单遗漏数据库登记的资料。')
    refs = manifest.get('references')
    if not isinstance(refs, list) or len(refs) > 100000 or type(manifest.get('cache_included')) is not bool:
        raise ResourceError('INVALID_MANIFEST', '备份选项或外部引用清单无效。')
    ids = set()
    for item in refs:
        if (not isinstance(item, dict) or not isinstance(item.get('id'), str) or item['id'] in ids
                or not isinstance(item.get('name'), str) or '/' in relative(item['name'])
                or not isinstance(item.get('sha256'), str) or item['sha256'] not in sizes
                or sizes[item['sha256']] != item.get('size') or 'entities' not in tables
                or not conn.execute("SELECT 1 FROM entities WHERE id=? AND type='file_reference'", (item['id'],)).fetchone()):
            raise ResourceError('INVALID_MANIFEST', '外部引用记录与数据库不一致。')
        ids.add(item['id'])


def reset_material_cache(conn):
    conn.execute('DELETE FROM material_chunks')
    conn.execute("""UPDATE material_catalog SET cursor='{}',status='evicted',units_done=0,chunks=0,coverage='{}',error=NULL""")
    if conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='context_sources'").fetchone():
        conn.execute('UPDATE context_sources SET indexed_chunks=0')


def restore_metadata(manager, stage, destination, pool, manifest):
    import json
    with closing(sqlite3.connect(stage / 'database.sqlite3')) as conn, conn:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if 'material_chunks' in tables and not manifest['cache_included']:
            reset_material_cache(conn)
        elif 'material_chunks' in tables:
            folder = _plain_path(stage/'cache'/'materials')
            folder.mkdir(parents=True,exist_ok=True)
            business = {a['sha256'] for a in backup_originals.select_assets(conn)}
            for chunk in backup_originals.cache_assets(conn):
                sha,size = chunk['sha256'],chunk['size']
                internal = _plain_path(stage/'blobs'/sha)
                if internal.exists() and sha not in business:
                    os.rename(internal, folder/sha)
                else:
                    manager._copy_verified(pool/sha, folder/sha, sha, size)
        columns = {r[1] for r in conn.execute('PRAGMA table_info(library_files)')}
        if 'mtime_ns' in columns:
            for item in manifest['originals']:
                if item['registered']:
                    stamp = _archive_path(stage / ROOT_NAME / item['path'], file=True).stat().st_mtime_ns
                    conn.execute('UPDATE library_files SET mtime_ns=? WHERE relative_path=? AND sha256=?',
                                 (stamp, item['path'], item['sha256']))
        if 'entities' in tables and 'entity_id' in columns:
            conn.execute("""UPDATE entities SET data=json_set(data,'$.path',?||'/'||
                (SELECT relative_path FROM library_files WHERE entity_id=entities.id))
                WHERE id IN (SELECT entity_id FROM library_files)""",(ROOT_NAME,))
        for item in manifest['references']:
            key = hashlib.sha256(item['id'].encode()).hexdigest()
            rel = Path('引用文件') / key / item['name']
            copy = _archive_path(stage / rel)
            copy.parent.mkdir(parents=True, exist_ok=True)
            manager._copy_verified(pool / item['sha256'], copy, item['sha256'], item['size'])
            data = json.loads(conn.execute('SELECT data FROM entities WHERE id=?', (item['id'],)).fetchone()[0])
            data.update(backup_original_path=data.get('local_path'), local_path=str(destination / rel),
                        path_key=os.path.normcase(str(destination / rel)), observed_mtime_ns=copy.stat().st_mtime_ns)
            conn.execute('UPDATE entities SET data=? WHERE id=?', (json.dumps(data, ensure_ascii=False), item['id']))


def database_snapshot(manager, source, target, app_lock):
    manager._space(target.parent, source.stat().st_size)
    started = time.monotonic()

    def progress(*_):
        manager._space(target.parent)
        if time.monotonic() - started > 120:
            raise ResourceError('BACKUP_TIMEOUT', '数据库快照持续繁忙，请在写操作结束后重试。')

    with app_lock, closing(_connect_readonly(source)) as live, closing(sqlite3.connect(target)) as copy:
        live.backup(copy, pages=256, progress=progress, sleep=0.05)
        copy.commit()
        if copy.execute('PRAGMA journal_mode=DELETE').fetchone()[0] != 'delete':
            raise ResourceError('INVALID_DATABASE', '无法封存为独立的数据库快照。')
        if copy.execute('PRAGMA quick_check').fetchall() != [('ok',)] or copy.execute('PRAGMA foreign_key_check').fetchone():
            raise ResourceError('INVALID_DATABASE', '数据库快照未通过完整性或外键检查。')


def read_database(path, manifest):
    if manifest.get('format') != FORMAT:
        return _connect_readonly(path)
    wal = _plain_path(path.with_name(path.name + '-wal'))
    journal = _plain_path(path.with_name(path.name + '-journal'))
    if journal.exists() or wal.exists() and (not wal.is_file() or wal.stat().st_size):
        raise ResourceError('INVALID_MANIFEST', '快照存在未合并的数据库日志，已保留供核对。')
    return _connect_readonly(path, immutable=True)


def snapshot_sidecars(folder):
    files = {p.name for p in folder.iterdir()}
    required = {'database.sqlite3', 'manifest.json'}
    extras = files - required
    if not required <= files or extras - {'database.sqlite3-wal','database.sqlite3-shm'}:
        raise ResourceError('INVALID_MANIFEST', '快照含额外文件或缺少数据库清单，已停止清理。')
    for name in extras:
        file = _plain_path(folder / name, file=True)
        if name.endswith('-wal') and file.stat().st_size:
            raise ResourceError('INVALID_MANIFEST', '快照存在未合并的数据库日志，已停止清理。')
    return extras


def release_empty_sidecars(folder, manifest):
    if not snapshot_sidecars(folder):
        return
    db = _plain_path(folder / 'database.sqlite3', file=True)
    expected = manifest['database']['sha256'], manifest['database']['size']
    if _digest(db) != expected:
        raise ResourceError('HASH_MISMATCH', '快照数据库与清单不符，已保留。')
    try:
        with closing(sqlite3.connect(db.absolute().as_uri() + '?mode=rw', uri=True, timeout=0)) as conn:
            if conn.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone() != (0, 0, 0):
                raise ResourceError('BACKUP_BUSY', '快照仍在使用，已保留。')
    except sqlite3.OperationalError as error:
        raise ResourceError('BACKUP_BUSY', '快照仍在使用，已保留。') from error
    if snapshot_sidecars(folder) or _digest(db) != expected:
        raise ResourceError('BACKUP_BUSY', '无法确认快照已关闭且内容一致，已保留。')


class ObjectWriter:
    def __init__(self, manager, pool):
        self.manager = manager
        self.pool = pool
        self.copied = self.bytes = 0

    def existing(self, digest, size):
        target = _plain_path(self.pool / digest)
        if not target.exists():
            return False
        if _plain_path(target, file=True).stat().st_size != size:
            raise ResourceError('HASH_MISMATCH', '已有备份对象大小异常，请核验内容池。')
        return True

    def store(self, source, expected=None):
        source = _archive_path(source, file=True)
        before = source.stat()
        size = before.st_size
        reused = expected and self.existing(expected, size)
        tmp = _plain_path(self.pool / ('.' + uuid.uuid4().hex + '.partial'))
        digest = hashlib.sha256()
        count = 0
        try:
            if not reused:
                self.manager._space(self.pool, size)
            with source.open('rb') as src, (nullcontext(None) if reused else tmp.open('xb')) as dst:
                opened = os.fstat(src.fileno())
                while block := src.read(min(CHUNK_SIZE, self.manager.staging_limit)):
                    count += len(block)
                    digest.update(block)
                    if dst:
                        dst.write(block)
                after = os.fstat(src.fileno())
                current = _archive_path(source, file=True).stat()
                if (count != size or any((s.st_size, s.st_mtime_ns, s.st_ino) !=
                        (opened.st_size, opened.st_mtime_ns, opened.st_ino) for s in (before, after, current))):
                    raise ResourceError('SOURCE_CHANGED', '读取期间文件发生变化，快照未发布。')
                if dst:
                    dst.flush()
                    os.fsync(dst.fileno())
            sha = digest.hexdigest()
            if expected and sha != expected:
                raise ResourceError('ORIGINAL_CONFLICT', '原文件与登记内容不同，请核对后重试。')
            if not reused and not self.existing(sha, count):
                os.rename(tmp, _plain_path(self.pool / sha))
                self.copied += 1
                self.bytes += count
            return {'sha256': sha, 'size': count}
        finally:
            tmp.unlink(missing_ok=True)


def observed(file):
    s = file.stat()
    return [s.st_size, s.st_mtime_ns, s.st_ctime_ns, s.st_ino]


def optional_object(path, writer, previous):
    stamp = observed(path)
    if (previous and stamp == previous.get('stamp') and SHA_PATTERN.fullmatch(str(previous.get('sha256')))
            and writer.existing(previous['sha256'], stamp[0])):
        return {'sha256':previous['sha256'], 'size':stamp[0], 'stamp':stamp}
    return {**writer.store(path), 'stamp':stamp}


def originals(root, registered, writer, previous):
    folder = _archive_path(_native_path(root / ROOT_NAME))
    entries = {}

    def fail(error):
        raise error

    if folder.exists():
        for parent, dirs, files in folder.walk(on_error=fail):
            for name in dirs:
                _plain_path(parent / name)
            for name in files:
                path = parent / name
                rel = relative(path.relative_to(folder).as_posix())
                key = rel.casefold()
                if key in entries:
                    raise ResourceError('ORIGINAL_CONFLICT', '原文件目录包含大小写冲突的路径。')
                saved = registered.get(key)
                item = writer.store(path, saved['sha256']) if saved else optional_object(path, writer, previous.get(key))
                if saved and item['size'] != saved['size']:
                    raise ResourceError('ORIGINAL_CONFLICT', '原文件大小与登记内容不符。')
                entries[key] = {**item, 'path': rel, 'registered': bool(saved)}
    if registered.keys() - entries.keys():
        raise ResourceError('ORIGINAL_MISSING', '已登记原文件缺失，请在原件对账中核对后再备份。')
    return [entries[k] for k in sorted(entries)]


def make(manager, database, selector, *, app_lock, metadata=None, target_dir=None,
         include_cache=False, include_references=False):
    if metadata and manager._contains_secret_key(metadata):
        raise ResourceError('UNSAFE_BACKUP_METADATA', '备份元数据不能包含运行令牌或凭据。')
    database = _plain_path(database, file=True)
    base = _plain_path(target_dir or manager.root / 'backups')
    if (base == manager.root or base in manager.root.parents or
            manager.root in base.parents and base != manager.root / 'backups'):
        raise ResourceError('INVALID_DESTINATION', '请选择数据目录以外的备份文件夹。')
    ident = time.strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex
    with vault(base, create=True), manager._reservation(min(CHUNK_SIZE, manager.staging_limit), base):
        partial = _plain_path(base / 'snapshots' / ('.' + ident + '.partial'))
        final = base / 'snapshots' / ident
        partial.mkdir()
        try:
            db_path = partial / 'database.sqlite3'
            database_snapshot(manager, database, db_path, app_lock)
            with closing(read_database(db_path, {'format': FORMAT})) as conn:
                registered = backup_originals.catalog(conn)
                assets = manager._normalize_assets(selector(conn))
                tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
                chunks = backup_originals.cache_assets(conn) if include_cache and 'material_chunks' in tables else []
                refs = list(conn.execute("""SELECT id,json_extract(data,'$.local_path') FROM entities
                    WHERE type='file_reference' AND archived=0""")) if include_references and 'entities' in tables else []
            writer = ObjectWriter(manager, base / 'objects')
            versions = sorted(p for p in (base/'snapshots').iterdir() if SNAPSHOT_ID.fullmatch(p.name))
            prior = _read_json(_plain_path(versions[-1])/'manifest.json') if versions else {}
            prior_files = {f['path'].casefold():f for f in prior.get('originals', [])}
            prior_refs = {f['id']:f for f in prior.get('references', [])}
            files = originals(manager.root, registered, writer, prior_files)
            seen = {f['sha256'] for f in files}
            references = []
            for entity_id, local in refs:
                if not isinstance(local, str) or not Path(local).is_absolute():
                    raise ResourceError('INVALID_REFERENCE', '外部引用缺少有效路径。')
                item = optional_object(_archive_path(local, file=True), writer, prior_refs.get(entity_id))
                references.append({**item, 'id': entity_id, 'name': relative(Path(local).name)})
                seen.add(item['sha256'])
            assets = manager._normalize_assets([*assets, *chunks, *files, *references])
            for item in assets:
                sha, size = item['sha256'], item['size']
                if sha in seen or writer.existing(sha, size):
                    continue
                source = manager._blob(sha, verify=False)
                if source.stat().st_size != size:
                    raise ResourceError('HASH_MISMATCH', '资料大小与数据库快照不符。')
                writer.store(source, sha)
            db_sha, db_size = _digest(db_path)
            manifest = {'format': FORMAT, 'id': ident, 'created_at': time.time(), 'state': 'complete',
                        'database': {'sha256': db_sha, 'size': db_size}, 'assets': assets,
                        'originals': files, 'references': references, 'cache_included': bool(include_cache),
                        'metadata': metadata or {}}
            _write_json(partial / 'manifest.json', manifest)
            os.rename(partial, final)
            report = {'valid': True, 'verification': 'database_and_streamed_objects',
                      'original_count': len(files), 'unregistered_original_count': sum(not f['registered'] for f in files),
                      'asset_count': len(assets), 'asset_bytes': sum(f['size'] for f in assets),
                      'database_bytes': db_size, 'copied_objects': writer.copied, 'copied_bytes': writer.bytes,
                      'reused_objects': len(assets) - writer.copied}
            return {'path': str(final), 'id': ident, 'state': 'complete', 'manifest': manifest, 'report': report}
        except BaseException:
            _write_json(partial / 'incomplete.json', {'id': ident, 'state': 'failed'}, replace=True)
            raise


def manifest_page(path, section, offset, limit):
    if section not in {'assets', 'originals', 'references'} or type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ResourceError('INVALID_PAGE', '清单每页允许 1 至 100 项，起点必须非负。')
    manifest = _read_json(_plain_path(path) / 'manifest.json')
    if manifest.get('state') != 'complete':
        raise ResourceError('INCOMPLETE_BACKUP', '请选择完整的备份。')
    items = manifest.get(section, [])
    return {'id': manifest['id'], 'items': items[offset:offset+limit], 'total': len(items),
            'next_offset': offset+limit if offset+limit < len(items) else None}


def prune(manager, base, remove, *, apply=False):
    """Only unlink pool objects after every retained snapshot has been inventoried."""
    if not isinstance(remove, list) or any(not isinstance(i, str) or not SNAPSHOT_ID.fullmatch(i) for i in remove):
        raise ResourceError('INVALID_MANIFEST', '快照编号无效。')
    with vault(base) as base:
        keep = set()
        inventory = {}
        for snap in (base / 'snapshots').iterdir():
            if snap.name.startswith('.'):
                continue
            if not SNAPSHOT_ID.fullmatch(snap.name):
                raise ResourceError('INVALID_MANIFEST', '内容池中有未知快照，请先核对。')
            manifest = _read_json(_plain_path(snap) / 'manifest.json')
            if manifest.get('id') != snap.name or manifest.get('format') != FORMAT or manifest.get('state') != 'complete':
                raise ResourceError('INVALID_MANIFEST', '快照清单不完整，已停止清理。')
            snapshot_sidecars(snap)
            inventory[snap.name] = snap, manifest
            members = manager._normalize_assets(manifest['assets'])
            if snap.name not in remove:
                manager._verify_backup(snap, sample=1)
                keep.update(f['sha256'] for f in members)
        if set(remove) - inventory.keys():
            raise ResourceError('INVALID_MANIFEST', '所选快照已发生变化。')
        unused = [_plain_path(p, file=True) for p in (base / 'objects').iterdir()
                  if SHA_PATTERN.fullmatch(p.name) and p.name not in keep]
        amount = sum(p.stat().st_size for p in unused)
        if apply:
            for ident in set(remove):
                release_empty_sidecars(*inventory[ident])
            for ident in set(remove):
                snap, _ = inventory[ident]
                trash = _plain_path(snap.with_name('.removed-' + ident))
                os.rename(snap, trash)
                for name in ('database.sqlite3', 'manifest.json'):
                    _plain_path(trash / name, file=True).unlink()
                trash.rmdir()
            for p in unused:
                p.unlink()
        return {'snapshots': len(set(remove)), 'objects': len(unused), 'object_bytes': amount, 'applied': apply}
