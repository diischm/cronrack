"""Hide a problem you expect, or show it again (the host page's "Hide" and "Show again").

A hidden problem is a rules.Suppression: "This is expected" (until the user shows it again)
or a snooze (until it runs out). The rule engine already leaves suppressed findings out of
the overview and the host's colour, and notifications.dispatch already ends their rows
without a message; this module is the way in, plus doing both right away instead of at the
host's next report.

Only a problem the host has right now can be hidden: the fingerprint must belong to one of
the findings of the host's latest report, so a forged form can't store rows for anything
else. The host's "stopped reporting" finding never can: maintenance is the tool for that.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction

from hosts.models import Host
from rules.base import Finding
from rules.engine import (
    OFFLINE_RULES,
    apply_suppressions,
    compute_status,
    evaluate,
    load_overrides,
    load_suppressions,
    top_issues,
)
from rules.models import Suppression

EXPECTED = "expected"
SNOOZE_DAYS = {"snooze-1d": 1, "snooze-7d": 7}
CHOICES = (EXPECTED, *SNOOZE_DAYS)
SUBJECT_MAX = Suppression._meta.get_field("subject").max_length


def can_hide(finding: Finding) -> bool:
    """Offline can't be hidden, and a subject longer than the column can't be stored without
    changing its fingerprint (Suppression.save derives it from the stored subject)."""
    return finding.rule_id not in OFFLINE_RULES and len(finding.subject) <= SUBJECT_MAX


@dataclass(frozen=True)
class Hidden:
    finding: Finding
    suppression: Suppression


def _current(host: Host, now: datetime) -> list[Finding]:
    """Every finding of the host's latest report, hidden ones included."""
    if host.latest_report is None:
        return []
    from notifications.config import load_config

    return evaluate(
        host,
        host.latest_report,
        now,
        overrides=load_overrides(host),
        notify=load_config(host.owner_id),
    )


def _refresh_status(host: Host, findings: list[Finding], now: datetime) -> None:
    """Store the colour the host has now, and note a change in the activity list."""
    from activity.events import record_status_change

    active, _ = apply_suppressions(findings, host, now, suppressions=load_suppressions(host))
    new = compute_status(active, host, now)
    if new != host.status:
        old = host.status
        host.status = new
        host.save(update_fields=["status"])
        record_status_change(host, old, new, top_issues(active))


def hide(host: Host, fingerprint: str, choice: str, note: str, now: datetime) -> Hidden | None:
    """Hide one current problem of `host`. None if the host has no such problem now.

    `host` must already be the requester's own (hosts.access.get_owned_host). Hiding the
    same problem again updates its one row.
    """
    from notifications import dispatch

    if choice not in CHOICES:
        raise ValueError("unknown choice")
    with transaction.atomic():
        host = Host.objects.select_for_update().get(pk=host.pk)
        findings = _current(host, now)
        finding = next((f for f in findings if f.fingerprint == fingerprint and can_hide(f)), None)
        if finding is None:
            return None
        rows = list(
            Suppression.objects.filter(
                owner_id=host.owner_id, host=host, fingerprint=finding.fingerprint
            ).order_by("pk")
        )
        row = rows[0] if rows else Suppression(owner_id=host.owner_id, host=host)
        for extra in rows[1:]:
            extra.delete()
        row.rule_id = finding.rule_id
        row.subject = finding.subject
        row.kind = Suppression.Kind.EXPECTED if choice == EXPECTED else Suppression.Kind.SNOOZE
        row.expires_at = None if choice == EXPECTED else now + timedelta(days=SNOOZE_DAYS[choice])
        row.note = note
        row.full_clean()
        row.save()
        dispatch.end_quietly(host, finding.fingerprint, now)
        _refresh_status(host, findings, now)
    return Hidden(finding=finding, suppression=row)


def show_again(suppression: Suppression, now: datetime) -> None:
    """Delete one hidden problem (the requester's own: the view checks), so it shows again.
    The row is read outside the host lock; a double submit only gets a 404 the second time.

    If it is still there, the host turns its colour now, and the next report opens it with
    its message, like a new problem.
    """
    from notifications import dispatch

    with transaction.atomic():
        host = (
            Host.objects.select_for_update().get(pk=suppression.host_id)
            if suppression.host_id is not None
            else None
        )
        fingerprint = suppression.fingerprint
        suppression.delete()
        if host is None:
            return  # a cluster's (made in the admin): its next snapshot shows it again
        dispatch.forget_ended(host, fingerprint)
        _refresh_status(host, _current(host, now), now)
