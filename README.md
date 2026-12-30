# Claudron

Claudron files and retrieves durable reference knowledge for people and agents. A vault holds Markdown notes, YAML frontmatter, and wikilinks in a tenant-owned Git repository. Clone the repository to recover its committed knowledge and history. The CLI handles search, capture, review, and session recall.

## Install

Install from a local clone with Python 3.10 or later. Git is used for history and sync.

```bash
python -m pip install .
```

For development, use `python -m pip install -e '.[dev]'` and run `python -m pytest`.

For a reproducible released install, pin a [GitHub tag](https://github.com/Claudfather/Claudron/tags).

```bash
python -m pip install 'git+https://github.com/Claudfather/Claudron.git@v0.13.0'
```

Starting with `v0.12.0`, `claudron contract --json` reports
the `review-worklist` and `recall-snapshot` capabilities.

## Quick start

Run this from the directory where you want the vault and an example consumer checkout.

```bash
claudron init my-vault
(
  cd my-vault
  claudron new knowledge "Auth Patterns Across Services" --tags auth,jwt
  claudron validate
  claudron status
  claudron lookup "auth patterns"
)

mkdir consumer-root
claudron plug ./my-vault --root ./consumer-root
claudron config --root ./consumer-root
```

Use `claudron init ./existing-docs --adopt` for an existing docs directory. Adoption backfills missing `updated` fields from file modification times.
Use `claudron sync --check` for bounded, offline Git health. `status` reports
vault inventory and capabilities and can refresh the index.

## Search and review

`lookup` starts with a rebuildable frontmatter index, then scans note bodies when the best indexed match scores below the search threshold. The fallback has its own tier scope. See [Vault structure](VAULT-STRUCTURE.md#consumption-contract).

`recall` assembles a session brief from reviewed vault conventions and eligible notes. Reviewed notes can provide context, while unreviewed matches appear as a list for follow-up. Automatic selection uses the same status and expiry exclusions as default lookup. To retrieve historical notes explicitly, use `lookup --include-archived` or `lookup --include-expired`.

`claudron review --json` lists local review issues such as expired or stale notes, superseded notes missing a successor reference, and unreadable or conflicted files. It emits issue metadata, exits 1 when the worklist contains items, and leaves the vault and Git unchanged. Use `promote` to change a note's maturity when review is complete.

To compare recall evidence from two committed revisions, use an existing vault with at least two commits. Pass the repository root, project, and effective date explicitly.

```bash
claudron recall --vault ./my-vault --at HEAD --compare-to HEAD~1 \
  --project my-repo --as-of 2026-11-30 --json
```

Snapshot recall returns a brief digest and the committed sources represented in the rendered brief. It uses local Git objects, omits personal notes, and leaves the live vault unchanged. Keep receipts local if their paths or fingerprints are sensitive.

## Runtime integration

Any agent that can run a subprocess and parse JSON can consume the vault via the CLI. Use `claudron contract --json` to inspect capabilities and [the integration guide](documentation/guides/INTEGRATION.md) to wire retrieval and capture into an agent.

Claudron ships lifecycle adapters for Claude Code and Codex. To configure Claude Code on a machine with the vault installed:

```bash
claudron --vault ./my-vault hooks install
claudron --vault ./my-vault hooks install --write
```

The first command prints the configuration. The second merges it into the selected settings file. For Codex, add `--agent-cli codex` and complete Codex's own native hook trust flow. Adapter availability, configuration, and native execution are separate checks.

At session start the adapter attempts a fast-forward pull before rendering recall. After compaction, supported adapters can prompt capture of durable findings. At session end the adapter attempts a push. For multi-host use, configure a tenant-approved Git remote and install the adapter against each clone separately. A timed-out or failed push can leave work local for a later push or scheduled/manual sync. See the [session loop contract](documentation/specs/CLI_CONTRACT.md) for runtime events and time budgets.

## CLI commands

| Command | Purpose |
|---------|---------|
| `init` | Scaffold a vault, bootstrap a personal vault, or adopt an existing directory |
| `status`, `validate`, `doctor` | Inspect the vault inventory, validate notes, or diagnose and explicitly repair or migrate the vault |
| `new`, `capture`, `amend` | Scaffold a note, record knowledge, or change individual facts or aliases |
| `review`, `promote` | List review issues or change note maturity |
| `lookup`, `recall` | Search notes, render session context, or obtain committed recall evidence |
| `related`, `links`, `graph` | Explore the wikilink graph |
| `page` | Print one project's decisions as a page of Markdown: `claudron page --project <name>` |
| `subjects`, `resolve`, `tags` | Discover indexed subjects and tags or resolve a note reference. `subjects --since 30d` lists the notes created lately, newest first |
| `index` | Rebuild the frontmatter cache or generate navigation |
| `sync`, `revert-run` | Reconcile vault Git changes or revert a recorded harvest run |
| `hook`, `hooks install` | Dispatch runtime lifecycle events or configure the adapter |
| `plug`, `unplug`, `config` | Manage or inspect the consumer checkout's vault bridge |
| `fleet list`, `fleet add` | Inspect overlays or write the legacy scaffold. Use Claudlobby for new fleet composition |
| `contract`, `version` | Inspect the machine-readable contract or print the engine version |

See the [CLI contract](documentation/specs/CLI_CONTRACT.md) for arguments, output, and exit codes. The [schema](SCHEMA.md) defines note types, fields, and lifecycle. The [vault structure](VAULT-STRUCTURE.md) defines storage, tenancy, and scope.

## License

Licensed under the [Apache License, Version 2.0](LICENSE). See [NOTICE](NOTICE) for the copyright notice that travels with it.
