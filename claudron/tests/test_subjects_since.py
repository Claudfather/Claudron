"""``subjects --since``: what was created lately, newest first, with the day (made-up vaults only).

The day is the note's ``created``, read from the note itself: the index holds only ``updated``, which moves
whenever a note is touched again.
"""

from __future__ import annotations

import json
from datetime import date, timedelta
from pathlib import Path

import pytest

from claudron import CAPABILITIES, cli
from claudron.cli import main

FORMS = "--since takes a number of days such as 30d, or a date such as 2026-12-01\n"

#: The entry ``subjects --json`` gave before ``--since``, and still gives without it.
ENTRY_KEYS = {"title", "path", "type", "aliases", "sections", "tags", "maturity", "trust", "source_type", "kind",
              "relations", "tier", "updated", "score", "match_type", "exact"}


@pytest.fixture(autouse=True)
def _one_day(monkeypatch):
    """Hold today still for the notes and the command, so a day that changes in the middle changes nothing."""
    class Still(date):
        @classmethod
        def today(cls):
            return cls(2026, 6, 15)

    monkeypatch.setattr(cli, "date", Still)


def _day(back: int) -> str:
    return (cli.date.today() - timedelta(days=back)).isoformat()


def _note(vault: Path, name: str, title: str, created: str | None, *, folder: str = "_shared/decisions",
          kind: str = "") -> None:
    """A made-up decision note. Every one was updated today, so only ``created`` can tell them apart."""
    head = [f"title: {title}", "type: decision", "status: ratified"]
    head += [f"created: {created}"] if created is not None else []
    head += [f"kind: {kind}"] if kind else []
    head += [f"updated: {_day(0)}"]
    target = vault / folder
    target.mkdir(parents=True, exist_ok=True)
    (target / f"{name}.md").write_text("\n".join(["---", *head, "---", "", f"# {title}", "", "## Decision", ""]))


def _line(day: str, title: str, path: str) -> str:
    return f"  created {day}  {title:<40s} {path}  [Decision]\n"


def _run(vault: Path, capsys, *words: str) -> tuple[int, str, str]:
    code = main(["--vault", str(vault), "subjects", *words])
    out = capsys.readouterr()
    return code, out.out, out.err


def _data(vault: Path, capsys, *words: str) -> dict:
    code, out, _ = _run(vault, capsys, *words, "--json")
    assert code == 0
    return json.loads(out)["data"]


def _titles(vault: Path, capsys, *words: str) -> list[str]:
    return [s["title"] for s in _data(vault, capsys, *words)["subjects"]]


def test_since_lists_the_window_newest_first_with_the_created_day(vault_dir: Path, capsys):
    _note(vault_dir, "older", "Older", _day(10))
    _note(vault_dir, "newer-b", "Newer B", _day(2))
    _note(vault_dir, "newer-a", "Newer A", _day(2))
    _note(vault_dir, "long-ago", "Long Ago", _day(90))  # updated today, like every note here
    code, out, err = _run(vault_dir, capsys, "--type", "decision", "--since", "30d")
    assert (code, err) == (0, "")
    assert out == (_line(_day(2), "Newer A", "_shared/decisions/newer-a.md")
                   + _line(_day(2), "Newer B", "_shared/decisions/newer-b.md")
                   + _line(_day(10), "Older", "_shared/decisions/older.md"))


def test_the_first_day_of_the_window_is_whole_and_the_day_before_is_out(vault_dir: Path, capsys):
    _note(vault_dir, "edge", "Edge", _day(30))
    _note(vault_dir, "past", "Past", _day(31))
    assert _titles(vault_dir, capsys, "--since", "30d") == ["Edge"]
    assert _titles(vault_dir, capsys, "--since", _day(31)) == ["Edge", "Past"]
    assert _titles(vault_dir, capsys, "--since", _day(29)) == []


def test_a_day_in_the_future_is_listed_on_top(vault_dir: Path, capsys):
    _note(vault_dir, "now", "Now", _day(0))
    _note(vault_dir, "ahead", "Ahead", _day(-5))
    assert _titles(vault_dir, capsys, "--since", "1d") == ["Ahead", "Now"]


def test_without_since_the_lines_and_the_json_are_as_before(vault_dir: Path, capsys):
    _note(vault_dir, "zulu", "Zulu", _day(1))
    _note(vault_dir, "alpha", "Alpha", _day(90))
    _note(vault_dir, "undated", "Undated", None)
    code, out, err = _run(vault_dir, capsys, "--type", "decision")
    assert (code, err) == (0, "")
    assert out == "".join(f"  {title:<40s} _shared/decisions/{title.lower()}.md  [Decision]\n"
                          for title in ("Alpha", "Undated", "Zulu"))
    data = _data(vault_dir, capsys, "--type", "decision")
    assert set(data) == {"type", "subjects"}
    assert [set(s) for s in data["subjects"]] == [ENTRY_KEYS] * 3


def test_since_json_adds_the_first_day_the_count_and_each_day(vault_dir: Path, capsys):
    _note(vault_dir, "older", "Older", _day(10))
    _note(vault_dir, "newer", "Newer", _day(2))
    data = _data(vault_dir, capsys, "--type", "decision", "--since", "30d")
    assert set(data) == {"type", "since", "undated", "subjects"}
    assert (data["type"], data["since"], data["undated"]) == ("decision", _day(30), 0)
    assert [(s["title"], s["created"]) for s in data["subjects"]] == [("Newer", _day(2)), ("Older", _day(10))]
    assert set(data["subjects"][0]) == ENTRY_KEYS | {"created"}


def test_a_note_without_a_readable_created_date_is_counted(vault_dir: Path, capsys):
    _note(vault_dir, "good", "Good", _day(2))
    _note(vault_dir, "none", "None Given", None)
    _note(vault_dir, "words", "In Words", "last week")
    _note(vault_dir, "impossible", "Impossible", "'2026-13-45'")
    _note(vault_dir, "number", "A Number", "20261201")
    code, out, err = _run(vault_dir, capsys, "--type", "decision", "--since", "30d")
    assert (code, out) == (0, _line(_day(2), "Good", "_shared/decisions/good.md"))
    assert err == ("4 notes have no created date that can be read and are not in this list "
                   "(`claudron validate` names them)\n")
    assert _data(vault_dir, capsys, "--since", "30d")["undated"] == 4
    main(["--vault", str(vault_dir), "validate"])  # the line says it names them: it must
    named = "".join(capsys.readouterr())
    assert all(f"_shared/decisions/{name}.md" in named for name in ("none", "words", "impossible", "number"))


def test_one_undated_note_is_said_in_the_singular_also_when_nothing_is_listed(vault_dir: Path, capsys):
    _note(vault_dir, "none", "None Given", None)
    code, out, err = _run(vault_dir, capsys, "--type", "decision", "--since", "7d")
    assert (code, out) == (0, "")
    assert err == (f"no matching note has a created date on or after {_day(7)}\n"
                   "1 note has no created date that can be read and is not in this list "
                   "(`claudron validate` names it)\n")


def test_nothing_in_the_window_says_so_and_exits_0(vault_dir: Path, capsys):
    _note(vault_dir, "older", "Older", _day(10))
    code, out, err = _run(vault_dir, capsys, "--type", "decision", "--since", "1d")
    assert (code, out, err) == (0, "", f"no matching note has a created date on or after {_day(1)}\n")
    data = _data(vault_dir, capsys, "--type", "decision", "--since", "1d")
    assert (data["subjects"], data["undated"]) == ([], 0)


def test_since_works_with_every_other_filter(vault_dir: Path, capsys):
    _note(vault_dir, "shared", "Shared", _day(1))
    _note(vault_dir, "shaped", "Shaped", _day(2), folder="_shared/decisions/architecture", kind="architecture")
    _note(vault_dir, "local", "Local", _day(3), folder="projects/webapp")
    _note(vault_dir, "old-local", "Old Local", _day(90), folder="projects/webapp")
    assert _titles(vault_dir, capsys, "--since", "30d", "--home", "decision") == ["Shared", "Shaped", "Local"]
    assert _titles(vault_dir, capsys, "--since", "30d", "--kind", "architecture") == ["Shaped"]
    assert _titles(vault_dir, capsys, "--since", "30d", "--project", "webapp") == ["Local"]
    assert _titles(vault_dir, capsys, "--since", "30d", "--type", "knowledge") == []


@pytest.mark.parametrize("value", [
    "24h", "30m", "2w", "0d", "30", "yesterday", "2026-13-01", "20261201", "2026-12-01T00:00:00+01:00", "",
    "9999999d", "999999d",
])
def test_any_other_form_is_refused_with_one_sentence(vault_dir: Path, capsys, value: str):
    for extra in ((), ("--json",)):
        assert _run(vault_dir, capsys, "--since", value, *extra) == (2, "", FORMS)


def test_the_help_says_which_day_and_what_the_list_covers(capsys):
    with pytest.raises(SystemExit) as stop:
        main(["subjects", "--help"])
    assert stop.value.code == 0
    said = " ".join(capsys.readouterr().out.split())
    assert "--since WHEN" in said
    for words in ("30d", "2026-12-01", "created date", "a draft ratified later stands under the day it was written",
                  "only what somebody captured"):
        assert words in said, words


def test_since_is_a_declared_capability():
    assert "subjects-since" in CAPABILITIES
