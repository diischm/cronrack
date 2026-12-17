"""When an exited container counts as failing, read from Docker's own Status text.

The agent sends what `docker ps -a` shows, e.g. "Exited (137) 3 hours ago". The age in
that text is Docker's rounded human duration (go-units HumanDuration). The agent can't
read the exact finish time: that is in container inspect, which the read-only proxy
refuses on purpose (its answer holds the environment variables).

A container counts as failing only if it exited with an error in the last 24 hours.
A normal stop (0, SIGINT 130, SIGTERM 143) never does, and neither does anything older.
Text we can't read keeps the old answer (failing), so a failure is never hidden.
"""

import re
from collections.abc import Mapping
from typing import Any

# Exit codes of a normal stop: done, Ctrl-C (128 + SIGINT 2), docker stop (128 + SIGTERM 15).
# 137 (SIGKILL) is not here: it is usually the OOM killer or a stop that hung.
STOP_EXIT_CODES = frozenset({0, 130, 143})
RECENT_SECONDS = 24 * 3600

# Longer than anything Docker prints; also caps the work the regex does.
MAX_STATUS = 64

_EXITED = re.compile(r"Exited \(-?\d{1,10}\) (?P<age>.+) ago", re.ASCII)
_COUNTED = re.compile(
    r"(?P<n>\d{1,6}) (?P<unit>second|minute|hour|day|week|month|year)s?", re.ASCII
)
_FIXED = {"Less than a second": 0, "About a minute": 60, "About an hour": 3600}
_UNIT = {
    "second": 1,
    "minute": 60,
    "hour": 3600,
    "day": 86400,
    "week": 7 * 86400,
    "month": 30 * 86400,
    "year": 365 * 86400,
}
# go-units rounds hours to the nearest one (days, weeks and months are built from those
# rounded hours), so "N hours" can be up to half an hour less. Taking the lower bound
# means a crash right at the 24-hour edge still counts.
_ROUNDED = {"hour", "day", "week", "month"}


def exited_age_seconds(status: str) -> int | None:
    """Seconds since the container exited (a lower bound), or None if `status` isn't
    an "Exited (N) ... ago" text we know."""
    if not isinstance(status, str) or len(status) > MAX_STATUS:
        return None
    match = _EXITED.fullmatch(status)
    if match is None:
        return None
    age = match["age"]
    if age in _FIXED:
        return _FIXED[age]
    counted = _COUNTED.fullmatch(age)
    if counted is None:
        return None
    unit = counted["unit"]
    seconds = int(counted["n"]) * _UNIT[unit]
    if unit in _ROUNDED:
        seconds = max(seconds - 1800, 0)
    return seconds


def exited_with_error(container: Mapping[str, Any]) -> bool:
    """True if this container crashed recently enough to need attention."""
    # TODO(Branch B): the restart policy is unknown (it is only in container inspect,
    # which the proxy refuses). Once the agent can report it safely, a container that
    # is meant to stay stopped can be told apart from one that should be running.
    exit_code = container.get("exit_code")
    if exit_code is None or exit_code in STOP_EXIT_CODES:
        return False
    age = exited_age_seconds(container.get("status") or "")
    if age is None:
        return True
    return age < RECENT_SECONDS
