# Claudron Vault Structure — v1

**Status: ratified · the vault's directory, tenancy, and consumption contract —
the directory sibling of `SCHEMA.md` (P1 of Claudfather/Claudron#33).**

A **vault** is one git repository holding a single tenant's knowledge — the
operator's own ventures, personal and fleet alike. This document is normative for
**tenancy** (who owns which directory), **scope** (what belongs in which tier),
**consumption** (how agents reach it), and **promotion** (how knowledge rises),
and draws the full tenant tree. `SCHEMA.md` is normative for note frontmatter and
the note-filing taxonomy *within* each tier, and draws the knowledge tiers from
that side.

**Authority.** This document is the **sole** SSOT for the vault's directory
shape — `SCHEMA.md` (above) keeps only the note-filing layout and points here.
The two trees' note-tier structure is parity-guarded (`TestDocParity` in
`claudron/tests/test_schema.py`, tied to `schema.py`'s `TYPE_DIRS`); changes to
this contract after ratification require approval (`PROJECT_MISSION.md`,
"Requires approval").

## Start here

If you are a human opening a vault for the first time:

- **Vault-wide knowledge** — anything true across your whole operation — lives
  in `_shared/`. That is the hub; start there.
- **Personal per-repo notes** about a codebase you work on live in
  `projects/<repo>/`.
- **A fleet's own knowledge** lives under that fleet's `<fleet>/shared/`.
- To **drop a note by hand**, add a markdown file with frontmatter (see
  `SCHEMA.md`) to the right tier's `knowledge/`, `decisions/`, `runbooks/`, or
  `planning/` subdir — or let a bot file it with `claudron capture`.

## Directory contract

```
<vault>/                       # one Git repository per tenant
  _shared/                     # vault-wide knowledge hub. "shared/" is also accepted.
    CONVENTIONS.md             #   reviewed standing facts (<=120 tokens, see SCHEMA.md)
    knowledge/                 #   note-filing directories (see SCHEMA.md)
    decisions/
    runbooks/
    planning/
      active/  completed/      #   human filing split
    entity/  concept/  project/  practice/   # the memory homes (SCHEMA.md §Memory homes), one level per kind
  _personal/                   # the operator's personal tier (#200 §2): not shared across fleets
    person/                    #   person notes live only here; reviewed person/me.md can appear in operator briefs
  projects/<repo>/             # the operator's personal, per-repo notes (roadmap D4)
  <fleet>/                     # a root-level fleet overlay marked by fleet.yaml
    fleet.yaml                 #   fleet config. Claudlobby writes it; Claudron never parses it.
    .env  .gitignore           #   fleet secrets (ignored) and fleet-local ignore rules (trackable)
    library/  voices/          #   Claudlobby overlay content
    shared/                    #   this fleet's knowledge, using the shared taxonomy
      knowledge/  decisions/  runbooks/  planning/{active,completed}/
    runtime/                   #   generated bot dirs — gitignored within the vault
  <system>/                    # optional system container
    .claudron-system           #   marks this directory as a system
    shared/                    #   system-wide notes
    <fleet>/                   #   one level of nested fleet overlays
      fleet.yaml               #     fleet marker and config
      shared/                  #     fleet notes
  _packs/<name>/               # reserved for packs (E6)
  _unindexed/                  # imported material: Git keeps it; not indexed, searched or linted
  .claudron-vault              # the vault identity file, committed
  .claudron/                   # Claudron's derived index — gitignored, disposable, never hand-edited
  .gitignore                   # vault-root ignores (see below; claudron init writes this)
```

The tree is normative. Beyond what its comments state:

- **One git repository per tenant vault** — self-contained. A second tenant (an
  employer's systems, another person's data) is a **separate vault**, never a
  directory inside this one.
- **`.claudron-vault` is the vault's identity** (#183). A committed YAML
  dotfile at the vault root:

  ```yaml
  claudron: 5      # the vault format — an int; `claudron doctor` migrates it forward
  name: <vault>    # the vault's name (its directory name when created)
  hub: _shared     # the hub directory: `_shared`, or legacy `shared`
  ```

  **Walk-up detection binds only a directory carrying this file** — a bare
  `_shared/` or `shared/` no longer binds on its own, so a stray `~/shared`
  cannot make `$HOME` a vault, and `$HOME` binds only if it carries the file. A
  fleet overlay or a `.claudron-system` container never binds, file or not. An
  **explicit** address (`--vault`, `CLAUDRON_VAULT_PATH`) can also open the
  addressed directory as a legacy root if it has a hub and lacks the identity
  file. Otherwise resolution walks up from the addressed path looking for an
  identity root. Legacy recognition applies to the starting directory only.
  The file holds identity and format. `init` writes it and `claudron doctor
  --fix` adds it to an older vault through migration `m001`. The hub is
  `_shared/` or legacy `shared/`.
- **Fleets are discovered structurally.** A root child with `fleet.yaml` is
  a flat overlay. A root child with `.claudron-system` is a system container.
  Its immediate children with `fleet.yaml` are nested overlays. Fleet lookup
  uses bare names across both layouts. Use globally unique fleet names. A flat
  overlay wins over a nested overlay of the same name. Use Claudlobby for new
  composition. `claudron fleet add` remains a legacy scaffold.
- **Bridge file.** A `.claudron` *file* (distinct from the `.claudron/` index
  *dir*) may sit at a consumer's root: `claudron plug` writes it there (and
  `claudron config` reads it) to point the consumer's checkout at the vault — a
  resolution artifact, not vault structure (see Consumption).
- **Secrets never commit.** The vault-root `.gitignore`'s `.env` line ignores a
  `.env` at any depth — both each fleet's `<fleet>/.env` (also covered by the
  fleet's own `.gitignore`) and an optional vault-root `.env` for vault-wide
  per-machine secrets. `fleet add` scaffolds each fleet's `.env`+`.gitignore`;
  `init` writes (or, on `--adopt`, augments) the vault-root `.gitignore`; a
  root `.env` is the operator's to create. The credential names are ignored
  too, at any depth: `.env.*`, `.netrc`, `_netrc`, `.git-credentials`,
  `credentials`, `.npmrc`, `.pypirc`, `secrets.*`, key files and keystores
  (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.keystore`, `id_rsa`,
  `id_dsa`, `id_ecdsa`, `id_ed25519`) and credential JSON
  (`*credential*.json`, `client_secret*.json`, `service-account*.json`). A
  note called `secrets.md` and a folder of notes called `credentials` stay
  trackable. Nothing the engine commits takes a file with such a
  name, however it was staged, and `sync` does not push a commit that adds or
  changes one.
- **`sync` can commit eligible Git index entries from any staging source.**
  This includes door writes staged for later and eligible paths staged by a
  person or another process. Ordinary unstaged changes remain on disk and are
  reported as `left_behind`, except for the committed directory opt-in below.
  If sync's commit fails, it reports `commit_error` and leaves eligible paths
  staged for retry. The staged allowlist covers notes (`*.md`) and vault files
  (`.gitignore`, `.gitkeep`, `.claudron-vault`, `fleet.yaml`, `TAGS.yaml`).
  Sync unstages and reports entries outside the allowlist and credential paths.
- **A vault can opt directories in.** `paths:` in the hub's `SYNC.yaml`
  (`_shared/SYNC.yaml`) lists vault-relative directories whose notes (`*.md`)
  `sync` commits even when they were written around the door, in a commit of
  their own (`vault sync: N opted-in file(s)`). Nothing is opted in by default.
  The file is read from the last commit, so an uncommitted edit cannot widen it,
  and a person commits it with git: `sync` never does. The opt-in never carries
  an instruction file (`CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`,
  `AGENTS.override.md`, `AGENT.md`, `GEMINI.md`, `QWEN.md`, `CONVENTIONS.md`, in
  any case, or anything under a dot directory such as `.claude/`), a
  credential-named file, a symbolic link (a tracked link that is deleted travels
  as a deletion), or a note that is reviewed (`maturity` verified or canonical)
  on disk or in its last commit, so a reviewed note, and any change to one,
  is excluded from this opt-in. Manually staged changes use the Git index
  route above. A note it cannot read (on disk or in its last commit) stays on disk, left behind, and `sync` reports it. A listed
  directory that git cannot list (a NUL in its path) opts nothing in: `sync`
  reports it, and the notes of the other directories still
  travel. A `SYNC.yaml`
  that is not a list of directories inside the vault opts nothing in, and
  `sync` says so: each listed path names one directory by its path, so one
  that is the vault itself (`.`, `./.`), holds `*`, `?` or `[`, or starts with
  `:` is refused. An opted-in commit that does not take is named with git's
  message (`commit_error`), and its notes stay on disk, left behind. The
  opt-in reads each changed note under the listed directories before its one
  commit, so a SessionEnd hook that reaches its agent CLI's time cap (three
  seconds in all for Codex) during a first run over a large directory commits
  none of those notes and does not push: they stay on disk, left behind, for a
  later sync. Run the first sync after listing a large directory from the CLI
  (`claudron sync`); later runs read only the notes changed since.
- **Notes are files in the vault itself.** Search, recall and its briefs, the
  graph, whole-vault `validate` and `doctor` read regular files below the vault
  root and follow no symbolic link there, as `review`, `capture` and `amend`
  already do. A linked note is left out, and so is everything in a linked hub,
  tier, project, team or other folder. A linked `CONVENTIONS.md`, `me.md` or
  `TAGS.yaml` counts as absent. `doctor` counts the links that keep something out
  and names the first (`D011`). The vault itself can still be chosen through a
  link, and `claudron validate PATH` still checks what you point it at.
- **The vault-root `.gitignore` keeps machine droppings out of history** (#182,
  F9) when files are committed by hand: `**/runtime/` (any depth, a nested
  fleet's `runtime/` too), `**/data/events/fleet-*.jsonl`,
  `**/data/.last-tool-call`, `**/data/.idle`, `*.bak`, `.env`, `.claudron/`,
  and the credential names above. `fleet.yaml`, `library/`, `voices/`,
  `missions/` and `shared/` stay trackable and browsable. `claudron doctor
  --fix` appends any missing rule (migrations `m002`, `m004`) without touching
  existing lines. An ignore rule never untracks a file already committed;
  `doctor` names those (`D008`) for a human to `git rm --cached`.

This tree is the full tenant vault; `SCHEMA.md` §Vault directory taxonomy draws
the same knowledge tiers from the note-filing side. The Claudlobby-injected
config (`fleet.yaml`, `library/`, `voices/`, `runtime/`) is this document's.

## Reserved names

The top-level names **`_shared`, `shared`, `projects`, `_packs`, `_personal`, and `_unindexed`** are
vault-internal: a fleet may not take any of them (a fleet named `projects` would
collide with the personal tier; `_packs` is the E6 pack container, reserved
ahead of packs landing; `_personal` holds the operator's person notes;
`_unindexed` holds imported material, below). These are the user-facing subset of `SKIP_DIRS`
(`claudron/vault.py`) — the names a human could collide with; `SKIP_DIRS` also
reserves infrastructure names (`.git` and friends). Read `SKIP_DIRS` for the full
set: it is the single source, and enforcement (P2) derives the reserved subset
from it — never a hand-copied second list. `fleet add` refuses every reserved
name in any casing.

## Imported material — `_unindexed/`

`_unindexed/`, at the top of the vault, is for material you want to keep but not
use as knowledge: old notes of other tools, exports, archives. A note that search
or a brief should answer from belongs in a tier instead.

- Claudron does not index, search or brief from the folder (`recall --at`
  included), and `capture` does not compare a new note with what is in it. A
  whole-vault `validate` and `doctor`'s note checks skip it.
- The name is reserved at the top of the vault, and for a fleet inside a system
  folder, which would be left out. A folder of that name inside a tier, such as
  `_shared/knowledge/_unindexed/`, is an ordinary folder.
- On a file system that ignores case, `_Unindexed/` is the same folder. `recall
  --at` leaves it out in that casing and every other, on every file system.
- A `[[link]]` from a note to one in the folder reads as broken.
- `claudron validate PATH` still checks a file or folder inside it when you point
  it there.
- Files copied in by hand stay untracked until you commit them with git: `sync`
  leaves them behind and says so. If you only stage them, `sync` commits the
  notes (`*.md`) and vault files among them and unstages the rest.
- A `paths:` entry for the folder in `_shared/SYNC.yaml` makes `sync` commit its
  new, changed and deleted notes (`*.md`) only, with the opt-in's exceptions
  above (a reviewed note among them).
- The vault's ignore rules apply here too, so git does not take a file they
  match (`*.bak`, `.env` and the credential names among them).
- `doctor` still reports git state for it: uncommitted files make the git health
  `dirty`, and tracked files that the ignore rules match are named.
- A file in the folder with unresolved merge markers is not named by `status` or
  by the conflict scan after a pull: `git status` shows it while the merge is
  unresolved, `doctor`'s git check reports the repository's state without naming
  the file, and a `sync` whose own integration conflicts on it still names it.
  Markers that were committed are named only by `claudron validate PATH`.

## Content contract — the knowledge tiers

What *kind* of knowledge belongs where:

| Tier | Where | Holds |
|---|---|---|
| bot memory | a bot's private `memory/` | a single bot's private, unshared working state |
| project | `projects/<repo>/` | the operator's personal, per-repo notes |
| fleet | `<fleet>/shared/` or `<system>/<fleet>/shared/` | knowledge scoped to one fleet's mission |
| system | `<system>/shared/` | knowledge scoped to one marked system |
| vault-wide | `_shared/` | knowledge true across the whole tenant (cross-fleet) |
| personal | `_personal/` | the operator's `person` notes (SCHEMA.md §Memory homes). `subjects` and `resolve` can see indexed entries. Reviewed `person/me.md` can appear in operator briefs. The about-me note goes into the brief only for the person who wrote it, by git's account of who added the file; where git can't say, or doesn't answer in time, the note stays. Set `BOT_NAME` for bot sessions and use deployment access controls for filesystem isolation |

- **Location declares the intended scope.** The engine derives tiers from
  the directory. Deployments manage access separately.
- **The shared note taxonomy applies across shared tiers** —
  `knowledge/decisions/runbooks/planning` mean the same thing everywhere
  (`SCHEMA.md`).
- **Knowledge rises, never sideways** — a finding is promoted up when it earns
  broader visibility (see Promotion); it is never copied between fleets.

### `projects/<repo>/` — the operator's outside view of a repo

`projects/<repo>/` holds what the vault (operator + fleet) knows about a codebase
that does **not belong in that repo's own `documentation/`**. Repo-authoritative
records — architecture, ADRs, specs, design decisions — travel *with the code* on
the repo plane (`<repo>/documentation/`), versioned alongside it. The vault's
project tier is the **outside view**: the cross-repo, operational, and provenance
knowledge a repo would never self-document —

- operational gotchas ("flaky on Sundays — upstream cron"), cross-repo workflow
  ("deploy after `narrative`"), how the repo fits the operator's wider world;
- durable **residue** promoted from point-in-time work — an audit finding or a
  review tidbit that outlives its artifact (§Promotion).

Two tests place a note:

- **vs `_shared/`** — *would this still hold if this repo didn't exist?*
  **Yes → `_shared/`** (project-independent). **No → `projects/<repo>/`.**
- **vs the repo's own `documentation/`** — *is the repo speaking about itself, or
  is this the operator/fleet's take on it?* **Repo's own → repo plane. Outside
  view → `projects/<repo>/`.**

At creation the directory is scaffolded with a `CLAUDE.md` carrying this guidance,
so any agent filing here meets the boundary in-context.

## Consumption contract

- **Navigate for config, query for knowledge.** An agent reads *configuration*
  (its `fleet.yaml`, its overlay files) by walking the filesystem. It reaches
  *knowledge* by asking Claudron — `claudron recall` / `lookup` — never by opening
  tier files by hand.
- **Never hardcode the `_shared/` path.** Consumers reach the hub through
  Claudron's resolution (`Vault.shared`), not a literal path — which is what keeps
  the hub's name cheap to change.
- **Tier A** indexes shared taxonomy directories, projects, fleet shared
  directories, system shared directories, the personal tier, and eligible
  unrecognized root directories (`other:`). Lookup excludes the personal
  tier and person notes. Indexed lookup pools candidates across projects and
  fleets, with tier precedence used after trust and match score.
- **Tier B** scans shared taxonomy directories, a recognized project when
  specified or all projects otherwise, the specified fleet's shared directory
  when recognized, and eligible unrecognized root directories. System shared
  directories and the personal tier are outside fallback scope. Fleet
  `library/`, `voices/`, and `runtime/` are outside both search tiers.
- **Recall pools indexed knowledge within the tenant.** The project named for
  recall also gets a direct project-membership lookup. Directory placement
  guides retrieval. Use separate vaults for tenant isolation and deployment
  access controls for filesystem permissions.

Two mechanisms resolve a vault; the contract governs both:

- **(a) Composition-time** — Claudlobby's `_resolve_vault_fleet` reads the
  `.claudron` bridge file at its root and, when the `[vault]` extra is installed,
  calls `claudron.vault.detect()` → `vault.fleets[fleet]`; its caller then falls
  back to a plain `local/<fleet>/` overlay when no vault resolves.
- **(b) Bot-runtime** — the composed `CLAUDRON_VAULT_PATH` env var (emitted by
  Claudlobby's `composer.py`) points a running bot's **Claudron CLI** at the
  vault. The full precedence order, the canonical name, and the migration
  record live in **documentation/specs/CLI_CONTRACT.md §Environment** — the one normative
  statement of the vault address; do not restate it here or downstream. The CLI
  is the fleet-consumption door and is **vendor-neutral**: any agent that can
  run a subprocess and parse `--json` consumes the vault through it
  (documentation/guides/INTEGRATION.md), with no plugin required. Door *policy* — including
  whether a second door is ever built — is decision C
  (`documentation/decisions/001-decision-c-mcp-demand-gated.md`).

## Promotion

Knowledge rises on the ladder E5 designs (`05_lifecycle.md`):

```
bot memory/  ->  <fleet>/shared/  ->  _shared/  ->  pack (E6)
```

Scope promotion is manual. Use `claudron capture --fleet <name>` to file
at a fleet tier, or move the reviewed file with `git mv` when it earns
broader scope. `claudron promote` changes the note's maturity and records
review provenance in place. The pack step remains demand-gated.

## Related

- **`SCHEMA.md`** — note frontmatter, types, status/maturity, and the note-filing
  taxonomy within each tier.
- **`documentation/planning/claudron-roadmap_2026-07-07/05_lifecycle.md`** — the E5
  promotion mechanism.
- **Claudfather/Claudlobby #509** — the consumption epic: how Claudlobby conforms
  to this contract.
