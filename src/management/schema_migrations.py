"""Ordered SQLite schema changes. Store runs them in the startup transaction."""
import json
import sqlite3

from .schemas import BusinessError
from .storage import now


def index_academic_and_task_queries(connection):
    connection.execute("""CREATE INDEX event_owner ON entities(json_extract(data,'$.owner_id'), archived, id)
                          WHERE type='event'""")
    connection.execute("""CREATE INDEX task_catchup_lesson ON entities(parent_id,json_extract(data,'$.catchup_lesson_key'))
                          WHERE type='task' AND json_extract(data,'$.catchup_enabled')=1""")


BASELINE = 'legacy_store'
MIGRATIONS = ((2, 'academic_event_and_catchup_indexes', index_academic_and_task_queries),)
CURRENT_SCHEMA = MIGRATIONS[-1][0]


def read_version(connection):
    row = connection.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
    try:
        version = json.loads(row[0]) if row else None
    except (ValueError, TypeError):
        version = None
    if type(version) is not int or not 1 <= version <= CURRENT_SCHEMA:
        raise BusinessError('schema_version', '无法使用当前程序打开这个数据库结构版本。请核对数据目录与程序版本。')
    return version


def migrate(connection):
    """The schema marker, ledger, indexes and framework version commit together."""
    version = read_version(connection)
    expected = [(1, BASELINE), *((n, name) for n, name, _ in MIGRATIONS if n <= version)]
    if version == 1:
        connection.execute("""CREATE TABLE IF NOT EXISTS schema_migrations(
            version INTEGER PRIMARY KEY, name TEXT NOT NULL, applied_at TEXT NOT NULL)""")
        connection.execute('INSERT OR IGNORE INTO schema_migrations VALUES (1,?,?)', (BASELINE, now()))
    try:
        applied = connection.execute('SELECT version,name FROM schema_migrations ORDER BY version').fetchall()
    except sqlite3.DatabaseError as exc:
        raise BusinessError('schema_migrations', '无法读取数据库结构迁移记录。请核对升级快照。') from exc
    if [tuple(row) for row in applied] != expected:
        raise BusinessError('schema_migrations', '数据库结构版本与迁移记录不一致。请核对升级快照。')
    for target, name, apply in MIGRATIONS:
        if target > version:
            if target != version + 1:
                raise RuntimeError('Nonconsecutive database migration')
            apply(connection)
            connection.execute('INSERT INTO schema_migrations VALUES (?,?,?)', (target, name, now()))
            connection.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(target),))
            version = target
