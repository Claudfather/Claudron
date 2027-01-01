# Claudron Note Schema — v1

**Status: ratified with 0.2.0 · SSOT for the Claudfather ecosystem.**
claudlobby's `library/resources/frontmatter-schema.md` and clauDNA's
`skills/_shared/output-guide.md` point here for frontmatter; changes to this
document after 0.2.0 require approval (PROJECT_MISSION.md, "Requires
approval"). Sibling schema changes must PR Claudron first.

A **note** is a markdown file with YAML frontmatter in a Claudron vault.
This document is normative for: note types, frontmatter fields, status and
maturity vocabularies, wikilink resolution, the per-tier note-filing layout
(the vault's directory *shape* and tenancy are `VAULT-STRUCTURE.md`'s),
validation error codes, and the `pack.yaml` v0 reservation. The tables in
§Status vocabulary and §Error catalog are **machine-checked** against
`claudron/schema.py` by a doc-parity test — edits here and there move
together.

## The two axes

Claudron separates *what state a note's content is in* from *how much you
should trust it* (roadmap decision D11):

- **`status`** — the **activity axis**. Per-type vocabulary below. Describes
  the note's lifecycle as a document: is it current, superseded, done?
- **`maturity`** — the **trust axis**. `draft | verified | canonical`,
  uniform across types, optional. Describes curation: bot-written notes
  enter as `draft`; humans promote (`claudron promote`, E5). Absent means
  *unrated* — ranking treats it as neutral, between `draft` and `verified`.

A note can be `maturity: canonical` and `status: superseded` at the same
time. It was the trusted answer, and something newer replaced it. Default
lookup and automatic recall exclude superseded notes.
Use `lookup --include-archived` to search them explicitly. Use the
`superseded_by` wikilink to point readers to a successor.

The axes never share live vocabulary in newly authored notes: **trust-
draftness is always `maturity: draft`, never `status: draft`** — except for
the four types where `draft` is a *native activity state* (decision, plan,
audit, review: a drafted decision is genuinely pre-ratification activity).
For `knowledge` and `runbook` types, `status: draft` is accepted only as a
legacy alias (W102) and rejected by strict validation (E006).

### Reads: maturity × origin

Read paths decide what to show from maturity and **where the content came
from** (#200 §1). An unreviewed note its author wrote is useful at once (a
bot's plan, a person's capture); one fetched from the web or distilled from a
session transcript can carry someone else's instructions. Each note has one
read class:

| Class | Which notes |
|---|---|
| `trusted` | `maturity` verified or canonical; or, authored, absent (unrated) |
| `draft` | `maturity: draft`, authored: any `source_type` but `url` and `session`, or none |
| `external` | `source_type` `url` or `session`, unless `maturity` is verified or canonical |

`maturity` and `source_type` are read the same however they are cased or
spaced: `Draft`, `draft ` and `DRAFT` are one value. Unknown and malformed
maturities count as unrated and never establish review. Promoting a note
to verified or canonical makes it trusted whatever its origin. Promoting to
the current rung leaves the note and its review stamps unchanged.

**Reviewed** means `maturity: verified` or `canonical`. Reviewed notes can
supply automatic context. Eligible unreviewed notes, including authored
unrated notes, appear in the unverified list. A reviewed
`CONVENTIONS.md` can supply its body in the brief. An unreviewed
`CONVENTIONS.md` supplies only a review hint. The operator's `person/me.md`
must also be reviewed to appear.

Changing a reviewed note through `capture --update` or `amend` requires a
user assertion. `capture --update` uses `--asserted-by user`. A fact
amendment uses `evidence.asserted_by: user` and an alias amendment uses
`asserted_by: user`.

See the [CLI contract](documentation/specs/CLI_CONTRACT.md) for lookup and recall
behavior. Harvested drafts written before `source_type: session` existed carry
the tag `origin:session-harvest` instead. For those drafts, `claudron doctor
--fix` sets a missing, blank or legacy `inline` source to `session` (m003,
or m005 for vaults already at format 3 or 4). Other sources and maturity
stay intact. A source overwritten by an earlier migration cannot be inferred
from the tag.

### Facts

A note body can carry machine-filed **facts** (`claudron amend`, #200 §4),
each a bullet in a `##` section with a stable id and its evidence nested
under it:

```markdown
## Behavior & gotchas

- The deploy freezes on Fridays. <!-- fact:3f2a91c0d4e1 -->
  - evidence: session:abc:3 · 2026-10-02 · asserted by user
```

- **The id** is the first 12 hex of the SHA-256 of the fact's text,
  lowercased with whitespace collapsed, so the same fact is the same fact.
  The comment is invisible when the note renders.
- **Evidence** lines are `  - evidence: <ref> · <date>[ · asserted by <who>]`.
  A ref and a fact are one line and never contain `<!--`, `-->` (or, for a
  ref, `·`).
- **`## History`** holds superseded facts, as
  `- <old text> — superseded <date> by fact:<new id> <!-- superseded:<old id> -->`.
  A fact there is not live.

People may edit or delete these lines like any other text; the engine reads
only the lines that keep the shape.

## Note types

Eleven types: the six memory homes (§Memory homes; `decision` is one of them), `knowledge` and `runbook` (kept, no migration), and the document axis — `plan`, `audit`, `review`. Procedural content — skills, slash commands, agent-executable
how-tos — is **out of scope by design**: it belongs in clauDNA
([Project mission](PROJECT_MISSION.md)).
There is deliberately no `skill` type, and `validate` warns (W103) on
skill-shaped `knowledge` and `runbook` notes. A runbook is referential operational knowledge (*what we
know about operating X*); a skill is an executable procedure (*how an agent
does X*). When in doubt: if an agent is meant to *execute* it, it's clauDNA's.

| type | Purpose |
|---|---|
| `knowledge` | Findings, learnings, gotchas, domain facts |
| `decision` | Architecture/process decisions (ADR-style) |
| `runbook` | Operational reference: how a system behaves, recovery facts |
| `plan` | Work plans, roadmaps, specs |
| `audit` | Point-in-time assessment outputs |
| `review` | Review outputs (code, plan, design) |

### Non-note files

Not every `.md` file in a vault is a note. **Structural files carry no
frontmatter and are skipped by every note walk — index, search, *and*
validation:** `README.md`, `INDEX.md` (navigation), and `CLAUDE.md` (Claude Code
directory guidance, e.g. `projects/CLAUDE.md`). They are never indexed, ranked,
or error-flagged as broken notes. `CONVENTIONS.md` is a near-cousin — skipped by
index/search and budget-checked by validation because recall reads it directly. The skip set is `schema.NON_NOTE_FILES` (plus `CONVENTIONS.md`), closed for
the 0.x line.

**`INDEX.md` is additionally a GENERATED file** (engine 0.5.0, `claudron index
--navigation`, [#155](https://github.com/Claudfather/Claudron/issues/155)). Being
skipped by the note walk says only that the engine does not *read* it as a note;
from 0.5.0 the engine also *writes* it, deriving each directory's file from the
index rather than from the file's previous text. Every generated file opens with
`<!-- generated by claudron index --navigation; do not hand-edit -->`, and a file
carrying that header is not a human's to edit — the next regeneration replaces
its derived section. This is what removes `INDEX.md` from the set of
hand-appended files: six of the nine merge conflicts in the 2026-09-21 vault
repair were `INDEX.md`, and a derived artifact is regenerated, never merged.

A regeneration is **not** a blanket overwrite. An entry already in the file that
the index does not know about is split on whether its **target exists**:
preserved verbatim under a marked section if it does (it is somebody's
hand-written knowledge), dropped if it does not (it is dangling and navigates
nowhere). A third outcome applies to a FIELD rather than an entry: where the
index knows the entry but the note carries no `description:`, the description
already in the file is **carried** rather than dropped — the note's frontmatter
wins whenever it has one, and hand-written prose is never deleted merely because
the frontmatter is silent. All three outcomes are reported on every run.
`README.md` and `CLAUDE.md` remain prose and are never generated.

## Frontmatter fields

**Universal — required:** `title` (string), `type` (enum above), `status`
(per-type vocabulary below; absent is tolerated in lenient validation and
treated as the type default), `created` (ISO date `YYYY-MM-DD`).

**Universal — required for agent-written notes:** `owner` (the writing
bot/agent identity; provenance). Human authors may omit it. The write paths
(`claudron new`, `capture`) always populate it.

**Universal — recommended:** `updated` (ISO date; `init --adopt` backfills
from file mtime), `tags` (list of strings).

**Optional:**

| Field | Type | Meaning |
|---|---|---|
| `aliases` | list | Alternate titles for search and wikilink resolution |
| `maturity` | `draft \| verified \| canonical` | Trust axis (see above) |
| `confidence` | `stated \| high \| medium \| speculation` | Author's confidence in the content (recommended for agent writes; may become required once the write chokepoint enforces it for free) |
| `expires` | ISO date | Dates before the effective day exclude the note from default lookup and automatic recall and qualify it for the review worklist. The file is retained |
| `source_url` | string | Provenance / dedup key for ingested content |
| `source_type` | `url \| file \| inline \| session` | How the content arrived; `session` is text distilled from a session transcript. `url` and `session` drafts are withheld from default reads (§Reads) |
| `slug` | string | Explicit slug override; defaults to the kebab-case filename stem |
| `last_verified` | ISO date | Last human/agent verification of the content |
| `supersedes` | wikilink | This note replaces that one |
| `superseded_by` | wikilink | The successor; terminal pointer — set it instead of deleting |
| `schema_version` | int | Stamped by write paths at creation (`1`); survives index rebuilds |
| `promoted_by` / `promoted_at` | string / ISO date | Actor and local date stamped by `promote` when maturity changes |
| `links` / `repos` | list | clauDNA house-style carry-overs; indexed, not interpreted |

Unknown fields are preserved and ignored (forward compatibility); `validate`
does not flag them.

## Status vocabulary (per type)

Canonical values are what writers emit. Accepted legacy aliases exist so the
installed base (claudlobby fleets, clauDNA publish output) validates without
edits — they warn (W102) with the mapping suggestion, and write paths never
emit them.

<!-- doc-parity: STATUS_TABLE -->
| type | canonical | terminal | accepted legacy → mapping |
|---|---|---|---|
| knowledge | `current`, `stale`, `superseded`, `archived` | `superseded`, `archived` | `active` → `current`; `draft` → use `maturity: draft` |
| decision | `draft`, `ratified`, `superseded`, `archived` | `ratified`, `superseded`, `archived` | — |
| runbook | `current`, `stale`, `superseded`, `archived` | `superseded`, `archived` | `active` → `current`; `draft` → use `maturity: draft` |
| plan | `draft`, `active`, `completed`, `superseded`, `archived` | `completed`, `superseded`, `archived` | — |
| audit | `draft`, `completed`, `archived` | `completed`, `archived` | — |
| review | `draft`, `completed`, `archived` | `completed`, `archived` | — |
| entity | `current`, `stale`, `superseded`, `archived` | `superseded`, `archived` | `active` → `current`; `draft` → use `maturity: draft` |
| concept | `current`, `stale`, `superseded`, `archived` | `superseded`, `archived` | `active` → `current`; `draft` → use `maturity: draft` |
| person | `current`, `archived` | `archived` | — |
| project | `current`, `stale`, `superseded`, `archived` | `superseded`, `archived` | `active` → `current`; `draft` → use `maturity: draft` |
| practice | `current`, `stale`, `superseded`, `archived` | `superseded`, `archived` | `active` → `current`; `draft` → use `maturity: draft` |

Notes on the vocabulary:

- The knowledge/runbook enums are claudlobby's (`current|stale|superseded`)
  **plus `archived`** — a deliberate superset addition across all types, not
  verbatim adoption.
- `stale` qualifies a note for the local `review` worklist. Age-based TTL findings appear in `status`.
- By default, lookup and automatic recall exclude `superseded`, `archived`,
  and `completed` notes. `ratified` decisions remain searchable and are
  exempt from age-based staleness checks. `lookup --include-expired`
  includes notes past their explicit expiry.
- Type default when `status` is absent: `current` for knowledge/runbook,
  `draft` for decision/plan/audit/review.

## Wikilinks

`[[Target]]` or `[[Target|display label]]`. Written by authors at write time
— never inferred by machinery (PROJECT_MISSION.md non-goal: no LLM at index
time).

**Resolution order** (case-insensitive at every step):
1. exact `title` match
2. exact `aliases` entry
3. slug (explicit `slug` field, else kebab-case filename stem)

Ambiguity — two notes resolve for the same target — goes to the
higher-priority tier (`project > fleet > shared > pack > system > other`).
`validate` warns (W104) on cross-tier title/alias collisions.

**Unresolved links are valid.** They mark wanted-but-unwritten notes and are
reported by `claudron links`, never errored. Literal `[[` inside code
fences or inline code is not a wikilink.

**Relation fields link too.** `claudron related`, `links` and `graph` count a
name in a relation field (`part_of`, `instance_of`, `depends_on`, `owned_by`,
`supersedes`, `related`) as a link, resolved as a wikilink is. A `[[name]]`
that no note has is a wanted note; a plain word that no note has
(`owned_by: [Ops]`) is only a word. To a person note, and from one, only
`[[name]]` counts, as in the text.

## Vault directory taxonomy

`VAULT-STRUCTURE.md` is the SSOT for the vault's directory *shape* and tenancy;
this section draws only the note-filing view — where each note *type* lives
within that shape.

```
<vault>/
  _shared/                  # cross-cutting tier ("shared/" also accepted)
    CONVENTIONS.md          # reviewed standing facts (≤120 tokens)
    knowledge/
    decisions/
    runbooks/
    planning/
      active/
      completed/
    entity/<kind>/          # the memory homes (#200 §2): one level per kind
    concept/<kind>/
    project/<kind>/
    practice/<kind>/
  _personal/                # the operator's personal tier
    person/                 #   reviewed person/me.md can appear in operator briefs
  projects/<repo>/          # per-repo tier
  <fleet>/                  # fleet overlay (marked by fleet.yaml)
    shared/{knowledge,decisions,runbooks,planning/{active,completed}}
  <system>/                 # optional marked system (see VAULT-STRUCTURE.md)
    shared/                 # system knowledge
    <fleet>/shared/         # nested fleet knowledge
  _packs/<name>/            # reserved for packs (E6)
  _unindexed/               # imported material: not indexed, searched or linted
  .claudron/                # derived index
```

`planning/` is walked as one tier (`shared/planning`); the `status` field —
not the subdirectory — is the machine-readable activity state. The
`active`/`completed` split is a human-facing filing convention (adopted from
claudlobby/clauDNA). Vault-level planning became a walked content tier in E1,
deliberately reversing issue #4.

Recall reads the hub's **CONVENTIONS.md** directly. A nonempty reviewed body
is eligible for the brief and has a **120-token** section budget. W105 warns
above 160 tokens. A token here is the engine's proxy, `schema.count_tokens`: the
text's UTF-8 bytes over 2.5, rounded up, so 120 tokens is 300 bytes of body
and 160 is 400.

**Tenancy, scope, consumption, and promotion** are specified in
`VAULT-STRUCTURE.md`, this section's directory sibling.

## Validation

`claudron validate [PATH]` checks the detected vault, a supplied subtree,
or a supplied file. It is read-only by default. Use `doctor --fix` for
supported repairs and migrations. `validate --fix` applies legacy
structural fixes to the whole vault.

Two validation tiers:

- **Lenient** (default): the adoption posture. Pre-existing content warns;
  only structural breakage errors (E001/E002/E004).
- **Strict** (`--strict`): the authoring contract for new notes. In-place
  edits such as `capture --update` and `amend` use lenient validation for
  existing notes.

Findings are stable structs — the machine carrier of this catalog:

```json
{"code": "E003", "severity": "error", "path": "…", "field": "status",
 "line": 4, "message": "…"}
```

`--json` output uses the standard envelope with these objects in
`errors` and `warnings` and counts in `data.errors` and `data.warnings`.
Warnings do not affect the exit code (warnings → 0, errors → 1).

### Error catalog — closed for the 0.x line

Additions are minor-version events recorded in this file's changelog.

<!-- doc-parity: ERROR_CATALOG -->
| Code | Condition | Lenient | Strict |
|---|---|---|---|
| E001 | missing required field (`title`/`type`/`created`; `status`/`owner` strict-only) | error (title/type/created) | error |
| E002 | unknown `type` | error | error |
| E003 | status outside the type's canonical+legacy set | → W106 | error |
| E004 | unparseable YAML frontmatter, or a note that cannot be read | error | error |
| E005 | malformed date (`created`/`updated`/`expires`/`last_verified`) | → W107 | error |
| E006 | trust-draftness on `status` for knowledge/runbook | → W102 | error |
| E007 | missing `owner` on agent-written note | n/a | error |
| W101 | missing `updated` | warning | error |
| W102 | accepted legacy status value (mapping suggested) | warning | error |
| W103 | skill-shaped note (referential boundary) | warning | warning |
| W104 | duplicate title / alias collision across tiers | warning | warning |
| W105 | CONVENTIONS.md over token budget | warning | warning |
| W106 | status outside vocabulary (lenient form of E003) | warning | n/a |
| W107 | malformed date (lenient form of E005) | warning | n/a |
| W108 | note written but not committed by the write door (non-git vault is silent; a wedged tree or a failed `git add`/`commit` warns) | warning | warning |
| W109 | a `person` note outside `_personal/person/`, or another type inside it (§Memory homes) | warning | warning |

Date semantics: YAML already parses valid ISO dates into date objects —
those pass. Strings must satisfy `date.fromisoformat`. Anything else
(including YAML ints and near-dates like `2026-13-45`) is E005/W107; no
input crashes the validator.

The skill-shape heuristic (W103) is deliberately narrow: frontmatter
containing `allowed-tools`, `argument-hint`, or `user-invocable`, or a
Markdown body heading starting with `Usage` or `Invocation`, on a
`knowledge` or `runbook` note.
Imperative steps alone never trigger it — runbooks are supposed to contain
those.

## Memory homes

A note has two axes ([#200](https://github.com/Claudfather/Claudron/issues/200) §2). The **memory axis**
is what it is *about*: six homes, each with its own time semantics and
sections. The **document axis** (`plan`, `audit`, `review`) is what form it
takes, unchanged. Every home is a type.

| home | kind examples | time semantics | sections |
|---|---|---|---|
| `entity` | system, dataset, vendor, api, repo, org | true until it changes; contradictions supersede | Summary · Facts · Behavior & gotchas · Operating it · History · Open questions |
| `concept` | pattern, term, method | refined slowly | Definition · Why it matters · Examples · Related |
| `person` | colleague, contact | reinforced over time | Role · Preferences · Working style · Notes |
| `project` | — | latest-wins, with history | Goal · Status · Current state · Timeline · Open threads · Decisions |
| `decision` | architecture, process, business | immutable; superseded, never rewritten | Context · Decision · Rationale · Alternatives · Supersedes |
| `practice` | convention, operational norm | reinforced over time | When · What · Why · Exceptions |

- **Additive.** `knowledge` and `runbook` stay valid and nothing migrates;
  new writers file what they held under `entity`/`concept` and `practice`.
- **`kind`** (optional, open, a string) narrows a home, `decision` included,
  and only a home. In a shared tier a home files one folder level per kind
  (`_shared/entity/api/<slug>.md`, `_shared/decisions/architecture/…`), never
  deeper: paths are stable addresses; a kind matches by its slug.
  `claudron new` scaffolds the home's sections.
- **Relations, not directories.** A sub-concept names its parent; the
  relation set is closed: `part_of`, `instance_of`, `depends_on`,
  `owned_by`, `supersedes`, `related` — each a frontmatter list of
  wikilinks, indexed. The generated `INDEX.md` nests a note under the note it
  is `part_of` (within one directory).
- **`person` has additional placement and content rules.** File person notes
  in `_personal/person/`. W109 flags a person note elsewhere or another type
  in that directory. `capture` requires a user assertion when creating or
  updating a person note, as does `amend` when editing by type or path.
  `new` writes an empty skeleton. The index keeps person notes for discovery
  through `subjects`. Lookup and ordinary recall selection omit them.
  A reviewed note typed `person` at `_personal/person/me.md` can appear in
  the operator's brief under **About me**. The renderer budgets that section
  separately, quotes each line, and renders its headings as bold labels.
  Recall omits the section in snapshot mode or when `BOT_NAME` is set, and says in
  its place that the note is left out when git names somebody else as the one
  who added the file.
  Set `BOT_NAME` for bot sessions. Writers are responsible for avoiding
  evaluative claims about a person.
- A vault extends kinds freely (they are open); extending homes waits for
  `pack.yaml` v1 (§pack.yaml). A new home is justified only by different
  time semantics, sections or policy; otherwise it is a kind.

## Tags and the tag registry

`tags` is an open list: a note may carry any tag. A vault MAY keep a
**registry** at `_shared/TAGS.yaml` (a YAML file, so no note walk reads it)
naming the canonical tags ([#200](https://github.com/Claudfather/Claudron/issues/200) §3):

```yaml
version: 1
facets: [domain, tech, repo, fleet, team]   # closed set; a vault may list fewer
tags:
  tech:python:
    description: The Python language and its tooling
    aliases: [lang:python, py]
    status: active                          # active | proposed | deprecated
  tech:py2:
    status: deprecated
    merged_into: tech:python
```

- A registered tag is `facet:value` with a facet from the closed set; its
  value is open. Tags and aliases are case-insensitive: a tag resolves to the
  registry's spelling, and an alias never takes over a registered tag.
- An alias, or a `deprecated` tag along `merged_into`, resolves to its
  **canonical** tag (`merged_into` on a tag that isn't deprecated is reported
  and ignored). The write doors (`new`, `capture`) store canonical tags, so an
  alias never lands as written. Quote alias values YAML would read as
  something else (`yes`, `no`, `1`).
- Usage counts are derived from the index, never stored in the registry.
- Subjects have no stored enum: a subject exists because its note does.
- A malformed registry is reported by `claudron tags`, never fatal: what can
  be read is used.

## pack.yaml v0 (reserved)

Packs (E6) are curated vault subsets published as git repos. v0 reserves the
file and four fields; E6 extends to v1 (that extension is the mission's
approval gate for `pack.yaml`):

```yaml
name: claudfather-patterns
version: 0.1.0
description: Curated patterns from the Claudfather fleet
license: Apache-2.0
```

## Versioning

`schema_version: 1`. This schema follows the additive rule: v1.x changes may
add types, fields, codes, or legacy aliases; they may not remove or re-type
any of them. Non-additive changes bump the major version and require the
mission approval gate plus a migration note here.

### Changelog

- **v1 (2026-07-07, ships with 0.2.0):** initial ratified schema. Unifies
  Claudron CLAUDE.md, claudlobby `frontmatter-schema.md`, and clauDNA
  `output-guide.md` vocabularies; introduces the `status`/`maturity` axis
  split (D11), the closed error catalog, wikilink resolution rules, the
  `planning/` tier (reverses #4), and the referential-only boundary (M13).

### Open questions (expected to change; not defects)

- Does `confidence` graduate to required-for-agents once E3's chokepoint
  makes enforcement free? (Field evidence F6 is single-source; deliberately
  SHOULD for now.)
- Do per-claim provenance conventions (recency markers, verbatim source
  URLs in bodies) graduate from SHOULD to linted MUST? (Same trigger.)
- Does `maturity` gain a `contested` value if fleet-scale curation surfaces
  genuine disputes? (Graphify's learning overlay suggests it might; wait for
  evidence.)
