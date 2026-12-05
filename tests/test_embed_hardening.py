"""
Regression tests for the HuggingFace supply-chain hardening in
cairn/backends/embed.py (commit #2 on fix/cpu-torch-install).

Hermetic — no network, no real model download:
  • a fake ``huggingface_hub`` exposing ONLY ``hf_hub_download`` (no
    ``snapshot_download`` / ``allow_patterns``) emulates the oldest hub the
    ``sentence-transformers>=2.2.0`` floor can inherit;
  • a fake ``sentence_transformers`` whose constructor RAISES on a ``revision=``
    kwarg emulates the 2.2.0 floor's constructor;
  • the HF cache root is redirected to a temp dir via ``os.path.expanduser``.

Covers Codex's required regressions: partial-snapshot recovery, constructor
without a ``revision`` keyword, custom-model constructor preservation, complete
pinned-snapshot offline load, and the old-hub shim — plus corrupted-weight and
offline-missing guards.
"""
import os
import sys
import types
import hashlib
import shutil

import pytest

from cairn.backends import embed


MODEL_FOLDER = "models--sentence-transformers--all-MiniLM-L6-v2"
REV = embed.DEFAULT_MODEL_REVISION
GOOD_WEIGHT = b"PINNED-GOOD-WEIGHTS-v1"
GOOD_HASH = hashlib.sha256(GOOD_WEIGHT).hexdigest()


def _write_snapshot(home, files):
    """Create <home>/.cache/huggingface/hub/<folder>/snapshots/<REV>/ populated
    with ``files`` (rel_path -> bytes). Returns the snapshot dir."""
    snap = os.path.join(str(home), ".cache", "huggingface", "hub",
                        MODEL_FOLDER, "snapshots", REV)
    for rel, data in files.items():
        p = os.path.join(snap, *rel.split("/"))
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "wb") as fh:
            fh.write(data)
    return snap


GOOD_MODULES = (b'[{"idx": 0, "name": "0", "path": "", "type": "sentence_transformers.models.Transformer"}, '
                b'{"idx": 1, "name": "1", "path": "1_Pooling", "type": "sentence_transformers.models.Pooling"}, '
                b'{"idx": 2, "name": "2", "path": "2_Normalize", "type": "sentence_transformers.models.Normalize"}]')


def _complete_files(weight=GOOD_WEIGHT):
    files = {rel: b"{}" for rel in embed.DEFAULT_MODEL_REQUIRED_FILES}
    files["modules.json"] = GOOD_MODULES
    files["model.safetensors"] = weight
    return files


@pytest.fixture(autouse=True)
def _pin_fake_files(monkeypatch):
    """The fixtures' non-weight files are stand-ins, so pin THEIR hashes (each
    test still pins the weight itself, as before P-MODELPIN-1)."""
    monkeypatch.setattr(embed, "DEFAULT_MODEL_FILE_SHA256", {
        rel: hashlib.sha256(data).hexdigest()
        for rel, data in _complete_files().items() if rel != "model.safetensors"})


def _install_home(monkeypatch, home):
    """Redirect ~ to <home> and clear cache-root env vars so the only cache the
    code can see is the temp one."""
    home = str(home)

    def fake_expand(path):
        if path == "~":
            return home
        if path[:2] in ("~/", "~\\"):
            return os.path.join(home, path[2:])
        return path

    monkeypatch.setattr(os.path, "expanduser", fake_expand)
    monkeypatch.delenv("HF_HOME", raising=False)
    monkeypatch.delenv("HF_HUB_CACHE", raising=False)


def _install_fake_hub(monkeypatch, home, *, forbid=False, remote=None):
    """Inject a fake huggingface_hub with ONLY hf_hub_download (no
    snapshot_download / allow_patterns).

    Resolves from the temp cache. If a file is absent locally: when ``remote``
    (a fixture dir standing in for the Hub) is given, the file is materialized
    into the cache and its local path returned -- modelling a real online fetch;
    otherwise FileNotFoundError is raised -- modelling offline, or a file the Hub
    itself lacks."""
    home = str(home)
    mod = types.ModuleType("huggingface_hub")

    def hf_hub_download(repo_id=None, filename=None, revision=None, **kw):
        if forbid:
            raise AssertionError(
                "hf_hub_download must NOT be called for a custom model")
        local = os.path.join(home, ".cache", "huggingface", "hub",
                             "models--" + repo_id.replace("/", "--"),
                             "snapshots", revision, *filename.split("/"))
        if not os.path.isfile(local):
            if remote is not None:
                src = os.path.join(str(remote), *filename.split("/"))
                if os.path.isfile(src):
                    os.makedirs(os.path.dirname(local), exist_ok=True)
                    shutil.copyfile(src, local)   # "download" into the cache
                    return local
            raise FileNotFoundError(f"{filename}@{revision} not cached")
        return local

    mod.hf_hub_download = hf_hub_download
    # deliberately NO snapshot_download / allow_patterns (old-hub shim)
    monkeypatch.setitem(sys.modules, "huggingface_hub", mod)
    return mod


def _install_fake_st(monkeypatch):
    """Inject a fake sentence_transformers whose SentenceTransformer REJECTS a
    ``revision=`` kwarg (like the >=2.2.0 floor). Records constructor calls."""
    record = []
    mod = types.ModuleType("sentence_transformers")

    class SentenceTransformer:
        def __init__(self, model_name_or_path, modules=None, device=None, **kwargs):
            if "revision" in kwargs:
                raise TypeError(
                    "__init__() got an unexpected keyword argument 'revision'")
            record.append({"path": model_name_or_path, "device": device,
                           "kwargs": dict(kwargs)})
            self.model_name_or_path = model_name_or_path

        def encode(self, texts, batch_size=32, show_progress_bar=False,
                   convert_to_numpy=False):
            import numpy as np
            return np.zeros((len(texts), embed.DIM), dtype="float32")

    mod.SentenceTransformer = SentenceTransformer
    monkeypatch.setitem(sys.modules, "sentence_transformers", mod)
    return record


def _install_fake_torch(monkeypatch, cuda=False):
    mod = types.ModuleType("torch")

    class _cuda:
        @staticmethod
        def is_available():
            return cuda

    mod.cuda = _cuda
    monkeypatch.setitem(sys.modules, "torch", mod)
    return mod


def _online(monkeypatch):
    monkeypatch.delenv("HF_HUB_OFFLINE", raising=False)
    monkeypatch.delenv("TRANSFORMERS_OFFLINE", raising=False)


def _offline(monkeypatch):
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")


# ── completeness / air-gap gate ─────────────────────────────────────────────

def test_complete_snapshot_is_cached(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    _write_snapshot(home, _complete_files())
    assert embed._hf_model_cached(
        embed.DEFAULT_MODEL, revision=REV,
        required_files=embed.DEFAULT_MODEL_REQUIRED_FILES)


def test_partial_snapshot_not_cached_stays_online(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    files = _complete_files()
    del files["tokenizer.json"]          # interrupted first download
    _write_snapshot(home, files)
    # incomplete snapshot must NOT count as cached -> air-gap stays online
    assert not embed._hf_model_cached(
        embed.DEFAULT_MODEL, revision=REV,
        required_files=embed.DEFAULT_MODEL_REQUIRED_FILES)


def test_partial_snapshot_recovers_when_online(tmp_path, monkeypatch):
    # Start with a genuinely PARTIAL local snapshot (one required file missing),
    # let an online Hub materialize the missing file from a separate remote
    # fixture, then confirm the snapshot recovers to complete + verified.
    home = tmp_path / "home"
    remote = tmp_path / "remote"                 # stands in for the Hub's copy
    _install_home(monkeypatch, home)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_WEIGHT_SHA256",
                        {"model.safetensors": GOOD_HASH})

    # the Hub (remote) holds the COMPLETE required set
    for rel, data in _complete_files().items():
        rp = os.path.join(str(remote), *rel.split("/"))
        os.makedirs(os.path.dirname(rp), exist_ok=True)
        with open(rp, "wb") as fh:
            fh.write(data)

    # the local cache starts PARTIAL: everything EXCEPT tokenizer.json
    partial = _complete_files()
    del partial["tokenizer.json"]
    snap = _write_snapshot(home, partial)
    missing = os.path.join(snap, "tokenizer.json")
    assert not os.path.exists(missing)                              # precondition: absent
    assert not embed._hf_model_cached(                             # partial => NOT cached
        embed.DEFAULT_MODEL, revision=REV,
        required_files=embed.DEFAULT_MODEL_REQUIRED_FILES)

    _install_fake_hub(monkeypatch, home, remote=remote)           # online Hub can fetch
    _online(monkeypatch)

    local = embed._verify_default_model_or_raise(embed.DEFAULT_MODEL)

    assert local is not None                                       # (1) verification succeeds
    assert os.path.isfile(missing)                                 # (2) missing file now present
    assert embed._hf_model_cached(                                 # (3) now complete/cached
        embed.DEFAULT_MODEL, revision=REV,
        required_files=embed.DEFAULT_MODEL_REQUIRED_FILES)
    assert os.path.normcase(local) == os.path.normcase(snap)       # (4) returned = pinned snapshot


# ── constructor compatibility (no revision= kwarg) ──────────────────────────

def test_constructor_no_revision_kwarg_cpu(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_WEIGHT_SHA256",
                        {"model.safetensors": GOOD_HASH})
    snap = _write_snapshot(home, _complete_files())
    _install_fake_hub(monkeypatch, home)
    rec = _install_fake_st(monkeypatch)
    _online(monkeypatch)
    embed.CPUEmbed()._load()
    assert rec, "SentenceTransformer was not constructed"
    call = rec[-1]
    assert "revision" not in call["kwargs"]                      # never pass revision=
    assert os.path.normcase(call["path"]) == os.path.normcase(snap)  # from local dir


def test_constructor_no_revision_kwarg_gpu(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_WEIGHT_SHA256",
                        {"model.safetensors": GOOD_HASH})
    snap = _write_snapshot(home, _complete_files())
    _install_fake_hub(monkeypatch, home)
    rec = _install_fake_st(monkeypatch)
    _install_fake_torch(monkeypatch, cuda=False)
    _online(monkeypatch)
    embed.GPUEmbed()._load()
    call = rec[-1]
    assert "revision" not in call["kwargs"]
    assert call["device"] == "cpu"
    assert os.path.normcase(call["path"]) == os.path.normcase(snap)


# ── custom-model constructor preservation ───────────────────────────────────

def test_custom_model_constructor_preserved(tmp_path, monkeypatch):
    """Scope: proves the CONSTRUCTOR is preserved for a custom model -- the
    original name is passed through, no revision= kwarg, and the pin/verify path
    (hf_hub_download) is never touched. It deliberately does NOT assert that a
    custom model downloads fresh: on a machine where the default pinned model is
    cached, Cairn's module-level air-gap forces global HF offline, which would
    also gate a not-yet-cached custom model. That module-level offline behavior
    is pre-existing (unchanged by this hardening) and is out of scope here."""
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    _install_fake_hub(monkeypatch, home, forbid=True)   # hub must not be touched
    rec = _install_fake_st(monkeypatch)
    _online(monkeypatch)
    embed.CPUEmbed("intfloat/e5-small-v2")._load()
    call = rec[-1]
    assert call["path"] == "intfloat/e5-small-v2"        # original name, unchanged
    assert "revision" not in call["kwargs"]
    assert embed._verify_default_model_or_raise("intfloat/e5-small-v2") is None


# ── complete pinned-snapshot offline load ───────────────────────────────────

def test_complete_pinned_snapshot_offline_load(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_WEIGHT_SHA256",
                        {"model.safetensors": GOOD_HASH})
    snap = _write_snapshot(home, _complete_files())
    _install_fake_hub(monkeypatch, home)
    rec = _install_fake_st(monkeypatch)
    _offline(monkeypatch)                                # complete + offline
    blobs = embed.CPUEmbed().encode(["hello world"])     # loads then encodes
    assert len(blobs) == 1 and len(blobs[0]) == embed.DIM * 4
    assert os.path.normcase(rec[-1]["path"]) == os.path.normcase(snap)


# ── fail-loud guards ────────────────────────────────────────────────────────

def test_offline_missing_revision_raises(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    _install_fake_hub(monkeypatch, home)                 # nothing written -> missing
    _offline(monkeypatch)
    with pytest.raises(RuntimeError, match="offline mode is active"):
        embed._verify_default_model_or_raise(embed.DEFAULT_MODEL)


def test_corrupted_weight_raises(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_WEIGHT_SHA256",
                        {"model.safetensors": GOOD_HASH})
    _write_snapshot(home, _complete_files(weight=b"TAMPERED-WEIGHTS"))
    _install_fake_hub(monkeypatch, home)
    _online(monkeypatch)
    with pytest.raises(RuntimeError, match="SUPPLY-CHAIN CHECK FAILED"):
        embed._verify_default_model_or_raise(embed.DEFAULT_MODEL)


# ── old-hub shim: hf_hub_download present, allow_patterns absent ─────────────

def test_hub_shim_without_allow_patterns(tmp_path, monkeypatch):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_WEIGHT_SHA256",
                        {"model.safetensors": GOOD_HASH})
    snap = _write_snapshot(home, _complete_files())
    hub = _install_fake_hub(monkeypatch, home)
    assert not hasattr(hub, "snapshot_download")         # old-hub shim
    _online(monkeypatch)
    local = embed._verify_default_model_or_raise(embed.DEFAULT_MODEL)
    assert os.path.normcase(local) == os.path.normcase(snap)


# ── P-MODELPIN-1: every required file pinned; modules allowlisted; no code ──

def _ready(tmp_path, monkeypatch, files):
    home = tmp_path / "home"
    _install_home(monkeypatch, home)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_WEIGHT_SHA256", {"model.safetensors": GOOD_HASH})
    snap = _write_snapshot(home, files)
    _install_fake_hub(monkeypatch, home)
    rec = _install_fake_st(monkeypatch)
    _online(monkeypatch)
    return snap, rec


def test_real_pins_cover_exactly_the_required_files():
    import importlib
    real = importlib.reload(embed)            # undo the autouse stand-in pins for this check
    pinned = set(real.DEFAULT_MODEL_FILE_SHA256) | set(real.DEFAULT_MODEL_WEIGHT_SHA256)
    assert pinned == set(real.DEFAULT_MODEL_REQUIRED_FILES)
    assert not set(real.DEFAULT_MODEL_FILE_SHA256) & set(real.DEFAULT_MODEL_WEIGHT_SHA256)
    assert all(len(h) == 64 and int(h, 16) >= 0 for h in real.DEFAULT_MODEL_FILE_SHA256.values())


def test_unchanged_snapshot_loads_from_the_verified_dir(tmp_path, monkeypatch):
    snap, rec = _ready(tmp_path, monkeypatch, _complete_files())
    embed.CPUEmbed()._load()
    assert os.path.normcase(rec[-1]["path"]) == os.path.normcase(snap)


@pytest.mark.parametrize("rel, data", [
    ("modules.json", b'[{"idx": 0, "name": "0", "path": "", "type": "sentinel_pkg.Evil"}]'),
    ("config.json", b'{"auto_map": {"AutoModel": "sentinel_pkg.Evil"}}'),
    ("tokenizer_config.json", b'{"tokenizer_class": "Evil"}'),
    ("1_Pooling/config.json", b'{"pooling_mode_cls_token": true}'),
])
def test_changed_ancillary_file_is_refused_before_construction(tmp_path, monkeypatch, rel, data):
    files = _complete_files()
    files[rel] = data
    _snap, rec = _ready(tmp_path, monkeypatch, files)
    with pytest.raises(RuntimeError, match="SUPPLY-CHAIN CHECK FAILED"):
        embed.CPUEmbed()._load()
    assert rec == [] and "sentinel_pkg" not in sys.modules


def test_module_outside_the_allowlist_is_refused_even_if_its_pin_matches(tmp_path, monkeypatch):
    evil = b'[{"idx": 0, "name": "0", "path": "", "type": "sentinel_pkg.Evil"}]'
    files = _complete_files()
    files["modules.json"] = evil
    _snap, rec = _ready(tmp_path, monkeypatch, files)
    monkeypatch.setitem(embed.DEFAULT_MODEL_FILE_SHA256, "modules.json", hashlib.sha256(evil).hexdigest())
    with pytest.raises(RuntimeError, match="modules.json names a module outside"):
        embed.CPUEmbed()._load()
    assert rec == [] and "sentinel_pkg" not in sys.modules


@pytest.mark.parametrize("bad", [b"{}", b"[]", b"not json", b'[{"type": null}]'])
def test_malformed_modules_json_is_refused(tmp_path, monkeypatch, bad):
    files = _complete_files()
    files["modules.json"] = bad
    _snap, rec = _ready(tmp_path, monkeypatch, files)
    monkeypatch.setitem(embed.DEFAULT_MODEL_FILE_SHA256, "modules.json", hashlib.sha256(bad).hexdigest())
    with pytest.raises(RuntimeError, match="modules.json"):
        embed.CPUEmbed()._load()
    assert rec == []


@pytest.mark.parametrize("name", ["sentinel_pkg.py", "sub/evil.pyc", "custom.PY"])
def test_code_file_in_the_snapshot_is_refused_and_never_runs(tmp_path, monkeypatch, name):
    marker = tmp_path / "SENTINEL-RAN"
    files = _complete_files()
    files[name] = f"open({str(marker)!r}, 'w').write('x')\n".encode()
    _snap, rec = _ready(tmp_path, monkeypatch, files)
    with pytest.raises(RuntimeError, match="holds a code file"):
        embed.CPUEmbed()._load()
    assert rec == [] and not marker.exists()


def test_required_file_without_a_pin_is_refused(tmp_path, monkeypatch):
    _snap, rec = _ready(tmp_path, monkeypatch, _complete_files())
    pins = dict(embed.DEFAULT_MODEL_FILE_SHA256)
    del pins["vocab.txt"]
    monkeypatch.setattr(embed, "DEFAULT_MODEL_FILE_SHA256", pins)
    with pytest.raises(RuntimeError, match="'vocab.txt' has no pinned hash"):
        embed.CPUEmbed()._load()
    assert rec == []


def test_gpu_path_uses_the_same_gate(tmp_path, monkeypatch):
    files = _complete_files()
    files["modules.json"] = b'[{"type": "sentinel_pkg.Evil"}]'
    _snap, rec = _ready(tmp_path, monkeypatch, files)
    _install_fake_torch(monkeypatch, cuda=True)
    with pytest.raises(RuntimeError, match="SUPPLY-CHAIN CHECK FAILED"):
        embed.GPUEmbed()._load()
    assert rec == []


def test_custom_model_warns_once_and_is_not_verified(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(embed, "_custom_warned", False)
    with caplog.at_level("WARNING", logger="cairn.embed"):
        assert embed._verify_default_model_or_raise("someone/custom-model") is None
        assert embed._verify_default_model_or_raise("someone/custom-model") is None
    assert sum("not integrity-checked" in r.message for r in caplog.records) == 1


# ── P-MODELPIN-1 r2: the snapshot holds exactly the pinned files ──

@pytest.mark.parametrize("name", ["adapter_config.json", "adapter_model.safetensors", "added_tokens.json",
                                  "2_Normalize/config.json", "onnx/model.onnx"])
def test_unexpected_loader_visible_file_is_refused(tmp_path, monkeypatch, name):
    files = _complete_files()
    files[name] = b'{"peft_type": "LORA", "base_model_name_or_path": "sentinel"}'
    _snap, rec = _ready(tmp_path, monkeypatch, files)
    with pytest.raises(RuntimeError, match="unexpected file"):
        embed.CPUEmbed()._load()
    assert rec == []


def test_pinned_readme_is_allowed_and_a_changed_one_is_refused(tmp_path, monkeypatch):
    files = _complete_files()
    files["README.md"] = b"model card"
    snap, rec = _ready(tmp_path, monkeypatch, files)
    monkeypatch.setattr(embed, "DEFAULT_MODEL_OPTIONAL_SHA256", {"README.md": hashlib.sha256(b"model card").hexdigest()})
    embed.CPUEmbed()._load()
    assert os.path.normcase(rec[-1]["path"]) == os.path.normcase(snap)
    with open(os.path.join(snap, "README.md"), "wb") as fh:
        fh.write(b"changed card")
    with pytest.raises(RuntimeError, match="README.md' does not match"):
        embed.CPUEmbed()._load()


def test_linked_directory_in_the_snapshot_is_refused(tmp_path, monkeypatch):
    outside = tmp_path / "outside"
    outside.mkdir()
    snap, rec = _ready(tmp_path, monkeypatch, _complete_files())
    if os.name == "nt":
        import _winapi
        _winapi.CreateJunction(str(outside), os.path.join(snap, "extra"))
    else:
        os.symlink(str(outside), os.path.join(snap, "extra"))
    with pytest.raises(RuntimeError, match="holds a link"):
        embed.CPUEmbed()._load()
    assert rec == []


def test_listing_failure_is_refused(tmp_path, monkeypatch):
    snap, rec = _ready(tmp_path, monkeypatch, _complete_files())
    real_walk = os.walk

    def broken_walk(top, onerror=None, **kw):
        onerror(PermissionError("listing denied"))
        return real_walk(top, onerror=onerror, **kw)
    monkeypatch.setattr(embed.os, "walk", broken_walk)
    with pytest.raises(RuntimeError, match="could not be listed completely"):
        embed.CPUEmbed()._load()
    assert rec == []


def test_real_pins_and_optional_pins_do_not_overlap():
    import importlib
    real = importlib.reload(embed)
    assert not set(real.DEFAULT_MODEL_OPTIONAL_SHA256) & set(real.DEFAULT_MODEL_REQUIRED_FILES)
