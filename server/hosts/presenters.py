"""Turn database rows into the plain dicts the templates and JSON endpoints use.

The shapes follow FRONTEND-HANDOFF.md section 6.2. The overview page and
/api/v1/overview.json share overview_context(), so they can't drift apart.

Every value here may contain text from an agent (container names, unit names...).
It is only ever output with {{ }} (auto-escaped) or as JSON, never marked safe.
"""

import re
from collections.abc import Sequence
from datetime import UTC, datetime
from typing import Any

from django.urls import reverse

from activity.models import StatusEvent
from clusters.services import node_key
from clusters.updates import latest_versions
from hosts import butter
from hosts.humanize import ago, clock, day, duration, user_zone
from hosts.models import Host
from metrics.presenters import DEFAULT_RANGE, metrics_panel
from metrics.sparks import cpu_sparks
from notifications.config import load_config
from prefs.models import Prefs
from rules.base import Finding
from rules.engine import (
    OFFLINE_RULE,
    STATUS_ORDER,
    apply_suppressions,
    effective_status,
    evaluate,
    sort_hosts,
    suppression_active,
    top_issues,
)
from rules.forms import CHOICE_LABELS, NOTE_MAX
from rules.hiding import can_hide
from rules.k8s import pod_severity
from rules.models import RuleOverride, Suppression
from rules.registry import get_rule
from rules.versions import k3s_update

STATUS_LABELS = {
    "red": "Needs you",
    "yellow": "Heads up",
    "green": "All good",
    "offline": "Offline",
    "waiting": "Waiting",
    "maintenance": "Maintenance",
}
NEEDS_ATTENTION = frozenset({"red", "yellow", "offline"})
# A parenthesised technical detail in an issue text: "immich-server exited (code 137)".
_DETAIL = re.compile(r"\s*\([^()]*\)")
_FAILED_UNIT = "systemd.unit_failed"
# "While you were away": Glass shows up to 10 (its list scrolls); Legacy shows the newest 3.
OVERVIEW_ACTIVITY = 10


class OwnerData:
    """The owner's prefs, overrides and suppressions, loaded once per request."""

    def __init__(self, owner) -> None:
        self.prefs = Prefs.objects.filter(owner=owner).first() or Prefs(owner=owner)
        self.tz = user_zone(self.prefs.timezone)
        self.overrides = list(RuleOverride.objects.filter(owner=owner))
        self.suppressions = list(Suppression.objects.filter(owner=owner))
        # Settings → Notifications: "off" rules are hidden on the pages too.
        self.notify = load_config(owner.pk)
        self._owner = owner
        self._latest = None

    @property
    def latest(self) -> dict:
        """The newest released versions for the version rules; empty unless the owner
        turned online update checks on. Loaded once, and only if somebody asks."""
        if self._latest is None:
            self._latest = latest_versions(self._owner.pk)
        return self._latest

    def status(self, host: Host, now: datetime) -> str:
        """What the UI shows: offline is worked out now, not only by the scheduler."""
        return effective_status(host, now, self.prefs.silent_after_seconds)


def active_findings(host: Host, now: datetime, data: OwnerData) -> list[Finding]:
    """The host's current problems, after overrides and suppressions.

    The connectivity.offline finding is never listed: whether a host is offline comes
    from OwnerData.status, and the UI says it in the host's "Offline · last report …"
    line, so an issue line would only repeat it.
    """
    return split_findings(host, now, data)[0]


def split_findings(
    host: Host, now: datetime, data: OwnerData
) -> tuple[list[Finding], list[Finding]]:
    """(active, hidden): the host's current problems, after overrides, split by the user's
    "This is expected" and snoozes. Offline is left out of both (see active_findings)."""
    if host.latest_report is None:
        return [], []
    findings = evaluate(
        host,
        host.latest_report,
        now,
        overrides=data.overrides,
        latest=data.latest,
        notify=data.notify,
    )
    active, hidden = apply_suppressions(findings, host, now, suppressions=data.suppressions)
    return (
        [f for f in active if f.rule_id != OFFLINE_RULE],
        [f for f in hidden if f.rule_id != OFFLINE_RULE],
    )


def hidden_list(
    host: Host, hidden: list[Finding], now: datetime, data: OwnerData
) -> list[dict[str, Any]]:
    """The host page's "Hidden here" list: every "This is expected" and running snooze of
    the host, oldest first, with the problem's text when it is still there. Notes and
    subjects are user and agent text: the template escapes them."""
    current = {f.fingerprint: f for f in hidden}
    rows = []
    seen: set[str] = set()
    for row in sorted(data.suppressions, key=lambda r: (r.created_at, r.pk)):
        if row.host_id != host.pk or not suppression_active(row, now):
            continue
        if row.fingerprint in seen:
            continue  # a duplicate (e.g. made in the admin): one line per problem
        seen.add(row.fingerprint)
        finding = current.get(row.fingerprint)
        if finding is not None:
            text = finding.text
        else:
            try:
                title = get_rule(row.rule_id).title
            except KeyError:  # renamed or removed rule, or a typo in the admin
                title = row.rule_id
            name = row.subject.partition(":")[2] or row.subject
            text = f"{title}: {name}" if name else title
        if row.kind == Suppression.Kind.EXPECTED:
            label = "This is expected"
        else:
            label = (
                f"Snoozed until {day(row.expires_at, now, data.tz)} "
                f"{clock(row.expires_at, data.tz)}"
            )
        rows.append(
            {
                "id": row.pk,
                "text": text,
                "label": label,
                "note": row.note,
                "now": finding is not None,
            }
        )
    return rows


def issue_dict(finding: Finding) -> dict[str, Any]:
    return {
        "fingerprint": finding.fingerprint,
        "rule_id": finding.rule_id,
        "subject": finding.subject,
        "text": finding.text,
        "severity": finding.severity,
        "why": finding.why,
        "fix": finding.fix,
        "category": get_rule(finding.rule_id).category,
    }


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _is_failed_service(issue: dict[str, Any]) -> bool:
    return issue.get("rule_id") == _FAILED_UNIT and str(issue.get("subject", "")).endswith(
        ".service"
    )


def short_summary(status: str, issues: Sequence[dict[str, Any]]) -> str:
    """The one short line a Glass attention card and rack unit show (hosts and clusters).

    The only implementation: the server templates print it and overview.js shows the
    "summary" field from overview.json, so the two can't disagree. The details (every
    issue) are in the card's or unit's expand region.
    issues: {"text", "rule_id"?, "subject"?} dicts, the active ones (severity not "ignore").
    """
    if status == "offline":
        return "Offline"
    if status == "waiting":
        return "Waiting for the first report"
    if status == "maintenance":
        return "Maintenance"
    if not issues:
        return "All good"
    if len(issues) == 1:
        text = issues[0]["text"]
        return _DETAIL.sub("", text).strip() or text
    if all(_is_failed_service(i) for i in issues):
        return f"{_plural(len(issues), 'service')} failed"
    return _plural(len(issues), "issue")


def finding_summary(status: str, findings: Sequence[Finding]) -> str:
    """short_summary() for a host's or cluster's active findings."""
    return short_summary(
        status, [{"text": f.text, "rule_id": f.rule_id, "subject": f.subject} for f in findings]
    )


def _problem_containers(findings: list[Finding]) -> set[str]:
    """Names of containers that have an active red or yellow docker.* finding."""
    return {
        f.subject.removeprefix("container:")
        for f in findings
        if f.rule_id.startswith("docker.") and f.severity in ("red", "yellow")
    }


def iso_utc(when: datetime | None) -> str | None:
    """A stable machine-readable time ("2026-10-15T08:00:00+00:00"), or None."""
    return when.astimezone(UTC).isoformat() if when else None


def _running(containers: list[dict]) -> int:
    return sum(1 for c in containers if c["state"] == "running")


def _card_numbers(report: dict | None, findings: list[Finding]) -> dict[str, Any]:
    """The numbers in a host card's detail strip. A check the host didn't report stays None."""
    numbers: dict[str, Any] = {"updates": None, "containers": None, "disk_max_percent": None}
    if report is None:
        return numbers
    if report.get("updates") is not None:
        numbers["updates"] = {
            "total": report["updates"]["total"],
            "security": report["updates"]["security"],
        }
    containers = report.get("containers")
    if containers is not None:
        failing = _problem_containers(findings)
        numbers["containers"] = {
            "total": len(containers),
            "running": _running(containers),
            "failing": sum(1 for c in containers if c["name"] in failing),
        }
    if report.get("disks"):
        numbers["disk_max_percent"] = max(d["percent"] for d in report["disks"])
    return numbers


# Which findings colour which overview meter. Grey (level "") unless one of these is active,
# so the colour always means "over the limit you set", never just "a high number".
METER_RULES = {
    "cpu": ("host.cpu_high",),
    "ram": ("host.memory_high",),
    "disk": ("disk.usage", "disk.inodes_low"),
}
METER_LABELS = {"cpu": "CPU", "ram": "Memory", "disk": "Fullest disk"}


def _worst_level(findings: list[Finding], rule_ids: tuple[str, ...]) -> str:
    severities = {f.severity for f in findings if f.rule_id in rule_ids}
    if "red" in severities:
        return "red"
    return "yellow" if "yellow" in severities else ""


def meters(report: dict | None, findings: list[Finding]) -> list[dict[str, Any]]:
    """The overview's three thin meters: CPU, memory and the fullest disk.

    A meter is left out when the host doesn't report its number (an agent before 0.4.0
    has no CPU or memory; the disk comes from the disks check every agent has).
    """
    report = report or {}
    data = report.get("metrics")
    data = data if isinstance(data, dict) else {}
    cpu = (data.get("cpu") or {}).get("busy_pct")
    memory = data.get("memory")
    ram = None
    if memory:
        ram = (memory["total"] - memory["available"]) * 100.0 / memory["total"]
    disk = max((d["percent"] for d in report.get("disks") or []), default=None)
    values = {"cpu": cpu, "ram": ram, "disk": disk}
    result = []
    for key in ("cpu", "ram", "disk"):
        if values[key] is None:
            continue
        result.append(
            {
                "key": key,
                "label": METER_LABELS[key],
                "percent": max(0, min(100, round(values[key]))),
                "level": _worst_level(findings, METER_RULES[key]),
            }
        )
    return result


def _kube_node(report: dict | None) -> dict | None:
    """The Kubernetes node part of a host's report, or None (agents before 0.2.0, or off)."""
    kube = report.get("kubernetes") if report else None
    node = kube.get("node") if isinstance(kube, dict) else None
    return node if isinstance(node, dict) else None


def k8s_role(report: dict | None) -> str | None:
    """server | agent | node, or None when the host isn't part of a cluster."""
    node = _kube_node(report)
    role = node.get("role") if node else None
    return role if role in ("server", "agent", "node") else None


def host_summary(host: Host, now: datetime, data: OwnerData) -> dict[str, Any]:
    """One host card on the overview."""
    status = data.status(host, now)
    findings = active_findings(host, now, data)
    # Every active issue: Legacy's rack shows the first 3, Glass's expand regions all of them.
    issues = top_issues(findings, n=len(findings))
    return {
        "id": host.pk,
        "name": host.name,
        "status": status,
        "status_label": STATUS_LABELS.get(status, status),
        "summary": finding_summary(status, issues),
        # The fingerprint lets sound.js tell a new red issue from one it already saw.
        "issues": [
            {"text": f.text, "severity": f.severity, "fingerprint": f.fingerprint} for f in issues
        ],
        "last_seen_human": ago(host.last_seen_at, now),
        "url": reverse("host-detail", args=[host.pk]),
        "k8s_role": k8s_role(host.latest_report),
        "meters": meters(host.latest_report, findings),
        **_card_numbers(host.latest_report, findings),
    }


def activity_entry(
    event: StatusEvent, now: datetime, data: OwnerData, with_day: bool = False
) -> dict[str, str]:
    entry = {
        "text": event.describe(),
        "time_human": clock(event.created_at, data.tz),
        "status": event.new_status,
    }
    if with_day:
        entry["day"] = day(event.created_at, now, data.tz)
        entry["subject"] = event.subject_name
        entry["subject_kind"] = event.subject_kind
        entry["subject_key"] = event.subject_key
        entry["text_short"] = event.describe_short()
    return entry


def overview_context(user, now: datetime) -> dict[str, Any]:
    # Imported here: clusters.presenters and network.presenters import this module.
    from clusters.models import Cluster
    from clusters.presenters import cluster_summary
    from network.presenters import network_summary

    data = OwnerData(user)
    owned = list(Host.objects.filter(owner=user))
    clusters = sorted(
        (cluster_summary(c, now, data) for c in Cluster.objects.filter(owner=user)),
        key=lambda c: (STATUS_ORDER.get(c["status"], 99), c["name"].lower(), c["id"]),
    )
    status_of = {h.pk: data.status(h, now) for h in owned}
    hosts = sort_hosts(owned, status_of=lambda h: status_of[h.pk])
    newest = max((h.last_seen_at for h in hosts if h.last_seen_at), default=None)
    events = StatusEvent.objects.owned_by(user).select_related("host", "cluster", "network")
    statuses = list(status_of.values())
    context = {
        "attention_count": sum(1 for s in statuses if s in NEEDS_ATTENTION)
        + sum(1 for c in clusters if c["status"] in NEEDS_ATTENTION),
        "updated_human": ago(newest, now),
        # The desktop summary tiles. An offline host has an unlit lamp, so it isn't
        # counted as red; the "Hosts online" tile shows it instead.
        "status_counts": {
            "red": statuses.count("red"),
            "yellow": statuses.count("yellow"),
            "green": statuses.count("green"),
            "offline": statuses.count("offline"),
        },
        "hosts_online": sum(1 for h in hosts if h.connected),
        "hosts": [host_summary(h, now, data) for h in hosts],
        "clusters": clusters,
        "network": network_summary(user, now, data),
        "activity": [activity_entry(e, now, data) for e in events[:OVERVIEW_ACTIVITY]],
    }
    sparks = cpu_sparks([h["id"] for h in context["hosts"]], now)
    for host in context["hosts"]:
        host["cpu_spark"] = sparks.get(host["id"], "")
        host["meter_by_key"] = {m["key"]: m for m in host["meters"]}
    network_status = butter.network_status(context["network"])
    if network_status and network_status[0] in ("red", "yellow"):
        context["attention_count"] += 1
    context["problems"] = problems(context, _last_changes(user), now)
    context["totals"] = overview_totals(context["hosts"])
    # Butter the Cat (hosts.butter): his mood from the statuses above, nothing else.
    context["butter"] = {"mood": butter.overview_mood(context)}
    return context


# --- The overview's problems table ---------------------------------------------------------

PROBLEM_ORDER = {"red": 0, "offline": 1, "yellow": 2}


def _last_changes(user) -> dict[tuple[str, int], datetime]:
    """When each of the user's hosts, clusters and network last changed status. One query
    per kind (each filters on its own owner, so its index is used, unlike the OR in
    owned_by()). Network notes that keep the status (old == new: "Router rebooted") are
    not a change, so they never reset "since"."""
    from django.db.models import F, Max

    changes: dict[tuple[str, int], datetime] = {}
    changed = StatusEvent.objects.exclude(old_status=F("new_status"))
    for kind in ("host", "cluster", "network"):
        rows = (
            changed.filter(**{f"{kind}__owner": user})
            .values(f"{kind}_id")
            .annotate(last=Max("created_at"))
        )
        for row in rows:
            changes[(kind, row[f"{kind}_id"])] = row["last"]
    return changes


def problems(
    context: dict[str, Any], changes: dict[tuple[str, int], datetime], now: datetime
) -> list[dict[str, Any]]:
    """One row per thing that needs the user, worst first: each red or yellow issue of a host
    or cluster, each offline host or cluster, and the network when it is down or slow.

    "since" is how long ago the subject's status last changed (the same for every row of
    one subject, not each issue's own age); "" when no change is on record
    (never a made-up duration). Texts are agent data: the template escapes them.
    """
    rows: list[dict[str, Any]] = []

    def since(kind: str, key: int) -> str:
        when = changes.get((kind, key))
        return duration((now - when).total_seconds()) if when else ""

    def add(kind: str, subject: dict[str, Any], status: str, text: str) -> None:
        rows.append(
            {
                "kind": kind,
                "name": subject["name"],
                "status": status,
                "status_label": STATUS_LABELS[status],
                "text": text,
                "since": since(kind, subject["id"]),
                "url": subject["url"],
            }
        )

    for kind, subjects in (("host", context["hosts"]), ("cluster", context["clusters"])):
        for subject in subjects:
            status = subject["status"]
            if status == "offline":
                seen = subject["last_seen_human"]
                if seen.endswith(" ago"):
                    text = f"No report for {seen.removesuffix(' ago')}"
                elif seen == "never":
                    text = "Never reported"
                else:
                    text = f"Last report {seen}"
                add(kind, subject, "offline", text)
                continue
            if status not in ("red", "yellow"):
                continue
            issues = [i for i in subject["issues"] if i["severity"] in ("red", "yellow")]
            for issue in issues:
                add(kind, subject, issue["severity"], issue["text"])
            if not issues:
                add(kind, subject, status, subject["summary"])
    network = context.get("network")
    network_status = butter.network_status(network)
    if network and network_status and network_status[0] in ("red", "yellow"):
        # A user has at most one network, so its change is the one network entry.
        network_when = next((w for (k, _), w in changes.items() if k == "network"), None)
        rows.append(
            {
                "kind": "network",
                "name": "Network",
                "status": network_status[0],
                "status_label": STATUS_LABELS[network_status[0]],
                "text": network["text"],
                "since": duration((now - network_when).total_seconds()) if network_when else "",
                "url": network["url"],
            }
        )
    rows.sort(key=lambda r: (PROBLEM_ORDER[r["status"]], r["kind"] != "network",
                             r["name"].lower()))  # fmt: skip
    return rows


def overview_totals(hosts: list[dict[str, Any]]) -> dict[str, int]:
    """The rail's two numbers: pending updates (and how many are security) and containers
    running, over the hosts that reported them. Offline hosts count with their last report."""
    totals = {"updates": 0, "security": 0, "containers_running": 0}
    for host in hosts:
        if host.get("updates"):
            totals["updates"] += host["updates"]["total"]
            totals["security"] += host["updates"]["security"]
        if host.get("containers"):
            totals["containers_running"] += host["containers"]["running"]
    return totals


def _container_sections(report: dict, findings: list[Finding]):
    containers = report.get("containers")
    if containers is None:
        return None
    problem_names = _problem_containers(findings)
    problems, healthy = [], []
    for c in containers:
        if c["name"] in problem_names:
            problems.append({"name": c["name"], "state": c["state"], "status": c["status"]})
        else:
            healthy.append({"name": c["name"], "status": c["status"]})
    return {"problems": problems, "healthy": healthy}


def _disk_rows(report: dict, findings: list[Finding]):
    disks = report.get("disks")
    if disks is None:
        return None
    levels = {f.subject: f.severity for f in findings if f.rule_id == "disk.usage"}
    return [
        {
            "mount": d["mount"],
            "percent": d["percent"],
            "level": levels.get(f"mount:{d['mount']}", "green"),
        }
        for d in disks
    ]


def host_status(host: Host, now: datetime, data: OwnerData | None = None) -> dict[str, str]:
    """The status the UI shows for one host and its words (host detail header, host settings
    title). Offline is worked out now, not only by the scheduler."""
    status = (data or OwnerData(host.owner)).status(host, now)
    return {"status": status, "status_label": STATUS_LABELS.get(status, status)}


def _kubernetes_panel(host: Host, report: dict, data: OwnerData) -> dict[str, Any] | None:
    """What the host page shows about Kubernetes: this node's role and versions, and, when
    the host is linked to a cluster, that cluster and this node's pods.

    None if the host isn't a Kubernetes node or reports no Kubernetes data.
    """
    node = _kube_node(report)
    if node is None or (node.get("role") == "none" and not node.get("helm")):
        return None
    online = data.prefs.check_updates_online
    latest = data.latest
    panel: dict[str, Any] = {
        "role": k8s_role(report),
        "dist": node.get("dist"),
        "node_name": node.get("name"),
        "k3s": node.get("k3s"),
        "kubelet": node.get("kubelet"),
        "helm": node.get("helm"),
        "k3s_stable": (latest.get("k3s") or {}).get("stable") if online else None,
        # {"state": patch | minor | current | None, "latest"}: the badge next to the version.
        "k3s_update": k3s_update(node.get("k3s"), latest.get("k3s") or {})
        if online
        else {"state": None, "latest": None},
        "helm_latest": (latest.get("helm") or {}).get("latest") if online else None,
        "updates_online": online,
        "hint": None
        if online
        else "Turn on update checks in Settings to compare with the latest releases",
        "cluster": None,
        "conditions": None,
        "pods": [],
        "ok_pods": [],
    }
    cluster = host.cluster if host.cluster_id is not None else None
    # The link is set by the server from the owner's own hosts, but check the owner anyway.
    if cluster is not None and cluster.owner_id == host.owner_id:
        panel["cluster"] = {
            "id": cluster.pk,
            "name": cluster.name,
            "url": reverse("cluster-detail", args=[cluster.pk]),
        }
        snapshot = cluster.latest_snapshot if isinstance(cluster.latest_snapshot, dict) else {}
        name = node_key(node.get("name"))
        for entry in snapshot.get("nodes") or []:
            if node_key(entry["name"]) == name:
                panel["conditions"] = {
                    "ready": entry["ready"],
                    "pressure": entry["pressure"],
                    "kubelet": entry["kubelet"],
                }
        panel["pods"] = [
            {**p, "severity": pod_severity(p)}
            for p in snapshot.get("problem_pods") or []
            if node_key(p["node"]) == name
        ]
        # Healthy pods are [name, node, restarts, age_s] by namespace (agent caps apply).
        panel["ok_pods"] = [
            {"ns": ns, "name": row[0], "restarts": row[2]}
            for ns, rows in sorted((snapshot.get("ok_pods") or {}).items())
            for row in rows
            if node_key(row[1]) == name
        ]
    return panel


def detail_context(host: Host, now: datetime, metrics_range: str = DEFAULT_RANGE) -> dict[str, Any]:
    """`metrics_range` must already be clean (metrics.presenters.clean_range)."""
    data = OwnerData(host.owner)
    findings, hidden = split_findings(host, now, data)
    report = host.latest_report
    context: dict[str, Any] = {
        "host": {
            "id": host.pk,
            "name": host.name,
            **host_status(host, now, data),
            "last_seen_human": ago(host.last_seen_at, now),
            "has_report": report is not None,
            # From the agent's last report (validated, at most 32 characters); None
            # until the first one arrives. The template escapes it like any agent data.
            "agent_version": report.get("agent_version") if report else None,
        },
        "issues": [
            {**issue_dict(f), "can_hide": can_hide(f)}
            for f in top_issues(findings, n=len(findings))
        ],
        "hidden": hidden_list(host, hidden, now, data),
        "hide_choices": list(CHOICE_LABELS.items()),
        "note_max": NOTE_MAX,
        "updates": None,
        "containers": None,
        "failed_units": None,
        "timers": None,
        "disks": None,
        "kubernetes": None,
        "metrics": None,
    }
    if report is None:
        return context
    context["metrics"] = metrics_panel(
        host, report, findings, now, metrics_range, data.overrides, data.notify
    )
    context["kubernetes"] = _kubernetes_panel(host, report, data)
    if report.get("updates") is not None:
        total = report["updates"]["total"]
        security = report["updates"]["security"]
        # The colour of each row is the severity of its live finding, so a snoozed, "expected",
        # disabled or re-rated rule shows the way the rule engine says, never from raw counts.
        levels = {
            f.rule_id: f.severity
            for f in findings
            if f.rule_id.startswith("updates.") and f.severity in ("red", "yellow")
        }
        context["updates"] = {
            "total": total,
            "security": security,
            # The non-security ones, as the "N updates pending" rule counts them. The serializer
            # rejects security > total; max() only keeps a bad stored report from showing "-2".
            "other": max(total - security, 0),
            "reboot_required": report.get("reboot_required") is True,
            "security_level": levels.get("updates.security_pending", ""),
            "other_level": levels.get("updates.pending", ""),
            "reboot_level": levels.get("updates.reboot_required", ""),
        }
    context["containers"] = _container_sections(report, findings)
    context["failed_units"] = report.get("failed_units")
    if report.get("timers") is not None:
        context["timers"] = [
            {
                "name": t["timer"],
                "last_run": t["last_run"] or "—",
                "next_run": t["next_run"] or "—",
            }
            for t in report["timers"]
        ]
    context["disks"] = _disk_rows(report, findings)
    return context


def host_preview(host: Host, now: datetime) -> dict[str, Any]:
    """The overview's host preview window (/api/v1/hosts/<id>/summary.json).

    A smaller cut of detail_context(), so the preview and the host page can never
    disagree: same status (offline worked out now), same issue filtering (no offline
    issue line), same disk levels. Only short summaries: no raw logs, no tokens, no
    container status strings. A check the host didn't report stays None, and a host
    that never reported has every section None.
    """
    detail = detail_context(host, now)
    head = detail["host"]
    report = host.latest_report
    containers = detail["containers"]
    return {
        "id": head["id"],
        "name": head["name"],
        "status": head["status"],
        "status_label": head["status_label"],
        "last_seen_human": head["last_seen_human"],
        "report_received_at": iso_utc(host.report_received_at),
        "url": reverse("host-detail", args=[host.pk]),
        "issues": [{"text": i["text"], "severity": i["severity"]} for i in detail["issues"]],
        "updates": None
        if detail["updates"] is None
        else {k: detail["updates"][k] for k in ("total", "security", "reboot_required")},
        "containers": None
        if containers is None
        else {
            "running": _running(report["containers"]),
            "problems": [{"name": c["name"], "state": c["state"]} for c in containers["problems"]],
        },
        "failed_units": detail["failed_units"],
        "disks": detail["disks"],
    }
