# Holdover

**An asks ledger for Claude Code: every request you make is logged, carried into the next session, and can't be called "done" without proof.**

Agents say "done" a lot. Sometimes the tests didn't run, the file was never written, or the second half of your message was quietly forgotten. Holdover keeps a small, append-only ledger of what you asked for, and the session can't end while one of your asks is still open and unproven.

A holdover is something left from before that still needs dealing with. That's every unfinished ask: Holdover keeps it in front of the agent until it's done, waiting on you, or dropped with a reason.

## What it does

- **Logs every ask.** Each prompt you type becomes an ask (`A-1`, `A-2`...). Acknowledgements ("ok", "thanks", "go") and messages from tools or other sessions aren't logged.
- **Gates "done" on proof.** When Claude tries to stop with your asks still open, the Stop hook sends it back with the list. It has three honest ways out: close the ask with proof, mark it waiting on you, or drop it with a reason.
- **Checks the proof itself.** `--cmd` proofs are run by Holdover, not trusted: exit 0 is verified, anything else keeps the ask open and is recorded. File proofs are hashed. Links are cited, or fetched with `--fetch` (a 2xx answer is verified; a redirect is cited).
- **Never traps a session.** After two blocks in a row (and at most six per prompt) it lets the session stop and tells you what's still open. Background work and scheduled wake-ups are never blocked.
- **Carries asks across sessions.** A new session starts with the open asks from earlier ones in its context. Older asks don't block it; Claude picks one up only when you ask, with `holdover claim`.
- **Answers questions.** A plain question ("what does X do?") is logged as a question and closed by the reply that answers it.
- **Holds "done" to what you asked for.** `holdover expect A-3 --cmd "pytest -q" --file dist/app.zip` writes down what done means; `close` refuses until every item passes, and loosening the list later is on the record with a reason.
- **Nudges about stale asks.** An ask with no activity for 3 days (configurable) is flagged, and the next session mentions it to you so you can finish, park or drop it. It asks once per stale period, not every session.
- **Shows you where things stand.** `holdover` alone prints one screen: stale, open, waiting, recently closed. `holdover digest --since 7d` writes a Markdown summary of the week. `holdover projects` sums up open asks across every project on your computer.
- **Is tamper-evident.** Every line carries the hash of the one before it, and Claude is blocked from editing the ledger directly. `holdover verify` checks the chain and re-checks the proof.

## What it looks like

From [`demo/transcript.txt`](demo/transcript.txt), produced by `python3 demo/run_demo.py`, which drives the real hooks with the same payloads Claude Code sends:

```text
[stop hook] BLOCKED the stop. Claude is told:
    You said this is done, but Holdover has no proof for: A-1 "Make slugify strip punctuation so
    the tests pass"; A-2 "Also add a README section on slugify". For each one, either close it with
    proof ..., mark it waiting on the person ..., or drop it with a reason ...

$ holdover close A-1 --cmd 'python3 -m unittest -q'
      [FAIL] cmd (failed): python3 -m unittest -q  -> exit 1, 0.06s
          | AssertionError: 'hi,-there!' != 'hi-there'
    holdover: A-1 stays open: `python3 -m unittest -q` exited 1

$ holdover close A-1 --cmd 'python3 -m unittest -q'      # after the real fix
    Closed A-1 with proof: Make slugify strip punctuation so the tests pass
      [ok ] cmd (verified): python3 -m unittest -q  -> exit 0, 0.06s
```

## Install

Holdover needs Python 3.9+ on your `PATH` as `python3` (the hooks call it). It has no dependencies. On Windows, check that `python3 --version` prints a version: the Microsoft Store placeholder of that name only opens the Store, and then the hooks quietly do nothing.

Try it for one session without installing:

```bash
claude --plugin-dir /path/to/holdover
```

Or add it as a local marketplace and install it (inside Claude Code):

```text
/plugin marketplace add /path/to/holdover
/plugin install holdover@holdover-local
```

While the plugin is enabled, its `bin/` folder is on the Bash tool's `PATH`, so Claude can run `holdover` directly. To use the CLI yourself, run `/path/to/holdover/bin/holdover` or add that folder to your `PATH`.

## Using it

Mostly you don't. Ask for things as usual. Run `/holdover` for the status screen, `/holdover stale` for asks that have gone quiet, `/holdover digest` for the week, `/holdover projects` for every project, `/holdover all` for everything, `/holdover stats` for the numbers, or `/holdover A-3` for one ask with its proof.

```text
Holdover: my-app
Open 1 · Waiting 1 · Stale 1 · Done with proof 1 (100% of done)

Stale (no activity for 3+ days):
  A-1    open 14d       Fix the login bug

Waiting:
  A-2    2h             Write the README  [on: need copy from Sam]

Recently closed:
  A-3    done 6h ago                Ship the export page
```

A few prompt prefixes help when the guess is wrong:

| Prefix | Effect |
|---|---|
| `!noask` | Don't log this message. |
| `!ask` | Log it as a task even if it looks like a question. |

### Commands

| Command | What it does |
|---|---|
| `holdover` / `holdover status [--days N] [--json]` | One screen: stale, open (with checklists), waiting, recently closed. |
| `holdover list [--all] [--json] [--owner SESSION]` | Open and waiting asks, one per line. |
| `holdover show A-3 [--json]` | One ask with its history and proof. |
| `holdover add "text" [--kind question] [--parent A-1]` | Log an ask by hand, or split one message into several asks. |
| `holdover close A-3 --cmd "..." --file PATH --url URL [--fetch]` | Close with proof. Every proof must pass. |
| `holdover close A-3 --note "..." --unverified` | Close with cited proof only. Counted separately in the stats. |
| `holdover expect A-3 --cmd "..." --file PATH --url URL` | Write down what done means. `close` refuses until every item is met by proof Holdover observed. `--replace --reason "..."` swaps the list. |
| `holdover evidence A-3 ...` | Attach proof without closing. |
| `holdover wait A-3 --reason "..."` | Waiting on you or someone else. Doesn't block the session. |
| `holdover drop A-3 --reason "..."` | Not doing it, and why. |
| `holdover reopen A-3 --reason "..."` | Reopen a waiting, done or dropped ask. |
| `holdover claim A-3` | Make an older ask this session's responsibility. |
| `holdover retype A-3 task` | Switch between task and question. Task to question needs `--reason`. |
| `holdover stats [--json]` | How often "done" came with proof. |
| `holdover verify [--rerun [--yes CODE]]` | Check the hash chain and that cited proof still holds. `--rerun` lists the commands it would run and a code; only `--yes` with that code runs them. |
| `holdover stale [--days N] [--json]` | Open or waiting asks with no activity for `stale_days`. |
| `holdover digest [--since 7d] [--json]` | Markdown summary of a window: asked, done with and without proof, dropped, waiting, still open. `--since` takes `24h`, `7d`, `2w` or a date. |
| `holdover projects [--add] [--scan FOLDER] [--prune] [--json]` | Open, waiting and stale counts for every project with a ledger on this computer. |
| `holdover export` | A Markdown table of every ask, for a PR or a status note. |

### Proof kinds

| Proof | Verified when |
|---|---|
| `--cmd "pytest -q"` | Holdover runs it in the project folder and it exits 0 within `cmd_timeout`. |
| `--file path` | The file exists; its size and SHA-256 are stored. A folder counts as cited, not verified. |
| `--url https://...` | Only with `--fetch` and a 2xx answer. A redirect, or no `--fetch`, is cited. |
| `--note "..."` | Never. Cited only, and needs `--unverified` to close. |

## Configuration

`holdover init` writes `.holdover/config.json`. Defaults:

```json
{
  "capture": true,
  "gate": true,
  "max_blocks": 2,
  "allow_unverified": true,
  "max_ask_chars": 1000,
  "cmd_timeout": 300,
  "inject_limit": 15,
  "stale_days": 3,
  "nudge_stale": true,
  "register": true,
  "skip_patterns": [],
  "extra_acks": []
}
```

`stale_days: 0` turns staleness off. `nudge_stale: false` keeps stale asks marked but stops the session-start nudge. `register: false` keeps the project out of the cross-project list.

Environment variables: `HOLDOVER_DISABLE=1` turns every hook off; `HOLDOVER_LEDGER=/path/file.jsonl` puts the ledger somewhere else; `HOLDOVER_HOME=/path` moves the cross-project list (default `~/.config/holdover/`, or `%APPDATA%\holdover` on Windows); `HOLDOVER_NO_REGISTRY=1` keeps every project off that list; `HOLDOVER_DEBUG=1` prints hook errors in full; `HOLDOVER_NOW=2026-12-01T09:00:00Z` pins the clock for reports. New events keep the real time unless `HOLDOVER_TEST_CLOCK=1` is also set (tests and the demo only). Events stamped that way are marked, the pre-tool hook refuses commands that set it, and `holdover verify` flags marked events, future times and times that run backwards. A config value of the wrong type or out of range falls back to its default.

## The ledger

`.holdover/ledger.jsonl` in your project: the nearest folder (up to the git root) whose `.holdover/` holds a ledger or config, else the git root. One JSON event per line: `open`, `evidence`, `expect`, `close`, `wait`, `drop`, `reopen`, `claim`, `retype`, `gate`, `nudge` (a stale reminder, which doesn't count as activity). Proof recorded before a `reopen` doesn't count toward closing the ask again, and for each command, file or link only its newest check counts. Each line stores `prev`, the SHA-256 of the line before it, so an edited or deleted line breaks the chain. Writes take a file lock, so parallel sessions are safe.

The folder is **git-ignored by default** (Holdover writes `.holdover/.gitignore` once), because it holds your prompts and command output. Delete that `.gitignore` if your team wants to share the ledger; Holdover won't put it back. (A repo you clone can't opt you out: until your computer has a ledger there, Holdover writes the `.gitignore` anyway.) On macOS and Linux the ledger is created readable by you only. Holdover refuses a `.holdover` folder or ledger that is a symbolic link or resolves outside the project, so a cloned repo can't send your prompts somewhere else.

### Across projects

The first time Holdover creates a project's ledger, it adds the ledger's path to `projects.json` in Holdover's settings folder (`~/.config/holdover/`; `%APPDATA%\holdover` on Windows). That file holds folder paths only, never asks, and stays on your computer. `holdover projects` reads each listed ledger (read-only) and prints open, waiting and stale counts, oldest open ask and share done with proof. `--add` lists the current project; `--scan FOLDER` finds ledgers made before you installed this version (up to 4 folders deep, skipping hidden and dependency folders and linked ledgers); `--prune` forgets ones that are gone. A damaged list is renamed to `projects.json.bad-<time>` and started fresh.

## The numbers

`holdover stats` reports what the ledger shows, nothing more: asks logged, done with verified proof, done unverified, dropped, stops blocked, "done" claims caught (the agent said it was done while an ask had no proof), gate overrides, and median time to done. The headline is **share done with proof**.

## Limits, honestly

- **Tamper-evident, not tamper-proof.** The hash chain shows edited, deleted or reordered lines. It can't tell a line appended by something outside Holdover from a real one, so a close only counts as verified when the ledger also holds a passing proof line. A forged proof line would pass that test too, which is why `verify --rerun` runs the commands again. Claude's file, shell and MCP write tools are refused when they target the ledger, and so are shell commands that name it, or reach it through a glob, unless Holdover can see they only read it. `--cmd` proofs follow the same rule. The check reads the command text, so it can miss a write it can't see (a script that opens the file, a variable that spells the path). Anything with shell access can still change a file some other way. Holdover keeps an honest agent honest; it is not a security boundary.
- **Ask detection is a heuristic.** It treats questions with no request in them as questions and everything else as tasks. Use `!noask`, `!ask`, `holdover retype` or `drop` when it guesses wrong.
- **A clarifying question isn't a stop reason.** If Claude ends a turn asking you something, it's told to mark the ask `wait` first.
- **Windows.** The tests and demo run on Windows, macOS and Linux in CI. `--cmd` proofs run in Git Bash when it's installed (the same shell as Claude's Bash tool), else in cmd.exe; `HOLDOVER_SHELL` names another bash. `bin/holdover.cmd` runs the CLI from cmd.exe or PowerShell. The hooks call `python3`; if that isn't a real Python, they fail open and Holdover does nothing.
- **Proof is only as good as the command.** `--cmd true` passes. The stats and `holdover show` make weak proof visible; they can't make it strong.

## Development

```bash
python3 -m unittest discover -s tests   # 148 tests, stdlib only (CI runs them on Windows, macOS and Linux)
python3 demo/run_demo.py                # end-to-end demo through the real hooks
claude plugin validate .
```

## License

MIT. See [LICENSE](LICENSE).
