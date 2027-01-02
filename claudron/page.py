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
from html.entities import html5

from .doctor import _PRE_SESSION_TAG
from .knowledge import _read_note, _relation_targets, build_resolution_index, fenced_lines, index_entry, \
    resolve_target, section_headings
from .schema import STATUS_VOCAB, _as_str_list, has_conflict_markers, is_reviewed, parse_note, trust_class, \
    vocab_value
from .subjects import _day
from .vault import Vault, index_files

#: The most decisions one page holds, and the most characters of one part of a note and of a status.
MAX_DECISIONS = 40
MAX_PART = 600
MAX_STATUS = 40

#: Characters Markdown can read as more than themselves anywhere in a line.
_MARKS = str.maketrans({c: "\\" + c for c in "\\`*_[]<>|~&"})
#: The same for a title, which stands in a heading.
_TITLE_MARKS = str.maketrans({c: "\\" + c for c in "\\`*_[]<>|~#&"})
#: A list marker, kept so that a list stays a list inside its quote.
_LIST = re.compile(r"(?:[-*+]|[0-9]{1,9}[.)]) +(?=\S)")
#: A line that would make a rule, or of the line above it a heading or a table.
_RULE = re.compile(r"(?:=+|:?-+:?|([-*_])[ \t]*(?:\1[ \t]*){2,})[ \t]*")
#: Characters that show nothing, though they are no control characters, but for
#: some that scripts and emoji use.
_SHOWS_NOTHING = frozenset({0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x2065, 0x2800, 0x3164, 0xFFA0,
                            *range(0xFE00, 0xFE0E), *range(0xFFF0, 0xFFF9), *range(0xE0000, 0xE1000)})
#: A web address in a line of a note, what more often closes a sentence than ends one, and the brackets.
_ADDRESS = re.compile(r"(?i:https?)://[\w\[][^\s<>]*")
_AFTER_ADDRESS = "?!.,:;*_~'\"`|"
_BRACKETS = {")": "(", "]": "[", "}": "{"}
#: What may be read as a character, in a web address too: ``&name;``, ``&#1;`` or ``&#x1;``.
_REFERENCE = re.compile(r"&(#[0-9]{1,8};|#[xX][0-9a-fA-F]{1,8};|[A-Za-z][A-Za-z0-9]{0,31};)")
#: The statuses that the page has its own way to show.
_STATUSES = STATUS_VOCAB["decision"]["canonical"]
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
    other_status: str | None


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
    notes, aside = _read_project(vault, page, since)
    replaced = _replacements(notes, aside)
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


def _read_project(vault: Vault, page: Page, since: date | None) -> tuple[list[_Note], list[_Note]]:
    """The decisions of the project that go on the page, and those left out of it that still say what they replace:
    the archived ones and, with ``since``, the undated ones. Every other note that may be one is only counted."""
    notes, aside = [], []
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
        if vocab_value(entry["type"]) != page.type:
            continue
        note = _Note(entry, header, body, _day(header.get("created")))
        if since and note.day is None:
            reason = "undated"
        elif since and note.day < since:
            continue
        elif vocab_value(entry["status"]) == "archived":
            reason = "archived"
        elif _unreviewed_from_outside(entry):
            reason = "external"
        else:
            notes.append(note)
            continue
        page.left_out[reason] += 1
        if not _unreviewed_from_outside(entry):
            aside.append(note)
    return notes, aside


def _unreviewed_from_outside(entry: dict) -> bool:
    """The page's own rule: a note from a session or the web that nobody has reviewed, which default reads
    withhold, and one that only the older harvest tag marks as from a session, which they still show."""
    return trust_class(entry["maturity"], entry["source_type"]) == "external" or (
        _PRE_SESSION_TAG in _as_str_list(entry["tags"]) and not is_reviewed(entry["maturity"]))


def _replacements(notes: list[_Note], aside: list[_Note]) -> dict[str, str | None]:
    """``{path of a replaced decision: the path of what replaced it}``: ``""`` for a replacement that is not on
    the page, and ``None`` when no note says which it was. A note ``aside`` replaces too, and is never named."""
    replaced: dict[str, str | None] = {}
    for note in notes:
        successors = _relation_targets(note.header.get("superseded_by"))
        if successors or vocab_value(note.entry["status"]) == "superseded":
            named = [hit for name in successors for hit in _other(name, notes, note, newer=True)]
            if named:
                replaced[note.entry["path"]] = named[0]["path"]
                continue
            # "" stands for a note that is not on the page. A name the page has, on no day that fits, says nothing.
            others = build_resolution_index([n.entry for n in notes if n is not note])
            away = successors and not any(resolve_target(name, others) for name in successors)
            replaced[note.entry["path"]] = "" if away else None
    for note in sorted(notes, key=lambda n: (n.day or date.min, n.entry["path"]), reverse=True):
        for name in _superseded_names(note):
            for hit in _other(name, notes, note, newer=False):
                if not replaced.get(hit["path"]):
                    replaced[hit["path"]] = note.entry["path"]
    # What a note aside names is looked for among all of them, so that it means what it would mean on the page.
    shown = {note.entry["path"] for note in notes}
    for note in aside:
        for name in _superseded_names(note):
            for hit in _other(name, notes + aside, note, newer=False):
                if hit["path"] in shown:
                    replaced[hit["path"]] = replaced.get(hit["path"]) or ""
    return replaced


def _other(name: str, notes: list[_Note], asking: _Note, *, newer: bool) -> list[dict]:
    """What ``name`` stands for, the note that asks left out of the match: it cannot replace itself. Where
    several notes carry the name, or the note that asks carries it the way they do (title and title), it means
    all of those of the nearest day before its own, or after it for a replacement it names (``newer``). With
    none there, it means those of its own day or without a date that don't say the same of that name, and with
    none of those either, a name that isn't its own means the one note it resolves to."""
    index = build_resolution_index([n.entry for n in notes if n is not asking])
    hit = resolve_target(name, index)
    if not hit:
        return []
    key = name.lower()
    way = next(way for way in ("by_title", "by_alias", "by_slug") if key in getattr(index, way))
    own = key in getattr(build_resolution_index([asking.entry]), way)
    found = {entry["path"] for entry in getattr(index, way)[key]}
    if not own and len(found) == 1:
        return [hit]
    side = sorted((n for n in notes if n.entry["path"] in found), key=lambda n: n.entry["path"])
    if asking.day and (dated := [n for n in side if n.day and (n.day > asking.day if newer else n.day < asking.day)]):
        nearest = (min if newer else max)(n.day for n in dated)
        return [n.entry for n in dated if n.day == nearest]
    level = [n.entry for n in side if (not asking.day or n.day in (None, asking.day)) and not _says(n, key, newer)]
    return level or ([] if own else [hit])


def _says(note: _Note, key: str, newer: bool) -> bool:
    """Whether ``note`` names ``key`` as what replaced it (``newer``), or else as what it replaces."""
    names = _relation_targets(note.header.get("superseded_by")) if newer else _superseded_names(note)
    return key in (name.lower() for name in names)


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
            text = _cut(text, at if at > MAX_PART // 2 else MAX_PART).rstrip()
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
        has_decision_section=has_section, decision=decided, why=why, cut=bool(cut),
        other_status=_other_status(note.header.get("status")))


def _other_status(status: object) -> str | None:
    """The header's status where the page has no way of its own to show it, such as ``rejected``, cut if long."""
    if vocab_value(status) in ("", *_STATUSES):
        return None
    text = str(status)
    return text if len(text) <= MAX_STATUS else _cut(text, MAX_STATUS) + "…"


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
    if decision.other_status and (status := _one_line(decision.other_status)):
        when += f", status: {status}"
    if decision.expired_since:
        when += f", past its date since {decision.expired_since}"
    if replaced:
        by = decision.replaced_by
        when += (f", replaced by: {_title_line(by)}" if by
                 else ", replaced" if by is None else ", replaced by a note that is not on this page")
    quoted: list[str] = []
    parts = [("Summary", decision.summary),
             ("Decision" if decision.has_decision_section else "Text", decision.decision),
             ("Why", decision.why)]
    for label, text in parts:
        if not text:
            continue
        lines = [_quoted_line(line) for line in text.splitlines()]
        if _LIST.match(lines[0]) or lines[0].startswith(" "):
            lines = [f"**{label}:**", "", *lines]  # a list cannot start on the label's own line
        else:
            lines[0] = f"**{label}:** {lines[0]}"
        quoted += ([""] if quoted else []) + lines
    out = [f"### {_title_line(decision.title)}", when, *(f"> {line}" if line else ">" for line in quoted)]
    if decision.cut:
        path = _clean(decision.path)
        shown = _one_line(path) if "`" in path else f"`{path}`"
        out += ["", f"Cut here. All of it is in {shown}."]
    return out


def _clean(text: str) -> str:
    """Without control characters, the ones that reorder or hide what follows them, or that show nothing."""
    return "".join(c for c in text if ord(c) not in _SHOWS_NOTHING
                   and (unicodedata.category(c) not in ("Cc", "Cs", "Cf") or c in "\u200c\u200d"))


def _one_line(text: str) -> str:
    words = (_clean(word) for word in text.split())
    return _marked(" ".join(word for word in words if word), _TITLE_MARKS)


def _title_line(title: str) -> str:
    return _one_line(title) or "(no title)"


def _quoted_line(line: str) -> str:
    """One line of a note as it stands inside a quote: it starts no heading, rule, fence, link or table."""
    line = _clean(line.expandtabs(4)).rstrip()
    text = line.lstrip(" ")
    before = line[:len(line) - len(text)]
    # Behind a list mark a line can start all that it can start at the margin.
    while not _RULE.fullmatch(text) and (marker := _LIST.match(text)):
        before, text = before + marker[0], text[marker.end():]
    if _RULE.fullmatch(text):
        return before + "\\" + text
    text = _marked(text)
    return before + ("\\" + text if text.startswith("#") else text)


def _cut(text: str, at: int) -> str:
    """``text`` up to ``at``, or up to the start of a web address that a cut there would split."""
    for found in _ADDRESS.finditer(text):
        if found.start() < at < found.end():
            return text[:found.start()]
    return text[:at]


def _marked(text: str, marks: dict[int, str] = _MARKS) -> str:
    """``text`` with its marks escaped, but for a web address: that is written as a link to just what it says."""
    out, done = [], 0
    for found in _ADDRESS.finditer(text):
        address = found[0]
        while address[-1] in _AFTER_ADDRESS or (
                address[-1] in _BRACKETS and address.count(address[-1]) > address.count(_BRACKETS[address[-1]])):
            address = address[:-1]
        out += [text[done:found.start()].translate(marks), "<", _REFERENCE.sub(_kept, address), ">"]
        done = found.start() + len(address)
    return "".join(out) + text[done:].translate(marks)


def _kept(found: re.Match) -> str:
    """An ``&`` of an address, written ``&amp;`` only where it would be read as a character."""
    reads = found[1].startswith("#") or found[1] in html5
    return "&amp;" + found[1] if reads else found[0]
