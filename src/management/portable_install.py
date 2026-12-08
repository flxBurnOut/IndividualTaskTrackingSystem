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
    if pointer.is_file():
        value=pointer.read_text('ascii').strip().replace('\\','/')
    else:
        launcher=(root/'启动个人事务管理.vbs').read_text('utf-8-sig')
        matches=re.findall(r'\\release\\([^"\r\n]+?PersonalManagement\.exe)"',launcher,re.I)
        if len(matches)!=1:raise ValueError('无法识别已选择的正式程序。')
        value=matches[0].replace('\\','/')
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

