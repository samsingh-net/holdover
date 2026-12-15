"""A list of every project with a Holdover ledger on this computer.

Kept in ``projects.json`` in Holdover's own settings folder:
``~/.config/holdover/`` (``$XDG_CONFIG_HOME/holdover`` if set, ``%APPDATA%\\holdover``
on Windows; ``HOLDOVER_HOME`` moves it). It is deliberately not named
``.holdover``, because a ``.holdover`` folder marks a project.

Holdover adds a project when it logs an ask there and the project isn't listed
yet, so ``holdover projects`` can sum up open asks across all of them. The file
holds folder paths only, never asks, and never leaves the computer. Turn it
off for one project with ``"register": false`` in its config, or everywhere
with ``HOLDOVER_NO_REGISTRY=1``.
"""
from __future__ import annotations

import json
import os
import tempfile
import time
from pathlib import Path

from . import clock
from .config import CONFIG_NAME, DIR_NAME, LEDGER_NAME, clean_values
from .ledger import _file_lock, now_iso

REGISTRY_NAME = "projects.json"
# Folders `holdover projects --scan` never looks inside: dependencies, builds and hidden folders.
SKIP_DIRS = {"node_modules", "__pycache__", "venv", "env", "dist", "build", "target", "site-packages",
             "Library", "AppData"}
SCAN_DEPTH = 4

ADDED, LISTED, FAILED = "added", "listed", "failed"


class RegistryError(Exception):
    pass


def disabled() -> bool:
    return os.environ.get("HOLDOVER_NO_REGISTRY", "").strip().lower() in {"1", "true", "yes", "on"}


def home() -> Path:
    override = os.environ.get("HOLDOVER_HOME", "").strip()
    if override:
        return Path(override).expanduser()
    if os.name == "nt" and os.environ.get("APPDATA"):
        return Path(os.environ["APPDATA"]) / "holdover"
    base = os.environ.get("XDG_CONFIG_HOME", "").strip()
    return (Path(base).expanduser() if base else Path.home() / ".config") / "holdover"


def registry_path() -> Path:
    return home() / REGISTRY_NAME


def _key(path: str) -> str:
    return os.path.normcase(os.path.normpath(path))


def _valid(entry) -> bool:
    return (isinstance(entry, dict) and isinstance(entry.get("ledger"), str) and entry["ledger"]
            and isinstance(entry.get("project", ""), str))


def read() -> list:
    """The listed ledgers. Raises RegistryError if the file exists but can't be used."""
    path = registry_path()
    if not path.exists():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError) as exc:
        raise RegistryError(f"{path} can't be read ({exc.__class__.__name__})")
    entries = data.get("ledgers") if isinstance(data, dict) else None
    if not isinstance(entries, list):
        raise RegistryError(f"{path} isn't a Holdover project list")
    return [e for e in entries if _valid(e)]


def load() -> list:
    """Like read(), but an unusable file reads as empty (for reports)."""
    try:
        return read()
    except RegistryError:
        return []


def _replace(source, target, tries: int = 10) -> None:
    """os.replace, retried briefly: on Windows a reader or a virus scanner can hold the file for a moment."""
    for attempt in range(tries):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == tries - 1:
                raise
            time.sleep(0.05 * (attempt + 1))


def _set_aside() -> None:
    """Keep a damaged list for the person to look at instead of writing over it."""
    path = registry_path()
    stamp = clock.stamp_now().strftime("%Y%m%d-%H%M%S")
    _replace(path, path.with_name(f"{REGISTRY_NAME}.bad-{stamp}"))


def _save(entries: list) -> None:
    folder = home()
    folder.mkdir(parents=True, exist_ok=True)
    payload = json.dumps({"version": 1, "ledgers": entries}, indent=2, ensure_ascii=False) + "\n"
    handle, temp = tempfile.mkstemp(dir=str(folder), prefix=".projects-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as fh:
            fh.write(payload)
        _replace(temp, folder / REGISTRY_NAME)
    except OSError:
        try:
            os.unlink(temp)
        except OSError:
            pass
        raise


def add(ledger_path: Path, project_dir: Path) -> str:
    """Remember a ledger: returns ADDED, LISTED or FAILED. Never raises."""
    try:
        ledger_text = str(Path(ledger_path).resolve())
        with _file_lock(home() / "projects.lock"):
            try:
                entries = read()
            except RegistryError:
                _set_aside()
                entries = []
            if any(_key(e["ledger"]) == _key(ledger_text) for e in entries):
                return LISTED
            entries.append({"ledger": ledger_text, "project": str(Path(project_dir).resolve()), "added": now_iso()})
            _save(entries)
            return ADDED
    except Exception:  # the registry is a convenience; it must never break a session
        return FAILED


def prune() -> list:
    """Forget ledgers whose file is gone. Returns the removed paths."""
    try:
        with _file_lock(home() / "projects.lock"):
            entries = read()
            keep = [e for e in entries if Path(e["ledger"]).is_file()]
            removed = [e["ledger"] for e in entries if e not in keep]
            if removed:
                _save(keep)
            return removed
    except (OSError, RegistryError) as exc:
        raise RegistryError(f"couldn't update {registry_path()}: {exc}")


def scan(root: Path, max_depth: int = SCAN_DEPTH) -> list:
    """Find ``.holdover/ledger.jsonl`` files under ``root``.

    Looks at most ``max_depth`` folders down, skips hidden folders and the
    ``SKIP_DIRS`` names, and follows no links (a linked ledger is skipped too).
    """
    found = []
    root = Path(root).expanduser().resolve()
    for current, dirs, files in os.walk(root):
        depth = len(Path(current).relative_to(root).parts)
        if Path(current).name == DIR_NAME and LEDGER_NAME in files:
            ledger = Path(current) / LEDGER_NAME
            if not ledger.is_symlink():
                found.append((ledger, Path(current).parent))
            dirs[:] = []
            continue
        dirs[:] = [d for d in dirs if (d == DIR_NAME or (d not in SKIP_DIRS and not d.startswith(".")))
                   and depth < max_depth]
    return found


def project_values(ledger_path: Path) -> dict:
    """Another project's settings, read straight from its config file."""
    try:
        loaded = json.loads((Path(ledger_path).parent / CONFIG_NAME).read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        loaded = {}
    return clean_values(loaded)


def summarize(entry: dict, current=None) -> dict:
    """Counts for one project, read without taking its lock (read-only)."""
    from . import report
    from .ledger import Ledger

    current = current or clock.now()
    ledger_path = Path(entry["ledger"])
    row = {"project": entry.get("project") or str(ledger_path.parent.parent), "ledger": str(ledger_path)}
    row["name"] = Path(row["project"]).name or row["project"]
    if not ledger_path.is_file():
        row["error"] = "ledger missing"
        return row
    try:
        ledger = Ledger(ledger_path)
        events = ledger.events()
        state = ledger.state() if events else {}
        values = project_values(ledger_path)
        numbers = report.stats(state, events)
        stale = report.stale_asks(state, float(values["stale_days"]), current)
    except Exception as exc:  # one broken project must not hide the others
        row["error"] = f"unreadable ({exc.__class__.__name__})"
        return row
    active = [a for a in state.values() if a.kind == "task" and a.status == "open"]
    oldest = min((a.opened_at for a in active), default=None)
    row.update(open=numbers["open"], waiting=numbers["waiting"], stale=len(stale),
               done_verified=numbers["done_verified"], proof_rate=numbers["proof_rate"],
               oldest_open=clock.age_text(oldest, current) if oldest else None,
               last_activity=max((e["ts"] for e in events if isinstance(e.get("ts"), str)
                                  and e.get("event") not in ("nudge", "gate")), default=None))
    return row
