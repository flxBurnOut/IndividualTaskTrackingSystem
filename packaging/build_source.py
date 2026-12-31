"""Stage a Windows source runtime without activating it or opening any database."""
from __future__ import annotations

import base64
from importlib import metadata
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tomllib
import uuid

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT/'src'))
from management import __version__, data_space
from management.path_safety import first_link
from management.pinned_runtime import digest, verify

PYTHON = (3, 12, 14)
LOCK = ROOT / 'packaging/source-runtime.txt'
PATHS = ['.', 'DLLs', 'Lib', 'Lib/site-packages', 'Lib/site-packages/win32',
         'Lib/site-packages/win32/lib', 'Lib/site-packages/pythonwin', '../src']


def distributions():
    from packaging.requirements import Requirement
    locked = dict(line.split('==') for line in LOCK.read_text('utf-8').splitlines()
                  if line and not line.startswith('#'))
    project = tomllib.loads((ROOT/'pyproject.toml').read_text('utf-8'))['project']
    pending = [(line,'') for line in project['dependencies']]
    seen = set()
    expanded = set()
    while pending:
        line,extra = pending.pop()
        req = Requirement(line)
        if req.marker and not req.marker.evaluate({'extra':extra}):
            continue
        dist = metadata.distribution(req.name)
        if locked.get(dist.name)!=dist.version or dist.version not in req.specifier:
            raise ValueError('请先按 source-runtime.txt 修复构建依赖 ' + dist.name)
        for feature in {''} | req.extras:
            if (dist.name,feature) not in expanded:
                expanded.add((dist.name,feature))
                pending.extend((child,feature) for child in dist.requires or [])
        if dist.name not in seen:
            seen.add(dist.name)
            yield dist
    if seen!=locked.keys():
        raise ValueError('依赖锁与项目需求不一致。')


def needed(path):
    if path.is_absolute() or '..' in path.parts or path.suffix in {'.pyc','.pyo','.pth'}:
        return False
    if path.parts[0]!='PySide6':
        return True
    # Only the desktop bindings and runtime plugins. Exclude Qt SDK tools, QML and web engine.
    if len(path.parts)>2:
        return path.parts[1]=='plugins' and path.parts[2] in {
            'platforms','styles','imageformats','iconengines','tls','networkinformation'}
    if path.name.startswith('Qt'):
        return path.name in {f'Qt{module}.pyd' for module in ('Core','Gui','Network','Pdf','Svg','Widgets')} | {
            f'Qt6{module}.dll' for module in ('Core','Gui','Network','Pdf','Svg','Widgets','PrintSupport')}
    return path.suffix=='.py' or (path.suffix=='.dll' and not path.name.startswith(('av','sw','pyside6qml')))


def stage(project):
    data_space.require_packaged_channel()
    if os.name!='nt' or sys.version_info[:3]!=PYTHON or sys.maxsize<2**32:
        raise ValueError('固定源码需要 Windows x64 Python 3.12.14。')
    parent=Path(project).absolute()/'release/local-runtime'
    final=parent/('PersonalManagement-'+__version__)
    if first_link(final) or final.exists():
        raise ValueError('目标已存在或为链接，未覆盖源码运行环境。')
    packages=list(distributions())
    parent.mkdir(parents=True,exist_ok=True)
    work=parent/('.s-'+uuid.uuid4().hex[:12])
    work.mkdir()
    files={}
    base=Path(sys.base_prefix).resolve()
    site=(Path(sys.prefix)/'Lib/site-packages').resolve()
    def copy(source,relative,record=None):
        allowed=site if record else (ROOT/'src/management' if relative.parts[0]=='src' else base)
        if not source.is_file() or source.is_symlink() or not source.resolve().is_relative_to(allowed):
            raise ValueError('构建源不在预期目录 '+str(relative))
        target=work/relative
        target.parent.mkdir(parents=True,exist_ok=True)
        checksum=digest(source)
        if record and record.hash:
            encoded=base64.urlsafe_b64encode(bytes.fromhex(checksum)).decode().rstrip('=')
            if record.hash.mode!='sha256' or encoded!=record.hash.value:
                raise ValueError('依赖文件与安装清单不匹配 '+str(relative))
        shutil.copyfile(source,target)
        files[relative.as_posix()]=checksum

    paths=subprocess.check_output(['git','ls-files','-z','--','src/management'],cwd=ROOT).decode().split('\0')
    for name in sorted(set(paths) | {'src/management/pinned_runtime.py'}):
        if name and Path(name).suffix in {'.py','.md','.svg','.ico','.png'}:
            copy(ROOT/name,Path(name))
    for name in ('python.exe','pythonw.exe','python3.dll','python312.dll','LICENSE.txt',
                 'vcruntime140.dll','vcruntime140_1.dll'):
        copy(base/name,Path('runtime')/name)
    for tree in ('DLLs','Lib'):
        for folder,dirs,members in (base/tree).walk():
            dirs[:]=[d for d in dirs if d not in {'site-packages','__pycache__','test','tests','ensurepip','idlelib','venv'}]
            for name in members:
                path=folder/name
                if path.suffix.lower() in {'.py','.pyd','.dll','.txt','.pem','.cfg','.pickle','.rst'}:
                    copy(path,Path('runtime')/path.relative_to(base))
    for dist in packages:
        for item in dist.files:
            if needed(item):
                copy(item.locate(),Path('runtime/Lib/site-packages')/item,item)
    for output, content in [('runtime/python312._pth',('\n'.join(PATHS)+'\n').encode()),
                            ('runtime/source-runtime.txt',LOCK.read_bytes())]:
        (work/output).write_bytes(content)
        files[output]=digest(work/output)
    manifest={'format':1,'channel':data_space.CHANNEL,'version':__version__,'python':PYTHON,
              'packages':{d.name:d.version for d in packages},'files':files}
    (work/'runtime.json').write_text(json.dumps(manifest,indent=2,sort_keys=True),'utf-8')
    verify(work,staging_version=__version__)
    work.rename(final)
    return final/'src/management/__main__.py'


if __name__=='__main__':
    print(stage(ROOT))
