"""Vault detection, scaffolding, status, and tenancy.

A vault is a directory containing ``_shared/`` (or ``shared/``) at its
root. Detection walks up from a starting path (like git walks up looking
for ``.git/``).
"""

from __future__ import annotations

import errno
import fnmatch
import itertools
import os
import re
import stat
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path, PurePosixPath

import yaml

from .schema import (
    _LOAD_ERRORS,
    _SchemaLoader,
    CONVENTIONS_TEMPLATE,
    NON_NOTE_FILES,
    PROJECTS_CLAUDE_TEMPLATE,
    STALENESS_DONE,
    TYPES,
    has_conflict_markers,
    maturity_rung,
    parse_note,
    set_frontmatter_field,
    split_fence,
)


def _write_if_absent(path: Path, content: str) -> None:
    """Idempotent scaffold write — the single home of the pattern (and of
    the reason .gitkeep files exist: git drops empty directories, so a
    young vault's clone would otherwise lose its whole scaffold)."""
    if not path.exists():
        path.write_text(content)


# ── shared constants ─────────────────────────────────────────────────

#: The operator's personal tier (#200 §2): `person` notes live here, never in a shared tier, and
#: `person/me.md` is the always-injected "about me" note. Reserved: never a fleet or the other: hatch.
PERSONAL_HUB = "_personal"

#: Imported material (other tools' old notes, archives). Git keeps it; the engine does not index,
#: search or lint it. Reserved at the top of the vault.
UNINDEXED_DIR = "_unindexed"

SKIP_DIRS = frozenset(
    {"_shared", "shared", "projects", "_packs", PERSONAL_HUB, UNINDEXED_DIR, ".git", ".github",
     ".claudron", "__pycache__"}
)

SHARED_MARKERS = ("_shared", "shared")

# Opt-in marker FILE. A top-level dir carrying it is a
# *system container*: it holds nested fleets one level down (`<system>/<fleet>/
# fleet.yaml`) plus its own `<system>/shared/` knowledge bucket. A vault with no
# such marker is flat and scans byte-identically to before — the invariant.
SYSTEM_MARKER = ".claudron-system"

# The vault IDENTITY file (#183, F6). A committed YAML dotfile at the vault
# root, the sibling of `.claudron-system`: walk-up binds ONLY a directory that
# carries it, so a stray `~/shared/` can no longer make `$HOME` a vault. It
# holds identity and format only -- never machine-specific values, fleet
# config or derived data. Keys: `claudron` (the vault format, an int),
# `name`, `hub` (`_shared` or legacy `shared`).
IDENTITY_FILE = ".claudron-vault"

# The vault format this engine writes. A vault whose `claudron:` is lower has
# migrations pending (`claudron doctor`); a vault with no identity file is
# format 0. Bumped only by the PR that registers the migration reaching it.
VAULT_FORMAT = 5


def identity_text(name: str, hub: str, fmt: int = VAULT_FORMAT) -> str:
    """The identity file's content. Hand-rendered (not yaml.dump) so the
    comment survives and key order is stable across every writer."""
    return (
        "# claudron vault identity -- committed; see VAULT-STRUCTURE.md\n"
        f"claudron: {fmt}\n"
        f"name: {name}\n"
        f"hub: {hub}\n"
    )

# Single source of truth for the shared tier tree: keys are the tiers that
# status/index/search walk; values are on-disk filing subdirs (scaffolded
# nested, walked as one tier — rglob sweeps them in the tier's pass).
# `planning` is a content tier — vault-level planning docs are knowledge.
SHARED_TIERS: dict[str, tuple[str, ...]] = {
    "knowledge": (),
    "decisions": (),
    "runbooks": (),
    "planning": ("active", "completed"),
    # The memory homes (#200 §2), one folder level per kind beneath each (walked recursively).
    "entity": (),
    "concept": (),
    "project": (),
    "practice": (),
}

# Walked by status/index/search — derived, cannot drift from the map.
SHARED_SUBDIRS = tuple(SHARED_TIERS)


def _scaffold_leaves() -> tuple[str, ...]:
    leaves: list[str] = []
    for tier, subs in SHARED_TIERS.items():
        if subs:
            leaves.extend(f"{tier}/{sub}" for sub in subs)
        else:
            leaves.append(tier)
    return tuple(leaves)


# Created by scaffolding (init, fleet add) — derived from the same map.
SCAFFOLD_TREE = _scaffold_leaves()


def scaffold_shared_tree(base: Path, *, exist_ok: bool = False) -> None:
    """Create the shared tier tree under *base* (a `_shared/` or fleet
    `shared/` mount point).

    Each leaf gets a ``.gitkeep``: git doesn't track empty directories, so
    without them a young vault's clone arrives with no ``_shared/`` at all
    — undetectable as a vault, and the whole SD-card promise silently
    fails on machine B (caught by the live loop verification)."""
    for name in SCAFFOLD_TREE:
        leaf = base / name
        leaf.mkdir(parents=True, exist_ok=exist_ok)
        _write_if_absent(leaf / ".gitkeep", "")

# Status semantics live in schema.py (SCHEMA.md is the SSOT): staleness
# uses STALENESS_DONE (imported above); lookup exclusion uses the distinct
# LOOKUP_EXCLUDED — ratified is done-not-hidden, so the sets differ.

SCHEMA_VERSION = 10  # bump when index.json entry shape OR what is indexed changes (mismatch forces rebuild)

# CONVENTIONS.md is the always-loaded layer (injected, not retrieved) —
# never indexed/searched as a note; validate budget-checks it separately
# (which is why it is NOT in schema.NON_NOTE_FILES).
_SKIP_NAMES = NON_NOTE_FILES | {"CONVENTIONS.md"}


def first_link(path: Path, root: Path) -> Path | None:
    """The first part of *path* below *root* that is a link, or ``None``. Links above *root* don't count,
    so a vault chosen through one reads like any other."""
    for part in path.relative_to(root).parts:
        root = root / part
        if root.is_symlink():
            return root
    return None


def lies_in_vault(path: Path, root: Path) -> bool:
    """True iff *path* is reached from the vault's *root* through no link and no ``..``: the one rule for
    everything a reader opens or walks (#289). Pass *path* **unresolved**, like :func:`is_within_root`,
    the stricter check of the write paths."""
    if not path.is_relative_to(root) or ".." in path.relative_to(root).parts:
        return False
    return first_link(path, root) is None


def is_vault_file(path: Path, root: Path) -> bool:
    """True iff *path* is a regular file that lies in the vault itself (:func:`lies_in_vault`)."""
    try:
        return lies_in_vault(path, root) and stat.S_ISREG(path.lstat().st_mode)
    except (OSError, ValueError):
        return False


def read_vault_text(path: Path, root: Path) -> str:
    """The text of a vault file. Anything else (:func:`is_vault_file`) raises ``OSError`` and is not opened."""
    if not is_vault_file(path, root):
        raise OSError(errno.ELOOP, "not a regular file in the vault itself", str(path))
    with open(path, encoding="utf-8",
              opener=lambda name, flags: os.open(name, flags | getattr(os, "O_NOFOLLOW", 0))) as fh:
        return fh.read()


def _entries_below(base: Path) -> Iterator[tuple[Path, os.DirEntry]]:
    """Every entry below *base*, hidden ones included. No link is entered."""
    folders = [base]
    while folders:
        folder = folders.pop()
        try:
            with os.scandir(folder) as listing:
                entries = list(listing)
        except OSError:
            continue
        for entry in entries:
            path = folder / entry.name
            if entry.is_dir(follow_symlinks=False):
                folders.append(path)
            yield path, entry


def iter_markdown_files(base: Path, root: Path, *, skip_non_notes: bool = True):
    """Yield the .md files under *base*, a folder of the vault at *root*, skipping non-note files
    (``_SKIP_NAMES``). Only regular files that lie in the vault itself: a link is never followed,
    and nothing is listed below a *base* that is reached through one.

    ``skip_non_notes=False`` yields those too. The quarantine scan is the one
    caller that wants them: ``_SKIP_NAMES`` drops ``CONVENTIONS.md``, and a
    conflicted CONVENTIONS.md is the file that matters most to catch.
    """
    if not lies_in_vault(base, root) or not base.is_dir():
        return
    for md in sorted(path for path, entry in _entries_below(base)
                     if entry.name.endswith(".md") and entry.is_file(follow_symlinks=False)):
        if not skip_non_notes or md.name not in _SKIP_NAMES:
            yield md


#: Credential file names beyond `.env` (which the F9 rules below already
#: ignore), in any directory: matched on the name alone, case-blind. m004 adds
#: them to an older vault's .gitignore, so a name added after a release needs a
#: migration of its own.
CREDENTIAL_NAME_PATTERNS: tuple[str, ...] = (
    ".env.*", ".netrc", "_netrc", ".git-credentials", "credentials", ".npmrc", ".pypirc",
    "secrets.*", "*.pem", "*.key", "*.p12", "*.pfx", "*.jks", "*.keystore",
    "id_rsa", "id_dsa", "id_ecdsa", "id_ed25519",
    "*credential*.json", "client_secret*.json", "service-account*.json",
)
#: Every credential-shaped name. The default ignore rules carry them; nothing the
#: engine commits (`sync`, `init --personal`) stages one; and `sync` does not
#: push a commit that adds one.
SECRET_NAME_PATTERNS: tuple[str, ...] = (".env", *CREDENTIAL_NAME_PATTERNS)
#: Names those patterns match that are not credentials, tracked as usual: the
#: templates, and a note called `secrets.md`.
NOT_SECRET_NAMES: tuple[str, ...] = (".env.example", ".env.sample", ".env.template", "secrets.md")
#: Directories a pattern above names (an ignore rule with no slash matches a
#: directory too): a folder of notes called `credentials` stays trackable.
NOT_SECRET_DIRS: tuple[str, ...] = ("credentials",)

#: The files a vault holds besides its notes (``*.md``): the ones the engine
#: writes or reads by name. A staged file that is neither a note nor one of
#: these is not a vault file, and `sync` does not commit it.
VAULT_FILE_NAMES = frozenset({".gitignore", ".gitkeep", IDENTITY_FILE, "fleet.yaml", "TAGS.yaml"})


def is_secret_name(path: str | Path) -> bool:
    """True when the file's name matches :data:`SECRET_NAME_PATTERNS` (case-blind)."""
    name = PurePosixPath(str(path)).name.lower()
    return name not in NOT_SECRET_NAMES and any(
        fnmatch.fnmatchcase(name, pattern) for pattern in SECRET_NAME_PATTERNS)


def may_commit(path: str | Path) -> bool:
    """True when the engine may commit the vault-relative *path*: a note (``*.md``) or one of
    :data:`VAULT_FILE_NAMES`, and never a credential-shaped name."""
    name = PurePosixPath(str(path)).name
    return not is_secret_name(name) and (name.lower().endswith(".md") or name in VAULT_FILE_NAMES)


def split_commit_refusals(paths) -> tuple[list[str], list[str]]:
    """*paths* as ``(committable, refused)`` by :func:`may_commit`, each in the order given:
    the one place the rule is applied to a set of files."""
    committable, refused = [], []
    for path in paths:
        (committable if may_commit(path) else refused).append(path)
    return committable, refused


#: F9 (#182, m002): `runtime/` is any-depth (a nested fleet's
#: `<system>/<fleet>/runtime/` is not matched by `*/runtime/`); bot telemetry
#: and `*.bak` droppings never belong in history; `.env` is any-depth because
#: secrets can sit at the root. `fleet.yaml`, `library/`, `voices/`, `missions/`
#: and `shared/` stay trackable.
F9_IGNORE_RULES: tuple[str, ...] = (
    "**/runtime/", "**/data/events/fleet-*.jsonl", "**/data/.last-tool-call", "**/data/.idle",
    "*.bak", ".env", ".claudron/",
)
#: The credential names (m004), the exceptions last. `sync` commits only what the
#: write door staged, so these rules are what keep such files out of a commit
#: somebody makes by hand with git.
CREDENTIAL_IGNORE_RULES: tuple[str, ...] = (
    *CREDENTIAL_NAME_PATTERNS, *(f"!{name}" for name in NOT_SECRET_NAMES),
    *(f"!{name}/" for name in NOT_SECRET_DIRS))
#: The rules every vault's .gitignore must carry (`init` writes them all; `doctor
#: --fix` adds missing ones: m002 the F9 set, m004 the credential names).
GITIGNORE_RULES: tuple[str, ...] = F9_IGNORE_RULES + CREDENTIAL_IGNORE_RULES
_GITIGNORE_CONTENT = (
    "# claudron vault: gitignored runtime, telemetry, backups & secrets\n"
    + "".join(f"{rule}\n" for rule in F9_IGNORE_RULES)
    + "# credential files: never history\n"
    + "".join(f"{rule}\n" for rule in CREDENTIAL_IGNORE_RULES)
)


def missing_gitignore_rules(root: Path, rules: tuple[str, ...] = GITIGNORE_RULES) -> list[str]:
    """The *rules* (default: all required ones) absent from *root*/.gitignore (line-exact)."""
    gitignore = root / ".gitignore"
    have = ({ln.strip() for ln in gitignore.read_text().splitlines()}
            if gitignore.is_file() else set())
    return [ln for ln in rules if ln not in have]


def _ensure_gitignore(root: Path, *, added_by: str = "`init --adopt`",
                      rules: tuple[str, ...] = GITIGNORE_RULES) -> bool:
    """Guarantee the vault's ignore rules are present at *root*/.gitignore.

    A fresh vault gets the full template. An *adopted* vault that already has
    a .gitignore gets only the missing rules appended — never a silent skip:
    `_write_if_absent` would leave a pre-existing .gitignore untouched, so
    `init --adopt` on a repo that already has one would never gain the `.env`
    / `.claudron/` lines, defeating the secrets guarantee (VAULT-STRUCTURE.md
    §Secrets never commit). Line-exact match errs toward re-appending an
    already-covered rule (harmless) rather than skipping a missing one."""
    gitignore = root / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(_GITIGNORE_CONTENT)
        return True
    existing = gitignore.read_text()
    missing = missing_gitignore_rules(root, rules)
    if missing:
        sep = "" if existing.endswith("\n") else "\n"
        gitignore.write_text(
            f"{existing}{sep}\n# claudron vault — added by {added_by}\n"
            + "\n".join(missing)
            + "\n"
        )
        return True
    return False


# ── data model ────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Vault:
    """Immutable snapshot of a detected vault."""

    root: Path
    shared: Path  # root / "_shared"
    projects: dict[str, Path]  # {name: root / "projects" / name}
    fleets: dict[str, Path]  # {name: fleet_dir} — flat AND nested, bare-name key
    systems: dict[str, Path]  # {name: root / name} — .claudron-system containers
    # Bare fleet names claimed by more than one fleet (a flat + a nested one, or
    # two systems' nested fleets). The loser is NOT indexed — surfaced as a
    # status/validate warning so the F5 violation is visible, never silent.
    fleet_collisions: tuple[str, ...] = ()

    @property
    def recognized_top_level(self) -> set[str]:
        """Top-level dir names that are NOT the ``other:`` hatch — TOP-LEVEL
        (flat) fleets + system containers. The single set the other:/S3
        consumers exclude by, and every one of them does a *top-level* walk.

        Nested fleet names are deliberately excluded: ``_scan_vault`` folds a
        nested fleet into ``fleets`` under its BARE name, but that name is not a
        top-level dir. Including it would shadow an unrelated same-named
        top-level dir out of the other:/S3 hatch — silent data loss. A flat
        fleet's dir is ``root/<name>`` (parent IS the root); a nested
        fleet's is ``root/<system>/<name>`` (parent is the system dir), so
        ``path.parent == self.root`` selects flat fleets."""
        flat_fleets = {
            name for name, path in self.fleets.items() if path.parent == self.root
        }
        return flat_fleets | set(self.systems)


# ── detection ─────────────────────────────────────────────────────────


def _dir_named(parent: Path, name: str) -> bool:
    """True if ``parent/name`` is a directory with exactly that name.

    ``(parent / "shared").is_dir()`` alone is a footgun on case-insensitive
    filesystems: it matches ``/Users/Shared`` on macOS, which made detect()
    treat ``/Users`` as a vault and walk the whole home directory. Listing
    the parent is the only reliable way to see the on-disk casing
    (``resolve()`` does not case-correct).
    """
    if not (parent / name).is_dir():
        return False
    try:
        return name in os.listdir(parent)
    except OSError:
        return False


def is_unindexed(parent: Path, name: str) -> bool:
    """True if ``parent/name`` is the :data:`UNINDEXED_DIR` folder: by that exact name, or by
    another casing of it on a file system that ignores case (``samefile``)."""
    if name == UNINDEXED_DIR:
        return True
    if name.casefold() != UNINDEXED_DIR:
        return False
    try:
        return (parent / UNINDEXED_DIR).samefile(parent / name)
    except OSError:
        return False


def _child_dirs(parent: Path, *, skip: frozenset[str] = SKIP_DIRS) -> Iterator[Path]:
    """Yield *parent*'s eligible child dirs — sorted, skipping *skip* (default
    ``SKIP_DIRS``) and dotfiles. The single definition of a "scannable" vault
    directory; pass ``skip=frozenset()`` to include reserved names."""
    for d in sorted(parent.iterdir()):
        if UNINDEXED_DIR in skip and is_unindexed(parent, d.name):
            continue
        if d.is_dir() and d.name not in skip and not d.name.startswith("."):
            yield d


def is_within_root(path: Path, root: Path) -> bool:
    """True iff *path* is safely contained by *root*.

    The single containment primitive for every write/repair path (engine's
    ``resolve_target_dir`` + ``append_addendum``, ``capture --update``,
    ``validate --fix``). Two independent guards: (1) the fully symlink-resolved
    *path* stays inside the resolved *root* — catches a component pointing
    *out*; (2) no existing component from *path* up to *root* is itself a
    symlink — rejects a symlinked tier/fleet dir outright, so a write cannot be
    redirected through one even if it happens to resolve back inside. Pass
    *path* **unresolved** — a pre-resolved path has already lost its symlinks
    and defeats guard 2. Works on a not-yet-created target."""
    root = root.resolve()
    if not path.resolve().is_relative_to(root):
        return False
    probe = path
    while probe != root and probe.parent != probe:
        if probe.is_symlink():
            return False
        probe = probe.parent
    return True


def detect(path: Path | None = None) -> Vault | None:
    """Find the vault for *path* (default: the working directory).

    **Walk-up binds only a directory carrying the identity file**
    (:data:`IDENTITY_FILE`, #183/F6). A bare ``_shared/`` or ``shared/`` no
    longer binds on its own, so a stray ``~/shared`` cannot make ``$HOME`` a
    vault, and ``$HOME`` binds only if it carries the file.

    **An explicit *path* is also accepted as a legacy vault** — a root with a
    hub but no identity file yet — because an address someone gave on purpose
    (``--vault``, ``CLAUDRON_VAULT_PATH``, a caller's own path) is not a guess.
    That leniency applies to *path* itself only, never to its ancestors, and
    is what lets ``claudron doctor --vault PATH --fix`` migrate such a vault.

    Returns a :class:`Vault` on success, ``None`` if no vault found.
    """
    explicit = path is not None
    start = (path or Path.cwd()).resolve()
    if explicit and not _is_identity_root(start) and _is_legacy_root(start):
        return _scan_vault(start)
    for candidate in [start, *start.parents]:
        if _is_identity_root(candidate):
            return _scan_vault(candidate)
    return None


#: The limits of the search for a note in an older vault's ``shared/`` (:func:`_holds_a_note`).
HINT_ENTRIES = 2000  # files and folders listed
HINT_FILES = 100  # Markdown files opened
HINT_HEAD = 8192  # bytes read of each
#: The header line that names a note's type.
_TYPE_LINE = re.compile(r"""^type:[ \t]+(["']?)([A-Za-z]+)\1[ \t]*(?:#.*)?\r?$""", re.M)


def find_legacy_root(path: Path | None = None) -> Path | None:
    """The nearest ancestor that looks like a vault from before the identity file (#183): a ``_shared/``,
    or a ``shared/`` that holds a note, and no identity file. Each ancestor is judged by itself. Only for
    naming the migration when detection finds nothing — it never binds anything."""
    start = (path or Path.cwd()).resolve()
    for candidate in [start, *start.parents]:
        if _is_identity_root(candidate):
            return None
        if _is_binding_root(candidate, "_shared") or (
                _is_binding_root(candidate, "shared") and _holds_a_note(candidate / "shared")):
            return candidate
    return None


def _holds_a_note(folder: Path) -> bool:
    """True if a Markdown file below *folder* names a type the schema knows in its header.

    *folder* may be any project's, so the search is small: at most :data:`HINT_ENTRIES` files and folders
    are listed, shallow ones first, at most :data:`HINT_FILES` Markdown files are opened and
    :data:`HINT_HEAD` bytes read of each. No link is followed, and what cannot be read holds no note."""
    if folder.is_symlink():
        return False
    entries_left, files_left = HINT_ENTRIES, HINT_FILES
    folders = deque([folder])
    while folders and entries_left > 0:
        try:
            with os.scandir(folders.popleft()) as listing:
                entries = sorted(itertools.islice(listing, entries_left), key=lambda entry: entry.name)
        except OSError:
            continue
        entries_left -= len(entries)
        for entry in entries:
            try:
                if entry.is_dir(follow_symlinks=False):
                    folders.append(Path(entry.path))
                    continue
                if not entry.name.endswith(".md") or entry.name in _SKIP_NAMES \
                        or not entry.is_file(follow_symlinks=False):
                    continue
            except OSError:
                continue
            if files_left <= 0:
                return False
            files_left -= 1
            if _head_type(entry.path) in TYPES:
                return True
    return False


def _head_type(path: str) -> str:
    """The type the header of *path* names, or ``""``. The line is read as text from the first
    :data:`HINT_HEAD` bytes, so a header with a mistake elsewhere still names its type."""
    try:
        fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
        try:
            head = os.read(fd, HINT_HEAD)
        finally:
            os.close(fd)
    except OSError:
        return ""
    header, _, _ = split_fence(head.decode("utf-8", errors="replace"))
    found = _TYPE_LINE.search(header or "")
    return found[2].lower() if found else ""


def _is_identity_root(candidate: Path) -> bool:
    """A vault root by identity file — and not a fleet overlay or a system
    container, which live inside a vault and must never bind in its place."""
    return (
        (candidate / IDENTITY_FILE).is_file()
        and not (candidate / "fleet.yaml").is_file()
        and not (candidate / SYSTEM_MARKER).is_file()
    )


def _is_legacy_root(candidate: Path) -> bool:
    """The pre-identity rule: `_shared/` or plain `shared/` marks a root, but
    NEITHER when it is a fleet overlay's dir (fleet.yaml beside it) or a
    `.claudron-system` container — those live *inside* a vault."""
    return _is_binding_root(candidate, "_shared") or _is_binding_root(candidate, "shared")


def _is_binding_root(candidate: Path, marker: str) -> bool:
    """True if *candidate* is a vault root by *marker* and not a fleet overlay
    or a system container (which live inside a vault, not at its root)."""
    return (
        _dir_named(candidate, marker)
        and not (candidate / "fleet.yaml").is_file()
        and not (candidate / SYSTEM_MARKER).is_file()
    )


def _scan_vault(root: Path) -> Vault:
    # Prefer _shared/ over shared/ when both exist
    shared = root / "_shared" if (root / "_shared").is_dir() else root / "shared"

    # Discover projects/
    projects: dict[str, Path] = {}
    projects_dir = root / "projects"
    if projects_dir.is_dir() and not projects_dir.is_symlink():
        projects = {d.name: d for d in _child_dirs(projects_dir, skip=frozenset())}

    # Discover fleet overlays (dirs containing fleet.yaml) and opt-in system
    # containers (dirs carrying a .claudron-system marker; their nested fleets
    # live one level down). A flat vault has no markers, so `systems` stays
    # empty and this is byte-identical to the flat-fleet loop.
    fleets: dict[str, Path] = {}
    systems: dict[str, Path] = {}
    nested: list[tuple[str, Path]] = []  # deferred: fold AFTER flat fleets
    for d in _child_dirs(root):
        if (d / SYSTEM_MARKER).is_file():
            # System container: record it and defer its nested fleets. The
            # container itself is never a flat fleet.
            systems[d.name] = d
            if not d.is_symlink():  # what a link leads to is not listed (lies_in_vault)
                nested.extend(
                    (sub.name, sub) for sub in _child_dirs(d)
                    if (sub / "fleet.yaml").is_file()
                )
            continue
        if (d / "fleet.yaml").is_file():
            fleets[d.name] = d

    # Fold nested fleets AFTER the flat ones, and never clobber an existing
    # bare-name key (F5 global-unique). A flat top-level fleet must always win
    # its name: were a nested fold to overwrite it, `fleets[name]` would point
    # into a system container (parent != root), so recognized_top_level would
    # drop the real flat dir into the other:-hatch and rglob its whole tree as
    # notes — silent over-sweep / data loss. The loser is recorded, not dropped
    # in silence (surfaced by `status`).
    collisions: list[str] = []
    for name, sub in nested:
        if name in fleets:
            collisions.append(name)
        else:
            fleets[name] = sub

    return Vault(
        root=root, shared=shared, projects=projects, fleets=fleets,
        systems=systems, fleet_collisions=tuple(sorted(set(collisions))),
    )


# ── scaffolding ───────────────────────────────────────────────────────


class VaultError(Exception):
    """Raised when a vault operation fails."""


def init(path: str | Path, *, adopt: bool = False) -> Path:
    """Create a new vault at *path*.

    Raises :class:`VaultError` if the directory is non-empty and
    *adopt* is ``False``, or if ``_shared/`` already exists.

    Returns the vault root.
    """
    root = Path(path).resolve()

    for marker in SHARED_MARKERS:
        if root.is_dir() and (root / marker).is_dir():
            raise VaultError(
                f"vault already exists at {root}\n"
                f"  (has {marker}/ directory — run `claudron status --vault {root}` to inspect)"
            )

    if root.is_dir() and any(root.iterdir()) and not adopt:
        raise VaultError(
            f"directory not empty: {root}\n"
            f"  use --adopt to turn an existing directory into a vault"
        )

    scaffold_shared_tree(root / "_shared", exist_ok=True)
    projects = root / "projects"
    projects.mkdir(parents=True, exist_ok=True)
    _write_if_absent(projects / "CLAUDE.md", PROJECTS_CLAUDE_TEMPLATE)
    _write_if_absent(root / "_shared" / "CONVENTIONS.md", CONVENTIONS_TEMPLATE)
    _write_if_absent(root / IDENTITY_FILE, identity_text(root.name, "_shared"))
    _ensure_gitignore(root)

    if adopt:
        backfill_updated(root)

    return root


def note_tiers(vault: Vault) -> Iterator[tuple[Path, str]]:
    """(base dir, tier tag) for every note tier in *vault* — the single scope
    shared by ``build_index`` and adopt-backfill so they cannot diverge.
    Mirrors the indexer's walk: each shared subdir, every project, each fleet's
    ``shared/``, each ``.claudron-system`` container's ``shared/`` (``system:``),
    and any unrecognized root dir (the ``other:`` hatch). It
    deliberately never descends a fleet's ``library/``/``voices/``/``runtime/``
    — those are Claudlobby overlay content, not notes (a plain ``root.rglob``
    would wrongly sweep them in, which is the bug this enumerator exists to
    prevent)."""
    for subdir in SHARED_SUBDIRS:
        yield vault.shared / subdir, "shared"
    for name, proj_path in vault.projects.items():
        yield proj_path, f"project:{name}"
    if (vault.root / PERSONAL_HUB).is_dir():
        yield vault.root / PERSONAL_HUB, "personal"
    for name, fleet_path in vault.fleets.items():
        yield fleet_path / "shared", f"fleet:{name}"
    # Opt-in system containers: the container's shared/ is its own tier, parallel
    # to a fleet's shared/. Its nested fleets already flowed through the fleet
    # loop above (_scan_vault folds them into vault.fleets under bare names).
    for name, sys_path in vault.systems.items():
        yield sys_path / "shared", f"system:{name}"
    # The `other:` hatch — unrecognized root dirs. Fleets AND system containers
    # are recognized tiers, so a system container is never mis-pooled as other:.
    # Hoist the property once: it rebuilds a set on every access (O(n²) in-loop).
    recognized = vault.recognized_top_level
    for d in _child_dirs(vault.root):
        if d.name not in recognized:
            yield d, f"other:{d.name}"


def left_out_links(vault: Vault) -> list[str]:
    """The links that keep something out of search and briefs, vault-relative and sorted: a tier or a folder
    above one, a folder or a note inside one, and the hub's own files. ``doctor`` counts them (D011).
    A link is named, never followed. One that no reader would have opened (a picture, a fleet's
    ``library/``, a hidden folder) is not among them."""
    root = vault.root
    tiers = [base for base, _tier in note_tiers(vault)]
    found = {first_link(path, root) for path in (
        vault.shared, root / "projects", vault.shared / "CONVENTIONS.md", vault.shared / "TAGS.yaml", *tiers)}
    for base in tiers:
        if lies_in_vault(base, root) and base.is_dir():
            found.update(path for path, entry in _entries_below(base) if entry.is_symlink() and (
                os.path.isdir(path) or entry.name.endswith(".md") and entry.name not in _SKIP_NAMES))
    return sorted(str(path.relative_to(root)) for path in found if path is not None)


def backfill_updated(root: Path) -> int:
    """Backfill missing ``updated`` from file mtime across adopted notes.

    The one sanctioned mutation (CLI_CONTRACT.md), at adoption time
    only — it is the remedy for the W101 wall a legacy docs tree would
    otherwise produce. The stamp goes in via
    :func:`schema.set_frontmatter_field` — line-level, after ``created:``
    (or at the fence top); never re-serializes YAML, so user formatting
    is preserved.
    Scoped to the note tiers (:func:`note_tiers`), never a bare
    ``root.rglob`` — else it would rewrite a fleet's library/voices/runtime
    overlay content, which are not notes. Returns the number of files touched.
    """
    vault = detect(root)
    if vault is None:  # not a vault yet (init scaffolds _shared before calling)
        return 0
    touched = 0
    for base, _tier in note_tiers(vault):
        for md in iter_markdown_files(base, vault.root):
            try:
                text = md.read_text()
            except (OSError, UnicodeError):
                continue  # left as it is; `validate` names it
            fm, _, err = parse_note(text)
            if err is not None or not fm or "updated" in fm:
                continue
            stamp = datetime.fromtimestamp(md.stat().st_mtime).date().isoformat()
            new = set_frontmatter_field(text, "updated", stamp)
            if new != text:
                md.write_text(new)
                touched += 1
    return touched


# ── status ────────────────────────────────────────────────────────────


def status(vault: Vault, *, stale_days: int = 90) -> dict:
    """Vault health summary.

    Returns a dict with doc counts per tier, stale counts, and warnings.
    """
    today = date.today()
    tiers: dict[str, dict] = {}
    warnings: list[str] = []

    def _count_tier(name: str, base: Path) -> None:
        docs = 0
        stale = 0
        if not base.is_dir():
            tiers[name] = {"docs": 0, "stale": 0, "path": str(base)}
            return
        for md in iter_markdown_files(base, vault.root):
            docs += 1
            if _is_stale(md, today, stale_days):
                stale += 1
        tiers[name] = {"docs": docs, "stale": stale, "path": str(base)}

    # Shared tiers
    for subdir in SHARED_SUBDIRS:
        _count_tier(f"shared/{subdir}", vault.shared / subdir)

    # Projects
    for name, proj_path in vault.projects.items():
        _count_tier(f"projects/{name}", proj_path)

    # Fleets
    for name, fleet_path in vault.fleets.items():
        fleet_shared = fleet_path / "shared"
        if fleet_shared.is_dir():
            _count_tier(f"{name}/shared", fleet_shared)

    total_docs = sum(t["docs"] for t in tiers.values())
    total_stale = sum(t["stale"] for t in tiers.values())

    if total_docs == 0:
        warnings.append("vault is empty — no knowledge docs found")

    # Conflict quarantine: marker-bearing notes are excluded from search
    # until a human resolves them — surface them here so they can't rot
    # invisibly (detection is stateless; fixing the file clears it).
    # Full-vault second read, accepted: status is an at-will command, not
    # the SessionStart hot path (which scans changed files only).
    quarantined = scan_quarantine(vault)
    for path in quarantined:
        warnings.append(f"quarantined (unresolved conflict markers): {path}")

    # Fleet-name collisions: a bare fleet name claimed at two depths — the loser
    # is unindexed and unreachable. Surface it (F5: fleet names are global) so
    # the drop is never silent; the fix is to rename one fleet.
    for name in vault.fleet_collisions:
        warnings.append(
            f"fleet name '{name}' is claimed by two fleets (a flat + a nested "
            "one, or two systems') — only one is indexed; rename one to recover "
            "the other's knowledge"
        )

    # Check index freshness
    index_path = vault.root / ".claudron" / "index.json"
    index_fresh = False
    if index_path.is_file():
        index_fresh = not index_is_stale(vault, index_path)

    # Index-vs-vault divergence: the silent-failure detector (a dropped write,
    # a coarse-mtime miss, a ghost row, or a corrupt index.json). Nonzero means
    # recall/dedup are working off a bad mirror with no error — surface it as a
    # warning so it can't rot invisibly, and carry the numbers for the G1 gate.
    # Pass the quarantine set we already computed so divergence walks paths only
    # instead of re-reading every note body. Lazy import: knowledge imports
    # vault, so a module-level import here would cycle.
    from .knowledge import ensure_index, index_divergence

    divergence = index_divergence(vault, quarantined=set(quarantined))

    # Maturity lifecycle metric (E5): how far knowledge has climbed the trust
    # ladder. `promoted_pct` is the share of rated notes that reached
    # verified/canonical — the "is anyone curating?" signal the epic calls for.
    maturity: dict[str, int] = {"draft": 0, "verified": 0, "canonical": 0, "unrated": 0}
    for e in ensure_index(vault).get("entries", []):
        maturity[maturity_rung(e.get("maturity")) or "unrated"] += 1
    rated = maturity["draft"] + maturity["verified"] + maturity["canonical"]
    promoted = maturity["verified"] + maturity["canonical"]
    lifecycle = {
        "maturity": maturity,
        "promoted_pct": round(100 * promoted / rated) if rated else 0,
    }

    if divergence.get("corrupt"):
        warnings.append(
            "index.json is present but unreadable (corrupt) — recall/dedup run "
            "on nothing until rebuilt; run `claudron index --full`"
        )
    elif divergence["missing"] or divergence["ghost"]:
        warnings.append(
            f"index diverged from disk: {divergence['missing']} note(s) missing, "
            f"{divergence['ghost']} ghost entr(y/ies) — run `claudron index --full`"
        )

    return {
        "root": str(vault.root),
        "tiers": tiers,
        "total_docs": total_docs,
        "total_stale": total_stale,
        "projects": list(vault.projects.keys()),
        "fleets": list(vault.fleets.keys()),
        "quarantined": quarantined,
        "index_present": index_path.is_file(),
        "index_fresh": index_fresh,
        "divergence": divergence,
        "lifecycle": lifecycle,
        "warnings": warnings,
    }


def vault_markdown_files(vault: Vault) -> list[Path]:
    """Every markdown file a full-vault read must consider: the one scope
    shared by the quarantine scan (``status``) and the whole-vault note
    validation behind ``validate`` and ``doctor``'s D002 (#201).

    Scoped to the indexer's note tiers, never a bare ``root.rglob``: the vault
    root can also hold a fleet's ``runtime/`` (Claudlobby overlay content),
    which is hundreds of thousands of files on a real box and turns a
    full-vault read into a hang. Same scope fix #41 applied to adopt-backfill.

    The tiers are walked with ``skip_non_notes=False``, which is the whole
    point -- the note walk drops ``CONVENTIONS.md`` via ``_SKIP_NAMES``, and a
    conflicted CONVENTIONS.md is exactly the file this scan exists to catch. So
    the broad walk was never buying scope, it was buying one filename back.

    Two paths belong to no tier and are named so the scoping cannot narrow
    coverage in silence: the vault-root ``CONVENTIONS.md`` (tiers start a level
    down, at ``_shared/<subdir>``) and stray root-level notes -- one directory
    listing, never a descent.
    """
    found: set[Path] = set()
    for base, _tier in note_tiers(vault):
        found.update(
            md
            for md in iter_markdown_files(base, vault.root, skip_non_notes=False)
            if ".git" not in md.parts
        )
    found.update(path for path in (vault.shared / "CONVENTIONS.md", *vault.root.glob("*.md"))
                 if is_vault_file(path, vault.root))
    return sorted(found)


def scan_quarantine(vault: Vault, paths: list[str] | None = None) -> list[str]:
    """Vault-relative paths of notes carrying unresolved conflict markers.

    The single home of the quarantine scan. *paths* restricts the scan
    (sync passes the pull's changed files so a no-op pull reads nothing);
    None scans every note tier (status). Deliberately covers files the
    tier walker skips — a conflicted CONVENTIONS.md matters most, it is
    the always-injected layer.

    Both forms leave out the top-level :data:`UNINDEXED_DIR` folder.
    """
    if paths is not None:
        candidates = [vault.root / p for p in paths
                      if p.endswith(".md") and not is_unindexed(vault.root, Path(p).parts[0])]
    else:
        candidates = vault_markdown_files(vault)
    hits: list[str] = []
    for md in candidates:
        try:
            if is_vault_file(md, vault.root) and has_conflict_markers(md.read_text()):
                hits.append(str(md.relative_to(vault.root)))
        except (OSError, UnicodeError):
            continue
    return hits


def _is_stale(path: Path, today: date, default_ttl_days: int) -> bool:
    """Check if a doc is expired based on frontmatter or mtime."""
    try:
        text = path.read_text()
    except (OSError, UnicodeError):
        return False

    fm = _quick_fm(text)
    if not fm:
        # No frontmatter — use mtime
        mtime = datetime.fromtimestamp(path.stat().st_mtime).date()
        return (today - mtime).days > default_ttl_days

    # Explicit expires field
    expires = fm.get("expires")
    if expires:
        if isinstance(expires, datetime):  # a time of day counts by its day
            expires = expires.date()
        if isinstance(expires, date):
            return today > expires
        try:
            return today > date.fromisoformat(str(expires))
        except (ValueError, TypeError):
            pass

    # Status-based: terminal statuses aren't "stale", they're done
    if str(fm.get("status", "")) in STALENESS_DONE:
        return False

    # Fall back to updated/created date + TTL
    for field in ("updated", "created"):
        val = fm.get(field)
        if val:
            try:
                d = val if isinstance(val, date) else date.fromisoformat(str(val))
                return (today - d).days > default_ttl_days
            except (ValueError, TypeError):
                pass

    return False


def parse_frontmatter(text: str) -> tuple[dict, str]:
    """Split markdown into (frontmatter dict, body str).

    Returns ``({}, text)`` if no frontmatter present. The fence walk is
    :func:`schema.split_fence`; this stays the lenient vault-walk parser —
    a bare value that can't be built reads as written, and anything
    unparseable (unclosed fence, a load error, non-mapping frontmatter)
    degrades to no-frontmatter.
    """
    raw, body, _ = split_fence(text)
    if raw is None:
        return {}, text
    try:
        fm = yaml.load(raw, Loader=_SchemaLoader) or {}
    except _LOAD_ERRORS:
        return {}, text
    if not isinstance(fm, dict):
        return {}, text
    return fm, body


def _quick_fm(text: str) -> dict | None:
    """Fast frontmatter extraction (no body return)."""
    fm, _ = parse_frontmatter(text)
    return fm or None


def clear_stale_cache() -> None:
    """Compatibility no-op. An unchanged index says nothing about external edits."""


def index_stamp(path: Path) -> list[int] | None:
    """JSON-native signature. ctime catches same-size edits with restored mtimes."""
    try:
        stat = path.stat()
    except OSError:
        return None  # never reuse a row whose file could not be checked
    return [stat.st_mtime_ns, stat.st_size, stat.st_ctime_ns]


def index_files(vault: Vault) -> dict[str, tuple[str, list[int] | None]]:
    """Rediscover tiers too: a long-lived caller can gain a project after detect()."""
    return {
        str(md.relative_to(vault.root)): (tier, index_stamp(md))
        for base, tier in note_tiers(_scan_vault(vault.root))
        for md in iter_markdown_files(base, vault.root)
    }


def index_is_stale(vault: Vault, index_path: Path) -> bool:
    """Compare the cached rows with today's indexable paths and signatures."""
    from .knowledge import _fresh_index

    return _fresh_index(vault, index_path) is None
