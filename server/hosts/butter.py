"""Butter the Cat: CronRack's mascot, whose face says how things are.

One rule, used by the overview (page and JSON) and by Discord messages, so both always
agree. It reads the same statuses the overview shows: hosts, clusters and the network.

Moods, worst first (the first that matches wins):
- alarmed: 2+ subjects red, or 2+ offline (likely an outage), or 1+ red while 3+ need you.
- on_call: anything needs you (red, yellow, offline), or a status we don't know.
- awake:   nothing to watch yet (no hosts, or a host waiting for its first report).
- asleep:  everything is green (or in maintenance).

Fails closed: an unknown status, or any error while working the mood out, gives on_call,
never asleep. A calm cat that is wrong is worse than a worried one that is wrong.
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


def owner_mood(owner_id: int, now: datetime) -> str:
    """The owner's mood right now, for a Discord message. Only the owner's own data."""
    # Imported here: these modules import a lot, and hosts.presenters imports this one.
    try:
        from django.contrib.auth import get_user_model

        from clusters.models import Cluster
        from clusters.presenters import cluster_status
        from hosts.models import Host
        from hosts.presenters import OwnerData
        from network.presenters import network_summary

        owner = get_user_model()(pk=owner_id)
        data = OwnerData(owner)
        statuses = [data.status(h, now) for h in Host.objects.filter(owner_id=owner_id)]
        statuses += [
            cluster_status(c, now, data)["status"]
            for c in Cluster.objects.filter(owner_id=owner_id)
        ]
        statuses += network_status(network_summary(owner, now, data, with_trend=False))
        return mood(statuses)
    except Exception:
        logger.exception("Butter's mood could not be worked out")
        return ON_CALL


def for_message(prefs, now: datetime) -> str | None:
    """Butter's mood for a Discord message to the owner of these prefs; None when they
    turned Butter off in Settings > Notifications (the message then goes out as before).
    Never raises: a message must go out even if Butter can't be worked out."""
    try:
        if prefs is None or not prefs.butter_in_discord:
            return None
        return owner_mood(prefs.owner_id, now)
    except Exception:
        logger.exception("Butter's mood could not be worked out")
        return ON_CALL
