"""Time helpers: parse ledger timestamps, measure ages, read --since windows."""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone

_TS_FORMATS = ("%Y-%m-%dT%H:%M:%S.%fZ", "%Y-%m-%dT%H:%M:%SZ")


def parse(ts: str | None) -> datetime | None:
    """A ledger timestamp as an aware UTC datetime, or None if it can't be read."""
    if not ts or not isinstance(ts, str):
        return None
    for fmt in _TS_FORMATS:
        try:
            return datetime.strptime(ts, fmt).replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def _pinned() -> datetime | None:
    pinned = os.environ.get("HOLDOVER_NOW", "").strip()
    return (parse(pinned) or _parse_day(pinned)) if pinned else None


def now() -> datetime:
    """The time reports measure ages from. ``HOLDOVER_NOW`` (an ISO time) pins it."""
    return _pinned() or datetime.now(timezone.utc)


def stamp_now() -> datetime:
    """The time written into new ledger events.

    ``HOLDOVER_NOW`` alone never changes it. Tests and the demo also set
    ``HOLDOVER_TEST_CLOCK=1`` to stamp events at the pinned time; such events
    are marked ``"clock": "pinned"`` and ``holdover verify`` reports them
    (see ``ledger.verify_chain``), so a pinned time can't quietly move a close
    or a drop out of a digest.
    """
    if os.environ.get("HOLDOVER_TEST_CLOCK", "").strip() == "1":
        pinned = _pinned()
        if pinned:
            return pinned
    return datetime.now(timezone.utc)


def test_clock_on() -> bool:
    return os.environ.get("HOLDOVER_TEST_CLOCK", "").strip() == "1" and _pinned() is not None


def _parse_day(text: str) -> datetime | None:
    try:
        return datetime.strptime(text, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def age_days(ts: str | None, current: datetime | None = None) -> float | None:
    start = parse(ts)
    if start is None:
        return None
    return max(0.0, ((current or now()) - start).total_seconds() / 86400)


def age_text(ts: str | None, current: datetime | None = None) -> str:
    """Short age: 40m, 5h, 3d, 6w."""
    days = age_days(ts, current)
    if days is None:
        return "?"
    minutes = days * 1440
    if minutes < 60:
        return f"{int(minutes)}m"
    if minutes < 1440:
        return f"{int(minutes // 60)}h"
    if days < 28:
        return f"{int(days)}d"
    return f"{int(days // 7)}w"


_SPAN = re.compile(r"^\s*(\d+)\s*([mhdw])\s*$", re.I)
_UNITS = {"m": timedelta(minutes=1), "h": timedelta(hours=1), "d": timedelta(days=1), "w": timedelta(weeks=1)}


def since(text: str, current: datetime | None = None) -> datetime:
    """Read a window start: ``7d``, ``24h``, ``90m``, ``2w`` or a date like ``2026-12-01``."""
    current = current or now()
    match = _SPAN.match(text or "")
    if match:
        try:
            value = current - int(match.group(1)) * _UNITS[match.group(2).lower()]
        except OverflowError:
            raise ValueError(f"--since {text!r} reaches too far back")
    else:
        value = _parse_day((text or "").strip()) or parse((text or "").strip())
    if value is None:
        raise ValueError(f"can't read --since {text!r}; use 7d, 24h, 90m, 2w or YYYY-MM-DD")
    if value > current:
        raise ValueError(f"--since {text!r} is in the future")
    return value
