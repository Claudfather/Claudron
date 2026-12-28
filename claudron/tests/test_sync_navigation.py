"""#181 — concurrent navigation writes through the CLI, with a local bare remote."""

import json
from pathlib import Path

import pytest

from claudron.cli import main
from claudron.schema import has_conflict_markers, slugify
from .test_sync import _git, _tree_fingerprint, synced_pair  # noqa: F401

NAV = Path("_shared/knowledge/INDEX.md")
NOTE = NAV.with_name("shared-note.md")


def _navigation(root):
    assert main(["--vault", str(root), "index", "--full", "--navigation"]) == 0


def _capture(root, title):
    assert main(["--vault", str(root), "capture", "--type", "knowledge",
                 "--title", title, "--body", f"Evidence for {title}.", "--owner", "t"]) == 0
    _navigation(root)


def _seed(a, b):
    _navigation(a)
    _git(a, "commit", "-m", "seed navigation")
    _git(a, "push")
    _git(b, "pull", "--ff-only")


def _sync(root, capsys, expected):
    capsys.readouterr()
    rc = main(["--vault", str(root), "sync", "--json"])
    result = json.loads(capsys.readouterr().out)
    assert rc == expected, result["data"]["detail"]
    assert result["ok"] is (expected == 0)
    return result["data"]


@pytest.mark.parametrize("seed", [True, False], ids=["modified", "both-added"])
def test_concurrent_captures_regenerate_navigation(synced_pair, capsys, seed):
    a, b = synced_pair
    if seed:
        _seed(a, b)
    notes = {}
    alpha = "Alpha" if seed else "Alpha [draft]"
    for root, title in [(a, alpha), (b, "Bravo")]:
        _capture(root, title)
        path = NAV.with_name(slugify(title) + ".md")
        notes[path] = (root / path).read_bytes()
        _git(root, "commit", "-m", "navigation")
    if seed:
        # The final replayed capture comes after the navigation conflict.
        assert main(["--vault", str(b), "capture", "--type", "knowledge",
                     "--title", "Charlie", "--body", "Later evidence.", "--owner", "t"]) == 0
        late = NAV.with_name("charlie.md")
        notes[late] = (b / late).read_bytes()
    _git(a, "push")

    result = _sync(b, capsys, 0)
    assert result["pulled"] and result["pushed"] and not result["quarantined"]
    tip = _git(b, "rev-parse", "HEAD").stdout
    assert _git(b, "rev-parse", "origin/main").stdout == tip
    assert not (b / ".git/rebase-merge").exists()
    assert not list(b.parent.glob(".claudron-integrate-*"))
    _sync(b, capsys, 0)
    assert _git(b, "rev-parse", "HEAD").stdout == tip
    _sync(a, capsys, 0)
    for root in (a, b):
        for path, content in notes.items():
            assert (root / path).read_bytes() == content
        text = (root / NAV).read_text()
        assert not has_conflict_markers(text)
        for title in (alpha, "Bravo", "Shared Note"):
            assert text.count(f"[{title}]") == 1
        if seed:
            assert text.count("[Charlie]") == 1
        _navigation(root)
        assert _git(root, "status", "--porcelain").stdout == ""


@pytest.mark.parametrize("authored", ["note", "index", "description", "later-note", "preserved"])
def test_conflict_with_authored_text_stays_local(synced_pair, capsys, authored):
    a, b = synced_pair
    _seed(a, b)
    for root, title in [(a, "Alpha"), (b, "Bravo")]:
        _capture(root, title)
        nav = root / NAV
        if authored == "later-note":
            _git(root, "commit", "-m", "navigation")
        if authored in ("note", "later-note"):
            (root / NOTE).write_text((root / NOTE).read_text() + title)
        elif authored == "preserved":
            nav.write_text(nav.read_text() + f"\n## Not derived from the index\n- [{title}](README.md)\n")
        elif authored == "index":
            nav.write_text(f"# Human list {title}\n")
        else:
            nav.write_text(nav.read_text().replace("(shared-note.md)",
                                                   f"(shared-note.md) — curated by {title}"))
        _git(root, "commit", "-am", "navigation and prose")
    _git(a, "push")
    before = _tree_fingerprint(b)
    result = _sync(b, capsys, 1)
    assert not result["pulled"] and not result["pushed"]
    if authored != "later-note":
        assert str(NAV) in result["quarantined"]
    if authored in ("note", "later-note"):
        assert str(NOTE) in result["quarantined"]
    assert _tree_fingerprint(b) == before
    # #276 deliberately retains conflicting worktrees for operator inspection.
    retained, = b.parent.glob(".claudron-integrate-*")
    assert retained.name in result["detail"]
    retry = _sync(b, capsys, 1)
    assert retry["quarantined"] == result["quarantined"]
    assert list(b.parent.glob(".claudron-integrate-*")) == [retained]


@pytest.mark.parametrize("operator", ["upstream", "local"])
def test_bracketed_prose_requires_explicit_reconciliation(synced_pair, capsys, operator):
    a, b = synced_pair
    guide = NAV.with_name("guide.md")
    (a / guide).write_text((a / NOTE).read_text().replace("Shared Note", "Guide [v2]"))
    _git(a, "add", str(guide))
    _seed(a, b)
    authored = a if operator == "upstream" else b
    prose = "Keep this operator note"
    for root, title in [(a, "Alpha"), (b, "Bravo")]:
        if root == authored:
            (root / NAV).write_text(f"- [Guide](guide.md) — {prose}\n")
        _capture(root, title)
        _navigation(root)  # The second pass must not silently drop the operator's text.
        _git(root, "commit", "-m", "navigation")
    _git(a, "push")
    tips = [_git(root, "rev-parse", "HEAD").stdout.strip() for root in (a, b)]
    before = _tree_fingerprint(b)
    for root in (a, b):
        assert (root / NAV).read_text().count(prose) == int(root == authored)
    result = _sync(b, capsys, 1)
    assert result["quarantined"] == [str(NAV)] and not result["pushed"]
    assert _tree_fingerprint(b) == before
    assert not has_conflict_markers((b / NAV).read_text())
    assert _git(b, "ls-remote", "origin", "refs/heads/main").stdout.split()[0] == tips[0]
    retained, = b.parent.glob(".claudron-integrate-*")
    assert retained.name in result["detail"]

    # Explicit operator choice in this fixture only. Keep the prose-bearing
    # version, then regenerate the list from both sets of notes.
    side = "theirs" if authored == a else "ours"
    _git(b, "merge", "--no-commit", "-X" + side, "origin/main")
    _navigation(b)
    _git(b, "add", str(NAV))  # Stage the explicit resolution during the manual merge.
    _git(b, "commit", "-m", "retain operator description")
    assert _sync(b, capsys, 0)["pushed"]
    _sync(a, capsys, 0)
    for root in (a, b):
        for tip in tips:
            _git(root, "merge-base", "--is-ancestor", tip, "HEAD")
        text = (root / NAV).read_text()
        assert text.count(prose) == 1 and f"[Guide [v2]](guide.md) — {prose}" in text
        assert "[Alpha]" in text and "[Bravo]" in text
        assert not _git(root, "status", "--porcelain").stdout


def test_operator_branch_during_regeneration_is_not_advanced(synced_pair, capsys, monkeypatch):
    from claudron import sync as sync_mod

    a, b = synced_pair
    _seed(a, b)
    for root, title in [(a, "Alpha"), (b, "Bravo")]:
        _capture(root, title)
        _git(root, "commit", "-m", "navigation")
    _git(a, "push")
    before = _tree_fingerprint(b)
    remote = _git(a, "rev-parse", "HEAD").stdout.strip()
    real = sync_mod.run_git
    claimed = []

    def claim_before_commit(root, *args, **kwargs):
        if args[:4] == ("commit", "-q", "-m", "sync: regenerate navigation"):
            _git(root, "switch", "-c", "operator")
            claimed.append((root, _git(root, "rev-parse", "HEAD").stdout.strip()))
        return real(root, *args, **kwargs)

    monkeypatch.setattr(sync_mod, "run_git", claim_before_commit)
    result = _sync(b, capsys, 1)
    (retained, operator_tip), = claimed
    assert result["quarantined"] == [str(NAV)] and not result["pushed"]
    assert _git(b, "rev-parse", "operator").stdout.strip() == operator_tip
    assert retained.is_dir()
    assert _tree_fingerprint(b) == before
    assert _git(a, "ls-remote", "origin", "refs/heads/main").stdout.split()[0] == remote
