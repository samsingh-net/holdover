"""Per-ask "done when" checklists.

``holdover expect A-3 --cmd "pytest -q" --file dist/app.zip`` records the proof
an ask must have before it can close. ``holdover close`` then refuses until
every check on the list is met. A check is met by the newest proof for its
target recorded since the ask was last opened, and only by proof Holdover
observed itself:

* ``cmd``  - the newest run of that exact command (compared by a hash of the
  raw text, so redaction can't make two commands look the same) passed,
* ``file`` - the newest check of that file found it,
* ``url``  - the newest fetch of that link (``--fetch``) answered 2xx/3xx.

A later failing run undoes an earlier pass. The list is part of the ledger:
loosening it (``--replace``) needs a reason and shows in ``show``, ``stats``
and ``digest``.

Checklist text comes from the ledger file, which may come from someone else's
repo, so it is only ever shown as quoted, single-line data, never handed to
the agent as a command to run.
"""
from __future__ import annotations

import os
from pathlib import Path

from .evidence import _is_http_url, text_digest
from .ledger import LedgerError
from .redact import redact

LABEL_CHARS = 120


def make_checks(project_dir: Path, cmds=(), files=(), urls=()) -> list:
    checks = []
    for command in cmds:
        if command.strip():
            checks.append({"type": "cmd", "command": redact(command).strip(), "sha256": text_digest(command.strip())})
    for path_text in files:
        path = Path(path_text).expanduser()
        if not path.is_absolute():
            path = (project_dir / path).resolve()
        if path.is_dir():
            raise LedgerError(f"{path_text} is a folder; a checklist needs a file (a folder is never verified)")
        try:
            display = os.path.relpath(path, project_dir)
        except ValueError:
            display = str(path)
        checks.append({"type": "file", "path": str(path), "display": display})
    for url in urls:
        text = url.strip()
        if not text:
            continue
        if not _is_http_url(text):
            raise LedgerError(f"{text!r} isn't an http(s) link, so it could never be fetched")
        checks.append({"type": "url", "url": redact(text), "sha256": text_digest(text)})
    return checks


def _real(path) -> str | None:
    if not isinstance(path, str) or not path:
        return None
    return os.path.normcase(os.path.realpath(path))


def target_of(proof: dict) -> tuple | None:
    """What a proof was about, in the same form as a check's target."""
    kind = proof.get("type")
    if kind == "cmd" and isinstance(proof.get("command_sha256"), str):
        return ("cmd", proof["command_sha256"])
    if kind == "file" and _real(proof.get("path")):
        return ("file", _real(proof.get("path")))
    if kind == "url" and isinstance(proof.get("url_sha256"), str):
        return ("url", proof["url_sha256"])
    return None


def _target(check: dict) -> tuple | None:
    kind = check.get("type")
    if kind in ("cmd", "url") and isinstance(check.get("sha256"), str):
        return (kind, check["sha256"])
    if kind == "file" and _real(check.get("path")):
        return ("file", _real(check.get("path")))
    return None


def _met(proof: dict) -> bool:
    if not (proof.get("ok") and proof.get("verified")):
        return False
    return proof.get("type") != "url" or bool(proof.get("checked"))


def latest_by_target(ask) -> dict:
    """The newest fresh proof for each command, file or link the ask has been checked against."""
    latest = {}
    for proof in ask.fresh:
        if isinstance(proof, dict):
            target = target_of(proof)
            if target:
                latest[target] = proof
    return latest


def status(ask) -> list:
    """Each check with whether the newest fresh proof for it passed: [(check, met), ...]."""
    latest = latest_by_target(ask)
    out = []
    for check in ask.expects:
        proof = latest.get(_target(check))
        out.append((check, bool(proof) and _met(proof)))
    return out


def missing(ask) -> list:
    return [check for check, met in status(ask) if not met]


def _one_line(text, limit: int = LABEL_CHARS) -> str:
    from .report import _visible  # report imports this module

    flat = _visible(" ".join(str(text or "").split()))
    return flat if len(flat) <= limit else flat[: limit - 1].rstrip() + "…"


def label(check: dict) -> str:
    kind = check.get("type")
    if kind == "cmd":
        return f"cmd: {_one_line(check.get('command'))}"
    if kind == "file":
        return f"file: {_one_line(check.get('display') or check.get('path'))}"
    if kind == "url":
        return f"link (fetched): {_one_line(check.get('url'))}"
    return _one_line(check)


def lines(ask, indent: str = "  ") -> list:
    return [f"{indent}[{'x' if met else ' '}] {label(check)}" for check, met in status(ask)]
