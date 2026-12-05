"""Dashboard launch advertises the same loopback origin as its server."""
from unittest.mock import Mock

import pytest


@pytest.mark.parametrize('port', [7331, 17331])
def test_run_dashboard_opens_and_prints_loopback_origin(tmp_path, monkeypatch, capsys, port):
    from cairn import dashboard, garden, pending, vault
    import uvicorn
    import webbrowser

    monkeypatch.setenv('HOME', str(tmp_path))
    monkeypatch.setenv('USERPROFILE', str(tmp_path))
    monkeypatch.setattr(vault, 'Vault', Mock())
    monkeypatch.setattr(pending, 'sweep_stale', lambda _hours: 0)
    monkeypatch.setattr(garden, 'register_garden', Mock())
    monkeypatch.setattr(dashboard.time, 'sleep', lambda _seconds: None)

    class ImmediateThread:
        def __init__(self, *, target, daemon):
            self.target = target
            assert daemon

        def start(self):
            self.target()

    monkeypatch.setattr(dashboard.threading, 'Thread', ImmediateThread)
    opened = Mock()
    monkeypatch.setattr(webbrowser, 'open', opened)
    server = Mock()
    server_factory = Mock(return_value=server)
    monkeypatch.setattr(uvicorn, 'Server', server_factory)

    dashboard.run_dashboard(port=port, open_browser=True)

    expected = f'http://127.0.0.1:{port}'
    opened.assert_called_once_with(expected)
    assert capsys.readouterr().out.strip() == f'cairn dashboard → {expected}'
    config = server_factory.call_args.args[0]
    assert config.host == '127.0.0.1' and config.port == port
    assert config.app.state.garden_origin == expected
    server.run.assert_called_once_with()
