"""COPY_ONLY read-only ADE reply verifier for CODEX replies captured by the R3 worker (Claude 33, 2026-11-08). NOT live.

New derivative. The accepted Claude reader (caller-c31ade6 ade_verify_c31, PINS a84d569f) is unchanged; it returns
UNSUPPORTED for provider "codex" by design. This module covers that gap for R3 turn_bindings.

verify_codex_reply(db_path, native_session, msg_id, expected_text, *, scrub, redactor_sha256, account, decode, connect=None)
  -> dict with state:
  VERIFIED     exactly one turn_bindings row (session "codex-<native>", id_namespace "codex_item", msg_id) links to exactly one
               active conversation_turn node of that session, speaker "agent" (the R3 label for a Codex reply) on both, binding redactor = the pinned R3
               redactor, text_repr_sha256 == sha256(stored representation), tags consistent, the session's account equals the
               expected account and is LOCKED, and scrub(expected_text) == the stored representation.
               MEANING: pinned REDACTED-representation equivalence for that binding +
               session + account. It is NOT raw-source equality (two raw inputs that scrub alike both verify), NOT
               authenticated provenance (a writer that rewrites rows consistently can forge), NOT completeness.
  WAITING      supported store, no binding for this msg_id yet (or no such session yet). No saved claim.
  UNSUPPORTED  input shape; user-role entry; a binding made under a different (non-pinned) redactor; an UNLOCKED account
               (valid R3 capture, but never silently ADE-verified under this stricter policy).
  CONFLICT     any inconsistency: capture-table/trigger schema != pinned canonical text, any temp object, account mismatch,
               node/binding mismatch, wrong text, duplicate unbound node claiming the same msg.
  UNAVAILABLE  the DB cannot be opened/read read-only. Never a cached green.
Read path (same discipline as ade_verify_c31; primitives copied verbatim from it): mode=ro URI, attached-database check,
PRAGMA query_only=1, then an authorizer allowing only READ/SELECT/TRANSACTION/FUNCTION, one BEGIN..ROLLBACK snapshot, every
read main-qualified, connection always closed. No Vault constructor, no migration, no writer. No exception text in results.
NOT pinned by this reader: the Vault's own nodes/sessions DDL (same limit as c31ade6).
"""
import hashlib
import json
import os
import sqlite3

PROVIDER = "codex"
NAMESPACE = "codex_item"
AGENT = "agent"  # the R3 parser's label for a Codex AgentMessage (parser_fixture.py:206); never "assistant"
LIMITS = dict(meaning="pinned_redacted_representation_equivalence", raw_source_equality=False,
              provenance_authenticated=False, completeness=None)
BASE = dict(delivery_status=None, source_health=None, tool_completeness=None, cursor_authority=False, write_authority=False,
            provider=PROVIDER, **LIMITS)
# Canonical capture-binding objects: exact text of additive196r3 PROPOSED-OBJECTS.json (= the frozen r3-compat196 fixture).
PINNED = {
    "turn_bindings": ("table", "turn_bindings", "CREATE TABLE turn_bindings (redactor_sha256 TEXT NOT NULL,source_model TEXT,source_phase TEXT,source_speaker TEXT,provenance TEXT,node_id TEXT NOT NULL, session TEXT NOT NULL, id_namespace TEXT NOT NULL, msg_id TEXT NOT NULL, turn_id TEXT, full_ordinal INTEGER, speaker_ordinal INTEGER, speaker TEXT, text_repr_sha256 TEXT, event_time TEXT, transcript_sha256 TEXT, source_line INTEGER, bound_at TEXT NOT NULL, PRIMARY KEY (session, id_namespace, msg_id),UNIQUE(node_id))"),
    "capture_bindings_no_delete": ("trigger", "turn_bindings", "CREATE TRIGGER capture_bindings_no_delete BEFORE DELETE ON turn_bindings BEGIN SELECT RAISE(ABORT,'capture bindings immutable'); END"),
    "capture_bindings_no_update": ("trigger", "turn_bindings", "CREATE TRIGGER capture_bindings_no_update BEFORE UPDATE ON turn_bindings BEGIN SELECT RAISE(ABORT,'capture bindings immutable'); END"),
}
AUTOINDEXES = frozenset(("sqlite_autoindex_turn_bindings_1", "sqlite_autoindex_turn_bindings_2"))
_ALLOW = frozenset((sqlite3.SQLITE_READ, sqlite3.SQLITE_SELECT, sqlite3.SQLITE_TRANSACTION, sqlite3.SQLITE_FUNCTION))


class _Conflict(Exception):
    pass


class _Unsupported(Exception):
    pass


def _c(ok):
    if not ok:
        raise _Conflict()


def _authorizer(action, arg1, arg2, dbname, source):
    return sqlite3.SQLITE_OK if action in _ALLOW else sqlite3.SQLITE_DENY


def _result(state, **kw):
    return dict(BASE, state=state, **kw)


def ro_uri(db_path):
    """file: URI with mode=ro, built without urllib: absolute path, forward slashes, % ? # percent-encoded."""
    p = os.path.abspath(db_path).replace("\\", "/")
    for ch, enc in (("%", "%25"), ("?", "%3F"), ("#", "%23")):
        p = p.replace(ch, enc)
    return "file:" + ("" if p.startswith("/") else "/") + p + "?mode=ro"


def connect_read_only(db_path):
    """DEFAULT opener: SQLite mode=ro (never creates or writes the file at the OS-open level)."""
    return sqlite3.connect(ro_uri(db_path), uri=True, isolation_level=None)


def _schema(conn):
    _c(conn.execute("SELECT count(*) FROM temp.sqlite_master").fetchone()[0] == 0)
    rows = conn.execute("SELECT type, name, tbl_name, sql FROM main.sqlite_master").fetchall()
    names_lower = {}
    for r in rows:
        names_lower.setdefault(r["name"].lower(), []).append(r)
    for name, (typ, tbl, sql) in PINNED.items():
        got = names_lower.get(name.lower(), [])
        _c(len(got) == 1 and (got[0]["type"], got[0]["name"], got[0]["tbl_name"], got[0]["sql"]) == (typ, name, tbl, sql))
    for r in rows:  # nothing else may hang off the binding table (a foreign trigger could block or rewrite rows)
        if r["tbl_name"].lower() == "turn_bindings":
            _c(r["name"] in PINNED or r["name"] in AUTOINDEXES)
    for t in ("nodes", "sessions"):
        _c(len(names_lower.get(t, [])) == 1 and names_lower[t][0]["type"] == "table")


def _read(conn, session, msg_id, expected, scrub, redactor_sha256, account, decode):
    _schema(conn)
    srows = conn.execute("SELECT id, account, account_locked, harness FROM main.sessions WHERE id = ?", (session,)).fetchall()
    _c(len(srows) <= 1)
    if not srows:
        return _result("WAITING")
    s = srows[0]
    _c(s["account"] == account)
    if s["account_locked"] != 1:
        raise _Unsupported("account-not-locked")
    _c(s["harness"] in (None, PROVIDER))
    b = conn.execute("SELECT * FROM main.turn_bindings WHERE session = ? AND id_namespace = ? AND msg_id = ?",
                     (session, NAMESPACE, msg_id)).fetchall()
    tag = "msg:" + msg_id
    claims = [r for r in conn.execute("SELECT id, tags FROM main.nodes WHERE session = ?", (session,)).fetchall()
              if tag in _tags(r["tags"])]
    if not b:
        _c(not claims)  # a node claiming this msg with no binding is an inconsistency, not "not yet"
        return _result("WAITING")
    _c(len(b) == 1)
    b = b[0]
    if b["speaker"] != AGENT:
        raise _Unsupported("user-role-entry" if b["speaker"] == "user" else "speaker")
    if b["redactor_sha256"] != redactor_sha256:
        raise _Unsupported("redactor-pin")
    nodes = conn.execute("SELECT * FROM main.nodes WHERE id = ?", (b["node_id"],)).fetchall()
    _c(len(nodes) == 1)
    n = nodes[0]
    _c(n["session"] == session and n["kind"] == "conversation_turn" and n["speaker"] == AGENT)
    _c(n["status"] in (None, "active"))
    _c([r["id"] for r in claims] == [n["id"]])  # exactly the bound node claims this msg
    tags = _tags(n["tags"])
    _c(tag in tags and "ns:" + NAMESPACE in tags and ("turn:" + b["turn_id"]) in tags)
    try:
        stored = decode(n)
    except Exception:
        raise _Conflict()
    _c(type(stored) is str)
    _c(hashlib.sha256(stored.encode("utf-8", "replace")).hexdigest() == b["text_repr_sha256"])
    try:
        mine = scrub(expected.decode("utf-8"))
    except Exception:
        raise _Unsupported("expected-not-utf8-or-scrub-failed")
    _c(mine == stored)
    return _result("VERIFIED", node_id=n["id"], turn_id=b["turn_id"])


def _tags(raw):
    try:
        v = json.loads(raw) if raw else []
    except Exception:
        raise _Conflict()
    _c(type(v) is list and all(type(x) is str for x in v))
    return v


def verify_codex_reply(db_path, native_session, msg_id, expected_text, *, scrub, redactor_sha256, account, decode,
                       connect=None):
    if not (type(db_path) is str and type(native_session) is str and native_session and type(msg_id) is str and msg_id
            and type(expected_text) is bytes and type(account) is str and type(redactor_sha256) is str
            and len(redactor_sha256) == 64 and callable(scrub) and callable(decode)):
        return _result("UNSUPPORTED", reason="input-shape")
    session = native_session if native_session.startswith("codex-") else "codex-" + native_session
    try:
        conn = (connect_read_only if connect is None else connect)(db_path)
    except Exception:
        return _result("UNAVAILABLE")
    try:
        conn.row_factory = sqlite3.Row
        if any(r[1] not in ("main", "temp") for r in conn.execute("PRAGMA database_list").fetchall()):
            return _result("CONFLICT")
        conn.execute("PRAGMA query_only=1")
        if conn.execute("PRAGMA query_only").fetchone()[0] != 1:
            return _result("UNAVAILABLE")
        conn.set_authorizer(_authorizer)
        conn.execute("BEGIN")
        try:
            return _read(conn, session, msg_id, expected_text, scrub, redactor_sha256, account, decode)
        finally:
            conn.execute("ROLLBACK")
    except _Conflict:
        return _result("CONFLICT")
    except _Unsupported as e:
        return _result("UNSUPPORTED", reason=str(e))
    except Exception:
        return _result("UNAVAILABLE")
    finally:
        try:
            conn.close()
        except Exception:
            pass
