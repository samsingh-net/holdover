---
description: Show the asks ledger (open asks, or pass "all", "stats", "verify", or an ask id like R-3)
argument-hint: "[all | stats | verify | R-<n>]"
allowed-tools: Bash(receipts:*)
---

Show the person their asks ledger. Run exactly one command, chosen from the argument "$ARGUMENTS":

- empty: `receipts list`
- `all`: `receipts list --all`
- `stats`: `receipts stats`
- `verify`: `receipts verify`
- an id such as `R-3` or `3`: `receipts show <id>`

Then reply in a few plain lines: what's open, what's waiting and on whom, and anything closed without verified proof. Don't change the ledger from this command.
