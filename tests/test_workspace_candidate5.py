"""Configured Garden origins and real bundled lifecycle; no model turns."""
import inspect
import json
import os
import signal
import subprocess
import threading
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from cairn import garden, workspace_host as host

TOKEN = '__CAIRN_WORKSPACE_GARDEN_ORIGIN_JSON__'


@pytest.mark.parametrize('configured', [
    'http://127.0.0.1:7331', 'http://127.0.0.1:7431',
    'http://localhost:7431', 'http://192.0.2.1:7431', 'https://127.0.0.1:7431',
    'http://127.0.0.1:0', 'http://127.0.0.1:65536', 'http://127.0.0.1:7431/path',
    'http://127.0.0.1:7431?port=7331', 'http://127.0.0.1:7431#fragment',
    'http://user@127.0.0.1:7431', '</script><script>throw 1</script>', None, 7431,
])
def test_origin_is_validated_once_and_shared(configured, monkeypatch, tmp_path):
    monkeypatch.setenv('USERPROFILE', str(tmp_path)); monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('CAIRN_WORKSPACE_MODE', 'everyday')
    app = FastAPI(); app.state.garden_origin = configured
    garden.register_garden(app, None, lambda: 'synthetic-origin')
    endpoint = next(r.endpoint for r in app.routes if getattr(r, 'path', '') == '/api/garden/workspace-status')
    captured = inspect.getclosurevars(endpoint).nonlocals
    allowed = configured in ('http://127.0.0.1:7331', 'http://127.0.0.1:7431')
    expected = configured if allowed else None
    assert captured['garden_origin'] == expected
    adapter = captured['workspace_adapter']
    if allowed: assert adapter.controller.backend.origin == expected
    else: assert isinstance(adapter, host.Unavailable)
    # Later state changes and hostile request inputs cannot change the frozen value.
    app.state.garden_origin = 'http://127.0.0.1:8888'
    with TestClient(app, base_url='http://untrusted.invalid:9999') as client:
        response = client.get('/garden?origin=http://127.0.0.1:9999', headers={'Origin': 'https://untrusted.invalid'})
        assert response.status_code == 200
        assert TOKEN not in response.text
        assert 'const WORKSPACE_GARDEN_ORIGIN = ' + json.dumps(expected) + ';' in response.text
        result = client.get('/api/garden/workspace-status').json()
        assert result['state'] == ('STOPPED' if allowed else 'UNAVAILABLE')


def test_default_origin_is_shared_when_state_is_missing(monkeypatch, tmp_path):
    monkeypatch.setenv('USERPROFILE', str(tmp_path)); monkeypatch.setenv('HOME', str(tmp_path))
    app = FastAPI(); garden.register_garden(app, None, lambda: 'synthetic-default')
    with TestClient(app) as client:
        assert 'const WORKSPACE_GARDEN_ORIGIN = "http://127.0.0.1:7331";' in client.get('/garden').text


def test_render_workspace_checks_exact_configured_origin_and_no_port80_loop():
    start = garden.GARDEN_HTML.index('function mountWorkspaceControls() {')
    end = garden.GARDEN_HTML.index('\nasync function openNode(', start)
    snippet = garden.GARDEN_HTML[start:end]
    script = r"""
const assert=require('node:assert/strict');
const snippet=SNIPPET;
async function run(expected, actual) {
 const main={innerHTML:''};let requests=0;
 const source=snippet.replace('__CAIRN_WORKSPACE_GARDEN_ORIGIN_JSON__',JSON.stringify(expected));
 const render=new Function('$','fetch','location','esc','WORKSPACE_WHY','view',source+';return renderWorkspace;')(
   id=>id==='main'?main:null,async()=>{requests++;return {json:async()=>({state:'STOPPED'})};},
   {origin:actual},s=>String(s).replaceAll('&','&amp;').replaceAll('"','&quot;').replaceAll('<','&lt;'),{},'workspace');
 await render();return {html:main.innerHTML,requests};
}
(async()=>{
 for(const port of [7331,7431]){
  const expected='http://127.0.0.1:'+port;
  const good=await run(expected,expected);assert.equal(good.requests,1);assert.match(good.html,/id="ade-controls"/);
  for(const actual of ['http://localhost:'+port,'http://192.0.2.1:'+port,'https://127.0.0.1:'+port,'http://127.0.0.1:9999']){
   const bad=await run(expected,actual);assert.equal(bad.requests,0);assert(!bad.html.includes('ade-controls'));
   assert(bad.html.includes('href="'+expected+'/garden"'));
  }
 }
 for(const expected of [null,'http://127.0.0.1:80']){
  const bad=await run(expected,'http://127.0.0.1');assert.equal(bad.requests,0);
  assert.match(bad.html,/Workspace is unavailable/);assert(!bad.html.includes('<a '));
 }
})().catch(e=>{console.error(e);process.exitCode=1});
""".replace('SNIPPET', json.dumps(snippet), 1)
    result = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.fixture
def runtime(tmp_path):
    control, backend, _ = host.construct('http://127.0.0.1:17431', home=tmp_path, mode='everyday')
    backend.port = 0
    backend.everyday_setup.discover = lambda: []
    project = tmp_path/'project'; project.mkdir()
    backend.everyday_setup.save({'workspace_paths': [str(project)], 'consent': {'version': 1, 'accepted': True}})
    controller = control.Controller(backend, backend.origin)
    try: yield controller, backend
    finally: backend.close_owner()


def start(controller):
    offer = controller.preview()
    return controller.confirm({k: offer[k] for k in ('generation', 'nonce')})


def test_loaded_bundle_status_after_exit_during_stop(runtime):
    controller, backend = runtime; start(controller)
    child = backend.child; wait = child.wait
    exited, finish = threading.Event(), threading.Event()
    results, failures = [], []
    def paused_wait(timeout):
        code = wait(timeout)
        if timeout > 0 and code is not None:
            exited.set()
            if not finish.wait(10): raise TimeoutError('Test did not release Stop')
        return code
    def stop():
        try: results.append(controller.stop())
        except BaseException as exc: failures.append(exc)
    with patch.object(child, 'wait', side_effect=paused_wait):
        worker = threading.Thread(target=stop); worker.start()
        try:
            assert exited.wait(10)
            for _ in range(100):
                assert controller.status()['state'] == 'DRAINING'
                assert backend.child is child
        finally: finish.set(); worker.join(15)
    assert not worker.is_alive() and failures == []
    assert results[0]['state'] == 'STOPPED' and results[0]['last_stop']['state'] == 'CLEAN'
    assert backend.child is None and not backend._stopping


def test_loaded_bundle_repeated_stop_with_status_poller(runtime):
    controller, backend = runtime
    for _ in range(8):
        start(controller)
        done, polled = threading.Event(), threading.Event()
        states, failures = [], []
        def poll():
            try:
                while not done.is_set():
                    states.append(controller.status()['state']); polled.set(); done.wait(.001)
            except BaseException as exc: failures.append(exc)
        worker = threading.Thread(target=poll); worker.start()
        try:
            assert polled.wait(5)
            result = controller.stop()
        finally: done.set(); worker.join(5)
        assert not worker.is_alive() and failures == []
        assert set(states) <= {'RUNNING', 'DRAINING', 'STOPPED'}
        assert result['state'] == 'STOPPED' and result['last_stop']['state'] == 'CLEAN'
        assert result['last_stop']['child_exited'] and result['last_stop']['listener_closed']


def test_loaded_bundle_actual_crash_still_unclean(runtime):
    controller, backend = runtime; start(controller)
    os.kill(backend.child.pid, signal.SIGTERM)
    assert backend.child.wait(5) is not None
    assert controller.status()['state'] == 'UNCLEAN'
    assert backend.child is None and not backend._stopping


def test_lease_refusal_mapping_is_closed():
    control = host.Loader(host.BUNDLE).load('garden_control')
    message = 'Another workspace dashboard already owns this setup.'
    Held = type('Held', (Exception,), {})
    for exc in (ValueError(message), Held(message)):
        assert control.public_held(exc) == message + ' Exit the other Garden dashboard before starting here; closing a browser tab is not enough.'
    for exc in (RuntimeError(message), ValueError(message + ' private path'), Held('private path')):
        assert control.public_held(exc) == 'The workspace needs attention; no automatic restart was attempted.'


@pytest.mark.parametrize('port', [7331, 7431])
def test_control_boundary_stays_exact_on_configured_port(port, monkeypatch, tmp_path):
    monkeypatch.setenv('USERPROFILE', str(tmp_path)); monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('CAIRN_WORKSPACE_MODE', 'everyday')
    expected = 'http://127.0.0.1:' + str(port)
    app = FastAPI(); app.state.garden_origin = expected
    garden.register_garden(app, None, lambda: 'synthetic-boundary')
    with TestClient(app, base_url=expected, client=('127.0.0.1', 43210)) as client:
        status = client.get('/api/ade/status'); assert status.status_code == 200
        token = status.json()['csrf']
        headers = {'Origin': expected, 'X-ADE-CSRF': token, 'Content-Type': 'application/json'}
        good = client.post('/api/ade/stop', headers=headers, content='{}')
        assert good.status_code == 200 and good.json()['state'] == 'STOPPED'
        for wrong in ('http://localhost:'+str(port), 'http://127.0.0.1:9999', 'https://127.0.0.1:'+str(port), 'http://192.0.2.1:'+str(port)):
            denied = client.post('/api/ade/stop', headers={**headers, 'Origin': wrong}, content='{}')
            assert denied.status_code == 403
        for wrong in ('localhost:'+str(port), '127.0.0.1:9999', '192.0.2.1:'+str(port)):
            denied = client.post('/api/ade/stop', headers={**headers, 'Host': wrong}, content='{}')
            assert denied.status_code == 403
        denied = client.post('/api/ade/stop', headers={**headers, 'X-ADE-CSRF': 'wrong'}, content='{}')
        assert denied.status_code == 403
        assert client.get('/api/ade/status').json()['state'] == 'STOPPED'
