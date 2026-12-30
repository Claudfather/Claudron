"""Tests for the hook pack + `claudron hooks install` (E2 PR3)."""

from __future__ import annotations

import io
import json
import os
import shlex
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest

from claudron import cli as cli_mod
from claudron import sync as sync_mod
from claudron.cli import VAULT_ENV_VARS, main
from claudron.hooks import (
    HOOK_EVENTS,
    SESSION_END_PUSH_TIMEOUT,
    CODEX_SESSION_END_PUSH_TIMEOUT,
    CODEX_SESSION_END_HOST_TIMEOUT,
    CODEX_SESSION_END_WORK_TIMEOUT,
    CLAUDE_SESSION_END_HOST_TIMEOUT,
    SESSION_START_PULL_TIMEOUT,
    settings_snippet,
)
from claudron import hooks as hooks_mod
from claudron.tests.doc_parity import (
    CLI_CONTRACT,
    code_values,
    doc_table,
    fenced_block,
    section,
)

PROTOCOL = "Session-loop protocol"


@pytest.fixture
def fake_home(tmp_path: Path, monkeypatch):
    """An isolated HOME so a test can materialize a plugin install tree
    without touching the developer's real one.

    The engine no longer reads `~/.claude/plugins` — the F1 shim that did is
    gone — but the end-state test still builds that tree here to prove the
    engine ignores it, and isolation keeps the mkdir out of the real home.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: home))
    return home


class TestSessionStartHook:
    @pytest.mark.parametrize("prefix", ["", "## Updated delivery instructions\n\n"])
    def test_reviewed_correction_reaches_fresh_and_resumed_sessions(self, empty_vault, monkeypatch, capsys, prefix):
        monkeypatch.setattr(hooks_mod.tempfile, "gettempdir", lambda: str(empty_vault.parent))
        monkeypatch.setenv("CLAUDRON_RECALL_PROJECT", "gallery")
        (empty_vault / "projects/gallery").mkdir(parents=True)
        args = ["--vault", str(empty_vault), "--agent-cli", "codex"]

        def start(event, sid="returning"):
            payload = json.dumps({"source": event, "session_id": sid})
            monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
            assert main([*args, "hook", "session-start"]) == 0
            return capsys.readouterr().out

        assert main([*args, "capture", "--project", "gallery", "--type", "knowledge",
                     "--title", "Deliveries", "--body", "East entrance.", "--owner", "fixture",
                     "--no-commit", "--json"]) == 0
        path = Path(json.loads(capsys.readouterr().out)["data"]["path"])
        rel = str(path.relative_to(empty_vault))
        assert "East entrance" not in start("startup")
        assert main([*args, "promote", rel, "--to", "verified", "--by", "reviewer"]) == 0
        capsys.readouterr()
        assert "East entrance" in start("resume")
        assert start("resume") == ""

        assert main([*args, "capture", "--update", rel, "--asserted-by", "user",
                     "--body", prefix + "Correction: west entrance.", "--no-commit"]) == 0
        capsys.readouterr()
        changed = start("resume")
        assert "west entrance" in changed and "East entrance" not in changed
        assert start("resume") == ""
        assert start("startup", "fresh") == changed

        path.write_text(path.read_text().replace("status: current", "status: stale"))
        warning = start("resume")
        assert "stale" in warning and rel in warning and "entrance" not in warning
        assert start("resume") == ""

    @pytest.mark.parametrize("agent_cli", ["claude", "codex"])
    @pytest.mark.parametrize("source", ["resume", "fork"])
    def test_restored_context_delivers_only_first_or_changed_brief(
        self, vault_dir, monkeypatch, capsys, source, agent_cli
    ):
        monkeypatch.setattr(hooks_mod.tempfile, "gettempdir", lambda: str(vault_dir.parent))
        conventions = vault_dir / "_shared/CONVENTIONS.md"

        def note(message):
            conventions.write_text(f"---\nmaturity: verified\n---\n\n{message}\n")
            return f"## Vault conventions\n\n{message}\n"

        def start(event, sid="sample", cli=agent_cli):
            payload = json.dumps({"source": event, "session_id": sid})
            monkeypatch.setattr(sys, "stdin", io.StringIO(payload))
            assert main(["--vault", str(vault_dir), "--agent-cli", cli, "hook", "session-start"]) == 0
            return capsys.readouterr().out

        original = note("First brief.")
        assert start(source) == original  # first hook invocation can be a resume
        assert start(source) == ""
        log = vault_dir / ".claudron/sessions/sample/ops.jsonl"
        assert len([e for e in log.read_text().splitlines() if json.loads(e)["kind"] == "recall.served"]) == 1

        updated = note("Changed brief.")
        assert start(source) == updated
        assert start(source) == ""
        note("First brief.")
        assert start(source) == original  # reverted since the last emission
        conventions.unlink()
        assert start(source) == ""
        note("First brief.")
        assert start(source) == original  # returned after an empty recall
        assert start("clear") == start("startup") == original
        assert start("compact").startswith(original)
        assert start(source) == ""
        assert start(source, sid="another-thread") == original
        other_cli = "codex" if agent_cli == "claude" else "claude"
        assert start(source, cli=other_cli) == original
        assert start(source, sid="../invalid") == start(source, sid=None) == original

    def test_overlapping_resumes_deliver_once(self, vault_dir, tmp_path, monkeypatch):
        pytest.importorskip("fcntl")
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier
        from time import sleep

        from claudron.vault import detect

        vault = detect(vault_dir)
        rendered = Barrier(2)
        emitted = []

        def render(_):
            rendered.wait(timeout=3)
            return "Fixture brief."

        def slow_stdout(brief, *, flush):
            emitted.append(brief)
            sleep(0.1)  # keep delivery in flight while the other resume compares

        monkeypatch.setattr(hooks_mod, "render_brief", render)
        monkeypatch.setattr(hooks_mod, "print", slow_stdout, raising=False)
        monkeypatch.setattr(hooks_mod.tempfile, "gettempdir", lambda: str(tmp_path))
        payload = {"source": "resume", "session_id": "sample"}
        with ThreadPoolExecutor(max_workers=2) as pool:
            calls = [pool.submit(hooks_mod.hook_session_start, vault, payload) for _ in range(2)]
            assert [call.result(timeout=5) for call in calls] == [0, 0]
        assert emitted == ["Fixture brief."]
        log = vault_dir / ".claudron/sessions/sample/ops.jsonl"
        assert [json.loads(line)["kind"] for line in log.read_text().splitlines()] == ["recall.served"]

    def test_contended_receipt_still_delivers(self, vault_dir, tmp_path, monkeypatch, capsys):
        fcntl = pytest.importorskip("fcntl")
        from concurrent.futures import ThreadPoolExecutor

        from claudron.vault import detect

        vault = detect(vault_dir)
        monkeypatch.setattr(hooks_mod.tempfile, "gettempdir", lambda: str(tmp_path))
        monkeypatch.setattr(hooks_mod, "render_brief", lambda _: "Fixture brief.")
        payload = {"source": "resume", "session_id": "sample"}
        assert hooks_mod.hook_session_start(vault, payload) == 0
        assert capsys.readouterr().out == "Fixture brief.\n"
        receipt, = tmp_path.glob("claudron-briefs*/*")
        with ThreadPoolExecutor(max_workers=1) as pool:
            with receipt.open("r+b") as holder:
                fcntl.flock(holder.fileno(), fcntl.LOCK_EX)
                assert pool.submit(hooks_mod.hook_session_start, vault, payload).result(timeout=2) == 0
        assert capsys.readouterr().out == "Fixture brief.\n"

    def test_unusable_receipt_permits_delivery(self, vault_dir, tmp_path, monkeypatch, capsys):
        from claudron.vault import detect

        vault = detect(vault_dir)
        monkeypatch.setattr(hooks_mod, "render_brief", lambda _: "Fixture brief.")
        monkeypatch.setattr(hooks_mod.tempfile, "gettempdir", lambda: str(tmp_path))
        restored = {"source": "resume", "session_id": "sample"}
        assert hooks_mod.hook_session_start(vault, restored) == 0
        assert capsys.readouterr().out == "Fixture brief.\n"
        receipt, = tmp_path.glob("claudron-briefs*/*")
        assert len(receipt.read_bytes()) == 64
        receipt.write_bytes(b"damaged receipt")
        assert hooks_mod.hook_session_start(vault, restored) == 0
        assert capsys.readouterr().out == "Fixture brief.\n"
        receipt.unlink()
        receipt.mkdir()  # unusable for either reading or replacement
        assert hooks_mod.hook_session_start(vault, restored) == 0
        assert capsys.readouterr().out == "Fixture brief.\n"

    def test_contended_start_serves_local_notes_with_a_cold_index(self, vault_dir, tmp_path):
        pytest.importorskip("fcntl")
        from claudron.locking import vault_write_lock
        from claudron.vault import detect

        _hgit(vault_dir, "init", "-q")
        project = tmp_path / "sample-project"
        project.mkdir()
        (vault_dir / "_shared/knowledge/sample.md").write_text(
            "---\ntitle: sample-project\nmaturity: verified\n---\n\nLocal finding.\n"
        )
        command = [sys.executable, "-m", "claudron.cli", "--vault", str(vault_dir), "hook", "session-start"]
        with vault_write_lock(detect(vault_dir)):
            run = subprocess.run(command, input='{"source":"startup"}', cwd=project, text=True,
                                 capture_output=True, timeout=SESSION_START_PULL_TIMEOUT + 2)
            assert run.returncode == 0 and not run.stderr
            assert "Local finding." in run.stdout
            assert not (vault_dir / ".claudron/index.json").exists()
        assert "lock" in (vault_dir / ".claudron/hooks.log").read_text().lower()

    def test_contended_prune_uses_live_index_rows(self, vault_dir, monkeypatch):
        fcntl = pytest.importorskip("fcntl")
        from claudron import knowledge
        from claudron.locking import limit_lock_wait
        from claudron.vault import detect

        vault = detect(vault_dir)
        note = vault.shared / "knowledge" / "removed.md"
        note.write_text("# Temporary note")
        knowledge.build_index(vault)
        note.unlink()
        index = vault.root / ".claudron/index.json"
        before = index.read_bytes()

        def unexpected_walk(*args):
            pytest.fail("a fresh index with a missing note should not be rebuilt")

        monkeypatch.setattr(knowledge, "_index_from_tree", unexpected_walk)
        with (vault.root / ".claudron/write.lock").open("r+") as holder:
            fcntl.flock(holder, fcntl.LOCK_EX)
            with limit_lock_wait(0):
                rows = knowledge.ensure_index(vault)["entries"]
        assert rows and all(row["path"] != "_shared/knowledge/removed.md" for row in rows)
        assert index.read_bytes() == before

    def test_emits_brief_on_stdout(self, vault_dir: Path, capsys, monkeypatch):
        (vault_dir / "_shared" / "CONVENTIONS.md").write_text(
            "---\nmaturity: verified\n---\n\n# Conventions\n\n- Supersede, never delete.\n"
        )
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        rc = main(["--vault", str(vault_dir), "hook", "session-start"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "Supersede, never delete." in out

    def test_fail_open_no_vault(
        self, tmp_path: Path, capsys, monkeypatch, no_vault_env
    ):
        """THE hook contract: a broken environment must never break a
        session start — exit 0, empty stdout, error logged."""
        nowhere = tmp_path / "not-a-vault"
        nowhere.mkdir()
        monkeypatch.chdir(nowhere)
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        rc = main(["hook", "session-start"])
        assert rc == 0
        assert capsys.readouterr().out == ""

    def test_fail_open_logs_errors(self, vault_dir: Path, capsys, monkeypatch):
        """Errors land in .claudron/hooks.log, never in the session."""
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        # A vault that is not a git repo: the pull fails, recall still serves,
        # and the failure is logged — fail-open all the way down.
        rc = main(["--vault", str(vault_dir), "hook", "session-start"])
        assert rc == 0
        log = vault_dir / ".claudron" / "hooks.log"
        assert log.is_file()
        text = log.read_text().lower()
        # Pins the BEHAVIOUR (a skipped pull is logged with its reason), not the
        # verb. This asserted `"sync" in text` and broke when SessionStart moved
        # from `sync(pull=True)` to `pull_ff_only` (#156) — the word was
        # incidental to what the test is for, and keeping it would have forced
        # the log line to keep saying "sync" about a door that no longer syncs.
        assert "session-start" in text, text
        assert "skipped" in text and "not a git repository" in text, text


class TestTheHookLog:
    def test_an_entry_is_one_line(self, vault_dir: Path):
        """A control character in an entry (an LF in a file name, or in git's own message) is
        written as its escape, so each entry is one line of the log."""
        from claudron.vault import detect

        hooks_mod._log(detect(vault_dir), "session-end", "sync --push degraded: one\ntwo\r\x1b[2J")

        log = (vault_dir / ".claudron" / "hooks.log").read_bytes()
        assert log.count(b"\n") == 1 and log.endswith(b" [session-end] sync --push degraded: "
                                                       b"one\\ntwo\\r\\x1b[2J\n"), log


class TestPreCompactHook:
    """The retained ownership identity must never block or inject context."""

    @pytest.mark.parametrize("trigger", ["manual", "auto"])
    def test_registered_claim_does_not_inject(self, vault_dir, monkeypatch, capsys, trigger):
        monkeypatch.setattr("sys.stdin", io.StringIO(json.dumps({"session_id": "s", "trigger": trigger})))
        assert main(["--vault", str(vault_dir), "hook", "pre-compact"]) == 0
        assert capsys.readouterr().out == ""

    def test_fail_open_without_vault(self, tmp_path, monkeypatch, capsys, no_vault_env):
        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        assert main(["hook", "pre-compact"]) == 0
        assert capsys.readouterr().out == ""


class TestSessionEndHook:
    @pytest.mark.parametrize("ignore_term", [False, True])
    def test_timeout_stops_git_filter_and_allows_immediate_retry(self, hook_pair, ignore_term):
        fcntl = pytest.importorskip("fcntl")
        from claudron.vault import detect

        root, _ = hook_pair
        (root / "_shared/SYNC.yaml").write_text("paths: [crew]\n")
        (root / ".gitattributes").write_text("crew/*.md filter=slow\n")
        _hgit(root, "add", "_shared/SYNC.yaml", ".gitattributes")
        _hgit(root, "commit", "-qm", "Enable opt-in")
        (root / "crew").mkdir()
        (root / "crew/pending.md").write_text("pending\n")
        script = root / ".git/slow-clean.py"
        script.write_text("import fcntl, signal, time\n"
                          f"signal.signal(signal.SIGTERM, signal.{'SIG_IGN' if ignore_term else 'SIG_DFL'})\n"
                          "with open('.git/filter-active', 'w') as marker:\n"
                          "    fcntl.flock(marker, fcntl.LOCK_EX)\n"
                          "    time.sleep(10)\n")
        _hgit(root, "config", "filter.slow.clean", shlex.join([sys.executable, str(script)]))
        _hgit(root, "config", "filter.slow.required", "true")

        # Start the hook deadline at the real git add so a busy host reliably
        # exercises timeout while Git owns index.lock and its filter is running.
        with pytest.raises(sync_mod.SyncTimeout), sync_mod.limit_sync_time(2.0):
            sync_mod.run_git(root, "add", "--", "crew/pending.md")
        with (root / ".git/filter-active").open() as marker:
            fcntl.flock(marker, fcntl.LOCK_EX | fcntl.LOCK_NB)
        assert not (root / ".git/index.lock").exists()

        _hgit(root, "config", "filter.slow.clean", "cat")
        retry = sync_mod.sync(detect(root), pull=False, push=True)
        assert retry.ok and retry.committed and retry.pushed, retry
        assert _hgit(root, "show", "origin/main:crew/pending.md").stdout == "pending\n"

    def test_revoked_opt_in_stays_unpublished_after_deadline(self, hook_pair, monkeypatch):
        from claudron.vault import detect

        root, _ = hook_pair
        policy = root / "_shared/SYNC.yaml"
        policy.write_text("paths: [crew]\n")
        (root / "crew").mkdir()
        (root / "crew/changed.md").write_text("before\n")
        (root / "crew/deleted.md").write_text("retained\n")
        _hgit(root, "add", "_shared/SYNC.yaml", "crew")
        _hgit(root, "commit", "-qm", "Enable opt-in")
        (root / "crew/changed.md").write_text("after\n")
        (root / "crew/deleted.md").unlink()
        (root / "crew/new.md").write_text("new\n")
        other = "_shared/knowledge/staged.md"
        (root / other).write_text("ordinary staged note\n")
        elapsed = 0.0
        real_git = sync_mod.run_git

        def expire_after_add(root, *args, **kwargs):
            nonlocal elapsed
            result = real_git(root, *args, **kwargs)
            if args[0] == "add" and "crew/new.md" in args:
                _hgit(root, "add", other)  # an independent index entry
                elapsed = CODEX_SESSION_END_WORK_TIMEOUT
            return result

        with monkeypatch.context() as patch:
            patch.setattr(time, "monotonic", lambda: elapsed)
            patch.setattr(sync_mod, "run_git", expire_after_add)
            assert hooks_mod.hook_session_end(detect(root), {}, agent_cli="codex") == 0
        assert elapsed == CODEX_SESSION_END_WORK_TIMEOUT
        policy.write_text("paths: []\n")
        _hgit(root, "commit", "-qm", "Revoke opt-in", "--", "_shared/SYNC.yaml")

        retry = sync_mod.sync(detect(root), pull=False, push=True)
        assert retry.ok and retry.committed and retry.pushed, retry
        names = _hgit(root, "ls-tree", "-r", "--name-only", "origin/main").stdout.splitlines()
        assert "crew/new.md" not in names and "crew/deleted.md" in names
        assert _hgit(root, "show", "origin/main:crew/changed.md").stdout == "before\n"
        assert _hgit(root, "show", f"origin/main:{other}").stdout == "ordinary staged note\n"
        assert (root / "crew/new.md").read_text() == "new\n"

    @pytest.mark.parametrize("old_name,new_name,link", [
        ("crew/file.md", "crew/file.md/AGENTS.md", False),
        ("crew/file.txt", "crew/file.txt/new.md", False),
        ("crew/folder.md/AGENTS.md", "crew/folder.md", False),
        ("crew/folder.txt/old.md", "crew/folder.txt", False),
        ("crew/link/old.md", "crew/link", True),
    ])
    def test_opt_in_leaves_file_directory_transitions_to_git(
            self, hook_pair, old_name, new_name, link, monkeypatch):
        from claudron.vault import detect

        root, _ = hook_pair
        policy = root / "_shared/SYNC.yaml"
        policy.write_text("paths: [crew]\n")
        old, new = root / old_name, root / new_name
        old.parent.mkdir(parents=True)
        old.write_text("keep the committed version\n")
        _hgit(root, "add", "_shared/SYNC.yaml", old_name)
        _hgit(root, "commit", "-qm", "Seed transition")
        old.unlink()
        if old.parent == new:
            old.parent.rmdir()
        new.parent.mkdir(exist_ok=True)
        if link:
            new.symlink_to(root / "_shared", target_is_directory=True)
        else:
            new.write_text("replacement\n")
        (root / "crew/ordinary.md").write_text("opted in\n")
        staged = "_shared/knowledge/staged.md"
        (root / staged).write_text("explicitly staged\n")
        _hgit(root, "add", staged)

        # Expire immediately after registration, when Git may already have
        # evicted an index entry at the other side of a file/directory change.
        elapsed = 0.0
        real_git = sync_mod.run_git

        def expire_after_add(root, *args, **kwargs):
            nonlocal elapsed
            result = real_git(root, *args, **kwargs)
            if args[0] == "add" and "crew/ordinary.md" in args:
                elapsed = CODEX_SESSION_END_WORK_TIMEOUT
            return result

        with monkeypatch.context() as patch:
            patch.setattr(time, "monotonic", lambda: elapsed)
            patch.setattr(sync_mod, "run_git", expire_after_add)
            assert hooks_mod.hook_session_end(detect(root), {}, agent_cli="codex") == 0
        assert elapsed == CODEX_SESSION_END_WORK_TIMEOUT
        assert _hgit(root, "diff", "--cached", "--name-only").stdout == ""

        # Keep the opt-in enabled on the first retry. Only the independent note
        # travels. After revocation a further sync must preserve the old tree.
        result = sync_mod.sync(detect(root), pull=False, push=True)
        assert result.ok and result.pushed, result
        assert old_name in result.left_behind
        assert _hgit(root, "show", "origin/main:crew/ordinary.md").stdout == "opted in\n"
        assert _hgit(root, "show", f"origin/main:{staged}").stdout == "explicitly staged\n"
        policy.write_text("paths: []\n")
        _hgit(root, "commit", "-qm", "Revoke opt-in", "--", "_shared/SYNC.yaml")
        assert sync_mod.sync(detect(root), pull=False, push=True).ok
        assert _hgit(root, "show", f"origin/main:{old_name}").stdout == "keep the committed version\n"
        if link:
            assert new.is_symlink()
        else:
            assert new.read_text() == "replacement\n"

    @pytest.mark.parametrize("old_is_file", [True, False])
    def test_opt_in_respects_checkout_spelling_of_transition(self, hook_pair, old_is_file):
        from claudron.vault import detect

        root, _ = hook_pair
        (root / "_shared/SYNC.yaml").write_text("paths: [crew]\n")
        tracked = root / "crew/Café.md"
        alternate = root / "crew/cafe\u0301.MD"
        old = tracked if old_is_file else tracked / "old.md"
        new = alternate / "new.md" if old_is_file else alternate
        old.parent.mkdir(parents=True)
        old.write_text("original\n")
        _hgit(root, "add", "_shared/SYNC.yaml", "crew")
        _hgit(root, "commit", "-qm", "Track original spelling")
        equivalent = alternate.exists()
        old.unlink()
        if not old_is_file:
            tracked.rmdir()
        new.parent.mkdir(exist_ok=True)
        new.write_text("replacement\n")
        (root / "crew/ordinary.md").write_text("independent\n")

        result = sync_mod.sync(detect(root), pull=False, push=True)
        assert result.ok and result.pushed, result
        fresh = root.parent / "fresh"
        _hgit(root.parent, "clone", str(root.parent / "remote.git"), str(fresh))
        assert _hgit(fresh, "status", "--porcelain").stdout == ""
        assert (fresh / "crew/ordinary.md").read_text() == "independent\n"
        expected = old if equivalent else new
        assert (fresh / expected.relative_to(root)).read_text() == (
            "original\n" if equivalent else "replacement\n")

    def test_git_steps_spend_one_session_end_budget(self, vault_dir, monkeypatch, capsys):
        _hgit(vault_dir, "init", "-q")
        elapsed = 0.0
        calls = []

        def timed_run(argv, **kwargs):
            nonlocal elapsed
            # Each synthetic Git call needs one second. Only its caller's
            # timeout can stop it early.
            timeout = kwargs.get("timeout")
            calls.append(timeout)
            if timeout is not None and timeout < 1:
                elapsed += timeout
                raise subprocess.TimeoutExpired(argv, timeout)
            elapsed += 1
            return subprocess.CompletedProcess(argv, 0, b".git\n", b"")  # rev-parse --git-dir

        monkeypatch.setattr(time, "monotonic", lambda: elapsed)
        monkeypatch.setattr(sync_mod, "_run_command", timed_run)
        monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"sample","reason":"other"}'))
        assert main(["--vault", str(vault_dir), "--agent-cli", "codex", "hook", "session-end"]) == 0
        assert elapsed == CODEX_SESSION_END_WORK_TIMEOUT
        assert calls == [1.5, 0.5]
        captured = capsys.readouterr()
        assert captured.out == captured.err == ""
        assert "deadline" in (vault_dir / ".claudron/hooks.log").read_text()

    def test_session_end_returns_while_another_writer_holds_lock(self, vault_dir):
        pytest.importorskip("fcntl")
        from claudron.locking import vault_write_lock
        from claudron.vault import detect

        _hgit(vault_dir, "init", "-q")
        cmd = [sys.executable, "-m", "claudron.cli", "--vault", str(vault_dir),
               "--agent-cli", "codex", "hook", "session-end"]
        with vault_write_lock(detect(vault_dir)):
            run = subprocess.run(cmd, text=True, input='{"reason":"other"}',
                                 capture_output=True, timeout=CODEX_SESSION_END_HOST_TIMEOUT)
            assert run.returncode == 0 and run.stdout == run.stderr == ""
        assert "lock" in (vault_dir / ".claudron/hooks.log").read_text().lower()

    def test_installed_session_end_allows_its_push_budget(self, vault_dir, capsys):
        assert main(["--vault", str(vault_dir), "hooks", "install"]) == 0
        settings = json.loads(capsys.readouterr().out)
        entry = settings["hooks"]["SessionEnd"][0]["hooks"][0]
        assert entry["timeout"] == CLAUDE_SESSION_END_HOST_TIMEOUT

    def test_pushes_fail_open(self, vault_dir: Path, capsys, monkeypatch):
        """Non-git vault: push fails, hook still exits 0 (fail open)."""
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        rc = main(["--vault", str(vault_dir), "hook", "session-end"])
        assert rc == 0


class TestGauntletPins:
    def test_conflicted_conventions_not_injected(self, vault_dir: Path, capsys):
        """Gauntlet (altitude 1a): CONVENTIONS.md bypasses the tier walker,
        so a conflicted one would inject raw markers into EVERY brief —
        recall must quarantine it explicitly."""
        (vault_dir / "_shared" / "CONVENTIONS.md").write_text(
            "# Conventions\n\n<<<<<<< HEAD\nA's rules.\n=======\n"
            "B's rules.\n>>>>>>> origin/main\n"
        )
        rc = main(["--vault", str(vault_dir), "recall", "--query", "auth"])
        assert rc == 0
        out = capsys.readouterr().out
        assert "<<<<<<<" not in out and "Vault conventions" not in out

    def test_run_hook_is_the_failopen_boundary(self, vault_dir: Path, capsys, monkeypatch):
        """Gauntlet (altitude 2): exception classes the inner guards never
        anticipated still exit 0 with clean stdout."""
        import claudron.hooks as hooks_mod

        def _boom(vault, payload, **kwargs):
            raise PermissionError("git exists but is not executable")

        monkeypatch.setitem(hooks_mod._HOOK_HANDLERS, "session-start", _boom)
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        rc = main(["--vault", str(vault_dir), "hook", "session-start"])
        assert rc == 0
        assert capsys.readouterr().out == ""
        assert "failed open" in (vault_dir / ".claudron" / "hooks.log").read_text()

    def test_moved_executable_replaces_not_duplicates(self, vault_dir: Path, tmp_path, capsys, monkeypatch):
        """Gauntlet (altitude 3): a venv move must replace the stale entry,
        not append a second hook that runs every session."""
        from claudron import hooks as hooks_mod

        settings = tmp_path / "settings.json"
        settings.write_text("{}")
        main(["--vault", str(vault_dir), "hooks", "install",
              "--write", "--settings", str(settings)])
        capsys.readouterr()
        monkeypatch.setattr(
            hooks_mod, "resolve_executable", lambda: "/new/venv/bin/claudron"
        )
        monkeypatch.setattr(
            "claudron.cli.resolve_executable", lambda: "/new/venv/bin/claudron"
        )
        main(["--vault", str(vault_dir), "hooks", "install",
              "--write", "--settings", str(settings)])
        merged = json.loads(settings.read_text())
        starts = merged["hooks"]["SessionStart"]
        assert len(starts) == 1  # replaced, not appended
        assert starts[0]["hooks"][0]["command"].startswith("/new/venv/")

    def test_merge_keys_on_the_one_event_map(self, monkeypatch):
        """`merge_settings` keys on SNIPPET_EVENTS, not a private copy of it:
        an event added to the map alone used to raise KeyError on install."""
        monkeypatch.setitem(hooks_mod.SNIPPET_EVENTS, "Probe", "probe")   # a synthetic event, not a real host's
        snippet = settings_snippet("/EXE", "/VAULT")
        assert "Probe" in snippet["hooks"]  # the renderer already follows the map (settings_snippet)
        foreign = {"matcher": "", "hooks": [{"type": "command", "command": "/usr/bin/other-tool probe"}]}
        stale = {"hooks": {"Probe": [foreign, {"matcher": "", "hooks": [
            {"type": "command", "command": "/old/venv/claudron --vault /VAULT hook probe"}]}]}}
        merged = hooks_mod.merge_settings(stale, snippet)
        # the identity rule on the map's verb: ours replaced, not appended; the foreign entry kept
        assert merged["hooks"]["Probe"] == [foreign, *snippet["hooks"]["Probe"]]
        assert set(merged["hooks"]) == set(hooks_mod.SNIPPET_EVENTS)


class TestSessionProtocolDocParity:
    """CLI_CONTRACT §Session-loop protocol is the ONE normative statement of
    the loop (CONTRACT_REGISTER.md row 5). It is also the surface a fleet
    composer renders hook entries against — so drift here ships stale hooks to
    every vault-wired bot. This is the engine-side half of that gate; the
    composer-side half is L4's.
    """

    def test_role_table_names_exactly_the_engine_events(self):
        """Every event the role table assigns is a real handler, and every
        handler is assigned a role. A role whose event nobody dispatches is a
        promise with no code behind it."""
        rows = doc_table(CLI_CONTRACT, "SESSION_ROLES")
        assigned = {ev for row in rows for ev in code_values(row[3])}
        assert assigned == set(HOOK_EVENTS)

    def test_front_end_role_claims_no_engine_event(self):
        """R-continuity is the front-end's whole job — the engine ships no
        handler for it, and the table must not imply one."""
        rows = doc_table(CLI_CONTRACT, "SESSION_ROLES")
        continuity = [r for r in rows if "R-continuity" in r[0]]
        assert len(continuity) == 1
        assert code_values(continuity[0][3]) == ()

    def test_snippet_shape_matches_the_installer(self):
        """The composed-hook shape, pinned structurally rather than by prose.
        A consumer emitting these entries is a rendered copy (R3); this is the
        text it renders against."""
        raw = fenced_block(CLI_CONTRACT, PROTOCOL)
        body = raw.split("\n", 1)[1] if raw.lstrip().startswith("json") else raw
        # Rendered with shell-safe stand-ins, then spelled as the doc's
        # placeholders: the installer quotes a path that needs it (#183).
        rendered = json.dumps(settings_snippet("/EXE", "/VAULT"))
        rendered = rendered.replace("/EXE", "<absolute-executable>").replace(
            "/VAULT", "<absolute-vault-root>")
        assert json.loads(body) == json.loads(rendered)

    def test_timeout_budgets_match_the_constants(self):
        rows = doc_table(CLI_CONTRACT, "HOOK_TIMEOUTS")
        budgets = {
            row[0].strip("`"): code_values(row[2])[0]
            for row in rows
            if code_values(row[2])
        }
        assert budgets == {
            "session-start": f"{SESSION_START_PULL_TIMEOUT}s",
            "session-end": f"{SESSION_END_PUSH_TIMEOUT}s",
        }

    def test_codex_timeout_budget_matches_selected_constant(self):
        rows = doc_table(CLI_CONTRACT, "CODEX_HOOK_TIMEOUTS")
        assert [(row[0], code_values(row[2])) for row in rows] == [
            ("`session-end`", (f"{CODEX_SESSION_END_PUSH_TIMEOUT}s",))]

    def test_identity_rule_is_the_one_the_installer_applies(self):
        """`merge_settings` replaces a prior entry by matching the command's
        `hook <event>` suffix; a consumer that rewrites the command without
        preserving it gets a duplicate hook, not a replacement.

        Asserting the section merely *mentions* the rule would pass on a
        section that stated it backwards. So take the documented suffix at its
        word and run it through the matcher: a command ending in it is ours, a
        command carrying it anywhere else is not.
        """
        from claudron.hooks import _is_claudron_hook

        body = section(CLI_CONTRACT, PROTOCOL)
        assert "hook <event>" in body and "merge_settings" in body

        def entry(command: str) -> dict:
            return {"hooks": [{"type": "command", "command": command}]}

        assert _is_claudron_hook(entry("/anywhere/claudron hook pre-compact"),
                                 "pre-compact")
        # The addressed form (#183) keeps the suffix, so it is still ours.
        assert _is_claudron_hook(entry("/anywhere/claudron --vault /v hook pre-compact"),
                                 "pre-compact")
        assert not _is_claudron_hook(entry("/x hook pre-compact --extra"),
                                     "pre-compact")
        assert not _is_claudron_hook(entry("/x hook session-end"), "pre-compact")


class TestHooksInstall:
    def test_print_snippet_default(self, vault_dir: Path, capsys):
        rc = main(["--vault", str(vault_dir), "hooks", "install"])
        assert rc == 0
        out = capsys.readouterr().out
        snippet = json.loads(out)
        events = snippet["hooks"]
        assert {"SessionStart", "PreCompact", "SessionEnd"} <= set(events)
        cmd = events["SessionStart"][0]["hooks"][0]["command"]
        assert cmd.startswith("/")  # absolute executable path (venv-proof)
        assert "session-start" in cmd

    def test_write_merges_and_is_idempotent(self, vault_dir: Path, tmp_path, capsys):
        settings = tmp_path / "settings.json"
        settings.write_text(json.dumps(
            {"model": "opus", "hooks": {"PreToolUse": [{"matcher": "Bash",
             "hooks": [{"type": "command", "command": "existing"}]}]}}
        ))
        rc = main(["--vault", str(vault_dir), "hooks", "install",
                   "--write", "--settings", str(settings)])
        assert rc == 0
        merged = json.loads(settings.read_text())
        assert merged["model"] == "opus"  # untouched
        assert merged["hooks"]["PreToolUse"][0]["hooks"][0]["command"] == "existing"
        assert "SessionStart" in merged["hooks"]
        capsys.readouterr()
        # Idempotent: second --write adds nothing
        rc = main(["--vault", str(vault_dir), "hooks", "install",
                   "--write", "--settings", str(settings)])
        assert rc == 0
        again = json.loads(settings.read_text())
        assert again == merged


def _hgit(cwd: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True, text=True, check=True,
        env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
             "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
             "PATH": "/usr/bin:/bin:/usr/local/bin", "HOME": str(cwd)},
    )


@pytest.fixture
def hook_pair(tmp_path: Path) -> tuple[Path, Path]:
    """Two clones of one bare remote — the shape a hook actually runs in."""
    remote = tmp_path / "remote.git"
    remote.mkdir()
    _hgit(remote, "init", "--bare", "--initial-branch=main")
    a = tmp_path / "machine-a"
    _hgit(tmp_path, "clone", str(remote), str(a))
    main(["init", str(a), "--adopt"])
    (a / "_shared" / "CONVENTIONS.md").write_text(
        "---\nmaturity: verified\n---\n\n# Conventions\n\n- Supersede, never delete.\n")
    _hgit(a, "add", "-A"); _hgit(a, "commit", "-m", "seed")
    _hgit(a, "push", "origin", "main")
    _hgit(a, "remote", "set-head", "origin", "--auto")
    b = tmp_path / "machine-b"
    _hgit(tmp_path, "clone", str(remote), str(b))
    _hgit(b, "remote", "set-head", "origin", "--auto")
    return a, b


class TestSessionStartNeverRewritesTheTree:
    """#156. SessionStart fires on startup, resume, clear AND compaction, so a
    long-running bot rewrote its own vault tree at an unpredictable moment
    mid-session. On the host that produced the issue that killed a rebase at
    14:08:39 on 2026-09-09 — one pick done, 58 pending, HEAD detached until
    20:22. The hook now fast-forwards or does nothing."""

    def test_session_start_never_rebases_a_divergent_clone(
            self, hook_pair, capsys, monkeypatch):
        a, b = hook_pair
        (a / "_shared" / "knowledge").mkdir(parents=True, exist_ok=True)
        (a / "_shared" / "knowledge" / "a.md").write_text("# A\n")
        _hgit(a, "add", "-A"); _hgit(a, "commit", "-m", "a"); _hgit(a, "push", "origin", "main")
        (b / "_shared" / "knowledge").mkdir(parents=True, exist_ok=True)
        (b / "_shared" / "knowledge" / "b.md").write_text("# B\n")
        _hgit(b, "add", "-A"); _hgit(b, "commit", "-m", "b")

        before = _hgit(b, "rev-parse", "HEAD").stdout.strip()
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        rc = main(["--vault", str(b), "hook", "session-start"])
        out = capsys.readouterr().out

        assert rc == 0, "a hook must never break a session start"
        assert _hgit(b, "rev-parse", "HEAD").stdout.strip() == before, (
            "the tree was rewritten — this is the outage")
        assert not (b / ".git" / "rebase-merge").exists()
        assert not (b / ".git" / "rebase-apply").exists()
        assert _hgit(b, "symbolic-ref", "--quiet", "--short", "HEAD").stdout.strip() == "main", (
            "HEAD detached — the exact state the 2026-09-09 kill left behind")
        assert "Supersede, never delete." in out, (
            "the brief must still print: sync degradation never blocks it")

    def test_session_start_fast_forwards_when_behind(self, hook_pair, capsys, monkeypatch):
        a, b = hook_pair
        (a / "_shared" / "knowledge").mkdir(parents=True, exist_ok=True)
        (a / "_shared" / "knowledge" / "fresh.md").write_text("# Fresh\n")
        _hgit(a, "add", "-A"); _hgit(a, "commit", "-m", "fresh"); _hgit(a, "push", "origin", "main")
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        rc = main(["--vault", str(b), "hook", "session-start"])
        capsys.readouterr()
        assert rc == 0
        assert (b / "_shared" / "knowledge" / "fresh.md").exists(), (
            "a clone that is only behind must fast-forward")

    def test_session_start_refuses_a_side_branch(self, hook_pair, capsys, monkeypatch):
        a, b = hook_pair
        _hgit(b, "checkout", "-b", "side")
        before = _hgit(b, "rev-parse", "HEAD").stdout.strip()
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        rc = main(["--vault", str(b), "hook", "session-start"])
        out = capsys.readouterr().out
        assert rc == 0
        assert _hgit(b, "rev-parse", "HEAD").stdout.strip() == before
        assert "Supersede, never delete." in out, "the brief still prints"
        log = (b / ".claudron" / "hooks.log")
        assert log.exists() and "refusing to sync" in log.read_text(), (
            "the refusal must be logged, or a side-branch clone is silent")

    def test_no_hook_path_invokes_pull_rebase(self, hook_pair, capsys, monkeypatch):
        """THE pin, and it records argv from the REAL git door rather than
        grepping source.

        A grep-pinned test is the defect one level up: it passes on a file that
        merely does not contain the string, including when the rebase has moved
        behind a variable, a helper, or a second module. This drives a full
        SessionStart + SessionEnd cycle on a DIVERGENT clone — the only state in
        which the old code would have rebased — and asserts `--rebase` never
        reaches git.
        """
        a, b = hook_pair
        (a / "_shared" / "knowledge").mkdir(parents=True, exist_ok=True)
        (a / "_shared" / "knowledge" / "a.md").write_text("# A\n")
        _hgit(a, "add", "-A"); _hgit(a, "commit", "-m", "a"); _hgit(a, "push", "origin", "main")
        (b / "_shared" / "knowledge").mkdir(parents=True, exist_ok=True)
        (b / "_shared" / "knowledge" / "b.md").write_text("# B\n")
        _hgit(b, "add", "-A"); _hgit(b, "commit", "-m", "b")

        seen: list[tuple[str, ...]] = []
        real = sync_mod.run_git

        def spy(root, *args, **kw):
            seen.append(args)
            return real(root, *args, **kw)

        monkeypatch.setattr(sync_mod, "run_git", spy)
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        main(["--vault", str(b), "hook", "session-start"])
        monkeypatch.setattr("sys.stdin", io.StringIO("{}"))
        main(["--vault", str(b), "hook", "session-end"])
        capsys.readouterr()

        flat = [tok for argv in seen for tok in argv]
        assert seen, "the spy recorded no git calls — it is not wired to the real door"
        assert "--rebase" not in flat, (
            f"a hook path reached git with --rebase: {[a for a in seen if '--rebase' in a]}")
        # POSITIVE CONTROL on the spy itself: a cycle that records no `fetch`
        # would satisfy the assertion above while proving nothing, because it
        # would mean the pull path never ran at all.
        assert any(argv and argv[0] == "fetch" for argv in seen), (
            f"no fetch in the cycle — the pull path did not run, so the "
            f"--rebase assertion is vacuous. argv: {seen}")



EVENT_CMD = {"SessionStart": "session-start", "PreCompact": "pre-compact",
             "SessionEnd": "session-end"}


class TestInstallRecordsTheVault:
    """#183: walk-up binds only a directory carrying `.claudron-vault`, so a
    session started outside the vault (a repo checkout, a GUI launch without
    the shell profile) finds no vault unless CLAUDRON_VAULT_PATH is set.
    `hooks install` records the address it resolved, as the global `--vault`
    in each hook command, ahead of the `hook <event>` identity suffix."""

    @staticmethod
    def _commands(snippet: dict) -> dict:
        return {ev: entries[0]["hooks"][0]["command"]
                for ev, entries in snippet["hooks"].items()}

    @staticmethod
    def _scrubbed(**extra) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in VAULT_ENV_VARS}
        env.update(extra)
        return env

    def test_every_hook_command_names_the_vault(self, vault_dir: Path, capsys):
        rc = main(["--vault", str(vault_dir), "hooks", "install"])
        assert rc == 0
        commands = self._commands(json.loads(capsys.readouterr().out))
        assert set(commands) == set(EVENT_CMD)
        for event, command in commands.items():
            argv = shlex.split(command)
            assert argv[1:3] == ["--vault", str(vault_dir.resolve())], command
            assert argv[3:] == ["hook", EVENT_CMD[event]], command

    def test_a_session_started_outside_the_vault_resolves_it(
            self, vault_dir: Path, tmp_path: Path, monkeypatch):
        """#183's own test, end to end. The fixture vault carries no identity
        file, so walk-up could never bind it: only the recorded address can.

        Every step runs the code this test imported. The console script beside
        the interpreter imports whatever its install points at, which for an
        editable install can be another checkout: a mismatch there failed this
        test against a correct head, and the reverse would pass a broken one.
        So the install runs in-process, the recorded executable is
        ``python -m claudron.cli``, and the hook subprocesses get this code on
        PYTHONPATH, which the first check asserts."""
        home, outside, tmp = tmp_path / "home", tmp_path / "elsewhere", tmp_path / "tmp"
        for d in (home, outside, tmp):
            d.mkdir()
        head = Path(cli_mod.__file__).resolve().parents[1]
        exe = f"{sys.executable} -m claudron.cli"
        pythonpath = os.pathsep.join(p for p in (str(head), os.environ.get("PYTHONPATH")) if p)
        env = self._scrubbed(HOME=str(home), TMPDIR=str(tmp), PYTHONPATH=pythonpath)

        def sh(command: str) -> str:
            return subprocess.run(["sh", "-c", command], cwd=outside, env=env, input="{}",
                                  capture_output=True, text=True, check=True, timeout=60).stdout

        imported = sh(f'{sys.executable} -c "import claudron.cli; print(claudron.cli.__file__)"')
        assert head in Path(imported.strip()).resolve().parents, imported
        # The control: the command as installed before #183, run from outside,
        # finds nothing and says so where a vault-less hook logs.
        sh(f"{exe} hook session-start")
        assert "no vault resolvable" in (tmp / "claudron-hooks.log").read_text()
        (tmp / "claudron-hooks.log").unlink()

        for var in VAULT_ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.setenv("HOME", str(home))
        monkeypatch.chdir(outside)
        monkeypatch.setattr(cli_mod, "resolve_executable", lambda: exe)
        assert main(["--vault", str(vault_dir), "hooks", "install", "--write"]) == 0
        settings = json.loads((home / ".claude" / "settings.json").read_text())
        command = settings["hooks"]["SessionStart"][0]["hooks"][0]["command"]
        assert command.startswith(f"{exe} --vault "), command
        sh(command)
        assert not (tmp / "claudron-hooks.log").exists(), "the hook found no vault"
        assert "[session-start]" in (vault_dir / ".claudron" / "hooks.log").read_text()

    def test_install_refuses_when_no_vault_resolves(self, tmp_path: Path, monkeypatch):
        # An unaddressed hook is the failure this closes, so there is nothing
        # to write: the ordinary no-vault exit (3), and the settings untouched.
        outside = tmp_path / "elsewhere"
        outside.mkdir()
        settings = tmp_path / "settings.json"
        for var in VAULT_ENV_VARS:
            monkeypatch.delenv(var, raising=False)
        monkeypatch.chdir(outside)
        with pytest.raises(SystemExit) as exc:
            main(["hooks", "install", "--write", "--settings", str(settings)])
        assert exc.value.code == 3
        assert not settings.exists()

    def test_reinstalling_for_another_vault_replaces_the_entries(
            self, vault_dir: Path, tmp_path: Path, capsys):
        other = tmp_path / "other-vault"
        (other / "_shared").mkdir(parents=True)
        settings = tmp_path / "settings.json"
        for vault in (vault_dir, other):
            assert main(["--vault", str(vault), "hooks", "install",
                         "--write", "--settings", str(settings)]) == 0
        hooks = json.loads(settings.read_text())["hooks"]
        for event in EVENT_CMD:
            assert len(hooks[event]) == 1, hooks[event]
            assert shlex.split(hooks[event][0]["hooks"][0]["command"])[2] == str(other.resolve())

    def test_the_executable_is_a_prefix_and_is_not_quoted(self):
        # resolve_executable() falls back to `<python> -m claudron.cli` when no
        # console script sits beside the interpreter. Quoting that as one word
        # would make the shell look for a file of that name, so every hook
        # would fail open, silently.
        snippet = settings_snippet("/usr/bin/python3 -m claudron.cli", "/v")
        command = self._commands(snippet)["SessionStart"]
        assert shlex.split(command) == [
            "/usr/bin/python3", "-m", "claudron.cli", "--vault", "/v",
            "hook", "session-start"]

    def test_a_vault_path_with_a_space_survives_the_shell(self):
        # Claude Code runs a hook command through a shell.
        snippet = settings_snippet("/opt/claudron/bin/claudron", "/home/u/My Vault")
        for event, command in self._commands(snippet).items():
            assert shlex.split(command) == [
                "/opt/claudron/bin/claudron", "--vault", "/home/u/My Vault",
                "hook", EVENT_CMD[event]]


class TestParseHookCommand:
    """The inverse of `settings_snippet`, for doctor's hook checks (#204): a
    claudron entry is found by its `hook <event>` suffix (the identity rule),
    and its executable prefix and `--vault` address are read back out."""

    @pytest.mark.parametrize("exe", ["/opt/claudron/bin/claudron",
                                     "/usr/bin/python3 -m claudron.cli"])
    @pytest.mark.parametrize("root", ["/srv/vault", "/home/user/My Vault",
                                      "/srv/it's a vault"])
    def test_it_reads_back_what_the_snippet_wrote(self, exe, root):
        for event, groups in settings_snippet(exe, root)["hooks"].items():
            parsed = hooks_mod.parse_hook_command(groups[0]["hooks"][0]["command"],
                                        EVENT_CMD[event])
            assert parsed is not None
            assert (parsed.prefix, parsed.vault, parsed.canonical) == (exe, root, True)

    def test_an_entry_from_before_183_has_no_address(self):
        parsed = hooks_mod.parse_hook_command("/opt/claudron/bin/claudron hook session-start",
                                    "session-start")
        assert (parsed.prefix, parsed.vault, parsed.canonical) == (
            "/opt/claudron/bin/claudron", None, False)

    @pytest.mark.parametrize("command,event_cmd", [
        ("/opt/fleet/vitals.sh", "session-start"),
        ("/opt/claudron/bin/claudron hook session-end", "session-start"),
    ])
    def test_a_command_that_is_not_ours_is_none(self, command, event_cmd):
        assert hooks_mod.parse_hook_command(command, event_cmd) is None

    @pytest.mark.parametrize("command", [
        "/opt/claudron/bin/claudron  --vault /v hook session-start",
        "/opt/claudron/bin/claudron --vault=/v hook session-start",
    ])
    def test_an_address_in_another_form_is_read_but_not_canonical(self, command):
        parsed = hooks_mod.parse_hook_command(command, "session-start")
        assert (parsed.vault, parsed.canonical) == ("/v", False)

    def test_the_default_settings_file_is_the_install_target(self, tmp_path, monkeypatch):
        # `hooks install --write` without --settings writes here; doctor reads
        # the same file by default. One definition for both.
        monkeypatch.setenv("HOME", str(tmp_path))
        assert hooks_mod.default_settings_path() == tmp_path / ".claude" / "settings.json"


#: Every shape `merge_settings` cannot merge into, with why. vera measured the
#: first seven on #205: one was refused, three were silently rewritten, three
#: crashed the install. The rest are the same class one level down, where a
#: claudron event is not a list of objects.
UNMERGEABLE = [
    (b"{not json", "not-json"),
    (b"[]", "a-list"),
    (b"null", "null"),
    (b'"x"', "a-string"),
    (b'{"hooks": null}', "hooks-null"),
    (b'{"hooks": []}', "hooks-a-list"),
    (b'{"hooks": "x"}', "hooks-a-string"),
    (b'{"hooks": {"SessionStart": "x"}}', "event-not-a-list"),
    (b'{"hooks": {"PreCompact": ["x"]}}', "event-entry-not-an-object"),
    (b'{"hooks": {"SessionEnd": [{"hooks": "x"}]}}', "entry-hooks-not-a-list"),
    (b'{"hooks": {"SessionStart": [{"hooks": ["x"]}]}}', "hook-not-an-object"),
    (b"\xff\xfe{}", "not-utf-8"),
]


class TestInstallRefusesWhatItCannotMerge:
    """`hooks install --write` refuses a settings file it cannot merge into:
    exit 3, the file unchanged, the reason on stderr. Before #205's review it
    refused only unparseable JSON."""

    @pytest.mark.parametrize(
        "content", [c for c, _ in UNMERGEABLE], ids=[i for _, i in UNMERGEABLE]
    )
    def test_it_exits_3_and_leaves_the_file_alone(
        self, vault_dir: Path, tmp_path: Path, capsys, content: bytes
    ):
        s = tmp_path / "settings.json"
        s.write_bytes(content)
        rc = main(["--vault", str(vault_dir), "hooks", "install",
                   "--write", "--settings", str(s)])
        assert rc == 3
        assert s.read_bytes() == content
        err = capsys.readouterr().err
        assert str(s) in err and "not touching it" in err

    def test_a_directory_is_refused(self, vault_dir: Path, tmp_path: Path, capsys):
        d = tmp_path / "settings.json"
        d.mkdir()
        rc = main(["--vault", str(vault_dir), "hooks", "install",
                   "--write", "--settings", str(d)])
        assert rc == 3 and d.is_dir() and not any(d.iterdir())
        assert "not a regular file" in capsys.readouterr().err

    @pytest.mark.skipif(os.geteuid() == 0, reason="root reads a 0000 file")
    def test_a_file_it_cannot_read_is_refused(self, vault_dir: Path, tmp_path: Path):
        s = tmp_path / "settings.json"
        s.write_text("{}")
        s.chmod(0)
        try:
            rc = main(["--vault", str(vault_dir), "hooks", "install",
                       "--write", "--settings", str(s)])
        finally:
            s.chmod(0o600)
        assert rc == 3 and s.read_text() == "{}"

    def test_an_event_it_does_not_install_is_not_its_to_check(
        self, vault_dir: Path, tmp_path: Path
    ):
        # merge_settings never touches the other events, so their shape is not
        # a reason to refuse the three it does install.
        s = tmp_path / "settings.json"
        s.write_text(json.dumps({"hooks": {"PreToolUse": "whatever"}}))
        rc = main(["--vault", str(vault_dir), "hooks", "install",
                   "--write", "--settings", str(s)])
        assert rc == 0
        merged = json.loads(s.read_text())
        assert merged["hooks"]["PreToolUse"] == "whatever"
        assert {"SessionStart", "PreCompact", "SessionEnd"} <= set(merged["hooks"])


class TestHookRecallScope:
    def test_recall_scope_names_are_in_the_contract(self):
        names = code_values(section(CLI_CONTRACT, "Environment"))
        assert {hooks_mod.RECALL_FLEET_ENV, hooks_mod.RECALL_PROJECT_ENV} <= set(names)

    @pytest.mark.parametrize("declared_fleet", [" sample-fleet ", "unknown"])
    def test_fleet_alone_selects_its_notes_by_membership(self, vault_dir, monkeypatch, capsys, declared_fleet):
        monkeypatch.setenv("CLAUDRON_RECALL_FLEET", declared_fleet)
        monkeypatch.setenv("CLAUDRON_RECALL_PROJECT", " ")
        fleet = vault_dir / "sample-fleet"
        (fleet / "shared").mkdir(parents=True)
        (fleet / "fleet.yaml").write_text("name: sample-fleet\n")
        (fleet / "shared/note.md").write_text("---\ntitle: Sample note\nmaturity: verified\n---\n\nSelected by membership.\n")
        monkeypatch.setattr(sys, "stdin", io.StringIO('{"source":"startup"}'))
        assert main(["--vault", str(vault_dir), "hook", "session-start"]) == 0
        brief = capsys.readouterr().out
        assert ("Selected by membership." in brief) == (declared_fleet.strip() == fleet.name)

    @pytest.mark.parametrize("declared", [True, False])
    def test_hook_scopes_recall_inside_vault_repo(self, vault_dir, monkeypatch, capsys, declared):
        _hgit(vault_dir, "init", "-q")
        runtime = vault_dir / "runtime"
        runtime.mkdir()
        monkeypatch.chdir(runtime)
        monkeypatch.delenv("CLAUDRON_RECALL_PROJECT", raising=False)
        monkeypatch.delenv("CLAUDRON_RECALL_FLEET", raising=False)
        (vault_dir / "_shared/knowledge/root.md").write_text(
            f"---\ntitle: {vault_dir.name}\nmaturity: verified\n---\n\nRoot name collision.\n"
        )
        project = vault_dir / "projects/sample-project"
        project.mkdir()
        (project / "fact.md").write_text("---\ntitle: Project fact\nmaturity: verified\n---\n\nSelected fact.\n")
        (vault_dir / "_shared/CONVENTIONS.md").write_text("---\nmaturity: verified\n---\n\nShared rule.\n")
        if declared:
            monkeypatch.setenv("CLAUDRON_RECALL_PROJECT", project.name)
        monkeypatch.setattr(sys, "stdin", io.StringIO('{"source":"startup"}'))
        assert main(["--vault", str(vault_dir), "hook", "session-start"]) == 0
        brief = capsys.readouterr().out
        assert "Shared rule." in brief
        assert "Root name collision." not in brief
        assert ("Selected fact." in brief) == declared

    def test_fleet_scope_excludes_other_fleets_before_limiting(self, vault_dir, monkeypatch, capsys):
        monkeypatch.setenv("CLAUDRON_RECALL_PROJECT", "sample-project")
        monkeypatch.setenv("CLAUDRON_RECALL_FLEET", "chosen")
        for fleet, count in [("another", 15), ("chosen", 1)]:
            root = vault_dir / fleet
            (root / "shared").mkdir(parents=True)
            (root / "fleet.yaml").write_text("name: " + fleet + "\n")
            for i in range(count):
                (root / "shared" / f"note-{i}.md").write_text(
                    f"---\ntitle: sample-project\nmaturity: verified\n---\n\nFrom {fleet}.\n"
                )
        from claudron import knowledge
        from claudron.vault import detect

        knowledge.build_index(detect(vault_dir))
        read = knowledge.read_vault_text
        opened = []

        def record_read(path, root):
            opened.append(path)
            return read(path, root)

        monkeypatch.setattr(knowledge, "read_vault_text", record_read)
        monkeypatch.setattr(sys, "stdin", io.StringIO('{"source":"startup"}'))
        assert main(["--vault", str(vault_dir), "hook", "session-start"]) == 0
        brief = capsys.readouterr().out
        assert "From chosen." in brief
        assert "From another." not in brief
        assert vault_dir / "chosen/shared/note-0.md" in opened
        assert not any(path.is_relative_to(vault_dir / "another/shared") for path in opened)
