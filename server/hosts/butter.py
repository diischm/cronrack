"""Butter the Cat: CronRack's mascot, whose face says how things are.

One rule for the overview (page and JSON). It reads the same statuses the overview shows:
hosts, clusters and the network. Discord uses message_mood instead (below).

Moods, worst first (the first that matches wins):
- alarmed: 2+ subjects red, or 2+ offline (likely an outage), or 1+ red while 3+ need you.
- on_call: anything needs you (red, yellow, offline), or a status we don't know.
- awake:   nothing to watch yet (no hosts, or a host waiting for its first report).
- asleep:  everything is green (or in maintenance).

Fails closed: an unknown status, or any error while working the mood out, gives on_call,
never asleep. A calm cat that is wrong is worse than a worried one that is wrong.

In Discord his face is about that one message, not the overview (message_mood): happy when
it all resolved, sad for a problem, alarmed for a red one. Fails closed to sad, never happy.
Happy and sad are Discord-only: the overview never shows them.
"""

import logging
from collections.abc import Iterable, Mapping
from datetime import datetime
from typing import Any

logger = logging.getLogger(__name__)

ASLEEP = "asleep"
AWAKE = "awake"
ON_CALL = "on_call"
ALARMED = "alarmed"
MOODS = (ASLEEP, AWAKE, ON_CALL, ALARMED)

# Image file per mood (static/cronrack/img/butter/<name>.png, and discord/<name>.png).
FILES = {ASLEEP: "asleep", AWAKE: "awake", ON_CALL: "on-call", ALARMED: "alarmed"}

# Alt text per mood: the mood only, so it never contradicts the headline beside him (which
# says what needs you). Fixed strings: nothing from host data ever goes in here.
ALT = {
    ASLEEP: "Butter the Cat, asleep",
    AWAKE: "Butter the Cat, awake",
    ON_CALL: "Butter the Cat, on call",
    ALARMED: "Butter the Cat, alarmed",
}

# Discord-only faces. Their pictures exist only as static/cronrack/img/butter/discord/<name>.png
# (and a 40 px copy for the drawing's record).
HAPPY = "happy"
SAD = "sad"
DISCORD_FILES = {**FILES, HAPPY: "happy", SAD: "sad"}
DISCORD_ALT = {**ALT, HAPPY: "Butter the Cat, happy", SAD: "Butter the Cat, sad"}

# What for_message returns when Butter is on: alerts.discord then picks his face from the
# message itself (message_mood). A marker, not a mood: it has no picture.
PER_MESSAGE = "per_message"

# A message's tone (alerts.discord.TONES) -> his face. Unknown tones are sad. The tone names
# are spelled out because alerts.discord imports this module; a test keeps both in step.
MOOD_BY_TONE = {
    "resolved": HAPPY,
    "test": HAPPY,
    "info": SAD,
    "yellow": SAD,
    "red": ALARMED,
}

# Thresholds for alarmed.
ALARMED_RED = 2
ALARMED_OFFLINE = 2
ALARMED_ATTENTION = 3

RED, YELLOW, GREEN, OFFLINE = "red", "yellow", "green", "offline"
WAITING, MAINTENANCE = "waiting", "maintenance"
_ATTENTION = frozenset({RED, YELLOW, OFFLINE})
_CALM = frozenset({GREEN, MAINTENANCE})
_KNOWN = _ATTENTION | _CALM | {WAITING}

# The network strip has states, not host statuses. Anything not listed is unknown,
# which counts as "needs you" (fail closed).
NETWORK_STATUS = {
    "ok": GREEN,
    "router_down": RED,
    "local_down": RED,
    "internet_down": RED,
    "internet_slow": YELLOW,
    "dns_failing": YELLOW,
}


def mood(statuses: Iterable[str]) -> str:
    """Butter's mood for these statuses (one per host, cluster and the network)."""
    try:
        statuses = list(statuses)
        red = statuses.count(RED)
        offline = statuses.count(OFFLINE)
        attention = sum(1 for s in statuses if s in _ATTENTION)
        unknown = any(s not in _KNOWN for s in statuses)
    except Exception:  # fail closed, whatever went wrong
        logger.exception("Butter's mood could not be worked out")
        return ON_CALL
    if red >= ALARMED_RED or offline >= ALARMED_OFFLINE:
        return ALARMED
    if red >= 1 and attention >= ALARMED_ATTENTION:
        return ALARMED
    if attention or unknown:
        return ON_CALL
    if not statuses or WAITING in statuses:
        return AWAKE
    return ASLEEP


def network_status(network: Mapping[str, Any] | None) -> list[str]:
    """The network strip as at most one status; no strip (no network data) is nothing."""
    if network is None:
        return []
    return [NETWORK_STATUS.get(network.get("state"), "unknown")]


def statuses_from_overview(context: Mapping[str, Any]) -> list[str]:
    """The statuses in an overview context (hosts.presenters.overview_context)."""
    statuses = [h.get("status") for h in context.get("hosts") or []]
    statuses += [c.get("status") for c in context.get("clusters") or []]
    return statuses + network_status(context.get("network"))


def overview_mood(context: Mapping[str, Any]) -> str:
    """The mood for an overview context; on_call if it can't be worked out."""
    try:
        return mood(statuses_from_overview(context))
    except Exception:
        logger.exception("Butter's mood could not be worked out")
        return ON_CALL


def message_mood(tone) -> str:
    """His face for one Discord message of this tone. Pure: reads nothing else."""
    if not isinstance(tone, str):
        return SAD
    return MOOD_BY_TONE.get(tone, SAD)


def for_message(prefs, now: datetime | None = None) -> str | None:
    """PER_MESSAGE when the owner of these prefs has Butter in Discord on; None when they
    turned him off in Settings > Notifications (the message then goes out without him).
    Never raises: when the switch can't be read he is shown (his face still fails closed).
    `now` is unused; kept so the callers stay as they are."""
    try:
        if prefs is None or not prefs.butter_in_discord:
            return None
        return PER_MESSAGE
    except Exception:
        logger.exception("The Butter in Discord switch could not be read")
        return PER_MESSAGE
