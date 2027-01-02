"""A title is printed as plain text on one line, and stored and given in JSON as written (made-up vaults only)."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

import pytest

from claudron.cli import main

MARKED = "Tea \x1b[1mrules\x07"  #: as the note's header gives it
SHOWN = "Tea \\x1b[1mrules\\x07"  #: as a command prints it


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


def test_capture_names_the_note_that_covers_it_as_plain_text(vault: Path, capsys):
    again = ["capture", "--type", "knowledge", "--title", MARKED, "--body", "At five.", "--no-commit"]
    assert main(["--vault", str(vault), *again]) == 0
    assert f"'{SHOWN}' already covers this" in capsys.readouterr().err
    assert f"'{MARKED}' already covers this" in json.loads(_said(vault, capsys, *again, "--json"))["data"]["reason"]
