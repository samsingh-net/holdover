---
name: receipts
description: How to work with the Receipts asks ledger. Use whenever Receipts has logged an ask (R-<n>), when the Stop hook says asks are still open, or when the person asks what's open, what got done, or for proof that something works.
---

# Working with the asks ledger

Receipts logs each request the person makes as an ask (`R-<n>`). An ask from
this session must be in one of three states before the session can end:

1. **Done, with proof Receipts can check.** Prefer a command that shows the
   result, because Receipts runs it itself and only accepts exit code 0:
   `receipts close R-3 --cmd "pytest tests/test_login.py -q"`.
   Other proof: `--file path/to/output` (Receipts hashes it) or
   `--url <link> --fetch` (Receipts fetches it). Pick proof that would fail if
   the work were wrong. `--cmd "true"` or a test that doesn't touch the change
   is not proof; the person reads the ledger.
2. **Waiting on someone**, with what you need:
   `receipts wait R-3 --reason "need the staging URL from the person"`.
3. **Dropped**, with an honest reason:
   `receipts drop R-3 --reason "the person said to skip it"`.

Rules:

- Never tell the person something is done unless `receipts close` succeeded
  without `--unverified`. If you could only cite proof (a note, an unfetched
  link), close with `--unverified` and say plainly that it's unverified.
- If a `--cmd` proof fails, the ask stays open. Fix the work, don't weaken the
  check.
- One message with several separate asks: `receipts add "<ask>" --parent R-3`
  for each, then `receipts drop R-3 --reason "split into R-4, R-5"`.
- Ending your turn with a question for the person? Mark the ask
  `receipts wait R-3 --reason "asked which database to use"` first.
- Older asks listed at session start don't block you. Pick one up with
  `receipts claim R-2` only when the person asks you to work on it.
- Never edit `.receipts/` files directly. The ledger is append-only and
  hash-chained; `receipts verify` shows any tampering.
