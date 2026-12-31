"""Isolated source entry point. Only the standard library runs before validation."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import sys


def digest(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def verify(folder, *, staging_version=None):
    folder = Path(folder)
    index = folder / 'runtime.json'
    if any(p.is_symlink() or p.is_junction() for p in (index, folder, *folder.parents)):
        raise ValueError('运行目录不能是链接。')
    manifest = json.loads(index.read_text('utf-8'))
    if (manifest['format'] != 1 or manifest['channel'] != 'stable'
            or (staging_version!=manifest['version'] if staging_version is not None
                else folder.name != 'PersonalManagement-' + manifest['version'])
            or manifest['python'] != list(sys.version_info[:3])):
        raise ValueError('源码版本或 Python 不匹配。')
    expected = manifest['files']
    for name in ('runtime/python.exe','runtime/pythonw.exe','runtime/python312.dll',
                 'runtime/python312._pth','src/management/__main__.py','src/management/pinned_runtime.py'):
        if name not in expected:
            raise ValueError('缺失启动文件记录。')
    actual = {}
    for tree in ('runtime','src'):
        root = folder / tree
        if root.is_symlink() or root.is_junction():
            raise ValueError('源码与运行环境不能是链接。')
        for base, dirs, files in root.walk():
            for name in dirs:
                path = base / name
                if path.is_symlink() or path.is_junction():
                    raise ValueError('发现不受支持的目录链接。')
            for name in files:
                path = base / name
                if path.is_symlink():
                    raise ValueError('发现不受支持的文件链接。')
                key = path.relative_to(folder).as_posix()
                if path.suffix == '.pyc' and path.parent.name == '__pycache__':
                    continue
                if key not in expected or digest(path) != expected[key]:
                    raise ValueError('运行文件已变化，需修复 ' + key)
                actual[key] = True
    if actual.keys() != expected.keys():
        raise ValueError('运行文件不完整，需修复 ' + min(expected.keys()-actual.keys()))
    return manifest


def validate_launch():
    folder = Path(__file__).absolute().parents[2]
    project = folder.parents[2]
    if (not sys.flags.isolated or Path(sys.executable).resolve().parent != folder/'runtime'
            or not folder.is_relative_to(project/'release'/'local-runtime')):
        raise ValueError('请选择该版本独立的 Python 环境。')
    manifest = verify(folder)
    from management import __version__
    from management.data_space import CHANNEL
    from management.path_safety import first_link
    from management.portable_install import POINTER
    pointer = project/'release'/POINTER
    chosen = (project/'release'/pointer.read_text('ascii').strip()).absolute()
    if (CHANNEL!='stable' or manifest['version']!=__version__ or first_link(pointer)
            or chosen!=folder/'src/management/__main__.py'):
        raise ValueError('请核对已启用的正式源码版本。')
    data = project/'data'
    args = sys.argv[1:]
    if (args.count('--data-dir')!=1 or '--choose-data' in args or '--seed-demo' in args
            or any(arg.startswith('--data-dir=') for arg in args)
            or Path(args[args.index('--data-dir')+1]).absolute()!=data
            or first_link(data/'database.sqlite3') or (data/'database.sqlite3').stat().st_size<100):
        raise ValueError('请核对已有正式数据目录，禁止创建空库。')
    with (data/'database.sqlite3').open('rb') as stream:
        if stream.read(16)!=b'SQLite format 3\0':
            raise ValueError('原库格式异常，请核对数据目录。')
    import pywin32_bootstrap  # noqa: F401 - DLL search path, without processing site .pth files


if __name__ == '__main__':
    try:
        validate_launch()
    except (OSError, ValueError, KeyError, TypeError, AttributeError, ImportError, IndexError) as exc:
        message = '正式源码环境核验失败，请修复所选版本。未切换数据目录。\n' + str(exc)
        if sys.stderr is not None:
            print(message, file=sys.stderr)
        elif not any(arg in sys.argv for arg in ('--service','--bootstrap-service','--tray','--mcp')):
            import ctypes
            ctypes.windll.user32.MessageBoxW(None, message, '个人事务管理', 0x10)
        sys.exit(2)
    from management.__main__ import main
    sys.exit(main())
