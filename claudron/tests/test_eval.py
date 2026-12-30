"""Tests for the retrieval eval harness (the G1/F2 instrument).

Uses the `reference_vault` fixture (a writable tmp copy) so a run's index write
never mutates the committed exemplar. The floors are sanity nets against a
`lookup` ranking regression, not a research bar — but they DO guard the metric
the harness exists for (paraphrase recall), not just the easy literal case.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from .eval_harness import format_report, load_seed, run_eval
from .. import session
from ..engine import append_addendum, capture
from ..knowledge import lookup
from ..promote import promote
from ..schema import count_tokens
from ..vault import detect

VALID_KINDS = {"literal", "paraphrase"}


def test_seed_is_well_formed(reference_vault: Path):
    """Seed integrity: required keys present, kind is known, no duplicate
    queries, and each `expects` is a real, reachable (non-hidden) note — the
    class of bug the first run caught (queries targeting a status:superseded
    note that lookup correctly hides)."""
    seed = load_seed()
    vault = detect(reference_vault)
    seen = set()
    held_out = seed["held_out"]
    for text in seed["off_topic"] + held_out["off_topic"]:
        assert text.casefold() not in seen
        seen.add(text.casefold())
    for i, q in enumerate(seed["queries"] + held_out["queries"]):
        assert {"kind", "query", "expects"} <= q.keys(), f"query {i} missing a key"
        assert q["kind"] in VALID_KINDS, f"query {i} has unknown kind {q['kind']!r}"
        text = q["query"].casefold()
        assert text not in seen, f"duplicate query across evaluation sets: {text}"
        seen.add(text)
        assert (reference_vault / q["expects"]).is_file(), \
            f"seed points at a missing note: {q['expects']}"
        # The target must be RETRIEVABLE AT ALL — probe by its own filename stem,
        # which any live note matches. A status:superseded / hidden note returns
        # for nothing, so this catches the seed error the first run hit. (Whether
        # a specific *query* retrieves it is measurement, not integrity — an
        # expected paraphrase miss must not fail here; it shows up in the floors.)
        stem = Path(q["expects"]).stem.replace("-", " ")
        got = [str(r.doc.source_path.relative_to(vault.root))
               for r in lookup(stem, vault, limit=10)]
        assert q["expects"] in got, \
            f"seed target not reachable (hidden/superseded?): {q['expects']}"


def test_recall_floors(reference_vault):
    """Record today's recall and guard a floor per kind so a ranking regression
    fails CI. Baseline (2026-07): overall ~95%, literal 100%, paraphrase 90%."""
    result = run_eval(detect(reference_vault))
    print("\n" + format_report(result))  # visible with -s / on failure
    assert result.precision >= 0.75
    assert result.abstained == result.off_topic == 5
    assert result.briefs["negative"].empty == result.off_topic
    assert result.briefs["positive"].targets >= 12
    assert result.briefs["positive"].hits >= 3
    assert result.total >= 15  # the seed didn't shrink to meaninglessness
    # literal (exact title/tag/body words) must ALL hit — a literal miss is a
    # ranking bug, not a retrieval limitation. At the current seed size this is a
    # zero-miss bar, stated explicitly rather than hidden behind a 0.9x float.
    assert result.kind_recall("literal") == 1.0
    # paraphrase is the metric this harness EXISTS to measure (the F2 trigger).
    # Floor it near baseline so a paraphrase-ranking collapse can't hide behind a
    # high literal score — the exact regression the tool is meant to expose.
    assert result.kind_recall("paraphrase") >= 0.80
    assert result.recall >= 0.85  # overall, near the 0.95 baseline


def test_runner_scores_a_known_hit_and_miss(reference_vault):
    """The runner itself: a query that must hit and one that must miss score
    right (guards the harness, independent of the seed)."""
    vault = detect(reference_vault)
    seed = {"k": 5, "queries": [
        {"kind": "literal", "query": "JWT validation gotchas",
         "expects": "_shared/knowledge/jwt-validation-gotchas.md"},
        {"kind": "literal", "query": "xyzzy nonexistent quux",
         "expects": "_shared/knowledge/jwt-validation-gotchas.md"},
    ]}
    result = run_eval(vault, seed)
    assert result.hits == 1 and result.total == 2
    assert result.misses[0]["query"] == "xyzzy nonexistent quux"
    assert result.briefs["positive"].hits == 1
    assert result.briefs["positive"].targets == 2


def test_absent_comparison_target_is_a_miss(empty_vault):
    seed = {"queries": [{"query": "poster", "expects": "_shared/knowledge/poster.md"}]}
    result = run_eval(detect(empty_vault), seed)
    assert result.hits == 0 and len(result.misses) == 1
    assert result.briefs["positive"].targets == 0  # review status unknown
    assert result.briefs["positive"].empty == 1


def test_held_out_paraphrases(reference_vault):
    """Measure a disjoint sample without tuning the original floors to it."""
    held = load_seed()["held_out"]
    result = run_eval(detect(reference_vault), held)
    print("\nHeld out\n" + format_report(result))
    assert result.briefs["paraphrase"].targets == result.total == 4
    assert result.briefs["negative"].empty == result.off_topic == 3


def test_rendered_sources_and_cost(reference_vault, monkeypatch):
    vault = detect(reference_vault)
    reviewed = {"query": "JWT validation gotchas", "expects": "_shared/knowledge/jwt-validation-gotchas.md"}
    unrated = {"query": "deploy rollback runbook", "expects": "_shared/runbooks/deploy-rollback-runbook.md"}
    seed = {"queries": [reviewed, unrated], "off_topic": [reviewed["query"]]}
    result = run_eval(vault, seed)
    positives = result.briefs["positive"]
    assert result.hits == 2
    assert (positives.hits, positives.targets, positives.empty) == (1, 1, 1)
    assert result.briefs["negative"].empty == 0  # deliberately mislabeled control
    texts = [session.render_brief(session.recall(vault, query=q["query"])) for q in seed["queries"]]
    assert positives.byte_count == sum(len(text.encode("utf-8")) for text in texts)
    assert positives.tokens == sum(map(count_tokens, texts))

    # An eligible match dropped by the budget cannot earn rendered credit.
    monkeypatch.setattr(session, "BRIEF_TOKEN_BUDGET", 1)
    clipped = run_eval(vault, seed)
    assert clipped.hits == 2
    assert clipped.briefs["positive"].hits == 0
    assert clipped.briefs["negative"].empty == 1


@pytest.mark.parametrize("phase", ["initial", "corrected"])
def test_poster_decision(empty_vault, phase):
    """Scripted two-field decision, using the last explicit pair or a template."""
    def score(text, expected):
        pairs = re.findall(r"copies=(\d+) stock=(\w+)", text)
        chosen = pairs[-1] if pairs else ("12", "white")
        return sum(a == b for a, b in zip(chosen, expected))

    (empty_vault / "projects/mallow").mkdir(parents=True)
    vault = detect(empty_vault)
    saved = capture(vault, note_type="knowledge", title="Mallow poster printing",
                    owner="fixture", project="mallow", body="Festival posters: copies=6 stock=amber.",
                    source_type="session", source_url="session:reed:17", no_commit=True)
    assert saved.written
    note = Path(saved.path)
    assert promote(vault, note, to_maturity="verified", actor="fixture-reviewer").written
    original = session.render_brief(session.recall(vault, project="mallow"))
    target = ("6", "amber")
    assert score(original, target) == 2
    if phase == "corrected":
        assert append_addendum(vault, note, "Correction: copies=4 stock=violet.",
                               asserted_by="user", no_commit=True).written
        target = ("4", "violet")

    brief = session.render_brief(session.recall(vault, project="mallow"))
    print(f"\nScripted poster {phase}: template {score('', target)}/2, brief {score(brief, target)}/2 "
          f"({len(brief.encode('utf-8'))} bytes, {count_tokens(brief)} estimated tokens)")
    assert score("", target) == 0
    assert score(note.read_text(), target) == 2
    if phase == "corrected" and brief == original:
        pytest.xfail("#176: first-line summary still serves the obsolete pair after a correction")
    assert score(brief, target) == 2
