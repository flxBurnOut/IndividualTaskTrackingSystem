"""Operator entry point for portable backups, restore rehearsals and storage migration."""
import argparse
from contextlib import closing, nullcontext
import json
from pathlib import Path
import tempfile
import time

from . import __version__, backup_v3
from .backup_originals import select_assets
from .library import ROOT_NAME
from .resources import ResourceManager, ResourceError, _archive_path, _connect_readonly, _digest
from .resources import _native_path, _plain_path, _read_json, _write_json


def rehearse(manager, snapshot, parent, *, expected_epoch=None):
    """Prove the restored bytes and DB are usable, then remove our disposable copy."""
    from PySide6.QtCore import QFile, QIODevice
    snapshot = _plain_path(snapshot)
    base = backup_v3.repository(snapshot)
    if expected_epoch is not None and (base == manager.root or manager.root in base.parents):
        raise ResourceError('INVALID_DESTINATION','请选择数据目录外的快照。')
    parent = _plain_path(parent)
    if not parent.is_dir() or any(parent == r or r in parent.parents for r in (manager.root, base)):
        raise ResourceError('INVALID_DESTINATION', '请选择正式资料和备份内容池以外的已有演练目录。')
    with backup_v3.vault(base), tempfile.TemporaryDirectory(dir=_native_path(parent), prefix='pm-restore-') as folder:
        target = Path(folder) / 'restored'
        result = manager._restore_backup(snapshot, target, validator=None)
        manifest = result['report']['manifest']
        tables = ('entities', 'links', 'changes', 'receipts')
        db = target / 'database.sqlite3'
        with closing(_connect_readonly(db)) as conn, closing(backup_v3.read_database(snapshot / 'database.sqlite3',manifest)) as original:
            if expected_epoch is not None:
                from .storage import Store
                if Store.meta(original,'epoch')!=expected_epoch:
                    raise ResourceError('SPACE_MISMATCH','所选快照属于另一数据空间，原关联未改变。')
            if conn.execute('PRAGMA integrity_check').fetchall() != [('ok',)] or conn.execute('PRAGMA foreign_key_check').fetchone():
                raise ResourceError('INVALID_DATABASE', '恢复库校验失败。')
            known = {r[0] for r in original.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            for table in tables:
                if table in known and conn.execute(f'SELECT count(*) FROM {table}').fetchone() != original.execute(f'SELECT count(*) FROM {table}').fetchone():
                    raise ResourceError('INVALID_DATABASE', '恢复后业务表行数发生变化。')
        longest = None
        for item in manifest['originals']:
            file = _archive_path(target / ROOT_NAME / item['path'], file=True)
            if _digest(file) != (item['sha256'], item['size']):
                raise ResourceError('HASH_MISMATCH', '恢复后的原件未通过内容校验。')
            if longest is None or len(str(file)) > len(str(longest)):
                longest = file
        if longest:
            handle = QFile(str(longest))
            if not handle.open(QIODevice.OpenModeFlag.ReadOnly):
                raise ResourceError('OPEN_FAILED', 'Qt 无法打开恢复后的最长路径文件。')
            try:
                if handle.size() and not handle.read(1).size():
                    raise ResourceError('OPEN_FAILED', 'Qt 无法读取恢复后的最长路径文件。')
            finally:
                handle.close()
        proof = {'format': 'management-restore-check/1', 'id': manifest['id'], 'verified_at': time.time(),
                 'manifest_sha256': _digest(snapshot / 'manifest.json')[0], 'database_sha256': manifest['database']['sha256'],
                 'verified_objects': result['report']['verified_objects'], 'restored_originals': len(manifest['originals']),
                 'longest_path': len(str(longest)) if longest else 0, 'database_integrity': True, 'qt_opened': bool(longest)}
    # Publish only after the disposable restored data has been reclaimed.
    with backup_v3.vault(base):
        if _digest(snapshot / 'manifest.json')[0] != proof['manifest_sha256']:
            raise ResourceError('SOURCE_CHANGED', '演练结束前快照已变化。')
        folder = _plain_path(base / 'checks')
        folder.mkdir(exist_ok=True)
        _write_json(folder / (proof['id'] + '.json'), proof, replace=True)
    return proof


def main(argv=None):
    parser = argparse.ArgumentParser(description='资料存储与备份维护')
    parser.add_argument('--source', required=True, type=Path, help='正式或独立数据目录')
    commands = parser.add_subparsers(dest='operation', required=True)
    create = commands.add_parser('backup')
    create.add_argument('--vault', required=True, type=Path)
    create.add_argument('--include-cache', action='store_true')
    create.add_argument('--include-references', action='store_true')
    check = commands.add_parser('verify')
    check.add_argument('--snapshot', type=Path, required=True)
    check.add_argument('--sample', type=int)
    restore = commands.add_parser('rehearse')
    restore.add_argument('--snapshot', type=Path, required=True)
    restore.add_argument('--work-parent', type=Path, required=True)
    migration = commands.add_parser('migrate')
    migration.add_argument('--snapshot', type=Path, required=True)
    migration.add_argument('--apply', action='store_true')
    migration.add_argument('--upgrade-snapshot', choices=['create','skip'], help='离线切换旧数据空间时的数据库快照选择')
    migration.add_argument('--keep', type=int, default=3)
    args = parser.parse_args(argv)
    manager = ResourceManager(args.source, read_only_source=True)
    if args.operation == 'backup':
        result = manager.create_backup(manager.root/'database.sqlite3', select_assets, app_lock=nullcontext(),
            target_dir=args.vault, include_cache=args.include_cache, include_references=args.include_references,
            metadata={'app_version': __version__})
        result.pop('manifest')
    elif args.operation == 'verify':
        result = manager.verify_backup(args.snapshot, sample=args.sample)
        result.pop('manifest')
    elif args.operation == 'migrate':
        from .storage_migration import migrate
        choice=None if args.upgrade_snapshot is None else args.upgrade_snapshot=='create'
        result = migrate(manager,args.snapshot,apply=args.apply,upgrade_snapshot=choice,keep=args.keep)
    else:
        result = rehearse(manager, args.snapshot, args.work_parent)
    print(json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
