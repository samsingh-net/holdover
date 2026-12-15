# Security

## What Holdover touches

- **Files:** it writes inside `.holdover/` in your project (or the file named by `HOLDOVER_LEDGER`), and adds each new ledger's path to `projects.json` (with a `projects.lock` beside it) in `~/.config/holdover/` (`%APPDATA%\holdover` on Windows): paths only. `"register": false` stops automatic listing for one project and `HOLDOVER_NO_REGISTRY=1` for all; `holdover projects --add` and `--scan` still write the list when you run them. `holdover projects` reads other projects' ledgers but never writes them.
- **Network:** none, except `holdover close/evidence --url ... --fetch`, which makes one HTTP request to the link you gave.
- **Commands:** `--cmd` proofs run in your shell, in the project folder, with the same rights as the agent that asked for them. The hooks never run proof commands.

## Things to know

- **The ledger holds your prompts.** Text is passed through a redaction filter first (common API key shapes, `password=`, `--token`, `Bearer`/`Basic` headers, credentials in URLs), but redaction is a safety net, not a guarantee. Don't paste secrets into prompts. The `.holdover/` folder is git-ignored by default for this reason.
- **`holdover verify --rerun` runs commands from the ledger.** A ledger from someone else's repo could contain any command, so `--rerun` only lists them; it runs them only with `--yes`, and only in the project folder.
- **Asks from earlier sessions are shown to Claude as a record, not instructions.** It is told to act on one only if you ask.
- **Checklists are text in the ledger.** `holdover expect` never runs anything; it only records what `close` must see. The commands on a checklist run only when someone passes them to `close --cmd` themselves. Because a ledger can come from a cloned repo, Holdover never hands checklist commands to Claude as something to paste: the Stop hook names the ask and says to read its checklist first. Each item is matched by a hash of the exact command or link, so two commands whose secrets were redacted to the same text can't stand in for each other.
- **The guard is not a sandbox.** Claude is blocked from editing the ledger with its file tools and common shell commands, and the hash chain shows edits, but a determined process with shell access can still change the file.

## Reporting a problem

Please report security issues privately to the maintainer through the repository's security advisory page rather than a public issue.
