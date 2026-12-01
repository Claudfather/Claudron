"""Read-only worklist for explicit note lifecycle and integrity signals."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import yaml

from .schema import _SchemaLoader, has_conflict_markers, split_fence
from .vault import Vault, iter_markdown_files, note_tiers


def _has_symlink(path: Path, root: Path) -> bool:
    for part in path.relative_to(root).parts:
        root = root / part
        if root.is_symlink():
            return True
    return False


def _has_successor(value: object) -> bool:
    # YAML reads an unquoted [[Target]] as a nested list.
    if isinstance(value, list) and len(value) == 1:
        inner = value[0]
        value = f"[[{inner[0]}]]" if (
            isinstance(inner, list) and len(inner) == 1 and isinstance(inner[0], str)
        ) else None
    if not isinstance(value, str):
        return False
    link = value.strip()
    if not (link.startswith("[[") and link.endswith("]]")):
        return False
    ref = link[2:-2]
    return bool(ref.split("|", 1)[0].strip()) and not any(c in ref for c in "[]\r\n")


def _assess(path: Path, effective_day: date, *, conventions: bool) -> tuple[str | None, list[str]]:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return None, ["unreadable"]
    if has_conflict_markers(text):
        return None, ["conflict_markers"]

    raw, _, opened = split_fence(text)
    if conventions and not opened:
        return None, []
    try:
        fm = yaml.load(raw, Loader=_SchemaLoader) if raw is not None else None
    # PyYAML's scalar constructors can raise built-in exceptions for malformed
    # explicitly tagged values, e.g. !!int bogus, !!int '', and !!bool bogus.
    except (yaml.YAMLError, ValueError, LookupError, OverflowError, RecursionError):
        fm = None
    if not isinstance(fm, dict):
        return None, ["invalid_frontmatter"]
    if conventions or fm.get("type") == "person":
        return None, []

    status = fm.get("status")
    if isinstance(status, (list, dict, set)):
        return None, ["invalid_frontmatter"]
    expires = None
    if "expires" in fm:
        expiry = fm["expires"]
        if not isinstance(expiry, (str, date)):
            return None, ["invalid_frontmatter"]
        try:
            expires = date.fromisoformat(str(expiry))
        except ValueError:
            return None, ["invalid_frontmatter"]

    reasons = []
    if expires is not None and expires < effective_day:
        reasons.append("expired")
    if status == "stale":
        reasons.append("stale")
    if status == "superseded" and not _has_successor(fm.get("superseded_by")):
        reasons.append("missing_successor")
    title = fm.get("title")
    return title if isinstance(title, str) else None, reasons


def review_worklist(vault: Vault, *, as_of: date | None = None) -> list[dict]:
    """Return actionable items in vault-relative path order."""
    effective_day = as_of or date.today()
    conventions_path = vault.shared / "CONVENTIONS.md"
    candidates = {conventions_path: "shared"}
    for base, tier in note_tiers(vault):
        if tier != "personal" and not _has_symlink(base, vault.root):
            for path in iter_markdown_files(base):
                candidates.setdefault(path, tier)

    items = []
    for path, tier in sorted(candidates.items(), key=lambda item: item[0].as_posix()):
        if _has_symlink(path, vault.root) or not path.is_file():
            continue
        title, reasons = _assess(path, effective_day, conventions=path == conventions_path)
        if reasons:
            items.append({
                "path": path.relative_to(vault.root).as_posix(),
                "tier": tier,
                "title": title,
                "reasons": reasons,
            })
    return items
