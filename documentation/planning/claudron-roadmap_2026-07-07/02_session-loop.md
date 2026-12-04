---
title: "E2 — Session loop v0: the SD card"
type: plan
status: completed
owner: chris
tags: [epic, hooks, session, claudron]
created: 2026-07-07
updated: 2026-10-25
---

# E2 — Session loop v0: the SD card

**Status: complete.** E2 shipped in 0.2.0; [issue #16](https://github.com/Claudfather/Claudron/issues/16) is closed. Recall, capture, sync/hooks and personal initialization landed in [#25](https://github.com/Claudfather/Claudron/pull/25), [#26](https://github.com/Claudfather/Claudron/pull/26), [#27](https://github.com/Claudfather/Claudron/pull/27) and [#28](https://github.com/Claudfather/Claudron/pull/28).

For current behavior use the [CLI contract](../../specs/CLI_CONTRACT.md), [session-loop contract](../../specs/CLI_CONTRACT.md#session-loop-protocol) and `claudron/session.py` / `claudron/hooks.py`; the initial 0.2.0 proposal is not the current protocol. Later runtime-neutral evidence is retained in the [session-loop record](../../archive/2026-10-16-runtime-neutral-session-loop.md).

The [original plan at the audit baseline](https://github.com/Claudfather/Claudron/blob/f312a9fee981f5059811a19ff19ed3cef9192885/documentation/planning/claudron-roadmap_2026-07-07/02_session-loop.md) retains its detailed design, test plan and unchecked acceptance checklist. This summary does not certify every historical acceptance criterion or native acceptance.
