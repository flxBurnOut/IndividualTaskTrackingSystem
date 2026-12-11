"""Portable project launchers and repair tools read the same active release."""
from pathlib import Path
import os
import re
import uuid

RELATIVE = re.compile(r'(?:local-runtime/)?PersonalManagement-\d+(?:\.\d+){2}/(?:app/)?PersonalManagement\.exe',re.I)
POINTER = 'active-runtime.txt'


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
    if not RELATIVE.fullmatch(value):raise ValueError('正式程序记录不是有效的发行路径。')
    executable=(release/value).resolve()
    if not executable.is_relative_to(release.resolve()) or not executable.is_file() or not executable.with_name('PersonalManagementService.exe').is_file():
        raise ValueError('正式安装不完整，请核对已选择的版本。')
    return executable


def project_for(executable,data_dir):
    root=Path(data_dir).resolve().parent
    if Path(data_dir).resolve()!=root/'data' or not (root/'启动个人事务管理.vbs').is_file():return None
    try:rel=Path(executable).resolve().relative_to(root/'release').as_posix()
    except ValueError:return None
    return root if RELATIVE.fullmatch(rel) else None


def activate(root,executable):
    relative=executable.resolve().relative_to(root/'release').as_posix()
    if not RELATIVE.fullmatch(relative) or not executable.with_name('PersonalManagementService.exe').is_file():
        raise ValueError('请选择完整的便携正式发行目录。')
    destination=root/'release'/POINTER
    temporary=destination.with_name('.active-'+uuid.uuid4().hex+'.tmp')
    try:
        temporary.write_text(relative.replace('/','\\')+'\n','ascii')
        os.replace(temporary,destination)
    finally:
        temporary.unlink(missing_ok=True)

