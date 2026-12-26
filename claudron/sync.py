"""Vault sync: the git leg of the SD-card loop (E2).

`sync` is a thin, explicit git wrapper: commit what the write door staged, integrate
the upstream, push. Integration never rewrites the live tree: a behind
clone fast-forwards, a diverged one is rebased in a throwaway worktree and
the live tree moves only once, by `reset --keep`, to the finished tip
(#158; unconditional since #193). A conflict or a kill is reported by path
and leaves the live tree byte-identical — no markers, nothing half-checked-
out. Only fully derived navigation is regenerated (#181). Notes that arrive
CARRYING markers are quarantined (excluded from index/lookup/recall —
detection is stateless, see schema.has_conflict_markers) until resolved.

The quarantine scan is bounded to what the pull actually changed
(``ORIG_HEAD..HEAD``) — a no-op pull reads zero notes, which keeps the
SessionStart hook O(changed), not O(vault).

Single-writer-per-machine is the E2 assumption; cross-machine
serialization happens here at the git layer. Hooks call the halves
(`--pull` at SessionStart with a hard timeout, `--push` at SessionEnd)
and fail open on any nonzero outcome.
"""

from __future__ import annotations

import json
import locale
import os
import shutil
import signal
import socket
import stat
import tempfile
import subprocess
import time
import unicodedata
from collections.abc import Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

import yaml

from .locking import VaultLockTimeout, limit_lock_wait, vault_write_lock
from .schema import is_reviewed, parse_note
from .vault import Vault, is_secret_name, may_commit, scan_quarantine, split_commit_refusals


@dataclass
class SyncResult:
    pulled: bool = False
    pushed: bool = False
    committed: bool = False
    quarantined: list[str] = field(default_factory=list)
    detail: str = ""  # non-empty exactly when something needs the human
    #: How many local commits await reconciliation, when :func:`pull_ff_only`
    #: could not fast-forward. None when the question does not apply or the
    #: count could not be read.
    #:
    #: DELIBERATELY NOT `detail`, and #156's proposed fix asks for something
    #: impossible here: it specifies `detail = "not fast-forwardable: N local
    #: commit(s) await reconciliation"` AND `ok=True`. Those cannot both hold,
    #: because `ok` is DERIVED as `not detail` two lines below. Following it
    #: literally would make every ahead clone report ok=False, and the contract
    #: on `detail` one line up is the reason that is wrong rather than merely
    #: inconvenient: an ahead state does not need the human -- the `--check`
    #: door reports it and a scheduled reconciliation resolves it. Training
    #: every hook to log a degradation on a healthy vault is #149's exact
    #: false-signal class. So the count gets its own field and `detail` stays
    #: empty, which keeps `ok` True and keeps the number.
    local_ahead: int | None = None
    #: Files still uncommitted after the sync's own commit: written outside the
    #: write door, so sync did not stage them (the first :data:`LEFT_BEHIND_SHOWN`,
    #: sorted). NOT `detail`, for the reason `local_ahead` is not: a clone that
    #: keeps such files would otherwise read as failing on every run. They are
    #: named, so nothing stops travelling silently.
    left_behind: list[str] = field(default_factory=list)
    #: How many files that is in all (``left_behind`` shows at most 20 of them).
    left_behind_count: int = 0
    #: Why a commit sync made did not take (a failing hook or signing step):
    #: git's message, then the files. Files the write door staged stay staged for
    #: the next sync. Opted-in changes remain unstaged and appear in `left_behind`.
    #: Empty when every commit took or none was needed. NOT
    #: `detail`, for the reason `left_behind` is not.
    commit_error: str = ""

    @property
    def ok(self) -> bool:
        return not self.detail

    def to_dict(self) -> dict:
        return {
            "pulled": self.pulled,
            "pushed": self.pushed,
            "committed": self.committed,
            "quarantined": self.quarantined,
            "detail": self.detail,
            "local_ahead": self.local_ahead,
            "left_behind": self.left_behind,
            "left_behind_count": self.left_behind_count,
            "commit_error": self.commit_error,
        }


#: How many left-behind paths a result names; ``left_behind_count`` has the total.
LEFT_BEHIND_SHOWN = 20


# Default per-git-op bound when a caller passes no timeout. The hooks pass their
# own tight budgets (SessionStart pull, SessionEnd push); this is the floor for a
# manual `claudron sync` so a hung git can't pin the vault write-lock forever.
DEFAULT_GIT_TIMEOUT = 30.0


class SyncError(Exception):
    """Environment problems (not a git repo, no git binary) — the CLI maps
    these to exit 3; conflicts are NOT errors, they are reported results."""


class SyncTimeout(SyncError):
    """A git op that exceeded its budget.

    A *subclass*, so every existing ``except SyncError`` keeps catching it —
    but callers that care can now tell the two apart, and they must: an
    unavailable git changes nothing on disk, while a timeout can kill git
    part-way through a rebase replay. That is the only failure here that
    leaves the repository inconsistent, and it leaves **no conflict markers**
    to show for it (#147).
    """


_sync_deadline: ContextVar[float | None] = ContextVar("sync_deadline", default=None)


@contextmanager
def limit_sync_time(seconds: float):
    """Give the vault lock, Git commands and owner probes one hook deadline."""
    with limit_lock_wait(seconds) as deadline:
        previous = _sync_deadline.set(deadline)
        try:
            yield
        except VaultLockTimeout as exc:
            raise SyncTimeout(str(exc)) from exc
        finally:
            _sync_deadline.reset(previous)


def _remaining(timeout: float | None = None) -> float | None:
    deadline = _sync_deadline.get()
    if deadline is None:
        return timeout
    left = deadline - time.monotonic()
    if left <= 0:
        raise SyncTimeout("sync deadline expired")
    return left if timeout is None else min(left, timeout)


# SessionEnd's host budget leaves room after the sync deadline for Git to
# run its signal handlers (including index.lock cleanup) before escalation.
_TERMINATION_GRACE = 0.2


def _signal_group(pid: int, sig: int) -> bool:
    try:
        os.killpg(pid, sig)
    except ProcessLookupError:
        return False
    except PermissionError:
        # Darwin reports EPERM for a group with only exiting/zombie members:
        # none can receive a signal. Keep polling up to the bounded reap time.
        return sig == 0
    return True


def _run_command(argv: list[str], *, timeout: float | None, text: bool = False,
                 stderr: int = subprocess.PIPE, env: dict | None = None) -> subprocess.CompletedProcess:
    """Supervise the hook's whole Git process group, including filters and hooks."""
    if os.name != "posix" or _sync_deadline.get() is None:
        return subprocess.run(argv, stdout=subprocess.PIPE, stderr=stderr, text=text,
                              timeout=timeout, env=env)

    process = subprocess.Popen(argv, start_new_session=True, env=env,
                               stdout=subprocess.PIPE, stderr=stderr, text=text)
    try:
        # Process creation also spends the shared budget.
        stdout, errors = process.communicate(timeout=_remaining(timeout))
    except BaseException:
        # Keep the leader unreaped while signalling its group. Git can release
        # index.lock in its TERM handler even if a filter ignores that signal.
        if _signal_group(process.pid, signal.SIGTERM):
            time.sleep(_TERMINATION_GRACE)
            _signal_group(process.pid, signal.SIGKILL)
        reap_by = time.monotonic() + _TERMINATION_GRACE
        process.wait(timeout=_TERMINATION_GRACE)
        # The leader may exit ahead of its children. Give the kernel time to
        # release their descriptors before releasing the vault's writer lock.
        while time.monotonic() < reap_by and _signal_group(process.pid, 0):
            time.sleep(0.01)
        raise
    finally:
        process.stdout.close()
        if process.stderr is not None:
            process.stderr.close()
    return subprocess.CompletedProcess(argv, process.returncode, stdout, errors)


# Fallback commit identity for the engine's OWN commits — sync's commit and
# init's seed commit. On a host with no configured git identity (a fresh Pi, a
# container, CI), git refuses to auto-guess one and the commit fails, silently
# dropping vault writes — and those low-config hosts are exactly the ones the
# fleet loop targets (#91). We inject this for `commit` ONLY when no identity is
# configured; a user's own identity is preserved whenever present.
_FALLBACK_IDENTITY = ("-c", "user.name=Claudron", "-c", "user.email=claudron@claudron.invalid")

# Every subcommand sync runs that WRITES commits, not only `commit`: a rebase
# replays commits and needs a committer identity too. With `commit` alone, a
# bare host's divergent sync failed its rebase and reported a false
# "integration conflicted ... unknown paths" (worktree path, #158) or a failed
# pull (in-place path).
_WRITES_COMMITS = frozenset({"commit", "rebase", "pull"})


def git_config(key: str, root: Path | None = None, *,
               timeout: float | None = None) -> subprocess.CompletedProcess:
    """``git config KEY`` (for *root*'s repository, when given), its stdout as text. Git's
    stderr is not kept, so no byte in it can fail the read. Not :func:`run_git`: no commit
    identity is added and no failure is mapped, so each caller keeps its own guard."""
    where = ["-C", str(root)] if root is not None else []
    return _run_command(["git", *where, "config", key],
                        stderr=subprocess.DEVNULL, text=True, timeout=_remaining(timeout))


def _has_git_identity(root: Path) -> bool:
    """True when a commit identity (user.name AND user.email) is configured for
    *root* at any scope. A plain `git config` read — not run_git — so it never
    recurses through the commit-identity injection below."""
    for key in ("user.name", "user.email"):
        try:
            got = git_config(key, root)
        except subprocess.TimeoutExpired as exc:
            raise SyncTimeout("git config timed out") from exc
        except (FileNotFoundError, PermissionError):
            return False
        if got.returncode != 0 or not got.stdout.strip():
            return False
    return True


def _literal_paths(args: tuple[str, ...]) -> tuple[str, ...]:
    """*args* with each argument after the first ``--`` made a literal pathspec: git takes
    ``:(literal)<path>`` as that one path, never as a glob or as pathspec magic."""
    if "--" not in args:
        return args
    cut = args.index("--") + 1
    return (*args[:cut], *(f":(literal){arg}" for arg in args[cut:]))


def _line_ends(text: str) -> str:
    """*text* with each CRLF and each CR read as one LF, as ``text=True`` reads a stream."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def run_git(root: Path, *args: str, timeout: float | None = None,
            stdout_is_data: bool = True) -> subprocess.CompletedProcess:
    """The package git invoker: guarded subprocess with SyncError-typed
    environment failures (git missing/not executable, timeouts). Every
    *vault-scoped* git call goes through this — the one deliberate
    exception is cli._derive_owner's global `git config` lookup, which
    must not receive `-C root` and carries its own guard.

    A `commit` on a host with no configured git identity gets a fallback
    identity injected (:data:`_FALLBACK_IDENTITY`) so the engine's commits
    never silently fail on a bare host (#91); a configured identity always
    wins.

    Every argument after ``--`` is a path, and git takes it literally
    (:func:`_literal_paths`): a file or directory name with ``*``, ``?`` or
    ``[`` in it, or a relative path that starts with ``:``, names that one
    path. Not ``GIT_LITERAL_PATHSPECS``, which git hands on to the vault's
    own hooks.

    A call with ``-z`` takes git's stdout as bytes and decodes it with
    :func:`os.fsdecode`: after ``-z`` git writes each file name as its bytes,
    unquoted, and a name need not be UTF-8. Such a byte reads as a lone
    surrogate (byte 0xff is U+DCFF), a carriage return stays one, and the name
    goes back to git as the same bytes when it is passed as an argument
    (subprocess encodes it with :func:`os.fsencode`). Every other call reads
    stdout as ``text=True`` does: the locale's encoding, strictly, and a CRLF or
    a CR as one LF. Every call reads stderr with :func:`os.fsdecode` and the
    same line ends, because git's messages quote a file by its name's bytes
    (with ``core.autocrlf``, ``add`` warns that a file's line ends will change,
    by its name). ``stdout_is_data=False`` is for a call whose stdout holds only
    git's messages: a rebase or a revert writes its Auto-merging and CONFLICT
    lines there, and a commit a ``U`` line for each unmerged file, each naming
    a file by its bytes whatever ``-q`` or ``core.quotePath`` say (and a commit
    with nothing to commit writes the status block there, a file by its bytes
    under ``core.quotePath=false``), so that stdout is read as stderr is."""
    prefix: list[str] = []
    if args and args[0] in _WRITES_COMMITS and not _has_git_identity(root):
        prefix = list(_FALLBACK_IDENTITY)
    nul = "-z" in (args[:args.index("--")] if "--" in args else args)
    try:
        out = _run_command(
            ["git", "-C", str(root), *prefix, *_literal_paths(args)],
            timeout=_remaining(timeout),
            # Keep the original replay message without opening an editor.
            env={**os.environ, "GIT_EDITOR": ":"} if args == ("rebase", "--continue") else None,
        )
    except (FileNotFoundError, PermissionError) as exc:
        raise SyncError(f"git is unavailable: {exc}") from exc
    except subprocess.TimeoutExpired as exc:
        raise SyncTimeout(f"git {' '.join(args)} timed out") from exc
    if nul:
        out.stdout = os.fsdecode(out.stdout)
    elif stdout_is_data:
        out.stdout = _line_ends(out.stdout.decode(locale.getpreferredencoding(False)))
    else:
        out.stdout = _line_ends(os.fsdecode(out.stdout))
    out.stderr = _line_ends(os.fsdecode(out.stderr))
    return out


def _changed_md(root: Path, spec: list[str]) -> list[str]:
    """Vault-relative .md paths from a `git diff --name-only -z` invocation: after ``-z`` git
    writes each name as its bytes, never quoted, so a note whose name is not ASCII is listed."""
    out = run_git(root, "diff", "--name-only", "-z", *spec)
    if out.returncode != 0:
        return []
    return [p for p in out.stdout.split("\0") if p.endswith(".md")]


def _git_dir(root: Path, t: float) -> Path | None:
    """The vault's absolute ``.git`` directory, or None when git cannot answer
    (which is also how "not a git repository" is detected)."""
    out = run_git(root, "rev-parse", "--git-dir", timeout=t)
    if out.returncode != 0:
        return None
    p = Path(out.stdout.strip())
    return p if p.is_absolute() else root / p


def _interrupted_state(root: Path, git_dir: Path | None, t: float) -> str | None:
    """Why this repository is mid-surgery, or None when it is not.

    Two independent facts, because they miss in opposite directions: the rebase
    directories catch a stop, and the detached HEAD catches a repository left
    on a bare SHA with no rebase at all. Checking either alone leaves a real
    state unseen.

    The reason this needs its own predicate rather than a ``--porcelain`` read:
    a stopped rebase has **zero unmerged paths**, so every scoped porcelain
    query reads perfectly clean while HEAD is detached (#147). Nothing already
    in this module could see it.
    """
    if git_dir is not None:
        for marker, what in (
            ("rebase-merge", "a rebase is stopped part-way"),
            ("rebase-apply", "a rebase or `git am` is stopped part-way"),
            ("MERGE_HEAD", "a merge is in progress"),
        ):
            if (git_dir / marker).exists():
                return what
    if run_git(root, "symbolic-ref", "--quiet", "--short", "HEAD",
               timeout=t).returncode != 0:
        return "HEAD is detached"
    return None


REBASE_MARKERS = ("rebase-merge", "rebase-apply")


def _rebase_marker_dir(git_dir: Path | None) -> Path | None:
    """The in-progress rebase's state directory, or None."""
    if git_dir is None:
        return None
    for marker in REBASE_MARKERS:
        d = git_dir / marker
        if d.exists():
            return d
    return None


def _killed_rebase(root: Path, git_dir: Path | None, t: float) -> bool:
    """Was this rebase KILLED mid-replay, rather than stopped on a conflict?

    **This is the discrimination the whole fix turns on, and getting it
    backwards is worse than the bug.** A rebase stopped on a conflict holds
    markers a human is meant to see and work a human has possibly already
    started; aborting that destroys their resolution. A rebase killed by the
    per-op timeout holds neither — nothing stopped it deliberately, there is
    nothing to resolve, and leaving it is how a live tree sat detached for
    twelve days with the wrong files checked out.

    Two independent facts, and BOTH must say "kill", because each can be absent
    for its own reason:

    * **no unmerged paths** — a conflict always has them; a kill never does.
    * **no ``stopped-sha``** — git writes that file when it stops ON a commit,
      which is what a conflict is. A kill leaves the todo list and `done` but
      no stopped commit.

    Requiring both means an ambiguous state — anything that looks even
    partly like a conflict — is treated as a conflict and left alone. The
    asymmetry is deliberate: failing toward "leave it for the human" costs a
    refusal, failing the other way costs their work.

    Measured on the live clone that produced the outage: `done` = 1 pick,
    `git-rebase-todo` = 58 remaining, **no stopped-sha, zero unmerged paths** —
    the signature of a kill.
    """
    marker = _rebase_marker_dir(git_dir)
    if marker is None:
        return False
    if (marker / "stopped-sha").exists():
        return False                      # stopped ON a commit: a conflict
    # `--no-optional-locks` for the same reason `_uncommitted` carries it: a
    # plain `diff` may refresh and rewrite the index, and this predicate is
    # reached from the read-only health door as well as from `sync`.
    unmerged = run_git(root, "--no-optional-locks", "diff", "--name-only",
                       "--diff-filter=U", "-z", timeout=t)
    if unmerged.returncode != 0 or unmerged.stdout.strip():
        # Either there are conflicted paths, or the question could not be
        # answered — both mean "do not abort".
        return False
    return True


def _default_branch(root: Path, t: float) -> str | None:
    """The branch this clone is supposed to live on, or None if it cannot be
    determined.

    **NONE IS A REAL ANSWER AND USED TO BE A GUESS.** This returned a hardcoded
    ``"main"`` when neither source could answer, which is a guess wearing the
    grammar of a fact -- and it refused live vaults. Measured on git 2.39.5: a
    bare ``git init`` names its branch ``master``, and the bootstrap every new
    vault takes (``git init`` + ``git remote add`` + ``git push -u``, or a
    clone of a still-empty remote) leaves ``refs/remotes/origin/HEAD`` unset.
    On a host with no ``init.defaultBranch``, all three conditions hold at
    once, so the guess said ``main``, the clone said ``master``, and every
    ``claudron sync`` refused with "HEAD is on 'master', the vault syncs on
    'main'" -- a new vault that could never sync at all.
    
    The ``origin/`` strip is load-bearing and is measured, not assumed:
    ``symbolic-ref --short refs/remotes/origin/HEAD`` answers ``origin/main``
    while ``symbolic-ref --short HEAD`` answers ``main``. Comparing the two
    unstripped makes every healthy clone look like a side branch, so the
    refusal below would fire on every sync on every host.
    """
    ref = run_git(root, "symbolic-ref", "--quiet", "--short",
                  "refs/remotes/origin/HEAD", timeout=t)
    if ref.returncode == 0 and ref.stdout.strip():
        name = ref.stdout.strip()
        remote = "origin/"
        return name[len(remote):] if name.startswith(remote) else name
    cfg = run_git(root, "config", "init.defaultBranch", timeout=t)
    if cfg.returncode == 0 and cfg.stdout.strip():
        return cfg.stdout.strip()
    return None


def _alone_in_its_history(root: Path, t: float) -> bool:
    """Is there NO other branch this clone could be supposed to be on?

    The second of the two facts a bootstrap needs. A brand-new vault has one
    line of history and nothing beside it; a mature vault on a side branch has
    `origin/main` (or a local `main`) sitting right there, which is the thing
    it is stranding work away from.

    **The obvious measure does not work, and it was measured rather than
    reasoned about.** "Does this clone hold commits that reach no remote"
    (`rev-list --count HEAD --not --remotes`) reads **0** on the adversarial
    vault -- because `sync` had already pushed the side branch, so the history
    IS on a remote, just on the wrong branch. That is the outage's own shape
    (59 commits off the default branch, 53 reaching no remote, and therefore 6
    that did), so a predicate satisfied by it is no predicate at all.

    An unreadable ref list returns False: the caller treats "cannot establish"
    as "not a bootstrap", which refuses.
    """
    refs = run_git(root, "for-each-ref", "--format=%(refname:short)",
                   "refs/heads", "refs/remotes", timeout=t)
    if refs.returncode != 0:
        return False
    head = run_git(root, "symbolic-ref", "--quiet", "--short", "HEAD", timeout=t)
    current = head.stdout.strip() if head.returncode == 0 else ""
    up = run_git(root, "rev-parse", "--abbrev-ref", "@{upstream}", timeout=t)
    upstream = up.stdout.strip() if up.returncode == 0 else ""
    for name in refs.stdout.splitlines():
        name = name.strip()
        if name and name != current and name != upstream:
            return False
    return True


def _is_bootstrap(default: str | None, alone: bool) -> bool:
    """Both facts must agree before the side-branch guard stands down.

    A bootstrap is NOT merely "origin/HEAD is unset". A mature vault loses that
    ref too -- a pruned remote ref, a reclone, a hand-rolled `remote add` -- and
    treating the absence alone as a bootstrap removes the guard exactly where
    it is needed. Reproduced: a mature vault on a genuine side branch with
    three commits of its own and no origin/HEAD was committed AND pushed with
    no refusal at all.

    So: the default branch could not be determined **and** there is no other
    branch this clone could be supposed to be on. The third state -- "cannot
    say" -- is not a bootstrap, which refuses.

    The mirror of `_killed_rebase` and `_is_expirable`, and the same fail-safe
    direction for the same reason. Refusing a genuine bootstrap costs one
    confused new user an override that the refusal itself prints; passing a
    diverged mature vault is the outage.
    """
    return default is None and alone


def _refuse_off_default(root: Path, t: float, allow: str | None) -> str | None:
    """Refusal text when HEAD is not the default branch, or None.

    A clone left on a side branch is the state where captures look durable in
    ``git log`` and exist on no other machine: on the host that produced this
    issue, 59 commits accrued there and 53 reached no remote at all. Refusing
    costs one message; not refusing cost six weeks of invisible divergence.

    Answering "I cannot tell which branch I am on" is NOT a refusal: a detached
    HEAD is already caught by ``_interrupted_state`` upstream of this, and
    inventing a second refusal for it here would fire on states this check has
    no opinion about.
    """
    head = run_git(root, "symbolic-ref", "--quiet", "--short", "HEAD", timeout=t)
    if head.returncode != 0 or not head.stdout.strip():
        return None
    current = head.stdout.strip()
    if allow is not None and allow == current:
        return None
    default = _default_branch(root, t)
    if default is None:
        # An undetermined default is not on its own a licence to pass -- see
        # `_is_bootstrap`, which is where the two facts are weighed.
        if _is_bootstrap(default, _alone_in_its_history(root, t)):
            return None
        return (
            f"refusing to sync: HEAD is on '{current}' and the vault's default "
            "branch cannot be determined (no origin/HEAD, no "
            "init.defaultBranch), while this clone holds other branches -- so "
            "this may be stranding work. Restore the ref with `git remote "
            "set-head origin --auto`, or pass --branch "
            f"{current} to sync this branch deliberately"
        )
    if current == default:
        return None
    return (
        f"refusing to sync: HEAD is on '{current}', the vault syncs on "
        f"'{default}' — checkout the default branch, or pass --branch "
        f"{current} to sync a side branch deliberately"
    )
#: How long a lock must sit before age alone stops arguing for a live writer.
#: A real git write on this estate's slowest disk finishes in seconds; the lock
#: that caused the outage sat for 914,102 s (ten and a half days). Anything in
#: between is refused rather than guessed at.
STALE_LOCK_AGE_S = 600


def _lock_holder(lock: Path) -> bool | None:
    """Is a live process holding *lock* open?

    ``True`` held · ``False`` provably unheld · ``None`` cannot say.

    **The three states are the whole point, and `None` is not `False`.** The one
    destructive act in this module is deleting someone's lock, and a lock whose
    holder is still running means a real concurrent write: stealing it corrupts
    the index. So an unanswerable probe reads as "someone is working", never as
    "safe to delete".

    **Ownership comes from the kernel, not from the file.** Measured: a live
    ``index.lock`` caught mid-write holds no pid at all — git writes the new
    index into it, not a process id — so there is nothing in the file to read,
    and the pid-reuse hazard that would come with a recorded pid never arises.
    ``lsof`` reports whoever has the fd open *right now*, which is by definition
    a living process.

    Probe order, each with its semantics measured rather than assumed:

    * ``lsof -t`` — exit 0 with pids when held, exit 1 when not. Both directions
      verified on this platform.
    * GNU ``fuser`` — **only** when ``--version`` identifies psmisc. BSD
      ``fuser`` exits 0 for an unheld file, so on that implementation a "no
      owner" reading is indistinguishable from "owner"; it must never be read as
      evidence, and here it is not read at all.
    * otherwise ``None``.
    """
    if shutil.which("lsof"):
        try:
            r = _run_command(["lsof", "-t", str(lock)], text=True, timeout=_remaining(10))
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode == 0 and r.stdout.strip():
            return True
        if r.returncode == 1:
            return False
        return None                     # any other rc: lsof could not answer
    if shutil.which("fuser"):
        try:
            ver = _run_command(["fuser", "--version"], text=True, timeout=_remaining(10))
        except (OSError, subprocess.SubprocessError):
            return None
        if "psmisc" not in (ver.stdout + ver.stderr).lower():
            return None                 # BSD fuser: exit 0 proves nothing
        try:
            r = _run_command(["fuser", str(lock)], text=True, timeout=_remaining(10))
        except (OSError, subprocess.SubprocessError):
            return None
        if r.returncode == 0:
            return True
        if r.returncode == 1:
            return False
        return None
    return None


def _index_lock_state(git_dir: Path | None, *,
                      max_age_s: int = STALE_LOCK_AGE_S
                      ) -> tuple[Path, int, bool | None] | None:
    """``(path, age_s, holder)`` for a present ``index.lock``, else ``None``."""
    if git_dir is None:
        return None
    lock = git_dir / "index.lock"
    try:
        age = int(time.time() - os.path.getmtime(lock))
    except OSError:
        return None                     # absent, or vanished under us
    return lock, max(age, 0), _lock_holder(lock)


def _is_expirable(age: int, holder: bool | None, max_age_s: int) -> bool:
    """Both facts must agree before anything is deleted.

    Old **and** provably ownerless. Age alone is not enough — a slow write on a
    loaded SD card is old and live — and ownerlessness alone is not enough,
    because a probe run in the instant between git's ``open`` and its first
    write would report no holder for a lock that is about to be used.

    The mirror of ``_killed_rebase``'s shape, and the same fail-safe direction:
    ambiguity resolves to "leave it alone".
    """
    return age >= max_age_s and holder is False


@dataclass(frozen=True)
class CommitOutcome:
    """Which step ran and how it went — ``step`` is ``"add"`` or ``"commit"``.

    #157 specified ``commit_paths() -> CompletedProcess``, and that is not
    enough: `sync` must tell a failed STAGE (a refusal — name git's own message)
    from a failed COMMIT (`committed=False`, carry on), and recovering that from
    the returned process means reading argv. Two attempts at that were wrong —
    `run_git` injects a `-c user.name=…` prefix for `commit` only, so positions
    shift, and a membership test then depends on a test double populating
    ``args`` faithfully, which is a coupling between production logic and the
    fidelity of a stub. Naming the step removes the inference entirely.
    """

    step: str
    proc: subprocess.CompletedProcess

    @property
    def ok(self) -> bool:
        return self.proc.returncode == 0

    @property
    def error(self) -> str:
        """git's own message, or the exit code when it said nothing."""
        said = (self.proc.stderr or "").strip() or (self.proc.stdout or "").strip()
        return said[:200] if said else f"exit {self.proc.returncode}"


def commit_paths(root: Path, paths: Sequence[Path | str], message: str, *,
                 timeout: float | None = None, intent_to_add: bool = False) -> CommitOutcome:
    """``git add`` the NAMED paths and commit them. Returns the commit's result.

    The write door's one definition of "stage and commit": the identity
    fallback, the bounded invoker, and the add-failure-is-reported-not-swallowed
    rule (#157).

    **It stages and commits only what it is given**, so a capture cannot commit a
    half-finished file somebody else was editing in the same tree. ``paths`` must
    name something: there is no "everything" (``sync`` commits what the door
    staged, through :func:`commit_staged`).

    THE COMMIT TAKES THE SAME PATHSPEC AS THE ADD (#211): a bare `git commit`
    takes the whole index, so a change somebody else had already staged would
    ride into the door's commit, under the door's message. With the pathspec,
    the rest of the index stays as it was; if none of the named paths changed,
    the commit exits non-zero and commits nothing.

    With ``intent_to_add``, Git registers new names and stages the contents and
    deletions inside the path-limited commit. Thus an interrupted opt-in never
    leaves content staged for the next sync to mistake for a write-door change.

    THE CALLER DECIDES WHAT A FAILURE MEANS, which is why this returns the
    process rather than raising or returning a bool: for `sync` a failed commit
    is `committed=False`, for the write door it is a warning on a note that is
    already on disk. Collapsing those would force one of them to lie.
    """
    if not paths:
        raise ValueError("commit_paths needs the paths it commits")
    t = timeout if timeout is not None else DEFAULT_GIT_TIMEOUT
    pathspec = ["--", *[str(p) for p in paths]]
    add_flags = ("--intent-to-add", "--ignore-removal") if intent_to_add else ()
    added = run_git(root, "add", *add_flags, *pathspec, timeout=t)
    if added.returncode != 0:
        # Hand the ADD's failure back, not a commit that was never attempted:
        # naming the cause rather than the symptom is why sync stopped here too.
        return CommitOutcome("add", added)
    return CommitOutcome("commit", run_git(root, "commit", "-q", "-m", message, *pathspec, timeout=t,
                                           stdout_is_data=False))


def stage_paths(root: Path, paths: list[Path], *, timeout: float | None = None) -> subprocess.CompletedProcess:
    """``git add`` exactly the named paths, committing nothing: how a write that is
    not committed at once (``--no-commit``, `new`'s editor, `index --navigation`,
    `fleet add`, `init`) hands its files to the next :func:`sync`, which commits
    what is staged and nothing else."""
    t = timeout if timeout is not None else DEFAULT_GIT_TIMEOUT
    return run_git(root, "add", "--", *[str(p) for p in paths], timeout=t)


def commit_staged(root: Path, message: str, *, timeout: float | None = None) -> CommitOutcome:
    """Commit what is staged and nothing else: sync's own commit, and revert-run's."""
    t = timeout if timeout is not None else DEFAULT_GIT_TIMEOUT
    return CommitOutcome("commit", run_git(root, "commit", "-q", "-m", message, timeout=t,
                                           stdout_is_data=False))


def _status(root: Path, t: float, *, untracked: str = "normal",
            paths: list[str] | None = None) -> tuple[list[tuple[str, str, str]] | None, str]:
    """``(index, worktree, path)`` for every uncommitted path (under *paths*, when given),
    from one ``git status -z`` (a rename as a delete plus an add), and ``""``; or ``None``
    and git's own message.

    ``untracked`` is git's ``--untracked-files`` mode: ``normal`` keeps an untracked
    directory one entry ("dir/"), so a sync never walks one; ``all`` lists every file."""
    out = run_git(root, "status", "--porcelain=v1", "-z", "--no-renames",
                  f"--untracked-files={untracked}", *(["--", *paths] if paths else []), timeout=t)
    if out.returncode != 0:
        said = (out.stderr or out.stdout or "").strip()[:200]
        return None, said or f"exit {out.returncode}"
    return [(entry[0], entry[1], entry[3:]) for entry in out.stdout.split("\0") if len(entry) > 3], ""


def uncommitted_paths(root: Path, t: float, *, untracked: str = "all") -> list[str] | None:
    """Every path with an uncommitted change (staged, changed, deleted or untracked), sorted;
    None if unreadable."""
    entries, _said = _status(root, t, untracked=untracked)
    return None if entries is None else sorted({path for _x, _y, path in entries})


def _unstage(root: Path, paths: list[str], t: float) -> subprocess.CompletedProcess:
    """Take *paths* out of the index (back to HEAD's version, or out entirely when new);
    the files on disk are not touched."""
    if run_git(root, "rev-parse", "--verify", "-q", "HEAD", timeout=t).returncode == 0:
        return run_git(root, "reset", "-q", "HEAD", "--", *paths, timeout=t)
    return run_git(root, "rm", "--cached", "-q", "--", *paths, timeout=t)


def _outgoing_secret_names(root: Path, t: float) -> list[str] | None:
    """Secret-shaped file names that commits not yet on the remote add or change; None if unreadable."""
    out = run_git(root, "log", "--format=", "--name-only", "--no-renames", "--diff-filter=AMT", "-z",
                  "HEAD", "--not", "--remotes=origin", timeout=t)
    if out.returncode != 0:
        return None
    paths = {name.strip("\n") for name in out.stdout.split("\0") if name.strip()}
    # Each is matched by its file name without whitespace at either end (str.strip: a space, a
    # tab, a CR, an LF, a no-break space and the rest) and kept as it is: a file written from a
    # list with CRLF line ends gets a CR at the end of its name, and `id_rsa` with a space or a
    # CR before or after it is refused as `id_rsa` is.
    return sorted(path for path in paths if is_secret_name(PurePosixPath(path).name.strip()))


#: Each control character (ESC, CR, LF, TAB, NUL, DEL and the rest of Unicode category Cc)
#: and the Unicode line and paragraph separators, mapped to its Python escape (``\x1b``,
#: ``\r``, ``\n``, ``\u2028``): the characters that move a terminal's cursor or end a line.
_CONTROL_ESCAPES = {code: chr(code).encode("unicode_escape").decode("ascii")
                    for code in (*range(0x20), *range(0x7F, 0xA0), 0x2028, 0x2029)}


def escape_controls(text: str) -> str:
    """*text* for a terminal or a log line, each control character written as its escape
    (:data:`_CONTROL_ESCAPES`), so a file name in a message cannot move the cursor or start a
    line of its own. Every other character is kept as it is."""
    return text.translate(_CONTROL_ESCAPES)


def name_paths(shown: list[str], total: int | None = None) -> str:
    """Paths for a message: at most :data:`LEFT_BEHIND_SHOWN` of *shown*, then how many more
    there are of *total* (default: all of *shown*), each through :func:`escape_controls`."""
    total = len(shown) if total is None else total
    listed = [escape_controls(path) for path in shown[:LEFT_BEHIND_SHOWN]]
    rest = total - len(listed)
    return ", ".join(listed) + (f" and {rest} more" if rest > 0 else "")


def left_behind_line(result: SyncResult) -> str:
    """The left-behind files as one line, for the CLI's stderr and the hook log. It points at
    SYNC.yaml only when a file it shows is a note the opt-in could carry."""
    opt_in = (f", or list a note's directory in {SYNC_FILE}"
              if any(_opt_in_may_carry(rel) for rel in result.left_behind) else "")
    return (f"{result.left_behind_count} file(s) not committed, written outside the write door: "
            f"{name_paths(result.left_behind, result.left_behind_count)} "
            f"(a person commits them with git; or write them through the door{opt_in})")


#: The vault's opt-in for notes written outside the write door: ``paths:`` in the
#: hub's SYNC.yaml lists vault-relative directories whose notes `sync` commits
#: even though nothing staged them. No file, or no paths, opts nothing in. It is
#: read from the last commit, so an uncommitted edit cannot widen it, and a
#: person commits it with git: `sync` never does (it is not a vault file).
SYNC_FILE = "SYNC.yaml"
#: Never carried by the opt-in, wherever they sit: files an agent CLI or the
#: session brief reads as instructions (matched case-blind on the name). Nor is
#: anything under a dot directory (``.claude/``, ``.github/`` and the like), where
#: agent CLIs keep theirs (:func:`_opt_in_may_carry`).
NEVER_OPTED_IN = frozenset({"claude.md", "claude.local.md", "agents.md", "agents.override.md", "agent.md",
                            "gemini.md", "qwen.md", "conventions.md"})


def _opt_in_may_carry(rel: str) -> bool:
    """True when the opt-in may carry *rel* by its name: a note (``*.md``) that is not an
    instruction file and has no credential name."""
    path = PurePosixPath(rel)
    name = path.name.lower()
    return (name.endswith(".md") and name not in NEVER_OPTED_IN and may_commit(rel)
            and not any(part.startswith(".") for part in path.parts[:-1]))


def _opted_in_dirs(vault: Vault, t: float) -> tuple[list[str], str]:
    """The directories the committed SYNC.yaml opts in, and ``""``; or none and what is
    wrong with the file."""
    rel = (vault.shared / SYNC_FILE).relative_to(vault.root).as_posix()
    out = run_git(vault.root, "show", f"HEAD:{rel}", timeout=t)
    if out.returncode != 0:
        return [], ""            # not committed (or no commit yet): nothing is opted in
    try:
        data = yaml.safe_load(out.stdout)
    except yaml.YAMLError:
        return [], f"{rel} is not YAML"
    if data is None:
        return [], ""
    paths = data.get("paths") if isinstance(data, dict) else None
    if not isinstance(paths, list) or not all(isinstance(p, str) for p in paths):
        return [], f"{rel} needs `paths:`, a list of directories"
    dirs = []
    for raw in paths:
        name = raw.strip().rstrip("/")
        path = PurePosixPath(name)
        # One directory inside the vault, named by its path: never the vault itself once
        # normalized ("./." is "."), and never a pattern or pathspec magic.
        if (not path.parts or path.is_absolute() or ".." in path.parts
                or name.startswith(":") or any(ch in name for ch in "*?[")):
            return [], (f"{rel}: {raw!r} is not a directory inside the vault (one directory by "
                        "its path: not the vault itself, a pattern or a leading ':')")
        dirs.append(path.as_posix())
    return dirs, ""


def _index_overlaps(root: Path, new_files: list[str], t: float) -> set[str] | None:
    """New files with a tracked ancestor or descendant on this checkout."""
    listing = run_git(root, "ls-files", "--cached", "-z", timeout=t)
    if listing.returncode:
        return None
    # On a case-insensitive checkout Git can keep the old tracked spelling
    # and report a new path at a different spelling. Ask the filesystem to
    # resolve possible aliases, including composed/decomposed Unicode.
    def key(path: str) -> str:
        return unicodedata.normalize("NFD", path.casefold())

    def parents(path: str):
        while "/" in path:
            path = path.rsplit("/", 1)[0]
            yield path

    candidates: dict[str, set[str]] = {}
    for path in new_files:
        _remaining()
        for boundary in (path, *parents(path)):
            candidates.setdefault(key(boundary), set()).add(boundary)

    def aliases(index_name: str, name: str) -> bool:
        if index_name == name:
            return True
        parent = root
        for indexed, observed in zip(index_name.split("/"), name.split("/")):
            if indexed != observed:
                try:
                    info = (parent / indexed).lstat()
                    if not os.path.samestat(info, (parent / observed).lstat()):
                        return False
                    if info.st_nlink > 1 and not stat.S_ISDIR(info.st_mode):
                        # Hard links can have distinct names in the same directory.
                        names = os.listdir(parent)
                        if indexed in names and observed in names:
                            return False
                except (FileNotFoundError, NotADirectoryError):
                    return False
            parent = parent / observed
        return True

    tracked_files, tracked_dirs, seen_dirs = set(), set(), set()
    for path in listing.stdout.split("\0"):
        _remaining()
        if not path:
            continue
        for name in candidates.get(key(path), ()):
            if aliases(path, name):
                tracked_files.add(name)
        for parent in parents(path):
            if parent in seen_dirs:
                break  # this directory and all its ancestors were checked together
            seen_dirs.add(parent)
            for name in candidates.get(key(parent), ()):
                if aliases(parent, name):
                    tracked_dirs.add(name)
    conflicts = set()
    for path in new_files:
        _remaining()
        if path in tracked_dirs or any(parent in tracked_files for parent in parents(path)):
            conflicts.add(path)
    return conflicts


def _carried_by_opt_in(vault: Vault, entries: list[tuple[str, str, str]],
                       t: float) -> tuple[list[str], str, list[str], list[str]]:
    """The notes written outside the door that the vault's opt-in carries, ``""``, the notes
    it could not read, and the listed directories git could not list; or none, what is
    wrong with SYNC.yaml, and none.

    A changed, new or deleted note (``*.md``) under an opted-in directory travels,
    except: an instruction file (:func:`_opt_in_may_carry`); a credential-shaped name;
    a symbolic link (a tracked link that is deleted travels as a deletion); a note it
    cannot read, which it names instead; and a note that is reviewed (maturity verified
    or canonical) in its copy on disk OR in its last commit, so neither a reviewed note
    nor a change to one goes without the door. Each listed directory is listed on its
    own, so one that git cannot list (a NUL in its path, git's own failure) is named and
    the notes of the others still travel."""
    if not any(y != " " for _x, y, _p in entries):
        return [], "", [], []
    dirs, problem = _opted_in_dirs(vault, t)
    if problem or not dirs:
        return [], problem, [], []
    root = vault.root
    carried, new_files, unreadable, unlisted, seen = [], [], [], [], set()
    for listed in dirs:
        try:
            scoped, said = _status(root, t, untracked="all", paths=[listed])
        except (ValueError, OSError) as exc:  # a UnicodeError is a ValueError too
            scoped = None
            said = str(exc)
        if scoped is None:
            unlisted.append(f"{listed!r} ({said})")  # its notes stay on disk, left behind
            continue
        for x, y, rel in scoped:
            _remaining()  # a directory of new notes can be read without another Git call
            if rel in seen:
                continue  # under two listed directories
            seen.add(rel)
            path = root / rel
            if y == " " or not _opt_in_may_carry(rel):
                continue
            if y == "D" and any((root / parent).is_symlink() for parent in PurePosixPath(rel).parents):
                continue  # Git treats a replacement symlink as a file, even when it points to a directory
            try:
                mode = path.lstat().st_mode
            except FileNotFoundError:
                mode = None  # an ordinary deletion
            except NotADirectoryError:
                continue  # a replacement file blocks a tracked descendant
            except OSError:
                unreadable.append(rel)
                continue
            if mode is not None and not stat.S_ISREG(mode):
                continue  # Git treats a directory pathspec recursively
            try:
                copies = [path.read_text(encoding="utf-8", errors="replace")] if mode is not None else []
                if x != "?":
                    committed = run_git(root, "show", f"HEAD:{rel}", timeout=t)
                    if committed.returncode == 0:
                        copies.append(committed.stdout)
            except (OSError, UnicodeDecodeError):
                unreadable.append(rel)  # not carried: it stays on disk, left behind
                continue
            if any(_declares_reviewed(text) for text in copies):
                continue
            carried.append(rel)
            if x == "?":
                new_files.append(rel)
    if new_files:
        conflicts = _index_overlaps(root, new_files, t)
        if conflicts is None:
            return [], "could not check file/directory conflicts in the index", unreadable, unlisted
        carried = [rel for rel in carried if rel not in conflicts]
    return carried, "", unreadable, unlisted


def _navigation_for_replay(wt: Path, paths: list[str], t: float, *,
                           conflicted: bool) -> dict[str, str] | None:
    """Prove that every version is derived before replacing any of them (#181).

    Capture and navigation can be separate commits. Each stage may therefore
    list only a subset of the notes now present. Require a pure render of that
    subset, including the base when present. A header alone would discard
    carried descriptions, preserved links and other authored prose.
    """
    from .knowledge import index_entry
    from .navigation import is_derived_navigation, render_navigation
    from .schema import has_conflict_markers
    from .vault import _SKIP_NAMES, detect, is_within_root, note_tiers, parse_frontmatter

    if not paths or any(Path(p).name != "INDEX.md" for p in paths):
        return None
    wt = wt.resolve()
    vault = detect(wt)
    if not vault or vault.root != wt:
        return None

    rendered = {}
    for rel in paths:
        path = wt / rel
        directory = path.parent
        tier = next((tag for base, tag in note_tiers(vault)
                     if directory.is_relative_to(base)), None)
        if not tier or not is_within_root(path, wt) or not path.is_file():
            return None
        listing = run_git(wt, "ls-files", "--stage", "-z", "--",
                          str(Path(rel).parent), timeout=t)
        if listing.returncode:
            return None
        versions = {}
        entries = []
        for record in listing.stdout.split("\0"):
            if not record:
                continue
            metadata, name = record.split("\t", 1)
            mode, oid, stage = metadata.split()
            md = wt / name
            if md.parent != directory or md.suffix != ".md":
                continue
            if name == rel:
                if mode != "100644":
                    return None
                versions[stage] = oid
            elif md.name not in _SKIP_NAMES:
                if stage != "0" or not mode.startswith("100") or not is_within_root(md, wt):
                    return None
                text = md.read_text(encoding="utf-8")
                if has_conflict_markers(text):
                    return None
                fm, body = parse_frontmatter(text)
                entries.append(index_entry(fm, body, md, tier, wt))

        if conflicted:
            if set(versions) not in ({"2", "3"}, {"1", "2", "3"}):
                return None  # never decide a deletion
        elif set(versions) != {"0"}:
            return None
        for oid in versions.values():
            blob = run_git(wt, "cat-file", "blob", oid, timeout=t)
            if blob.returncode or not is_derived_navigation(vault, directory, entries, blob.stdout):
                return None
        rendered[rel] = render_navigation(vault, directory, {"entries": entries}).text
        if has_conflict_markers(rendered[rel]):
            return None
    return rendered


def _finish_navigation_replay(wt: Path, t: float) -> list[str] | None:
    """Continue only pure navigation conflicts. Return unresolved paths on failure."""
    from .locking import atomic_write_text

    affected: set[str] = set()
    pending = []
    try:
        while True:
            diff = run_git(wt, "diff", "--name-only", "--diff-filter=U", "-z", timeout=t)
            pending = [p for p in diff.stdout.split("\0") if p]
            if diff.returncode or not _navigation_for_replay(wt, pending, t, conflicted=True):
                return pending
            # Keep the upstream copy only in this throwaway tree. A later
            # pick can add more notes or stop on a real conflict.
            if run_git(wt, "checkout", "--ours", "--", *pending, timeout=t).returncode:
                return pending
            if stage_paths(wt, [Path(p) for p in pending], timeout=t).returncode:
                return pending
            affected.update(pending)
            if not run_git(wt, "rebase", "--continue", timeout=t, stdout_is_data=False).returncode:
                break

        pending = sorted(affected)
        final = _navigation_for_replay(wt, pending, t, conflicted=False)
        if not final:
            return pending
        changed = []
        for rel, text in final.items():
            if (wt / rel).read_text(encoding="utf-8") != text:
                atomic_write_text(wt / rel, text)
                changed.append(rel)
        if changed and not commit_paths(wt, changed, "sync: regenerate navigation", timeout=t).ok:
            return pending
        # Verify what Git actually committed before the live checkout can move.
        for rel, text in final.items():
            blob = run_git(wt, "cat-file", "blob", f"HEAD:{rel}", timeout=t)
            if blob.returncode or blob.stdout != text:
                return pending
        return None
    except (OSError, ValueError, TypeError, RecursionError):
        return pending


def _declares_reviewed(text: str) -> bool:
    """True when a note's frontmatter says it is reviewed (maturity verified or canonical)."""
    fm = parse_note(text)[0]
    return bool(fm) and is_reviewed(fm.get("maturity"))


def _reap_integration(root: Path, wt: Path | None, branch: str | None,
                      t: float) -> None:
    """Remove a throwaway worktree and its temporary branch. Never raises.

    CALLED FROM A `finally`, ON EVERY EXIT PATH, because the paths that most need
    it are the ones nobody planned to take — a conflict, a kill, an unexpected
    exception. A worktree left behind on each sync is a slow leak on the SD card
    whose failure is this estate's known outage cause, so "clean up on success"
    is the shape that fills the disk.

    Best-effort: a reap that raised would turn a reported conflict into a crash,
    and by the time it runs the live tree is already safe.
    """
    if wt is not None:
        try:
            run_git(root, "worktree", "remove", "--force", str(wt), timeout=t)
        except SyncError:
            pass
        if wt.exists():
            shutil.rmtree(wt, ignore_errors=True)
    if branch:
        try:
            run_git(root, "branch", "-D", branch, timeout=t)
        except SyncError:
            pass
    try:
        run_git(root, "worktree", "prune", timeout=t)
    except SyncError:
        pass


def _prune_stale_integrations(root: Path, t: float) -> None:
    """Sweep debris from a run that died where even the `finally` could not run —
    a SIGKILL, a reboot, a pulled plug. Called at the START of every sync, so a
    killed run's leftovers never accumulate across runs."""
    try:
        run_git(root, "worktree", "prune", timeout=t)
        listing = run_git(root, "branch", "--list", "tmp/integrate-*", timeout=t)
    except SyncError:
        return
    for line in (listing.stdout or "").splitlines():
        name = line.strip().lstrip("* ").strip()
        if name.startswith("tmp/integrate-"):
            try:
                run_git(root, "branch", "-D", name, timeout=t)
            except SyncError:
                pass


def _integrate_in_worktree(root: Path, t: float) -> tuple[bool, str, list[str]]:
    """Integrate the upstream WITHOUT ever rebasing the live tree (#158 phase 1).

    Returns ``(ok, detail, unmerged_paths)``.

    **THE LIVE TREE IS WHAT THE FLEET READS, AND THAT IS THE WHOLE POINT.** A
    rebase's first act is to check out the OTHER side's files, so anything that
    stops one leaves that tree half-rewritten. Measured 2026-09-09: a stopped
    rebase checked out the default branch's tree, and a fleet's manifest, charter
    and projects file — committed only on the side branch — were ABSENT FROM DISK
    from that moment. Three weeks later a system review reported the fleet as
    having no charter and no projects file, and **the fleet re-drafted both**.
    Nobody saw a deletion; they saw an absence and treated it as never-existed.

    So integration happens in a throwaway worktree that can be killed without
    consequence, and the live tree moves ONLY by fast-forward or by ONE
    `reset --keep` to a tip already built elsewhere.

    **`reset --keep`, NEVER `--hard`, and the refusal IS the safety property.**
    `--keep` declines rather than clobbering a local modification. `--hard` would
    discard a straggler write silently — this issue's own failure mode re-entering
    through its fix, since a file absent from disk is precisely what nobody
    notices. If a review ever argues for `--hard` because a reset refused, the
    refusal was correct and the remedy is for whoever wrote the local file to
    commit it (sync commits only what the write door staged).

    **ON LOCKING.** This assumes only what `sync()` already assumes: the caller
    holds `vault_write_lock` for the whole critical section. It adds no new
    locking and relies on none — the worktree lives OUTSIDE the vault root and
    the live tree is touched by exactly one command. That matters because the
    shell writer's `flock` is a NO-OP where the `flock` binary is absent (stock
    macOS; ravi on #1748), so anything here that depended on cross-process
    mutual exclusion would be depending on a lock that is not always taken.
    Nothing here does. The HEAD-did-not-move assertion below is the check that
    does not require a lock to be sound.
    """
    upstream = run_git(root, "rev-parse", "--abbrev-ref", "@{upstream}", timeout=t)
    if upstream.returncode != 0 or not upstream.stdout.strip():
        return True, "pull skipped: this branch has no upstream to rebase onto", []
    ref = upstream.stdout.strip()
    remote, _, rbranch = ref.partition("/")
    if not remote or not rbranch:
        return False, f"cannot read the upstream as <remote>/<branch> (got '{ref}')", []

    fetched = run_git(root, "fetch", remote, rbranch, timeout=t)
    if fetched.returncode != 0:
        said = (fetched.stderr or fetched.stdout).strip()[:200]
        return False, f"fetch failed: {said}", []

    start = run_git(root, "rev-parse", "HEAD", timeout=t).stdout.strip()
    up = run_git(root, "rev-parse", ref, timeout=t).stdout.strip()
    if not start or not up:
        return False, "could not resolve HEAD or upstream", []
    if start == up:
        return True, "", []
    if run_git(root, "merge-base", "--is-ancestor", up, start,
               timeout=t).returncode == 0:
        return True, "", []            # ahead: nothing to integrate

    # A plain BEHIND state fast-forwards on the live tree and builds NO worktree.
    # That is the common case and must stay cheap: a worktree per sync on a Pi's
    # SD card is a cost this design must not add to the ordinary path.
    if run_git(root, "merge-base", "--is-ancestor", start, up,
               timeout=t).returncode == 0:
        ff = run_git(root, "merge", "--ff-only", "-q", up, timeout=t)
        if ff.returncode != 0:
            said = (ff.stderr or ff.stdout).strip()[:200]
            return False, f"fast-forward failed: {said}", []
        return True, "", []

    # --- genuinely divergent: integrate OFF the live tree -------------------
    wt = Path(tempfile.mkdtemp(prefix=".claudron-integrate-", dir=str(root.parent)))
    shutil.rmtree(wt, ignore_errors=True)       # git creates it itself
    tmp_branch = f"tmp/integrate-{int(time.time())}"
    try:
        added = run_git(root, "worktree", "add", "--detach", str(wt), start, timeout=t)
        if added.returncode != 0:
            said = (added.stderr or added.stdout).strip()[:200]
            return False, f"could not create an integration worktree: {said}", []
        # git REFUSES to rebase a detached HEAD ("HEAD does not point to a
        # branch"), measured on the two-clone fixture — hence a temporary branch,
        # and a SHA target, since a detached worktree has no upstream of its own.
        sw = run_git(wt, "switch", "-c", tmp_branch, timeout=t)
        if sw.returncode != 0:
            said = (sw.stderr or sw.stdout).strip()[:200]
            return False, f"could not start the integration branch: {said}", []

        try:
            rebased = run_git(wt, "rebase", up, timeout=t, stdout_is_data=False)
        except SyncTimeout:
            # THE KILL PATH, and the reason this design exists: the live tree was
            # never touched, so there is nothing to abort, nothing to repair, and
            # no markers anywhere. The `finally` reaps the worktree.
            return False, ("integration killed at the timeout; the live tree was "
                           "never touched — no markers, nothing to repair"), []

        unmerged = _finish_navigation_replay(wt, t) if rebased.returncode else None
        if unmerged is not None:
            return False, ("integration conflicted; the live tree was never touched "
                           "(no markers) — resolve on the default branch and re-run: "
                           f"{name_paths(unmerged) or 'unknown paths'}"), unmerged

        tip = run_git(wt, "rev-parse", "HEAD", timeout=t).stdout.strip()
        if not tip:
            return False, "integration produced no tip", []

        # HEAD MUST NOT HAVE MOVED, asserted rather than assumed. The write lock
        # is held for the whole sync so a capture cannot have committed, and a
        # straggler shell write does not move HEAD — but a ref that changed
        # meaning is the one thing `reset --keep` cannot protect against, and
        # this check is sound whether or not any lock was actually taken.
        now = run_git(root, "rev-parse", "HEAD", timeout=t).stdout.strip()
        if now != start:
            return False, ("refusing to move the live tree: HEAD changed during "
                           f"integration ({start[:12]} -> {now[:12]})"), []

        kept = run_git(root, "reset", "--keep", tip, timeout=t)
        if kept.returncode != 0:
            said = (kept.stderr or kept.stdout).strip()[:200]
            return False, ("reset --keep refused, so the live tree is unchanged: "
                           f"{said} — commit the local change and re-run"), []
        return True, "", []
    finally:
        _reap_integration(root, wt, tmp_branch, t)


def sync(
    vault: Vault,
    *,
    pull: bool = True,
    push: bool = True,
    timeout: float | None = None,
    branch: str | None = None,
) -> SyncResult:
    """Commit → integrate (off the live tree) → push. Raises SyncError for
    environment problems; returns ok=False (with detail + quarantine list) when a
    conflict or push failure was left for the human.

    Every git op is bounded (``timeout`` or :data:`DEFAULT_GIT_TIMEOUT`): sync
    holds the vault write-lock across the whole critical section, and the lock
    can only be reclaimed when the holder exits — so a git that *hangs* (a gpg
    passphrase prompt on commit, a credential prompt or network stall on
    pull/push) rather than crashes must be forced to fail, or it would pin the
    lock and deadlock every concurrent capture on the machine."""
    root = vault.root
    t = timeout if timeout is not None else DEFAULT_GIT_TIMEOUT
    git_dir = _git_dir(root, t)
    if git_dir is None:
        raise SyncError(f"vault is not a git repository: {root}")

    result = SyncResult()

    # Hold the vault write-lock across the whole git critical section: a
    # commit or a rebase that rewrites working-tree files must not
    # interleave with a concurrent `capture` writing a note + index on the same
    # machine (the local-writer race the lock exists for; cross-machine
    # serialization still happens at the git layer below).
    def _done(res: SyncResult) -> SyncResult:
        """Record this attempt, then hand the result back.

        Every exit from the locked section goes through here, so the
        journal counts REFUSALS as attempts too -- a clone that has been
        refusing for a week and one nobody has asked to sync look identical
        without that, and telling them apart is the whole point of having a
        denominator (#149). `last_state` is `ok` or `refused` and nothing
        else; it is deliberately NOT the health door's verdict vocabulary,
        which describes a CLONE rather than an attempt.
        """
        _journal_write(root, ok=res.ok, state="ok" if res.ok else "refused")
        return res

    with vault_write_lock(vault):
        # Refuse to touch a repository that is mid-surgery, before writing
        # anything to it. A stopped rebase detaches HEAD, and a commit made on
        # a detached HEAD is reachable from no branch at all — which is how
        # four bots' work spent four hours one `--abort` away from vanishing,
        # while every check anyone ran reported the tree clean (#147).
        # Reporting and stopping is the whole remedy: repairing a stopped
        # rebase stays the human's call, exactly as on the conflict path below.
        # Sweep debris from a run that died where even the `finally` could not
        # run -- a SIGKILL, a reboot (#158 step 2). Runs every sync, before
        # anything else touches the tree, so a dead run's debris never outlives
        # the next one.
        # `worktree prune` only drops admin files for worktrees whose directory
        # is already gone, and the branch delete is scoped to `tmp/integrate-*`,
        # so it cannot touch an operator's own worktree or branch.
        _prune_stale_integrations(root, t)

        interrupted = _interrupted_state(root, git_dir, t)
        if interrupted:
            result.detail = (
                f"refusing to sync: {interrupted} — nothing was written; "
                "resolve the repository first"
            )
            return _done(result)

        # A side branch is refused BEFORE the commit below, not after: the
        # whole harm of a clone on the wrong branch is that it keeps
        # accumulating work nothing else can see, so a refusal that committed
        # first would add one more stranded commit each time it fired.
        off_default = _refuse_off_default(root, t, branch)
        if off_default:
            result.detail = off_default
            return _done(result)

        # A stale index.lock blocks every git WRITE while leaving every git
        # READ working, which is why the last one went unnoticed for ten days:
        # `status --porcelain` needs no lock and answers "merely dirty", so
        # sync blamed the dirty tree and never mentioned the lock. Checked
        # before the first write, and never past a live one.
        lock_state = _index_lock_state(git_dir)
        if lock_state is not None:
            lock, age, holder = lock_state
            if _is_expirable(age, holder, STALE_LOCK_AGE_S):
                try:
                    lock.unlink()
                except OSError as exc:
                    result.detail = (
                        f"refusing to sync: .git/index.lock is present "
                        f"(age {age}s, no owner) and could not be removed: "
                        f"{exc}; nothing was written"
                    )
                    return _done(result)
                expired_note = f"expired stale index.lock (age {age}s, no owner)"
            else:
                owner = {True: "held", False: "no owner", None: "unknown"}[holder]
                result.detail = (
                    f"refusing to sync: .git/index.lock is present (age {age}s, "
                    f"owner {owner}) — another git process may be running; "
                    "nothing was written"
                )
                return _done(result)
        else:
            expired_note = None

        # What this run did or refused that stays true whatever happens next:
        # an expired lock it removed, staged files it would not commit.
        standing: list[str] = [expired_note] if expired_note else []

        def _detail(text: str) -> str:
            """Compose a detail that never drops a repair we performed or a refusal we made.

            An expired lock is something this run DID, and it stays true
            whatever happens afterwards. Without composing, the next
            assignment overwrites it and a sync that silently repaired a
            ten-day wedge reports only its next problem -- which is the same
            class of silence this issue exists to end.
            """
            return "; ".join([*standing, text])

        # Commit what the write door staged, and nothing else. SINCE #157 THE
        # DOOR COMMITS ITS OWN NOTES; what is still staged here is a door write
        # that was not committed at once (`--no-commit`, a commit that failed,
        # `new`, `index --navigation`, `fleet add`, `init`). A file written
        # AROUND the door -- by hand, or by any process -- is never staged by
        # sync: it stays on disk, uncommitted, and is named in `left_behind`.
        # Git's index is the record of what the door wrote: adding to it takes
        # running git, not just writing a file.
        # One status read serves the whole step: what is staged (the index
        # column), what is refused, and what is left behind.
        entries, said = _status(root, t)
        if entries is None:
            # git's own message, never a re-read blaming the tree (the rule a
            # failed stage followed when sync still staged files itself).
            result.detail = _detail(f"could not read the tree's status ({said}); nothing was committed")
            return _done(result)
        if entries:
            staged = {path for x, _y, path in entries if x not in " ?!"}
            # Staged by hand or by the door, a credential-shaped name or a file
            # that is not a vault file is never committed here: it is taken out
            # of the index (the file on disk stays) and named. A staged deletion
            # adds nothing, so it is never refused.
            _ok, refused = split_commit_refusals(sorted(p for x, _y, p in entries if x not in " ?!D"))
            if refused:
                unstaged = _unstage(root, refused, t)
                if unstaged.returncode != 0:
                    said = (unstaged.stderr or unstaged.stdout or "").strip()[:200]
                    result.detail = _detail(f"refusing to commit {name_paths(refused)} and could not "
                                            f"unstage them: {said}; nothing was committed")
                    return _done(result)
                standing.append(f"not committed: {len(refused)} staged file(s) with a credential-shaped "
                                f"name or not a vault file ({name_paths(refused)}); unstaged, still on disk")
            committing = staged - set(refused)
            if committing:
                # "straggler(s)" rather than "change(s)" on purpose: the two commit
                # classes stay countable in `git log`, so "how many door writes
                # reached the net" is a number rather than an impression.
                outcome = commit_staged(
                    root, f"vault sync: {len(committing)} straggler(s) from {socket.gethostname()}", timeout=t)
                result.committed = outcome.ok
                if not outcome.ok:
                    why = " ".join(outcome.error.split())  # one line: the hook log takes it too
                    result.commit_error = (f"{why}; {len(committing)} staged file(s) stay staged "
                                           f"for the next sync: {name_paths(sorted(committing))}")
            door_failed = bool(committing) and not result.committed
            # The vault's opt-in, in a commit of its own (countable like the
            # door's): notes written outside the door under the paths it lists.
            carried, problem, unreadable, unlisted = (([], "", [], []) if door_failed
                                                      else _carried_by_opt_in(vault, entries, t))
            if problem:
                standing.append(f"nothing opted in: {problem}")
            if unreadable:
                standing.append(f"not opted in, could not be read: {name_paths(sorted(unreadable))}")
            if unlisted:
                standing.append(f"not opted in, could not be listed: {name_paths(unlisted)}")
            if carried:
                message = f"vault sync: {len(carried)} opted-in file(s) from {socket.gethostname()}"
                outcome = commit_paths(root, carried, message, timeout=t, intent_to_add=True)
                if outcome.ok:
                    result.committed = True
                else:
                    why = " ".join(outcome.error.split())
                    # A normal rejection also removes any intent-to-add names.
                    # Even if cleanup times out, their content remains unstaged.
                    unstaged = _unstage(root, carried, t)
                    kept = "" if unstaged.returncode == 0 else " (and they could not be unstaged)"
                    result.commit_error = (f"{why}; {len(carried)} opted-in file(s) not committed{kept}, "
                                           f"left behind: {name_paths(sorted(carried))}")
                    carried = []
            if carried:
                # The opt-in committed files the snapshot above still lists: read
                # again, and everything still uncommitted is left behind.
                fresh, _said = _status(root, t)
                left = (sorted({p for _x, _y, p in fresh}) if fresh is not None
                        else sorted(({p for _x, y, p in entries if y != " "} | set(refused)) - set(carried)))
            else:
                # Left behind: every change outside the index, and the refused files.
                left = sorted({p for _x, y, p in entries if y != " "} | set(refused))
            if left:
                result.left_behind = left[:LEFT_BEHIND_SHOWN]
                result.left_behind_count = len(left)

        if pull:
            # Files still on disk after the commit above (left behind, or a
            # commit that did not take) do NOT stop the pull. Integration runs
            # off the live tree, and the live tree moves only by a fast-forward
            # or one `reset --keep`: each refuses to move over a local file the
            # incoming change touches, names it, and keeps every other one.
            # Stopping here instead would stop every pull on a clone for as long
            # as one file written outside the door stays there.
            upstream = run_git(
                root, "rev-parse", "--abbrev-ref", "--symbolic-full-name",
                "@{upstream}", timeout=t,
            )
            if upstream.returncode != 0:
                # A branch that has never been pushed has nothing to rebase
                # onto. This is the ordinary first-push case, so the PUSH below
                # still runs — only the pull is skipped. The old `origin HEAD`
                # refspec hid this state entirely by rebasing onto the remote's
                # default branch instead.
                result.detail = _detail(
                    "pull skipped: this branch has no upstream to rebase onto"
                )
            else:
                # Integrate onto THIS branch's own upstream, never `origin HEAD`
                # (which resolves the remote's default branch and queued the
                # entire divergence on any non-default branch, #147).
                # Integration ALWAYS happens off the live tree (#158; the only
                # path since #193 retired the in-place `pull --rebase` and the
                # opt-in switch that guarded the change). A conflict or a kill
                # leaves the live tree byte-identical: no markers, no
                # half-rewritten files.
                try:
                    ok, detail_txt, unmerged = _integrate_in_worktree(root, t)
                except SyncTimeout as exc:
                    # A timeout OUTSIDE the worktree rebase (fetch, the plain
                    # fast-forward, the final reset) is still a reported result,
                    # never a raise past the failure handler (#147 defect 3).
                    left = _interrupted_state(root, git_dir, t)
                    result.detail = _detail(
                        f"{exc} — {left}; left for the human"
                        if left
                        else f"{exc} — repository left consistent"
                    )
                    return _done(result)
                if not ok:
                    result.detail = _detail(detail_txt)
                    # Quarantine names notes that COULD NOT BE INTEGRATED; the
                    # live tree carries no markers, so there is nothing to scan.
                    result.quarantined = list(unmerged)
                    return _done(result)
                if detail_txt:
                    result.detail = _detail(detail_txt)
                    return _done(result)
                result.pulled = True
                # A clean pull can still land markers committed elsewhere —
                # scan exactly what the pull changed (no-op pull: ORIG_HEAD
                # absent or equal to HEAD → zero files → zero reads).
                result.quarantined = scan_quarantine(
                    vault, paths=_changed_md(root, ["ORIG_HEAD..HEAD"])
                )

        if push:
            # Nothing with a credential-shaped name leaves this clone, whoever
            # committed it: commits not yet on the remote are read first.
            secrets = _outgoing_secret_names(root, t)
            if secrets is None:
                result.detail = _detail("push refused: could not read the file names in the commits "
                                        "not yet pushed")
            elif secrets:
                result.detail = _detail(f"push refused: commits not yet pushed add or change "
                                        f"{len(secrets)} file(s) with a credential-shaped name "
                                        f"({name_paths(secrets)}); take them out of those commits first")
            else:
                pushed = run_git(root, "push", "origin", "HEAD", timeout=t)
                result.pushed = pushed.returncode == 0
                if not result.pushed:
                    result.detail = _detail(f"push failed: {pushed.stderr.strip()[:200]}")

        # A clean run still has to SAY what it repaired or refused. Without this
        # the one outcome where the fix did its whole job -- expired the lock and
        # then succeeded -- is the one that reports nothing.
        if standing and not result.detail:
            result.detail = "; ".join(standing)

        # The success path's recording, still inside the lock -- `detail` is
        # final by here, and `ok` is derived from it.
        _done(result)

    return result


# ── the health door (#154) ────────────────────────────────────────────
#
# THE STATE NAMES ARE THE CONTRACT, not the implementation. Two consumers key
# on them -- the supervisor's doctor rung and the scheduled vault-sync job --
# and an implementation can be rewritten where a name that has been keyed on
# cannot. They are chosen once, here, and they are deliberately the vocabulary
# the repair doors already use (`_killed_rebase`, `_interrupted_state`,
# `_refuse_off_default`, `_index_lock_state`): a health door that invented a
# parallel naming would make "what sync refuses" and "what check reports" two
# things a reader has to translate between.

#: Verdicts in PRECEDENCE order -- the first whose condition holds wins, and
#: this tuple is the only place that order is written down.
#:
#: The S-table of the design doc maps onto it as:
#:
#: ===================================  ==================
#: state                                design-doc state
#: ===================================  ==================
#: ``unknown``                          (none -- see below)
#: ``stale-lock``                       S11
#: ``rebase-conflict``                  S8
#: ``rebase-killed``                    S9
#: ``merge``                            S10
#: ``detached``                         S7
#: ``side-branch``                      S5 and S6
#: ``dirty``                            S4
#: ``divergent``                        S13
#: ``behind``                           S3
#: ``ahead``                            S2
#: ``unreachable``                      S12 (only with ``reach=True``)
#: ``clean``                            S1
#: ===================================  ==================
#:
#: S5 and S6 share ``side-branch`` on purpose; the ``upstream`` field (a name
#: or ``None``) is what tells them apart, so thirteen states are thirteen
#: verdicts only because ``unknown`` is not one of the design's states.
#:
#: **``unknown`` is the one value with no S-row, and it is the important one.**
#: The S-table enumerates states of the CLONE. It has nothing to say about a
#: check that could not RUN -- git missing, a git call timing out -- and a
#: reader that cannot reach its source must never answer the same as one that
#: looked and found nothing wrong. Returning ``clean`` there would rebuild the
#: exact silence this door exists to end: for twelve days every probe on the
#: outage host reported the engine healthy.
CHECK_STATES = (
    "unknown",
    "stale-lock",
    "rebase-conflict",
    "rebase-killed",
    "merge",
    "detached",
    "side-branch",
    "dirty",
    "divergent",
    "behind",
    "ahead",
    "unreachable",
    "clean",
)

def pull_ff_only(vault: Vault, *, timeout: float | None = None) -> SyncResult:
    """Fetch the upstream and FAST-FORWARD onto it. Never commits, never rebases.

    THE NON-REWRITING PULL, for callers on a latency budget -- the hooks above
    all else. `sync(pull=True)` commits whatever is on disk and then integrates a
    diverged clone by a rebase (off the live tree since #193), and a budget that is right for
    latency is wrong for a history rewrite: the only two outcomes of a 2 s
    rebase on a busy host are "nothing to do" and "killed part-way". A killed
    replay detaches HEAD and leaves commits reachable from no branch. On the
    host that produced #156 that happened at 14:08:39 on 2026-09-09, one pick
    completed and 58 pending, and the tree sat that way until 20:22.

    Every write this does is bounded by construction rather than by the clock:
    `fetch` writes only under `.git/`, so killing it leaves the working tree
    untouched; `merge --ff-only` is a single ref-and-tree update with no replay
    to be interrupted half-way. That is what makes a 2 s budget honest here and
    dishonest for a rebase.

    NOT FAST-FORWARDABLE IS NOT AN ERROR. A clone with local commits is
    `ahead`, which is a legitimate state that the `--check` door reports and a
    scheduled reconciliation resolves. Returning ok=False would train every
    hook caller to log a degradation on a healthy vault, and #149 is about
    exactly that class of false signal. So: `pulled=False`, `ok=True`, and a
    detail that counts the commits awaiting reconciliation.

    THE FETCH NAMES THE UPSTREAM'S OWN REMOTE AND REF, never the default
    branch: on a clone whose HEAD tracks something else, fetching the default
    branch by name would leave `@{upstream}` stale and the following
    `merge --ff-only @{upstream}` would fast-forward onto a ref nobody
    refreshed -- a silent no-op that reads as success.

    Refusals are `sync()`'s, reused rather than restated: mid-surgery via
    :func:`_interrupted_state`, a side branch via :func:`_refuse_off_default`.
    Hooks never pass a branch, so a side-branch clone refuses here exactly as
    it does there -- one decision for that state, applied by every door that
    moves the tree.
    """
    root = vault.root
    t = timeout if timeout is not None else DEFAULT_GIT_TIMEOUT
    git_dir = _git_dir(root, t)
    if git_dir is None:
        raise SyncError(f"vault is not a git repository: {root}")

    result = SyncResult()

    # The same write lock `sync()` takes, for the same reason: a `merge
    # --ff-only` updates working-tree files and must not interleave with a
    # concurrent `capture` writing a note and an index on this machine.
    with vault_write_lock(vault):
        interrupted = _interrupted_state(root, git_dir, t)
        if interrupted:
            result.detail = (
                f"refusing to pull: {interrupted} — nothing was written; "
                "resolve the repository first"
            )
            return result

        # `allow=None`: a hook has no --branch to pass, and a door that only
        # fast-forwards is not a reason to relax the side-branch rule -- a side
        # branch is refused because work accrues where nothing else can see it,
        # which a fast-forward does not fix.
        off_default = _refuse_off_default(root, t, None)
        if off_default:
            result.detail = off_default
            return result

        upstream = run_git(root, "rev-parse", "--abbrev-ref", "@{upstream}", timeout=t)
        if upstream.returncode != 0 or not upstream.stdout.strip():
            # No tracking branch is a legitimate local-only vault, not a fault:
            # there is nothing to fast-forward onto and nothing to report.
            result.detail = ""
            return result
        ref = upstream.stdout.strip()
        remote, _, branch = ref.partition("/")
        if not remote or not branch:
            result.detail = (
                f"refusing to pull: cannot read the upstream as <remote>/<branch> "
                f"(got '{ref}')"
            )
            return result

        fetched = run_git(root, "fetch", remote, branch, timeout=t)
        if fetched.returncode != 0:
            result.detail = (
                f"fetch failed: {(fetched.stderr or fetched.stdout).strip()[:200]}"
            )
            return result

        merged = run_git(root, "merge", "--ff-only", "-q", ref, timeout=t)
        if merged.returncode == 0:
            result.pulled = True
            return result

        # Not fast-forwardable: count what is waiting rather than echoing git.
        # `ok` stays True -- see the docstring. The count is best-effort: a
        # number that cannot be read must not turn a healthy ahead state into a
        # failure, so it degrades to the state without the count.
        rev = run_git(root, "rev-list", "--count", f"{ref}..HEAD", timeout=t)
        n = rev.stdout.strip() if rev.returncode == 0 else ""
        result.pulled = False
        result.local_ahead = int(n) if n.isdigit() and int(n) > 0 else None
        return result


#: Where `sync()` records its outcome, so `check()` can answer "when did this
#: clone last sync successfully" -- the denominator a consumer needs to tell a
#: vault that is quietly failing from one nobody has asked to sync. Under
#: `.claudron/`, which is gitignored, and written by `sync()` alone.
SYNC_JOURNAL = "sync.json"


@dataclass
class CheckResult:
    """One read-only verdict about a vault clone's git state.

    ``detail`` is human-readable and is the ONLY field a consumer must not key
    on; it carries why a verdict is ``unknown``, which is a sentence rather
    than a category.
    """

    state: str = "unknown"
    branch: str | None = None
    default_branch: str | None = None
    upstream: str | None = None
    ahead: int | None = None
    behind: int | None = None
    uncommitted: int | None = None
    uncommitted_oldest_age_s: int | None = None
    lock_age_s: int | None = None
    interrupted: str | None = None
    last_sync_ok_at: str | None = None
    detail: str = ""

    @property
    def ok(self) -> bool:
        """``clean`` is the only healthy verdict. ``unknown`` is NOT ok -- that
        is the whole point of having it."""
        return self.state == "clean"

    def to_dict(self) -> dict:
        return {
            "check": True,
            "state": self.state,
            "branch": self.branch,
            "default_branch": self.default_branch,
            "upstream": self.upstream,
            "ahead": self.ahead,
            "behind": self.behind,
            "uncommitted": self.uncommitted,
            "uncommitted_oldest_age_s": self.uncommitted_oldest_age_s,
            "lock_age_s": self.lock_age_s,
            "interrupted": self.interrupted,
            "last_sync_ok_at": self.last_sync_ok_at,
            "detail": self.detail,
        }


def _journal_path(root: Path) -> Path:
    return root / ".claudron" / SYNC_JOURNAL


def _journal_read(root: Path) -> dict:
    """The sync journal, or an empty dict. Never raises: a health door that
    died on an unreadable optional file would be less available than the thing
    it reports on."""
    try:
        with open(_journal_path(root), encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _journal_write(root: Path, *, ok: bool, state: str) -> None:
    """Record this run's outcome. Called by `sync()` under the write lock it
    already holds, and by nothing else -- `check()` only ever reads.

    Best-effort by construction: a vault whose `.claudron/` cannot be written
    still syncs, and losing the denominator is not worth failing the numerator.
    """
    now = datetime.now(timezone.utc).isoformat()
    data = _journal_read(root)
    data["last_attempt_at"] = now
    data["last_state"] = state
    if ok:
        data["last_ok_at"] = now
    try:
        path = _journal_path(root)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        return


def _uncommitted(root: Path, t: float) -> tuple[int, int | None]:
    """``(count, oldest_age_s)`` over the paths `status --porcelain` lists.

    `--porcelain` needs no index lock, which is exactly why it kept answering
    for twelve days while every WRITE in the vault failed -- so this is a count
    of files, never evidence that the repository is writable.

    **`--no-optional-locks` is load-bearing, and the read-only pin is what
    found it.** A plain `git status` REFRESHES the index's stat cache and
    writes `.git/index` to do it -- measured: touch a tracked file, run
    `status`, and the index mtime moves, while the same command under
    `--no-optional-locks` leaves it alone. A live vault's files are touched
    constantly, so without the flag this door would write the index on
    essentially every call: the exact defect it was built to remove from
    `status --json`, rebuilt inside its replacement.
    """
    out = run_git(root, "--no-optional-locks", "status", "--porcelain", "-z", timeout=t)
    if out.returncode != 0:
        return 0, None
    # After -z each entry is `XY path`, the name as its bytes and never quoted; a rename or a copy
    # is followed by the path it came from, which is not counted.
    fields = iter(out.stdout.split("\0"))
    paths = []
    for entry in fields:
        if len(entry) > 3:
            paths.append(entry[3:])
            if {"R", "C"} & set(entry[:2]):
                next(fields, None)
    oldest: float | None = None
    now = time.time()
    for rel in paths:
        try:
            mtime = os.path.getmtime(root / rel)
        except OSError:
            continue                            # deleted, or an unreadable path
        age = now - mtime
        oldest = age if oldest is None else max(oldest, age)
    return len(paths), (int(oldest) if oldest is not None else None)


def check(vault: Vault, *, timeout: float | None = None,
          reach: bool = False) -> CheckResult:
    """A read-only, git-only verdict on one vault clone.

    **Read-only is the point, not a courtesy.** The door this replaces --
    `status --json` -- walks every note and WRITES the index on its way to an
    answer, so asking "is this healthy" mutated the thing being asked about and
    could not be run on a wedged or read-only tree. Every git command here is a
    query; nothing touches the index, the working tree or the journal. The
    test suite pins that rather than trusting this paragraph.

    **It answers offline.** No network call happens unless ``reach`` is passed,
    because the watchdog that polls this must not be gated on a remote being up.

    Raises :class:`SyncError` when the vault is not a git repository at all,
    which is what `sync()` already does for the same condition and what the CLI
    already maps to its environment-error exit. That is deliberately NOT a
    verdict: a directory that is not a clone has no clone-health to report, and
    inventing a state for it would put a second meaning into a vocabulary whose
    whole value is that consumers can key on it.
    """
    root = vault.root
    t = timeout if timeout is not None else DEFAULT_GIT_TIMEOUT
    last_ok = _journal_read(root).get("last_ok_at")

    def _unknown(why: str) -> CheckResult:
        return CheckResult(state="unknown", detail=why, last_sync_ok_at=last_ok)

    try:
        git_dir = _git_dir(root, t)
    except SyncError as exc:
        return _unknown(str(exc))
    if git_dir is None:
        raise SyncError(f"vault is not a git repository: {root}")

    r = CheckResult(last_sync_ok_at=last_ok)
    try:
        r.interrupted = _interrupted_state(root, git_dir, t)
        r.default_branch = _default_branch(root, t)

        head = run_git(root, "symbolic-ref", "--quiet", "--short", "HEAD", timeout=t)
        r.branch = head.stdout.strip() if head.returncode == 0 else None

        up = run_git(root, "rev-parse", "--abbrev-ref", "@{upstream}", timeout=t)
        r.upstream = up.stdout.strip() if up.returncode == 0 and up.stdout.strip() else None

        if r.upstream:
            # MEASURED, not assumed: `--left-right --count @{upstream}...HEAD`
            # prints LEFT then RIGHT, left being the upstream side (behind) and
            # right the HEAD side (ahead). Swapping the two would be a silent
            # contract bug -- every consumer would read a clone that needs a
            # pull as one that needs a push.
            counts = run_git(root, "rev-list", "--left-right", "--count",
                             "@{upstream}...HEAD", timeout=t)
            if counts.returncode == 0:
                parts = counts.stdout.split()
                if len(parts) == 2 and all(p.isdigit() for p in parts):
                    r.behind, r.ahead = int(parts[0]), int(parts[1])

        r.uncommitted, r.uncommitted_oldest_age_s = _uncommitted(root, t)

        lock = _index_lock_state(git_dir)
        if lock is not None:
            _, r.lock_age_s, _ = lock

        reachable: bool | None = None
        if reach:
            probe = run_git(root, "ls-remote", "--exit-code", "origin", "HEAD",
                            timeout=t)
            reachable = probe.returncode == 0

        killed = _killed_rebase(root, git_dir, t)
        # Only asked when the default branch could not be determined, and
        # only to tell a brand-new clone from a mature one that lost the
        # ref -- the same weighing `_refuse_off_default` does, through the
        # same predicate, so the health door and the refusal door cannot
        # disagree about one clone.
        alone = (r.default_branch is None) and _alone_in_its_history(root, t)
    except SyncError as exc:
        # A git call that could not complete. Everything gathered so far is
        # discarded rather than reported beside a verdict derived from a
        # partial read: a half-answer wearing a confident label is the failure
        # this vocabulary's `unknown` exists to prevent.
        return _unknown(str(exc))

    r.state = _verdict(r, killed=killed, reach=reach, reachable=reachable,
                      bootstrap=_is_bootstrap(r.default_branch, alone))
    return r


def _verdict(r: CheckResult, *, killed: bool, reach: bool,
             reachable: bool | None, bootstrap: bool = False) -> str:
    """The precedence in :data:`CHECK_STATES`, applied.

    Split out from :func:`check` so the ordering can be tested against a
    constructed result without a repository -- the gathering and the judging
    fail for different reasons and are worth being able to exercise apart.
    """
    # A LOCK IS REPORTED ON AGE ALONE, while `sync()` deletes one only when it
    # is also provably ownerless. The asymmetry is deliberate: the bar for
    # ACTING on a lock is higher than the bar for TELLING someone about it,
    # because deleting a live lock corrupts the index and mentioning one costs
    # nothing. Reporting only the provably-ownerless ones would go silent on a
    # wedged vault whose host has no way to name the holder -- which is how the
    # original lock sat for ten and a half days while every read kept working.
    # Young locks are ordinary concurrent writes and are not a verdict at all,
    # so a watchdog polling this does not flap.
    if r.lock_age_s is not None and r.lock_age_s >= STALE_LOCK_AGE_S:
        return "stale-lock"
    if r.interrupted and "rebase" in r.interrupted:
        return "rebase-killed" if killed else "rebase-conflict"
    if r.interrupted and "merge" in r.interrupted:
        return "merge"
    if r.branch is None:
        return "detached"
    if r.default_branch and r.branch != r.default_branch:
        return "side-branch"
    if r.default_branch is None and not bootstrap:
        # The default could not be determined AND this clone has other branches
        # beside it, so it may well be on the wrong one. `side-branch` rather
        # than a fourteenth state: the consumer's action is identical, and the
        # verdict matches what `sync` does with the same clone. A genuine
        # bootstrap -- one line of history, nothing beside it -- is not this.
        return "side-branch"
    if r.uncommitted:
        return "dirty"
    if r.ahead and r.behind:
        return "divergent"
    if r.behind:
        return "behind"
    if r.ahead:
        return "ahead"
    if reach and reachable is False:
        return "unreachable"
    return "clean"
