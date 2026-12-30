"""The rest of the odd values that ended a command (made-up vaults only)."""

from __future__ import annotations

import os
from pathlib import Path

import pytest

from claudron.cli import main
from claudron.sync import sync
from claudron.tests.test_sync import _opt_in, synced_pair  # noqa: F401 — two clones of one made-up remote
from claudron.vault import IDENTITY_FILE, detect, identity_text, parse_frontmatter

NO_SUCH_DAY = "since: 2026-13-45\n"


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


@pytest.mark.parametrize("why", ["shut", "not-utf-8"])
def test_a_note_that_cannot_be_read_is_named_and_the_others_are_checked(vault_dir: Path, capsys, why: str):
    notes = vault_dir / "_shared" / "decisions"
    shut = notes / "a-shut.md"
    shut.write_bytes(_note().encode() + (b"caf\xe9\n" if why == "not-utf-8" else b""))
    (notes / "b-wrong.md").write_text(_note("Wrong Kind").replace("type: decision", "type: nonsense"))
    shut.chmod(0o000 if why == "shut" else 0o644)
    try:
        if why == "shut" and os.access(shut, os.R_OK):
            pytest.skip("this user reads every file")
        for words in (["validate"], ["validate", str(shut)]):
            code, said = _run(vault_dir, capsys, *words)
            assert code == 1 and "a-shut.md" in said and "cannot be read" in said, words
        assert "b-wrong.md" in _run(vault_dir, capsys, "validate")[1]
        assert _run(vault_dir, capsys, "doctor")[0] == 1
    finally:
        shut.chmod(0o644)


def test_no_such_day_in_the_tags_file_no_longer_ends_a_capture(vault_dir: Path, capsys):
    (vault_dir / "_shared" / "TAGS.yaml").write_text("tags:\n  - name: odd\n    " + NO_SUCH_DAY)
    code, said = _run(vault_dir, capsys, "capture", "--type", "knowledge", "--title", "Another Thing",
                      "--body", "Made up words.", "--tags", "newtag", "--no-commit")
    assert code == 0, said


def test_no_such_day_in_the_identity_file_reads_as_an_unreadable_one(vault_dir: Path, capsys):
    (vault_dir / IDENTITY_FILE).write_text(identity_text("made-up", "_shared") + NO_SUCH_DAY)
    code, said = _run(vault_dir, capsys, "doctor")
    assert code == 1 and "D007" in said


def test_no_such_day_in_the_sync_file_reads_as_a_broken_one(synced_pair):  # noqa: F811
    clone, _ = synced_pair
    _opt_in(clone, "paths: [crew]\n" + NO_SUCH_DAY)
    (clone / "crew").mkdir(exist_ok=True)
    (clone / "crew" / "note.md").write_text(_note())
    result = sync(detect(clone), pull=False, push=True)
    assert "nothing opted in: _shared/SYNC.yaml is not YAML" in result.detail


@pytest.mark.parametrize("status", ["[a, b]", "{a: 1}"])
def test_a_status_that_is_no_word_ends_no_command_and_validate_names_the_note(vault_dir: Path, capsys, status: str):
    (vault_dir / "_shared" / "decisions" / "odd.md").write_text(_note(status=status))
    for words in (["status"], ["subjects"], ["resolve", "--name", "Odd Choice"], ["doctor"],
                  ["capture", "--type", "decision", "--title", "Odd Choice", "--body", "Made up.", "--no-commit"]):
        assert _run(vault_dir, capsys, *words)[0] in (0, 1), words
    code, said = _run(vault_dir, capsys, "validate", "--strict")
    assert code == 1 and "odd.md" in said and "is not valid for type" in said


@pytest.mark.parametrize("more", ["expires: {}", "tags: [{}]"])
def test_a_number_too_long_to_print_stays_the_words_written(vault_dir: Path, capsys, more: str):
    huge = "0x" + "f" * 6000  # a number in base 16 can be built at this length, but not printed
    text = _note().replace("tags: [odd]\n", "") if more.startswith("tags") else _note()
    text = text.replace("created:", more.format(huge) + "\ncreated:")
    value = parse_frontmatter(text)[0][more.split(":")[0]]
    assert value in (huge, [huge])
    (vault_dir / "_shared" / "decisions" / "odd.md").write_text(text)
    for words in (["status"], ["subjects"], ["validate"], ["doctor"]):
        assert _run(vault_dir, capsys, *words)[0] in (0, 1), words


def test_a_format_too_long_to_print_reads_as_no_readable_one(vault_dir: Path, capsys):
    (vault_dir / IDENTITY_FILE).write_text("claudron: 0x" + "f" * 6000 + "\n")
    code, said = _run(vault_dir, capsys, "doctor")
    assert code == 1 and "D007" in said


@pytest.mark.parametrize("text", ["claudron: 2\nsince: 2026-13-45\n", "claudron: 1\nadded: [\n",
                                  "claudron: 0x" + "f" * 6000 + "\n"], ids=["no-such-day", "not-yaml", "too-long"])
def test_doctor_writes_nothing_into_an_identity_file_it_cannot_read(vault_dir: Path, capsys, text: str):
    (vault_dir / IDENTITY_FILE).write_text(text)
    code, said = _run(vault_dir, capsys, "doctor", "--fix")
    assert code == 1 and "D007" in said
    assert (vault_dir / IDENTITY_FILE).read_text() == text
