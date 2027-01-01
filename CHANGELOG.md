# Changelog

## Unreleased

## [0.14.0] - 2027-01-01

### Upgrading

- The vault format moves from 4 to 5 (#298). Until `claudron doctor --fix` has run once, `claudron doctor` exits 1 with a `D001` error, also where nothing else needs changing, so a script or health check that runs `doctor` fails until then. `doctor --fix` records the new format in `.claudron-vault` and, in a Git vault, commits it. No note's text changes. Drafts that an earlier session harvest saved without a source, or with `inline`, also get `source_type: session` in their header; `lookup` then lists them only with `--include-external`. An older Claudron still reads the vault, and its `doctor` warns that the format is newer. Its `recall --at` refuses commits in the new format, so update Claudron wherever you use that.
- For an explicit question, `recall` now checks whether a note's title and summary answer it, so a question that 0.13.0 answered can get no answer (#309, #310, #313). One line after the brief can then name a reviewed shared note whose title fits (#315), and `lookup` finds it as before.
- Snapshot receipts now use renderer version 11 with the same receipt schema. Compare digests from the same renderer or regenerate baselines for addenda, stale notes, exact names and explicit questions.
- Consumers that need reviewed guidance should use `recall`'s `notes` or check `maturity` on `lookup` results. An authored draft or unrated note named exactly can now precede a reviewed hit below the recall floor.
- Notes reached through a symbolic link inside the vault leave search and briefs (#289): a linked note, and every note in a linked hub, tier, project, team or other folder. A linked `CONVENTIONS.md`, `me.md` or `TAGS.yaml` counts as absent. To look before you update, run `find -H VAULT -type l -not -path '*/runtime/*' -not -path '*/.git/*'` with the path of your vault. To keep such a note, put the file itself in the vault. Afterwards `doctor` counts the links that keep something out and names the first (`D011`). A vault chosen through a link works as before.
- `capture --update` now exits 2 if given `--source-url` or `--source-type`, or `--stdin` beside `--body` (#55). Earlier versions could append the body while silently discarding those inputs. Addenda keep the note’s original source. Capture a separate note for a new source or use `amend --stdin` for a fact with its own evidence.

### Added

- When a question makes `recall` hold back a reviewed shared note although its title fits, one line after the brief now names it, for example `Held back, perhaps it fits: "Opening hours over the holidays".` The line has at most three titles and shows how to look one up. Which notes `recall` gives as answers doesn't change. JSON lists the named ones as `held_back`. Gate on `recall-held-back`.
- `lookup --choices` lists current, reviewed matches in shared and explicitly named tiers. Raise `--limit` to see more. Repeat the query with `--select PATH` to preview one source and its latest summary. Gate on `lookup-choices`.
- `claudron page --project <name>` prints one project's decisions as a page of Markdown: each with its title and date, and with what was decided and why as far as the note says. The replaced ones stand under a heading of their own, each with the title of what replaced it where the notes tell which one on the page that was. Archived decisions, and unreviewed ones from a session or a web page, are left out, and the last line says how many notes were left out and why. It reads only that project's notes and writes no file. `--since` and `--json` work as on other reads. Capability: `page`.
- `subjects --since` lists the notes created in a window, newest first, each with its created date: `--since 30d`, or a date such as `--since 2026-12-01`. `subjects --type decision --since 30d` lists the decision notes written lately. A decision added to an older note is not in it. It shows only what somebody captured, under the day the note was created. Without `--since`, nothing changes. Gate on `subjects-since`.
- `capture --update PATH --stdin` reads an addendum's text as JSON, `{"body": "…"}`, so a long text no longer has to stand in the command: `claudron capture --update PATH --stdin --json < FILE`. `asserted_by` and `run_id` can stand beside it. Any other field exits 2 with nothing written, and the message names the fields it takes. `--body` works as before. Gate on `update-stdin`.

### Fixed

- Recall can withhold a note about logging a payment before printing a receipt when a question swaps the two objects and asks about logging the receipt before printing the payment.
- For explicit questions with at least three content words, recall can withhold a note that attributes an action to a different subject. For example, “We closed the museum after inspecting the roof” no longer answers “Why was the roof closed during the museum inspection?”
- Recall can now withhold a strong topic match when the question asks about an unsupported detail. For example, a note about who issues access cards no longer answers a question about who prints them. Exact titles, aliases and lookup scores are unchanged.
- Explicit recall questions check whether the reviewed title and current summary support the answer. One clear shared answer can qualify below the usual score floor. `lookup` scores, exact names and automatic project recall are unchanged.
- Exact title and alias searches for authored notes survive weak matches on reviewed notes. Reviewed matches at or above the recall floor still come first. Unreviewed notes stay in the brief’s Unverified list.
- Recall summarizes the last dated capture addendum with text, including same-day corrections (#176). It skips Markdown dividers before the correction. A changed brief reaches resumed sessions once. Reviewed notes marked stale show a warning in place of their guidance.
- Lookup, recall and its briefs, `related`, `links`, `graph`, `subjects`, `status`, whole-vault `validate` and `doctor` read only regular files in the vault itself (#289), as `review`, `capture` and `amend` already do. A row of an older index that leads elsewhere is dropped at the first read. `doctor --fix` and `init --adopt` no longer write into a linked note either.
- A link without a target no longer ends `validate` and `doctor` in an error, and no longer makes every recall refresh the index (#289).
- One note whose header holds a value YAML cannot build, such as `created: 2026-13-45` without quotes, no longer ends lookup, status, capture, subjects and other commands in a traceback, or leaves a session without its brief. The value is read as the words written, so the rest of the note still counts, and `validate` still names a date that cannot be read. A header broken by a hand-written tag, such as `!!int no`, is treated as any other unreadable header.
- More odd values no longer end a command in a traceback: an `expires` with a time of day (it counts by its day), a `status` that is a list or a map, `aliases` that are no list, a number too long to print in a note's header or as the vault's format, a day that does not exist in `_shared/TAGS.yaml`, `_shared/SYNC.yaml` or the vault's identity file, a `CONVENTIONS.md`, `SYNC.yaml` or identity file that is not UTF-8 text, and a note that cannot be read or is not UTF-8 text, which `validate` now names as `E004` while it checks the others. `init --adopt` leaves such a note as it is. `recall` goes on without a `CONVENTIONS.md` that it cannot read and says so (`conventions_unreadable` in `--json`). A title or an alias that YAML reads as a yes or no, a number or a date, such as `Yes` or `2026`, stays the words written. An index built earlier keeps the old reading of an unchanged note until `claudron index --full`. `doctor --fix` no longer writes its format line into an identity file that it cannot read.
- A project folder with a `shared/` directory no longer gets the hint for an older vault, unless a note is in there. With no vault set, the hint appears for a `_shared/` directory as before, and for a `shared/` that holds a Markdown file whose header names a known `type`. A hand-made `shared/` vault without such a note now gets the plain "no vault found" answer; `claudron doctor --vault PATH --fix` still migrates it.
- `sync` no longer stops when only a generated `INDEX.md` conflicts (#278). It builds the file anew and goes on. A list with lines or descriptions written by hand still stops it. `index --navigation` also keeps a line written by hand whose title holds brackets, such as `Guide [v2]`.
- `status`, `graph` and `promote` read a note's `maturity` in any casing and spacing, as lookup and recall already do, so `Verified` counts as `verified` (#298). `graph` shows any word other than `draft`, `verified` and `canonical` as `unrated`, as `status` already does.
- `promote` now refuses a note whose `maturity` is written over several lines: it exits 1 with `E004` and leaves the note unchanged (#298). 0.13.0 reported the promotion and left old words in the header. Write the value on one line first.
- A note about yourself (`_personal/person/me.md`) that is archived, superseded or past its `expires` date no longer stands in the brief (#300).

## [0.13.0] - 2026-12-27

### Upgrading

- Long briefs may contain fewer notes. Compare snapshot digests with the same renderer or regenerate baselines. `recall --at` now reports renderer version 2, still with receipt schema 1. The same commit, project and date can produce a different `brief_sha256`.
- The local search index moves from schema 7 to 10. It rebuilds on first use. Until then, `doctor` or the first `status` may flag the old cache as unreadable. The vault format stays at 4. Check for existing use of the newly reserved top-level `_unindexed/` name before upgrading.
- The Claude SessionEnd settings snippet now requests a 15-second timeout. Existing settings and independently composed hook entries need separate review to pick up that change. A host-wide timeout can still end the hook early.
- Sync and the fast-forward-only hook now update the checkout without running Git’s `post-merge` hook (#276). Review any automation that depends on that hook. Divergent sync needs an executable temporary directory for its replay guard. If a checkout is interrupted and sync reports `claudron-index-pending`, inspect HEAD, the index and `index.lock` in the Git directory before clearing the marker. Until then, `sync --check` reports `unknown`. Pending cherry-picks and reverts also block sync and return `unknown` on the health check.

### Added

- Keep imports and archives in top-level `_unindexed/` (#268). Whole-vault search, recall including snapshots, capture deduplication, validation and doctor’s note checks skip it. Direct `validate PATH` still works. Links into it appear broken. Git tracking and sync rules still apply. Inspect Git directly for conflicts there because the status and post-pull marker scans skip it. A folder with the same name inside a knowledge tier remains searchable. Snapshot recall excludes this top-level folder in every casing on all filesystems. Other reads still follow filesystem case rules. `fleet add` now refuses reserved names in any casing, including `Projects`, and leaves existing fleets untouched (#273).
- Both SessionStart adapters accept `CLAUDRON_RECALL_PROJECT` and `CLAUDRON_RECALL_FLEET` (#267). A project selects its own notes and searches shared notes and the specified fleet. A fleet alone selects its shared notes by membership. Declared scope excludes other projects and fleets. Without either setting, project discovery stops at the vault boundary.
- Held captures explain title, alias, filename and text matches (#269). Only a forced create that finds a live duplicate adds `duplicate_of` to JSON. It contains the first match’s vault-relative path. The forced create still writes. Branch on `written` and `action`. A successful suggestion writes nothing.
- A forced duplicate preserves caller links and adds a `related` link where the older note can be resolved by filename or title after creation (#270). A person note can receive this link only from another person note. The path can still be reported when a reliable link is unavailable. An existing link that resolves to the same target prevents a second link even if spelled differently (#273).

### Fixed

- Sync preserves operator branches, including those named `tmp/integrate-*` (#276). It resolves the authorized branch’s upstream, replays divergent commits in a detached worktree and checks the branch and its original tip under Git locks before updating the live checkout. Push uses the commit checked for outgoing files. A conflict, interruption or operator change may leave a scratch checkout for inspection with `git worktree list`. A retry with unchanged tips reports an existing unresolved conflict without adding another checkout, even if the merge driver configuration changed.
- `related`, `links` and `graph` follow `part_of`, `instance_of`, `depends_on`, `owned_by`, `supersedes` and `related` in note headers (#294). JSON adds `relations` and `in_text` to related notes and graph edges, and `relation` to broken links from a field. Unresolved wikilinks are reported, unmatched plain names are skipped and people require explicit wikilinks. Unquoted wikilinks in header lists now index as names, restoring subject labels and nesting in `INDEX.md`.
- Lookup and recall now rank whole words by how rarely they occur in eligible indexed fields (#272). Exact titles and aliases still match, including short names. Common prose words no longer hide relevant body matches. Explicit queries can search bodies when indexed results fall below 50. Implicit project recall remains index-only.
- Moving a note no longer hides it from indexed lookup and duplicate detection (#274). Refresh checks live paths and file metadata, reparses changed notes and drops deleted entries. `index --full` still reparses the entire vault.
- Brief budgets use UTF-8 bytes divided by 2.5, rounded up (#260). The 900-unit brief fits 2,250 bytes including line breaks and the unverified count. Conventions and the quoted about-me block each budget 300 bytes. W105 warns above 400 bytes for conventions. Long summaries end in an ellipsis at a word boundary where possible. Project notes beyond `recall --limit N` no longer take places in the shared pass.
- Resume and fork suppress an unchanged brief previously emitted for the same vault, adapter and session ID (#265). First, changed and reverted briefs can still appear. Missing receipts or unusable locks favor delivery. Startup, clear and compact request fresh context. Receipts record what the adapter emitted. Host retention can differ.
- SessionStart shares a two-second lock-wait budget across operations and limits each Git call to two seconds (#265). It can skip a contended pull and render locally, using an in-memory index when needed.
- SessionEnd shares a deadline across lock acquisition, Git calls and lock-owner checks (#266). Claude gets ten seconds of sync work. Codex reserves half of its two seconds for cleanup inside the three-second host cap. On POSIX a timeout stops the process group. Pending commits can travel on a later sync. Interrupted opt-in work leaves contents unstaged, and file/directory replacements that risk unintended deletions require explicit staging.

### Documentation

- The integration guide and CLI contract clarify capability checks, reviewed recall, Git health, write results and the remaining `capture --update` body-input limitation. Completed plans now point to archived history (#264).

## [0.12.0] - 2026-11-30

### Added

- `review` reports explicit lifecycle and integrity findings without touching Git or the index. Gate on `review-worklist`.
- `recall --at` returns an offline receipt for the brief rendered from a committed Git revision. It binds rendered source paths to blob IDs and can compare the brief digest against a baseline revision. Gate on `recall-snapshot`.

### Fixed

- Project recall applies lookup's default expiry and status exclusions before assembling the brief. Ratified decisions remain eligible unless explicitly expired.
- Lookup checks the current note's eligibility before accepting an indexed match, including when the index is warm.
- Snapshot replay validates the text recall will parse and reports malformed metadata or noncanonical tier names without tracebacks. Receipts retain their binding to the original Git blobs.
- The root documentation describes current sync staging, trust, vault topology, and integration behavior. The mission now centers on evidence-backed reuse and versioned corrections across runtimes.

## [0.11.1] - 2026-11-22

Upgrading a vault that 0.11.0 has not migrated (vault format 3 or older): `claudron doctor` exits 1, with a `D001` error for each pending migration (`m004`, the credential-name ignore rules, among them), until `claudron doctor --fix` applies them, so a script or health check that runs `doctor` fails until then.

### Fixed
- **`sync` reads git's messages whatever bytes a file's name holds.** Git quotes a file by its name's bytes in its messages: with `core.autocrlf` set, `git add` warns that a note's line ends will change, by its name. `sync` reads what every git call writes on stderr with `os.fsdecode`, a byte that is not UTF-8 as `\udcNN`, so a note under an opted-in directory whose name is not UTF-8 travels as any other; what git writes on stdout without `-z` is read strictly, except a rebase's, a commit's and a revert's, which hold only git's messages and are read as stderr is. The commit-identity check and the default owner read only `git config`'s stdout. Tests: `claudron/tests/test_sync.py`.
- **`sync` does not push a commit that adds a credential-shaped file whose name has whitespace at either end.** A file written from a list with CRLF line ends gets a CR at the end of its name, and a name can carry a space or a tab before or after it; the push path reads each file name without whitespace at either end (a space, a tab, a CR, an LF, a no-break space and the rest), so `id_rsa` with any of them before or after it is refused as `id_rsa` is. The refusal lists the file with each control character in its name written as its escape: a CR as `\r`, a tab as `\t`. Tests: `claudron/tests/test_sync.py`.
- **A control character in a file name prints as its escape.** ESC, CR, LF and the rest of the control characters, and the Unicode line and paragraph separators, are written as `\x1b`, `\r`, `\n` and so on in every line `claudron sync` writes on stderr (`detail`, `commit failed: …`, `left behind: …`, the conflict lines), in a file name and in git's own message alike, so a name cannot move the cursor or start a line of its own; `left_behind` in `--json` holds each name exactly. Each entry of the hook log is one line, a control character in it written as its escape too, and `doctor` lists a tracked file the ignore rules match (D008) the same way. Contract: `documentation/specs/CLI_CONTRACT.md` §sync, §Fail-open. Tests: `claudron/tests/test_sync.py`, `claudron/tests/test_hooks.py`, `claudron/tests/test_doctor.py`.
- **`VAULT-STRUCTURE.md`: a listed directory that git cannot list opts nothing in.** Such a directory (a NUL in its path) holds no file: `sync` reports it, and the notes of the other listed directories still travel.
- **A pulled note whose name is not ASCII is scanned for conflict markers.** The scan after a pull reads what the pull changed with `-z`, where git writes each name as its bytes rather than quoted, so such a note that lands with markers is quarantined like any other. Tests: `claudron/tests/test_sync.py`.
- **`sync` reads every file name git writes, whatever its bytes.** The unmerged list after a conflicted rebase, the check for a killed rebase and `sync --check`'s uncommitted list read each name with `-z`; a fast-forward and a commit run with `-q`, so their summaries carry no name; and a rebase's Auto-merging and CONFLICT lines, which name a file by its bytes whatever `-q` says, are read as messages. A pull, a commit and a conflicted integration go through with a name that is not UTF-8, under `core.quotePath=false` too, a conflict is reported by its exact name (the detail lists at most 20 of the files, then `and N more`, and `quarantined` in `--json` keeps every one), and `sync --check` ages a file whose name is not ASCII like any other. Tests: `claudron/tests/test_sync.py`.
- **A commit that git refuses over an unmerged file is reported, whatever the file's name.** `git commit` writes a `U` line on stdout for each unmerged file, the file by its bytes whatever `core.quotePath` or `-q` say, and with nothing to commit it writes the status block there, an untracked file by its bytes under `core.quotePath=false`: `sync`'s commit and the write door's read that stdout as git's messages. In a vault where a revert, a cherry-pick or a stash pop stopped on a conflict over a file whose name is not UTF-8, `sync` reports its commit as failed (`commit failed: ` and git's message, `commit_error` in `--json`) and leaves that state as it was. Tests: `claudron/tests/test_sync.py`.
- **`revert-run` reverts a run, or refuses with nothing reverted, whatever a file's name holds.** A revert writes its Auto-merging and CONFLICT lines on stdout with the file's bytes, and under `core.quotePath=false` a commit's summary lists a file by its bytes too: `revert-run` reads the revert's stdout as git's messages and commits through `sync`'s own commit, which runs quietly and reads its stdout the same way, so a run whose commit touched a file whose name is not UTF-8 is reverted, or refused with nothing reverted when a later edit conflicts. Whatever stops it once the revert has started (a conflict, a commit git refuses, a timeout, an interrupt), `git revert --abort` runs before the error goes on, and the command reports the original failure. The abort is attempted on this path and its outcome is not verified. It refuses before its revert starts where a person's revert or cherry-pick is stopped part-way (`REVERT_HEAD`, `CHERRY_PICK_HEAD` or a sequencer state in the git directory): nothing is reverted, and that state, the index and the half-done resolution in the tree stay as they were. Tests: `claudron/tests/test_pipes.py`.

## [0.11.0] - 2026-11-21

Upgrading an existing vault: `claudron doctor` lists `m004` (vault format 3 to 4, the credential-name ignore rules) as pending, beside any older migration the vault has not applied, until `claudron doctor --fix` applies them. `sync` commits eligible staged paths, including manual staging. An unstaged hand-written file stays on disk and is reported as left behind until a person stages or commits it with Git or, for a note, a directory listed under `paths:` in the hub's `SYNC.yaml` opts it in (none is listed by default). The brief carries only reviewed context, so a note with no `maturity`, the usual case in an older vault, drops out of every brief and is listed only under Unverified, by its title line, until a person rates it with `claudron promote NOTE --to verified` (or `canonical`); an unreviewed `CONVENTIONS.md` stays out until a person sets `maturity: verified` in its frontmatter.

### Changed (breaking)
- **`sync` commits eligible staged paths.** It no longer stages every change in the tree. A door write that is not committed at once (`--no-commit`, a commit that failed, `new`, `index --navigation`, `fleet add`, `init --adopt` in a repository of its own) is staged, and the next `sync` commits it. A file written around the door stays on disk, uncommitted, until a person commits it; every run names such files (`left_behind`, `left_behind_count`; `left behind: …` on stderr and in the hook log), without failing. When sync's own commit does not take (a failing hook or signing step), the run names git's message instead (`commit_error`; `commit failed: …` on stderr and in the hook log), and the staged files stay staged for the next sync; that does not fail the run either. A staged file with a credential name, or that is neither a note nor a vault file, is unstaged and named instead of committed, and a push whose commits add or change a credential-named file does not run. A local file no longer stops the pull: the fast-forward or the `reset --keep` stops only for a file the incoming change touches, and names it. `init --personal` commits only notes and vault files. Contract: `documentation/specs/CLI_CONTRACT.md` §sync, `VAULT-STRUCTURE.md`.
- **The session brief carries only reviewed context.** `CONVENTIONS.md`, the about-me note and recalled notes are carried at `maturity: verified` or `canonical` only; every other note recall finds is listed as awaiting review, title line only. `init` writes `CONVENTIONS.md` as verified. In an older vault the brief says `CONVENTIONS.md` is not shown until a person sets `maturity: verified` in its frontmatter; `recall --json` names it in `conventions_unreviewed`.
- **A reviewed note takes an edit only when the user asserted it.** `capture --update` of a verified or canonical note needs `--asserted-by user` (else exit 2), and `amend` refuses a fact or an alias for one unless the user asserted it. Nothing is written on a refusal.
- **Documentation moved onto the canonical `documentation/` layout ([Claudfather/.github#2](https://github.com/Claudfather/.github/issues/2)).** `documentation/plans/` is gone. Active plans are sessions under `documentation/planning/<topic>_<date>/` (`00_OVERVIEW.md` + `NN_<slug>.md`, with status markers), decisions are numbered under `documentation/decisions/`, and completed or superseded plans live in `documentation/archive/`. The contract docs left `docs/`: `docs/CLI_CONTRACT.md` → `documentation/specs/CLI_CONTRACT.md`, `docs/INTEGRATION.md` → `documentation/guides/INTEGRATION.md`, `docs/CLAUDE.md` → `documentation/specs/CLAUDE.md`. **Links to the old paths stop resolving:** the canonical integration URL is now `https://github.com/Claudfather/Claudron/blob/main/documentation/guides/INTEGRATION.md`, and the boundary spec is `documentation/decisions/005-claudfather-boundary-separation.md`. No engine or CLI behavior changes; the doc-parity tests read the new paths.
- **`plug`, `unplug` and `config` take the consumer root as `--root PATH` ([#243](https://github.com/Claudfather/Claudron/issues/243)).** They found it by walking up from the working directory, or from `--claudlobby`, for a `library/` + `lib/` directory pair: the shape of a Claudlobby checkout before [Claudlobby#1989](https://github.com/Claudfather/Claudlobby/issues/1989) removed `lib/`. On a current checkout the walk found nothing, so `plug` exited 3 even given `--claudlobby <path>`, and the engine could no longer write the bridge file Claudlobby reads. Now `--root PATH` is required; an empty value or a path that isn't a directory exits 2, so an unset `"$VAR"` never means the working directory, and `plug` refuses a vault's own root. `--claudlobby` is gone, `config --json` reports `consumer_root` where it reported `claudlobby_root`, and the capability `declared-root` tells a consumer the flag is there. Claudlobby reads the bridge file at its data root, so `claudron plug --root "$CLAUDLOBBY_ROOT" <vault>` points it at a vault. `documentation/specs/CLI_CONTRACT.md` §Bridge file states the declared root.

### Removed (breaking)
- **`claudron migrate` ([#243](https://github.com/Claudfather/Claudron/issues/243)).** It copied a fleet's `local/<fleet>/` overlay and its bots' `runtime/bots/*/memory/` into the vault's fleet directory, so the engine carried a consumer's tree. It used the same walk, so it exited 3 on every current Claudlobby checkout, and where the vault is the `local/` tree it copied each file onto itself (#184). Moving a consumer's files is the consumer's job; [Claudlobby#2558](https://github.com/Claudfather/Claudlobby/issues/2558) decides whether Claudlobby needs a replacement.

### Added
- **A vault can opt directories in to `sync`.** `paths:` in the hub's `SYNC.yaml` lists directories whose notes, written around the door, `sync` still commits, in a commit of its own. Nothing is opted in by default. The file is read from the last commit and a person commits it with git; a listed path that is the vault itself, holds a pattern character or starts with `:` opts nothing in, and `sync` says so. The opt-in never carries an instruction file (`CLAUDE.md`, `CLAUDE.local.md`, `AGENTS.md`, `AGENTS.override.md`, `AGENT.md`, `GEMINI.md`, `QWEN.md`, `CONVENTIONS.md`, in any case, or anything under a dot directory), a credential-named file, a symbolic link (a tracked link that is deleted travels as a deletion), or a note that is reviewed on disk or in its last commit; a note it cannot read stays left behind and is named, and so is a listed directory git cannot list, while the notes of the other directories travel. If its commit does not take, `commit_error` names git's message and the notes stay left behind. Contract: `VAULT-STRUCTURE.md`, `documentation/specs/CLI_CONTRACT.md` §sync.
- **Credential names in the default ignore rules (migration `m004`, vault format 4).** `.env.*`, `.netrc`, `_netrc`, `.git-credentials`, `credentials`, `.npmrc`, `.pypirc`, `secrets.*`, key files and keystores (`*.pem`, `*.key`, `*.p12`, `*.pfx`, `*.jks`, `*.keystore`, `id_rsa`, `id_dsa`, `id_ecdsa`, `id_ed25519`) and credential JSON (`*credential*.json`, `client_secret*.json`, `service-account*.json`), at any depth. A note called `secrets.md` and a folder of notes called `credentials` stay trackable. `claudron doctor --fix` adds them to an older vault.
- **CI checks the repo's own `documentation/` ([#235](https://github.com/Claudfather/Claudron/issues/235)).** A new test runs strict validation over `documentation/` and requires every doc under `documentation/archive/` to carry a terminal status. A broken frontmatter block or an archived plan still marked live now fails the build instead of waiting for someone to run the validator by hand. Tests: `claudron/tests/test_documentation.py`.

### Changed
- **Read classes ignore case and blanks, and an unrated note from outside reads as external.** `maturity` and `source_type` are read the same however they are cased or spaced, and a `url` or `session` note is `external` until it is verified or canonical.
- **`revert-run` counts a commit as undone only from its own revert commits.** Another commit whose message carries a revert line no longer makes a run read as reverted.
- **`resolve` labels an unreviewed candidate as `lookup` does**, and every field of a brief line is one line.
- **Doc frontmatter follows `SCHEMA.md` ([#232](https://github.com/Claudfather/Claudron/issues/232)).** The move above brought the two contract docs into `claudron validate`'s scope and left finished plans in `documentation/archive/` marked live. `documentation/specs/CLI_CONTRACT.md` and `documentation/guides/INTEGRATION.md` gain frontmatter (`type: knowledge`, `status: current`), decisions 002 and 005 become ratified decisions, and each archived plan now carries the terminal status that matches its outcome. Frontmatter only: no doc body changed, so the doc-parity gates read the contract docs as before. `claudron validate --strict documentation` reports no findings.
- **The contract register moved to `documentation/specs/CONTRACT_REGISTER.md` ([#237](https://github.com/Claudfather/Claudron/issues/237)).** Its table (one row per cross-system contract: owner, authoritative text, status) left decision 005 §10.4, because the status column changes as contracts ship and 005 is ratified. The register rules R1–R8 stay in 005 §10.4, which now points at the new file. Rows keep their numbers, so a "register row N" citation still names the same row; links to one should point at the new file, as `documentation/guides/INTEGRATION.md`'s provenance note now does.
- **The contract register's rows 1–9 describe today's contracts, not the gaps of 2026-07-20 ([#241](https://github.com/Claudfather/Claudron/issues/241)).** Each row was checked against its owner, Claudron's rows against `main` and a sibling's against what it has released, and now says where the contract's text lives and which of its gaps are closed. A changed cell carries a dated note with its previous text, and an "Open:" clause names each gap that is still live, with its tracking issue where there is one. The check found three that no issue tracked. Two are now filed: `claudron plug` can no longer find a fresh clone of current Claudlobby, because its tree walk looks for the `lib/` that Claudlobby#1989 removed ([#243](https://github.com/Claudfather/Claudron/issues/243)); and Claudlobby still treats as live two skills that clauDNA 0.19.0 renamed or folded into another ([Claudlobby#2543](https://github.com/Claudfather/Claudlobby/issues/2543)). The third is row 9's: decision 001's §Monitor still calls the monitor "Not yet built". The header no longer calls rows 1–9 a 2026-07-20 snapshot. Docs only; rows keep their numbers.
- **Stale status text in `documentation/` corrected ([#244](https://github.com/Claudfather/Claudron/issues/244)).** The E4 and E5 roadmap banners said `PENDING` for epics that have partly shipped; they now say `IN PROGRESS`, per clauDNA's documentation standard. Decision 001 gains a dated amendment recording that boundary phase L1 ([Claudlobby#665](https://github.com/Claudfather/Claudlobby/pull/665)) built the monitor its §Monitor called "Not yet built" and deleted the phantom-MCP warning, and handing the monitor's state to contract register row 9, which drops the "Open:" clause that tracked this. Docs only.

### Fixed
- **Git takes every path the engine names literally.** The write door's commit and stage, `doctor --fix`, the first commit of `init --personal` and `sync`'s unstage pass each path as a literal pathspec (`:(literal)`), so a file or directory name with `*`, `?` or `[` in it, or a relative path that starts with `:`, names that one path and is never read as a glob or as pathspec magic: a door write to a note called `*.md` commits that note alone. Tests: `claudron/tests/test_sync.py`, `claudron/tests/test_personal.py`.
- **The agent instruction files match the package.** The root `CLAUDE.md` maps all 21 modules, `amend`, `contract`, `navigation`, `ops`, `runs`, `subjects` and `tags` among them, and `claudron/CLAUDE.md` counts those seven among the engine modules that never print. `PROJECT_MISSION.md` gives bug fixes in the indexer and CLI as standing work: no MCP server exists to fix, since decision C parks it.
- **`doctor` reads a tracked file whose name is not UTF-8.** Its check for tracked files the ignore rules match (D008) names such a file as any other, a byte that is not UTF-8 written as `\udcNN`, in its text and in `--json`.
- **The graph's HTML export escapes its embedded data ([#252](https://github.com/Claudfather/Claudron/issues/252)).** `claudron graph` embeds the graph as JSON in a script element, and now writes `<`, `>` and `&` in that JSON as `\u003c`, `\u003e` and `\u0026`, so no note title, link target or other field can end the element, and the page reads the same strings. Tests: `claudron/tests/test_graph_export.py`.

## [0.10.1] - 2026-11-07

### Fixed
- **`lookup` ranks a fresh draft by score among the unrated notes ([#247](https://github.com/Claudfather/Claudron/issues/247)).** Since 0.7.0 every unrated note (no `maturity`, which the trust rule counts as trusted) ranked above every draft, whatever the score. A note `capture` had just written is a draft, so in a vault of mostly unrated notes it sank below much weaker matches, even for its own title. Now:
  - a reviewed note (`verified` or `canonical`) ranks above every other note, whatever the score. It also ranks above every unrated note now; before, score ordered the two together;
  - below those, score orders the unrated notes and the authored drafts together, an unrated note first at equal score;
  - an external draft (`source_type` `url` or `session`) is still withheld unless `--include-external`, and an included one now ranks after every other note, authored drafts included.

  `recall` takes its shared-tier notes in `lookup`'s order, so the session brief changes the same way. `trust_class`, `promote` and the withholding are unchanged. Contract: `documentation/specs/CLI_CONTRACT.md` §lookup / recall. Tests: `claudron/tests/test_trust.py`.

### Changed
- **CI runs on `release/**` branches too.** The test workflow ran only for `main`, so a pull request into a release line got no checks. It now runs for pull requests into, and pushes to, `main` and `release/**`.

## [0.10.0] - 2026-10-16

### Added
- **Codex session-loop owner surface.** `hooks install --agent-cli codex` renders/merges `$CODEX_HOME/hooks.json` (fallback `~/.codex/hooks.json`); `doctor --agent-cli codex` applies D009/D010 to that declared front end. Capability `codex-session-loop`, its own normative snippet/parity gate, and an explicit supported three-second native SessionEnd timeout use a two-second per-Git-operation teardown budget. Claude retains its ten-second budget. Sync remains best effort: retained local commits wait for a later successful SessionEnd or an existing scheduled/manual sync, with no new retry queue. Native hook trust remains an operator action; installation grants none.
- **CI runs each consumer's contract suite against every change.** A new `consumers` job checks out each consumer's default branch and runs its live contract suite against the engine under test. It starts with clauDNA's `tests/test_claudron_live.py` in compat mode: the engine must keep everything clauDNA's copy of `claudron contract --json` promises, and clauDNA's harvest must work end to end through it. An addition passes; a removal or rename that would break clauDNA fails here, before it ships. The engine still never names a consumer: only this job does, and a consumer joins by adding a matrix row.

### Changed
- **Capture instructions are delivered after compaction.** `SessionStart(source=compact)` stdout appends one neutral capture instruction after recall per valid vault/agent/session. `hook pre-compact` remains installed and noninjecting as the structural ownership identity, so released consumers still defer. Consumers must install the complete pack and retain that deferral until a separately announced breaking window. Controlled native observations showed an unattended PreCompact block reason was not reliably delivered; compact-start stdout was delivered. This corrects delivery without promising model compliance or recovery of discarded details (#179; Claudfather/Claudlobby#2145 P4).
- **`hooks install` merges by the one event map.** `merge_settings` carried a private copy of the
  event→verb map `SNIPPET_EVENTS` already holds; an event added to the map alone raised `KeyError` on
  install. One map now serves the snippet, the merge and doctor's hook checks (#204). No change for the
  three events the loop installs. Tests: `claudron/tests/test_hooks.py`.
- **Boundary spec amended for the agent CLIs** (`documentation/decisions/005-claudfather-boundary-separation.md`
  §Amendment — 2026-10-04, for Claudfather/Claudlobby#2145): Claudlobby owns the bought telemetry layer;
  register rule R8 (agent-CLI-specific signals are enrichment only) and rows 10–12 (session join key,
  clauDNA export additions, Codex session-loop snippet — planned, P4). Nothing shipped changes.

## 0.9.0 — 2026-10-03

Adds `claudron contract --json`, the contract as data, so a consumer can check its mirrors of the schema in its own CI without installing the engine.

### Added
- **`claudron contract --json`: the contract as data.** One payload with what a consumer writes against: `capabilities`, `types`, `type_dirs`, per-type `statuses`, `homes` (each home's sections, in order), `relations`, the `maturity`, `source_types` and `trust_classes` vocabularies, and `person_dir`. It needs no vault and carries no engine version, so a consumer's copy changes only when the contract does. A consumer keeps that copy and checks its own mirrors against it in its own CI, with no engine installed; until now that check had to import `claudron.schema`, so it skipped wherever the engine wasn't installed. `contract_version` (1) changes only when the shape does. Capability `contract`. Contract: `documentation/specs/CLI_CONTRACT.md`. Tests: `claudron/tests/test_contract.py`.

## 0.8.0 — 2026-10-03

Completes [#200](https://github.com/Claudfather/Claudron/issues/200): memory homes (§2), the tag registry (§3) and the operations log (§5) join 0.7's trust-aware reads (§1) and harvest pipes (§4). Run `claudron doctor --fix` if you haven't since 0.7.0; indexes rebuild once (index schema 7).

### Added
- **Memory homes ([#200](https://github.com/Claudfather/Claudron/issues/200) §2).** What a note is about is now a type: `entity`, `concept`, `person`, `project` and `practice` join `decision` as homes, each with its time semantics and sections (SCHEMA.md §Memory homes). Additive: `knowledge` and `runbook` stay valid and nothing migrates.
  - **`kind`** narrows a home and files it one level down (`_shared/entity/api/<slug>.md`); `new` scaffolds the home's sections; `subjects`/`resolve` take `--home` and `--kind`.
  - **Relations** (`part_of`, `instance_of`, `depends_on`, `owned_by`, `supersedes`, `related`) are indexed, and `INDEX.md` nests a note under its `part_of` parent.
  - **`person` is stricter, at every door:** person notes live only in the new personal tier `_personal/person/` (W109 flags one placed elsewhere by hand); `capture` writes one only with `asserted_by: user`, and every edit of one (`capture --update`, `amend`) needs the user's assertion, enforced once in the shared edit door; person notes are never `lookup`/`recall` results; and a *trusted*, person-typed `_personal/person/me.md` is injected into the operator's briefs as `## About me` (never a draft, never a bot's: `BOT_NAME`).
  - **A `--project`/`--fleet` scope must be one directory name** (`../_personal/person` and `a/b` exit 2), so no scope reaches another tier.
  - `_personal` is a reserved top-level name. A vault that already had a top-level `_personal/` directory sees it become the personal tier: it was searched as an `other:` tier before, and now it is indexed for `subjects`/`resolve` but kept out of lookup and recall. Index schema 7 (indexes rebuild once). Capability `memory-homes`. Tests: `claudron/tests/test_homes.py`.
- **The tag registry ([#200](https://github.com/Claudfather/Claudron/issues/200) §3).** A vault may keep `_shared/TAGS.yaml`: a closed set of facets (`domain`, `tech`, `repo`, `fleet`, `team`) and the canonical `facet:value` tags under them, each with a description, aliases and a status (`active`, `proposed`, `deprecated` with `merged_into`). Tags stay open.
  - **`new` and `capture` write canonical tags:** an alias, a case variant or a deprecated tag is stored as the tag it resolves to. Tags are case-insensitive, and an alias never takes over a registered tag.
  - **`claudron tags`** reports each registered tag's usage (derived from the index), tags in use under a registered facet that the registry doesn't name, aliases and deprecated tags still in use, and what is wrong with the file. `tags --resolve TAG...` prints canonical forms.
  - Capability `tags`. Contract: SCHEMA.md §Tags, `documentation/specs/CLI_CONTRACT.md`. Tests: `claudron/tests/test_tags.py`.
- **The operations log ([#200](https://github.com/Claudfather/Claudron/issues/200) §5).** Under the vault's gitignored `.claudron/`, each run (`runs/<run_id>/ops.jsonl`) and each session (`sessions/<session_id>/ops.jsonl`) gets a JSONL log with one shared envelope (`v`, `ts`, `kind`, `session_id`, `run_id`, `emitter`, `event_id`).
  - A run logs every write it commits (`write`, or `write.uncommitted` with W108), what it asked for that didn't land (`write.refused`, `write.routed` by dedup), and its `revert-run`.
  - A session's hooks log what recall served, split by trust (`recall.served`), and the push outcome (`sync.push`), so "what was this session told?" has an answer after the fact.
  - `status --json` gains `runs`: the newest run, when one last applied cleanly, and the last failure — liveness for an automated writer that has no CI to go red.
  - Best-effort like the sync journal: logging never fails a write. Nothing is logged in a git vault whose `.gitignore` lacks `.claudron/`, since `sync` would commit the logs (`doctor --fix` adds the rule). Pruning keeps the 200 most recently appended logs per kind and removes only what it wrote. Capability `ops-log`. Tests: `claudron/tests/test_ops.py`.

## 0.7.1 — 2026-10-02

### Fixed
- **`promote` commits.** It was the one write door that left its note uncommitted (#157: a write is durable on return), so a promotion waited in the tree for the next `sync`, and a `revert-run` over the same note refused to run. It now commits like `capture` and `amend` (`promote(<process actor>): <title> → <maturity> (by <reviewer>)`), and W108 is shown when the commit fails, in text mode too. Like `amend`, it commits the note's whole file, so a hand edit already in it rides along.

### Added
- **`resolve` says which candidates are exact.** Each candidate gains `exact` (true for an exact title, alias or slug match) and `source_type`. `match_type` couldn't say it: a fuzzy title hit is labelled `title` too, so a note sharing one word with the name (every `(unverified) …` draft shares one) read like the subject itself. `subjects` carries both fields too (`exact` is `null` there).
- **`amend` takes `expect_trust`.** The trust class the caller resolved the note as, checked under the write lock: if a person promoted the note in between, the amend is refused and nothing is written, so an automated writer can't put unreviewed text into a note that was just reviewed.
- **`resolve --project P` and `subjects --project P`** keep only that project's notes, and each subject carries its `tier`: the same name in two repos is two subjects.
- **`resolve --alias NAME`**, repeatable, for a name with a comma in it (`--aliases` splits on commas).
- **Capability `subject-filing`** covers this release's additions (`exact`, `tier`, `--project`, `--alias`, `expect_trust`, the refusal envelope).
- **A refused `amend` still answers with `--json`.** It exits 2 as before, and now prints an envelope with `ok: false`, one `errors` entry with code `request`, and `data.action: "rejected"` with the refusal in `data.reason`, so an automated writer can tell a refused request (a taken alias, a fact that isn't live, a note that isn't there, unparseable stdin) from a broken engine. Under `expect_trust`, a replay that would write nothing stays `unchanged`.

## 0.7.0 — 2026-10-02

### Added
- **The harvest pipes ([#200](https://github.com/Claudfather/Claudron/issues/200) §4).** Mechanical doors an automated writer files facts through; none runs a model or picks a placement. Contract: `documentation/specs/CLI_CONTRACT.md`; capabilities `subjects`, `amend`, `runs`.
  - **`subjects [--type T]`** lists the notes facts can go under, derived from the index, with each note's `##` sections, aliases and `trust`.
  - **`resolve --name N`** ranks candidate subjects: an exact title, alias or slug outranks any fuzzy match. `--aliases` widens the names tried; `--context` only breaks ties.
  - **`amend --stdin`** writes at the fact level (`append_fact`, `add_evidence`, `add_alias`, `supersede_fact`), in the fact format of the new SCHEMA.md §Facts. It is idempotent on fact id and evidence ref, and refuses an alias another note already has.
  - **One revert per run:** `capture`, `capture --update` and `amend` take `--run-id`; each such write is committed at once (durable on return, #157) with a `Claudron-Run: ID` trailer. `revert-run ID` reverts every commit of the run in **one** commit, or, if any conflicts with later edits, none of them. #200 asked for one commit per run; deferring the commit would leave the run's notes uncommitted, where `sync`'s safety net sweeps them up untagged, so the run is one *revert* instead.
  - Keyed on today's note types and each note's real sections, so SCHEMA.md's memory homes (#200 §2) can land later as one more filter.
  - Tests: `claudron/tests/test_pipes.py`.

### Changed
- **Heads-up: reads are trust-aware, and `lookup` now withholds drafts from the web or a session transcript ([#200](https://github.com/Claudfather/Claudron/issues/200) §1).** A high-scoring draft used to outrank a verified note, and fetched or harvested text could reach the recall brief as context. Each note now has a read class, `trusted`, `draft` (authored) or `external` (SCHEMA.md §Reads: maturity × origin):
  - `lookup` ranks every trusted note above every draft and leaves external drafts out unless **`--include-external`**. Authored drafts stay, labelled.
  - `recall` shows external drafts only in a capped **Unverified** block after everything trusted, with `source_url` and never the body.
  - `--json` gains `maturity`, `trust` and `trusted` (and recall's `unverified`, `unverified_more`). `source_type` gains **`session`**. Gate on the `trust-aware-reads` capability.
  - **Run `claudron doctor --fix`:** migration m003 (vault format 3) moves harvested drafts written before `session` existed, tagged `origin:session-harvest`, to `source_type: session`, so they read as external.
  - Tests: `claudron/tests/test_trust.py`.
- **`capture --update` and `amend` share one edit door, `engine.edit_note`,** which rebuilds the note's index entry whole, so a new section or alias is indexed at once. The index gains `type`, `sections` and `source_type` (index schema 6; existing indexes rebuild once).

### Fixed
- **The write door commits only the paths it wrote ([#211](https://github.com/Claudfather/Claudron/issues/211)).** `commit_paths` staged the named paths (`git add -- <paths>`) and then committed with a bare `git commit`, which takes the whole index. A change somebody else had already staged in the vault went into the door's commit, under the door's message.
  - **Which doors:** `capture`, `capture --update` and `doctor --fix`. All three commit through `commit_paths`.
  - **The fix:** the commit takes the same pathspec as the add, `git commit -m <message> -- <paths>`. That commits only those paths and leaves the rest of the index as it was.
  - **When none of the named paths changed,** the commit exits non-zero and commits nothing. No door reaches that case today, because each passes only what it changed.
  - **Unchanged:**
    - Untracked and unstaged changes were never at risk, because the add already named its paths.
    - `sync`'s safety net passes no paths and keeps its `add -A` and bare commit. Staged work still lying around at the next sync is committed as a straggler, as before.
  - **Tests:**
    - `claudron/tests/test_sync.py`, `TestCommitPathsCommitsOnlyItsPaths`: with an unrelated file staged, `commit_paths` commits only the named path, and the file stays staged. An unchanged named path commits nothing. A control pins that the net's empty-paths call still commits everything.
    - `claudron/tests/test_capture.py`, `TestTheDoorCommitsOnlyWhatItWrote`: the same for `capture` and `capture --update`.
    - `claudron/tests/test_doctor.py`, `TestFirstMigrations`: the same for `doctor --fix`.
    - 5 of the 6 fail before the change; the control passes.

## 0.6.1 — 2026-09-30

### Added
- **The `doctor-settings` capability** ([#204](https://github.com/Claudfather/Claudron/issues/204)). `doctor --settings` shipped in 0.6.0, but `CAPABILITIES` did not name it. It is a new flag on an existing verb, the case the contract says a probe cannot see: an engine without the flag exits 2 on it, and exits 0 when `--help` follows. A consumer that wants to pass `--settings` now gates on `"doctor-settings" in status --json → data.capabilities`, as `navigation` does for `index --navigation`. `documentation/specs/CLI_CONTRACT.md` names the gate in the `doctor` section.
  - **Tests** (`claudron/tests/test_doctor_hooks.py`, `TestSettingsCapability`): the name is declared, `status --json` carries it, and the contract names its gate. A general test pins that every declared capability is gated by name in the contract, so a future name cannot ship undocumented. The first three fail before the change.

### Fixed
- **`doctor`'s D002 and a whole-vault `validate` read the notes, not every file under the vault root ([#201](https://github.com/Claudfather/Claudron/issues/201)).** Both ran a bare `rglob` over the vault root. On a vault whose root also holds a fleet's gitignored `runtime/` (bot project checkouts with `node_modules/` and virtualenvs), that is a walk through every file of every checkout: on a Raspberry Pi, `doctor` took about 26 minutes and D002 counted 152,248 schema errors against 896 notes.
  - **The scope.** Both now read the scope the index, `status` and the quarantine scan already shared: the note tiers, the root `CONVENTIONS.md` and root-level notes. That list is `vault_markdown_files()`, the quarantine scan's candidate list under a public name, so the scans cannot drift apart. `validate_path` takes it as the files to validate.
  - **What D002 no longer counts.** A fleet's `library/`, `voices/` and `runtime/` are overlay content, not notes, as `note_tiers` already said for the index, so D002 and `validate` agree with the index on what a note is.
  - **Unchanged:** `validate PATH` on an inner directory still walks that directory, gitignored or not. `doctor --fix` still diagnoses once after it writes, now over the same scope.
  - **Measured on the same Pi:** `doctor --json` on the vault from the issue ran in 1.6 s, against about 26 minutes before. It was read-only, run from a venv of this branch, and D002 now counts only that vault's notes.
  - **Tests** (`claudron/tests/test_doctor.py`, `TestWalkScope`):
    - `doctor`, `doctor --fix` and whole-vault `validate` list no directory inside a gitignored checkout (an `os.scandir` spy), and D002 counts notes only.
    - Controls: the fixture subtree is gitignored, a broken note still counts, and an explicit PATH is still walked.
    - 5 of the 8 fail before the change.

## 0.6.0 — 2026-09-30

### Added
- **`doctor` checks the hooks a host has installed ([#204](https://github.com/Claudfather/Claudron/issues/204)): #190's two per-host rows.** `D009` compares each checked settings file's claudron entries with the current snippet shape: an event with no entry or with two, an entry with no `--vault` (installed before #183), or any other difference. `D010` asks whether each entry reaches a vault from where it runs. Errors: an executable that does not exist, an address that is not a vault, or one that walk-up binds to another vault. Warnings: a bare executable, a relative address, an address inside the diagnosed vault but not its root (walk-up binds this vault, so the hook works), or hooks for a vault other than the one diagnosed.
  - **Which file:** `doctor --settings PATH` (repeatable), or by default the file `hooks install --write` writes, `~/.claude/settings.json`. Doctor never looks for other files. A default file that does not exist, or that holds no claudron entry on any of the three events, is not a finding (`state` `not-installed`): that host never ran `hooks install`, and re-installing would put the loop into the operator's own sessions. A partial install is a finding, and so is a declared file either way. `data.hooks` names every file checked.
  - **Read-only.** Nothing from a settings file is executed, and `--fix` acts on neither code. Each finding names its remedy: `claudron --vault <vault> hooks install --write` with that file's `--settings` (another file, for hooks that sync another vault), or repairing a file that cannot be parsed, which the install refuses too: doctor and `hooks install --write` read a settings file through one reader (`read_settings`), so the two cannot disagree about it. Re-installing replaces the whole group that holds a claudron entry, so a finding whose group also holds other commands says it drops them.
  - **The doctor table is bound to the code.** A doc-parity test pins `documentation/specs/CLI_CONTRACT.md`'s D table to `doctor.CODES`, and `_finding` refuses an unregistered code or severity.
  - **Every test gets an empty `HOME`** (conftest), so the default file is never a developer's own.
  - **`hooks install --write` refuses a settings file it cannot merge**: exit 3, the file unchanged, the reason on stderr. It refused only unparseable JSON, while `[]`, `{"hooks": null}` and `{"hooks": []}` were silently rewritten and `"x"`, `null` and `{"hooks": "x"}` crashed it; so did a claudron event that is not a list of objects, a file that is not UTF-8 or cannot be read, and a path that is a directory.

### Changed (breaking)
- **`hooks install` records the vault address in each hook command ([#183](https://github.com/Claudfather/Claudron/issues/183)).** Walk-up ascends from the working directory, so it finds a vault only from inside one (and, since 0.5.2, only one carrying `.claudron-vault`). A session started anywhere else, such as a repo checkout or a GUI launch that skips the shell profile, found no vault unless `CLAUDRON_VAULT_PATH` was set, and every hook silently did nothing. `hooks install` now resolves the vault the usual way and writes it into each command as the global `--vault`: `<exe> --vault <root> hook <event>`.
  - **The identity suffix is unchanged.** A reinstall replaces the old unaddressed entries, and anything that detects the engine's hooks by their `hook <event>` suffix still sees them.
  - **With no resolvable vault it exits 3 and writes nothing,** with or without `--write`: the dry run, which used to print the snippet regardless, refuses too. Run it with `--vault`, or from inside the vault.
  - **The recorded address outranks the session's environment and its working directory.** `--vault` comes first in the resolution chain, so the hooks sync the vault they were installed for, even in a session started inside another vault's tree or with `CLAUDRON_VAULT_PATH` naming another. Before, they followed the environment, then the directory. With one vault nothing changes. With two vaults and one user-level settings file, the hooks now sync the vault they were installed for rather than the one the session is in; to give a project its own vault, install into that project's settings file (`--settings`) instead.
  - **A moved vault leaves a stale address.** The hooks then fail open like any hook with no vault (exit 0, one `no vault resolvable` line per event in the temp directory's `claudron-hooks.log`), unless the old path lies inside another vault, which walk-up from it binds instead. Re-run `hooks install` to re-point them.
  - **The vault root is shell-quoted when it needs it.** Claude Code runs a hook command through a shell. The executable is unchanged: a command prefix, which may be `<python> -m claudron.cli`.
  - **Why `--vault` and not an `env` block:** `env` would set the address for every process in every session that loads the settings file, not only for these hooks.
  - **`settings_snippet()` takes the vault root:** `settings_snippet(executable, vault_root)`. A consumer that renders the block itself (register rule R3) renders its own vault root.
  - **Setup guidance updated.** `init --personal`'s next steps and the README's second-machine line now pass `--vault`.
### Changed
- **Claudron is licensed under Apache-2.0.** The repository had no license
  file, while `pyproject.toml` and the README said MIT. It now carries the
  Apache License 2.0 (`LICENSE`, the unmodified text) and a `NOTICE` naming the
  copyright holder, which section 4(d) of the license carries into every
  redistribution. `pyproject.toml` declares `license = "Apache-2.0"`, an SPDX
  expression (PEP 639), and ships `LICENSE` and `NOTICE` as license files; the
  expression form needs setuptools 77, so the build requirement moved from
  `setuptools>=68` to `setuptools>=77`. The README's License section, the
  `pack.yaml` example in `SCHEMA.md` and the license facts in the boundary
  brief (`documentation/decisions/005-claudfather-boundary-separation.md`)
  say Apache-2.0.

## 0.5.3 — 2026-09-29

### Fixed
- **A refused or failed `sync` no longer reads as a success ([#142](https://github.com/Claudfather/Claudron/issues/142), Claudfather/Claudlobby#1970).** `sync --json` and `sync --ff-only --json` emitted `"ok": true` even when the run exited 1 with a reason in `data.detail`. The envelope never received a finding, so its `ok` could not be false. Claudlobby's `vault-sync` reads `ok`, so a clone refusing every sync (the side-branch guard, a live `index.lock`) was logged as a success every 15 minutes.

  Now any run with a non-empty `detail` carries one `G001` error whose message is that detail, so `ok` agrees with the exit code. The plain-text summary also stops sounding like success: instead of `sync: nothing to do` (#142, which hid a seven-day outage) or `sync --ff-only: already up to date`, such a run prints `… — needs attention (see stderr)`.

  **Consumers that keyed on `ok`:** a refusal now reads `false`, which is what it always should have read. That includes a run that expired a stale lock and then succeeded: it already exited 1 because `detail` names the repair, and its `ok` now matches. `sync --check` is unchanged, and every verdict still exits 0.

## 0.5.2 — 2026-09-29

### Changed (breaking)
- **Walk-up detection binds only a vault carrying `.claudron-vault` ([#183](https://github.com/Claudfather/Claudron/issues/183), F6).**

  Before, walk-up bound the first ancestor holding a `_shared/` or `shared/` directory. A stray `~/shared` (clauDNA's old raw-tree default) therefore made every repo under `$HOME` resolve `$HOME` as the vault: captures landed in the home directory, the index went to `~/.claudron/`, and a dotfiles repo would have been swept by the safety net. Walk-up now binds only a directory carrying the committed identity file, `.claudron-vault` (`claudron: <format>`, `name`, `hub`). Fleet dirs and `.claudron-system` containers never bind, as before.
  - `init` writes the file.
  - An **explicit** address (`--vault`, `CLAUDRON_VAULT_PATH`) still opens a vault without it, so the vault can be migrated.
  - When walk-up passes such a vault, "no vault found" names it and the fix: `claudron doctor --vault <path> --fix`.

  **Migration, before anything relies on walk-up:** run `claudron doctor --vault <vault> --fix` right after upgrading. It creates the file (`m001`) and commits it; `git push` it so other clones get it on their next pull. Bots addressed by `CLAUDRON_VAULT_PATH` are unaffected. Bots that find the vault by walk-up see no vault until the file is there, and their hooks fail open (they do nothing) in the meantime.
- **The vault `.gitignore` covers nested `runtime/`, bot telemetry and `*.bak` ([#182](https://github.com/Claudfather/Claudron/issues/182), F9).** `*/runtime/` becomes `**/runtime/`, and `**/data/events/fleet-*.jsonl`, `**/data/.last-tool-call`, `**/data/.idle` and `*.bak` are added. `sync` keeps `add -A`. `claudron doctor --fix` appends whatever rules an existing vault lacks (`m002`), without touching its existing lines. A file that is already tracked stays tracked; `doctor` names such files (`D008`) for a human to `git rm --cached`.

### Added
- **`claudron doctor [--fix]`: diagnose a vault against this engine's rules, and migrate it ([#190](https://github.com/Claudfather/Claudron/issues/190), part A).**

  Every change to what a vault must contain used to ship as a bespoke manual step ("add this file to your vault"), which is how a vault silently falls behind its engine. `doctor` makes "is my vault current?" one command.
  - **Read-only by default.** It reports pending migrations (`D001`), structure (`S1`–`S4`), a schema summary (`D002`), index drift (`D003`) and git health from `sync --check` (`D004`), each as a finding. With `--json` it returns the standard envelope. The capability is `doctor`.
  - **`--fix`** applies structure repairs and pending migrations in format order. The migrations are idempotent, creation- or edit-only and confined to the vault root. The result lands as one `migrate(<ids>): …` commit that stages only what the run wrote.
  - **The first two migrations** are `m001` (create `.claudron-vault`) and `m002` (add the F9 ignore rules). They bring a vault from format 0 to format 2, and the result is recorded in the identity file. `doctor` also flags an unreadable identity file (`D007`) and tracked files the ignore rules now match (`D008`). From now on, a vault-shape change ships its migration in the same PR (`documentation/specs/CLAUDE.md`).
  - `validate --fix` still works as an alias for the structure half, and says so. Its "fixable" hint now points at `doctor --fix`.

## 0.5.1 — 2026-09-29

### Changed (breaking)
- **Worktree integration is now the only way `sync` integrates; `CLAUDRON_SYNC_WORKTREE` is gone ([#193](https://github.com/Claudfather/Claudron/issues/193)).**

  #158 shipped off-tree integration behind an opt-in switch. A switch that makes the live tree unable to wedge should not be something an operator has to know to turn on, so it is now unconditional and the in-place `pull --rebase` is deleted rather than kept as a fallback. Setting the variable does nothing, and unsetting it no longer brings the old path back.

  What changes for a caller:
  - **A conflict leaves no markers.** It is reported by path in `detail`, the local copy stays exactly as it was and is still served by recall, and the clone is left un-integrated for the human to resolve on the default branch. On a failed integration (`pulled: false`), `quarantined` names the notes that could not be integrated. After a clean pull it still names notes that *arrived* carrying markers, and those are still excluded from search. The CLI line now says which case applies: `not integrated, live copy unchanged` vs `quarantined until resolved`.
  - **`sync` never starts a rebase in the live tree, so it never aborts one.** A clone left mid-rebase by something else is refused, and `sync --check` still names it.
  - **A timeout during fetch, fast-forward or reset** is reported in `detail`, not raised (#147 defect 3 still holds).

  Migration: remove `CLAUDRON_SYNC_WORKTREE=1` from any job or env file (Claudlobby's `vault-sync` included) once the pin reaches this release. Leaving it set is harmless.

## 0.5.0 — 2026-09-28

### Fixed (release blocker)
- **An identity-less host's divergent sync no longer fails as a false conflict.**
  The #91 fallback git identity was injected for `commit` only, but a rebase
  replays commits and needs one too. On a host with no git identity (a fresh Pi,
  a container) every divergent sync failed its rebase: the #158 worktree path
  reported `integration conflicted ... unknown paths`, the in-place path a failed
  pull. `run_git` now injects the fallback for `commit`, `rebase` and `pull`;
  a configured identity still always wins. Found because the release workflow
  runs the suite without the identity step `tests.yml` has — it now stays that
  way on purpose, as the bare-host check.

### Release process
- **Releases are git tags + GitHub Releases, not PyPI ([#136](https://github.com/Claudfather/Claudron/issues/136)).**
  `release.yml` now refuses a tag that does not equal the `pyproject` version and
  refuses any pre-release version under a release tag (#136 item 1), then attaches
  the built sdist + wheel to a GitHub Release. The PyPI publish job is removed:
  the `claudron` name on PyPI belongs to an unrelated project, so the job could
  only fail, and `pip install claudron` installs someone else's package. Install
  from the tag: `pip install 'claudron @ git+https://github.com/Claudfather/Claudron.git@v0.5.0'`.
- **Release from a button.** `release.yml` also runs from *Actions → Release → Run
  workflow* on `main`: it tags `v<pyproject version>` on that commit and creates the
  Release, so no local tag push is needed. Manual runs refuse any ref but `main` and
  refuse a tag that already exists.

### Added
- **`claudron index --navigation` — `INDEX.md` becomes a DERIVED navigation file
  ([#155](https://github.com/Claudfather/Claudron/issues/155), PR 1 of 2).**

  **HOW A CONSUMER DETECTS THIS DOOR — read this line and stop:**

  ```python
  caps = claudron_status_json["data"].get("capabilities", [])   # absent on older engines
  if "navigation" in caps:
      ...                                                        # the door is here
  ```

  `data.capabilities` is new in this entry and is now a **stable** field of
  `status --json` (`documentation/specs/CLI_CONTRACT.md` §Capability probe). Claudlobby
  [#1723](https://github.com/Claudfather/Claudlobby/issues/1723) is blocked on
  this door and should gate its `navigation` row on that name.

  **Do NOT gate on the engine version, and this is the correction to an earlier
  draft of this entry, which told you to.** That draft declared "minimum engine
  version `0.5.0`" and invited a `>= 0.5.0` floor. Such a floor **can never
  pass**: `engine_version` is `0.5.0.dev0` on a build of the branch that ships
  the door and `0.4.0` on the last release, and PEP 440 sorts a dev release
  *before* its release, so `0.5.0.dev0 < 0.5.0` and neither value satisfies it.
  A declared interface a consumer cannot express is not a declaration, so the
  version is no longer offered as one. (`>= 0.5.0.dev0` is the expressible form
  if you must compare versions at all — but it gates on ship order, not on the
  capability, and Claudlobby's own compat table says a row is met *"when the
  capability answers, not when a version string compares"*.)

  **Nor with a `--help` probe.** #1723's body proposes
  `claudron index --navigation --help` resolving with exit 0, on the grounds
  that argparse exits 2 for an unknown flag. It does not: argparse fires
  `--help` as a parse action and exits 0 *before* it reports unknown arguments,
  so that probe exits **0** on an engine with no such flag — it passes on every
  engine ever shipped. Measured against **0.4.0**, which has no door and whose
  `index --help` contains no `navigation`. The control that attributes it: the
  same engine exits **2** for `index --navigation` *without* `--help`, so the
  parser does reject the flag; `--help` merely short-circuits first. Both arms
  are pinned in `claudron/tests/test_navigation.py`.

  A **verb** probe (`claudron <verb> --help`, which genuinely does exit 2 on an
  unknown verb) cannot help either, because `index` has been a verb since long
  before `--navigation`. Those three dead ends are why the capability is
  declared by name: register rule R5, *capability is declared to the owner,
  never inferred*.

  `engine_version` keeps its job — identity and health — and loses one it never
  did well.

  **The ruling this door is built around: a generator that drops what it does
  not know about is a silent deletion.** Existing `INDEX.md` files carry
  hand-written entries and descriptions the index does not have, and a vault
  whose entire purpose is durable knowledge is the worst place to lose prose
  with no diff anyone reads. So an unknown entry is split on an **observable**
  fact rather than one blanket policy, because the two halves have opposite
  correct answers: its target **exists** → the entry is somebody's knowledge and
  is **PRESERVED** verbatim under a marked section; its target **does not exist**
  → the entry is dangling, there is nothing to navigate to, and it is
  **DROPPED**. A third outcome applies one level down, to a FIELD rather than an
  entry: an entry the index *does* know about, whose note carries no
  `description:`, keeps the **description already in the file** — **CARRIED**.
  None of the three is silent; `NavigationResult` carries all three lists and
  the CLI names them in its bound on every run, including when all are empty
  (that is exactly when silence is ambiguous).

  **The third outcome was found by the dry run, not by a fixture, and it is why
  the dry run is a gate rather than a formality.** Run against a copy of this
  estate's real vault, the first build reported `nothing in any file was
  unaccounted for` while **deleting 235 hand-written descriptions** — of 476
  entries across 22 hand-maintained `INDEX.md` files, 457 carried a description
  and 235 of them vanished, across 20 of the 22 files. Every entry was accounted
  for; the prose inside them was not. That is this module's own definition of a
  silent deletion, one level down, so it gets the same answer. After the fix, on
  the same copy: 457 of 457 descriptions survive, 235 reported as carried, and
  the second and third runs write nothing.

  **Fixing it introduced a second defect the same run caught**, recorded because
  the shape recurs: a frontmatter value may itself contain parentheses (a real
  note here carries `status: draft — lens input for ari's 3-lens synthesis (NO
  PR yet)`). A metadata-tail pattern that cannot cross that inner `)` never
  strips the clause, reads the whole of it back as the description, and appends
  a fresh one — so the line grew by one copy on **every** run, without bound.
  One file was rewritten on every pass before it was caught. Both the carry and
  the growth are pinned by mutation.

  Preserving rather than refusing is deliberate. This door is meant to run on
  every capture (PR 2), and one that refuses a whole regeneration because one
  directory holds one odd line would be switched off within a week — at which
  point every `INDEX.md` is hand-edited again and the conflict class is back.

  **Why the class is worth removing**: repairing the 2026-09-21 vault outage
  produced nine merge conflicts and **six were `INDEX.md`** — and the same entry
  carried *different description text* in different versions, so no line-based
  merge could ever have resolved them. A derived artifact is regenerated, never
  merged.

  Also in this door: `index_entry()` now carries `description` and `owner` (the
  two fields the fleet's line format uses and the index did not have), and
  `SCHEMA_VERSION` goes **4 → 5** so an index on disk rebuilds on first use.
### Changed
- **The live tree only fast-forwards: integration moves into a throwaway worktree ([#158](https://github.com/Claudfather/Claudron/issues/158) phase 1, behind `CLAUDRON_SYNC_WORKTREE=1`).**

  **The checkout the fleet reads was also the workbench `sync()` rebased on.** A rebase's first act is to check out the *other* side's files, so anything that stops one leaves that tree half-rewritten. Measured 2026-09-09: a stopped rebase checked out the default branch's tree, and a fleet's manifest, charter and projects file — committed only on the side branch — were **absent from disk** from that moment. Three weeks later a system review reported the fleet as having no charter and no projects file, and **the fleet re-drafted both**. Nobody saw a deletion; they saw an absence and treated it as never-existed. That is the harm this closes, and it is the only issue in the programme that makes the live tree *unable* to wedge.

  Integration now happens in a worktree that can be killed without consequence. The live tree moves by `merge --ff-only`, or by **one** `reset --keep` to a tip already built elsewhere, and by nothing else.

  **`reset --keep`, never `--hard`, and the refusal IS the safety property.** `--keep` declines rather than clobbering a local modification; `--hard` would discard a straggler write silently — this issue's own failure mode re-entering through its fix, since a file absent from disk is precisely what nobody notices. Pinned: a mutant swapping `--keep` for `--hard` turns a test red.

  **The safety property is tested by stopping a real integration three different ways**, each asserting the live tree is byte-identical afterwards — HEAD, porcelain status, rebase markers, **and the content of every tracked file**, because the measured harm was not a dirty status but files missing while status looked clean:
  - a **real conflict** (both sides editing one line),
  - a **real mid-replay kill** (120 commits against a 1 s timeout, so `run_git` kills the actual git process — the 2026-09-09 mechanism of one pick done and the rest pending),
  - a **real refusal** (a `pre-rebase` hook), which is a third code path with neither unmerged paths nor a timeout.

  A slow `pre-commit` hook was the first attempt at the kill and did nothing: `git rebase` does not run that hook, so the integration simply succeeded and the test said so.

  **The reap runs from a `finally`, on every exit path**, because the paths that most need it are the ones nobody planned to take. A worktree left behind per sync is a slow leak on the SD card whose failure is this estate's known outage cause, so "clean up on success" is the shape that fills the disk. And because a `finally` cannot cover a SIGKILL or a reboot, **every sync sweeps leftovers at its start** — unconditionally, since debris can predate a disarm. That sweep was written and never called, i.e. dead code reading as coverage; mutation testing is what surfaced it, and the same mutation now turns a test red.

  **The HEAD-did-not-move assertion had no test until mutation showed it**: disabling the check left all six other tests green. A moved HEAD is the one thing `reset --keep` cannot protect against — it compares the working tree, not the branch ref — so the test now moves HEAD **for real** mid-integration and asserts the refusal, with the racing commit's file still present afterwards.

  **On locking, stated rather than inherited:** this adds no locking and depends on none. The worktree lives outside the vault root and the live tree is touched by exactly one command. That matters because the shell writer's `flock` is a **no-op where the `flock` binary is absent** (stock macOS; [#1748](https://github.com/Claudfather/Claudlobby/issues/1748)), so anything here resting on cross-process mutual exclusion would be resting on a lock that is not always taken. The HEAD check is the guard that is sound either way.

  **Quarantine semantics change** where the flag is armed: `quarantined` names notes that could not be integrated, rather than notes carrying markers in the tree — the tree has none. The in-place path is left byte-identical (re-indented only), so unsetting the flag is a genuine backout rather than a revert.

### Changed
- **A capture is a commit: the write door commits the note it wrote ([#157](https://github.com/Claudfather/Claudron/issues/157)).**

  A captured note was not durable until something else ran — `engine.capture` wrote the file, `sync()` committed it whenever it happened to run next, and between them the note existed on **one disk**. Measured on a live host: **62 uncommitted paths, oldest written twelve days earlier, 17 under `_shared/knowledge/`** — on the storage whose failure is that host's known outage cause. Durability is the one property a knowledge layer must not defer.

  **ORDERING IS THE WHOLE PROPERTY, and the change is strictly additive.** The file is written first and committed second, inside the `vault_write_lock` the door already holds. Every failure path therefore leaves an *uncommitted note on disk* — which is exactly the behaviour being replaced, so no path can be a regression in the property the change exists to improve. Pinned by tests that fail the commit for real, at **both** steps: a rejecting `pre-commit` hook (the commit fails) and a held `index.lock` (the stage fails). The note survives both.

  **`ok` does not become "committed".** A failed commit keeps `ok=True`, leaves the note on disk, and attaches a `W108` warning — in the envelope's `warnings` array, never `errors`, because nothing about the *write* failed. A consumer keying on `errors` would otherwise read an uncommitted note as a failed write and retry a write that already succeeded. W108 is a warning in **both** catalog tiers, the only member describing a note's surroundings rather than its content.

  **A wedged tree is refused, not attempted — and the capture still lands.** A capture must never repair a mid-surgery repository and must never be refused because of one. A vault that is not a git repository is **silent**: no commit, no warning, because a warning there would fire on every capture of a perfectly good plain directory.

  **The safety net stays**, and `commit_paths` is now shared by both. `sync`'s commit catches everything written *around* the door — a hand-edited plan, a bot writing with a shell redirect, which this estate still does — and says `vault sync: N straggler(s)` rather than `N change(s)` so the two commit classes stay countable in `git log`. Deleting it because captures commit themselves would strand exactly that population.

  `commit_paths` returns a `CommitOutcome` naming the step rather than the bare `CompletedProcess` #157 specified: `sync` must tell a failed *stage* (a refusal naming git's own message) from a failed *commit* (`committed=False`, carry on), and recovering that from the returned process means reading argv — which was wrong twice, first positionally (`run_git` injects an identity prefix for `commit` only, so positions shift) and then as a membership test that depended on a test double populating `args` faithfully. Naming the step removes the inference.

  **Cost, measured rather than reasoned about — and it SCALES WITH HOST LOAD, which a single figure would have hidden.** Reference SD-card host (`/dev/mmcblk0p2`), paired and interleaved with `--no-commit` as the control so both arms share the same minutes of load, n=14 each:

  | load | median delta | p90 gap | worst rep |
  |---|---|---|---|
  | ~4.0 | **+16 ms** (10% of a capture) | +76 ms | **+899 ms** |
  | ~6.0 | **+36 ms** (22% of a capture) | +45 ms | +96 ms |

  So the honest claim is **+16 to +36 ms at the median depending on load, 10–22% of a capture**, with a tail that reaches ~900 ms — a git commit on a loaded SD card occasionally takes about a second. The mean is reported by the harness only to show what that tail does to it (+101 ms against a +16 ms median on the first run); a mean alone overstates the typical cost and a median alone hides the tail.

  **The harness is committed** (`claudron/tests/bench_capture_commit.py`, not collected by pytest), because a number justifying a design decision must travel with its repro or it expires the moment anyone doubts it. The load dependence above was only visible *because* it is re-runnable — the first measurement reported +16 ms as though it were a property of the change.

  **On reconciliation cost**, since this makes the commit graph denser and that lands on the door [#156](https://github.com/Claudfather/Claudron/issues/156) just changed: a rebase replays each local commit at **~13–37 ms** (measured at 1/5/20/50 commits, noisy on SD under load), so a day's fleet divergence of 20–60 commits is roughly **0.3–1.8 s** of replay — 1–6% of `sync`'s 30 s budget. **This is safe to land only because #156 landed first.** Under the old 2-second SessionStart budget a denser graph would have made the killed-rebase wedge *more* likely, which is the outage this programme exists to close; #156 moved the rebase to a door with an honest budget, and the ordering in the programme is load-bearing rather than incidental.

### Changed
- **The SessionStart hook fast-forwards and never rewrites the live tree ([#156](https://github.com/Claudfather/Claudron/issues/156)).**

  **A budget that is right for latency is wrong for a history rewrite.** The hook ran `sync(pull=True)` on a 2 s budget: that commits whatever is on disk and then runs `git pull --rebase` in the live tree, and the only two outcomes of a 2 s rebase on a busy host are *nothing to do* and *killed part-way*. A killed replay detaches HEAD and leaves commits reachable from no branch. On the host that produced this issue the kill landed at 14:08:39 on 2026-09-09 — one pick completed, 58 pending, no conflict — and the tree sat detached until 20:22. SessionStart is not a rare event: hosts fire it on startup, resume, clear **and compaction**, so a long-running agent was rewriting its own vault at an unpredictable moment mid-session, and no discipline could prevent it.

  **`pull_ff_only` replaces it: fetch, then `merge --ff-only`. Never add, never commit, never rebase.** The safety is structural rather than budgeted — `fetch` writes only under `.git/`, so killing it leaves the working tree untouched, and `merge --ff-only` is a single ref-and-tree update with no replay to interrupt. That is what makes the same 2 s budget honest here and dishonest for a rebase.

  **The fetch names the upstream's own remote and ref, not the default branch.** On a clone tracking something else, fetching the default branch by name leaves `@{upstream}` stale, and the `merge --ff-only @{upstream}` that follows then fast-forwards onto a ref nobody refreshed — a silent no-op that reads as success. Pinned by a test that records argv on a branch whose upstream is not the default.

  **Refusals are `sync()`'s, reused rather than restated**: mid-surgery through `_interrupted_state`, a side branch through `_refuse_off_default` (shipped by [#152](https://github.com/Claudfather/Claudron/issues/152)). A door that only fast-forwards is not a reason to relax the side-branch rule — a side branch is refused because work accrues where nothing else can see it, which fast-forwarding does not fix.

  **NOT FAST-FORWARDABLE IS NOT AN ERROR, and the issue's own spec could not be followed here.** It asked for `detail = "not fast-forwardable: N local commit(s) await reconciliation"` **and** `ok=True`. Those cannot both hold: `SyncResult.ok` is derived as `not detail`. Following it literally would make every `ahead` clone report `ok=False` and train each hook to log a degradation on a healthy vault — the false-signal class [#149](https://github.com/Claudfather/Claudron/issues/149) is about. So the count rides a new `SyncResult.local_ahead` and `detail` stays empty, which honours the stated intent and the documented contract on `detail` ("non-empty exactly when something needs the human") at the same time.

  **`claudron sync --ff-only`** runs the same door, so "matches the hook's behaviour" is a shared implementation rather than a claim two call sites must independently keep true. A full `claudron sync` still rebases and is for a scheduled reconciliation with an honest budget — never a hook.

  **What an integration with no scheduled reconciliation now gets: an honest `ahead` state, and nothing that resolves it.** That is the deliberate trade. An un-reconciled `ahead` is safe and *visible* — `sync --check --json` reports it — where a killed rebase is neither, which is why this lands without waiting on the scheduled door. But it is not self-resolving: a deployment that never runs a reconciliation will accumulate divergence. `documentation/guides/INTEGRATION.md` §Session loop states that obligation to front-ends.

  **The `--rebase` pin records argv from the real git door rather than grepping source**, and carries its own anti-vacuity guard: a cycle that issues no `fetch` fails with *"the --rebase assertion is vacuous"* instead of passing. A grep-pinned test would pass on a file that merely lacks the string — including when the rebase has moved behind a variable, a helper, or a second module.

### Added
- **`claudron sync --check --json` — a read-only, git-only health verdict for consumers ([#154](https://github.com/Claudfather/Claudron/issues/154)).**

  **The state names are the deliverable, not the implementation.** Two consumers key on them (the supervisor's doctor rung and its scheduled vault-sync job), and an implementation can be rewritten where a keyed-on name cannot. `CHECK_STATES` is written once and is both the vocabulary and the precedence: `unknown` `stale-lock` `rebase-conflict` `rebase-killed` `merge` `detached` `side-branch` `dirty` `divergent` `behind` `ahead` `unreachable` `clean`. Its members are deliberately the words the repair doors already use, so "what `sync` refuses" and "what `check` reports" are not two vocabularies a reader has to translate between. A side branch with and without an upstream share `side-branch`, told apart by the `upstream` field.

  **`unknown` is the one value with no row in the design's state table, and the important one.** That table enumerates states of the CLONE and says nothing about a check that could not RUN. Returning `clean` when git is missing or a call times out rebuilds the exact silence this door exists to end — for twelve days every probe on the outage host reported the engine healthy. It carries its reason in `detail`, survives serialisation, and `CheckResult.ok` is false for it.

  **Read-only is the point, and the pin caught a real write on its first run.** The door this replaces, `status --json`, walks every note and rebuilds and WRITES the index, so asking "is this healthy" mutated the subject and could not be asked of a wedged or read-only tree. The new door's own test failed with *check() wrote the index*: a plain `git status --porcelain` refreshes the index stat cache and writes `.git/index` to do it. Measured — touch a tracked file, run `status`, and the index mtime moves; under `--no-optional-locks` it does not — and a live vault's files are touched constantly, so the defect would have been rebuilt inside its own replacement. The pin is a whitelist of subcommands rather than an mtime check, because a mutation that happened to change nothing would pass the latter.

  **Every verdict exits 0, including the bad ones.** The state lives in the envelope (`data.check: true` discriminates it; `command` stays `sync`), never in the exit code, so a consumer never has to choose between "the check ran" and "the clone is healthy". `--check` beside `--pull`/`--push` is a usage error (2); a vault that is not a git repository is an environment error (3), which is what `sync` already does for that condition.

  **Offline by default.** No network call happens unless `--reach` is passed, so a watchdog polling this is never gated on the remote being up; `unreachable` can only appear when asked for.

  Also a small journal `sync` writes and `check` only reads (`.claudron/sync.json`, gitignored): every exit from the locked section records the attempt, so REFUSALS count too — a clone refusing for a week and one nobody has asked to sync are otherwise identical, and telling them apart is the denominator [#149](https://github.com/Claudfather/Claudron/issues/149) asks for. Best-effort by construction; losing it never fails a sync.

  `documentation/specs/CLI_CONTRACT.md` and `documentation/guides/INTEGRATION.md` now say plainly that `status --json` is a **capability** probe and this is the **health** probe.

### Fixed
- **`_default_branch` answers `None` instead of guessing `main`, and a vault bootstrapped locally can sync again ([#154](https://github.com/Claudfather/Claudron/issues/154), defect in [#152](https://github.com/Claudfather/Claudron/issues/152)).** It fell back to a hardcoded `"main"` when neither `refs/remotes/origin/HEAD` nor `init.defaultBranch` could answer — a guess wearing the grammar of a fact. Three measured conditions make it fire together on git 2.39.5: a bare `git init` names its branch `master`; the bootstrap every new vault takes (`git init` + `git remote add` + `git push -u`, or cloning a still-empty remote) leaves `origin/HEAD` unset; and a host may have no `init.defaultBranch`. `claudron sync` then refused every run with *HEAD is on 'master', the vault syncs on 'main'* — a new vault that could never sync at all, so its captures reached no other machine, which is this program's own outage rebuilt by the check meant to prevent it. `_refuse_off_default` now weighs TWO facts before standing down, and an undetermined default is not on its own one of them — see below. `sync --check` reports `default_branch: null` so the condition is visible.

  **The first version of this fix widened the pass instead of narrowing the refusal, and review caught it with a construction rather than an argument.** A mature vault on a GENUINE side branch loses `origin/HEAD` too — a pruned remote ref, a reclone, a hand-rolled `remote add` — and in that state the guard was simply absent. Reproduced: a vault with real shared history, three commits of its own on `docs/side`, and no `origin/HEAD` was committed AND pushed with no refusal at all, `sync` creating the side branch on the remote. So `_is_bootstrap` requires BOTH facts — the default branch could not be determined **and** there is no other branch this clone could be supposed to be on — with "cannot say" landing on the refusing side, the same shape and the same fail-safe direction as `_killed_rebase` and `_is_expirable`. Refusing a genuine bootstrap costs one confused user an override the refusal itself prints; passing a diverged mature vault is the outage.

  **The obvious second fact does not work, which is why it is pinned as a test.** "Does this clone hold commits reaching no remote" (`rev-list --count HEAD --not --remotes`) reads **zero** on that adversarial vault, because the side branch had already been pushed — the history is on a remote, just on the wrong branch. That is the outage's own shape (59 commits off the default branch, 53 reaching no remote, so 6 that did), so a predicate satisfied by it is no predicate. The fact that discriminates is whether any other branch exists beside this one. `sync --check` reports `side-branch` for the same clone through the same predicate, so the health door and the refusal door cannot disagree about one vault.

  **And the side-branch tests were green on a coincidence.** `synced_pair` clones its remote while the remote is still empty, so git never writes `origin/HEAD` — `_default_branch` could not determine anything in those tests either, and they passed because the guess happened to equal the fixture's branch name. The predicate they exist to pin had never been exercised. The fixture now does what a real clone of a non-empty repository does.

- **`sync` aborts a rebase it killed, and refuses to run off the default branch ([#152](https://github.com/Claudfather/Claudron/issues/152)).** Both halves fired on a live fleet host and together produced a twelve-day outage: the clone was left on a side branch and quietly accumulated 59 commits that never reached the default branch (53 reaching no remote at all), then a hook-driven sync on a 2-second budget began replaying all 59, was killed after its first pick, and left the tree detached mid-rebase with the default branch's files checked out. A fleet's mission, charter and project manifest vanished from disk and a downstream compose then ran from the reverted manifest, while every sync refused and printed success-shaped output.

  **The discrimination is the whole fix, and getting it backwards is worse than the bug.** `sync` already distinguished a rebase stopped on a *conflict* — markers a human must see, and possibly a resolution already begun — from one *killed* mid-replay, which has no markers and nothing to resolve. It then handled both the same way and left the tree wedged "for the human". A killed replay is now aborted and the tree restored, with `detail` saying so; a conflict is left exactly as before. `_killed_rebase` requires **both** of its facts to say "killed" — no unmerged paths **and** no `stopped-sha` — so an ambiguous state is treated as a conflict. The asymmetry is deliberate: failing toward "leave it" costs a refusal, failing the other way costs a human's work. The signature is the one measured on the clone that wedged: a todo list and `done`, no `stopped-sha`, zero unmerged paths.

  **A clone on a side branch is now refused before anything is written.** That state is where captures look durable in `git log` and exist on no other machine, and the refusal precedes the commit on purpose — a refusal that committed first would strand one more commit every time it fired. `--branch NAME` is the only override and must name the branch actually checked out, so it stays a deliberate act rather than a blanket opt-out. `_default_branch` strips the `origin/` prefix, which is load-bearing rather than cosmetic: `symbolic-ref refs/remotes/origin/HEAD` answers `origin/main` while `symbolic-ref HEAD` answers `main`, so an unstripped comparison refuses every healthy clone — mutation-confirmed, it fails five existing tests including the main round-trip.

  Two #147 tests now pass `--branch`: their subject is which upstream a rebase targets on a feature branch, not whether a side branch may be synced, and the flag keeps them testing that.
- **A stale `.git/index.lock` is expired when provably ownerless, refused when not ([#153](https://github.com/Claudfather/Claudron/issues/153)).** Git never expires `index.lock` — it assumes the process that made it will remove it. A host reset that catches a git write leaves one behind, and from then on every `add`, `commit`, `checkout` and `rebase` in the vault fails while **every git read keeps working**. That asymmetry is why the last one went unnoticed for ten and a half days: `status --porcelain` needs no lock, so the tree read "merely dirty", and `sync` reported `the working tree is not clean after the pre-pull commit` — true, useless, and pointing at the tree rather than the cause. One such lock sat for 914,102 s and blocked every vault write for the whole of a separate outage.

  **An ownerless lock expires; a live one is refused, and ambiguity counts as live.** Deleting someone's lock is the one destructive act here — a lock whose holder is still running means a real concurrent write, and stealing it corrupts the index. So `_is_expirable` requires **both** facts: older than 600 s **and** provably unheld. Age alone is not licence (a slow write on a loaded SD card is old and live) and a lone "no owner" is not either (a probe run between git's `open` and its first write reports none). `None` — "the platform cannot say" — never behaves like `False`. Same shape and the same fail-safe direction as #152's `_killed_rebase`.

  **Ownership comes from the kernel, not from the file, and that removes the pid-reuse hazard by construction.** Measured: a live `index.lock` caught mid-write holds **no pid at all** — git writes the new index into it — so there is nothing in the file to read and no recorded pid to be reused. `lsof -t` reports whoever holds the fd *right now*, which is by definition a living process (exit 0 with pids when held, exit 1 when not — both directions measured here). GNU `fuser` is used only where `--version` identifies psmisc, because BSD `fuser` exits 0 for an unheld file and so can never evidence absence; where neither tool is available the answer is `None` and the lock is left alone.

  **A failed `git add` now returns with git's own message** instead of falling through to a failing `commit` whose symptom then got reported. A repair this run performed is also never silently dropped: an expired lock is composed into whatever `detail` the rest of the run produces, so a sync that quietly fixed a ten-day wedge says so.

  **The side-branch refusal runs first, so a refused sync deletes nothing.** Where #152's check and this one meet, ordering is a decision rather than an accident: `_refuse_off_default` only reads, while expiring a lock removes a file, and a sync that is going to refuse anyway must not perform the one destructive act on its way out. It also keeps the expiry note honest — the off-default refusal assigns `detail` directly rather than composing it, so a repair performed before it would be dropped from the report.


### Added
- **Gitignore rules for Claude fleet bot telemetry ([Claudlobby#874](https://github.com/Claudfather/Claudlobby/issues/874)).** Narrow any-depth ignore rules for `data/events/fleet-*.jsonl`, `data/.last-tool-call`, `data/.idle` — the files Claudlobby supervision hooks can write relative to the session cwd when the bot environment is absent. Defence-in-depth behind the #874 writer fix: a broad `git add` in an agent checkout can no longer stage fleet telemetry into this public repo. No product paths match these patterns.

### Changed
- **A scalar `tags:` is one tag, not a character sequence — Tier A now applies the same coercion Tier B always did ([#101](https://github.com/Claudfather/Claudron/issues/101)).** The two frontmatter parse paths had diverged: `_parse_doc` (Tier B) coerced `tags: foo` to `["foo"]`, while `index_entry` (Tier A) stored the raw scalar — so `_score_index_entry` iterated the *string* and a scalar-tagged note scored as `['f','o','o']`: the full tag word could never match (`lookup singleton` on a `tags: singleton` note returned nothing). All three coercion sites (`_parse_doc` tags, `index_entry` tags + aliases) now route through one `_as_str_list`, which also totalizes the edge Tier B used to crash on (`tags: 5` → TypeError mid-scan; now `["5"]` — the second deliberate behavior change, both pinned by tests that fail on the pre-fix code). Index entries for scalar-tagged notes change shape on disk (`"tags": "foo"` → `["foo"]`) at the next index rebuild; the entry contract was always `tags: list`, so this is the shape becoming reliable, not changing.
- **knowledge.py scoring/resolution internals de-duplicated and typed ([#106](https://github.com/Claudfather/Claudron/issues/106), [#107](https://github.com/Claudfather/Claudron/issues/107)).** The tag-exact/tag-partial/filename scoring triple — byte-identical between `_score_index_entry`'s single-phrase block and its per-token loop — now lives once in `_score_term(...)`, with the blocks' only real differences (title weight; whether the word-boundary bonus applies) as keyword arguments. `ResolutionIndex = tuple` becomes a `NamedTuple` (`by_title` / `by_alias` / `by_slug`), so the 3-map shape is visible in the type and `resolve_target` reads fields by name; tuple behavior (unpacking, immutability) is unchanged. Behavior-preservation proven two ways: a 132-case scoring+resolution battery (exact/substr/boundary/tag/partial/filename/multi-token/cap paths; title→alias→slug fall-through with tier-then-path tiebreaks) is byte-identical between main and this change, and the full suite stays green.
- **`schema._tier` renamed `_resolve_code`; `_child_dirs` is now the one dir-walk filter ([#110](https://github.com/Claudfather/Claudron/issues/110), [#111](https://github.com/Claudfather/Claudron/issues/111)).** The private validation-tier code resolver no longer squats on the codebase's dominant "tier" token (vault/search Tier A/B, `note_tiers()` loop vars) — one def, one caller, mechanical rename. The sorted/real-dirs/no-dotfiles walk filter, previously spelled out three times, is `_child_dirs` everywhere: the primitive gains `skip: frozenset[str] = SKIP_DIRS`, and the two sites that must visit reserved names — the projects scan and the structure audit's root walk (whose S2 check *audits* reserved dirs) — pass `skip=frozenset()` instead of hand-rolling the filter. Emission order and discovery are unchanged: a canary vault exercising S2 + S3 + fleet overlay + projects produces byte-identical `validate` and `status --json` output against main; full suite green.
- **PROJECT_MISSION.md no longer frames SQLite as the current index backend ([#114](https://github.com/Claudfather/Claudron/issues/114)).** The doc's own 2026-07-21 supersession stamps establish the index shipped as derived JSON (`.claudron/index.json`, no SQLite mirror) — yet the approval gate said "Adopting a non-SQLite storage backend" (presupposing SQLite is the status quo) and the graph-DB rejection said "SQLite + an edges table is plenty" (reading a deferred E4 item as shipped). Both now state the JSON index as current and the SQLite mirror as the deferred ceiling (E4, #18), preserving each line's original force: index-backend changes stay approval-gated — including graduating to SQLite — and real graph DBs stay rejected. Doc-only; the forward SQLite/graph work remains #18's.
- **`run_hook` now owns the whole hook prologue, not just the exception guard ([#108](https://github.com/Claudfather/Claudron/issues/108)).** Each handler repeated the same two lines the boundary's docstring claimed to centralize — drain the stdin payload, exit 0 when no vault resolved. The boundary now drains once, guards once, and passes the parsed payload to handlers (`(vault, payload)`, vault non-optional). Two deliberate observable deltas: the no-vault path logs uniformly for **every** event ("no vault resolvable — nothing to do", to the tmp fallback log) where before only session-start logged (and said "nothing injected"); and `hook_session_end`'s `SyncError` catch is **kept, deliberately** — a git-less vault raises `SyncError` on every push, so that catch is the *expected-degradation* logger ("sync --push skipped", symmetric with the pull side's load-bearing catch in `session_start_brief`), and dropping it would relabel a normal condition as "hook failed open" in the hooks' only observability channel. Wire behavior is untouched: a 7-invocation canary (no-vault + non-git vault × all three events, incl. the pre-compact block/pass pair) has byte-identical stdout and exit codes against main; full suite green.
- **vault.py no longer forks schema.py's frontmatter primitives ([#100](https://github.com/Claudfather/Claudron/issues/100)).** `parse_frontmatter`'s inline fence walk is now `split_fence` (the dead import comes alive; schema.py's "single home of the fence protocol" claim is finally true), and `backfill_updated`'s inline insert loop is now `set_frontmatter_field(text, "updated", stamp)` guarded by `new != text` — same `touched` count, no-op writes still skipped. One deliberate fix rode along in the primitive: `set_frontmatter_field` now matches **top-level keys only** — an indented nested line (`metadata:` / `  updated: ...`) used to be replaced and de-indented, corrupting the mapping, anywhere the primitive stamps real notes (the engine.py addendum stamp today, adopt-backfill after this change); it now inserts a fresh top-level field and leaves nested lines alone, exactly what backfill's inline walk already did. Two fail-on-main tests pin the tightening; a 39-probe fence-edge battery (CRLF / unclosed fence / no-`created:` / non-mapping YAML / nested sub-keys) is byte-identical against main outside the two nested probes of the primitive itself; full suite green.

### Removed
- **The two paired 0.3.0-era back-compat shims are retired — the `CLAUDRON_VAULT` env softener and the claudlobby-root tree-walk deprecation ([#102](https://github.com/Claudfather/Claudron/issues/102)).** Both eased the 0.3.0 `CLAUDRON_VAULT` removal; a full minor past 0.4.0, the migration window is closed. Gone: the softener subsystem (`REMOVED_VAULT_ENV_VARS`, `_ALIAS_REMOVED_IN`, `_shadowed_removed_vars`, `_removed_var_hint`, `_warn_shadowed_vault`) that emitted a one-line stderr note whenever a set `CLAUDRON_VAULT` shadowed the vault that actually resolved; and the `_resolve_claudlobby_root` wrapper whose only job was an stderr "deprecated: … tree-shape walk" nag around the pure `_detect_claudlobby_root` detector — callers (`plug`/`unplug`/`config`/`migrate`, via `_require_claudlobby_root`) now use the detector directly. **Behavior change (stderr; breaking, documented and test-pinned):** `claudron` no longer prints the removed-var softener on any path (resolution, the exit-3 message, or hooks), and the four claudlobby-root commands no longer nag when they auto-detect the root by tree shape — the walk itself is unchanged and still resolves, and `--claudlobby <path>` still preempts it. `CLAUDRON_VAULT` remains fully removed (never read); the softener was its only remaining trace. `documentation/specs/CLI_CONTRACT.md` §Environment drops the removed-name table row and trims the migration prose to a one-paragraph "removed, rename" note; the ~15 `test_cli.py` softener assertions and `test_plug.py::TestTreeWalkDeprecation` are removed, with the walk's still-live resolution re-pinned as silent. Coordinated cut: Claudlobby and clauDNA were audited and depend on neither shim (both emit/read only `CLAUDRON_VAULT_PATH`, neither invokes the tree-walk subcommands), so no consumer breaks. Ships as a breaking `0.5.x` release. (boundary program; tech-debt #102)

### Fixed
- **`claudron status` no longer walks the entire vault root — a large fleet subtree made it hang, which shut the knowledge door fleet-wide ([#130](https://github.com/Claudfather/Claudron/issues/130)).** `scan_quarantine`'s full-vault branch enumerated `vault.root.rglob("*.md")`, but on a Claudlobby-provisioned vault the root also holds every fleet's `runtime/` — 238,493 files on the reporting box — so `status --json` never returned. `/claudna:capture` gates on that Step 0 envelope, so a health check that could not complete blocked every capture while the engine underneath was perfectly healthy (`version`, `lookup` and `recall` all answer in under a second off the prebuilt index). The scan now walks `note_tiers()` — the same scope `build_index` and adopt-backfill already share ([#41](https://github.com/Claudfather/Claudron/issues/41)) — with `skip_non_notes=False`, plus two paths that belong to no tier and are named explicitly so the scoping cannot narrow coverage in silence: the vault-root `CONVENTIONS.md` (tiers start one level down, at `_shared/<subdir>`) and stray root-level notes (one directory listing, never a descent). The broad walk was never buying scope — `_SKIP_NAMES` drops `CONVENTIONS.md` by name, and that one filename is what it was really reaching for — so `iter_markdown_files` gains a keyword-only `skip_non_notes` opt-out rather than a second walker, keeping one enumerator across all four consumers. Measured on the reporting vault: enumeration `0.01s` over 311 candidates and `status --json` `rc=0` in `0.58s`, against a pre-fix walk that traversed 512,583 entries in 15s without finishing. Four tests pin it — the runtime-descent guard fails on the pre-fix code, and three coverage guards fail under mutation if a fix buys speed by seeing less.
- **A `--stdin` `tags` comma-string no longer char-explodes into the written note; `tags` now takes one grammar on both spellings ([#51](https://github.com/Claudfather/Claudron/issues/51), part 1).** `capture --stdin` took the payload's `tags` value raw, so a JSON string (`"tags": "a,b"`) reached compose-time iteration and was walked character-by-character into the note (`tags: ["a", ",", "b"]`) — and a stray scalar (`"tags": 5`) crashed compose mid-write. The flag and the `--stdin` key now normalize through one `_tags_arg` door (the `source_type` both-spellings precedent): a string uses the documented flag grammar — comma-split, whitespace-stripped, empty segments dropped — an array is taken element-wise, and any other scalar is one tag via `schema._as_str_list`, matching the read side (#101). `new --tags` routes through the same door, so the flag also now strips padding and drops empty segments (previously `"a, b"` produced a literal `" b"` tag). Three fail-on-main pins cover string/array/scalar; the grammar is a contract row in documentation/specs/CLI_CONTRACT.md. Part 2 of #51 (`free_slug` near-dup widening) is deliberately not here — it pairs with the content-hash dedup work.

## 0.4.0 — 2026-07-23

### Added
- **`documentation/specs/CLI_CONTRACT.md` §Session-loop protocol** — the session loop is now
  contract text instead of two repos' changelog lore. It names the four roles
  and their owners (continuity is the front-end's; recall, the capture prompt,
  and sync are the engine's), states that the two SessionStart briefs
  **co-inject by design**, pins pull-before-recall, gives the recall brief's
  budget one stated limit, fixes the **single-prompt rule** and how the prompt
  is claimed, publishes the **hook-settings snippet shape** a composer renders
  against, and states the fail-open contract with its per-event timeout
  budgets. Doc-parity tests pin the role table to `HOOK_EVENTS`, the snippet to
  `settings_snippet()`, and the timeouts to their constants.
  (boundary program C2; contract #5)
- **`capture --source-url URL` and `--source-type {url,file,inline}`** (also the
  `source_url` / `source_type` keys of the `--stdin` JSON) write the SCHEMA.md
  optional fields of the same names. Both fields have been in the schema since
  v1; capture dropped them, so consumers folded provenance into a trailing body
  line — coupling themselves to how the recall brief picks a note's summary.
  Provenance now has a transport. `source_type` accepts only the schema's
  vocabulary, on both spellings — the flag and the `--stdin` key alike. Closes
  #44; `source_url` as a *dedup signal*, `last_verified`, and typed anchors
  remain #55's under EPIC #54. (boundary program C2, fork F7)

### Changed
- **The PreCompact capture prompt names no front-end.** It routes the agent
  through *its own* capture door, falling back to `claudron capture --stdin` —
  and it now says `--stdin` rather than demonstrating the `--body` string
  interpolation §capture forbids. The engine's rule is that it always prompts
  where its hook is installed and never sniffs for consumers; a front-end
  shipping its own prompt defers when it finds the engine's registered
  `hook pre-compact` entry. (boundary program C2, fork F1)

### Removed
- **The PreCompact plugin-install-tree glob is gone — the engine no longer
  sniffs for a front-end.** It was the engine's last piece of consumer-name
  sniffing (register rule R5); with it deleted, `hooks.py` names no consumer and
  the engine **always prompts** where its PreCompact hook is installed. The
  end-state test C2 wrote and skip-marked is now enabled. **Behavior change for
  co-installed hosts:** a host running both the engine's hook and a front-end
  that still prompts unconditionally now sees the engine's prompt too — a
  bounded double-prompt window until that front-end ships its defer, accepted
  deliberately (the reverse — both sides yielding so *nobody* prompts, silently
  — is the failure F1's ordering prevents). **Release ordering is mandatory:
  this removal must precede or accompany the front-end's defer release** — it is
  the release clauDNA #254's defer keys on. (boundary program, fork F1; #85;
  clauDNA #253/#254 is the waiting consumer)

## 0.3.0 — 2026-07-20

### Removed (breaking)
- **`CLAUDRON_VAULT` is no longer read.** The vault address resolves via
  `--vault` → `$CLAUDRON_VAULT_PATH` → walk-up, and nothing else. The name was
  a lower-precedence alias through 0.2.x; with both set and disagreeing, the
  engine and its consumers resolved *different vaults*, so it is cut rather
  than deprecated — an alias that is read at all keeps that hazard alive.
  There is no warning phase. **Migration:** rename the variable. The single
  softener, on stderr: whenever `CLAUDRON_VAULT` is set and the engine resolved
  something *else* — including a successful resolution and the session hooks —
  one line names the removal and the canonical name. The damaging case is not
  the failure but the silent success: 0.2.x would have used the vault the dead
  name points at, so an unwarned 0.3.0 would write notes into a different one.
  A dead name that agrees with what resolved stays silent. (boundary program
  C1, fork F3)

### Added
- **`documentation/specs/CLI_CONTRACT.md` grew the contracts it was missing.** §Environment is
  now the one normative, precedence-ordered statement of the vault address
  (§Flags defers to it); §Bridge file specifies the `.claudron` `vault=<path>`
  format as a *resolution artifact, not vault structure*; §Write guarantees
  states the cross-host ladder honestly — per-host serialized, cross-host
  eventually consistent with conflict quarantine, multi-writer exclusion out of
  scope by constraint — with its limits and named conflict surface. Previously
  these lived only in `locking.py` / `sync.py` docstrings and one `§Flags` line.
  (boundary program C1; contracts #3/#4/#6)
- **`documentation/guides/INTEGRATION.md`** — the vendor-neutral any-agent front door: install
  channels, engine detection (step 0), a runnable hello-world, the
  query-before / write-after loop, and a conformance checklist. Decision C
  cited this document as its mitigation; it had never been written. It is under
  `CLI_CONTRACT.md`'s change discipline. (boundary program C1, fork F5)
- **`status --json` reports `engine_version`** plus a documented stable field
  set (`root`, `total_docs`, `total_stale`, `tiers`, `fleets`, `projects`).
  This is the sanctioned capability probe: consumers read the engine's version
  off an envelope they already parse, instead of maintaining private detection
  ladders. (boundary program C1)
- The recall brief ends with a one-line discovery hint naming
  `claudron lookup` and `claudron capture --stdin`. Its cost is reserved
  *before* notes are laid out, so a budget-saturated brief still teaches the
  door — for any host running the engine's hooks, the brief is the in-context
  discovery channel. (boundary program C1)
- `claudron validate` gained a **directory-structure lens** beside its
  frontmatter lens: it audits a vault's shape against `VAULT-STRUCTURE.md`
  (codes `S1`–`S4`) through the existing `error`/`warning` model, so structure
  warnings honor `--strict` and appear in `--json` exactly like frontmatter
  findings. (P2, #33)
- `claudron validate --fix` — opt-in, **creation-only** structure repair
  (creates a fleet's missing `shared/`), contained inside the vault root
  (`is_relative_to` + symlink-escape rejection); never moves or deletes, and is
  idempotent. (P2, #33)
- `claudron/structure.py` — the pure `check_structure(vault)` audit + the
  guarded `fix_structure`; user-facing reserved names derive from
  `vault.SKIP_DIRS` (no second list), and the SCHEMA↔VAULT-STRUCTURE
  cross-reference is guarded by `TestDocParity`.
- **The wikilink graph** (E4's scale-free half; SQLite/FTS5 deferred).
  `resolve_wikilinks` is no longer a stub — it resolves `[[Target]]` per
  SCHEMA.md (title→alias→slug, case-insensitive; ambiguity → higher tier;
  unresolved links first-class). New **`claudron related <note>`** (wikilink
  neighbors, 1–2 hops, in/out/both direction) and **`claudron links
  [--broken] [--orphans]`** (unresolved links + orphan notes). (#65/#66)
- **Maturity lifecycle** (E5 PR1). **`claudron promote <note> --to
  draft|verified|canonical [--by]`** walks the trust axis with `promoted_by` /
  `promoted_at` provenance (demotion is the same verb; the human running it is
  the gate). `lookup` ranks canonical > verified > draft above tier; `claudron
  status` reports the maturity breakdown + `promoted_pct`. (#68)
- `claudron status` reports **index-vs-vault divergence** (missing / ghost /
  corrupt) — the silent-failure detector for the disposable index. (#62)

### Changed
- **Vault writes are now serialized and atomic.** Every mutator (`capture`,
  `capture --update`, `promote`, `sync`) holds a cross-process `flock` over its
  read→write→index critical section and writes via temp-then-`os.replace`, so
  concurrent fleet writes can't drop an index entry or leave a torn file. (#62)
- `claudron` resolves the vault via `--vault` → `$CLAUDRON_VAULT_PATH` →
  walk-up, now stated once and normatively in `documentation/specs/CLI_CONTRACT.md`
  §Environment and pinned to the resolver by a doc-parity test. Reading
  `CLAUDRON_VAULT_PATH` (the var Claudlobby emits per bot) makes the CLI the
  fleet's contract floor. (#62, #30)
- **`claudron plug` / `config` / `migrate` / `unplug`: the Claudlobby
  tree-shape walk is deprecated.** Resolving a consumer root by walking for a
  `library/` + `lib/` directory pair now emits a one-line stderr deprecation
  pointing at `--claudlobby <path>`; passing the flag is silent. Resolution
  behavior is unchanged — the walk still works, and its removal is a later
  release. (boundary program C1)
- The `capture` `--json` result carries **`written`** (true only when a note
  actually landed) so a wrapper branches on it, not the exit code — a
  `suggest_*` dedup route succeeds having written nothing. (#62)
- `claudron init` prints a `next: claudron validate` pointer; a fresh `init`
  then `validate` is a clean no-op.
- **PreCompact hook now defers to clauDNA when it is installed.** Both plugins
  register a PreCompact hook, and Claude Code fires all of them — so with
  clauDNA present the event was double-prompted for capture. `hook_pre_compact`
  now returns silently (exit 0, no block) when `_claudna_installed()`, letting
  clauDNA's hook own the single capture prompt (a bare `/claudna:capture`
  distills the session). Claudron-only installs are unchanged — they keep the
  prompt. This also drops the stale `/reflect` wording the clauDNA-aware branch
  carried (clauDNA retired `/reflect` into `/capture`), so no prompt references
  a skill that no longer exists.

### Fixed
- **Dedup is now content-aware, not title-only.** `find_duplicate` keyed solely
  on title/alias/slug, so byte-identical content re-captured under a different
  (or copy-mangled) title was silently written as a duplicate. Index entries now
  carry a title-independent body `content_hash` (`schema.content_fingerprint`),
  and dedup matches on it alongside the name set; an empty body yields no content
  signal and falls back to the name set. `index.json` schema bumps to `2` (a
  mismatch forces one rebuild). (#52)
- **Deleted notes no longer linger as ghost index entries.** mtime-forward
  staleness cannot see a deletion (a removed file leaves nothing newer), so a
  deleted note kept matching in dedup and lookup until the next `index --full`.
  `load_index` now prunes entries whose note is gone from disk and rewrites the
  index. (#52)
- **Index staleness is scoped to note tiers, not the whole vault tree.**
  `index_is_stale` walked `root.rglob("*.md")`, sweeping in a fleet's
  `runtime`/`library`/`voices` overlays — tens of thousands of never-indexed
  files — which held the index perpetually "stale" and forced a re-walk on every
  capture/lookup. It now walks only `note_tiers`, the same scope `build_index`
  indexes. (#52)

## 0.2.0 — 2026-07-09

**The SD card release** (roadmap E1+E2, EPIC #14): the schema contract and
the full personal session loop — recall at SessionStart, guarded capture,
git sync across machines, quarantined conflicts, fail-open hooks.

### Added
- `SCHEMA.md` — the ratified note schema (tri-repo SSOT): six types,
  per-type status vocabularies, the `status`/`maturity` axis split, closed
  error catalog E001–E007/W101–W107, wikilink grammar, referential-only
  boundary, `pack.yaml` v0 reservation. (#22)
- `documentation/specs/CLI_CONTRACT.md` — exit codes, `--json` envelope, channel
  discipline, command groups. (#22)
- `claudron validate [PATH] [--strict]` — schema linter: lenient adoption
  tier by default, strict authoring tier for engine/write paths; stable
  `Finding` structs in `--json` output; never mutates.
- `claudron/schema.py` — the executable schema: vocabularies bound to
  SCHEMA.md by a doc-parity test, `parse_note` (reports broken YAML instead
  of swallowing it), date handling that never crashes on near-dates.
- Reference vault (`examples/reference-vault/`) + fixture corpus with a
  typed expectation manifest. (#22)
- `_shared/planning/{active,completed}` joins the scaffold and the walked
  tiers — vault-level planning docs are now indexed and searchable
  (deliberately reverses #4). (#22)
- `claudron new <type> "<title>"` — scaffold a schema-valid note (passes
  `validate --strict` by construction): owner derived from
  `--owner`/git/`$USER`, per-type directory routing, YAML-safe quoting for
  titles/tags, slug-collision guard with `--force`, vault-containment and
  fleet-registration guards on `--project`/`--fleet`. (#24)
- `claudron init --adopt` backfills missing `updated` from file mtime —
  line-level insert, formatting preserved. (#24)
- `claudron recall` — the session-start context brief: always-loaded
  `CONVENTIONS.md`, project-tier notes (recency-first), shared matches
  behind an abstention floor (weak matches inject nothing); hard token
  budget; index-only on the implicit default. (#25)
- `claudron capture` + the write engine (`engine.py`) — one guarded write
  path (CLI, and E3's MCP door next): strict validation of the artifact,
  index-backed dedup that routes (`suggest_update`/`suggest_supersede`)
  instead of rejecting, `--update` addendums, `--stdin` JSON for bots;
  the write path maintains the index (no rebuild-per-write). (#26)
- `claudron sync` — commit → pull `--rebase` → push; conflicts left as
  markers and **quarantined** (stateless: excluded from search until the
  file is fixed); scan bounded to what the pull changed. (#27)
- The hook pack — SessionStart (bounded pull → recall brief), PreCompact
  (block-once capture prompt, clauDNA-aware), SessionEnd (bounded push);
  **fail-open by contract** (a hook never breaks a session); `claudron
  hooks install` prints or `--write`-merges the settings block
  (self-replacing on executable moves). (#27)
- `claudron init --personal` — the two-command bootstrap: vault + git repo
  + a smoke-tested first note (capture → recall proven at bootstrap) +
  machine-B one-liners. (#28)
- Vault scaffold travels: `.gitkeep` per tier leaf + the CONVENTIONS.md
  template at init (git drops empty dirs — a young vault's clone was
  undetectable). (#27)

### Changed (breaking)
- **Exit codes:** environment errors (no vault resolvable, no claudlobby
  root) now exit `3`; previously `2`. `2` is reserved for usage errors.
- **`--json` output:** `status`, `lookup`, `config`, `index`, `version`,
  and `init` now emit the standard envelope
  `{ok, command, data, warnings, errors}` — previously three ad-hoc
  shapes. Old payloads live under `data` unchanged:
  `status --json` `.total_docs` → `.data.total_docs`;
  `lookup --json` `.results` → `.data.results`;
  `config --json` `.vault` → `.data.vault`.
- **Channels:** diagnostics moved off stdout (`lookup` "no results",
  `index` progress, `status` index-state/warnings → stderr). stdout is
  payload-only — session hooks inject it verbatim.
- Ratified decisions (`status: ratified`) are now exempt from staleness
  *and* remain in default `lookup` results (previously the terminal-status
  set both aged and hid them — one set became two:
  `STALENESS_DONE`/`LOOKUP_EXCLUDED`).

### Fixed
- `claudron --vault X <cmd>` no longer loses the vault path on Python
  3.14 (argparse subparser defaults override top-level values; the
  subcommand `--vault` now uses `SUPPRESS`).
- Vault detection no longer matches case-insensitively on macOS —
  `/Users/Shared` made `detect()` treat `/Users` as a vault and walk the
  entire home directory.
- `CONVENTIONS.md` is no longer indexed/searched as a note (it is the
  always-loaded layer; `validate` budget-checks it instead).

## 0.1.0 — 2026-05-19

Initial extraction from Claudlobby (#1): vault detection/scaffolding,
two-tier lookup, JSON frontmatter index, plug/unplug/config/migrate,
fleet overlays.
