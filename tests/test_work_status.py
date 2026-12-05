"""work_status: the read-only ADE status-strip fold of CAIRN_RELAY notes. Synthetic rows only."""
import json
import sqlite3
import subprocess
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from cairn import work_status as ws

NOW = datetime(2026, 10, 27, 12, 0, tzinfo=timezone.utc)
LOCAL = "mcp-local-agent-mode-cairn-2026-10-27"
BRIDGE = "mcp-cairn-cloud-bridge-1"


def row(nid, lines=(), *, at="2026-10-27T10:00:00+00:00", session=LOCAL, account="fixture-secondary", marker="M1",
        status="active", kind="decision", tags=("mcp",), protocol="CAIRN_RELAY_V0_6", rowid=None, body="body"):
    head = ([f"PROTOCOL: {protocol}"] if protocol else []) + ([f"MARKER: {marker}"] if marker else [])
    query = "\n".join([*head, "FROM: Claude8", *lines, "---END_CONTROL---", body])
    return dict(id=nid, rowid=rowid if rowid is not None else int(nid[-3:], 16), timestamp=at, status=status,
                kind=kind, session=session, agent_id=None, agent_role=None, tags=json.dumps(list(tags)),
                query=query, account=account)


def work(key="f2-fix", label="F2 fix"):
    return f"WORK: key={key}; label={label}"


# ── header / note ────────────────────────────────────────────────────────────
def test_header_map_first_occurrence_wins_and_names_are_strict():
    h = ws.header_map(["STATUS: one", "STATUS: two", "xy: lower ok", "X: one letter", "BAD NAME: no", "NOCOLON", "A: short",
                       "BLOCKER: a\x00b"])
    assert h["STATUS"] == "one" and h["XY"] == "lower ok" and h["BLOCKER"] == "a b"
    assert "BAD NAME" not in h and "A" not in h and "X" not in h   # name needs 2-32 of [A-Z_]


@pytest.mark.parametrize("kw", [dict(status="voided"), dict(kind="conversation_turn"), dict(tags=("consolidated",)),
                                dict(session="consolidation-2026"), dict(protocol=None), dict(protocol="OTHER_V1"),
                                dict(marker=None)])
def test_note_rejects_non_qualifying_rows(kw):
    assert ws.note(row("aaaaaaaaa001", [work()], **kw)) is None


def test_note_rejects_bad_tags_json_and_body_only_headers():
    r = row("aaaaaaaaa001", [work()]); r["tags"] = "{not json"
    assert ws.note(r) is None
    n = ws.note(row("aaaaaaaaa001", [], body=work()))
    assert n is not None and n["work_key"] is None               # body text never creates a work


def test_note_normalises_fields():
    n = ws.note(row("aaaaaaaaa001", [work("F2-Fix"), "NEXT: Owner", "TO: the owner", "RETURN_REQUIRED: yes please",
                                     "BLOCKER: memory", "APPROVAL: ref=aaaaaaaaa002; scope=deploy F2"], account="  "))
    assert n["work_key"] == "f2-fix" and n["work_label"] == "F2 fix" and not n["work_invalid"]
    assert n["account"] == "unknown" and n["trust"] == "local" and n["next_kind"] == "owner"
    assert n["return_required"] and n["blocker"] == "memory"
    assert n["approval"] == dict(ref="aaaaaaaaa002", scope="deploy F2")


def test_note_invalid_work_and_unknown_next():
    n = ws.note(row("aaaaaaaaa001", ["WORK: key=Bad Key; label=x", "NEXT: someone"]))
    assert n["work_key"] is None and n["work_invalid"] and n["next_kind"] == "unknown"


# ── fold: keyed works ─────────────────────────────────────────────────────────
def test_works_split_into_lanes_by_account_and_never_merge():
    res = ws.fold([row("aaaaaaaaa001", [work()], account="fixture-secondary"),
                   row("aaaaaaaaa002", [work()], account="fixture-codex"),
                   row("aaaaaaaaa003", [work()], account=None)], now=NOW)
    assert sorted(w["account"] for w in res["works"]) == ["fixture-codex", "fixture-secondary", "unknown"]
    assert res["coverage"] == dict(relay_notes=3, keyed_notes=3, inferred_notes=0)


def test_newest_local_governs_and_newer_differing_unverified_is_a_conflict():
    rows = [row("aaaaaaaaa001", [work(), "STATUS: building"], at="2026-10-27T09:00:00+00:00"),
            row("aaaaaaaaa002", [work(), "STATUS: done"], at="2026-10-27T10:00:00+00:00", session=BRIDGE)]
    [w] = ws.fold(rows, now=NOW)["works"]
    assert w["source"] == "aaaaaaaaa001" and w["status"] == "building" and w["provenance"] == "local"
    assert w["conflict"]["unverified_source"] == "aaaaaaaaa002" and w["conflict"]["unverified_status"] == "done"


def test_newer_identical_unverified_is_not_a_conflict_and_older_unverified_never_wins():
    same = [row("aaaaaaaaa001", [work(), "STATUS: x"], at="2026-10-27T09:00:00+00:00"),
            row("aaaaaaaaa002", [work(), "STATUS: x"], at="2026-10-27T10:00:00+00:00", session=BRIDGE)]
    assert ws.fold(same, now=NOW)["works"][0]["conflict"] is None
    older = [row("aaaaaaaaa001", [work(), "STATUS: new"], at="2026-10-27T10:00:00+00:00"),
             row("aaaaaaaaa002", [work(), "STATUS: old"], at="2026-10-27T09:00:00+00:00", session=BRIDGE)]
    w = ws.fold(older, now=NOW)["works"][0]
    assert w["status"] == "new" and w["conflict"] is None


def test_unverified_only_lane_is_labelled():
    [w] = ws.fold([row("aaaaaaaaa001", [work()], session=BRIDGE)], now=NOW)["works"]
    assert w["provenance"] == "unverified-only" and w["trust"] == "unverified"


def test_label_comes_from_newest_local_note_with_a_label_else_key():
    rows = [row("aaaaaaaaa001", [work(label="Old")], at="2026-10-27T08:00:00+00:00"),
            row("aaaaaaaaa002", ["WORK: key=f2-fix"], at="2026-10-27T09:00:00+00:00"),
            row("aaaaaaaaa003", [work(label="Bridged")], at="2026-10-27T10:00:00+00:00", session=BRIDGE)]
    assert ws.fold(rows, now=NOW)["works"][0]["label"] == "Old"
    assert ws.fold([row("aaaaaaaaa001", ["WORK: key=f2-fix"])], now=NOW)["works"][0]["label"] == "f2-fix"


def test_ordering_ties_break_by_rowid():
    rows = [row("aaaaaaaaa001", [work(), "STATUS: second"], rowid=9),
            row("aaaaaaaaa002", [work(), "STATUS: first"], rowid=3)]
    assert ws.fold(rows, now=NOW)["works"][0]["status"] == "second"


def test_invalid_work_lines_are_listed_and_the_note_falls_back_to_a_thread():
    res = ws.fold([row("aaaaaaaaa001", ["WORK: key=Bad Key"])], now=NOW)
    assert res["invalid_work_lines"] == ["aaaaaaaaa001"] and res["works"] == []
    assert res["inferred_threads"][0]["members"] == ["aaaaaaaaa001"]


# ── summary fields ────────────────────────────────────────────────────────────
def test_summary_reports_destination_and_next_only_when_a_return_is_required():
    pending = ws.fold([row("aaaaaaaaa001", [work(), "TO: FixtureAgent", "RETURN_REQUIRED: YES", "NEXT: agent"],
                           at="2026-10-27T05:00:00+00:00")], now=NOW)["works"][0]
    assert pending["pending"] and pending["destination"] == "FixtureAgent" and pending["next"] == "agent"
    assert pending["age_hours"] == 7.0 and pending["stale"]              # > STALE_HOURS while pending
    quiet = ws.fold([row("aaaaaaaaa001", [work(), "TO: FixtureAgent", "RETURN_REQUIRED: NO", "NEXT: agent"],
                         at="2026-10-27T05:00:00+00:00")], now=NOW)["works"][0]
    assert not quiet["pending"] and quiet["destination"] is None and quiet["next"] is None and not quiet["stale"]
    assert quiet["blocker"] == "none stated" and quiet["approval"] == "none stated" and quiet["claim"] == "agent-reported"


def test_approval_is_reported_never_authorised():
    a = lambda line: ws.fold([row("aaaaaaaaa001", [work(), line])], now=NOW)["works"][0]["approval"]
    assert a("APPROVAL: ref=aaaaaaaaa002; scope=deploy") == "reported: ref aaaaaaaaa002; scope deploy"
    assert a("APPROVAL: ref=aaaaaaaaa002") == "approval scope unknown"
    assert a("APPROVAL: yes") == "approval scope unknown"


def test_unparseable_timestamp_has_no_age_and_is_never_stale():
    w = ws.fold([row("aaaaaaaaa001", [work(), "RETURN_REQUIRED: YES"], at="not a time")], now=NOW)["works"][0]
    assert w["age_hours"] is None and not w["stale"]


# ── fold: inferred threads ────────────────────────────────────────────────────
def test_reply_chain_groups_under_its_root_including_unique_prefixes():
    rows = [row("aaaaaaaaa001", []),
            row("bbbbbbbbb001", ["REPLY_TO: aaaaaaaaa001"], at="2026-10-27T10:05:00+00:00"),
            row("ccccccccc001", ["REPLY_TO: bbbbbbbb"], at="2026-10-27T10:10:00+00:00")]   # 8-char unique prefix
    [t] = ws.fold(rows, now=NOW)["inferred_threads"]
    assert t["root"] == "aaaaaaaaa001" and t["members"] == ["aaaaaaaaa001", "bbbbbbbbb001", "ccccccccc001"]
    assert t["inferred"] and t["source"] == "ccccccccc001"


def test_short_or_ambiguous_prefix_does_not_join():
    rows = [row("aaaaaaaaa001", []), row("aaaaaaaaa002", [], at="2026-10-27T10:01:00+00:00"),
            row("bbbbbbbbb001", ["REPLY_TO: aaaaaaaa"], at="2026-10-27T10:05:00+00:00"),
            row("ccccccccc001", ["REPLY_TO: aaaa"], at="2026-10-27T10:06:00+00:00")]
    assert len(ws.fold(rows, now=NOW)["inferred_threads"]) == 4


@pytest.mark.parametrize("parent_kw", [dict(marker="M2"), dict(account="fixture-codex"), dict(lines=[work()])])
def test_threads_never_cross_marker_account_or_a_keyed_work(parent_kw):
    lines = parent_kw.pop("lines", [])
    rows = [row("aaaaaaaaa001", lines, **parent_kw),
            row("bbbbbbbbb001", ["REPLY_TO: aaaaaaaaa001"], at="2026-10-27T10:05:00+00:00")]
    threads = ws.fold(rows, now=NOW)["inferred_threads"]
    assert [t["root"] for t in threads if "bbbbbbbbb001" in t["members"]] == ["bbbbbbbbb001"]


def test_reply_cycles_terminate():
    rows = [row("aaaaaaaaa001", ["REPLY_TO: bbbbbbbbb001"]),
            row("bbbbbbbbb001", ["REPLY_TO: aaaaaaaaa001"], at="2026-10-27T10:05:00+00:00")]
    res = ws.fold(rows, now=NOW)
    assert res["coverage"]["inferred_notes"] == 2


# ── display / counts / page ───────────────────────────────────────────────────
def test_display_keeps_pending_and_conflicts_at_any_age_and_collapses_old_settled():
    old = "2026-10-20T10:00:00+00:00"
    rows = [row("aaaaaaaaa001", [], at=old),                                         # old settled -> collapsed
            row("bbbbbbbbb001", ["RETURN_REQUIRED: YES"], at=old),                   # old pending -> shown
            row("ccccccccc001", ["STATUS: a"], at=old, marker="M2"),
            row("ddddddddd001", ["STATUS: b", "REPLY_TO: ccccccccc001"], at="2026-10-20T11:00:00+00:00",
                marker="M2", session=BRIDGE),                                        # old conflict -> shown
            row("eeeeeeeee001", [], at="2026-10-27T10:00:00+00:00", marker="M3")]   # recent settled -> shown
    res = ws.fold(rows, now=NOW)
    d = ws.display(res)
    shown = {t["root"] for t in d["inferred_threads"]}
    assert shown == {"bbbbbbbbb001", "ccccccccc001", "eeeeeeeee001"} and d["collapsed_settled_threads"] == 1
    assert len(res["inferred_threads"]) == 4                                         # never dropped from the fold


def test_counts_are_separate_and_unavailable_owner_cards_are_none_not_zero():
    rows = [row("aaaaaaaaa001", [work("a"), "RETURN_REQUIRED: YES", "NEXT: owner"]),
            row("aaaaaaaaa002", [work("b"), "RETURN_REQUIRED: YES", "NEXT: agent"]),
            row("aaaaaaaaa003", [work("c"), "RETURN_REQUIRED: YES"]),
            row("aaaaaaaaa004", [work("d"), "RETURN_REQUIRED: NO", "NEXT: owner"]),
            row("bbbbbbbbb001", ["RETURN_REQUIRED: YES"])]
    res = ws.fold(rows, now=NOW)
    cards = [dict(state="open"), dict(state="owner_reported"), dict(state="verified")]
    c = ws.counts(res, cards)
    assert c == dict(owner_action_cards=2, works_next_owner=1, works_agent_followups_pending=1,
                     works_pending_next_unknown=1, works_conflicting=0, inferred_threads_pending=1,
                     works=4, inferred_threads=1)
    assert ws.counts(res, None)["owner_action_cards"] is None
    assert ws.counts(res)["owner_action_cards"] == 0


def test_page_filters_and_clamps():
    rows = [row(f"aaaaaaaa{i:04x}", ["RETURN_REQUIRED: YES"] if i % 2 else [],
                at=f"2026-10-27T10:{i:02d}:00+00:00", marker=f"M{i}") for i in range(5)]
    res = ws.fold(rows, now=NOW)
    p = ws.page(res, "unconfirmed", page_no=9, size=1)
    assert p["total"] == 2 and p["pages"] == 2 and p["page"] == 2 and len(p["items"]) == 1
    assert ws.page(res, "all", page_no=0, size=0)["page"] == 1
    assert ws.page(res, size=10_000)["items"] == res["inferred_threads"]
    assert ws.page(res, "conflict")["total"] == 0
    with pytest.raises(ValueError):
        ws.page(res, "settled")


def test_unkeyed_summary():
    rows = [row("aaaaaaaaa001", ["RETURN_REQUIRED: YES"]), row("bbbbbbbbb001", [], marker="M2")]
    assert ws.unkeyed_summary(ws.fold(rows, now=NOW)) == dict(threads=2, unconfirmed_returns=1, conflicts=0, notes=2)


# ── load / relay_note against a tiny in-memory vault ─────────────────────────
@pytest.fixture
def vault():
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE nodes (id TEXT, timestamp TEXT, status TEXT, kind TEXT, session TEXT, agent_id TEXT, "
                 "agent_role TEXT, tags TEXT, query TEXT)")
    conn.execute("CREATE TABLE sessions (id TEXT, account TEXT)")
    conn.execute("INSERT INTO sessions VALUES (?, ?)", (LOCAL, "fixture-secondary"))
    for r in [row("aaaaaaaaa001", [work()]), row("aaaaaaaaa002", [work()], status="voided"),
              row("aaaaaaaaa003", [], protocol=None)]:
        conn.execute("INSERT INTO nodes VALUES (?,?,?,?,?,?,?,?,?)",
                     (r["id"], r["timestamp"], r["status"], r["kind"], r["session"], None, None, r["tags"], r["query"]))
    yield SimpleNamespace(conn=conn)
    conn.close()


def test_load_reads_only_active_relay_notes_with_session_account(vault):
    rows = ws.load(vault)
    assert [r["id"] for r in rows] == ["aaaaaaaaa001"] and rows[0]["account"] == "fixture-secondary"
    assert ws.fold(rows, now=NOW)["works"][0]["account"] == "fixture-secondary"


def test_relay_note_lookup(vault):
    n = ws.relay_note(vault, "aaaaaaaaa001")
    assert n["account"] == "fixture-secondary" and n["trust"] == "local" and n["body"] == "body"
    assert n["header"][0].startswith("PROTOCOL:")
    assert ws.relay_note(vault, "aaaaaaaaa003") is None and ws.relay_note(vault, "nope") is None


def test_strip_payload_sections_fail_independently(vault):
    def boom(*_):
        raise RuntimeError("x")
    p = ws.strip_payload(vault, boom, runtime=boom)
    assert p["sections"] == dict(works="ok", owner_cards="unavailable: RuntimeError", runtime="unavailable")
    assert p["counts"]["owner_action_cards"] is None and p["counts"]["works"] == 1
    assert p["runtime"]["claude"]["state"] == "unknown" and p["runtime"]["codex"] == dict(state="unknown")
    ok = ws.strip_payload(vault, lambda v: [dict(state="open")], runtime=lambda: dict(state="observed"))
    assert ok["sections"] == dict(works="ok", owner_cards="ok", runtime="ok") and ok["counts"]["owner_action_cards"] == 1


# ── Claude runtime probe (no real CLI is ever run) ───────────────────────────
def test_cli_candidates_highest_numeric_version_first_and_never_path(tmp_path, monkeypatch):
    local, appdata = tmp_path / "local", tmp_path / "roaming"
    for base, ver in [(local / "Packages" / "Claude_abc" / "LocalCache" / "Roaming" / "Claude" / "claude-code", "2.1.9"),
                      (appdata / "Claude" / "claude-code", "2.1.10"),
                      (appdata / "Claude" / "claude-code", "beta")]:
        exe = base / ver / "build" / "claude.exe"
        exe.parent.mkdir(parents=True)
        exe.write_bytes(b"")
    monkeypatch.setenv("LOCALAPPDATA", str(local))
    monkeypatch.setenv("APPDATA", str(appdata))
    monkeypatch.setenv("PATH", str(tmp_path / "nowhere"))
    found = ws._claude_cli_candidates()
    assert [(c[0], c[2]) for c in found] == [((2, 1, 10), "appdata"), ((2, 1, 9), "packaged")]


def test_cli_candidates_empty_without_env(monkeypatch):
    monkeypatch.delenv("LOCALAPPDATA", raising=False)
    monkeypatch.delenv("APPDATA", raising=False)
    assert ws._claude_cli_candidates() == []


def test_runtime_unknown_when_no_cli(monkeypatch):
    monkeypatch.setattr(ws, "_claude_cli_candidates", lambda: [])
    r = ws.claude_runtime()
    assert r["state"] == "unknown" and r["reason"] == "desktop-bundled CLI not found" and r["supplementary"]


def _fake_run(responses, calls):
    def run(argv, **kw):
        calls.append(argv[1:])
        code, out = responses[tuple(argv[1:])]
        return SimpleNamespace(returncode=code, stdout=out)
    return run


@pytest.mark.parametrize("responses,reason", [
    ({("agents", "--help"): (1, "")}, "capability check exited 1"),
    ({("agents", "--help"): (0, "usage: agents")}, "this CLI has no agents --json"),
    ({("agents", "--help"): (0, "--json"), ("agents", "--json"): (2, "")}, "agents --json exited 2"),
    ({("agents", "--help"): (0, "--json"), ("agents", "--json"): (0, '{"a": 1}')}, "unexpected output shape"),
    ({("agents", "--help"): (0, "--json"), ("agents", "--json"): (0, "not json")}, "JSONDecodeError"),
])
def test_runtime_failures_are_unknown_with_a_reason(monkeypatch, responses, reason):
    monkeypatch.setattr(ws, "_claude_cli_candidates", lambda: [((2, 1, 10), "C:/x/claude.exe", "appdata")])
    monkeypatch.setattr(subprocess, "run", _fake_run(responses, []))
    r = ws.claude_runtime()
    assert r["state"] == "unknown" and r["reason"] == reason and r["cli_version"] == "2.1.10"


def test_runtime_observed_counts_statuses_with_one_help_and_one_json_call(monkeypatch):
    calls = []
    out = json.dumps([{"status": "busy"}, {"status": "idle"}, {"status": "idle"}, {"status": 3}, "junk"])
    monkeypatch.setattr(ws, "_claude_cli_candidates", lambda: [((2, 1, 10), "C:/x/claude.exe", "packaged")])
    monkeypatch.setattr(subprocess, "run", _fake_run({("agents", "--help"): (0, "--json"),
                                                      ("agents", "--json"): (0, out)}, calls))
    r = ws.claude_runtime()
    assert r["state"] == "observed" and r["sessions"] == 5 and r["cli_path_kind"] == "packaged"
    assert r["statuses"] == {"busy": 1, "idle": 2, "unknown": 2}
    assert calls == [["agents", "--help"], ["agents", "--json"]]
