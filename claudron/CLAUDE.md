# claudron/ — placement guidance

The engine package. Module map lives in the root CLAUDE.md; this file is the boundary at the
seam — what belongs where inside the package, and what must never land here.

**Engine vs CLI vs hooks:**

- **Engine modules** (`engine`, `knowledge`, `schema`, `structure`, `vault`, `graph`, `session`,
  `sync`, `locking`, `promote`, `doctor`, `amend`, `runs`, `subjects`, `tags`, `ops`, `navigation`,
  `contract`, `review`, `snapshot`) never print — stdout/stderr belong to `cli.py` per
  `documentation/specs/CLI_CONTRACT.md` (§Channels is load-bearing: hooks inject stdout verbatim).
- **Programmatic content writes use the guarded write engine.** `capture` and `amend` share the
  guarded edit path. `new` is the operator scaffold and supports an explicit overwrite.
- **`hooks.py` holds the selected agent CLI adapters** of the session-loop contract: fail-open (exit 0,
  nothing on stdout, log to `.claudron/hooks.log`), budget-bounded, and **never consumer-naming** —
  deferral/claiming is declared config per the contract, not a sniff of a sibling's install tree.
- **`cli.py` maps engine results to the contract** (exit codes, `--json` envelope) and owns all
  argument parsing.

**What must never land here:**

- Consumer names or tree-shapes (no "is clauDNA installed?", no Claudlobby directory walks) —
  consumers declare themselves via contract env/config.
- Fleet configuration parsing belongs to Claudlobby. The engine uses `fleet.yaml` as a discovery
  marker. The legacy `fleet add` CLI writes a compatibility scaffold.
- Skill/procedure content or delivery — clauDNA's.
- A new dependency — PyYAML-only is a ratified identity.

**Placement test** (one line): a contract change (exit code, envelope, env name, hook event)
touches `documentation/specs/` or `documentation/guides/INTEGRATION.md` + the parity test in the
same commit; engine logic that doesn't change a promise stays inside the module that owns the
concern. Full algorithm: `documentation/decisions/005-claudfather-boundary-separation.md` §10.3.
