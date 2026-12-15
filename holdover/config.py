"""Where the ledger lives and how Holdover behaves.

Settings come from three places, later ones winning:

1. the defaults below,
2. ``<project>/.holdover/config.json``,
3. environment variables (``HOLDOVER_LEDGER``, ``HOLDOVER_DISABLE``).
"""
from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

DIR_NAME = ".holdover"
LEDGER_NAME = "ledger.jsonl"
CONFIG_NAME = "config.json"

DEFAULTS = {
    # Log each prompt as an ask.
    "capture": True,
    # Refuse to let a session end while its own asks are open.
    "gate": True,
    # How many times in a row the gate may block one stop before it gives up
    # and lets the session end (the give-up is logged as an override).
    "max_blocks": 2,
    # Allow closing an ask with only a link or a note (counted separately).
    "allow_unverified": True,
    # Longest ask text kept, after pasted blocks are collapsed.
    "max_ask_chars": 1000,
    # Seconds a --cmd proof may run.
    "cmd_timeout": 300,
    # Open asks listed at session start.
    "inject_limit": 15,
    # An open or waiting ask with no activity for this many days is stale
    # (0 turns staleness off).
    "stale_days": 3,
    # At session start, ask Claude to mention stale asks to the person once.
    "nudge_stale": True,
    # Add this project to Holdover's projects.json (see registry.py) so `holdover projects`
    # can sum up asks across projects. Paths only; nothing leaves the computer.
    "register": True,
    # Extra regexes; a prompt matching any of them is not logged.
    "skip_patterns": [],
    # Extra short replies that are never asks (added to the built-in list).
    "extra_acks": [],
}


# Numbers a config may hold: (lowest, highest). Fractions are allowed only where listed.
_BOUNDS = {"max_blocks": (1, 10), "max_ask_chars": (50, 100_000), "cmd_timeout": (1, 3600),
           "inject_limit": (1, 30), "stale_days": (0, 3650)}
# A config can come with a cloned repo, so its regexes are kept few, short and simple.
MAX_PATTERNS, MAX_PATTERN_CHARS = 20, 200
_FRACTIONS = {"stale_days"}


def _clean(key: str, value):
    """The value to use for ``key``, or ``_REJECT``.

    Numbers outside their range are pulled to the nearest limit, and patterns that are too long or could
    stall the regex engine are dropped one by one, so one bad entry doesn't throw out the rest.
    """
    default = DEFAULTS[key]
    if isinstance(default, bool):
        return value if isinstance(value, bool) else _REJECT
    if isinstance(default, (int, float)):
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return _REJECT
        if isinstance(value, float):
            if value != value or value in (float("inf"), float("-inf")):
                return _REJECT
            if key not in _FRACTIONS:
                value = int(value)
        low, high = _BOUNDS.get(key, (0, 1_000_000))
        return min(max(value, low), high)
    if isinstance(default, list):
        if not isinstance(value, list):
            return _REJECT
        items = [item for item in value if isinstance(item, str)]
        if key == "skip_patterns":
            return [item for item in items if _safe_pattern(item)][:MAX_PATTERNS]
        return [item for item in items if len(item) <= MAX_PATTERN_CHARS][:200]
    return value if isinstance(value, type(default)) else _REJECT


_REJECT = object()


def _safe_pattern(pattern: str) -> bool:
    if len(pattern) > MAX_PATTERN_CHARS or _repeats_a_repeat(pattern):
        return False
    try:
        re.compile(pattern)
    except (re.error, RecursionError, OverflowError):
        return False
    return True


def _repeats_a_repeat(pattern: str) -> bool:
    """True when a repeated group holds a repeat or a choice, at any depth.

    That is the shape behind catastrophic backtracking: ``(a+)+``, ``((a+))+``, ``([^()]+)+``,
    ``(a|aa)+``. It is stricter than needed (``(foo|bar)+`` is harmless), which suits a config
    that may have come with a cloned repo. A group repeated at most once, like ``(\\d+)?``, is fine.
    """
    stack = [{"repeat": False, "choice": False}]
    i, n = 0, len(pattern)
    while i < n:
        ch = pattern[i]
        if ch == "\\":
            i += 2
            continue
        if ch == "[":
            i += 1
            if i < n and pattern[i] == "^":
                i += 1
            if i < n and pattern[i] == "]":
                i += 1
            while i < n and pattern[i] != "]":
                i += 2 if pattern[i] == "\\" else 1
            i += 1
            continue
        if ch == "(":
            stack.append({"repeat": False, "choice": False})
            i += 2 if pattern[i + 1:i + 2] == "?" else 1
            continue
        if ch == ")" and len(stack) > 1:
            inner = stack.pop()
            following = pattern[i + 1:i + 2]
            if following in ("*", "+", "{") and (inner["repeat"] or inner["choice"]):
                return True
            stack[-1]["repeat"] |= inner["repeat"] or following in ("*", "+", "{")
            stack[-1]["choice"] |= inner["choice"]
        elif ch in "*+{":
            stack[-1]["repeat"] = True
        elif ch == "|":
            stack[-1]["choice"] = True
        i += 1
    return False


def clean_values(loaded) -> dict:
    """Defaults, overridden by each config value that has the right type.

    A wrong value (``"stale_days": "3 days"``) falls back to its default rather
    than breaking a hook.
    """
    values = dict(DEFAULTS)
    if isinstance(loaded, dict):
        for key, value in loaded.items():
            cleaned = _clean(key, value) if key in DEFAULTS else _REJECT
            if cleaned is not _REJECT:
                values[key] = cleaned
    return values


@dataclass
class Settings:
    project_dir: Path
    ledger_path: Path
    values: dict = field(default_factory=dict)
    # True when HOLDOVER_LEDGER points the ledger somewhere you chose yourself.
    custom_ledger: bool = False
    # Settings the project's config.json turned off that protect you (shown at session start).
    loosened: list = field(default_factory=list)

    def __getitem__(self, key: str):
        return self.values[key]

    @property
    def holdover_dir(self) -> Path:
        return self.ledger_path.parent

    @property
    def disabled(self) -> bool:
        return os.environ.get("HOLDOVER_DISABLE", "").strip().lower() in {"1", "true", "yes", "on"}


def _walk_up(start: Path):
    current = start
    while True:
        yield current
        if current.parent == current:
            return
        current = current.parent


def find_project_dir(start: str | os.PathLike | None = None) -> Path:
    """Pick the project directory the ledger belongs to.

    ``CLAUDE_PROJECT_DIR`` wins when Claude Code sets it. Otherwise walk up from
    ``start`` to the nearest folder that already has a ``.holdover`` directory,
    then to the nearest git root, and fall back to ``start`` itself.
    """
    env_dir = os.environ.get("CLAUDE_PROJECT_DIR")
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir).resolve()
    base = Path(start or os.getcwd()).resolve()
    try:
        home = Path.home().resolve()
    except (OSError, RuntimeError):
        home = None
    for folder in _walk_up(base):
        marker = folder / DIR_NAME
        # Only a .holdover folder that holds a ledger or a config marks a project.
        if marker.is_dir() and ((marker / LEDGER_NAME).exists() or (marker / CONFIG_NAME).exists()):
            return folder
        # Don't let a stray ledger above the repo (or in the home folder) claim this project.
        if (folder / ".git").exists() or folder == home:
            break
    for folder in _walk_up(base):
        if (folder / ".git").exists():
            return folder
    return base


def load(start: str | os.PathLike | None = None) -> Settings:
    project = find_project_dir(start)
    override = os.environ.get("HOLDOVER_LEDGER")
    ledger = Path(override).expanduser().resolve() if override else project / DIR_NAME / LEDGER_NAME
    loaded = {}
    cfg_file = ledger.parent / CONFIG_NAME
    if cfg_file.is_file():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
        except (OSError, ValueError, RecursionError):
            # A broken config must never break the session; defaults apply.
            loaded = {}
    values = clean_values(loaded)
    loosened = [key for key in ("capture", "gate") if values[key] is False]
    return Settings(project_dir=project, ledger_path=ledger, values=values, custom_ledger=bool(override),
                    loosened=loosened)
