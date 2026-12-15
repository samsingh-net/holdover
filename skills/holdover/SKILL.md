---
name: holdover
description: How to work with the Holdover asks ledger. Use whenever Holdover has logged an ask (A-<n>), when the Stop hook says asks are still open, or when the person asks what's open, what got done, or for proof that something works.
---

# Working with the asks ledger

Holdover logs each request the person makes as an ask (`A-<n>`). An ask from
this session must be in one of three states before the session can end:

1. **Done, with proof Holdover can check.** Prefer a command that shows the
   result, because Holdover runs it itself and only accepts exit code 0:
   `holdover close A-3 --cmd "pytest tests/test_login.py -q"`.
   Other proof: `--file path/to/output` (Holdover hashes it) or
   `--url <link> --fetch` (Holdover fetches it). Pick proof that would fail if
   the work were wrong. A command that always passes, or a test that doesn't touch the change,
   is not proof; the person reads the ledger.
2. **Waiting on someone**, with what you need:
   `holdover wait A-3 --reason "need the staging URL from the person"`.
3. **Dropped**, with an honest reason:
   `holdover drop A-3 --reason "the person said to skip it"`.

Rules:

- Never tell the person something is done unless `holdover close` succeeded
  without `--unverified`. If you could only cite proof (a note, an unfetched
  link), close with `--unverified` and say plainly that it's unverified.
- If a `--cmd` proof fails, the ask stays open. Fix the work, don't weaken the
  check.
- When the request says how it will be judged ("tests pass", "the PDF exists",
  "the page loads"), write that down before you start:
  `holdover expect A-3 --cmd "pytest -q" --file dist/report.pdf`. Close is
  then held to every item on that list. Don't loosen it with `--replace`
  unless the person changed what they want, and say why in `--reason`.
- Proof recorded before an ask was reopened doesn't count; close it with new
  proof.
- At session start Holdover may say some asks are stale. Mention them to the
  person once, in a line, so they can decide; don't start on them unasked.
- One message with several separate asks: `holdover add "<ask>" --parent A-3`
  for each, then `holdover drop A-3 --reason "split into A-4, A-5"`.
- Ending your turn with a question for the person? Mark the ask
  `holdover wait A-3 --reason "asked which database to use"` first.
- Older asks listed at session start don't block you. Pick one up with
  `holdover claim A-2` only when the person asks you to work on it.
- Never edit `.holdover/` files directly. The ledger is append-only and
  hash-chained; `holdover verify` shows any tampering.
