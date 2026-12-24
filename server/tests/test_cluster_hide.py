"""Hide a cluster problem you expect, from the cluster page (as on the host page)."""

import copy
import re

import pytest
from django.test import Client
from django.urls import reverse

from agents.consumers import ingest_report
from clusters.models import Cluster
from cronrack.dev_views import XSS_IMG, XSS_SCRIPT
from hosts.models import Host
from notifications.models import FindingState
from prefs.models import Prefs
from rules.base import fingerprint
from rules.engine import CLUSTER_OFFLINE_RULE
from rules.models import Suppression

from .sample import SAMPLE_KUBERNETES, make_cluster, make_kube_report

pytestmark = pytest.mark.django_db

GOOD_URL = "https://discord.com/api/webhooks/123456789/abcDEF_-xyz"
NOT_READY = "k8s.node_not_ready"


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    out: list[str] = []

    def fake(url, text, mood=None):
        out.append(text)
        return True

    monkeypatch.setattr("alerts.discord.send_discord", fake)
    monkeypatch.setattr("alerts.discord.ALERT_COOLDOWN_SECONDS", 0)
    return out


def snapshot(worker_ready=True, worker_name="worker-1"):
    nodes = copy.deepcopy(SAMPLE_KUBERNETES["cluster"]["nodes"])
    nodes[1]["ready"] = worker_ready
    nodes[1]["name"] = worker_name
    return make_cluster(nodes=nodes)


@pytest.fixture
def lab(alice, host, django_capture_on_commit_callbacks):
    Prefs.objects.create(
        owner=alice, discord_webhook_url=GOOD_URL, timezone="UTC", quiet_hours_enabled=False
    )
    with django_capture_on_commit_callbacks(execute=True):
        ingest_report.func(host.pk, make_kube_report(cluster=snapshot(False)), "c")
    return Cluster.objects.get(owner=alice)


def push(host, django_capture_on_commit_callbacks, **kwargs):
    with django_capture_on_commit_callbacks(execute=True):
        ingest_report.func(host.pk, make_kube_report(cluster=snapshot(**kwargs)), "c")


def node_fp(cluster, name="worker-1"):
    return fingerprint(NOT_READY, f"c{cluster.pk}", f"node:{name}")


def hide(client, cluster, fp, choice="snooze-7d", note=""):
    return client.post(
        reverse("cluster-hide", args=[cluster.pk]),
        {"fingerprint": fp, "choice": choice, "note": note},
    )


def issue_texts(client, cluster):
    data = client.get(reverse("cluster-detail-json", args=[cluster.pk])).json()
    return [i["text"] for i in data["issues"]]


# --- hiding ----------------------------------------------------------------------------------


def test_hide_a_node_not_ready(alice_client, lab, sent, host, django_capture_on_commit_callbacks):
    assert lab.status == "red"
    assert "Node worker-1 is not ready" in issue_texts(alice_client, lab)

    response = hide(alice_client, lab, node_fp(lab), note="pi switched off")

    assert response.status_code == 302
    assert response["Location"] == reverse("cluster-detail", args=[lab.pk])
    row = Suppression.objects.get()
    assert (row.cluster, row.host, row.rule_id, row.subject, row.kind) == (
        lab,
        None,
        NOT_READY,
        "node:worker-1",
        "snooze",
    )
    lab.refresh_from_db()
    assert lab.status == "green"
    assert "Node worker-1 is not ready" not in issue_texts(alice_client, lab)
    sent.clear()
    push(host, django_capture_on_commit_callbacks, worker_ready=False)
    push(host, django_capture_on_commit_callbacks, worker_ready=False)
    assert sent == []
    assert not FindingState.objects.filter(cluster=lab, resolved_at__isnull=True).exists()


def test_show_again_on_a_cluster(alice_client, lab, sent, host, django_capture_on_commit_callbacks):
    hide(alice_client, lab, node_fp(lab), choice="expected")
    row = Suppression.objects.get()
    sent.clear()
    response = alice_client.post(reverse("suppression-show", args=[row.pk]))
    assert response["Location"] == reverse("cluster-detail", args=[lab.pk])
    lab.refresh_from_db()
    assert lab.status == "red"
    push(host, django_capture_on_commit_callbacks, worker_ready=False)
    assert len(sent) == 1  # back, with its message


def test_cluster_page_has_hide_forms_and_the_hidden_list(alice_client, lab):
    page = alice_client.get(reverse("cluster-detail", args=[lab.pk])).content.decode()
    issues = page.split('id="cluster-issues"')[1].split("</ul>")[0]
    form = re.search(r'<form[^>]*action="([^"]+)"[^>]*>(.*?)</form>', issues, re.DOTALL)
    assert form.group(1) == reverse("cluster-hide", args=[lab.pk])
    assert node_fp(lab) in form.group(2)
    assert "csrfmiddlewaretoken" in form.group(2)
    hide(alice_client, lab, node_fp(lab), note="pi off")
    page = alice_client.get(reverse("cluster-detail", args=[lab.pk])).content.decode()
    assert "Hidden here (1)" in page
    assert "pi off" in page


def test_the_template_copy_has_a_form_but_no_fingerprint(alice_client, lab):
    page = alice_client.get(reverse("cluster-detail", args=[lab.pk])).content.decode()
    template = page.split('<template id="finding-template">')[1].split("</template>")[0]
    assert reverse("cluster-hide", args=[lab.pk]) in template
    assert 'name="fingerprint" value=""' in template
    assert node_fp(lab) not in template


def test_json_says_which_problems_can_be_hidden(alice_client, lab):
    data = alice_client.get(reverse("cluster-detail-json", args=[lab.pk])).json()
    assert all(i["can_hide"] is True for i in data["issues"])
    assert data["cluster"]["hide_url"] == reverse("cluster-hide", args=[lab.pk])


# --- guards ------------------------------------------------------------------------------------


def test_guard_another_users_cluster_is_404(client, bob, lab):
    client.force_login(bob)
    assert hide(client, lab, node_fp(lab)).status_code == 404
    assert not Suppression.objects.exists()


def test_guard_another_users_cluster_row_cannot_be_shown_again(client, bob, alice_client, lab):
    hide(alice_client, lab, node_fp(lab))
    client.force_login(bob)
    row = Suppression.objects.get()
    assert client.post(reverse("suppression-show", args=[row.pk])).status_code == 404
    assert Suppression.objects.exists()


def test_guard_csrf(alice, lab):
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(alice)
    assert hide(strict, lab, node_fp(lab)).status_code == 403
    assert not Suppression.objects.exists()


def test_guard_get_is_405(alice_client, lab):
    assert alice_client.get(reverse("cluster-hide", args=[lab.pk])).status_code == 405


def test_guard_a_problem_that_is_not_there_now(alice_client, lab):
    assert hide(alice_client, lab, node_fp(lab, "nas")).status_code == 302
    assert not Suppression.objects.exists()


def test_guard_a_host_fingerprint_is_refused_on_a_cluster(alice_client, lab, host):
    host_fp = fingerprint("systemd.unit_failed", host.pk, "unit:x.service")
    assert hide(alice_client, lab, host_fp).status_code == 302
    assert not Suppression.objects.exists()


def test_guard_cluster_offline_cannot_be_hidden(alice_client, lab):
    fp = fingerprint(CLUSTER_OFFLINE_RULE, f"c{lab.pk}", "")
    assert hide(alice_client, lab, fp).status_code == 302
    assert not Suppression.objects.exists()


def test_guard_malformed_is_400(alice_client, lab):
    assert hide(alice_client, lab, "zz").status_code == 400
    assert hide(alice_client, lab, node_fp(lab), choice="forever").status_code == 400
    assert not Suppression.objects.exists()


def test_guard_hostile_node_name_is_escaped(alice, alice_client, host, lab):
    ingest_report.func(
        host.pk, make_kube_report(cluster=snapshot(False, worker_name=XSS_SCRIPT)), "c"
    )
    page = alice_client.get(reverse("cluster-detail", args=[lab.pk])).content.decode()
    assert XSS_SCRIPT not in page
    hide(alice_client, lab, node_fp(lab, XSS_SCRIPT), note=XSS_IMG)
    page = alice_client.get(reverse("cluster-detail", args=[lab.pk])).content.decode()
    assert XSS_SCRIPT not in page
    assert XSS_IMG not in page


def test_guard_a_host_suppression_never_hides_a_cluster_problem(alice, alice_client, lab):
    pi = Host.objects.create(owner=alice, name="pi")
    Suppression.objects.create(
        owner=alice, host=pi, rule_id=NOT_READY, subject="node:worker-1", kind="expected"
    )
    assert "Node worker-1 is not ready" in issue_texts(alice_client, lab)


def test_hide_on_a_cluster_without_a_snapshot_finds_nothing(alice_client, cluster):
    fp = fingerprint(NOT_READY, f"c{cluster.pk}", "node:worker-1")
    assert hide(alice_client, cluster, fp).status_code == 302
    assert not Suppression.objects.exists()


def test_refresh_leaves_an_offline_cluster_offline(alice_client, lab):
    from django.utils import timezone

    from rules.hiding import refresh_cluster

    Cluster.objects.filter(pk=lab.pk).update(status="offline")
    lab.refresh_from_db()
    refresh_cluster(lab, timezone.now())
    lab.refresh_from_db()
    assert lab.status == "offline"
