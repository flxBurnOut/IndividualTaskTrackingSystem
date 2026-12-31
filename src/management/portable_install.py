"""Portable project launchers and repair tools read the same active release."""
from pathlib import Path
import os
import re
import uuid

RELATIVE = re.compile(r'(?:local-runtime/)?PersonalManagement-\d+(?:\.\d+){2}/(?:app/)?PersonalManagement\.exe',re.I)
SOURCE = re.compile(r'local-runtime/PersonalManagement-\d+(?:\.\d+){2}/src/management/__main__\.py', re.I)
POINTER = 'active-runtime.txt'


def legacy_source(entry):
    return Path(entry).parents[2].name == 'PersonalManagement-1.9.0'


def source_args(executable, entry=None):
    entry = Path(entry) if entry else Path(__file__).with_name('__main__.py')
    if entry.parents[2].parent.name!='local-runtime' or legacy_source(entry):
        return [str(executable), '-m', 'management']
    return [str(executable), '-I', '-B', '-X', 'utf8', str(entry.with_name('pinned_runtime.py'))]


def _check_entry(root, path):
    """The pointer may name a portable app or the pinned module, never a command."""
    root = Path(root).resolve()
    entry = Path(path).resolve()
    relative = entry.relative_to(root / 'release').as_posix()
    if SOURCE.fullmatch(relative):
        if legacy_source(entry):
            scripts = root / '.venv' / 'Scripts'
        else:
            from .pinned_runtime import verify
            try:
                verify(entry.parents[2])
            except (OSError,ValueError,KeyError,AttributeError,TypeError) as error:
                raise ValueError('独立源码环境不完整，请修复所选版本。') from error
            scripts = entry.parents[2]/'runtime'
        required = [scripts / 'python.exe', scripts / 'pythonw.exe']
        required += [entry.parent / name for name in ('__init__.py', 'service.py', 'gui.py', 'mcp_server.py', 'assets/app-icon.ico')]
    elif RELATIVE.fullmatch(relative):
        required = [entry.with_name('PersonalManagementService.exe')]
    else:
        raise ValueError('正式程序记录不是有效的发行路径。')
    if not entry.is_file() or not all(p.is_file() for p in required):
        raise ValueError('正式运行环境不完整，请核对已选择的版本。')
    return entry


def selected(root):
    root=Path(root).resolve()
    release=root/'release'
    pointer=release/POINTER
    if not pointer.is_file():
        raise ValueError('找不到已启用版本的记录。请在所选正式发行目录打开「创建快捷方式.vbs」，并选择原数据目录。')
    try:
        value = pointer.read_text('ascii').strip().replace(chr(92), '/')
    except (UnicodeError, OSError) as exc:
        raise ValueError('无法读取正式版本记录。请在已核对的发行目录重新创建快捷方式。') from exc
    if not (RELATIVE.fullmatch(value) or SOURCE.fullmatch(value)):
        raise ValueError('正式程序记录不是有效的发行路径。')
    return _check_entry(root, release / value)


def project_for(executable,data_dir):
    root=Path(data_dir).resolve().parent
    if Path(data_dir).resolve()!=root/'data' or not (root/'启动个人事务管理.vbs').is_file():return None
    try:rel=Path(executable).resolve().relative_to(root/'release').as_posix()
    except ValueError:return None
    return root if RELATIVE.fullmatch(rel) or SOURCE.fullmatch(rel) else None


def activate(root,executable):
    root = Path(root).resolve()
    relative = _check_entry(root, executable).relative_to(root / 'release').as_posix()
    destination=root/'release'/POINTER
    temporary=destination.with_name('.active-'+uuid.uuid4().hex+'.tmp')
    try:
        temporary.write_text(relative.replace('/','\\')+'\n','ascii')
        os.replace(temporary,destination)
    finally:
        temporary.unlink(missing_ok=True)

