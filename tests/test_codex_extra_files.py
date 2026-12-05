"""Portable model-cache probes; machine-specific installed-loader diagnostics are excluded."""
from cairn.backends import embed
from test_embed_hardening import _ready, _complete_files


def test_unpinned_adapter_config_refused_before_constructor(tmp_path, monkeypatch):
    files = _complete_files()
    files['adapter_config.json'] = b'{"base_model_name_or_path":"untrusted-local-base","peft_type":"LORA"}'
    snap, calls = _ready(tmp_path, monkeypatch, files)
    try:
        embed.CPUEmbed()._load()
    except RuntimeError:
        pass
    assert calls == [], 'Unpinned adapter_config.json reached the model constructor'
