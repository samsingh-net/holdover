"""The ledger: one append-only JSONL file of events, hash-chained.

Every change to an ask is a new event line; nothing is ever rewritten. The
current state of each ask is rebuilt by replaying the file. Each line carries
``prev``, the SHA-256 of the line before it, so an edit, a deletion or a
reordering anywhere in the file shows up in ``holdover verify``. That makes the
file tamper-evident, not tamper-proof: someone who rewrites the whole chain can
still fool it, which is why the plugin also blocks direct edits to the file.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Iterator

GENESIS = "0" * 64
SCHEMA_VERSION = 1

OPEN, WAITING, DONE, DROPPED = "open", "waiting", "done", "dropped"
ACTIVE = (OPEN, WAITING)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def line_hash(raw: str) -> str:
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


class LedgerError(Exception):
    """A request the ledger refuses (bad id, wrong state, missing proof)."""


@contextlib.contextmanager
def _file_lock(lock_path: Path, timeout: float = 10.0) -> Iterator[None]:
    """Cross-process lock so two sessions never interleave writes."""
    lock_path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(lock_path, "a+b")
    try:
        deadline = time.monotonic() + timeout
        if os.name == "nt":  # pragma: no cover - exercised on Windows only
            import msvcrt

            while True:
                try:
                    handle.seek(0)
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise LedgerError(f"timed out waiting for {lock_path}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
        else:
            import fcntl

            while True:
                try:
                    fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except OSError:
                    if time.monotonic() > deadline:
                        raise LedgerError(f"timed out waiting for {lock_path}")
                    time.sleep(0.05)
            try:
                yield
            finally:
                fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
    finally:
        handle.close()


GITIGNORE_TEXT = (
    "# Holdover keeps its ledger out of git by default: it holds your prompts and\n"
    "# command output. Delete this file if you want to commit and share the ledger.\n"
    "*\n"
)


def _ensure_gitignore(folder: Path) -> None:
    """Keep a fresh .holdover/ folder out of git unless the person opts in."""
    if folder.name != ".holdover":
        return
    marker = folder / ".gitignore"
    seen = folder / ".gitignore-set"
    if marker.exists() or seen.exists():
        return
    try:
        marker.write_text(GITIGNORE_TEXT, encoding="utf-8")
        seen.write_text("Holdover wrote .gitignore once; it won't add it back if you delete it.\n", encoding="utf-8")
    except OSError:
        pass


@dataclass
class Ask:
    id: str
    text: str
    kind: str
    session: str | None
    source: str
    opened_at: str
    status: str = OPEN
    parent: str | None = None
    closed_at: str | None = None
    verified: bool = False
    reason: str | None = None
    evidence: list = field(default_factory=list)
    claims: list = field(default_factory=list)
    history: list = field(default_factory=list)

    def belongs_to(self, session: str | None) -> bool:
        return session is not None and (self.session == session or session in self.claims)

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "text": self.text,
            "kind": self.kind,
            "status": self.status,
            "verified": self.verified,
            "session": self.session,
            "source": self.source,
            "parent": self.parent,
            "opened_at": self.opened_at,
            "closed_at": self.closed_at,
            "reason": self.reason,
            "claims": list(self.claims),
            "evidence": list(self.evidence),
        }


@dataclass
class ReadResult:
    events: list
    raw_lines: list
    bad_lines: list  # (line_number, error)


class Ledger:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock_path = self.path.with_suffix(".lock")

    # ---- reading -------------------------------------------------------
    def read(self) -> ReadResult:
        events, raws, bad = [], [], []
        if not self.path.exists():
            return ReadResult(events, raws, bad)
        with open(self.path, "r", encoding="utf-8", newline="") as fh:
            for number, line in enumerate(fh, start=1):
                raw = line.rstrip("\r\n")
                if not raw.strip():
                    continue
                try:
                    event = json.loads(raw)
                    if not isinstance(event, dict):
                        raise ValueError("not an object")
                except ValueError as exc:
                    bad.append((number, str(exc)))
                    continue
                events.append(event)
                raws.append(raw)
        return ReadResult(events, raws, bad)

    def events(self) -> list:
        return self.read().events

    def state(self) -> dict:
        return replay(self.events())

    # ---- writing -------------------------------------------------------
    @contextlib.contextmanager
    def transaction(self) -> Iterator["_Txn"]:
        """Hold the lock, see the current state, and append consistently."""
        with _file_lock(self.lock_path):
            yield _Txn(self)

    def _append_raw(self, event: dict, prev_hash: str) -> str:
        event = dict(event)
        event.setdefault("ts", now_iso())
        event["v"] = SCHEMA_VERSION
        event["prev"] = prev_hash
        raw = json.dumps(event, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        _ensure_gitignore(self.path.parent)
        # A hook killed mid-write can leave a line with no newline; never glue onto it.
        needs_newline = False
        if self.path.exists() and self.path.stat().st_size:
            with open(self.path, "rb") as tail:
                tail.seek(-1, os.SEEK_END)
                needs_newline = tail.read(1) != b"\n"
        with open(self.path, "a", encoding="utf-8", newline="\n") as fh:
            fh.write(("\n" if needs_newline else "") + raw + "\n")
            fh.flush()
            os.fsync(fh.fileno())
        return raw

    def verify_chain(self) -> list:
        """Return a list of problems with the hash chain (empty means intact)."""
        problems = []
        result = self.read()
        for number, error in result.bad_lines:
            problems.append(f"line {number}: unreadable ({error})")
        expected = GENESIS
        for index, (event, raw) in enumerate(zip(result.events, result.raw_lines), start=1):
            if event.get("prev") != expected:
                problems.append(f"event {index} ({event.get('event')} {event.get('id', '')}): chain broken")
            expected = line_hash(raw)
        return problems


class _Txn:
    def __init__(self, ledger: Ledger):
        self.ledger = ledger
        result = ledger.read()
        self.events = list(result.events)
        self._last = line_hash(result.raw_lines[-1]) if result.raw_lines else GENESIS
        self.state = replay(self.events)

    def next_id(self) -> str:
        highest = 0
        for event in self.events:
            if event.get("event") == "open":
                try:
                    highest = max(highest, int(str(event.get("id", "A-0")).split("-", 1)[1]))
                except (IndexError, ValueError):
                    continue
        return f"A-{highest + 1}"

    def append(self, event: dict) -> dict:
        raw = self.ledger._append_raw(event, self._last)
        self._last = line_hash(raw)
        stored = json.loads(raw)
        self.events.append(stored)
        self.state = replay(self.events)
        return stored

    def get(self, ask_id: str) -> Ask:
        ask = self.state.get(normalize_id(ask_id))
        if ask is None:
            raise LedgerError(f"no ask called {ask_id}")
        return ask


def normalize_id(ask_id: str) -> str:
    text = str(ask_id).strip().upper()
    if text.isdigit():
        return f"A-{text}"
    if text.startswith("A") and text[1:].isdigit():
        return f"A-{text[1:]}"
    return text


def replay(events: list) -> dict:
    """Rebuild every ask's current state from the event list."""
    asks: dict = {}
    for event in events:
        kind = event.get("event")
        ask_id = event.get("id")
        if kind == "open":
            asks[ask_id] = Ask(
                id=ask_id,
                text=event.get("text", ""),
                kind=event.get("kind", "task"),
                session=event.get("session"),
                source=event.get("source", "prompt"),
                opened_at=event.get("ts", ""),
                parent=event.get("parent"),
            )
            continue
        ask = asks.get(ask_id)
        if ask is None:
            continue
        ask.history.append(event)
        if kind == "evidence":
            ask.evidence.append(event.get("proof", {}))
        elif kind == "close":
            ask.status = DONE
            ask.verified = bool(event.get("verified"))
            ask.closed_at = event.get("ts")
            ask.reason = event.get("reason")
        elif kind == "wait":
            ask.status = WAITING
            ask.reason = event.get("reason")
        elif kind == "drop":
            ask.status = DROPPED
            ask.closed_at = event.get("ts")
            ask.reason = event.get("reason")
        elif kind == "reopen":
            ask.status = OPEN
            ask.verified = False
            ask.closed_at = None
            ask.reason = event.get("reason")
        elif kind == "retype":
            ask.kind = event.get("kind", ask.kind)
        elif kind == "claim":
            session = event.get("session")
            if session and session not in ask.claims:
                ask.claims.append(session)
    return asks
