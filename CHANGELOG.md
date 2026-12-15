# Changelog

## 0.3.0 (unreleased)

Hardening from a Windows review and a security review, and Windows support.

- Windows: tests and demo pass in CI on Windows, macOS and Linux (Python 3.9 and 3.13). `--cmd` proofs run in Git Bash when found (`HOLDOVER_SHELL`, `CLAUDE_CODE_GIT_BASH_PATH`, then `bash` on PATH, never the WSL launcher), else cmd.exe, with `PYTHONIOENCODING=utf-8`. New `bin/holdover.cmd`. Registry writes retry when Windows holds the file. The write guard understands Git Bash `/c/...` paths, `::$DATA` and trailing dots.
- Write guard rewritten as an allowlist (`holdover/guard.py`): a shell command that names the ledger is refused unless Holdover can see it only reads it. Catches cmd.exe and PowerShell deletes, quoting tricks (`.hold''over`), globs (`.h*/l*.jsonl`, expanded against the real folder so `rm logs/*.jsonl` and `sed 's/.*//'` still pass), brace expansion, `$(...)`, backticks and `<(...)` next to the ledger, `git clean -x`, `--output=` and `sort -o`, `>|`, `sed --in-place`, `find -delete` and hard links. `git add`/`commit`/`push`, `sort`, shell keywords and `tar --exclude=.holdover` are no longer refused. MCP tools that write files are checked too (the PreToolUse matcher now includes `mcp__.*`). `--cmd` proofs and checklist commands go through the same check, so a proof can't be used to get around the hook.
- Ledger trust: ask ids must be `A-<number>`, session ids one short printable line, parents valid ids; a close counts as verified only when passing observed proof backs it. Bad bytes in the ledger no longer crash a read.
- Session start quotes each ask's text (escaped, in double quotes) and says it is data, not an instruction. C1 and Unicode bidi controls are escaped everywhere text is printed.
- `verify --rerun` now needs `--yes <code>` for the exact list it showed, and never runs from a broken chain.
- `/holdover` is pre-approved for read-only commands only (no more `Bash(holdover:*)`).
- Config: numbers outside their range are pulled to the nearest limit (`max_blocks` 1 to 10, `cmd_timeout` 1 to 3600, `inject_limit` 1 to 30). Skip patterns that are broken, over 200 characters or repeat a repeated group (`(a+)+`) are dropped one by one; at most 20 are kept. Session start tells you when the project's config turns capture or the gate off.
- A `.holdover` folder or ledger that is a symlink or resolves outside the project is refused, and session start says so; a cloned repo's `.gitignore-set` no longer stops the first `.gitignore`; new ledgers are mode 0600 on macOS and Linux.
- Redaction runs before output is cut to its tail, and catches `curl -u`/`--user`, URL signatures and keys (`sig=`, `X-Amz-Signature=`, `key=`; an OAuth `code=` is left alone), passwords with `@` in URLs, GitLab, npm, Hugging Face, SendGrid, webhook and Azure storage keys; name patterns are bounded so long hyphen runs stay fast.
- `--url --fetch` makes one request and doesn't follow redirects; a redirect counts as cited, only a 2xx as verified.
- When the plugin isn't loaded, the CLI hint uses the running Python instead of `python3`.
- 153 tests.

## 0.2.0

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
