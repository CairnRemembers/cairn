"""owner_actions: the read-only 'Waiting on you' fold of OWNER_ACTION requests. Synthetic rows only."""
import json

from cairn import owner_actions as oa

STEP = "OWNER_ACTION: key=start-codex; device=desktop; step=Start codex 31; where=Codex app; unlocks=reviews"


def note(nid, lines, *, at="2026-10-27T01:00:00", session="mcp-local-agent-mode-cairn-2026-10-27", tags=("owner-action",),
         kind="decision", status="active", agent_id=None, marker="M1", sender="Claude8", body="body text"):
    query = "\n".join(["PROTOCOL: CAIRN_RELAY_V0_6", f"MARKER: {marker}", f"FROM: {sender}", *lines,
                       "---END_CONTROL---", body])
    return dict(id=nid, rowid=int(nid[-3:], 16), kind=kind, status=status, session=session, agent_id=agent_id,
                agent_role=None, tags=json.dumps(list(tags)), query=query, timestamp=at)


def ack(nid, uid, parent, at="2026-10-27T02:00:00"):
    return dict(id=nid, status="active", kind="resolved", parent=parent, timestamp=at,
                tags=json.dumps(["owner-action-ack", oa.ACK_UID_PREFIX + uid]))


# ── control block / parse ─────────────────────────────────────────────────────
def test_control_block_requires_protocol_and_terminator():
    assert oa.control_block("PROTOCOL: x\nA: 1\n---END_CONTROL---\nbody") == ["PROTOCOL: x", "A: 1"]
    assert oa.control_block("[Cloud contribution via x]\n\nPROTOCOL: x\n---END_CONTROL---") == ["PROTOCOL: x"]
    assert oa.control_block("hello\nPROTOCOL: x\n---END_CONTROL---") is None     # not LEADING
    assert oa.control_block("PROTOCOL: x\nA: 1") is None                          # unterminated
    assert oa.control_block("PROTOCOL: x\n" + "A: 1\n" * 70 + "---END_CONTROL---") is None   # beyond 60 lines


def test_body_text_never_creates_a_request():
    row = note("aaaaaaaaa001", [], body=STEP)
    assert oa.parse(row)[1] == []


def test_parse_rejects_inactive_turns_derived_and_bad_tags():
    assert oa.parse(note("aaaaaaaaa001", [STEP], status="voided")) is None
    assert oa.parse(note("aaaaaaaaa001", [STEP], kind="conversation_turn")) is None
    assert oa.parse(note("aaaaaaaaa001", [STEP], tags=("owner-action", "consolidated"))) is None
    assert oa.parse(note("aaaaaaaaa001", [STEP], session="consolidation-2026")) is None
    row = note("aaaaaaaaa001", [STEP]); row["tags"] = "{not json"
    assert oa.parse(row) is None


def test_parse_requires_slugs_and_full_request_fields():
    bad = ["OWNER_ACTION: key=Bad Key; device=desktop; step=s; where=w; unlocks=u",
           "OWNER_ACTION: key=k; device=desktop; step=s; where=w",           # no unlocks
           "OWNER_ACTION: key=k; device=; step=s; where=w; unlocks=u"]
    assert oa.parse(note("aaaaaaaaa001", bad))[1] == []


def test_clean_strips_control_characters_and_bounds_length():
    assert oa._clean("a\x00b\nc\x7fd") == "a b c d"
    assert len(oa._clean("x" * 1000)) == 300


def test_provenance():
    assert oa.provenance({"session": "mcp-local-agent-mode-cairn-x"}, []) == "local"
    assert oa.provenance({"session": "mcp-cairn-cloud-bridge-abc"}, []) == "unverified"
    assert oa.provenance({"session": "mcp-x", "agent_id": "cairn-cloud-bridge"}, []) == "unverified"
    assert oa.provenance({"session": "mcp-x"}, ["caller-unverified"]) == "unverified"
    assert oa.provenance({"session": "419b70a2-0000"}, []) == "unverified"


# ── fold ──────────────────────────────────────────────────────────────────────
def test_open_card_then_local_done_verifies():
    rows = [note("aaaaaaaaa001", [STEP]),
            note("aaaaaaaaa002", ["OWNER_ACTION_DONE: key=start-codex; device=desktop; evidence=54714429d562"],
                 at="2026-10-27T01:10:00")]
    [card] = oa.fold(rows)
    assert card["state"] == "verified" and card["closed_by"]["evidence"] == "54714429d562"


def test_unverified_source_cannot_close_a_card():
    rows = [note("aaaaaaaaa001", [STEP]),
            note("aaaaaaaaa002", ["OWNER_ACTION_DONE: key=start-codex; device=desktop; evidence=x"],
                 at="2026-10-27T01:10:00", session="mcp-cairn-cloud-bridge-1")]
    [card] = oa.fold(rows)
    assert card["state"] == "open" and len(card["unverified_claims"]) == 1


def test_supersede_needs_equal_or_higher_trust():
    newer = "OWNER_ACTION: key=start-codex; device=desktop; step=Start codex 32; where=Codex app; unlocks=r; supersedes=aaaaaaaaa001"
    local = oa.fold([note("aaaaaaaaa001", [STEP]), note("aaaaaaaaa002", [newer], at="2026-10-27T01:10:00")])[0]
    assert [r["step"] for r in local["current"]] == ["Start codex 32"] and not local["conflict"]
    bridged = oa.fold([note("aaaaaaaaa001", [STEP]),
                       note("aaaaaaaaa002", [newer], at="2026-10-27T01:10:00", session="mcp-cairn-cloud-bridge-1")])[0]
    assert len(bridged["current"]) == 2 and bridged["conflict"]          # shown as a conflict, never a silent replace


def test_identical_ask_collapses_and_different_ask_conflicts():
    same = oa.fold([note("aaaaaaaaa001", [STEP]), note("aaaaaaaaa002", [STEP], at="2026-10-27T01:10:00")])[0]
    assert len(same["current"]) == 1 and same["asks"] == 2 and not same["conflict"]
    other = STEP.replace("Start codex 31", "Open the Codex app")
    diff = oa.fold([note("aaaaaaaaa001", [STEP]), note("aaaaaaaaa002", [other], at="2026-10-27T01:10:00")])[0]
    assert len(diff["current"]) == 2 and diff["conflict"]


def test_re_ask_after_verified_opens_a_fresh_card():
    done = "OWNER_ACTION_DONE: key=start-codex; device=desktop; evidence=x"
    cards = oa.fold([note("aaaaaaaaa001", [STEP]), note("aaaaaaaaa002", [done], at="2026-10-27T01:10:00"),
                     note("aaaaaaaaa003", [STEP], at="2026-10-27T01:20:00")])
    [card] = cards
    assert card["state"] == "open" and card["reopened"] and card["prior"] == ["aaaaaaaaa001", "aaaaaaaaa002"]


def test_scope_separates_markers_and_devices():
    cards = oa.fold([note("aaaaaaaaa001", [STEP]), note("aaaaaaaaa002", [STEP], marker="M2"),
                     note("aaaaaaaaa003", [STEP.replace("device=desktop", "device=phone")])])
    assert len(cards) == 3


def test_owner_ack_marks_owner_reported_only_for_that_request_and_only_if_newer():
    [card] = oa.fold([note("aaaaaaaaa001", [STEP])])
    uid = card["current"][0]["uid"]
    assert oa.fold([note("aaaaaaaaa001", [STEP])], acks=[ack("bbbbbbbbb001", uid, "aaaaaaaaa001")])[0]["state"] == "owner_reported"
    assert oa.fold([note("aaaaaaaaa001", [STEP])], acks=[ack("bbbbbbbbb001", uid, "ffffffffffff")])[0]["state"] == "open"
    assert oa.fold([note("aaaaaaaaa001", [STEP])],
                   acks=[ack("bbbbbbbbb001", uid, "aaaaaaaaa001", at="2026-10-27T00:00:00")])[0]["state"] == "open"


def test_find_open_request_and_represented_ids():
    cards = oa.fold([note("aaaaaaaaa001", [STEP])])
    uid = cards[0]["current"][0]["uid"]
    card, req = oa.find_open_request(cards, uid)
    assert req["node"] == "aaaaaaaaa001" and oa.find_open_request(cards, "nope") is None
    assert oa.represented_ids(cards) == {"aaaaaaaaa001"}
