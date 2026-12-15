---
description: Show the asks ledger (status by default, or pass "list", "all", "stale", "digest", "projects", "stats", "verify", or an ask id like A-3)
argument-hint: "[list | all | stale | digest | projects | stats | verify | A-<n>]"
allowed-tools: Bash(holdover:*)
---

Show the person their asks ledger. Run exactly one command, chosen from the argument "$ARGUMENTS":

- empty: `holdover status`
- `list`: `holdover list`
- `all`: `holdover list --all`
- `stale`: `holdover stale`
- `digest`: `holdover digest --since 7d`
- `projects`: `holdover projects`
- `stats`: `holdover stats`
- `verify`: `holdover verify`
- an id such as `A-3` or `3`: `holdover show <id>`

Then reply in a few plain lines: what needs the person first (stale asks, anything waiting on them), what's open, and anything closed without verified proof. For `digest`, show the Markdown as it is. Don't change the ledger from this command.
