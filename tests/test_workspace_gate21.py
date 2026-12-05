"""Gate 2.1: only mocked shortcut effects and disposable loopback services."""
import base64
import errno
import os
from pathlib import Path
import socket
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from cairn import desktop_launcher as launcher, workspace_host as host


def test_shortcut_uses_known_desktop_and_packaged_icon_without_execution(tmp_path, monkeypatch):
    assets=tmp_path/"assets with spaces"; assets.mkdir()
    for name in ("desktop-launcher.vbs","cairn-app.ico"):(assets/name).write_bytes(b"fixture")
    runtime=tmp_path/"Python with spaces"/"python.exe";runtime.parent.mkdir();runtime.write_bytes(b"fixture")
    monkeypatch.setattr(launcher,'ASSETS',assets)
    monkeypatch.setattr(launcher,'python_executable',lambda:runtime)
    monkeypatch.setattr(launcher,'os',SimpleNamespace(name='nt',environ={'WINDIR':str(tmp_path/'Windows')}))
    monkeypatch.setattr(launcher.subprocess,'CREATE_NO_WINDOW',0x08000000,raising=False)
    run=MagicMock(return_value=SimpleNamespace(stdout=str(tmp_path/'Redirected Desktop'/'Cairn.lnk')+'\n'))
    monkeypatch.setattr(launcher.subprocess,'run',run)
    result=launcher.install_shortcut()
    assert result==str(tmp_path/'Redirected Desktop'/'Cairn.lnk')
    argv=run.call_args.args[0];kw=run.call_args.kwargs
    script=base64.b64decode(argv[-1]).decode('utf-16-le')
    assert "[Environment]::GetFolderPath('Desktop')" in script
    assert "CreateShortcut($destination)" in script and "'Cairn.lnk'" in script
    assert "System32\\wscript.exe" in script
    assert "$link.IconLocation = $env:CAIRN_SHORTCUT_ICON + ',0'" in script
    assert "$env:CAIRN_SHORTCUT_SHIM" in script and "$env:CAIRN_SHORTCUT_RUNTIME" in script
    assert kw['env']['CAIRN_SHORTCUT_RUNTIME']==str(runtime)
    assert kw['env']['CAIRN_SHORTCUT_ICON']==str(assets/'cairn-app.ico')
    assert kw['env']['CAIRN_SHORTCUT_SHIM']==str(assets/'desktop-launcher.vbs')
    assert kw['creationflags']==0x08000000 and kw['check'] is True
    assert str(tmp_path) not in script
    assert 'pip' not in script and 'torch' not in script
    assert not (tmp_path/'Redirected Desktop').exists()
    run.assert_called_once()


def test_install_shortcut_flag_never_launches_browser(monkeypatch, capsys):
    install=MagicMock(return_value='synthetic/Cairn.lnk'); launch=MagicMock()
    monkeypatch.setattr(launcher,'install_shortcut',install)
    monkeypatch.setattr(launcher,'launch',launch)
    assert launcher.main(['--install-shortcut'])==0
    install.assert_called_once_with();launch.assert_not_called()
    assert 'synthetic/Cairn.lnk' in capsys.readouterr().out


def test_missing_shortcut_assets_do_not_spawn(tmp_path, monkeypatch):
    monkeypatch.setattr(launcher,'ASSETS',tmp_path)
    monkeypatch.setattr(launcher,'python_executable',lambda:tmp_path/'python.exe')
    monkeypatch.setattr(launcher,'os',SimpleNamespace(name='nt'))
    run=MagicMock();monkeypatch.setattr(launcher.subprocess,'run',run)
    with pytest.raises(FileNotFoundError):launcher.install_shortcut()
    run.assert_not_called()


def test_powershell_shortcut_only_branch_exits_before_dependencies():
    source=(Path(launcher.__file__).parents[1]/'install.ps1').read_text(encoding='utf-8')
    branch=source[source.index('if ($DesktopShortcut)'):source.index('# 2. PyTorch')]
    assert '-m cairn.desktop_launcher --install-shortcut' in branch
    assert 'exit $LASTEXITCODE' in branch
    assert 'pip' not in branch and 'import torch' not in branch
    assert source.index('exit $LASTEXITCODE')<source.index('import torch')


def test_browser_process_receives_local_profile_and_no_sync_flags(tmp_path, monkeypatch):
    kernel=SimpleNamespace(CreateMutexW=MagicMock(return_value=7),CloseHandle=MagicMock())
    monkeypatch.setattr(launcher,'os',SimpleNamespace(name='nt'))
    monkeypatch.setattr(launcher.ctypes,'WinDLL',lambda *a,**k:kernel,raising=False)
    monkeypatch.setattr(launcher.ctypes,'get_last_error',lambda:0,raising=False)
    monkeypatch.setattr(launcher.subprocess,'CREATE_NO_WINDOW',0x08000000,raising=False)
    monkeypatch.setattr(launcher,'python_executable',lambda:tmp_path/'python.exe')
    monkeypatch.setattr(launcher,'browser_executable',lambda:tmp_path/'msedge.exe')
    monkeypatch.setattr(launcher,'ready',lambda:True)
    monkeypatch.setattr(Path,'home',lambda:tmp_path)
    process=SimpleNamespace(pid=123, poll=MagicMock(return_value=0), wait=MagicMock());spawn=MagicMock(return_value=process)
    monkeypatch.setattr(launcher.subprocess,'Popen',spawn)
    launcher.launch()
    argv=spawn.call_args.args[0]
    for flag in ('--no-first-run','--no-default-browser-check','--disable-sync','--disable-features=msImplicitSignIn'):
        assert argv.count(flag)==1
    assert '--user-data-dir='+str(tmp_path/'.cairn/app-browser') in argv
    assert '--app='+launcher.URL in argv
    spawn.assert_called_once();process.wait.assert_called_once();kernel.CloseHandle.assert_called_once_with(7)


def test_preferred_port_when_free_and_ephemeral_when_occupied(monkeypatch):
    with socket.socket() as occupied:
        occupied.bind(('127.0.0.1',0));port=occupied.getsockname()[1]
        monkeypatch.setattr(host,'DEFAULT_WORKSPACE_PORT',port)
        assert host.preferred_workspace_port()==0
        occupied.listen()
        assert host.preferred_workspace_port()==0
    assert host.preferred_workspace_port()==port


def test_unexpected_socket_failure_does_not_masquerade_as_busy(monkeypatch):
    probe=MagicMock();probe.__enter__.return_value=probe
    probe.bind.side_effect=OSError(errno.EIO,'synthetic I/O failure')
    monkeypatch.setattr(host.socket,'socket',lambda *a:probe)
    with pytest.raises(OSError,match='synthetic'):host.preferred_workspace_port()


def test_port_selection_is_lazy_and_repeated_on_each_start(tmp_path, monkeypatch):
    chooser=MagicMock(side_effect=[0,host.DEFAULT_WORKSPACE_PORT])
    monkeypatch.setattr(host,'preferred_workspace_port',chooser)
    class Backend:
        def __init__(self, directory, origin, *, workspace_port):self.port=workspace_port;self.child=None
        def start(self, preview):return self.port
    backend=host.hosted_backend(Backend,tmp_path,'http://127.0.0.1:7331')
    assert backend.port==56306;chooser.assert_not_called()
    assert backend.start({})==0
    assert backend.start({})==56306
    assert chooser.call_count==2


def test_real_backend_reuses_free_preferred_port_across_clean_starts(tmp_path, monkeypatch):
    with socket.socket() as probe:
        probe.bind(('127.0.0.1',0));port=probe.getsockname()[1]
    monkeypatch.setattr(host,'DEFAULT_WORKSPACE_PORT',port)
    origin='http://127.0.0.1:7331'
    control,backend,_=host.construct(origin,home=tmp_path,mode='everyday')
    backend.everyday_setup.discover=lambda:[]
    project=tmp_path/'project';project.mkdir()
    controller=control.Controller(backend,origin)
    try:
        backend.everyday_setup.save({'workspace_paths':[str(project)],'consent':{'version':1,'accepted':True}})
        for _ in range(2):
            offer=controller.preview()
            result=controller.confirm({k:offer[k] for k in ('generation','nonce')}|{'intent':'quick'})
            assert result['state']=='RUNNING'
            assert result['child']['workspace_url']=='http://127.0.0.1:'+str(port)
            assert controller.stop()['state']=='STOPPED'
        with socket.socket() as occupied:
            if os.name != 'nt':
                occupied.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            occupied.bind(('127.0.0.1',port));occupied.listen()
            offer=controller.preview()
            result=controller.confirm({k:offer[k] for k in ('generation','nonce')}|{'intent':'quick'})
            assert result['state']=='RUNNING'
            assert backend.port!=port and backend.port>0
            assert controller.stop()['state']=='STOPPED'
    finally:
        controller.stop();backend.close_owner()
