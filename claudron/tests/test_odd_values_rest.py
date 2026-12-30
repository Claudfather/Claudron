"""The rest of the odd values that ended a command (made-up vaults only)."""

from __future__ import annotations

from pathlib import Path

import pytest

from claudron.cli import main
from claudron.vault import parse_frontmatter


def _note(title: str = "Odd Choice", status: str = "ratified", more: str = "") -> str:
    return (f"---\ntitle: {title}\ntype: decision\nstatus: {status}\ntags: [odd]\ncreated: 2026-11-01\n{more}"
            f"---\n\n# Odd\n\nGood words.\n")


def _run(vault_dir: Path, capsys, *words) -> tuple[int, str]:
    code = main(["--vault", str(vault_dir), *words])
    return code, "".join(capsys.readouterr())


def test_an_expiry_with_a_time_of_day_counts_by_its_day(vault_dir: Path, capsys):
    note = vault_dir / "_shared" / "decisions" / "odd.md"
    stale = {}
    for day in ("2000-01-01", "2999-01-01"):
        note.write_text(_note(more=f"expires: {day} 10:00:00\n"))
        code, said = _run(vault_dir, capsys, "status")
        assert code == 0
        stale[day] = [line for line in said.splitlines() if "stale" in line.lower()]
    assert stale["2000-01-01"] != stale["2999-01-01"]


@pytest.mark.parametrize("title", ["Yes", "2026", "1.50"])
def test_a_title_reads_as_the_person_wrote_it(vault_dir: Path, capsys, title: str):
    text = _note(title, more="aliases: [No, 007, Plain, 2026-12-01]\n")
    fm = parse_frontmatter(text)[0]
    assert (fm["title"], fm["aliases"]) == (title, ["No", "007", "Plain", "2026-12-01"])
    (vault_dir / "_shared" / "decisions" / "odd.md").write_text(text)
    code, said = _run(vault_dir, capsys, "subjects")
    assert code == 0 and f"{title} " in said


def test_an_empty_title_is_still_taken_from_the_file_name():
    assert parse_frontmatter(_note("~"))[0]["title"] is None


def test_aliases_that_are_not_a_list_no_longer_end_a_check(vault_dir: Path, capsys):
    (vault_dir / "_shared" / "decisions" / "odd.md").write_text(_note(more="aliases: 5\n"))
    for words in (["validate"], ["doctor"]):
        assert _run(vault_dir, capsys, *words)[0] in (0, 1), words
