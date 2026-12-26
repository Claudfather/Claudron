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
    assert not list(b.parent.glob(".claudron-integrate-*"))
