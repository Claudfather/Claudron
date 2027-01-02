"""Knowledge retrieval engine.

Searches vault tiers by title, tags, filename, and content.
Uses a two-tier strategy:

- **Tier A** — frontmatter index (``.claudron/index.json``). Cheap
  title/tag/alias matching without reading file bodies.
- **Tier B** — full-text scan of markdown bodies (fallback when Tier A
  misses or scores below threshold).
"""

from __future__ import annotations

import json
import re
from collections import Counter
from dataclasses import dataclass, field
from datetime import date
from math import log
from pathlib import Path
from typing import Iterator, NamedTuple

from .locking import VaultLockTimeout, atomic_write_text, vault_write_lock
from .schema import (
    LOOKUP_EXCLUDED,
    RELATIONS,
    STATUS_VOCAB,
    _as_str_list,
    claimed_names,
    content_fingerprint,
    has_conflict_markers,
    is_person_note,
    is_reviewed,
    ladder_index,
    slugify,
    trust_class,
    vocab_value,
)
from .vault import (
    SCHEMA_VERSION,
    SHARED_SUBDIRS,
    Vault,
    _child_dirs,
    _scan_vault,
    index_files,
    index_stamp,
    iter_markdown_files,
    note_tiers,
    parse_frontmatter,
    read_vault_text,
)

# ── data models ───────────────────────────────────────────────────────


@dataclass
class KnowledgeDoc:
    title: str
    tags: list[str]
    body: str
    source_path: Path
    tier: str  # "shared" | "project:<name>" | "fleet:<name>" | "other"
    status: str = "active"
    expires: str = ""
    note_type: str = ""  # SCHEMA.md type enum
    maturity: str = ""  # D11 trust axis — E4 ranks on it; recall labels it
    updated: str = ""  # sortable stamp (updated, else created)
    source_type: str = ""  # how the content arrived (SCHEMA.md); decides `trust`
    source_url: str = ""  # its provenance, shown beside an unverified note
    # Preserve the existing status value for ordinary search and recall.
    _status_declared: bool = field(default=True, kw_only=True, repr=False, compare=False)

    @property
    def previewable(self) -> bool:
        """A reviewed lookup hit whose lifecycle permits an explicit preview."""
        vocab = STATUS_VOCAB.get(vocab_value(self.note_type))
        if not vocab or not is_reviewed(self.maturity):
            return False
        status = self.status if self._status_declared else vocab["default"]
        return status in ("current", "active", "ratified") and (
            status in vocab["canonical"] or status in vocab["legacy"]
        )

    @property
    def trust(self) -> str:
        """``trusted`` | ``draft`` | ``external`` (schema.trust_class, #200 §1)."""
        return trust_class(self.maturity, self.source_type)

    @property
    def trusted(self) -> bool:
        return self.trust == "trusted"


@dataclass
class KnowledgeResult:
    doc: KnowledgeDoc
    score: int
    match_type: str  # "title" | "alias" | "tag" | "heading" | "filename" | "content"


# ── scoring weights ───────────────────────────────────────────────────

W_TITLE_EXACT = 100
W_ALIAS_EXACT = 90
W_TITLE_PHRASE = 90
W_HEADING = 70
W_TAG_EXACT = 60
W_TITLE_WORD_OVERLAP = 50
W_TAG_PARTIAL = 40
W_FILENAME = 30
W_BODY = 20
W_BODY_EXTRA = 5  # per additional body match, capped
W_BODY_EXTRA_CAP = 25

TIER_A_THRESHOLD = 50  # if best Tier A score < this, fall back to Tier B

# Shared/fleet relevance for recall and the reviewed priority in name lookups.
# Independent of the Tier B escalation trigger above.
RECALL_ABSTENTION_FLOOR = 50

SCORE_CAP = 200


def _derive_title(stem: str) -> str:
    s = stem.replace("-", " ").replace("_", " ").strip()
    return (s[:1].upper() + s[1:]) if s else stem


# ── tier walking ─────────────────────────────────────────────────────


def walk_knowledge_tier(base: Path, tier: str, root: Path) -> list[KnowledgeDoc]:
    """Recursively collect knowledge docs under *base*, a folder of the vault at *root*. Public: the session
    layer walks project tiers through this (membership, not relevance)."""
    docs: list[KnowledgeDoc] = []
    for md_path in iter_markdown_files(base, root):
        doc = _parse_doc(md_path, tier, root)
        if doc is not None:
            docs.append(doc)
    return docs


def _stamp(fm: dict) -> str:
    """Canonical sortable recency stamp: `updated`, else `created`.

    The single home of this derivation — the index and E4's future
    notes.updated column must use it too, or recency sorting and ranking
    silently diverge."""
    return str(fm.get("updated") or fm.get("created") or "")


def _parse_doc(path: Path, tier: str, root: Path) -> KnowledgeDoc | None:
    text = _read_note(path, root)
    if text is None or has_conflict_markers(text):
        return None  # quarantined until a human resolves (stateless)
    fm, body = parse_frontmatter(text)
    title = fm.get("title") or _derive_title(path.stem)
    return KnowledgeDoc(
        title=title,
        tags=_as_str_list(fm.get("tags")),
        body=body.rstrip(),
        source_path=path,
        tier=tier,
        status=fm.get("status", "active"),
        _status_declared="status" in fm,
        expires=str(fm.get("expires", "")),
        note_type=str(fm.get("type", "")),
        maturity=str(fm.get("maturity", "")),
        updated=_stamp(fm),
        source_type=str(fm.get("source_type", "") or ""),
        source_url=str(fm.get("source_url", "") or ""),
    )


# ── index (Tier A) ───────────────────────────────────────────────────


def index_entry(fm: dict, body: str, md: Path, tier: str, vault_root: Path) -> dict:
    """One index entry from parsed frontmatter + body — the single home of
    the entry shape (build_index and the write engine's incremental update
    both construct entries through this). ``content_hash`` is the
    title-independent body fingerprint dedup keys on alongside the title."""
    return {
        "title": fm.get("title") or _derive_title(md.stem),
        "tags": _as_str_list(fm.get("tags")),
        "aliases": _as_str_list(fm.get("aliases")),
        "status": fm.get("status", "active"),
        "updated": _stamp(fm),
        "expires": str(fm.get("expires", "")),
        "content_hash": content_fingerprint(body),
        "filename": md.stem,
        # SCHEMA.md §Wikilinks: slug = explicit `slug`, else the *kebab-case*
        # filename stem — so `[[api-guide]]` resolves a note filed `API Guide.md`.
        "slug": str(fm.get("slug") or slugify(md.stem)),
        "maturity": str(fm.get("maturity", "")),  # D11 trust axis (E5): status metric + rank
        # #155: the two fields the fleet's INDEX.md line format names that the
        # index did not carry. Generating the navigation file BEFORE the index
        # can hold these would mean generating from a source without the data,
        # so they land first and the renderer reads them rather than the notes.
        "description": str(fm.get("description", "") or ""),
        "owner": str(fm.get("owner", "") or ""),
        # #200 §4: the note's `##` sections and provenance, so `subjects` and
        # `resolve` answer from the index instead of opening every note.
        "type": str(fm.get("type", "") or ""),
        "sections": note_sections(body),
        "source_type": str(fm.get("source_type", "") or ""),
        # #200 §2: a memory home's kind, and its relations (wikilink targets, brackets stripped).
        "kind": str(fm.get("kind", "") or ""),
        "relations": {rel: targets for rel in RELATIONS if (targets := _relation_targets(fm.get(rel)))},
        "path": str(md.relative_to(vault_root)),
        "tier": tier,
    }


def _relation_targets(value: object) -> list[str]:
    """A relation's wikilink targets (SCHEMA.md §Where a note goes), brackets and label stripped.
    An unquoted ``[[Target]]`` parses as a nested list, in a block list too: it indexes as
    ``Target``, never as ``"['Target']"``."""
    return [target for target, _linked in _relation_values(value)]


def _relation_values(value: object, depth: int = 0) -> Iterator[tuple[str, bool]]:
    """``(target, written_as_link)`` for each name a relation field gives. A link is ``[[x]]``,
    quoted or not; YAML reads an unquoted one as a list inside a list."""
    if isinstance(value, list):
        # A block list of unquoted links is three lists deep. A YAML alias can nest without end.
        if depth < 3:
            for item in value:
                yield from _relation_values(item, depth + 1)
    elif value is not None and (depth or value):
        text = str(value).strip()
        if target := _link_target(text):
            yield target, depth > 1 or (text.startswith("[[") and text.endswith("]]"))


def _link_target(value: str) -> str:
    """``[[Target|label]]`` or ``Target`` → ``Target``."""
    text = value.strip()
    if text.startswith("[[") and text.endswith("]]"):
        text = text[2:-2]
    return text.split("|", 1)[0].strip()


_FENCE_RE = re.compile(r"^[ \t]*(`{3,}|~{3,})")


def fenced_lines(lines: list[str]) -> set[int]:
    """Line numbers inside fenced code, fences included — the one fence rule for line walks.

    A fence closes only on the same character, at least as long, as the code
    rule (``_CODE_RE``) reads it; an unclosed fence runs to the end.
    """
    out, fence = set(), None
    for n, line in enumerate(lines):
        m = _FENCE_RE.match(line)
        if fence is None and m:
            fence = m.group(1)
        elif fence is not None and m and m.group(1)[0] == fence[0] and len(m.group(1)) >= len(fence) \
                and not line.strip()[len(m.group(1)):].strip():
            out.add(n)
            fence = None
            continue
        if fence is not None:
            out.add(n)
    return out


def section_headings(lines: list[str]) -> list[tuple[int, str]]:
    """``(line number, name)`` of each level-2 heading outside fenced code — the one section parser."""
    fenced = fenced_lines(lines)
    headings = []
    for n, line in enumerate(lines):
        if n in fenced or len(line) < 4 or not line.startswith(("## ", "##\t")):
            continue
        body = line[3:].lstrip(" \t")
        # Trim the closing hashes in one pass. Retain the legacy one-character
        # capture for headings containing only spaces or hashes.
        name = body.rstrip(" \t").rstrip("#").rstrip(" \t")
        headings.append((n, name or body[:1] or line[-1:]))
    return headings


def note_sections(body: str) -> list[str]:
    """The note's level-2 headings, in order — the sections a fact can go in."""
    return [name for _, name in section_headings(body.splitlines())]


def record_index_write(index: dict, entry: dict, path: Path, text: str) -> None:
    """Apply a single successful write using the rebuild's quarantine rule."""
    rel = entry["path"]
    stamp = index_stamp(path)
    index["entries"] = [e for e in index["entries"] if e["path"] != rel]
    if has_conflict_markers(text):
        index["quarantined"][rel] = stamp
    else:
        index["quarantined"].pop(rel, None)
        entry["stat"] = stamp
        index["entries"].append(entry)


def write_index(vault: "Vault", index: dict) -> None:
    """Persist the index. Write failures warn, never raise — the index is
    a disposable mirror; the vault stays the source of truth."""
    index["entries"].sort(key=lambda entry: entry["path"])
    index_dir = vault.root / ".claudron"
    try:
        index_dir.mkdir(exist_ok=True)
        atomic_write_text(
            index_dir / "index.json", json.dumps(index, indent=2, default=str)
        )
    except OSError as exc:
        import warnings

        warnings.warn(
            f"claudron: could not write index to {index_dir}: {exc}",
            stacklevel=2,
        )


def ensure_index(vault: "Vault") -> dict:
    """Use a current cache or refresh changed rows under the writer lock."""
    current = load_index(vault)
    if current is not None:
        return current
    return refresh_index(vault)


def refresh_index(vault: Vault) -> dict:
    """Refresh a known-stale index, reusing matching rows."""
    try:
        with vault_write_lock(vault):
            # A capture may have landed while we waited. Re-read both sources.
            index = _refresh_index(vault, _read_index_raw(vault))
            write_index(vault, index)
            return index
    except VaultLockTimeout:
        # A bounded reader may search the current files but cannot publish.
        return _refresh_index(vault, _read_index_raw(vault))


def _read_note(md: Path, root: Path) -> str | None:
    """A note's text; ``None`` when it can't be read or does not lie in the vault itself."""
    try:
        return read_vault_text(md, root)
    except (OSError, UnicodeError):
        return None


def _iter_indexable(vault: "Vault"):
    """Readable notes outside quarantine, for divergence and doctor."""
    for base, tier in note_tiers(_scan_vault(vault.root)):
        for md in iter_markdown_files(base, vault.root):
            text = _read_note(md, vault.root)
            if text is not None and not has_conflict_markers(text):
                yield md, tier, text


def _refresh_index(vault: Vault, cached: dict | None) -> dict:
    """Iterate the live tree, so deleted rows cannot survive a refresh.

    A move needs a new entry even for identical bytes: tier, filename,
    default title and slug can all depend on the new location.
    """
    old = {e["path"]: e for e in cached["entries"]} if cached else {}
    conflicts = cached.get("quarantined", {}) if cached else {}
    quarantine = {}
    entries = []
    for path, (tier, stamp) in sorted(index_files(vault).items()):
        entry = old.get(path)
        if stamp is not None:
            if entry and entry["tier"] == tier and entry.get("stat") == stamp:
                entries.append(entry)
                continue
            if conflicts.get(path) == stamp:
                quarantine[path] = stamp
                continue
        md = vault.root / path
        text = _read_note(md, vault.root)
        if text is None:
            continue  # no row or stamp: retry on the next check
        if has_conflict_markers(text):
            quarantine[path] = stamp
            continue
        fm, body = parse_frontmatter(text)
        entry = index_entry(fm, body, md, tier, vault.root)
        entry["stat"] = stamp
        entries.append(entry)
    return {"schema_version": SCHEMA_VERSION, "entries": entries, "quarantined": quarantine}


def _index_from_tree(vault: Vault) -> dict:
    return _refresh_index(vault, None)


def build_index(vault: "Vault") -> dict:
    """Build frontmatter-only index, write to ``.claudron/index.json``.

    Held under the vault write-lock across the disk read AND the write: a full
    rebuild that reads the tree at T0 and writes at T2 would otherwise clobber a
    concurrent capture that landed a note at T1 (read-path lost-update). The lock
    is re-entrant, so calling this from within a mutator that already holds it
    (capture → ensure_index → build_index) is a no-op acquisition, not a deadlock.
    """
    with vault_write_lock(vault):
        index = _index_from_tree(vault)
        write_index(vault, index)
        return index


def _read_index_raw(vault: Vault, index_path: Path | None = None) -> dict | None:
    """Decode the disposable cache without hiding drift from status."""
    index_path = index_path or vault.root / ".claudron/index.json"
    try:
        data = json.loads(index_path.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    if not isinstance(data, dict) or data.get("schema_version") != SCHEMA_VERSION:
        return None
    entries = data.get("entries")
    if not isinstance(entries, list) or not isinstance(data.get("quarantined"), dict):
        return None
    if not all(isinstance(e, dict) and isinstance(e.get("path"), str)
               and isinstance(e.get("tier"), str) and "title" in e and "stat" in e for e in entries):
        return None
    return data


def _fresh_index(vault: Vault, index_path: Path | None = None) -> dict | None:
    data = _read_index_raw(vault, index_path)
    if data is None:
        return None
    files = index_files(vault)
    for entry in data["entries"]:
        if entry["stat"] is None or files.pop(entry["path"], None) != (entry["tier"], entry["stat"]):
            return None
    # Only marker-bearing notes have no row. A read error must be retried.
    if any(stamp is None for _, stamp in files.values()):
        return None
    if {path: stamp for path, (_, stamp) in files.items()} != data["quarantined"]:
        return None
    return data


def load_index(vault: Vault) -> dict | None:
    """Return a current cache. Missing, changed or deleted paths require refresh."""
    return _fresh_index(vault)


def index_divergence(vault: "Vault", *, quarantined: set[str] | None = None) -> dict:
    """Count how far the index has drifted from the notes on disk.

    ``missing`` — notes that should be indexed but aren't (a dropped write, a
    coarse-mtime staleness miss). ``ghost`` — index rows whose note is gone.
    ``corrupt`` — index.json is present but unparseable (itself the silent
    failure this detector exists to surface). All three are the *silent* failure
    class the disposable mirror can introduce: recall and dedup quietly work off
    a stale/garbage index with no error. Surfaced by ``claudron status`` and read
    by the G1 gate; zero on a fresh index.

    Reads ``index.json`` raw (not through :func:`load_index`, which rejects
    stale rows). ``quarantined`` (vault-relative conflicted
    paths) lets a caller that already scanned for markers — ``status`` — pass its
    set so the on-disk walk stays stat-only instead of re-reading every note
    body; omitted, we read bodies via :func:`_iter_indexable` to exclude
    quarantined notes, matching :func:`build_index` exactly.
    """
    index_path = vault.root / ".claudron" / "index.json"
    present = index_path.is_file()
    data = _read_index_raw(vault)
    if data is None:
        # present-but-None == corrupt/stale-schema: the detector's whole point.
        return {"missing": 0, "ghost": 0, "index_present": present, "corrupt": present}

    indexed = {e.get("path") for e in data["entries"]}
    if quarantined is not None:
        skip = set(quarantined)
        on_disk = {
            rel
            for base, _tier in note_tiers(_scan_vault(vault.root))
            for md in iter_markdown_files(base, vault.root)
            if (rel := str(md.relative_to(vault.root))) not in skip
        }
    else:
        on_disk = {
            str(md.relative_to(vault.root)) for md, _tier, _text in _iter_indexable(vault)
        }
    return {
        "missing": len(on_disk - indexed),
        "ghost": len(indexed - on_disk),
        "index_present": present,
        "corrupt": False,
    }


# ── scoring ──────────────────────────────────────────────────────────


# Ignore prose glue in fuzzy matches. Exact titles and aliases bypass this filter.
_STOPWORDS = frozenset("""
    a an and are as at be by do does for from how i in is it of on or our
    the this to was we what when where which who why with you your
""".split())


def _words(text: str) -> list[str]:
    # Hyphens and underscores both separate words in note names.
    return re.findall(r"[^\W_]+", text.lower())


def _terms(query: str) -> list[str]:
    words = _words(query)
    if not words and query.strip():  # e.g. a literal emoji
        return [query.strip()]
    return list(dict.fromkeys(w for w in words if w not in _STOPWORDS
                              and (len(w) >= 3 or len(words) == 1)))


def _weights(query: str, entries: list[dict]) -> dict[str, float]:
    """Smoothed inverse document frequency over eligible indexed fields."""
    terms = _terms(query)
    if len(terms) < 2:
        return dict.fromkeys(terms, 1.0)
    counts = Counter()
    for e in entries:
        fields = [e["title"], e["filename"], *e["tags"]]
        counts.update(set(_words(" ".join(map(str, fields)))).intersection(terms))
    return {t: 1 + log((1 + len(entries)) / (1 + counts[t])) for t in terms}


def _score_index_entry(query: str, entry: dict, weights: dict[str, float] | None = None) -> tuple[int, str]:
    """Keep explicit names intact. Average fuzzy evidence across distinct terms."""
    q = query.strip().lower()
    title = str(entry.get("title", "")).lower()
    if q and q == title:
        return W_TITLE_EXACT, "title"
    if q and q in (str(a).lower() for a in entry.get("aliases", [])):
        return W_ALIAS_EXACT, "alias"
    filename = entry.get("filename", "").lower()
    if q and q == entry.get("path", "").lower():
        return W_FILENAME, "filename"
    if weights is None:  # single-entry caller (subject resolution)
        weights = dict.fromkeys(_terms(q), 1.0)
    if not weights:
        return (W_FILENAME, "filename") if q and q == filename else (0, "none")

    tags = {str(t).lower() for t in entry.get("tags", [])}
    if len(weights) > 1 and q in tags:
        return W_TAG_EXACT, "tag"
    tag_words = set(_words(" ".join(tags)))
    title_words = set(_words(title))
    file_words = set(_words(filename))
    phrase = q in title and re.search(r"(?<![^\W_])" + re.escape(q) + r"(?![^\W_])", title)
    total = 0.0
    kind = "none"
    for term, weight in weights.items():
        score = 0
        if phrase or term in title_words:
            score += W_TITLE_PHRASE if phrase else W_TITLE_WORD_OVERLAP
            kind = "title"
        if term in tags or term in tag_words:
            score += W_TAG_EXACT if term in tags else W_TAG_PARTIAL
            if kind != "title":
                kind = "tag"
        if term in file_words:
            score += W_FILENAME
            if kind == "none":
                kind = "filename"
        total += weight * score
    return round(total / sum(weights.values())), kind


def _score_body(weights: dict[str, float], doc: KnowledgeDoc) -> tuple[int, str]:
    """Apply the same term boundaries and normalization to fallback results."""
    counts = Counter(_words(doc.body))
    headings = {word for line in doc.body.splitlines() if re.match(r"^#{1,3}\s", line)
                for word in _words(line)}
    total = 0.0
    kind = "content"
    for term, weight in weights.items():
        hits = counts[term] if term.isalnum() else doc.body.count(term)
        # A regular plural can contribute weak body evidence in a prose
        # query. It cannot match an implicit project name or a heading.
        if not hits and len(weights) > 1 and len(term) >= 4 and term.isascii() and term.isalpha():
            hits = counts[term + "s"]
        if hits:
            score = W_BODY + min((hits - 1) * W_BODY_EXTRA, W_BODY_EXTRA_CAP)
            if term in headings:
                score += W_HEADING
                kind = "heading"
            total += weight * score
    return round(total / sum(weights.values())), kind


# ── filtering ────────────────────────────────────────────────────────


def _is_excluded(
    entry: dict, include_archived: bool = False, include_expired: bool = False,
    *, as_of: date | None = None,
) -> bool:
    """True if this entry should be excluded from results."""
    status = entry.get("status", "active")
    if not include_archived and isinstance(status, str) and status in LOOKUP_EXCLUDED:
        return True
    if not include_expired:
        expires = entry.get("expires", "")
        if expires:
            try:
                exp_date = date.fromisoformat(str(expires))
                if (as_of or date.today()) > exp_date:
                    return True
            except (ValueError, TypeError):
                pass
    return False


def _is_doc_excluded(
    doc: KnowledgeDoc, include_archived: bool = False, include_expired: bool = False,
    *, as_of: date | None = None,
) -> bool:
    """Check exclusion for a parsed KnowledgeDoc (Tier B)."""
    return _is_excluded(
        {"status": doc.status, "expires": doc.expires},
        include_archived,
        include_expired,
        as_of=as_of,
    )


# ── main lookup ──────────────────────────────────────────────────────


def lookup(
    query: str,
    vault: "Vault",
    *,
    project: str | None = None,
    fleet: str | None = None,
    limit: int | None = 5,
    restrict_tiers: bool = False,
    include_archived: bool = False,
    include_expired: bool = False,
    tier_b: bool = True,
    include_external: bool = False,
    as_of: date | None = None,
    read: dict | None = None,
) -> list[KnowledgeResult]:
    """Search vault knowledge. Returns ranked results.

    Reviewed matches rank first, except that a match below the recall floor
    yields to an authored note named by its exact title or alias. Within each
    group, score orders unrated notes and authored drafts together, an unrated
    note first at equal score. An ``external`` draft (from the web or a session
    transcript) is left out unless ``include_external``, and an included one ranks last.

    ``tier_b=False`` restricts to the frontmatter index — no full-text
    body scan. Hot-path callers (recall at every SessionStart) use it for
    implicit queries where an O(vault) scan would mostly be discarded. A
    restricted search opens matches only from the shared and selected tiers.
    A limit of None returns all eligible matches. Searches that follow each other
    can share ``read``, an empty dict at first: it keeps the index, the matches
    opened from it and the notes of the full-text fallback, so the next one
    doesn't open a match or collect the fallback's notes a second time.
    """
    effective_day = as_of or date.today()
    read = {} if read is None else read
    if "index" not in read:
        read["index"] = ensure_index(vault)
    index = read["index"]

    # ── Tier A: index-based scoring ──
    results: list[KnowledgeResult] = []
    best_a_score = 0

    eligible = {"shared"}
    if project:
        eligible.add(f"project:{project}")
    if fleet:
        eligible.add(f"fleet:{fleet}")
    entries = []
    for entry in index.get("entries", []):
        if restrict_tiers and entry.get("tier", "shared") not in eligible:
            continue
        if _is_excluded(entry, include_archived, include_expired, as_of=effective_day):
            continue
        if entry.get("tier") == "personal" or vocab_value(entry.get("type")) == "person":
            continue  # person notes are never search results (#200 §2), wherever one was put by hand
        if not include_external and trust_class(entry.get("maturity", ""), entry.get("source_type", "")) \
                == "external":
            continue  # decided from the index, before the note is opened
        entries.append(entry)

    weights = _weights(query, entries)
    candidates = []
    name = query.strip().lower()
    exact_paths = set()
    for entry in entries:
        score, match_type = _score_index_entry(query, entry, weights)
        if score > 0:
            # Fuzzy titles can score as highly as an exact name. Keep the
            # indexed name match through live trust checks and the final sort.
            if name in claimed_names(entry):
                exact_paths.add(entry["path"])
            key = _rank_key(entry["maturity"], entry["source_type"], score, entry["tier"], entry["path"], exact_paths)
            candidates.append((key, entry, score, match_type))
    candidates.sort(key=lambda row: row[0])
    rank_changed = False
    for key, entry, score, match_type in candidates:
        # Refill rejected rows, and keep weak candidates for merging on fallback.
        if not rank_changed and limit is not None and len(results) >= 2 * limit and (
            not tier_b or best_a_score >= TIER_A_THRESHOLD
        ):
            break
        doc_path = vault.root / entry["path"]
        if doc_path not in read:
            read[doc_path] = _parse_doc(doc_path, entry.get("tier", "shared"), vault.root)
        doc = read[doc_path]
        # A warm index can still describe a note's old status or maturity.
        # Check the file we will actually return before accepting its score.
        if doc is None or vocab_value(doc.note_type) == "person" or _is_doc_excluded(
            doc, include_archived, include_expired, as_of=effective_day,
        ):
            continue
        if not include_external and doc.trust == "external":
            continue
        # A live demotion invalidates the cached order. Keep looking for
        # reviewed notes even if enough lower-trust hits have been opened.
        if key != _rank_key(doc.maturity, doc.source_type, score, doc.tier, entry["path"], exact_paths):
            rank_changed = True
        best_a_score = max(best_a_score, score)
        results.append(KnowledgeResult(doc=doc, score=score, match_type=match_type))

    # ── Tier B: full-text fallback ──
    if weights and tier_b and best_a_score < TIER_A_THRESHOLD:
        result_by_path = {r.doc.source_path: r for r in results}
        tiers = (project, fleet, restrict_tiers)
        if tiers not in read:
            read[tiers] = _collect_all_docs(vault, project=project, fleet=fleet, restrict_tiers=restrict_tiers)
        for doc in read[tiers]:
            if vocab_value(doc.note_type) == "person" or _is_doc_excluded(
                doc, include_archived, include_expired, as_of=effective_day,
            ):
                continue
            score, match_type = _score_body(weights, doc)
            if score > 0:
                existing = result_by_path.get(doc.source_path)
                if existing is not None:
                    # Merge: add body score to existing Tier A score
                    existing.score = min(existing.score + score, SCORE_CAP)
                else:
                    result = KnowledgeResult(
                        doc=doc, score=score, match_type=match_type
                    )
                    results.append(result)
                    result_by_path[doc.source_path] = result

    # Apply the same ranking to live matches, including any Tier B scores.
    if not include_external:  # Tier B parsed every note; drop its external drafts too
        results = [r for r in results if r.doc.trust != "external"]

    results.sort(key=lambda r: _rank_key(
        r.doc.maturity, r.doc.source_type, r.score, r.doc.tier,
        str(r.doc.source_path.relative_to(vault.root)), exact_paths,
    ))
    return results[:limit]


def external_withheld(query: str, vault: "Vault", *, read: dict, **search) -> int:
    """How many external drafts the same :func:`lookup` would add with ``include_external``,
    within its limit: matches left out for that reason alone. Ranked a second time, since
    such a draft can change the others' scores, from what that lookup has ``read``, and only
    when the index lists such a draft."""
    entries = read["index"].get("entries", [])
    if not any(trust_class(e.get("maturity", ""), e.get("source_type", "")) == "external" for e in entries):
        return 0
    return sum(hit.doc.trust == "external" for hit in lookup(query, vault, include_external=True, read=read, **search))


def _rank_key(maturity: str, source_type: str, score: int, tier: str, path: str, exact_paths: set[str]) -> tuple:
    """Relevant reviewed, exact authored, weak reviewed, other authored, external."""
    trust = trust_class(maturity, source_type)
    level = ladder_index(maturity)
    if level > 0:
        group = 0 if score >= RECALL_ABSTENTION_FLOOR else 2
    elif trust == "external":
        group = 4
    else:
        group = 1 if path in exact_paths else 3
    return group, -score, trust != "trusted", -level, _tier_rank(tier), path


def _collect_all_docs(
    vault: "Vault",
    *,
    project: str | None = None,
    fleet: str | None = None,
    restrict_tiers: bool = False,
) -> list[KnowledgeDoc]:
    """Collect docs from all tiers in search order."""
    docs: list[KnowledgeDoc] = []

    # Project-local (most specific)
    if project and project in vault.projects:
        docs.extend(walk_knowledge_tier(vault.projects[project], f"project:{project}", vault.root))
    elif not restrict_tiers:
        # No project scope — include all projects at lower priority
        for name, proj_path in vault.projects.items():
            docs.extend(walk_knowledge_tier(proj_path, f"project:{name}", vault.root))

    # Fleet shared
    if fleet and fleet in vault.fleets:
        fleet_shared = vault.fleets[fleet] / "shared"
        docs.extend(walk_knowledge_tier(fleet_shared, f"fleet:{fleet}", vault.root))

    # Vault shared (always)
    for subdir in SHARED_SUBDIRS:
        docs.extend(walk_knowledge_tier(vault.shared / subdir, "shared", vault.root))

    if restrict_tiers:
        return docs

    # Unrecognized root dirs (the `other:` hatch). A `.claudron-system` container
    # is a recognized tier, not `other:` — exclude it so its nested fleets and
    # shared/ bucket are not over-swept here. Its shared/ is classified `system:`
    # by note_tiers and indexed for Tier-A recall; system-container shared/ is
    # Tier-A-only, excluded from the Tier-B recall union.
    # Flat vaults have no systems, so `recognized` == the flat-fleet set and
    # this is byte-identical to before. Hoist the property once — it rebuilds a
    # set on every access (O(n²) if read in-loop).
    recognized = vault.recognized_top_level
    for d in _child_dirs(vault.root):
        if d.name not in recognized:
            docs.extend(walk_knowledge_tier(d, f"other:{d.name}", vault.root))

    return docs


# ── wikilink graph (Tier A over the JSON index; SQLite edges table is E4) ──

_WIKILINK_RE = re.compile(r"\[\[([^\]|\n]+)(?:\|[^\]\n]*)?\]\]")

# Code spans where a literal ``[[`` is NOT a wikilink (SCHEMA.md §Wikilinks), in
# one pass: a fenced block (``` or ~~~, 3+, run to the matching closer OR to
# end-of-text when the fence is unterminated — CommonMark treats an unclosed
# fence as code through EOF), then inline code. The fenced alternative is tried
# first so a ``[[link]]`` inside a fence is stripped, not caught as inline.
_CODE_RE = re.compile(
    r"(?ms)^[ \t]*(`{3,}|~{3,}).*?(?:^[ \t]*\1[ \t]*$|\Z)"  # fenced (unclosed → EOF)
    r"|`[^`\n]+`"  # inline
)

# Tier priority — the single home, shared by wikilink ambiguity (here) and
# lookup's sort (SCHEMA.md: project > fleet > shared > pack). `system:` is a
# nested-container tier (post-SCHEMA); `other:` is the unrecognized hatch.
_TIER_RANK = {"project": 0, "fleet": 1, "shared": 2, "pack": 3, "system": 4, "other": 5}


def _tier_rank(tier: str) -> int:
    return _TIER_RANK.get(tier.split(":", 1)[0], 9)


def wikilink_targets(text: str) -> list[str]:
    """Ordered-unique ``[[Target]]`` targets in *text*, ignoring code fences and
    inline code (SCHEMA.md: literal ``[[`` in code is not a wikilink). The
    display label after ``|`` is dropped; dedup is case-insensitive, keeping the
    first-seen surface form. A target may not span a newline."""
    body = _CODE_RE.sub("", text)
    seen: dict[str, str] = {}
    for m in _WIKILINK_RE.finditer(body):
        target = m.group(1).strip()
        if target:
            seen.setdefault(target.lower(), target)
    return list(seen.values())


class ResolutionIndex(NamedTuple):
    """Three lowercased name→entries maps, kept SEPARATE so the SCHEMA
    title→alias→slug fall-through can be honored (a title match must beat an
    alias match on a different note). Built once per vault; the graph-wide
    caller (``related``/``build_edges``) reuses one index across every note
    rather than rebuilding it per call."""

    by_title: dict[str, list[dict]]
    by_alias: dict[str, list[dict]]
    by_slug: dict[str, list[dict]]


def build_resolution_index(entries: list[dict]) -> ResolutionIndex:
    by_title: dict[str, list[dict]] = {}
    by_alias: dict[str, list[dict]] = {}
    by_slug: dict[str, list[dict]] = {}
    for e in entries:
        title = str(e.get("title") or "").lower()
        if title:
            by_title.setdefault(title, []).append(e)
        for alias in e.get("aliases") or []:
            by_alias.setdefault(str(alias).lower(), []).append(e)
        slug = str(e.get("slug") or e.get("filename") or "").lower()
        if slug:
            by_slug.setdefault(slug, []).append(e)
    return ResolutionIndex(by_title, by_alias, by_slug)


def resolve_target(target: str, index: ResolutionIndex) -> dict | None:
    """The winning index entry for one ``[[target]]``, or ``None`` if unresolved.

    SCHEMA order (title → alias → slug, fall through only when a step is empty);
    within the winning step, ambiguity goes to the higher-priority tier, then —
    where SCHEMA leaves same-tier ties unspecified — to the note path (a stable,
    walk-order-independent tiebreak, so reindexing never silently reassigns a
    link)."""
    key = target.lower()
    matches = (
        index.by_title.get(key) or index.by_alias.get(key) or index.by_slug.get(key)
    )
    if not matches:
        return None
    return min(
        matches,
        key=lambda e: (_tier_rank(str(e.get("tier", ""))), str(e.get("path", ""))),
    )


def resolve_wikilinks(text: str, vault: "Vault") -> dict[str, dict]:
    """Resolve every ``[[Target]]`` / ``[[Target|label]]`` in *text* against the
    vault index.

    Per SCHEMA.md, case-insensitive, in order: exact **title** → exact **alias**
    → **slug** (explicit ``slug`` field, else the kebab-case filename stem).
    Ambiguity — several notes claim the same name at the *same* step — goes to the
    higher-priority tier (project > fleet > shared > pack). **Unresolved links
    are first-class:** returned with ``path: None`` (they mark wanted-but-unwritten
    notes, reported by ``claudron links``, never an error).

    Returns ``{"[[Target]]": {"path", "title", "tier"}}``, one entry per distinct
    target. **Keys are canonical** — the stripped target, case-folded (so
    ``[[Auth]]`` and ``[[AUTH]]`` collapse to one entry) — for reporting; they do
    not necessarily equal the source substring, so callers rewriting text should
    match by regex, not by dict key.
    """
    targets = wikilink_targets(text)
    if not targets:
        return {}
    index = build_resolution_index(ensure_index(vault).get("entries", []))
    resolved: dict[str, dict] = {}
    for target in targets:
        best = resolve_target(target, index)
        resolved[f"[[{target}]]"] = {
            "path": best.get("path") if best else None,
            "title": best.get("title") if best else None,
            "tier": best.get("tier") if best else None,
        }
    return resolved


def resolve_note_ref(
    vault: "Vault", ref: str, *, entries: list[dict] | None = None
) -> str | None:
    """A graph note reference → its vault-relative path, or ``None``. Accepts a
    title/alias/slug (resolved exactly like a wikilink, via
    :func:`resolve_target`) or an already vault-relative path. The engine home so
    every caller — ``claudron related``, a future MCP ``related`` — shares one
    ref-resolution rule instead of re-deriving it. Pass *entries* to reuse an
    index snapshot the caller already loaded.

    A **path-shaped** ref (contains ``/`` or ends ``.md``) is matched as a path
    first, so an explicit path is never silently redirected to a note that
    happens to carry that string as its title; other refs resolve title→alias→
    slug."""
    if entries is None:
        entries = ensure_index(vault).get("entries", [])
    ref_norm = ref.replace("\\", "/")
    path_shaped = "/" in ref_norm or ref_norm.endswith(".md")
    if path_shaped and any(str(e.get("path")) == ref_norm for e in entries):
        return ref_norm
    hit = resolve_target(ref, build_resolution_index(entries))
    if hit is not None:
        return str(hit.get("path"))
    return ref_norm if any(str(e.get("path")) == ref_norm for e in entries) else None


def _read_note_parts(vault: "Vault", rel_path: str) -> tuple[dict, str]:
    """Header and body of a vault-relative note, empty on any read error / quarantine.
    Quarantined (conflict-marker) notes are not part of the graph, matching the
    index build."""
    try:
        text = read_vault_text(vault.root / rel_path, vault.root)
    except OSError:
        return {}, ""
    if has_conflict_markers(text):
        return {}, ""
    return parse_frontmatter(text)


class Edge(NamedTuple):
    """A link from the note *src*: in its text (``relation`` is ``""``) or in a relation field."""

    src: str
    target: str  # the name as written, brackets off
    dst: str | None  # None: no note has that name
    relation: str


def build_edges(
    vault: "Vault", *, entries: list[dict] | None = None
) -> tuple[list[Edge], list[dict]]:
    """Every outgoing link: ``(edges, entries)``, *entries* being the index
    entries the edges were built from — returned together so a caller
    (``related``, ``link_report``) reuses one ``ensure_index`` snapshot instead of
    loading the index twice. src/dst are vault-relative note paths, dst is
    ``None`` for an unresolved link (a wanted-but-unwritten note). A note's text
    links come before the links of its relation fields.

    Reads each indexed note once, header and body, and resolves against a single
    shared resolution index — O(N), which is the exact work the deferred SQLite
    ``edges`` table will cache; the graph API here computes it on demand (E4
    scale bet). Pass *entries* to reuse an index snapshot the caller already
    loaded (so a command doesn't load the index twice)."""
    if entries is None:
        entries = ensure_index(vault).get("entries", [])
    index = build_resolution_index(entries)
    edges: list[Edge] = []
    for e in entries:
        rel = str(e.get("path") or "")
        if not rel:
            continue  # a pathless entry can't be a graph node — skip, don't fake one
        fm, body = _read_note_parts(vault, rel)
        for target in wikilink_targets(body):
            best = resolve_target(target, index)
            edges.append(Edge(rel, target, best.get("path") if best else None, ""))
        edges.extend(_relation_edges(e, fm, index))
    return edges, entries


def _relation_edges(entry: dict, fm: dict, index: ResolutionIndex) -> Iterator[Edge]:
    """The links a note's relation fields make.

    A ``[[name]]`` that no note has is a wanted note, as in the text; a plain word that no
    note has (``owned_by: [Ops]``) is only a word. Where either end is a person note, only
    ``[[name]]`` counts: a plain name in text is no link either.
    """
    src = str(entry["path"])
    for relation in RELATIONS:
        seen: set[str] = set()
        for target, linked in _relation_values(fm.get(relation)):
            hit = resolve_target(target, index)
            dst = str(hit.get("path")) if hit else None
            if not linked and (
                hit is None or is_person_note(entry, src) or is_person_note(hit, dst)
            ):
                continue
            key = dst or target.lower()
            if key not in seen:
                seen.add(key)
                yield Edge(src, target, dst, relation)


def related(
    vault: "Vault", note_path: str, *, hops: int = 1,
    entries: list[dict] | None = None,
) -> list[dict]:
    """Notes connected to *note_path* through wikilinks within *hops*.

    Returns ``[{path, title, tier, direction, hops, relations, in_text}]``
    sorted by (hops, path). ``relations`` (``[{name, direction}]``) and
    ``in_text`` say what joins a direct neighbor; farther ones have neither.
    For a direct (hop-1) neighbor, ``direction`` is ``out`` (this note links to
    it), ``in`` (it links here), or ``both``; farther neighbors are ``N-hop``.
    Traversal is undirected so a 2-hop reaches a neighbor's neighbor either way.
    Pass *entries* to reuse an index snapshot the caller already loaded (so a
    command that also resolved a ref doesn't load the index twice)."""
    rel = str(note_path)
    edges, entry_list = build_edges(vault, entries=entries)
    entries = {str(e.get("path")): e for e in entry_list}

    # BFS needs full undirected adjacency; direction is only reported for rel's
    # own direct neighbors, so accumulate just those two sets, not a whole-graph
    # directed index.
    adj: dict[str, set[str]] = {}
    out_of_rel: set[str] = set()
    in_to_rel: set[str] = set()
    named: dict[str, dict[str, set[str]]] = {}  # neighbor → relation → directions
    in_text: set[str] = set()
    for src, _t, dst, relation in edges:
        if dst is None:
            continue
        adj.setdefault(src, set()).add(dst)
        adj.setdefault(dst, set()).add(src)
        if src == rel:
            out_of_rel.add(dst)
        if dst == rel:
            in_to_rel.add(src)
        if rel in (src, dst):
            other = dst if src == rel else src
            if relation:
                way = "out" if src == rel else "in"
                named.setdefault(other, {}).setdefault(relation, set()).add(way)
            else:
                in_text.add(other)

    depth_of = {rel: 0}
    frontier = [rel]
    for depth in range(1, hops + 1):
        nxt: list[str] = []
        for node in frontier:
            for nb in adj.get(node, ()):
                if nb not in depth_of:
                    depth_of[nb] = depth
                    nxt.append(nb)
        frontier = nxt

    results = []
    for path, depth in depth_of.items():
        if depth == 0:
            continue
        e = entries.get(path, {})
        if depth == 1:
            out, inn = path in out_of_rel, path in in_to_rel
            direction = "both" if out and inn else ("out" if out else "in")
        else:
            direction = f"{depth}-hop"
        results.append({
            "path": path, "title": e.get("title"), "tier": e.get("tier"),
            "direction": direction, "hops": depth,
            "relations": [
                {"name": name, "direction": "both" if len(ways) == 2 else min(ways)}
                for name in RELATIONS
                if (ways := named.get(path, {}).get(name))
            ],
            "in_text": path in in_text,
        })
    results.sort(key=lambda r: (r["hops"], str(r["path"])))
    return results


def link_report(vault: "Vault") -> dict:
    """Graph health: **broken** links (an unresolved ``[[target]]`` — a
    wanted-but-unwritten note) and **orphan** notes (nothing links to them).

    ``broken``: ``[{src, target}]``; ``orphans``: ``[path]``. Both sorted. An
    orphan is a candidate to link from a hub or to prune; a broken link is a
    prompt to write the wanted note or fix the reference. A broken link that a
    relation field names also has ``relation``."""
    edges, entries = build_edges(vault)
    # One row for each note and missing name, and one for each relation that names it.
    missing: dict[tuple[str, str], tuple[str, set[str]]] = {}
    for src, target, dst, relation in edges:
        if dst is None:
            _first, names = missing.setdefault((src, target.lower()), (target, set()))
            if relation:
                names.add(relation)
    broken: list[dict] = []
    for (src, _key), (target, names) in missing.items():
        for name in sorted(names) or [""]:
            broken.append({"src": src, "target": target, **({"relation": name} if name else {})})
    broken.sort(key=lambda b: (b["src"], b["target"].lower(), b.get("relation", "")))
    # Inbound edges from OTHER notes only — a note's link to itself is not
    # something-links-to-it, so a self-only-linking note is still an orphan.
    linked_to = {e.dst for e in edges if e.dst is not None and e.dst != e.src}
    orphans = sorted(
        p for e in entries if (p := str(e.get("path") or "")) and p not in linked_to
    )
    return {"broken": broken, "orphans": orphans}
