# Changelog

## 0.3.0 (unreleased)

Hardening from a Windows review and a security review, and Windows support.

- Windows: tests and demo pass in CI on Windows, macOS and Linux (Python 3.9 and 3.13). `--cmd` proofs run in Git Bash when found (`HOLDOVER_SHELL`, `CLAUDE_CODE_GIT_BASH_PATH`, then `bash` on PATH, never the WSL launcher), else cmd.exe, with `PYTHONIOENCODING=utf-8`. On a timeout, Windows proofs are stopped through a job object, so children Git Bash starts don't outlive it. New `bin/holdover.cmd`. Registry writes retry when Windows holds the file. The write guard understands Git Bash `/c/...` paths, `::$DATA` and trailing dots.
- Write guard rewritten (`holdover/guard.py`): a small shell parser, not text patterns. It reads quotes and escapes the way bash and PowerShell do, here-docs, comments, redirects, `$(...)`, backticks, `<(...)` and subshells (each checked as its own command), and nested shells (`sh -c`, `bash -c`, `eval`, `cmd /c`, `pwsh -Command`/`-EncodedCommand`, a here-doc piped to a shell). Globs (including `[^.]`, POSIX classes, and PowerShell's dot-file matching), brace expansion with ranges, `..`, `~`, `/` and `.` are expanded against the real folder, so a command that would reach the ledger, or a folder that holds it, is refused, while `rm logs/*.jsonl`, `sed 's/.*//'`, `find -name '*.pyc' -delete` and `pytest .` still pass. `cd` into the folder followed by a redirect, `git clean -x` (unless `-e .holdover` or a dry run), `git -C`, `git stash -a`, `git grep -O`, `git config`, `rg --pre`, `sort -o`, `rsync --delete`, `tar`, copies and moves into the ledger, `find -delete`/`-exec` and hard links are judged by what they'd do. Wrappers (`sudo`, `timeout`, `nice`, `env`, `npx`, `xargs`, `ForEach-Object`) are looked through, the guard follows `cd` (so `cd .. && rm -rf proj` is caught and `cd /tmp/x && rm -rf .` isn't), and a writer fed paths by a recursive lister (`grep -rl x . | xargs sed -i`, `sed -i ... $(grep -rl x .)`, `Get-ChildItem | Remove-Item`) is refused. A command the guard can't read (nested too deep) is refused, not let through. Each part of a chain is judged on its own, so `ls .holdover && npm test` or a commit message that mentions the folder passes. Only the plugin's own CLI (`bin/holdover` or `python -m holdover`) (found on PATH or by path) may name the ledger freely. `git add`/`commit`/`push`, `sort`, shell keywords and `tar --exclude=.holdover` are allowed. MCP tools that write files are checked too (the PreToolUse matcher now includes `mcp__.*`). `--cmd` proofs and checklist commands go through the same check, so a proof can't be used to get around the hook.
- Ledger trust: ask ids must be `A-<number>`, session ids one short printable line (no control or bidi characters), parents valid ids; a close counts as verified only when passing observed proof backs it. Bad bytes in the ledger no longer crash a read.
- Session start quotes each ask's text (escaped, in double quotes) and says it is data, not an instruction. C1 and Unicode bidi controls are escaped everywhere text is printed.
- `verify --rerun` now needs `--yes <code>` for the exact list it showed, and never runs from a broken chain.
- `/holdover` is pre-approved for read-only commands only (no more `Bash(holdover:*)`).
- Config: numbers outside their range are pulled to the nearest limit (`max_blocks` 1 to 10, `cmd_timeout` 1 to 3600, `inject_limit` 1 to 30). Skip patterns that are broken, over 200 characters or repeat a group that holds a repeat or a choice (`(a+)+`, `((a+))+`, `(a|aa)+`) are dropped one by one; at most 20 are kept. Session start tells you when the project's config turns capture or the gate off.
- A `.holdover` folder or ledger that is a symlink or resolves outside the project is refused, and session start says so; a cloned repo's `.gitignore-set` no longer stops the first `.gitignore`; new ledgers are mode 0600 on macOS and Linux.
- Redaction runs before output is cut to its tail, and catches `curl -u`/`-su`/`--user` in any case, URL signatures and keys (`sig=`, `X-Amz-Signature=`, `key=`; an OAuth `code=` is left alone), passwords with `@` in URLs, GitLab, npm, Hugging Face, SendGrid, webhook and Azure storage keys; name patterns are bounded so long hyphen runs stay fast.
- `--url --fetch` makes one request and doesn't follow redirects; a redirect counts as cited, only a 2xx as verified.
- When the plugin isn't loaded, the CLI hint uses the running Python instead of `python3`.
- 154 tests.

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
