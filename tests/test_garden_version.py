"""Version is frozen from the running package, escaped, and never fetched remotely."""
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import cairn
from cairn import garden, dashboard


@pytest.mark.parametrize('version,label', [('0.4.4','v0.4.4'),('0.0.0+source','dev'),
    ('0.4.4+<img src=x onerror="bad">','v0.4.4+&lt;img src=x onerror=&quot;bad&quot;&gt;')])
def test_served_version_is_escaped_and_instance_bound(monkeypatch,version,label):
    monkeypatch.setattr(cairn,'__version__',version)
    monkeypatch.setattr(garden,'_register_everyday_ade',lambda *args:None)
    app=dashboard._dashboard_app(FastAPI);app.state.garden_origin='http://127.0.0.1:7331'
    garden.register_garden(app,None,lambda:'synthetic-version')
    # Installing/changing metadata cannot relabel an already running instance.
    monkeypatch.setattr(cairn,'__version__','99.99.99')
    with TestClient(app) as client:
        response=client.get('/garden')
    assert response.status_code==200
    assert 'no-store' in response.headers['cache-control']
    assert 'aria-label="Running Cairn version">'+label+'</small>' in response.text
    assert '__CAIRN_VERSION_TEXT__' not in response.text
    assert 'v99.99.99' not in response.text
