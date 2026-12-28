"""A read takes what lies in the vault itself: no link below its root, and no index row that leads elsewhere (#289)."""

from __future__ import annotations

import json
import os
import shutil
import sys
from contextlib import contextmanager
from pathlib import Path

import pytest

from claudron import tags
from claudron.cli import main
from claudron.doctor import MIGRATIONS, diagnose
from claudron.graph import build_graph
from claudron.knowledge import build_index, ensure_index, link_report, load_index, lookup, related
from claudron.session import recall, render_brief
from claudron.subjects import subjects
from claudron.vault import (backfill_updated, detect, index_stamp, init, iter_markdown_files, scan_quarantine,
                            status, vault_markdown_files)

MARK = "zebrafinch"
#: A word of the same notes to search for: recall repeats the query in its answer.
WORD = "meadow"
NEAR = "_shared/knowledge/near.md"
OWN = "projects/alpha/own.md"

_opened: list[str] | None = None


def _audit(event: str, args: tuple) -> None:
    if _opened is not None and event in ("open", "os.scandir", "os.listdir") and args and isinstance(
            args[0], (str, bytes, os.PathLike)):
        _opened.append(os.path.realpath(os.fsdecode(args[0])))


sys.addaudithook(_audit)


@contextmanager
def nothing_opened_in(folder: Path):
    """No file below *folder* is opened and no folder there is listed, whatever name leads to it."""
    global _opened
    _opened = seen = []
    try:
        yield
    finally:
        _opened = None
    inside = os.path.realpath(folder)
    assert not [path for path in seen if path == inside or path.startswith(inside + os.sep)]


def _note(title: str, body: str, *, kind: str = "knowledge", extra: str = "") -> str:
    return (f"---\ntitle: {title}\ntype: {kind}\nstatus: current\nowner: t\nmaturity: verified\n"
            f"created: 2026-01-01\nupdated: 2026-01-01\n{extra}---\n\n{body}\n")


@pytest.fixture
def place(tmp_path):
    """A vault with a reviewed note in the hub, a project and a team, and a folder beside it that is not the vault."""
    root = tmp_path / "vault"
    init(root)
    for rel, title in ((NEAR, "Near alpha"), (OWN, "Own alpha"), ("crew/shared/knowledge/crew.md", "Crew alpha")):
        (root / rel).parent.mkdir(parents=True, exist_ok=True)
        (root / rel).write_text(_note(title, f"A neighbour of {title}. [[Near alpha]]"))
    (root / "crew/fleet.yaml").write_text("{}\n")
    away = tmp_path / "away"
    (away / "shared/knowledge").mkdir(parents=True)
    (away / "fleet.yaml").write_text("{}\n")
    for name in ("one.md", "shared/knowledge/two.md"):
        (away / name).write_text(_note(f"Far alpha {MARK}", f"{MARK} {WORD} alpha [[Wanted {MARK}]]"))
    (away / "me.md").write_text(_note("Me", MARK, kind="person"))
    (away / "TAGS.yaml").write_text(f"facets: [{MARK}]\n")
    return root, away


def _link(root: Path, rel: str, target: Path) -> None:
    path = root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_dir():
        shutil.rmtree(path)
    path.unlink(missing_ok=True)
    path.symlink_to(target)


#: The link's place in the vault, and what it leads to in the folder beside it.
FORMS = {
    "a note": ("_shared/knowledge/far.md", "one.md"),
    "a tier": ("_shared/decisions", "."),
    "the hub": ("_shared", "shared"),
    "a project": ("projects/beta", "."),
    "every project": ("projects", "."),
    "a team": ("crew2", "."),
    "a team's notes": ("crew/shared", "shared"),
    "another folder": ("papers", "."),
    "the personal tier": ("_personal", "."),
    "the conventions": ("_shared/CONVENTIONS.md", "one.md"),
    "the note about me": ("_personal/person/me.md", "me.md"),
}


def _everything(vault) -> str:
    """What the readers of a vault answer, as one text."""
    data = recall(vault, project="alpha")
    return json.dumps([
        [[hit.doc.title, hit.doc.body, str(hit.doc.source_path)] for hit in lookup("alpha", vault, limit=None)],
        [[hit.doc.title, hit.doc.body] for hit in lookup(WORD, vault, limit=None)],
        data, recall(vault, fleet="crew"), recall(vault, project="beta", query=WORD), render_brief(data),
        build_graph(vault), link_report(vault), related(vault, NEAR), [s.title for s in subjects(vault)],
    ], default=str)


@pytest.mark.parametrize("form", FORMS)
def test_what_a_link_leads_to_reaches_no_reader(place, form):
    root, away = place
    rel, target = FORMS[form]
    _link(root, rel, away / target)
    with nothing_opened_in(away):
        for _ in ("an empty index", "a warm index"):
            answer = _everything(detect(root))
            assert MARK not in answer
            assert form == "every project" or "Own alpha" in answer
            assert form == "the hub" or "Near alpha" in answer
        assert MARK not in json.dumps(status(detect(root)), default=str)
        assert not scan_quarantine(detect(root))
    assert load_index(detect(root)) is not None


def test_a_linked_system_folder_is_not_looked_into(place):
    root, away = place
    (away / ".claudron-system").touch()
    (away / f"{MARK}-team").mkdir()
    (away / f"{MARK}-team/fleet.yaml").write_text("{}\n")
    _link(root, "estate", away)
    with nothing_opened_in(away):
        vault = detect(root)
        assert list(vault.fleets) == ["crew"]
        assert MARK not in _everything(vault)


def test_a_link_inside_the_vault_is_no_second_copy(place):
    root, _ = place
    (root / "projects/beta").symlink_to(root / "projects/alpha")
    (root / "_shared/knowledge/again.md").symlink_to(root / OWN)
    assert [e["path"] for e in build_index(detect(root))["entries"]] == [
        NEAR, "crew/shared/knowledge/crew.md", OWN]


def test_a_vault_chosen_through_a_link_answers_like_the_vault(place, tmp_path):
    root, _ = place
    (tmp_path / "alias").symlink_to(root)
    plain = _everything(detect(root))
    assert "Near alpha" in plain and "Own alpha" in plain
    assert _everything(detect(tmp_path / "alias")) == plain


@pytest.mark.parametrize("rel", ["_shared/knowledge/far.md", "../away/one.md", "{away}/one.md",
                                 "_shared/knowledge/gone.md"])
def test_a_row_of_an_older_index_that_leads_elsewhere_goes(place, rel):
    root, away = place
    _link(root, "_shared/knowledge/far.md", away / "one.md")
    vault = detect(root)
    build_index(vault)
    cache = root / ".claudron/index.json"
    index = json.loads(cache.read_text())
    row = dict(index["entries"][0], title=f"Far alpha {MARK}", tier="shared", stat=index_stamp(away / "one.md"),
               path=rel.format(away=away))
    index["entries"] = [e for e in index["entries"] if e["path"] != row["path"]] + [row]
    cache.write_text(json.dumps(index))
    with nothing_opened_in(away):
        assert MARK not in _everything(detect(root))
    assert row["path"] not in [e["path"] for e in ensure_index(vault)["entries"]]


@pytest.mark.parametrize("rel", ["_shared/knowledge/far.md", "../away/one.md", "{away}/one.md"])
def test_a_row_a_caller_brings_along_opens_nothing_elsewhere(place, rel):
    root, away = place
    _link(root, "_shared/knowledge/far.md", away / "one.md")
    vault = detect(root)
    rows = ensure_index(vault)["entries"]
    row = dict(rows[0], title="Brought", path=rel.format(away=away))
    with nothing_opened_in(away):
        assert MARK not in json.dumps(related(vault, NEAR, entries=[*rows, row]))


@pytest.mark.parametrize("name, target", [("gone.md", "none.md"), ("round.md", "round.md"), ("round", "round")])
def test_a_link_without_a_target_leaves_the_checks_and_the_index_in_order(place, capsys, name, target):
    root, _away = place
    _link(root, f"_shared/knowledge/{name}", root / "_shared/knowledge" / target)
    build_index(detect(root))
    assert load_index(detect(root)) is not None
    assert main(["--vault", str(root), "validate"]) == 0
    assert "D002" not in {f.code for f in diagnose(detect(root)).findings}
    capsys.readouterr()


def test_a_linked_tag_registry_is_none(place):
    root, away = place
    _link(root, "_shared/TAGS.yaml", away / "TAGS.yaml")
    with nothing_opened_in(away):
        assert tags.load(detect(root)) is None


def test_adoption_writes_into_no_linked_note(place):
    root, away = place
    text = _note("Old alpha", "words").replace("updated: 2026-01-01\n", "")
    (away / "old.md").write_text(text)
    (root / "_shared/knowledge/old.md").write_text(text)
    _link(root, "_shared/knowledge/linked.md", away / "old.md")
    assert backfill_updated(root) == 1
    assert (away / "old.md").read_text() == text


def test_a_doctor_migration_writes_into_no_linked_note(place):
    root, away = place
    text = _note("Old alpha", "words", extra="tags: [origin:session-harvest]\n").replace("verified", "draft")
    own = root / "_shared/knowledge/old.md"
    for path in (away / "old.md", own):
        path.write_text(text)
    _link(root, "_shared/knowledge/linked.md", away / "old.md")
    assert next(m for m in MIGRATIONS if m.id == "m003").apply(detect(root)) == [own]
    assert "source_type: session" in own.read_text()
    assert (away / "old.md").read_text() == text


def test_the_walk_finds_what_a_recursive_glob_finds_in_its_order(tmp_path):
    base = tmp_path / "vault/_shared/knowledge"
    for rel in ("b.md", "a-b/z.md", "a/z.md", "a/b/c.md", ".hidden/h.md", "A.md", "a.md", "ä.md", "x.MD", "x.txt",
                "a/INDEX.md", "CONVENTIONS.md", "a/.dot.md", "a b/c d.md"):
        (base / rel).parent.mkdir(parents=True, exist_ok=True)
        (base / rel).write_text("x")
    root = tmp_path / "vault"
    assert list(iter_markdown_files(base, root, skip_non_notes=False)) == sorted(base.rglob("*.md"))
    assert {p.name for p in iter_markdown_files(base, root)} == {
        p.name for p in base.rglob("*.md")} - {"INDEX.md", "CONVENTIONS.md"}


def test_only_a_regular_file_is_a_note(place):
    root, _ = place
    (root / "_shared/knowledge/folder.md").mkdir()
    os.mkfifo(root / "_shared/knowledge/pipe.md")
    assert [str(p.relative_to(root)) for p in iter_markdown_files(root / "_shared/knowledge", root)] == [NEAR]
    assert load_index(detect(root)) is None and "Near alpha" in _everything(detect(root))
    assert load_index(detect(root)) is not None


def _d011(root):
    return [f for f in diagnose(detect(root)).findings if f.code == "D011"]


@pytest.mark.parametrize("form", FORMS)
def test_doctor_counts_what_is_left_out_and_names_the_first(place, form):
    root, away = place
    rel, target = FORMS[form]
    _link(root, rel, away / target)
    with nothing_opened_in(away):
        [found] = _d011(root)
    assert found.severity == "warning" and found.path == rel
    assert found.message.startswith("1 linked file(s) or folder(s) left out of search and briefs")
    assert "away" not in found.message and MARK not in found.message


def test_doctor_counts_several_links_and_a_folder_deeper_down(place):
    root, away = place
    for rel, target in (("papers", "."), ("_shared/knowledge/sub", "."), ("_shared/TAGS.yaml", "TAGS.yaml"),
                        ("_shared/knowledge/gone.md", "none.md")):
        _link(root, rel, away / target)
    [found] = _d011(root)
    assert found.message.startswith("4 linked") and found.path == "_shared/TAGS.yaml"


def test_doctor_is_quiet_about_links_that_hide_no_note(place):
    root, away = place
    assert not _d011(root)
    for rel in ("AGENTS.md", "_shared/knowledge/CLAUDE.md", "_shared/knowledge/picture.png", "crew/library/far.md",
                "crew/runtime/bots", "_unindexed", ".hidden"):
        _link(root, rel, away / "one.md" if "." in Path(rel).name[1:] else away)
    assert not _d011(root)
    assert root / "AGENTS.md" not in vault_markdown_files(detect(root))
