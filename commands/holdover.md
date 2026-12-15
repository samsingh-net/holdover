---
description: Show the asks ledger (open asks, or pass "all", "stats", "verify", or an ask id like A-3)
argument-hint: "[all | stats | verify | A-<n>]"
allowed-tools: Bash(holdover:*)
---

Show the person their asks ledger. Run exactly one command, chosen from the argument "$ARGUMENTS":

- empty: `holdover list`
- `all`: `holdover list --all`
- `stats`: `holdover stats`
- `verify`: `holdover verify`
- an id such as `A-3` or `3`: `holdover show <id>`

Then reply in a few plain lines: what's open, what's waiting and on whom, and anything closed without verified proof. Don't change the ledger from this command.
