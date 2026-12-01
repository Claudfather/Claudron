# Project Mission — Claudron

## North Star

A person or team can replace every agent, machine, and orchestration system and still recover what they learned, why they trusted it, and how they corrected it.

A tenant owns its vault as Markdown files with YAML frontmatter and wikilinks. Git carries committed history between hosts and gives operators a record of corrections. People can inspect the files in an ordinary editor. Claudron provides the operations and contracts for filing, finding, reviewing, and recalling that knowledge. The JSON frontmatter index is a rebuildable cache. Full-text fallback and explicit wikilinks complement it.

## Ownership and design

- Claudron owns the vault format, its operations, and the [contracts for consumers](documentation/specs/CONTRACT_REGISTER.md). The [CLI contract](documentation/specs/CLI_CONTRACT.md) supports any agent that can run a subprocess. The [MCP decision](documentation/decisions/001-decision-c-mcp-demand-gated.md) records the evidence required to add another interface.
- The vault holds reference knowledge. clauDNA owns executable agent procedures, Claudlobby owns fleet composition and access policy, and Claudosseum owns evaluation of skill candidates. The [ecosystem boundary decision](documentation/decisions/005-claudfather-boundary-separation.md) records how those responsibilities fit together.
- Trust comes from explicit review. Claudron preserves provenance, keeps superseded material recoverable, and applies lifecycle rules when selecting automatic context. See the [schema](SCHEMA.md) and [vault structure](VAULT-STRUCTURE.md).
- Tenants control their vault, its Git remotes, and who can access them. Cross-tenant exchange through curated packs is demand-gated on a real recipient and sharing use case, with approval of content and destination. Hosted storage and a central pack registry are outside the current product direction.

## Evidence of progress

- A cold clone can recover reviewed knowledge and render reproducible recall evidence for the same commit, project, date, and renderer.
- A reviewed correction travels through Git to another clone and changes what that clone can recall. Measure time from review to correct reuse with cited evidence. History still identifies the earlier content and the correction.
- Review worklists show concrete lifecycle and integrity issues. Follow their resolution and the progression of drafts into reviewed notes.
- Track adoption beyond the maintainer, recurring retrieval in independent deployments, and index rebuild and query latency as vaults grow. Measure native hook injection and use separately from engine output and Git delivery.

## In bounds for autonomous work

Standing permissions cover:

- Bug fixes in the indexer and CLI
- Documentation including the reference vault
- Test additions and coverage improvements
- Indexer performance improvements, including incremental rebuild and query latency
- New CLI helper commands for read-only diagnostics and vault validation
- Graph traversal and search ranking improvements that preserve the API
- Additional notes in the reference vault

## Requires approval

- Changes to the note schema after v0.1 shipped
- Changes to the ratified vault directory-structure contract in [VAULT-STRUCTURE.md](VAULT-STRUCTURE.md)
- Changes to the `pack.yaml` format
- New required frontmatter fields on existing note types
- Adding a hosted dependency to the default installation
- Additions or signature changes to the MCP tool surface
- Federation work or any cross-tenant query capability
- Replacing the derived JSON index with a different storage backend, including the deferred SQLite mirror (E4, #18)
