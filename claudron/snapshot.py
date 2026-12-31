"""Render an engine receipt from committed Git objects."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import closing
from dataclasses import dataclass
from datetime import date
import hashlib
import os
from pathlib import Path
import re
from selectors import DefaultSelector, EVENT_READ
import subprocess
from tempfile import TemporaryDirectory
from time import monotonic
import unicodedata

import yaml

from . import __version__
from .schema import RELATIONS, split_fence
from .vault import (
    IDENTITY_FILE,
    PERSONAL_HUB,
    SHARED_MARKERS,
    SYSTEM_MARKER,
    UNINDEXED_DIR,
    VAULT_FORMAT,
    _SKIP_NAMES,
    detect,
    note_tiers,
)

_TIMEOUT = 30
_MAX_PATHS = 20_000
_MAX_FILE = 2 * 1024 * 1024
_MAX_TOTAL = 32 * 1024 * 1024
_BATCH_BYTES = 4 * 1024 * 1024
_BATCH_FILES = 256
# Keep a malformed tree with an unterminated path from filling memory. This
# also exceeds the path length most hosts can materialize in a temporary tree.
_MAX_TREE_RECORD = 4096 + 128
_MAX_YAML_DEPTH = 32
_SCALAR_FIELDS = (
    "status", "updated", "created", "expires", "slug", "maturity", "description",
    "owner", "type", "source_type", "source_url", "kind",
)
_SCALAR_TYPES = (str, int, float, bool, date, type(None))
_OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})")
_SURROGATE = re.compile(r"[\ud800-\udfff]")


class SnapshotError(Exception):
    """A snapshot request or environment failure with its CLI exit status."""

    def __init__(self, message: str, exit_code: int = 3):
        super().__init__(message)
        self.exit_code = exit_code


class _Git:
    def __init__(self, root: Path):
        self.root = root
        self.deadline = monotonic() + _TIMEOUT
        self.env = {key: value for key, value in os.environ.items() if not key.startswith("GIT_")}
        self.env.update(
            GIT_CONFIG_NOSYSTEM="1",
            GIT_CONFIG_GLOBAL=os.devnull,
            GIT_NO_REPLACE_OBJECTS="1",
            GIT_NO_LAZY_FETCH="1",
            GIT_ALLOW_PROTOCOL="",
            GIT_OPTIONAL_LOCKS="0",
            LC_ALL="C",
        )

    def _args(self, *args: str) -> tuple[str, ...]:
        return ("git", "-c", "core.fsmonitor=false", *args)

    def _remaining(self) -> float:
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            raise SnapshotError("snapshot Git deadline exceeded")
        return remaining

    def run(
        self, *args: str, stdin: bytes | None = None, check: bool = True,
    ) -> subprocess.CompletedProcess[bytes]:
        try:
            result = subprocess.run(
                self._args(*args), cwd=self.root, env=self.env, input=stdin if stdin is not None else b"",
                capture_output=True, timeout=self._remaining(),
            )
        except subprocess.TimeoutExpired:
            raise SnapshotError("snapshot Git deadline exceeded") from None
        except OSError:
            raise SnapshotError("cannot run Git at the supplied snapshot vault") from None
        if check and result.returncode:
            raise SnapshotError(f"snapshot Git {args[0]} failed")
        return result

    def records(self, commit: str) -> Iterator[bytes]:
        # Stream instead of collecting the entire tree before enforcing its
        # path count. Keep stderr out of errors and keep pipe memory bounded.
        try:
            with subprocess.Popen(
                self._args("ls-tree", "-rtz", commit), cwd=self.root, env=self.env,
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            ) as proc, DefaultSelector() as selector:
                try:
                    selector.register(proc.stdout, EVENT_READ)
                    pending = b""
                    while selector.select(self._remaining()):
                        chunk = os.read(proc.stdout.fileno(), _MAX_TREE_RECORD)
                        if not chunk:
                            break
                        records = (pending + chunk).split(b"\0")
                        pending = records.pop()
                        if len(pending) > _MAX_TREE_RECORD:
                            raise SnapshotError("invalid snapshot Git tree path")
                        yield from records
                    else:
                        raise SnapshotError("snapshot Git deadline exceeded")
                    if proc.wait(timeout=self._remaining()) or pending:
                        raise SnapshotError("snapshot Git ls-tree failed")
                finally:
                    if proc.poll() is None:
                        proc.kill()
        except subprocess.TimeoutExpired:
            raise SnapshotError("snapshot Git deadline exceeded") from None
        except OSError:
            raise SnapshotError("snapshot Git ls-tree failed") from None


def _commit(git: _Git, revision: str) -> str:
    raw = git.run("rev-parse", "--verify", "--quiet", "--end-of-options", revision, check=False)
    oid = raw.stdout.removesuffix(b"\n")
    if raw.returncode == 1 and not raw.stderr:
        raise SnapshotError("unknown snapshot revision", 2)
    if raw.returncode or not _OID.fullmatch(oid):
        raise SnapshotError("snapshot Git revision resolution failed")
    # Peel the already-resolved OID so a moving ref answers only once.
    peeled = git.run(
        "rev-parse", "--verify", "--quiet", "--end-of-options",
        f"{oid.decode('ascii')}^{{commit}}", check=False,
    )
    if peeled.returncode:
        # A nonexistent bare hash is indistinguishable from a hash whose
        # object was deleted. A successfully resolved named ref gives Git
        # independent evidence that the object should have been present.
        if b"expected commit type" in peeled.stderr or (
            not peeled.stderr and revision.lower() == oid.decode("ascii")
        ):
            raise SnapshotError("snapshot revision does not name a commit", 2)
        raise SnapshotError("snapshot commit object unavailable")
    commit = peeled.stdout.removesuffix(b"\n")
    if not _OID.fullmatch(commit):
        raise SnapshotError("snapshot Git revision resolution failed")
    return commit.decode("ascii")


@dataclass(frozen=True)
class _Entry:
    mode: bytes
    oid: bytes

    @property
    def regular(self) -> bool:
        return self.mode in (b"100644", b"100755")

    @property
    def directory(self) -> bool:
        return self.mode == b"040000"


def _tree(git: _Git, commit: str) -> dict[bytes, _Entry]:
    modes = {b"040000": b"tree", b"100644": b"blob", b"100755": b"blob",
             b"120000": b"blob", b"160000": b"commit"}
    tree: dict[bytes, _Entry] = {}
    count = 0
    with closing(git.records(commit)) as stream:
        for record in stream:
            header, separator, name = record.partition(b"\t")
            # The top-level unindexed folder is left out before it is counted or name-checked,
            # in any casing: one commit gives one receipt, whatever disk reads it.
            if name.split(b"/", 1)[0].lower() == os.fsencode(UNINDEXED_DIR):
                continue
            count += 1
            if count > _MAX_PATHS:
                raise SnapshotError(f"snapshot exceeds {_MAX_PATHS:,} Git tree paths")
            fields = header.split(b" ")
            if not separator or len(fields) != 3 or len(record) > _MAX_TREE_RECORD:
                raise SnapshotError("invalid snapshot Git tree entry")
            mode, kind, oid = fields
            parts = name.split(b"/")
            if (modes.get(mode) != kind or not _OID.fullmatch(oid) or name in tree
                    or any(part in (b"", b".", b"..") for part in parts)):
                raise SnapshotError("invalid snapshot Git tree entry")
            if len(parts) > 1:
                parent = tree.get(name.rsplit(b"/", 1)[0])
                if parent is None or not parent.directory:
                    raise SnapshotError("invalid snapshot Git tree topology")
            tree[name] = _Entry(mode, oid)
    return tree


def _excluded(name: bytes) -> bool:
    parts = name.split(b"/")
    return any(
        part.lower() == os.fsencode(PERSONAL_HUB)
        or (part.startswith(b".") and not (
            (len(parts) == 1 and part == os.fsencode(IDENTITY_FILE))
            or (len(parts) == 2 and part == parts[-1] == os.fsencode(SYSTEM_MARKER))
        ))
        for part in parts
    )


def _marker(name: bytes) -> bool:
    return (
        name == os.fsencode(IDENTITY_FILE)
        or (name.endswith(b"/" + os.fsencode(SYSTEM_MARKER)) and name.count(b"/") == 1)
        or (name.split(b"/")[-1] == b"fleet.yaml" and name.count(b"/") <= 2)
    )


def _check_sizes(git: _Git, entries: Mapping[bytes, _Entry], remaining: int) -> dict[bytes, int]:
    sizes: dict[bytes, int] = {}
    paths = list(entries)
    for start in range(0, len(paths), _BATCH_FILES):
        batch = paths[start:start + _BATCH_FILES]
        oids = [entries[path].oid for path in batch]
        result = git.run("cat-file", "--batch-check", stdin=b"\n".join(oids) + b"\n")
        lines = result.stdout.splitlines()
        if len(lines) != len(batch):
            raise SnapshotError("snapshot Git blob sizes unavailable")
        for path, oid, line in zip(batch, oids, lines):
            fields = line.split(b" ")
            if len(fields) != 3 or fields[:2] != [oid, b"blob"] or not fields[2].isdigit():
                raise SnapshotError("snapshot Git blob unavailable")
            sizes[path] = int(fields[2])
            if sizes[path] > _MAX_FILE:
                raise SnapshotError("snapshot selected file exceeds 2 MiB")
            remaining -= sizes[path]
            if remaining < 0:
                raise SnapshotError("snapshot selected files exceed 32 MiB")
    return sizes


def _load_metadata(raw: str, label: str) -> object:
    # Reject aliases before construction. In particular, YAML merge aliases
    # can copy the same mapping repeatedly before safe_load returns.
    depth = 0
    try:
        for event in yaml.parse(raw):
            if isinstance(event, yaml.AliasEvent):
                raise SnapshotError(f"snapshot {label} contains a YAML alias")
            if isinstance(event, yaml.ScalarEvent) and _SURROGATE.search(event.value):
                raise SnapshotError(f"snapshot {label} contains invalid Unicode")
            if isinstance(event, yaml.CollectionStartEvent):
                depth += 1
                if depth > _MAX_YAML_DEPTH:
                    raise SnapshotError(f"snapshot {label} exceeds YAML nesting limit")
            elif isinstance(event, yaml.CollectionEndEvent):
                depth -= 1
        return yaml.safe_load(raw)
    except (yaml.YAMLError, ValueError, TypeError, OverflowError, RecursionError,
            IndexError, KeyError, AttributeError):
        raise SnapshotError(f"invalid committed snapshot {label}") from None


def _metadata_list(value: object, *, relation: bool = False) -> bool:
    if not isinstance(value, list):
        return isinstance(value, _SCALAR_TYPES)
    # Relations accept the existing unquoted wikilink syntax, [[Target]],
    # which YAML reads as a nested list.
    return all(_metadata_list(item) if relation else isinstance(item, _SCALAR_TYPES)
               for item in value)


def _validate_note(text: str) -> None:
    raw, _, _ = split_fence(text)
    if raw is None:
        return
    metadata = _load_metadata(raw, "note frontmatter")
    if not isinstance(metadata, dict):
        return  # Engine tiers already handle non-mapping frontmatter.
    if metadata.get("title") is not None and not isinstance(metadata["title"], str):
        raise SnapshotError("snapshot note title must be text")
    if (any(not isinstance(metadata.get(field), _SCALAR_TYPES) for field in _SCALAR_FIELDS)
            or any(not _metadata_list(metadata.get(field)) for field in ("tags", "aliases"))
            or any(not _metadata_list(metadata.get(field), relation=True) for field in RELATIONS)):
        raise SnapshotError("invalid committed snapshot note metadata shape")


def _write_batch(
    git: _Git, target: Path, entries: Mapping[bytes, _Entry],
    sizes: Mapping[bytes, int], batch: list[bytes], notes: Mapping[bytes, _Entry],
) -> None:
    oids = [entries[path].oid for path in batch]
    output = git.run("cat-file", "--batch", stdin=b"\n".join(oids) + b"\n").stdout
    cursor = 0
    for path, oid in zip(batch, oids):
        header = b"%s blob %d\n" % (oid, sizes[path])
        if not output.startswith(header, cursor):
            raise SnapshotError("snapshot Git blob unavailable")
        start = cursor + len(header)
        end = start + sizes[path]
        if output[end:end + 1] != b"\n":
            raise SnapshotError("snapshot Git blob unavailable")
        contents = output[start:end]
        text = contents.decode("utf-8")
        if path in notes:
            # The recall readers use universal newlines. Validate that same
            # text while preserving the bytes and ID of the committed blob.
            _validate_note(text.replace("\r\n", "\n").replace("\r", "\n"))
        with (target / os.fsdecode(path)).open("xb") as materialized:
            materialized.write(contents)
        cursor = end + 1
    if cursor != len(output):
        raise SnapshotError("invalid snapshot Git blob batch")


def _write_blobs(
    git: _Git, target: Path, entries: Mapping[bytes, _Entry], sizes: Mapping[bytes, int],
    notes: Mapping[bytes, _Entry],
) -> None:
    batch: list[bytes] = []
    total = 0
    for path, size in sizes.items():
        if len(batch) == _BATCH_FILES or total + size > _BATCH_BYTES:
            _write_batch(git, target, entries, sizes, batch, notes)
            batch = []
            total = 0
        batch.append(path)
        total += size
    if batch:
        _write_batch(git, target, entries, sizes, batch, notes)


def _fold_name(name: bytes) -> str:
    return unicodedata.normalize("NFD", os.fsdecode(name).casefold())


def _committed_hub(entries: Mapping[bytes, _Entry]) -> tuple[str, set[str]]:
    folded_paths: set[str] = set()
    reserved_roots = (*SHARED_MARKERS, "projects")
    for name in entries:
        folded = _fold_name(name)
        if folded in folded_paths or (folded in reserved_roots and name != os.fsencode(folded)):
            raise SnapshotError("snapshot Git tree contains a filesystem name collision")
        folded_paths.add(folded)
    for hub in SHARED_MARKERS:
        entry = entries.get(os.fsencode(hub))
        if entry is not None and entry.directory:
            return hub, folded_paths
    raise SnapshotError("snapshot requires a committed vault with a recognized shared hub")


def _receipt(
    git: _Git, commit: str, *, project: str, as_of: date, query: str | None, limit: int,
) -> dict:
    from .session import recall, render_brief_with_sources

    entries = {name: entry for name, entry in _tree(git, commit).items() if not _excluded(name)}
    hub, folded_paths = _committed_hub(entries)
    markers = {name: entry for name, entry in entries.items() if entry.regular and _marker(name)}
    identity = os.fsencode(IDENTITY_FILE)
    if identity not in markers:
        raise SnapshotError("snapshot requires a committed vault identity file")

    with TemporaryDirectory(prefix="claudron-snapshot-") as directory:
        target = Path(directory).resolve()
        for name, entry in entries.items():
            if entry.directory:
                (target / os.fsdecode(name)).mkdir()
        # Discover tiers using the actual committed topology before selecting
        # note objects. Discovery only tests marker existence, not contents.
        for name in markers:
            with (target / os.fsdecode(name)).open("xb"):
                pass
        vault = detect(target)
        for name in markers:
            (target / os.fsdecode(name)).unlink()
        if vault is None or vault.root != target or vault.shared != target / hub:
            raise SnapshotError("snapshot requires a committed vault with a recognized shared hub")

        conventions = str((vault.shared / "CONVENTIONS.md").relative_to(target))
        conventions_name = os.fsencode(conventions)
        tiers = {os.fsencode(base.relative_to(target))
                 for base, tier in note_tiers(vault) if tier != "personal"}
        if any(name not in entries and _fold_name(name) in folded_paths for name in tiers):
            raise SnapshotError("snapshot Git tree contains a noncanonical knowledge tier name")
        # note_tiers reads the discovered fleet/system maps from Vault. Other
        # directories come from the committed topology.
        notes = {
            name: entry for name, entry in entries.items()
            if entry.regular and (name == conventions_name or (
                name.endswith(b".md") and os.fsdecode(name.rsplit(b"/", 1)[-1]) not in _SKIP_NAMES
                and _under_tier(name, tiers)
            ))
        }
        selected = {**markers, **notes}
        sizes = _check_sizes(git, selected, _MAX_TOTAL)
        _write_blobs(git, target, selected, sizes, notes)
        _validate_identity(target, vault.shared.name)
        data = recall(vault, project=project, as_of=as_of, query=query, limit=limit, include_personal=False)
        brief, sources = render_brief_with_sources(data, conventions_path=conventions)

    rendered = brief.encode("utf-8", errors="surrogateescape")
    try:
        source_rows = [
            {"path": path, "blob": notes[os.fsencode(path)].oid.decode("ascii"), "role": role}
            for path, role in sources
        ]
    except KeyError:
        raise SnapshotError("snapshot source path does not match its committed Git name") from None
    return {
        "schema_version": 1,
        "renderer_version": 11,
        "engine_version": __version__,
        "commit": commit,
        "project": project,
        "as_of": as_of.isoformat(),
        "limit": limit,
        "query_sha256": (
            hashlib.sha256(query.encode("utf-8", errors="surrogateescape")).hexdigest()
            if query is not None else None
        ),
        "brief_bytes": len(rendered),
        "brief_sha256": hashlib.sha256(rendered).hexdigest(),
        "sources": source_rows,
    }


def _under_tier(name: bytes, tiers: set[bytes]) -> bool:
    while b"/" in name:
        name = name.rsplit(b"/", 1)[0]
        if name in tiers:
            return True
    return False


def _validate_identity(target: Path, hub: str) -> None:
    raw = (target / IDENTITY_FILE).read_text(encoding="utf-8")
    identity = _load_metadata(raw, "vault identity")
    if not isinstance(identity, dict):
        raise SnapshotError("invalid committed vault identity")
    fmt = identity.get("claudron")
    if type(fmt) is not int or not 1 <= fmt <= VAULT_FORMAT:
        raise SnapshotError("unsupported committed vault format")
    name = identity.get("name")
    if not isinstance(name, str) or not name.strip() or identity.get("hub") != hub:
        raise SnapshotError("invalid committed vault identity")


def snapshot_recall(
    root: Path, revision: str, *, project: str, as_of: date, query: str | None,
    limit: int, compare_to: str | None = None,
) -> dict:
    """Return the snapshot data envelope after all requested receipts complete."""
    if not revision or not project.strip() or limit <= 0 or compare_to == "":
        raise SnapshotError("invalid snapshot recall arguments", 2)
    try:
        root = root.resolve(strict=True)
        git = _Git(root)
        toplevel = git.run("rev-parse", "--show-toplevel").stdout.removesuffix(b"\n")
        if Path(os.fsdecode(toplevel)).resolve() != root:
            raise SnapshotError("snapshot vault must be the Git repository root")
        commit = _commit(git, revision)
        baseline_commit = _commit(git, compare_to) if compare_to is not None else None
        snapshot = _receipt(git, commit, project=project, as_of=as_of, query=query, limit=limit)
        comparison = None
        if baseline_commit is not None:
            baseline = snapshot if baseline_commit == commit else _receipt(
                git, baseline_commit, project=project, as_of=as_of, query=query, limit=limit,
            )
            comparison = {
                "baseline": baseline,
                "changed": baseline["brief_sha256"] != snapshot["brief_sha256"],
            }
        return {"snapshot": snapshot, "comparison": comparison}
    except UnicodeError:
        raise SnapshotError("snapshot selected content is not valid UTF-8") from None
    except (OSError, RuntimeError):
        raise SnapshotError("cannot materialize the committed snapshot") from None
