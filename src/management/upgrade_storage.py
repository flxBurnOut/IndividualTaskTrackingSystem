"""Transactional startup migrations with database-only recovery snapshots.

User originals, blobs and attachments stay at their existing paths. Snapshots are
never restored automatically: restoring one would discard later user edits.
"""
from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import os
from .path_safety import first_link
from pathlib import Path
import re
import sqlite3
import uuid

from .runtime import OwnerLock
from .schemas import BusinessError

VERSION_KEY = 'framework_version'
STATUS_FILE = 'upgrade-state.json'
BACKUP_DIR = 'upgrade-backups'
CHOICE_FILE = 'upgrade-options.json'
RETENTION_FILE = 'upgrade-retention.json'
from .schema_migrations import CURRENT_SCHEMA, read_version

OPTIONAL_SINCE = (1, 5, 0)


def _now():
    return dt.datetime.now(dt.timezone.utc).isoformat(timespec='milliseconds')


def _version(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d+\.\d+\.\d+', value):
        raise BusinessError('upgrade_version', '无法确认此数据空间的软件版本；为保护资料，已停止启动。')
    return tuple(int(part) for part in value.split('.'))


def _plain(path):
    """Do not send automatic recovery files through a user-created junction."""
    if first_link(path, parents=False) is not None:
        raise BusinessError('upgrade_path', '升级保护目录不能是符号链接或目录联接；原资料未修改。')
    return path


def _json_write(path, value):
    _plain(path)
    temporary = path.with_name(path.name + '.' + uuid.uuid4().hex + '.partial')
    try:
        with temporary.open('x', encoding='utf-8') as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def _read_status(root):
    path = _plain(root / STATUS_FILE)
    if not path.exists():
        return None
    try:
        value = json.loads(path.read_text(encoding='utf-8'))
        if (not isinstance(value, dict) or value.get('format') != 'personal-management-upgrade/1'
                or value.get('status') not in {'prepared', 'completed', 'failed'}):
            raise ValueError()
        _version(value.get('to_version'))
        return value
    except (ValueError, OSError) as exc:
        raise BusinessError('upgrade_record', '升级保护记录无法读取；原资料已保留，请修复记录后再启动。') from exc


def _digest(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def _retention(value):
    if type(value) is not int or not 1 <= value <= 100:
        raise BusinessError('upgrade_retention', '保留份数需要在 1 至 100 之间。')
    return value


def retain_count(root):
    file = _plain(Path(root) / RETENTION_FILE)
    return _retention(json.loads(file.read_text('utf-8'))['keep']) if file.is_file() else 3


def set_retention(root, count):
    _json_write(Path(root) / RETENTION_FILE, {'keep': _retention(count)})


def upgrade_plan(root):
    from . import __version__
    root = Path(root)
    path = _plain(root / 'database.sqlite3')
    if not path.is_file() or not path.stat().st_size:
        return None
    with contextlib.closing(sqlite3.connect(path.absolute().as_uri() + '?mode=ro', uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
            raise BusinessError('unknown_database', '请选择已有的软件数据空间。')
        row = conn.execute('SELECT value FROM meta WHERE key=?', (VERSION_KEY,)).fetchone()
        previous = json.loads(row[0]) if row else None
        schema_change = read_version(conn) < CURRENT_SCHEMA
    if previous == __version__ or _version(__version__) < OPTIONAL_SINCE:
        return None
    if previous and _version(previous) > _version(__version__):
        raise BusinessError('upgrade_downgrade', '该数据空间已由更高版本使用。')
    migration = previous is None or _version(previous) < OPTIONAL_SINCE
    archives = previous is not None and _version(previous) < (1,7,0) <= _version(__version__)
    reason = '此更新包含资料存储迁移。' if migration else (
        '此更新包含数据库结构升级。' if schema_change else
        '此更新增加可恢复的历史归档。' if archives else '此更新仅修订程序。')
    return {'from_version': previous, 'to_version': __version__, 'bytes': path.stat().st_size,
            'recommended': migration or archives or schema_change, 'keep': retain_count(root), 'reason': reason}


def choice_for(root, previous, current):
    file = _plain(root / CHOICE_FILE)
    if file.is_file():
        value = json.loads(file.read_text('utf-8'))
        if (value.get('from_version') == previous and value.get('to_version') == current
                and type(value.get('snapshot')) is bool):
            return value
    return None


def choose(root, snapshot, keep):
    root = Path(root)
    plan = upgrade_plan(root)
    if not plan:
        return
    if type(snapshot) is not bool:
        raise BusinessError('upgrade_choice', '请选择本次是否保留数据库快照。')
    set_retention(root, keep)
    _json_write(root / CHOICE_FILE, {k:plan[k] for k in ('from_version','to_version')} | {'snapshot':snapshot})


def _snapshot_files(folder):
    basic = {'database.sqlite3', 'upgrade.json'}
    files = {f.name for f in folder.iterdir()}
    if files == basic:
        return 'database'
    # Older read-only verification sessions can leave SQLite's shared-memory
    # index and an empty WAL beside the completed snapshot.
    if files == basic | {'database.sqlite3-wal', 'database.sqlite3-shm'}:
        wal = _plain(folder / 'database.sqlite3-wal')
        shm = _plain(folder / 'database.sqlite3-shm')
        if wal.is_file() and wal.stat().st_size == 0 and shm.is_file():
            return 'empty_wal'
    return None


def completed_snapshots(root):
    """Read completed snapshot records without opening or hashing database files."""
    directory = _plain(root / BACKUP_DIR)
    completed = []
    if directory.exists():
        for folder in directory.iterdir():
            if not re.fullmatch(r'\d{8}-\d{6}-[0-9a-f]{32}', folder.name) or not _plain(folder).is_dir():
                continue
            if not _snapshot_files(folder):
                continue
            record = json.loads(_plain(folder / 'upgrade.json').read_text('utf-8'))
            db = _plain(folder / 'database.sqlite3')
            if (record.get('format') == 'personal-management-upgrade/1' and record.get('status') == 'completed'
                    and Path(record.get('snapshot', '')) == db.relative_to(root)
                    and db.is_file() and db.stat().st_size == record.get('snapshot_bytes')):
                completed.append((record['created_at'], folder, record['snapshot_sha256']))
    return sorted(completed, reverse=True)


def prune_snapshots(root, keep, *, apply=False):
    keep = _retention(keep)
    candidates = completed_snapshots(root)[keep:]
    if apply:
        for _, folder, digest in candidates:
            db = _plain(folder / 'database.sqlite3')
            if _digest(db) != digest:
                raise BusinessError('upgrade_snapshot_changed', '历史快照校验异常，已保留。')
        removed = 0
        for _, folder, digest in candidates:
            db = _plain(folder / 'database.sqlite3')
            if _snapshot_files(folder) == 'empty_wal':
                # Let SQLite reclaim its own files only when all readers have
                # released the database. Never unlink a WAL or SHM manually.
                try:
                    with contextlib.closing(sqlite3.connect(db.absolute().as_uri() + '?mode=rw', uri=True, timeout=0)) as c:
                        if c.execute('PRAGMA wal_checkpoint(PASSIVE)').fetchone() != (0, 0, 0):
                            continue
                except sqlite3.OperationalError:
                    continue
                if _digest(db) != digest:
                    raise BusinessError('upgrade_snapshot_changed', '历史快照校验异常，已保留。')
            if _snapshot_files(folder) != 'database':
                continue
            db.unlink()
            _plain(folder / 'upgrade.json').unlink()
            folder.rmdir()
            removed += 1
        return {'count': removed, 'keep': keep}
    return {'count': len(candidates), 'keep': keep}


def _database_check(connection):
    if connection.execute('PRAGMA quick_check').fetchall() != [('ok',)]:
        raise BusinessError('upgrade_database_check', '数据库完整性检查未通过；已停止升级，未替换原资料。')
    if connection.execute('PRAGMA foreign_key_check').fetchone():
        raise BusinessError('upgrade_database_check', '数据库关联检查未通过；已停止升级，未替换原资料。')


def _snapshot(root, previous, current):
    directory = _plain(root / BACKUP_DIR)
    attempt = directory / (dt.datetime.now().strftime('%Y%m%d-%H%M%S-') + uuid.uuid4().hex)
    partial = attempt / 'database.sqlite3.partial'
    final = attempt / 'database.sqlite3'
    # SQLite's online backup includes committed WAL contents. The caller holds
    # BEGIN IMMEDIATE on another connection, excluding writers until migration.
    try:
        directory.mkdir(exist_ok=True)
        attempt.mkdir()
        with contextlib.closing(sqlite3.connect((root / 'database.sqlite3').as_uri() + '?mode=ro', uri=True)) as source:
            with contextlib.closing(sqlite3.connect(partial)) as destination:
                source.backup(destination, pages=256, sleep=0.05)
                _database_check(destination)
        with partial.open('r+b') as stream:
            os.fsync(stream.fileno())
        os.replace(partial, final)
        record = {'format': 'personal-management-upgrade/1', 'status': 'prepared',
                  'from_version': previous, 'to_version': current, 'created_at': _now(),
                  'backup_scope': 'database_only', 'assets': 'retained_at_original_paths',
                  'data_dir': str(root), 'snapshot': str(final.relative_to(root)),
                  'snapshot_bytes': final.stat().st_size, 'snapshot_sha256': _digest(final),
                  'snapshot_check': 'quick_check_and_foreign_keys'}
        _json_write(attempt / 'upgrade.json', record)
        _json_write(root / STATUS_FILE, record)
        return record
    except (OSError, sqlite3.Error) as exc:
        raise BusinessError('upgrade_backup_failed', '无法完成升级前的数据库快照（可能空间不足或无写入权限）；原资料未迁移。') from exc


def _record(root, record, status):
    updated = {**record, 'status': status, 'updated_at': _now()}
    if record.get('backup_scope') == 'skipped_by_user' and record.get('snapshot') is None:
        _json_write(root / STATUS_FILE, updated)
        return updated
    # The relative path was generated by this module, but a persisted record is
    # untrusted. Never allow a damaged record to write outside the backup tree.
    value = record.get('snapshot')
    if not isinstance(value, str):
        raise BusinessError('upgrade_record', '升级快照位置无效；未执行恢复或覆盖。')
    relative = Path(value)
    if (relative.is_absolute() or '..' in relative.parts or len(relative.parts) != 3
            or relative.parts[0] != BACKUP_DIR or relative.name != 'database.sqlite3'):
        raise BusinessError('upgrade_record', '升级快照位置无效；未执行恢复或覆盖。')
    directory = _plain(_plain(root / BACKUP_DIR) / relative.parts[1])
    snapshot = _plain(directory / relative.name)
    if (not snapshot.is_file() or snapshot.stat().st_size != record.get('snapshot_bytes')
            or _digest(snapshot) != record.get('snapshot_sha256')):
        raise BusinessError('upgrade_snapshot_changed', '升级保护快照缺失或已变化；已保留当前资料，请先核对升级记录。')
    _json_write(directory / 'upgrade.json', updated)
    _json_write(root / STATUS_FILE, updated)
    return updated


class _StartupConnection(sqlite3.Connection):
    def executescript(self, script):
        """sqlite3.executescript commits implicitly; startup must stay atomic."""
        pending = ''
        cursor = None
        for char in script:
            pending += char
            if char == ';' and sqlite3.complete_statement(pending):
                cursor = self.execute(pending)
                pending = ''
        if pending.strip():
            cursor = self.execute(pending)
        return cursor


@contextlib.contextmanager
def schema_upgrade(root, *, fresh_restore=False):
    from . import __version__
    root = Path(root).resolve()
    current = __version__
    _version(current)
    # Reject unrelated/future-schema files before creating even our lock file.
    # Repeat these checks inside the transaction below to close the race.
    path = root / 'database.sqlite3'
    if path.exists() and path.stat().st_size:
        with contextlib.closing(sqlite3.connect(path.as_uri() + '?mode=ro', uri=True)) as probe:
            if not probe.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                raise BusinessError('unknown_database', '此文件不是软件创建的数据空间，未修改。')
            read_version(probe)
    lock = OwnerLock(_plain(root / 'schema-upgrade.lock'))
    if not lock.acquire():
        raise BusinessError('upgrade_busy', '此数据空间正在检查或升级，请稍后重新打开。')
    connection = None
    record = None
    committed = False
    try:
        path = root / 'database.sqlite3'
        existing = path.exists() and path.stat().st_size > 0
        connection = sqlite3.connect(path, timeout=5, isolation_level=None, factory=_StartupConnection)
        connection.execute('PRAGMA foreign_keys=ON')
        connection.execute('PRAGMA busy_timeout=5000')
        connection.execute('PRAGMA synchronous=FULL')
        connection.execute('BEGIN IMMEDIATE')
        previous = None
        if existing:
            if not connection.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='meta'").fetchone():
                raise BusinessError('unknown_database', '此文件不是软件创建的数据空间，未修改。')
            read_version(connection)
            row = connection.execute('SELECT value FROM meta WHERE key=?', (VERSION_KEY,)).fetchone()
            previous = json.loads(row[0]) if row else None
            if previous is not None and _version(previous) > _version(current):
                raise BusinessError('upgrade_downgrade', '此数据空间已由较新版软件升级。请安装相同或更新版本；未降级或覆盖资料。',
                                    {'data_version': previous, 'application_version': current})
        status = _read_status(root)
        if status and status['status'] == 'prepared' and previous == status['to_version']:
            # Commit was durable but the process ended before completing its
            # external receipt. The DB marker, not JSON, proves success.
            status = _record(root, status, 'completed')
        if (status and status['status'] == 'completed' and previous == current == status['to_version']
                and choice_for(root, status.get('from_version'), current)):
            prune_snapshots(root, retain_count(root), apply=True)
            _plain(root / CHOICE_FILE).unlink(missing_ok=True)
        if existing and previous != current:
            choice = choice_for(root, previous, current) if _version(current) >= OPTIONAL_SINCE else {'snapshot': True}
            if fresh_restore:
                choice = {'snapshot': False}
            if choice is None:
                raise BusinessError('upgrade_choice_required', '请先在管理界面选择本次升级是否创建数据库快照。')
            if choice['snapshot']:
                record = _snapshot(root, previous, current)
            else:
                record = {'format': 'personal-management-upgrade/1', 'status': 'prepared',
                          'from_version': previous, 'to_version': current, 'created_at': _now(),
                          'backup_scope': 'skipped_by_user', 'snapshot': None}
                _json_write(root / STATUS_FILE, record)
        connection.row_factory = sqlite3.Row
        yield connection
        connection.execute('INSERT INTO meta(key,value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                           (VERSION_KEY, json.dumps(current)))
        if not existing or previous != current:
            connection.row_factory = None
            _database_check(connection)
            connection.row_factory = sqlite3.Row
        connection.commit()
        committed = True
        if record:
            _record(root, record, 'completed')
            if _version(current) >= OPTIONAL_SINCE and not fresh_restore:
                prune_snapshots(root, retain_count(root), apply=True)
                _plain(root / CHOICE_FILE).unlink(missing_ok=True)
        connection.execute('PRAGMA journal_mode=WAL')
    except BaseException:
        if connection is not None and not committed:
            connection.rollback()
        if record and not committed:
            # Reporting errors must not replace the original migration error.
            with contextlib.suppress(OSError, BusinessError):
                _record(root, record, 'failed')
        raise
    finally:
        if connection is not None:
            connection.close()
        lock.release()
