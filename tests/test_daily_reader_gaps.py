"""daily_reader coverage: a real DST day boundary, work_source_metadata
decoration, and >300-id batching. In-memory synthetic vaults and a fixed synthetic clock only."""
import json
import sqlite3
from datetime import datetime, timedelta, timezone, tzinfo

import pytest

from cairn import daily_reader as dr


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


# ── a real DST day boundary ───────────────────────────────────────────────────
class _Eastern2026(tzinfo):
    """US Eastern for 2026 only (no tzdata needed): EDT from 2026-03-08 02:00 to 2026-11-01 02:00 local time."""
    def _summer(self, dt):
        local = datetime(dt.year, dt.month, dt.day, dt.hour, dt.minute, dt.second)
        return datetime(2026, 3, 8, 2) <= local < datetime(2026, 11, 1, 2)

    def utcoffset(self, dt):
        return timedelta(hours=-4 if self._summer(dt) else -5)

    def dst(self, dt):
        return timedelta(hours=1 if self._summer(dt) else 0)

    def tzname(self, dt):
        return "EDT" if self._summer(dt) else "EST"


_EASTERN = _Eastern2026()


class _EasternClock(datetime):
    """Stands in for daily_reader's datetime: a naive local .astimezone() resolves in _EASTERN and, like CPython
    with the OS zone, returns a FIXED-offset timezone for that instant (so arithmetic on it keeps that one offset).
    Midnight is never ambiguous in US Eastern (the switch is at 02:00)."""
    @classmethod
    def combine(cls, d, t):
        return cls(d.year, d.month, d.day, t.hour, t.minute, t.second, t.microsecond)

    def astimezone(self, tz=None):
        if tz is None and self.tzinfo is None:
            fixed = timezone(_EASTERN.utcoffset(self), _EASTERN.tzname(self))
            return datetime(self.year, self.month, self.day, self.hour, self.minute, self.second,
                            self.microsecond, tzinfo=fixed)
        return datetime.astimezone(self, tz)


@pytest.fixture
def eastern(monkeypatch):
    monkeypatch.setattr(dr, "datetime", _EasternClock)


@pytest.mark.parametrize("day,start,end,hours,zone,end_offset", [
    ("2026-11-01", "2026-11-01T04:00:00+00:00", "2026-11-02T05:00:00+00:00", 25, "EDT (-0400)", "-0500"),  # DST ends
    ("2026-03-08", "2026-03-08T05:00:00+00:00", "2026-03-09T04:00:00+00:00", 23, "EST (-0500)", "-0400"),  # DST starts
    ("2026-07-04", "2026-07-04T04:00:00+00:00", "2026-07-05T04:00:00+00:00", 24, "EDT (-0400)", "-0400"),
    ("2026-01-15", "2026-01-15T05:00:00+00:00", "2026-01-16T05:00:00+00:00", 24, "EST (-0500)", "-0500"),
])
def test_day_scope_resolves_each_boundary_in_its_own_offset(eastern, day, start, end, hours, zone, end_offset):
    s = dr.day_scope(day)
    assert (s["day"], s["start"], s["end"]) == (day, start, end)
    assert datetime.fromisoformat(s["end"]) - datetime.fromisoformat(s["start"]) == timedelta(hours=hours)
    assert s["timezone"] == "Server local: " + zone and s["end_offset"] == end_offset


def test_daily_rows_keeps_the_extra_hour_on_the_dst_end_day(eastern):
    v = FakeVault()
    scope = dr.day_scope("2026-11-01")
    v.node("before", "2026-11-01T03:59:59+00:00")   # 23:59:59 EDT on Oct 31
    v.node("first", "2026-11-01T04:00:00+00:00")    # 00:00 EDT, start is inclusive
    v.node("late", "2026-11-02T04:30:00+00:00")     # 23:30 EST, inside the 25th hour
    v.node("next", "2026-11-02T05:00:00+00:00")     # 00:00 EST on Nov 2, end is exclusive
    assert [r["id"] for r in dr.daily_rows(v, scope)] == ["first", "late"]


# ── work_source_metadata decoration ───────────────────────────────────────────
def test_work_source_metadata_only_adds_a_display_field():
    vault = FakeVault()
    vault.conn.execute("insert into sessions values ('s1', 'fixture-claude', 'claude-code', 1)")
    vault.node("n1", "2026-10-26T12:00:00+00:00", session="s1", kind="decision")
    vault.node("n2", "2026-10-26T12:00:00+00:00", session="ghost", kind="decision")   # no sessions row
    works = [dict(key="fold-a", source="n1", count=3, trust=-1, actor="Codex", account="claimed-by-work"),
             dict(key="fold-b", source="n2", count=1),
             dict(key="fold-c", source="missing"),
             dict(key="fold-d")]
    payload = dict(works=works, counts={"open": 4}, trust_floor=-1)
    before = json.dumps(payload, sort_keys=True)
    out = dr.work_source_metadata(vault, payload)
    assert json.dumps(payload, sort_keys=True) == before   # the input payload is not mutated
    assert {k: x for k, x in out.items() if k != "works"} == {"counts": {"open": 4}, "trust_floor": -1}
    for got, orig in zip(out["works"], works, strict=True):
        assert {k: x for k, x in got.items() if k != "source_metadata"} == orig   # fold keys, counts, trust, actor kept
    meta = [w["source_metadata"] for w in out["works"]]
    assert meta[0] == dict(session="s1", account="fixture-claude", harness="claude-code", account_locked=1)
    assert meta[1] == dict(session="ghost", account=None, harness=None, account_locked=None)
    assert meta[2] == {} and meta[3] == {}
    assert out["works"][0]["account"] == "claimed-by-work"   # recorded metadata never overwrites the work's own claim


def test_work_source_metadata_on_an_older_schema_adds_empty_metadata():
    vault = FakeVault(session_columns=("id",))
    vault.node("n1", "2026-10-26T12:00:00+00:00", kind="decision")
    assert dr.work_source_metadata(vault, dict(works=[dict(source="n1")])) == dict(works=[dict(source="n1", source_metadata={})])


def test_work_source_metadata_without_works():
    assert dr.work_source_metadata(FakeVault(), dict(counts={})) == dict(counts={}, works=[])


# ── more than 300 ids: batched under a real SQL-variable cap ──────────────────
N = 650   # three chunks: 300 + 300 + 50


@pytest.fixture
def big_vault():
    vault = FakeVault()
    for i in range(N):
        vault.conn.execute("insert into sessions values (?,?,?,?)", (f"s{i}", f"acct{i}", "codex", 0))
        vault.node(f"n{i}", "2026-10-26T12:00:00+00:00", session=f"s{i}")
    for i in range(N):
        vault.node(f"t{i}", f"2026-10-26T13:{i // 60:02d}:{i % 60:02d}+00:00", session="long")
    vault.conn.setlimit(sqlite3.SQLITE_LIMIT_VARIABLE_NUMBER, 300)
    with pytest.raises(sqlite3.OperationalError):   # the cap is real: one unbatched IN over all ids fails
        vault.conn.execute("select id from nodes where id in (" + ",".join("?" * N) + ")", [f"n{i}" for i in range(N)])
    return vault


def test_session_labels_batches_over_300_sessions(big_vault):
    rows = [dict(session=f"s{i}", tags="[]", kind="decision", model=None) for i in range(N)]
    labels = dr.session_labels(big_vault, rows)
    assert len(labels) == N
    assert all(labels[f"s{i}"]["account"] == f"acct{i}" and labels[f"s{i}"]["origin"] == "Codex" for i in range(N))


def test_work_source_metadata_batches_over_300_sources(big_vault):
    out = dr.work_source_metadata(big_vault, dict(works=[dict(source=f"n{i}") for i in range(N)]))
    assert [w["source_metadata"]["account"] for w in out["works"]] == [f"acct{i}" for i in range(N)]


def test_conversation_starts_batches_over_300_sessions(big_vault):
    starts = dr.conversation_starts(big_vault, [f"s{i}" for i in range(N)])
    assert starts == {f"s{i}": "2026-10-26T12:00:00+00:00" for i in range(N)}


def test_conversation_pages_stay_under_the_cap(big_vault):
    first = dr.conversation(big_vault, "long")
    middle = dr.conversation(big_vault, "long", offset=first["next_offset"])
    last = dr.conversation(big_vault, "long", offset=middle["next_offset"])
    assert [(p["total"], p["count"], p["next_offset"]) for p in (first, middle, last)] == \
        [(N, 300, 300), (N, 300, 600), (N, 50, None)]
    assert [t["id"] for p in (first, middle, last) for t in p["turns"]] == [f"t{i}" for i in range(N)]
