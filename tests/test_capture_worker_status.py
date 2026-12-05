"""capture_worker_status: the read-only Codex-capture health line shown by `cairn doctor` and MCP orientation.

Synthetic homes only (tmp_path); the pid probe is injected, except for the real-OS pid_alive checks.
"""
import json
import os

import pytest

from cairn import capture_worker_status as cws

NOW = 1_800_000_000.0


def worker(tmp_path, *, state="RUNNING", health_pid=4242, current_pid=4242, updated=NOW - 10,
           last=None, run_dir=None, marker=None):
    """A complete, well-formed worker layout under a synthetic home; returns the home."""
    home = tmp_path / "home"
    root = tmp_path / "runs"
    run = root / "run-1" if run_dir is None else run_dir
    root.mkdir(parents=True, exist_ok=True)
    run.mkdir(parents=True, exist_ok=True)
    (home / ".cairn").mkdir(parents=True, exist_ok=True)
    (home / ".cairn" / "CODEX_CAPTURE_WORKER").write_text(json.dumps(
        marker if marker is not None else {"schema_version": 1, "writer": "transcript-worker", "run_root": str(root)}))
    (root / "current.json").write_text(json.dumps({"run_dir": str(run), "pid": current_pid}))
    (run / "health.json").write_text(json.dumps({
        "state": state, "pid": health_pid, "updated_at": updated,
        "last_result": last if last is not None else
        {"coverage": "FULL", "held_turns": 2, "source_holds": ["a", "b", "c"], "pending_turns": 1, "pending_tail_sources": 4}}))
    return home


def test_no_marker_is_not_enabled(tmp_path):
    r = cws.status(home=tmp_path, now=NOW)
    assert r == dict(state="NOT_ENABLED", coverage="UNKNOWN", held=0, pending=0, age_seconds=None)
    assert cws.summary(r) == ("Codex capture worker: NOT_ENABLED · last pass age unknown"
                              " · coverage UNKNOWN · held 0 · pending 0")


def test_running_fresh_and_alive(tmp_path):
    r = cws.status(home=worker(tmp_path), now=NOW, pid_probe=lambda pid: True)
    assert r["state"] == "RUNNING" and r["age_seconds"] == 10 and r["coverage"] == "FULL"
    assert r["held"] == 2 + 3 and r["pending"] == 1 + 4
    assert cws.summary(r) == ("WARNING: Codex capture worker: RUNNING · last pass 10s ago · coverage FULL · held 5 · pending 5"
                              " · capture requires verification or attention")


@pytest.mark.parametrize("probe,expected", [(False, "DEAD"), (None, "UNVERIFIED")])
def test_running_but_process_dead_or_unknown(tmp_path, probe, expected):
    assert cws.status(home=worker(tmp_path), now=NOW, pid_probe=lambda pid: probe)["state"] == expected


def test_pid_disagreement_is_unverified(tmp_path):
    r = cws.status(home=worker(tmp_path, current_pid=1), now=NOW, pid_probe=lambda pid: True)
    assert r["state"] == "UNVERIFIED"


@pytest.mark.parametrize("updated", [NOW - 181, NOW + 6])   # too old, or from the future
def test_stale_heartbeat(tmp_path, updated):
    called = []
    r = cws.status(home=worker(tmp_path, updated=updated), now=NOW, pid_probe=lambda pid: called.append(pid) or True)
    assert r["state"] == "STALE" and called == []          # a stale heartbeat never claims the process is alive


def test_capture_off_overrides_running(tmp_path):
    home = worker(tmp_path)
    (home / ".cairn" / "CAPTURE_OFF").write_text("")
    assert cws.status(home=home, now=NOW, pid_probe=lambda pid: True)["state"] == "PAUSED"


def test_non_running_state_passes_through_with_its_counts(tmp_path):
    r = cws.status(home=worker(tmp_path, state="HELD"), now=NOW)
    assert r["state"] == "HELD" and r["held"] == 5 and r["age_seconds"] == 10


@pytest.mark.parametrize("marker", [
    {"schema_version": 2, "writer": "transcript-worker", "run_root": "x"},
    {"schema_version": 1, "writer": "someone-else", "run_root": "x"},
])
def test_unknown_marker_is_unverified(tmp_path, marker):
    assert cws.status(home=worker(tmp_path, marker=marker), now=NOW)["state"] == "UNVERIFIED"


def test_run_dir_outside_run_root_is_unverified(tmp_path):
    outside = tmp_path / "elsewhere"
    assert cws.status(home=worker(tmp_path, run_dir=outside), now=NOW, pid_probe=lambda p: True)["state"] == "UNVERIFIED"


def test_run_dir_equal_to_run_root_is_unverified(tmp_path):
    assert cws.status(home=worker(tmp_path, run_dir=tmp_path / "runs"), now=NOW,
                      pid_probe=lambda p: True)["state"] == "UNVERIFIED"


def test_malformed_health_is_unverified_with_reason(tmp_path):
    home = worker(tmp_path)
    (tmp_path / "runs" / "run-1" / "health.json").write_text("{not json")
    r = cws.status(home=home, now=NOW)
    assert r["state"] == "UNVERIFIED" and r["reason"] == "malformed_or_unavailable_health"


@pytest.mark.parametrize("updated", ["NaN", "Infinity", '"yesterday"'])
def test_non_finite_or_non_numeric_timestamp_is_unverified(tmp_path, updated):
    home = worker(tmp_path)
    health = tmp_path / "runs" / "run-1" / "health.json"
    health.write_text(health.read_text().replace(str(NOW - 10), updated))
    assert cws.status(home=home, now=NOW, pid_probe=lambda p: True)["state"] == "UNVERIFIED"


def test_oversized_health_is_refused(tmp_path):
    home = worker(tmp_path)
    (tmp_path / "runs" / "run-1" / "health.json").write_bytes(b" " * (16 * 1024 * 1024 + 1))
    r = cws.status(home=home, now=NOW)
    assert r["state"] == "UNVERIFIED" and r["reason"] == "malformed_or_unavailable_health"


@pytest.mark.parametrize("pid", [0, -1, "123", 1.5, None, True])
def test_pid_alive_rejects_non_positive_and_non_int(pid):
    assert cws.pid_alive(pid) is False


def test_pid_alive_real_os_own_process():
    assert cws.pid_alive(os.getpid()) is True


def test_running_clear_completed_coverage_has_no_warning(tmp_path):
    r = cws.status(home=worker(tmp_path, last={"coverage": "COMPLETE_FOR_ENROLLMENT",
        "held_turns": 0, "source_holds": [], "pending_turns": 0, "pending_tail_sources": 0}),
        now=NOW, pid_probe=lambda pid: True)
    assert r["state"] == "RUNNING" and r["coverage"] == "COMPLETE_FOR_ENROLLMENT"
    assert r["held"] == r["pending"] == 0
    assert "WARNING" not in cws.summary(r)
