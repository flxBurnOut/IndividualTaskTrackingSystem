"""Resume-safe migration of legacy blobs after a verified restore rehearsal."""
from contextlib import closing
import os
import sqlite3

from . import backup_originals, backup_v3
from .library import ROOT_NAME
from .resources import ResourceError, _archive_path, _connect_readonly, _digest, _plain_path, _read_json, _write_json
from .runtime import OwnerLock
from .storage import Store, now


def proof_for(snapshot, *, include_receipt=False):
    base = backup_v3.repository(snapshot)
    proof = _read_json(_plain_path(base/'checks'/(snapshot.name+'.json')))
    manifest = _read_json(snapshot/'manifest.json')
    if (proof.get('format') != 'management-restore-check/1' or proof.get('id') != snapshot.name
            or proof.get('database_integrity') is not True or proof.get('database_sha256') != manifest['database']['sha256']
            or proof.get('manifest_sha256') != _digest(snapshot/'manifest.json')[0]
            or proof.get('restored_originals') != len(manifest['originals'])
            or proof.get('verified_objects') != len(manifest['assets'])):
        raise ResourceError('RESTORE_REQUIRED', '此快照缺少与当前内容一致的完整恢复演练回执。')
    return (manifest, proof) if include_receipt else manifest


def migrate(manager, snapshot, *, apply=False, upgrade_snapshot=None, keep=3):
    root = manager.root
    snapshot = _plain_path(snapshot)
    base = backup_v3.repository(snapshot)
    if base == root or root in base.parents:
        raise ResourceError('EXTERNAL_BACKUP_REQUIRED', '请选择数据目录外已实际恢复过的备份快照。')
    lock = OwnerLock(_plain_path(root/'service.lock'))
    if apply and not lock.acquire():
        raise ResourceError('SERVICE_BUSY', '请从管理界面退出并准备更新，待原数据空间的后台安全退出。')
    try:
        with backup_v3.vault(base):
            manifest = proof_for(snapshot)
            manager._verify_backup(snapshot, None if apply else 1)
            with closing(_connect_readonly(root/'database.sqlite3')) as c, closing(backup_v3.read_database(snapshot/'database.sqlite3',manifest)) as old:
                if Store.meta(c, 'epoch') != Store.meta(old, 'epoch'):
                    raise ResourceError('SPACE_MISMATCH', '恢复演练对应另一数据空间。')
                previous = Store.meta(c,'framework_version')
                from . import __version__
                if previous and tuple(map(int,previous.split('.'))) > tuple(map(int,__version__.split('.'))):
                    raise ResourceError('NEWER_DATA_SPACE','请选择可读取此数据版本的软件。')
                needs_upgrade = previous is None or tuple(map(int,previous.split('.'))) < (1,5,0)
                if apply and needs_upgrade and upgrade_snapshot is None:
                    raise ResourceError('UPGRADE_REQUIRED', '先使用新版按所选快照策略升级数据库，再迁移原件。')
                catalog = backup_originals.catalog(c)
                chunks = manager._normalize_assets(backup_originals.cache_assets(c))
                business = {a['sha256'] for a in backup_originals.select_assets(c)}
            recorded = {f['path'].casefold():(f['sha256'], f['size']) for f in manifest['originals'] if f['registered']}
            if {k:(f['sha256'],f['size']) for k,f in catalog.items()} != recorded:
                raise ResourceError('STALE_BACKUP', '原件目录登记自上次备份后已变化，请重新备份并验证恢复。')
            locations = {}
            duplicates = {}
            for f in catalog.values():
                path = _archive_path(root/ROOT_NAME/f['path'], file=True)
                if _digest(path) != (f['sha256'],f['size']):
                    raise ResourceError('ORIGINAL_CONFLICT', '原件发生变化，已停止迁移。')
                locations.setdefault(f['sha256'], []).append(path)
            for sha, paths in locations.items():
                old_blob = _plain_path(root/'blobs'/sha)
                if old_blob.exists():
                    size = paths[0].stat().st_size
                    if _digest(old_blob) != (sha,size):
                        raise ResourceError('HASH_MISMATCH','旧文件库与原件不一致，已停止迁移。')
                    duplicates[sha] = size
            cache = _plain_path(root/'cache'/'materials')
            cache_work = []
            for f in chunks:
                sha, size = f['sha256'],f['size']
                dest = _plain_path(cache/sha)
                old_blob = _plain_path(root/'blobs'/sha)
                src = old_blob if old_blob.is_file() else (locations.get(sha) or [dest])[0]
                if _digest(src) != (sha,size) or (dest.exists() and _digest(dest) != (sha,size)):
                    raise ResourceError('HASH_MISMATCH','解析缓存有差异，请清理并重建后再迁移。')
                cache_work.append((sha,size,src,dest))
            report = {'applied': apply, 'snapshot':snapshot.name, 'registered_paths':len(catalog),
                      'duplicate_objects':len(duplicates),'duplicate_bytes':sum(duplicates.values()),
                      'cache_objects':len(chunks), 'cache_bytes':sum(f['size'] for f in chunks)}
            if apply:
                if needs_upgrade:
                    from .upgrade_storage import choose
                    choose(root,upgrade_snapshot,keep)
                    Store(root)
                cache.mkdir(parents=True, exist_ok=True)
                for sha,size,src,dest in cache_work:
                    movable = src.parent == root/'blobs' and sha not in business and sha not in locations
                    if not dest.exists():
                        if movable:
                            os.rename(src,dest)
                        else:
                            partial = _plain_path(cache/('.'+sha+'.partial'))
                            if partial.exists():
                                partial.unlink()
                            manager._copy_verified(src,partial,sha,size)
                            os.rename(partial,dest)
                    elif movable:
                        src.unlink()
                for sha, paths in locations.items():
                    for path in paths:
                        path.chmod(0o444)
                    if sha in duplicates:
                        if any(_digest(p) != (sha,duplicates[sha]) for p in paths):
                            raise ResourceError('ORIGINAL_CONFLICT','迁移期间原件已变化，已保留其旧副本。')
                        _plain_path(root/'blobs'/sha,file=True).unlink()
                with closing(sqlite3.connect(root/'database.sqlite3')) as c, c:
                    c.execute('BEGIN IMMEDIATE')
                    c.execute("""UPDATE entities SET data=json_set(data,'$.path',?||'/'||
                        (SELECT relative_path FROM library_files WHERE entity_id=entities.id))
                        WHERE id IN (SELECT entity_id FROM library_files)
                        AND coalesce(json_extract(data,'$.path'),'') != ?||'/'||
                        (SELECT relative_path FROM library_files WHERE entity_id=entities.id)""",(ROOT_NAME,ROOT_NAME))
                    changed = c.execute('SELECT changes()').fetchone()[0]
                    if changed or Store.meta(c,'original_storage_layout') != 1:
                        revision = Store.meta(c,'revision') + 1
                        Store.set_meta(c,'revision',revision)
                        Store.set_meta(c,'original_storage_layout',1)
                        c.execute("INSERT INTO changes(revision,action,request_id,created_at) VALUES (?,?,?,?)",
                                  (revision,'migrate_original_storage',snapshot.name,now()))
                _write_json(root/'verified-backup.json',{'snapshot':str(snapshot)},replace=True)
            return report
    finally:
        if apply:
            lock.release()
