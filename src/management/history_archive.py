"""Reversible maintenance for cold context reads and historical business receipts."""
import hashlib
import json
import zlib

from .schemas import BusinessError
from .storage import encode, now

DETAILS = ('context_queries','context_parts','context_reads','context_selection','context_sources',
           'context_steps','context_step_history','context_actions')
ELIGIBLE = """o.epoch=? AND o.job_id IS NULL AND o.phase IN ('reading','idle')
    AND julianday(o.updated_at)<julianday('now','-7 days')
    AND NOT EXISTS(SELECT 1 FROM jobs j WHERE json_extract(j.input,'$.context_operation_id')=o.id)
    AND (julianday(o.updated_at)<julianday('now','-30 days') OR (o.checkpoint='{}' AND o.validation IS NULL
    AND NOT EXISTS(SELECT 1 FROM context_queries q WHERE q.operation_id=o.id AND q.complete=0)
    AND NOT EXISTS(SELECT 1 FROM context_parts p WHERE p.operation_id=o.id AND p.complete=0)
    AND NOT EXISTS(SELECT 1 FROM context_actions a WHERE a.operation_id=o.id)
    AND NOT EXISTS(SELECT 1 FROM context_step_history h WHERE h.operation_id=o.id)
    AND NOT EXISTS(SELECT 1 FROM context_steps s WHERE s.operation_id=o.id AND s.status!='pending')))"""


def setup(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS context_archives(id TEXT PRIMARY KEY,epoch TEXT NOT NULL,
        archived_at TEXT NOT NULL,digest TEXT NOT NULL,payload BLOB NOT NULL);
    CREATE INDEX IF NOT EXISTS context_archive_epoch ON context_archives(epoch,archived_at,id);
    CREATE INDEX IF NOT EXISTS context_parts_operation ON context_parts(operation_id,complete);
    CREATE INDEX IF NOT EXISTS jobs_by_context ON jobs(json_extract(input,'$.context_operation_id'));
    CREATE INDEX IF NOT EXISTS context_cold_reads ON context_operations(epoch,phase,updated_at) WHERE job_id IS NULL;
    CREATE TABLE IF NOT EXISTS archived_changes(seq INTEGER PRIMARY KEY,revision INTEGER NOT NULL,entity_id TEXT,
        action TEXT NOT NULL,before_value BLOB,after_value BLOB,request_id TEXT NOT NULL,created_at TEXT NOT NULL);
    CREATE INDEX IF NOT EXISTS archived_changes_record ON archived_changes(entity_id,seq);
    CREATE INDEX IF NOT EXISTS archived_changes_revision ON archived_changes(revision);
    CREATE INDEX IF NOT EXISTS archived_changes_request ON archived_changes(request_id);
    CREATE TABLE IF NOT EXISTS archived_receipts(request_id TEXT PRIMARY KEY,fingerprint TEXT NOT NULL,
        epoch TEXT NOT NULL,command TEXT NOT NULL,result BLOB NOT NULL,revision INTEGER NOT NULL,created_at TEXT NOT NULL);
    CREATE VIEW IF NOT EXISTS all_changes AS SELECT * FROM changes UNION ALL
        SELECT seq,revision,entity_id,action,history_text(before_value),history_text(after_value),request_id,created_at FROM archived_changes;
    CREATE VIEW IF NOT EXISTS all_receipts AS SELECT * FROM receipts UNION ALL
        SELECT request_id,fingerprint,epoch,command,history_text(result),revision,created_at FROM archived_receipts;
    CREATE INDEX IF NOT EXISTS changes_created ON changes(created_at);
    CREATE INDEX IF NOT EXISTS receipts_created ON receipts(created_at);
    """)


def register(c):
    c.create_function('history_text', 1, lambda blob: zlib.decompress(blob).decode('utf-8') if blob is not None else None,
                      deterministic=True)


def _limit(value):
    if type(value) is not int or not 1 <= value <= 250:
        raise BusinessError('validation','每批请选择 1 至 250 条。')
    return value


def status(core, c, p):
    limit = _limit(p.get('limit', 50))
    offset = p.get('offset', 0)
    if type(offset) is not int or offset < 0:
        raise BusinessError('validation', '归档页码无效。')
    epoch = core.store.meta(c,'epoch')
    eligible = c.execute('SELECT count(*) FROM context_operations o WHERE '+ELIGIBLE,(epoch,)).fetchone()[0]
    count = c.execute('SELECT count(*) FROM context_archives WHERE epoch=?',(epoch,)).fetchone()[0]
    rows = c.execute('SELECT id,archived_at FROM context_archives WHERE epoch=? ORDER BY archived_at,id LIMIT ? OFFSET ?',
                     (epoch,limit,offset))
    return {'eligible_reads':eligible,'archived_reads':count,'items':[dict(r) for r in rows],
            'next_offset':offset+limit if offset+limit < count else None,
            'archived_changes':c.execute('SELECT count(*) FROM archived_changes').fetchone()[0],
            'archived_receipts':c.execute('SELECT count(*) FROM archived_receipts').fetchone()[0],
            'inactive_days':7,'continuation_days':30,'history_days':90}


def archive(core, c, limit):
    epoch = core.store.meta(c,'epoch')
    rows = c.execute('SELECT o.* FROM context_operations o WHERE '+ELIGIBLE+' ORDER BY o.updated_at,o.id LIMIT ?',
                     (epoch, _limit(limit))).fetchall()
    for row in rows:
        op = row['id']
        data = {'context_operations':[dict(row)]}
        for table in DETAILS:
            data[table] = [dict(r) for r in c.execute(f'SELECT * FROM {table} WHERE operation_id=?',(op,))]
        raw = encode(data).encode()
        c.execute('INSERT INTO context_archives VALUES (?,?,?,?,?)',
                  (op,epoch,now(),hashlib.sha256(raw).hexdigest(),zlib.compress(raw)))
        for table in DETAILS:
            c.execute(f'DELETE FROM {table} WHERE operation_id=?',(op,))
        c.execute('DELETE FROM context_operations WHERE id=?',(op,))
    return len(rows)


def restore_if_archived(core, c, op):
    if c.execute('SELECT 1 FROM context_archives WHERE id=? AND epoch=?',(op,core.store.meta(c,'epoch'))).fetchone():
        restore(core,c,op)


def restore(core, c, op):
    row = c.execute('SELECT * FROM context_archives WHERE id=? AND epoch=?',(op,core.store.meta(c,'epoch'))).fetchone()
    if not row:
        raise BusinessError('archive_missing','此数据空间没有这项读取归档。')
    try:
        raw = zlib.decompress(row['payload'])
    except zlib.error as error:
        raise BusinessError('archive_invalid','读取归档解压失败。') from error
    if hashlib.sha256(raw).hexdigest()!=row['digest']:
        raise BusinessError('archive_invalid','读取归档校验失败。')
    data = json.loads(raw)
    for table in ('context_operations', *DETAILS):
        columns = [r['name'] for r in c.execute(f'PRAGMA table_info({table})')]
        for entry in data[table]:
            if entry.get('id' if table=='context_operations' else 'operation_id') != op:
                raise BusinessError('archive_invalid','归档操作编号不匹配。')
            used = [name for name in columns if name in entry]
            c.execute(f'INSERT INTO {table} ({",".join(used)}) VALUES ({",".join("?" for _ in used)})',
                      tuple(entry[name] for name in used))
    c.execute('UPDATE context_operations SET updated_at=? WHERE id=?',(now(),op))
    c.execute('DELETE FROM context_archives WHERE id=?',(op,))
    return {'operation_id':op,'restored':True}


def archive_history(c, limit):
    results = {}
    for table, key, fields in [('changes','seq',('before_value','after_value')),('receipts','request_id',('result',))]:
        # ISO timestamps are generated in UTC. Keep each receipt's original
        # fingerprint and result so even very old retries replay exactly once.
        rows = c.execute(f"SELECT * FROM {table} WHERE created_at < strftime('%Y-%m-%dT%H:%M:%f+00:00','now','-90 days') ORDER BY created_at,{key} LIMIT ?",(_limit(limit),)).fetchall()
        for row in rows:
            values = [zlib.compress(row[k].encode()) if k in fields and row[k] is not None else row[k] for k in row.keys()]
            c.execute(f'INSERT INTO archived_{table} VALUES ({",".join("?" for _ in values)})', values)
            c.execute(f'DELETE FROM {table} WHERE {key}=?',(row[key],))
        results[table] = len(rows)
    return results
