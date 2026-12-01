"""Exercise the reviewed correction loop across fresh local Git clones."""

from __future__ import annotations

import hashlib
import io
import json
import subprocess
import sys
from pathlib import Path

from claudron.cli import main


def _git(root: Path, *args: str) -> str:
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True,
    ).stdout.strip()


def _consumer(root: Path, *args: str) -> str:
    return subprocess.run(
        [sys.executable, "-m", "claudron.cli", "--vault", str(root), *args],
        cwd=root, check=True, capture_output=True, text=True,
    ).stdout


def test_cold_clone_recovers_reviewed_correction_and_prior_evidence(tmp_path, monkeypatch, capsys):
    config = tmp_path / "fixture.gitconfig"
    config.write_text("[user]\n    name = Fixture Reviewer\n    email = fixture@example.invalid\n")
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setenv("BOT_NAME", "fixture-reader")

    producer = tmp_path / "original-machine"
    consumer = tmp_path / "replacement-machine"
    remote = tmp_path / "local.git"
    _git(tmp_path, "init", "--bare", "--initial-branch=main", str(remote))
    assert main(["init", str(producer), "--personal"]) == 0
    capsys.readouterr()
    _git(producer, "remote", "add", "origin", str(remote))
    _git(producer, "push", "-u", "origin", "main")

    def write(*args: str, request: dict | None = None) -> dict:
        if request is not None:
            monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(request)))
        assert main(["--vault", str(producer), *args, "--json"]) == 0
        payload = json.loads(capsys.readouterr().out)
        assert payload["ok"]
        return payload["data"]

    title = "Deploy policy"
    relative = Path(write("capture", "--type", "knowledge", "--title", title,
                          "--body", "## Facts\n\n## History")["path"]).relative_to(producer)
    path = relative.as_posix()
    old_fact = "Deploys use the blue queue."
    new_fact = "Deploys use the green queue."
    old = write("amend", "--stdin", request={
        "note": path, "op": "append_fact", "section": "Facts", "fact": old_fact,
        "evidence": {"ref": "fixture:old-decision", "date": "2026-11-29"},
    })
    write("promote", path, "--to", "verified", "--by", "Fixture Reviewer")
    assert write("sync", "--push")["pushed"]
    old_commit = _git(producer, "rev-parse", "HEAD")
    _git(tmp_path, "clone", "--no-local", str(remote), str(consumer))
    assert _git(consumer, "rev-parse", "HEAD") == old_commit

    selection = ("--project", "deploy", "--query", title)
    old_output = _consumer(consumer, "recall", *selection)
    assert old_fact in old_output and new_fact not in old_output

    def snapshot(root: Path, rev: str, *flags: str) -> dict:
        return json.loads(_consumer(
            root, "recall", *selection, "--at", rev, "--as-of", "2026-11-30",
            "--json", *flags,
        ))["data"]

    def check_evidence(receipt: dict, commit: str, live_output: str):
        assert receipt["commit"] == commit
        assert receipt["brief_sha256"] == hashlib.sha256(
            live_output.removesuffix("\n").encode("utf-8")
        ).hexdigest()
        reviewed = [row for row in receipt["sources"] if row["role"] == "reviewed"]
        assert reviewed == [{"path": path, "blob": _git(consumer, "rev-parse", f"{commit}:{path}"),
                             "role": "reviewed"}]

    old_receipt = snapshot(consumer, old_commit)["snapshot"]
    check_evidence(old_receipt, old_commit, old_output)
    assert snapshot(producer, old_commit)["snapshot"] == old_receipt

    correction = write("amend", "--stdin", request={
        "note": path, "op": "supersede_fact", "fact_id": old["fact_id"], "fact": new_fact,
        "expect_trust": "trusted",
        "evidence": {"ref": "fixture:reviewed-correction", "date": "2026-11-30", "asserted_by": "user"},
    })
    assert correction["outcome"] == "fact_superseded"
    assert write("sync", "--push")["pushed"]
    new_commit = _git(producer, "rev-parse", "HEAD")
    assert _consumer(consumer, "recall", *selection) == old_output

    _git(consumer, "pull", "--ff-only")
    assert _git(consumer, "rev-parse", "HEAD") == new_commit
    current_output = _consumer(consumer, "recall", *selection)
    assert new_fact in current_output and old_fact not in current_output
    live, history = _git(consumer, "show", f"{new_commit}:{path}").split("## History")
    assert "fixture:reviewed-correction" in live and old_fact in history
    assert "fixture:old-decision" in _git(consumer, "show", f"{old_commit}:{path}")

    compared = snapshot(consumer, new_commit, "--compare-to", old_commit)
    check_evidence(compared["snapshot"], new_commit, current_output)
    assert compared["comparison"] == {"baseline": old_receipt, "changed": True}
    assert snapshot(consumer, old_commit)["snapshot"] == old_receipt

    _git(consumer, "commit", "--allow-empty", "-m", "No knowledge changes")
    unchanged = snapshot(consumer, "HEAD", "--compare-to", new_commit)
    assert unchanged["snapshot"]["commit"] != new_commit
    assert unchanged["comparison"]["changed"] is False
