# Changelog

## 0.2.0 (unreleased)

- `holdover status`, now the default command: one screen of stale, open (with checklists), waiting and recently closed asks.
- Done-when checklists: `holdover expect A-3 --cmd ... --file ... --url ...`. `close` refuses until each item is met by proof Holdover observed; replacing the list needs a reason and stays on the record.
- Stale asks: `stale_days` (default 3) flags asks with no activity; the next session mentions them, once per stale period (`nudge_stale`); a nudge doesn't count as activity. `holdover stale` lists them; ages show at session start.
- `holdover digest --since 7d`: a Markdown or JSON summary of a window.
- `holdover projects`: open, waiting and stale counts across every project, from a local list of ledger paths in `~/.config/holdover/projects.json` (`--add`, `--scan`, `--prune`, `register` config, `HOLDOVER_NO_REGISTRY=1`).
- Fix: proof recorded before a `reopen` no longer counts toward closing the ask again.
- `HOLDOVER_NOW` pins the clock for reports, tests and demos.
- Hardening from two review passes: a reopened ask needs proof recorded after the reopen (also in `verify` and `export`); for each command, file or link only the newest check counts, with or without a checklist; checklist items match by hash, not by redacted text; turning a task with a checklist into a question is refused; `show` and `stats` list replaced checklists; config values of the wrong type fall back to defaults; malformed ledger lines can't crash a hook; `verify` flags pinned-clock events, future times and times that run backwards, and reports a broken chain before any `--rerun` preview; `HOLDOVER_NOW` no longer stamps events unless `HOLDOVER_TEST_CLOCK=1`, which the pre-tool hook refuses; ledger text is printed with control characters escaped; config numbers are bounded; a stray ledger above the git root no longer claims a project; nudges are capped at 5 per session.
- 124 tests.

## 0.1.0 (unreleased)

First working version (developed as "Receipts", renamed to Holdover because that name was taken): asks ledger with hash chain and file lock, four hooks (SessionStart, UserPromptSubmit, Stop, PreToolUse), the `holdover` CLI, the `/holdover` command, a skill for closing asks with proof, 66 tests and a scripted end-to-end demo.
