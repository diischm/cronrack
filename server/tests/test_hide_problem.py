"""Hide a problem you expect: "This is expected" or a snooze, from the host page.

The Suppression model, the rule engine and the notification dispatch already honour
suppressions; these tests cover the way in (the host page and its two POST endpoints) and
that hiding really clears the overview, the host status and the Discord pings.
"""

import re
from datetime import UTC, datetime, timedelta

import pytest
from django.urls import reverse

from activity.models import StatusEvent
from hosts.models import Host
from hosts.services import save_report
from notifications.models import FindingState
from prefs.models import Prefs
from rules.engine import OFFLINE_RULE
from rules.models import Suppression

from .sample import make_report

pytestmark = pytest.mark.django_db

GOOD_URL = "https://discord.com/api/webhooks/123456789/abcDEF_-xyz"
NOON = datetime(2026, 11, 2, 12, 0, tzinfo=UTC)
UNIT_RULE = "systemd.unit_failed"


def minutes(n):
    return NOON + timedelta(minutes=n)


@pytest.fixture
def prefs(alice):
    return Prefs.objects.create(
        owner=alice, discord_webhook_url=GOOD_URL, timezone="UTC", quiet_hours_enabled=False
    )


@pytest.fixture(autouse=True)
def sent(monkeypatch):
    """Every Discord message, in order. Autouse: no test here ever reaches the network."""
    out: list[str] = []

    def fake(url, text, mood=None):
        out.append(text)
        return True

    monkeypatch.setattr("alerts.discord.send_discord", fake)
    monkeypatch.setattr("alerts.discord.ALERT_COOLDOWN_SECONDS", 0)
    return out


@pytest.fixture
def push(host, prefs, django_capture_on_commit_callbacks):
    def push(now, **changes):
        with django_capture_on_commit_callbacks(execute=True):
            save_report(host, make_report(**changes), now=now)
        host.refresh_from_db()

    return push


@pytest.fixture
def frozen(monkeypatch):
    """Pin django.utils.timezone.now() for the views (the reports use explicit times)."""
    state = {"now": minutes(1)}
    monkeypatch.setattr("django.utils.timezone.now", lambda: state["now"])
    return state


def fingerprint_of(host, unit):
    from rules.base import fingerprint

    return fingerprint(UNIT_RULE, host.pk, f"unit:{unit}")


def hide(client, host, unit, choice="expected", note="", **extra):
    data = {"fingerprint": fingerprint_of(host, unit), "choice": choice, "note": note, **extra}
    return client.post(reverse("host-hide", args=[host.pk]), data)


def overview_texts(client):
    data = client.get(reverse("overview-json")).json()
    return [p["text"] for p in data.get("problems", [])] or [
        i["text"] for h in data["hosts"] for i in h.get("issues", [])
    ]


# --- hiding ----------------------------------------------------------------------------------


def test_expected_hides_it_everywhere_and_turns_the_host_green(
    alice_client, host, push, sent, frozen
):
    push(minutes(0), failed_units=["motd-news.service"])
    assert host.status == "red"

    response = hide(alice_client, host, "motd-news.service", note="broken on purpose")

    assert response.status_code == 302
    assert response["Location"] == reverse("host-detail", args=[host.pk])
    row = Suppression.objects.get()
    assert (row.owner, row.host, row.rule_id, row.subject, row.kind, row.expires_at) == (
        host.owner,
        host,
        UNIT_RULE,
        "unit:motd-news.service",
        "expected",
        None,
    )
    assert row.note == "broken on purpose"
    host.refresh_from_db()
    assert host.status == "green"
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "Nothing needs you on this host." in page
    assert not any("motd-news" in t for t in overview_texts(alice_client))


def test_hiding_records_the_colour_change_in_the_activity_list(alice_client, host, push, frozen):
    push(minutes(0), failed_units=["motd-news.service"])
    before = StatusEvent.objects.count()
    hide(alice_client, host, "motd-news.service")
    event = StatusEvent.objects.order_by("-pk").first()
    assert StatusEvent.objects.count() == before + 1
    assert (event.old_status, event.new_status) == ("red", "green")


def test_hiding_one_of_two_keeps_the_other(alice_client, host, push, frozen):
    push(minutes(0), failed_units=["motd-news.service", "backup.service"])
    hide(alice_client, host, "motd-news.service")
    host.refresh_from_db()
    assert host.status == "red"
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "backup.service failed" in page


@pytest.mark.parametrize(("choice", "days"), [("snooze-1d", 1), ("snooze-7d", 7)])
def test_snooze_sets_its_expiry(alice_client, host, push, frozen, choice, days):
    push(minutes(0), failed_units=["x.service"])
    hide(alice_client, host, "x.service", choice=choice)
    row = Suppression.objects.get()
    assert row.kind == "snooze"
    assert row.expires_at == frozen["now"] + timedelta(days=days)


def test_a_snooze_comes_back_by_itself(alice_client, host, push, sent, frozen):
    push(minutes(0), failed_units=["x.service"])
    hide(alice_client, host, "x.service", choice="snooze-1d")
    sent.clear()
    later = minutes(1) + timedelta(days=1, minutes=1)
    push(later, failed_units=["x.service"])
    assert host.status == "red"
    assert sent == ["🔴 nas: x.service failed"]  # it opens (and pings) again


def test_hiding_again_updates_the_one_row(alice_client, host, push, frozen):
    push(minutes(0), failed_units=["x.service"])
    hide(alice_client, host, "x.service", choice="snooze-1d")
    hide(alice_client, host, "x.service", choice="expected", note="for good")
    row = Suppression.objects.get()
    assert (row.kind, row.expires_at, row.note) == ("expected", None, "for good")


# --- pings -----------------------------------------------------------------------------------


def test_hiding_an_alerting_problem_ends_its_pings_quietly(alice_client, host, push, sent, frozen):
    push(minutes(0), failed_units=["x.service"])
    assert sent == ["🔴 nas: x.service failed"]
    hide(alice_client, host, "x.service")
    push(minutes(2), failed_units=["x.service"])
    push(minutes(3), failed_units=["x.service"])
    assert sent == ["🔴 nas: x.service failed"]  # no "resolved", no reopen
    row = FindingState.objects.get()
    assert row.resolved_at is not None
    assert row.announce == ""


def test_an_unsent_open_message_is_dropped_when_hidden(
    alice_client, host, push, sent, frozen, monkeypatch
):
    monkeypatch.setattr("alerts.discord.ALERT_COOLDOWN_SECONDS", 3600)
    push(minutes(0), failed_units=["x.service"])
    push(minutes(0), failed_units=["x.service", "y.service"])  # y held by the cooldown
    assert FindingState.objects.get(subject="unit:y.service").announce == "open"
    hide(alice_client, host, "y.service")
    assert FindingState.objects.get(subject="unit:y.service").announce == ""


def test_show_again_brings_it_back_with_a_ping(alice_client, host, push, sent, frozen):
    push(minutes(0), failed_units=["x.service"])
    hide(alice_client, host, "x.service")
    sent.clear()
    row = Suppression.objects.get()

    response = alice_client.post(reverse("suppression-show", args=[row.pk]))

    assert response.status_code == 302
    assert response["Location"] == reverse("host-detail", args=[host.pk])
    assert not Suppression.objects.exists()
    host.refresh_from_db()
    assert host.status == "red"
    push(minutes(4), failed_units=["x.service"])
    assert sent == ["🔴 nas: x.service failed"]


# --- the host page ---------------------------------------------------------------------------


def test_each_problem_has_a_hide_form_with_csrf(alice_client, host, push):
    push(minutes(0), failed_units=["x.service"])
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    form = re.search(r'<form[^>]*action="([^"]+)"[^>]*>(.*?)</form>', page, re.DOTALL)
    assert form is not None
    assert form.group(1) == reverse("host-hide", args=[host.pk])
    assert "csrfmiddlewaretoken" in form.group(2)
    assert fingerprint_of(host, "x.service") in form.group(2)
    for label in ("This is expected", "Snooze 1 day", "Snooze 7 days"):
        assert label in form.group(2)


def test_the_hidden_list_shows_what_and_until_when(alice_client, host, push, frozen):
    push(minutes(0), failed_units=["x.service", "y.service"])
    hide(alice_client, host, "x.service", note="lab box")
    hide(alice_client, host, "y.service", choice="snooze-1d")
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "Hidden here (2)" in page
    assert "x.service failed" in page
    assert "This is expected" in page
    assert "lab box" in page
    assert "Snoozed until" in page
    assert "Show again" in page


def test_a_hidden_problem_that_is_gone_still_lists_with_rule_and_name(
    alice_client, host, push, frozen
):
    push(minutes(0), failed_units=["x.service"])
    hide(alice_client, host, "x.service")
    push(minutes(2), failed_units=[])
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "Hidden here (1)" in page
    assert "x.service" in page
    assert "Not happening now" in page


def test_no_hidden_list_when_nothing_is_hidden(alice_client, host, push):
    push(minutes(0), failed_units=["x.service"])
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "Hidden here" not in page


def test_an_expired_snooze_is_not_listed(alice_client, host, push, frozen):
    push(minutes(0), failed_units=["x.service"])
    hide(alice_client, host, "x.service", choice="snooze-1d")
    frozen["now"] = minutes(1) + timedelta(days=2)
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "Hidden here" not in page


# --- guards: access ----------------------------------------------------------------------------


def test_guard_another_users_host_is_404_and_nothing_written(client, bob, host, push):
    push(minutes(0), failed_units=["x.service"])
    client.force_login(bob)
    assert hide(client, host, "x.service").status_code == 404
    assert not Suppression.objects.exists()


def test_guard_another_users_suppression_cannot_be_shown_again(
    client, bob, alice_client, host, push, frozen
):
    push(minutes(0), failed_units=["x.service"])
    hide(alice_client, host, "x.service")
    row = Suppression.objects.get()
    client.force_login(bob)
    assert client.post(reverse("suppression-show", args=[row.pk])).status_code == 404
    assert Suppression.objects.filter(pk=row.pk).exists()


def test_guard_a_fingerprint_from_another_host_is_refused(alice, alice_client, host, push):
    push(minutes(0), failed_units=["x.service"])
    other = Host.objects.create(owner=alice, name="pi")
    save_report(other, make_report(failed_units=["y.service"]), now=minutes(0))
    response = alice_client.post(
        reverse("host-hide", args=[other.pk]),
        {"fingerprint": fingerprint_of(host, "x.service"), "choice": "expected"},
    )
    assert response.status_code == 302
    assert not Suppression.objects.exists()


def test_guard_anonymous_is_sent_to_login(client, host, push):
    push(minutes(0), failed_units=["x.service"])
    response = hide(client, host, "x.service")
    assert response.status_code == 302
    assert reverse("login") in response["Location"]
    assert not Suppression.objects.exists()


def test_guard_csrf_is_required(alice, host, push):
    from django.test import Client

    push(minutes(0), failed_units=["x.service"])
    strict = Client(enforce_csrf_checks=True)
    strict.force_login(alice)
    assert hide(strict, host, "x.service").status_code == 403
    assert not Suppression.objects.exists()
    Suppression.objects.create(
        owner=alice, host=host, rule_id=UNIT_RULE, subject="unit:x.service", kind="expected"
    )
    row = Suppression.objects.get()
    assert strict.post(reverse("suppression-show", args=[row.pk])).status_code == 403
    assert Suppression.objects.exists()


@pytest.mark.parametrize("name", ["host-hide", "suppression-show"])
def test_guard_get_is_not_allowed(alice_client, host, name):
    assert alice_client.get(reverse(name, args=[host.pk])).status_code == 405


# --- guards: only what is there now ------------------------------------------------------------


def test_guard_a_problem_that_is_not_there_now_is_refused(alice_client, host, push):
    push(minutes(0), failed_units=["x.service"])
    response = hide(alice_client, host, "never-failed.service")
    assert response.status_code == 302
    assert not Suppression.objects.exists()


def test_guard_offline_cannot_be_hidden(alice_client, host, push, frozen):
    from rules.base import fingerprint
    from rules.hiding import _current

    push(minutes(0))
    frozen["now"] = minutes(30)  # silent far past the 90 s threshold
    offline = fingerprint(OFFLINE_RULE, host.pk, "")
    assert offline in {f.fingerprint for f in _current(host, frozen["now"])}
    response = alice_client.post(
        reverse("host-hide", args=[host.pk]), {"fingerprint": offline, "choice": "expected"}
    )
    assert response.status_code == 302
    assert not Suppression.objects.exists()


def test_guard_a_subject_too_long_to_store_gets_no_hide_form(alice_client, host, push):
    from rules.hiding import SUBJECT_MAX

    long_unit = "u" * (SUBJECT_MAX - len("unit:") + 1) + ".service"
    push(minutes(0), failed_units=[long_unit])
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "Hide…" not in page
    assert hide(alice_client, host, long_unit).status_code == 302
    assert not Suppression.objects.exists()


@pytest.mark.parametrize(
    "data",
    [
        {"fingerprint": "not-hex", "choice": "expected"},
        {"fingerprint": "A" * 64, "choice": "expected"},
        {"choice": "expected"},
        {"fingerprint": "a" * 64, "choice": "snooze-30d"},
        {"fingerprint": "a" * 64},
        {"fingerprint": "a" * 64, "choice": "expected", "note": "n" * 201},
    ],
)
def test_guard_malformed_input_is_400(alice_client, host, push, data):
    push(minutes(0), failed_units=["x.service"])
    response = alice_client.post(reverse("host-hide", args=[host.pk]), data)
    assert response.status_code == 400
    assert not Suppression.objects.exists()


def test_guard_a_host_without_a_report_has_nothing_to_hide(alice_client, host):
    response = hide(alice_client, host, "x.service")
    assert response.status_code == 302
    assert not Suppression.objects.exists()


# --- guards: escaping --------------------------------------------------------------------------


def test_guard_agent_names_and_notes_are_escaped(alice_client, host, push, frozen):
    evil = "<script>alert(1)</script>.service"
    push(minutes(0), failed_units=[evil])
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "<script>alert(1)" not in page
    hide(alice_client, host, evil, note="<img src=x onerror=alert(2)>")
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "<script>alert(1)" not in page
    assert "<img src=x" not in page
    assert "&lt;img src=x onerror=alert(2)&gt;" in page


# --- edge cases --------------------------------------------------------------------------------


def test_an_unknown_rule_in_the_hidden_list_does_not_break_the_page(
    alice, alice_client, host, push
):
    push(minutes(0))
    Suppression.objects.create(
        owner=alice, host=host, rule_id="gone.rule", subject="thing:a", kind="expected"
    )
    page = alice_client.get(reverse("host-detail", args=[host.pk]))
    assert page.status_code == 200
    assert "gone.rule: a" in page.content.decode()


def test_duplicate_rows_list_once(alice, alice_client, host, push):
    push(minutes(0), failed_units=["x.service"])
    for _ in range(2):
        Suppression.objects.create(
            owner=alice, host=host, rule_id=UNIT_RULE, subject="unit:x.service", kind="expected"
        )
    page = alice_client.get(reverse("host-detail", args=[host.pk])).content.decode()
    assert "Hidden here (1)" in page


def test_show_again_after_the_problem_went_away(alice_client, host, push, sent, frozen):
    push(minutes(0), failed_units=["x.service"])
    hide(alice_client, host, "x.service", choice="snooze-7d")
    push(minutes(2), failed_units=[])
    sent.clear()
    alice_client.post(reverse("suppression-show", args=[Suppression.objects.get().pk]))
    host.refresh_from_db()
    assert host.status == "green"
    assert sent == []


def test_show_again_for_a_cluster_row_goes_to_the_cluster(alice, alice_client, cluster):
    row = Suppression.objects.create(
        owner=alice,
        cluster=cluster,
        rule_id="k8s.node_not_ready",
        subject="node:a",
        kind="expected",
    )
    response = alice_client.post(reverse("suppression-show", args=[row.pk]))
    assert response["Location"] == reverse("cluster-detail", args=[cluster.pk])
    assert not Suppression.objects.exists()


@pytest.mark.parametrize(("announce", "announced"), [("resolve", "red"), ("", "red"), ("open", "")])
def test_forget_ended_keeps_rows_that_owe_or_told_a_message(host, announce, announced):
    from notifications import dispatch

    FindingState.objects.create(
        owner=host.owner,
        host=host,
        fingerprint="f" * 64,
        rule_id=UNIT_RULE,
        text="x failed",
        severity="red",
        resolved_at=NOON,
        announce=announce,
        announced_severity=announced,
    )
    assert dispatch.forget_ended(host, "f" * 64) == 0
    assert FindingState.objects.count() == 1


def test_forget_ended_drops_a_quietly_ended_row(host):
    from notifications import dispatch

    FindingState.objects.create(
        owner=host.owner,
        host=host,
        fingerprint="f" * 64,
        rule_id=UNIT_RULE,
        text="x failed",
        severity="red",
        resolved_at=NOON,
    )
    assert dispatch.forget_ended(host, "f" * 64) == 1
