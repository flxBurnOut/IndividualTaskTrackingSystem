"""Authority and sharing checks for registered original files."""
from collections import Counter
from contextlib import closing, contextmanager
import os
from pathlib import Path
import threading

from .library import ROOT_NAME, relative
from .resources import ResourceError, _archive_path, _connect_readonly, _digest, _plain_path
from .schemas import BusinessError


class FileActivity:
    def __init__(self):
        self.lock = threading.RLock()
        self.readers = Counter()
        self.writers = set()

    @contextmanager
    def hold(self, key, *, write=False):
        key = key or '*'
        with self.lock:
            other = set(self.writers)
            if write:
                other.update(self.readers)
            if other and ('*' in other or key == '*' or key in other):
                raise BusinessError('file_busy', '资料正在备份、读取、导出或整理，请在操作完成后重试。')
            if write:
                self.writers.add(key)
            else:
                self.readers[key] += 1
        try:
            yield
        finally:
            with self.lock:
                if write:
                    self.writers.discard(key)
                else:
                    self.readers[key] -= 1
                    if not self.readers[key]:
                        del self.readers[key]


def file_state(root, row, *, force=False):
    path = _archive_path(root / ROOT_NAME / relative(row['relative_path']))
    if not path.is_file():
        return 'missing', path
    s = path.stat()
    if not force and s.st_size == row['size'] and s.st_mtime_ns == row.get('mtime_ns'):
        return 'ok', path
    return ('ok' if _digest(path) == (row['sha256'], row['size']) else 'modified'), path


def require_file(root, row, *, force=False):
    state, path = file_state(root, row, force=force)
    if state != 'ok':
        text = '原件已被外部修改，请登记新版本或从备份恢复。' if state == 'modified' else '原件缺失，请重新指定文件或从备份恢复。'
        raise BusinessError('edited_copy' if state == 'modified' else 'original_missing', text,
                            {'state':state, 'relative_path':row['relative_path']})
    return path


def by_hash(root, sha, *, verify=False):
    db = _plain_path(root / 'database.sqlite3')
    if not db.is_file():
        return None
    with closing(_connect_readonly(db)) as conn:
        columns = {r[1] for r in conn.execute('PRAGMA table_info(library_files)')}
        if not columns:
            return None
        stamp = 'mtime_ns' if 'mtime_ns' in columns else 'NULL'
        rows = conn.execute(f'SELECT relative_path,size,{stamp} FROM library_files WHERE sha256=? ORDER BY relative_path', (sha,)).fetchall()
    last = None
    for rel, size, mtime in rows:
        row = {'relative_path':rel, 'size':size, 'mtime_ns':mtime, 'sha256':sha}
        try:
            return require_file(root, row, force=verify)
        except BusinessError as error:
            last = error
    if last:
        raise ResourceError(last.code, last.message, last.details)
    return None


def entity_row(c, identifier):
    row = c.execute('SELECT * FROM library_files WHERE entity_id=?', (identifier,)).fetchone()
    return dict(row) if row else None


def require_entity(core, c, identifier):
    row = entity_row(c, identifier)
    if row:
        require_file(core.root, row)
    return row


@contextmanager
def delete_access(path):
    """Hold Windows DELETE sharing access from preflight through the DB commit."""
    if os.name != 'nt' or not path.is_file():
        yield
        return
    import ctypes
    from ctypes import wintypes
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = (wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE)
    create.restype = wintypes.HANDLE
    close = kernel.CloseHandle
    close.argtypes = (wintypes.HANDLE,)
    handle = create(str(_archive_path(path)), 0x10000, 7, None, 3, 0x80, None)
    if handle == ctypes.c_void_p(-1).value:
        raise BusinessError('file_in_use', '文件正被其他程序打开或不能移动，请关闭后再试。')
    try:
        yield
    finally:
        close(handle)


def check_jobs(c, row):
    if not row:
        return
    active = c.execute("""SELECT 1 FROM context_sources s JOIN context_operations o ON o.id=s.operation_id
        JOIN jobs j ON j.id=o.job_id WHERE s.entity_id=? AND j.status IN ('queued','running') LIMIT 1""",
        (row['entity_id'],)).fetchone()
    doc = c.execute("""SELECT 1 FROM jobs WHERE status IN ('queued','running')
        AND json_extract(input,'$.source_sha256')=? LIMIT 1""", (row['sha256'],)).fetchone()
    if active or doc:
        raise BusinessError('file_busy', '后台任务正在使用这份资料，请等任务结束。')


@contextmanager
def command_access(core, name, payload):
    if name == 'backup':
        with core.file_activity.hold('*'):
            yield
        return
    with core.store.connect() as conn:
        row = entity_row(conn, payload.get('id'))
        if not row and name=='storage_file':
            trashed=conn.execute('SELECT * FROM storage_trash WHERE entity_id=?',(payload.get('id'),)).fetchone()
            row=dict(trashed) if trashed else None
        write = name != 'export_asset'
        if write:
            check_jobs(conn, row)
    sha = row['sha256'] if row else '*'
    path = _archive_path(core.root / ROOT_NAME / relative(row['relative_path'])) if row else None
    with core.file_activity.hold(sha, write=write):
        if row and name in {'refile_source','export_asset'}:
            require_file(core.root, row)
        if write and path:
            with delete_access(path):
                pass
        yield


def finish_import(core, rid):
    import json
    with core.store.connect() as c:
        row = c.execute("SELECT result FROM io_operations WHERE request_id=? AND status='committed'", (rid,)).fetchone()
    if not row or not row[0]:
        return
    sha = json.loads(row[0]).get('_new_original_blob')
    if not sha:
        return
    from .resources import SHA_PATTERN
    if not isinstance(sha,str) or not SHA_PATTERN.fullmatch(sha):
        return
    blob = _plain_path(core.root/'blobs'/sha)
    if blob.is_file() and by_hash(core.root, sha, verify=True):
        try:
            blob.unlink()
        except PermissionError:
            # An existing reader owns this temporary import. A replay may finish cleanup.
            pass
