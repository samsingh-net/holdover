"""Where the ledger lives and how Receipts behaves.

Settings come from three places, later ones winning:

1. the defaults below,
2. ``<project>/.receipts/config.json``,
3. environment variables (``RECEIPTS_LEDGER``, ``RECEIPTS_DISABLE``).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from pathlib import Path

DIR_NAME = ".receipts"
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
    # Extra regexes; a prompt matching any of them is not logged.
    "skip_patterns": [],
    # Extra short replies that are never asks (added to the built-in list).
    "extra_acks": [],
}


@dataclass
class Settings:
    project_dir: Path
    ledger_path: Path
    values: dict = field(default_factory=dict)

    def __getitem__(self, key: str):
        return self.values[key]

    @property
    def receipts_dir(self) -> Path:
        return self.ledger_path.parent

    @property
    def disabled(self) -> bool:
        return os.environ.get("RECEIPTS_DISABLE", "").strip().lower() in {"1", "true", "yes", "on"}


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
    ``start`` to the nearest folder that already has a ``.receipts`` directory,
    then to the nearest git root, and fall back to ``start`` itself.
    """
    env_dir = os.environ.get("CLAUDE_PROJECT_DIR")
    if env_dir and Path(env_dir).is_dir():
        return Path(env_dir).resolve()
    base = Path(start or os.getcwd()).resolve()
    for folder in _walk_up(base):
        if (folder / DIR_NAME).is_dir():
            return folder
    for folder in _walk_up(base):
        if (folder / ".git").exists():
            return folder
    return base


def load(start: str | os.PathLike | None = None) -> Settings:
    project = find_project_dir(start)
    override = os.environ.get("RECEIPTS_LEDGER")
    ledger = Path(override).expanduser().resolve() if override else project / DIR_NAME / LEDGER_NAME
    values = dict(DEFAULTS)
    cfg_file = ledger.parent / CONFIG_NAME
    if cfg_file.is_file():
        try:
            loaded = json.loads(cfg_file.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                for key, value in loaded.items():
                    if key in DEFAULTS:
                        values[key] = value
        except (OSError, ValueError):
            # A broken config must never break the session; defaults apply.
            pass
    return Settings(project_dir=project, ledger_path=ledger, values=values)
