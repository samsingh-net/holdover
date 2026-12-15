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

from . import config, ops, report
from .classify import classify
from .ledger import ACTIVE, OPEN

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
    return f'python3 "{PLUGIN_ROOT / "bin" / "holdover"}"'


def _emit(payload: dict) -> None:
    sys.stdout.write(json.dumps(payload))
    sys.stdout.write("\n")


def _context(event_name: str, text: str) -> dict:
    return {"hookSpecificOutput": {"hookEventName": event_name, "additionalContext": text}}


def on_session_start(data: dict) -> None:
    settings = config.load(data.get("cwd"))
    if settings.disabled:
        return
    state = ops.ledger_for(settings).state()
    source = data.get("source", "startup")
    stale_days = float(settings["stale_days"])
    nudge_ids = []
    if settings["nudge_stale"] and source != "compact":
        # A few at a time: the rest come up at a later session start.
        nudge_ids = [a.id for a in report.nudge_targets(state, stale_days)][:min(5, int(settings["inject_limit"]))]
    text = report.session_start_context(
        state, int(settings["inject_limit"]), cli_command(), data.get("session_id"), source,
        stale_days=stale_days, nudge_ids=nudge_ids)
    if text:
        _emit(_context("SessionStart", text))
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


_WRITE_TOOLS = {"Write", "Edit", "MultiEdit", "NotebookEdit"}
# Commands that change files wherever they point. Only checked when the command
# names the ledger, so ordinary work is never slowed or refused.
_SHELL_WRITES = re.compile(
    r"(\btee\b|\bsed\b[^|;&]*\s-i|\bperl\b[^|;&]*\s-[a-z]*i|\brm\b|\bmv\b|\bcp\b|\btruncate\b|\bdd\b|"
    r"\bln\b|\bchmod\b|\brsync\b|\binstall\b|\bgit\s+(?:checkout|restore|reset|stash|clean|rm|mv)\b|"
    r"\bopen\([^)]*,\s*(?:mode\s*=\s*)?['\"][^'\"]*[wax+]|write_text|write_bytes|\.write\(|"
    r"writeFile|appendFile|Set-Content|Out-File|Add-Content|Remove-Item|Clear-Content|Move-Item|Copy-Item|"
    r"\[IO\.File\]::)", re.I)
_HARMLESS_REDIRECTS = re.compile(r"\d*>&\d|\d*>\s*/dev/null|\d*>\s*\$null|\d*>\s*NUL\b", re.I)


def _same_or_inside(path: Path, target: Path) -> bool:
    a = os.path.normcase(os.path.abspath(os.path.realpath(path)))
    b = os.path.normcase(os.path.abspath(os.path.realpath(target)))
    return a == b or a.startswith(b.rstrip("\\/") + os.sep)


def _protected(settings) -> tuple[list, list]:
    """Paths the agent may not write, and the names that flag a shell command."""
    ledger = settings.ledger_path
    paths = [ledger, ledger.with_suffix(".lock"), ledger.parent / config.CONFIG_NAME]
    names = [ledger.name]
    if ledger.parent.name == config.DIR_NAME:
        paths = [ledger.parent]          # the whole .holdover/ folder is Holdover'
        names.append(config.DIR_NAME)
    return paths, names


def _redirects_into(command: str, names: list) -> bool:
    for match in re.finditer(r">>?\s*(['\"]?)([^\s'\";|&]+)", command):
        if any(name.lower() in match.group(2).lower() for name in names):
            return True
    return False


def on_pre_tool(data: dict) -> None:
    """Refuse direct edits to the ledger; changes go through the CLI."""
    settings = config.load(data.get("cwd"))
    if settings.disabled:
        return
    tool = data.get("tool_name", "")
    tool_input = data.get("tool_input") or {}
    paths, names = _protected(settings)
    denied = False
    if tool in _WRITE_TOOLS:
        target = tool_input.get("file_path") or tool_input.get("notebook_path")
        if target:
            path = Path(target)
            if not path.is_absolute():
                path = Path(data.get("cwd") or settings.project_dir) / path
            denied = any(_same_or_inside(path, p) for p in paths)
    elif tool in {"Bash", "PowerShell"}:
        command = _HARMLESS_REDIRECTS.sub(" ", tool_input.get("command", ""))
        lowered = command.lower()
        mentions = any(name.lower() in lowered for name in names) or str(settings.ledger_path).lower() in lowered
        denied = mentions and (_redirects_into(command, names) or bool(_SHELL_WRITES.search(command)))
        if "holdover_test_clock" in lowered:
            _emit({"hookSpecificOutput": {
                "hookEventName": "PreToolUse",
                "permissionDecision": "deny",
                "permissionDecisionReason": (
                    "HOLDOVER_TEST_CLOCK is for Holdover's own tests and demo: it stamps ledger events with a "
                    "made-up time. Run Holdover without it."),
            }})
            return
    if denied:
        _emit({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "deny",
            "permissionDecisionReason": (
                "Holdover keeps the ledger append-only, so it can't be edited directly. "
                f"Use `{cli_command()}` (close, wait, drop, reopen) to change an ask, "
                f"and `{cli_command()} show <id>` or `list --json` to read it."),
        }})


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
