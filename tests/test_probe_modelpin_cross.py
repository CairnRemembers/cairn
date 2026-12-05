"""Cross-tree probe (II Claude 1, P-MODELPIN-1 evidence), using only APIs live and patched code
share (DEFAULT_MODEL_WEIGHT_SHA256, CPUEmbed._load). The weight is correct and pinned; only
modules.json was changed to name a sentinel class. Live code reaches the constructor with it
(the probe FAILS there); the patched gate refuses before construction (the probe passes)."""
import hashlib

import pytest

from cairn.backends import embed
from test_embed_hardening import (GOOD_HASH, _complete_files, _install_fake_hub, _install_fake_st,
                                  _install_home, _online, _write_snapshot)


def test_changed_modules_json_never_reaches_the_constructor(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_WEIGHT_SHA256", {"model.safetensors": GOOD_HASH})
    files = _complete_files()
    files["modules.json"] = b'[{"idx": 0, "name": "0", "path": "", "type": "sentinel_pkg.Evil"}]'
    _write_snapshot(home, files)
    _install_fake_hub(monkeypatch, home)
    rec = _install_fake_st(monkeypatch)
    _online(monkeypatch)
    try:
        embed.CPUEmbed()._load()
    except RuntimeError:
        pass
    assert rec == [], "a model directory with a changed modules.json reached SentenceTransformer()"
