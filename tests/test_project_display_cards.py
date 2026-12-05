"""project_display.find_project_names / registry_cards: read-only project card evidence. Synthetic rows only;
the registry and review folds are replaced by fixed dicts so only project_display's own logic is under test."""
import json
import sqlite3
from types import SimpleNamespace

import pytest

from cairn import project_display as pd
from cairn import project_review, registry

WHY_LONG = "x" * 300                      # legacy why cut off at 300 characters, no sentence end


def state(slug, *, status="proposed", name=None, aliases=(), query_aliases=(), why="Finds stale notes.",
          evidence=0, review=None, description=None):
    out = dict(slug=slug, name=name or slug.title(), status=status, aliases=list(aliases),
               query_aliases=list(query_aliases), why=why, evidence=evidence)
    if review is not None:
        out["review"] = review
    if description is not None:
        out["description"] = description
    return out


@pytest.fixture
def vault():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE nodes (id TEXT, status TEXT, tags TEXT)")
    yield SimpleNamespace(conn=conn)
    conn.close()


def add(vault, nid, tags, status="active"):
    vault.conn.execute("INSERT INTO nodes VALUES (?,?,?)",
                       (nid, status, tags if isinstance(tags, str) or tags is None else json.dumps(tags)))


def use(monkeypatch, states, reviews=None):
    monkeypatch.setattr(registry, "rows", lambda v: {s["slug"]: s for s in states})
    monkeypatch.setattr(project_review, "reviews", lambda v, by_node=False: reviews or {})


# ── find_project_names ────────────────────────────────────────────────────────
def test_exact_normalised_match_on_name_slug_or_query_alias(monkeypatch, vault):
    use(monkeypatch, [state("tee-sheet", name="TeeSheet Pro", query_aliases=["golf booking"])])
    for q in ("teesheet pro", "TEESHEET-PRO!", "tee sheet", "Golf  Booking"):
        assert [r["slug"] for r in pd.find_project_names(vault, q)] == ["tee-sheet"], q
    assert pd.find_project_names(vault, "golf") == []           # partial words never match


def test_member_aliases_do_not_drive_name_lookup(monkeypatch, vault):
    use(monkeypatch, [state("tee-sheet", aliases=["golf"])])
    assert pd.find_project_names(vault, "golf") == []


@pytest.mark.parametrize("q", ["", "   ", "!!!", "_"])
def test_empty_or_punctuation_only_query_returns_nothing(monkeypatch, vault, q):
    use(monkeypatch, [state("tee-sheet")])
    assert pd.find_project_names(vault, q) == []


def test_only_live_statuses_are_returned(monkeypatch, vault):
    use(monkeypatch, [state("p", name="Same", status="proposed"), state("r", name="Same", status="revived"),
         state("b", name="Same", status="blessed"), state("d", name="Same", status="dismissed"),
         state("m", name="Same", status="merged")])
    assert sorted(r["slug"] for r in pd.find_project_names(vault, "same")) == ["b", "p", "r"]


def test_result_shape_uses_concise_purpose_and_ignores_non_string_aliases(monkeypatch, vault):
    use(monkeypatch, [state("tee-sheet", query_aliases=[None, 7, "tee time"], why="Books tee times. And more.")])
    [r] = pd.find_project_names(vault, "tee time")
    assert r == dict(slug="tee-sheet", name="Tee-Sheet", status="proposed", description="Books tee times.")


# ── registry_cards ────────────────────────────────────────────────────────────
def test_cards_count_matching_records_by_slug_and_member_aliases(monkeypatch, vault):
    use(monkeypatch, [state("tee-sheet", aliases=["golf"], evidence=2)])
    add(vault, "n1", ["tee-sheet"]); add(vault, "n2", ["golf", "tee-sheet"]); add(vault, "n3", ["golf"])
    add(vault, "n4", ["other"]); add(vault, "n5", ["tee-sheet"], status="voided")
    add(vault, "n6", "{bad json"); add(vault, "n7", json.dumps({"tee-sheet": 1})); add(vault, "n8", None)
    add(vault, "n9", [5, "golf"])
    [card] = pd.registry_cards(vault)
    assert card["matching_records"] == 4 and card["other_matching_records"] == 4   # n1 n2 n3 n9; no review
    assert card["display_description"] == "Finds stale notes." and card["review_reason"] == "Finds stale notes."
    assert not card["legacy_summary_truncated"] and card["slug"] == "tee-sheet"


def test_only_the_explicitly_linked_review_of_the_same_family_counts(monkeypatch, vault):
    rev = {"r1": dict(family="fam-a", reason="Reviewed: real project.", evidence=[dict(id="n1"), dict(id="zz")])}
    add(vault, "n1", ["tee-sheet"]); add(vault, "n2", ["tee-sheet"])
    use(monkeypatch, [state("tee-sheet", review=dict(node_id="r1", family="fam-a",
        summary=dict(sessions=1, days=1, accounts=["FixtureAccount"])))], rev)
    [card] = pd.registry_cards(vault)
    assert card["review_reason"] == "Reviewed: real project."
    assert card["matching_records"] == 2 and card["other_matching_records"] == 1
    use(monkeypatch, [state("tee-sheet", review=dict(node_id="r1", family="fam-b"))], rev)    # family mismatch
    [card] = pd.registry_cards(vault)
    assert card["review_reason"] == "Finds stale notes." and card["other_matching_records"] == 2
    use(monkeypatch, [state("tee-sheet")], rev)                                               # no link at all
    assert pd.registry_cards(vault)[0]["other_matching_records"] == 2


def test_review_without_reason_falls_back_to_legacy_why(monkeypatch, vault):
    use(monkeypatch, [state("tee-sheet", review=dict(node_id="r1", family="f"))],
        {"r1": dict(family="f", evidence=[])})
    assert pd.registry_cards(vault)[0]["review_reason"] == "Finds stale notes."


def test_truncated_legacy_why_is_flagged_and_gets_the_generic_purpose(monkeypatch, vault):
    use(monkeypatch, [state("a", why=WHY_LONG), state("b", why=WHY_LONG[:299] + "."), state("c", why=None)])
    cards = {c["slug"]: c for c in pd.registry_cards(vault)}
    assert cards["a"]["legacy_summary_truncated"]
    assert cards["a"]["display_description"] == "Project proposal — review its purpose and evidence."
    assert not cards["b"]["legacy_summary_truncated"]                       # ends a sentence: complete
    assert not cards["c"]["legacy_summary_truncated"] and cards["c"]["review_reason"] == ""


def test_cards_sort_by_evidence_descending_and_keep_registry_fields(monkeypatch, vault):
    use(monkeypatch, [state("low", evidence=1), state("none"), state("high", evidence=9, description="Explicit.")])
    cards = pd.registry_cards(vault)
    assert [c["slug"] for c in cards] == ["high", "low", "none"]
    assert cards[0]["display_description"] == "Explicit." and cards[0]["evidence"] == 9


def test_empty_registry_gives_no_cards(monkeypatch, vault):
    use(monkeypatch, [])
    add(vault, "n1", ["tee-sheet"])
    assert pd.registry_cards(vault) == []
