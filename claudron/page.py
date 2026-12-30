"""``page``: one project's decisions as a page of Markdown, for a person to read or hand on.

It reads the notes of the named project's folder and nothing else, the way the
index reads them, and writes nothing. What a note says is quoted, so it can
neither pass for the page's own words nor change how the page is laid out.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import asdict, dataclass, field
from datetime import date

from .doctor import _PRE_SESSION_TAG
from .knowledge import _read_note, _relation_targets, build_resolution_index, fenced_lines, index_entry, \
    resolve_target, section_headings
from .schema import _as_str_list, has_conflict_markers, is_reviewed, parse_note, trust_class, vocab_value
from .subjects import _day
from .vault import Vault, index_files

#: The most decisions one page holds, and the most characters of one part of a note.
MAX_DECISIONS = 40
MAX_PART = 600

#: Characters Markdown can read as more than themselves anywhere in a line.
_MARKS = str.maketrans({c: "\\" + c for c in "\\`*_[]<>|~"})
#: The same for a title, which stands in a heading.
_TITLE_MARKS = str.maketrans({c: "\\" + c for c in "\\`*_[]<>|~#&"})
#: A list marker, kept so that a list stays a list inside its quote.
_LIST = re.compile(r"(?:[-*+]|[0-9]{1,9}[.)]) (?=\S)")
#: A line that would make a rule, or a heading of the line above it.
_RULE = re.compile(r"(?:=+|-+|([-*_])[ \t]*(?:\1[ \t]*){2,})[ \t]*")
#: A link that is all there is on its line, after a list mark or none.
_ALONE_LINK = re.compile(r"[ \t]*(?:(?:[-*+]|[0-9]{1,9}[.)])[ \t]+)?(\[\[[^\[\]]+\]\])[ \t]*")


@dataclass
class Decision:
    """One decision as the page shows it."""

    title: str
    path: str
    date: str | None
    draft: bool
    expired_since: str | None
    replaced_by: str | None
    summary: str | None
    has_decision_section: bool
    decision: str
    why: str | None
    cut: bool


@dataclass
class Page:
    """A project's decisions, and how many notes are not among them, by reason."""

    project: str
    known_project: bool = True
    type: str = "decision"
    since: str | None = None
    current: list[Decision] = field(default_factory=list)
    replaced: list[Decision] = field(default_factory=list)
    left_out: dict[str, int] = field(default_factory=lambda: dict.fromkeys(
        ("archived", "external", "conflict", "unreadable", "undated", "over_cap"), 0))

    def as_dict(self) -> dict:
        return asdict(self)


@dataclass
class _Note:
    """A decision that goes on the page, before it is known what replaced it."""

    entry: dict
    header: dict
    body: str
    day: date | None


def decisions_page(vault: Vault, project: str, *, since: date | None = None, today: date | None = None) -> Page:
    """The decisions of ``projects/<project>/``: the current ones, then the replaced ones, newest first."""
    page = Page(project, known_project=project in vault.projects, since=since.isoformat() if since else None)
    if not page.known_project:
        return page
    notes = _read_project(vault, page, since)
    replaced = _replacements(notes)
    notes.sort(key=lambda n: (str(n.entry["title"]).lower(), n.entry["path"]))
    notes.sort(key=lambda n: n.day or date.min, reverse=True)
    notes.sort(key=lambda n: n.entry["path"] in replaced)  # stable: current first, each part newest first
    page.left_out["over_cap"] = max(0, len(notes) - MAX_DECISIONS)
    shown = notes[:MAX_DECISIONS]
    titles = {n.entry["path"]: str(n.entry["title"]) for n in shown}
    for note in shown:
        path = note.entry["path"]
        by = replaced.get(path)
        part = page.replaced if path in replaced else page.current
        part.append(_decision(note, titles.get(by, "") if by else by, path in replaced, today or date.today()))
    return page


def _read_project(vault: Vault, page: Page, since: date | None) -> list[_Note]:
    """The decisions of the project that go on the page; every other note that may be one is counted."""
    notes = []
    for path, (tier, _) in sorted(index_files(vault).items()):
        if tier != f"project:{page.project}":
            continue
        md = vault.root / path
        text = _read_note(md, vault.root)
        if text is not None and has_conflict_markers(text):
            page.left_out["conflict"] += 1
            continue
        header, body, error = (None, "", "unreadable") if text is None else parse_note(text)
        if error:
            page.left_out["unreadable"] += 1
            continue
        entry = index_entry(header, body, md, tier, vault.root)
        if entry["type"] != page.type:
            continue
        day = _day(header.get("created"))
        if since and day is None:
            page.left_out["undated"] += 1
        elif since and day < since:
            continue
        elif vocab_value(entry["status"]) == "archived":
            page.left_out["archived"] += 1
        elif _unreviewed_from_outside(entry):
            page.left_out["external"] += 1
        else:
            notes.append(_Note(entry, header, body, day))
    return notes


def _unreviewed_from_outside(entry: dict) -> bool:
    """What default reads withhold: a note from a session or the web that nobody has reviewed. The older
    harvest tag says the same about a note that has not been moved to ``source_type`` yet."""
    return trust_class(entry["maturity"], entry["source_type"]) == "external" or (
        _PRE_SESSION_TAG in _as_str_list(entry["tags"]) and not is_reviewed(entry["maturity"]))


def _replacements(notes: list[_Note]) -> dict[str, str | None]:
    """``{path of a replaced decision: the path of what replaced it}``, looking only among the page's notes:
    ``""`` for a replacement that is not one of them, and ``None`` when no note says which it was."""
    index = build_resolution_index([n.entry for n in notes])
    replaced: dict[str, str | None] = {}
    for note in notes:
        entry = note.entry
        successors = _relation_targets(note.header.get("superseded_by"))
        if successors or vocab_value(entry["status"]) == "superseded":
            named = [hit for name in successors
                     if (hit := resolve_target(name, index)) and hit["path"] != entry["path"]]
            replaced[entry["path"]] = named[0]["path"] if named else "" if successors else None
    for note in sorted(notes, key=lambda n: (n.day or date.min, n.entry["path"]), reverse=True):
        for name in _superseded_names(note):
            hit = resolve_target(name, index)
            if hit and hit["path"] != note.entry["path"] and not replaced.get(hit["path"]):
                replaced[hit["path"]] = note.entry["path"]
    return replaced


def _superseded_names(note: _Note) -> list[str]:
    """What a decision says it replaces: the header's ``supersedes``, and each link that stands alone on a
    line of its ``## Supersedes`` section. A link inside a sentence names nothing."""
    lines = _sections(note.body.splitlines()).get("supersedes", "").split("\n")
    code = fenced_lines(lines)
    alone = [m[1] for n, line in enumerate(lines) if n not in code and (m := _ALONE_LINK.fullmatch(line))]
    return _relation_targets(note.header.get("supersedes")) + _relation_targets(alone)


def _decision(note: _Note, replacer: str | None, is_replaced: bool, today: date) -> Decision:
    expires = _day(note.header.get("expires"))
    lines = note.body.splitlines()
    parts = _sections(lines)
    has_section = "decision" in parts
    if not has_section:
        while lines and (not lines[0].strip() or lines[0].startswith("# ")):
            lines = lines[1:]
    cut = []

    def part(text: str | None) -> str | None:
        text = (text or "").strip("\n").rstrip()
        if len(text) > MAX_PART:
            cut.append(True)
            head = text[:MAX_PART]
            at = max(head.rfind(" "), head.rfind("\n"))
            text = head[:at if at > MAX_PART // 2 else MAX_PART].rstrip()
        return text or None

    summary = part(str(note.header.get("description") or ""))
    decided = part(parts["decision"] if has_section else "\n".join(lines)) or ""
    why = part(parts.get("rationale", "").strip() or parts.get("context")) if has_section else None
    return Decision(
        title=str(note.entry["title"]), path=note.entry["path"],
        date=note.day.isoformat() if note.day else None,
        draft="draft" in (vocab_value(note.entry["status"]), vocab_value(note.entry["maturity"])),
        expired_since=expires.isoformat() if expires and today > expires and not is_replaced else None,
        replaced_by=replacer, summary=summary,
        has_decision_section=has_section, decision=decided, why=why, cut=bool(cut))


def _sections(lines: list[str]) -> dict[str, str]:
    """``{lower-cased level-2 heading: its text}``, the first of two headings of one name."""
    heads = section_headings(lines)
    ends = [n for n, _ in heads[1:]] + [len(lines)]
    found: dict[str, str] = {}
    for (start, name), end in zip(heads, ends):
        found.setdefault(name.strip().lower(), "\n".join(lines[start + 1:end]).strip("\n"))
    return found


# ── the page as Markdown ─────────────────────────────────────────────


def render(page: Page) -> str:
    """The page's Markdown, its last line saying what was left out and why."""
    made_from = "From the notes of this project only"
    if page.since:
        made_from += f", created on {page.since} or later"
    out = [f"# Decisions of project {_one_line(page.project)}", made_from + "."]
    for heading, decisions in (("Current", page.current), ("Replaced", page.replaced)):
        if decisions:
            out += ["", f"## {heading}"]
        for decision in decisions:
            out += ["", *_entry_lines(decision, heading == "Replaced")]
    out += ["", f"Left out: {left_out_words(page) or 'nothing'}."]
    return "\n".join(out)


def left_out_words(page: Page) -> str:
    """How many notes are not on the page and why, or ``""``."""
    reasons = (
        ("archived", "archived decision", "archived decisions", ""),
        ("external", "unreviewed decision", "unreviewed decisions", " from a session or a web page"),
        ("conflict", "note", "notes", " with a merge conflict"),
        ("unreadable", "note that cannot be read", "notes that cannot be read", ""),
        ("undated", "decision", "decisions", " with no created date that can be read"),
        ("over_cap", "decision", "decisions", f" over the {MAX_DECISIONS} a page holds"),
    )
    return ", ".join(f"{n} {one if n == 1 else many}{rest}"
                     for key, one, many, rest in reasons if (n := page.left_out[key]))


def _entry_lines(decision: Decision, replaced: bool) -> list[str]:
    when = decision.date or "no date"
    if decision.draft:
        when += ", draft"
    if decision.expired_since:
        when += f", past its date since {decision.expired_since}"
    if replaced:
        by = decision.replaced_by
        when += (f", replaced by: {_one_line(by)}" if by
                 else ", replaced" if by is None else ", replaced by a note that is not on this page")
    quoted: list[str] = []
    parts = [("Summary", decision.summary),
             ("Decision" if decision.has_decision_section else "", decision.decision),
             ("Why", decision.why)]
    for label, text in parts:
        if not text:
            continue
        lines = [_quoted_line(line) for line in text.splitlines()]
        if label and (_LIST.match(lines[0]) or lines[0].startswith(" ")):
            lines = [f"{label}:", "", *lines]  # a list cannot start on the label's own line
        elif label:
            lines[0] = f"{label}: {lines[0]}"
        quoted += ([""] if quoted else []) + lines
    out = [f"### {_one_line(decision.title)}", when, *(f"> {line}" if line else ">" for line in quoted)]
    if decision.cut:
        path = _clean(decision.path)
        shown = _one_line(path) if "`" in path else f"`{path}`"
        out += ["", f"Cut here. All of it is in {shown}."]
    return out


def _clean(text: str) -> str:
    """Without control characters, or the ones that reorder or hide what follows them."""
    return "".join(c for c in text if unicodedata.category(c) not in ("Cc", "Cs", "Cf") or c in "\u200c\u200d")


def _one_line(text: str) -> str:
    words = (_clean(word) for word in text.split())
    return " ".join(word for word in words if word).translate(_TITLE_MARKS)


def _quoted_line(line: str) -> str:
    """One line of a note as it stands inside a quote: it starts no heading, rule, fence, link or table."""
    line = _clean(line.expandtabs(4)).rstrip()
    text = line.lstrip(" ")
    indent = line[:len(line) - len(text)]
    if _RULE.fullmatch(text):
        return indent + "\\" + text
    marker = _LIST.match(text)
    if marker:
        return indent + marker[0] + text[marker.end():].translate(_MARKS)
    text = text.translate(_MARKS)
    return indent + ("\\" + text if text.startswith("#") else text)
