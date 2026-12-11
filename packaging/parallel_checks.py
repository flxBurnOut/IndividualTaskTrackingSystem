"""Schedule pytest modules in separate processes and preserve their JUnit evidence."""
from __future__ import annotations

from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import time
import xml.etree.ElementTree as ET

from workflow import checked_path, remove_generated


def evidence(folder):
    durations = defaultdict(float)
    outcomes = []
    for path in sorted(folder.glob('*.xml')):
        for case in ET.parse(path).iter('testcase'):
            cls = case.get('classname', '')
            module = next((p for p in cls.split('.') if p.startswith('test_')), '')
            durations[module] += float(case.get('time', 0))
            outcome = next((tag for tag in ('error','failure','skipped') if case.find(tag) is not None), 'passed')
            outcomes.append((cls, case.get('name'), outcome))
    digest = hashlib.sha256(json.dumps(sorted(outcomes)).encode()).hexdigest()
    return {'cases':len(outcomes),'outcomes_sha256':digest}, dict(durations)


def prepare_reports(run):
    folder = checked_path(run.folder/'parallel-reports', run.folder)
    if folder.exists():
        marker = checked_path(folder/'.owner',folder)
        if not marker.is_file() or marker.read_text('utf-8') != str(folder):
            raise ValueError('Unknown report directory: '+str(folder))
        remove_generated(folder,run.folder)
    folder.mkdir()
    (folder/'.owner').write_text(str(folder),'utf-8')
    return folder


def allocate(selections, workers, durations):
    by_module = defaultdict(list)
    for selection in selections:
        module = selection.split('::', 1)[0]
        by_module[module].append(selection)
    # Shorter processes also release the Qt objects accumulated by unrelated modules.
    count = min(len(by_module), workers * 2)
    groups = [[] for _ in range(count)]
    weights = [0.] * count
    def weight(module):
        return max(.1, durations.get(Path(module).stem, 1.))
    for module in sorted(by_module, key=lambda name: (-weight(name),name)):
        slot = min(range(count), key=lambda i: (weights[i],i))
        groups[slot].extend(by_module[module])
        weights[slot] += weight(module)
    return groups


def execute(root, run, paths, workers, environment, log, durations):
    py = [sys.executable, '-X', 'utf8', '-m', 'pytest','--rootdir',str(root)]
    flags = subprocess.CREATE_NO_WINDOW if os.name == 'nt' else 0
    report_root = prepare_reports(run)
    expected_cases = None
    if not paths:
        collected = subprocess.run(py + ['--collect-only','-q','tests','-o','cache_dir='+str(run.work/'collect-cache')],
            cwd=root, env=environment, capture_output=True, text=True, encoding='utf-8', errors='replace', creationflags=flags)
        if collected.returncode:
            log.write(collected.stdout + collected.stderr)
            return [collected.returncode], []
        lines = (line.replace(os.sep,'/') for line in collected.stdout.splitlines())
        nodes = [line for line in lines if line.startswith('tests/') and '::' in line]
        expected_cases = len(nodes)
        paths = sorted({line.partition('::')[0] for line in nodes})
        if not paths or any(not (root/path).is_file() for path in paths):
            raise RuntimeError('Cannot identify the collected pytest modules')
    groups = allocate(paths, workers, durations)
    def worker(index, selection):
        name = f'worker-{index+1}'
        temp, base = run.work/f't{index}', run.work/f'p{index}'
        temp.mkdir()
        reports = report_root / name
        reports.mkdir(exist_ok=True)
        env = dict(environment, TEMP=str(temp),TMP=str(temp),TMPDIR=str(temp),
                   PERSONAL_MANAGEMENT_CHECK_REPORT_DIR=str(reports))
        xml = run.folder / (name + '.xml')
        cmd = py + ['-q', *selection, '--basetemp',str(base),'-o','cache_dir='+str(run.work/f'c{index}'),'--junitxml',str(xml)]
        start = time.monotonic()
        output = run.work/(name+'.log')
        with output.open('w',encoding='utf-8') as target:
            result = subprocess.run(cmd, cwd=root, env=env, stdout=target, stderr=subprocess.STDOUT, creationflags=flags)
        if result.returncode == 0 and not xml.is_file():
            raise RuntimeError(name+' completed without a JUnit report')
        return {'group':name,'selections':selection,'seconds':round(time.monotonic()-start,2),
                'returncode':result.returncode}, output
    records = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        pending = [pool.submit(worker,i,group) for i,group in enumerate(groups)]
        log.write(f'{len(paths)} pytest selections in {len(groups)} groups, up to {workers} concurrent processes\n')
        log.flush()
        for future in as_completed(pending):
            record, output = future.result()
            records.append(record)
            log.write(f"\n{record['group']} finished in {record['seconds']}s\n")
            with output.open(encoding='utf-8',errors='replace') as source:
                shutil.copyfileobj(source, log)
            log.flush()
    if expected_cases is not None and all(r['returncode']==0 for r in records):
        if evidence(run.folder)[0]['cases'] != expected_cases:
            raise RuntimeError('JUnit testcase count differs from pytest collection')
    records.sort(key=lambda r:r['group'])
    return [r['returncode'] for r in records], records
