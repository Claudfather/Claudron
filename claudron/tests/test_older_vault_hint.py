"""The hint for an older vault: a `shared/` directory gets it only where it holds a note (made-up folders)."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from claudron import vault as vault_module
from claudron.cli import main
from claudron.vault import IDENTITY_FILE, detect

NOTE = "---\ntitle: N\ntype: knowledge\n---\n\nBody.\n"
PLAIN = "no vault found\n  create one:  claudron init <path>\n"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    return path


def _answer(folder: Path, monkeypatch, capsys) -> str:
    """What `claudron status` says from *folder* when no vault is set."""
    monkeypatch.chdir(folder)
    with pytest.raises(SystemExit) as stop:
        main(["status"])
    assert stop.value.code == 3
    said = capsys.readouterr()
    assert said.out == ""
    return said.err


def _hint(root: Path) -> str:
    return f"claudron doctor --vault {root.resolve()} --fix"


def test_a_project_with_a_shared_directory_gets_the_plain_answer(tmp_path, monkeypatch, capsys, no_vault_env):
    shared = tmp_path / "project" / "shared"
    _write(shared / "utils.py", "x = 1\n")
    _write(shared / "notes.md", "No header.\n")
    _write(shared / "rfc.md", "---\ntype: rfc\n---\n")  # a type the schema does not know
    _write(shared / "README.md", NOTE)  # not a note by its name
    _write(shared / "later.md", "Text.\n\n---\ntype: knowledge\n---\n")  # not a header
    _write(shared / "nested.md", "---\nmeta:\n  type: knowledge\n---\n")  # not the note's own type
    assert _answer(shared, monkeypatch, capsys).startswith(PLAIN)


@pytest.mark.parametrize("header", [
    "type: decision", 'type: "runbook"', "type: 'plan'  # agreed", "type: Knowledge", "title: N\r\ntype: audit\r",
])
def test_a_shared_directory_with_a_note_keeps_the_hint(tmp_path, monkeypatch, capsys, no_vault_env, header):
    root = tmp_path / "older"
    _write(root / "shared" / "knowledge" / "team" / "n.md", f"---\n{header}\n---\n\nBody.\n")
    assert _hint(root) in _answer(root, monkeypatch, capsys)


def test_an_underscore_shared_directory_keeps_the_hint_as_before(tmp_path, monkeypatch, capsys, no_vault_env):
    root = tmp_path / "older"
    (root / "_shared").mkdir(parents=True)
    assert _hint(root) in _answer(root, monkeypatch, capsys)


@pytest.mark.parametrize("hub", ["_shared", "shared"])
def test_a_project_inside_an_older_vault_does_not_hide_it(tmp_path, monkeypatch, capsys, no_vault_env, hub):
    root = tmp_path / "older"
    _write(root / hub / "knowledge" / "n.md", NOTE)
    project = root / "work" / "app"
    _write(project / "shared" / "utils.py", "x = 1\n")
    assert _hint(root) in _answer(project, monkeypatch, capsys)


@pytest.mark.skipif(getattr(os, "geteuid", lambda: 1)() == 0, reason="root reads a shut file")
def test_odd_shut_and_linked_files_are_passed_over(tmp_path, monkeypatch, capsys, no_vault_env):
    outside = _write(tmp_path / "outside" / "n.md", NOTE).parent
    shared = tmp_path / "project" / "shared"
    shared.mkdir(parents=True)
    os.mkfifo(shared / "pipe.md")
    (shared / "linked.md").symlink_to(outside / "n.md")
    (shared / "linked").symlink_to(outside)
    (shared / "folder.md").mkdir()
    (shared / "bytes.md").write_bytes(b"---\ntype: \xff\xfe\n---\n")
    shut, closed = _write(shared / "shut.md", NOTE), _write(shared / "closed" / "n.md", NOTE).parent
    shut.chmod(0)
    closed.chmod(0)
    try:
        assert _answer(shared, monkeypatch, capsys).startswith(PLAIN)
    finally:
        shut.chmod(0o600)
        closed.chmod(0o700)


def test_a_shared_that_is_a_link_is_not_searched(tmp_path, monkeypatch, capsys, no_vault_env):
    outside = _write(tmp_path / "outside" / "n.md", NOTE).parent
    project = tmp_path / "project"
    project.mkdir()
    (project / "shared").symlink_to(outside)
    assert _answer(project, monkeypatch, capsys).startswith(PLAIN)


def test_the_search_of_shared_is_bounded(tmp_path, monkeypatch, capsys, no_vault_env):
    root = tmp_path / "older"
    for name in ("a.md", "b.md"):
        _write(root / "shared" / name, "No header.\n")
    note = _write(root / "shared" / "knowledge" / "c.md", NOTE)  # one level down: reached after a.md and b.md
    monkeypatch.setattr(vault_module, "HINT_FILES", 2)
    assert _answer(root, monkeypatch, capsys).startswith(PLAIN)
    monkeypatch.setattr(vault_module, "HINT_FILES", 3)
    assert _hint(root) in _answer(root, monkeypatch, capsys)
    entries = vault_module.HINT_ENTRIES
    monkeypatch.setattr(vault_module, "HINT_ENTRIES", 2)  # shared/ itself holds three, so nothing below it is listed
    assert _answer(root, monkeypatch, capsys).startswith(PLAIN)
    monkeypatch.setattr(vault_module, "HINT_ENTRIES", entries)
    note.write_text("---\ntitle: " + "x" * vault_module.HINT_HEAD + "\ntype: knowledge\n---\n")
    assert _answer(root, monkeypatch, capsys).startswith(PLAIN)


def test_a_vault_named_on_purpose_is_opened_and_migrated_as_before(tmp_path, monkeypatch, no_vault_env):
    root = tmp_path / "older"
    _write(root / "shared" / "knowledge" / "n.md", "No header.\n")
    for words in (["init", "-q"], ["add", "-A"], ["commit", "-qm", "seed"]):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *words], cwd=root, check=True)
    assert detect(root).root == root.resolve()
    main(["doctor", "--vault", str(root), "--fix"])  # its exit status speaks of the note without a header
    assert (root / IDENTITY_FILE).is_file()
    monkeypatch.chdir(root)
    assert detect().root == root.resolve()  # found from inside it, now that it has the file
