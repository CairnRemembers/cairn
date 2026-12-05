"""sleep_report: the per-run Sleep receipt (sleep-runs/<run_id>.json). Synthetic directories only (tmp_path)."""
import json
import sqlite3

import pytest

from cairn import sleep_report as sr


def load(report):
    return json.loads(report.path.read_text(encoding="utf-8"))


def test_new_report_is_published_as_running(tmp_path):
    r = sr.SleepReport(tmp_path, dry_run=True)
    d = load(r)
    assert r.path.parent == tmp_path / "sleep-runs"
    assert d["schema_version"] == 1 and d["status"] == "running" and d["dry_run"] is True
    assert d["stages"] == [] and d["completed_at"] is None


def test_two_runs_never_share_a_receipt(tmp_path):
    assert sr.SleepReport(tmp_path, dry_run=False).path != sr.SleepReport(tmp_path, dry_run=False).path


def test_ok_and_skipped_stages_finish_ok(tmp_path):
    r = sr.SleepReport(tmp_path, dry_run=False)
    with r.stage("embed"):
        pass
    with r.stage("edges") as row:
        row["status"] = "skipped"
    assert r.finish() == 0
    d = load(r)
    assert d["status"] == "ok" and d["completed_at"]
    assert [(s["name"], s["status"]) for s in d["stages"]] == [("embed", "ok"), ("edges", "skipped")]
    assert all(isinstance(s["elapsed_ms"], int) and s["completed_at"] for s in d["stages"])


def test_failed_stage_is_recorded_and_the_run_continues_but_fails(tmp_path):
    r = sr.SleepReport(tmp_path, dry_run=False)
    with r.stage("embed"):
        raise MemoryError("synthetic out of memory")       # an Exception: recorded, not re-raised
    with r.stage("edges"):
        pass
    assert r.finish() == 1
    d = load(r)
    assert d["status"] == "failed"
    assert d["stages"][0]["status"] == "failed"
    assert d["stages"][0]["error"]["type"] == "MemoryError"
    assert d["stages"][1]["status"] == "ok"


def test_interrupt_is_recorded_and_re_raised(tmp_path):
    r = sr.SleepReport(tmp_path, dry_run=False)
    with pytest.raises(KeyboardInterrupt):
        with r.stage("embed"):
            raise KeyboardInterrupt
    s = load(r)["stages"][0]
    assert s["status"] == "interrupted" and s["error"]["type"] == "KeyboardInterrupt" and s["completed_at"]


def test_open_transaction_is_rolled_back_on_failure(tmp_path):
    conn = sqlite3.connect(tmp_path / "t.db")
    conn.execute("create table t (x)")
    conn.commit()
    r = sr.SleepReport(tmp_path, dry_run=False)
    with r.stage("edges", conn):
        conn.execute("insert into t values (1)")
        raise RuntimeError("synthetic failure mid-transaction")
    assert load(r)["stages"][0]["transaction_cleanup"] == "rolled_back"
    assert conn.execute("select count(*) from t").fetchone()[0] == 0
    conn.close()


def test_failed_rollback_stops_the_run(tmp_path):
    class Conn:
        in_transaction = True

        def rollback(self):
            raise sqlite3.OperationalError("synthetic: cannot roll back")
    r = sr.SleepReport(tmp_path, dry_run=False)
    with pytest.raises(sqlite3.OperationalError):
        with r.stage("edges", Conn()):
            raise RuntimeError("synthetic failure")
    s = load(r)["stages"][0]
    assert s["status"] == "failed" and s["cleanup_error"]["type"] == "OperationalError"


def test_no_stages_is_a_failed_run(tmp_path):
    r = sr.SleepReport(tmp_path, dry_run=False)
    assert r.finish() == 1 and load(r)["status"] == "failed"


def test_receipt_that_cannot_be_published_fails_the_run(tmp_path, monkeypatch):
    r = sr.SleepReport(tmp_path, dry_run=False)
    with r.stage("embed"):
        pass

    def deny(*a, **k):
        raise PermissionError("synthetic: file in use")
    monkeypatch.setattr(sr.os, "replace", deny)
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)   # skip the 3 x 0.25 s retry waits
    assert r.finish() == 1
    assert r.data["status"] == "failed" and r.data["persistence_error"]["type"] == "PermissionError"


def test_replace_retries_through_a_brief_windows_lock(tmp_path, monkeypatch):
    r = sr.SleepReport(tmp_path, dry_run=False)
    real = sr.os.replace
    calls = []

    def flaky(src, dst):
        calls.append(1)
        if len(calls) < 3:
            raise PermissionError("synthetic: reader briefly holds the file")
        return real(src, dst)
    monkeypatch.setattr(sr.os, "replace", flaky)
    monkeypatch.setattr(sr.time, "sleep", lambda s: None)
    with r.stage("embed"):
        pass
    assert "persistence_error" not in r.data and len(calls) >= 3
