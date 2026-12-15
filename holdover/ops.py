"""Operations on asks. The hooks and the CLI both go through these."""
from __future__ import annotations

from pathlib import Path

from . import checklist
from . import evidence as ev
from . import registry
from .config import Settings
from .ledger import ACTIVE, DONE, DROPPED, OPEN, WAITING, Ask, Ledger, LedgerError, normalize_id
from .redact import redact


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def ledger_for(settings: Settings) -> Ledger:
    return Ledger(settings.ledger_path, None if settings.custom_ledger else settings.project_dir)


def open_ask(settings: Settings, text: str, kind: str = "task", session: str | None = None,
             source: str = "prompt", parent: str | None = None) -> Ask:
    if kind not in {"task", "question"}:
        raise LedgerError("kind must be task or question")
    cleaned = _clip(redact(text), int(settings["max_ask_chars"]))
    if not cleaned:
        raise LedgerError("an ask needs some text")
    ledger = ledger_for(settings)
    with ledger.transaction() as txn:
        if parent:
            txn.get(parent)
            parent = normalize_id(parent)
        ask_id = txn.next_id()
        txn.append({"event": "open", "id": ask_id, "text": cleaned, "kind": kind,
                    "session": session, "source": source, "parent": parent})
        ask = txn.state[ask_id]
    if settings["register"] and not registry.disabled():
        registry.add(ledger.path, settings.project_dir)
    return ask


def expect_ask(settings: Settings, ask_id: str, checks: list, session: str | None = None,
               replace: bool = False, reason: str | None = None) -> Ask:
    """Add "done when" checks to an ask, or replace its list (which needs a reason)."""
    reason = redact((reason or "").strip())
    if replace and not reason:
        raise LedgerError("replacing a checklist needs --reason (it loosens or changes what 'done' means)")
    if not checks and not replace:
        raise LedgerError("give at least one --cmd, --file or --url to expect")
    for check in checks:
        if check.get("type") == "cmd":
            refuse_guarded(settings, check.get("command", ""))
    with ledger_for(settings).transaction() as txn:
        ask = txn.get(ask_id)
        if ask.status not in ACTIVE:
            raise LedgerError(f"can't change the checklist of {ask.id}: it is {ask.status}")
        if ask.kind != "task":
            raise LedgerError(f"{ask.id} is a question; retype it to a task before giving it a checklist")
        txn.append({"event": "expect", "id": ask.id, "checks": checks, "replace": bool(replace),
                    "session": session, "reason": reason or None})
        return txn.state[ask.id]


def record_nudges(settings: Settings, ask_ids: list, session: str | None = None) -> None:
    """Note that Claude was asked to mention these stale asks, so the next session doesn't repeat it."""
    if not ask_ids:
        return
    with ledger_for(settings).transaction() as txn:
        for ask_id in ask_ids:
            if ask_id in txn.state:
                txn.append({"event": "nudge", "id": ask_id, "session": session})


def add_proofs(settings: Settings, ask_id: str, proofs: list, session: str | None = None) -> Ask:
    with ledger_for(settings).transaction() as txn:
        ask = txn.get(ask_id)
        for proof in proofs:
            txn.append({"event": "evidence", "id": ask.id, "proof": proof, "session": session})
        return txn.state[ask.id]


def close_ask(settings: Settings, ask_id: str, proofs: list, session: str | None = None,
              allow_unverified: bool = False, reason: str | None = None) -> Ask:
    """Record the proofs, then close the ask if they hold up.

    Failed proofs are still written down (the attempt is part of the record),
    but the ask stays open. An ask closes as verified when at least one proof
    was observed by Holdover itself; otherwise it needs ``allow_unverified``.
    """
    with ledger_for(settings).transaction() as txn:
        ask = txn.get(ask_id)
        if ask.status not in ACTIVE:
            raise LedgerError(f"{ask.id} is already {ask.status}")
        for proof in proofs:
            txn.append({"event": "evidence", "id": ask.id, "proof": proof, "session": session})
        ask = txn.state[ask.id]
        # Proof from before a reopen doesn't count: the ask was reopened because it wasn't done.
        # For each command, file or link, only its newest check counts: a pass that
        # later failed is no longer proof.
        latest = checklist.latest_by_target(ask)
        newest = {id(p) for p in latest.values()}
        good = [p for p in ask.fresh if p.get("ok")
                and (checklist.target_of(p) is None or id(p) in newest)]
        failed_now = [p for p in proofs if not p.get("ok")]
        if failed_now:
            raise LedgerError(f"{ask.id} stays open: {describe_failure(failed_now[0])}")
        failed_since = [p for p in latest.values() if not p.get("ok")]
        if failed_since:
            raise LedgerError(f"{ask.id} stays open: its latest check failed ({describe_failure(failed_since[0])}). "
                              f"Run it again once it passes.")
        unmet = checklist.missing(ask)
        if unmet:
            listed = "; ".join(checklist.label(c) for c in unmet)
            raise LedgerError(f"{ask.id} stays open: its checklist still needs {listed}")
        if not good:
            raise LedgerError(f"{ask.id} has no proof yet. Add --cmd, --file, --url or --note.")
        verified = any(p.get("verified") for p in good)
        if not verified:
            if not settings["allow_unverified"]:
                raise LedgerError(f"{ask.id} needs proof Holdover can check (--cmd, --file, or --url with --fetch).")
            if not allow_unverified:
                raise LedgerError(
                    f"{ask.id} only has cited proof (a link or a note). Re-run with --unverified "
                    "to close it as done-but-unverified, or add --cmd/--file proof.")
        txn.append({"event": "close", "id": ask.id, "verified": verified, "session": session,
                    "reason": redact(reason) if reason else None})
        return txn.state[ask.id]


def describe_failure(proof: dict) -> str:
    kind = proof.get("type")
    if kind == "cmd":
        if proof.get("timed_out"):
            return f"`{proof.get('command')}` timed out"
        return f"`{proof.get('command')}` exited {proof.get('exit_code')}"
    if kind == "file":
        return f"{proof.get('display') or proof.get('path')} {proof.get('error', 'is empty')}"
    if kind == "url":
        return f"{proof.get('url')}: {proof.get('error') or 'status ' + str(proof.get('status'))}"
    return "the note is empty"


def _transition(settings: Settings, ask_id: str, event: str, allowed: tuple, session: str | None,
                reason: str | None, need_reason: bool = True) -> Ask:
    if need_reason and not (reason and reason.strip()):
        raise LedgerError(f"{event} needs --reason")
    with ledger_for(settings).transaction() as txn:
        ask = txn.get(ask_id)
        if ask.status not in allowed:
            raise LedgerError(f"can't {event} {ask.id}: it is {ask.status}")
        txn.append({"event": event, "id": ask.id, "session": session,
                    "reason": redact(reason.strip()) if reason else None})
        return txn.state[ask.id]


def wait_ask(settings, ask_id, reason, session=None):
    return _transition(settings, ask_id, "wait", (OPEN,), session, reason)


def drop_ask(settings, ask_id, reason, session=None):
    return _transition(settings, ask_id, "drop", (OPEN, WAITING), session, reason)


def reopen_ask(settings, ask_id, reason, session=None):
    return _transition(settings, ask_id, "reopen", (WAITING, DONE, DROPPED), session, reason)


def claim_ask(settings, ask_id, session):
    if not session:
        raise LedgerError("claim needs a session id (run it from inside a Claude Code session, or pass --session)")
    with ledger_for(settings).transaction() as txn:
        ask = txn.get(ask_id)
        if ask.status not in ACTIVE:
            raise LedgerError(f"can't claim {ask.id}: it is {ask.status}")
        if ask.belongs_to(session):
            return ask
        txn.append({"event": "claim", "id": ask.id, "session": session})
        return txn.state[ask.id]


def retype_ask(settings, ask_id, kind, session=None, reason=None):
    if kind not in {"task", "question"}:
        raise LedgerError("kind must be task or question")
    reason = redact((reason or "").strip())
    with ledger_for(settings).transaction() as txn:
        ask = txn.get(ask_id)
        if ask.status not in ACTIVE:
            raise LedgerError(f"can't retype {ask.id}: it is {ask.status}")
        if ask.kind == kind:
            return ask
        if kind == "question" and not reason:
            # A question closes itself on the next reply, so this needs a stated reason.
            raise LedgerError(f"turning {ask.id} into a question needs --reason")
        if kind == "question" and ask.expects:
            raise LedgerError(f"{ask.id} has a done-when checklist; a question would close without it. "
                              f"Clear it first with `expect {ask.id} --replace --reason \"...\"`")
        txn.append({"event": "retype", "id": ask.id, "kind": kind, "session": session, "reason": reason or None})
        return txn.state[ask.id]


def answer_question(settings, ask_id, reply_text, session=None):
    """Close a question with the answer Claude gave as its (cited) proof."""
    with ledger_for(settings).transaction() as txn:
        ask = txn.get(ask_id)
        if ask.kind != "question" or ask.status not in ACTIVE:
            return ask
        txn.append({"event": "evidence", "id": ask.id, "proof": ev.make_reply(reply_text), "session": session})
        txn.append({"event": "close", "id": ask.id, "verified": False, "session": session,
                    "reason": "answered"})
        return txn.state[ask.id]


def record_gate(settings: Settings, session: str | None, action: str, ids: list, claimed_done: bool) -> None:
    with ledger_for(settings).transaction() as txn:
        txn.append({"event": "gate", "action": action, "session": session, "ids": ids,
                    "claimed_done": claimed_done})


def gate_streak(events: list, session: str | None) -> int:
    """How many times in a row the gate has blocked this session's stop.

    Any other event from the session (new ask, proof, close...) resets the
    streak, because it means the agent did something after being blocked.
    """
    streak = 0
    for event in reversed(events):
        if event.get("session") != session or event.get("event") == "nudge":
            continue
        if event.get("event") == "gate":
            if event.get("action") == "block":
                streak += 1
                continue
            break
        break
    return streak


def blocks_since_prompt(events: list, session: str | None) -> int:
    """Blocks of this session's stops since the person last asked for something.

    A hard ceiling on top of the streak: even an agent that keeps touching the
    ledger between stops can't be held past ``3 * max_blocks`` per prompt.
    """
    count = 0
    for event in reversed(events):
        if event.get("session") != session:
            continue
        if event.get("event") == "open" and event.get("source") == "prompt":
            break
        if event.get("event") == "gate" and event.get("action") == "block":
            count += 1
    return count


def refuse_guarded(settings: Settings, command: str) -> None:
    """Holdover won't run a proof command that would change its own ledger (the hook's rule, applied here too)."""
    from . import config, guard

    paths, names = guard.protected(settings.ledger_path, config.DIR_NAME, config.CONFIG_NAME)
    if guard.test_clock_named(command) and not settings_test_clock():
        raise LedgerError("a proof command can't set HOLDOVER_TEST_CLOCK")
    if guard.shell_writes_protected(command, names, settings.ledger_path, Path(settings.project_dir), paths):
        raise LedgerError("that command names Holdover's ledger and might change it, so Holdover won't run it as "
                          "proof. Proof commands that name the ledger may only read it.")


def settings_test_clock() -> bool:
    import os

    return os.environ.get("HOLDOVER_TEST_CLOCK", "").strip() == "1"


def build_proofs(settings: Settings, cmds=(), files=(), urls=(), notes=(), fetch=False) -> list:
    for command in cmds:
        refuse_guarded(settings, command)  # check them all before running any
    proofs = []
    for command in cmds:
        proofs.append(ev.run_command(command, settings.project_dir, int(settings["cmd_timeout"])))
    for path in files:
        proofs.append(ev.check_file(path, settings.project_dir))
    for url in urls:
        proofs.append(ev.check_url(url, fetch=fetch))
    for note in notes:
        proofs.append(ev.make_note(note))
    return proofs


def project_relative(settings: Settings, path: Path) -> str:
    try:
        return str(Path(path).resolve().relative_to(settings.project_dir))
    except ValueError:
        return str(path)
