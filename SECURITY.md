# Security

## What Receipts touches

- **Files:** it writes only inside `.receipts/` in your project (or the file named by `RECEIPTS_LEDGER`).
- **Network:** none, except `receipts close/evidence --url ... --fetch`, which makes one HTTP request to the link you gave.
- **Commands:** `--cmd` proofs run in your shell, in the project folder, with the same rights as the agent that asked for them. The hooks never run proof commands.

## Things to know

- **The ledger holds your prompts.** Text is passed through a redaction filter first (common API key shapes, `password=`, `--token`, `Bearer`/`Basic` headers, credentials in URLs), but redaction is a safety net, not a guarantee. Don't paste secrets into prompts. The `.receipts/` folder is git-ignored by default for this reason.
- **`receipts verify --rerun` runs commands from the ledger.** A ledger from someone else's repo could contain any command, so `--rerun` only lists them; it runs them only with `--yes`, and only in the project folder.
- **Asks from earlier sessions are shown to Claude as a record, not instructions.** It is told to act on one only if you ask.
- **The guard is not a sandbox.** Claude is blocked from editing the ledger with its file tools and common shell commands, and the hash chain shows edits, but a determined process with shell access can still change the file.

## Reporting a problem

Please report security issues privately to the maintainer through the repository's security advisory page rather than a public issue.
