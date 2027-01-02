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
