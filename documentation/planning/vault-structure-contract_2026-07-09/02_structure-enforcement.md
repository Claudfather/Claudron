---
title: "P2 — Structure enforcement in validate/init (audit-only + --fix)"
type: plan
status: completed
owner: chris
tags: [plan, vault, structure, validate, cli, claudron]
created: 2026-07-09
updated: 2026-10-25
---

# P2 — Structure enforcement in `validate` / `init`

**Status: complete.** The structure lens and opt-in repair shipped in [#38](https://github.com/Claudfather/Claudron/pull/38). Current implementation is in `claudron/structure.py` and `claudron/doctor.py`; `validate --fix` delegates to the doctor repair path. For the current interface and limits, see the [CLI contract](../../specs/CLI_CONTRACT.md) and [VAULT-STRUCTURE.md](../../../VAULT-STRUCTURE.md).

The [original plan at the audit baseline](https://github.com/Claudfather/Claudron/blob/f312a9fee981f5059811a19ff19ed3cef9192885/documentation/planning/vault-structure-contract_2026-07-09/02_structure-enforcement.md) retains the original design, proposed checks, test plan and unchecked checklist. This summary does not certify every historical acceptance criterion or imply that the original repair design is the current one.
