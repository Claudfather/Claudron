# Claudron

Portable Markdown knowledge engine for people and agents. Vaults are directories of markdown files with YAML frontmatter, searched via a two-tier strategy (frontmatter index + full-text fallback).

## Ecosystem boundary

Claudron is the stack's **knowledge system**: it owns the durable-knowledge substrate
(markdown + git, forever), every operation on it, and **every contract by which anything consumes
it** — the CLI ABI, the vault-address contract, the write protocol, the session-loop protocol.
Agent behavior is clauDNA's; fleet composition and policy are Claudlobby's. The local rules:

- **Contracts have one owner: this repo.** `SCHEMA.md`, `VAULT-STRUCTURE.md`, `documentation/specs/`
  and `documentation/guides/INTEGRATION.md` are normative; siblings conform (pointer, or rendered
  copy with a drift gate) and PR here to change them. See `documentation/specs/CLAUDE.md`.
- **The engine never knows a consumer by name.** No sniffing sibling install trees or tree shapes;
  consumers declare themselves via the contract (env, bridge file). If a change needs
  "is clauDNA/Claudlobby present?", it needs a declared setting instead.
- **Referential only.** The schema has no `skill` type. W103 warns on skill-shaped
  `knowledge` and `runbook` notes. Executable agent procedures belong in clauDNA.
- **Legacy fleet scaffolding.** Keep the existing `claudron fleet add` interface for
  compatibility. Claudlobby owns new fleet composition.
- **Placement test** (one line): does it operate on knowledge or promise how knowledge is
  consumed? → here. Steers an agent → clauDNA; wires a fleet → Claudlobby. Full algorithm:
  `documentation/decisions/005-claudfather-boundary-separation.md` §10.3.

## Working on this repo

```bash
python -m pip install -e '.[dev]'
python -m pytest
```

## Package structure

```
claudron/
  __init__.py     # Public API: detect, lookup, resolve_wikilinks
  cli.py          # CLI entry point, argparse subcommands
  vault.py        # Vault detection, scaffolding, status, tenancy
  knowledge.py    # Search engine: Tier A (index) + Tier B (full-text)
  engine.py       # The write engine: compose, validate, dedup — one path in
  schema.py       # Frontmatter SSOT enforcement (parity-tested against SCHEMA.md)
  structure.py    # Vault directory-structure validation (VAULT-STRUCTURE.md)
  graph.py        # Wikilink graph: related, links, HTML render
  session.py      # Session loop: recall + the injectable brief
  review.py      # Local lifecycle and note-integrity worklist
  snapshot.py    # Revision-pinned recall evidence from local Git objects
  sync.py         # Git leg: commit, off-tree integrate, push, quarantine
  hooks.py        # Agent CLI lifecycle adapters (fail-open)
  locking.py      # flock + atomic writes (the write-safety floor)
  promote.py      # Maturity promotion (E5)
  doctor.py       # Vault diagnosis + versioned migrations (`doctor [--fix]`)
  amend.py        # Section-targeted writes: the fact-level door harvest files into
  runs.py         # Harvest runs: each write tagged with its run, a run undone in one revert
  subjects.py     # Subjects and resolve: the read pipes harvest places facts with
  tags.py         # The tag registry: one git-tracked file of the tags that exist
  ops.py          # The operations log: what the engine did, per run and per session
  navigation.py   # `INDEX.md` as a derived navigation file
  contract.py     # The machine-readable contract (`claudron contract`)
  tests/
    conftest.py   # Shared fixtures (vault_dir, vault_with_projects, etc.)
    test_*.py     # Per-module tests
```

## Key concepts

- **Vault** -- directory carrying the `.claudron-vault` identity file, with a `_shared/` (or `shared/`) hub. Detection walks up from the working directory or explicit starting path to an identity root. An explicitly addressed legacy root with a hub can open without an identity so `claudron doctor --fix` can migrate it.
- **Tier A** -- `.claudron/index.json` frontmatter cache. Cheap title/tag matching.
- **Tier B** -- full-text body scan. Fallback when index misses.
- **Fleet overlay** -- `<fleet-name>/shared/`, either at the vault root or under a marked system container. See [Vault structure](VAULT-STRUCTURE.md).

## Conventions

- CLI commands follow the pattern: resolve vault via `_resolve_vault(args)`, then operate; the CLI surface contract (exit codes, `--json` envelope, stdout/stderr) is `documentation/specs/CLI_CONTRACT.md`.
- Note frontmatter is governed by `SCHEMA.md` (the ratified SSOT — types, per-type status vocabularies, required/optional fields). Don't enumerate fields here; point there.
- Tests use temporary vaults and local Git fixtures. Keep tests independent of live vaults and network services.
- Single dependency: PyYAML. Keep it minimal.
