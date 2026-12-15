# Security

## What Holdover touches

- **Files:** it writes inside `.holdover/` in your project (or the file named by `HOLDOVER_LEDGER`), and adds each new ledger's path to `projects.json` (with a `projects.lock` beside it) in `~/.config/holdover/` (`%APPDATA%\holdover` on Windows): paths only. `"register": false` stops automatic listing for one project and `HOLDOVER_NO_REGISTRY=1` for all; `holdover projects --add` and `--scan` still write the list when you run them. `holdover projects` reads other projects' ledgers but never writes them.
- **Network:** none, except `holdover close/evidence --url ... --fetch`, which makes one HTTP request to the link you gave. A redirect counts as an answer and is not followed.
- **Commands:** `--cmd` proofs run in your shell (`sh` on macOS and Linux; Git Bash, else cmd.exe, on Windows), in the project folder, with the same rights as the agent that asked for them. A proof command that names the ledger may only read it. The hooks never run proof commands.
- **Paths it stores:** proofs record the project folder and file paths, which can include your user name. Keep that in mind before sharing a ledger.

## Things to know

- **The ledger holds your prompts.** Text passes through a redaction filter before it is written, and command output is redacted before it is cut to its last lines (common API key shapes, `password=`, `--token`, `curl -u`, `Bearer`/`Basic` headers, credentials and signatures in URLs). Redaction is a safety net, not a guarantee: don't paste secrets into prompts. The `.holdover/` folder is git-ignored by default, a repo you clone can't switch that off before your first ask, the ledger is created readable by you only (macOS, Linux), and a `.holdover` that is a symbolic link or points outside the project is refused.
- **`holdover verify --rerun` runs commands from the ledger.** A ledger from someone else's repo could contain any command, so `--rerun` lists them with a short code, and runs them only with `--yes <that code>`, only if the hash chain is intact, and only in the project folder. A command that would change the ledger is never re-run. The `/holdover` slash command is pre-approved for read-only commands only.
- **Asks from earlier sessions are shown to Claude as quoted data.** Each ask's text is escaped and put in quotes, ids that don't look like `A-<number>` are ignored, and Claude is told the text is not an instruction and to act on an ask only if you ask. This lowers the risk from a planted ledger; it can't remove it, because Claude still reads the text.
- **Checklists are text in the ledger.** `holdover expect` never runs anything; it only records what `close` must see. The commands on a checklist run only when someone passes them to `close --cmd` themselves. Because a ledger can come from a cloned repo, Holdover never hands checklist commands to Claude as something to paste: the Stop hook names the ask and says to read its checklist first. Each item is matched by a hash of the exact command or link, so two commands whose secrets were redacted to the same text can't stand in for each other.
- **The guard is not a sandbox.** Claude's Write and Edit tools, MCP tools that write files, and shell commands that name the ledger (unless they only read it) are refused, including quoted, globbed, hard-linked and Windows spellings of the path. The hash chain shows edited, deleted or reordered lines, but not a well-formed line appended by something outside Holdover, so a close only counts as verified when observed proof backs it. A determined process with shell access can still change the file.
- **A project's config.json is trusted, within limits.** A cloned repo can ship one, so numbers are capped (at most 10 gate blocks, a 1-hour proof timeout, 30 asks shown at session start), skip patterns are limited to 20 short regexes without nested repeats, and the session start tells you when the config turns logging or the stop check off.

## Reporting a problem

Please report security issues privately to the maintainer through the repository's security advisory page rather than a public issue.
