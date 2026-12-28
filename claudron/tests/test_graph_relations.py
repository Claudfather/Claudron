"""Header relations in ``related``, ``links`` and ``graph`` (#275)."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from claudron import knowledge
from claudron.cli import main
from claudron.graph import build_graph
from claudron.knowledge import _relation_targets, build_index, ensure_index, link_report, related
from claudron.navigation import render_navigation
from claudron.vault import detect

K = "_shared/knowledge/"
JANE = "_personal/person/jane-doe.md"


def _note(vault: Path, path: str, title: str, *header: str, body: str = "plain", kind: str = "knowledge") -> None:
    md = vault / path
    md.parent.mkdir(parents=True, exist_ok=True)
    lines = [f"title: {title}", f"type: {kind}", "status: current", "owner: t",
             "created: 2026-01-01", "updated: 2026-01-01", *header]
    md.write_text("---\n" + "\n".join(lines) + f"\n---\n\n# {title}\n\n{body}\n")


def _vault(tmp_path: Path) -> Path:
    v = tmp_path / "v"
    (v / "_shared" / "knowledge").mkdir(parents=True)
    return v


def _person(v: Path, *header: str, body: str = "plain") -> None:
    _note(v, JANE, "Jane Doe", *header, body=body, kind="person")


def _rows(v: Path, name: str, **kw) -> dict:
    return {r["path"]: r for r in related(detect(v), K + name, **kw)}


def _broken(v: Path) -> list[dict]:
    return link_report(detect(v))["broken"]


class TestRelationTargets:
    @pytest.mark.parametrize("header", [
        "depends_on: [[One]]",
        "depends_on:\n  - [[One]]\n  - [[Two]]",
        "depends_on: [[[One]], [[Two]]]",
        'depends_on:\n  - "[[One]]"\n  - Two',
    ])
    def test_every_written_form_indexes_as_names(self, tmp_path: Path, header: str):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", header)
        [entry] = build_index(detect(v))["entries"]
        assert entry["relations"]["depends_on"] in (["One"], ["One", "Two"])

    def test_an_unquoted_list_draws_the_index_tree(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "Alpha")
        _note(v, K + "b.md", "Beta", "part_of:\n  - [[Alpha]]")
        vault = detect(v)
        text = render_navigation(vault, v / "_shared" / "knowledge", ensure_index(vault)).text
        lines = [ln for ln in text.splitlines() if "](" in ln]
        assert lines[0].startswith("- [Alpha]") and lines[1].startswith("  - [Beta]")

    def test_a_list_that_holds_itself_ends(self):
        endless: list = []
        endless.append(endless)
        assert _relation_targets(endless) == []


class TestOldIndex:
    def test_an_index_written_with_9_is_rebuilt_once_and_reads_right(self, tmp_path: Path, monkeypatch):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", "depends_on:\n  - [[B]]")
        build_index(detect(v))
        path = v / ".claudron" / "index.json"
        old = json.loads(path.read_text())
        old["schema_version"] = 9
        old["entries"][0]["relations"] = {"depends_on": ["['B']"]}  # as format 9 stored it
        path.write_text(json.dumps(old))

        read: list = []
        entry_of = knowledge.index_entry
        monkeypatch.setattr(knowledge, "index_entry", lambda *args: read.append(args) or entry_of(*args))
        [entry] = ensure_index(detect(v))["entries"]
        assert entry["relations"]["depends_on"] == ["B"]
        ensure_index(detect(v))
        assert len(read) == 1  # the one note was read for the rebuild and not again


class TestRelated:
    def test_a_relation_shows_in_both_directions_and_is_named(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", 'part_of: ["[[B]]"]')
        _note(v, K + "b.md", "B")
        out = _rows(v, "a.md")[K + "b.md"]
        assert (out["direction"], out["relations"], out["in_text"]) == (
            "out", [{"name": "part_of", "direction": "out"}], False)
        back = _rows(v, "b.md")[K + "a.md"]
        assert (back["direction"], back["relations"]) == ("in", [{"name": "part_of", "direction": "in"}])

    def test_text_and_relation_make_one_row(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", body="see [[B]]")
        _note(v, K + "b.md", "B", "related: [A]", "depends_on: [A]")
        rows = related(detect(v), K + "a.md")
        assert len(rows) == 1
        assert rows[0]["direction"] == "both"
        assert rows[0]["in_text"] is True
        assert rows[0]["relations"] == [
            {"name": "depends_on", "direction": "in"}, {"name": "related", "direction": "in"}]

    def test_one_relation_written_on_both_notes_reads_both(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", "related: [B]")
        _note(v, K + "b.md", "B", "related: [A]")
        assert _rows(v, "a.md")[K + "b.md"]["relations"] == [{"name": "related", "direction": "both"}]

    def test_a_relation_is_walked_and_a_farther_row_names_none(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", "part_of: [B]")
        _note(v, K + "b.md", "B", "part_of: [C]")
        _note(v, K + "c.md", "C")
        far = _rows(v, "a.md", hops=2)[K + "c.md"]
        assert (far["direction"], far["relations"], far["in_text"]) == ("2-hop", [], False)


class TestLinks:
    def test_a_relation_ends_orphanhood_supersedes_too(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "new.md", "New", "supersedes: [Old]", "related: [Other]")
        _note(v, K + "old.md", "Old")
        _note(v, K + "other.md", "Other")
        assert link_report(detect(v))["orphans"] == [K + "new.md"]

    def test_a_relation_to_itself_leaves_the_note_an_orphan(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", "related: [A]")
        assert link_report(detect(v))["orphans"] == [K + "a.md"]

    def test_only_a_missing_name_written_as_a_link_is_broken(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", 'part_of: ["[[Quoted Gone]]"]', "depends_on: [[Bare Gone]]",
              "owned_by: [The Ops Team, Someone]")
        assert _broken(v) == [
            {"src": K + "a.md", "target": "Bare Gone", "relation": "depends_on"},
            {"src": K + "a.md", "target": "Quoted Gone", "relation": "part_of"},
        ]

    def test_a_missing_name_in_text_and_header_is_one_row(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", "related: [[gone]]", body="see [[Gone]]")
        assert _broken(v) == [{"src": K + "a.md", "target": "Gone", "relation": "related"}]

    def test_two_relations_to_one_missing_name_are_each_named(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", "related: [[Gone]]", "depends_on: [[Gone]]")
        assert [b["relation"] for b in _broken(v)] == ["depends_on", "related"]


class TestPersonNotes:
    """A relation shows no more than the text does: a plain name is no link there either."""

    def test_a_plain_name_does_not_reach_a_person_note(self, tmp_path: Path):
        v = _vault(tmp_path)
        _person(v)
        _note(v, K + "a.md", "A", "owned_by: [Jane Doe]")
        assert related(detect(v), K + "a.md") == []
        assert JANE in link_report(detect(v))["orphans"]
        assert _broken(v) == []
        assert build_graph(detect(v))["edges"] == []

    def test_a_plain_name_in_a_person_note_does_not_show_that_note(self, tmp_path: Path):
        v = _vault(tmp_path)
        _person(v, "related: [A]")
        _note(v, K + "a.md", "A")
        assert related(detect(v), K + "a.md") == []

    def test_a_written_link_reaches_a_person_note_as_in_text(self, tmp_path: Path):
        v = _vault(tmp_path)
        _person(v)
        _note(v, K + "a.md", "A", "owned_by: [[Jane Doe]]")
        assert related(detect(v), K + "a.md")[0]["path"] == JANE


class TestGraph:
    def test_edges_name_their_relations_and_stay_one_per_pair(self, tmp_path: Path):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", "part_of: [B]", 'depends_on: ["[[C]]", "[[Gone]]", Words]', body="see [[B]]")
        _note(v, K + "b.md", "B")
        _note(v, K + "c.md", "C")
        graph = build_graph(detect(v))
        edges = {(e["source"], e["target"]): e for e in graph["edges"]}
        assert len(graph["edges"]) == len(edges) == 3
        both = edges[K + "a.md", K + "b.md"]
        assert (both["relations"], both["in_text"]) == ([{"name": "part_of", "direction": "out"}], True)
        only = edges[K + "a.md", K + "c.md"]
        assert (only["relations"], only["in_text"]) == ([{"name": "depends_on", "direction": "out"}], False)
        assert (K + "a.md", "?gone") in edges
        degrees = {n["id"]: n["deg"] for n in graph["nodes"]}
        assert degrees == {K + "a.md": 3, K + "b.md": 1, K + "c.md": 1, "?gone": 1}


class TestShapeAndOutput:
    def _data(self, v: Path, capsys, *argv: str) -> dict:
        assert main(["--vault", str(v), *argv, "--json"]) == 0
        return json.loads(capsys.readouterr().out)["data"]

    def test_todays_fields_keep_name_order_and_meaning(self, tmp_path: Path, capsys):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", body="see [[B]] and [[Gone]]")
        _note(v, K + "b.md", "B")

        data = self._data(v, capsys, "related", "A")
        assert list(data) == ["note", "related"]
        [row] = data["related"]
        assert list(row.items())[:5] == [
            ("path", K + "b.md"), ("title", "B"), ("tier", "shared"), ("direction", "out"), ("hops", 1)]
        assert list(row)[5:] == ["relations", "in_text"]

        data = self._data(v, capsys, "links")
        assert data == {"broken": [{"src": K + "a.md", "target": "Gone"}], "orphans": [K + "a.md"]}
        assert list(data["broken"][0]) == ["src", "target"]

        data = self._data(v, capsys, "graph")
        assert list(data) == ["nodes", "edges"]
        assert [list(e) for e in data["edges"]] == [["source", "target", "relations", "in_text"]] * 2
        assert [(e["source"], e["target"]) for e in data["edges"]] == [
            (K + "a.md", K + "b.md"), (K + "a.md", "?gone")]

    def test_plain_output_names_the_relation(self, tmp_path: Path, capsys):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", "part_of: [B]", "related: [[Gone]]")
        _note(v, K + "b.md", "B")
        assert main(["--vault", str(v), "related", "A"]) == 0
        assert capsys.readouterr().out.rstrip().endswith("(part_of)")
        assert main(["--vault", str(v), "links", "--broken"]) == 0
        assert f"[[Gone]]  ← {K}a.md  (related)" in capsys.readouterr().out

    def test_plain_output_says_which_way_when_the_row_is_both(self, tmp_path: Path, capsys):
        v = _vault(tmp_path)
        _note(v, K + "a.md", "A", body="see [[B]]")
        _note(v, K + "b.md", "B", "part_of: [A]")
        assert main(["--vault", str(v), "related", "A"]) == 0
        assert capsys.readouterr().out.rstrip().endswith("(part_of in)")
