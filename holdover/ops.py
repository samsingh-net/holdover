"""Operations on asks. The hooks and the CLI both go through these."""
from __future__ import annotations

from pathlib import Path

from . import evidence as ev
from .config import Settings
from .ledger import ACTIVE, DONE, DROPPED, OPEN, WAITING, Ask, Ledger, LedgerError, normalize_id
from .redact import redact


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def ledger_for(settings: Settings) -> Ledger:
    return Ledger(settings.ledger_path)


def open_ask(settings: Settings, text: str, kind: str = "task", session: str | None = None,
             source: str = "prompt", parent: str | None = None) -> Ask:
    if kind not in {"task", "question"}:
        raise LedgerError("kind must be task or question")
    cleaned = _clip(redact(text), int(settings["max_ask_chars"]))
    if not cleaned:
        raise LedgerError("an ask needs some text")
    with ledger_for(settings).transaction() as txn:
        if parent:
            txn.get(parent)
            parent = normalize_id(parent)
        ask_id = txn.next_id()
        txn.append({"event": "open", "id": ask_id, "text": cleaned, "kind": kind,
                    "session": session, "source": source, "parent": parent})
        return txn.state[ask_id]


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
        good = [p for p in ask.evidence if p.get("ok")]
        failed_now = [p for p in proofs if not p.get("ok")]
        if failed_now:
            raise LedgerError(f"{ask.id} stays open: {describe_failure(failed_now[0])}")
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
        if event.get("session") != session:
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


def build_proofs(settings: Settings, cmds=(), files=(), urls=(), notes=(), fetch=False) -> list:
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
