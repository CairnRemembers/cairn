"""Synthetic Stage 2 bundle/import/origin/launcher tests; no live dashboard."""
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
import sys
import pytest
from cairn import workspace_host as host, desktop_launcher as launcher


def bundle(tmp_path):
    root=tmp_path/'bundle'; (root/'preview').mkdir(parents=True)
    sources={
        'release.json':b'{"schema":"ade-release/1","version":"1.5.0"}',
        'preview/platform_api.py':b"CLOSURE=frozenset()\nclass Facade:\n def bind_assembly(self,load): self.load=load\ndef load_verified(root,sources,pins): return Facade()\n",
        'preview/dependency.py':b"VALUE='bundled'\n",
        'preview/m2d_entry.py':b"from pathlib import Path\nclass Backend:\n def __init__(self,root,origin,**kw): self.root=root; self.origin=origin\n def lazy(self):\n  from dependency import VALUE\n  return VALUE\n",
        'garden_control.py':b"VALUE='control'\n",
        'garden-control.mjs':b"export const inert=true;",
    }
    for name,raw in sources.items():(root/name).write_bytes(raw)
    manifest={'schema':'cairn-workspace-bundle/1','files':{name:{
        'bytes':len(raw),'sha256':hashlib.sha256(raw).hexdigest()} for name,raw in sources.items()}}
    (root/'workspace-manifest.json').write_text(json.dumps(manifest))
    return root


def test_private_loader_ignores_ambient_modules_and_preserves_import_path(tmp_path,monkeypatch):
    root=bundle(tmp_path);oldpath=list(sys.path)
    ambient=SimpleNamespace(VALUE='wrong')
    monkeypatch.setitem(sys.modules,'dependency',ambient)
    _,backend,script=host.construct('http://127.0.0.1:8123',bundle=root,home=tmp_path,mode='everyday')
    assert backend.lazy()=='bundled'
    assert backend.root==tmp_path/'.cairn-everyday'
    assert not backend.root.exists() and sys.path==oldpath
    assert sys.modules['dependency'] is ambient and script.startswith(b'export')


def test_changed_bundle_and_symlink_fail_closed(tmp_path):
    root=bundle(tmp_path)
    (root/'preview/dependency.py').write_text('changed')
    with pytest.raises(ValueError):host.Loader(root)


def test_missing_payload_and_strict_never_fall_back(tmp_path):
    with pytest.raises(FileNotFoundError):
        host.construct('http://127.0.0.1:7331',bundle=tmp_path/'missing',home=tmp_path,mode='everyday')
    with pytest.raises(host.WorkspaceError):
        host.construct('http://127.0.0.1:7331',bundle=bundle(tmp_path),home=tmp_path,mode='strict')
    assert not (tmp_path/'.cairn-everyday').exists()


@pytest.mark.parametrize('value',['http://localhost:7331','https://127.0.0.1:7331',
    'http://127.0.0.1:7331/','http://127.0.0.1:7331?x','http://user@127.0.0.1:7331'])
def test_origin_is_exact(value):
    with pytest.raises(ValueError):host.origin(value)


@pytest.mark.parametrize('state',['STOPPED','STARTING','RUNNING','UNCLEAN'])
def test_status_comes_from_mounted_controller(state):
    backend=SimpleNamespace(origin='http://127.0.0.1:8123')
    value={'state':state,'boot':'boot','child':{'boot':'boot','state':state,'workspace_url':'http://127.0.0.1:54321'}}
    adapter=SimpleNamespace(controller=SimpleNamespace(backend=backend,status=lambda:value))
    result=host.status(adapter,backend.origin)
    assert result['state']==state
    assert ('url' in result)==(state=='RUNNING')
    if state=='RUNNING':
        assert result['url'] == result['workspace_url'] == 'http://127.0.0.1:54321/'
        value['child']['boot']='wrong'
        assert host.status(adapter,backend.origin)['state']=='UNAVAILABLE'


def test_launcher_requires_python_exe(tmp_path):
    for name in ['python.exe','pythonw.exe','py.exe']:
        p=tmp_path/name;p.write_bytes(b'inert')
        if name=='python.exe':assert launcher.python_executable(p)==p
        else:
            with pytest.raises(ValueError):launcher.python_executable(p)


def test_readiness_rejects_unverified_server_without_starting_anything():
    class Reply:
        status=200;url=launcher.URL
        headers=SimpleNamespace(get=lambda k:None,get_content_type=lambda:'text/html')
        def __enter__(self):return self
        def __exit__(self,*args):pass
    with patch.object(launcher.urllib.request,'build_opener',return_value=SimpleNamespace(open=lambda *a,**k:Reply())):
        with pytest.raises(ValueError):launcher.ready()


def test_launcher_source_has_hidden_exact_dashboard_argv():
    source=Path(launcher.__file__).read_text()
    assert "'-X','utf8','-B','-m','cairn','dashboard','--no-browser'" in source
    assert 'creationflags=subprocess.CREATE_NO_WINDOW' in source
    assert "'--app='+URL" in source
    assert "'Local\\\\CairnDesktopAppLauncher'" in source


def test_bundle_rejects_unlisted_files(tmp_path):
    root=bundle(tmp_path);(root/'unexpected.py').write_text('raise RuntimeError')
    with pytest.raises(ValueError):host.Loader(root)


def test_bundle_rejects_reparse_attribute(tmp_path,monkeypatch):
    root=bundle(tmp_path);target=root/'release.json';original=Path.lstat
    monkeypatch.setattr(Path,'lstat',lambda path,*a,**k:
        SimpleNamespace(st_mode=0, st_file_attributes=0x400) if path==target else original(path,*a,**k))
    with pytest.raises(ValueError):host.Loader(root)


def test_hidden_launcher_argv_gate_and_cleanup(tmp_path,monkeypatch):
    from unittest.mock import MagicMock
    kernel=SimpleNamespace(CreateMutexW=MagicMock(return_value=7),CloseHandle=MagicMock())
    monkeypatch.setattr(launcher,'os',SimpleNamespace(name='nt'))
    monkeypatch.setattr(launcher.ctypes,'WinDLL',lambda *a,**k:kernel,raising=False)
    monkeypatch.setattr(launcher.ctypes,'get_last_error',lambda:0,raising=False)
    monkeypatch.setattr(launcher.subprocess,'CREATE_NO_WINDOW',0x08000000,raising=False)
    monkeypatch.setattr(launcher,'python_executable',lambda:tmp_path/'python.exe')
    monkeypatch.setattr(launcher,'browser_executable',lambda:tmp_path/'msedge.exe')
    monkeypatch.setattr(Path,'home',lambda:tmp_path)
    states=iter([False,False,True]);monkeypatch.setattr(launcher,'ready',lambda:next(states))
    monkeypatch.setattr(launcher.time,'sleep',lambda _:None)
    child=SimpleNamespace(poll=lambda:None,terminate=MagicMock(),wait=MagicMock())
    app=SimpleNamespace(pid=123,poll=MagicMock(return_value=0),wait=MagicMock())
    spawn=MagicMock(side_effect=[child,app]);monkeypatch.setattr(launcher.subprocess,'Popen',spawn)
    launcher.launch()
    first,second=spawn.call_args_list
    assert first.args[0][1:]==['-X','utf8','-B','-m','cairn','dashboard','--no-browser']
    assert first.kwargs['creationflags']==second.kwargs['creationflags']==0x08000000
    assert '--app='+launcher.URL in second.args[0]
    app.wait.assert_called_once();kernel.CloseHandle.assert_called_once_with(7)
    child.terminate.assert_not_called()


def test_duplicate_launcher_gate_does_not_spawn(monkeypatch):
    from unittest.mock import MagicMock
    kernel=SimpleNamespace(CreateMutexW=MagicMock(return_value=7),CloseHandle=MagicMock())
    monkeypatch.setattr(launcher,'os',SimpleNamespace(name='nt'))
    monkeypatch.setattr(launcher.ctypes,'WinDLL',lambda *a,**k:kernel,raising=False)
    monkeypatch.setattr(launcher.ctypes,'get_last_error',lambda:183,raising=False)
    spawn=MagicMock();monkeypatch.setattr(launcher.subprocess,'Popen',spawn)
    launcher.launch()
    spawn.assert_not_called();kernel.CloseHandle.assert_called_once_with(7)


def test_installer_bytecode_is_ignored_but_unlisted_code_is_rejected(tmp_path):
    import importlib.util
    import py_compile
    root = bundle(tmp_path)
    source = root/'preview/dependency.py'
    cache = Path(importlib.util.cache_from_source(str(source)))
    # Model a stale pip cache: executing it would return the wrong value.
    source.write_text("VALUE='untrusted bytecode'\n")
    py_compile.compile(str(source), cfile=str(cache), doraise=True)
    source.write_bytes(b"VALUE='bundled'\n")
    assert host.Loader(root).load('dependency').VALUE == 'bundled'
    unexpected = cache.with_name('unlisted.' + sys.implementation.cache_tag + '.pyc')
    unexpected.write_bytes(cache.read_bytes())
    with pytest.raises(ValueError, match='Unexpected bundle file'):
        host.Loader(root)
    unexpected.unlink()
    source.write_text("VALUE='tampered source'\n")
    with pytest.raises(ValueError, match='Bundle pin differs'):
        host.Loader(root)
