"""Real packaged payload, disposable home/project, no model sends."""
import hashlib
import json
import sys
import urllib.request
from types import SimpleNamespace
from cairn import workspace_host as host


def test_real_bundle_start_http_stop_restart(tmp_path):
    origin = 'http://127.0.0.1:7331'
    control, backend, script = host.construct(origin, home=tmp_path, mode='everyday')
    assert not (tmp_path/'.cairn-everyday').exists()
    backend.everyday_setup.discover = lambda: []
    project = tmp_path/'project'; project.mkdir()
    controller = control.Controller(backend, origin)
    try:
        backend.everyday_setup.save({'workspace_paths':[str(project)], 'consent':{'version':1,'accepted':True}})
        for _ in range(2):
            offer = controller.preview()
            result = controller.confirm({k:offer[k] for k in ('generation','nonce')} | {'intent':'quick'})
            assert result['state']=='RUNNING'
            verified = host.status(SimpleNamespace(controller=controller),origin)
            assert verified['state']=='RUNNING'
            with urllib.request.urlopen(verified['url'] + '/') as response:
                assert "frame-ancestors " + origin in response.headers['Content-Security-Policy']
                assert response.read()
            with urllib.request.urlopen(verified['url']+'/api/messages') as response:
                assert json.load(response)['everyday']['schema']=='ade-everyday-ui/3'
            assert controller.stop()['state']=='STOPPED'
    finally:
        controller.stop(); backend.close_owner()
    assert backend.lease is None


def test_bundle_inventory_and_garden_snippet():
    loader = host.Loader(host.BUNDLE)
    assert loader.sources['release.json'] == b'{"schema":"ade-release/1","version":"1.5.0"}\n'
    for name in loader.sources:
        assert not any(x in name for x in ('_seats/','outputs/','__pycache__/','fixture','FREEZE','INSTALL-MANIFEST'))
    from cairn import garden
    from pathlib import Path
    text = Path(garden.__file__).read_text(encoding='utf-8')
    start = text.index('function mountWorkspaceControls() {')
    end = text.index('\nasync function openNode(',start)
    assert hashlib.sha256(text[start:end].encode()).hexdigest() == '81836512e140715005688d160265a63ce97b83cedbe0f41981e8118ec8a7ea1b'
    assert "location.origin !== 'http://127.0.0.1:7331'" in text[start:end]
