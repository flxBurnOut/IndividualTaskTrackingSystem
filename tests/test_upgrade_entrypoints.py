import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')

from management import __version__
from management import installation_state as selection
from management.runtime import OwnerLock


def test_shortcut_refresh_follows_selected_release_and_never_guesses(tmp_path):
    import os
    import shutil
    import subprocess
    from management.portable_install import activate

    if os.name != 'nt':
        pytest.skip('Requires Windows Script Host')
    root = tmp_path / '便携 应用'
    data = root / 'data'
    data.mkdir(parents=True)
    database = data / 'database.sqlite3'
    database.touch()
    script = root / 'tools' / 'refresh_shortcuts.vbs'
    script.parent.mkdir()
    shutil.copyfile(Path(__file__).resolve().parents[1] / 'tools' / script.name, script)

    launcher = root / '启动个人事务管理.vbs'
    shutil.copyfile(Path(__file__).resolve().parents[1] / launcher.name, launcher)
    def preview(script=script, *switches):
        return subprocess.run(['cscript.exe', '//Nologo', '//U', str(script), '/preview', *switches],
                              capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)

    apps = []
    for version in ('1.4.2', '1.5.2', '1.6.0'):
        exe = root / 'release' / ('PersonalManagement-' + version) / 'app' / 'PersonalManagement.exe'
        exe.parent.mkdir(parents=True)
        exe.touch()
        exe.with_name('PersonalManagementService.exe').touch()
        apps.append(exe)
    pointer = root / 'release' / 'active-runtime.txt'
    missing = preview(script, '/launch')
    assert missing.returncode == 2 and '已启用版本' in missing.stderr.decode('utf-16-le')
    assert preview(launcher).returncode == 2
    for exe in apps[1:]:
        activate(root, exe)
        before = pointer.read_bytes()
        result = preview()
        assert result.returncode == 0
        assert result.stdout.decode('utf-16-le').strip() == f'"{exe}" --install-shortcuts --data-dir "{data}"'
        command = preview(script, '/launch')
        assert command.returncode == 0 and command.stdout.decode('utf-16-le').strip() == f'"{exe}" --data-dir "{data}"'
        assert preview(launcher).returncode == 0
        assert pointer.read_bytes() == before
    service = apps[-1].with_name('PersonalManagementService.exe')
    service.unlink()
    assert '后台程序缺失' in preview(script, '/launch').stderr.decode('utf-16-le')
    service.touch()
    database.unlink()
    assert '原数据库' in preview(script, '/launch').stderr.decode('utf-16-le')
    assert preview().returncode == 2
    database.touch()
    pointer.write_text(r'..\other\PersonalManagement.exe', encoding='ascii')
    assert preview().returncode == 2


def test_pinned_source_launch_repair_and_mcp_share_the_same_directory(tmp_path):
    import os
    import shutil
    import subprocess
    import tomllib
    from management.portable_install import activate, selected
    from management.codex_workspace import mcp_config
    if os.name != 'nt':
        pytest.skip('Requires Windows Script Host')
    root = tmp_path / '隔离 源码'
    data = root / 'data'
    data.mkdir(parents=True)
    (data / 'database.sqlite3').touch()
    script = root / 'tools' / 'refresh_shortcuts.vbs'
    script.parent.mkdir()
    project = Path(__file__).resolve().parents[1]
    shutil.copyfile(project / 'tools' / script.name, script)
    shutil.copyfile(project / '启动个人事务管理.vbs', root / '启动个人事务管理.vbs')
    scripts = root / '.venv' / 'Scripts'
    scripts.mkdir(parents=True)
    for name in ('python.exe','pythonw.exe'):
        (scripts/name).touch()
    src = root / 'release/local-runtime/PersonalManagement-1.9.0/src'
    module = src / 'management'
    (module / 'assets').mkdir(parents=True)
    for name in ('__main__.py','__init__.py','gui.py','service.py','mcp_server.py','assets/app-icon.ico'):
        (module / name).touch()
    entry = module / '__main__.py'
    activate(root, entry)
    assert selected(root) == entry
    def preview(*options):
        return subprocess.run(['cscript.exe','//Nologo','//U',str(script),'/preview',*options],
                              capture_output=True, timeout=10, creationflags=subprocess.CREATE_NO_WINDOW)
    for option,extra in [(['/launch'],''),([], ' --install-shortcuts')]:
        reply = preview(*option)
        assert reply.returncode == 0
        lines = reply.stdout.decode('utf-16-le').splitlines()
        assert lines == [f'PYTHONPATH={src}', f'"{scripts / "pythonw.exe"}" -P -m management{extra} --data-dir "{data}"']
    mcp = tomllib.loads(mcp_config(data,entry))['mcp_servers']['personal_management']
    assert Path(mcp['command']) == scripts / 'python.exe'
    assert mcp['args'] == ['-m','management','--mcp','--data-dir',str(data)]
    assert Path(mcp['env']['PYTHONPATH']) == src
    (module/'__init__.py').unlink()
    assert preview('/launch').returncode == 2
    with pytest.raises(ValueError):
        selected(root)
    with pytest.raises(ValueError):
        activate(root, project / 'src/management/__main__.py')


def test_locked_source(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess
    import time
    import tomllib
    if os.name!='nt':
        pytest.skip('Windows source distribution')
    from management.branding import APP_USER_MODEL_ID
    from management.client import Client
    from management.codex_workspace import mcp_config
    from management.core import Core
    from management.portable_install import activate, selected, source_args
    from management.shortcuts import write_shortcut
    project=Path(__file__).resolve().parents[1]
    monkeypatch.syspath_prepend(str(project/'packaging'))
    import build_source
    root=tmp_path/'独立 环境'
    data=root/'data'
    epoch=Core(data).query('state')['epoch']
    (root/'tools').mkdir()
    for name in ('启动个人事务管理.vbs','tools/refresh_shortcuts.vbs'):
        shutil.copyfile(project/name,root/name)
    entry=build_source.stage(root)
    with pytest.raises(ValueError,match='已存在'):
        build_source.stage(root)
    activate(root,entry)
    runtime=entry.parents[2]/'runtime'
    # Keep Shell COM calls off the Qt event-loop thread used by subsequent dialog tests.
    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=1) as worker:
        for location in ('Desktop','Start Menu','TaskBar'):
            shortcut=worker.submit(write_shortcut,root/location/'个人事务管理.lnk',entry,data).result()
            assert shortcut['app_id']==APP_USER_MODEL_ID and Path(shortcut['icon'][0])==entry.parent/'assets/app-icon.ico'
            assert shortcut['arguments'].strip('"')==str(root/'启动个人事务管理.vbs')
    preview=subprocess.run(['cscript.exe','//nologo','//U',str(root/'tools/refresh_shortcuts.vbs'),
        '/preview','/launch'],capture_output=True,timeout=10,creationflags=subprocess.CREATE_NO_WINDOW)
    assert preview.returncode==0 and str(runtime/'pythonw.exe') in preview.stdout.decode('utf-16-le')
    assert '.venv' not in preview.stdout.decode('utf-16-le')
    spec=tomllib.loads(mcp_config(data,entry))['mcp_servers']['personal_management']
    assert Path(spec['command'])==runtime/'python.exe' and 'env' not in spec
    shadow=root/'.venv/Lib/site-packages'
    shadow.mkdir(parents=True)
    (shadow/'management.py').write_text('raise RuntimeError("unexpected development path")')
    env=dict(os.environ,PYTHONHOME=str(root/'missing-cache'),PYTHONPATH=str(shadow),
             VIRTUAL_ENV=str(root/'.venv'),QT_QPA_PLATFORM='offscreen',PERSONAL_MANAGEMENT_NO_TRAY='1')
    options=dict(cwd=root,env=env,creationflags=subprocess.CREATE_NO_WINDOW)
    launch=source_args(runtime/'python.exe',entry)
    def run(*args,space=data,expected=0):
        proc=subprocess.run([*launch,*args,'--data-dir',str(space)],**options,timeout=60,capture_output=True)
        assert proc.returncode==expected, (proc.stdout+proc.stderr).decode('utf-8','replace')
        return proc
    run('--diagnose',space=root/'empty',expected=2)
    assert not (root/'empty').exists()
    try:
        report=json.loads(run('--check-mcp','codex').stdout)
        assert report['business_read'] and report['service_contract']['app_version']==__version__
        assert report['service_contract']['channel']=='stable'
        client=Client(data,autostart=False)
        assert client.epoch==epoch
        import psutil
        assert Path(psutil.Process(client.runtime['pid']).exe()).parent==runtime
        gui=tmp_path/'window.json'
        run('--verify-ui',str(gui))
        state=json.loads(gui.read_text('utf-8'))
        assert state['visible'] and state['has_window_icon'] and state['epoch']==epoch
        with subprocess.Popen([*launch,'--tray','--data-dir',str(data)],**options) as tray:
            try:
                for _ in range(150):
                    if tray.poll() is not None or ((data/'tray-status.json').is_file()
                            and '后台运行中' in (data/'tray-status.json').read_text('utf-8')):
                        break
                    time.sleep(.1)
                observation=json.loads((data/'tray-status.json').read_text('utf-8'))
                assert observation['version']==__version__ and observation['pid']==tray.pid
                assert Path(observation['data_dir'])==data and '后台运行中' in observation['status']
            finally:
                if tray.poll() is None:
                    tray.terminate()
    finally:
        if (data/'runtime.json').is_file():
            Client(data,autostart=False).stop_service()
    (runtime/'Lib/site-packages/mcp/__init__.py').write_bytes(b'changed')
    with pytest.raises(ValueError,match='修复'):
        selected(root)
    assert '修复' in run('--diagnose',expected=2).stderr.decode('utf-8')


def test_registered_installer_selection_only_applies_to_its_executable(tmp_path, monkeypatch):
    application = tmp_path / 'app'
    custom = tmp_path / '个人资料'
    monkeypatch.setattr(selection, '_registered_location', lambda: {
        'InstallLocation': str(application), 'DataDirectory': str(custom)})
    assert selection.installed_data_dir(application / 'PersonalManagement.exe') == custom
    assert selection.installed_data_dir(tmp_path / 'portable' / 'PersonalManagement.exe') is None


def test_explicit_launch_resumes_only_after_old_service_releases_owner(tmp_path, monkeypatch):
    marker = tmp_path / 'update_pending.json'
    marker.write_text(json.dumps({'format': 'personal-management-update/1'}), encoding='utf-8')
    old = OwnerLock(tmp_path / 'service.lock')
    assert old.acquire()
    try:
        with pytest.raises(ValueError, match='仍在退出'):
            selection.resume_after_update(tmp_path)
        assert marker.exists()
    finally:
        old.release()
    def selected_start(root, *, resume_token):
        assert json.loads(marker.read_text('utf-8'))['resume_token'] == resume_token
        new = OwnerLock(root / 'service.lock')
        assert new.acquire()
        try:
            marker.unlink()
        finally:
            new.release()
    monkeypatch.setattr('management.runtime.start_service', selected_start)
    selection.resume_after_update(tmp_path)
    assert not marker.exists()


def test_unknown_update_marker_is_never_removed(tmp_path):
    marker = tmp_path / 'update_pending.json'
    content = '{"format":"future-format"}'
    marker.write_text(content, encoding='utf-8')
    with pytest.raises(ValueError):
        selection.resume_after_update(tmp_path)
    assert marker.read_text('utf-8') == content


def test_version_summary_distinguishes_mcp_observation_from_configuration():
    from management.gui_update import version_summary
    state = {'service_contract': {'app_version': __version__}}
    assert '尚未核验' in version_summary(state)
    assert '个人事务管理' in version_summary(state)
    assert '未核验通道' in version_summary(state)
    state['service_contract']['channel'] = 'stable'
    assert f'后台版本：{__version__}（正式版）' in version_summary(state)
    state['client_entrances'] = {'mcp': {'app_version': __version__, 'verified': True}}
    assert '其他已打开会话仍可能需要刷新' in version_summary(state)
    state['client_entrances']['mcp']['app_version'] = '1.0.2'
    assert '仍有旧接口请求' in version_summary(state)


def test_update_dialog_does_not_stop_backend_with_unsaved_editor(tmp_path, monkeypatch):
    from PySide6.QtWidgets import QApplication, QWidget, QDialog, QLabel
    from management.gui_update import UpdateDialog
    app = QApplication.instance() or QApplication([])
    parent = QWidget()
    calls = []
    parent.data_dir = tmp_path
    parent.review_pending = False
    parent.bridge = SimpleNamespace(callbacks={}, uncertain_writes={},
        query=lambda name, done, failed: done({'service_contract': {'app_version': __version__}}),
        prepare_update=lambda *args: calls.append('stop'))
    dialog = UpdateDialog(parent)
    assert dialog.windowTitle() == '版本与更新'
    instructions = '\n'.join(label.text() for label in dialog.findChildren(QLabel))
    assert '安装时核对原数据位置' in instructions
    assert '从更新后的快捷方式启动' in instructions
    assert '请运行新版安装包' not in instructions
    editor = QDialog(parent)
    editor.show()
    try:
        app.processEvents()
        dialog.prepare_update()
        assert calls == []
        assert '保存并关闭' in dialog.status.text()
        editor.close()
        parent.bridge.uncertain_writes = {'pending': {}}
        dialog.prepare_update()
        assert calls == []
        assert '回执' in dialog.status.text()
    finally:
        editor.close()
        dialog.close()
        parent.close()


@pytest.mark.parametrize('page_name', ['tasks_page', 'today_page'])
@pytest.mark.parametrize('state_name', ['draft', 'unresolved'])
def test_update_checks_main_page_work_before_stopping_backend(tmp_path, page_name, state_name):
    from PySide6.QtWidgets import QApplication, QWidget, QLineEdit
    from management.gui_update import UpdateDialog
    app = QApplication.instance() or QApplication([])
    parent = QWidget(); parent.data_dir = tmp_path; parent.review_pending = False
    calls, paused = [], []
    parent.poll = SimpleNamespace(stop=lambda: paused.append('poll'))
    parent.codex_connection = SimpleNamespace(timer=SimpleNamespace(stop=lambda: paused.append('connection')))
    parent.bridge = SimpleNamespace(callbacks={}, uncertain_writes={},
        query=lambda name, done, failed: done({'service_contract': {'app_version': __version__}}),
        prepare_update=lambda *args: calls.append('stop'))
    field = QLineEdit('Synthetic unsaved task' if state_name == 'draft' else '', parent)
    unresolved = [state_name == 'unresolved']
    setattr(parent, page_name, SimpleNamespace(quick_input=field, pending_writes=lambda: unresolved[0]))
    dialog = UpdateDialog(parent)
    try:
        dialog.prepare_update()
        assert not calls and not paused and not dialog.preparing
        assert field.text() == ('Synthetic unsaved task' if state_name == 'draft' else '')
        field.clear(); unresolved[0] = False
        dialog.prepare_update()
        assert calls == ['stop']
    finally:
        dialog.preparing = False; dialog.close(); dialog.deleteLater()
        parent.close(); parent.deleteLater(); app.processEvents()


@pytest.mark.parametrize('theme,font_size',[('light',13),('dark',20)])
def test_version_dialog_wraps_long_paths_and_keeps_actions_reachable(tmp_path,theme,font_size):
    import os
    from PySide6.QtGui import QFontDatabase
    from PySide6.QtWidgets import QApplication,QWidget,QLabel
    from management.gui_update import UpdateDialog
    from management.gui_theme import apply_appearance,current_appearance
    from visual_style_fixture import set_visual_style,visual_style
    app=QApplication.instance() or QApplication([]);previous=current_appearance();profile=visual_style()
    if app.platformName()=='offscreen' and os.name=='nt':
        for name in ('msyh.ttc','msyhbd.ttc'):
            font_path=Path(os.environ.get('WINDIR','C:/Windows'))/'Fonts'/name
            if font_path.is_file():QFontDatabase.addApplicationFont(str(font_path))
    parent=QWidget();parent.data_dir=tmp_path/('long_local_profile_name_'*4)
    calls=[];parent.bridge=SimpleNamespace(query=lambda name,done,failed:done({'service_contract':{'app_version':__version__,'channel':'stable'}}),prepare_update=lambda *_:calls.append('stop'))
    dialog=None
    try:
        set_visual_style('glass');apply_appearance(app,{'theme':theme,'font_size':font_size})
        dialog=UpdateDialog(parent);dialog.resize(560,610);dialog.show()
        for _ in range(5):app.processEvents()
        assert dialog.width()<=560 and dialog.height()<=610
        failures=[]
        for label in dialog.findChildren(QLabel):
            if label.isVisibleTo(dialog) and label.text().strip():
                needed=label.heightForWidth(label.width()) if label.wordWrap() else label.sizeHint().height()
                if label.height()+1<needed:failures.append((label.text(),label.height(),needed))
        assert not failures,failures
        assert dialog.location.document().size().height()<=dialog.location.viewport().height()+1
        block=dialog.location.document().begin()
        while block.isValid():
            text_layout=block.layout()
            for line in range(text_layout.lineCount()):
                assert text_layout.lineAt(line).naturalTextWidth()<=dialog.location.viewport().width()+1
            block=block.next()
        dialog.location.selectAll()
        assert dialog.location.textCursor().selectedText().replace('\u2029','\n')==dialog.location.text()
        for button in (dialog.prepare,dialog.refresh,dialog.cancel):
            assert not button.visibleRegion().isEmpty()
        report=os.environ.get('PERSONAL_MANAGEMENT_CHECK_REPORT_DIR')
        if report:assert dialog.grab().save(str(Path(report)/f'text-version-{theme}.png'))
        dialog.content_scroll.verticalScrollBar().setValue(dialog.content_scroll.verticalScrollBar().maximum())
        app.processEvents()
        for button in (dialog.prepare,dialog.refresh,dialog.cancel):assert not button.visibleRegion().isEmpty()
        assert dialog.content_scroll.horizontalScrollBar().maximum()==0
        assert not calls
    finally:
        if dialog:dialog.close();dialog.deleteLater()
        parent.close();parent.deleteLater();set_visual_style(profile);apply_appearance(app,previous);app.processEvents()
