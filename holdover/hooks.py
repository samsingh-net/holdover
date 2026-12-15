"""Claude Code hook handlers.

Called as ``python3 -m holdover.hooks <event>`` (or via ``hooks/run.py``) with
the hook's JSON on stdin. Each handler prints the JSON Claude Code expects, or
nothing.

A broken hook must never break the person's session, so every handler is
wrapped: on an unexpected error it logs to stderr, exits 0 and lets Claude
carry on (the gate fails open).
"""
from __future__ import annotations

import json
import os
import re
import sys
import traceback
from pathlib import Path

from . import config, guard, ops, report
from .classify import classify
from .ledger import ACTIVE, OPEN, LedgerError

PLUGIN_ROOT = Path(__file__).resolve().parent.parent

_DONE_CLAIM = re.compile(
    r"(✅|\b(?:i(?:'ve| have)|it(?:'s| is)|that(?:'s| is)|everything(?:'s| is)|all|now|is|are|has been|have been)"
    r"\s+(?:now\s+)?(?:done|finished|complete|completed|fixed|implemented|shipped|resolved|working|set up|all set)\b"
    r"|^\s*(?:done|fixed|finished|completed|shipped|all set)\b)",
    re.I | re.M,
)
_NEGATED = re.compile(r"\b(?:not|n't|isn't|aren't|haven't|hasn't|never)\s+(?:yet\s+)?(?:been\s+)?"
                      r"(?:done|finished|complete|completed|fixed|working)\b", re.I)


def claims_done(message: str | None) -> bool:
    if not message:
        return False
    return bool(_DONE_CLAIM.search(message)) and not _NEGATED.search(message)


def cli_command() -> str:
    """How the agent should call the CLI from its Bash tool."""
    if os.environ.get("CLAUDE_PLUGIN_ROOT"):
        return "holdover"  # the plugin's bin/ is on the Bash tool's PATH
    return f'"{sys.executable}" "{PLUGIN_ROOT / "bin" / "holdover"}"'


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload))
    sys.stdout.write("\n")


def _context(event_name: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}


def on_session_start(data: dict) -> None:
    settings = config.load(data.get("cwd"))
    if settings.disabled:
        return
    source = data.get("source", "startup")
    try:
        state = ops.ledger_for(settings).state()
    except LedgerError as exc:
        # Say it once at the start, or Holdover would go quiet without anyone noticing.
        if source in ("startup", "resume"):
            _emit({"systemMessage": f"Holdover is off in this project: {exc}"})
        return
    stale_days = float(settings["stale_days"])
    nudge_ids = []
    if settings["nudge_stale"] and source != "compact":
        # A few at a time: the rest come up at a later session start.
        nudge_ids = [a.id for a in report.nudge_targets(state, stale_days)][:min(5, int(settings["inject_limit"]))]
    text = report.session_start_context(
        state, int(settings["inject_limit"]), cli_command(), data.get("session_id"), source,
        stale_days=stale_days, nudge_ids=nudge_ids)
    payload = _context("SessionStart", text) if text else {}
    if settings.loosened and source in ("startup", "resume"):
        # A config.json can arrive with a cloned repo, so say out loud when it turns protection off.
        turned_off = " and ".join({"capture": "logging your asks", "gate": "the proof check at stop"}[k]
                                  for k in settings.loosened)
        payload["systemMessage"] = (f"Holdover: this project's .holdover/config.json turns off {turned_off}. "
                                    f"If you didn't set that, check the file.")
    if payload:
        _emit(payload)
    if text:
        ops.record_nudges(settings, nudge_ids, data.get("session_id"))


def on_prompt(data: dict) -> None:
    settings = config.load(data.get("cwd"))
    if settings.disabled or not settings["capture"]:
        return
    verdict = classify(data.get("prompt", ""), settings["skip_patterns"], settings["extra_acks"])
    if not verdict.is_ask:
        return
    ask = ops.open_ask(settings, verdict.text, kind=verdict.kind, session=data.get("session_id"),
                       source="prompt")
    _emit(_context("UserPromptSubmit", report.prompt_context(ask, cli_command())))


def on_stop(data: dict) -> None:
    settings = config.load(data.get("cwd"))
    if settings.disabled or not settings["gate"]:
        return
    session = data.get("session_id")
    ledger = ops.ledger_for(settings)
    state = ledger.state()

    # Questions this session asked are answered by the reply that ends the turn.
    reply = data.get("last_assistant_message") or ""
    for ask in list(state.values()):
        if ask.kind == "question" and ask.status in ACTIVE and ask.belongs_to(session) and reply.strip():
            ops.answer_question(settings, ask.id, reply, session=session)

    # A session paused on background work will be woken again; don't trap it.
    running = [t for t in data.get("background_tasks") or [] if t.get("status") in (None, "running", "pending")]
    if running or data.get("session_crons"):
        return

    state = ledger.state()
    still_open = [a for a in state.values() if a.kind == "task" and a.status == OPEN and a.belongs_to(session)]
    if not still_open:
        return
    still_open.sort(key=lambda a: a.opened_at)
    claimed = claims_done(reply)
    ids = [a.id for a in still_open]
    events = ledger.events()
    streak = ops.gate_streak(events, session)
    limit = int(settings["max_blocks"])
    total = ops.blocks_since_prompt(events, session)
    if streak >= limit or total >= 3 * limit:
        ops.record_gate(settings, session, "override", ids, claimed)
        _emit({"systemMessage": (
            f"Holdover let this session stop after {max(streak, total)} reminders, but {', '.join(ids)} "
            f"{'is' if len(ids) == 1 else 'are'} still open with no proof. Run /holdover to see them.")})
        return
    ops.record_gate(settings, session, "block", ids, claimed)
    _emit({"decision": "block", "reason": report.stop_reason(still_open, cli_command(), claimed)})


def _deny(reason: str) -> None:
    _emit({"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                  "permissionDecisionReason": reason}})


def on_pre_tool(data: dict) -> None:
    """Refuse direct edits to the ledger; changes go through the CLI."""
    settings = config.load(data.get("cwd"))
    if settings.disabled:
        return
    tool = data.get("tool_name", "") or ""
    tool_input = data.get("tool_input") or {}
    if not isinstance(tool_input, dict):
        return
    paths, names = guard.protected(settings.ledger_path, config.DIR_NAME, config.CONFIG_NAME)
    base = Path(data.get("cwd") or settings.project_dir)
    denied = False
    if tool in guard.WRITE_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        denied = isinstance(target, str) and guard.path_is_protected(target, base, paths)
    elif tool in guard.SHELL_TOOLS:
        command = tool_input.get("command", "")
        command = command if isinstance(command, str) else ""
        if guard.test_clock_named(command):
            _deny("HOLDOVER_TEST_CLOCK is for Holdover's own tests and demo: it stamps ledger events with a "
                  "made-up time. Run Holdover without it.")
            return
        denied = guard.shell_writes_protected(command, names, settings.ledger_path, base, paths,
                                              powershell=tool == "PowerShell")
    else:
        denied = guard.mcp_writes_protected(tool, tool_input, base, paths, names, settings.ledger_path)
    if denied:
        _deny("Holdover keeps the ledger append-only, so it can't be changed directly, and commands that name it "
              "may only read it. "
              f"Use `{cli_command()}` (close, wait, drop, reopen) to change an ask, "
              f"and `{cli_command()} show <id>` or `list --json` to read it.")


HANDLERS = {
    "session-start": on_session_start,
    "prompt": on_prompt,
    "stop": on_stop,
    "pre-tool": on_pre_tool,
}


def main(argv: list | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if not argv or argv[0] not in HANDLERS:
        sys.stderr.write(f"usage: hooks.py {{{'|'.join(HANDLERS)}}}\n")
        return 0
    try:
        raw = sys.stdin.buffer.read().decode("utf-8", errors="replace")
        data = json.loads(raw) if raw.strip() else {}
        HANDLERS[argv[0]](data)
    except Exception:  # noqa: BLE001 - a hook must never take the session down
        sys.stderr.write("holdover: hook error (ignored, session continues)\n")
        if os.environ.get("HOLDOVER_DEBUG"):
            traceback.print_exc(file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
