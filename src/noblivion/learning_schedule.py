# SPDX-License-Identifier: AGPL-3.0-or-later
"""An optional time window for learning model calls (NOBLIVION-266).

The ``schedule`` block of learning.json names one daily window in local time,
for example ``{"window": "22:00-06:00"}``. Outside it, the store's worker loops
claim no job and send no model call. A window may cross midnight. With no
``schedule`` block learning may call at any time, as before.
"""

from __future__ import annotations

import re
from datetime import date, datetime, time, timedelta

SCHEDULE_KEYS = {"window", "merge_share"}
# Outside the window a job waits at most this long before it looks again, so a
# changed learning.json is seen within the hour.
MAX_WINDOW_WAIT = 3600.0
_WINDOW = re.compile(r"([01][0-9]|2[0-3]):([0-5][0-9])-([01][0-9]|2[0-3]):([0-5][0-9])\Z")


def local_now() -> datetime:
    """The local wall-clock time. Tests replace it."""
    return datetime.now()


def schedule_options(settings: dict) -> dict | None:
    """The validated ``schedule`` block, or None when none is configured.

    A malformed block raises ValueError and learning stays off, like the other
    blocks. A window that starts where it ends is malformed: it names no time.
    """
    block = settings.get("schedule")
    if block is None:
        return None
    if not isinstance(block, dict) or set(block) - SCHEDULE_KEYS or "window" not in block:
        raise ValueError("invalid learning schedule")
    window = block["window"]
    match = _WINDOW.match(window) if isinstance(window, str) else None
    if match is None:
        raise ValueError("the learning schedule window must be HH:MM-HH:MM")
    hour, minute, end_hour, end_minute = (int(part) for part in match.groups())
    start, end = (hour * 60 + minute) * 60, (end_hour * 60 + end_minute) * 60
    if start == end:
        raise ValueError("the learning schedule window is empty")
    share = block.get("merge_share", 0.15)
    if type(share) not in (int, float) or not 0 <= share <= 1:
        raise ValueError("the learning schedule merge_share must be between 0 and 1")
    return {"window": window, "start": start, "end": end, "merge_share": share}


def window_open(options: dict | None, now: datetime) -> bool:
    """True when now is inside the window; always True with no window."""
    return options is None or open_window(options, now) is not None


def window_wait(options: dict | None, now: datetime) -> float:
    """Seconds until the next start, capped so settings are read again."""
    if options is None or window_open(options, now):
        return 0.0
    return max(1.0, min(MAX_WINDOW_WAIT, next_start(options, now) - now.timestamp()))


def morning_window(options: dict, morning: date) -> tuple[float, float]:
    """Local wall-time boundaries for a morning date (NOBLIVION-294)."""
    midnight = datetime.combine(morning, time.min)
    end = midnight + timedelta(seconds=options["end"])
    start = midnight + timedelta(seconds=options["start"])
    if start >= end:
        start -= timedelta(days=1)
    return start.timestamp(), end.timestamp()


def closed_window(options: dict, now: datetime) -> tuple[float, float]:
    """The most recent closed window (NOBLIVION-294)."""
    start, end = morning_window(options, now.date())
    if now.timestamp() < end:
        return morning_window(options, now.date() - timedelta(days=1))
    return start, end


def open_window(options: dict | None, now: datetime) -> tuple[float, float] | None:
    """The current window's boundaries, including daylight saving (NOBLIVION-294)."""
    if options is None:
        return None
    instant = now.timestamp()
    for morning in (now.date(), now.date() + timedelta(days=1)):
        start, end = morning_window(options, morning)
        if start <= instant < end:
            return start, end
    return None


def next_start(options: dict, now: datetime) -> float:
    """Start of the window after the most recent closed one (NOBLIVION-294)."""
    _, end = closed_window(options, now)
    morning = datetime.fromtimestamp(end).date() + timedelta(days=1)
    return morning_window(options, morning)[0]


def window_elapsed(options: dict | None, now: datetime) -> float | None:
    """Real seconds since the open window started (NOBLIVION-269)."""
    bounds = open_window(options, now)
    return None if bounds is None else now.timestamp() - bounds[0]


def schedule_report(options: dict | None, now: datetime) -> dict:
    """The schedule part of the learning status."""
    if options is None:
        return {"window": None, "open": True}
    report = {
        "window": options["window"],
        "open": window_open(options, now),
        "merge_share": options["merge_share"],
    }
    if not report["open"]:
        report["opens_in_seconds"] = int(next_start(options, now) - now.timestamp())
    return report
