"""Installed-package contracts with disposable homes; no native model sends."""
import asyncio
import errno
import hashlib
import json
import os
from pathlib import Path
import shutil
import sys
from types import SimpleNamespace
from unittest.mock import MagicMock
import urllib.request

import pytest
from cairn import workspace_host as host
from test_workspace_host_stage2 import bundle


def test_release_assembly_contains_only_present_hash_matching_payloads():
    assembly = json.loads((host.BUNDLE/'assembly-v1.json').read_bytes())
    assert len(assembly['files']) == 156 and len(assembly['support']) == 12
    for section in ('files', 'support'):
        for entry in assembly[section].values():
            path = Path(entry['path'])
            assert not path.is_absolute() and '..' not in path.parts
            raw = (host.BUNDLE/path).read_bytes()
            assert entry['bytes'] == len(raw)
            assert entry['sha256'] == hashlib.sha256(raw).hexdigest()


def test_changed_payload_has_typed_private_diagnostic(tmp_path):
    root = bundle(tmp_path)
    (root/'preview/dependency.py').write_bytes(b'PRIVATE changed contents')
    result = host.check_install(bundle=root, home=tmp_path, mode='everyday')
    assert result['reason'] == 'workspace_changed'
    assert 'PRIVATE' not in json.dumps(result) and str(tmp_path) not in json.dumps(result)
    assert not (tmp_path/'.cairn-everyday').exists()


@pytest.mark.parametrize('mode', ['typo', 'strict'])
def test_missing_or_invalid_mode_settings_are_not_called_damaged_install(tmp_path, mode):
    assert host.check_install(bundle=bundle(tmp_path), home=tmp_path, mode=mode)['reason'] == 'workspace_settings'


def test_cache_names_ignore_external_python_cache_prefix(tmp_path, monkeypatch):
    root = bundle(tmp_path); cache = root/'preview/__pycache__'; cache.mkdir()
    (cache/('dependency.'+sys.implementation.cache_tag+'.pyc')).write_bytes(b'ignored')
    (cache/'dependency.cpython-313t.pyc').write_bytes(b'ignored')
    monkeypatch.setattr(sys, 'pycache_prefix', str(tmp_path/'external-cache'))
    assert host.Loader(root).load('dependency').VALUE == 'bundled'


def test_doctor_releases_backend_owner(monkeypatch):
    close = MagicMock()
    monkeypatch.setattr(host, 'construct', lambda *args, **kwargs: (None, SimpleNamespace(close_owner=close), b''))
    assert host.check_install()['state'] == 'AVAILABLE'
    close.assert_called_once()


def test_fallback_status_http_and_controls_share_reason(monkeypatch):
    from fastapi import FastAPI
    def fail(*args, **kwargs): raise PermissionError('PRIVATE secret path')
    monkeypatch.setattr(host, 'construct', fail)
    app = FastAPI()
    adapter = host.register(app, 'http://127.0.0.1:7331')
    value = host.status(adapter, 'http://127.0.0.1:7331')
    assert value['reason'] == 'workspace_access' and adapter.controller is None
    endpoint = next(r.endpoint for r in app.routes if r.path == '/api/ade/{path:path}')
    response = asyncio.run(endpoint('status'))
    assert response.status_code == 503 and json.loads(response.body)['detail'] == value['detail']
    endpoint = next(r.endpoint for r in app.routes if r.path == '/garden/ade-controls.mjs')
    script = asyncio.run(endpoint()).body.decode()
    assert value['detail'] in script and 'PRIVATE' not in script


def test_windows_reserved_port_uses_ephemeral_but_other_errors_raise(monkeypatch):
    probe = MagicMock(); probe.__enter__.return_value = probe
    error = OSError(errno.EACCES, 'reserved'); error.winerror = 10013
    probe.bind.side_effect = error
    monkeypatch.setattr(host.socket, 'socket', lambda *args: probe)
    monkeypatch.setattr(host, 'os', SimpleNamespace(name='nt'))
    assert host.preferred_workspace_port() == 0
    probe.bind.side_effect = OSError(errno.EIO, 'synthetic')
    with pytest.raises(OSError): host.preferred_workspace_port()


def test_benign_extras_only_for_regular_files_and_listed_python(tmp_path):
    root = bundle(tmp_path)
    cache = root/'preview/__pycache__'; cache.mkdir()
    foreign = 'cpython-999' if sys.implementation.cache_tag != 'cpython-999' else 'cpython-998'
    (cache/f'dependency.{foreign}.opt-2.pyc').write_bytes(b'ignored')
    for name in ('.DS_Store', 'Thumbs.db', 'desktop.ini'): (root/name).write_bytes(b'ignored')
    assert host.Loader(root).load('dependency').VALUE == 'bundled'
    for name in ('preview/json.py', 'preview/extra.mjs', 'preview/__pycache__/unlisted.'+foreign+'.pyc',
                 'preview/dependency.pyc'):
        path = root/name; path.write_bytes(b'unlisted')
        with pytest.raises(ValueError): host.Loader(root)
        path.unlink()
    injected = root/'preview/json'; injected.mkdir(); (injected/'__init__.py').write_bytes(b'unlisted')
    with pytest.raises(ValueError): host.Loader(root)


def test_cache_shaped_directory_and_hardlinked_ignored_file_are_refused(tmp_path):
    root = bundle(tmp_path)
    cache = root/'preview/__pycache__'; cache.mkdir()
    path = cache/'dependency.cpython-999.pyc'; path.mkdir()
    with pytest.raises(ValueError): host.Loader(root)
    path.rmdir()
    extra = root/'desktop.ini'; extra.write_bytes(b'ignored'); os.link(extra, tmp_path/'link')
    with pytest.raises(ValueError): host.Loader(root)


def test_read_and_strict_enrollment_stay_single_link(tmp_path):
    path = tmp_path/'record'; path.write_bytes(b'{}'); os.link(path, tmp_path/'alias')
    with pytest.raises(host.WorkspaceError) as caught: host.read(path)
    assert caught.value.reason == 'workspace_linked'
    (tmp_path/'.cairn').mkdir(); os.link(path, tmp_path/'.cairn/workspace-strict.json')
    with pytest.raises(host.WorkspaceError): host.construct('http://127.0.0.1:7331', home=tmp_path, mode='strict')


def test_hardlinked_real_bundle_starts_serves_module_and_stops(tmp_path):
    cache = tmp_path/'cache'
    shutil.copytree(host.BUNDLE, cache)
    root = tmp_path/'package'; root.mkdir()
    manifest = json.loads((host.BUNDLE/'workspace-manifest.json').read_bytes())
    for name in [*manifest['files'], 'workspace-manifest.json']:
        target = root/name; target.parent.mkdir(parents=True, exist_ok=True)
        os.link(cache/name, target)
        assert (cache/name).stat().st_nlink == target.stat().st_nlink == 2
    home = tmp_path/'home'; home.mkdir(); project = tmp_path/'project'; project.mkdir()
    control, backend, _ = host.construct('http://127.0.0.1:7331', bundle=root, home=home, mode='everyday')
    backend.everyday_setup.discover = lambda: []
    controller = control.Controller(backend, 'http://127.0.0.1:7331')
    try:
        backend.everyday_setup.save({'workspace_paths': [str(project)], 'consent': {'version': 1, 'accepted': True}})
        offer = controller.preview()
        result = controller.confirm({k: offer[k] for k in ('generation', 'nonce')} | {'intent': 'quick'})
        assert result['state'] == 'RUNNING'
        url = host.status(SimpleNamespace(controller=controller), 'http://127.0.0.1:7331')['url']
        for route in ('', 'messaging-m2b.mjs'):
            with urllib.request.urlopen(url+route, timeout=5) as response: assert response.read()
        assert controller.stop()['state'] == 'STOPPED'
    finally:
        controller.stop(); backend.close_owner()


def test_bad_hardlinked_payload_still_refuses(tmp_path):
    root = bundle(tmp_path)
    path = root/'preview/dependency.py'; os.link(path, tmp_path/'alias')
    path.write_bytes(b'changed')
    with pytest.raises(ValueError, match='Bundle pin differs'): host.Loader(root)


def test_missing_saved_folder_can_be_reviewed_without_retargeting(tmp_path):
    control, backend, _ = host.construct('http://127.0.0.1:7331', home=tmp_path, mode='everyday')
    backend.everyday_setup.discover = lambda: []
    project = tmp_path/'project'; project.mkdir()
    backend.everyday_setup.save({'workspace_paths': [str(project)], 'consent': {'version': 1, 'accepted': True}})
    controller = control.Controller(backend, 'http://127.0.0.1:7331')
    project.rmdir()
    try:
        assert controller.preview()['state'] == 'PREVIEW'
        saved = backend.everyday_setup.read()
        catalog = backend.bundle_loader.load('m2d_linked').LocalCatalog(saved, tmp_path, home=tmp_path)
        assert not catalog.workspace_options()['workspaces']
        assert catalog.workspace_options()['unavailable'][0]['name'] == 'project'
        assert controller.phase == 'STOPPED' and backend.child is None
        replacement = tmp_path/'replacement'; replacement.mkdir()
        backend.everyday_setup.save({'workspace_paths': [str(replacement)], 'consent': {'version': 1, 'accepted': True}})
        assert controller.preview()['state'] == 'PREVIEW'
    finally: backend.close_owner()


def test_failed_spawn_without_child_requires_dashboard_restart(tmp_path, monkeypatch):
    control, backend, _ = host.construct('http://127.0.0.1:7331', home=tmp_path, mode='everyday')
    backend.everyday_setup.discover = lambda: []
    project = tmp_path/'project'; project.mkdir()
    backend.everyday_setup.save({'workspace_paths': [str(project)], 'consent': {'version': 1, 'accepted': True}})
    controller = control.Controller(backend, 'http://127.0.0.1:7331')
    def fail(*args, **kwargs): raise OSError('synthetic spawn failure')
    monkeypatch.setattr(backend.bundle_loader.modules['platform_api'], 'ContainedProcess', fail)
    try:
        offer = controller.preview()
        with pytest.raises(OSError): controller.confirm({k: offer[k] for k in ('generation', 'nonce')} | {'intent': 'quick'})
        assert backend.child is None and controller.phase == 'UNCLEAN'
        assert controller.stop()['state'] == 'UNCLEAN'
    finally: backend.close_owner()
