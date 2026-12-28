"""Tests for `claudron sync` + conflict quarantine (E2 PR3).

Git here is local-only (bare remote on tmp_path) — subprocess, no network,
within the conftest tmp_path convention.
"""

from __future__ import annotations

import json
import os
import shutil
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from claudron.cli import main
from claudron.schema import has_conflict_markers
from claudron import sync as sync_mod
from claudron.sync import SyncError, SyncTimeout, check, pull_ff_only, sync
from claudron.vault import detect


def _git(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, check=True,
        env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
             "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(cwd)},
    )


@pytest.fixture
def synced_pair(tmp_path: Path) -> tuple[Path, Path]:
    """Two clones of one bare remote, each a valid vault — machines A and B."""
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git(remote, "init", "--bare", "--initial-branch=main")

    a = tmp_path / "machine-a"
    _git(tmp_path, "clone", str(remote), str(a))
    main(["init", str(a), "--adopt"])
    note = a / "_shared" / "knowledge" / "shared-note.md"
    note.write_text(
        "---\ntitle: Shared Note\ntype: knowledge\nstatus: current\n"
        "owner: t\ncreated: 2026-07-01\nupdated: 2026-07-01\n"
        "---\n\n# Shared Note\n\nOriginal line.\n"
    )
    _git(a, "add", "-A")
    _git(a, "commit", "-m", "seed")
    _git(a, "push", "origin", "main")
    # A REAL CLONE OF A NON-EMPTY REPOSITORY HAS THIS REF; this one is cloned
    # while the remote is still empty, so git never wrote it. Without it
    # `_default_branch` cannot determine anything and the side-branch tests
    # below were green only because the old implementation GUESSED "main",
    # which happens to be this fixture's branch name -- so the predicate they
    # exist to pin was never actually exercised. `set-head --auto` asks the
    # remote, which is the same mechanism `git clone` uses.
    _git(a, "remote", "set-head", "origin", "--auto")

    b = tmp_path / "machine-b"
    _git(tmp_path, "clone", str(remote), str(b))
    return a, b


class TestSyncRoundTrip:
    def test_sd_card_loop(self, synced_pair, capsys):
        """THE acceptance test: a finding captured on machine A reaches
        machine B through sync and surfaces in B's recall."""
        a, b = synced_pair
        rc = main(["--vault", str(a), "capture", "--type", "knowledge",
                   "--title", "Machine A Finding", "--body",
                   "Discovered on A.", "--owner", "bot-a"])
        assert rc == 0
        capsys.readouterr()
        assert main(["--vault", str(a), "sync"]) == 0
        capsys.readouterr()
        assert main(["--vault", str(b), "sync", "--pull"]) == 0
        capsys.readouterr()
        rc = main(["--vault", str(b), "recall", "--query", "machine finding"])
        assert rc == 0
        assert "Machine A Finding" in capsys.readouterr().out

    def test_sync_not_a_git_repo_is_env_error(self, vault_dir: Path, capsys):
        rc = main(["--vault", str(vault_dir), "sync"])
        assert rc == 3
        assert "not a git repository" in capsys.readouterr().err

    def test_commits_without_a_configured_git_identity(self, tmp_path, monkeypatch):
        """#91: the engine commits on the operator's behalf, so a host with no
        git identity (fresh Pi / container / CI) must still commit — run_git
        injects a fallback identity for its own commits. Without the fix, git
        refuses to auto-guess and the commit is silently lost."""
        from claudron.sync import _has_git_identity, run_git, sync
        from claudron.vault import detect

        # Isolate from any ambient identity (global/system config + env vars).
        home = tmp_path / "home"
        home.mkdir()
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home / "nogitconfig"))
        monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(home / "nogitconfig-sys"))
        for var in ("GIT_AUTHOR_NAME", "GIT_AUTHOR_EMAIL",
                    "GIT_COMMITTER_NAME", "GIT_COMMITTER_EMAIL"):
            monkeypatch.delenv(var, raising=False)

        root = tmp_path / "vault"
        (root / "_shared" / "knowledge").mkdir(parents=True)
        run_git(root, "init", "--initial-branch=main")
        # Forbid git from auto-deriving an identity from hostname/username, so a
        # missing identity truly fails a commit (as on a locked-down host).
        run_git(root, "config", "user.useConfigOnly", "true")
        assert not _has_git_identity(root)  # precondition: genuinely identity-less

        (root / "_shared" / "knowledge" / "n.md").write_text(
            "---\ntitle: N\ntype: knowledge\nstatus: current\n"
            "owner: t\ncreated: 2026-07-01\n---\n\n# N\n\nbody\n"
        )
        run_git(root, "add", "--", "_shared/knowledge/n.md")  # staged, as the door leaves it
        result = sync(detect(root), pull=False, push=False)
        assert result.committed, f"commit dropped on an identity-less host: {result.detail}"

    def test_rebase_and_pull_get_the_fallback_identity_too(self, tmp_path, monkeypatch):
        """A rebase REPLAYS commits and needs a committer identity just like a
        commit does. With the fallback applied to `commit` only, an identity-less
        host's divergent sync failed its rebase and reported a false
        "integration conflicted ... unknown paths" (the #158 worktree path) —
        caught when the release workflow ran the suite without the identity
        step that tests.yml has. Read-only commands must stay untouched."""
        import subprocess
        from claudron import sync as sync_mod

        seen: list[list[str]] = []
        monkeypatch.setattr(sync_mod, "_has_git_identity", lambda root: False)
        monkeypatch.setattr(
            sync_mod.subprocess, "run",
            lambda argv, **kw: seen.append(argv) or subprocess.CompletedProcess(argv, 0, b"", b""),
        )
        for args in (("commit", "-m", "x"), ("rebase", "abc123"),
                     ("pull", "--rebase"), ("fetch", "origin"), ("merge", "--ff-only", "x")):
            sync_mod.run_git(tmp_path, *args)

        # argv is ["git", "-C", root, *prefix, *args]; the subcommand is the
        # first element after the optional `-c key=value` prefix pairs.
        by_cmd = {}
        for argv in seen:
            cmd = next(a for a in argv[3:] if not a.startswith("-") and "=" not in a)
            by_cmd[cmd] = "user.name=Claudron" in argv
        assert by_cmd == {"commit": True, "rebase": True, "pull": True,
                          "fetch": False, "merge": False}, by_cmd

    def test_the_git_config_reads_take_any_byte_on_stderr(self, tmp_path, monkeypatch):
        """The commit-identity check and the default owner read only what `git config` writes
        on stdout, so a byte that is not UTF-8 on its stderr changes neither."""
        from claudron.cli import _derive_owner
        from claudron.sync import _has_git_identity

        bin_dir = tmp_path / "bin"
        bin_dir.mkdir()
        (bin_dir / "git").write_text("#!/bin/sh\nprintf 'A Person\\n'\nprintf 'warning: \\377\\n' >&2\n")
        (bin_dir / "git").chmod(0o755)
        monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")

        assert _has_git_identity(tmp_path)
        assert _derive_owner(object()) == "A Person"  # no --owner

    def test_sync_json_envelope(self, synced_pair, capsys):
        a, _ = synced_pair
        rc = main(["--vault", str(a), "sync", "--json"])
        assert rc == 0
        import json
        env = json.loads(capsys.readouterr().out)
        assert env["command"] == "sync" and env["ok"] is True
        assert {"pulled", "pushed", "quarantined"} <= set(env["data"])


class TestRefusalIsNeverSuccessShaped:
    """#142 and Claudlobby#1970. A refused sync exited 1 with its reason in
    `detail`, but printed `sync: nothing to do` on stdout, and its `--json`
    envelope said `"ok": true`. A job keyed on `ok` logged a week of refusals
    as successes. Exit code, envelope and summary line must all agree."""

    @staticmethod
    def _wedge(a: Path) -> None:
        # A fresh index.lock: the #142 trigger. Fresh means never expired —
        # sync refuses and writes nothing.
        (a / ".git" / "index.lock").write_text("")

    def test_json_envelope_ok_matches_the_exit_code(self, synced_pair, capsys):
        import json
        a, _ = synced_pair
        self._wedge(a)
        rc = main(["--vault", str(a), "sync", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 1
        assert env["ok"] is False
        assert [e["code"] for e in env["errors"]] == ["G001"]
        assert env["errors"][0]["message"] == env["data"]["detail"] != ""

    def test_ff_only_envelope_ok_matches_the_exit_code(self, synced_pair, capsys):
        import json
        a, _ = synced_pair
        _git(a, "switch", "-q", "-c", "side")         # the Pi's refusal shape
        rc = main(["--vault", str(a), "sync", "--ff-only", "--json"])
        env = json.loads(capsys.readouterr().out)
        assert rc == 1                                  # the side-branch refusal
        assert "refusing to sync" in env["data"]["detail"]
        assert env["ok"] is False
        assert [e["code"] for e in env["errors"]] == ["G001"]

    def test_ff_only_refusal_is_not_already_up_to_date(self, synced_pair, capsys):
        a, _ = synced_pair
        _git(a, "switch", "-q", "-c", "side")
        assert main(["--vault", str(a), "sync", "--ff-only"]) == 1
        out = capsys.readouterr().out
        assert "already up to date" not in out and "needs attention" in out

    def test_refusal_never_prints_nothing_to_do(self, synced_pair, capsys):
        a, _ = synced_pair
        self._wedge(a)
        rc = main(["--vault", str(a), "sync"])
        out = capsys.readouterr().out
        assert rc == 1
        assert "nothing to do" not in out
        assert "needs attention" in out

    def test_a_clean_run_stays_success_shaped(self, synced_pair, capsys):
        import json
        a, _ = synced_pair
        assert main(["--vault", str(a), "sync"]) == 0
        assert "needs attention" not in capsys.readouterr().out
        assert main(["--vault", str(a), "sync", "--json"]) == 0
        env = json.loads(capsys.readouterr().out)
        assert env["ok"] is True and env["errors"] == []


class TestConflictQuarantine:
    """Since #193 a conflict never reaches the live tree: it is reported by
    path and the local copy stays exactly as the human left it. Quarantine
    still guards notes that ARRIVE carrying markers (committed that way on
    another machine) — detection is stateless, on the file's content."""

    NOTE = "_shared/knowledge/shared-note.md"

    def test_a_pulled_note_whose_name_is_not_ascii_is_quarantined_too(self, synced_pair):
        """The scan after a pull reads what the pull changed with -z, where git does not quote a
        name that is not ASCII, so such a note that lands with markers is quarantined."""
        a, b = synced_pair
        rel = "_shared/knowledge/caf\xe9.md"
        (a / rel).write_text("---\ntitle: Clash\ntype: knowledge\nstatus: current\nowner: t\n"
                             "created: 2026-07-01\nupdated: 2026-07-01\n---\n\n# Clash\n\n"
                             "<<<<<<< HEAD\nA's truth.\n=======\nB's truth.\n>>>>>>> theirs\n")
        _git(a, "add", rel)
        _git(a, "commit", "-m", "half-resolved")
        _git(a, "push", "origin", "HEAD")

        result = sync(detect(b), push=False)

        assert result.ok and result.pulled, result.detail
        assert result.quarantined == [rel], result.quarantined

    def test_a_quarantined_path_prints_with_its_control_characters_escaped(self, vault_dir, capsys,
                                                                            monkeypatch):
        """Each conflict line prints its path through the escape the other sync lines use."""
        from claudron import cli as cli_mod
        from claudron.sync import SyncResult

        monkeypatch.setattr(cli_mod, "sync", lambda *a, **kw: SyncResult(
            pulled=True, quarantined=["_shared/knowledge/clash-\x1b[2J.md"]))

        assert main(["--vault", str(vault_dir), "sync"]) == 0
        err = capsys.readouterr().err
        assert "quarantined until resolved: _shared/knowledge/clash-\\x1b[2J.md" in err, err
        assert "\x1b" not in err

    def _make_conflict(self, synced_pair, capsys) -> tuple[Path, Path]:
        a, b = synced_pair
        (a / self.NOTE).write_text(
            (a / self.NOTE).read_text().replace("Original line.", "A's truth.")
        )
        _git(a, "add", self.NOTE)  # staged, as the door leaves an edit for sync
        assert main(["--vault", str(a), "sync"]) == 0
        capsys.readouterr()
        (b / self.NOTE).write_text(
            (b / self.NOTE).read_text().replace("Original line.", "B's truth.")
        )
        _git(b, "add", self.NOTE)
        return b, b / self.NOTE

    def _land_markers(self, synced_pair, capsys) -> tuple[Path, Path]:
        """A commits a half-resolved note; B pulls it cleanly."""
        a, b = synced_pair
        (a / self.NOTE).write_text(
            (a / self.NOTE).read_text().replace(
                "Original line.",
                "<<<<<<< HEAD\nA's truth.\n=======\nB's truth.\n>>>>>>> theirs",
            )
        )
        _git(a, "commit", "-am", "half-resolved")
        _git(a, "push", "origin", "HEAD")
        # A clean pull: exit 0, and the landed note is NAMED, not hidden.
        assert main(["--vault", str(b), "sync"]) == 0
        assert (f"quarantined until resolved: {self.NOTE}"
                in capsys.readouterr().err)
        return b, b / self.NOTE

    def test_conflict_is_reported_by_path_and_the_live_copy_is_untouched(
        self, synced_pair, capsys
    ):
        b, note = self._make_conflict(synced_pair, capsys)
        before = note.read_text()
        rc = main(["--vault", str(b), "sync"])
        assert rc == 1  # findings: conflict left for the human
        err = capsys.readouterr().err
        assert "conflict" in err.lower()
        assert self.NOTE in err
        assert "not integrated, live copy unchanged" in err
        assert note.read_text() == before          # B's truth, no markers
        assert not has_conflict_markers(note.read_text())
        assert not (b / ".git" / "rebase-merge").exists()

    def test_unintegrated_note_is_still_served(self, synced_pair, capsys):
        """No markers on disk → nothing to quarantine: recall keeps serving
        the local copy until the human integrates."""
        b, _ = self._make_conflict(synced_pair, capsys)
        main(["--vault", str(b), "sync"])
        capsys.readouterr()
        assert main(["--vault", str(b), "lookup", "Shared Note"]) == 0
        assert "Shared Note" in capsys.readouterr().out

    def test_arrived_markers_are_quarantined(self, synced_pair, capsys):
        _, note = self._land_markers(synced_pair, capsys)
        assert has_conflict_markers(note.read_text())

    def test_quarantined_note_excluded_from_recall_and_lookup(
        self, synced_pair, capsys
    ):
        b, _ = self._land_markers(synced_pair, capsys)
        rc = main(["--vault", str(b), "lookup", "Shared Note"])
        assert rc == 0
        captured = capsys.readouterr()
        assert "Shared Note" not in captured.out  # quarantined, not served

    def test_status_surfaces_quarantine(self, synced_pair, capsys):
        b, _ = self._land_markers(synced_pair, capsys)
        rc = main(["--vault", str(b), "status"])
        assert rc == 0
        captured = capsys.readouterr()
        assert "quarantined" in (captured.out + captured.err).lower()

    def test_resolution_is_stateless(self, synced_pair, capsys):
        """Fix the file → it leaves quarantine with no bookkeeping step."""
        b, note = self._land_markers(synced_pair, capsys)
        note.write_text(
            "---\ntitle: Shared Note\ntype: knowledge\nstatus: current\n"
            "owner: t\ncreated: 2026-07-01\nupdated: 2026-07-02\n"
            "---\n\n# Shared Note\n\nMerged truth.\n"
        )
        rc = main(["--vault", str(b), "lookup", "Shared Note"])
        assert rc == 0
        assert "Shared Note" in capsys.readouterr().out


class TestScaffoldTravels:
    def test_fresh_vault_clone_is_detectable(self, tmp_path: Path):
        """Live-verification catch #2: git doesn't track empty dirs, so a
        young vault's clone arrived with NO _shared/ — undetectable, and
        every hook silently no-opped on machine B. The scaffold must
        travel (_shared/ leaf .gitkeeps, CONVENTIONS.md, and projects/CLAUDE.md)."""
        from claudron.vault import detect

        remote = tmp_path / "remote.git"
        remote.mkdir()
        _git(remote, "init", "--bare", "--initial-branch=main")
        a = tmp_path / "a"
        _git(tmp_path, "clone", str(remote), str(a))
        main(["init", str(a), "--adopt"])  # scaffold ONLY — no notes yet
        _git(a, "add", "-A")
        _git(a, "commit", "-m", "seed")
        _git(a, "push", "origin", "main")

        b = tmp_path / "b"
        _git(tmp_path, "clone", str(remote), str(b))
        vault = detect(b)
        assert vault is not None, "empty-tier vault clone lost _shared/"
        assert (b / "_shared" / "CONVENTIONS.md").is_file()  # E1 deliverable
        assert (b / "projects" / "CLAUDE.md").is_file()
        # The _shared/ tier leaves must travel too (.gitkeep per leaf) —
        # CONVENTIONS.md alone carries _shared/ but not its subdirs, and
        # the loop below is what makes the .gitkeep red-green cycle red.
        from claudron.vault import SCAFFOLD_TREE

        for leaf in SCAFFOLD_TREE:
            assert (b / "_shared" / leaf).is_dir(), f"tier leaf lost in clone: {leaf}"


class TestHookDrivenLoop:
    def test_pull_born_project_reaches_the_brief(
        self, synced_pair, tmp_path, capsys, monkeypatch
    ):
        """Live-verification catch: a project tier born on machine A must
        be visible to machine B's FIRST hook-driven brief — the hook must
        re-detect the vault after the pull (the pre-pull Vault snapshot
        and any index built from it cannot see a new tier)."""
        import io

        a, b = synced_pair
        # A: project-scoped capture + sync (project dir is born here)
        assert main(["--vault", str(a), "capture", "--type", "knowledge",
                     "--title", "Pool Exhaustion Fix",
                     "--body", "Set pool_timeout=10.",
                     "--project", "storydump", "--owner", "bot-a"]) == 0
        assert main(["--vault", str(a), "sync"]) == 0
        capsys.readouterr()
        # B: session runs inside a storydump checkout; ONE hook invocation
        work = tmp_path / "work" / "storydump" / "src"
        work.mkdir(parents=True)
        (tmp_path / "work" / "storydump" / ".git").mkdir()
        monkeypatch.chdir(work)
        monkeypatch.setenv("CLAUDRON_VAULT_PATH", str(b))
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        assert main(["hook", "session-start"]) == 0
        assert "Pool Exhaustion Fix" in capsys.readouterr().out


class TestBoundedScan:
    def test_noop_pull_reads_no_notes(self, synced_pair, monkeypatch):
        """Gauntlet (efficiency b): the steady-state SessionStart — a no-op
        pull — must not read the vault (scan is bounded to changed files)."""
        from claudron import vault as vault_mod
        from claudron.sync import sync
        from claudron.vault import detect

        a, _ = synced_pair
        reads: list[str] = []
        real = vault_mod.scan_quarantine

        def spy(v, paths=None):
            assert paths is not None, "unbounded full-vault scan on the pull path"
            reads.extend(paths)
            return real(v, paths)

        monkeypatch.setattr("claudron.sync.scan_quarantine", spy)
        result = sync(detect(a), pull=True, push=False)
        assert result.ok
        assert reads == []  # nothing changed → nothing read

    def test_validate_names_conflicts(self, synced_pair, capsys):
        """Gauntlet (altitude 1b): validate reports markers as the actual
        condition, not generic YAML breakage or a false all-clear."""
        a, _ = synced_pair
        note = a / "_shared" / "knowledge" / "shared-note.md"
        note.write_text(
            note.read_text() + "\n<<<<<<< HEAD\nA\n=======\nB\n>>>>>>> x\n"
        )
        rc = main(["validate", str(note)])
        assert rc == 1
        assert "conflict markers" in capsys.readouterr().out


class TestConflictMarkers:
    def test_real_markers_detected(self):
        text = (
            "---\ntitle: X\n---\n\n<<<<<<< HEAD\nA's truth.\n=======\n"
            "B's truth.\n>>>>>>> origin/main\n"
        )
        assert has_conflict_markers(text)

    def test_prose_about_markers_not_detected(self):
        text = (
            "---\ntitle: Git Guide\n---\n\n# Git Guide\n\n"
            "Conflicts insert `<<<<<<< HEAD` at line starts.\n"
        )
        assert not has_conflict_markers(text)


def _note(title: str) -> str:
    return (
        f"---\ntitle: {title}\ntype: knowledge\nstatus: current\n"
        "owner: t\ncreated: 2026-07-01\nupdated: 2026-07-01\n"
        f"---\n\n# {title}\n\nBody.\n"
    )


@pytest.fixture
def feature_branch_vault(tmp_path: Path) -> Path:
    """Machine A on a feature branch that has its OWN upstream, while `main`
    has moved ahead on the remote.

    This is the shape #147 was found in, and the divergence asymmetry is the
    whole point: the branch is 1 commit ahead of *its own* upstream and 4
    ahead of *main*, so a rebase onto the wrong base is visible in the result
    rather than needing the command to be inspected.
    """
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _git(remote, "init", "--bare", "--initial-branch=main")

    a = tmp_path / "machine-a"
    _git(tmp_path, "clone", str(remote), str(a))
    main(["init", str(a), "--adopt"])
    _git(a, "add", "-A")
    _git(a, "commit", "-m", "seed")
    _git(a, "push", "origin", "main")

    _git(a, "checkout", "-b", "feature")
    (a / "_shared" / "knowledge" / "feature-note.md").write_text(_note("Feature Note"))
    _git(a, "add", "-A")
    _git(a, "commit", "-m", "feature work")
    _git(a, "push", "-u", "origin", "feature")

    mover = tmp_path / "mover"
    _git(tmp_path, "clone", str(remote), str(mover))
    for i in range(3):
        (mover / f"main-only-{i}.md").write_text("x\n")
        _git(mover, "add", "-A")
        _git(mover, "commit", "-m", f"main-only-{i}")
    _git(mover, "push", "origin", "main")
    return a


class TestRefusesToStartABadRebase:
    """#147 — `sync` must not begin a rebase it cannot safely finish."""

    def test_pull_rebases_onto_own_upstream_not_the_remote_default(
        self, feature_branch_vault
    ):
        """THE regression test. `origin HEAD` resolves HEAD *on the remote* —
        a symbolic ref to the default branch — so the old refspec rebased a
        feature branch onto origin/main and queued the entire divergence."""
        a = feature_branch_vault
        before = _git(a, "rev-parse", "HEAD").stdout.strip()

        # --branch since C1 (#152): a side-branch sync is deliberate-only now.
        # This test's subject is which UPSTREAM a rebase targets, not whether a
        # side branch may be synced, so it says so explicitly and keeps
        # testing the refspec.
        rc = main(["--vault", str(a), "sync", "--pull", "--branch", "feature"])

        assert rc == 0
        assert _git(a, "symbolic-ref", "--short", "HEAD").stdout.strip() == "feature"
        log = _git(a, "log", "--oneline").stdout
        assert "main-only-0" not in log, "main's commits were replayed onto the branch"
        assert _git(a, "rev-parse", "HEAD").stdout.strip() == before
        assert not (a / ".git" / "rebase-merge").exists()

    def test_detached_head_refuses_and_makes_no_commit(self, synced_pair):
        """The near-miss: a detached HEAD does not refuse writes, so the old
        code committed there and produced history reachable from no branch."""
        a, _ = synced_pair
        _git(a, "checkout", "--detach")
        (a / "_shared" / "knowledge" / "orphan.md").write_text(_note("Orphan"))
        head_before = _git(a, "rev-parse", "HEAD").stdout.strip()

        result = sync(detect(a), pull=True, push=True)

        assert not result.ok
        assert "refusing to sync" in result.detail
        assert not result.committed and not result.pulled and not result.pushed
        assert _git(a, "rev-parse", "HEAD").stdout.strip() == head_before
        assert _git(a, "status", "--porcelain").stdout.strip(), "change was consumed"

    def test_a_failed_commit_no_longer_stops_the_pull_and_keeps_git_s_message(
        self, synced_pair, monkeypatch
    ):
        """Defect 2 was a rebase started against a dirty tree. Integration runs
        off the live tree now, and the live tree moves only where git's own
        refusals allow, so a commit that did not take no longer stops the pull.
        Its files stay staged for the next sync, and git's message is kept in
        `commit_error`: they are not `left_behind` (the write door staged them),
        and the run stays ok."""
        from claudron import sync as sync_mod

        a, _ = synced_pair
        (a / "_shared" / "knowledge" / "pending.md").write_text(_note("Pending"))
        _git(a, "add", "_shared/knowledge/pending.md")  # staged, as the door leaves it
        real = sync_mod.run_git

        def fake(root, *args, **kw):
            if args and args[0] == "commit":
                return subprocess.CompletedProcess([], 1, stdout="", stderr="refused")
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", fake)
        result = sync_mod.sync(detect(a), pull=True, push=False)

        assert result.ok, result.detail
        assert not result.committed and result.pulled
        assert result.left_behind == [] and result.left_behind_count == 0
        assert "refused" in result.commit_error and "_shared/knowledge/pending.md" in result.commit_error
        assert _git(a, "diff", "--cached", "--name-only").stdout.split() == ["_shared/knowledge/pending.md"]

    def test_branch_without_upstream_skips_pull_but_still_pushes(self, synced_pair):
        """A never-pushed branch has nothing to rebase onto. The old refspec
        hid that state by rebasing onto the remote default instead."""
        a, _ = synced_pair
        _git(a, "checkout", "-b", "never-pushed")
        (a / "_shared" / "knowledge" / "fresh.md").write_text(_note("Fresh"))
        _git(a, "add", "_shared/knowledge/fresh.md")  # staged, as the door leaves it

        # branch= since C1 (#152), for the same reason as the test above: the
        # subject is the missing upstream, not the branch policy.
        result = sync(detect(a), pull=True, push=True, branch="never-pushed")

        assert not result.pulled
        assert "no upstream" in result.detail
        assert result.committed and result.pushed


class TestTimeoutIsReportedNotRaised:
    """#147 defect 3 — a timeout raised past the failure handler, so the one
    failure that can leave the repository inconsistent was the one that said
    nothing."""

    def test_pull_timeout_returns_a_reported_result(self, synced_pair, monkeypatch):
        from claudron import sync as sync_mod

        a, _ = synced_pair
        real = sync_mod.run_git

        def fake(root, *args, **kw):
            if args and args[0] == "fetch":
                raise SyncTimeout("git fetch timed out")
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", fake)
        result = sync_mod.sync(detect(a), pull=True, push=False)

        assert not result.ok
        assert "timed out" in result.detail

    def test_pull_timeout_names_the_rebase_it_left_behind(
        self, synced_pair, monkeypatch
    ):
        """A mid-replay kill leaves zero unmerged paths, so the debris is
        invisible to every porcelain check. The detail line is the only thing
        that can say it happened."""
        from claudron import sync as sync_mod

        a, _ = synced_pair
        real = sync_mod.run_git

        def fake(root, *args, **kw):
            if args and args[0] == "fetch":
                (Path(root) / ".git" / "rebase-merge").mkdir(parents=True, exist_ok=True)
                raise SyncTimeout("git fetch timed out")
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", fake)
        result = sync_mod.sync(detect(a), pull=True, push=False)

        assert not result.ok
        assert "stopped part-way" in result.detail
        assert "left for the human" in result.detail

    def test_timeout_is_still_a_syncerror_for_existing_callers(self):
        """Subclass, not a sibling: hooks.py and cli.py both catch SyncError
        and must keep catching timeouts."""
        from claudron.sync import SyncError

        assert issubclass(SyncTimeout, SyncError)


class TestKilledRebaseIsAbortedButAConflictIsNot:
    """C1 (#152). The discrimination is the whole issue.

    A rebase KILLED by the per-op timeout has no markers and nothing for a
    human to resolve; leaving it is how a live tree sat detached for twelve
    days with the wrong files checked out. A rebase stopped on a CONFLICT has
    markers a human is meant to see and may already be working on; aborting
    that destroys their resolution, which is worse than the bug.

    So every test here comes in a pair: the kill is repaired, the conflict is
    untouched. A fix that aborted both would pass half of them.
    """

    def _plant_killed_rebase(self, repo: Path) -> str:
        """The on-disk signature measured on the clone that produced the
        outage: a todo list and `done`, NO stopped-sha, zero unmerged paths."""
        orig = _git(repo, "rev-parse", "HEAD").stdout.strip()
        head_name = _git(repo, "symbolic-ref", "HEAD").stdout.strip()
        rd = repo / ".git" / "rebase-merge"
        rd.mkdir(parents=True)
        (rd / "git-rebase-todo").write_text("pick deadbee some queued commit\n")
        (rd / "done").write_text("pick cafebabe already replayed\n")
        (rd / "head-name").write_text(head_name + "\n")
        (rd / "onto").write_text(orig + "\n")
        (rd / "orig-head").write_text(orig + "\n")
        _git(repo, "checkout", "--detach", orig)
        return orig

    def test_a_killed_rebase_is_recognised(self, synced_pair):
        a, _ = synced_pair
        from claudron.sync import _killed_rebase
        self._plant_killed_rebase(a)
        assert _killed_rebase(a, a / ".git", 10.0) is True

    def test_a_stopped_sha_makes_it_a_CONFLICT_not_a_kill(self, synced_pair):
        """`stopped-sha` means git stopped ON a commit — that is a conflict,
        and it must never be aborted even with no unmerged paths left (a human
        part-way through resolving has already staged some)."""
        a, _ = synced_pair
        from claudron.sync import _killed_rebase
        self._plant_killed_rebase(a)
        (a / ".git" / "rebase-merge" / "stopped-sha").write_text("deadbee\n")
        assert _killed_rebase(a, a / ".git", 10.0) is False

    def test_unmerged_paths_make_it_a_CONFLICT_not_a_kill(self, synced_pair, capsys):
        """The real conflict path, through the real flow, not a planted tree."""
        a, b = synced_pair
        from claudron.sync import _killed_rebase, _interrupted_state
        note_rel = "_shared/knowledge/shared-note.md"
        (a / note_rel).write_text(
            (a / note_rel).read_text().replace("Original line.", "A's truth."))
        assert main(["--vault", str(a), "sync"]) == 0
        capsys.readouterr()
        (b / note_rel).write_text(
            (b / note_rel).read_text().replace("Original line.", "B's truth."))
        main(["--vault", str(b), "sync"])
        capsys.readouterr()
        if _interrupted_state(b, b / ".git", 10.0) is not None:
            assert _killed_rebase(b, b / ".git", 10.0) is False, (
                "a real conflict must never be classified as a kill"
            )

    def test_no_rebase_at_all_is_not_a_kill(self, synced_pair):
        a, _ = synced_pair
        from claudron.sync import _killed_rebase
        assert _killed_rebase(a, a / ".git", 10.0) is False


class TestSideBranchIsRefusedBeforeAnythingIsWritten:
    """A clone on a side branch is where captures look durable in `git log` and
    exist on no other machine: 59 commits accrued on one, 53 reaching no
    remote. The refusal has to come before the commit, or each refused sync
    strands one more."""

    def test_the_default_branch_is_not_refused(self, synced_pair):
        """The control, and the one that would fire on every healthy host if
        the `origin/` strip were missing."""
        a, _ = synced_pair
        from claudron.sync import _default_branch, _refuse_off_default
        assert _default_branch(a, 10.0) == "main"
        assert _refuse_off_default(a, 10.0, None) is None

    def test_default_branch_strips_the_remote_prefix(self, synced_pair):
        """Pinned on its own: `symbolic-ref refs/remotes/origin/HEAD` answers
        `origin/main` while `symbolic-ref HEAD` answers `main`, so an
        unstripped comparison refuses every clone."""
        a, _ = synced_pair
        from claudron.sync import _default_branch
        assert not _default_branch(a, 10.0).startswith("origin/")

    def test_a_side_branch_is_refused_and_nothing_is_committed(self, synced_pair, capsys):
        a, _ = synced_pair
        _git(a, "switch", "-c", "docs/side")
        note = a / "_shared" / "knowledge" / "stranded.md"
        note.write_text(
            "---\ntitle: Stranded\ntype: knowledge\nstatus: current\nowner: t\n"
            "created: 2026-07-01\nupdated: 2026-07-01\n---\n\n# Stranded\n\nx\n")
        rc = main(["--vault", str(a), "sync"])
        capsys.readouterr()
        assert rc != 0
        dirty = _git(a, "status", "--porcelain").stdout
        assert "stranded.md" in dirty, (
            "the refusal must precede the commit — the note is still uncommitted"
        )

    def test_the_refusal_names_BOTH_branches(self, synced_pair):
        a, _ = synced_pair
        from claudron.sync import _refuse_off_default
        _git(a, "switch", "-c", "docs/side")
        text = _refuse_off_default(a, 10.0, None)
        assert text and "docs/side" in text and "main" in text
        assert "--branch" in text, "the refusal must name its own override"

    def test_the_branch_flag_allows_a_deliberate_side_branch(self, synced_pair):
        a, _ = synced_pair
        from claudron.sync import _refuse_off_default
        _git(a, "switch", "-c", "docs/side")
        assert _refuse_off_default(a, 10.0, "docs/side") is None

    def test_the_flag_must_name_the_branch_actually_checked_out(self, synced_pair):
        """`--branch` is a deliberate override for THIS branch, not a blanket
        opt-out: naming a different branch must still refuse."""
        a, _ = synced_pair
        from claudron.sync import _refuse_off_default
        _git(a, "switch", "-c", "docs/side")
        assert _refuse_off_default(a, 10.0, "docs/other") is not None
class TestStaleLock:
    """C2 (#153). An OWNERLESS lock expires; a LIVE one is refused.

    Git never expires `index.lock` — it assumes the process that made it will
    remove it. A host reset that catches a git write leaves one behind, and
    from then on every write in the vault fails while every READ keeps working:
    `status --porcelain` needs no lock, so the tree reads "merely dirty" and
    sync blamed the dirty tree. One such lock sat for ten and a half days.

    Deleting someone's lock is the one destructive act here, so the shape
    mirrors `_killed_rebase`: BOTH facts must agree — old AND provably
    ownerless — and ambiguity resolves to "leave it alone". A naive
    "delete any lock" passes the happy path and corrupts a concurrent write;
    the live-lock tests below are what catch it.
    """

    def _plant(self, repo: Path, *, age_s: int) -> Path:
        lock = repo / ".git" / "index.lock"
        lock.write_bytes(b"")
        old = time.time() - age_s
        os.utime(lock, (old, old))
        return lock

    def _dirty(self, repo: Path) -> Path:
        """A door write the next sync commits: written and staged."""
        note = repo / "_shared" / "knowledge" / "locked.md"
        note.write_text(_note("Locked"))
        _git(repo, "add", "_shared/knowledge/locked.md")
        return note

    # --- the predicate ----------------------------------------------------

    def test_both_facts_must_agree_before_anything_is_deleted(self):
        from claudron.sync import _is_expirable
        assert _is_expirable(3600, False, 600) is True      # old + ownerless
        assert _is_expirable(1, False, 600) is False        # fresh
        assert _is_expirable(3600, True, 600) is False      # held
        assert _is_expirable(3600, None, 600) is False      # unknowable

    def test_unknown_ownership_is_not_the_same_as_no_owner(self):
        """`None` must never behave like `False`. This is the whole fail-safe
        direction: a probe that cannot answer means "someone is working"."""
        from claudron.sync import _is_expirable
        assert _is_expirable(10**6, None, 600) is False

    def test_lsof_semantics_are_the_ones_we_rely_on(self, tmp_path):
        """Measured rather than assumed, because the predicate is built on it:
        exit 1 for an unheld file, exit 0 with a pid for a held one. Skipped
        where lsof is absent rather than asserted from memory."""
        import shutil as _sh
        if not _sh.which("lsof"):
            pytest.skip("lsof not on PATH")
        from claudron.sync import _lock_holder
        f = tmp_path / "unheld"
        f.write_text("")
        assert _lock_holder(f) is False

    def test_a_genuinely_held_file_reads_as_held(self, tmp_path):
        import shutil as _sh
        if not _sh.which("lsof"):
            pytest.skip("lsof not on PATH")
        from claudron.sync import _lock_holder
        f = tmp_path / "held"
        f.write_text("")
        proc = subprocess.Popen(
            [sys.executable, "-c",
             "import sys,time; f=open(sys.argv[1]); time.sleep(30)", str(f)])
        try:
            for _ in range(100):
                if _lock_holder(f) is True:
                    break
                time.sleep(0.05)
            assert _lock_holder(f) is True
        finally:
            proc.kill()
            proc.wait(timeout=10)

    # --- sync's behaviour --------------------------------------------------

    def test_an_ownerless_old_lock_is_expired_and_the_sync_proceeds(self, synced_pair):
        a, _ = synced_pair
        self._dirty(a)
        lock = self._plant(a, age_s=3600)
        result = sync(detect(a), pull=False, push=False)
        assert not lock.exists(), "an old ownerless lock must be removed"
        assert result.committed
        assert "expired stale index.lock" in result.detail, (
            "a repair this run performed must be reported, not silent"
        )

    def test_a_FRESH_lock_is_refused_and_left_alone(self, synced_pair):
        """THE positive control for the naive fix. A lock made a moment ago is
        a concurrent write; deleting it corrupts the index."""
        a, _ = synced_pair
        self._dirty(a)
        lock = self._plant(a, age_s=0)
        result = sync(detect(a), pull=False, push=False)
        assert lock.exists(), "a fresh lock must NOT be deleted"
        assert not result.ok and not result.committed
        assert "index.lock" in result.detail

    def test_a_HELD_lock_is_refused_even_when_old(self, synced_pair):
        """Age alone is not licence: a slow write on a loaded disk is old and
        live."""
        import shutil as _sh
        if not _sh.which("lsof"):
            pytest.skip("lsof not on PATH")
        a, _ = synced_pair
        self._dirty(a)
        lock = self._plant(a, age_s=3600)
        proc = subprocess.Popen(
            [sys.executable, "-c",
             "import sys,time; f=open(sys.argv[1]); time.sleep(30)", str(lock)])
        try:
            from claudron.sync import _lock_holder
            for _ in range(100):
                if _lock_holder(lock) is True:
                    break
                time.sleep(0.05)
            result = sync(detect(a), pull=False, push=False)
            assert lock.exists(), "a held lock must never be deleted"
            assert not result.ok
            assert "held" in result.detail
        finally:
            proc.kill()
            proc.wait(timeout=10)

    def test_UNKNOWN_ownership_refuses_and_keeps_the_lock(self, synced_pair, monkeypatch):
        a, _ = synced_pair
        self._dirty(a)
        lock = self._plant(a, age_s=3600)
        import claudron.sync as sync_mod
        monkeypatch.setattr(sync_mod, "_lock_holder", lambda _p: None)
        result = sync(detect(a), pull=False, push=False)
        assert lock.exists()
        assert not result.ok
        assert "unknown" in result.detail

    def test_no_lock_at_all_is_unremarkable(self, synced_pair):
        """The control on the control: the new code must not change a normal
        sync, which is every sync."""
        a, _ = synced_pair
        self._dirty(a)
        result = sync(detect(a), pull=False, push=False)
        assert result.committed
        assert "index.lock" not in (result.detail or "")

    def test_a_side_branch_is_refused_before_any_lock_is_touched(self, synced_pair):
        """Where C1's refusal and C2's repair meet, and the order is a choice.

        `_refuse_off_default` only reads; expiring a lock DELETES. A sync that
        is going to refuse anyway must not perform the one destructive act on
        its way out. The off-default refusal also assigns `detail` directly
        rather than composing it, so a repair performed first would be dropped
        from the report — the same silence the expiry note exists to end.
        """
        a, _ = synced_pair
        _git(a, "switch", "-c", "docs/side")
        self._dirty(a)
        lock = self._plant(a, age_s=3600)
        result = sync(detect(a), pull=False, push=False)
        assert not result.ok and not result.committed
        assert "HEAD is on 'docs/side'" in result.detail
        assert lock.exists(), "an expirable lock must survive a refused sync"
        assert "index.lock" not in result.detail

    def test_an_unreadable_index_names_gits_own_message_not_the_dirty_tree(self, synced_pair, monkeypatch):
        """The misdirection that hid the lock for ten days: an unchecked index
        operation fell through to a failing commit, and a porcelain re-read then
        blamed the tree. Reading what is staged is that operation now."""
        a, _ = synced_pair
        self._dirty(a)
        import claudron.sync as sync_mod
        real = sync_mod.run_git
        calls: list[str] = []

        def fake(root, *args, **kw):
            calls.append(args[0])
            if args[0] == "status":
                return subprocess.CompletedProcess(
                    ["git", "status"], 128, "",
                    "fatal: Unable to create '.git/index.lock': File exists.")
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", fake)
        result = sync(detect(a), pull=False, push=False)
        assert not result.ok
        assert "index.lock" in result.detail and "Unable to create" in result.detail
        assert "commit" not in calls, "an unreadable index must return before commit"


class TestCheck:
    """#154 — the read-only health door, one test per verdict.

    The door this replaces is `status --json`, which walks every note and
    WRITES the index to answer "is this healthy" — so asking mutated the thing
    being asked about, and could not be asked at all of a wedged or read-only
    tree. Read-only is therefore the point rather than a courtesy, and it is
    PINNED below rather than promised.

    The states are the deliverable. Two consumers key on them, so every one
    gets its own test: a vocabulary nobody exercised is a vocabulary that
    drifts the first time the implementation is rewritten.
    """

    def _vault(self, root: Path):
        return detect(root)

    # --- the vocabulary itself ---------------------------------------------

    def test_every_state_in_the_table_has_a_test_here(self):
        """The meta-check. `CHECK_STATES` is the contract, so a value added to
        it without a test is caught here rather than in a consumer."""
        from claudron.sync import CHECK_STATES
        names = {n for n in dir(self) if n.startswith("test_")}
        covered = {
            "unknown": "test_unknown_when_git_cannot_answer",
            "stale-lock": "test_stale_lock",
            "rebase-conflict": "test_rebase_conflict",
            "rebase-killed": "test_rebase_killed",
            "merge": "test_merge_in_progress",
            "detached": "test_detached",
            "side-branch": "test_side_branch_with_and_without_upstream",
            "dirty": "test_dirty",
            "divergent": "test_divergent",
            "behind": "test_behind",
            "ahead": "test_ahead",
            "unreachable": "test_unreachable_only_with_reach",
            "clean": "test_clean",
        }
        assert set(covered) == set(CHECK_STATES), (
            "a state was added or renamed without updating this map"
        )
        for state, test in covered.items():
            assert test in names, f"{state} has no test named {test}"

    def test_precedence_is_the_table_order(self):
        """The order in `CHECK_STATES` IS the precedence, so it is asserted
        rather than left as a comment: a stale lock outranks a dirty tree
        because a locked vault cannot commit its way out."""
        from claudron.sync import CHECK_STATES
        assert CHECK_STATES.index("stale-lock") < CHECK_STATES.index("dirty")
        assert CHECK_STATES.index("rebase-conflict") < CHECK_STATES.index("detached")
        assert CHECK_STATES.index("side-branch") < CHECK_STATES.index("dirty")
        assert CHECK_STATES[-1] == "clean"

    def test_unknown_is_not_ok(self):
        """The whole reason `unknown` exists. A consumer that treated it as
        healthy would rebuild the silence this door was built to end."""
        from claudron.sync import CheckResult
        assert CheckResult(state="unknown").ok is False
        assert CheckResult(state="clean").ok is True
        assert CheckResult(state="behind").ok is False

    def test_unknown_survives_serialisation(self):
        from claudron.sync import CheckResult
        d = CheckResult(state="unknown", detail="git is unavailable").to_dict()
        assert d["check"] is True
        assert d["state"] == "unknown"
        assert "git is unavailable" in d["detail"]

    # --- one per state ------------------------------------------------------

    def test_clean(self, synced_pair):
        a, _ = synced_pair
        r = check(self._vault(a))
        assert r.state == "clean", r.to_dict()
        assert r.branch == "main" and r.default_branch == "main"
        assert r.ahead == 0 and r.behind == 0

    def test_ahead(self, synced_pair):
        a, _ = synced_pair
        (a / "_shared" / "knowledge" / "ahead.md").write_text(_note("Ahead"))
        _git(a, "add", "-A")
        _git(a, "commit", "-m", "local")
        r = check(self._vault(a))
        assert r.state == "ahead" and r.ahead == 1 and r.behind == 0

    def test_behind(self, synced_pair):
        a, b = synced_pair
        (b / "_shared" / "knowledge" / "theirs.md").write_text(_note("Theirs"))
        _git(b, "add", "-A")
        _git(b, "commit", "-m", "remote")
        _git(b, "push", "origin", "main")
        _git(a, "fetch", "origin")       # check() never fetches: it is offline
        r = check(self._vault(a))
        assert r.state == "behind" and r.behind == 1 and r.ahead == 0

    def test_divergent(self, synced_pair):
        a, b = synced_pair
        (b / "_shared" / "knowledge" / "theirs.md").write_text(_note("Theirs"))
        _git(b, "add", "-A")
        _git(b, "commit", "-m", "remote")
        _git(b, "push", "origin", "main")
        (a / "_shared" / "knowledge" / "mine.md").write_text(_note("Mine"))
        _git(a, "add", "-A")
        _git(a, "commit", "-m", "local")
        _git(a, "fetch", "origin")
        r = check(self._vault(a))
        assert r.state == "divergent" and r.ahead == 1 and r.behind == 1

    def test_dirty(self, synced_pair):
        a, _ = synced_pair
        (a / "_shared" / "knowledge" / "wip.md").write_text(_note("WIP"))
        r = check(self._vault(a))
        assert r.state == "dirty" and r.uncommitted == 1
        assert r.uncommitted_oldest_age_s is not None

    def test_side_branch_with_and_without_upstream(self, synced_pair):
        """S5 and S6 share the verdict ON PURPOSE — the `upstream` field is
        what tells them apart, which is why thirteen design states need only
        twelve of these values."""
        a, _ = synced_pair
        _git(a, "switch", "-c", "docs/side")
        no_upstream = check(self._vault(a))
        assert no_upstream.state == "side-branch"
        assert no_upstream.upstream is None, "S6 has no upstream"

        _git(a, "push", "-u", "origin", "docs/side")
        with_upstream = check(self._vault(a))
        assert with_upstream.state == "side-branch", "S5 shares S6's verdict"
        assert with_upstream.upstream == "origin/docs/side"

    def test_detached(self, synced_pair):
        a, _ = synced_pair
        _git(a, "switch", "--detach")
        r = check(self._vault(a))
        assert r.state == "detached" and r.branch is None

    def test_rebase_conflict(self, synced_pair):
        """A rebase stopped ON a commit: markers a human is meant to see."""
        a, _ = synced_pair
        rd = a / ".git" / "rebase-merge"
        rd.mkdir(parents=True)
        (rd / "git-rebase-todo").write_text("pick deadbee queued\n")
        (rd / "stopped-sha").write_text("deadbee\n")
        r = check(self._vault(a))
        assert r.state == "rebase-conflict"
        assert r.interrupted and "rebase" in r.interrupted

    def test_rebase_killed(self, synced_pair):
        """The outage's own signature: a todo list, no stopped-sha, no
        unmerged paths. Collapsing this into `rebase-conflict` is exactly the
        silence the design doc forbids — they need opposite responses."""
        a, _ = synced_pair
        rd = a / ".git" / "rebase-merge"
        rd.mkdir(parents=True)
        (rd / "git-rebase-todo").write_text("pick deadbee queued\n")
        (rd / "done").write_text("pick cafebabe replayed\n")
        r = check(self._vault(a))
        assert r.state == "rebase-killed"

    def test_merge_in_progress(self, synced_pair):
        a, _ = synced_pair
        (a / ".git" / "MERGE_HEAD").write_text(
            _git(a, "rev-parse", "HEAD").stdout)
        r = check(self._vault(a))
        assert r.state == "merge"

    def test_stale_lock(self, synced_pair):
        """Reported on AGE ALONE, while `sync()` deletes only what is also
        provably ownerless. The bar for acting is higher than the bar for
        telling someone: reporting only the provable ones goes silent on a
        wedged vault whose host cannot name the holder, which is how the
        original sat for ten and a half days."""
        a, _ = synced_pair
        lock = a / ".git" / "index.lock"
        lock.write_bytes(b"")
        old = time.time() - 3600
        os.utime(lock, (old, old))
        r = check(self._vault(a))
        assert r.state == "stale-lock"
        assert r.lock_age_s is not None and r.lock_age_s >= 3600

    def test_a_young_lock_is_not_a_verdict(self, synced_pair):
        """The control on the one above. An ordinary concurrent write holds a
        lock for a moment; a watchdog that flipped state for it would flap."""
        a, _ = synced_pair
        (a / ".git" / "index.lock").write_bytes(b"")
        r = check(self._vault(a))
        assert r.state == "clean"
        assert r.lock_age_s is not None, "still reported, just not a verdict"

    def test_unreachable_only_with_reach(self, synced_pair):
        """S12. Off by default so the verdict is computed offline — a watchdog
        polling this must not be gated on the network being up."""
        a, _ = synced_pair
        _git(a, "remote", "set-url", "origin", str(a / "no" / "such" / "remote.git"))
        assert check(self._vault(a)).state == "clean", "offline by default"
        assert check(self._vault(a), reach=True).state == "unreachable"

    def test_unknown_when_git_cannot_answer(self, synced_pair, monkeypatch):
        """A reader that cannot reach its source must not answer the same as
        one that looked and found nothing wrong."""
        a, _ = synced_pair
        import claudron.sync as sync_mod

        def boom(*_a, **_k):
            raise SyncError("git is unavailable: no such file")

        monkeypatch.setattr(sync_mod, "run_git", boom)
        r = check(self._vault(a))
        assert r.state == "unknown"
        assert "git is unavailable" in r.detail

    # --- the properties the door exists for --------------------------------

    def test_check_never_walks_notes(self, synced_pair, monkeypatch):
        """`status --json` walks every note to answer this question; on a
        10k-note vault that is the difference between a probe and an outage."""
        a, _ = synced_pair
        import claudron.vault as vault_mod

        def boom(*_a, **_k):
            raise AssertionError("check() must never walk a knowledge tier")

        if hasattr(vault_mod, "walk_knowledge_tier"):
            monkeypatch.setattr(vault_mod, "walk_knowledge_tier", boom)
        r = check(self._vault(a))
        assert r.state == "clean"

    def test_check_runs_only_read_only_git(self, synced_pair, monkeypatch):
        """THE read-only pin, and it is a whitelist of verbs rather than an
        after-the-fact mtime check: a mutation that happened to change nothing
        would pass the second and fail this one."""
        a, _ = synced_pair
        import claudron.sync as sync_mod
        real = sync_mod.run_git
        seen: list[str] = []
        READ_ONLY = {
            "rev-parse", "symbolic-ref", "rev-list", "status", "config",
            "diff", "ls-remote",
        }

        def spy(root, *args, **kw):
            # the first NON-flag argument is the subcommand; the door passes
            # `--no-optional-locks` ahead of it
            seen.append(next(a for a in args if not a.startswith("-")))
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", spy)
        check(self._vault(a), reach=True)
        assert seen, "the door ran no git at all — the pin would be vacuous"
        assert set(seen) <= READ_ONLY, f"a writing verb was run: {set(seen) - READ_ONLY}"

    def test_check_touches_neither_the_index_nor_the_journal(self, synced_pair):
        a, _ = synced_pair
        index = a / ".git" / "index"
        before = index.stat().st_mtime_ns
        journal = a / ".claudron" / "sync.json"
        journal.parent.mkdir(parents=True, exist_ok=True)
        journal.write_text('{"last_ok_at": "2026-01-01T00:00:00+00:00"}\n')
        j_before = journal.stat().st_mtime_ns

        r = check(self._vault(a))

        assert index.stat().st_mtime_ns == before, "check() wrote the index"
        assert journal.stat().st_mtime_ns == j_before, "check() wrote the journal"
        assert r.last_sync_ok_at == "2026-01-01T00:00:00+00:00", "but it READ it"

    def test_check_answers_on_a_read_only_tree(self, synced_pair):
        """The wedged-vault case: the door has to work exactly when the thing
        it reports on cannot be written."""
        a, _ = synced_pair
        gitdir = a / ".git"
        mode = gitdir.stat().st_mode
        os.chmod(gitdir, 0o500)
        try:
            r = check(self._vault(a))
        finally:
            os.chmod(gitdir, mode)
        assert r.state in {"clean", "dirty"}, r.to_dict()
        assert r.state != "unknown", "a read-only tree is still answerable"

    def test_check_default_branch_is_stripped(self, synced_pair):
        """`symbolic-ref --short refs/remotes/origin/HEAD` answers
        `origin/main` while HEAD answers `main`; an unstripped compare would
        make every healthy clone read `side-branch`."""
        a, _ = synced_pair
        r = check(self._vault(a))
        assert r.default_branch == "main"
        assert not r.default_branch.startswith("origin/")

    def _mature_vault_that_lost_origin_head(self, tmp_path):
        """A vault with real shared history, on a GENUINE side branch, whose
        `origin/HEAD` has gone. Built rather than argued: the ref is lost to a
        pruned remote ref, a reclone or a hand-rolled `remote add`, none of
        which are exotic, and none of which make the clone a bootstrap."""
        remote = tmp_path / "remote.git"
        remote.mkdir()
        _git(remote, "init", "--bare", "--initial-branch=main")
        v = tmp_path / "v"
        _git(tmp_path, "clone", str(remote), str(v))
        main(["init", str(v), "--adopt"])
        (v / "_shared" / "knowledge" / "seed.md").write_text(_note("Seed"))
        _git(v, "add", "-A")
        _git(v, "commit", "-m", "seed")
        _git(v, "push", "origin", "main")
        _git(v, "remote", "set-head", "origin", "--auto")

        _git(v, "symbolic-ref", "--delete", "refs/remotes/origin/HEAD")
        _git(v, "switch", "-c", "docs/side")
        for i in (1, 2, 3):
            (v / "_shared" / "knowledge" / f"w{i}.md").write_text(_note(f"W{i}"))
            _git(v, "add", "-A")
            _git(v, "commit", "-m", f"work {i}")
        return v

    def test_the_bootstrap_pass_does_not_cover_a_mature_side_branch(self, tmp_path):
        """**The adversarial case, and it was a real gap.** Reproduced before
        the fix: this vault was committed AND pushed with no refusal at all,
        and `sync` created `docs/side` on the remote. `origin/HEAD` being unset
        cannot be the discriminator -- a mature vault loses it too, and in that
        state the guard C1 exists to provide was simply absent."""
        v = self._mature_vault_that_lost_origin_head(tmp_path)
        from claudron.sync import _refuse_off_default
        text = _refuse_off_default(v, 10.0, None)
        assert text is not None, "a mature vault on a side branch must refuse"
        assert "docs/side" in text
        assert "--branch" in text, "the refusal must name its own override"
        assert "set-head" in text, "and the remedy that actually fixes it"

    def test_the_health_door_agrees_with_the_refusal_door(self, tmp_path):
        """One clone must not read healthy to the probe while `sync` refuses
        it -- that divergence is how a wedged vault stayed invisible."""
        v = self._mature_vault_that_lost_origin_head(tmp_path)
        assert check(self._vault(v)).state == "side-branch"

    def test_the_commits_really_are_reachable_from_a_remote(self, tmp_path):
        """Why the obvious predicate fails, pinned so nobody reinstates it.

        `rev-list --count HEAD --not --remotes` reads ZERO here once the side
        branch has been pushed -- the history is on a remote, just on the wrong
        branch. That is the outage's own shape, so "holds unpushed commits"
        cannot be the second fact."""
        v = self._mature_vault_that_lost_origin_head(tmp_path)
        _git(v, "push", "-u", "origin", "docs/side")
        unpushed = _git(v, "rev-list", "--count", "HEAD", "--not", "--remotes")
        assert unpushed.stdout.strip() == "0", "precondition for the point below"
        from claudron.sync import _refuse_off_default
        assert _refuse_off_default(v, 10.0, None) is not None, (
            "still stranded, and still refused"
        )

    def test_both_facts_must_agree_before_the_guard_stands_down(self):
        """The pure predicate, the twin of `_is_expirable`. Ambiguity is not a
        bootstrap, so it refuses."""
        from claudron.sync import _is_bootstrap
        assert _is_bootstrap(None, True) is True        # undetermined + alone
        assert _is_bootstrap(None, False) is False      # other branches exist
        assert _is_bootstrap("main", True) is False     # determined: not our case
        assert _is_bootstrap("main", False) is False

    def test_a_genuine_bootstrap_still_syncs(self, tmp_path):
        """The control. The whole reason the pass exists: a vault bootstrapped
        with `git init` + `remote add` + `push -u` on a host that defaults to
        `master` must not be refused forever."""
        remote = tmp_path / "remote.git"
        remote.mkdir()
        _git(remote, "init", "--bare")
        v = tmp_path / "v"
        v.mkdir()
        _git(v, "init")
        main(["init", str(v), "--adopt"])
        _git(v, "add", "-A")
        _git(v, "commit", "-m", "seed")
        _git(v, "remote", "add", "origin", str(remote))
        _git(v, "push", "-u", "origin", "HEAD")
        from claudron.sync import _refuse_off_default, _alone_in_its_history
        assert _alone_in_its_history(v, 10.0) is True
        assert _refuse_off_default(v, 10.0, None) is None

    def test_an_unreadable_ref_list_is_not_a_bootstrap(self, synced_pair, monkeypatch):
        """Cannot-establish falls to the safe side, like every other both-facts
        predicate here."""
        a, _ = synced_pair
        import claudron.sync as sync_mod
        real = sync_mod.run_git

        def fake(root, *args, **kw):
            if args and args[0] == "for-each-ref":
                return subprocess.CompletedProcess(["git"], 128, "", "boom")
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", fake)
        from claudron.sync import _alone_in_its_history
        assert _alone_in_its_history(a, 10.0) is False

    def test_an_undetermined_default_branch_is_null_not_a_guess(self, tmp_path):
        """The bootstrap shape: `git init` + `git remote add` + `git push -u`
        leaves origin/HEAD unset, and a host may have no init.defaultBranch.
        Guessing `main` there made every `claudron sync` refuse a clone that
        was on `master` — a new vault that could never sync at all."""
        remote = tmp_path / "remote.git"
        remote.mkdir()
        _git(remote, "init", "--bare")
        v = tmp_path / "v"
        v.mkdir()
        _git(v, "init")
        main(["init", str(v), "--adopt"])
        _git(v, "add", "-A")
        _git(v, "commit", "-m", "seed")
        _git(v, "remote", "add", "origin", str(remote))
        _git(v, "push", "-u", "origin", "HEAD")
        r = check(self._vault(v))
        assert r.default_branch is None, "undetermined must not be a guess"
        assert r.state != "side-branch", "and must not manufacture a verdict"

    def test_sync_writes_the_journal_and_check_only_reads_it(self, synced_pair):
        a, _ = synced_pair
        journal = a / ".claudron" / "sync.json"
        assert not journal.exists()
        assert check(self._vault(a)).last_sync_ok_at is None, (
            "absent journal reads as null, never as a fabricated timestamp"
        )
        (a / "_shared" / "knowledge" / "j.md").write_text(_note("J"))
        sync(self._vault(a), pull=False, push=False)
        assert journal.exists(), "sync() writes it"
        stamped = check(self._vault(a)).last_sync_ok_at
        assert stamped, "check() reads it"

    def test_a_refusal_counts_as_an_attempt(self, synced_pair):
        """A clone refusing for a week and one nobody has asked to sync look
        identical without this, and telling them apart is the denominator."""
        import json as _json
        a, _ = synced_pair
        _git(a, "switch", "-c", "docs/side")
        (a / "_shared" / "knowledge" / "r.md").write_text(_note("R"))
        result = sync(self._vault(a), pull=False, push=False)
        assert not result.ok, "precondition: this sync is refused"
        data = _json.loads((a / ".claudron" / "sync.json").read_text())
        assert data["last_state"] == "refused"
        assert data.get("last_attempt_at")
        assert "last_ok_at" not in data, "a refusal is not a success"


class TestCheckCLI:
    """The door as a consumer meets it (#154). Two are already waiting on it,
    so the exit-code contract is pinned here rather than left to the parser."""

    def test_check_with_pull_or_push_is_a_usage_error(self, synced_pair):
        """`--check` changes nothing and `--pull`/`--push` change things, so
        the combination has no meaning. argparse's own mutually-exclusive
        refusal exits 2, which is the CLI contract's usage code — asserted
        because a later hand-rolled check could silently pick a different one.
        """
        a, _ = synced_pair
        for other in ("--pull", "--push"):
            with pytest.raises(SystemExit) as exc:
                main(["--vault", str(a), "sync", "--check", other])
            assert exc.value.code == 2, f"--check {other} must be a usage error"

    def test_a_bad_verdict_is_still_exit_zero(self, synced_pair, capsys):
        """THE contract for consumers: the state lives in the envelope, never
        in the exit code. Conflating them would force a caller to choose
        between "the check ran" and "the clone is healthy", which are the two
        questions this door exists to separate."""
        a, _ = synced_pair
        _git(a, "switch", "-c", "docs/side")
        rc = main(["--vault", str(a), "sync", "--check", "--json"])
        out = capsys.readouterr().out
        assert rc == 0, "a bad verdict is not a failed command"
        assert '"state": "side-branch"' in out

    def test_json_carries_the_check_discriminator(self, synced_pair, capsys):
        """`command` stays `sync`, so `check: true` is how a consumer tells a
        verdict envelope from a sync envelope."""
        import json as _json
        a, _ = synced_pair
        main(["--vault", str(a), "sync", "--check", "--json"])
        env = _json.loads(capsys.readouterr().out)
        assert env["command"] == "sync"
        assert env["data"]["check"] is True
        assert env["data"]["state"] == "clean"

    def test_plain_mode_prints_one_line_on_stdout(self, synced_pair, capsys):
        a, _ = synced_pair
        main(["--vault", str(a), "sync", "--check"])
        cap = capsys.readouterr()
        lines = [ln for ln in cap.out.splitlines() if ln.strip()]
        assert len(lines) == 1, cap.out
        assert lines[0].startswith("sync check: clean (main vs origin/main")


class TestPullFfOnly:
    """#156: the non-rewriting pull. A budget that suits latency is wrong for a
    history rewrite, so the hooks fast-forward and never rebase."""

    def test_pull_ff_only_reports_not_fast_forwardable_without_error(self, synced_pair):
        """An ahead clone is a legitimate state, NOT a degradation.

        #156's proposed fix asks for `detail = "not fast-forwardable: N ..."`
        AND `ok=True`, which cannot both hold: `SyncResult.ok` is derived as
        `not detail`. Following it literally would make every ahead clone report
        ok=False and train each hook to log a degradation on a healthy vault --
        #149's false-signal class. So the count rides `local_ahead` and `detail`
        stays empty. This test pins that resolution, not the issue's wording.
        """
        a, b = synced_pair
        # A diverges: a commit on each side, so a fast-forward is impossible.
        (a / "_shared" / "knowledge" / "a-side.md").write_text("# A\n")
        _git(a, "add", "-A"); _git(a, "commit", "-m", "a-side")
        _git(a, "push", "origin", "main")
        (b / "_shared" / "knowledge" / "b-side.md").write_text("# B\n")
        _git(b, "add", "-A"); _git(b, "commit", "-m", "b-side")

        before = _git(b, "rev-parse", "HEAD").stdout.strip()
        result = pull_ff_only(detect(b), timeout=30.0)

        assert result.ok is True, (
            f"an ahead clone must not read as a failure: detail={result.detail!r}")
        assert result.pulled is False
        assert result.local_ahead == 1, result.local_ahead
        assert _git(b, "rev-parse", "HEAD").stdout.strip() == before, (
            "the tree must be exactly as it was — no rebase, no commit")
        assert not (b / ".git" / "rebase-merge").exists()
        assert not (b / ".git" / "rebase-apply").exists()

    def test_pull_ff_only_fast_forwards_when_only_behind(self, synced_pair):
        a, b = synced_pair
        (a / "_shared" / "knowledge" / "ahead.md").write_text("# Ahead\n")
        _git(a, "add", "-A"); _git(a, "commit", "-m", "ahead")
        _git(a, "push", "origin", "main")
        result = pull_ff_only(detect(b), timeout=30.0)
        assert result.ok and result.pulled, (result.ok, result.detail)
        assert (b / "_shared" / "knowledge" / "ahead.md").exists()

    def test_pull_ff_only_refuses_a_side_branch(self, synced_pair):
        """`_refuse_off_default` REUSED, not restated (#152 shipped it).

        A door that only fast-forwards is not a reason to relax the rule: a side
        branch is refused because work accrues where nothing else can see it,
        and fast-forwarding does not fix that.
        """
        a, b = synced_pair
        _git(b, "checkout", "-b", "side")
        before = _git(b, "rev-parse", "HEAD").stdout.strip()
        result = pull_ff_only(detect(b), timeout=30.0)
        assert not result.ok
        assert "refusing to sync" in result.detail and "side" in result.detail
        assert _git(b, "rev-parse", "HEAD").stdout.strip() == before

    def test_pull_ff_only_fetches_the_upstreams_own_ref(self, synced_pair, monkeypatch):
        """The fetch must name the UPSTREAM's remote and ref, never the default
        branch. On a clone tracking something else, fetching the default branch
        by name leaves `@{upstream}` stale, and the following
        `merge --ff-only @{upstream}` then fast-forwards onto a ref nobody
        refreshed — a silent no-op that reads as success.
        """
        a, b = synced_pair
        _git(a, "checkout", "-b", "feature")
        _git(a, "push", "-u", "origin", "feature")
        _git(b, "fetch", "origin", "feature")
        _git(b, "checkout", "-b", "feature", "--track", "origin/feature")

        seen: list[tuple[str, ...]] = []
        real = sync_mod.run_git

        def spy(root, *args, **kw):
            seen.append(args)
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", spy)
        # Allow the side branch so the fetch is reached: this test is about the
        # fetch target, and the refusal is pinned by its own test above.
        monkeypatch.setattr(sync_mod, "_refuse_off_default",
                            lambda root, t, allow, ref: None)
        pull_ff_only(detect(b), timeout=30.0)

        fetches = [a for a in seen if a and a[0] == "fetch"]
        assert fetches, f"no fetch was issued; argv seen: {seen}"
        assert fetches[0] == ("fetch", "origin", "feature"), (
            f"the fetch must name the upstream's own remote and ref, got {fetches[0]}")


class TestTheSafetyNetStays:
    """#157 requirement 2. The write door commits its own notes now, so sync's
    commit could look redundant; it is not. It commits the door writes that were
    not committed at once (`--no-commit`, a commit that failed, `new`, `index
    --navigation`, `fleet add`, `init`): they are staged, and only they are."""

    def test_a_door_write_that_was_not_committed_still_travels(self, synced_pair, capsys):
        a, b = synced_pair
        # Written through the door without a commit: staged for this sync.
        assert main(["--vault", str(a), "capture", "--type", "knowledge", "--title", "Hand Written",
                     "--body", "Staged, not committed.", "--owner", "t", "--no-commit"]) == 0
        capsys.readouterr()
        result = sync(detect(a), pull=False, push=False, timeout=30.0)
        assert result.ok and result.committed, (result.ok, result.detail)
        subject = _git(a, "log", "-1", "--format=%s").stdout.strip()
        assert subject.startswith("vault sync:") and "straggler" in subject, subject

    def test_the_straggler_wording_keeps_the_two_classes_countable(self, synced_pair):
        """`straggler(s)` rather than `change(s)`: the door's commits and the
        net's stay countable in `git log`, so "how much still arrives around the
        door" is a number rather than an impression."""
        a, _ = synced_pair
        (a / "_shared" / "knowledge" / "one.md").write_text(
            "---\ntitle: One\ntype: knowledge\nstatus: current\nowner: t\n"
            "created: 2026-07-01\nupdated: 2026-07-01\n---\n\n# One\n\nx\n")
        _git(a, "add", "_shared/knowledge/one.md")  # staged, as the door leaves it
        sync(detect(a), pull=False, push=False, timeout=30.0)
        subject = _git(a, "log", "-1", "--format=%s").stdout.strip()
        assert subject == f"vault sync: 1 straggler(s) from {socket.gethostname()}", subject

    def test_sync_makes_NO_straggler_commit_when_the_door_committed_everything(
            self, synced_pair, capsys):
        """The other half: if every note came through the door, the net finds
        nothing. A straggler commit here would mean the door is not committing."""
        a, _ = synced_pair
        # `.claudron/` is gitignored by a real init, so the index does not count
        # as a straggler — confirm that before relying on it.
        assert (a / ".gitignore").exists() and ".claudron/" in (a / ".gitignore").read_text()
        before = _git(a, "rev-parse", "HEAD").stdout.strip()
        rc = main(["--vault", str(a), "capture", "--type", "knowledge",
                   "--title", "Through The Door", "--body", "Committed by capture.",
                   "--owner", "t"])
        assert rc == 0
        capsys.readouterr()
        assert _git(a, "rev-parse", "HEAD").stdout.strip() != before, (
            "the door did not commit — the rest of this test is vacuous")
        result = sync(detect(a), pull=False, push=False, timeout=30.0)
        assert result.ok, result.detail
        assert result.committed is False, (
            "sync made a straggler commit for a note the door already committed")


def _tree_fingerprint(root: Path) -> tuple:
    """Everything about the live tree that a wedge would disturb.

    HEAD, the porcelain status, the presence of any rebase marker, AND the
    content of every tracked file — because #158's measured harm was not a dirty
    status, it was FILES ABSENT FROM DISK while status looked clean.

    THE "STATUS LOOKED CLEAN" HALF IS MEASURED, and it is the non-obvious one.
    A rebase killed mid-replay: `git status --porcelain` returns the EMPTY
    STRING while 50 of 80 side-only files are absent from disk. They are not
    deleted tracked files — at the commit now checked out they are not tracked
    at all, so status has nothing to report. That is why nobody saw a deletion.

    But an earlier version of this docstring overclaimed from that, and a
    reviewer was right to challenge it: it said a fingerprint comparing only
    HEAD and status "would have reported the 2026-09-09 tree as fine". It would
    NOT — in the same measurement HEAD had moved, so the HEAD slot catches it.
    (The reviewer's stated reason was that status would be dirty; measured, it
    is clean. Same conclusion, opposite mechanism.)

    So the content comparison is DEFENCE IN DEPTH rather than the slot that
    would have caught this one: strictly stronger, cheap, and stated in the
    vocabulary of the harm — files, not refs — which is what makes a future
    failure legible. It is kept for that, not on a claim about 2026-09-09.
    """
    head = _git(root, "rev-parse", "HEAD").stdout.strip()
    status = _git(root, "status", "--porcelain").stdout
    markers = tuple(sorted(
        d.name for d in (root / ".git").iterdir()
        if d.name in ("rebase-merge", "rebase-apply", "MERGE_HEAD")))
    contents = {}
    for rel in _git(root, "ls-files").stdout.split():
        pth = root / rel
        contents[rel] = pth.read_bytes() if pth.exists() else None
    return head, status, markers, tuple(sorted(contents.items()))


#: THE FOUR OUTCOMES A KILL RUN CAN HAVE, named once so a test can assert the
#: one it means rather than merely "it failed". Two of them are INCONCLUSIVE --
#: the property was never exercised, and the live tree is not implicated either
#: way -- and exactly one is the safety property failing. An earlier version of
#: this file produced ONE message for a never-killed run and a corrupted tree,
#: which is how a CI red read as corruption that had not happened.
KILL_RUN_CLEAN = "killed-and-the-live-tree-held"
KILL_RUN_MOVED = "the-live-tree-MOVED"
KILL_RUN_NO_DRIVER = "inconclusive-the-driver-never-ran"
KILL_RUN_NO_KILL = "inconclusive-nothing-was-killed"


def _classify_kill_run(marker: Path, result, before: tuple, after: tuple
                       ) -> tuple[str, str]:
    """(verdict, message) for one attempted-kill integration.

    Extracted from the test body so each outcome can be PINNED BY A TEST THAT
    PRODUCES IT, rather than driven once by hand and trusted thereafter. The
    test file is this PR's whole deliverable -- it is the only thing that will
    ever prove the safety property still holds -- so an outcome nothing pins is
    an outcome nobody will notice losing.

    ORDER IS LOAD-BEARING, and not the obvious order:

    * ``result.ok`` first. A SUCCESSFUL integration is supposed to move the live
      tree, so a moved tree there means nothing at all; treating it as the harm
      would make the loudest verdict fire on the happy path.
    * then the TREE, before either precondition. A moved tree is the harm
      whatever stopped the run, so gating it behind "was it killed" would let a
      differently-stopped run hide one.
    * then the two preconditions, which are about whether the KILL was
      exercised, not about whether the property holds.
    """
    driver_ran = marker.exists()
    killed = "killed at the timeout" in (result.detail or "")
    if result.ok:
        return ((KILL_RUN_NO_DRIVER if not driver_ran else KILL_RUN_NO_KILL),
                "INCONCLUSIVE, NOT A SAFETY FAILURE: the integration SUCCEEDED, "
                "so nothing was interrupted and this run exercised nothing. The "
                "live tree moving here is correct. "
                + ("The blocking merge driver never ran -- fix the harness "
                   "(driver wiring, core.attributesFile, whether both sides "
                   "really changed the path), never the safety guard."
                   if not driver_ran else
                   "The driver ran but the replay finished anyway -- raise its "
                   "block or lower the timeout."))
    if after != before:
        return (KILL_RUN_MOVED,
                "THE LIVE TREE MOVED during a stopped integration — the exact "
                "2026-09-09 harm. This is the safety property failing, and it "
                "is the one verdict here that means the code is wrong.")
    if not driver_ran:
        return (KILL_RUN_NO_DRIVER,
                "INCONCLUSIVE, NOT A SAFETY FAILURE: the blocking merge driver "
                "never ran, so the replay was never interrupted and this run "
                "exercised nothing. The live tree held and is not implicated "
                "either way. Fix the harness (driver wiring, "
                "core.attributesFile, whether both sides really changed the "
                "path), never the safety guard.")
    if not killed:
        return (KILL_RUN_NO_KILL,
                "INCONCLUSIVE, NOT A SAFETY FAILURE: the driver ran but the "
                "integration did not stop at the kill path — it stopped as "
                f"'{result.detail}'. Nothing was killed, so this run says "
                "nothing about a killed replay. The live tree held and is not "
                "implicated. Raise the driver's block or lower the timeout; "
                "never relax the safety guard.")
    return KILL_RUN_CLEAN, ""


class TestTheLiveTreeOnlyFastForwards:
    """#158 phase 1, unconditional since #193. THE SAFETY PROPERTY IS THE DELIVERABLE, so every test here
    stops an integration for real and asserts the live tree is byte-identical.

    The harm being prevented, measured 2026-09-09: a stopped rebase checked out
    the OTHER side's tree, so a fleet's manifest, charter and projects file —
    committed only on the side branch — were absent from disk. Three weeks later
    a review reported the fleet as having no charter and no projects file, and
    the fleet re-drafted both. Nobody saw a deletion; they saw an absence.
    """

    def _diverge(self, a: Path, b: Path, *, conflict: bool):
        """Both sides commit. With `conflict`, on the SAME line of the SAME file —
        which is what makes the stop real rather than injected."""
        target = "_shared/knowledge/shared-note.md"
        (a / target).write_text(
            (a / target).read_text().replace("Original line.", "A's line."))
        _git(a, "add", "-A"); _git(a, "commit", "-m", "a side"); _git(a, "push", "origin", "main")
        if conflict:
            (b / target).write_text(
                (b / target).read_text().replace("Original line.", "B's line."))
        else:
            (b / "_shared" / "knowledge" / "b-only.md").write_text(
                "---\ntitle: B Only\ntype: knowledge\nstatus: current\nowner: t\n"
                "created: 2026-07-01\nupdated: 2026-07-01\n---\n\n# B Only\n\nx\n")
        _git(b, "add", "-A"); _git(b, "commit", "-m", "b side")

    def test_a_REAL_conflict_leaves_the_live_tree_byte_identical(self, synced_pair):
        a, b = synced_pair
        self._diverge(a, b, conflict=True)
        before = _tree_fingerprint(b)

        result = sync(detect(b), pull=True, push=False, timeout=60.0)

        assert not result.ok, "a conflict must be reported, not swallowed"
        assert "never touched" in result.detail, result.detail
        assert "shared-note" in result.detail, result.detail
        assert result.quarantined, "the conflicting path(s) must be named"
        assert _tree_fingerprint(b) == before, (
            "THE LIVE TREE MOVED during a conflicted integration — this is the "
            "2026-09-09 failure re-created")
        assert not (b / ".git" / "rebase-merge").exists(), "markers in the live tree"

    def test_retry_of_same_conflict_keeps_one_checkout(self, synced_pair):
        a, b = synced_pair
        self._diverge(a, b, conflict=True)
        first = sync(detect(b), push=False)
        wt, = b.parent.glob(".claudron-integrate-*")
        (wt / "operator.md").write_text("in progress\n")
        retry = sync(detect(b), push=False)
        assert not first.ok and not retry.ok
        assert retry.quarantined == first.quarantined and retry.quarantined
        assert list(b.parent.glob(".claudron-integrate-*")) == [wt]
        assert wt.name in retry.detail
        assert (wt / "operator.md").read_text() == "in progress\n"

    def _block_the_replay(self, b: Path, tmp_path: Path, *,
                          touch_live: str | None = None) -> Path:
        """Wire a merge driver that BLOCKS, so the replay cannot finish.

        This is what removes the race. The previous version bet that replaying
        121 real commits outlasted a 1.0s timeout, which is a bet on host speed:
        on a fast runner the replay won, nothing was killed, and the test then
        failed with the message it uses when THE LIVE TREE MOVED. A proof whose
        outcome depends on the runner is a test of the runner.

        A git-native seam does it deterministically. When both sides have
        changed one path, git delegates that path's 3-way merge to the
        `merge.<name>.driver` command; the driver here records that it ran and
        then sleeps far longer than the harness timeout, so git is still inside
        the merge when `run_git` kills it. The two numbers are FIXED wall-clock
        seconds and neither scales with the repo, the disk or the runner —
        unlike 121 picks, which scale with all three.

        The marker is the precondition: its presence proves the replay reached
        the blocked pick, so the kill landed MID-REPLAY with earlier picks
        already applied. Its absence means the harness is broken, which the
        caller reports as inconclusive rather than as a safety failure.

        Returns the marker path.
        """
        marker = tmp_path / "the-merge-driver-ran"
        driver = tmp_path / "blocking-merge-driver.sh"
        # `touch_live` makes the driver append to a TRACKED file in the LIVE
        # tree before it blocks: a real straggler write landing mid-integration,
        # from a process that really is running inside that integration. It is
        # how the corrupted outcome is PRODUCED rather than simulated -- no
        # production code is mutated and no fingerprint is hand-built.
        straggler = ""
        if touch_live is not None:
            straggler = f"printf 'straggler\\n' >> {b / touch_live}\n"
        driver.write_text(
            "#!/bin/sh\n"
            f"printf 'ran\\n' >> {marker}\n"
            + straggler +
            "# Bounded so a failed kill can never leak a process forever; long\n"
            "# enough that the harness timeout always fires first.\n"
            "sleep 20\n"
            "exit 1\n")
        driver.chmod(0o755)
        # core.attributesFile, not a committed .gitattributes: an out-of-tree
        # attributes file needs no commit and is visible however the replay
        # orders its picks. Both this and the driver live in `.git/config`,
        # which a linked worktree SHARES with the main repo -- which is why the
        # worktree's own rebase sees them.
        attrs = tmp_path / "attributes"
        attrs.write_text("shared-note.md merge=blocker\n")
        _git(b, "config", "core.attributesFile", str(attrs))
        _git(b, "config", "merge.blocker.name", "blocks a replay deterministically")
        _git(b, "config", "merge.blocker.driver", f"{driver} %O %A %B %P")
        return marker

    def test_a_REAL_kill_mid_REBASE_leaves_the_live_tree_byte_identical(
            self, synced_pair, tmp_path):
        """Killed for real, not injected, and NOT a race — the 2026-09-09
        mechanism: some picks applied, the rest pending, git dead in the middle.

        DELIBERATELY NOT A DISGUISED CONFLICT TEST. Both sides touch
        shared-note.md on DIFFERENT lines, so absent the driver this replay
        merges cleanly; the stop is attributable to the kill alone, which is
        what keeps this arm distinct from the conflict arm above it.

        A slow `pre-commit` hook was the first attempt and did nothing: `git
        rebase` does not run that hook, so nothing was killed and the test
        reported "a killed integration must be reported". It was right — and
        that is the same confusion this version now refuses to allow, by
        checking its precondition separately and saying so in different words.
        """
        a, b = synced_pair
        self._diverge_for_a_blocked_replay(a, b)
        marker = self._block_the_replay(b, tmp_path)
        before = _tree_fingerprint(b)

        result = sync(detect(b), pull=True, push=False, timeout=2.0)
        after = _tree_fingerprint(b)

        # THE VERDICT COMES FROM `_classify_kill_run`, so the wording a future
        # red run shows is the same wording the three pins below prove correct.
        # A precondition failure must never arrive dressed as the conclusion.
        verdict, why = _classify_kill_run(marker, result, before, after)
        assert verdict == KILL_RUN_CLEAN, why

        assert not result.ok, (
            "the kill fired and the live tree held, but the integration "
            "reported OK — a killed integration must be reported")
        assert not (b / ".git" / "rebase-merge").exists()
        assert not (b / ".git" / "rebase-apply").exists()
        # Some Git versions leave untracked merge-driver inputs on a kill.
        # Never force-remove a checkout containing files of uncertain origin.
        for wt in b.parent.glob(".claudron-integrate-*"):
            assert _git(wt, "status", "--porcelain", "--ignored").stdout
            assert str(wt) in _git(b, "worktree", "list").stdout

    def test_kill_before_replay_removes_clean_scratch(self, synced_pair, monkeypatch):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        real = sync_mod.run_git

        def stop(root, *args, **kwargs):
            if args[0] == "rebase":
                raise SyncTimeout("replay interrupted")
            return real(root, *args, **kwargs)

        monkeypatch.setattr(sync_mod, "run_git", stop)
        result = sync(detect(b), push=False)
        assert not result.ok and "integration killed" in result.detail
        assert ".claudron-integrate-" not in _git(b, "worktree", "list").stdout
        assert not list(b.parent.glob(".claudron-integrate-*"))

    # --- the classifier's OTHER THREE outcomes, each PRODUCED -------------
    #
    # Why these exist at all: this PR's deliverable IS a safety property, and
    # this file is the only thing that will ever prove it still holds. One
    # pinned outcome of four leaves three that can rot silently -- and the
    # outcome most worth having right is the one nobody ever sees until the day
    # it matters. Each pin below drives a REAL integration into the state it
    # names; none hand-builds a fingerprint or a result, because an outcome
    # pinned by a test that cannot produce it is the same defect in a costume.

    def _diverge_for_a_blocked_replay(self, a: Path, b: Path) -> str:
        """Both sides change one path on DIFFERENT lines, plus a clean pick on
        B first — so the driver is invoked (both sides changed it) while the
        replay would merge cleanly without it, and a stop at the driver is
        provably mid-replay. Shared by the kill test and its three pins so they
        cannot drift into testing different setups."""
        note = "_shared/knowledge/shared-note.md"
        (a / note).write_text(
            (a / note).read_text().replace("Original line.", "A's line."))
        _git(a, "add", "-A"); _git(a, "commit", "-m", "a side")
        _git(a, "push", "origin", "main")
        (b / "_shared" / "knowledge" / "b-only.md").write_text(
            "---\ntitle: B Only\ntype: knowledge\nstatus: current\nowner: t\n"
            "created: 2026-07-01\nupdated: 2026-07-01\n---\n\n# B Only\n\nx\n")
        _git(b, "add", "-A"); _git(b, "commit", "-m", "b side: a clean pick")
        (b / note).write_text(
            (b / note).read_text().replace("# Shared Note", "# Shared Note (B)"))
        _git(b, "add", "-A"); _git(b, "commit", "-m", "b side: the blocked pick")
        return note

    def test_a_run_where_the_DRIVER_NEVER_RAN_is_inconclusive_not_a_failure(
            self, synced_pair, tmp_path):
        """PRODUCED by wiring no driver at all: the replay merges cleanly and
        the integration succeeds, so nothing was interrupted.

        This is the harness-is-broken state, and the live tree MOVED here —
        correctly, because a successful integration moves it. A classifier that
        checked the tree before `result.ok` would call the happy path the harm.
        """
        a, b = synced_pair
        self._diverge_for_a_blocked_replay(a, b)
        marker = tmp_path / "a-driver-that-was-never-wired"
        before = _tree_fingerprint(b)

        result = sync(detect(b), pull=True, push=False, timeout=60.0)
        verdict, why = _classify_kill_run(
            marker, result, before, _tree_fingerprint(b))

        assert result.ok, result.detail          # nothing was interrupted
        assert _tree_fingerprint(b) != before    # and the tree moved, correctly
        assert verdict == KILL_RUN_NO_DRIVER, why
        assert "INCONCLUSIVE" in why and "never ran" in why
        assert "MOVED" not in why, (
            "an inconclusive run must not be reported in the words of the harm")

    def test_a_run_where_NOTHING_WAS_KILLED_is_inconclusive_not_a_failure(
            self, synced_pair, tmp_path):
        """PRODUCED by giving the replay longer than the driver blocks: the
        driver returns on its own and the rebase stops as a CONFLICT.

        This is the state that diagnosed the original race — the reviewer raised
        the timeout so the kill could not fire, and the old test failed verbatim
        as a safety failure. It must name itself instead of either passing
        quietly or crying corruption.
        """
        a, b = synced_pair
        self._diverge_for_a_blocked_replay(a, b)
        marker = self._block_the_replay(b, tmp_path)
        before = _tree_fingerprint(b)

        result = sync(detect(b), pull=True, push=False, timeout=60.0)
        after = _tree_fingerprint(b)
        verdict, why = _classify_kill_run(marker, result, before, after)

        assert marker.exists()                   # the driver DID run
        assert not result.ok                     # and the run did stop
        assert "killed at the timeout" not in (result.detail or "")
        assert after == before                   # the live tree still held
        assert verdict == KILL_RUN_NO_KILL, why
        assert "INCONCLUSIVE" in why and "did not stop at the kill path" in why
        assert "MOVED" not in why

    def test_a_killed_run_that_MOVED_THE_LIVE_TREE_is_the_safety_failure(
            self, synced_pair, tmp_path):
        """PRODUCED by a real straggler write from inside the integration: the
        merge driver appends to a TRACKED file in the LIVE tree, then blocks
        until git is killed.

        This is the control that matters most, and it is the one a
        classification change can quietly break: making the two inconclusive
        states legible must not have been bought by making a REAL failure
        quieter. Nothing is mutated and no fingerprint is hand-built — the file
        on disk really differs, and the run really was killed.
        """
        a, b = synced_pair
        note = self._diverge_for_a_blocked_replay(a, b)
        marker = self._block_the_replay(b, tmp_path, touch_live=note)
        before = _tree_fingerprint(b)

        result = sync(detect(b), pull=True, push=False, timeout=2.0)
        after = _tree_fingerprint(b)
        verdict, why = _classify_kill_run(marker, result, before, after)

        assert marker.exists()                   # the driver ran
        assert not result.ok
        # The docstring claims this run was KILLED, so that is enforced rather
        # than described -- otherwise a producer that stopped the run some other
        # way would still satisfy the pin and the claim would quietly be false.
        assert "killed at the timeout" in (result.detail or ""), result.detail
        assert after != before, (
            "the straggler write did not land, so this pin produced nothing — "
            "fix the producer, not the classifier")
        assert verdict == KILL_RUN_MOVED, why
        assert "THE LIVE TREE MOVED" in why and "safety property failing" in why
        assert "INCONCLUSIVE" not in why, (
            "the harm must never be reported as an inconclusive run")

    def test_the_MOVED_check_takes_precedence_over_inconclusive_preconditions(
            self, synced_pair, tmp_path):
        """#166: the docstring calls ORDER load-bearing -- the tree check runs
        BEFORE either precondition, because "a moved tree is the harm whatever
        stopped the run, so gating it behind 'was it killed' would let a
        differently-stopped run hide one." Nothing pinned that claim: the four
        verdict pins above pass unchanged if the tree check is moved to run
        LAST, gated behind driver_ran and killed -- none of their own
        scenarios has a moved tree together with an UNCONFIRMED kill.

        PRODUCED, not injected: the same straggler-write mechanism as the
        MOVED pin above, but given the driver's OWN sleep instead of the
        harness's timeout -- the driver exits on its own (`killed` is False),
        so this scenario is an UNCONFIRMED kill with a genuine corruption
        sitting underneath it.

        THE ASSERTION IS DELIBERATELY NOT `verdict == KILL_RUN_MOVED`: that
        would reach the MOVED pin's own branch and prove nothing about order
        that pin does not already prove -- a mutation of THAT return value
        alone reds both tests identically. What is asserted here is
        precedence -- the classifier must not report an UNCONFIRMED kill with
        a moved tree as inconclusive, regardless of which non-inconclusive
        label it uses -- because a tree check reordered to run after `killed`
        produces exactly one of the two INCONCLUSIVE verdicts here, even
        though the tree demonstrably moved.
        """
        a, b = synced_pair
        note = self._diverge_for_a_blocked_replay(a, b)
        marker = self._block_the_replay(b, tmp_path, touch_live=note)
        before = _tree_fingerprint(b)

        # Longer than the driver's own sleep, so it exits on its own -- the
        # NOTHING-WAS-KILLED precondition -- with the straggler write already
        # landed underneath it.
        result = sync(detect(b), pull=True, push=False, timeout=60.0)
        after = _tree_fingerprint(b)
        verdict, why = _classify_kill_run(marker, result, before, after)

        assert marker.exists()                    # the driver DID run
        assert not result.ok
        assert "killed at the timeout" not in (result.detail or ""), (
            "this pin needs an UNCONFIRMED kill -- fix the timeout, not the "
            "classifier")
        assert after != before, (
            "the straggler write did not land, so this pin produced nothing "
            "-- fix the producer, not the classifier")
        assert verdict not in (KILL_RUN_NO_DRIVER, KILL_RUN_NO_KILL), (
            f"a moved tree was classified as inconclusive ({verdict}): {why}")

    def test_a_REAL_rebase_REFUSAL_leaves_the_live_tree_byte_identical(
            self, synced_pair):
        """A third way to stop: a `pre-rebase` hook refuses. Different code path
        from a conflict (no unmerged paths) and from a kill (a returncode), and
        the property must hold on all three."""
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        hook = b / ".git" / "hooks" / "pre-rebase"
        hook.parent.mkdir(parents=True, exist_ok=True)
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)
        before = _tree_fingerprint(b)

        result = sync(detect(b), pull=True, push=False, timeout=60.0)

        assert not result.ok
        assert _tree_fingerprint(b) == before, "the live tree moved on a refusal"

    @pytest.mark.parametrize("route", ["success", "refused", "session-end"])
    def test_operator_integration_branches_survive_sync(self, synced_pair, route):
        """#271. An unmerged branch and a moved timestamp branch both belong to the user."""
        from claudron.hooks import hook_session_end

        _, b = synced_pair
        branch = "tmp/integrate-operator"
        moved = "tmp/integrate-1700000000"
        _git(b, "branch", moved)
        _git(b, "switch", "-c", branch)
        _git(b, "commit", "--allow-empty", "-m", "unmerged operator work")
        _git(b, "switch", moved)
        _git(b, "commit", "--allow-empty", "-m", "repurposed branch")
        _git(b, "switch", "main")
        if route == "refused":
            _git(b, "switch", "-c", "docs/side")
        elif route == "session-end":
            _git(b, "commit", "--allow-empty", "-m", "ready to push")
        before = _git(b, "show-ref", "--heads").stdout

        if route == "refused":
            assert "docs/side" in sync(detect(b)).detail
        elif route == "session-end":
            assert hook_session_end(detect(b), {}, agent_cli="codex") == 0
            assert _git(b, "rev-parse", "origin/main").stdout == _git(b, "rev-parse", "HEAD").stdout
        else:
            assert sync(detect(b)).ok

        assert _git(b, "show-ref", "--heads").stdout == before

    def test_replay_never_updates_other_refs(self, synced_pair):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        _git(b, "config", "rebase.updateRefs", "true")
        _git(b, "branch", "operator-backup")
        before = _git(b, "rev-parse", "HEAD").stdout
        # Git accepts a branch named after a full object ID as a replay target.
        lookalike = "refs/heads/" + before.strip()
        _git(b, "update-ref", lookalike, before.strip())

        result = sync(detect(b), pull=True, push=False)
        assert result.ok, result.detail
        assert _git(b, "rev-parse", "HEAD").stdout != before
        assert _git(b, "rev-parse", "operator-backup").stdout == before
        assert _git(b, "rev-parse", lookalike).stdout == before
        assert _git(b, "config", "rebase.updateRefs").stdout.strip() == "true"

    def test_a_clean_divergence_integrates_and_leaves_no_debris(self, synced_pair):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        result = sync(detect(b), pull=True, push=False, timeout=60.0)

        assert result.ok, result.detail
        # Both sides' files present -- the end state the issue specifies.
        assert (b / "_shared" / "knowledge" / "b-only.md").exists()
        assert "A's line." in (b / "_shared" / "knowledge" / "shared-note.md").read_text()
        assert not _git(b, "status", "--porcelain").stdout.strip()
        assert _git(b, "rev-list", "--count", "@{upstream}..HEAD").stdout.strip() != ""
        # No debris, on the success path too.
        assert "tmp/integrate-" not in _git(b, "branch", "--list").stdout
        assert "integrate" not in _git(b, "worktree", "list").stdout

    def test_a_plain_BEHIND_state_builds_no_worktree(self, synced_pair, monkeypatch):
        """The common case must stay cheap: a worktree per sync on a Pi's SD card
        is a cost this design must not add to the ordinary path. Asserted on
        recorded argv, not on timing."""
        a, b = synced_pair
        (a / "_shared" / "knowledge" / "ahead.md").write_text(
            "---\ntitle: Ahead\ntype: knowledge\nstatus: current\nowner: t\n"
            "created: 2026-07-01\nupdated: 2026-07-01\n---\n\n# Ahead\n\nx\n")
        _git(a, "add", "-A"); _git(a, "commit", "-m", "ahead"); _git(a, "push", "origin", "main")

        seen: list[tuple] = []
        real = sync_mod.run_git

        def spy(root, *args, **kw):
            seen.append(args)
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", spy)
        result = sync(detect(b), pull=True, push=False, timeout=60.0)
        assert result.ok, result.detail
        assert not any(a_[:2] == ("worktree", "add") for a_ in seen), (
            f"a behind-only state built a worktree: {[a_ for a_ in seen if a_[0]=='worktree']}")
        assert any(args[:3] == ("read-tree", "-m", "-u") for args in seen), seen

    @pytest.mark.parametrize("route", ["sync", "ff-only", "fetch", "push"])
    def test_only_authorized_branch_can_travel(self, synced_pair, monkeypatch, route):
        a, b = synced_pair
        if route in ("sync", "ff-only"):
            _git(a, "commit", "--allow-empty", "-m", "ahead")
            _git(a, "push", "origin", "main")
        operator = "tmp/integrate-operator"
        _git(b, "branch", "--track", operator, "origin/main")
        before = _git(b, "show-ref", "--heads").stdout
        gate, real = sync_mod._refuse_off_default, sync_mod.run_git

        def switch_after_gate(*args, **kwargs):
            answer = gate(*args, **kwargs)
            if route in ("sync", "ff-only"):
                _git(b, "switch", operator)
            return answer

        def race(root, *args, **kwargs):
            if args[0] == route == "push":
                _git(b, "switch", operator)
            answer = real(root, *args, **kwargs)
            if args[0] == route == "fetch":
                _git(b, "switch", operator)
            return answer

        monkeypatch.setattr(sync_mod, "_refuse_off_default", switch_after_gate)
        monkeypatch.setattr(sync_mod, "run_git", race)
        result = pull_ff_only(detect(b)) if route == "ff-only" else sync(detect(b))
        assert _git(b, "symbolic-ref", "--short", "HEAD").stdout.strip() == operator
        assert _git(b, "show-ref", "--heads").stdout == before
        assert not _git(b, "ls-remote", "origin", f"refs/heads/{operator}").stdout
        if route != "push":
            assert not result.ok and not result.pushed

    def test_push_source_cannot_mix_two_head_reads(self, synced_pair, monkeypatch):
        _, b = synced_pair
        _git(b, "commit", "--allow-empty", "-m", "ready")
        approved = _git(b, "rev-parse", "main").stdout.strip()
        _git(b, "switch", "-c", "operator")
        _git(b, "commit", "--allow-empty", "-m", "private operator commit")
        _git(b, "switch", "main")
        real = sync_mod.run_git
        observed = []

        def switch_between_reads(root, *args, **kwargs):
            if args in (("rev-parse", "HEAD", "--symbolic-full-name", "HEAD"),
                        ("show-ref", "--verify", "--hash", "refs/heads/main")):
                _git(b, "switch", "operator")
                if args[0] == "rev-parse":
                    # Split the two independent resolutions at the branch switch.
                    result = real(root, "rev-parse", "HEAD", **kwargs)
                    _git(b, "switch", "main")
                    result.stdout += real(root, "symbolic-ref", "HEAD", **kwargs).stdout
                else:
                    result = real(root, *args, **kwargs)
                    _git(b, "switch", "main")
                observed.append(result.stdout.splitlines()[0])
                return result
            return real(root, *args, **kwargs)

        monkeypatch.setattr(sync_mod, "run_git", switch_between_reads)
        result = sync(detect(b), pull=False)
        assert result.ok and result.pushed
        assert _git(b, "ls-remote", "origin", "refs/heads/main").stdout.split()[0] == approved
        assert observed == [approved]

    @pytest.mark.parametrize("route", ["sync", "ff-only", "replay"])
    def test_merge_started_during_fetch_keeps_its_first_parent(self, synced_pair, monkeypatch, route):
        a, b = synced_pair
        _git(b, "switch", "-c", "operator")
        (b / "operator.md").write_text("operator change\n")
        _git(b, "add", "operator.md")
        _git(b, "commit", "-m", "operator")
        _git(b, "switch", "main")
        if route == "replay":
            self._diverge(a, b, conflict=False)
        else:
            _git(a, "commit", "--allow-empty", "-m", "ahead")
            _git(a, "push", "origin", "main")
        before = _git(b, "rev-parse", "HEAD").stdout
        real = sync_mod.run_git
        staged = []

        def begin_merge(root, *args, **kwargs):
            result = real(root, *args, **kwargs)
            if args[0] == "fetch":
                _git(b, "merge", "--no-ff", "--no-commit", "operator")
                staged.append(_git(b, "write-tree").stdout)
            return result

        monkeypatch.setattr(sync_mod, "run_git", begin_merge)
        result = pull_ff_only(detect(b)) if route == "ff-only" else sync(detect(b))
        assert staged and _git(b, "rev-parse", "HEAD").stdout == before
        assert not result.ok and not result.pushed and "merge" in result.detail
        assert _git(b, "write-tree").stdout == staged[0]
        assert _git(b, "rev-parse", "MERGE_HEAD").stdout == _git(b, "rev-parse", "operator").stdout

    @pytest.mark.parametrize("operation,marker", [
        ("cherry-pick", "CHERRY_PICK_HEAD"), ("revert", "REVERT_HEAD"),
    ])
    def test_staged_resolution_during_fetch_stays_on_its_parent(
            self, synced_pair, monkeypatch, operation, marker):
        a, b = synced_pair
        note = b / "_shared/knowledge/shared-note.md"
        if operation == "cherry-pick":
            _git(b, "switch", "-c", "operator")
        note.write_text("first change\n")
        _git(b, "commit", "-am", "target")
        target = _git(b, "rev-parse", "HEAD").stdout.strip()
        if operation == "cherry-pick":
            _git(b, "switch", "main")
        note.write_text("competing change\n")
        _git(b, "commit", "-am", "current")
        _git(b, "push", "origin", "main")
        _git(a, "pull", "--ff-only")
        (a / "other.md").write_text("independent\n")
        _git(a, "add", "other.md")
        _git(a, "commit", "-m", "ahead")
        _git(a, "push", "origin", "main")
        before = _git(b, "rev-parse", "HEAD").stdout
        real = sync_mod.run_git
        staged = []

        def resolve(root, *args, **kwargs):
            result = real(root, *args, **kwargs)
            if args[0] == "fetch":
                with pytest.raises(subprocess.CalledProcessError):
                    _git(b, operation, target)
                assert _git(b, "rev-parse", marker).stdout.strip() == target
                note.write_text("operator resolution\n")
                _git(b, "add", str(note))
                staged.append(_git(b, "write-tree").stdout)
            return result

        monkeypatch.setattr(sync_mod, "run_git", resolve)
        result = pull_ff_only(detect(b))
        assert staged and _git(b, "rev-parse", "HEAD").stdout == before
        assert not result.ok and operation in result.detail
        assert not sync(detect(b), pull=False, push=False).ok
        assert check(detect(b)).state == "unknown"
        assert _git(b, "write-tree").stdout == staged[0]
        assert _git(b, "rev-parse", marker).stdout.strip() == target
        assert note.read_text() == "operator resolution\n"

    def test_competing_switch_after_checkout_cannot_stage_other_files(self, synced_pair, monkeypatch):
        a, b = synced_pair
        _git(b, "switch", "-c", "other")
        (b / "other.md").write_text("operator work\n")
        _git(b, "add", "other.md")
        _git(b, "commit", "-m", "private")
        _git(b, "switch", "main")
        self._diverge(a, b, conflict=False)
        real = sync_mod.run_git
        attempts = []

        def after_checkout(root, *args, **kwargs):
            result = real(root, *args, **kwargs)
            if args[:3] == ("read-tree", "-m", "-u") and root == b and not result.returncode:
                attempts.append(real(b, "switch", "other", timeout=5).returncode)
            return result

        monkeypatch.setattr(sync_mod, "run_git", after_checkout)
        result = sync(detect(b), push=False)
        assert attempts and attempts[0] != 0
        assert result.ok, result.detail
        assert not (b / "other.md").exists()
        assert not _git(b, "status", "--porcelain").stdout

    @pytest.mark.parametrize("change", ["moved", "commit", "edit", "ignored"])
    def test_cleanup_preserves_operator_work_at_removal(self, synced_pair, monkeypatch, change):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        real = sync_mod.run_git
        claimed = []

        def intervene(root, *args, **kwargs):
            if change == "moved" and args[:2] == ("worktree", "list"):
                listing = real(root, *args, **kwargs)
                for wt in b.parent.glob(".claudron-integrate-*"):
                    _git(wt, "commit", "--allow-empty", "-m", "operator commit")
                    claimed.append((wt, _git(wt, "rev-parse", "HEAD").stdout))
                return listing
            if args[:2] == ("rm", "-qr"):
                wt = Path(root)
                if change in ("edit", "ignored"):
                    (wt / ("operator.bak" if change == "ignored" else "operator.md")).write_text("operator work\n")
                else:
                    blocked = real(wt, "-c", "user.name=t", "-c", "user.email=t@t",
                                   "commit", "--allow-empty", "-m", "operator", timeout=5)
                    assert blocked.returncode and "lock" in blocked.stderr
                claimed.append((wt, _git(wt, "rev-parse", "HEAD").stdout))
            return real(root, *args, **kwargs)

        monkeypatch.setattr(sync_mod, "run_git", intervene)
        assert sync(detect(b), push=False).ok
        wt, tip = claimed[0]
        if change != "commit":
            assert wt.exists()
            assert _git(wt, "rev-parse", "HEAD").stdout == tip
        if change in ("edit", "ignored"):
            assert (wt / ("operator.bak" if change == "ignored" else "operator.md")).read_text() == "operator work\n"

    def test_cleanup_preserves_operator_replacement_directory(self, synced_pair, monkeypatch):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        real = sync_mod.run_git
        replacement = []

        def replace(root, *args, **kwargs):
            if args[:2] == ("rm", "-qr"):
                root.rename(root.with_name("original"))
                _git(b, "clone", "--local", str(b), str(root))
                replacement.append(root)
            return real(root, *args, **kwargs)

        monkeypatch.setattr(sync_mod, "run_git", replace)
        assert sync(detect(b), push=False).ok
        wt, = replacement
        assert not _git(wt, "status", "--porcelain").stdout
        assert (wt / "_shared/knowledge/shared-note.md").is_file()

    @pytest.mark.parametrize("target", ["start", "upstream", "replay"])
    def test_cleanup_preserves_operator_switch_to_known_tip(self, synced_pair, monkeypatch, target):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        advance = sync_mod._advance_live
        claimed = []

        def switch_back(root, start, branch, tip, timeout):
            wt, = b.parent.glob(".claudron-integrate-*")
            _git(wt, "commit", "--allow-empty", "-m", "operator work")
            operator = _git(wt, "rev-parse", "HEAD").stdout.strip()
            destination = {"start": start, "upstream": "origin/main", "replay": tip}[target]
            _git(wt, "switch", "--detach", destination)
            claimed.append((wt, operator))
            return advance(root, start, branch, tip, timeout)

        monkeypatch.setattr(sync_mod, "_advance_live", switch_back)
        assert sync(detect(b), push=False).ok
        (wt, operator), = claimed
        assert wt.exists() and str(wt) in _git(b, "worktree", "list").stdout
        assert operator in _git(wt, "reflog", "--format=%H").stdout.splitlines()

    def test_missing_registration_restored_before_removal_is_preserved(self, synced_pair, monkeypatch):
        _, b = synced_pair
        tip = _git(b, "rev-parse", "HEAD").stdout.strip()
        wt = b.parent / ".claudron-integrate-restored"
        _git(b, "worktree", "add", "--detach", "--lock", "--reason",
             sync_mod._INTEGRATION_OWNER + tip, str(wt), tip)
        hidden = b.parent / "relocated"
        wt.rename(hidden)
        rename = Path.rename
        attempts = []
        (hidden / "operator.bak").write_text("keep this ignored file")

        def restore(path, target):
            if path.name.endswith("integrate-restored") and path.parent.name == "worktrees":
                rename(hidden, wt)
                attempts.append(sync_mod.run_git(wt, "-c", "user.name=t", "-c", "user.email=t@t",
                                                  "commit", "--allow-empty", "-m", "operator", timeout=5))
            return rename(path, target)

        monkeypatch.setattr(Path, "rename", restore)
        assert sync(detect(b), pull=False, push=False).ok
        assert len(attempts) == 1 and "lock" in attempts[0].stderr
        assert (wt / "operator.bak").read_text() == "keep this ignored file"
        assert wt.is_dir() and _git(wt, "rev-parse", "HEAD").stdout.strip() == tip
        _git(wt, "commit", "--allow-empty", "-m", "operator after cleanup")
        assert sync(detect(b), pull=False, push=False).ok
        assert _git(wt, "log", "-1", "--format=%s").stdout.strip() == "operator after cleanup"

    @pytest.mark.skipif(os.name != "posix", reason="POSIX transaction hook")
    @pytest.mark.parametrize("attach", [False, True])
    def test_detached_commit_between_picks_never_reaches_live_branch(self, synced_pair, attach):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        (b / "last.md").write_text("last pick\n")
        _git(b, "add", "last.md")
        _git(b, "commit", "-m", "last pick")
        before = _git(b, "rev-parse", "HEAD").stdout
        hook = b / ".git/hooks/reference-transaction"
        # Pause the sequencer after its first pick. A separate Git command
        # with its own reflog action changes the detached tip before the next.
        intervention = ("checkout -b operator" if attach else "commit --allow-empty -m operator")
        hook.write_text(f"""#!/bin/sh
test "$1" = committed && grep -q ' HEAD$' || exit 0
test "$(git log -1 --format=%s)" = "b side" || exit 0
test "$(git rev-parse HEAD^)" = "$(git rev-parse origin/main)" || exit 0
unset GIT_REFLOG_ACTION GIT_INDEX_FILE
git -c core.hooksPath=/dev/null -c user.name=t -c user.email=t@t {intervention}
""")
        hook.chmod(0o755)
        remote = _git(a, "rev-parse", "HEAD").stdout
        result = sync(detect(b))
        wt, = b.parent.glob(".claudron-integrate-*")
        if attach:
            assert _git(b, "log", "-1", "--format=%s", "operator").stdout.strip() == "b side"
        else:
            assert _git(wt, "log", "-2", "--format=%s").stdout.splitlines() == ["last pick", "operator"]
        assert not result.ok
        assert _git(b, "rev-parse", "HEAD").stdout == before
        assert _git(a, "ls-remote", "origin", "refs/heads/main").stdout.split()[0] == remote.strip()

    def test_detached_commit_after_replay_is_not_installed_or_removed(self, synced_pair, monkeypatch):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        before = _git(b, "rev-parse", "HEAD").stdout
        real = sync_mod.run_git
        edits = []

        def after_replay(root, *args, **kw):
            result = real(root, *args, **kw)
            if args[0] == "rebase" and not result.returncode:
                _git(root, "commit", "--allow-empty", "-m", "operator")
                edits.append((root, _git(root, "rev-parse", "HEAD").stdout))
            return result

        monkeypatch.setattr(sync_mod, "run_git", after_replay)
        result = sync(detect(b), push=False)
        wt, operator = edits[0]
        assert not result.ok
        assert _git(b, "rev-parse", "HEAD").stdout == before
        assert _git(wt, "rev-parse", "HEAD").stdout == operator

    @pytest.mark.skipif(os.name != "posix", reason="POSIX process group")
    def test_committed_hook_timeout_never_stages_inverse_changes(self, synced_pair):
        a, b = synced_pair
        rel = "_shared/knowledge/incoming.md"
        (a / rel).write_text("incoming\n")
        _git(a, "add", rel)
        _git(a, "commit", "-m", "incoming")
        _git(a, "push", "origin", "main")
        hook = b / ".git/hooks/reference-transaction"
        hook.write_text('#!/bin/sh\nif test "$1" = committed && grep -q " ORIG_HEAD$"; then\n'
                        '  touch "$(git rev-parse --git-dir)/entered-commit"\n  sleep 30\nfi\n')
        hook.chmod(0o755)
        result = sync(detect(b), push=False, timeout=2.0)
        assert (b / ".git/entered-commit").exists()
        assert not result.ok
        hook.unlink()
        retry = sync(detect(b))
        assert retry.ok and not retry.committed
        assert _git(b, "show", f"HEAD:{rel}").stdout == "incoming\n"
        assert not _git(b, "status", "--porcelain").stdout

    def test_pending_index_never_reports_clean(self, synced_pair):
        _, b = synced_pair
        marker = b / ".git/claudron-index-pending"
        marker.touch()
        result = check(detect(b))
        assert result.state == "unknown" and "claudron-index-pending" in result.detail
        assert marker.exists()

    def test_interrupted_checkout_blocks_unattended_retry(self, synced_pair, monkeypatch):
        a, b = synced_pair
        rel = "_shared/knowledge/incoming.md"
        (a / rel).write_text("incoming\n")
        _git(a, "add", rel)
        _git(a, "commit", "-m", "incoming")
        _git(a, "push", "origin", "main")
        before = _git(b, "rev-parse", "HEAD").stdout
        real = sync_mod.run_git

        def stop(root, *args, **kwargs):
            result = real(root, *args, **kwargs)
            if args[:3] == ("read-tree", "-m", "-u") and not result.returncode:
                raise SyncTimeout("checkout interrupted after writing")
            return result

        monkeypatch.setattr(sync_mod, "run_git", stop)
        assert not sync(detect(b), push=False).ok
        assert (b / rel).read_text() == "incoming\n"
        retry = sync(detect(b), pull=False, push=False)
        assert not retry.ok and "claudron-index-pending" in retry.detail
        assert _git(b, "rev-parse", "HEAD").stdout == before

    @pytest.mark.skipif(os.name != "posix", reason="POSIX transaction hook")
    def test_committed_hook_moving_head_blocks_index_publication(self, synced_pair):
        a, b = synced_pair
        _git(b, "switch", "-c", "operator")
        (b / "saved.md").write_text("operator content\n")
        _git(b, "add", "saved.md")
        _git(b, "commit", "-m", "operator")
        _git(b, "switch", "main")
        _git(a, "commit", "--allow-empty", "-m", "incoming")
        _git(a, "push", "origin", "main")
        hook = b / ".git/hooks/reference-transaction"
        hook.write_text('#!/bin/sh\nif test "$1" = committed && grep -q " ORIG_HEAD$"; then\n'
                        '  git update-ref refs/heads/main "$(git rev-parse operator)"\nfi\n')
        hook.chmod(0o755)
        result = sync(detect(b), push=False)
        hook.unlink()
        assert _git(b, "rev-parse", "HEAD").stdout == _git(b, "rev-parse", "operator").stdout
        assert not result.ok
        retry = sync(detect(b), pull=False, push=False)
        assert not retry.ok and "claudron-index-pending" in retry.detail
        assert _git(b, "show", "HEAD:saved.md").stdout == "operator content\n"

    @pytest.mark.parametrize("ff_only", [False, True])
    def test_switch_back_cannot_substitute_another_upstream(self, synced_pair, monkeypatch, ff_only):
        a, b = synced_pair
        _git(a, "commit", "--allow-empty", "-m", "operator upstream")
        _git(a, "push", "origin", "HEAD:refs/heads/other")
        _git(b, "fetch", "origin", "other")
        _git(b, "branch", "operator")
        _git(b, "branch", "--set-upstream-to=origin/other", "operator")
        before = _git(b, "rev-parse", "main").stdout
        real = sync_mod.run_git
        switched = False

        def swap(root, *args, **kw):
            nonlocal switched
            if not switched and any("%(upstream)" in arg for arg in args):
                _git(b, "switch", "operator")
                switched = True
                result = real(root, *args, **kw)
                _git(b, "switch", "main")
                return result
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", swap)
        result = pull_ff_only(detect(b)) if ff_only else sync(detect(b))
        assert switched
        assert _git(b, "rev-parse", "main").stdout == before
        assert _git(b, "rev-parse", "origin/main").stdout == before
        assert _git(b, "symbolic-ref", "--short", "HEAD").stdout.strip() == "main"
        assert result.ok, result.detail

    def test_live_checkout_holds_head_and_branch_locks(self, synced_pair, monkeypatch):
        """Even a switch after the final check cannot redirect the replay."""
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        operator = "tmp/integrate-operator"
        _git(b, "branch", operator)
        before = _git(b, "rev-parse", "HEAD").stdout
        real = sync_mod.run_git
        attempted = []

        def compete(root, *args, **kw):
            if args[:3] == ("read-tree", "-m", "-u") and root == b:
                attempted.append(real(b, "switch", operator, timeout=5).returncode)
                attempted.append(real(b, "update-ref", "refs/heads/main", "HEAD^",
                                      timeout=5).returncode)
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", compete)
        result = sync(detect(b), pull=True, push=False, timeout=60.0)
        assert result.ok, result.detail
        assert len(attempted) == 2 and all(attempted)
        assert _git(b, "symbolic-ref", "--short", "HEAD").stdout.strip() == "main"
        assert _git(b, "rev-parse", "HEAD").stdout != before
        assert _git(b, "rev-parse", "ORIG_HEAD").stdout == before
        assert _git(b, "rev-parse", operator).stdout == before
        assert not _git(b, "status", "--porcelain").stdout

    def test_replay_keeps_a_racing_local_edit(self, synced_pair, monkeypatch):
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        before = _git(b, "rev-parse", "HEAD").stdout
        note = b / "_shared/knowledge/shared-note.md"
        real = sync_mod.run_git

        def edit(root, *args, **kw):
            if args[:3] == ("read-tree", "-m", "-u") and root == b:
                note.write_text("local edit\n")
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", edit)
        result = sync(detect(b), push=False)
        assert not result.ok and "shared-note.md" in result.detail
        assert note.read_text() == "local edit\n"
        assert _git(b, "rev-parse", "HEAD").stdout == before
        _git(b, "switch", "-c", "after-refusal")

    @pytest.mark.skipif(os.name != "posix", reason="POSIX process group")
    def test_prepare_timeout_releases_git_locks(self, synced_pair):
        a, b = synced_pair
        _git(a, "commit", "--allow-empty", "-m", "ahead")
        _git(a, "push", "origin", "main")
        before = _git(b, "rev-parse", "HEAD").stdout
        hook = b / ".git/hooks/reference-transaction"
        hook.write_text('#!/bin/sh\nif test "$1" = prepared && grep -q " ORIG_HEAD$"; then\n'
                        '  touch "$(git rev-parse --git-dir)/entered-prepare"\n  sleep 30\nfi\n')
        hook.chmod(0o755)

        result = sync(detect(b), push=False, timeout=2.0)

        assert (b / ".git/entered-prepare").exists()
        assert not result.ok and "timed out" in result.detail
        assert _git(b, "rev-parse", "HEAD").stdout == before
        assert not list((b / ".git").rglob("*.lock"))

    @pytest.mark.parametrize("divergent", [True, False], ids=["replay", "fast-forward"])
    def test_same_tip_branch_switch_refuses_integration(self, synced_pair, monkeypatch, divergent):
        """The checked-out branch can change without the commit changing."""
        a, b = synced_pair
        if divergent:
            self._diverge(a, b, conflict=False)
        else:
            _git(a, "commit", "--allow-empty", "-m", "ahead")
            _git(a, "push", "origin", "main")
        operator = "tmp/integrate-operator"
        _git(b, "branch", operator)
        before = _git(b, "show-ref", "--heads").stdout
        real = sync_mod.run_git

        def switch_branch(root, *args, **kw):
            result = real(root, *args, **kw)
            if args[0] == ("rebase" if divergent else "fetch") and not result.returncode:
                _git(b, "switch", operator)
            return result

        monkeypatch.setattr(sync_mod, "run_git", switch_branch)
        result = sync(detect(b), pull=True, push=False, timeout=60.0)

        assert _git(b, "symbolic-ref", "--short", "HEAD").stdout.strip() == operator
        assert _git(b, "show-ref", "--heads").stdout == before
        assert not result.ok
        assert "HEAD changed during integration" in result.detail

    @pytest.mark.parametrize("route", ["replay", "fast-forward", "ff-only"])
    def test_switch_at_live_update_preserves_operator_refs(self, synced_pair, monkeypatch, route):
        """Switch after Python's last check, just as the updating Git starts."""
        a, b = synced_pair
        if route == "replay":
            self._diverge(a, b, conflict=False)
        else:
            _git(a, "commit", "--allow-empty", "-m", "ahead")
            _git(a, "push", "origin", "main")
        operator = "tmp/integrate-operator"
        _git(b, "branch", operator)
        before = _git(b, "show-ref", "--heads").stdout
        advance = sync_mod._advance_live
        switched = False

        def switch_first(*args):
            nonlocal switched
            switched = True
            _git(b, "switch", operator)
            return advance(*args)

        monkeypatch.setattr(sync_mod, "_advance_live", switch_first)
        result = (pull_ff_only(detect(b)) if route == "ff-only"
                  else sync(detect(b), pull=True, push=False, timeout=60.0))

        assert switched
        assert _git(b, "symbolic-ref", "--short", "HEAD").stdout.strip() == operator
        assert _git(b, "show-ref", "--heads").stdout == before
        assert not result.ok and not result.pulled
        assert "HEAD changed during integration" in result.detail
        assert not _git(b, "status", "--porcelain").stdout

    def test_head_moved_between_start_and_checkout_is_REFUSED(self, synced_pair, monkeypatch):
        """A real live commit during replay must cause the ref transaction to fail."""
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        real = sync_mod.run_git
        fired = {"n": 0}

        def meddle(root, *args, **kw):
            # The tip read happens in the WORKTREE, immediately before the live
            # tree's HEAD is re-checked. Commit on the live tree right then.
            if args[:2] == ("rev-parse", "HEAD") and str(root) != str(b) and not fired["n"]:
                fired["n"] = 1
                (b / "_shared" / "knowledge" / "raced.md").write_text(
                    "---\ntitle: Raced\ntype: knowledge\nstatus: current\nowner: t\n"
                    "created: 2026-07-01\nupdated: 2026-07-01\n---\n\n# Raced\n\nx\n")
                real(b, "add", "-A")
                real(b, "commit", "-m", "a racing commit on the live tree")
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", meddle)
        result = sync(detect(b), pull=True, push=False, timeout=60.0)

        assert fired["n"], "the race never fired, so this test proves nothing"
        assert not result.ok, "a moved HEAD must be REFUSED, not reset away"
        assert "HEAD changed during integration" in result.detail, result.detail
        assert (b / "_shared" / "knowledge" / "raced.md").exists(), (
            "the racing commit's file was discarded — exactly what the refusal "
            "exists to prevent")

    @pytest.mark.parametrize("state", ["gone", "moved", "returned", "active", "unreadable", "refused"])
    def test_a_killed_runs_leftovers_are_swept_by_the_NEXT_sync(
            self, synced_pair, monkeypatch, state):
        """#158, #271. Capture a real engine registration before replay. Simulate
        a lost process by exhausting its budget, including the finally block."""
        a, b = synced_pair
        self._diverge(a, b, conflict=False)
        real = sync_mod.run_git
        worktrees = []

        def expire(root, *args, **kwargs):
            if args[0] == "rebase":
                worktrees.append(root)
            if worktrees:
                raise SyncTimeout("deadline expired")
            return real(root, *args, **kwargs)

        with monkeypatch.context() as patch:
            patch.setattr(sync_mod, "run_git", expire)
            assert not sync(detect(b), pull=True, push=False).ok
        wt, = worktrees
        assert _git(wt, "branch", "--show-current").stdout == ""
        if state in ("moved", "returned"):
            _git(wt, "commit", "--allow-empty", "-m", "rescued work")
            if state == "returned":
                _git(wt, "switch", "--detach", "HEAD^")
        if state != "active":
            shutil.rmtree(wt)  # The registration survives the directory.
        if state == "refused":
            _git(b, "switch", "-c", "docs/side")
        if state == "unreadable":
            def failed_listing(root, *args, **kwargs):
                result = real(root, *args, **kwargs)
                if args[:2] == ("worktree", "list"):
                    result.returncode = 1  # Even plausible stdout is unusable.
                return result

            monkeypatch.setattr(sync_mod, "run_git", failed_listing)

        # An unrelated registration whose directory is gone must survive too.
        other = b.parent / ".claudron-integrate-operator"
        _git(b, "worktree", "add", "--detach", str(other), "HEAD")
        shutil.rmtree(other)
        before = _git(b, "worktree", "list", "--porcelain").stdout
        assert str(wt) in before
        result = sync(detect(b), pull=False, push=False)
        assert result.ok == (state != "refused"), result.detail
        after = _git(b, "worktree", "list", "--porcelain").stdout
        assert str(other) in after
        if state == "gone":
            assert str(wt) not in after
        else:
            assert after == before


class TestCommitPathsCommitsOnlyItsPaths:
    """#211. `commit_paths` staged only the paths it was given, then committed
    with a bare `git commit`, which takes the WHOLE index. A change somebody
    else had already staged went into the write door's commit, under the
    door's message, and the next sync pushed it."""

    @staticmethod
    def _repo_with_a_staged_stranger(tmp_path: Path) -> Path:
        root = tmp_path / "repo"
        root.mkdir()
        _git(root, "init", "--initial-branch=main")
        (root / "seed.md").write_text("seed\n")
        _git(root, "add", "-A")
        _git(root, "commit", "-m", "seed")
        (root / "stranger.txt").write_text("someone else's work in progress\n")
        _git(root, "add", "stranger.txt")
        return root

    def test_named_paths_commit_only_those_paths(self, tmp_path):
        root = self._repo_with_a_staged_stranger(tmp_path)
        (root / "note.md").write_text("the door's note\n")

        outcome = sync_mod.commit_paths(root, [root / "note.md"], "door commit")

        assert outcome.ok, outcome.error
        committed = _git(root, "show", "--name-only", "--format=", "HEAD").stdout.split()
        assert committed == ["note.md"], committed
        staged = _git(root, "diff", "--cached", "--name-only").stdout.split()
        assert staged == ["stranger.txt"], (
            "the stranger must stay STAGED for its owner: neither committed nor unstaged")

    def test_an_unchanged_named_path_commits_nothing_rather_than_the_stranger(self, tmp_path):
        """With nothing of its own to commit, the door's commit must fail, not
        fall back to committing whatever else is staged."""
        root = self._repo_with_a_staged_stranger(tmp_path)
        head = _git(root, "rev-parse", "HEAD").stdout

        outcome = sync_mod.commit_paths(root, [root / "seed.md"], "door commit")

        assert not outcome.ok
        assert _git(root, "rev-parse", "HEAD").stdout == head
        assert _git(root, "diff", "--cached", "--name-only").stdout.split() == ["stranger.txt"]

    def test_no_paths_is_refused_rather_than_read_as_everything(self, tmp_path):
        """There is no "everything": sync commits what the door staged
        (`commit_staged`), so an empty path list is a caller's mistake."""
        root = self._repo_with_a_staged_stranger(tmp_path)
        head = _git(root, "rev-parse", "HEAD").stdout

        with pytest.raises(ValueError):
            sync_mod.commit_paths(root, [], "net commit")

        assert _git(root, "rev-parse", "HEAD").stdout == head


class TestGitTakesEveryPathLiterally:
    """Every path the engine hands git is a literal pathspec, so a name with `*`, `?` or `[`
    in it names that one file: a door write to a note called `*.md` commits or stages that
    note alone. Read as a glob, the name would also take every changed file it matches, and
    whatever the door's commit left staged, the next sync commits."""

    _STAR = ("---\ntitle: Star Note\ntype: knowledge\nstatus: current\nowner: t\ncreated: 2026-07-01\n"
             "updated: 2026-07-01\n---\n\n# Star Note\n\nThe file is called *.md.\n")

    def _star_beside_changed_files(self, a: Path) -> None:
        knowledge = a / "_shared" / "knowledge"
        (knowledge / "*.md").write_text(self._STAR)
        (knowledge / "CLAUDE.md").write_text("Committed instructions.\n")
        _git(a, "add", "--", ":(literal)_shared/knowledge/*.md", "_shared/knowledge/CLAUDE.md")
        _git(a, "commit", "-m", "by hand")
        (knowledge / "CLAUDE.md").write_text("Changed around the door.\n")
        shared = knowledge / "shared-note.md"
        shared.write_text(shared.read_text() + "Changed around the door.\n")

    def test_a_door_commit_to_a_note_called_star_md_commits_that_note_alone(self, synced_pair):
        a, _ = synced_pair
        self._star_beside_changed_files(a)

        assert main(["--vault", str(a), "promote", "Star Note", "--to", "verified", "--by", "t"]) == 0

        committed = _git(a, "show", "--name-only", "--format=", "HEAD").stdout.split()
        assert committed == ["_shared/knowledge/*.md"], committed
        assert _git(a, "diff", "--cached", "--name-only").stdout == "", "nothing else may stay staged"
        changed = _git(a, "status", "--porcelain").stdout
        assert "_shared/knowledge/CLAUDE.md" in changed and "_shared/knowledge/shared-note.md" in changed

    def test_a_no_commit_stage_of_a_note_called_star_md_stages_that_note_alone(self, synced_pair):
        a, _ = synced_pair
        self._star_beside_changed_files(a)
        head = _git(a, "rev-parse", "HEAD").stdout

        assert main(["--vault", str(a), "capture", "--update", "_shared/knowledge/*.md",
                     "--body", "One more line.", "--no-commit"]) == 0

        assert _git(a, "rev-parse", "HEAD").stdout == head
        staged = _git(a, "diff", "--cached", "--name-only").stdout.split()
        assert staged == ["_shared/knowledge/*.md"], staged

    def test_a_refused_glob_named_staged_file_is_unstaged_alone(self, synced_pair, capsys):
        a, _ = synced_pair
        assert main(["--vault", str(a), "capture", "--type", "knowledge", "--title", "Door Note",
                     "--body", "Written through the door.", "--owner", "t", "--no-commit"]) == 0
        (a / "_shared" / "knowledge" / "*").write_text("not a note\n")
        _git(a, "add", "-f", "--", ":(literal)_shared/knowledge/*")
        capsys.readouterr()

        assert main(["--vault", str(a), "sync"]) == 1

        remote = _remote_files(a)
        assert "_shared/knowledge/door-note.md" in remote
        assert "_shared/knowledge/*" not in remote
        assert _git(a, "diff", "--cached", "--name-only").stdout == ""
        assert (a / "_shared" / "knowledge" / "*").is_file()


class TestPullWithFilesLeftOnDisk:
    """The pull no longer stops because files are still on disk after the sync's own commit.
    git's own refusals guard them path by path: a local file the incoming change touches stops
    the pull and is named, and an unrelated one is kept while the pull lands. (A pre-commit hook
    that fails stands in for whatever leaves a file uncommitted.)"""

    @staticmethod
    def _commits_fail(clone: Path) -> None:
        hook = clone / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nexit 1\n")
        hook.chmod(0o755)

    @staticmethod
    def _push_from(clone: Path, rel: str, text: str) -> None:
        (clone / rel).write_text(text)
        _git(clone, "add", rel)
        _git(clone, "commit", "-m", f"add {rel}")
        _git(clone, "push", "origin", "main")

    def test_an_unrelated_local_file_is_kept_and_the_pull_lands(self, synced_pair):
        a, b = synced_pair
        self._push_from(b, "_shared/knowledge/from-b.md", "---\ntitle: From B\ntype: knowledge\n"
                        "status: current\nowner: t\ncreated: 2026-07-01\nupdated: 2026-07-01\n---\n\n# From B\n")
        self._commits_fail(a)
        (a / "scratch.txt").write_text("left on this disk\n")

        result = sync(detect(a), push=False)

        assert result.ok, result.detail
        assert result.pulled and (a / "_shared" / "knowledge" / "from-b.md").is_file()
        assert (a / "scratch.txt").read_text() == "left on this disk\n"

    def test_a_local_file_the_pull_would_replace_stops_it_and_is_named(self, synced_pair):
        a, b = synced_pair
        self._push_from(b, "_shared/knowledge/clash.md", "from B\n")
        self._commits_fail(a)
        (a / "_shared" / "knowledge" / "clash.md").write_text("from A\n")
        head = _git(a, "rev-parse", "HEAD").stdout

        result = sync(detect(a), push=False)

        assert not result.ok and "_shared/knowledge/clash.md" in result.detail, result.detail
        assert (a / "_shared" / "knowledge" / "clash.md").read_text() == "from A\n"
        assert _git(a, "rev-parse", "HEAD").stdout == head


_BY_HAND = ("---\ntitle: By Hand\ntype: knowledge\nstatus: current\nowner: t\ncreated: 2026-07-01\n"
            "updated: 2026-07-01\n---\n\n# By Hand\n\nWritten outside the write door.\n")


def _remote_files(clone: Path) -> set[str]:
    return set(_git(clone, "ls-tree", "-r", "--name-only", "origin/main").stdout.split())


#: A note's path with a byte that is not UTF-8 (0xff) in its file name.
_NOT_UTF8 = b"_shared/knowledge/by-hand-\xff.md"


def _remote_raw(clone: Path) -> set[bytes]:
    """Every path on origin/main, as git's bytes."""
    out = subprocess.run(["git", "-C", str(clone), "ls-tree", "-r", "-z", "--name-only", "origin/main"],
                         capture_output=True, check=True)
    return set(out.stdout.split(b"\0")) - {b""}


class TestANameReadsAsItsBytes:
    """After -z, git writes a file name as its bytes: they need not be UTF-8, and they may hold
    a carriage return. Such a name syncs as any other: the status read names it left behind,
    exactly, the push path's name check lets it through, and a credential-shaped one is still
    refused. A byte that is not UTF-8 reads as Python's surrogate escape (byte 0xff is U+DCFF),
    goes back to git as the same byte, and prints as \\udcff on stderr, in --json and in the
    hook log."""

    @staticmethod
    def _write(clone: Path, raw: bytes, text: str = _BY_HAND) -> str:
        try:
            fd = os.open(os.fsencode(clone) + b"/" + raw, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o644)
        except OSError as exc:
            pytest.skip(f"this file system refuses the name: {exc}")
        with os.fdopen(fd, "w") as fh:
            fh.write(text)
        return os.fsdecode(raw)

    def test_one_in_a_tracked_directory_syncs_and_is_named_left_behind(self, synced_pair):
        a, _ = synced_pair
        rel = self._write(a, _NOT_UTF8)

        result = sync(detect(a))

        assert result.ok, result.detail
        assert result.left_behind == [rel] and result.left_behind_count == 1
        assert os.fsencode(result.left_behind[0]) == _NOT_UTF8
        assert _NOT_UTF8 not in _remote_raw(a)

    def test_one_with_a_carriage_return_is_named_left_behind_exactly(self, synced_pair):
        a, _ = synced_pair
        rel = self._write(a, b"_shared/knowledge/by-hand-\r.md")

        result = sync(detect(a))

        assert result.ok, result.detail
        assert result.left_behind == [rel] == ["_shared/knowledge/by-hand-\r.md"]

    def test_one_committed_by_hand_is_pushed(self, synced_pair):
        a, _ = synced_pair
        rel = self._write(a, _NOT_UTF8)
        _git(a, "add", rel)
        _git(a, "commit", "-m", "committed by hand")

        result = sync(detect(a))

        assert result.ok, result.detail
        assert result.pushed and _NOT_UTF8 in _remote_raw(a)

    def test_a_credential_shaped_one_is_still_refused(self, synced_pair):
        a, _ = synced_pair
        raw = b"keys/release-\xff.jks"
        (a / "keys").mkdir()
        rel = self._write(a, raw, "not a real key\n")
        _git(a, "add", "-f", rel)
        _git(a, "commit", "-m", "committed by hand")

        result = sync(detect(a))

        assert not result.ok and not result.pushed
        assert "push refused" in result.detail and rel in result.detail, result.detail
        assert raw not in _remote_raw(a)

    def test_a_credential_shaped_one_ending_in_a_carriage_return_is_refused(self, synced_pair):
        """A file written from a list with CRLF line ends gets a CR at the end of its name: the
        push path reads each name without a CR or LF at either end, so `id_rsa` and a CR is
        refused as `id_rsa` is."""
        a, _ = synced_pair
        raw = b"keys/id_rsa\r"
        (a / "keys").mkdir()
        rel = self._write(a, raw, "not a real key\n")
        _git(a, "add", "-f", rel)
        _git(a, "commit", "-m", "committed by hand")

        result = sync(detect(a))

        assert not result.ok and not result.pushed
        assert "push refused" in result.detail and "keys/id_rsa" in result.detail, result.detail
        assert raw not in _remote_raw(a)

    @pytest.mark.parametrize("raw", [b"keys/id_rsa ", b"keys/ id_rsa", b"keys/id_rsa\t", b"keys/\rid_rsa",
                                     b"keys/id_rsa\xc2\xa0"],
                             ids=["space-after", "space-before", "tab-after", "cr-before", "nbsp-after"])
    def test_a_credential_shaped_one_with_whitespace_at_either_end_is_refused(self, synced_pair, raw):
        """The push path reads each file name without whitespace at either end (a space, a tab,
        a CR, a no-break space), so `id_rsa` with one before or after it is refused as `id_rsa`
        is, and the refusal lists the file with a control character in it as its escape."""
        a, _ = synced_pair
        (a / "keys").mkdir()
        rel = self._write(a, raw, "not a real key\n")
        _git(a, "add", "-f", rel)
        _git(a, "commit", "-m", "committed by hand")

        result = sync(detect(a))

        assert not result.ok and not result.pushed
        assert "push refused" in result.detail and sync_mod.name_paths([rel]) in result.detail, result.detail
        assert raw not in _remote_raw(a)

    def test_stderr_the_json_envelope_and_the_hook_log_print_it(self, synced_pair):
        """PYTHONIOENCODING makes stdout strict, as a UTF-8 locale does. sync prints names on
        stderr only, which Python writes with backslashreplace whatever the locale."""
        from claudron.hooks import hook_session_end

        a, _ = synced_pair
        rel = self._write(a, _NOT_UTF8)
        cli = [sys.executable, "-m", "claudron.cli", "--vault", str(a), "sync"]
        env = {**os.environ, "PYTHONIOENCODING": "utf-8:strict"}

        text = subprocess.run(cli, capture_output=True, env=env, timeout=60)
        assert text.returncode == 0, text.stderr
        assert b"left behind: 1 file(s)" in text.stderr and b"by-hand-\\udcff.md" in text.stderr

        as_json = subprocess.run([*cli, "--json"], capture_output=True, env=env, timeout=60)
        assert as_json.returncode == 0, as_json.stderr
        assert as_json.stdout.isascii()
        assert json.loads(as_json.stdout)["data"]["left_behind"] == [rel]

        assert hook_session_end(detect(a), {}) == 0
        log = (a / ".claudron" / "hooks.log").read_text()
        assert "left behind: 1 file(s)" in log and "by-hand-\\udcff.md" in log, log

    def test_a_git_message_with_one_reads_and_stdout_is_still_strict(self, tmp_path):
        """Without -z, git's stderr reads whatever bytes a file name holds (with core.autocrlf,
        `add` warns that the file's line ends will change, by its name); its stdout is still read
        strictly."""
        from claudron.sync import run_git

        root = tmp_path / "r"
        _git(tmp_path, "init", "--initial-branch=main", str(root))
        _git(root, "config", "core.autocrlf", "true")
        rel = self._write(root, b"by-hand-\xff.md")

        added = run_git(root, "add", "--", rel)

        assert added.returncode == 0, added.stderr
        assert "by-hand-\udcff.md" in added.stderr and "CRLF" in added.stderr, added.stderr
        with pytest.raises(UnicodeDecodeError):
            run_git(root, "-c", "core.quotePath=false", "diff", "--cached", "--name-only")

    @pytest.mark.parametrize("pull", ["sync", "ff-only"])
    def test_a_pulled_one_reads_under_quote_path_false(self, synced_pair, pull):
        """With core.quotePath=false git writes a file name as its bytes in a fast-forward's
        summary too: the pull runs the merge quietly and reads what it changed with -z."""
        a, b = synced_pair
        _git(b, "config", "core.quotePath", "false")
        raw = b"_shared/knowledge/by-hand-\xff.md"
        rel = self._write(a, raw)
        _git(a, "add", rel)
        _git(a, "commit", "-m", "committed by hand")
        _git(a, "push", "origin", "HEAD")

        result = sync(detect(b), push=False) if pull == "sync" else pull_ff_only(detect(b))

        assert result.ok and result.pulled, result.detail
        assert os.path.exists(os.fsencode(b) + b"/" + raw)

    def test_a_conflict_on_one_is_reported_with_its_exact_name(self, synced_pair):
        """A rebase that conflicts on a file whose name is not UTF-8 writes the name as its bytes
        in its Auto-merging and CONFLICT lines on stdout, -q or not: sync reads those lines as
        messages and the unmerged list with -z, and reports the conflict by the exact name while
        the live copy stays as it was."""
        a, b = synced_pair
        raw = b"_shared/knowledge/by-hand-\xff.md"
        rel = self._write(a, raw, "one\n")
        _git(a, "add", rel)
        _git(a, "commit", "-m", "base")
        _git(a, "push", "origin", "HEAD")
        _git(b, "pull", "-q", "origin", "main")
        with open(os.fsencode(a) + b"/" + raw, "w") as fh:
            fh.write("from A\n")
        _git(a, "commit", "-am", "A's line")
        _git(a, "push", "origin", "HEAD")
        with open(os.fsencode(b) + b"/" + raw, "w") as fh:
            fh.write("from B\n")
        _git(b, "commit", "-am", "B's line")

        result = sync(detect(b), push=False)

        assert not result.ok and result.quarantined == [rel], (result.detail, result.quarantined)
        assert "integration conflicted" in result.detail, result.detail
        with open(os.fsencode(b) + b"/" + raw) as fh:
            assert fh.read() == "from B\n"

    def test_the_killed_rebase_check_reads_a_conflicted_one_under_quote_path_false(self, tmp_path):
        """With core.quotePath=false git writes an unmerged file's name as its bytes: the check
        that tells a killed rebase from a conflicted one reads the unmerged list with -z, so a
        conflict still reads as one."""
        from claudron.sync import _killed_rebase

        root = tmp_path / "r"
        _git(tmp_path, "init", "--initial-branch=main", str(root))
        raw = b"n-\xff.md"
        rel = self._write(root, raw, "one\n")
        _git(root, "add", rel)
        _git(root, "commit", "-m", "base")
        _git(root, "checkout", "-q", "-b", "other")
        with open(os.fsencode(root) + b"/" + raw, "w") as fh:
            fh.write("two\n")
        _git(root, "commit", "-am", "other")
        _git(root, "checkout", "-q", "main")
        with open(os.fsencode(root) + b"/" + raw, "w") as fh:
            fh.write("three\n")
        _git(root, "commit", "-am", "main")
        merged = subprocess.run(["git", "-C", str(root), "merge", "other"], capture_output=True,
                                env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                     "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        assert merged.returncode == 1, merged
        (root / ".git" / "rebase-merge").mkdir()  # a rebase's state, stopped on no commit
        _git(root, "config", "core.quotePath", "false")

        assert _killed_rebase(root, root / ".git", 10.0) is False

    @pytest.mark.parametrize("quote", [None, "false"])
    @pytest.mark.parametrize("raw", [b"_shared/knowledge/by-hand-\xff.md", b"_shared/knowledge/ordinary.md"])
    def test_a_stopped_revert_on_one_leaves_the_commit_failed_not_raised(self, synced_pair, quote, raw):
        """A stopped revert still reports an unmerged commit error for non-UTF-8 names."""
        a, _ = synced_pair
        rel = self._write(a, raw, "one\n")
        _git(a, "add", rel)
        _git(a, "commit", "-m", "one")
        for text in ("two\n", "three\n"):
            with open(os.fsencode(a) + b"/" + raw, "w") as fh:
                fh.write(text)
            _git(a, "commit", "-am", text.strip())
        stopped = subprocess.run(["git", "-C", str(a), "revert", "--no-edit", "HEAD~1"], capture_output=True,
                                 env={**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                                      "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t"})
        assert stopped.returncode != 0 and (a / ".git" / "REVERT_HEAD").exists(), stopped
        if quote:
            _git(a, "config", "core.quotePath", quote)
        with open(os.fsencode(a) + b"/" + raw, "rb") as fh:
            before = fh.read()

        result = sync(detect(a), pull=False, push=False)

        assert not result.committed and "unmerged" in result.commit_error, result.commit_error
        assert (a / ".git" / "REVERT_HEAD").exists()
        with open(os.fsencode(a) + b"/" + raw, "rb") as fh:
            assert fh.read() == before

    @pytest.mark.parametrize("door", ["commit_paths", "commit_staged"])
    def test_a_commit_with_nothing_to_commit_reads_an_untracked_one(self, tmp_path, door):
        """With nothing to commit, `git commit -q` still writes the status block on stdout, and
        under core.quotePath=false it lists an untracked file by its bytes: the write door's
        commit and sync's fail with git's message rather than raise."""
        root = tmp_path / "r"
        _git(tmp_path, "init", "--initial-branch=main", str(root))
        (root / "seed.md").write_text("seed\n")
        _git(root, "add", "seed.md")
        _git(root, "commit", "-m", "seed")
        self._write(root, b"by-hand-\xff.md")
        _git(root, "config", "core.quotePath", "false")
        head = _git(root, "rev-parse", "HEAD").stdout

        outcome = (sync_mod.commit_paths(root, [root / "seed.md"], "door commit") if door == "commit_paths"
                   else sync_mod.commit_staged(root, "sync commit"))

        assert not outcome.ok and outcome.step == "commit", outcome.error
        assert _git(root, "rev-parse", "HEAD").stdout == head

    def test_the_check_counts_and_ages_one_by_its_bytes(self, synced_pair):
        """The check reads the uncommitted list with -z: a file whose name is not ASCII is counted
        and aged like any other, and one that is not UTF-8 reads under core.quotePath=false too."""
        a, _ = synced_pair
        for raw in (b"_shared/knowledge/caf\xc3\xa9.md", b"_shared/knowledge/by-hand-\xff.md"):
            self._write(a, raw)
        for quote in ("true", "false"):
            _git(a, "config", "core.quotePath", quote)
            r = check(detect(a))
            assert r.uncommitted == 2 and r.uncommitted_oldest_age_s is not None, (quote, r)

    def test_a_control_character_is_written_as_its_escape(self):
        """ESC, CR, LF, TAB, DEL, a C1 character and the Unicode line separator each print as
        their escape; every other character, a lone surrogate included, is kept as it is."""
        from claudron.sync import escape_controls

        assert escape_controls("a\x1b[2Jb\rc\nd\te\x7ff\x85g\u2028h") == (
            "a\\x1b[2Jb\\rc\\nd\\te\\x7ff\\x85g\\u2028h")
        assert escape_controls("caf\u00e9 \udcff.md") == "caf\u00e9 \udcff.md"

    def test_a_control_character_in_one_prints_escaped_and_left_behind_keeps_it(self, synced_pair, capsys):
        """ESC, CR and LF in a file name print as \\x1b, \\r and \\n on stderr and in the hook
        log, so a name cannot move the cursor or start a line of its own; left_behind keeps
        each name exactly."""
        from claudron.hooks import hook_session_end

        a, _ = synced_pair
        rels = sorted(self._write(a, raw) for raw in (b"_shared/knowledge/by-hand-\x1b[2J.md",
                                                       b"_shared/knowledge/by-hand-\r.md",
                                                       b"_shared/knowledge/by-hand-\nx.md"))
        capsys.readouterr()

        assert main(["--vault", str(a), "sync"]) == 0

        err = capsys.readouterr().err
        assert "\x1b" not in err and "\r" not in err, err
        line = [row for row in err.split("\n") if row.startswith("left behind: 3 file(s)")]
        assert len(line) == 1, err
        for shown in ("by-hand-\\x1b[2J.md", "by-hand-\\r.md", "by-hand-\\nx.md"):
            assert shown in line[0], line
        assert sync(detect(a)).left_behind == rels

        assert hook_session_end(detect(a), {}) == 0
        log = (a / ".claudron" / "hooks.log").read_bytes()
        assert log.count(b"\n") == 1 and b"\r" not in log and b"\x1b" not in log, log
        assert b"by-hand-\\nx.md" in log, log


class TestSyncCommitsOnlyWhatTheDoorStaged:
    """sync commits what the write door staged, and nothing written around it. A file written by
    hand or by any other process stays on disk, uncommitted, and is named; a staged file with a
    credential-shaped name or that is not a vault file is unstaged and named; and nothing with a
    credential-shaped name is pushed, whoever committed it."""

    def test_a_door_write_travels_and_files_written_around_the_door_do_not(self, synced_pair, capsys):
        a, _ = synced_pair
        assert main(["--vault", str(a), "capture", "--type", "knowledge", "--title", "Door Note",
                     "--body", "Written through the door.", "--owner", "t", "--no-commit"]) == 0
        (a / "_shared" / "CONVENTIONS.md").write_text("---\nmaturity: verified\n---\n\n- Written by hand.\n")
        (a / "projects" / "CLAUDE.md").write_text("Written by hand.\n")
        (a / "_shared" / "knowledge" / "by-hand.md").write_text(_BY_HAND)
        capsys.readouterr()

        assert main(["--vault", str(a), "sync"]) == 0

        remote = _remote_files(a)
        assert "_shared/knowledge/door-note.md" in remote
        assert "_shared/knowledge/by-hand.md" not in remote
        for rel in ("_shared/CONVENTIONS.md", "projects/CLAUDE.md"):
            assert "Written by hand" not in _git(a, "show", f"origin/main:{rel}").stdout, rel
        err = capsys.readouterr().err
        assert "left behind: 3 file(s)" in err
        assert all(rel in err for rel in ("_shared/CONVENTIONS.md", "projects/CLAUDE.md",
                                          "_shared/knowledge/by-hand.md"))
        assert (a / "_shared" / "knowledge" / "by-hand.md").read_text() == _BY_HAND

    def test_a_staged_credential_or_non_vault_file_is_unstaged_and_named(self, synced_pair, capsys):
        a, _ = synced_pair
        (a / "id_ed25519").write_text("not a real key\n")
        (a / "diagram.png").write_bytes(b"\x89PNG\r\n")
        _git(a, "add", "-f", "id_ed25519", "diagram.png")
        assert main(["--vault", str(a), "capture", "--type", "knowledge", "--title", "Door Note",
                     "--body", "Written through the door.", "--owner", "t", "--no-commit"]) == 0
        capsys.readouterr()

        assert main(["--vault", str(a), "sync"]) == 1

        err = capsys.readouterr().err
        assert "id_ed25519" in err and "diagram.png" in err
        remote = _remote_files(a)
        assert "_shared/knowledge/door-note.md" in remote
        assert "id_ed25519" not in remote and "diagram.png" not in remote
        assert _git(a, "diff", "--cached", "--name-only").stdout == ""
        assert (a / "id_ed25519").is_file() and (a / "diagram.png").is_file()

    @pytest.mark.parametrize("rel", ["_shared/.env.local", "_shared/service-account.json", "deploy/secrets.yaml",
                                     "keys/release.jks", "aws/credentials"])
    def test_the_push_stops_on_a_commit_that_adds_a_credential_shaped_name(self, synced_pair, capsys, rel):
        a, _ = synced_pair
        (a / rel).parent.mkdir(parents=True, exist_ok=True)
        (a / rel).write_text("TOKEN=not-real\n")
        _git(a, "add", "-f", rel)
        _git(a, "commit", "-m", "committed by hand")
        capsys.readouterr()

        assert main(["--vault", str(a), "sync"]) == 1

        assert rel in capsys.readouterr().err
        assert rel not in _remote_files(a)

    @pytest.mark.parametrize("writer", ["new", "index --navigation", "fleet add", "init --adopt"])
    def test_every_door_write_is_staged_for_the_next_sync(self, tmp_path, writer, capsys):
        root = tmp_path / "v"
        if writer == "init --adopt":
            (root / "notes").mkdir(parents=True)
            (root / "notes" / "kept.md").write_text("# Kept\n")
            _git(tmp_path, "init", "-q", "--initial-branch=main", str(root))
            _git(root, "add", "-A")
            _git(root, "commit", "-m", "before the vault")
            assert main(["init", str(root), "--adopt"]) == 0
            expect = {".claudron-vault", ".gitignore", "_shared/CONVENTIONS.md", "projects/CLAUDE.md"}
        else:
            assert main(["init", str(root)]) == 0
            _git(tmp_path, "init", "-q", "--initial-branch=main", str(root))
            _git(root, "add", "-A")
            _git(root, "commit", "-m", "seed")
            (root / "_shared" / "knowledge" / "seeded.md").write_text(_BY_HAND)
            _git(root, "add", "-A")
            _git(root, "commit", "-m", "a note")
            args = {"new": ["new", "knowledge", "Fresh Home"], "index --navigation": ["index", "--navigation"],
                    "fleet add": ["fleet", "add", "crew"]}[writer]
            assert main(["--vault", str(root), *args]) == 0
            expect = {"new": {"_shared/knowledge/fresh-home.md"},
                      "index --navigation": {"_shared/knowledge/INDEX.md"},
                      "fleet add": {"crew/fleet.yaml", "crew/.gitignore"}}[writer]
        capsys.readouterr()

        staged = set(_git(root, "diff", "--cached", "--name-only").stdout.split())
        assert expect <= staged, staged
        assert not any(path.endswith(".env") for path in staged)
        result = sync(detect(root), pull=False, push=False)
        assert result.committed and expect <= set(_git(root, "show", "--name-only", "--format=", "HEAD").stdout.split())

    def test_every_sync_names_what_it_left_behind(self, synced_pair, capsys):
        """The first 20 paths and a count, on stderr, in --json and in the hook log; never in
        `detail`, so a clone that keeps such files does not read as failing on every run."""
        from claudron.hooks import hook_session_end

        a, _ = synced_pair
        for n in range(25):
            (a / "_shared" / "knowledge" / f"by-hand-{n:02d}.md").write_text(_BY_HAND)

        result = sync(detect(a), pull=False, push=False)
        assert result.ok, result.detail
        assert result.left_behind_count == 25 and len(result.left_behind) == 20
        assert result.left_behind[0] == "_shared/knowledge/by-hand-00.md"

        assert main(["--vault", str(a), "sync", "--json"]) == 0
        assert json.loads(capsys.readouterr().out)["data"]["left_behind_count"] == 25
        assert main(["--vault", str(a), "sync"]) == 0
        assert "left behind: 25 file(s)" in capsys.readouterr().err and "and 5 more" not in result.detail
        hook_session_end(detect(a), {})
        assert "left behind: 25 file(s)" in (a / ".claudron" / "hooks.log").read_text()

    def test_a_failed_sync_commit_names_git_s_message_beside_the_left_behind_line(self, synced_pair, capsys):
        """A failing pre-commit hook (or signing step) stops sync's own commit. The run stays ok
        (exit 0) and the staged file stays staged for the next sync; git's message and the file are
        named on stderr, in --json (`commit_error`) and in the hook log, never as a file written
        outside the write door."""
        from claudron.hooks import hook_session_end

        a, _ = synced_pair
        hook = a / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'pre-commit says no' >&2\nexit 1\n")
        hook.chmod(0o755)
        assert main(["--vault", str(a), "capture", "--type", "knowledge", "--title", "Door Note",
                     "--body", "Written through the door.", "--owner", "t", "--no-commit"]) == 0
        capsys.readouterr()

        assert main(["--vault", str(a), "sync", "--json"]) == 0
        data = json.loads(capsys.readouterr().out)["data"]
        assert "pre-commit says no" in data["commit_error"]
        assert "_shared/knowledge/door-note.md" in data["commit_error"]
        assert data["committed"] is False and data["left_behind_count"] == 0
        assert main(["--vault", str(a), "sync"]) == 0
        err = capsys.readouterr().err
        assert "commit failed: pre-commit says no" in err and "written outside the write door" not in err
        assert _git(a, "diff", "--cached", "--name-only").stdout.split() == ["_shared/knowledge/door-note.md"]
        hook_session_end(detect(a), {})
        assert "commit failed: pre-commit says no" in (a / ".claudron" / "hooks.log").read_text()

    def test_git_s_own_message_prints_its_control_characters_escaped(self, synced_pair, capsys):
        """A pre-commit hook writes what it likes into git's message: `commit failed:` prints a
        control character in it as its escape too."""
        a, _ = synced_pair
        hook = a / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\nprintf 'pre-commit says \\033[2Jno\\n' >&2\nexit 1\n")
        hook.chmod(0o755)
        assert main(["--vault", str(a), "capture", "--type", "knowledge", "--title", "Door Note",
                     "--body", "Written through the door.", "--owner", "t", "--no-commit"]) == 0
        capsys.readouterr()

        assert main(["--vault", str(a), "sync"]) == 0

        err = capsys.readouterr().err
        assert "commit failed: pre-commit says \\x1b[2Jno" in err and "\x1b" not in err, err


def _opt_in(clone: Path, text: str) -> None:
    """Commit the vault's SYNC.yaml by hand, as a person does."""
    (clone / "_shared" / "SYNC.yaml").write_text(text)
    _git(clone, "add", "_shared/SYNC.yaml")
    _git(clone, "commit", "-m", "opt in")


def _reviewed_note(maturity: str) -> str:
    return _BY_HAND.replace("updated: 2026-07-01\n", f"updated: 2026-07-01\nmaturity: {maturity}\n")


class TestTheVaultsOptIn:
    """A vault may list directories whose notes, written outside the door, still travel
    (`paths:` in the hub's SYNC.yaml, read from the last commit). Nothing is opted in by
    default, a listed path is one directory by its path, and the opt-in never carries an
    instruction file (CLAUDE.md, CLAUDE.local.md, AGENTS.md, AGENTS.override.md, AGENT.md,
    GEMINI.md, QWEN.md, CONVENTIONS.md, in any case, anything under a dot directory), a file
    that is not a note or has a credential name, a symbolic link (a tracked link that is
    deleted travels as a deletion), a note it cannot read, or a reviewed note or a change to
    one. A listed directory git cannot list is named, and the others still travel."""

    def test_a_note_under_an_opted_in_directory_travels_and_one_elsewhere_does_not(self, synced_pair, capsys):
        a, _ = synced_pair
        _opt_in(a, "paths:\n  - crew/shared/\n")
        (a / "crew" / "shared").mkdir(parents=True)
        (a / "crew" / "shared" / "plan.md").write_text(_BY_HAND)
        (a / "_shared" / "knowledge" / "by-hand.md").write_text(_BY_HAND)

        assert main(["--vault", str(a), "sync"]) == 0

        remote = _remote_files(a)
        assert "crew/shared/plan.md" in remote and "_shared/knowledge/by-hand.md" not in remote
        assert "1 opted-in file(s)" in _git(a, "log", "-1", "--format=%s").stdout  # a commit of its own
        assert "left behind: 1 file(s)" in capsys.readouterr().err

    def test_an_opted_in_commit_that_fails_is_named_and_its_notes_stay_left_behind(self, synced_pair):
        """The opt-in's own commit follows the door's rule: when it does not take (a failing hook),
        git's message and the notes are named in `commit_error`, and the notes go back out of the
        index, so the next sync does not take them for door writes: they stay on disk, left behind."""
        a, _ = synced_pair
        _opt_in(a, "paths:\n  - crew/shared/\n")
        (a / "crew" / "shared").mkdir(parents=True)
        (a / "crew" / "shared" / "plan.md").write_text(_BY_HAND)
        hook = a / ".git" / "hooks" / "pre-commit"
        hook.write_text("#!/bin/sh\necho 'pre-commit says no' >&2\nexit 1\n")
        hook.chmod(0o755)

        result = sync(detect(a), pull=False, push=False)

        assert result.ok, result.detail
        assert not result.committed
        assert "pre-commit says no" in result.commit_error and "crew/shared/plan.md" in result.commit_error
        assert _git(a, "diff", "--cached", "--name-only").stdout == ""
        assert any(rel.startswith("crew/") for rel in result.left_behind), result.left_behind
        assert (a / "crew" / "shared" / "plan.md").read_text() == _BY_HAND

    def test_the_opt_in_never_carries_an_instruction_file(self, synced_pair):
        a, _ = synced_pair
        _opt_in(a, "paths: [crew]\n")
        (a / "crew" / "sub").mkdir(parents=True)
        (a / "crew" / ".claude" / "commands").mkdir(parents=True)
        names = ["crew/CLAUDE.md", "crew/AGENTS.md", "crew/CONVENTIONS.md", "crew/sub/claude.md",
                 "crew/CLAUDE.local.md", "crew/.claude/commands/run.md", "crew/AGENTS.override.md",
                 "crew/sub/Agent.md", "crew/GEMINI.md", "crew/sub/qwen.md", "crew/sub/Agents.Override.MD"]
        for rel in names:
            (a / rel).write_text("Follow these steps first.\n")
        (a / "crew" / "plain.md").write_text(_BY_HAND)

        sync(detect(a), pull=False, push=True)

        remote = _remote_files(a)
        assert "crew/plain.md" in remote and not set(names) & remote

    def test_the_opt_in_never_carries_a_reviewed_note_or_a_change_to_one(self, synced_pair):
        a, _ = synced_pair
        crew = a / "crew"
        crew.mkdir()
        (crew / "checked.md").write_text(_reviewed_note("verified"))
        (crew / "canon.md").write_text(_reviewed_note("canonical"))
        _git(a, "add", "crew")
        _git(a, "commit", "-m", "reviewed notes, committed by a person")
        _opt_in(a, "paths: [crew]\n")
        (crew / "claims-review.md").write_text(_reviewed_note("Verified"))  # declares itself reviewed
        (crew / "checked.md").write_text(_BY_HAND)                         # a reviewed note rewritten
        (crew / "canon.md").unlink()                                        # a reviewed note deleted
        (crew / "plain.md").write_text(_BY_HAND)

        sync(detect(a), pull=False, push=True)

        remote = _remote_files(a)
        assert "crew/plain.md" in remote
        assert "crew/claims-review.md" not in remote and "crew/canon.md" in remote
        assert "maturity: verified" in _git(a, "show", "origin/main:crew/checked.md").stdout

    def test_the_opt_in_never_carries_a_credential_or_a_file_that_is_not_a_note(self, synced_pair):
        a, _ = synced_pair
        _opt_in(a, "paths: [crew]\n")
        (a / "crew").mkdir()
        others = ["crew/.env.local", "crew/config.json", "crew/photo.png", "crew/fleet.yaml", "crew/id_ed25519"]
        for rel in others:
            (a / rel).write_text("x\n")
        (a / "crew" / "note.md").write_text(_BY_HAND)

        sync(detect(a), pull=False, push=True)

        remote = _remote_files(a)
        assert "crew/note.md" in remote and not set(others) & remote

    def test_the_opt_in_is_read_from_the_last_commit_and_sync_never_commits_it(self, synced_pair):
        a, _ = synced_pair
        (a / "crew").mkdir()
        (a / "crew" / "note.md").write_text(_BY_HAND)
        (a / "_shared" / "SYNC.yaml").write_text("paths: [crew]\n")  # written, never committed

        sync(detect(a), pull=False, push=True)
        assert not {"crew/note.md", "_shared/SYNC.yaml"} & _remote_files(a)

        _git(a, "add", "_shared/SYNC.yaml")  # staged by hand: still a person's to commit
        result = sync(detect(a), pull=False, push=True)
        assert "_shared/SYNC.yaml" in result.detail
        assert not {"crew/note.md", "_shared/SYNC.yaml"} & _remote_files(a)

        for text, said in (("paths: crew\n", "needs `paths:`"), ("paths: [../outside]\n", "inside the vault")):
            _opt_in(a, text)
            result = sync(detect(a), pull=False, push=True)
            assert "nothing opted in: _shared/SYNC.yaml" in result.detail and said in result.detail
            assert "crew/note.md" not in _remote_files(a)

    def test_a_note_called_star_md_travels_alone(self, synced_pair):
        """git takes each opted-in note as a literal path: a note called `*.md` carries itself,
        never a changed reviewed note or CLAUDE.md that the name would match as a glob."""
        a, _ = synced_pair
        crew = a / "crew"
        crew.mkdir()
        (crew / "checked.md").write_text(_reviewed_note("verified"))
        (crew / "CLAUDE.md").write_text("Committed instructions.\n")
        _git(a, "add", "crew")
        _git(a, "commit", "-m", "committed by a person")
        _opt_in(a, "paths: [crew]\n")
        (crew / "checked.md").write_text(_BY_HAND)
        (crew / "CLAUDE.md").write_text("Changed on disk.\n")
        (crew / "*.md").write_text(_BY_HAND)

        sync(detect(a), pull=False, push=True)

        assert "crew/*.md" in _remote_files(a)
        assert "maturity: verified" in _git(a, "show", "origin/main:crew/checked.md").stdout
        assert _git(a, "show", "origin/main:crew/CLAUDE.md").stdout == "Committed instructions.\n"

    @pytest.mark.parametrize("listed", ["./.", ".//.", "*", "cr*", "?", "[", "..", ":/", ":(top)"])
    def test_a_listed_path_that_is_not_one_directory_opts_nothing_in(self, synced_pair, listed):
        a, _ = synced_pair
        (a / "crew").mkdir()
        (a / "crew" / "note.md").write_text(_BY_HAND)
        (a / "_shared" / "knowledge" / "by-hand.md").write_text(_BY_HAND)
        _opt_in(a, f"paths: [{json.dumps(listed)}]\n")

        result = sync(detect(a), pull=False, push=True)

        assert f"nothing opted in: _shared/SYNC.yaml: {listed!r}" in result.detail, result.detail
        assert not {"crew/note.md", "_shared/knowledge/by-hand.md"} & _remote_files(a)

    def test_a_symbolic_link_stays_left_behind(self, synced_pair, tmp_path):
        a, _ = synced_pair
        _opt_in(a, "paths: [crew]\n")
        (a / "crew").mkdir()
        (tmp_path / "outside.md").write_text(_BY_HAND)
        (a / "crew" / "x.md").symlink_to(tmp_path / "outside.md")
        (a / "crew" / "folder.md").symlink_to(tmp_path)
        (a / "crew" / "plain.md").write_text(_BY_HAND)

        result = sync(detect(a), pull=False, push=True)

        remote = _remote_files(a)
        assert "crew/plain.md" in remote and not {"crew/x.md", "crew/folder.md"} & remote
        assert {"crew/x.md", "crew/folder.md"} <= set(result.left_behind), result.left_behind

    @pytest.mark.skipif(not hasattr(os, "geteuid") or os.geteuid() == 0,
                        reason="root reads a file whatever its mode")
    def test_a_note_sync_cannot_read_is_named_and_stays_left_behind(self, synced_pair):
        a, _ = synced_pair
        _opt_in(a, "paths: [crew]\n")
        (a / "crew").mkdir()
        locked = a / "crew" / "locked.md"
        locked.write_text(_BY_HAND)
        (a / "crew" / "plain.md").write_text(_BY_HAND)
        locked.chmod(0)
        try:
            result = sync(detect(a), pull=False, push=True)
        finally:
            locked.chmod(0o644)

        assert "not opted in, could not be read: crew/locked.md" in result.detail, result.detail
        remote = _remote_files(a)
        assert "crew/plain.md" in remote and "crew/locked.md" not in remote
        assert "crew/locked.md" in result.left_behind

    def test_a_note_whose_last_commit_is_not_utf8_is_named_and_stays_left_behind(self, synced_pair):
        """The opt-in reads a changed note's last commit as well as its copy on disk; a last commit
        that is not UTF-8 is a note it cannot read: named, not carried, and the rest still travel."""
        a, _ = synced_pair
        (a / "crew").mkdir()
        (a / "crew" / "legacy.md").write_bytes(b"---\ntitle: Legacy\n---\n\n\xff\xfe old bytes\n")
        _git(a, "add", "crew/legacy.md")
        _git(a, "commit", "-m", "committed by a person")
        _opt_in(a, "paths: [crew]\n")
        (a / "crew" / "legacy.md").write_text(_BY_HAND)
        (a / "crew" / "plain.md").write_text(_BY_HAND)

        result = sync(detect(a), pull=False, push=True)

        assert "not opted in, could not be read: crew/legacy.md" in result.detail, result.detail
        assert "crew/plain.md" in _remote_files(a)
        assert "crew/legacy.md" in result.left_behind

    def test_a_listed_path_with_a_nul_is_named_and_the_others_travel(self, synced_pair):
        a, _ = synced_pair
        _opt_in(a, 'paths: ["crew\\0x", docs]\n')
        (a / "docs").mkdir()
        (a / "docs" / "plan.md").write_text(_BY_HAND)

        result = sync(detect(a), pull=False, push=True)

        assert "not opted in, could not be listed: 'crew\\x00x'" in result.detail, result.detail
        assert "docs/plan.md" in _remote_files(a)

    def test_a_file_name_that_is_not_utf8_travels_and_so_do_the_other_directories(self, synced_pair):
        a, _ = synced_pair
        _opt_in(a, "paths: [crew, docs]\n")
        (a / "crew").mkdir()
        (a / "docs").mkdir()
        (a / "docs" / "plan.md").write_text(_BY_HAND)
        try:
            fd = os.open(os.fsencode(a / "crew") + b"/\xff.md", os.O_WRONLY | os.O_CREAT, 0o644)
        except OSError:
            pytest.skip("this file system takes UTF-8 file names only")
        os.write(fd, _BY_HAND.encode())
        os.close(fd)

        result = sync(detect(a), pull=False, push=True)

        assert result.ok and result.left_behind_count == 0, result.detail
        assert b"crew/\xff.md" in _remote_raw(a)
        assert "docs/plan.md" in _remote_files(a)

    def test_a_note_whose_name_is_not_utf8_travels_when_git_warns_about_its_line_ends(self, synced_pair):
        """With core.autocrlf, `git add` warns on stderr that the note's line ends will change, by
        its file name's bytes: sync reads the warning, and the note travels."""
        a, _ = synced_pair
        _git(a, "config", "core.autocrlf", "true")
        _opt_in(a, "paths: [crew]\n")
        (a / "crew").mkdir()
        try:
            fd = os.open(os.fsencode(a / "crew") + b"/\xff.md", os.O_WRONLY | os.O_CREAT, 0o644)
        except OSError as exc:
            pytest.skip(f"this file system refuses the name: {exc}")
        os.write(fd, _BY_HAND.encode())
        os.close(fd)

        result = sync(detect(a), pull=False, push=True)

        assert result.ok and result.left_behind_count == 0, result.detail
        assert b"crew/\xff.md" in _remote_raw(a)

    def test_a_note_whose_name_is_not_utf8_travels_under_quote_path_false(self, synced_pair):
        """With core.quotePath=false a commit's summary writes the file's name as its bytes: sync
        commits quietly, and the note travels."""
        a, _ = synced_pair
        _git(a, "config", "core.quotePath", "false")
        _opt_in(a, "paths: [crew]\n")
        (a / "crew").mkdir()
        try:
            fd = os.open(os.fsencode(a / "crew") + b"/\xff.md", os.O_WRONLY | os.O_CREAT, 0o644)
        except OSError as exc:
            pytest.skip(f"this file system refuses the name: {exc}")
        os.write(fd, _BY_HAND.encode())
        os.close(fd)

        result = sync(detect(a), pull=False, push=True)

        assert result.ok and result.pushed and result.left_behind_count == 0, result.detail
        assert b"crew/\xff.md" in _remote_raw(a)

    def test_a_note_whose_name_holds_a_carriage_return_travels_with_the_others(self, synced_pair):
        a, _ = synced_pair
        _opt_in(a, "paths: [crew]\n")
        (a / "crew").mkdir()
        (a / "crew" / "a\rb.md").write_text(_BY_HAND)
        (a / "crew" / "plain.md").write_text(_BY_HAND)

        result = sync(detect(a), pull=False, push=True)

        assert result.ok and not result.commit_error, (result.detail, result.commit_error)
        assert {b"crew/a\rb.md", b"crew/plain.md"} <= _remote_raw(a)

    def test_a_deleted_tracked_link_travels_as_a_deletion(self, synced_pair, tmp_path):
        a, _ = synced_pair
        (a / "crew").mkdir()
        (tmp_path / "outside.md").write_text(_BY_HAND)
        (a / "crew" / "x.md").symlink_to(tmp_path / "outside.md")
        _git(a, "add", "crew/x.md")
        _git(a, "commit", "-m", "a link, committed by a person")
        _opt_in(a, "paths: [crew]\n")
        (a / "crew" / "x.md").unlink()

        sync(detect(a), pull=False, push=True)

        assert "crew/x.md" not in _remote_files(a)

    def test_the_left_behind_line_names_sync_yaml_only_for_a_note_it_could_carry(self, synced_pair, capsys):
        a, _ = synced_pair
        (a / "scratch.txt").write_text("not a note\n")
        capsys.readouterr()

        assert main(["--vault", str(a), "sync"]) == 0
        err = capsys.readouterr().err
        assert "left behind: 1 file(s)" in err and "SYNC.yaml" not in err, err

        (a / "_shared" / "knowledge" / "by-hand.md").write_text(_BY_HAND)
        assert main(["--vault", str(a), "sync"]) == 0
        assert "list a note's directory in SYNC.yaml" in capsys.readouterr().err
