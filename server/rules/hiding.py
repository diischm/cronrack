"""Hide a problem you expect, or show it again (the "Hide" and "Show again" keys on the host
and cluster pages).

A hidden problem is a rules.Suppression: "This is expected" (until the user shows it again)
or a snooze (until it runs out). The rule engine already leaves suppressed findings out of
the overview and the subject's colour, and notifications.dispatch already ends their rows
without a message; this module is the way in, plus doing both right away instead of at the
next report or snapshot.

Only a problem the host or cluster has right now can be hidden: the fingerprint must belong to
one of the findings of its latest report or snapshot, so a forged form can't store rows for
anything else. "Stopped reporting" never can: pausing the host (host settings) is the tool for
a host switched off on purpose.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from django.db import transaction

from clusters.models import Cluster
from hosts.models import Host
from rules.base import Finding
from rules.engine import (
    OFFLINE,
    OFFLINE_RULES,
    WAITING,
    apply_suppressions,
    compute_status,
    evaluate,
    evaluate_cluster,
    load_cluster_overrides,
    load_cluster_suppressions,
    load_overrides,
    load_suppressions,
    top_issues,
)
from rules.models import Suppression

EXPECTED = "expected"
SNOOZE_DAYS = {"snooze-1d": 1, "snooze-7d": 7}
CHOICES = (EXPECTED, *SNOOZE_DAYS)
SUBJECT_MAX = Suppression._meta.get_field("subject").max_length

Subject = Host | Cluster


def can_hide(finding: Finding) -> bool:
    """Offline can't be hidden, and a subject longer than the column can't be stored without
    changing its fingerprint (Suppression.save derives it from the stored subject)."""
    return finding.rule_id not in OFFLINE_RULES and len(finding.subject) <= SUBJECT_MAX


@dataclass(frozen=True)
class Hidden:
    finding: Finding
    suppression: Suppression


def _is_cluster(subject: Subject) -> bool:
    return isinstance(subject, Cluster)


def _lock(subject: Subject) -> Subject:
    return type(subject).objects.select_for_update().get(pk=subject.pk)


def _current(subject: Subject, now: datetime) -> list[Finding]:
    """Every finding of the latest report or snapshot, hidden ones included."""
    from clusters.updates import latest_versions
    from notifications.config import load_config

    notify = load_config(subject.owner_id)
    if _is_cluster(subject):
        if subject.latest_snapshot is None:
            return []
        return evaluate_cluster(
            subject,
            subject.latest_snapshot,
            now,
            overrides=load_cluster_overrides(subject),
            latest=latest_versions(subject.owner_id),
            notify=notify,
        )
    if subject.latest_report is None:
        return []
    return evaluate(
        subject, subject.latest_report, now, overrides=load_overrides(subject), notify=notify
    )


def _suppressions(subject: Subject) -> list:
    if _is_cluster(subject):
        return load_cluster_suppressions(subject)
    return load_suppressions(subject)


def _refresh_status(subject: Subject, findings: list[Finding], now: datetime) -> None:
    """Store the colour the host or cluster has now, and note a change in the activity list.
    An offline or waiting cluster keeps its status: the scheduler and the next snapshot own
    those."""
    from activity.events import record_status_change

    if _is_cluster(subject) and subject.status in (OFFLINE, WAITING):
        return
    scope = "cluster" if _is_cluster(subject) else "host"
    active, _ = apply_suppressions(
        findings, subject, now, suppressions=_suppressions(subject), scope=scope
    )
    new = compute_status(active, subject, now)
    if new != subject.status:
        old = subject.status
        subject.status = new
        subject.save(update_fields=["status"])
        record_status_change(subject, old, new, top_issues(active))


def refresh_cluster(cluster: Cluster, now: datetime) -> None:
    """Work out a cluster's colour again from its last snapshot (after a node's host was
    paused or resumed). Pings follow at the next snapshot, like any change."""
    with transaction.atomic():
        cluster = _lock(cluster)
        _refresh_status(cluster, _current(cluster, now), now)


def hide(
    subject: Subject, fingerprint: str, choice: str, note: str, now: datetime
) -> Hidden | None:
    """Hide one current problem of a host or cluster. None if it has no such problem now.

    `subject` must already be the requester's own (get_owned_host / get_owned_cluster).
    Hiding the same problem again updates its one row.
    """
    from notifications import dispatch

    if choice not in CHOICES:
        raise ValueError("unknown choice")
    with transaction.atomic():
        subject = _lock(subject)
        findings = _current(subject, now)
        finding = next((f for f in findings if f.fingerprint == fingerprint and can_hide(f)), None)
        if finding is None:
            return None
        scope = {"cluster": subject} if _is_cluster(subject) else {"host": subject}
        rows = list(
            Suppression.objects.filter(
                owner_id=subject.owner_id, fingerprint=finding.fingerprint, **scope
            ).order_by("pk")
        )
        row = rows[0] if rows else Suppression(owner_id=subject.owner_id, **scope)
        for extra in rows[1:]:
            extra.delete()
        row.rule_id = finding.rule_id
        row.subject = finding.subject
        row.kind = Suppression.Kind.EXPECTED if choice == EXPECTED else Suppression.Kind.SNOOZE
        row.expires_at = None if choice == EXPECTED else now + timedelta(days=SNOOZE_DAYS[choice])
        row.note = note
        row.full_clean()
        row.save()
        dispatch.end_quietly(subject, finding.fingerprint, now)
        _refresh_status(subject, findings, now)
    return Hidden(finding=finding, suppression=row)


def show_again(suppression: Suppression, now: datetime) -> None:
    """Delete one hidden problem (the requester's own: the view checks), so it shows again.
    The row is read outside the lock; a double submit only gets a 404 the second time.

    If it is still there, the host or cluster turns its colour now, and the next report or
    snapshot opens it with its message, like a new problem.
    """
    from notifications import dispatch

    with transaction.atomic():
        if suppression.host_id is not None:
            subject: Subject = Host.objects.select_for_update().get(pk=suppression.host_id)
        else:
            subject = Cluster.objects.select_for_update().get(pk=suppression.cluster_id)
        fingerprint = suppression.fingerprint
        suppression.delete()
        dispatch.forget_ended(subject, fingerprint)
        _refresh_status(subject, _current(subject, now), now)
