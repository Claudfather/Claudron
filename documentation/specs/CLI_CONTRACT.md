---
title: Claudron CLI Contract
type: knowledge
status: current
owner: chris
tags: [contracts, cli, claudron]
created: 2026-07-07
updated: 2026-11-30
---

# Claudron CLI Contract

Normative for every `claudron` command, current and future. Machine
consumers (hooks, fleet bots, CI) build against this; changes are breaking
changes and get CHANGELOG entries.

## Exit codes

| Code | Meaning |
|---|---|
| 0 | Success. **Warnings do not change the exit code.** |
| 1 | Findings: validation errors, review-queue items |
| 2 | Usage error (bad arguments) |
| 3 | Environment error (no vault resolvable, git missing) |

CI that wants to gate on warnings runs `validate --strict` (which promotes
the gateable warnings to errors) rather than parsing warning counts.

**A health verdict is not a failure.** `sync --check` exits 0 for every state
it can report, `unknown` included. Anything else would put the clone's health
into the exit code, where a consumer could no longer tell a wedged vault from a
probe that did not run. Its envelope keeps `command: "sync"` and carries
`data.check: true` as the discriminator.

> Breaking change at 0.2.0: no-vault previously exited 2; it is now 3.

## Channels

**stdout carries payload only; every diagnostic goes to stderr.** This rule
is load-bearing: session hooks inject command stdout directly into agent
context (E2 `recall`), so a stray progress line on stdout becomes garbage in
a session brief. A parametrized channel-discipline test enforces this across
the command table.

The line that a command prints for a note is plain text: a control character
in the note's title or path, or in anything else of the note on that line, is
written as its escape (`\x1b`, `\r`, `\n`). That means Unicode category Cc and
the line and paragraph separators (`\u2028`). It holds for `lookup`, `related`,
`links`, `subjects`, `resolve`, `recall`, `review`, `tags`, `promote`, `capture`
and `amend`, for the line of a note in a session's brief, and where `status`,
`index --navigation`, `doctor` or `revert-run` names one. `recall` and a brief
print a space for a line break or a tab. A finding, of `validate` for example,
is printed the same way; only E004 keeps its line breaks and tabs, because it
quotes a header that can't be read. Two texts are no line of a note and keep
their own characters in a brief: `CONVENTIONS.md` and the about-me note.
`--json` gives each value as the note has it.

## `--json` envelope

One shape, every command:

```json
{
  "ok": true,
  "command": "validate",
  "data": { },
  "warnings": [ {"code": "W101", "severity": "warning", "path": "…",
                 "field": "updated", "line": null, "message": "…"} ],
  "errors": [ ]
}
```

- `errors` / `warnings` are the authoritative finding lists; each element is
  a serialized `Finding` (see SCHEMA.md §Validation) — never a bare string.
- `data` is the per-command payload: `validate` → summary counts + per-note
  breakdown; `new` → `{"path": "…"}`; `status` → the health dict **plus
  `engine_version`** (below); `index --navigation` → the navigation result
  (§Command-specific contracts); `lookup` →
  `{query, results}`, each result `{title, score, match_type, tier, path, tags,
  maturity, trust, trusted}` plus `summary` only with `--select` (see below). `related` →
  `{note, related: [{path, title, tier, direction, hops, relations, in_text}]}`
  (`direction` ∈ `out`/`in`/`both` for a direct neighbor, else `N-hop`);
  `links` → `{broken: [{src, target}], orphans: [path]}` (both keys always
  present in `--json`; the `--broken`/`--orphans` flags filter human output
  only); `graph` → `{nodes, edges: [{source, target, relations, in_text}]}`.
- **Relation links** (`related`, `links`, `graph`; SCHEMA.md §Wikilinks):
  `relations` lists the relation fields that join two notes, as
  `{name, direction}`. `name` is `part_of`, `instance_of`, `depends_on`,
  `owned_by`, `supersedes` or `related`. `direction` is `out` when this note's
  header names the other, `in` when the other's header names this one, `both`
  for both. `in_text` is true when a wikilink in the text joins them. On a
  `related` row the two describe the direct link, so a farther neighbor has
  `[]` and `false`, and the row's own `direction` covers text and relations
  together. On a graph edge `direction` is `out` (`source`'s header names
  `target`) and `in_text` is about `source`'s text. A broken `links` row that a
  relation field names also has `relation`, one row for each such field; a name
  missing from both the text and a field is that one row.
- `ok` is `errors == []` (warnings don't flip it).
- The envelope is ASCII: a character outside ASCII is written as a JSON
  escape. A file name need not be UTF-8, and a byte in it that is not
  travels as Python's surrogate escape: byte 0xff arrives as `\udcff`, and
  `json.loads` then `os.fsencode` give back the name's bytes.

> Breaking change at 0.2.0: `status --json`, `lookup --json`, and
> `config --json` previously emitted three ad-hoc shapes; all now emit the
> envelope (their old payloads live under `data`).

### Capability probe

`status --json`'s `data` carries **`engine_version`** (the installed
`claudron.__version__`). This is the sanctioned way to ask *"is an engine here,
and which one?"* — one probe, off an envelope a consumer already parses. A
consumer checks whether a newer field is present and gates features on the
declared capabilities below. It never infers the engine's version from an
installed package pin, a plugin manifest, or a private detection ladder.

### Gate a per-feature capability on `capabilities`, never on the version

`data.capabilities` is the list of named features this engine ships — the
**declaration**, per register rule R5: *capability is declared to the owner,
never inferred*. A consumer asks `"navigation" in data["capabilities"]` and
nothing else. Absent on an engine that predates the list, which is the correct
answer for every capability in it.

**`engine_version` is NOT a feature gate, and cannot be made into one.** It
answers *"is an engine here, and which one?"*; it does not answer *"can it do
X"*. Three ways of inferring the answer from it were measured and all three
fail:

| inference | why it fails |
|---|---|
| a version floor, e.g. `>= 0.5.0` | **Cannot be expressed.** `engine_version` is `0.5.0.dev0` on a build of the branch that ships the feature and `0.4.0` on the last release. PEP 440 sorts a dev release *before* its release, so `0.5.0.dev0 < 0.5.0`: the floor a CHANGELOG naturally invites is satisfied by **neither**, and the gate can never pass. `>= 0.5.0.dev0` is the expressible form, but it still gates on ship order rather than on the capability. |
| a **verb** probe (`claudron <verb> --help`; exit 2 on an unknown verb, measured) | Cannot see a new **flag** on a verb that already exists — `index` has been a verb since long before `--navigation`. |
| a **flag** probe (`claudron index --navigation --help`) | **Cannot fail.** argparse fires `--help` as a parse action and exits 0 *before* it reports unknown arguments, so this exits 0 on an engine with no such flag — measured against 0.4.0, whose `index --help` contains no `navigation`. The control: the same engine exits **2** for `index --navigation` *without* `--help`, so the parser does reject it; `--help` merely short-circuits first. A probe that cannot fail is worse than none, because it reads as a second line of defence. |

`engine_version` remains what it always was — identity and health, reported and
logged. `capabilities` is the gate.

These `data` fields of `status --json` are **stable** — machine consumers may
rely on them, and removing or retyping one is a breaking change:

| Field | Type | Meaning |
|---|---|---|
| `engine_version` | string | Installed engine version — identity and health, **never a feature gate** (above). `"0.0.0-dev"` when running from an uninstalled checkout; `X.Y.Z.devN` on a build between releases. |
| `capabilities` | array of string | Named features this engine ships (`claudron.CAPABILITIES`). **The feature gate.** Absent on an engine predating the list; a name is never removed or renamed without a breaking-change entry. |
| `root` | string | Absolute path of the resolved vault. |
| `total_docs` / `total_stale` | int | Vault-wide note counts. |
| `tiers` | object | Per-tier `{docs, stale, path}`. |
| `fleets` / `projects` | array | Names present in the vault. |
| `runs` | object | The ops log's liveness (#200 §5): `{last_run, last_ok_at, last_failure}`, each `null` until a run has logged. `last_run` is `{run_id, at, writes, failures, reverted}`, `last_failure` is `{run_id, at, kind, reason}`. Gate on `ops-log`. |

Everything else under `status --json` is informational and may change without
a breaking-change entry.

## Environment

<!-- doc-parity: ENVIRONMENT -->

The **vault address** — the one normative statement of how a `claudron`
invocation finds its vault. Rows are in **precedence order**: the first that
yields a path wins, and a hit is never re-checked against a lower row.

| # | Source | Kind | Behavior |
|---|---|---|---|
| 1 | `--vault PATH` | flag | Explicit starting point for commands that resolve a live vault. |
| 2 | `CLAUDRON_VAULT_PATH` | env | **The canonical name.** What Claudlobby's composer emits per bot; what any integrator should set. |
| 3 | walk up from CWD | discovery | Ascend from the working directory for a directory carrying the **`.claudron-vault` identity file** (VAULT-STRUCTURE.md), the way git ascends for `.git/`. A bare `_shared/` or `shared/` does not bind. |

An explicit address (rows 1–2) starts discovery at that path and can bind the
nearest marked ancestor. An unmarked legacy vault with a `_shared/` or
`shared/` hub binds at the explicit path itself, so it can be migrated with
`doctor --fix`. If discovery from the winning source finds no vault, the
command exits **3** with a diagnostic on stderr. The diagnostic names
`doctor --vault PATH --fix` when the working directory or a folder above it
holds a `_shared/`, or a `shared/` with at least one Markdown file whose header
names a known `type`; otherwise it says how to create or name a vault. The
search of a `shared/` lists at most 2,000 files and folders, opens at most 100
Markdown files, reads the first 8 KiB of each and follows no link.
`init PATH`, `plug VAULT_PATH`,
and `validate PATH` use their positional targets. Snapshot recall uses the
exact explicit Git root and the selected commit's identity.

> Breaking change (#183): walk-up bound any `_shared/` or `shared/`
> before; it now binds only on the identity file.

**`CLAUDRON_VAULT` (removed in 0.3.0).** An earlier lower-precedence spelling of
`CLAUDRON_VAULT_PATH`, removed rather than deprecated: read at all, a second
name that disagreed with the canonical one resolved a *different vault*. It is
not read, is not in the table above, and carries no warning. Rename any
straggler to `CLAUDRON_VAULT_PATH`.

**Consumer obligations.**

- Emit and read **only** `CLAUDRON_VAULT_PATH`. A consumer that still reads the
  removed name re-creates the two-vaults hazard in reverse — its resolution
  succeeding where the engine's fails is worse than both failing.
- `SHARED_DOCS_PATH` is **clauDNA's fallback-mode variable**, not part of this
  contract. It addresses a raw documentation tree when no engine is present, is
  never consulted on an engine path, and is out of scope here.
- Do not invent additional names. A new address source is a change to this
  table, PR'd here first (register rule R4).

### SessionStart recall scope

A hook caller can set `CLAUDRON_RECALL_PROJECT` and `CLAUDRON_RECALL_FLEET`
to project and fleet names. A project selects its own notes and supplies the
search term for matching vault-shared notes and notes in the declared fleet.
A fleet alone selects that fleet's shared notes by membership. Other projects
and fleets are excluded from a declared scope. Names are matched as labels
after trimming surrounding whitespace. A missing tier contributes no notes.

When both settings are empty, recall derives the project from the nearest Git
repository or the working directory. Walking up to the vault itself ends the
search with no project and no project-name matches. The always-loaded layers
keep their ordinary review and audience rules for every scope.

### Actor and audience

`CLAUDRON_ACTOR` and then `BOT_NAME` supply the actor label for engine commit
subjects, with `operator` as the fallback. `BOT_NAME` also suppresses the
operator's about-me section in live recall. Deployment permissions govern file
and Git access.

## Bridge file

`.claudron` at a consumer's root is a **resolution artifact, not vault
structure** — it lives in the consumer's tree, never in the vault, and the
vault is valid without one.

```
# .claudron — auto-generated by claudron plug
vault=/absolute/path/to/vault
```

- Format: shell-sourceable `key=value`, one per line. `#` begins a comment
  line; blank lines are ignored; surrounding whitespace is stripped. `vault` is
  the only key defined today.
- **Written** by `claudron plug --root <consumer-root> <vault>`; removed by
  `claudron unplug --root <consumer-root>`; read back by
  `claudron config --root <consumer-root>`. The consumer declares its root:
  the engine never looks for one, neither by walking up from the working
  directory nor by recognizing a consumer's tree shape (register rule R5). A
  `--root` that is empty or not a directory is a usage error (exit 2), so an
  unset `"$VAR"` never means the working directory. `plug` also exits 2 when the
  root is a vault (it holds the identity file) or `<root>/.claudron` is not a
  regular file, and 3 when the bridge file cannot be written. Gate `--root` on
  `"declared-root" in status --json → data.capabilities` (§Capability probe), or
  on the same list from `contract --json`, which needs no vault; an engine
  without it exits 2 on the flag.
- `config --json`'s `data` carries `consumer_root`; `vault`, which is `null`
  when the root has no bridge file or the vault it names is missing;
  `config_file` when the bridge file names a vault; and `fleets` when that vault
  resolves.
- **Read** by consumers that need to point a checkout at a vault without an
  ambient environment (Claudlobby's composition-time fleet resolution is the
  shipped case).

> Breaking change (#243): the root came from `--claudlobby` or a walk up for a
> `library/` + `lib/` tree; it is now `--root`, and `config --json` reports
> `consumer_root` (was `claudlobby_root`). `migrate` is removed.

**The engine does not resolve its own vault from a bridge file.** A consumer
that has one passes the path it read via `--vault`, or exports
`CLAUDRON_VAULT_PATH`. This is deliberate: the §Environment ladder stays
one-directional and identical on every host, so a command's resolution never
depends on where in a consumer's tree it happened to be run. (Claudron #46
proposed the opposite — a plugged-vault fallback at the bottom of the ladder —
and is declined on those grounds.)

## Write guarantees

The honest ladder. Each rung states what the engine promises and what it does
not; consumers building fleet write policy build against these, not against
observed behavior.

| Scope | Guarantee |
|---|---|
| **Within one host** | **Serialized.** Every mutator (`capture`, `capture --update`, `promote`, `sync`) holds a cross-process `flock` over its read→write→index critical section and writes via temp-then-`os.replace`, so concurrent writers cannot drop an index entry or leave a torn file. |
| **Across hosts** | **Eventually consistent, conflicts reported — never written into the tree.** `sync` commits, integrates the upstream **off the live tree** (row below), pushes. Authored conflicts are never auto-resolved. A conflicting note is reported by path and its local copy stays as it was, still served. If every conflict is a generated `INDEX.md` and all versions can be reproduced from the merged notes, sync regenerates just those files after replay and commits any changes in the throwaway worktree. A header alone is insufficient. Carried descriptions, preserved entries and ambiguous versions still stop integration. A note that *arrives* carrying markers (committed that way on another host) is quarantined — excluded from index/lookup/recall until resolved; detection is stateless, on the file's content. |
| **A clone already stopped mid-rebase is refused, not repaired** | `sync` itself never starts a rebase in the live tree, so it never leaves one behind. A clone stopped mid-rebase by something else (an older engine, a human's `git pull --rebase`) is refused before anything is written, and `sync --check` names it `rebase-killed` or `rebase-conflict`. Repairing it stays the human's call: a conflict's markers are work in progress, and erasing them is worse than the wedge. |
| **`sync` never leaves markers in the vault** (#158; unconditional since #193) | Replay happens in a throwaway worktree, so a conflict or a killed replay leaves the live tree **byte-identical**. Before installing a fast-forward or replayed tip, sync verifies the authorized branch and expected commit under Git’s ref and index locks. Fast-forwards no longer invoke Git’s post-merge hook. Push uses the scanned commit and the authorized branch name. The checkout refuses overlapping local changes. If sync cannot establish the outcome of the final update, it stops subsequent sync attempts. Inspect HEAD, the index and index.lock before clearing the Git directory’s `claudron-index-pending` marker. A conflict is reported **by path** in `detail`, and on a failed integration (`pulled: false`) `quarantined` names notes that **could not be integrated** rather than notes carrying markers; resolve by editing the note on the default branch and re-running `sync`. Why it matters: a stopped in-place rebase checks out the *other* side's files, and on 2026-09-09 that made a fleet's manifest, charter and projects file absent from disk — a review three weeks later reported them as never having existed and the fleet re-drafted both. |
| **`sync` refuses to run off the default branch** | A clone on a side branch is the one state where captures look durable in `git log` and exist on no other machine. `sync` refuses before writing anything — `refusing to sync: HEAD is on '<branch>', the vault syncs on '<default>' — checkout the default branch, or pass --branch <branch> to sync a side branch deliberately`. `--branch NAME` is the **only** override, and it must name the branch actually checked out. The refusal precedes the commit, so a refused sync adds nothing to the stranded branch. |
| **A stale `index.lock` expires; a live one is refused** | Git never expires `index.lock`, so one that outlives its process blocks every git WRITE while every git READ keeps working — which is why the last one went unnoticed for ten days: `status --porcelain` needs no lock, so the tree read "merely dirty" and `sync` blamed the dirty tree. `sync` now checks before its first write. A lock that is **both** older than 600 s **and** provably unheld is removed, and `detail` records `expired stale index.lock (age Ns, no owner)`. Anything else — fresh, held, or ownership unprobeable — returns `ok=False` with `refusing to sync: .git/index.lock is present (age Ns, owner held\|no owner\|unknown) — another git process may be running; nothing was written`. **Unknown ownership is never treated as no owner**: deleting a live lock corrupts the index, so ambiguity resolves to refusing. Ownership is read from the kernel (`lsof`, or GNU `fuser` only where `--version` says psmisc — BSD `fuser` exits 0 for an unheld file and so proves nothing), never from the lock file, which holds no pid. |
| **`sync --check` is THE git-health probe, and it never writes** | One bounded, read-only, offline verdict on the clone, for consumers that need to ask "is this healthy" without changing it. `status --json` cannot be that probe: it walks every note and can rebuild and write a missing or stale index, so asking may mutate the subject or fail on a wedged or read-only tree — it is a **capability** probe, not a health probe. `--check` runs only query commands (`--no-optional-locks` included, because a plain `status` refreshes and rewrites the index), touches neither the index nor the journal, and answers with no network unless `--reach` is passed. Verdicts, in precedence order: `unknown` `stale-lock` `rebase-conflict` `rebase-killed` `merge` `detached` `side-branch` `dirty` `divergent` `behind` `ahead` `unreachable` `clean`. A side branch with and without an upstream share `side-branch`; the `upstream` field (name or `null`) tells them apart. An interrupted checkout (`claudron-index-pending`) or a pending cherry-pick or revert makes the verdict `unknown` with inspection guidance in `detail`. **`unknown` means the check could not establish a reliable state** (git missing, a call timed out) and must never be read as healthy — a reader that cannot reach its source must not answer the same as one that found nothing wrong. **Every verdict exits 0**, including the bad ones: the state is in the envelope, never in the exit code, so "the check ran" and "the clone is healthy" stay separable. `--check` beside `--pull`/`--push` is a usage error (2); a vault that is not a git repository is an environment error (3). |
| **A failed `git add` names git's own message** | Previously an unchecked `add` fell through to a failing `commit`, and the porcelain re-read then reported `the working tree is not clean after the pre-pull commit` — true, useless, and pointing at the tree rather than the cause. `sync` now returns at the failed `add` with git's stderr in `detail`. |
| **Git takes every path literally** | Each path the engine hands git (the write door's commit and stage, `doctor --fix`, `init --personal`'s first commit, `sync`'s unstage, and the opt-in's status, add, commit and unstage) is a literal pathspec (`:(literal)`): a file or directory name with `*`, `?` or `[` in it, or a relative path that starts with `:`, names that one path and is never read as a glob or as pathspec magic, so a door write never stages or commits another file by pattern. |
| **Multi-writer exclusion** | **Out of scope, by constraint.** Guaranteeing at-most-one writer across hosts requires a coordinating daemon; the engine is a CLI over markdown + git and will not grow one. Writer topology is fleet policy, expressed by the composer's grants — not by the engine. |

**Stated limits.** `flock` is a no-op where `fcntl` is unavailable (Windows)
and can be a silent per-host no-op on some network filesystems (NFS without
lockd, SMB/CIFS) — on such a mount two hosts are not serialized. A git-synced
vault should live on a local filesystem. Atomic replace guarantees
reader-atomicity, not crash-durability (no `fsync`) — acceptable because the
vault is git-backed.

**The conflict surface, named.** Collisions are rare by construction: writes
are create-only with distinct slugs and the derived index is gitignored. What
remains is same-slug creates on two hosts, `--update` appends to the same note,
and concurrent edits to `CONVENTIONS.md`. Two mitigations cover it: dedup
**routes before the write** (a near-duplicate returns `suggest_update` /
`suggest_supersede` having written nothing), and quarantine keeps a conflicted
note out of every read path until a human resolves it — so a conflict degrades
recall rather than corrupting it.

## Session-loop protocol

What a host's session lifecycle owes the knowledge layer, and who owes it.
The loop is **a protocol with roles, not a place**: no participant owns "the
session," each owns a role in it. Anything that installs these hooks, composes
them onto a bot, or co-inhabits the same events builds against this section.

### The four roles

<!-- doc-parity: SESSION_ROLES -->
| Role | Content class | Owner | Engine event |
|---|---|---|---|
| `R-continuity` — the workspace brief: git state, tickets, a handoff artifact | behavior | **The front-end.** The engine ships no handler for it and never will. | — |
| `R-recall` — the knowledge brief: durable notes, ranked and budgeted | engine op | **Claudron** | `session-start` |
| `R-capture-prompt` — the distill nudge at compaction | engine protocol | **Claudron** defines it; exactly one participant *holds* it per session | `session-start`, `pre-compact` (noninjecting ownership claim) |
| `R-sync` — pull at session start, push at session end | engine op | **Claudron** | `session-start`, `session-end` |

**The briefs co-inject by design — do not merge them.** A workspace brief and
a knowledge brief carry different content classes; two participants each
emitting one at SessionStart is the correct arrangement, not a duplication to
be resolved. What must not be duplicated is a *role*, and only one role is
contended: `R-capture-prompt`.

### Ordering, and the budget each brief owes

- On resume or fork, SessionStart refreshes the vault and compares the rendered
  brief with the last one emitted for this vault, agent CLI and session ID.
  An exact match emits nothing. A first, changed or reverted brief reaches
  stdout. An empty recall also updates the comparison. Startup, clear, compact
  and unknown sources always request a fresh brief.
- This comparison uses a digest in local temporary state. On systems with
  file locking, concurrent hooks for the same session serialize comparison
  and delivery after rendering. The receipt lock has a short wait bounded by
  the remaining lock-wait budget. Missing state, an unavailable lock or an
  invalid session ID permits delivery. A fork with a new ID gets its own
  first brief, even if it inherited the parent's. A host that discarded an
  emitted brief can receive an empty unchanged resume. The hook cannot observe
  the host's active context.
- **A bounded fast-forward-only pull precedes `recall`.** Recall
  reads the working tree, so recalling first briefs a second machine on state
  it already superseded. The engine also re-detects the vault after the pull —
  a pull can introduce whole tiers the pre-pull snapshot cannot see.
- **Recall abstains.** The implicit project query uses the lookup score floor.
  An explicit question can also qualify through its visible answer as described
  under trust-aware reads. Empty stdout is a valid brief.
- **`sync --push` happens at session end, bounded** (below). An expired push is
  not an error — local commits remain for a later successful SessionEnd push
  or an explicitly configured scheduled/manual sync; there is no retry queue.
- **The recall brief is capped** at `session.BRIEF_TOKEN_BUDGET`, which covers
  the recall role: the conventions block, the recalled notes, and
  the discovery hint. The fixed capture instruction is a separate role and
  is appended after the recall brief on the first compact start only. It degrades by *dropping notes*, never by truncating one
  mid-thought. The constant is the contract; its value is tuning and may change
  without a breaking-change entry. It is counted in `schema.count_tokens`'s
  unit (UTF-8 bytes over 2.5, rounded up; the `CONVENTIONS.md` budget,
  `SCHEMA.md` §W105, and the about-me note's use the same unit), on the
  brief as it is injected: its blank lines and line breaks count,
  and the Unverified block's line counting what it leaves out does too. A
  `--limit` of N is N notes per tier: a project's own notes reach the brief
  through its tier or not at all.
  - **Stated limit.** The cap holds given a `CONVENTIONS.md` within its own
    budget (`SCHEMA.md` §W105). A reviewed conventions block is loaded before
    relevance selection. Past W105's ceiling it can carry the brief over
    the cap on its own. The layers below it still degrade correctly (zero notes,
    no hint) rather than compounding. Recall will not silently drop the layer a
    vault declared always-loaded, so the conventions budget is **reported, not
    enforced, and nothing hard-enforces it**: W105 is a warning in *both*
    validation tiers, so `validate --strict` surfaces an over-budget
    `CONVENTIONS.md` and still exits 0. A consumer that needs a hard ceiling
    gates on the warning code itself.

**Combined-budget rule: there is none, deliberately.** Caps are per-brief. The
continuity brief is the front-end's to budget; the engine's brief never exceeds
its own cap (with the limit stated above); no participant budgets the total. The
rule is written down so that context creep at SessionStart has an owner *per
brief* rather than no owner at all — a cross-brief budget would require one
participant to police another's context, which no participant is entitled to do.

### The single-prompt rule, and how the prompt is claimed

**Exactly one `R-capture-prompt` holder per session.** Two capture instructions
on one compaction are a defect. The engine emits its instruction once per
valid `(vault root, agent_cli, session_id)` on **SessionStart(source=compact)
stdout**, after the recall brief. Startup, resume and clear do not prompt;
missing or invalid session IDs do not prompt. The instruction asks for durable
findings supported by the retained context after compaction, never invented
discarded details. An atomic private temporary marker prevents concurrent or
repeated hooks from duplicating it; unavailable marker storage skips the
instruction and preserves the brief. Temporary-state removal can reset this
once-per-session guard, as with the previous temporary marker.

The claim is **structural** — nobody registers, nobody configures:

1. **The engine holds the prompt** wherever its complete hook pack is installed.
   `pre-compact` is retained as a **noninjecting ownership claim**; it no longer
   blocks compaction. `session-start` delivers the instruction after compact,
   in text that names no front-end: it routes the agent to *its own* capture
   door, falling back to `claudron capture --stdin`. The engine does not sniff
   for consumers, and no environment variable, marker file, or holder field
   exists to claim the role with. (Register rule R5: capability is declared to
   the owner, never inferred. Here nothing needs declaring.)
2. **A front-end that ships its own capture prompt MUST defer** when the
   engine's `pre-compact` entry is registered. Detect it by the same identity
   `merge_settings` keys on — a hook command ending in `hook pre-compact` — in
   the host's hook-settings files (for Claude Code: the user, project, and local
   `settings.json`). Detect it there and nowhere else; an engine-install probe
   is not the same question and gets the standalone cases wrong.

**Compatibility window.** The delivery correction preserves the
`hook pre-compact` entry. Released consumers
that defer on that suffix continue to defer; consumers must not remove that
check or add a second compact-start prompt. A future removal of the identity
requires its own breaking-change window. Install the complete hook pack: a
standalone legacy PreCompact entry now claims ownership but cannot deliver an
instruction without SessionStart. The measured unattended Claude path did not
reliably deliver a PreCompact block reason; successful compact-start stdout
was observed on both supported agent CLIs. This is a delivery correction, not
a guarantee that a model follows the instruction or recovers discarded text.

Both standalone modes fall out for free: with no engine entry the front-end
prompts; with no front-end the engine prompts.

> The R5 plugin-glob shim that formerly bridged this transition was **removed in
> #85**; the claim is now structural end-to-end. A consumer's defer release keys
> on that removal release — ordering and rationale are in the CHANGELOG
> (`Removed`); clauDNA #254 is the waiting consumer.

### The hook-settings snippet — normative shape

`claudron hooks install` emits exactly this; a consumer that composes these
entries itself is a **rendered copy of an owned surface and MUST carry a drift
gate against this block** (register rule R3).

```json
{
  "hooks": {
    "SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "<absolute-executable> --vault <absolute-vault-root> hook session-start"}]}],
    "PreCompact": [{"matcher": "", "hooks": [{"type": "command", "command": "<absolute-executable> --vault <absolute-vault-root> hook pre-compact"}]}],
    "SessionEnd": [{"matcher": "", "hooks": [{"type": "command", "command": "<absolute-executable> --vault <absolute-vault-root> hook session-end", "timeout": 15}]}]
  }
}
```

- **Three events, one command form:** `<executable> --vault <vault-root> hook
  <event>`. `hook` is the runtime dispatch verb the agent CLI invokes; `hooks
  install` is the installer verb a human or composer runs. Both spellings are
  contract.
- **The command names its vault (#183).** Walk-up ascends from the working
  directory, so it finds a vault only from inside one (and, since 0.5.2, only
  one carrying `.claudron-vault`). Without an address, a session started
  anywhere else (a repo checkout, or a GUI launch that skips the shell profile)
  finds no vault unless `CLAUDRON_VAULT_PATH` is set, and every hook silently
  does nothing.
  - **What `hooks install` records:** the vault it resolved, by the §Environment
    chain (`--vault`, then the env ladder, then walk-up), written as the global
    `--vault`, placed before `hook` so the identity suffix below survives.
  - **When nothing resolves,** it exits 3 and writes nothing, with or without
    `--write`: the dry run refuses too, rather than print a snippet with no
    address. An unaddressed hook is the failure this rule closes.
  - **The recorded address outranks the session's environment and working
    directory,** because `--vault` is first in the chain. A session started
    inside another vault's tree, or with `CLAUDRON_VAULT_PATH` naming another,
    still syncs the vault the hooks were installed for. So with two vaults and
    one user-level settings file, the hooks follow the install, not the
    directory; a project that should sync its own vault installs into its own
    settings file (`--settings`).
  - **To re-point,** re-run it. The identity rule replaces the old entries.
    Until then, hooks that name a vault which has moved fail open: exit 0, and
    one `no vault resolvable` line per event in the temp directory's
    `claudron-hooks.log`. The exception is an old path inside another vault's
    tree: walk-up from the address binds that vault instead.
  - **A composer** renders each consumer's own vault root.
  - **A settings file `--write` cannot merge into is refused, never rewritten**
    (#205): exit 3, the file unchanged, the reason on stderr. It must be a
    regular, readable UTF-8 file holding a JSON object; its `hooks`, when
    present, an object; and each of the three events, when present, a list of
    objects whose own `hooks` is a list of objects. Other events are not
    checked, since the install never touches them. `doctor` reads a settings
    file through the same reader, so every file it calls unparseable (`D009`)
    is one this refuses.
- **Why `--vault` and not `env` in the settings file.** An `env` block applies
  to every process in every session that loads that file: tool calls, MCP
  servers, the model's own shell, not only these hooks. Where several sessions
  share one settings file, it would re-point every Claudron call they make.
  `--vault` reaches exactly the three commands `hooks install` writes.
- **The vault root is shell-quoted when it needs it** (`shlex.quote`). Claude
  Code runs a hook command through a shell, and an unquoted path with a space
  would split. The executable is written as `hooks install` resolved it: a
  command prefix, which may be `<python> -m claudron.cli`.
- **The identity rule:** a Claudron hook entry is identified by its
  `hook <event>` command *suffix*, not by the full command string. That is what
  `merge_settings` keys on to replace a stale entry instead of appending beside
  it. A consumer that rewrites the command and drops the suffix gets a duplicate
  hook running every session, not a replacement.
- **The executable path must be absolute,** and so is the vault root. Hook
  context is not login shell context: `PATH` frequently does not carry a venv or
  pipx install. `hooks install` resolves both; a composer must resolve both per
  host too.
- **Checking an install:** `claudron doctor --settings <file>` compares a
  settings file's entries with this block (`D009`) and resolves each recorded
  address (`D010`); see `doctor` below.

### Fail-open, and the per-event budgets

**A hook never breaks a session.** On any error — unresolvable vault, missing
git, a stalled network, an exception class nobody anticipated — the hook emits
nothing on stdout, appends a line to `.claudron/hooks.log`, and exits **0**.
This is why hook stdout can be injected verbatim: the only thing that ever
reaches it is a brief or the compact-start capture instruction. A control
character in an entry is written as its escape (`\x1b`, `\r`, `\n`), so
each entry is one line of the log.

Fail-open alone does not save a *stalled* call, so the two hooks that touch the
network use bounded Git subprocesses (Claude defaults below; Codex
SessionEnd has the shorter budget in its own section):

<!-- doc-parity: HOOK_TIMEOUTS -->
| Event | Bounded operation | Budget | On expiry |
|---|---|---|---|
| `session-start` | Fast-forward-only pull, vault write-lock wait | `2.0s` per Git call and one shared lock-wait deadline | Skip a contended pull and render local notes. Use an in-memory index view if the cache needs repair while the lock is busy. |
| `pre-compact` | none — noninjecting ownership claim | — | — |
| `session-end` | Claude `sync --push`, shared deadline | `10.0s` | A later sync can retry. |

The installed SessionEnd command requests a 15-second host budget so that
process startup and a push can exceed the host's 1.5-second default. For
plugin-provided hooks, configure the host's overall budget with
`CLAUDE_CODE_SESSIONEND_HOOKS_TIMEOUT_MS` in milliseconds. [Host settings](https://code.claude.com/docs/en/hooks#sessionend)

SessionStart bounds each Git subprocess. SessionEnd shares one monotonic
deadline across its vault lock wait, Git subprocesses and lock-owner checks.
Each subprocess gets the remaining time. On POSIX, expiry signals the whole
process group, giving Git time to release its locks before killing any remaining
helpers. When the host allows cleanup to finish, the hook logs the reason
and exits 0 with empty stdout and stderr.
A later SessionEnd or manual sync can push pending local commits. The host
budget also covers process startup, vault discovery, cleanup and diagnostics.

## Codex session-loop snippet

Gate this surface on `"codex-session-loop" in status --json → data.capabilities`.
`claudron hooks install --agent-cli codex` emits exactly this Codex `hooks.json`
block. A composer renders this owned surface only after installing a release
that declares that capability (R6), and carries parity against this fence (R3).

```json
{
  "hooks": {
    "SessionStart": [{"matcher": "", "hooks": [{"type": "command", "command": "<absolute-executable> --agent-cli codex --vault <absolute-vault-root> hook session-start"}]}],
    "PreCompact": [{"matcher": "", "hooks": [{"type": "command", "command": "<absolute-executable> --agent-cli codex --vault <absolute-vault-root> hook pre-compact"}]}],
    "SessionEnd": [{"matcher": "", "hooks": [{"type": "command", "command": "<absolute-executable> --agent-cli codex --vault <absolute-vault-root> hook session-end", "timeout": 3}]}]
  }
}
```

The same roles, pull-before-recall ordering, fail-open behavior, structural
claim and identity suffix in §Session-loop protocol apply. The start-pull
budget stays the same. Codex receives the capture instruction on
SessionStart(source=compact) stdout. PreCompact is noninjecting. Explicit `--agent-cli codex` selects this
adapter without inferring it from environment or consumer installation trees.
The command keeps `hook <event>` at its end. Codex SessionEnd requests the
native three-second maximum, which includes process startup and diagnostics.
Of its two-second sync budget, 1.5 seconds cover active work and 0.5 seconds
are reserved for terminating subprocesses.
[Native configuration contract](https://learn.chatgpt.com/docs/hooks#config-shape)

<!-- doc-parity: CODEX_HOOK_TIMEOUTS -->
| Event | Bounded operation | Budget | On expiry |
|---|---|---|---|
| `session-end` | Codex `sync --push`, including cleanup | `2.0s` | A later sync can retry. |

`--write` merges into `$CODEX_HOME/hooks.json`, or `~/.codex/hooks.json` when
CODEX_HOME is unset/empty. `--settings PATH` selects another file. Claude
remains the default, with `~/.claude/settings.json`; the flags do not write
other front ends' files. JSON shape refusal, unrelated-entry preservation and
idempotent replacement use the same rules as the Claude installer. Installation
and `doctor --agent-cli codex [--settings PATH]` prove configuration shape and
addresses only: **native hook hash trust remains an explicit host action**,
separate from installation. No trust settings are written here. The event and
stdin premises were captured on Codex 0.162.0-alpha.17.2, not inferred from
vendor source; support for unobserved events is not promised by this snippet.

## Flags

- `--vault PATH` can precede the command. Commands that expose it in their
  own help also accept it after the verb. Put `--json` after a command that
  supports it, for example `claudron status --json`.
- Vault resolution: see §Environment — the precedence-ordered table there is
  the one normative statement, and a doc-parity test pins it to the resolver.
- Capture and new select one placement with `--project NAME` or
  `--fleet NAME`. Lookup accepts both to select full-text fallback buckets.
  Ordinary lookup still searches across eligible indexed tiers. With
  `--choices` or `--select`, both tiers use the scope below.

## Command groups (`--help` taxonomy)

| Group | Commands |
|---|---|
| vault | `init`, `status`, `validate`, `doctor`, `index` |
| notes | `new`, `lookup`, `related`, `links`, `graph`, `page` |
| session | `recall`, `capture`, `sync`, `hooks` *(E2)* |
| fleet | `fleet add`, `fleet list` |
| integration | `plug`, `unplug`, `config`, `contract` |
| curation | `promote`, `review` |
| harvest | `subjects`, `resolve`, `amend`, `revert-run` *(#200 §4)*, `tags` *(#200 §3)* |

## Command-specific contracts

- `validate [PATH]` — no arg: detected vault; directory: that subtree; file:
  that single note. A whole vault (no arg, or PATH is its root) is linted over
  its notes: the note tiers, the root `CONVENTIONS.md` and root-level notes, the
  scope the index, `status` and the quarantine scan read. A fleet's `library/`,
  `voices/` and `runtime/` are not notes, so a gitignored bot checkout under
  `runtime/` is never walked. An inner directory is walked as given.
  Lints note frontmatter (SCHEMA.md) and, when the target is
  a whole vault, its directory structure (VAULT-STRUCTURE.md — codes `S1`–`S4`,
  same `error`/`warning` model, so `--strict` gates structure warnings too).
  `--strict` applies the authoring tier. The default path never mutates; the
  opt-in **`--fix`** performs creation-only structure repairs (e.g. a fleet's
  missing `shared/`) strictly inside the vault root — it never moves, deletes,
  or follows a symlink out. Tip for humans: `validate --strict` previews
  exactly what the engine/bot write paths will accept. The `--json` envelope
  carries structure findings but no per-finding fixability flag; a machine
  consumer derives it from the code (`S1` is the fixable structure code).
  A note that cannot be read (no permission, or not UTF-8 text) is an `E004`
  finding that names it, and the other notes are still checked.
- `sync` / `sync --ff-only` — **the envelope, the exit code and the summary
  line always agree** (#142). A run whose `data.detail` is non-empty (a
  refusal, a failed push, a timeout, a repair the human should know about)
  exits **1**, carries exactly one `G001` error whose `message` is that
  `detail`, so `ok` is `false`, and prints a summary line ending
  `— needs attention (see stderr)`; it never prints `nothing to do` or
  `already up to date`. A clean run exits 0 with `ok: true` and no errors.
  Branch on `ok` or the exit code; `detail` is prose. `sync --check` is
  unaffected: every verdict exits 0 (§Exit codes).
  **`sync` commits eligible staged paths**, including files staged with
  `git add` (VAULT-STRUCTURE.md). A staged file with a credential name or that is not a
  vault file is unstaged and named in `detail`; so are the credential-named
  files that commits not yet pushed add or change, and that push does not run.
  `data.left_behind` names the first 20 files still uncommitted after its
  commit, `data.left_behind_count` counts them all,
  and `sync` prints them on stderr as `left behind: …` (the SessionEnd hook
  logs the same line). They are not `detail`, so they never fail a run. The
  vault's opt-in (`SYNC.yaml`, VAULT-STRUCTURE.md) adds the notes written
  around the door under the directories it lists, in a commit of its own; a
  `SYNC.yaml` that cannot be used (a listed path that is not one directory
  inside the vault, by its path) is named in `detail`, and so is each note
  under a listed directory that `sync` cannot read, which is not carried, and
  each listed directory git cannot list (its notes are not carried; the other
  directories' notes are). The opt-in leaves file-to-directory and
  directory-to-file replacements in `left_behind` before staging their paths.
  This includes spellings the checkout treats as the same directory entry.
  A timeout or retry preserves the tracked side, including paths outside the
  opt-in. To publish an intended replacement, commit it explicitly with Git
  before syncing.
  `data.commit_error` is set when a commit sync makes does not take (a failing
  hook or signing step): git's message, then the files. Eligible pre-staged
  paths stay staged for the next sync and are excluded from `left_behind`.
  Opted-in notes stay in `left_behind`. An interrupted opt-in commit can leave
  an intent-to-add entry for a new filename. Its contents remain unstaged, so
  the next sync rechecks the current opt-in before committing them. `sync` prints it on
  stderr as `commit failed: …` (the hook logs it too). It is not `detail`
  either, and is `""` otherwise.
  Every line `sync` writes on stderr (`detail`, `commit failed: …`,
  `left behind: …`, the conflict lines) writes a control character (ESC,
  CR, LF and the rest of Unicode category Cc, and the line and paragraph
  separators) as its escape (`\x1b`, `\r`, `\n`, `\u2028`), in a file name
  and in git's own message alike, so a name cannot move the cursor or start
  a line of its own. A file `sync` lists in `detail` or `commit_error` is
  escaped the same way in `--json`, and `data.left_behind` and
  `data.quarantined` hold each name exactly.
- `doctor [--fix] [--settings PATH]…` — **the vault's health-and-migration door** (#190). Diagnoses
  the vault against *this* engine's rules and names what `--fix` would change.
  - **Read-only unless `--fix` is passed** — no file, index or journal is
    written, which a test pins by fingerprinting the tree around a diagnosis.
    Its git leg is `sync --check`'s verdict (read-only, offline).
  - **Findings** are ordinary `Finding`s in the envelope: structure codes `S1`–`S4`
    as `validate` reports them, plus the `D` codes below. Exit **1** when any
    finding is an error, else **0** — the §Exit codes rule, no special case.

    <!-- doc-parity: DOCTOR_CODES -->
    | Code | Severity | Meaning | `--fix` acts? |
    |---|---|---|---|
    | `D001` | error | A migration is pending: the vault's format is older than the engine's | yes |
    | `D002` | error / warning | Notes carry schema findings (a count over the whole-vault note scope; `validate` has the detail) | no |
    | `D003` | warning | The index has drifted from the notes — `claudron index` | no |
    | `D004` | warning | Git health is not `clean`/`ahead`/`behind` (the `sync --check` verdict) | no |
    | `D005` | error | *(`--fix` only)* A migration needs a human decision; the chain stopped | — |
    | `D006` | error | *(`--fix` only)* A migration ran but is still needed; the chain stopped | — |
    | `D007` | error / warning | The identity file is unreadable (error), or records a format newer than the engine (warning) | no |
    | `D008` | warning | Tracked files match the ignore rules, so they keep being committed — a human decides (`git rm --cached`) | no |
    | `D009` | warning | *(per host)* A checked settings file's hook entries do not match the current snippet shape: an event with no claudron entry or with two, an entry with no `--vault`, or any other difference; or a declared settings file is missing or unreadable | no |
    | `D010` | error / warning | *(per host)* A hook entry will not reach a vault from where it runs. Error: its executable does not exist, its address resolves to nothing, or walk-up from the address binds another vault. Warning: its executable is a bare name, its address is not absolute, it resolves to a vault other than the one diagnosed, or it lies inside the diagnosed vault but is not its root | no |
    | `D011` | warning | Links below the vault root keep notes out of search and briefs: how many files or folders are linked, and the first one's path (VAULT-STRUCTURE.md) | no |

  - **The per-host checks** (`D009`, `D010`, #204). A vault's hooks live in a
    Claude Code settings file on each host, outside the vault, so doctor checks
    the files it is given and never goes looking: `--settings PATH`
    (repeatable), or by default the file `hooks install --write` writes,
    `~/.claude/settings.json`. With `--agent-cli codex`, the selected default is
    `$CODEX_HOME/hooks.json` (fallback `~/.codex/hooks.json`) and the comparison
    uses §Codex session-loop snippet, including its timeout and selector.
    Here “host” continues to mean machine/settings file, not agent CLI. A consumer that composes the hooks into its own
    files passes those. Entries are found by the identity rule (§Session-loop
    protocol), compared with `settings_snippet` as this engine renders it, and
    each recorded address is resolved as the hook resolves it (§Environment).
    Nothing from a settings file is executed: the executable check is existence
    and the execute bit. A default file that does not exist, or that holds no
    claudron entry on any of the three events, is not a finding: that host never
    ran `hooks install`, so it has no loop to check. A partial install is a
    finding, and so is a declared file either way, since a consumer said the
    hooks live there. Each finding names its remedy: for an entry,
    `claudron --vault <vault> hooks install --write` (adding `--agent-cli codex`
    for that selected front end) with that file's
    `--settings` (or re-rendering the file, when a composer manages it); for a
    declared file that is missing, the same command with its path; for hooks
    that sync another vault, the same command with another settings file; and
    for a file that cannot be parsed (including a path that is not a regular
    file), repairing the file, since `hooks install --write` refuses it too. Re-installing replaces the whole hook
    group that holds a claudron entry, so a finding whose group also holds
    other commands says that re-installing drops them.

  - **Migrations shipped** (in format order) include `m001` for the vault
    identity, `m002` for F9 ignore rules, `m003` for legacy harvested drafts
    and `m004` for credential ignore rules. In vaults already at format 3 or 4,
    `m005` repairs missed harvests under the same [source rules](../../SCHEMA.md#reads-maturity--origin).
    After the chain completes, `--fix` records the engine's format in the
    identity file in the same commit.

  - **`data`**: `vault_format` (int — `claudron:` in the identity file, 0 when
    there is none) / `engine_format` (int — the vault is current when they are
    equal), `pending` (`[{id, version, title}]`),
    `fixable` (migration ids and finding codes `--fix` acts on), `schema`
    (`{errors, warnings}`), `index` (the `status` divergence dict), `git` (the
    `sync --check` `data`, or `null` for a vault that is not a git repository —
    a legal vault, so not a finding), `hooks` (one object per settings file
    checked, in order: `path` (absolute), `declared` (false for the default
    install target), `state` (`ok` / `absent` / `unreadable` / `not-installed`,
    the last for a file with no claudron entry on any event), and `entries`,
    each `{event, command, vault, resolves_to}`, where `vault` is the recorded
    address or `null` and `resolves_to` is the root that address binds or
    `null`), `fixed` (bool). With `--fix` also:
    `applied` (migration ids, in order), `repairs` (one line per action), and
    `commit` (`{committed, message, error}`, or `null` when nothing was written).
  - **`--fix`** applies fixable structure repairs, then pending migrations **in
    format order**, under the vault write lock. Migrations are idempotent,
    creation- or edit-only, never delete a note, and never write outside the
    vault root — an escape aborts the run (exit 1, `--fix aborted: …`). A
    migration that cannot decide something reports `D005` and stops rather than
    guess. What was written lands as **one commit**,
    `migrate(<ids>): claudron doctor --fix`, staging only those paths; a
    mid-rebase clone gets the files but not the commit, and says so in
    `data.commit.error`. The result is re-diagnosed, so `pending` after a
    successful run is `[]`.
  - `validate --fix` remains as an **alias** for the structure half of `doctor
    --fix`, and says so on stderr; `doctor` is the one repair door.
  - Gate on `"doctor" in status --json → data.capabilities` (§Capability probe).
  - Gate `--settings` on `"doctor-settings" in status --json → data.capabilities`.
    An engine without the flag exits 2 on it, and exits 0 when `--help` follows,
    so only the declared name can tell a consumer it is there (§Capability probe).
- `index [--full] [--navigation]` — rebuilds the derived index. **`--navigation`
  (engine 0.5.0)** additionally regenerates every directory's `INDEX.md` from
  that index, making it a *derived* file rather than a hand-appended one
  ([#155](https://github.com/Claudfather/Claudron/issues/155)). Idempotent: a
  second run writes nothing. Each generated file opens with
  `<!-- generated by claudron index --navigation; do not hand-edit -->`.
  - **A regeneration is not a blanket overwrite, and the split is observable.**
    An entry present in the file that the index does not know about is
    **preserved** verbatim under a marked section when its link target exists,
    and **dropped** when it does not. Preserving is the ruling rather than
    refusing: a door that refused a whole regeneration over one odd line would
    be switched off, and every `INDEX.md` would be hand-edited again.
  - **A description is not deleted just because the note has none.** The note's
    frontmatter `description:` wins whenever it exists — that disagreement is
    the conflict class this removes. Where the note has none, the description
    already in the file is **carried** rather than dropped, and reported. The
    engine never invents one.
  - **Neither outcome is ever silent.** `--json` `data` carries
    `navigation_written`, `navigation_unchanged` (both arrays of paths),
    `navigation_preserved`, `navigation_dropped`, `navigation_carried` (all
    three objects keyed by directory), `navigation_skipped` (object keyed by
    directory, value = the reason) and `navigation_bounds` (the human bound
    lines). Plain mode prints
    the same bound to **stderr** on every run, including when nothing was
    preserved or dropped — that is exactly when silence would be ambiguous.
    Branch on the JSON; `navigation_bounds` is prose and is not a parse target.
  - Gate this feature on `"navigation" in data.capabilities` from
    `status --json` (§Capability probe). `engine_version` identifies the
    installation; it is not a feature gate.
- **Memory homes** (#200 §2, SCHEMA.md §Memory homes): `entity`, `concept`,
  `person`, `project` and `practice` are types. `new` and `capture` take
  `--kind K` (and `kind` / `relations` on `--stdin`: `relations` is an object
  over the closed set `part_of, instance_of, depends_on, owned_by, supersedes,
  related`, each a list of wikilinks); a home files under `<home>/<kind>/`
  in a shared tier and `new` scaffolds its sections. `kind` on a type that
  isn't a home, or one that isn't a string, exits 2. A `person` note lives only
  in `_personal/person/`: `--project`/`--fleet` with one exits 2, and `capture`
  writes one only with `asserted_by: user` (`--asserted-by` or the `--stdin`
  key), else exit 2; `capture --update` of one likewise needs `asserted_by:
  user`, and `amend` refuses a fact or an alias about a person unless the user
  asserted it (`evidence.asserted_by` / `asserted_by`). The same holds for any
  reviewed note (`maturity` verified or canonical): `capture --update` of one
  needs `asserted_by: user` (else exit 2, nothing written), and `amend` refuses
  a fact or an alias for one unless the user asserted it. Person notes are never
  `lookup` or `recall` results. A `--project`/`--fleet` that isn't one
  directory name (`../x`, `a/b`) exits 2.
  `subjects` and `resolve` take `--home H` (the same filter as `--type`, and
  exclusive with it) and `--kind K`, and each subject carries `kind` and
  `relations`. `recall --json` gains `me`: a reviewed (verified or canonical),
  person-typed `_personal/person/me.md` as ready-to-render markdown, within its
  120-token budget by whole lines, quoted line by line (so nothing in it can
  open or swallow a section wherever it is rendered), with a notice when the
  budget cut it. `me` is `null` when the note is absent, unreadable, unreviewed,
  conflicted, archived or expired, or when `BOT_NAME` is set. A current note
  remains eligible through its `expires` date.
  The brief renders it under `## About me`. Person notes are never in
  `notes` or `unverified`, wherever one sits. Gate on
  `"memory-homes" in status --json → data.capabilities`.
- `new <type> "<title>"` — output always passes `validate --strict`. `owner`
  derivation: `--owner` → `git config user.name` → `$USER`. Slug collision
  errors (never silently overwrites); `--force` overrides. `--edit` without
  `$EDITOR` still writes the note and errors on stderr.
- **Explicit source selection.** Gate on `"lookup-choices" in data.capabilities`.
  `lookup --choices QUERY` searches shared notes plus only the tiers named
  by `--project` and `--fleet`. Pass the caller's allowed scope explicitly.
  Both indexed and full-text matches follow this rule. The normal ranked
  window (`--limit`, default 5) is filtered to reviewed notes whose type
  accepts their status as `current`, `active` or `ratified`. A missing status
  uses the schema default for that type. Fewer than five choices can remain.
  Larger limits repeat that search from the beginning. Neither mode allows
  a nonpositive limit or any `--include-*` option (exit 2).

  `lookup --select PATH QUERY` repeats the choices search. Use the same vault,
  scope, limit and query. The exact vault-relative `path` must still occur in
  that window. A match adds recall's current `summary` to that single result.
  Missing, removed or ineligible paths yield an empty result (exit 0, empty
  plain stdout or JSON `data.results: []`). The note may change between
  commands. Check its title and summary before using the preview.
  Neither mode changes automatic recall.
- `lookup` / `recall` — **trust-aware reads** (#200 §1). Each note has a read
  class, `trust` ∈ `{trusted, draft, external}` (SCHEMA.md §Reads: maturity ×
  origin); `trusted` is its boolean.
  - **`lookup` ranks reviewed matches (`verified` or `canonical`) at or above
    the recall floor first** (currently 50). Next come authored drafts and
    unrated authored notes whose title or alias equals the query after
    trimming the query and ignoring case. Weaker reviewed matches follow,
    then the remaining authored notes. Within each group, higher scores
    rank first, with unrated notes ahead of drafts at equal score (#247).
    An **`external`** draft is withheld unless
    **`--include-external`**, and an included one ranks after every other note.
    When a lookup without the flag leaves matching ones out for that reason
    alone, it says how many on stderr and names none. `lookup --json` has the
    number in `data` as `external_withheld`: how many the flag would add within
    the same `--limit`, 0 when there are none or the flag is set. `--choices`
    and `--select` don't count them.
    Ordinary lookup includes authored drafts, labelled `(draft)`. An included
    external one, `(unverified draft)`. Plain `subjects` and `resolve` output
    labels a candidate the same way.
  - **`recall --json`** adds `trust`, `trusted` and `source_url` to every note,
    and two keys to `data`: `unverified` (every note recall finds that is not
    reviewed: a draft, an unrated note, a note from outside; newest first, at
    most `session.UNVERIFIED_LIMIT`, same entry shape) and `unverified_more` (how
    many more exist). Only a reviewed note (verified or canonical) appears in
    `notes`. `conventions` is CONVENTIONS.md's body only while the file is
    reviewed (its own frontmatter says `maturity: verified` or `canonical`);
    when it is there but not reviewed, `conventions_unreviewed` is its
    vault-relative path (else `null`). When it is there but cannot be read (no
    permission, or not UTF-8 text), `conventions_unreadable` is its
    vault-relative path (else `null`), and the brief says in one line that it
    is not shown.
    Project membership and relevance selection both apply lookup's default
    expiry and status exclusions before routing or accounting for notes.
    For explicit questions with three or more content words, a shared
    reviewed match normally needs two of those words in its title and
    current summary together, including at least one in the summary.
    At or above the score floor, direct requests for facts and instructions
    also need support for the requested details in the current summary
    or a pair of adjacent content words shared with the title. The wording
    of the request (for example, "where do I find") need not appear in
    the answer.
    How-to questions require the action in the summary. Recall checks
    word order within a clause. It also recognizes a literal instruction,
    an explicit leading condition, a tool named before the action, and a
    trailing purpose such as "to reset it".
    Other questions can be withheld for an unsupported compound or a
    closing phrase with no supporting words in the title or summary.
    For questions beginning with “did”, “is”, “are”, “was” or “were”,
    optionally preceded by “why”, recall also checks the opening subject
    phrase. If it appears only as the object of a separate action such
    as “before locking the east gate”, recall can withhold a match when
    other requested details point to the main action. A shared agent,
    time or place alone is insufficient. The check keeps a possible
    reference to that object through “it” or “them”. Questions about
    event order can span both actions. A request about “each” or “every”
    occurrence needs a corresponding frequency cue in the summary.
    When a question keeps “before” or “after” but swaps the two objects,
    recall can withhold a single-sentence match that assigns the requested
    action to the other object. For example, “Staff logged the payment
    before printing the receipt” supports “Was the receipt printed after
    the payment was logged?” but does not establish that the receipt
    was logged before printing the payment.
    Tags and hidden body text alone cannot supply those details.
    Exact names and stale warnings keep their usual handling.
    If every reviewed score is below 50, the leading result alone can
    qualify when one sentence of its reviewed, current shared summary
    matches at least three terms and the title corroborates the match.
    Each question needs its terms in phrase order within a clause.
    At most one other term can match by a verb
    stem shared by both fields, including an action noun linked to its
    subject ("delays in late seating"). Competing reviewed matches can veto this
    fallback even outside the output limit, including matches on the
    same plural forms. The JSON `score`
    remains the original lookup score, which can therefore be below 50.
    Implicit project recall, membership and the Unverified list keep
    their usual selection rules.
    Ratified decisions remain eligible, subject to explicit expiry.
    A reviewed note marked `status: stale` remains discoverable. Its brief
    line labels it stale and replaces the summary with a review warning.
    JSON keeps the status and summary for inspection. Consumers rendering
    guidance should also withhold stale summaries.
    The JSON `unverified` entries retain the same body-derived `summary`
    field as other results. Apply the brief's omission rule when rendering
    them for an agent.
  - **The brief** renders `unverified` after everything reviewed, under its own
    header and a "never cite as fact" line, in whatever budget is left. Each line
    is title, type, maturity (or `unrated`), path and `source_url`; the body is
    never shown, since the body is where someone else's instructions would be.
    Every field of every note line is one line. A CONVENTIONS.md that is not
    reviewed is one line saying it is not shown until it is.
  - **Held-back notes.** `recall --json` adds `held_back` to `data`: up to
    three `{title, path, summary}`, best match first, of reviewed shared notes
    that reached the recall floor and that the checks for explicit questions
    kept out of `notes`. `summary` is the one an entry of `notes` has. The key
    is always there, with an empty list when nothing was held back. Drafts
    and stale, expired, archived and person notes are never in it.
    Without `--json`, `recall` prints them after the brief, or alone when there
    is nothing else to print. First comes the line
    "Perhaps, not confirmed as an answer to your question:", then one line
    for each with title, summary and path, folded as in the brief. A title
    has at most 80 characters there. The notes take only the room that the
    brief leaves in its budget. One that doesn't fit is passed over for the
    next, and a last line says how many were, for example "2 more notes may
    answer your question but don't fit here: --json shows them." That line is
    printed even when the budget is spent.
    They are no part of the brief: a session's brief never has them, and they
    can't change a snapshot receipt. They are no answers either, so open the
    note before you use it.
    Gate on `"recall-held-back" in status --json → data.capabilities`.
  - Gate on `"trust-aware-reads" in status --json → data.capabilities`. On an
    engine without it, `lookup` returns drafts ranked by score alone and
    `recall` has no `unverified` key, so a consumer splits drafts out itself.
- `page --project P [--type decision] [--since WHEN]` — one project's decisions
  as a page of Markdown, for a person to read or hand on. It reads the notes
  under `projects/P/` and no other note, does not use or refresh the cached
  index, and writes no file. The page names its project at the top. The current
  decisions stand first, newest `created` first (by title within a day; one
  without a readable date last), then `## Replaced`: a decision with `status:
  superseded` or a `superseded_by`, or one that another decision of the project
  lists in `supersedes` or links alone on a line of its `## Supersedes` section
  (a link inside a sentence does not count), each with the title of what
  replaced it. A replacement that is not on the page is not named. An archived
  decision replaces as any other does, and with `--since` so does one with no
  readable `created`; one created before `--since` does not, and neither does
  an unreviewed one from a session or a web page. A decision never replaces
  itself. Where several decisions carry the name it gives, or it carries that
  name too in the same way (title and title), it means every one of them on the
  page created on the nearest day after its own (`superseded_by`) or before it
  (`supersedes`); with none there, those of its own day or without a date that
  do not say the same of that name. A decision without a date means, in these
  two cases, every other one of that name that does not say the same of it.
  Where the name is not its own and none of them fits, it means the one the name
  resolves to; where a `superseded_by` name of its own is on the page and none
  fits, the entry reads `replaced` alone. For what an archived decision names,
  the archived ones are looked at with those on the page. A draft (by `status`
  or `maturity`) stays and says `draft`; one whose `status` is none of `draft`,
  `ratified`, `superseded` and `archived` stays and says `status:` with the word,
  cut at 40 characters, an address that the cut falls in left out whole;
  a current decision past its `expires` date stays and says since when. A title
  of which nothing shows reads `(no title)`. Each shows its `description` as a
  summary, its `## Decision` section (without one, the start of its text,
  labelled `Text`) and, beside that section, its `## Rationale` or else
  `## Context`, each under a label in bold. Each of these is cut at 600 characters,
  with a line naming the note's file; an address that the cut falls in is left
  out whole. A page holds 40 decisions. Left out and
  counted on the last line: archived decisions; unreviewed ones from a session
  or a web page, also one that only the older harvest tag marks as from a
  session, which a plain `lookup` still shows; notes of the project that have a
  merge conflict or cannot be read, whatever their type; with `--since`,
  decisions with no readable `created`; and those over 40. A note's text is
  quoted, its Markdown marks escaped, its control characters dropped and
  characters that show nothing left out, but for some that scripts and emoji
  use, so it starts no heading, fence or table of its own, and no link but to
  an address that is there to read. A web address that begins with `http://` or
  `https://`, in a note's text, its title or its status, is written between `<`
  and `>`, an `&` in it as `&amp;` only where it would be read as a character
  (`&name;`, `&#1;`), so its link leads where
  the note says; punctuation and a closing bracket of the sentence stay outside
  it. A `www.` or mail address becomes a link too, and a `www.` one with marks
  in it can lead elsewhere. On GitHub `$$…$$` still becomes a formula, and in a
  comment `@name`, `#number` and a commit's hash become links. `WHEN` is as for
  `subjects --since`. No `--project`, or a `--since` in another form, exits 2;
  an unknown project, or no decision to show, says so on stderr, prints no page
  and exits 0. `--json` `data` is `{project, known_project, type, since,
  current, replaced, left_out}`; each decision is `{title, path, date, draft,
  expired_since, replaced_by, summary, has_decision_section, decision, why,
  cut, other_status}`, its text cut the same way but not escaped. `replaced_by`
  is `""` for a replacement that is not on the page and `null` where no note
  tells which one it was; `other_status` is the status the page shows, as YAML
  reads it, cut at 40 characters, else `null`. `left_out` is `{archived,
  external, conflict, unreadable, undated, over_cap}`. Gate on
  `"page" in status --json → data.capabilities`.
- `subjects [--type T] [--project P] [--since WHEN]` — the **derived subject registry** (#200 §4): every live
  note (not archived or superseded) that facts can be filed under, by title.
  There is no stored registry; a subject exists because its note does. `--json`
  `data` is `{type, subjects}`, each `{title, path, type, aliases, sections,
  tags, maturity, trust, source_type, tier, updated, score, match_type, exact}`
  (`score`/`match_type`/`exact` `null` here). `sections` are the note's `##` headings. Drafts are included and
  labelled by `trust`: a writer must find the draft an earlier run wrote, or it
  files a twin. Gate on `"subjects" in status --json → data.capabilities`.
  `--since WHEN` keeps only the notes created on or after a day, newest first
  (by title within a day). `WHEN` is a number of days (`30d`: from the day 30
  days ago on) or a date (`2026-12-01`); any other form exits 2. The day is the
  note's `created`, read from the note, so a draft ratified later stands under
  the day it was written. A day in the future is listed, on top. Each line
  starts with `created YYYY-MM-DD`; with `--json`, `data` is `{type, since,
  undated, subjects}` and each entry carries `created`. A note without a
  readable `created` is not listed: `undated` counts them, and text output says
  how many on stderr. In text output an empty window says so on stderr. Both
  exit 0. Without `--since` the output does not change. Gate on
  `"subjects-since" in status --json → data.capabilities`.
- `resolve --name N [--type T] [--project P] [--aliases a,b] [--alias NAME]... [--context TEXT] [--limit K]` —
  the top-K **candidate subjects** for a name, best first, same entry shape with
  `score` and `match_type` set. A candidate scores its best match over the name
  and aliases: exact title (100), exact alias (90), slug (85, `match_type:
  "slug"`), then title, tag and filename scoring. `exact` is true for the
  first three. Read it, not `match_type`, to tell the subject itself from a
  note that shares a word: a fuzzy title hit is labelled `title` too.
  `--alias NAME` (repeatable) adds one name each, for a name with a comma in
  it. `--project P` (on `subjects` too) keeps only notes in that project's
  tier: "staging DB" in one repo is not "staging DB" in another. `exact`,
  `tier`, `source_type`, `--project` and `--alias` are gated on
  `"subject-filing" in status --json → data.capabilities` (0.7.1): an older
  engine refuses the flags (exit 2) and omits the fields. `--context` only breaks ties
  among notes that already matched; it never adds one. **Choosing among the
  candidates is the caller's job**; `resolve` never picks, writes or runs a
  model. Same capability as `subjects`.
- `amend --stdin` — **fact-level section writes** on an existing note (#200 §4),
  through the same lock, lenient validation, index refresh and commit as
  `capture --update`. stdin is one JSON object: `note` (title, alias, slug or
  vault-relative path), `op`, `run_id` (optional), and per op:
  - `append_fact`: `section`, `fact`, `evidence` `{ref, date?, asserted_by?}`.
    A missing section is created (before `## History`).
  - `add_evidence`: `fact_id`, `evidence`.
  - `add_alias`: `alias` (added to frontmatter `aliases`).
  - `supersede_fact`: `fact_id`, `fact`, `evidence`. The old fact moves to
    `## History` as `- <text> — superseded <date> by fact:<new id>`.

  The fact format is SCHEMA.md §Facts. **Idempotent:** a fact whose id and
  evidence ref are already there is a no-op, and the same fact with a new ref
  adds only that ref, which is how recurrence is counted. `add_alias` refuses a
  name another note already has (title or alias). `--json` `data` is `{action, op, path, outcome,
  fact_id, reason, written}`: `action` ∈ `{updated, unchanged, rejected}`,
  `outcome` ∈ `{fact_added, evidence_added, alias_added, fact_superseded}`, and
  `written` is true only for `updated`. A malformed request (unknown op, a
  missing field, a `fact_id` that isn't live, a comment marker in the text, a
  taken alias, unparseable stdin, no note matching `note`) exits 2 and writes
  nothing; with `--json` it still prints an envelope (`ok: false`, one
  `errors` entry with code `request` — not a catalog code: the request, not the
  note, is at fault — and `data.action: "rejected"` with the refusal in
  `data.reason`), so a caller can tell a refused request from a broken engine.
  `rejected` from validation exits 1. An optional `expect_trust`
  (`trusted` | `draft` | `external`) is checked under the write lock against
  the note as it is then: if the note no longer reads as that class (a person
  promoted it after the caller resolved it) and the op would write, it is
  refused and nothing is written; a replay that would write nothing is still
  `unchanged`. `expect_trust` and the refusal envelope are gated on
  `subject-filing` (0.7.1). Gate on
  `"amend" in status --json → data.capabilities`.
- `tags [--resolve TAG...]` — the **tag registry** (#200 §3, SCHEMA.md §Tags):
  `--json` `data` is `{registry, tags, unregistered, noncanonical_in_use, other,
  problems}`. `registry` is the vault-relative path or `null` when the vault
  has none; `tags` lists each registered tag (`name, description, aliases,
  status, merged_into, count`); `unregistered` the tags in use under a
  registered facet that the registry doesn't name; `noncanonical_in_use` the
  aliases and deprecated tags notes still carry, with their `canonical` form;
  `other` how many tags in use sit outside every facet (a consumer's own
  namespaces); `problems` what is wrong with the file. `--resolve` answers
  `{registry, resolved: {tag: canonical}}`. `new` and `capture` write
  canonical tags (case-insensitive; aliases and deprecated tags resolved). Gate on
  `"tags" in status --json → data.capabilities`.
- **Operations log** (#200 §5, capability `ops-log`): one JSONL file per run and
  per session under the vault's gitignored `.claudron/` —
  `runs/<run_id>/ops.jsonl` and `sessions/<session_id>/ops.jsonl` — local and
  never synced. Every line carries `v` (1), `ts`, `kind`, `session_id`,
  `run_id`, `emitter` (`claudron`) and `event_id`, then the kind's fields.
  A run logs `write` (`verb`, `path`) for each committed write,
  `write.uncommitted` when the commit failed (W108), `write.refused` and
  `write.routed` (dedup) for what it asked for that didn't land, and
  `run.reverted`. A session's hooks log `recall.served` (the `trusted`,
  `drafts` and `unverified` paths the brief showed, after its budget) and
  `sync.push` (`ok`, `detail`). Empty recalls record empty path lists.
  Suppressing a duplicate skips the corresponding `recall.served` event.
  Logging is best-effort and never fails the
  write it logs; an id that isn't a safe directory name isn't logged, and
  nothing is logged in a git vault whose `.gitignore` lacks `.claudron/` (sync
  would otherwise commit the logs; `doctor --fix` adds the rule). Each of
  `runs/` and `sessions/` keeps the 200 logs most recently appended to; pruning
  removes only a log and the directory it leaves empty. Gate on
  `"ops-log" in status --json → data.capabilities`.
- **Runs** (#200 §4): `capture`, `capture --update` and `amend` take
  `--run-id ID` (or a `run_id` key on stdin). The write is committed at once,
  like any write (§Write guarantees), and its commit message ends
  `Claudron-Run: ID`. An ID is 1–64 letters, digits, `.`, `_` or `-`, starting
  with a letter or digit; a bad one, or `--run-id` with `--no-commit`, exits 2
  before anything is written.
  - `revert-run ID` reverts **every** commit carrying the trailer that isn't
    reverted yet, newest first, as **one** commit
    (`revert-run(<actor>): ID`, with a `This reverts commit <sha>.` line per
    commit). If any of them conflicts with later edits, **none** is reverted:
    exit 1, tree and index as they were. A run with no commits, a wedged tree,
    or a plain-directory vault also exits 1. Reverting twice → `unchanged`.
  - `--json` `data` is `{run_id, action, commits, revert, reason}`, `action` ∈
    `{reverted, unchanged}`.
  - Gate on `"runs" in status --json → data.capabilities`.
- `capture` / `capture --update` — the write door (shared engine with a future
  MCP `claudron_write`). The `--json` `data` payload is the typed write result:
  `{action, path, reason, written}`.
  - **`action` ∈ `{created, updated, suggest_update, suggest_supersede, rejected}`**;
    `written` is `true` only for `created`/`updated`.
  - **`written`/`action` — not the exit code — is the "a note landed" signal.**
    Dedup *routes, never hard-rejects*: a near-duplicate returns
    `suggest_update`/`suggest_supersede` with **exit 0** and **`ok:true`** having
    written nothing (the human/agent is asked to `--update` or `--force`). A
    consumer that treats exit 0 / `ok:true` as "captured" silently drops the
    finding — branch on `written`. `rejected` (validation failure) is the only
    write outcome that exits 1. (This `written` signal is specific to
    dedup-routed `capture`; the authoring door `new` always writes-or-errors —
    exit 0 means the note landed — so it carries no `written` field.)
  - **`duplicate_of`, on a forced create only.** With `--force` the duplicate
    check still runs, and the note is written whatever it finds. When it finds a
    live note, `data.duplicate_of` is that note's vault-relative path, the form
    `--update` takes (the first found, when several match). The key is absent
    otherwise, and from an engine predating it. `reason` says what matched, on a
    suggestion and on such a create: the same title, file name or text, or that
    your title is one of its aliases. `reason` is prose for a person; the fields
    are what a program reads.
  - **The forced note links that note.** It gets a `related` link to it, added
    to any the caller gave, by that note's file name or else its title,
    whichever resolves to it once both notes exist. When neither does (a project
    note wins a name it shares with a shared one, say), or a link would not read
    back as the name, no link is written and `duplicate_of` alone says which
    note it was. Nor is one added when a `related` link the caller gave already
    leads to that note.
    A person note is linked only from another person note.
  - **A dated addendum keeps the note's original source.** `capture --update PATH`
    takes its text from `--body`, or as JSON with `--stdin`. Combining it with
    `--source-url` or `--source-type` exits 2 before editing the note. When the
    individual arguments parse, `--json` reports the incompatible combination
    with `ok: false`, an error with code `request`, `data.action: "rejected"`,
    `data.written: false` and guidance in `data.reason`. Capture a separate note
    for a new source or use `amend --stdin` to attach evidence to a fact.
  - **An addendum on stdin.** `capture --update PATH --stdin` reads one JSON
    object in UTF-8: `body`, a text that is not blank, and if needed
    `asserted_by` (`user`, `agent` or `tool`) and `run_id`, each of which counts
    before its flag. Any other field describes a whole note. Such a field, a
    missing or unusable value, JSON that cannot be read, or `--body` beside
    `--stdin` exits 2 before editing the note. Every exit 2 of this form names
    the fields it takes and is reported under `--json` as above. The addendum,
    the commit and the answer are those of `--body`. Gate on
    `"update-stdin" in status --json → data.capabilities`; an engine without it
    exits 2 and writes nothing.
  - **New notes carry provenance in frontmatter.** `--source-url URL`
    and `--source-type {url,file,inline,session}` (equally, the `source_url` /
    `source_type` keys of the `--stdin` JSON) write the SCHEMA.md optional
    fields of the same names. Both are omitted from the note when unset.
    `source_type` accepts only SCHEMA.md's vocabulary **on both spellings** —
    the flag and the `--stdin` key alike; anything else is a usage error
    (exit 2). **A consumer must not fold provenance into a body
    line** — a `Source:` line can displace the note's summary.
    Recall uses the first line of text in the last `## Addendum — YYYY-MM-DD`
    that has one. It skips blank lines, headings, fenced code and Markdown
    dividers (three or more of the same `-`, `*` or `_` marker, optionally
    spaced apart). The next dated addendum or `## History`
    ends it. File order decides even when dates repeat. Without a qualifying addendum
    it uses the first substantive body line as before. A summary is at most
    140 characters: a longer line is cut after its last whole word that fits
    and ends in `…`, and one word longer than that is cut inside it, marked
    the same.
  - **`tags` takes one grammar on both spellings.** The `--tags` flag and the
    `tags` key of the `--stdin` JSON normalize identically: a string is
    comma-separated (split, whitespace-stripped, empty segments dropped); a
    JSON array is taken element-wise. A bare scalar is one tag — never a
    character sequence.
  - **Programmatic writers MUST pass content via `--stdin` JSON, never `--body`
    string interpolation.** Note bodies are free text (quotes, newlines,
    `$(...)`, backticks); building a `--body "…"` shell argument truncates the
    note or executes substitutions in the caller's shell before `claudron` runs.
    `--stdin` carries arbitrary content safely.
- `contract [--json]` — **the machine-readable contract**, for a consumer to keep a copy of and
  check its own mirrors against in its own CI, with no engine installed (a rendered copy with a
  drift gate). Needs no vault. `data` is `{contract_version, capabilities, types, type_dirs,
  statuses, homes, relations, maturity, source_types, trust_classes, person_dir}`. `capabilities` is
  `claudron.CAPABILITIES` (§Capability probe); the rest is SCHEMA.md's: `type_dirs` maps each type to
  its folder, relative to a shared tier (`person`'s is relative to `_personal/`, see `person_dir`;
  a memory home adds one `<kind>/` level); `statuses` maps each type to `{canonical, terminal,
  legacy, default}`, where `legacy` maps an accepted alias to W102's suggestion (a canonical status,
  or a hint such as `use maturity: draft`); and `homes` maps each memory home to its sections, in
  order. The payload carries no engine version, so a consumer's
  copy changes when the contract does, not on every release. `contract_version` (now `1`) changes
  only when the payload's shape does (a key removed, renamed or retyped); a new key or a new value
  in a list is additive. Without `--json` it prints the same payload, unwrapped. Probe with the
  command itself, which needs no vault: an engine without it exits 2 (an unknown verb). With a
  vault at hand, `"contract" in status --json → data.capabilities` says the same.
- `init --adopt` — additionally backfills missing `updated` from file mtime
  (the one sanctioned mutation, at adoption time only). A note that cannot be
  read is left as it is.

### Review worklist

`claudron review [--json]` scans the vault's note tiers and the hub's
`CONVENTIONS.md`. It skips the personal tier, person notes, paths through
symlinks, root-level stray Markdown, and fleet composition and runtime trees
outside their knowledge tiers. It performs no Git operations and leaves the
vault and index alone.

Gate on `"review-worklist" in data.capabilities` from `status --json` or
`contract --json`. `data.items` is an array of
`{path, tier, title, reasons}` in vault-relative path order. `title` is null
where it cannot be obtained. `reasons` uses these values.

| Reason | Meaning |
| --- | --- |
| `conflict_markers` | The file contains unresolved Git conflict markers. |
| `unreadable` | The file cannot be read as UTF-8. |
| `invalid_frontmatter` | The note has no frontmatter mapping, the mapping cannot be parsed, or it contains a collection-valued status or invalid expiry. |
| `expired` | An explicit expiry date is before the current local date. |
| `stale` | The note explicitly declares stale status. |
| `missing_successor` | The note is superseded and lacks a usable successor reference. |

Age-based counts remain available through `status`. Exit **1** with one
`R001` error per item, **0** for an empty worklist, or **3** when the vault
cannot resolve. Plain text findings go to stderr. The worklist includes
metadata and reasons. Use `validate` for full schema diagnostics.

### Snapshot recall

```sh
claudron recall --vault /path/to/vault --project api --at HEAD \
  --as-of 2026-11-30 --json --compare-to HEAD~1
```

Gate on `"recall-snapshot" in data.capabilities` from `status --json` or
`contract --json`. The mode requires explicit `--vault` at the exact
Git root, `--project`, an eligibility date in `YYYY-MM-DD` form, and `--json`.
It takes the usual optional `--query` and a positive `--limit`. The revision
selects the committed files and the effective date selects the expiry rules
applied to them. Project membership and pooled relevance follow live recall.
Snapshot recall omits personal data and reads the selected revision's regular
note blobs and structural markers. Working-tree files, symlinks, gitlinks,
and dot-prefixed paths other than the vault and system markers do not supply
snapshot content. Live recall can include hidden Markdown inside note tiers.

`data` has two keys. `snapshot` is a receipt and `comparison` is null or
`{baseline, changed}`. Both receipts use the same inputs and renderer.
`changed` compares rendered bytes. Two different commits can produce the same
brief, even when an underlying note changed.

Each receipt contains `schema_version` (currently 1) and `renderer_version`
(currently 11), `engine_version`, full Git `commit`, `project`, `as_of`, `limit`,
`query_sha256` (null without an explicit query), `brief_bytes`,
`brief_sha256`, and ordered `sources`. Each source is `{path, blob, role}`
with a vault-relative path, full blob ID, and one of `conventions`,
`conventions-unreviewed`, `reviewed`, and `unverified`. These identify the
rows the engine actually rendered after budgeting. Hints and rollup counts
have no source row. The digest covers renderer output before the CLI adds a
newline. Line endings are LF and text is encoded in UTF-8, with original
non-UTF-8 filename bytes preserved on filesystems that support them.

The command is offline and leaves the specified repository unchanged. It
requires a committed vault-format 1–5 identity and hub, available Git objects,
and UTF-8 content in the selected files. For a portable render the snapshot
rejects case or Unicode-normalization path collisions, noncanonical spellings
of reserved roots and knowledge tier directories, YAML aliases, YAML
collection nesting beyond 32, and invalid Unicode or shapes in metadata.
A top-level `_unindexed/` folder, in any
casing, is left out before the path count and the name checks. Each snapshot admits at most 20,000
tree paths, 2 MiB per selected file, and 32 MiB of selected content, within
the command's 30-second Git deadline. Usage errors and unknown revisions
exit **2**. Unavailable repositories or objects, unsupported formats, and
materialization or budget failures exit **3**. Errors use stderr and emit no
partial receipt. Git may report an unresolvable bare object ID as an unknown
revision. Retain the inputs you need to repeat the command, including
the query itself. Paths and fingerprints can reveal information about the
source vault. A receipt records the engine's rendering, while native agent
delivery and use are observed at their own interfaces.
