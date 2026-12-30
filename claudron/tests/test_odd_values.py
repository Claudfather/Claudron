"""One note with a value the YAML loader can't build must not stop the others (made-up vaults only)."""

from __future__ import annotations

import io
import json
import re
from datetime import date
from pathlib import Path

import pytest
import yaml

from claudron.cli import main
from claudron.schema import parse_note
from claudron.vault import parse_frontmatter

#: Bare words YAML takes for a date, a time or a number, and then can't build.
BARE = {"month": "2026-13-45", "day": "2026-02-30", "hour": "2026-12-30 25:00:00",
        "zone": "2026-12-30T10:00:00+99:00", "year-zero": "0000-01-01", "hex": "0x_", "binary": "0b_",
        "huge": "9" * 5000}
#: Values tagged by hand that their tag can't take, and nesting deeper than the loader can follow.
BROKEN = {"int": "!!int no", "empty-int": "!!int ''", "bool": "!!bool maybe", "timestamp": "!!timestamp no",
          "deep": "[" * 3000}
#: Odd values a command that rewrites a note must leave as the person wrote them.
KEPT = ("created: 2026-13-45", "expires: 2026-02-30", "last_verified: 2026-12-30 25:00:00", "count: 0x_")


def _text(value: str, title: str = "Odd Choice") -> str:
    return (f"---\ntitle: {title}\ntype: decision\nstatus: ratified\ntags: [odd]\ncreated: {value}\n---\n\n"
            f"# {title}\n\nGood words.\n")


@pytest.mark.parametrize("value", BARE.values(), ids=BARE)
def test_a_bare_value_that_cant_be_built_reads_as_written_and_the_rest_counts(value: str):
    for fm, body in (parse_frontmatter(_text(value)), parse_note(_text(value))[:2]):
        assert (fm["created"], fm["title"], fm["type"], fm["tags"]) == (value, "Odd Choice", "decision", ["odd"])
        assert "Good words." in body


@pytest.mark.parametrize("value", BROKEN.values(), ids=BROKEN)
def test_a_header_the_loader_cant_build_reads_like_a_broken_one(value: str):
    text = _text(value)
    assert parse_frontmatter(text) == ({}, text)
    fm, body, error = parse_note(text)
    assert (fm, body) == (None, text) and error


@pytest.mark.parametrize("value", ["2026-13-45", "0x_", "!!int no", "!!timestamp no"],
                         ids=["month", "hex", "int", "timestamp"])
def test_one_odd_note_no_longer_stops_the_others(vault_dir: Path, capsys, value: str):
    (vault_dir / "_shared" / "decisions" / "good.md").write_text(_text("2026-11-01", "Good Choice"))
    (vault_dir / "_shared" / "decisions" / "odd.md").write_text(_text(value))
    (vault_dir / "projects" / "webapp").mkdir()
    (vault_dir / "projects" / "webapp" / "local.md").write_text(_text("2026-11-02", "Local Choice"))
    said = {}
    for words in (["lookup", "Good Choice"], ["status"], ["subjects"], ["recall", "--project", "webapp"],
                  ["recall", "--query", "Good"], ["resolve", "--name", "Good Choice"], ["related", "Good Choice"],
                  ["links"], ["doctor"], ["review"], ["validate"],
                  ["capture", "--type", "knowledge", "--title", "Another Thing", "--body", "Made up words.",
                   "--no-commit"]):
        assert main(["--vault", str(vault_dir), *words]) in (0, 1), words
        said[words[0]] = "".join(capsys.readouterr())
    assert "good.md" in said["lookup"]
    assert "_shared/decisions/odd.md" in said["validate"]  # still named


def test_a_title_that_looks_like_an_impossible_date_is_written_quoted(vault_dir: Path, capsys):
    assert main(["--vault", str(vault_dir), "capture", "--type", "knowledge", "--title", "2026-13-45",
                 "--body", "Made up words about nothing much.", "--no-commit"]) == 0
    [path] = vault_dir.rglob("2026-13-45*.md")
    header = path.read_text().split("---")[1]
    assert yaml.safe_load(header)["title"] == "2026-13-45"  # quoted: every earlier version reads it too


@pytest.fixture
def odd_note(vault_dir: Path) -> Path:
    path = vault_dir / "_shared" / "knowledge" / "odd-note.md"
    # The harvest tag makes it a note `doctor --fix` has a line to write into.
    path.write_text("\n".join(["---", "title: Odd Note", "type: knowledge", "status: current", "maturity: draft",
                               "tags: [origin:session-harvest]", *KEPT, "updated: 2026-11-01", "---", "",
                               "# Odd Note", "", "Good words.", "", "## Facts", ""]))
    return path


def _kept(path: Path) -> None:
    lines = path.read_text().splitlines()
    assert [lines.count(line) for line in KEPT] == [1] * len(KEPT), path.read_text()


@pytest.mark.parametrize("writer", ["update", "amend", "promote", "doctor"])
def test_a_command_that_rewrites_the_note_keeps_what_was_written(vault_dir: Path, odd_note: Path, capsys,
                                                                 monkeypatch, writer: str):
    request = {"note": "Odd Note", "op": "append_fact", "section": "Facts", "fact": "A made-up fact.",
               "evidence": {"ref": "session:made-up:1", "date": "2026-11-02"}}
    monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(request)))
    words = {"update": ["capture", "--update", "_shared/knowledge/odd-note.md", "--body", "More words.",
                        "--no-commit"],
             "amend": ["amend", "--stdin", "--no-commit"],
             "promote": ["promote", "Odd Note", "--to", "verified", "--by", "tester"],
             "doctor": ["doctor", "--fix"]}[writer]
    if writer == "doctor":  # an older vault: its pending migration edits this note
        identity = vault_dir / ".claudron-vault"
        identity.write_text(re.sub(r"(?m)^claudron: .*$", "claudron: 2", identity.read_text()))
    before = odd_note.read_text()
    code = main(["--vault", str(vault_dir), *words])
    said = "".join(capsys.readouterr())
    assert odd_note.read_text() != before, said  # each of them did write into the note
    if writer == "doctor":
        assert "source_type: session" in odd_note.read_text().splitlines(), said
    else:
        assert code == 0, said
    _kept(odd_note)


def test_adopting_a_folder_fills_a_missing_updated_and_keeps_the_odd_dates(tmp_path: Path, odd_note: Path):
    note = tmp_path / "docs" / "projects" / "webapp" / "odd-note.md"
    note.parent.mkdir(parents=True)
    note.write_text(odd_note.read_text().replace("updated: 2026-11-01\n", ""))
    assert main(["init", "--adopt", str(tmp_path / "docs")]) == 0
    assert "\nupdated: " in note.read_text()
    _kept(note)


def test_a_write_stamps_updated_over_an_odd_one_as_over_any_other(vault_dir: Path, odd_note: Path, capsys):
    odd_note.write_text(odd_note.read_text().replace("updated: 2026-11-01", "updated: 2026-13-45"))
    assert main(["--vault", str(vault_dir), "capture", "--update", "_shared/knowledge/odd-note.md",
                 "--body", "More words.", "--no-commit"]) == 0
    assert f"updated: {date.today().isoformat()}" in odd_note.read_text().splitlines()
    _kept(odd_note)
