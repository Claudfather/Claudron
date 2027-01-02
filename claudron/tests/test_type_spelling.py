"""A note's ``type`` is one word in any capitals: every command reads it the same way (made-up vaults only)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest

from claudron.cli import main
from claudron.engine import ScopeError, append_addendum, capture, resolve_target_dir
from claudron.knowledge import build_index, lookup, related
from claudron.review import review_worklist
from claudron.schema import is_person_note, parse_note, validate_note
from claudron.session import recall
from claudron.subjects import resolve, subjects
from claudron.vault import detect

SPELLED = pytest.mark.parametrize("spelled", ["person", "Person", "PERSON"])


def _note(root: Path, path: str, title: str, note_type: str, body: str = "Tea at four.", **header) -> Path:
    fields = {"title": title, "type": note_type, "status": "current", "maturity": "verified", "owner": "t",
              "created": "2026-09-01", "updated": "2026-09-01", **header}
    note = root / path
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("---\n" + "".join(f"{key}: {value}\n" for key, value in fields.items()) + f"---\n\n{body}\n")
    return note


def _codes(note_type: str, path: str, status: str = "current", body: str = "Kim.") -> list[str]:
    header = {"title": "Kim", "type": note_type, "status": status, "owner": "t", "created": "2026-09-01",
              "updated": "2026-09-01"}
    return [finding.code for finding in validate_note(header, body, strict=False, path=path)]


@SPELLED
def test_the_type_names_a_person_note(spelled: str):
    assert is_person_note({"type": spelled}, "_shared/knowledge/kim.md")
    assert not is_person_note({"type": "knowledge"}, "_shared/knowledge/kim.md")


@SPELLED
def test_lookup_reads_it_in_the_index_and_in_the_text(empty_vault: Path, spelled: str):
    _note(empty_vault, "_shared/knowledge/kim.md", "Kim Example", spelled)
    vault = detect(empty_vault)
    assert lookup("Kim Example", vault) == [] and lookup("tea four", vault) == []


@SPELLED
def test_lookup_reads_it_in_the_note_when_the_index_is_older(empty_vault: Path, spelled: str):
    _note(empty_vault, "_shared/knowledge/kim.md", "Kim Example", "knowledge")
    vault = detect(empty_vault)
    older = build_index(vault)
    assert [hit.doc.title for hit in lookup("Kim Example", vault, read={"index": older})] == ["Kim Example"]
    _note(empty_vault, "_shared/knowledge/kim.md", "Kim Example", spelled)
    assert lookup("Kim Example", vault, tier_b=False, read={"index": older}) == []


@SPELLED
def test_recall_reads_it_in_a_projects_own_notes(empty_vault: Path, spelled: str):
    _note(empty_vault, "projects/atlas/kim.md", "Kim Example", spelled)
    _note(empty_vault, "projects/atlas/plan.md", "Atlas plan", "knowledge")
    assert [note["title"] for note in recall(detect(empty_vault), project="atlas")["notes"]] == ["Atlas plan"]


@SPELLED
def test_the_about_me_note_is_read(empty_vault: Path, monkeypatch, spelled: str):
    monkeypatch.delenv("BOT_NAME", raising=False)
    _note(empty_vault, "_personal/person/me.md", "Me", spelled, "I review on Tuesdays.")
    assert "I review on Tuesdays." in (recall(detect(empty_vault))["me"] or "")


@pytest.mark.parametrize("spelled", ["Person", "PERSON"])
def test_validate_names_the_spelling_and_checks_the_place_all_the_same(spelled: str):
    assert _codes(spelled, "_personal/person/kim.md") == ["E002"]
    assert _codes(spelled, "_shared/knowledge/kim.md") == ["E002", "W109"]


def test_validate_checks_the_status_of_a_type_in_other_capitals():
    assert _codes("Knowledge", "_shared/knowledge/kim.md") == ["E002"]
    assert _codes("Knowledge", "_shared/knowledge/kim.md", "nonsense") == ["E002", "W106"]
    assert _codes("nonsense", "_shared/knowledge/kim.md", "nonsense") == ["E002"]


@pytest.mark.parametrize("spelled", ["Knowledge", "RUNBOOK"])
def test_validate_checks_such_a_note_for_the_shape_of_a_skill(spelled: str):
    assert _codes(spelled, "_shared/knowledge/kim.md", body="## Usage\n\nRun it.") == ["E002", "W103"]
    assert _codes("nonsense", "_shared/knowledge/kim.md", body="## Usage\n\nRun it.") == ["E002"]


@SPELLED
def test_the_place_for_a_new_note_goes_by_the_type(empty_vault: Path, spelled: str):
    vault = detect(empty_vault)
    assert resolve_target_dir(vault, spelled) == (empty_vault / "_personal" / "person").resolve()
    with pytest.raises(ScopeError, match="live in the personal tier"):
        resolve_target_dir(vault, spelled, project="atlas")


@pytest.mark.parametrize("given", ["Knowledge", "Person", "nonsense"])
def test_a_capture_with_another_spelling_is_refused_as_before(empty_vault: Path, given: str):
    result = capture(detect(empty_vault), note_type=given, title="Tea", body="## Usage\n\nAt four.", owner="t",
                     no_commit=True)
    assert result.action == "rejected" and not list(empty_vault.rglob("tea*.md"))
    assert [finding.code for finding in result.errors] == ["E001", "E002", "W101", "E007"]  # not W103, not W109


@SPELLED
def test_a_forced_twin_gives_no_link_to_it(empty_vault: Path, capsys, spelled: str):
    _note(empty_vault, "_shared/knowledge/kim.md", "Kim Example", spelled, "Prefers short replies.")
    assert main(["--vault", str(empty_vault), "capture", "--type", "knowledge", "--title", "Reply style", "--body",
                 "Prefers short replies.", "--owner", "t", "--force", "--no-commit"]) == 0
    capsys.readouterr()
    header, _, _ = parse_note((empty_vault / "_shared/knowledge/reply-style.md").read_text())
    assert "related" not in header


@SPELLED
def test_an_addition_asks_who_asserted_it(empty_vault: Path, spelled: str):
    note = _note(empty_vault, "_shared/knowledge/kim.md", "Kim Example", spelled, maturity="draft")
    with pytest.raises(ScopeError, match="asserted_by: user"):
        append_addendum(detect(empty_vault), note, "Prefers mornings.", no_commit=True)


@SPELLED
def test_a_plain_name_is_no_link_to_it(empty_vault: Path, spelled: str):
    _note(empty_vault, "_shared/knowledge/kim.md", "Kim Example", spelled)
    _note(empty_vault, "_shared/knowledge/plan.md", "Atlas plan", "knowledge", owned_by="[Kim Example]")
    assert related(detect(empty_vault), "_shared/knowledge/plan.md") == []


@SPELLED
def test_the_review_list_leaves_it_out(empty_vault: Path, spelled: str):
    _note(empty_vault, "_shared/knowledge/kim.md", "Kim Example", spelled, status="stale")
    _note(empty_vault, "_shared/knowledge/plan.md", "Atlas plan", "Knowledge", status="stale")
    listed = review_worklist(detect(empty_vault), as_of=date(2026, 11, 1))
    assert [row["path"] for row in listed] == ["_shared/knowledge/plan.md"]


@pytest.mark.parametrize("spelled", ["entity", "Entity"])
def test_a_question_for_one_type_finds_it(empty_vault: Path, spelled: str):
    _note(empty_vault, "_shared/entity/payments.md", "Payments API", spelled)
    vault = detect(empty_vault)
    (found,) = subjects(vault, note_type="entity")
    assert (found.title, found.type) == ("Payments API", spelled)  # shown as written
    assert [hit.title for hit in resolve(vault, "Payments API", note_type="entity")] == ["Payments API"]


@pytest.mark.parametrize("spelled", ["decision", "Decision"])
def test_the_page_of_decisions_holds_it(empty_vault: Path, capsys, spelled: str):
    _note(empty_vault, "projects/atlas/queue.md", "One queue", spelled, "## Decision\n\nWe do it.", status="ratified")
    assert main(["--vault", str(empty_vault), "page", "--project", "atlas", "--type", "decision"]) == 0
    assert "### One queue" in capsys.readouterr().out


@pytest.mark.parametrize("spelled", ["knowledge", "Knowledge"])
def test_a_reviewed_hit_can_be_previewed(empty_vault: Path, spelled: str):
    _note(empty_vault, "_shared/knowledge/tea.md", "Tea rules", spelled)
    (hit,) = lookup("Tea rules", detect(empty_vault))
    assert hit.doc.previewable and hit.doc.note_type == spelled
