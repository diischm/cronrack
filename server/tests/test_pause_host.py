"""Pause a host you turned off on purpose (Host.maintenance_until, from host settings), and
quiet its Kubernetes node's "not ready" while it is paused."""

import copy
from datetime import UTC, datetime, timedelta

import pytest
from django.test import Client
from django.urls import reverse

from activity.models import StatusEvent
from agents.consumers import ingest_report
from clusters.models import Cluster
from hosts.models import Host
from hosts.services import mark_silent_hosts_offline, save_report
from notifications.models import FindingState
from prefs.models import Prefs

from .sample import SAMPLE_KUBERNETES, make_cluster, make_kube_report, make_report

pytestmark = pytest.mark.django_db

GOOD_URL = "https://discord.com/api/webhooks/123456789/abcDEF_-xyz"
NOON = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)


def minutes(n):
    return NOON + timedelta(minutes=n)


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    out: list[str] = []

    def fake(url, text, mood=None):
        out.append(text)
        return True

    monkeypatch.setattr("alerts.discord.send_discord", fake)
    monkeypatch.setattr("alerts.discord.ALERT_COOLDOWN_SECONDS", 0)
    return out


@pytest.fixture
def prefs(alice):
    return Prefs.objects.create(
        owner=alice, discord_webhook_url=GOOD_URL, timezone="UTC", quiet_hours_enabled=False
    )


@pytest.fixture
def frozen(monkeypatch):
    state = {"now": minutes(1)}
    monkeypatch.setattr("django.utils.timezone.now", lambda: state["now"])
    return state


@pytest.fixture
def pi(alice, prefs, django_capture_on_commit_callbacks):
    """A host that reported once at noon and then went silent (switched off)."""
    pi = Host.objects.create(owner=alice, name="pi", learning_until=NOON)
    with django_capture_on_commit_callbacks(execute=True):
        save_report(pi, make_report(), now=NOON)
    pi.refresh_from_db()
    return pi


def go_offline(pi, when, django_capture_on_commit_callbacks):
    with django_capture_on_commit_callbacks(execute=True):
        mark_silent_hosts_offline(now=when)
    pi.refresh_from_db()


def pause(client, host, days="7"):
    return client.post(reverse("host-pause", args=[host.pk]), {"days": days})


def problem_names(client):
    return [p["name"] for p in client.get(reverse("overview-json")).json()["problems"]]


# --- A. pausing a host -------------------------------------------------------------------------


def test_pausing_an_offline_host_takes_it_off_the_problems_list(
    alice_client, pi, frozen, sent, django_capture_on_commit_callbacks
):
    go_offline(pi, minutes(30), django_capture_on_commit_callbacks)
    frozen["now"] = minutes(31)
    assert "pi" in problem_names(alice_client)
    sent.clear()

    response = pause(alice_client, pi, "7")

    assert response.status_code == 302
    assert response["Location"] == reverse("host-settings", args=[pi.pk])
    pi.refresh_from_db()
    assert pi.maintenance_until == minutes(31) + timedelta(days=7)
    assert pi.status == "maintenance"
    assert "pi" not in problem_names(alice_client)
    assert sent == []
    # Its open "stopped reporting" row ended quietly.
    assert not FindingState.objects.filter(host=pi, resolved_at__isnull=True).exists()


@pytest.mark.parametrize("days", ["1", "7", "30"])
def test_pause_lengths(alice_client, pi, frozen, days):
    pause(alice_client, pi, days)
    pi.refresh_from_db()
    assert pi.maintenance_until == frozen["now"] + timedelta(days=int(days))


def test_pausing_again_extends_from_now(alice_client, pi, frozen):
    pause(alice_client, pi, "1")
    frozen["now"] = minutes(60)
    pause(alice_client, pi, "30")
    pi.refresh_from_db()
    assert pi.maintenance_until == minutes(60) + timedelta(days=30)


def test_pausing_records_one_activity_entry(alice_client, pi, frozen):
    before = StatusEvent.objects.filter(host=pi).count()
    pause(alice_client, pi)
    event = StatusEvent.objects.filter(host=pi).order_by("-pk").first()
    assert StatusEvent.objects.filter(host=pi).count() == before + 1
    assert event.new_status == "maintenance"
    assert event.describe() == "pi was paused"


def test_a_paused_host_is_not_marked_offline_and_sends_nothing(
    alice_client, pi, frozen, sent, django_capture_on_commit_callbacks
):
    pause(alice_client, pi, "7")
    sent.clear()
    go_offline(pi, minutes(60), django_capture_on_commit_callbacks)
    assert pi.status == "maintenance"
    assert sent == []


def test_when_the_pause_ends_a_host_still_off_goes_offline_with_one_alert(
    alice_client, pi, frozen, sent, django_capture_on_commit_callbacks
):
    pause(alice_client, pi, "1")
    sent.clear()
    go_offline(pi, minutes(1) + timedelta(days=1, minutes=1), django_capture_on_commit_callbacks)
    assert pi.status == "offline"
    assert len(sent) == 1
    assert "pi" in sent[0]


def test_resume_now(alice_client, pi, frozen, sent, django_capture_on_commit_callbacks):
    pause(alice_client, pi, "7")
    response = alice_client.post(reverse("host-resume", args=[pi.pk]))
    assert response.status_code == 302
    pi.refresh_from_db()
    assert pi.maintenance_until is None
    assert pi.status != "maintenance"
    # Still switched off: the next scheduler pass marks it offline, with its alert.
    sent.clear()
    go_offline(pi, minutes(30), django_capture_on_commit_callbacks)
    assert pi.status == "offline"
    assert len(sent) == 1


def test_resume_of_a_reporting_host_takes_its_colour_from_the_report(
    alice, alice_client, frozen, prefs
):
    host = Host.objects.create(owner=alice, name="nas", learning_until=NOON, connected=True)
    save_report(host, make_report(failed_units=["x.service"]), now=minutes(0))
    pause(alice_client, host)
    alice_client.post(reverse("host-resume", args=[host.pk]))
    host.refresh_from_db()
    assert host.status == "red"


def test_settings_page_offers_pause_and_says_until_when(alice_client, pi, frozen):
    page = alice_client.get(reverse("host-settings", args=[pi.pk])).content.decode()
    for label in ("Pause 1 day", "Pause 7 days", "Pause 30 days"):
        assert label in page
    assert "Resume now" not in page
    pause(alice_client, pi, "7")
    page = alice_client.get(reverse("host-settings", args=[pi.pk])).content.decode()
    assert "Paused until 9 Nov 2026" in page
    assert "Resume now" in page


def test_paused_is_the_word_on_the_overview_and_host_page(alice_client, pi, frozen):
    pause(alice_client, pi, "7")
    data = alice_client.get(reverse("overview-json")).json()
    row = next(h for h in data["hosts"] if h["name"] == "pi")
    assert row["status_label"] == "Paused"
    page = alice_client.get(reverse("host-detail", args=[pi.pk])).content.decode()
    assert "Paused until 9 Nov 2026" in page


# --- A. guards ----------------------------------------------------------------------------------


def test_guard_another_users_host_is_404(client, bob, pi):
    client.force_login(bob)
    assert pause(client, pi).status_code == 404
    assert client.post(reverse("host-resume", args=[pi.pk])).status_code == 404
    pi.refresh_from_db()
    assert pi.maintenance_until is None


@pytest.mark.parametrize("days", ["0", "2", "31", "365", "", "x", "-1"])
def test_guard_only_the_fixed_lengths(alice_client, pi, days):
    assert pause(alice_client, pi, days).status_code == 400
    pi.refresh_from_db()
    assert pi.maintenance_until is None


def test_guard_csrf(alice, pi):
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(alice)
    assert pause(strict, pi).status_code == 403
    assert strict.post(reverse("host-resume", args=[pi.pk])).status_code == 403
    pi.refresh_from_db()
    assert pi.maintenance_until is None


@pytest.mark.parametrize("name", ["host-pause", "host-resume"])
def test_guard_get_is_405(alice_client, pi, name):
    assert alice_client.get(reverse(name, args=[pi.pk])).status_code == 405


def test_guard_anonymous_goes_to_login(client, pi):
    response = pause(client, pi)
    assert reverse("login") in response["Location"]
    pi.refresh_from_db()
    assert pi.maintenance_until is None


# --- B. the node of a paused host ---------------------------------------------------------------


def two_nodes(worker_ready: bool) -> dict:
    nodes = copy.deepcopy(SAMPLE_KUBERNETES["cluster"]["nodes"])
    nodes[1]["ready"] = worker_ready
    return make_cluster(nodes=nodes)


@pytest.fixture
def lab(alice, host, prefs):
    """alice's 'nas' reports a cluster whose node 'worker-1' is her host 'worker-1'."""
    worker = Host.objects.create(owner=alice, name="worker-1", learning_until=NOON)
    save_report(worker, make_report(hostname="worker-1"), now=NOON)
    ingest_report.func(host.pk, make_kube_report(cluster=two_nodes(True)), "c")
    return Cluster.objects.get(owner=alice)


def cluster_texts(client, cluster):
    data = client.get(reverse("cluster-detail-json", args=[cluster.pk])).json()
    return [i["text"] for i in data["issues"]]


def test_not_ready_node_of_a_paused_host_is_quiet(
    alice_client, alice, host, lab, sent, django_capture_on_commit_callbacks
):
    worker = Host.objects.get(owner=alice, name="worker-1")
    with django_capture_on_commit_callbacks(execute=True):
        ingest_report.func(host.pk, make_kube_report(cluster=two_nodes(False)), "c")
    assert "Node worker-1 is not ready" in cluster_texts(alice_client, lab)
    assert any("worker-1" in m for m in sent)
    pause(alice_client, worker)
    sent.clear()
    for _ in range(4):  # more than RESOLVE_AFTER snapshots
        with django_capture_on_commit_callbacks(execute=True):
            ingest_report.func(host.pk, make_kube_report(cluster=two_nodes(False)), "c")
    assert "Node worker-1 is not ready" not in cluster_texts(alice_client, lab)
    lab.refresh_from_db()
    assert lab.status == "green"
    assert sent == []  # ended quietly: no "resolved" while the node is still down
    row = FindingState.objects.get(cluster=lab, subject="node:worker-1")
    assert row.resolved_at is not None and row.announce == ""


def test_pausing_quiets_the_node_at_once(alice_client, alice, host, lab):
    worker = Host.objects.get(owner=alice, name="worker-1")
    ingest_report.func(host.pk, make_kube_report(cluster=two_nodes(False)), "c")
    lab.refresh_from_db()
    assert lab.status == "red"
    pause(alice_client, worker)
    lab.refresh_from_db()
    assert lab.status == "green"


def test_only_not_ready_is_quieted_and_only_for_that_node(alice_client, alice, host, lab):
    worker = Host.objects.get(owner=alice, name="worker-1")
    pause(alice_client, worker)
    nodes = copy.deepcopy(SAMPLE_KUBERNETES["cluster"]["nodes"])
    nodes[0]["ready"] = False  # nas itself
    nodes[1]["pressure"] = ["MemoryPressure"]
    ingest_report.func(host.pk, make_kube_report(cluster=make_cluster(nodes=nodes)), "c")
    texts = cluster_texts(alice_client, lab)
    assert "Node nas is not ready" in texts
    assert any(t.startswith("Node worker-1 under pressure") for t in texts)


def test_guard_another_users_paused_host_of_the_same_name_quiets_nothing(
    alice_client, bob, host, lab
):
    other = Host.objects.create(
        owner=bob, name="worker-1", cluster=lab, maintenance_until=minutes(60 * 24 * 365 * 2)
    )
    save_report(other, make_report(hostname="worker-1"), now=NOON)
    Host.objects.filter(pk=other.pk).update(cluster=lab, maintenance_until=other.maintenance_until)
    ingest_report.func(host.pk, make_kube_report(cluster=two_nodes(False)), "c")
    assert "Node worker-1 is not ready" in cluster_texts(alice_client, lab)


def test_guard_a_running_host_of_the_same_name_keeps_the_node_loud(
    alice, alice_client, host, lab, frozen
):
    frozen["now"] = datetime.now(UTC)
    worker = Host.objects.get(owner=alice, name="worker-1")
    twin = Host.objects.create(owner=alice, name="worker-1-twin", learning_until=NOON)
    save_report(twin, make_report(hostname="worker-1.lan"), now=NOON)
    pause(alice_client, worker)
    ingest_report.func(host.pk, make_kube_report(cluster=two_nodes(False)), "c")
    assert Host.objects.filter(cluster=lab, name="worker-1-twin").exists()
    assert "Node worker-1 is not ready" in cluster_texts(alice_client, lab)


def test_a_host_that_never_reported_cannot_be_paused(alice, alice_client, prefs):
    new = Host.objects.create(owner=alice, name="new")
    assert pause(alice_client, new).status_code == 400
    page = alice_client.get(reverse("host-settings", args=[new.pk])).content.decode()
    assert "Pause 7 days" not in page


def test_the_node_comes_back_when_the_pause_ends(alice_client, alice, host, lab, frozen):
    worker = Host.objects.get(owner=alice, name="worker-1")
    frozen["now"] = datetime.now(UTC)
    pause(alice_client, worker, "1")
    frozen["now"] = datetime.now(UTC) + timedelta(days=2)
    ingest_report.func(host.pk, make_kube_report(cluster=two_nodes(False)), "c")
    assert "Node worker-1 is not ready" in cluster_texts(alice_client, lab)
