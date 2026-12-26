"""Index freshness across external Git moves and edits in one process."""

import json
import os
import subprocess
from pathlib import Path

from claudron import knowledge
from claudron.cli import main
from claudron.vault import detect, index_is_stale


def test_git_move_does_not_create_a_twin(empty_vault, capsys):
    root = empty_vault
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)

    def capture(body):
        assert main(["--vault", str(root), "capture", "--type", "knowledge",
                     "--title", "Moved note", "--body", body, "--owner", "test", "--json"]) == 0
        return json.loads(capsys.readouterr().out)["data"]

    assert capture("Original")["action"] == "created"
    vault = detect(root)
    old = root / "_shared/knowledge/moved-note.md"
    new = root / "projects/api/renamed.md"
    new.parent.mkdir(parents=True)
    subprocess.run(["git", "mv", str(old), str(new)], cwd=root, check=True)
    assert capture("Another body")["action"] == "suggest_update"
    assert not old.exists()
    hit, = knowledge.lookup("Moved note", vault, tier_b=False)
    assert hit.doc.source_path == new and hit.doc.tier == "project:api"
    assert knowledge.index_divergence(vault) == {
        "missing": 0, "ghost": 0, "index_present": True, "corrupt": False,
    }


def test_incremental_refresh_matches_full_rebuild(vault_dir, monkeypatch):
    vault = detect(vault_dir)
    cache = vault_dir / ".claudron/index.json"
    folder = vault.shared / "knowledge"
    first = folder / "auth-patterns.md"
    knowledge.build_index(vault)
    assert not index_is_stale(vault, cache)
    parsed = []
    parse = knowledge.parse_frontmatter

    def count(text):
        parsed.append(text)
        return parse(text)

    monkeypatch.setattr(knowledge, "parse_frontmatter", count)
    added = folder / "added.md"
    added.write_text("---\ntitle: Amber\n---\n")
    t = cache.stat().st_mtime_ns
    os.utime(added, ns=(t, t))
    assert index_is_stale(vault, cache)
    assert main(["--vault", str(vault_dir), "index"]) == 0
    assert parsed == [added.read_text()]

    # Same size and restored mtime, then delete, then move into a new tier.
    added.write_text("---\ntitle: Coral\n---\n")
    os.utime(added, ns=(t, t))
    first.unlink()
    assert [e["title"] for e in knowledge.ensure_index(vault)["entries"]].count("Coral") == 1
    assert parsed[-1] == added.read_text() and len(parsed) == 2
    new = vault_dir / "projects/new/coral.md"
    new.parent.mkdir(parents=True)
    added.rename(new)
    index = knowledge.ensure_index(vault)
    assert len(parsed) == 3
    assert knowledge.ensure_index(vault) == index and len(parsed) == 3
    assert knowledge.build_index(vault) == index and len(parsed) == 5


def test_read_error_drops_stale_row_and_retries(vault_dir, monkeypatch):
    vault = detect(vault_dir)
    note = vault.shared / "knowledge/auth-patterns.md"
    knowledge.build_index(vault)
    note.write_text("---\ntitle: Changed\n---\n")
    read = Path.read_text

    def fail(path, *args, **kwargs):
        if path == note:
            raise PermissionError("transient")
        return read(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "read_text", fail)
        assert len(knowledge.ensure_index(vault)["entries"]) == 1
    assert knowledge.lookup("Changed", vault, tier_b=False)
    note.write_bytes(b"bad encoding \xff")
    assert len(knowledge.ensure_index(vault)["entries"]) == 1
    note.write_text("<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs\n")
    assert len(knowledge.ensure_index(vault)["entries"]) == 1
    note.write_text("---\ntitle: Resolved\n---\n")
    assert knowledge.lookup("Resolved", vault, tier_b=False)


def test_direct_writes_obey_rebuild_quarantine(empty_vault):
    from claudron.engine import append_addendum, capture

    vault = detect(empty_vault)
    conflict = "<<<<<<< ours\nA\n=======\nB\n>>>>>>> theirs"
    for title, body in (("Conflicted", conflict), ("Initially clean", "Clean")):
        result = capture(vault, note_type="knowledge", title=title, body=body,
                         owner="test", no_commit=True)
        assert result.action == "created"
    path = vault.shared / "knowledge/initially-clean.md"
    assert append_addendum(vault, path, conflict, no_commit=True).action == "updated"
    cached = knowledge.load_index(vault)
    assert cached is not None and not cached["entries"]
    assert cached == knowledge.build_index(vault)
