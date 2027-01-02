"""The write engine: compose, validate, dedup, write — one path in.

The shared seam the roadmap names (cycle-1): `claudron capture` (CLI) and
`claudron new` (its composer) go through this module, so N writers get one
validate/dedup implementation; E3's future MCP `claudron_write` will join
them. Nothing writes a note into a vault except through here.

Dedup **routes, never hard-rejects**: a near-duplicate becomes a
``suggest_update``/``suggest_supersede`` result returned to the caller —
a silent-drop gate would also drop the contradicting updates curation
exists to catch (roadmap E3 contract).

The write path also *maintains* the index: after a note lands, its entry
is appended and ``index.json`` rewritten last (mtime ≥ the note's), so the
next write loads the index instead of rebuilding it. Without this, every
capture stales the index and fleet writes degrade to Θ(vault) each —
Θ(N²) over a vault's life.
"""

from __future__ import annotations

import os
import json
from dataclasses import asdict, dataclass, field
from datetime import date
from pathlib import Path
from typing import Callable

import yaml

from .knowledge import (
    build_resolution_index,
    ensure_index,
    index_entry,
    record_index_write,
    resolve_target,
    wikilink_targets,
    write_index,
)
from . import ops
from .runs import check_run_id, trailer
from .tags import canonicalize
from .locking import atomic_write_text, vault_write_lock
from .schema import (
    _LOAD_ERRORS,
    DEDUP_EXEMPT,
    HOMES,
    MATURITY_VALUES,
    STATUS_VOCAB,
    TYPE_DIRS,
    TYPES,
    Finding,
    claimed_names,
    is_person_note,
    is_reviewed,
    content_fingerprint,
    vocab_value,
    parse_note,
    set_frontmatter_field,
    slugify,
    validate_note,
)
from .vault import PERSONAL_HUB, Vault, is_within_root


class ScopeError(Exception):
    """A write refused before composition: unregistered fleet, or a path/
    scope that escapes the vault root. Not a schema Finding — the CLI maps
    it to a usage error (exit 2), the MCP layer to its error payload."""


class PersonEditError(ScopeError):
    """An edit of a person note without the user's assertion (#200 §2)."""


class ReviewedEditError(ScopeError):
    """An edit of a reviewed note (verified or canonical) without the user's assertion."""


@dataclass
class WriteResult:
    """The engine's uniform outcome — one shape for every door.

    ``action`` is E3's approval-frozen wire vocabulary:
    created | updated | suggest_update | suggest_supersede | rejected.
    ``errors`` is non-empty exactly when action == "rejected" (validation
    Findings; nothing was written). ``to_dict()`` is the MCP payload.
    """

    action: str
    path: str  # written/updated note, or the existing note for suggestions
    reason: str
    errors: list[Finding] = field(default_factory=list)
    #: Non-fatal Findings on a note that WAS written (#157). The note is on
    #: disk; something about its surroundings is worth saying. Distinct from
    #: ``errors``, which is non-empty exactly when nothing was written — so a
    #: consumer must never treat a warning as a reason to retry the write.
    warnings: list[Finding] = field(default_factory=list)
    #: A forced ``created`` only: the live note the duplicate check found, a path
    #: like a suggestion's ``path``. ``to_dict()`` leaves it out when unset.
    duplicate_of: str | None = None

    @property
    def written(self) -> bool:
        """True iff a note actually landed. The load-bearing signal every door
        reports: a ``suggest_*`` dedup route (and ``rejected``) *succeeds* having
        written nothing, so a consumer must branch on this, not on ok/exit
        (CLI_CONTRACT.md). Lives on the shared type so the CLI and a future
        MCP ``claudron_write`` can't drift on the string match."""
        return self.action in ("created", "updated")

    def to_dict(self) -> dict:
        data = asdict(self)
        data["errors"] = [f.to_dict() for f in self.errors]
        data["warnings"] = [f.to_dict() for f in self.warnings]
        data["written"] = self.written
        if self.duplicate_of is None:
            del data["duplicate_of"]
        return data


def _rejected(findings: list[Finding]) -> WriteResult:
    return WriteResult(
        action="rejected",
        path="",
        reason=f"{len(findings)} validation error(s); nothing written",
        errors=findings,
    )


def yaml_scalar(value: str) -> str:
    """Quote a string for hand-assembled frontmatter unless it round-trips
    through the real YAML parser as the identical string (implicit typing:
    bare `true`/`0`/dates become non-strings). json.dumps output is valid
    double-quoted YAML."""
    if value != value.strip():
        return json.dumps(value)
    try:
        parsed = yaml.safe_load(value)
    except _LOAD_ERRORS:  # not only YAMLError: a bare 2026-13-45 raises ValueError
        return json.dumps(value)
    if isinstance(parsed, str) and parsed == value:
        return value
    return json.dumps(value)


def compose_note(
    *,
    note_type: str,
    title: str,
    owner: str,
    body: str = "",
    tags: list[str] | None = None,
    maturity: str | None = None,
    source_url: str | None = None,
    source_type: str | None = None,
    kind: str | None = None,
    relations: dict[str, list[str]] | None = None,
) -> str:
    """Assemble a schema-valid note. Hand-assembled rather than yaml.dump —
    pins key order, flow-style tags, unquoted ISO dates so the note stays
    human-shaped; yaml_scalar covers the escaping that trades away.

    ``source_url``/``source_type`` are SCHEMA.md optional fields and are
    omitted entirely when unset — an empty ``source_url:`` would make every
    unsourced note read as sourced-but-unknown.
    """
    today = date.today().isoformat()
    lines = [
        "---",
        f"title: {yaml_scalar(title)}",
        f"type: {note_type}",
        f"status: {STATUS_VOCAB[note_type]['default']}",
    ]
    if maturity:
        lines.append(f"maturity: {maturity}")
    lines.append(f"owner: {yaml_scalar(owner)}")
    if tags:
        lines.append(f"tags: {json.dumps([t.strip() for t in tags])}")
    if source_url:
        lines.append(f"source_url: {yaml_scalar(source_url)}")
    if source_type:
        lines.append(f"source_type: {yaml_scalar(source_type)}")
    if kind:
        lines.append(f"kind: {yaml_scalar(kind)}")
    for rel, targets in (relations or {}).items():
        if targets:  # JSON lists, like tags: a target with a comma or a bracket stays one target
            lines.append(f"{rel}: {json.dumps([str(t).strip() for t in targets])}")
    lines += [f"created: {today}", f"updated: {today}", "schema_version: 1", "---"]
    body = body.strip()
    return "\n".join(lines) + f"\n\n# {title}\n" + (f"\n{body}\n" if body else "")


def home_skeleton(note_type: str) -> str:
    """The empty ``##`` sections a memory home's note starts with (SCHEMA.md §Memory homes), or ``""``."""
    return "\n\n".join(f"## {section}" for section in HOMES.get(note_type, ()))


def kind_dir(kind: object) -> str:
    """A kind's folder name: one slug, one level (``entity/apis/``), or ``""`` for none."""
    return slugify(kind) if isinstance(kind, str) and kind.strip() else ""


def resolve_target_dir(
    vault: Vault,
    note_type: str,
    *,
    project: str | None = None,
    fleet: str | None = None,
    kind: str | None = None,
) -> Path:
    """Target directory for a note, with the containment + fleet guards the
    E1 review mandated. Raises ScopeError on refusal.

    Projects file flat (projects/<name>/ is one tier); TYPE_DIRS applies
    only inside shared trees, where a memory home files one level per
    ``kind`` (``entity/apis/``). A ``person`` note lives only in the personal
    tier (#200 §2): a project or fleet scope for one is refused.
    """
    for scope in (project, fleet):  # one directory name: `../_personal/person` must not reach the personal tier
        if scope is not None and (not isinstance(scope, str) or not scope.strip() or Path(scope).name != scope
                                  or scope in (".", "..")):
            raise ScopeError(f"scope {scope!r} escapes the vault root: a scope is one directory name")
    note_type = vocab_value(note_type)
    if kind is not None and not isinstance(kind, str):
        raise ScopeError(f"kind must be a string, not {type(kind).__name__}")
    if kind and kind.strip() and note_type not in HOMES:
        raise ScopeError(f"kind applies to a memory home ({', '.join(HOMES)}), not {note_type!r}")
    if note_type == "person":
        if project or fleet:
            raise ScopeError("person notes live in the personal tier (_personal/person/), never a project or fleet")
        base = vault.root / PERSONAL_HUB / TYPE_DIRS["person"]
    elif project:
        base = vault.root / "projects" / project
    elif fleet:
        if fleet not in vault.fleets:
            raise ScopeError(
                f"fleet not in vault: {fleet}\n  run: claudron fleet add {fleet}"
            )
        base = vault.fleets[fleet] / "shared" / TYPE_DIRS[note_type]
    else:
        base = vault.shared / TYPE_DIRS[note_type]
    if note_type in HOMES and not project:
        base = base / kind_dir(kind)

    if not is_within_root(base, vault.root):
        raise ScopeError(f"scope {(project or fleet)!r} escapes the vault root")
    return base.resolve()


def find_duplicate(
    entries: list[dict], title: str, body: str = ""
) -> tuple[str, str, str, str] | None:
    """Dedup against index entries: (path, status, matched-name, what matched)
    for a live note whose title/alias/slug OR body content collides; None when
    clear. "What matched" is a phrase for the reason: ``same title``, ``your
    title is one of its aliases``, ``same file name`` or ``same text``, and
    says so when the text matched as well as a name.

    Two signals, either sufficient: the title/alias/slug name set
    (:func:`claimed_names`), and a title-independent body fingerprint
    (:func:`content_fingerprint`) — so byte-identical content re-sent under
    a different or mangled title is caught, never silently twinned. An empty
    fingerprint (stub note, no body) yields no content signal and falls back
    to the name set.

    Detection is deliberately tier-blind (a cross-tier twin is exactly the
    W104 wikilink ambiguity dedup exists to prevent) and skips only
    DEDUP_EXEMPT notes — a *ratified* decision still attracts, it must
    never be silently twinned. Multi-tier matches return first-in-index;
    advisory only (if a later epic acts on the path, adopt the resolver's
    tier priority here).
    """
    wanted = title.lower()
    slug = slugify(title)
    fingerprint = content_fingerprint(body)
    for entry in entries:
        if str(entry.get("status", "")) in DEDUP_EXEMPT:
            continue
        by_alias = False
        if wanted == str(entry.get("title", "")).lower():
            what = "same title"
        elif wanted in claimed_names(entry):
            what, by_alias = "your title is one of its aliases", True
        else:
            what = "same file name" if entry.get("filename", "") == slug else ""
        content_hit = bool(fingerprint) and entry.get("content_hash") == fingerprint
        if what or content_hit:
            matched = entry.get("title") or entry.get("filename", "")
            if not what:
                what = "same text"
            elif content_hit:
                what += " and the text is the same" if by_alias else " and text"
            return entry["path"], str(entry.get("status", "")), str(matched), what
    return None


def _free_slug(base: Path, slug: str) -> Path:
    """First free `slug[-N].md` in *base* (SCHEMA.md collision suffixes)."""
    target = base / f"{slug}.md"
    n = 2
    while target.exists():
        target = base / f"{slug}-{n}.md"
        n += 1
    return target


def _tier_label(project: str | None, fleet: str | None, note_type: str = "") -> str:
    if vocab_value(note_type) == "person":
        return "personal"
    if project:
        return f"project:{project}"
    if fleet:
        return f"fleet:{fleet}"
    return "shared"


def _link_name(path: str, entries: list[dict], newcomer: dict) -> str | None:
    """What a ``[[link]]`` must say to reach the note at *path* once *newcomer* is
    indexed beside it: its file name, else its title, else None (a name the new
    note would win, one a link cannot hold, a note a link of its own already
    reaches, or a person note: only another person note may name one, so none
    reaches a shared search through a link)."""
    note = next(e for e in entries if e.get("path") == path)
    personal = note.get("tier") == "personal" or vocab_value(note.get("type")) == "person"
    if personal and vocab_value(newcomer.get("type")) != "person":
        return None
    index = build_resolution_index([*entries, newcomer])
    given = newcomer["relations"].get("related", [])
    if any((resolve_target(link, index) or {}).get("path") == path for link in given):
        return None
    for name in (str(note.get("filename") or ""), str(note.get("title") or "")):
        if wikilink_targets(f"[[{name}]]") != [name]:
            continue
        hit = resolve_target(name, index)
        if hit is not None and hit.get("path") == path:
            return name
    return None


def capture(
    vault: Vault,
    *,
    note_type: str,
    title: str,
    body: str,
    owner: str,
    tags: list[str] | None = None,
    project: str | None = None,
    fleet: str | None = None,
    force: bool = False,
    no_commit: bool = False,
    source_url: str | None = None,
    source_type: str | None = None,
    run_id: str | None = None,
    kind: str | None = None,
    relations: dict[str, list[str]] | None = None,
    asserted_by: str | None = None,
) -> WriteResult:
    """The guarded write path. Validate → dedup (routes) → write → index.

    With ``run_id`` the commit carries the run's trailer, so ``revert-run`` can
    undo the whole run (runs.py, #200 §4).

    Always returns a WriteResult (action == "rejected" carries the
    validation Findings; nothing written). Raises ScopeError for scope
    refusals (see resolve_target_dir).

    Provenance rides as frontmatter, not as a body line. ``source_url`` is
    carried, not yet *matched on*: making it a third dedup signal alongside
    the name set and the content fingerprint is #55's step, and a half-built
    signal that dedups sometimes is worse than one that never claims to.
    """
    check_run_id(run_id, no_commit=no_commit)  # refused before anything is written
    if note_type not in TYPES:
        # Guard before any type-keyed access — validate_note owns the E002
        # message but runs after composition, which would KeyError first. No note
        # has a place or a shape yet, so W109 and W103 say nothing here.
        refused = validate_note(
            {"title": title, "type": note_type, "created": "1970-01-01"},
            body,
            strict=True,
            path=f"{slugify(title)}.md",
        )
        return _rejected([f for f in refused if f.code not in ("W103", "W109")])

    if vocab_value(note_type) == "person" and asserted_by != "user":
        # #200 §2: what a note says about a person is the user's to assert, never an agent's inference.
        raise ScopeError("a person note is captured only with asserted_by: user")
    target_dir = resolve_target_dir(vault, note_type, project=project, fleet=fleet, kind=kind)
    if tags:  # the registry's canonical forms (#200 §3): an alias or a merged tag never lands as written
        tags = canonicalize(vault, tags)

    draft = dict(
        note_type=note_type, title=title, owner=owner, body=body,
        tags=tags, maturity=MATURITY_VALUES[0],
        source_url=source_url, source_type=source_type, kind=kind,
    )
    text = compose_note(**draft, relations=relations)
    fm, note_body, err = parse_note(text)
    findings = validate_note(
        fm, note_body, strict=True, path=f"{slugify(title)}.md",
        raw=text, parse_error=err,
    )
    errors = [f for f in findings if f.severity == "error"]
    if errors:
        return _rejected(errors)

    # One lock over dedup→write→index: two concurrent writers must not both
    # pass dedup against the same base index and then clobber each other's
    # append (last-writer-wins drops a note from the index — invisible to
    # lookup and dedup). Readers stay lockless; atomic writes protect them.
    with vault_write_lock(vault):
        index = ensure_index(vault)

        # A forced create looks too: it writes anyway and says what it found.
        duplicate_of = None
        reason = "strict-validated, no live duplicate" + (" (forced)" if force else "")
        dup = find_duplicate(index.get("entries", []), title, note_body)
        if dup is not None:
            dup_path, dup_status, matched, what = dup
            found = f"'{matched}' already covers this: {what} ({dup_path}, status: {dup_status})"
            if force:
                duplicate_of = dup_path
                reason = f"strict-validated, created anyway (forced): {found}"
            else:
                action = "suggest_supersede" if dup_status == "stale" else "suggest_update"
                hint = (
                    "it is stale — supersede it (superseded_by) with a fresh note"
                    if action == "suggest_supersede"
                    else "append there (capture --update) instead of duplicating"
                )
                return WriteResult(
                    action=action,
                    path=dup_path,
                    reason=f"{found} — {hint}",
                )

        target = _free_slug(target_dir, slugify(title))
        tier = _tier_label(project, fleet, note_type)
        entry = index_entry(fm, note_body, target, tier, vault.root)

        # A forced twin points back at the note it duplicates.
        if duplicate_of is not None:
            name = _link_name(duplicate_of, index["entries"], entry)
            if name is not None:
                related = [*(relations or {}).get("related", []), f"[[{name}]]"]
                linked = compose_note(**draft, relations={**(relations or {}), "related": related})
                linked_entry = index_entry(parse_note(linked)[0], note_body, target, tier, vault.root)
                if name in linked_entry["relations"].get("related", []):  # it reads back as written
                    text, entry = linked, linked_entry

        target.parent.mkdir(parents=True, exist_ok=True)
        atomic_write_text(target, text)

        record_index_write(index, entry, target, text)
        write_index(vault, index)

        # DURABLE ON RETURN (#157). Still inside `vault_write_lock`, which this
        # door already holds — so the commit cannot interleave with another
        # capture's write, and no second lock is taken.
        #
        # THE NOTE ALONE. The index lives under `.claudron/`, which the vault
        # gitignores, so naming it here would stage an ignored path and fail the
        # add on every capture — the index is a local derivative, rebuilt from
        # the notes, and is deliberately not history.
        #
        # AFTER the write, always. A commit that fails here leaves an
        # uncommitted note, which is exactly the behaviour this replaces — so
        # the change is strictly additive in durability.
        commit_warnings = _commit_after(vault, target, run_id, no_commit, "capture", title, note_type,
                                            _tier_label(project, fleet, note_type))

    return WriteResult(
        action="created",
        path=str(target),
        reason=reason,
        warnings=commit_warnings,
        duplicate_of=duplicate_of,
    )


def _commit_after(vault: Vault, path: Path, run_id: str | None, no_commit: bool, verb: str, title: str,
                      note_type: str, tier: str) -> list[Finding]:
    """After a write: commit it, with the run's trailer when it names one. With ``no_commit`` it
    is staged instead, so the next ``sync`` commits it (sync commits what the door staged)."""
    if no_commit:
        return stage_written(vault, [path])
    return _commit_written(vault, [path], verb, title, note_type, tier, run_id)


def stage_written(vault: Vault, paths: list[Path]) -> list[Finding]:
    """Stage what the door just wrote, without committing it; warnings, never raises.

    How a write that is not committed at once hands its files to the next
    ``sync``, which commits what is staged and nothing written around the door.
    Takes ``vault_write_lock`` (reentrant, so a door already holding it may call
    this), so staging never interleaves with a sync. Same rules as :func:`commit_guarded`.
    """
    with vault_write_lock(vault):
        return commit_guarded(vault, paths, "", stage_only=True)


def _commit_subject(verb: str, title: str) -> str:
    """``capture(<actor>): <title>`` — the one message format (#157).

    Actor precedence is ``CLAUDRON_ACTOR``, then ``BOT_NAME``, then
    ``operator``. The vault is private, which is what makes naming the writing
    bot acceptable here; it is also what makes per-note attribution possible at
    all under a shared git identity (Claudlobby #1039).
    """
    actor = (os.environ.get("CLAUDRON_ACTOR")
             or os.environ.get("BOT_NAME")
             or "operator").strip() or "operator"
    # One line, no newlines from a title: a subject is a line.
    return f"{verb}({actor}): " + " ".join(title.split())


def _subject_verb(subject: str) -> str:
    """The verb of a subject :func:`_commit_subject` wrote (``<verb>(<actor>): ...``), else ``""``."""
    verb, paren, _rest = subject.partition("(")
    return verb if paren and verb and " " not in verb else ""


def _commit_written(vault: Vault, paths: list[Path], verb: str, title: str,
                    note_type: str, tier: str, run_id: str | None = None) -> list[Finding]:
    """Commit what the door just wrote. Returns warnings, never raises.

    **ORDERING IS THE DURABILITY PROPERTY (#157 requirement 1).** The caller has
    already written the file. This runs after, so every failure path here leaves
    an uncommitted note on disk — which is exactly today's behaviour and
    therefore cannot be a regression in the one property the change exists to
    improve. There is deliberately no path that touches the note again: nothing
    here can end with the note neither written nor committed.

    A vault that is not a git repository is SILENT, not warned: capture must
    work in a plain directory, and a warning there would fire on every capture
    of a perfectly good non-git vault.

    A WEDGED TREE IS REFUSED, NOT ATTEMPTED, and still written. A capture must
    never make a mid-surgery repository worse, and must never be refused because
    of one — so the note lands, the commit does not, and the warning says which.
    """
    subject = _commit_subject(verb, title)
    rel = str(paths[0].relative_to(vault.root)) if paths else ""
    warnings = commit_guarded(vault, paths, f"{subject}\n\ntype: {note_type}; tier: {tier}; path: {rel}"
                              + trailer(run_id))
    if run_id:  # the run's ops log (#200 §5): what it wrote, and whether it is durable
        ops.record(vault, "write.uncommitted" if warnings else "write", run_id=run_id, verb=verb, path=rel,
                   reason=warnings[0].message if warnings else "")
    return warnings


def commit_guarded(vault: Vault, paths: list[Path], message: str, *, stage_only: bool = False) -> list[Finding]:
    """Commit ``paths`` with ``message`` under the write door's rules; warnings, never raises.

    The one home of those rules (#157), shared by every door that commits what
    it wrote: a plain directory is silent, a wedged tree is refused but the
    files stay written, and a failed stage or commit is a warning on files that
    are already on disk. With ``stage_only`` the paths are staged and not
    committed (``message`` is unused): the next ``sync`` commits them.
    """
    from .sync import (DEFAULT_GIT_TIMEOUT, SyncError, _git_dir,
                       _interrupted_state, commit_paths, stage_paths)

    t = DEFAULT_GIT_TIMEOUT
    try:
        git_dir = _git_dir(vault.root, t)
    except SyncError:
        return []          # no git binary: the same "not a git vault" case
    if git_dir is None:
        return []          # a plain directory — silent by design

    rel = str(paths[0].relative_to(vault.root)) if paths else ""
    def warn(msg: str) -> list[Finding]:
        return [Finding(code="W108", severity="warning", path=rel,
                        field=None, line=None, message=msg)]

    try:
        interrupted = _interrupted_state(vault.root, git_dir, t)
    except SyncError as exc:
        return warn(f"note written but NOT committed: {exc}")
    if interrupted:
        return warn(
            f"note written but NOT committed: {interrupted} — a capture never "
            "repairs a mid-surgery repository, and is never refused because of "
            "one. Resolve the tree, then stage the note with git (or write it "
            "again): `claudron sync` commits only what is staged."
        )

    try:
        if stage_only:
            staged = stage_paths(vault.root, paths, timeout=t)
            if staged.returncode != 0:
                said = (staged.stderr or staged.stdout or "").strip()[:200] or f"exit {staged.returncode}"
                return warn(f"written but NOT staged (git add failed: {said}); `claudron sync` commits only "
                            "what is staged, so write it again or stage it with git")
            return []
        outcome = commit_paths(vault.root, paths, message, timeout=t)
    except SyncError as exc:
        return warn(f"note written but NOT committed: {exc}")
    if not outcome.ok and outcome.step == "add":
        return warn(
            f"note written but NOT committed (git add failed: {outcome.error}); it is on "
            "disk but not staged, so `claudron sync` will not commit it: write it again, "
            "or commit it with git"
        )
    if not outcome.ok:
        return warn(
            f"note written but NOT committed (git commit failed: {outcome.error}); it is "
            "on disk and staged, and `claudron sync` will commit it"
        )
    return []


def edit_note(vault: Vault, note_path: Path, transform: Callable[[str, dict], str | None], *, verb: str,
              run_id: str | None = None, no_commit: bool = False, asserted_by: str | None = None) -> WriteResult:
    """The one door for editing an existing note: lock → transform → validate → write → index → commit.

    ``transform(text, frontmatter)`` returns the new text, or ``None`` when the
    edit is already there (an idempotent replay): then nothing is written and
    the action is ``unchanged``. Line-level edits only — the note's own
    formatting is preserved — and ``updated`` is bumped. The result is
    re-validated at the *lenient* tier (edits target existing, possibly
    adopted/legacy notes, which strict would wrongly block); a corrupting edit
    is ``rejected`` and nothing is written. The note's index entry is rebuilt
    whole through ``index_entry``, so every field it carries (sections,
    aliases, …) follows the edit.

    ``capture --update`` (``append_addendum``) and ``amend`` are transforms over
    this door. Self-guards containment; refuses a bad ``run_id`` before writing.
    **The person rule lives here, for every edit:** a person note (by type or by
    place) is edited only when ``asserted_by`` is ``user`` (#200 §2).
    **So does the reviewed rule:** a verified or canonical note takes an edit only
    when ``asserted_by`` is ``user``, since nothing else a writer brings (a web
    page, a transcript, a harvested fact) has been reviewed. A replay that would
    write nothing stays ``unchanged``, so a retry still learns its write landed.
    """
    if not is_within_root(note_path, vault.root):
        raise ScopeError(f"path {str(note_path)!r} escapes the vault root")
    check_run_id(run_id, no_commit=no_commit)
    note_path = note_path.resolve()
    rel = str(note_path.relative_to(vault.root.resolve()))

    # One lock over read→write→index (same critical section as capture): a
    # concurrent writer must not stale the index between our read and rewrite.
    with vault_write_lock(vault):
        try:
            original = note_path.read_text()
        except (OSError, UnicodeError) as exc:  # in the words of ``validate``
            why = getattr(exc, "strerror", None) or "it is not UTF-8 text"
            return _rejected([Finding("E004", "error", rel, None, None, f"the note cannot be read: {why}")])
        fm, _, _ = parse_note(original)
        if is_person_note(fm, rel) and asserted_by != "user":
            raise PersonEditError("a person note is edited only when the user asserted the change (asserted_by: user)")
        text = transform(original, fm or {})
        if text is None:
            return WriteResult(action="unchanged", path=str(note_path), reason="already there; nothing written")
        if fm and is_reviewed(fm.get("maturity")) and asserted_by != "user":
            raise ReviewedEditError(
                f"the note is reviewed ({vocab_value(fm.get('maturity'))}): it takes an edit only when the "
                "user asserted it (asserted_by: user); nothing written")
        text = set_frontmatter_field(text, "updated", date.today().isoformat())

        fm, note_body, err = parse_note(text)
        errors = [f for f in validate_note(fm, note_body, strict=False, path=rel, raw=text, parse_error=err)
                  if f.severity == "error"]
        if errors:
            return _rejected(errors)

        # Load before writing so we don't parse the change twice.
        index = ensure_index(vault)
        atomic_write_text(note_path, text)
        for entry in index["entries"]:
            if entry.get("path") == rel:
                updated = index_entry(fm, note_body, note_path, entry["tier"], vault.root)
                record_index_write(index, updated, note_path, text)
                break
        write_index(vault, index)

        # Same rule as capture (#157): written first, committed second, inside
        # the lock already held. The verb keeps write classes countable in
        # `git log`: the same reason sync's own commit says "straggler(s)".
        warnings = _commit_after(vault, note_path, run_id, no_commit, verb, fm.get("title") or rel,
                                     str(fm.get("type") or "unknown"), "existing")

    return WriteResult(action="updated", path=str(note_path), reason=f"{verb}: written", warnings=warnings)


def append_addendum(vault: Vault, note_path: Path, body: str, *,
                    no_commit: bool = False, run_id: str | None = None, asserted_by: str | None = None) -> WriteResult:
    """Append a dated ``## Addendum — <date>`` section (``capture --update``), through :func:`edit_note`."""
    today = date.today().isoformat()
    result = edit_note(vault, note_path, lambda text, _fm: text.rstrip("\n") + f"\n\n## Addendum — {today}\n\n"
                       f"{body.strip()}\n", verb="addendum", run_id=run_id, no_commit=no_commit,
                       asserted_by=asserted_by)
    if result.action == "updated":
        result.reason = f"addendum appended, updated bumped to {today}"
    return result
