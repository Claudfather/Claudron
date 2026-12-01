"""Read-only lifecycle worklist coverage."""

import json
import subprocess
from datetime import date

import pytest

from claudron.cli import main
from claudron.review import review_worklist
from claudron.vault import detect


def test_review_worklist_is_diagnostic_and_read_only(empty_vault, tmp_path, capsys):
    root = empty_vault

    def write(path, text):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))

    def note(path, fields):
        write(path, f"---\ntitle: Test {path}\ntype: knowledge\n{fields}\n---\n\nPRIVATE BODY\n")

    note("_shared/knowledge/stale.md", "status: stale\nexpires: 0001-01-01")
    note("_shared/knowledge/current.md", "status: current\nupdated: 0001-01-01")
    note("_shared/knowledge/successor.md", "status: superseded\nsuperseded_by: '[[Wanted|New]]'")
    note("_shared/knowledge/unquoted.md", "status: superseded\nsuperseded_by: [[New]]")
    note("_shared/knowledge/missing.md", "status: superseded\nsuperseded_by: '[[|label]]'")
    note("_shared/knowledge/nonscalar.md", "status: [stale]")
    note("_shared/knowledge/near-date.md", "expires: 2026-13-45")
    note("_shared/knowledge/bad-int.md", "status: !!int bogus")
    note("_shared/knowledge/empty-int.md", "status: !!int ''")
    write("_shared/knowledge/empty.md", "---\nnull\n---\n")
    write("_shared/knowledge/no-frontmatter.md", "# Missing")
    write("_shared/knowledge/invalid.md", "---\nraw-parser-context: [\n---\n")
    write("_shared/knowledge/unreadable.md", b"\xff")
    write("_shared/knowledge/person.md", "---\ntype: person\nstatus: stale\n---\n")
    write("_personal/person/me.md", "not a regular note")
    write("_shared/CONVENTIONS.md", "---\nstatus: stale\nexpires: 0001-01-01\n---\n")
    write("stray.md", "not a regular note")
    write("fleet/fleet.yaml", "{}")
    write("fleet/library/library.md", "not a regular note")
    write("fleet/runtime/runtime.md", "not a regular note")
    write("fleet/shared/marker.md", "---\n<<<<<<< HEAD\n=======\n>>>>>>> other\n")
    write(".claudron/index.json", '{ "fixture": "unchanged" }')

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "outside.md").write_text("outside must never be read")
    (root / "_shared" / "knowledge" / "link.md").symlink_to(outside / "outside.md")
    (root / "projects").mkdir()
    (root / "projects" / "redirected").symlink_to(outside, target_is_directory=True)

    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "."], cwd=root, check=True)
    before = {p: p.read_bytes() for p in root.rglob("*") if not p.is_symlink() and p.is_file()}

    assert main(["review", "--vault", str(root), "--json"]) == 1
    result = capsys.readouterr()
    env = json.loads(result.out)
    assert result.err == ""
    assert env["command"] == "review" and env["ok"] is False and env["warnings"] == []
    items = env["data"]["items"]
    assert {item["path"]: item["reasons"] for item in items} == {
        "_shared/knowledge/bad-int.md": ["invalid_frontmatter"],
        "_shared/knowledge/empty-int.md": ["invalid_frontmatter"],
        "_shared/knowledge/empty.md": ["invalid_frontmatter"],
        "_shared/knowledge/invalid.md": ["invalid_frontmatter"],
        "_shared/knowledge/missing.md": ["missing_successor"],
        "_shared/knowledge/near-date.md": ["invalid_frontmatter"],
        "_shared/knowledge/no-frontmatter.md": ["invalid_frontmatter"],
        "_shared/knowledge/nonscalar.md": ["invalid_frontmatter"],
        "_shared/knowledge/stale.md": ["expired", "stale"],
        "_shared/knowledge/unreadable.md": ["unreadable"],
        "fleet/shared/marker.md": ["conflict_markers"],
    }
    assert [item["path"] for item in items] == sorted(item["path"] for item in items)
    assert items[0]["title"] is None and items[-1]["tier"] == "fleet:fleet"
    assert [finding["path"] for finding in env["errors"]] == [item["path"] for item in items]
    assert {finding["code"] for finding in env["errors"]} == {"R001"}
    assert "PRIVATE BODY" not in result.out and "raw-parser-context" not in result.out

    assert main(["review", "--vault", str(root)]) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert "_shared/knowledge/stale.md: R001 expired, stale" in output.err
    assert before == {p: p.read_bytes() for p in root.rglob("*") if not p.is_symlink() and p.is_file()}


def test_review_expiry_today_and_legacy_conventions(empty_vault, capsys):
    (empty_vault / "_shared" / "CONVENTIONS.md").write_text("# Legacy conventions\n")
    (empty_vault / "_shared" / "knowledge" / "today.md").write_text(
        "---\ntitle: Active through today\nstatus: current\nexpires: 9999-12-30\n---\n"
    )
    vault = detect(empty_vault)
    assert review_worklist(vault, as_of=date(9999, 12, 30)) == []
    assert review_worklist(vault, as_of=date(9999, 12, 31))[0]["reasons"] == ["expired"]
    assert main(["review", "--vault", str(empty_vault), "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["data"]["items"] == []


def test_review_missing_vault(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    with pytest.raises(SystemExit) as exc:
        main(["review", "--vault", str(tmp_path), "--json"])
    assert exc.value.code == 3
    output = capsys.readouterr()
    assert output.out == "" and "no vault found" in output.err


def test_review_escapes_console_paths_and_preserves_json_paths(empty_vault, capsys):
    path = "_shared/knowledge/control\x1b[2J\nline.md"
    (empty_vault / path).write_text("missing frontmatter")
    args = ["review", "--vault", str(empty_vault)]

    assert main(args) == 1
    output = capsys.readouterr()
    assert output.out == ""
    assert output.err == "_shared/knowledge/control\\x1b[2J\\nline.md: R001 invalid_frontmatter\n"

    assert main([*args, "--json"]) == 1
    output = capsys.readouterr()
    assert output.err == ""
    env = json.loads(output.out)
    assert env["data"]["items"][0]["path"] == env["errors"][0]["path"] == path
