"""Record reproducible local release inputs separately from application data."""
import hashlib
import json
from pathlib import Path
import subprocess
import zipfile
from importlib import metadata
import os
import sqlite3
import sys
import uuid


def input_files(root, version):
    roots=('src/management','packaging','tests')
    suffixes={'.py','.md','.spec','.iss','.vbs','.png','.ico','.json','.txt','.toml','.ps1','.html','.css','.svg'}
    files={p for directory in roots for p in (root/directory).rglob('*') if p.is_file() and p.suffix.lower() in suffixes
           and '__pycache__' not in p.parts and '.pytest_cache' not in p.parts and not p.is_symlink()}
    for name in ('pyproject.toml','启动个人事务管理.vbs','tools/prepare_codex_workspace.py',
                 'tools/refresh_shortcuts.vbs','docs/使用说明.md','docs/新手引导.md',f'docs/发布说明_{version}.md','AGENTS.md'):
        if (root/name).is_file():files.add(root/name)
    return sorted(files)


def input_digest(index):
    encoded=json.dumps(index,sort_keys=True,separators=(',',':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def current_inputs(root, version):
    return input_digest({path.relative_to(root).as_posix():hashlib.sha256(path.read_bytes()).hexdigest()
                         for path in input_files(root,version)})


def capture(root, release, version):
    files=input_files(root,version)
    index={}
    archive=release/'build-source.zip'
    with zipfile.ZipFile(archive,'x',compression=zipfile.ZIP_DEFLATED) as stream:
        for path in sorted(files):
            name=path.relative_to(root).as_posix()
            data=path.read_bytes()
            index[name]=hashlib.sha256(data).hexdigest()
            stream.writestr(zipfile.ZipInfo(name,(1980,1,1,0,0,0)),data,compress_type=zipfile.ZIP_DEFLATED)
    head=subprocess.run(['git','rev-parse','HEAD'],cwd=root,capture_output=True,text=True,check=True).stdout.strip()
    data={'version':version,'base_commit':head,'source_archive':archive.name,
          'source_sha256':hashlib.sha256(archive.read_bytes()).hexdigest(),'files':index}
    data.update(inputs_sha256=input_digest(index),python=sys.version,sqlite=sqlite3.sqlite_version,
                packages=sorted(f"{d.metadata['Name']}=={d.version}" for d in metadata.distributions() if d.metadata['Name']))
    (release/'build-source.json').write_text(json.dumps(data,ensure_ascii=False,indent=2),'utf-8')
    return data['source_sha256']


def archive_checks(root, release, version, profile=None):
    manifest_path=release/'build-source.json'
    if not manifest_path.is_file():
        return
    built=json.loads(manifest_path.read_text('utf-8'))
    reports=root/'.build'/'checks'
    paths=[reports/profile/'latest.json'] if profile else reports.glob('*/latest.json')
    for path in paths:
        if not path.is_file():
            continue
        report=json.loads(path.read_text('utf-8'))
        if report.get('version')!=version or report.get('inputs_sha256')!=built['inputs_sha256']:
            continue
        target=release/'validation'/(report['profile']+'.json')
        target.parent.mkdir(exist_ok=True)
        temp=target.with_suffix('.'+uuid.uuid4().hex+'.tmp')
        try:
            temp.write_text(json.dumps(dict(report,source_archive_sha256=built['source_sha256']),indent=2),'utf-8')
            os.replace(temp,target)
        finally:
            temp.unlink(missing_ok=True)

