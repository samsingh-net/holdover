"""Collect and re-check proof that an ask is done.

Kinds of proof, strongest first:

* ``cmd``  - Holdover runs the command itself and keeps the exit code and the
  tail of the output. Only exit code 0 counts. The agent can't fake this one,
  because the agent never reports the result: Holdover observes it.
* ``file`` - the file must exist; Holdover keeps its SHA-256 and size so a
  later ``holdover verify`` can tell whether it changed or vanished.
* ``url``  - a link (a pull request, a deployed page). Counted as verified only
  when fetched with ``--fetch`` and it answers 2xx/3xx; otherwise it is cited.
* ``note`` - free text. Always cited, never verified.

"Verified" means Holdover itself saw it. "Cited" means the agent says so.
"""
from __future__ import annotations

import hashlib
import http.client
import os
import signal
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from . import __version__
from .redact import redact

TAIL_LINES = 30
TAIL_CHARS = 4000


def _tail(text: str) -> str:
    lines = text.splitlines()[-TAIL_LINES:]
    joined = "\n".join(lines)
    return joined[-TAIL_CHARS:]


def _kill_tree(proc: subprocess.Popen) -> None:
    """Stop a timed-out command and everything it started."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=15)
        else:
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


def run_command(command: str, cwd: Path, timeout: int) -> dict:
    """Run ``command`` in a shell and describe what happened."""
    started = time.monotonic()
    extra = {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP} if os.name == "nt" else {"start_new_session": True}
    proc = subprocess.Popen(command, shell=True, cwd=str(cwd), stdout=subprocess.PIPE,
                            stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, **extra)
    timed_out = False
    try:
        raw, _ = proc.communicate(timeout=timeout)
        code = proc.returncode
    except subprocess.TimeoutExpired:
        timed_out = True
        code = None
        _kill_tree(proc)
        try:
            raw, _ = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:  # a grandchild still holds the pipe
            raw = b""
    output = (raw or b"").decode("utf-8", errors="replace")
    seconds = round(time.monotonic() - started, 2)
    return {
        "type": "cmd",
        "command": redact(command),
        # Hash of the exact command that ran, so a checklist can match it even when
        # redaction makes two different commands print the same.
        "command_sha256": text_digest(command.strip()),
        "cwd": str(cwd),
        "exit_code": code,
        "timed_out": timed_out,
        "seconds": seconds,
        "output_sha256": hashlib.sha256(output.encode("utf-8")).hexdigest(),
        "output_tail": redact(_tail(output)),
        "ok": code == 0 and not timed_out,
        "verified": code == 0 and not timed_out,
    }


def text_digest(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def file_digest(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def check_file(path_text: str, project_dir: Path) -> dict:
    path = Path(path_text).expanduser()
    if not path.is_absolute():
        path = (project_dir / path).resolve()
    proof = {"type": "file", "path": str(path)}
    try:
        proof["display"] = os.path.relpath(path, project_dir)
    except ValueError:  # different drive on Windows
        proof["display"] = str(path)
    if path.is_file():
        proof.update(sha256=file_digest(path), size=path.stat().st_size, ok=True, verified=True)
    elif path.is_dir():
        # A folder only shows that something exists, so it is cited, never verified.
        try:
            has_entries = any(path.iterdir())
        except OSError:
            has_entries = False
        proof.update(kind="directory", ok=has_entries, verified=False)
        if not has_entries:
            proof["error"] = "folder is empty"
    else:
        proof.update(ok=False, verified=False, error="not found")
    return proof


def _is_http_url(text: str) -> bool:
    try:
        parsed = urllib.parse.urlparse(text)
    except ValueError:
        return False
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


def check_url(url: str, fetch: bool, timeout: int = 15) -> dict:
    proof = {"type": "url", "url": redact(url), "url_sha256": text_digest(url.strip())}
    if not _is_http_url(url):
        proof.update(ok=False, verified=False, error="not an http(s) link")
        return proof
    if not fetch:
        proof.update(ok=True, verified=False, checked=False)
        return proof
    request = urllib.request.Request(url, method="GET", headers={"User-Agent": f"holdover-verifier/{__version__}"})
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:  # noqa: S310 - http(s) only, checked above
            status = response.status
    except urllib.error.HTTPError as exc:
        status = exc.code
    except (urllib.error.URLError, OSError, ValueError, http.client.HTTPException) as exc:
        proof.update(ok=False, verified=False, checked=True, error=str(exc)[:200])
        return proof
    good = 200 <= status < 400
    proof.update(ok=good, verified=good, checked=True, status=status)
    return proof


def make_note(text: str) -> dict:
    cleaned = redact(text.strip())
    return {"type": "note", "text": cleaned, "ok": bool(cleaned), "verified": False}


def make_reply(text: str) -> dict:
    """Proof for a question: the answer Claude gave, as an excerpt and hash."""
    text = text or ""
    return {
        "type": "reply",
        "excerpt": redact(text.strip()[:280]),
        "sha256": hashlib.sha256(text.encode("utf-8")).hexdigest(),
        "ok": bool(text.strip()),
        "verified": False,
    }


def recheck(proof: dict, project_dir: Path, rerun: bool, timeout: int) -> tuple[bool, str]:
    """Re-check a stored proof. Returns (still_good, explanation)."""
    kind = proof.get("type")
    if kind == "file":
        path = Path(proof.get("path", ""))
        if proof.get("kind") == "directory":
            return (path.is_dir(), "directory present" if path.is_dir() else "directory missing")
        if not path.is_file():
            return False, "file missing"
        if file_digest(path) != proof.get("sha256"):
            return False, "file changed since it was cited"
        return True, "file unchanged"
    if kind == "cmd":
        if not rerun:
            return bool(proof.get("ok")), "recorded exit 0" if proof.get("ok") else "recorded failure"
        if "[REDACTED]" in proof.get("command", ""):
            return False, "command was redacted, can't rerun"
        cwd = Path(proof.get("cwd") or project_dir)
        try:
            cwd.resolve().relative_to(Path(project_dir).resolve())
        except ValueError:
            cwd = Path(project_dir)  # never run somewhere outside the project
        if not cwd.is_dir():
            cwd = Path(project_dir)
        fresh = run_command(proof.get("command", ""), cwd, timeout)
        return fresh["ok"], f"rerun exit {fresh['exit_code']}"
    if kind == "url":
        return bool(proof.get("ok")), "link recorded"
    return bool(proof.get("ok")), "cited"
