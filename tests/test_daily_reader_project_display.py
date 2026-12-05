"""daily_reader (calendar-scoped Garden reader) and project_display.concise_purpose. In-memory synthetic vaults only."""
import json
import sqlite3
from datetime import date

import pytest

from cairn import daily_reader as dr
from cairn import project_display as pd


class FakeVault:
    """Just what daily_reader touches: .conn (sqlite3.Row rows) and .hidden_ids()."""
    def __init__(self, hidden=(), session_columns=("id", "account", "harness", "account_locked")):
        self.conn = sqlite3.connect(":memory:")
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("create table nodes (id, kind, gist, query, output_preview, session, model, speaker, "
                          "timestamp, memory_tier, importance, stability_days, flagged, status, last_injected, "
                          "tags, episodic_text)")
        self.conn.execute("create table sessions (" + ", ".join(session_columns) + ")")
        self._hidden = set(hidden)

    def hidden_ids(self):
        return self._hidden

    def node(self, nid, ts, session="s1", kind="conversation_turn", status="active", tags=(), model="claude-x",
             text=None, speaker="user"):
        self.conn.execute("insert into nodes (id, kind, session, model, speaker, timestamp, status, tags, episodic_text, query) "
                          "values (?,?,?,?,?,?,?,?,?,?)",
                          (nid, kind, session, model, speaker, ts, status, json.dumps(list(tags)), text, "q-" + nid))


# ── pure helpers ──────────────────────────────────────────────────────────────
@pytest.mark.parametrize("tags,expected", [
    ('["a", "b"]', ["a", "b"]), (["a"], ["a"]), ("{not json", []), ('{"a": 1}', []), (None, []), (7, []),
])
def test_parsed_tags(tags, expected):
    assert dr.parsed_tags(tags) == expected


@pytest.mark.parametrize("tags,expected", [
    (["due:2026-11-01"], "2026-11-01"),
    (["x", "due:2026-02-30", "due:2026-03-01"], "2026-03-01"),   # impossible date skipped, next valid wins
    (["due:26-11-01", "due: 2026-11-01", "due:2026-11-01x"], None),
    ('["due:2027-05-01"]', "2027-05-01"),
    ([1, None, "due:2026-12-31"], "2026-12-31"),
])
def test_valid_due(tags, expected):
    assert dr.valid_due(tags) == expected


def test_day_scope_is_one_local_calendar_day_in_utc():
    s = dr.day_scope("2026-10-26")
    assert s["day"] == "2026-10-26" and s["start"] < s["end"]
    assert s["timezone"].startswith("Server local: ")


def test_day_scope_days_ago_is_clamped():
    assert dr.day_scope(days_ago=-5)["day"] == date.today().isoformat()


# ── SQL paths (synthetic in-memory vault) ─────────────────────────────────────
def test_daily_rows_scope_hidden_status_and_imports():
    v = FakeVault(hidden={"hid"})
    scope = dr.day_scope("2026-10-26")
    mid = scope["start"]   # inside the day (start is inclusive)
    v.node("in", mid)
    v.node("hid", mid)
    v.node("void", mid, status="voided")
    v.node("imp", mid, session="import-2026")
    v.node("next", scope["end"])   # end is exclusive
    assert [r["id"] for r in dr.daily_rows(v, scope)] == ["in"]


def test_conversation_pages_after_filtering_and_reports_continuation():
    v = FakeVault(hidden={"t1"})
    for i in range(305):
        v.node(f"t{i}", f"2026-10-26T12:{i // 60:02d}:{i % 60:02d}+00:00", text=f"turn {i}")
    v.node("note", "2026-10-26T12:00:00+00:00", kind="decision")
    first = dr.conversation(v, "s1")
    assert first["total"] == 304 and first["count"] == 300 and first["next_offset"] == 300
    assert first["turns"][0]["id"] == "t0" and first["turns"][1]["id"] == "t2"   # hidden t1 filtered BEFORE slicing
    rest = dr.conversation(v, "s1", offset=300)
    assert rest["count"] == 4 and rest["next_offset"] is None
    assert dr.conversation(v, "s1", offset=-9)["offset"] == 0


def test_conversation_text_falls_back_to_query():
    v = FakeVault()
    v.node("t", "2026-10-26T12:00:00+00:00", text=None, model=None, speaker=None)
    t = dr.conversation(v, "s1")["turns"][0]
    assert t["text"] == "q-t" and t["model"] == "unknown" and t["speaker"] == "agent"


def test_conversation_starts_ignores_hidden_and_non_turns():
    v = FakeVault(hidden={"a1"})
    v.node("a1", "2026-10-26T10:00:00+00:00", session="a")
    v.node("a2", "2026-10-26T11:00:00+00:00", session="a")
    v.node("b0", "2026-10-26T09:00:00+00:00", session="b", kind="decision")
    assert dr.conversation_starts(v, ["a", "b"]) == {"a": "2026-10-26T11:00:00+00:00"}
    assert dr.conversation_starts(v, []) == {}


def test_session_labels_use_recorded_metadata_never_guess():
    v = FakeVault()
    v.conn.execute("insert into sessions values ('c1', 'fixture-claude', 'claude-code', 1)")
    rows = [dict(session="c1", tags='["conversation"]', kind="conversation_turn", model="claude-opus"),
            dict(session="codex-x", tags='["codex"]', kind="conversation_turn", model="gpt"),
            dict(session="mystery", tags="[]", kind="decision", model=None)]
    labels = dr.session_labels(v, rows)
    assert labels["c1"] == dict(account="fixture-claude", harness="claude-code", account_locked=1, origin="Claude")
    assert labels["codex-x"]["origin"] == "Codex" and labels["codex-x"]["account"] is None
    assert labels["mystery"]["origin"] == "Source unknown"


def test_session_labels_on_an_older_schema_without_metadata_columns():
    v = FakeVault(session_columns=("id",))
    labels = dr.session_labels(v, [dict(session="s", tags="[]", kind="decision", model=None)])
    assert labels["s"] == dict(account=None, harness=None, account_locked=None, origin="Source unknown")


# ── project_display.concise_purpose ───────────────────────────────────────────
@pytest.mark.parametrize("row,expected", [
    ({"description": "  Explicit purpose.  ", "why": "ignored."}, "Explicit purpose."),
    ({"why": "First sentence. Second sentence."}, "First sentence."),
    ({"why": "Version 1.2 ships soon. More."}, "Version 1.2 ships soon."),
    ({"why": "x" * 200 + ". tail"}, "Project proposal — review its purpose and evidence."),
    ({"why": "cut off mid-thought because legacy why was trunc"}, "Project proposal — review its purpose and evidence."),
    ({}, "Project proposal — review its purpose and evidence."),
])
def test_concise_purpose(row, expected):
    assert pd.concise_purpose(row) == expected
