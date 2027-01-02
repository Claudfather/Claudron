"""A title is printed as plain text on one line, and stored and given in JSON as written (made-up vaults only)."""

from __future__ import annotations

import io
import json
import unicodedata
from pathlib import Path

import pytest

from claudron.cli import main
from claudron.runs import RunError
from claudron.schema import Finding
from claudron.vault import IDENTITY_FILE, identity_text

MARKED = "Tea \x1b[1mrules\x07"  #: as the note's header gives it
SHOWN = "Tea \\x1b[1mrules\\x07"  #: as a command prints it
PATH = "_shared/knowledge/cups\x1b[1m\x07.md"  #: the same two marks in the name of a note's file
PATH_SHOWN = "_shared/knowledge/cups\\x1b[1m\\x07.md"


def _note(root: Path, path: str, title: str, *more: str, body: str = "Tea at four.") -> None:
    note = root / path
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text("\n".join(["---", f"title: {json.dumps(title)}", "type: knowledge", "status: current", "owner: t",
                               "created: 2026-09-01", "updated: 2026-09-01", *more, "---", "", body, ""]))


@pytest.fixture
def vault(empty_vault: Path) -> Path:
    _note(empty_vault, "_shared/knowledge/tea.md", MARKED, "maturity: verified", "tags: [tea]")
    _note(empty_vault, "_shared/knowledge/plan.md", "Atlas plan", "maturity: verified", body="See [[tea]].")
    _note(empty_vault, "projects/atlas/tea-here.md", f"{MARKED} here", "maturity: verified")
    _note(empty_vault, "projects/atlas/tea-draft.md", f"{MARKED} draft", "maturity: draft")
    return empty_vault


def _said(vault: Path, capsys, *words: str) -> str:
    assert main(["--vault", str(vault), *words]) == 0
    return capsys.readouterr().out


def _rows(capsys, start: str) -> list[str]:
    """The printed rows that begin with ``start``, on either stream, once no row holds a control character."""
    said = capsys.readouterr()
    rows = f"{said.out}\n{said.err}".split("\n")
    assert not [row for row in rows for mark in row if unicodedata.category(mark) == "Cc"], rows
    return [row for row in rows if row.startswith(start)]


PRINTS_A_TITLE = pytest.mark.parametrize("words, times", [
    (["lookup", "tea rules"], 3),
    (["lookup", "tea rules", "--choices"], 1),
    (["lookup", "tea rules", "--project", "atlas"], 3),
    (["related", "plan"], 1),
    (["subjects", "--project", "atlas"], 2),
    (["subjects", "--project", "atlas", "--since", "2026-01-01"], 2),
    (["resolve", "--name", "tea rules", "--project", "atlas"], 2),
    (["recall", "--project", "atlas"], 2),
])


@PRINTS_A_TITLE
def test_a_command_writes_out_what_a_title_cannot_print(vault: Path, capsys, words: list[str], times: int):
    said = _said(vault, capsys, *words)
    assert said.count(SHOWN) == times, said
    assert not [mark for mark in said if unicodedata.category(mark) == "Cc" and mark != "\n"]


@pytest.mark.parametrize("words", [["lookup", "tea rules"], ["related", "plan"], ["subjects"],
                                   ["resolve", "--name", "tea rules"], ["recall", "--project", "atlas"]])
def test_json_has_the_title_as_written(vault: Path, capsys, words: list[str]):
    def titles(value: object) -> list[str]:
        if isinstance(value, dict):
            return [v for k, v in value.items() if k == "title"] + [t for v in value.values() for t in titles(v)]
        return [t for v in value for t in titles(v)] if isinstance(value, list) else []

    shown = titles(json.loads(_said(vault, capsys, *words, "--json")))
    assert [title for title in shown if title.startswith(MARKED)] and not [title for title in shown if SHOWN in title]


@pytest.mark.parametrize("title", ["Tee um vier \u2013 caf\u00e9", "\u8336\u306e\u898f\u5247", r"C:\new\x1b"])
def test_every_other_title_is_printed_as_it_is(empty_vault: Path, capsys, title: str):
    _note(empty_vault, "projects/atlas/tea.md", title, "maturity: verified", "aliases: [tea rules]")
    for words in (["lookup", "tea rules", "--project", "atlas"], ["subjects"], ["resolve", "--name", "tea rules"],
                  ["recall", "--project", "atlas"]):
        assert title in _said(empty_vault, capsys, *words), words


def test_validate_names_a_title_two_notes_share_as_plain_text(vault: Path, capsys):
    _note(vault, "_shared/knowledge/tea-again.md", MARKED, "maturity: verified")
    assert f"'{SHOWN.lower()}' is claimed by 2 notes" in _said(vault, capsys, "validate")
    messages = [finding["message"] for finding in json.loads(_said(vault, capsys, "validate", "--json"))["warnings"]]
    assert [message for message in messages if MARKED.lower() in message]


def test_validate_quotes_an_unreadable_header_over_several_lines(vault: Path, capsys):
    (vault / "_shared/knowledge/odd.md").write_text("---\ntitle: Tea: at four: here\n\ttype: knowledge\n---\n\nTea.\n")
    assert main(["--vault", str(vault), "validate"]) == 1
    said = capsys.readouterr().out
    assert "\n    title: Tea: at four: here\n" in said and "\\n" not in said


def test_links_names_a_broken_link_as_plain_text(vault: Path, capsys):
    _note(vault, "_shared/knowledge/cups.md", "Cups", "maturity: verified", body=f"See [[{MARKED} gone]].")
    assert f"  [[{SHOWN} gone]]  " in _said(vault, capsys, "links")
    broken = json.loads(_said(vault, capsys, "links", "--json"))["data"]["broken"]
    assert [row["target"] for row in broken] == [f"{MARKED} gone"]


@pytest.mark.parametrize("words, start", [
    (["links", "--orphans"], "  _shared/"),
    (["related", "Cups"], "no notes linked to "),
    (["promote", "Cups", "--to", "verified", "--by", "t"], "unchanged: "),
    (["promote", "Cups", "--to", "canonical", "--by", "t"], "promoted: "),
    (["capture", "--type", "knowledge", "--title", "Cups", "--body", "At five.", "--no-commit"], "suggest_update: "),
    (["capture", "--update", PATH, "--body", "At five.", "--asserted-by", "user", "--no-commit"], "updated: "),
    (["amend", "--stdin", "--no-commit"], "updated: "),
])
def test_a_command_writes_out_what_a_path_cannot_print(empty_vault: Path, capsys, monkeypatch, words: list[str],
                                                       start: str):
    _note(empty_vault, PATH, "Cups", "maturity: verified")
    alias = {"note": "Cups", "op": "add_alias", "alias": "mugs", "asserted_by": "user"}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(alias)))  # only amend reads it
    assert main(["--vault", str(empty_vault), *words]) == 0
    (row,) = _rows(capsys, start)
    assert PATH_SHOWN in row


def test_amend_names_the_note_that_has_the_alias_as_plain_text(empty_vault: Path, capsys, monkeypatch):
    _note(empty_vault, PATH, "Cups", "maturity: verified", "aliases: [mugs]")
    _note(empty_vault, "_shared/knowledge/plan.md", "Atlas plan", "maturity: draft")
    alias = {"note": "Atlas plan", "op": "add_alias", "alias": "mugs"}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(alias)))
    assert main(["--vault", str(empty_vault), "amend", "--stdin", "--no-commit"]) == 2
    assert _rows(capsys, "alias ") == [f"alias 'mugs' is already a name of {PATH_SHOWN}"]


def test_status_names_a_note_with_conflict_marks_as_plain_text(empty_vault: Path, capsys):
    _note(empty_vault, PATH, "Cups", body="<<<<<<< HEAD\nFour.\n=======\nFive.\n>>>>>>> other")
    assert main(["--vault", str(empty_vault), "status"]) == 0
    (row,) = _rows(capsys, "warning: quarantined ")
    assert row.endswith(PATH_SHOWN)


def test_index_names_what_it_kept_of_a_page_as_plain_text(empty_vault: Path, capsys):
    _note(empty_vault, "_shared/knowledge/plan.md", "Atlas plan")
    page = empty_vault / "_shared/knowledge/INDEX.md"
    assert main(["--vault", str(empty_vault), "index", "--navigation"]) == 0
    page.write_text(f"{page.read_text()}\n- [{MARKED}](gone.md) \u2014 by hand\n")
    capsys.readouterr()
    assert main(["--vault", str(empty_vault), "index", "--navigation"]) == 0
    (row,) = _rows(capsys, "    dropped from ")
    assert SHOWN in row


def test_tags_prints_a_tag_as_plain_text(empty_vault: Path, capsys):
    mark = "\x1b[1m\x07"
    registry = {"tags": {f"tech:tea{mark}": {"status": "active", "aliases": [f"tea{mark}"]}, f"odd{mark}": {}}}
    (empty_vault / "_shared/TAGS.yaml").write_text(json.dumps(registry))
    _note(empty_vault, "_shared/knowledge/cups.md", "Cups", f"tags: {json.dumps([f'tea{mark}', f'tech:cup{mark}'])}")
    assert main(["--vault", str(empty_vault), "tags"]) == 0
    rows = _rows(capsys, "  ")
    assert [row.split()[0] for row in rows] == ["tech:tea\\x1b[1m\\x07", "unregistered:", "in", "problem:"]
    assert all("\\x1b[1m\\x07" in row for row in rows)
    assert main(["--vault", str(empty_vault), "tags", "--resolve", f"tea{mark}"]) == 0
    assert _rows(capsys, "tea") == ["tea\\x1b[1m\\x07 \u2192 tech:tea\\x1b[1m\\x07"]


@pytest.mark.parametrize("words", [["promote", "Cups", "--to", "verified", "--by", "t"],
                                   ["capture", "--update", PATH, "--body", "At five.", "--no-commit"],
                                   ["amend", "--stdin", "--no-commit"]])
def test_a_refused_write_names_a_word_of_the_header_as_plain_text(empty_vault: Path, capsys, monkeypatch,
                                                                  words: list[str]):
    _note(empty_vault, PATH, "Cups", "maturity: draft")
    note = empty_vault / PATH
    note.write_text(note.read_text().replace("type: knowledge", 'type: "know\\x1bledge"'))
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"note": "Cups", "op": "add_alias", "alias": "mugs"})))
    assert main(["--vault", str(empty_vault), *words]) == 1
    (row,) = _rows(capsys, "[E002] ")
    assert "unknown type 'know\\x1bledge'" in row


@pytest.mark.parametrize("words", [
    ["promote", "Cups", "--to", "verified", "--by", "t"], ["capture", "--update", PATH, "--body", "At five."],
    ["new", "knowledge", "Mugs"],
])
def test_a_write_that_git_refuses_says_so_as_plain_text(empty_vault: Path, capsys, monkeypatch, words: list[str]):
    def refused(vault, paths, *_, **__):
        return [Finding("W108", "warning", PATH, None, None, f"note written but NOT committed ({PATH})")]

    _note(empty_vault, PATH, "Cups", "maturity: draft")
    for name in ("engine._commit_after", "promote._commit_after", "engine.stage_written"):
        monkeypatch.setattr(f"claudron.{name}", refused)
    assert main(["--vault", str(empty_vault), *words]) == 0
    assert f"NOT committed ({PATH_SHOWN})" in "\n".join(_rows(capsys, ""))


@pytest.mark.parametrize("source, start", [
    (["source_type: >-", "  inline"], "[D005] "),  # a header it can't change: the note is named
    ([], "not committed "),  # a note it changed, and git's answer names it
])
def test_doctor_names_a_note_as_plain_text(empty_vault: Path, capsys, monkeypatch, source: list[str], start: str):
    def refused(*_):
        return {"committed": False, "message": "", "error": f"git commit failed: {PATH}"}

    (empty_vault / IDENTITY_FILE).write_text(identity_text("tea", "_shared", fmt=2))
    _note(empty_vault, PATH, "Cups", "maturity: draft", *source, "tags: [origin:session-harvest]")
    monkeypatch.setattr("claudron.doctor._commit", refused)
    assert main(["--vault", str(empty_vault), "doctor", "--fix"]) in (0, 1)
    (row,) = _rows(capsys, start)
    assert PATH_SHOWN in row


def test_revert_run_gives_each_line_of_git_as_plain_text(empty_vault: Path, capsys, monkeypatch):
    def refused(vault, run_id):
        raise RunError(f"the revert of run {run_id} could not be committed: no\nsee {PATH}")

    monkeypatch.setattr("claudron.cli.revert_run", refused)
    assert main(["--vault", str(empty_vault), "revert-run", "r1"]) == 1
    assert _rows(capsys, "see ") == [f"see {PATH_SHOWN}"]


def test_json_has_the_path_as_written(empty_vault: Path, capsys):
    _note(empty_vault, PATH, "Cups", "maturity: verified")
    assert json.loads(_said(empty_vault, capsys, "links", "--json"))["data"]["orphans"] == [PATH]


def test_capture_names_the_note_that_covers_it_as_plain_text(vault: Path, capsys):
    again = ["capture", "--type", "knowledge", "--title", MARKED, "--body", "At five.", "--no-commit"]
    assert main(["--vault", str(vault), *again]) == 0
    assert f"'{SHOWN}' already covers this" in capsys.readouterr().err
    assert f"'{MARKED}' already covers this" in json.loads(_said(vault, capsys, *again, "--json"))["data"]["reason"]
