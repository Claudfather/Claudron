"""Claudron CLI — portable knowledge for people and agents."""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

from . import CAPABILITIES, __version__
from .engine import ScopeError, append_addendum, capture, compose_note, home_skeleton, resolve_target_dir
from .schema import (
    HOMES,
    MATURITY_VALUES,
    RELATIONS,
    SOURCE_TYPES,
    TYPES,
    Finding,
    _as_str_list,
    slugify,
    validate_path,
)
from .structure import StructureError, check_structure, fix_structure, is_fixable
from .vault import (
    IDENTITY_FILE,
    SCAFFOLD_TREE,
    SKIP_DIRS,
    Vault,
    VaultError,
    detect,
    find_legacy_root,
    init,
    is_within_root,
    scaffold_shared_tree,
    split_commit_refusals,
    status,
    vault_markdown_files,
)
from .hooks import (
    HOOK_EVENTS,
    default_settings_path,
    merge_settings,
    read_settings,
    resolve_executable,
    run_hook,
    settings_snippet,
)
from .knowledge import (
    build_index,
    ensure_index,
    external_withheld,
    link_report,
    load_index,
    refresh_index,
    lookup,
    related,
    resolve_note_ref,
)
from .graph import build_graph, render_html
from .promote import promote
from . import ops
from . import tags as tags_mod
from .amend import AmendError, AmendResult, amend
from .runs import RunError, revert_run
from .page import decisions_page, left_out_words, render as render_page
from .subjects import created_since, resolve, subjects
from .session import _summary, derive_project, held_back_block, recall, render_brief
from .sync import SyncError, check, escape_controls, left_behind_line, pull_ff_only, run_git, sync


# ── output contract (CLI_CONTRACT.md) ─────────────────────────────────
#
# stdout carries payload only (session hooks inject it verbatim);
# diagnostics go to stderr. --json emits exactly one envelope on stdout.


def _envelope(command: str, data: dict, findings: list[Finding] | None = None) -> dict:
    errors = [f.to_dict() for f in findings or [] if f.severity == "error"]
    warnings = [f.to_dict() for f in findings or [] if f.severity == "warning"]
    return {
        "ok": not errors,
        "command": command,
        "data": data,
        "warnings": warnings,
        "errors": errors,
    }


def _emit_json(command: str, data: dict, findings: list[Finding] | None = None) -> None:
    print(json.dumps(_envelope(command, data, findings), indent=2, default=str))


# ── vault resolution ──────────────────────────────────────────────────
#
# The vault-address contract (CLI_CONTRACT.md §Environment) is one
# normative table; this tuple is its code half, pinned by a
# doc-parity test. Add a name to the table and to VAULT_ENV_VARS in the
# same commit — three repos build against that table, and the last time
# doc and code disagreed the two spellings resolved different vaults (#30).

VAULT_ENV_VARS = ("CLAUDRON_VAULT_PATH",)
"""Env names read for the vault address, in precedence order. The canonical
name is what Claudlobby's composer emits per bot — reading it is what makes
the CLI the fleet's contract floor."""


def _detect_vault(args) -> Vault | None:
    """The resolution chain, policy-free (CLI_CONTRACT.md §Environment):
    --vault flag → the VAULT_ENV_VARS ladder → walk-up. _resolve_vault adds
    exit-3-on-None; hooks pass None through (fail-open contract)."""
    vault_hint = getattr(args, "vault", None)
    if not vault_hint:
        for var in VAULT_ENV_VARS:
            vault_hint = os.environ.get(var)
            if vault_hint:
                break
    return detect(Path(vault_hint)) if vault_hint else detect()


def _resolve_vault(args) -> Vault:
    """Resolve vault or exit 3 (environment error, CLI contract)."""
    vault = _detect_vault(args)
    if vault is None:
        legacy = find_legacy_root()
        if legacy is not None:
            # A vault from before the identity file (#183): walk-up no longer
            # binds it. Name the one command that brings it current, instead of
            # a bare "no vault" that reads as if the vault were gone.
            print(
                f"no vault found — {legacy} looks like a vault without its "
                f"identity file ({IDENTITY_FILE}), which walk-up now requires\n"
                f"  migrate it:  claudron doctor --vault {legacy} --fix",
                file=sys.stderr,
            )
            sys.exit(3)
        print(
            "no vault found\n"
            "  create one:  claudron init <path>\n"
            "  or specify:  claudron --vault <path> <command>",
            file=sys.stderr,
        )
        sys.exit(3)  # environment error (CLI_CONTRACT.md)
    return vault


# ── .claudron config ─────────────────────────────────────────────────


def _consumer_root(value: str) -> Path:
    """argparse ``type`` for ``--root``: the consumer root the caller declares.

    The engine never looks for a consumer's root itself -- no walk, no tree
    shape, and no working directory: an empty value, such as an unset
    ``"$VAR"``, is refused rather than resolved to ``.`` (CLI_CONTRACT.md
    §Bridge file). A path that is not a directory is a usage error too, exit 2
    like any other bad argument.
    """
    if not value:
        raise argparse.ArgumentTypeError("empty path")
    root = Path(value).expanduser().resolve()
    if not root.is_dir():
        raise argparse.ArgumentTypeError(f"not a directory: {root}")
    return root


def _read_claudron_config(path: Path) -> dict[str, str]:
    """Read shell-sourceable ``.claudron`` config file. Returns parsed key=value pairs."""
    result: dict[str, str] = {}
    if not path.is_file():
        return result
    for line in path.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        if "=" in line:
            key, _, val = line.partition("=")
            result[key.strip()] = val.strip()
    return result


def _stage_or_warn(vault, paths: list[Path]) -> None:
    """Stage what a CLI door wrote, for the next `sync`; a failure is a warning on stderr."""
    from .engine import stage_written

    for warning in stage_written(vault, paths):
        print(f"warning: {_finding_text(warning)}", file=sys.stderr)


def _uncommitted(root: Path) -> list[str] | None:
    """Every uncommitted path when *root* is the top of a git work tree of its own, else None."""
    from .sync import DEFAULT_GIT_TIMEOUT, uncommitted_paths

    try:
        if not root.is_dir():
            return None
        top = run_git(root, "rev-parse", "--show-toplevel")
        if top.returncode != 0 or Path(top.stdout.strip()).resolve() != root.resolve():
            return None
        return uncommitted_paths(root, DEFAULT_GIT_TIMEOUT)
    except SyncError:
        return None


def _write_claudron_config(path: Path, vault_path: Path) -> None:
    """Write ``.claudron`` config pointing to vault."""
    path.write_text(
        f"# .claudron — auto-generated by claudron plug\nvault={vault_path}\n"
    )


# ── commands ──────────────────────────────────────────────────────────


def cmd_init(args) -> int:
    path = Path(args.path).expanduser()
    # Adopting a repository of its own: what init writes is staged for the next
    # `sync`, which commits what the write door staged (without this the identity
    # file would never reach another clone). Read before, so a change somebody
    # already had in progress is left to them.
    before = _uncommitted(path) if not getattr(args, "personal", False) else None
    try:
        root = init(path, adopt=args.adopt)
    except VaultError as e:
        print(str(e), file=sys.stderr)
        return 2

    if getattr(args, "personal", False):
        return _init_personal(args, root)

    if before is not None:
        vault = detect(root)
        wrote = sorted(set(_uncommitted(root) or ()) - set(before))
        if vault is not None and wrote:
            _stage_or_warn(vault, [root / rel for rel in split_commit_refusals(wrote)[0]])

    if args.json:
        _emit_json(
            "init",
            {"root": str(root), "scaffold": [f"_shared/{n}" for n in SCAFFOLD_TREE]},
        )
        return 0
    print(f"vault created at {root}")
    for name in SCAFFOLD_TREE:
        print(f"  _shared/{name}/")
    print("  projects/")
    print("next: claudron validate   (audits the vault's structure)", file=sys.stderr)
    return 0


def _init_personal(args, root: Path) -> int:
    """The two-command bootstrap (E2): vault + git repo + a real first
    note proving the loop, then the machine-B one-liners. The smoke test
    is honest — a broken loop reports, it doesn't hide (verify mandate)."""
    from datetime import date

    # Git repo: init only when the vault isn't already inside one — never
    # re-init or commit over user history (--adopt case). run_git maps a
    # missing git binary to SyncError → clean exit 3 instead of a
    # traceback on the exact fresh machine this command targets.
    try:
        if run_git(root, "rev-parse", "--git-dir").returncode != 0:
            made = run_git(root, "init", "--initial-branch=main")
            if made.returncode != 0:
                print(
                    f"git init failed: {made.stderr.strip()[:200]}",
                    file=sys.stderr,
                )
                return 3
    except SyncError as exc:
        print(f"{exc} — the SD card needs git", file=sys.stderr)
        return 3  # environment error

    # Doctor-style smoke test as a REAL first note: capture through the
    # engine, then prove recall serves it. Bootstraps trust in the loop.
    vault = detect(root)
    try:
        result = capture(
            vault,
            note_type="knowledge",
            title="Vault Bootstrap",
            body=(
                f"Vault created {date.today().isoformat()} via "
                "`claudron init --personal`. Captures land as maturity: "
                "draft; promote what proves true."
            ),
            owner=_derive_owner(args),
        )
        smoke_ok = result.action == "created"
        if smoke_ok:
            data = recall(vault, project=None, query="vault bootstrap")
            # A capture is a draft, so recall lists it as awaiting review: served either way.
            smoke_ok = any(
                n["title"] == "Vault Bootstrap" for n in data["notes"] + data["unverified"]
            )
    except Exception as exc:
        print(f"smoke test failed: {exc}", file=sys.stderr)
        return 1
    if not smoke_ok:
        print(
            "smoke test failed: bootstrap note not served by recall",
            file=sys.stderr,
        )
        return 1

    # Commit the scaffold + bootstrap note so machine B's clone gets it —
    # and say so when it fails (an unconditional success message would tell
    # the user to push a commit that doesn't exist). run_git injects a fallback
    # identity for commits (#91), so an unset git identity no longer fails this;
    # a failure here now signals something else (a locked/unwritable repo). A
    # git call past its bound is the same failed seed commit, reported below.
    # The same rule as `sync`: notes and vault files only, never a credential-shaped
    # name. Anything else in an adopted folder stays on disk, uncommitted, and is
    # named. Committed through the door's own primitive, so only the seed is taken.
    from .sync import DEFAULT_GIT_TIMEOUT, commit_paths, name_paths, uncommitted_paths
    seed_msg = "claudron init --personal"
    try:
        seed, refused = split_commit_refusals(uncommitted_paths(root, DEFAULT_GIT_TIMEOUT) or [])
        committed = bool(seed) and commit_paths(root, seed, seed_msg).ok
    except SyncError:
        refused, committed = [], False
    if refused:
        print(f"not committed: {len(refused)} file(s) with a credential-shaped name or not a vault "
              f"file: {name_paths(refused)}; they stay on disk", file=sys.stderr)
    if not committed:
        print(
            f"warning: seed commit failed — run  git -C {root} commit "
            f"-m '{seed_msg}'  before pushing to a remote",
            file=sys.stderr,
        )

    if args.json:
        _emit_json(
            "init",
            {
                "root": str(root),
                "personal": True,
                "smoke_test": "passed",
                "committed": committed,
            },
        )
        return 0

    print(f"personal vault ready at {root}")
    print("smoke test: recall found the bootstrap note ✓")
    print()
    print("next steps:")
    print(f"  1. install the session hooks:   claudron --vault {root} hooks install --write")
    print(f"  2. add your private remote:     git -C {root} remote add origin <url> && git -C {root} push -u origin main")
    print("  3. on your other machine:       git clone <url> <path> && claudron --vault <path> hooks install --write")
    print(f"  4. for commands run by hand outside the vault (the hooks carry their own address): export {VAULT_ENV_VARS[0]}={root}")
    return 0


def cmd_status(args) -> int:
    vault = _resolve_vault(args)
    info = status(vault, stale_days=getattr(args, "stale_days", 90))

    if args.json:
        # The capability probe (INTEGRATION.md step 0). Consumers read
        # the engine's version off the envelope they already parse for the
        # vault path, instead of each maintaining a private detection ladder.
        # Presentation-layer only: vault.status() stays a pure vault summary.
        _emit_json("status", {**info, "engine_version": __version__,
                              "capabilities": list(CAPABILITIES), "runs": ops.runs_summary(vault)})
        return 0

    print(f"vault: {info['root']}")
    print(f"docs:  {info['total_docs']}  stale: {info['total_stale']}")
    if info["fleets"]:
        print(f"fleets: {', '.join(info['fleets'])}")
    if info["projects"]:
        print(f"projects: {', '.join(info['projects'])}")
    print()
    for tier_name, tier_info in info["tiers"].items():
        if tier_info["docs"] > 0 or args.verbose:
            stale_str = f"  ({tier_info['stale']} stale)" if tier_info["stale"] else ""
            print(f"  {tier_name}: {tier_info['docs']} docs{stale_str}")

    # Maturity lifecycle (E5): trust-ladder progress
    m = info["lifecycle"]["maturity"]
    if any(m.values()):
        print()
        print(f"maturity: {m['canonical']} canonical, {m['verified']} verified, "
              f"{m['draft']} draft, {m['unrated']} unrated "
              f"({info['lifecycle']['promoted_pct']}% promoted)")

    # Index state + vault warnings are diagnostics, not payload → stderr
    if not info["index_present"]:
        print("index: not built (will auto-build on first lookup)", file=sys.stderr)
    elif not info["index_fresh"]:
        print("index: stale (will auto-rebuild on next lookup)", file=sys.stderr)
    for w in info["warnings"]:
        print(f"warning: {escape_controls(w)}", file=sys.stderr)
    return 0


#: How plain output marks an unreviewed note (a trusted one carries no label).
_TRUST_LABEL = {"draft": "  (draft)", "external": "  (unverified draft)"}


def _print_withheld(count: int) -> None:
    """Say on stderr how many drafts a plain lookup left out; stdout stays the results."""
    if count:
        drafts = "1 draft from a session or web page" if count == 1 else f"{count} drafts from sessions or web pages"
        sys.stdout.flush()  # the line belongs under the results, also when both streams share a pipe
        print(f"{drafts} not shown: --include-external", file=sys.stderr)


def _print_row(text: str) -> None:
    """One row of an answer on stdout, each control character in a title, tag, path or summary
    written as its escape (:func:`claudron.sync.escape_controls`). JSON has them as written."""
    print(escape_controls(text))


def _finding_text(finding: Finding) -> str:
    """A finding's message as one line of plain text. Only E004 keeps its line breaks and tabs:
    it quotes the header it can't read."""
    return finding.message if finding.code == "E004" else escape_controls(finding.message)


def cmd_lookup(args) -> int:
    choosing = args.choices or args.select is not None
    if choosing and (args.limit < 1 or args.include_archived or args.include_expired or args.include_external):
        print("--choices and --select require a positive --limit and no --include-* options", file=sys.stderr)
        return 2
    vault = _resolve_vault(args)
    query = " ".join(args.query)
    search = {
        "project": args.project,
        "fleet": args.fleet,
        "limit": args.limit,
        "include_archived": args.include_archived,
        "include_expired": args.include_expired,
    }
    read: dict = {}  # both searches rank what the first one reads
    results = lookup(query, vault, restrict_tiers=choosing, include_external=args.include_external, read=read, **search)
    # A number and never a title: nobody reviewed them. --choices and --select refuse the flag.
    withheld = 0 if choosing or args.include_external else external_withheld(query, vault, read=read, **search)
    count = {} if choosing else {"external_withheld": withheld}

    if choosing:
        # Recheck the same ranked window. A selection is an identifier in the
        # results, never a path to open or a title to search a second time.
        results = [
            r for r in results
            if r.doc.previewable
            and (args.select is None or str(r.doc.source_path.relative_to(vault.root)) == args.select)
        ]

    if not results:
        if args.json:
            _emit_json("lookup", {"query": query, "results": [], **count})
        elif args.select is not None:
            print("Selected source is unavailable. Run lookup --choices again.", file=sys.stderr)
        else:
            print(f"no results for '{query}'", file=sys.stderr)
            _print_withheld(withheld)
        return 0

    if args.json:
        _emit_json(
            "lookup",
            {
                "query": query,
                "results": [
                    {
                        "title": r.doc.title,
                        "score": r.score,
                        "match_type": r.match_type,
                        "tier": r.doc.tier,
                        "path": str(r.doc.source_path.relative_to(vault.root)),
                        "tags": r.doc.tags,
                        "maturity": r.doc.maturity,
                        "trust": r.doc.trust,
                        "trusted": r.doc.trusted,
                        **({"summary": _summary(r.doc.body)} if args.select is not None else {}),
                    }
                    for r in results
                ],
                **count,
            },
        )
        return 0

    for r in results:
        rel = r.doc.source_path.relative_to(vault.root)
        tags = f"  [{', '.join(r.doc.tags)}]" if r.doc.tags else ""
        label = _TRUST_LABEL.get(r.doc.trust, "")
        _print_row(f"  [{r.score:3d}] {r.doc.title:<40s} {rel}{tags}{label}")
        if args.select is not None:
            _print_row("  " + _summary(r.doc.body))
    _print_withheld(withheld)
    return 0


def cmd_related(args) -> int:
    vault = _resolve_vault(args)
    # One index snapshot for the whole command: resolve the ref and build the
    # graph against the same entries (no double load, no split-snapshot race).
    entries = ensure_index(vault).get("entries", [])
    path = resolve_note_ref(vault, args.note, entries=entries)
    if path is None:
        if args.json:
            _emit_json("related", {"note": args.note, "related": []})
        else:
            print(f"no note matches '{args.note}'", file=sys.stderr)
        return 0
    hits = related(vault, path, hops=args.hops, entries=entries)
    if args.json:
        _emit_json("related", {"note": path, "related": hits})
        return 0
    if not hits:
        print(f"no notes linked to {escape_controls(path)} (within {args.hops} hop(s))",
              file=sys.stderr)
        return 0
    for h in hits:
        # A relation's own direction is said only where the row's "both" does not tell it.
        named = ", ".join(
            r["name"] if r["direction"] == h["direction"] else f"{r['name']} {r['direction']}"
            for r in h["relations"])
        _print_row(f"  {h['direction']:>5s}  {h['title'] or '?':<40s} {h['path']}"
                   + (f"  ({named})" if named else ""))
    return 0


def cmd_links(args) -> int:
    vault = _resolve_vault(args)
    report = link_report(vault)
    # --json is the full report with a STABLE shape (both keys always present);
    # the --broken/--orphans flags are a human-display filter only, so a machine
    # consumer never hits a flag-dependent KeyError.
    if args.json:
        _emit_json("links", {"broken": report["broken"], "orphans": report["orphans"]})
        return 0
    # Human mode: show what was asked; with no flags, show both.
    neither = not (args.broken or args.orphans)
    show_broken = args.broken or neither
    show_orphans = args.orphans or neither
    if show_broken:
        if report["broken"]:
            print(f"broken links ({len(report['broken'])}):")
            for b in report["broken"]:
                named = f"  ({b['relation']})" if "relation" in b else ""
                _print_row(f"  [[{b['target']}]]  ← {b['src']}{named}")
        else:
            print("broken links: none")
    if show_orphans:
        if report["orphans"]:
            print(f"orphan notes ({len(report['orphans'])}) — nothing links here:")
            for p in report["orphans"]:
                _print_row(f"  {p}")
        else:
            print("orphan notes: none")
    return 0


def cmd_promote(args) -> int:
    vault = _resolve_vault(args)
    path = resolve_note_ref(vault, args.note)
    if path is None:
        print(f"no note matches '{args.note}'", file=sys.stderr)
        return 1
    actor = args.by or _derive_owner(args)
    result = promote(vault, vault.root / path, to_maturity=args.to, actor=actor)
    if args.json:
        _emit_json("promote", result.to_dict(), result.errors or result.warnings or None)
        return 1 if result.action == "rejected" else 0
    for f in [*result.errors, *result.warnings]:  # W108: written, but the commit failed
        print(f"[{f.code}] {f.severity} — {_finding_text(f)}", file=sys.stderr)
    if result.action == "rejected":
        return 1
    if result.action == "unchanged":
        print(f"unchanged: {escape_controls(result.path)} already at maturity '{result.to_maturity}'",
              file=sys.stderr)
        return 0
    _print_row(f"{result.action}: {result.path}  "
               f"{result.from_maturity or 'unrated'} → {result.to_maturity}  (by {actor})")
    return 0


def cmd_tags(args) -> int:
    vault = _resolve_vault(args)
    if args.resolve:
        reg = tags_mod.load(vault)
        found = {t: reg.canonical(t) if reg else t.strip() for t in args.resolve}
        if args.json:
            _emit_json("tags", {"registry": str(reg.path.relative_to(vault.root)) if reg else None,
                                "resolved": found})
        else:
            for t, c in found.items():
                _print_row(f"{t} → {c}" if c != t else t)
        return 0
    usage: dict[str, int] = {}
    for entry in ensure_index(vault).get("entries", []):
        for t in set(_tags_arg(entry.get("tags")) or []):
            usage[t] = usage.get(t, 0) + 1
    data = tags_mod.report(vault, usage)
    if args.json:
        _emit_json("tags", data)
        return 0
    if data["registry"] is None:
        print(f"no tag registry ({tags_mod.REGISTRY} in the shared tier); {len(usage)} tag(s) in use")
        return 0
    for t in data["tags"]:
        _print_row(f"  {t['name']:<32s} {t['count']:>4d}  {t['status']}"
                   + (f" → {t['merged_into']}" if t["merged_into"] else ""))
    for u in data["unregistered"]:
        _print_row(f"  unregistered: {u['tag']} ({u['count']})")
    for n in data["noncanonical_in_use"]:
        _print_row(f"  in use as {n['tag']} ({n['count']}): canonical is {n['canonical']}")
    for problem in data["problems"]:
        print(f"  problem: {escape_controls(problem)}", file=sys.stderr)
    return 0


_SINCE_DAYS = re.compile(r"([1-9][0-9]{0,5})d")
_SINCE_FORMS = "--since takes a number of days such as 30d, or a date such as 2026-12-01"


def _since_day(value: str) -> date | None:
    """The first day ``--since`` names, ``30d`` back from today or a ``YYYY-MM-DD`` date; ``None`` for any
    other form."""
    days = _SINCE_DAYS.fullmatch(value)
    try:
        if days:
            return date.today() - timedelta(days=int(days[1]))
        day = date.fromisoformat(value)
    except (ValueError, OverflowError):
        return None
    return day if day.isoformat() == value else None


def _subject_line(s) -> str:
    return f"{s.title:<40s} {s.path}  [{', '.join(s.sections)}]{_TRUST_LABEL.get(s.trust, '')}"


def cmd_subjects(args) -> int:
    since = None
    if args.since is not None:
        since = _since_day(args.since)
        if since is None:
            print(_SINCE_FORMS, file=sys.stderr)
            return 2
    vault = _resolve_vault(args)
    note_type = args.home or args.type
    found = subjects(vault, note_type=note_type, project=args.project, kind=args.kind)
    if since is not None:
        return _subjects_since(args.json, vault, note_type, found, since)
    if args.json:
        _emit_json("subjects", {"type": note_type, "subjects": [s.as_dict() for s in found]})
        return 0
    for s in found:
        _print_row(f"  {_subject_line(s)}")
    return 0


def _subjects_since(as_json: bool, vault, note_type: str | None, found: list, since: date) -> int:
    listed, undated = created_since(vault, found, since)
    if as_json:
        _emit_json("subjects", {"type": note_type, "since": since.isoformat(), "undated": undated,
                                "subjects": [{**s.as_dict(), "created": day.isoformat()} for day, s in listed]})
        return 0
    for day, s in listed:
        _print_row(f"  created {day}  {_subject_line(s)}")
    sys.stdout.flush()  # the notices below belong after the list, also when both streams share a pipe
    if not listed:
        print(f"no matching note has a created date on or after {since}", file=sys.stderr)
    if undated:
        one = undated == 1
        print(f"{undated} note{'' if one else 's'} {'has' if one else 'have'} no created date that can be read and "
              f"{'is' if one else 'are'} not in this list (`claudron validate` names {'it' if one else 'them'})",
              file=sys.stderr)
    return 0


def cmd_page(args) -> int:
    if not args.project:
        print("page needs a project: --project NAME", file=sys.stderr)
        return 2
    since = None
    if args.since is not None:
        since = _since_day(args.since)
        if since is None:
            print(_SINCE_FORMS, file=sys.stderr)
            return 2
    page = decisions_page(_resolve_vault(args), args.project, since=since)
    listed = page.current or page.replaced
    if not page.known_project:
        print(f"no project named {escape_controls(args.project)} in this vault", file=sys.stderr)
    elif not listed:
        nothing = f"no decision of project {escape_controls(args.project)} to show"
        if since:
            nothing += f", created on {since} or later"
        left_out = left_out_words(page)
        print(nothing + (f" (left out: {left_out})" if left_out else ""), file=sys.stderr)
    if args.json:
        _emit_json("page", page.as_dict())
    elif listed:
        print(render_page(page))
    return 0


def cmd_resolve(args) -> int:
    vault = _resolve_vault(args)
    aliases = [*(_tags_arg(args.aliases) if args.aliases else []), *args.alias]
    found = resolve(vault, args.name, note_type=args.home or args.type, aliases=aliases, context=args.context,
                    limit=args.limit, project=args.project, kind=args.kind)
    if args.json:
        _emit_json("resolve", {"name": args.name, "candidates": [s.as_dict() for s in found]})
        return 0
    if not found:
        print(f"no subject matches '{args.name}'", file=sys.stderr)
    for s in found:
        label = _TRUST_LABEL.get(s.trust, "")  # an unreviewed candidate is marked, as lookup marks it
        _print_row(f"  [{s.score:3d}] {s.title:<40s} {s.path}  ({s.match_type}){label}")
    return 0


def _amend_refused(args, message: str, request: object = None, path: Path | None = None,
                   vault=None) -> int:
    """Exit 2 for a request ``amend`` refuses; with ``--json`` an envelope too, so a caller can tell a
    refused request (a taken alias, a note that isn't there) from a broken engine."""
    print(escape_controls(message), file=sys.stderr)
    if vault is not None:
        run_id = (request.get("run_id") if isinstance(request, dict) else None) or args.run_id
        _log_unwritten(vault, run_id, "amend", "rejected", message)
    if args.json:
        op = request.get("op") if isinstance(request, dict) else None
        # ``request`` is not a catalog code: the request, not the note, is at fault (CLI_CONTRACT §amend).
        refusal = Finding("request", "error", str(path) if path else "", None, None, message)
        result = AmendResult(action="rejected", path=refusal.path, reason=message, errors=[refusal],
                             op=op if isinstance(op, str) else "")
        _emit_json("amend", result.to_dict(), [refusal])
    return 2


def cmd_amend(args) -> int:
    vault = _resolve_vault(args)
    try:
        request = json.loads(sys.stdin.read())
    except json.JSONDecodeError as exc:
        return _amend_refused(args, f"invalid JSON on stdin: {exc}")
    if not isinstance(request, dict) or not request.get("note"):
        return _amend_refused(args, "amend reads one JSON object on stdin, with at least `note` and `op`", request,
                              vault=vault)
    path = resolve_note_ref(vault, str(request["note"]))
    if path is None:
        return _amend_refused(args, f"no note matches '{request['note']}'", request, vault=vault)
    try:
        result = amend(vault, vault.root / path, request, run_id=request.get("run_id") or args.run_id,
                       no_commit=args.no_commit)
    except (AmendError, ScopeError, RunError) as exc:
        return _amend_refused(args, str(exc), request, vault.root / path, vault=vault)
    _log_unwritten(vault, request.get("run_id") or args.run_id, "amend", result.action, result.reason)
    if args.json:
        _emit_json("amend", result.to_dict(), result.errors or result.warnings or None)
    else:
        for f in [*result.errors, *result.warnings]:
            print(f"[{f.code}] {f.severity} — {_finding_text(f)}", file=sys.stderr)
        _print_row(f"{result.action}: {result.path}" + (f"  ({result.outcome})" if result.outcome else ""))
    return 1 if result.action == "rejected" else 0


def cmd_revert_run(args) -> int:
    vault = _resolve_vault(args)
    try:
        result = revert_run(vault, args.run_id)
    except RunError as exc:
        # It can quote git over several lines: each is a line here too.
        print("\n".join(map(escape_controls, str(exc).split("\n"))), file=sys.stderr)
        return 1
    if args.json:
        _emit_json("revert-run", result.to_dict())
    else:
        print(f"{result.action}: run {result.run_id} — {result.reason}")
    return 0


def cmd_graph(args) -> int:
    vault = _resolve_vault(args)
    graph = build_graph(vault)
    if args.json:
        _emit_json("graph", graph)
        return 0
    out = Path(args.output) if args.output else vault.root / ".claudron" / "graph.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(render_html(graph, title=f"{vault.root.name} — knowledge graph"))
    n, e = len(graph["nodes"]), len(graph["edges"])
    print(f"wrote {out}  ({n} notes, {e} links)")
    print(f"open it: open {out}", file=sys.stderr)
    return 0


def cmd_index(args) -> int:
    vault = _resolve_vault(args)

    existing = None if args.full else load_index(vault)
    if existing is not None:
        idx, rebuilt = existing, False
        count = len(idx.get("entries", []))
        msg = f"index up to date ({count} entries)"
    else:
        idx, rebuilt = (build_index(vault) if args.full else refresh_index(vault)), True
        count = len(idx.get("entries", []))
        msg = f"indexed {count} docs"

    nav = None
    if getattr(args, "navigation", False):
        from .navigation import write_navigation
        # Hand over the index we already hold: `write_navigation` would
        # otherwise load or rebuild it a second time, and on `--full` that is a
        # second full walk of the vault.
        nav = write_navigation(vault, index=idx)
        for warning in nav.warnings:
            print(f"warning: {escape_controls(warning)}", file=sys.stderr)

    if args.json:
        payload = {"entries": count, "rebuilt": rebuilt}
        if nav is not None:
            payload["navigation_written"] = [str(p) for p in nav.written]
            payload["navigation_unchanged"] = [str(p) for p in nav.unchanged]
            payload["navigation_preserved"] = nav.preserved
            payload["navigation_dropped"] = nav.dropped
            payload["navigation_carried"] = nav.carried
            payload["navigation_skipped"] = nav.skipped
            payload["navigation_bounds"] = nav.bound_lines()
        _emit_json("index", payload)
    else:
        print(msg, file=sys.stderr)
        if nav is not None:
            # THE BOUND, ALWAYS (#1742) -- including when nothing was preserved
            # or dropped, because that is exactly when silence is ambiguous.
            # It opens with DIRECTORIES, a superset of the written/unchanged
            # counts, so no separate summary line is printed above it.
            for line in nav.bound_lines():
                print(f"  {escape_controls(line)}", file=sys.stderr)
    return 0


def cmd_contract(args) -> int:
    """The machine-readable contract (``claudron.contract``): text mode prints the same JSON, unwrapped."""
    from .contract import contract

    if args.json:
        _emit_json("contract", contract())
    else:
        print(json.dumps(contract(), indent=2))
    return 0


def cmd_version(args) -> int:
    if args.json:
        _emit_json("version", {"version": __version__})
    else:
        print(f"claudron {__version__}")
    return 0


def _derive_owner(args) -> str:
    """--owner → git config user.name → $USER (CLI_CONTRACT.md)."""
    if getattr(args, "owner", None):
        return args.owner
    import subprocess

    from .sync import git_config

    try:
        name = git_config("user.name", timeout=5).stdout.strip()
        if name:
            return name
    except (OSError, subprocess.TimeoutExpired):
        # TimeoutExpired is a SubprocessError, NOT an OSError — without
        # naming it, the timeout guard guards nothing.
        pass
    return os.environ.get("USER", "unknown")


def _tags_arg(value) -> list[str] | None:
    """Normalize a tags input — the --tags flag or a --stdin key — to a tag
    list (CLI_CONTRACT.md: one grammar on both spellings). A string is
    comma-separated (whitespace-stripped, empty segments dropped); an array
    is taken element-wise; any other scalar is one tag (schema._as_str_list
    totalizes it, matching the read side). Falsy → None, preserving
    callers' or-chain fallback."""
    if isinstance(value, str):
        value = [t.strip() for t in value.split(",") if t.strip()]
    return _as_str_list(value) or None


def cmd_new(args) -> int:
    vault = _resolve_vault(args)
    title = args.title

    try:
        base = resolve_target_dir(
            vault, args.type, project=args.project, fleet=args.fleet, kind=args.kind
        )
    except ScopeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    base.mkdir(parents=True, exist_ok=True)

    target = base / f"{slugify(title)}.md"
    if target.exists() and not args.force:
        print(
            f"note already exists: {target}\n  pass --force to overwrite",
            file=sys.stderr,
        )
        return 1

    text = compose_note(
        note_type=args.type,
        title=title,
        owner=_derive_owner(args),
        tags=tags_mod.canonicalize(vault, _tags_arg(args.tags) or []),  # the same canonical forms as capture
        body=home_skeleton(args.type),  # a memory home starts with its sections
        kind=args.kind,
    )
    try:
        target.write_text(text)
    except OSError as exc:  # ``--force`` onto a note that may not be opened
        print(f"the note cannot be written: {target}: {exc.strerror}", file=sys.stderr)
        return 1

    if args.edit:
        editor = os.environ.get("EDITOR")
        if editor:
            import subprocess

            subprocess.run([editor, str(target)])
        else:
            print("$EDITOR is not set — note written, not opened", file=sys.stderr)

    # Staged once the editor has closed, so the next `sync` commits the note as
    # written here: sync commits what the write door staged, nothing else.
    _stage_or_warn(vault, [target])

    if args.json:
        _emit_json("new", {"path": str(target)})
    else:
        print(str(target))
    return 0


ASSERTERS = ("user", "agent", "tool")  #: who can assert a content: `--asserted-by` and its stdin key
#: What `capture --update --stdin` takes. Every other field describes a whole note.
ADDENDUM_FIELDS = ("body", "asserted_by", "run_id")
_ADDENDUM_TAKES = ("capture --update --stdin takes one JSON object with `body` (the text) and, if needed, "
                   "`asserted_by` (user, agent or tool) and `run_id`.")


def _addendum_request() -> tuple[dict, str | None]:
    """The JSON object ``capture --update --stdin`` reads, and why it can't be used (``None``: it can)."""
    try:
        # Decoded here: in the C and C.UTF-8 locales a plain read lets bytes through that are not UTF-8.
        request = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (ValueError, RecursionError) as exc:
        return {}, f"invalid JSON on stdin: {exc}"
    if not isinstance(request, dict):
        return {}, "stdin holds no JSON object"
    body, who = request.get("body"), request.get("asserted_by")
    others = [repr(name) for name in request if name not in ADDENDUM_FIELDS]
    if others:
        return request, f"an addendum has no field {', '.join(others)}"
    if not isinstance(body, str) or not body.strip():
        return request, "`body` is missing, empty or not a text"
    if who is not None and who not in ASSERTERS:
        return request, f"invalid asserted_by: {who!r}"
    try:
        body.encode("utf-8")
    except UnicodeEncodeError as exc:  # a lone surrogate, which JSON can spell
        return request, f"`body` cannot be written: {exc}"
    return request, None


def _capture_update(args, vault) -> int:
    """``capture --update``: a dated addendum, its text from ``--body`` or as JSON on stdin."""
    body, run_id, asserted_by = args.body, args.run_id, args.asserted_by

    def refused(message: str, *, envelope: bool = args.stdin) -> int:
        """Exit 2 with nothing written. ``--body`` answers on stderr alone, save for a source flag."""
        if args.stdin:
            message = f"{message.rstrip('.')}. {_ADDENDUM_TAKES}"
        print(message, file=sys.stderr)
        _log_unwritten(vault, run_id, "addendum", "rejected", message)
        if args.json and envelope:
            _emit_json("capture", {"action": "rejected", "path": args.update, "reason": message, "written": False},
                       [Finding("request", "error", args.update, None, None, message)])
        return 2

    # Sources describe a whole note. An addendum has no source field.
    if args.source_url is not None or args.source_type is not None:
        return refused("capture --update takes --body or --stdin and cannot use --source-url or --source-type. "
                       "Capture a separate note for a new source or use amend --stdin for a fact with evidence.",
                       envelope=True)
    if args.stdin:
        if body is not None:
            return refused("capture --update takes --body or --stdin, not both")
        request, wrong = _addendum_request()
        given = {key: value for key, value in request.items() if value is not None}
        # A key counts before its flag, as for a new note.
        run_id, asserted_by = given.get("run_id", run_id), given.get("asserted_by", asserted_by)
        if wrong:
            return refused(wrong)
        body = request["body"]

    note_path = vault.root / args.update
    if not is_within_root(note_path, vault.root) or not note_path.is_file():
        return refused(f"no such note in vault: {args.update}")
    if not body:
        return refused("--update requires --body")
    try:
        result = append_addendum(vault, note_path, body, no_commit=getattr(args, "no_commit", False),
                                 run_id=run_id, asserted_by=asserted_by)
    except (ScopeError, RunError) as exc:
        return refused(str(exc))
    _log_unwritten(vault, run_id, "addendum", result.action, result.reason)
    return _emit_write_result(args, result)


def cmd_capture(args) -> int:
    vault = _resolve_vault(args)

    if args.update is not None:
        return _capture_update(args, vault)

    if args.stdin:
        try:
            finding = json.loads(sys.stdin.read())
        except json.JSONDecodeError as exc:
            print(f"invalid JSON on stdin: {exc}", file=sys.stderr)
            _log_unwritten(vault, args.run_id, "capture", "rejected", f"invalid JSON on stdin: {exc}")
            return 2
    else:
        finding = {}
    run_id = (finding.get("run_id") if isinstance(finding, dict) else None) or args.run_id
    note_type = finding.get("type") or args.type
    title = finding.get("title") or args.title
    body = finding.get("body") or args.body or ""
    if not note_type or not title:
        print("capture requires --type and --title (or --stdin JSON)", file=sys.stderr)
        _log_unwritten(vault, run_id, "capture", "rejected", "capture requires --type and --title")
        return 2
    tags = _tags_arg(finding.get("tags")) or _tags_arg(args.tags)
    owner = finding.get("owner") or _derive_owner(args)

    # Both spellings of a field get the same door. argparse guards `choices`
    # on the flag; the --stdin key needs the check restated here or the
    # vocabulary holds only on the *human* path — while the contract sends
    # every programmatic writer through --stdin. Exit 2 matches how this
    # function already answers the payload's other bad-argument shapes
    # (unparseable JSON, missing type/title) rather than inventing a refusal.
    source_type = finding.get("source_type") or args.source_type
    if source_type and source_type not in SOURCE_TYPES:
        print(
            f"invalid source_type: {source_type!r} "
            f"(choose from {', '.join(repr(v) for v in SOURCE_TYPES)})",
            file=sys.stderr,
        )
        _log_unwritten(vault, run_id, "capture", "rejected", f"invalid source_type: {source_type!r}")
        return 2

    try:
        result = capture(
            vault,
            note_type=note_type,
            title=title,
            body=body,
            owner=owner,
            tags=tags,
            project=finding.get("project") or args.project,
            fleet=finding.get("fleet") or args.fleet,
            force=args.force,
            no_commit=getattr(args, "no_commit", False),
            source_url=finding.get("source_url") or args.source_url,
            source_type=source_type,
            run_id=run_id,
            kind=finding.get("kind") or args.kind,
            relations=_relations(finding.get("relations")),
            asserted_by=finding.get("asserted_by") or args.asserted_by,
        )
    except (ScopeError, RunError) as exc:
        print(str(exc), file=sys.stderr)
        _log_unwritten(vault, run_id, "capture", "rejected", str(exc))
        return 2

    _log_unwritten(vault, run_id, "capture", result.action, result.reason)
    return _emit_write_result(args, result)


HOME_NAMES = tuple(HOMES)  #: the memory homes, as `--home` choices


def _relations(raw: object) -> dict[str, list[str]] | None:
    """``--stdin``'s ``relations`` object (#200 §2): only the closed set, each a list of targets."""
    if not isinstance(raw, dict):
        return None
    return {rel: [str(t) for t in (v if isinstance(v, list) else [v])
                  if isinstance(t, (str, int)) and not isinstance(t, bool) and str(t).strip()]
            for rel, v in raw.items() if rel in RELATIONS}


def _log_unwritten(vault, run_id, verb: str, action: str, reason: str | None) -> None:
    """A run's write that wrote nothing, in its ops log (#200 §5): refused, or routed by dedup.

    Writes that land are logged where they are committed (``engine._commit_written``).
    """
    if run_id and action in ("rejected", "suggest_update", "suggest_supersede"):
        kind = "write.refused" if action == "rejected" else "write.routed"
        ops.record(vault, kind, run_id=run_id, verb=verb, action=action, reason=str(reason or ""))


def _emit_write_result(args, result) -> int:
    """One WriteResult renderer for the write commands (capture --update
    shares it): rejected → findings + exit 1, else action/path + exit 0.

    ``written`` is the load-bearing signal: exit 0 and ``ok:true`` mean the
    command *succeeded*, not that a note landed — a ``suggest_*`` dedup route
    succeeds having written nothing. A programmatic caller (a clauDNA skill
    wrapping the CLI) must branch on ``written`` / ``action``, never on the exit
    code, or it silently drops the deduped finding (CLI_CONTRACT.md)."""
    if result.action == "rejected":
        if args.json:
            _emit_json(
                "capture",
                {"action": result.action, "path": result.path,
                 "reason": result.reason, "written": result.written},
                result.errors,
            )
        else:
            for f in result.errors:
                print(f"[{f.code}] {f.severity} — {_finding_text(f)}", file=sys.stderr)
        return 1

    if args.json:
        data = {"action": result.action, "path": result.path,
                "reason": result.reason, "written": result.written}
        if result.duplicate_of:
            data["duplicate_of"] = result.duplicate_of
        _emit_json(
            "capture",
            data,
            # A W108 rides the envelope's `warnings` array (#157): the note IS
            # written, so this must never reach `errors` — a consumer keying on
            # errors would read an uncommitted note as a failed write and retry
            # a write that already succeeded.
            result.warnings or None,
        )
    else:
        _print_row(f"{result.action}: {result.path}")
        for w in result.warnings:
            # stderr, not stdout: stdout carries the payload a caller parses.
            print(f"[{w.code}] {w.severity} — {_finding_text(w)}", file=sys.stderr)
        if result.action.startswith("suggest_"):
            print(escape_controls(result.reason), file=sys.stderr)
            print("note: nothing written — this is a dedup suggestion, not a "
                  "save (re-run with --update or --force)", file=sys.stderr)
    return 0


def cmd_review(args) -> int:
    from .review import review_worklist

    items = review_worklist(_resolve_vault(args))
    findings = [
        Finding("R001", "error", item["path"], None, None, ", ".join(item["reasons"]))
        for item in items
    ]
    if args.json:
        _emit_json("review", {"items": items}, findings)
    else:
        for finding in findings:
            path = escape_controls(finding.path)
            print(f"{path}: {finding.code} {finding.message}", file=sys.stderr)
    return 1 if items else 0


def cmd_recall(args) -> int:
    query = " ".join(args.query) if args.query else None
    if args.at is not None:
        return _cmd_recall_snapshot(args, query)
    if args.as_of is not None or args.compare_to is not None:
        print("--as-of and --compare-to require --at", file=sys.stderr)
        return 2
    vault = _resolve_vault(args)
    # A derived name with no matching project tier still contributes as
    # the shared-tier relevance term — recall() handles both roles.
    project = args.project or derive_project()
    data = recall(vault, project=project, query=query, limit=args.limit)

    if args.json:
        _emit_json("recall", data)
        return 0

    brief = render_brief(data)
    answer = "\n\n".join(part for part in (brief, held_back_block(data, brief)) if part)
    if answer:
        print(answer)
    else:
        # Abstention: inject nothing rather than something (stderr only).
        print("no context recalled", file=sys.stderr)
    return 0


def _cmd_recall_snapshot(args, query: str | None) -> int:
    from .snapshot import SnapshotError, snapshot_recall

    root = getattr(args, "vault", None)
    if not (root and args.project and args.as_of and args.json):
        print("recall --at requires --vault, --project, --as-of and --json", file=sys.stderr)
        return 2
    try:
        as_of = date.fromisoformat(args.as_of)
    except ValueError:
        as_of = None
    if as_of is None or as_of.isoformat() != args.as_of:
        print("--as-of requires a date in YYYY-MM-DD format", file=sys.stderr)
        return 2
    if args.limit < 1:
        print("recall --at requires a positive --limit", file=sys.stderr)
        return 2
    try:
        data = snapshot_recall(
            Path(root), args.at, project=args.project, as_of=as_of, query=query,
            limit=args.limit, compare_to=args.compare_to,
        )
    except SnapshotError as exc:
        print(escape_controls(str(exc)), file=sys.stderr)
        return exc.exit_code
    _emit_json("recall", data)
    return 0


def _check_line(r) -> str:
    """The plain-mode line. One line, on stdout, whatever the verdict."""
    where = r.branch or "detached"
    if r.upstream:
        where += f" vs {r.upstream}"
    bits = [where]
    if r.ahead is not None and r.behind is not None:
        bits.append(f"+{r.ahead}/-{r.behind}")
    if r.uncommitted:
        bits.append(f"{r.uncommitted} uncommitted")
    return f"sync check: {r.state} ({', '.join(bits)})"


def _sync_findings(result) -> list[Finding]:
    """The envelope's view of a sync outcome: one `G001` error carrying
    `detail` whenever the run needs the human, so the envelope's `ok` and the
    exit code can never disagree (#142, Claudlobby#1970: a refused sync read
    `"ok": true` while exiting 1, and a job keyed on `ok` logged a week of
    refusals as successes)."""
    if result.ok:
        return []
    return [Finding(code="G001", severity="error", path=".", field=None,
                    line=None, message=result.detail)]


def _sync_stderr(text: str) -> None:
    """One line of `sync` on stderr, each control character written as its escape, in a file
    name and in git's own message alike (:func:`claudron.sync.escape_controls`)."""
    print(escape_controls(text), file=sys.stderr)


def cmd_sync(args) -> int:
    vault = _resolve_vault(args)

    if getattr(args, "check", False):
        # A VERDICT IS ALWAYS EXIT 0, including the bad ones. The state lives
        # in the envelope; putting it in the exit code would make a consumer
        # choose between "the check ran" and "the clone is healthy", and the
        # whole point of this door is that those are different questions.
        try:
            result = check(vault, timeout=args.timeout,
                           reach=getattr(args, "reach", False))
        except SyncError as exc:
            _sync_stderr(str(exc))
            return 3  # environment error (CLI contract)
        if args.json:
            _emit_json("sync", result.to_dict())
        else:
            print(_check_line(result))
            if result.detail:
                _sync_stderr(result.detail)
        return 0

    if getattr(args, "ff_only", False):
        # The same door the hooks call, so "matches the hook's behaviour" is a
        # shared implementation rather than a claim two call sites have to keep
        # true independently.
        try:
            result = pull_ff_only(vault, timeout=args.timeout)
        except SyncError as exc:
            _sync_stderr(str(exc))
            return 3  # environment error (CLI contract)
        if args.json:
            _emit_json("sync", result.to_dict(), _sync_findings(result))
        else:
            if result.pulled:
                print("sync --ff-only: fast-forwarded")
            elif result.local_ahead:
                print(f"sync --ff-only: not fast-forwardable — "
                      f"{result.local_ahead} local commit(s) await reconciliation")
            elif not result.ok:
                # Never "already up to date" for a run that did not get there
                # — the #142 shape: a success-shaped line over a failure.
                print("sync --ff-only: not pulled — needs attention (see stderr)")
            else:
                print("sync --ff-only: already up to date")
            if result.detail:
                _sync_stderr(result.detail)
        return 0 if result.ok else 1

    if args.pull_only:
        pull, push = True, False
    elif args.push_only:
        pull, push = False, True
    else:
        pull, push = True, True
    try:
        result = sync(vault, pull=pull, push=push, timeout=args.timeout,
                      branch=getattr(args, "branch", None))
    except SyncError as exc:
        _sync_stderr(str(exc))
        return 3  # environment error (CLI contract)

    if args.json:
        _emit_json("sync", result.to_dict(), _sync_findings(result))
    else:
        parts = [
            name
            for name, done in (
                ("committed", result.committed),
                ("pulled", result.pulled),
                ("pushed", result.pushed),
            )
            if done
        ]
        # "nothing to do" only when there really was nothing to do (#142): a
        # run that needs the human says so on the SAME channel as the summary,
        # not only on stderr, where the reassuring line used to land last.
        if result.ok:
            print(f"sync: {', '.join(parts) if parts else 'nothing to do'}")
        else:
            done_txt = ", ".join(parts) if parts else "nothing completed"
            print(f"sync: {done_txt} — needs attention (see stderr)")
        if result.detail:
            _sync_stderr(result.detail)
        if result.left_behind_count:
            _sync_stderr(f"left behind: {left_behind_line(result)}")
        if result.commit_error:
            _sync_stderr(f"commit failed: {result.commit_error}")
        # A failed integration names notes it COULD NOT INTEGRATE (the live
        # copy is untouched and still served); a clean pull names notes that
        # arrived carrying markers (excluded from search until resolved).
        label = ("quarantined until resolved" if result.pulled
                 else "not integrated, live copy unchanged")
        for path in map(escape_controls, result.quarantined):
            print(f"conflict — {label}: {path}", file=sys.stderr)
    return 0 if result.ok else 1


def cmd_hook(args) -> int:
    """Hook entry points: lenient vault resolution (None passes through —
    fail-open), then the guarded dispatch (run_hook owns the contract)."""
    vault = _detect_vault(args)
    return run_hook(args.event, vault, agent_cli=args.agent_cli)


def cmd_hooks_install(args) -> int:
    # The address every hook will use (#183), resolved the way every command
    # resolves it and written into each hook command. With no vault there is
    # nothing to record, so this exits 3 (through _resolve_vault) rather than
    # write hooks that find no vault from outside it.
    vault = _resolve_vault(args)
    root = str(vault.root.resolve())
    snippet = settings_snippet(resolve_executable(), root, agent_cli=args.agent_cli)
    if not args.write:
        print(json.dumps(snippet, indent=2))
        print(
            f"\nmerge into {default_settings_path(args.agent_cli)} (or rerun with --write)",
            file=sys.stderr,
        )
        return 0

    settings_path = Path(args.settings or default_settings_path(args.agent_cli)).expanduser()
    current, why = read_settings(settings_path)
    if current is None:
        # A file the merge cannot use is refused whole, never rewritten or
        # crashed on, and it is exactly the file doctor calls unparseable (#205).
        print(f"cannot parse {settings_path} ({why}) — not touching it", file=sys.stderr)
        return 3
    merged = merge_settings(current, snippet)
    if merged == current:
        print("hooks already installed — no changes", file=sys.stderr)
        return 0
    print(f"writing {settings_path} (hooks address the vault at {root})", file=sys.stderr)
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.write_text(json.dumps(merged, indent=2) + "\n")
    return 0


def cmd_validate(args) -> int:
    strict = args.strict
    fix = args.fix
    vault = None
    if args.path:
        target = Path(args.path).expanduser().resolve()
        if not target.exists():
            print(f"no such path: {target}", file=sys.stderr)
            return 2
        # Vault context (for relative paths + shared-root rules) when the
        # target sits inside one; otherwise the target anchors itself.
        # Note: an explicit PATH anchors to its own vault — --vault is
        # deliberately not consulted here.
        probe = target if target.is_dir() else target.parent
        anchor = detect(probe)
        # A whole vault is validated over its note scope, the files doctor's
        # D002 counts; an inner subtree or a plain directory is walked (#201).
        whole = anchor is not None and target == anchor.root
        findings = validate_path(
            target, strict=strict, vault_root=anchor.root if anchor else probe,
            files=vault_markdown_files(anchor) if whole else None,
        )
        # The structure lens is whole-vault, so only when the target IS a
        # vault root — never for a single note or an inner subtree.
        if whole:
            vault = anchor
    else:
        vault = _resolve_vault(args)
        findings = validate_path(vault.root, strict=strict, vault_root=vault.root,
                                 files=vault_markdown_files(vault))

    findings = list(findings)
    if vault is not None:
        structure = check_structure(vault, strict=strict)
        if fix:
            # One repair door (#190): `doctor --fix` owns repairs now. This
            # alias keeps working so nothing that calls it breaks, and says so.
            print("note: `validate --fix` is an alias for `claudron doctor --fix`, "
                  "which also applies vault migrations", file=sys.stderr)
            try:
                actions = fix_structure(vault, structure)
            except StructureError as e:
                print(f"--fix aborted: {e}", file=sys.stderr)
                return 1
            for action in actions:
                print(action, file=sys.stderr)
            structure = check_structure(vault, strict=strict)  # reflect repairs
        findings += structure
    elif fix:
        print(
            "--fix needs a whole vault — omit PATH or pass the vault root",
            file=sys.stderr,
        )
        return 2

    errors = [f for f in findings if f.severity == "error"]
    warnings = [f for f in findings if f.severity == "warning"]

    if args.json:
        _emit_json(
            "validate",
            {"errors": len(errors), "warnings": len(warnings), "strict": strict},
            findings,
        )
        return 1 if errors else 0

    for f in findings:
        loc = escape_controls(f.path) + (f":{f.line}" if f.line else "")
        print(f"[{f.code}] {f.severity} {loc} — {_finding_text(f)}")
    print(
        f"{len(errors)} error(s), {len(warnings)} warning(s)"
        + (" [strict]" if strict else ""),
        file=sys.stderr,
    )
    # No silent switch: name the --fix escape hatch when repairs are available.
    if not fix:
        fixable = [f for f in findings if is_fixable(f)]
        if fixable:
            print(
                f"→ {len(fixable)} fixable — run: claudron doctor --fix",
                file=sys.stderr,
            )
    return 1 if errors else 0


def cmd_doctor(args) -> int:
    """Diagnose the vault against this engine's rules (read-only), or with
    --fix apply structure repairs + pending migrations as one commit (#190)."""
    from .doctor import diagnose, fix as doctor_fix

    vault = _resolve_vault(args)
    settings = ([Path(os.path.abspath(os.path.expanduser(p))) for p in args.settings]
                if args.settings else None)
    if args.fix:
        try:
            report = doctor_fix(vault, settings=settings, agent_cli=args.agent_cli)
        except StructureError as e:
            print(f"--fix aborted: {e}", file=sys.stderr)
            return 1
    else:
        report = diagnose(vault, settings=settings, agent_cli=args.agent_cli)

    findings = report.findings
    errors = [f for f in findings if f.severity == "error"]
    if args.json:
        _emit_json("doctor", report.to_dict(), findings)
        return 1 if errors else 0

    current = ("current" if not report.pending else
               f"{len(report.pending)} migration(s) pending")
    print(f"vault format: {report.vault_format} (engine: {report.engine_format}) — {current}")
    print(f"git: {report.git['state'] if report.git else 'not a git repository'}")
    for h in report.hooks:
        n = len(h["entries"])
        what = (f"{n} claudron entr{'y' if n == 1 else 'ies'}" if h["state"] == "ok"
                else h["state"])
        print(f"hooks: {h['path']} — {what}"
              + ("" if h["declared"] else " (the default install target)"))
    for f in findings:
        loc = escape_controls(f.path) + (f":{f.line}" if f.line else "")
        print(f"[{f.code}] {f.severity} {loc} — {_finding_text(f)}")
    for line in report.repairs:
        print(line, file=sys.stderr)
    if report.commit:
        c = report.commit
        print(f"committed: {c['message']}" if c["committed"] else
              f"not committed ({escape_controls(c['error'] or 'not a git repository')})", file=sys.stderr)
    warnings = len(findings) - len(errors)
    print(f"{len(errors)} error(s), {warnings} warning(s)", file=sys.stderr)
    if not report.fixed and report.fixable:
        print(f"→ fixable: {', '.join(report.fixable)} — run: claudron doctor --fix",
              file=sys.stderr)
    return 1 if errors else 0


# ── integration: the .claudron bridge file ───────────────────────────


def cmd_plug(args) -> int:
    vault_path = Path(args.vault_path).expanduser().resolve()
    if not any((vault_path / m).is_dir() for m in ("_shared", "shared")):
        print(
            f"not a vault: {vault_path} (no _shared/ or shared/ directory)",
            file=sys.stderr,
        )
        return 2

    config_path = args.root / ".claudron"
    if (args.root / IDENTITY_FILE).exists():
        print(f"cannot write the bridge file: {args.root} is a vault; --root names "
              f"the consumer's root", file=sys.stderr)
        return 2
    if config_path.exists() and not config_path.is_file():
        print(f"cannot write the bridge file: {config_path} is not a regular file",
              file=sys.stderr)
        return 2
    old_config = _read_claudron_config(config_path)
    old_vault = old_config.get("vault")
    if old_vault:
        print(f"replacing existing config (was: {old_vault})")
    try:
        _write_claudron_config(config_path, vault_path)
    except OSError as exc:
        print(f"cannot write the bridge file: {exc}", file=sys.stderr)
        return 3  # environment error (CLI_CONTRACT.md)
    print(f"plugged vault {vault_path}")
    print(f"  config: {config_path}")
    return 0


def cmd_unplug(args) -> int:
    config_path = args.root / ".claudron"
    if not config_path.is_file():
        print("no .claudron config to remove", file=sys.stderr)
        return 1

    config_path.unlink()
    print(f"unplugged (removed {config_path})")
    return 0


def cmd_config(args) -> int:
    config_path = args.root / ".claudron"
    info: dict = {"consumer_root": str(args.root), "vault": None}
    vault_str = _read_claudron_config(config_path).get("vault")
    if vault_str:
        info["config_file"] = str(config_path)
        vault_path = Path(vault_str)
        if vault_path.is_dir():
            info["vault"] = str(vault_path)
            vault = detect(vault_path)
            if vault:
                info["fleets"] = list(vault.fleets)

    if args.json:
        _emit_json("config", info)
    else:
        print(f"root:   {info['consumer_root']}")
        print(f"vault:  {info['vault'] or '(not plugged)'}")
        if info.get("fleets"):
            print(f"fleets: {', '.join(info['fleets'])}")
    return 0


_FLEET_YAML_TEMPLATE = """\
fleet:
  name: {name}
  service_prefix: com.example.{name}
  bots: {{}}
"""


_RESERVED_FLEET_NAMES = SKIP_DIRS


def cmd_fleet_add(args) -> int:
    vault = _resolve_vault(args)
    name = args.name

    # Another casing is the reserved folder itself on a disk that ignores case.
    if name.casefold() in _RESERVED_FLEET_NAMES:
        print(
            f"'{name}' is a reserved name and cannot be used as a fleet name",
            file=sys.stderr,
        )
        return 2

    fleet_dir = vault.root / name
    if fleet_dir.exists():
        print(f"fleet directory already exists: {fleet_dir}", file=sys.stderr)
        return 2

    fleet_dir.mkdir()
    (fleet_dir / "fleet.yaml").write_text(_FLEET_YAML_TEMPLATE.format(name=name))
    scaffold_shared_tree(fleet_dir / "shared")
    (fleet_dir / ".env").write_text("# Fleet secrets — never commit\n")
    (fleet_dir / ".gitignore").write_text("runtime/\n.env\n")
    # Staged for the next `sync` (it commits what the write door staged); the
    # fleet's `.env` is not, and its own `.gitignore` and the vault's keep it out.
    _stage_or_warn(vault, [fleet_dir / "fleet.yaml", fleet_dir / ".gitignore",
                           *(fleet_dir / "shared" / leaf / ".gitkeep" for leaf in SCAFFOLD_TREE)])

    print(f"fleet '{name}' scaffolded at {fleet_dir}")
    return 0


def cmd_fleet_list(args) -> int:
    vault = _resolve_vault(args)
    if not vault.fleets:
        print("no fleets in vault")
        return 0
    for name in sorted(vault.fleets):
        print(f"  {name}")
    return 0


# ── main ──────────────────────────────────────────────────────────────


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="claudron",
        description="Portable knowledge engine for people and agents",
    )
    parser.add_argument("--vault", help="Vault path (default: detect from CWD)")
    parser.add_argument("--agent-cli", choices=("claude", "codex"), default="claude",
                        help="Agent CLI for lifecycle hooks (default: claude)")
    sub = parser.add_subparsers(dest="command")

    # Shared parents (CLI_CONTRACT.md): --vault/--json on subcommands
    # too, so `claudron status --json` and `claudron status --vault X` both
    # parse. Argparse only applies a subparser default when the attribute
    # is absent, so the top-level --vault value survives.
    # SUPPRESS is load-bearing: Python 3.14 argparse applies subparser
    # defaults over values the top-level parser already set, so a plain
    # default=None here would null out `claudron --vault X status`.
    vault_parent = argparse.ArgumentParser(add_help=False)
    vault_parent.add_argument(
        "--vault",
        default=argparse.SUPPRESS,
        help="Vault path (default: detect from CWD)",
    )
    json_parent = argparse.ArgumentParser(add_help=False)
    json_parent.add_argument(
        "--json", action="store_true", help="Emit the standard JSON envelope"
    )
    agent_parent = argparse.ArgumentParser(add_help=False)
    agent_parent.add_argument("--agent-cli", choices=("claude", "codex"),
                              default=argparse.SUPPRESS, help="Agent CLI for lifecycle hooks (default: claude)")
    # --root shared by plug/unplug/config: the consumer root that holds the
    # .claudron bridge file. The caller declares it; the engine never looks
    # for one (CLI_CONTRACT.md §Bridge file).
    root_parent = argparse.ArgumentParser(add_help=False)
    root_parent.add_argument(
        "--root", required=True, metavar="PATH", type=_consumer_root,
        help="Consumer root that holds the .claudron bridge file",
    )

    # init
    p_init = sub.add_parser(
        "init", help="Scaffold a new vault", parents=[json_parent]
    )
    p_init.add_argument("path", help="Where to create the vault")
    p_init.add_argument(
        "--adopt", action="store_true", help="Adopt an existing non-empty directory"
    )
    p_init.add_argument(
        "--personal",
        action="store_true",
        help="Bootstrap the SD card: vault + git repo + smoke-tested first "
        "note + machine-B one-liners",
    )
    p_init.add_argument(
        "--owner",
        help="Owner for the --personal bootstrap note "
        "(default: git user.name, then $USER)",
    )

    # status
    p_status = sub.add_parser(
        "status",
        help="Vault contents and health summary",
        parents=[vault_parent, json_parent],
    )
    p_status.add_argument(
        "--stale-days", type=int, default=90, help="Staleness threshold in days"
    )
    p_status.add_argument(
        "-v", "--verbose", action="store_true", help="Show empty tiers"
    )

    # validate
    p_validate = sub.add_parser(
        "validate",
        help="Lint notes (SCHEMA.md) + vault structure (VAULT-STRUCTURE.md)",
        parents=[vault_parent, json_parent],
    )
    p_validate.add_argument(
        "path",
        nargs="?",
        default=None,
        help="File or directory (default: the detected vault)",
    )
    p_validate.add_argument(
        "--strict",
        action="store_true",
        help="Authoring tier — what the engine/bot write paths enforce",
    )
    p_validate.add_argument(
        "--fix",
        action="store_true",
        help="Alias for `claudron doctor --fix` (structure repairs only)",
    )

    # doctor
    p_doctor = sub.add_parser(
        "doctor",
        help="Diagnose the vault against this engine's rules; --fix migrates it",
        parents=[vault_parent, json_parent, agent_parent],
    )
    p_doctor.add_argument(
        "--fix",
        action="store_true",
        help="Apply structure repairs + pending migrations as one commit; "
        "creation/edit-only, never deletes",
    )
    p_doctor.add_argument(
        "--settings",
        action="append",
        metavar="PATH",
        help="A selected agent CLI settings file whose claudron hooks to check "
        "(repeatable; default: the file `hooks install --write` writes, "
        "~/.claude/settings.json)",
    )

    # new
    p_new = sub.add_parser(
        "new",
        help="Scaffold a schema-valid note (passes validate --strict)",
        parents=[vault_parent, json_parent],
    )
    p_new.add_argument("type", choices=TYPES, help="Note type")
    p_new.add_argument("title", help="Note title")
    scope = p_new.add_mutually_exclusive_group()
    scope.add_argument("--project", help="File under projects/<name>/")
    scope.add_argument("--fleet", help="File under <fleet>/shared/")
    p_new.add_argument("--tags", help="Comma-separated tags")
    p_new.add_argument("--kind", help="A memory home's kind (api, pattern, ...): files it one level down")
    p_new.add_argument("--owner", help="Owner (default: git user.name, then $USER)")
    p_new.add_argument("--edit", action="store_true", help="Open in $EDITOR")
    p_new.add_argument(
        "--force", action="store_true", help="Overwrite an existing note"
    )

    # capture
    p_capture = sub.add_parser(
        "capture",
        help="Write a finding through the guarded engine (validate + dedup)",
        parents=[vault_parent, json_parent],
    )
    p_capture.add_argument("--type", choices=TYPES, help="Note type")
    p_capture.add_argument("--title", help="Note title")
    p_capture.add_argument("--body", help="Note body (markdown)")
    p_capture.add_argument("--tags", help="Comma-separated tags")
    p_capture.add_argument("--kind", help="A memory home's kind (api, pattern, ...): files it one level down")
    p_capture.add_argument("--asserted-by", choices=ASSERTERS,
                           help="Who asserted the content; a person note needs `user` (#200 §2)")
    p_capture.add_argument("--owner", help="Owner (default: git user.name, then $USER)")
    cap_scope = p_capture.add_mutually_exclusive_group()
    cap_scope.add_argument("--project", help="File under projects/<name>/")
    cap_scope.add_argument("--fleet", help="File under <fleet>/shared/")
    p_capture.add_argument(
        "--source-url", metavar="URL",
        help="Provenance of ingested content (SCHEMA.md optional field)",
    )
    p_capture.add_argument(
        "--source-type", choices=SOURCE_TYPES,
        help="How the content arrived (SCHEMA.md optional field)",
    )
    p_capture.add_argument(
        "--stdin", action="store_true",
        help="Read the finding as JSON from stdin (fields: type, title, body, tags, owner, project, fleet, source_url, source_type, run_id); "
             "with --update the fields are body, asserted_by and run_id",
    )
    p_capture.add_argument(
        "--run-id", metavar="ID",
        help="Tag the commit with a run id, so `revert-run ID` can undo the whole run",
    )
    p_capture.add_argument(
        "--update", metavar="PATH",
        help="Append a dated addendum to an existing note (vault-relative path). Its text comes from --body, "
             "or as JSON with --stdin. Source flags are for new notes only.",
    )
    p_capture.add_argument(
        "--force", action="store_true",
        help="Create even when dedup would suggest updating an existing note; "
             "with --json the result's duplicate_of names that note",
    )
    p_capture.add_argument(
        "--no-commit", dest="no_commit", action="store_true",
        help="Write and stage the note without committing it (#157). AN ESCAPE "
             "HATCH FOR BATCHING, never a default: capture is durable on return "
             "precisely because it commits, and a staged note exists on one disk "
             "until the next `claudron sync` commits it. Use it when you are "
             "about to commit a set yourself.",
    )

    # recall
    p_recall = sub.add_parser(
        "recall",
        help="Session-start context brief (stdout is the injectable payload)",
        parents=[vault_parent, json_parent],
    )
    p_recall.add_argument(
        "--project", help="Project scope (default: derive from cwd git root)"
    )
    p_recall.add_argument(
        "--query", nargs="*", help="Relevance terms (default: the project name)"
    )
    p_recall.add_argument(
        "--limit", type=int, default=5, help="Notes per tier (default: 5)"
    )
    p_recall.add_argument("--at", metavar="REV", help="Produce a receipt from committed vault files")
    p_recall.add_argument("--as-of", metavar="YYYY-MM-DD", help="Eligibility date for snapshot recall")
    p_recall.add_argument("--compare-to", metavar="REV", help="Render a baseline using the same snapshot inputs")

    # sync
    p_sync = sub.add_parser(
        "sync",
        help="Commit vault changes, integrate the upstream off the live tree, push (the SD-card git leg)",
        parents=[vault_parent, json_parent],
    )
    p_sync.add_argument(
        "--branch",
        metavar="NAME",
        default=None,
        help="Sync this side branch deliberately. Without it sync refuses to "
             "run off the default branch, because a clone left on one "
             "accumulates work that reaches no other machine.",
    )
    sync_dir = p_sync.add_mutually_exclusive_group()
    sync_dir.add_argument(
        "--pull", dest="pull_only", action="store_true", help="Pull only"
    )
    sync_dir.add_argument(
        "--push", dest="push_only", action="store_true", help="Push only"
    )
    sync_dir.add_argument(
        "--ff-only",
        dest="ff_only",
        action="store_true",
        help="Fetch and FAST-FORWARD only: never commit, never rebase. The "
             "non-rewriting pull the hooks use (#156) -- a budget that suits "
             "latency is wrong for a history rewrite, whose only outcomes on a "
             "busy host are 'nothing to do' and 'killed part-way'. A full "
             "`sync` (which rebases) is for the scheduled reconciliation door, "
             "not for a hook or anything else on a clock.",
    )
    sync_dir.add_argument(
        "--check",
        action="store_true",
        help="Report this clone's git health and change nothing. Read-only: "
             "no commit, no pull, no push, no index. THE health probe for git "
             "state -- `status --json` is a capability probe and walks the "
             "whole tree to answer.",
    )
    p_sync.add_argument(
        "--reach",
        action="store_true",
        help="With --check, also contact the remote. Off by default so the "
             "verdict is computed offline in well under a second; a watchdog "
             "polling it must not be gated on the network being up.",
    )
    p_sync.add_argument(
        "--timeout", type=float, default=None, help="Seconds per git network op"
    )

    # hook (plumbing — invoked by the selected agent CLI, fail-open by contract)
    p_hook = sub.add_parser(
        "hook",
        help="Hook entry points (SessionStart/PreCompact/SessionEnd plumbing)",
        parents=[vault_parent, agent_parent],
    )
    p_hook.add_argument("event", choices=HOOK_EVENTS)

    # hooks
    p_hooks = sub.add_parser(
        "hooks", help="Hook management", parents=[vault_parent]
    )
    hooks_sub = p_hooks.add_subparsers(dest="hooks_command")
    p_hooks_install = hooks_sub.add_parser(
        "install", help="Print (default) or --write the selected agent CLI hooks block",
        parents=[agent_parent]
    )
    p_hooks_install.add_argument(
        "--write", action="store_true", help="Merge into the selected settings file (shows target)"
    )
    p_hooks_install.add_argument(
        "--settings", default=None,
        help="Settings file to merge into (default: Claude ~/.claude/settings.json; Codex $CODEX_HOME/hooks.json or ~/.codex/hooks.json)",
    )

    # lookup
    p_lookup = sub.add_parser(
        "lookup", help="Search vault knowledge", parents=[vault_parent, json_parent]
    )
    p_lookup.add_argument("query", nargs="+", help="Search terms")
    p_lookup.add_argument(
        "--choices", action="store_true",
        help="List reviewed, current matches in shared and named tiers. Increase --limit to see more.",
    )
    p_lookup.add_argument(
        "--select", metavar="PATH",
        help="Preview one exact vault-relative path from --choices using the same query, scope and limit",
    )
    p_lookup.add_argument("--project", help="Project for full-text fallback or scoped choices")
    p_lookup.add_argument("--fleet", help="Fleet for full-text fallback or scoped choices")
    p_lookup.add_argument(
        "--limit", type=int, default=5, help="Max results (default: 5)"
    )
    p_lookup.add_argument(
        "--include-archived",
        action="store_true",
        help="Include archived/completed docs",
    )
    p_lookup.add_argument(
        "--include-expired", action="store_true", help="Include expired docs"
    )
    p_lookup.add_argument(
        "--include-external", action="store_true",
        help="Include unreviewed drafts from the web or a session transcript "
             "(ordinary lookup includes authored drafts by default)",
    )

    sub.add_parser(
        "review", help="Report notes needing lifecycle review", parents=[vault_parent, json_parent]
    )

    # related — wikilink neighbors of a note
    p_related = sub.add_parser(
        "related", help="Notes linked to/from a note (wikilink graph)",
        parents=[vault_parent, json_parent],
    )
    p_related.add_argument("note", help="Note title/alias/slug or vault-relative path")
    p_related.add_argument(
        "--hops", type=int, default=1, choices=(1, 2),
        help="Neighbor distance (1 = direct, 2 = neighbors-of-neighbors)",
    )

    # links — broken links + orphan notes across the vault
    p_links = sub.add_parser(
        "links", help="Report broken wikilinks and orphan notes",
        parents=[vault_parent, json_parent],
    )
    p_links.add_argument(
        "--broken", action="store_true", help="Only unresolved (broken) links"
    )
    p_links.add_argument(
        "--orphans", action="store_true", help="Only notes nothing links to"
    )

    # subjects / resolve — the read pipes harvest places facts with (#200 §4)
    p_tags = sub.add_parser(
        "tags", help="The tag registry (_shared/TAGS.yaml) against the tags notes carry",
        parents=[vault_parent, json_parent],
    )
    p_tags.add_argument("--resolve", nargs="+", metavar="TAG", help="Print each tag's canonical form")
    p_subjects = sub.add_parser(
        "subjects", help="List the notes facts can be filed under (derived from the index)",
        parents=[vault_parent, json_parent],
    )
    p_subjects_scope = p_subjects.add_mutually_exclusive_group()
    p_subjects_scope.add_argument("--type", choices=TYPES, help="Only subjects of this note type")
    p_subjects.add_argument("--project", help="Only subjects in this project's tier")
    p_subjects_scope.add_argument("--home", choices=HOME_NAMES, help="Only subjects in this memory home (#200 §2)")
    p_subjects.add_argument("--kind", help="Only subjects of this kind")
    p_subjects.add_argument(
        "--since", metavar="WHEN",
        help="Only the notes created since WHEN, listed newest first with their created date. WHEN is days (30d: "
             "from the day 30 days ago on) or a date (2026-12-01: that day on). The day is the note's created date, "
             "so a draft ratified later stands under the day it was written. Shows only what somebody captured",
    )
    p_page = sub.add_parser(
        "page", help="Print one project's decisions as a page of Markdown",
        description="Print one project's decisions as a page of Markdown: each with its title and date, what was "
                    "decided and, where the note says, why. The replaced ones stand under their own heading. Reads "
                    "only the notes of that project's folder and writes nothing.",
        parents=[vault_parent, json_parent],
    )
    p_page.add_argument("--project", help="The project whose decisions the page holds (required)")
    p_page.add_argument("--type", choices=("decision",), default="decision", help="What the page lists")
    p_page.add_argument(
        "--since", metavar="WHEN",
        help="Only the decisions created since WHEN. WHEN is days (30d: from the day 30 days ago on) or a date "
             "(2026-12-01: that day on)",
    )
    p_resolve = sub.add_parser(
        "resolve", help="Rank candidate subjects for a name (exact, alias, slug, then text)",
        parents=[vault_parent, json_parent],
    )
    p_resolve.add_argument("--name", required=True, help="The subject's name")
    p_resolve_scope = p_resolve.add_mutually_exclusive_group()
    p_resolve_scope.add_argument("--type", choices=TYPES, help="Only subjects of this note type")
    p_resolve.add_argument("--project", help="Only subjects in this project's tier (same name, other repo: other subject)")
    p_resolve_scope.add_argument("--home", choices=HOME_NAMES, help="Only subjects in this memory home (#200 §2)")
    p_resolve.add_argument("--kind", help="Only subjects of this kind")
    p_resolve.add_argument("--aliases", help="Other names for it, comma-separated")
    p_resolve.add_argument("--alias", action="append", default=[], metavar="NAME",
                           help="Another name for it, repeatable (for a name with a comma in it)")
    p_resolve.add_argument("--context", help="A sentence about it; only breaks ties")
    p_resolve.add_argument("--limit", type=int, default=5, help="Max candidates (default: 5)")

    # amend — section-targeted writes (#200 §4)
    p_amend = sub.add_parser(
        "amend", help="Append a fact, add evidence or an alias, or supersede a fact (JSON on stdin)",
        parents=[vault_parent, json_parent],
    )
    p_amend.add_argument("--stdin", action="store_true", required=True,
                         help="Read the request as JSON from stdin (required: the only input form)")
    p_amend.add_argument("--run-id", metavar="ID", help="Tag the commit with a run id (see revert-run)")
    p_amend.add_argument("--no-commit", action="store_true",
                         help="Write and stage without committing (the next sync commits it)")

    # revert-run — undo every commit a run made, as one revert (#200 §4)
    p_revert_run = sub.add_parser(
        "revert-run", help="Revert every commit a run made, as one commit", parents=[vault_parent, json_parent],
    )
    p_revert_run.add_argument("run_id", help="The run id to revert")

    # promote — move a note along the maturity trust ladder (E5)
    p_promote = sub.add_parser(
        "promote", help="Set a note's maturity (draft/verified/canonical)",
        parents=[vault_parent, json_parent],
    )
    p_promote.add_argument("note", help="Note title/alias/slug or vault-relative path")
    p_promote.add_argument(
        "--to", required=True, choices=MATURITY_VALUES,
        help="Target maturity (any target; direction is derived)",
    )
    p_promote.add_argument(
        "--by", help="Who is vouching (default: git user.name, then $USER)"
    )

    # graph — the wikilink graph as a self-contained HTML visual or JSON
    p_graph = sub.add_parser(
        "graph", help="Export the wikilink graph (interactive HTML, or --json)",
        parents=[vault_parent, json_parent],
    )
    p_graph.add_argument(
        "-o", "--output", help="HTML output path (default: <vault>/.claudron/graph.html)"
    )

    # index
    p_index = sub.add_parser(
        "index",
        help="Build or rebuild the frontmatter index",
        parents=[vault_parent, json_parent],
    )
    p_index.add_argument(
        "--full", action="store_true", help="Force full rebuild even if fresh"
    )
    p_index.add_argument(
        "--navigation", action="store_true",
        help="also regenerate each directory's INDEX.md from the index (#155): "
             "a derived navigation file is regenerated, never merged",
    )

    # version
    sub.add_parser("version", help="Print version", parents=[json_parent])

    # contract
    sub.add_parser("contract", help="Print the machine-readable contract consumers mirror "
                   "(capabilities, types, homes, relations, vocabularies)", parents=[json_parent])

    # plug
    p_plug = sub.add_parser(
        "plug", help="Point a consumer root at a vault (writes its .claudron bridge file)",
        parents=[root_parent],
    )
    p_plug.add_argument("vault_path", help="Path to vault")

    # unplug
    p_unplug = sub.add_parser(
        "unplug", help="Remove a consumer root's .claudron bridge file", parents=[root_parent]
    )

    # config
    p_config = sub.add_parser(
        "config", help="Show the vault a consumer root's bridge file points at",
        parents=[json_parent, root_parent],
    )

    # fleet
    p_fleet = sub.add_parser("fleet", help="Fleet overlay management")
    fleet_sub = p_fleet.add_subparsers(dest="fleet_command")

    p_fleet_add = fleet_sub.add_parser("add", help="Scaffold a legacy fleet overlay in the vault")
    p_fleet_add.add_argument("name", help="Fleet name")

    fleet_sub.add_parser("list", help="List fleets in vault")

    args = parser.parse_args(argv)
    if not args.command:
        parser.print_help()
        return 1

    # Handle fleet subcommands
    if args.command == "fleet":
        if not getattr(args, "fleet_command", None):
            p_fleet.print_help()
            return 1
        fleet_dispatch = {
            "add": cmd_fleet_add,
            "list": cmd_fleet_list,
        }
        return fleet_dispatch[args.fleet_command](args)

    if args.command == "hooks":
        if getattr(args, "hooks_command", None) != "install":
            p_hooks.print_help()
            return 1
        return cmd_hooks_install(args)

    dispatch = {
        "init": cmd_init,
        "status": cmd_status,
        "new": cmd_new,
        "capture": cmd_capture,
        "recall": cmd_recall,
        "review": cmd_review,
        "sync": cmd_sync,
        "hook": cmd_hook,
        "validate": cmd_validate,
        "doctor": cmd_doctor,
        "lookup": cmd_lookup,
        "related": cmd_related,
        "links": cmd_links,
        "promote": cmd_promote,
        "subjects": cmd_subjects,
        "tags": cmd_tags,
        "page": cmd_page,
        "resolve": cmd_resolve,
        "amend": cmd_amend,
        "revert-run": cmd_revert_run,
        "graph": cmd_graph,
        "index": cmd_index,
        "version": cmd_version,
        "contract": cmd_contract,
        "plug": cmd_plug,
        "unplug": cmd_unplug,
        "config": cmd_config,
    }
    return dispatch[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
