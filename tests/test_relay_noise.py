"""Relay-noise fixes (2026-11-22, from Antigravity's first review, verified by Claude):
gists skip relay routing headers and keep the substance after a bare title;
fetch demotes WORK:/NOTIFY: relay notes unless the query is a relay lookup;
orient prints the Codex capture-worker warning once."""
from cairn import recall_context as rc
from cairn.vault import _gist_from_text as gist


def test_gist_skips_relay_headers():
    note = ("WORK: Cairn Bug Repair\nFROM: Codex248 (01a1dc26)\nTO: Claude50\n"
            "NOTIFY: YES\nRETURN_REQUIRED: NO\n---\nFixed the redactor window bug; tests green.")
    assert gist(note) == "Fixed the redactor window bug"
    assert gist("NOTIFY: NO\nRETURN_REQUIRED: NO\nOwner adopted the canary.") == "Owner adopted the canary."


def test_gist_headers_only_keeps_original():
    assert gist("WORK: Cairn Bug Repair\nFROM: Codex1\nTO: Claude1").startswith("WORK: Cairn Bug Repair")


def test_gist_keeps_substance_after_bare_title():
    assert gist("CAIRN AUDIT — 1605 open item(s) untouched >21 days").startswith("CAIRN AUDIT — 1605 open")
    assert gist("On it — pulling the numbers now") == "pulling the numbers now"     # opener still peeled


def test_non_relay_notes_unchanged():
    assert gist("WARNING: the vault is locked") == "WARNING: the vault is locked"
    assert gist("chose SQLite over Postgres; local-first, zero ops") == "chose SQLite over Postgres"


def test_coordination_recognises_new_relay_headers():
    assert rc.coordination({"query": "WORK: Cairn Bug Repair FROM: Codex303"})
    assert rc.coordination({"query": "NOTIFY: NO\nRETURN_REQUIRED: NO\nbody"})
    assert rc.coordination({"query": "PROTOCOL: CAIRN_RELAY_V0_6 MARKER: X"})
    assert not rc.coordination({"query": "Decided to keep WORK: items in the tracker"})
    assert not rc.coordination({"query": "TARN autosave fix landed"})


def test_relay_lookups_keep_relay_rank():
    for q in ("Codex999 handoff", "what did Claude 999 say", "REPLY_TO aaaaaaaaa001",
              "Cairn bug repair status", "relay mailbox", "WORK: from Codex"):
        assert rc.coordination_query(q), q
    for q in ("Tarn autosave", "how does the inject gate work", "Gemini galaxy"):
        assert not rc.coordination_query(q), q


def test_version_numbers_are_not_seats():
    # found by Antigravity's review of this file
    for q in ("Gemini 4 setup", "Antigravity 2.0 hooks", "Claude 5 pricing", "Opus 5.5"):
        assert not rc.coordination_query(q), q
    assert rc.coordination_query("Codex 16 notes")       # 2-digit seat still counts


def test_gist_full_envelope_and_unlisted_fields():
    env = ("PROTOCOL: CAIRN_RELAY_V0_6\nMARKER: X\nHANDOFF_TOKEN: abc\nFROM: Codex1\n"
           "---END_CONTROL---\nThe real body sentence here.")
    assert gist(env) == "The real body sentence here."
    work = "WORK: Cairn Bug Repair\nFROM: Codex1\nHANDOFF_TOKEN: abc\nTO: Claude1\nThe body."
    assert gist(work) == "The body."
    keep = "WORK: Cairn Bug Repair\nFROM: Codex1\nWARNING: vault locked for 7 minutes"
    assert gist(keep) == "WARNING: vault locked for 7 minutes"


def test_fetch_ranks_relay_after_real_notes_but_keeps_it(tmp_path, monkeypatch):
    """End to end through fetch_pack (Antigravity asked for this): a WORK: note
    sorts after a real note for an ordinary query, is still returned, and keeps
    first place for a relay lookup."""
    import json
    from cairn import vault as vaultmod, retrieve, garden
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("CAIRN_CAPTURE", "0")
    monkeypatch.setattr(garden, "PROJECTS", {})
    v = vaultmod.Vault(db_path=tmp_path / "t.db")
    v.conn.execute("INSERT INTO sessions(id,account,started_at) VALUES('owner','A','2026-10-01T00:00:00Z')")
    for nid, text in (("000-relay", "WORK: Cairn Bug Repair\nFROM: Codex316\nTO: Claude74\nTarn autosave handoff details."),
                      ("zzz-tarn", "Tarn autosave fix landed on main.")):
        v.conn.execute("INSERT INTO nodes(id,session,kind,query,output_preview,episodic_text,timestamp,tags,speaker) "
                       "VALUES(?,?,?,?,?,?,?,?,?)", (nid, "owner", "decision", text, text, text,
                                                      "2026-10-05T00:00:00+00:00", json.dumps([]), "agent"))
    v.conn.commit()
    v.record_shown = lambda ids, **kw: None
    # deterministic "semantic" order: relay first, so only the demotion can move it
    v.query_episodic = lambda query, k, **kw: [dict(r) for r in v.conn.execute(
        "SELECT * FROM nodes WHERE status != 'void' ORDER BY id LIMIT ?", (k,))]
    ids = [r["id"] for r in retrieve.fetch_pack("Tarn autosave", vault=v, max_bytes=6000)["results"]]
    assert ids.index("zzz-tarn") < ids.index("000-relay")       # demoted, not hidden
    ids = [r["id"] for r in retrieve.fetch_pack("Codex316 handoff", vault=v, max_bytes=6000)["results"]]
    assert ids[0] == "000-relay"                                 # relay lookup keeps rank
    v.conn.close()


def test_orient_has_one_worker_block():
    import inspect
    from cairn import mcp_server
    src = inspect.getsource(mcp_server._tool_orient)
    assert src.count("head = worker_summary(worker)") == 1
