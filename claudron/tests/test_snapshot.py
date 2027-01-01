"""Snapshot Git isolation, bounds and committed source receipts."""

from datetime import date
import hashlib
import os
from pathlib import Path
import shutil
import subprocess

import pytest

from claudron import snapshot
from claudron.session import recall, render_brief
from claudron.vault import VAULT_FORMAT, detect, identity_text


AS_OF = date(2026, 11, 30)
CONVENTIONS = "_shared/CONVENTIONS.md"
PROJECT_NOTE = "projects/alpha/current.md"


def git(root: Path, *args: str, stdin: bytes | None = None) -> str:
    result = subprocess.run(
        ("git", *args), cwd=root, input=stdin, capture_output=True, check=True,
    )
    return os.fsdecode(result.stdout).removesuffix("\n")


def put(root: Path, name: str, contents: str | bytes) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(contents.encode() if isinstance(contents, str) else contents)


def note(title: str, body: str = "fact", maturity: str = "verified") -> str:
    return f"""---
title: {title}
type: fact
status: active
maturity: {maturity}
updated: 2026-11-29
---
{body}
"""


def commit(root: Path) -> str:
    git(root, "add", "-A")
    git(root, "commit", "--quiet", "-m", "snapshot fixture")
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repo(tmp_path):
    root = tmp_path / "vault"
    root.mkdir()
    git(root, "init", "--quiet")
    git(root, "config", "user.name", "Snapshot Test")
    git(root, "config", "user.email", "snapshot@example.test")
    put(root, ".claudron-vault", identity_text("fixture", "_shared"))
    put(root, "_shared/knowledge/.gitkeep", "")
    return root


def receipt(root: Path, rev: str = "HEAD", **kwargs) -> dict:
    inputs = {"project": "alpha", "query": None, "limit": 5}
    return snapshot.snapshot_recall(root, rev, as_of=AS_OF, **(inputs | kwargs))


def test_snapshot_uses_committed_objects_and_ignores_live_state_and_git_overrides(repo, monkeypatch):
    put(repo, CONVENTIONS, note("Conventions", "Committed convention").replace("\n", "\r\n"))
    put(repo, PROJECT_NOTE, note("Current", "Committed fact"))
    put(repo, "_personal/person/me.md", note("Private", "personal body").replace("type: fact", "type: person"))
    put(repo, ".gitattributes", "projects/** export-ignore\n")
    put(repo, ".gitignore", ".claudron/\n")
    old = commit(repo)
    rendered = render_brief(recall(detect(repo), project="alpha", as_of=AS_OF, include_personal=False)).encode()
    put(repo, PROJECT_NOTE, note("Current", "replacement fact"))
    new = commit(repo)
    git(repo, "replace", old, new)
    (repo / ".claudron-vault").unlink()
    shutil.rmtree(repo / "_shared")
    put(repo, PROJECT_NOTE, note("Current", "dirty live fact"))
    put(repo, ".claudron/index.json", '{"entries": []}')
    status = git(repo, "status", "--porcelain", "-z")
    cache = (repo / ".claudron/index.json").read_bytes()
    expected = [
        {"role": role, "path": path, "blob": git(repo, "--no-replace-objects", "rev-parse", f"{old}:{path}")}
        for path, role in ((CONVENTIONS, "conventions"), (PROJECT_NOTE, "reviewed"))
    ]

    with monkeypatch.context() as env:
        env.setenv("GIT_DIR", str(repo / "missing.git"))
        env.setenv("GIT_WORK_TREE", str(repo / "missing"))
        env.setenv("GIT_INDEX_FILE", str(repo / "alien-index"))
        env.setenv("GIT_CONFIG_COUNT", "1")
        env.setenv("GIT_CONFIG_KEY_0", "core.repositoryFormatVersion")
        env.setenv("GIT_CONFIG_VALUE_0", "99")
        data = receipt(repo, old, compare_to=new)

    result = data["snapshot"]
    assert result["commit"] == old
    assert result["sources"] == expected
    assert result["brief_sha256"] == hashlib.sha256(rendered).hexdigest()
    assert result["brief_bytes"] == len(rendered)
    assert data["comparison"]["changed"] is True
    assert git(repo, "status", "--porcelain", "-z") == status
    assert (repo / ".claudron/index.json").read_bytes() == cache
    assert not (repo / "alien-index").exists()


def test_addendum_changes_the_snapshot_brief(repo):
    put(repo, PROJECT_NOTE, note("Venue", "Room A."))
    before = commit(repo)
    put(repo, PROJECT_NOTE, note("Venue", "Room A.\n\n## Addendum — 2026-11-30\n\nRoom B."))
    corrected = commit(repo)
    result = receipt(repo, compare_to=before)
    assert result["comparison"]["changed"] is True
    put(repo, PROJECT_NOTE, note("Venue", "Room A.\n\n## Addendum — 2026-11-30\n\n---\n\nRoom B."))
    commit(repo)
    assert receipt(repo, compare_to=corrected)["comparison"]["changed"] is False


def test_exact_draft_keeps_its_unverified_source_after_weak_matches_are_promoted(repo):
    query = "Portal mail delivery routing"
    target = "_shared/knowledge/target.md"
    put(repo, target, note(query, maturity="draft"))
    for maturity in ("draft", "verified"):
        for i in range(6):
            put(repo, f"_shared/knowledge/history-{i}.md", note(f"Portal history {i}", maturity=maturity))
        commit(repo)
    result = receipt(repo, query=query, limit=1, compare_to="HEAD~1")
    assert result["snapshot"]["renderer_version"] == 11
    assert result["comparison"]["changed"] is False
    assert result["snapshot"]["sources"] == [
        {"path": target, "blob": git(repo, "rev-parse", f"HEAD:{target}"), "role": "unverified"},
    ]


def test_question_receipt_tracks_the_visible_correction(repo):
    path = "_shared/knowledge/packing.md"
    query = "What do travel posters need in cold weather?"
    original = "Travel posters shipped in cold weather need a red tube."
    put(repo, path, note("Travel packing", original))
    before = commit(repo)
    first = receipt(repo, query=query)["snapshot"]
    assert first["sources"] == [
        {"path": path, "blob": git(repo, "rev-parse", f"HEAD:{path}"), "role": "reviewed"},
    ]
    put(repo, path, note("Travel packing", original + "\n\n## Addendum — 2026-11-30\n\n---\nRetired."))
    commit(repo)
    result = receipt(repo, query=query, compare_to=before)
    assert result["comparison"]["changed"] is True
    assert not result["snapshot"]["sources"]


def test_a_held_back_title_does_not_change_the_receipt(repo):
    query = "how do I reset the card reader"
    path = "_shared/knowledge/reader.md"
    before = commit(repo)
    put(repo, path, note("How to reset the card reader", "Hold the power key until the light turns green."))
    commit(repo)
    result = receipt(repo, query=query, compare_to=before)
    assert [held["path"] for held in recall(detect(repo), query=query, as_of=AS_OF)["held_back"]] == [path]
    assert result["comparison"]["changed"] is False
    assert result["snapshot"]["sources"] == []


def test_nested_scaffold_symlink_and_review_roles(repo):
    put(repo, "system/.claudron-system", "")
    put(repo, "system/fleet/fleet.yaml", "name: fleet\n")
    nested = "system/fleet/shared/nested.md"
    put(repo, nested, note("Alpha shared"))
    put(repo, "system/fleet/runtime/hidden.md", b"\xff")
    put(repo, "projects/alpha/draft.md", note("Draft", maturity="draft"))
    put(repo, "projects/alpha/.cache/not-a-note.md", b"\xff")
    (repo / PROJECT_NOTE).symlink_to("draft.md")
    first = commit(repo)
    first_receipt = receipt(repo, first)["snapshot"]
    assert [(row["path"], row["role"]) for row in first_receipt["sources"]] == [
        (nested, "reviewed"), ("projects/alpha/draft.md", "unverified"),
    ]
    put(repo, CONVENTIONS, note("Conventions", maturity="draft"))
    commit(repo)
    data = receipt(repo, query="alpha", compare_to=first)
    assert data["snapshot"]["sources"][0]["role"] == "conventions-unreviewed"
    assert data["snapshot"]["query_sha256"] == hashlib.sha256(b"alpha").hexdigest()
    assert data["comparison"]["changed"] is True


def test_whole_brief_cut_and_irrelevant_commit(repo):
    paths = [f"projects/alpha/note-{number:02d}.md" for number in range(30)]
    for path in paths:
        put(repo, path, note("Reviewed", "A long reviewed summary " * 30))
    original = commit(repo)
    put(repo, ".gitattributes", "projects/** export-ignore\n")
    latest = commit(repo)
    data = receipt(repo, latest, limit=30, compare_to=original)
    actual = [source["path"] for source in data["snapshot"]["sources"]]
    assert 0 < len(actual) < len(paths)
    assert actual == paths[:len(actual)]
    assert data["comparison"]["changed"] is False
    assert data["comparison"]["baseline"]["sources"] == data["snapshot"]["sources"]


@pytest.mark.parametrize(
    ("setting", "value", "error"),
    [
        ("_MAX_PATHS", 2, "Git tree paths"),
        ("_MAX_FILE", 128, "selected file exceeds"),
        ("_MAX_TOTAL", 160, "selected files exceed"),
        ("_TIMEOUT", 0, "deadline exceeded"),
    ],
)
def test_snapshot_enforces_bounds(repo, monkeypatch, setting, value, error):
    put(repo, PROJECT_NOTE, note("Reviewed", "A" * 120))
    commit(repo)
    monkeypatch.setattr(snapshot, setting, value)
    with pytest.raises(snapshot.SnapshotError, match=error) as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_snapshot_leaves_the_unindexed_folder_out_of_its_path_checks(repo, monkeypatch):
    put(repo, PROJECT_NOTE, note("Reviewed"))
    commit(repo)
    kept = len(git(repo, "ls-tree", "-rt", "--name-only", "HEAD").splitlines())
    oid = git(repo, "hash-object", "-w", "--stdin", stdin=note("Imported").encode()).encode()
    # Written to the index directly, so a disk that ignores case can hold both names.
    for name in (b"_unindexed/Old.md", b"_unindexed/old.md"):
        git(repo, "update-index", "-z", "--index-info",
            stdin=b"100644 " + oid + b"\t" + name + b"\0")
    git(repo, "commit", "--quiet", "-m", "import old notes")
    monkeypatch.setattr(snapshot, "_MAX_PATHS", kept)
    sources = receipt(repo)["snapshot"]["sources"]
    assert [row["path"] for row in sources] == [PROJECT_NOTE]


def test_snapshot_leaves_the_unindexed_folder_out_in_any_casing(repo, monkeypatch):
    """One commit gives one receipt, whether or not the disk tells the casings apart."""
    put(repo, PROJECT_NOTE, note("Reviewed"))
    commit(repo)
    kept = len(git(repo, "ls-tree", "-rt", "--name-only", "HEAD").splitlines())
    put(repo, "_Unindexed/old.md", note("Imported"))
    commit(repo)
    monkeypatch.setattr(snapshot, "_MAX_PATHS", kept)
    sources = receipt(repo)["snapshot"]["sources"]
    assert [row["path"] for row in sources] == [PROJECT_NOTE]


def test_invalid_utf8_and_missing_git_objects_fail_safely(repo):
    put(repo, PROJECT_NOTE, b"private synthetic content \xff")
    commit(repo)
    with pytest.raises(snapshot.SnapshotError, match="UTF-8") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3
    oid = git(repo, "rev-parse", f"HEAD:{PROJECT_NOTE}")
    (repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(snapshot.SnapshotError, match="blob unavailable") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_invalid_revision_and_root_are_distinct(repo, monkeypatch):
    commit(repo)
    for revision in ("not-a-ref", "HEAD^{tree}", "--help", "0" * 40):
        with pytest.raises(snapshot.SnapshotError) as exc:
            receipt(repo, revision)
        assert exc.value.exit_code == 2
    with pytest.raises(snapshot.SnapshotError, match="Git repository root") as exc:
        receipt(repo / "_shared")
    assert exc.value.exit_code == 3
    monkeypatch.setenv("PATH", "")
    with pytest.raises(snapshot.SnapshotError, match="cannot run Git") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


@pytest.mark.parametrize("identity", ["", identity_text("fixture", "_shared", fmt=VAULT_FORMAT + 1),
                                      identity_text("fixture", "shared")])
def test_invalid_committed_vault_ignores_valid_live_identity(repo, identity):
    put(repo, ".claudron-vault", identity)
    commit(repo)
    put(repo, ".claudron-vault", identity_text("valid-live", "_shared"))
    with pytest.raises(snapshot.SnapshotError) as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_annotated_ref_and_shell_special_filename(repo):
    path = "projects/alpha/tab\tand\nnewline.md"
    put(repo, path, note("Reviewed"))
    head = commit(repo)
    git(repo, "tag", "-a", "review", "-m", "review")
    data = receipt(repo, "review", compare_to="HEAD")
    assert data["snapshot"]["commit"] == head
    assert data["snapshot"]["sources"][0]["path"] == path
    assert data["comparison"] == {"baseline": data["snapshot"], "changed": False}


def test_raw_filename_bytes_are_preserved_or_materialization_fails_safely(repo):
    commit(repo)
    path = b"projects/alpha/invalid-\xff.md"
    oid = git(repo, "hash-object", "-w", "--stdin", stdin=note("Reviewed").encode())
    git(repo, "update-index", "-z", "--index-info",
        stdin=b"100644 " + oid.encode() + b"\t" + path + b"\0")
    git(repo, "commit", "--quiet", "-m", "commit raw Git filename")

    # Some filesystems, including APFS, reject arbitrary non-UTF-8 pathname
    # bytes. If this host accepts the bytes, the snapshot must round-trip them.
    probe = repo / os.fsdecode(b"probe-\xff")
    try:
        probe.touch()
    except OSError:
        with pytest.raises(snapshot.SnapshotError, match="materialize") as exc:
            receipt(repo)
        assert exc.value.exit_code == 3
    else:
        source, = receipt(repo)["snapshot"]["sources"]
        assert os.fsencode(source["path"]) == path
        assert source["blob"] == oid


@pytest.mark.parametrize("metadata", [
    "title: 123",
    r'title: "Bad \uD800"',
    r'tags: ["Bad \uDC80"]',
    'title: !!int ""',
    "title: !!timestamp wrong",
    "status: [active]",
    "tags: [[nested]]",
    "related: [[[deep]]]",
    "seed: &seed [active]\nstatus: *seed",
    "ignored: " + "[" * 33 + "one" + "]" * 33,
])
def test_snapshot_refuses_unsafe_note_metadata(repo, metadata):
    put(repo, "_shared/knowledge/bad.md", f"---\n{metadata}\n---\nbody\n")
    commit(repo)
    with pytest.raises(snapshot.SnapshotError, match="snapshot note") as exc:
        receipt(repo, query="alpha")
    assert exc.value.exit_code == 3


def test_snapshot_validates_cr_only_frontmatter(repo):
    put(repo, PROJECT_NOTE, b"---\rtitle: 123\r---\rbody\r")
    commit(repo)
    with pytest.raises(snapshot.SnapshotError, match="snapshot note title must be text") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_snapshot_excludes_hidden_notes_that_live_recall_sees(repo):
    hidden = "projects/alpha/.topics/probe.md"
    put(repo, hidden, note("Hidden note"))
    put(repo, PROJECT_NOTE, note("Visible note"))
    commit(repo)
    live = recall(detect(repo), project="alpha", as_of=AS_OF, include_personal=False)
    assert {item["path"] for item in live["notes"]} == {hidden, PROJECT_NOTE}
    assert [item["path"] for item in receipt(repo)["snapshot"]["sources"]] == [PROJECT_NOTE]


def test_snapshot_accepts_legacy_relation_wikilinks_and_timestamp_metadata(repo):
    put(repo, PROJECT_NOTE, note("Reviewed").replace(
        "updated:", "related: [[Legacy reference]]\ntags: legacy-tag\nupdated:",
    ))
    commit(repo)
    assert receipt(repo)["snapshot"]["sources"][0]["path"] == PROJECT_NOTE


def test_snapshot_refuses_malformed_tagged_identity(repo):
    put(repo, ".claudron-vault", 'claudron: !!int "+"\nname: fixture\nhub: _shared\n')
    commit(repo)
    with pytest.raises(snapshot.SnapshotError, match="vault identity") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_snapshot_requires_canonical_raw_hub(repo):
    (repo / "_shared").rename(repo / "_SHARED")
    commit(repo)
    with pytest.raises(snapshot.SnapshotError, match="filesystem name collision") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_snapshot_refuses_noncanonical_project_root(repo):
    put(repo, "Projects/alpha/old.md", note("Reviewed"))
    commit(repo)
    with pytest.raises(snapshot.SnapshotError, match="filesystem name collision") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_snapshot_refuses_noncanonical_fleet_knowledge_tier(repo):
    put(repo, "fleet/fleet.yaml", "name: fleet\n")
    put(repo, "fleet/Shared/old.md", note("Reviewed"))
    commit(repo)
    with pytest.raises(snapshot.SnapshotError, match="noncanonical knowledge tier") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_snapshot_refuses_casefold_collision_with_a_symlink(repo):
    projects = "projects/alpha/"
    put(repo, projects + "Marker.md", note("Reviewed"))
    commit(repo)
    oid = git(repo, "hash-object", "-w", "--stdin", stdin=b"Marker.md").encode()
    git(repo, "update-index", "-z", "--index-info",
        stdin=b"120000 " + oid + b"\t" + os.fsencode(projects + "marker.md") + b"\0")
    git(repo, "commit", "--quiet", "-m", "commit colliding symlink")
    with pytest.raises(snapshot.SnapshotError, match="filesystem name collision") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3


def test_snapshot_missing_named_commit_is_git_object_failure(repo):
    oid = commit(repo)
    (repo / ".git" / "objects" / oid[:2] / oid[2:]).unlink()
    with pytest.raises(snapshot.SnapshotError, match="commit object unavailable") as exc:
        receipt(repo)
    assert exc.value.exit_code == 3
