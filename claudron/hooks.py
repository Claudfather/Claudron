"""The hook pack: agent CLI lifecycle glue for the session loop (E2).

The adapter, not the protocol. What the loop promises — the four roles and
their owners, the pull-before-recall ordering, the single-prompt rule, the
budgets, and the composed-settings shape — is normative in
``CLI_CONTRACT.md`` §Session-loop protocol. This module implements the
engine's three of those roles; changes to what they promise PR the contract
first.

Three events, one contract: **hooks fail open**. A hook must never break a
session — on any error it emits nothing (SessionStart stdout is injected
into agent context verbatim), logs to ``.claudron/hooks.log`` (or the
user's temp dir when no vault resolves), and exits 0.

- SessionStart → ``sync --pull`` (hard timeout, offline fail-open) then
  the recall brief on stdout. Pull precedes recall or machine B briefs
  stale.
- SessionStart(source=compact) → the capture instruction once per session.
  PreCompact remains installed as a noninjecting structural ownership claim,
  so released front ends continue to defer on ``hook pre-compact``.
- SessionEnd → ``sync --push`` (fail open; nothing to inject).
"""

from __future__ import annotations

import hashlib
import json
import re
import os
import shlex
import stat
import sys
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import BinaryIO

from . import ops
from .locking import VaultLockTimeout, acquire_file_lock, limit_lock_wait
from .session import derive_project, recall, render_brief
from .sync import SyncError, escape_controls, left_behind_line, limit_sync_time, pull_ff_only, sync
from .vault import Vault, detect

RECALL_PROJECT_ENV = "CLAUDRON_RECALL_PROJECT"
RECALL_FLEET_ENV = "CLAUDRON_RECALL_FLEET"

SESSION_START_PULL_TIMEOUT = 2.0  # seconds — the SessionStart latency budget
SESSION_END_PUSH_TIMEOUT = 10.0  # Claude sync deadline, in seconds
CLAUDE_SESSION_END_HOST_TIMEOUT = 15
CODEX_SESSION_END_PUSH_TIMEOUT = 2.0
CODEX_SESSION_END_WORK_TIMEOUT = CODEX_SESSION_END_PUSH_TIMEOUT - 0.5  # reserve for process-group cleanup
CODEX_SESSION_END_HOST_TIMEOUT = 3  # native SessionEnd cap, including startup and cleanup


def _log(vault: Vault | None, event: str, message: str) -> None:
    """Append to hooks.log; never raise (logging failures stay silent —
    fail-open applies to the logger too). What the file's encoding cannot
    hold is written as a backslash escape: a file name that is not UTF-8
    arrives as a lone surrogate (byte 0xff is U+DCFF) and is written as
    ``\\udcff``. A control character in the message (an LF in a file name,
    say) is written as its escape too (:func:`~claudron.sync.escape_controls`),
    so each entry is one line."""
    try:
        if vault is not None:
            log_dir = vault.root / ".claudron"
            log_dir.mkdir(exist_ok=True)
            log_path = log_dir / "hooks.log"
        else:
            log_path = Path(tempfile.gettempdir()) / "claudron-hooks.log"
        stamp = datetime.now().isoformat(timespec="seconds")
        with log_path.open("a", errors="backslashreplace") as fh:
            fh.write(f"{stamp} [{event}] {escape_controls(message)}\n")
    except OSError:
        pass


#: The path a brief line ends with (an Unverified line adds `` · from <source>`` after it).
_RENDERED_PATH = re.compile(r"`([^`]+)`(?: · from .*)?$")


def _session_id(payload: dict) -> str | None:
    """The hook payload's ``session_id``, when it is a string (the ops log keys a directory on it)."""
    sid = payload.get("session_id")
    return sid if isinstance(sid, str) and sid else None


def _stdin_payload() -> dict | None:
    """Agent CLI hook input (JSON on stdin); tolerate anything."""
    try:
        raw = sys.stdin.read()
        value = json.loads(raw) if raw.strip() else {}
        return value if isinstance(value, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


@limit_lock_wait(SESSION_START_PULL_TIMEOUT)
def session_start_brief(vault: Vault, session_id: str | None = None,
                        serve: Callable[[str], bool] | None = None) -> str:
    """The order-sensitive SessionStart composition: bounded pull, THEN
    recall (pull must precede recall or machine B briefs stale — the
    epic's acceptance-test invariant). The session-layer seam both the
    hook and any future door (E3) call; sync degradation never blocks
    the brief. An adapter may deliver it with ``serve``, returning false to skip
    a duplicate and its recall.served event."""
    try:
        # FAST-FORWARD ONLY, never `sync(pull=True)` (#156). That call commits
        # whatever is on disk and then rebases in the live tree, on THIS budget
        # -- and SessionStart pulls on every source, including resume and fork, so
        # a long-running bot rewrote its own vault at an unpredictable moment
        # mid-session. A 2 s budget has exactly two outcomes against a rebase:
        # nothing to do, or killed part-way with HEAD detached. `fetch` writes
        # only under `.git/` and `merge --ff-only` is one ref-and-tree update,
        # so the same budget is honest here.
        result = pull_ff_only(vault, timeout=SESSION_START_PULL_TIMEOUT)
        if not result.ok:
            _log(vault, "session-start", f"pull --ff-only degraded: {result.detail}")
        elif result.local_ahead:
            # NOT a degradation: an ahead clone is a legitimate state that the
            # scheduled reconciliation door resolves. Logged so the operator of
            # a fleet that has not armed that door can SEE the divergence
            # accumulating rather than only find it later.
            _log(
                vault, "session-start",
                f"not fast-forwardable: {result.local_ahead} local commit(s) await "
                "reconciliation (a scheduled door resolves this; the tree was "
                "not rewritten)",
            )
        if result.quarantined:
            _log(
                vault, "session-start",
                f"quarantined this pull: {', '.join(result.quarantined)}",
            )
    except (SyncError, VaultLockTimeout) as exc:
        _log(vault, "session-start", f"pull --ff-only skipped: {exc}")
    # Re-detect after the pull: Vault is a frozen snapshot, and a pull can
    # introduce whole tiers (a project dir first created on another
    # machine) that the pre-pull snapshot — and any index built from it —
    # cannot see. Caught live: machine B's first brief about a project
    # born on machine A came back empty.
    vault = detect(vault.root) or vault
    project = os.environ.get(RECALL_PROJECT_ENV, "").strip()
    fleet = os.environ.get(RECALL_FLEET_ENV, "").strip()
    if project or fleet:
        data = recall(vault, project=project or None, fleet=fleet or None, restrict_tiers=True)
    else:
        data = recall(vault, project=derive_project(vault_root=vault.root))
    brief = render_brief(data)
    if serve is not None and not serve(brief):
        return ""
    # The session's ops log (#200 §5): what this session was shown, trusted apart from unreviewed. Only
    # what the brief kept: the budget drops notes, and each rendered line ends with its `path`.
    # Each rendered note line ENDS with its backticked path; a path quoted in a summary doesn't count.
    rendered = {m.group(1) for line in brief.splitlines() if (m := _RENDERED_PATH.search(line))}

    def shown(entries: list[dict], trust: str | None = None) -> list[str]:
        return [e["path"] for e in entries if (trust is None or e.get("trust") == trust) and e["path"] in rendered]

    notes = data.get("notes") or []
    ops.record(vault, "recall.served", session_id=session_id, project=data.get("project"),
               trusted=shown(notes, "trusted"), drafts=shown(notes, "draft"),
               unverified=shown(data.get("unverified") or []))
    return brief


def _session_key(vault: Vault, sid: str | None, agent_cli: str) -> str | None:
    if sid is None or ops._ID_RE.fullmatch(sid) is None:
        return None
    fields = json.dumps([str(vault.root.resolve()), agent_cli, sid]).encode()
    return hashlib.sha256(fields).hexdigest()


def _brief_receipt_path(key: str) -> Path | None:
    """A per-user temporary directory keeps other local users out of receipt state."""
    uid = os.getuid() if hasattr(os, "getuid") else None
    directory = Path(tempfile.gettempdir()) / (f"claudron-briefs-{uid}" if uid is not None else "claudron-briefs")
    directory.mkdir(mode=0o700, exist_ok=True)
    info = directory.lstat()
    if not stat.S_ISDIR(info.st_mode) or (uid is not None and (info.st_uid != uid or info.st_mode & 0o077)):
        return None
    return directory / key


@contextmanager
def _locked_brief_receipt(key: str | None) -> Iterator[BinaryIO | None]:
    """Lock this session's digest across comparison, stdout flush and update."""
    with ExitStack() as files:
        receipt = None
        if key is not None:
            try:
                path = _brief_receipt_path(key)
                if path is not None and not path.is_symlink():
                    flags = os.O_RDWR | os.O_CREAT | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0)
                    fd = os.open(path, flags, 0o600)
                    stream = files.enter_context(os.fdopen(fd, "r+b", buffering=0))
                    if stat.S_ISREG(os.fstat(fd).st_mode):
                        with limit_lock_wait(0.25):
                            acquire_file_lock(fd)
                        receipt = stream
            except OSError:
                pass
        yield receipt


def _emit_brief(brief: str, key: str | None, restored: bool) -> bool:
    """Flush before remembering the digest. Unusable state permits delivery."""
    digest = hashlib.sha256(brief.encode()).hexdigest().encode("ascii")
    with _locked_brief_receipt(key) as receipt:
        if restored and receipt is not None:
            try:
                if receipt.read(len(digest) + 1) == digest:
                    return False
            except OSError:
                pass
        if brief:
            print(brief, flush=True)
        if receipt is not None:
            try:
                receipt.seek(0)
                receipt.write(digest)
                receipt.truncate()
            except OSError:
                pass
    return True


def hook_session_start(vault: Vault, payload: dict, *, agent_cli: str = "claude") -> int:
    """Emit the session brief on stdout (fail-open, like every hook)."""
    sid = _session_id(payload)
    key = _session_key(vault, sid, agent_cli)
    restored = payload.get("source") in ("resume", "fork")
    session_start_brief(vault, sid, lambda brief: _emit_brief(brief, key, restored))
    prompt = capture_prompt(vault, payload, agent_cli)
    if prompt:
        print(prompt)
    return 0


def capture_prompt(vault: Vault, payload: dict, agent_cli: str) -> str:
    """Claim one compact-start prompt atomically; no claim means no injection.

    A hashed key avoids path traversal and namespaces the same native SID by
    vault and agent CLI. Markers remain temporary, like the earlier hook's
    once-per-session state; this adds no vault layout requirement.
    """
    if payload.get("source") != "compact":
        return ""
    key = _session_key(vault, _session_id(payload), agent_cli)
    if key is None:
        return ""
    marker = Path(tempfile.gettempdir()) / ("claudron-capture-" + key)
    try:
        fd = os.open(marker, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        os.close(fd)
    except FileExistsError:
        return ""
    except OSError as exc:
        _log(vault, "session-start", f"capture prompt claim skipped: {exc}")
        return ""
    return (
        "After compaction: distill the durable findings retained from this session "
        "through your capture door — your capture skill if you have one, otherwise "
        "`claudron capture --stdin` (the finding as JSON on stdin, never interpolated "
        "into --body). Capture only what the retained context supports; do not invent "
        "discarded details. Dedup routes a near-duplicate to the note that already "
        "covers it rather than twinning it."
    )


def hook_pre_compact(vault: Vault, payload: dict, *, agent_cli: str = "claude") -> int:
    """Noninjecting ownership identity retained for structural consumer deferral.

    Capture instructions are delivered on SessionStart(source=compact), whose
    stdout reaches the post-compaction model request on both measured hosts.
    """
    return 0


def hook_session_end(vault: Vault, payload: dict, *, agent_cli: str = "claude") -> int:
    """Push the session's vault changes; fail open (nothing to inject)."""
    try:
        timeout = CODEX_SESSION_END_PUSH_TIMEOUT if agent_cli == "codex" else SESSION_END_PUSH_TIMEOUT
        work_timeout = CODEX_SESSION_END_WORK_TIMEOUT if agent_cli == "codex" else timeout
        with limit_sync_time(work_timeout):
            result = sync(vault, pull=False, push=True, timeout=timeout)
        ops.record(vault, "sync.push", session_id=_session_id(payload), ok=result.ok, detail=str(result.detail or ""))
        if not result.ok:
            _log(vault, "session-end", f"sync --push degraded: {result.detail}")
        if result.left_behind_count:
            _log(vault, "session-end", f"sync --push left behind: {left_behind_line(result)}")
        if result.commit_error:
            _log(vault, "session-end", f"sync --push commit failed: {result.commit_error}")
    # Deliberate, not a residual guard the boundary makes redundant: a
    # vault without a working git setup raises SyncError on every push, so
    # this is the expected-degradation logger ("skipped", symmetric with the
    # pull side's catch in session_start_brief) — the boundary's "failed
    # open" line stays reserved for genuinely unanticipated failures.
    except SyncError as exc:
        _log(vault, "session-end", f"sync --push skipped: {exc}")
    return 0


def run_hook(event: str, vault: Vault | None, *, agent_cli: str = "claude") -> int:
    """THE fail-open boundary: whatever goes wrong inside a handler —
    including exception classes the inner guards never anticipated — a
    hook exits 0 with nothing on stdout. One guard at the boundary
    instead of per-call try blocks of mismatched breadth (a PermissionError
    from the git layer escaped the narrow SyncError catch and would have
    broken the session). The boundary also owns the wire prologue every
    handler used to repeat: drain the stdin payload, then no-op (exit 0)
    when no vault resolved."""
    try:
        payload = _stdin_payload()
        if payload is None:
            _log(vault, event, "invalid hook input — nothing to do")
            return 0
        if vault is None:
            _log(None, event, "no vault resolvable — nothing to do")
            return 0
        return _HOOK_HANDLERS[event](vault, payload, agent_cli=agent_cli)
    except Exception as exc:
        _log(vault, event, f"hook failed open: {exc!r}")
        return 0


_HOOK_HANDLERS = {
    "session-start": hook_session_start,
    "pre-compact": hook_pre_compact,
    "session-end": hook_session_end,
}

HOOK_EVENTS = tuple(sorted(_HOOK_HANDLERS))


#: Claude Code event -> the engine's `hook <event>` dispatch verb, in the
#: snippet's order. `settings_snippet` renders from it, `merge_settings` keys
#: its replace-not-append rule on it, and doctor's hook checks (#204) walk it,
#: so all three agree on which events the loop needs.
SNIPPET_EVENTS = {
    "SessionStart": "session-start",
    "PreCompact": "pre-compact",
    "SessionEnd": "session-end",
}


def settings_snippet(executable: str, vault_root: str, *, agent_cli: str = "claude") -> dict:
    """The selected agent CLI hooks block (Claude remains the default).

    Absolute-path commands (venv/pipx installs survive hook context, where
    PATH may not), each naming its vault with the global ``--vault`` (#183):
    walk-up binds only a directory carrying ``.claudron-vault``, so a session
    started outside the vault finds it only by an address. ``--vault`` goes
    before ``hook <event>``, the identity suffix ``merge_settings`` keys on.
    The vault root is shell-quoted when it needs it, because Claude Code runs
    the command through a shell. The executable is NOT quoted: it is a command
    prefix, and :func:`resolve_executable` falls back to the multi-word
    ``<python> -m claudron.cli``, which quoting would turn into one word."""
    if agent_cli not in ("claude", "codex"):
        raise ValueError(f"unsupported agent CLI: {agent_cli}")
    selector = " --agent-cli codex" if agent_cli == "codex" else ""
    prefix = f"{executable}{selector} --vault {shlex.quote(vault_root)}"

    def entry(event_cmd: str) -> list[dict]:
        command = {"type": "command", "command": f"{prefix} hook {event_cmd}"}
        if event_cmd == "session-end":
            command["timeout"] = (CODEX_SESSION_END_HOST_TIMEOUT if agent_cli == "codex"
                                  else CLAUDE_SESSION_END_HOST_TIMEOUT)
        return [
            {
                "matcher": "",
                "hooks": [command],
            }
        ]

    return {"hooks": {event: entry(cmd) for event, cmd in SNIPPET_EVENTS.items()}}


def default_settings_path(agent_cli: str = "claude") -> Path:
    """The settings file `hooks install --write` writes when not given
    `--settings`, and so the one `doctor` checks by default (#204)."""
    if agent_cli == "codex":
        return Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex") / "hooks.json"
    return Path.home() / ".claude" / "settings.json"


def settings_shape_error(data: object) -> str | None:
    """Why `merge_settings` cannot merge into *data*, or None when it can.

    It checks only what the merge reads: a JSON object, its `hooks` (when
    present) an object, and each event in `SNIPPET_EVENTS` (when present) a
    list of objects whose own `hooks` is a list of objects. Other events are
    never touched, so their shape is not the install's to refuse."""
    if not isinstance(data, dict):
        return "not a JSON object"
    if "hooks" not in data:
        return None
    hooks = data["hooks"]
    if not isinstance(hooks, dict):
        return "its `hooks` is not an object"
    for event in SNIPPET_EVENTS:
        if event not in hooks:
            continue
        groups = hooks[event]
        if not isinstance(groups, list):
            return f"its `hooks.{event}` is not a list"
        for group in groups:
            if not isinstance(group, dict):
                return f"`hooks.{event}` holds an entry that is not an object"
            inner = group.get("hooks", [])
            if not isinstance(inner, list) or not all(isinstance(h, dict) for h in inner):
                return f"`hooks.{event}` holds an entry whose `hooks` is not a list of objects"
    return None


def read_settings(path: Path) -> tuple[dict | None, str | None]:
    """A settings file as `merge_settings` can use it: (settings, None), or
    (None, why) when it cannot, and ({}, None) when there is no file yet.

    `hooks install --write` refuses every file this cannot use, and `doctor`
    calls exactly those files unparseable (D009), through this one reader, so
    the remedy either one names is true of the other (#205)."""
    if not path.exists():
        return {}, None
    if not path.is_file():
        return None, "not a regular file"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, str(exc)
    why = settings_shape_error(data)
    return (None, why) if why else (data, None)


@dataclass(frozen=True)
class HookCommand:
    """A claudron hook command read back into its parts (#204)."""

    prefix: str  # the executable, as written: a command prefix
    vault: str | None  # the recorded `--vault` address, or None if it names none
    canonical: bool  # `settings_snippet` renders exactly this command from them
    agent_cli: str = "claude"


def parse_hook_command(command: str, event_cmd: str) -> HookCommand | None:
    """Read a hook command back into its executable prefix and `--vault`
    address, or return None when it is not a claudron hook for *event_cmd*.

    It is one when it ends in ``hook <event_cmd>``, the identity rule
    `merge_settings` keys on. It is *canonical* when `settings_snippet` would
    render exactly this string from the parts read. Anything else (an entry
    from before #183, `--vault=PATH`, stray spacing) is read best-effort from
    its shell words, so doctor can say what it found."""
    suffix = f"hook {event_cmd}"
    if not command.endswith(suffix):
        return None
    marker, start = " --vault ", 0
    while (i := command.find(marker, start)) != -1:
        start = i + 1
        prefix, rest = command[:i], command[i + len(marker):]
        if not prefix or prefix != prefix.strip() or not rest.endswith(" " + suffix):
            continue
        try:
            words = shlex.split(rest[: -len(suffix) - 1])
        except ValueError:
            continue
        if (len(words) == 1
                and f"{prefix} --vault {shlex.quote(words[0])} {suffix}" == command):
            agent_cli = "codex" if prefix.endswith(" --agent-cli codex") else "claude"
            if agent_cli == "codex":
                prefix = prefix[:-len(" --agent-cli codex")]
            return HookCommand(prefix, words[0], True, agent_cli)
    try:
        words = shlex.split(command)
    except ValueError:
        words = command.split()
    vault, at = None, len(words) - 2
    for k, word in enumerate(words):
        if word == "--vault" and k + 1 < len(words):
            vault, at = words[k + 1], k
            break
        if word.startswith("--vault="):
            vault, at = word[len("--vault="):], k
            break
    return HookCommand(" ".join(words[:at]), vault, False)


def _is_claudron_hook(entry: dict, event_cmd: str) -> bool:
    """A claudron hook's identity is (event, ours) — NOT the literal
    command string. Keying on the full path made a moved venv/pipx path
    append a duplicate entry instead of replacing the stale one (the
    exact portability scenario absolute paths exist for)."""
    return any(
        str(h.get("command", "")).endswith(f"hook {event_cmd}")
        for h in (entry.get("hooks") or [])
    )


def merge_settings(settings: dict, snippet: dict) -> dict:
    """Merge the snippet's hook entries into existing settings without
    touching anything else. Idempotent, and self-replacing: a prior
    claudron entry for the same event is replaced (stale executable
    paths don't accumulate); foreign entries are never touched."""
    merged = dict(settings)
    hooks = dict(merged.get("hooks") or {})
    for event, entries in snippet["hooks"].items():
        event_cmd = SNIPPET_EVENTS[event]  # the one event map: the snippet was rendered from it
        kept = [
            e for e in (hooks.get(event) or [])
            if not _is_claudron_hook(e, event_cmd)
        ]
        hooks[event] = kept + entries
    merged["hooks"] = hooks
    return merged


def resolve_executable() -> str:
    """Absolute claudron invocation for hook commands: the console script
    beside the interpreter when present, else `python -m claudron.cli`."""
    exe_dir = Path(sys.executable).parent
    script = exe_dir / "claudron"
    if script.is_file() and os.access(script, os.X_OK):
        return str(script)
    return f"{sys.executable} -m claudron.cli"
