"""Publish a verified export by renaming one sibling directory on the target volume."""
import ctypes
import errno
import hashlib
import os
from pathlib import Path
import sys

from .resources import ResourceError, _plain_path, _relative, _digest, _read_json, _write_json
from .runtime import OwnerLock


def _publish(source, destination):
    if os.name == 'nt':
        os.rename(source, destination)
        return
    libc = ctypes.CDLL(None, use_errno=True)
    if sys.platform == 'darwin':
        result = libc.renamex_np(os.fsencode(source), os.fsencode(destination), 4)
    elif hasattr(libc, 'renameat2'):
        result = libc.renameat2(-100, os.fsencode(source), -100, os.fsencode(destination), 1)
    else:
        raise ResourceError('export_publish', '目标系统无法保证原子发布。')
    if result:
        number = ctypes.get_errno()
        if number == errno.EEXIST:
            raise FileExistsError(destination)
        raise OSError(number, os.strerror(number))


def _paths(target):
    if not isinstance(target, str) or not Path(target).is_absolute():
        raise ResourceError('INVALID_PATH', '请选择导出目录的绝对路径。')
    out = _plain_path(target)
    if not out.name or out.name.startswith('.pm-export-'):
        raise ResourceError('INVALID_PATH', '请选择独立的导出目录。')
    key = hashlib.sha256(os.path.normcase(str(out)).encode('utf-8')).hexdigest()[:24]
    return out, _plain_path(out.with_name('.pm-export-' + key))


def _contents(tree, members):
    allowed = {tree.joinpath(*Path(name).parts) for name in members}
    folders = {parent for p in allowed for parent in p.parents if parent.is_relative_to(tree)}
    files = []
    for item in tree.rglob('*'):
        _plain_path(item)
        if item in allowed and item.is_file():
            files.append(item)
        elif item not in folders or not item.is_dir():
            raise ResourceError('export_changed', '导出暂存目录中有额外文件，请核对。')
    return files


def run(manager, payload, entity, epoch, *, abandon=False):
    out, stage = _paths(payload.get('target_dir'))
    if out == manager.root or out.is_relative_to(manager.root) and not out.is_relative_to(manager.root/'exports'):
        raise ResourceError('INVALID_PATH', '请将导出目录放在资料库之外，或使用 exports 下的子目录。')
    if out == manager.root/'exports':
        raise ResourceError('INVALID_PATH', '请选择 exports 下的新子目录。')
    entries = entity['data'].get('entries') or [{'path':entity['data'].get('original_name', entity['title']), 'sha256':entity['data']['sha256']}]
    members = {}
    seen = set()
    for entry in entries:
        name = _relative(entry['path'])
        key = name.casefold()
        if key in seen or any(key.startswith(k+'/') or k.startswith(key+'/') for k in seen):
            raise ResourceError('BUNDLE_CONFLICT', '导出清单中的路径相互覆盖。')
        seen.add(key)
        members[name] = entry['sha256']
    expected = {'format':'management-export/1', 'epoch':epoch,'id':entity['id'],'target':str(out),'members':members}
    lock = OwnerLock(manager.root/'.staging'/'export.lock')
    if not lock.acquire():
        raise ResourceError('export_busy', '资料库正在处理另一项导出，请稍后重试。')
    try:
        tree, marker = stage/'files', stage/'manifest.json'
        if not stage.exists():
            if abandon:
                raise ResourceError('export_missing', '此目标没有可放弃的导出暂存。')
            if out.exists():
                raise ResourceError('exists', '导出目录已经存在。')
            out.parent.mkdir(parents=True, exist_ok=True)
            stage.mkdir()
            try:
                _write_json(marker, expected)
            except Exception:
                stage.rmdir()
                raise
        state = _read_json(marker)
        if any(state.get(k) != v for k, v in expected.items()):
            raise ResourceError('export_conflict', '此目标已有其他导出暂存，请核对原资料。')
        for item in stage.iterdir():
            _plain_path(item)
            if item.name not in {'files','manifest.json','copy.partial'}:
                raise ResourceError('export_changed', '暂存目录中有其他文件。')
        if out.exists():
            if abandon:
                raise ResourceError('export_published', '目标已经发布，请核对导出结果。')
            # Verify identity recorded before rename, including a crash before receipt commit.
            stat = out.stat()
            if state.get('publication') != [stat.st_dev,stat.st_ino] or not stat.st_ino or tree.exists():
                raise ResourceError('exists', '导出目录已经存在。')
            files = _contents(out, members)
            if len(files)!=len(members) or any(_digest(p)[0]!=members[p.relative_to(out).as_posix()] for p in files):
                raise ResourceError('export_changed', '已发布的导出发生了变化。')
            return {'path':str(out)}
        tree = _plain_path(tree)
        tree.mkdir(exist_ok=True)
        files = _contents(tree, members)
        scratch = _plain_path(stage/'copy.partial')
        if abandon and payload.get('confirm') is not True:
            raise ResourceError('validation', '请确认放弃本次未完成的导出。')
        scratch.unlink(missing_ok=True)
        if abandon:
            for item in files:
                item.unlink()
            for folder in sorted(tree.rglob('*'), key=lambda p:len(p.parts), reverse=True):
                _plain_path(folder).rmdir()
            tree.rmdir()
            marker.unlink()
            stage.rmdir()
            return {'abandoned':True, 'path':str(out)}
        for name, digest in members.items():
            dest = _plain_path(tree/name)
            if dest.is_file() and _digest(dest)[0] == digest:
                continue
            source = manager._blob(digest)
            size = source.stat().st_size
            dest.parent.mkdir(parents=True, exist_ok=True)
            with manager._reservation(size, out.parent):
                try:
                    manager._copy_verified(source, scratch, digest, size)
                    os.replace(scratch, dest)
                finally:
                    scratch.unlink(missing_ok=True)
        files = _contents(tree, members)
        if len(files) != len(members) or any(_digest(p)[0] != members[p.relative_to(tree).as_posix()] for p in files):
            raise ResourceError('export_changed', '导出暂存内容在复制期间发生变化，请重试。')
        st = tree.stat()
        _write_json(marker, {**expected, 'publication':[st.st_dev, st.st_ino]}, replace=True)
        _publish(tree, out)
        return {'path':str(out)}
    finally:
        lock.release()


def finish(manager, payload, epoch):
    """Only discard our empty journal after the database receipt has committed."""
    out, stage = _paths(payload['target_dir'])
    if not stage.is_dir():
        return
    marker = _plain_path(stage/'manifest.json')
    if not marker.is_file() or (stage/'files').exists() or not out.is_dir():
        return
    state = _read_json(marker)
    st = out.stat()
    if (state.get('format')=='management-export/1' and state.get('target')==str(out) and
            state.get('id')==payload['id'] and state.get('epoch')==epoch and
            state.get('publication')==[st.st_dev,st.st_ino] and set(stage.iterdir())=={marker}):
        marker.unlink()
        stage.rmdir()
