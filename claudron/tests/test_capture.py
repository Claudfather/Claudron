"""Tests for the write engine and `claudron capture` (E2 PR2)."""

from __future__ import annotations

import io
import json
from pathlib import Path
from textwrap import dedent

import pytest

from claudron.cli import main
from claudron.knowledge import resolve_wikilinks
from claudron.schema import parse_note
from claudron.vault import clear_stale_cache, detect


def _existing(vault: Path, *, status: str = "current", aliases: str | None = None) -> Path:
    """A pre-existing shared note for dedup scenarios."""
    alias_line = f"aliases: [{aliases}]\n" if aliases else ""
    path = vault / "_shared" / "knowledge" / "retry-strategy.md"
    path.write_text(
        "---\n"
        "title: Retry Strategy\n"
        "type: knowledge\n"
        f"status: {status}\n"
        f"{alias_line}"
        "owner: mason\n"
        "created: 2026-06-01\n"
        "updated: 2026-06-10\n"
        "---\n\n# Retry Strategy\n\nExponential backoff everywhere.\n"
    )
    return path


class TestCaptureCreates:
    def test_round_trip_strict_valid_draft(self, vault_dir: Path, capsys):
        """The write-path guarantee: capture output is strict-valid on disk
        and enters at maturity: draft (agent write, SCHEMA.md)."""
        rc = main(["--vault", str(vault_dir), "capture",
                   "--type", "knowledge", "--title", "Circuit Breakers",
                   "--body", "Trip after 5 consecutive failures.",
                   "--tags", "resilience", "--owner", "bot-1", "--json"])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        assert env["data"]["action"] == "created"
        path = Path(env["data"]["path"])
        fm, body, err = parse_note(path.read_text())
        assert err is None
        assert fm["maturity"] == "draft"
        assert fm["owner"] == "bot-1"
        assert "Trip after 5" in body
        assert main(["validate", str(path), "--strict"]) == 0

    def test_project_scope_and_yaml_special_title(self, vault_with_projects: Path, capsys):
        rc = main(["--vault", str(vault_with_projects), "capture",
                   "--type", "knowledge", "--title", "Pooling: 2026 findings",
                   "--body", "B.", "--project", "storydump", "--owner", "b", "--json"])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        path = Path(env["data"]["path"])
        assert "projects/storydump" in str(path)
        fm, _, err = parse_note(path.read_text())
        assert err is None and fm["title"] == "Pooling: 2026 findings"

    def test_owner_derived_when_absent(self, vault_dir: Path, capsys, monkeypatch):
        monkeypatch.setenv("USER", "cap-user")
        import subprocess
        monkeypatch.setattr(subprocess, "run",
                            lambda *a, **k: (_ for _ in ()).throw(FileNotFoundError()))
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Ownerless Capture", "--body", "B.", "--json"])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        fm, _, _ = parse_note(Path(env["data"]["path"]).read_text())
        assert fm["owner"] == "cap-user"

    def test_stdin_json_mode(self, vault_dir: Path, capsys, monkeypatch):
        import io
        finding = {"type": "decision", "title": "Use Backoff",
                   "body": "Decided.", "owner": "bot-2", "tags": ["adr"]}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(finding)))
        rc = main(["--vault", str(vault_dir), "capture", "--stdin", "--json"])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        assert env["data"]["action"] == "created"
        fm, _, _ = parse_note(Path(env["data"]["path"]).read_text())
        assert fm["type"] == "decision" and fm["tags"] == ["adr"]


class TestCaptureProvenance:
    """`source_url` / `source_type` carried into frontmatter (Claudron #44).

    SCHEMA.md has typed both fields since v1; capture dropped them, so every
    consumer with a provenance to record folded it into a body line — coupling
    itself to how `session.py:_summary` picks a summary. The fields are the
    transport; the body line was never one.
    """

    def _capture(self, vault_dir: Path, capsys, *extra: str) -> dict:
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Pool Exhaustion", "--body", "Ship it.",
                   "--owner", "bot-1", "--json", *extra])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        fm, _, err = parse_note(Path(env["data"]["path"]).read_text())
        assert err is None
        return fm

    def test_flags_land_in_frontmatter_and_strict_validate(
        self, vault_dir: Path, capsys
    ):
        fm = self._capture(
            vault_dir, capsys,
            "--source-url", "https://example.com/a?x=1", "--source-type", "url",
        )
        assert fm["source_url"] == "https://example.com/a?x=1"
        assert fm["source_type"] == "url"
        assert main(["validate", "--strict",
                     str(vault_dir / "_shared" / "knowledge")]) == 0

    def test_stdin_keys_land_too(self, vault_dir: Path, capsys, monkeypatch):
        """Programmatic writers pass JSON on stdin; the fields must reach them
        by the same door as every other capture field."""
        import io

        finding = {"type": "knowledge", "title": "Ingested Article",
                   "body": "B.", "owner": "bot-2",
                   "source_url": "https://example.com/b", "source_type": "url"}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(finding)))
        assert main(["--vault", str(vault_dir), "capture", "--stdin", "--json"]) == 0
        env = json.loads(capsys.readouterr().out)
        fm, _, _ = parse_note(Path(env["data"]["path"]).read_text())
        assert fm["source_url"] == "https://example.com/b"
        assert fm["source_type"] == "url"

    def test_absent_when_not_supplied(self, vault_dir: Path, capsys):
        """Optional means absent, not empty. A blank `source_url:` would make
        every unsourced note look sourced-but-unknown."""
        fm = self._capture(vault_dir, capsys)
        assert "source_url" not in fm and "source_type" not in fm

    def test_url_needing_yaml_quoting_round_trips(self, vault_dir: Path, capsys):
        """Frontmatter is hand-assembled; a URL that YAML would re-read as
        something else must come back byte-identical."""
        tricky = "https://example.com/a #b"
        fm = self._capture(vault_dir, capsys, "--source-url", tricky)
        assert fm["source_url"] == tricky

    def test_source_type_is_the_schema_vocabulary(self, vault_dir: Path, capsys):
        """SCHEMA.md types the field `url | file | inline`. The door does not
        mint values outside its own ratified vocabulary — an out-of-vocabulary
        value is a usage error, not an unvalidatable note on disk."""
        with pytest.raises(SystemExit) as exc:
            main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                  "--title", "T", "--body", "B.", "--source-type", "article"])
        assert exc.value.code == 2

    def test_stdin_source_type_obeys_the_same_vocabulary(
        self, vault_dir: Path, capsys, monkeypatch
    ):
        """The *machine* spelling is the one that has to hold.

        `choices` on the flag guards the human path; the contract sends every
        programmatic writer through `--stdin`, so a check that lives only in
        argparse leaves the door that matters wide open — and writes a note
        whose `source_type` the schema does not define.
        """
        import io

        finding = {"type": "knowledge", "title": "Smuggled Type", "body": "B.",
                   "owner": "bot-3", "source_type": "article"}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(finding)))
        rc = main(["--vault", str(vault_dir), "capture", "--stdin"])
        assert rc == 2
        assert "source_type" in capsys.readouterr().err
        assert not list((vault_dir / "_shared" / "knowledge").glob("smuggled*"))

    def test_no_last_verified_stamp(self, vault_dir: Path, capsys):
        """Deferred to #54/#55 — the field's meaning is 'structurally verified',
        and nothing here verifies anything. Stamping it at capture time would
        make every unverified note claim verification."""
        fm = self._capture(vault_dir, capsys, "--source-url", "https://x/y")
        assert "last_verified" not in fm


class TestCaptureDedup:
    """Dedup routes, never hard-rejects (E3 contract, cycle-1 fold)."""

    def test_exact_title_suggests_update(self, vault_dir: Path, capsys):
        existing = _existing(vault_dir)
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Retry Strategy", "--body", "New angle.",
                   "--owner", "b", "--json"])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        assert env["data"]["action"] == "suggest_update"
        assert env["data"]["path"].endswith("retry-strategy.md")
        assert "Retry Strategy" in env["data"]["reason"]
        # Nothing new written
        assert (vault_dir / "_shared" / "knowledge" / "retry-strategy.md").read_text().count("Addendum") == 0
        assert existing.read_text().count("New angle") == 0

    def test_alias_match_suggests_update(self, vault_dir: Path, capsys):
        _existing(vault_dir, aliases="Backoff Policy")
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Backoff Policy", "--body", "B.",
                   "--owner", "b", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 0 and env["data"]["action"] == "suggest_update"

    def test_written_flag_distinguishes_a_save_from_a_suggestion(
        self, vault_dir: Path, capsys
    ):
        """PR-H (Juncture B): a dedup suggestion succeeds (exit 0, ok:true)
        having written nothing — `written` is the signal a CLI-wrapping skill
        must branch on, or it silently drops the finding."""
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Retry Strategy", "--body", "First.",
                   "--owner", "b", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 0 and env["data"]["action"] == "created"
        assert env["data"]["written"] is True

        # Same title again → dedup routes to suggest_*; nothing written.
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Retry Strategy", "--body", "Second.",
                   "--owner", "b", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 0 and env["ok"] is True          # command succeeded
        assert env["data"]["action"].startswith("suggest_")
        assert env["data"]["written"] is False        # …but no note landed

    def test_stale_match_suggests_supersede(self, vault_dir: Path, capsys):
        _existing(vault_dir, status="stale")
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Retry Strategy", "--body", "Fresh truth.",
                   "--owner", "b", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 0 and env["data"]["action"] == "suggest_supersede"

    def test_ratified_decision_attracts_dedup(self, vault_dir: Path, capsys):
        """Gauntlet fix: a ratified decision is authoritative — a same-title
        capture must suggest updating it, never silently twin it (dedup
        skips DEDUP_EXEMPT, not the staleness set)."""
        (vault_dir / "_shared" / "decisions" / "retry-strategy.md").write_text(
            "---\ntitle: Retry Strategy\ntype: decision\nstatus: ratified\n"
            "owner: chris\ncreated: 2026-06-01\nupdated: 2026-06-01\n"
            "---\n\n# Retry Strategy\n\nRatified.\n"
        )
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Retry Strategy", "--body", "Twin attempt.",
                   "--owner", "b", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 0 and env["data"]["action"] == "suggest_update"

    def test_write_path_keeps_index_fresh(self, vault_dir: Path, capsys):
        """Gauntlet fix (Θ(N²)): capture maintains the index — after a
        write, the index loads fresh (no rebuild) and already contains the
        new note's entry."""
        from claudron.knowledge import load_index
        from claudron.vault import clear_stale_cache, detect

        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Fresh Index Proof", "--body", "B.",
                   "--owner", "b", "--json"])
        assert rc == 0
        capsys.readouterr()
        clear_stale_cache()
        index = load_index(detect(vault_dir))
        assert index is not None, "index stale after capture — rebuild-per-write regression"
        assert any(e["title"] == "Fresh Index Proof" for e in index["entries"])

    def test_terminal_match_does_not_attract(self, vault_dir: Path, capsys):
        """A superseded note is done — same title creates fresh."""
        _existing(vault_dir, status="superseded")
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Retry Strategy", "--body", "Successor.",
                   "--owner", "b", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 0 and env["data"]["action"] == "created"
        # slug taken by the superseded note → suffixed
        assert env["data"]["path"].endswith("retry-strategy-2.md")

    def test_force_creates_despite_duplicate(self, vault_dir: Path, capsys):
        _existing(vault_dir)
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Retry Strategy", "--body", "Deliberate twin.",
                   "--owner", "b", "--force", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 0 and env["data"]["action"] == "created"
        assert env["data"]["path"].endswith("retry-strategy-2.md")

    def _data(self, vault: Path, capsys, title: str, body: str, *extra: str) -> dict:
        rc = main(["--vault", str(vault), "capture", "--type", "knowledge", "--title", title,
                   "--body", body, "--owner", "b", "--json", *extra])
        assert rc == 0
        return json.loads(capsys.readouterr().out)["data"]

    @pytest.mark.parametrize("title, body, matched", [
        ("Retry Strategy", "New angle.", "same title"),
        ("Backoff Policy", "New angle.", "your title is one of its aliases"),
        ("Retry: Strategy", "New angle.", "same file name"),
        ("Another Name", "Exponential backoff everywhere.", "same text"),
        ("Retry Strategy", "Exponential backoff everywhere.", "same title and text"),
        ("Backoff Policy", "Exponential backoff everywhere.",
         "your title is one of its aliases and the text is the same"),
    ])
    def test_the_reason_says_what_matched(self, vault_dir: Path, capsys, title, body, matched):
        _existing(vault_dir, aliases="Backoff Policy")
        data = self._data(vault_dir, capsys, title, body)
        assert data["action"] == "suggest_update"
        assert f"already covers this: {matched} (" in data["reason"]
        assert "duplicate_of" not in data  # a suggestion's `path` already is that note

    def test_a_forced_create_names_the_note_it_duplicates(self, vault_dir: Path, capsys):
        _existing(vault_dir)
        data = self._data(vault_dir, capsys, "Retry Strategy", "Deliberate twin.", "--force")
        assert data["action"] == "created"
        assert data["duplicate_of"] == "_shared/knowledge/retry-strategy.md"
        assert "'Retry Strategy' already covers this: same title (" in data["reason"]
        assert "no live duplicate" not in data["reason"]

    def test_a_forced_create_with_no_duplicate_says_so(self, vault_dir: Path, capsys):
        _existing(vault_dir)
        data = self._data(vault_dir, capsys, "Circuit Breakers", "Trip after 5.", "--force")
        assert data["reason"] == "strict-validated, no live duplicate (forced)"
        assert "duplicate_of" not in data
        assert "related" not in self._frontmatter(data)

    def _frontmatter(self, data: dict) -> dict:
        fm, _, err = parse_note(Path(data["path"]).read_text())
        assert err is None
        return fm

    def _resolves_to(self, vault: Path, link: str) -> str | None:
        clear_stale_cache()
        (hit,) = resolve_wikilinks(link, detect(vault)).values()
        return hit["path"]

    @pytest.mark.parametrize("title, body", [
        ("Retry Strategy", "Deliberate twin."),
        ("Another Name", "Exponential backoff everywhere."),
    ])
    def test_a_forced_note_links_the_note_it_duplicates(self, vault_dir: Path, capsys, title, body):
        _existing(vault_dir)
        data = self._data(vault_dir, capsys, title, body, "--force")
        assert self._frontmatter(data)["related"] == ["[[retry-strategy]]"]
        assert self._resolves_to(vault_dir, "[[retry-strategy]]") == "_shared/knowledge/retry-strategy.md"

    def _in_a_project(self, vault: Path, capsys, title: str, original_title: str = "Retry Strategy") -> dict:
        """A forced twin in a project tier, which wins a name both notes claim."""
        original = _existing(vault)
        original.write_text(original.read_text().replace("Retry Strategy", original_title), encoding="utf-8")
        (vault / "projects" / "demo").mkdir()
        return self._data(vault, capsys, title, "Exponential backoff everywhere.", "--force", "--project", "demo")

    def test_the_link_is_by_title_when_the_file_name_would_reach_the_new_note(self, vault_dir: Path, capsys):
        data = self._in_a_project(vault_dir, capsys, "Retry: Strategy")
        assert self._frontmatter(data)["related"] == ["[[Retry Strategy]]"]
        assert self._resolves_to(vault_dir, "[[Retry Strategy]]") == "_shared/knowledge/retry-strategy.md"

    @pytest.mark.parametrize("title, original_title", [
        ("Retry Strategy", "Retry Strategy"),  # both names reach the new note
        ("Retry: Strategy", "Retry [old]"),  # a link cannot carry this title
        ("Retry: Strategy", "Retry \U0001f600"),  # nor would this one read back as written
    ])
    def test_no_link_when_none_would_reach_the_original(self, vault_dir: Path, capsys, title, original_title):
        data = self._in_a_project(vault_dir, capsys, title, original_title)
        assert data["duplicate_of"] == "_shared/knowledge/retry-strategy.md"
        assert "related" not in self._frontmatter(data)

    @pytest.mark.parametrize("extra, linked", [
        ([], False),
        (["--type", "person", "--asserted-by", "user"], True),
    ])
    def test_only_a_person_note_links_a_person_note(self, vault_dir: Path, capsys, extra, linked):
        person = vault_dir / "_personal" / "person" / "jane-doe.md"
        person.parent.mkdir(parents=True)
        person.write_text(
            "---\ntitle: Jane Doe\ntype: person\nstatus: current\nowner: jane\n"
            "created: 2026-06-01\nupdated: 2026-06-10\n---\n\n# Jane Doe\n\nPrefers short replies.\n"
        )
        data = self._data(vault_dir, capsys, "Reply Style", "Prefers short replies.", "--force", *extra)
        assert data["duplicate_of"] == "_personal/person/jane-doe.md"  # the caller is told either way
        assert self._frontmatter(data).get("related", []) == (["[[jane-doe]]"] if linked else [])

    @pytest.mark.parametrize("title, given, written", [
        ("Retry Strategy", ["[[auth-patterns]]"], ["[[auth-patterns]]", "[[retry-strategy]]"]),
        ("Retry Strategy", ["[[Retry-Strategy|the old one]]"], ["[[Retry-Strategy|the old one]]"]),
        # Only the text matches, and the caller's link by the older title already leads there.
        ("Another Name", ["[[Retry Strategy]]"], ["[[Retry Strategy]]"]),
    ])
    def test_the_link_joins_the_callers_own_and_is_not_doubled(
        self, vault_dir: Path, capsys, monkeypatch, title, given, written
    ):
        _existing(vault_dir)
        finding = {"type": "knowledge", "title": title, "body": "Exponential backoff everywhere.", "owner": "b",
                   "relations": {"related": given, "part_of": ["[[Resilience]]"]}}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(finding)))
        assert main(["--vault", str(vault_dir), "capture", "--stdin", "--force", "--json"]) == 0
        fm = self._frontmatter(json.loads(capsys.readouterr().out)["data"])
        assert fm["related"] == written
        assert fm["part_of"] == ["[[Resilience]]"]


class TestCaptureUpdate:
    @pytest.mark.parametrize("maturity", ["draft", "verified"])
    def test_update_cannot_silently_drop_a_new_source(self, git_vault, capsys, maturity):
        original = "https://example.test/original"
        assert _capture(git_vault, extra=["--source-url", original, "--source-type", "url", "--json"]) == 0
        note = Path(json.loads(capsys.readouterr().out)["data"]["path"])
        rel = str(note.relative_to(git_vault))
        if maturity == "verified":
            assert main(["--vault", str(git_vault), "promote", rel, "--to", maturity, "--by", "tester"]) == 0
            capsys.readouterr()
        before = note.read_bytes()
        index = git_vault / ".claudron/index.json"
        cached = index.read_bytes()
        head = _cgit(git_vault, "rev-parse", "HEAD").stdout
        update = ["--vault", str(git_vault), "capture", "--update", rel, "--body", "Correction.",
                  "--asserted-by", "user"]
        for _ in range(2):
            assert main([*update, "--source-url", "https://example.test/new", "--source-type", "url", "--json"]) == 2
            reply = json.loads(capsys.readouterr().out)
            assert reply["ok"] is False and reply["command"] == "capture"
            assert [e["code"] for e in reply["errors"]] == ["request"]
            assert reply["data"]["action"] == "rejected" and reply["data"]["written"] is False
            assert "--update" in reply["data"]["reason"] and "amend" in reply["data"]["reason"]
            assert note.read_bytes() == before and index.read_bytes() == cached
            assert _cgit(git_vault, "rev-parse", "HEAD").stdout == head

        assert main([*update, "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["data"]["written"] is True
        fm, body, _ = parse_note(note.read_text())
        assert body.count("Correction.") == body.count("## Addendum — ") == 1
        assert (fm["source_url"], fm["source_type"], fm["maturity"]) == (original, "url", maturity)

    @pytest.mark.parametrize("extra", [
        ["--source-url", "https://example.test/new"], ["--source-url", ""],
        ["--source-type", "session"], ["--stdin"],
    ])
    def test_update_rejects_create_only_inputs(self, vault_dir, capsys, monkeypatch, extra):
        note = _existing(vault_dir)
        before = note.read_bytes()
        monkeypatch.setattr("sys.stdin", io.StringIO('{"source_url": ["bad"]}'))
        assert main(["--vault", str(vault_dir), "capture", "--update", str(note.relative_to(vault_dir)),
                     "--body", "Correction.", *extra]) == 2
        reply = capsys.readouterr()
        assert not reply.out and extra[0] in reply.err and "--update" in reply.err
        assert note.read_bytes() == before

    def test_update_appends_addendum_and_bumps_updated(self, vault_dir: Path, capsys):
        existing = _existing(vault_dir)
        rel = "_shared/knowledge/retry-strategy.md"
        rc = main(["--vault", str(vault_dir), "capture",
                   "--update", rel, "--body", "Jitter matters too.", "--json"])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        assert env["data"]["action"] == "updated"
        text = existing.read_text()
        fm, body, err = parse_note(text)
        assert err is None
        assert "## Addendum" in body and "Jitter matters too." in body
        assert str(fm["updated"]) != "2026-06-10"  # bumped
        assert "Exponential backoff everywhere." in body  # original intact
        assert main(["validate", str(existing)]) == 0

    def test_update_keeps_index_fresh(self, vault_dir: Path, capsys):
        from claudron.knowledge import load_index
        from claudron.vault import clear_stale_cache, detect

        _existing(vault_dir)
        main(["--vault", str(vault_dir), "capture",
              "--update", "_shared/knowledge/retry-strategy.md",
              "--body", "Addendum body."])
        capsys.readouterr()
        clear_stale_cache()
        index = load_index(detect(vault_dir))
        assert index is not None
        entry = next(e for e in index["entries"]
                     if e["path"] == "_shared/knowledge/retry-strategy.md")
        assert entry["updated"] != "2026-06-10"  # bumped in the index too

    def test_update_missing_note_is_usage_error(self, vault_dir: Path, capsys):
        rc = main(["--vault", str(vault_dir), "capture",
                   "--update", "_shared/knowledge/nope.md", "--body", "X."])
        assert rc == 2
        assert "no such note" in capsys.readouterr().err

    def test_update_adds_to_a_reviewed_note_only_what_the_user_asserted(self, vault_dir: Path, capsys):
        """A verified or canonical note takes an addendum only when the user asserted it: anything
        else is refused (exit 2) and the note stays as it was."""
        existing = _existing(vault_dir)
        existing.write_text(existing.read_text().replace("updated: 2026-06-10\n",
                                                         "updated: 2026-06-10\nmaturity: canonical \n"))
        before = existing.read_text()
        rel = "_shared/knowledge/retry-strategy.md"
        for who in ([], ["--asserted-by", "agent"]):
            rc = main(["--vault", str(vault_dir), "capture", "--update", rel,
                       "--body", "Text from a web page.", *who])
            assert rc == 2 and "reviewed" in capsys.readouterr().err
            assert existing.read_text() == before
        rc = main(["--vault", str(vault_dir), "capture", "--update", rel,
                   "--body", "The user said so.", "--asserted-by", "user"])
        assert rc == 0 and "The user said so." in existing.read_text()


class TestCaptureValidation:
    def test_invalid_finding_rejected_with_findings(self, vault_dir: Path, capsys, monkeypatch):
        """Schema-invalid input → exit 1, Finding elements in the envelope,
        nothing written (the write-path guarantee's other half)."""
        import io
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(
            {"type": "memo", "title": "Bad", "body": "B.", "owner": "b"})))
        rc = main(["--vault", str(vault_dir), "capture", "--stdin", "--json"])
        assert rc == 1
        env = json.loads(capsys.readouterr().out)
        assert env["ok"] is False
        assert any(f["code"] == "E002" for f in env["errors"])
        assert not list((vault_dir / "_shared" / "knowledge").glob("bad*"))

    def test_capture_scope_containment(self, vault_dir: Path, capsys):
        rc = main(["--vault", str(vault_dir), "capture", "--type", "knowledge",
                   "--title", "Esc", "--body", "B.", "--owner", "b",
                   "--project", "../../escaped"])
        assert rc == 2
        assert "escapes the vault root" in capsys.readouterr().err
        assert not (vault_dir.parent / "escaped").exists()


class TestContentAwareDedup:
    def test_identical_content_under_a_different_title_is_not_silently_created(
        self, vault_dir: Path
    ):
        """Byte-identical body under a new title must route to dedup, not
        silently create a twin (the content-blind-dedup regression)."""
        from claudron.engine import capture
        from claudron.vault import clear_stale_cache, detect

        vault = detect(vault_dir)
        body = "One exact body, captured twice under two unrelated titles."
        first = capture(
            vault, note_type="knowledge", title="Alpha One", body=body, owner="tester"
        )
        assert first.action == "created"

        clear_stale_cache()
        second = capture(
            vault,
            note_type="knowledge",
            title="Beta Two Unrelated",
            body=body,
            owner="tester",
        )
        assert (
            second.action != "created"
        ), f"identical content under a new title silently duplicated: {second.action}"
        assert second.action in ("suggest_update", "suggest_supersede")


class TestCaptureBesideUnindexed:
    def test_a_twin_in_the_unindexed_folder_is_not_a_duplicate(self, vault_dir: Path):
        """Imported material under ``_unindexed/`` is no dedup candidate: the same
        title and body are written as a new note."""
        from claudron.engine import capture
        from claudron.vault import detect

        body = "Exponential backoff everywhere."
        folder = vault_dir / "_unindexed"
        folder.mkdir()
        (folder / "retry-strategy.md").write_text(
            "---\ntitle: Retry Strategy\ntype: knowledge\nstatus: current\nowner: c\n"
            f"created: 2026-01-01\nupdated: 2026-01-01\n---\n\n{body}\n"
        )
        result = capture(
            detect(vault_dir), note_type="knowledge", title="Retry Strategy", body=body,
            owner="tester",
        )
        assert result.action == "created"


class TestCaptureStdinTags:
    """`tags` takes one grammar on both spellings (CLI_CONTRACT.md): the
    --stdin key normalizes exactly like the --tags flag — a comma string
    splits, an array passes element-wise, a scalar is one tag. Never a
    character sequence walked into the note."""

    def _capture_fm(self, vault_dir, capsys, monkeypatch, title, tags_value):
        payload = {"type": "knowledge", "title": title, "body": "Body.",
                   "owner": "t", "tags": tags_value}
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps(payload)))
        rc = main(["--vault", str(vault_dir), "capture", "--stdin", "--json"])
        assert rc == 0
        env = json.loads(capsys.readouterr().out)
        p = Path(env["data"]["path"])
        note = p if p.is_absolute() else vault_dir / p
        fm, _, err = parse_note(note.read_text())
        assert err is None
        return fm

    def test_stdin_comma_string_splits_not_char_explodes(
        self, vault_dir: Path, capsys, monkeypatch
    ):
        fm = self._capture_fm(
            vault_dir, capsys, monkeypatch, "Comma Probe", "alpha,beta"
        )
        assert fm["tags"] == ["alpha", "beta"]

    def test_stdin_array_passes_element_wise(
        self, vault_dir: Path, capsys, monkeypatch
    ):
        fm = self._capture_fm(vault_dir, capsys, monkeypatch, "Array Probe", ["x", "y"])
        assert fm["tags"] == ["x", "y"]

    def test_stdin_scalar_is_one_tag_not_a_crash(
        self, vault_dir: Path, capsys, monkeypatch
    ):
        fm = self._capture_fm(vault_dir, capsys, monkeypatch, "Scalar Probe", 5)
        assert fm["tags"] == ["5"]


# --- #157: capture is a commit ------------------------------------------------

def _cgit(cwd: Path, *args: str):
    import subprocess
    return subprocess.run(
        ["git", "-C", str(cwd), *args], capture_output=True, text=True,
        env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
             "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(cwd)},
    )


@pytest.fixture
def git_vault(vault_dir: Path) -> Path:
    """A vault that is a git repository, with a seed commit."""
    _cgit(vault_dir, "init", "-q", "-b", "main")
    _cgit(vault_dir, "config", "user.email", "t@t")
    _cgit(vault_dir, "config", "user.name", "t")
    _cgit(vault_dir, "add", "-A")
    _cgit(vault_dir, "commit", "-qm", "seed")
    return vault_dir


def _capture(vault: Path, title: str = "A Durable Finding", extra: list[str] | None = None):
    # The body is DERIVED FROM THE TITLE so successive captures in one test are
    # not deduped into `suggest_update` — which is what happened on the first
    # run of the precedence test: two captures returned a dedup suggestion, wrote
    # nothing, and the assertion read HEAD from the first one.
    return main(["--vault", str(vault), "capture", "--type", "knowledge",
                 "--title", title,
                 "--body", f"It commits itself now: {title}, distinctly.",
                 "--owner", "bench", *(extra or [])])


class TestCaptureIsACommit:
    """#157. A captured note was not durable until something else ran: the
    write door wrote the file and `sync()` committed it later. On a live host
    that window was twelve days and 62 paths, 17 under `_shared/knowledge/`, on
    the storage whose failure is that host's known outage cause."""

    def test_capture_commits_its_note_with_the_one_subject_format(
            self, git_vault: Path, capsys, monkeypatch):
        monkeypatch.setenv("CLAUDRON_ACTOR", "otis")
        assert _capture(git_vault) == 0
        out = capsys.readouterr().out
        rel = out.split(": ", 1)[1].strip()
        rel = str(Path(rel).relative_to(git_vault))
        subject = _cgit(git_vault, "log", "-1", "--format=%s", "--", rel).stdout.strip()
        assert subject == "capture(otis): A Durable Finding", subject
        body = _cgit(git_vault, "log", "-1", "--format=%b", "--", rel).stdout
        assert "type: knowledge" in body and f"path: {rel}" in body, body
        assert not _cgit(git_vault, "status", "--porcelain", "--", rel).stdout.strip(), (
            "the NOTE must be committed, not merely staged. Scoped to the note "
            "rather than the tree: this fixture has no .gitignore, so the local "
            "`.claudron/` index shows untracked and always would — asserting a "
            "clean tree would be asserting something this change does not do.")

    def test_capture_without_git_is_unchanged_and_SILENT(self, vault_dir: Path, capsys):
        """Capture must work in a plain directory — and warn about nothing
        there, or every capture of a perfectly good non-git vault carries a
        warning about a commit nobody asked for."""
        assert _capture(vault_dir) == 0
        err = capsys.readouterr().err
        assert "W108" not in err, err

    def test_capture_on_a_wedged_tree_writes_and_WARNS(self, git_vault: Path, capsys):
        """A capture must never repair a mid-surgery repository, and must never
        be refused because of one — so the note lands, the commit does not, and
        the warning says which.

        THIS TEST ASSERTED NONE OF THAT and was named for all of it (review).
        Its capture line read

            out, err = capsys.readouterr().out, capsys.readouterr and capsys.readouterr().err

        — `readouterr()` DRAINS the buffer, so the first call took `.out` and
        emptied it, the middle term was a truthiness check on a bound method
        (always true), and the third call returned `''`. So `err` was always
        empty AND nothing asserted on it. A test named `..._and_WARNS` that
        cannot observe the warning reads as coverage to every future reader,
        including one deciding whether this path is safe to change.
        """
        (git_vault / ".git" / "rebase-merge").mkdir()
        rc = _capture(git_vault, "Written During Surgery")
        captured = capsys.readouterr()          # ONE call: it drains
        err = captured.err

        assert rc == 0, "a wedged tree must not fail the capture"
        notes = list((git_vault / "_shared" / "knowledge").glob("written-during-surgery*"))
        assert notes, "THE note must be on disk — that is the whole property"
        assert notes[0].read_text().strip(), "the note is present but empty"

        # The warning the name claims, and that it NAMES THE CAUSE: a bare W108
        # would not tell an operator whether the tree is wedged or git refused.
        assert "W108" in err, f"no warning on a wedged tree: {err!r}"
        assert "NOT committed" in err, err
        # KEYED ON THE INTERPOLATED CAUSE, not on prose that is always there.
        # The first version of this assertion accepted "mid-surgery" — which
        # appears in the message's STATIC tail ("a capture never repairs a
        # mid-surgery repository"), so dropping `{interrupted}` entirely still
        # passed it. Found by mutating the message, not by reading it. The
        # dynamic half is `_interrupted_state`'s own words, and nothing else in
        # this message says "stopped".
        assert "is stopped part-way" in err, (
            "the warning does not carry the INTERPOLATED cause — a bare W108 "
            f"cannot tell an operator a wedged tree from a refused commit: {err!r}")

        # And the stated fallback holds: uncommitted, so the safety net gets it.
        assert _cgit(git_vault, "status", "--porcelain", "--",
                     str(notes[0].relative_to(git_vault))).stdout.strip(), (
            "the note must be left uncommitted for `claudron sync` to pick up")

    def test_capture_subject_actor_precedence(self, git_vault: Path, capsys, monkeypatch):
        monkeypatch.delenv("CLAUDRON_ACTOR", raising=False)
        monkeypatch.setenv("BOT_NAME", "from-bot-name")
        assert _capture(git_vault, "Precedence One") == 0
        capsys.readouterr()
        assert "capture(from-bot-name): Precedence One" in _cgit(
            git_vault, "log", "-1", "--format=%s").stdout

        monkeypatch.setenv("CLAUDRON_ACTOR", "from-actor")
        assert _capture(git_vault, "Precedence Two") == 0
        capsys.readouterr()
        assert "capture(from-actor): Precedence Two" in _cgit(
            git_vault, "log", "-1", "--format=%s").stdout

        monkeypatch.delenv("CLAUDRON_ACTOR")
        monkeypatch.delenv("BOT_NAME")
        assert _capture(git_vault, "Precedence Three") == 0
        capsys.readouterr()
        assert "capture(operator): Precedence Three" in _cgit(
            git_vault, "log", "-1", "--format=%s").stdout

    def test_no_commit_writes_without_committing(self, git_vault: Path, capsys):
        assert _capture(git_vault, "Batched Note", ["--no-commit"]) == 0
        capsys.readouterr()
        assert _cgit(git_vault, "status", "--porcelain").stdout.strip(), (
            "--no-commit must leave the note uncommitted — that is its purpose")


class TestAFailedCommitNeverLosesTheNote:
    """#157 requirement 1, and the property the whole change rests on: this must
    be STRICTLY ADDITIVE in durability. Write the file, THEN commit. Every
    failure path leaves an uncommitted note, which is exactly the behaviour
    being replaced — so no ordering here can end with the note neither written
    nor committed, which would be worse than the defect being closed in the one
    property it exists to improve.

    Both steps are driven, because they fail for different reasons: a refused
    `commit` (a pre-commit hook) and a refused `add` (a held index.lock)."""

    def test_a_refused_COMMIT_leaves_the_note_on_disk_and_warns(
            self, git_vault: Path, capsys):
        hook = git_vault / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

        rc = _capture(git_vault, "Survives A Refused Commit")
        out, err = capsys.readouterr()
        assert rc == 0, "a failed commit must not fail the capture"
        notes = list((git_vault / "_shared" / "knowledge").glob("survives-a-refused-commit*"))
        assert notes, "THE NOTE IS GONE — this is the regression the requirement forbids"
        assert notes[0].read_text().strip(), "the note is present but empty"
        assert "W108" in err and "NOT committed" in err, err
        # And the safety net can still pick it up — the stated fallback.
        assert _cgit(git_vault, "status", "--porcelain").stdout.strip()

    def test_a_refused_ADD_leaves_the_note_on_disk_and_warns(
            self, git_vault: Path, capsys):
        lock = git_vault / ".git" / "index.lock"
        lock.write_text("")            # git refuses to stage while this exists
        try:
            rc = _capture(git_vault, "Survives A Refused Add")
            out, err = capsys.readouterr()
            assert rc == 0, "a failed add must not fail the capture"
            notes = list((git_vault / "_shared" / "knowledge").glob("survives-a-refused-add*"))
            assert notes, "THE NOTE IS GONE — the requirement forbids this"
            assert "W108" in err, err
        finally:
            lock.unlink(missing_ok=True)

    def test_the_warning_rides_warnings_not_errors_in_json(self, git_vault: Path, capsys):
        """A consumer keying on `errors` must not read an uncommitted note as a
        failed write and retry a write that already succeeded."""
        hook = git_vault / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        rc = main(["--vault", str(git_vault), "capture", "--json", "--type",
                   "knowledge", "--title", "Json Shape", "--body", "b",
                   "--owner", "o"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 0 and env["ok"] is True, env
        assert env["errors"] == [], env["errors"]
        assert any(w["code"] == "W108" for w in env["warnings"]), env["warnings"]
        assert env["data"]["written"] is True


class TestTheDoorCommitsOnlyWhatItWrote:
    """#211. The door staged only its note, then committed the whole index: a
    file somebody else had already STAGED went into the capture's commit, under
    the capture's message. Untracked and unstaged changes were never at risk,
    because the add named its paths; a staged one was."""

    @staticmethod
    def _stage_a_stranger(vault: Path) -> None:
        (vault / "stranger.txt").write_text("someone else's work in progress\n")
        _cgit(vault, "add", "stranger.txt")

    @staticmethod
    def _head_files(vault: Path) -> set[str]:
        return set(_cgit(vault, "show", "--name-only", "--format=", "HEAD").stdout.split())

    @staticmethod
    def _staged(vault: Path) -> list[str]:
        return _cgit(vault, "diff", "--cached", "--name-only").stdout.split()

    def test_capture_leaves_a_staged_stranger_staged_and_out_of_its_commit(
            self, git_vault: Path, capsys):
        self._stage_a_stranger(git_vault)

        assert _capture(git_vault) == 0
        out, err = capsys.readouterr()

        assert "W108" not in err, err
        rel = str(Path(out.split(": ", 1)[1].strip()).relative_to(git_vault))
        assert self._head_files(git_vault) == {rel}
        assert self._staged(git_vault) == ["stranger.txt"]

    def test_update_leaves_a_staged_stranger_staged_and_out_of_its_commit(
            self, git_vault: Path, capsys):
        rel = str(_existing(git_vault).relative_to(git_vault))
        _cgit(git_vault, "add", rel)
        _cgit(git_vault, "commit", "-qm", "the note to update")
        self._stage_a_stranger(git_vault)

        assert main(["--vault", str(git_vault), "capture", "--update", rel,
                     "--body", "Jitter matters too."]) == 0
        err = capsys.readouterr().err

        assert "W108" not in err, err
        assert self._head_files(git_vault) == {rel}
        assert self._staged(git_vault) == ["stranger.txt"]
