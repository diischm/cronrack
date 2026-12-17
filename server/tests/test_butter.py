"""Butter the Cat (hosts.butter): one mood rule for the overview and for Discord.

Guards: the rule at every threshold; fail closed (unknown or broken -> on_call, never
asleep); only the owner's own data counts (page, JSON and Discord); the Discord picture is
an attachment with fixed names, keeps the no-mentions rule, keeps the SSRF check, and falls
back to the plain message; the Settings switch turns him off; the overview shows him calm
(no glow, no motion, no live region) and overview.js only uses the listed moods.
"""

import json
import re
import struct
from datetime import timedelta
from pathlib import Path
from unittest import mock

import pytest
from django.test import Client, override_settings
from django.utils import timezone

from alerts import discord
from alerts.discord import send_discord
from clusters.models import Cluster
from hosts import butter
from hosts.butter import ALARMED, ASLEEP, AWAKE, ON_CALL
from hosts.models import Host
from notifications import dispatch
from notifications.summary import send_daily_summaries
from prefs.models import Prefs

from .sample import make_report
from .test_host_views import make_host, make_silent_host

pytestmark = pytest.mark.django_db

SERVER = Path(__file__).resolve().parent.parent
STATIC = SERVER / "static" / "cronrack"
GOOD_URL = "https://discord.com/api/webhooks/123456789/abcDEF_-xyz"


# --- 1. The rule ------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("statuses", "expected"),
    [
        ([], AWAKE),  # no hosts yet: nothing to watch
        (["waiting"], AWAKE),
        (["green", "waiting"], AWAKE),
        (["green"], ASLEEP),
        (["green", "green", "maintenance"], ASLEEP),
        (["maintenance"], ASLEEP),
        (["yellow"], ON_CALL),
        (["yellow"] * 5, ON_CALL),  # warnings alone never alarm him
        (["red"], ON_CALL),
        (["offline"], ON_CALL),
        (["red", "yellow"], ON_CALL),  # 1 red, 2 need you
        (["red", "offline"], ON_CALL),
        (["red", "red"], ALARMED),
        (["offline", "offline"], ALARMED),  # likely an outage
        (["red", "yellow", "yellow"], ALARMED),  # 1 red, 3 need you
        (["red", "yellow", "offline", "green"], ALARMED),
        (["yellow", "yellow", "offline"], ON_CALL),  # 3 need you but nothing red
        (["waiting", "yellow"], ON_CALL),  # needs you beats waiting
    ],
)
def test_the_mood_rule(statuses, expected):
    assert butter.mood(statuses) == expected


@pytest.mark.parametrize("statuses", [["green", "purple"], ["green", None], ["green", ""]])
def test_an_unknown_status_is_never_asleep(statuses):
    assert butter.mood(statuses) == ON_CALL


def test_unknown_status_does_not_hide_alarmed():
    assert butter.mood(["red", "red", "purple"]) == ALARMED


def test_an_error_while_working_it_out_is_on_call():
    class Broken:
        def __iter__(self):
            raise RuntimeError("boom")

    assert butter.mood(Broken()) == ON_CALL
    assert butter.overview_mood({"hosts": [None]}) == ON_CALL


@pytest.mark.parametrize(
    ("state", "expected"),
    [
        ("ok", ASLEEP),
        ("internet_slow", ON_CALL),
        ("dns_failing", ON_CALL),
        ("router_down", ON_CALL),
        ("unknown", ON_CALL),  # fail closed
        ("something-new", ON_CALL),
    ],
)
def test_the_network_counts(state, expected):
    context = {"hosts": [{"status": "green"}], "clusters": [], "network": {"state": state}}
    assert butter.overview_mood(context) == expected


def test_a_red_network_and_a_red_host_alarm_him():
    context = {"hosts": [{"status": "red"}], "network": {"state": "internet_down"}}
    assert butter.overview_mood(context) == ALARMED


def test_every_mood_has_a_file_and_alt_text():
    assert set(butter.FILES) == set(butter.ALT) == set(butter.MOODS)


# --- 2. The pictures ---------------------------------------------------------------------------


def png_header(path: Path) -> tuple[int, int, int, int]:
    """(width, height, bit depth, colour type) from a PNG's IHDR chunk (stdlib only)."""
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n" and data[12:16] == b"IHDR"
    return struct.unpack(">IIBB", data[16:26])


@pytest.mark.parametrize("name", ["asleep", "awake", "on-call", "alarmed"])
def test_the_pictures_are_rgba_pngs_at_their_sizes(name):
    small = png_header(STATIC / "img" / "butter" / f"{name}.png")
    big = png_header(STATIC / "img" / "butter" / "discord" / f"{name}.png")
    assert small == (40, 40, 8, 6)  # 8-bit RGBA: transparent background
    assert big == (80, 80, 8, 6)
    assert (STATIC / "img" / "butter" / "discord" / f"{name}.png").stat().st_size < 4096


def test_he_is_shown_at_a_whole_multiple_of_his_pixels():
    """Pixel art only stays sharp at 1x, 2x, 3x..., so CSS and the tag must agree on one."""
    css = (STATIC / "css" / "pages.css").read_text(encoding="utf-8")
    tag = (SERVER / "templates" / "components" / "butter.html").read_text(encoding="utf-8")
    rule = re.search(r"^\.butter \{([^}]*)\}", css, re.MULTILINE)[1]
    sizes = {int(n) for n in re.findall(r"(?:width|height): (\d+)px", rule)}
    sizes |= {int(n) for n in re.findall(r'id="butter" width="(\d+)" height="(\d+)"', tag)[0]}
    assert sizes == {80}
    assert 80 % 40 == 0  # the pictures are 40 px (test above)
    assert "image-rendering: pixelated" in rule


# --- 3. The overview -----------------------------------------------------------------------------


def butter_img(html: str) -> str:
    match = re.search(r'<img class="butter"[^>]*>', html, re.DOTALL)
    assert match, "Butter is not on the page"
    return match.group(0)


def test_overview_shows_butter_asleep_when_all_is_green(alice_client: Client, alice):
    make_host(alice, "nas", "green", make_report())
    html = alice_client.get("/").content.decode()
    img = butter_img(html)
    assert 'data-mood="asleep"' in img
    assert "img/butter/asleep.png" in img
    assert 'alt="Butter the Cat, asleep"' in img
    assert 'width="80" height="80"' in img
    assert alice_client.get("/api/v1/overview.json").json()["butter"] == {"mood": "asleep"}


def test_overview_with_no_hosts_shows_butter_awake(alice_client: Client):
    assert 'data-mood="awake"' in butter_img(alice_client.get("/").content.decode())


def test_overview_one_red_host_is_on_call(alice_client: Client, alice):
    make_host(alice, "nas", "red", make_report(failed_units=["x.service"]))
    make_host(alice, "pi", "green", make_report())
    assert alice_client.get("/api/v1/overview.json").json()["butter"]["mood"] == ON_CALL


def test_overview_two_red_hosts_alarm_him(alice_client: Client, alice):
    make_host(alice, "nas", "red", make_report(failed_units=["x.service"]))
    make_host(alice, "pi", "red", make_report(failed_units=["y.service"]))
    html = alice_client.get("/").content.decode()
    assert 'data-mood="alarmed"' in butter_img(html)
    assert alice_client.get("/api/v1/overview.json").json()["butter"]["mood"] == ALARMED


def test_two_silent_hosts_alarm_him(alice_client: Client, alice):
    make_silent_host(alice, "a")
    make_silent_host(alice, "b")
    assert alice_client.get("/api/v1/overview.json").json()["butter"]["mood"] == ALARMED


def test_a_red_cluster_counts(alice_client: Client, alice):
    make_host(alice, "nas", "red", make_report(failed_units=["x.service"]))
    cluster = Cluster.objects.create(owner=alice, uid="u-1", name="lab")
    with mock.patch("clusters.presenters.effective_cluster_status", return_value="red") as status:
        data = alice_client.get("/api/v1/overview.json").json()
    assert status.called and data["clusters"][0]["id"] == cluster.pk
    assert data["butter"]["mood"] == ALARMED


def test_another_users_problems_never_change_my_butter(alice_client: Client, alice, bob):
    make_host(alice, "mine", "green", make_report())
    make_host(bob, "b1", "red", make_report(failed_units=["x.service"]))
    make_host(bob, "b2", "red", make_report(failed_units=["y.service"]))
    assert alice_client.get("/api/v1/overview.json").json()["butter"]["mood"] == ASLEEP
    assert 'data-mood="asleep"' in butter_img(alice_client.get("/").content.decode())
    assert butter.owner_mood(alice.pk, timezone.now()) == ASLEEP
    assert butter.owner_mood(bob.pk, timezone.now()) == ALARMED


def test_the_overview_json_needs_a_login(client: Client):
    response = client.get("/api/v1/overview.json")
    assert response.status_code in (302, 401, 403)
    assert b"butter" not in response.content


def test_an_unknown_mood_renders_as_on_call(rf, alice):
    from django.template.loader import render_to_string

    html = render_to_string("components/butter.html", {"butter": {"mood": '"><script>'}})
    img = butter_img(html)
    assert 'data-mood="on_call"' in img and "on-call.png" in img
    assert "<script>" not in html
    assert 'data-mood="on_call"' in render_to_string("components/butter.html", {})


def test_template_alt_texts_equal_the_python_ones():
    html = (SERVER / "templates" / "components" / "butter.html").read_text(encoding="utf-8")
    for mood, alt in butter.ALT.items():
        assert f'data-mood="{mood}" ' in html
        assert html.count(f'"{alt}"') == 2  # the <img> branch and the #butter-moods entry


def test_butter_is_not_a_live_region_and_not_a_heading():
    html = (SERVER / "templates" / "components" / "butter.html").read_text(encoding="utf-8")
    assert "aria-live" not in html and 'role="status"' not in html
    overview = (SERVER / "templates" / "hosts" / "overview.html").read_text(encoding="utf-8")
    hello = overview.split('<div class="overview-hello g-only">', 1)[1].split("</div>", 1)[0]
    # Butter sits beside the headline, not inside it (the heading's name stays the answer).
    assert hello.index("butter.html") < hello.index("<h1")


def test_butter_is_calm_no_glow_no_motion():
    css = (STATIC / "css" / "pages.css").read_text(encoding="utf-8")
    css += (STATIC / "css" / "glass.css").read_text(encoding="utf-8")
    rules = [r for r in re.findall(r"([^{}]*)\{([^{}]*)\}", css) if "butter" in r[0]]
    assert rules
    for selector, body in rules:
        for banned in ("shadow", "glow", "animation", "transition", "filter", "border-radius"):
            assert banned not in body, (selector, banned)
    assert any("image-rendering: pixelated" in body for _, body in rules)


def test_overview_js_only_uses_the_listed_moods_and_fails_closed():
    js = (STATIC / "js" / "overview.js").read_text(encoding="utf-8")
    fn = js.split("function setButter(mood, offline)", 1)[1].split("\n  }\n", 1)[0]
    assert 'const BUTTER_MOODS = ["asleep", "awake", "on_call", "alarmed"];' in js
    assert 'BUTTER_MOODS.includes(mood) ? mood : "on_call"' in fn  # unknown -> on call
    assert "choice.dataset.src" in fn and "choice.dataset.alt" in fn  # never from the JSON
    assert "innerHTML" not in fn
    assert "setButter(null, true)" in js  # a failed refresh shows him worried
    # He changes together with the headline, never ahead of it.
    swap = js.split("function swap() {", 1)[1].split("\n    }\n", 1)[0]
    assert "renderHead(data, hosts.length);\n      setButter(data.butter" in swap
    assert js.count("setButter(data.butter") == 1


@override_settings(DEBUG=True)
@pytest.mark.parametrize("mood", ["asleep", "awake", "on_call", "alarmed"])
def test_dev_preview_can_show_every_mood(alice_client: Client, mood):
    html = alice_client.get(f"/dev/preview/?butter={mood}").content.decode()
    assert f'data-mood="{mood}"' in butter_img(html)


@override_settings(DEBUG=False)
def test_dev_preview_is_still_404_in_production(alice_client: Client):
    assert alice_client.get("/dev/preview/?butter=alarmed").status_code == 404


# --- 4. Discord --------------------------------------------------------------------------------


def fake_response(status=204):
    response = mock.MagicMock()
    response.status = status
    response.__enter__.return_value = response
    return response


def parse_multipart(request):
    content_type = request.get_header("Content-type")
    boundary = content_type.split("boundary=", 1)[1]
    parts = request.data.split(f"--{boundary}".encode())
    assert parts[-1].strip() == b"--"
    out = {}
    for part in parts[1:-1]:
        head, body = part.split(b"\r\n\r\n", 1)
        name = re.search(rb'name="([^"]+)"', head).group(1).decode()
        out[name] = (head.decode(), body[:-2])  # minus the trailing CRLF
    return out


def test_with_a_mood_the_picture_is_attached_and_mentions_stay_off():
    with mock.patch("alerts.discord._opener") as opener:
        opener.open.return_value = fake_response()
        assert send_discord(GOOD_URL, "@everyone disk full", mood=ALARMED) is True

    request = opener.open.call_args.args[0]
    assert request.full_url == GOOD_URL and request.get_method() == "POST"
    parts = parse_multipart(request)
    payload = json.loads(parts["payload_json"][1])
    assert payload["content"] == "@everyone disk full"  # the text stays the text
    assert payload["allowed_mentions"] == {"parse": []}
    assert payload["attachments"] == [
        {"id": 0, "filename": "butter-alarmed.png", "description": butter.ALT[ALARMED]}
    ]
    head, png = parts["files[0]"]
    assert 'filename="butter-alarmed.png"' in head and "Content-Type: image/png" in head
    assert png == (STATIC / "img" / "butter" / "discord" / "alarmed.png").read_bytes()
    assert "embeds" not in payload


@pytest.mark.parametrize("mood", [None, "", "purple", ["asleep"], 5])
def test_without_a_known_mood_the_message_is_plain_json(mood):
    with mock.patch("alerts.discord._opener") as opener:
        opener.open.return_value = fake_response()
        assert send_discord(GOOD_URL, "hi", mood=mood) is True
    request = opener.open.call_args.args[0]
    assert request.get_header("Content-type") == "application/json"
    assert json.loads(request.data) == {"content": "hi", "allowed_mentions": {"parse": []}}


def test_a_missing_picture_falls_back_to_the_plain_message(tmp_path, monkeypatch, caplog):
    monkeypatch.setattr(discord, "BUTTER_DISCORD_DIR", tmp_path)
    with mock.patch("alerts.discord._opener") as opener:
        opener.open.return_value = fake_response()
        assert send_discord(GOOD_URL, "hi", mood=ASLEEP) is True
    assert json.loads(opener.open.call_args.args[0].data)["content"] == "hi"
    assert "abcDEF" not in caplog.text


def test_the_ssrf_check_still_runs_with_a_picture():
    with mock.patch("alerts.discord._opener") as opener:
        assert send_discord("https://evil.example/api/webhooks/1/a", "hi", mood=ALARMED) is False
    opener.open.assert_not_called()


def test_a_failure_with_a_picture_never_raises(caplog):
    with mock.patch("alerts.discord._opener") as opener:
        opener.open.side_effect = TimeoutError()
        assert send_discord(GOOD_URL, "hi", mood=ON_CALL) is False
    assert "abcDEF" not in caplog.text


def test_emoji_text_with_a_picture_round_trips():
    with mock.patch("alerts.discord._opener") as opener:
        opener.open.return_value = fake_response()
        assert send_discord(GOOD_URL, "🔴 nas: disk full", mood=ON_CALL) is True
    parts = parse_multipart(opener.open.call_args.args[0])
    assert json.loads(parts["payload_json"][1])["content"] == "🔴 nas: disk full"


def test_the_boundary_never_appears_in_the_parts():
    with mock.patch("alerts.discord.secrets.token_hex", side_effect=["aa" * 16, "bb" * 16]):
        body, content_type = discord._multipart({"content": "x" + "aa" * 16}, "b.png", b"png")
    assert content_type.endswith("bb" * 16)
    assert body.count(b"bb" * 16) == 3  # two parts + the closing line


# --- 5. Which mood a message gets ---------------------------------------------------------------


@pytest.fixture
def prefs(alice):
    return Prefs.objects.create(
        owner=alice, discord_webhook_url=GOOD_URL, timezone="UTC", quiet_hours_enabled=False
    )


@pytest.fixture
def sends(monkeypatch):
    out: list[tuple[str, str | None]] = []

    def fake(url, text, mood=None):
        out.append((text, mood))
        return True

    monkeypatch.setattr("alerts.discord.send_discord", fake)
    monkeypatch.setattr("alerts.discord.ALERT_COOLDOWN_SECONDS", 0)
    return out


def push(host, now, report, capture):
    from hosts.services import save_report

    with capture(execute=True):
        save_report(host, report, now=now)


def test_alerts_carry_the_owners_mood_at_send_time(
    alice, bob, prefs, sends, django_capture_on_commit_callbacks
):
    # Bob's trouble must never reach Alice's cat.
    make_host(bob, "b1", "red", make_report(failed_units=["x.service"]))
    make_host(bob, "b2", "red", make_report(failed_units=["y.service"]))
    host = make_host(alice, "nas", "green", make_report())
    now = timezone.now()
    push(host, now, make_report(failed_units=["x.service"]), django_capture_on_commit_callbacks)
    assert sends[-1][1] == ON_CALL
    for minute in (1, 2, 3):  # the flap guard needs 2 clean reports to resolve
        push(
            host, now + timedelta(minutes=minute), make_report(), django_capture_on_commit_callbacks
        )
    assert "resolved" in sends[-1][0].lower() or "✅" in sends[-1][0]
    assert sends[-1][1] == ASLEEP


def test_switched_off_messages_go_out_without_butter(
    alice, prefs, sends, django_capture_on_commit_callbacks
):
    Prefs.objects.filter(pk=prefs.pk).update(butter_in_discord=False)
    host = make_host(alice, "nas", "green", make_report())
    push(
        host,
        timezone.now(),
        make_report(failed_units=["x.service"]),
        django_capture_on_commit_callbacks,
    )
    assert sends and sends[-1][1] is None


def test_for_message_needs_prefs_with_butter_on(alice):
    assert butter.for_message(None, timezone.now()) is None
    off = Prefs(owner=alice, butter_in_discord=False)
    assert butter.for_message(off, timezone.now()) is None
    assert butter.for_message(Prefs(owner=alice), timezone.now()) == AWAKE


def test_for_message_never_raises(alice):
    class BrokenPrefs:
        @property
        def butter_in_discord(self):
            raise RuntimeError("db gone")

    assert butter.for_message(BrokenPrefs(), timezone.now()) == ON_CALL


def test_a_broken_butter_never_loses_an_alert(
    alice, prefs, sends, monkeypatch, django_capture_on_commit_callbacks
):
    monkeypatch.setattr(butter, "owner_mood", mock.Mock(side_effect=RuntimeError("boom")))
    host = make_host(alice, "nas", "green", make_report())
    push(
        host,
        timezone.now(),
        make_report(failed_units=["x.service"]),
        django_capture_on_commit_callbacks,
    )
    assert sends and sends[-1][1] == ON_CALL  # sent anyway, Butter worried


def test_a_failed_send_with_butter_keeps_the_outbox(
    alice, prefs, monkeypatch, django_capture_on_commit_callbacks
):
    from notifications.models import FindingState

    monkeypatch.setattr("alerts.discord.send_discord", lambda url, text, mood=None: False)
    monkeypatch.setattr("alerts.discord.ALERT_COOLDOWN_SECONDS", 0)
    host = make_host(alice, "nas", "green", make_report())
    push(
        host,
        timezone.now(),
        make_report(failed_units=["x.service"]),
        django_capture_on_commit_callbacks,
    )
    assert FindingState.objects.filter(host=host).exclude(announce="").exists()


def test_another_users_cluster_never_changes_my_butter(alice, bob):
    Cluster.objects.create(owner=bob, uid="u-bob-1", name="bob-1")
    Cluster.objects.create(owner=bob, uid="u-bob-2", name="bob-2")
    Cluster.objects.create(owner=alice, uid="u-alice", name="mine")

    def status(cluster, *args, **kwargs):
        return "red" if cluster.owner_id == bob.pk else "green"

    with mock.patch("clusters.presenters.effective_cluster_status", side_effect=status):
        assert butter.owner_mood(alice.pk, timezone.now()) == ASLEEP
        assert butter.owner_mood(bob.pk, timezone.now()) == ALARMED


def test_owner_mood_fails_closed(alice):
    with mock.patch("hosts.presenters.OwnerData", side_effect=RuntimeError("db gone")):
        assert butter.owner_mood(alice.pk, timezone.now()) == ON_CALL


def test_the_daily_summary_and_the_test_message_carry_butter(alice, prefs, monkeypatch):
    sent = []
    monkeypatch.setattr(
        "alerts.discord.send_discord", lambda url, text, mood=None: sent.append(mood) or True
    )
    monkeypatch.setattr("notifications.summary._items", lambda owner_id, now: [("x", ["y"])])
    monkeypatch.setattr("notifications.summary.words.summary_message", lambda groups: "summary")
    Prefs.objects.filter(pk=prefs.pk).update(digest_enabled=True)
    later = timezone.now().replace(hour=23, minute=59)
    assert send_daily_summaries(later) == 1
    assert sent == [AWAKE]

    client = Client()
    client.force_login(alice)
    with mock.patch("prefs.views.send_discord", return_value=True) as send:
        client.post("/settings/test-alert/", HTTP_ACCEPT="application/json")
    assert send.call_args.kwargs["mood"] == AWAKE


def test_quiet_hours_bundle_carries_butter(alice, prefs, sends, monkeypatch):
    host = make_host(alice, "nas", "yellow", make_report(reboot_required=True))
    monkeypatch.setattr(dispatch, "in_quiet_hours", lambda prefs, now: False)
    from notifications.models import FindingState

    FindingState.objects.create(
        owner=alice,
        host=host,
        fingerprint="f" * 64,
        rule_id="host.reboot_required",
        text="Reboot needed",
        severity="yellow",
        announce=FindingState.Announce.OPEN,
        held_since=timezone.now(),
    )
    assert dispatch.send_quiet_bundles(timezone.now()) == 1
    assert sends[-1][1] == ON_CALL


# --- 6. Settings ---------------------------------------------------------------------------------


def test_new_users_have_butter_on():
    assert Prefs._meta.get_field("butter_in_discord").default is True


def test_the_switch_is_on_the_notifications_page_and_saves(alice_client: Client, alice):
    html = alice_client.get("/settings/notifications/").content.decode()
    assert 'name="butter_in_discord"' in html and "Butter in Discord" in html
    assert 'role="switch"' in html.split('name="butter_in_discord"', 1)[0].rsplit("<input", 1)[1]
    form = {
        "quiet_hours_start": "23:00",
        "quiet_hours_end": "08:00",
        "digest_time": "09:00",
        "sound_volume": "40",
    }
    alice_client.post("/settings/notifications/", form)
    assert Prefs.objects.get(owner=alice).butter_in_discord is False
    alice_client.post("/settings/notifications/", {**form, "butter_in_discord": "on"})
    assert Prefs.objects.get(owner=alice).butter_in_discord is True


def test_the_switch_needs_csrf(alice):
    client = Client(enforce_csrf_checks=True)
    client.force_login(alice)
    response = client.post("/settings/notifications/", {"butter_in_discord": "on"})
    assert response.status_code == 403


def test_hosts_are_untouched_by_butter(alice):
    # Butter only reads: working out a mood writes nothing.
    host = make_host(alice, "nas", "red", make_report(failed_units=["x.service"]))
    before = Host.objects.get(pk=host.pk).__dict__.copy()
    butter.owner_mood(alice.pk, timezone.now())
    after = Host.objects.get(pk=host.pk).__dict__.copy()
    before.pop("_state"), after.pop("_state")
    assert before == after
