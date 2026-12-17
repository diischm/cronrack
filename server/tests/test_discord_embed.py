"""Discord messages as embeds ("a box"), with Butter happy or sad about that one message.

Guards: the push preview keeps a text headline (content); the box stays inside Discord's
limits whatever an agent sends; agent text is escaped in the title and the description too;
Butter's face follows the message (resolved -> happy, problem -> sad or alarmed) and fails
closed to sad, never happy; the picture is an attachment (no server address ever leaves);
the switch off keeps the box without Butter; a broken box still sends the plain message;
the overview never shows the Discord-only faces.
"""

import json
import re
from pathlib import Path
from unittest import mock

import pytest
from django.template.loader import render_to_string
from django.test import override_settings

from alerts import discord
from alerts.discord import (
    DESCRIPTION_MAX,
    HEADS_UP,
    INFO,
    MAX_CONTENT_LENGTH,
    NEEDS_YOU,
    RESOLVED,
    TEST,
    TITLE_MAX,
    TONES,
    Message,
    send_discord,
)
from hosts import butter
from hosts.butter import ALARMED, HAPPY, PER_MESSAGE, SAD
from notifications import text as words

from .test_butter import STATIC, fake_response, parse_multipart, png_header

GOOD_URL = "https://discord.com/api/webhooks/123456789/abcDEF_-xyz"
EMBED_TOTAL_MAX = 6000  # Discord's limit for all text in a message's embeds


def red(body):
    return words.line("open", "systemd.failed_units", body, "red")


def yellow(body):
    return words.line("open", "disk.usage", body, "yellow")


def info(body):
    return words.line("open", "host.reboot_required", body, "info")


def resolved(body):
    return words.line("resolve", "disk.usage", body, "yellow")


def send(message, mood=PER_MESSAGE):
    """send_discord with a fake Discord; returns (payload, parts or None)."""
    with mock.patch("alerts.discord._opener") as opener:
        opener.open.return_value = fake_response()
        assert send_discord(GOOD_URL, message, mood=mood) is True
    request = opener.open.call_args.args[0]
    if request.get_header("Content-type") == "application/json":
        return json.loads(request.data), None
    parts = parse_multipart(request)
    return json.loads(parts["payload_json"][1]), parts


def embed_text_size(embed: dict) -> int:
    return (
        len(embed.get("title", ""))
        + len(embed.get("description", ""))
        + len(embed.get("footer", {}).get("text", ""))
    )


# --- 1. Butter's face follows the message ---------------------------------------------------


@pytest.mark.parametrize(
    ("tone", "mood"),
    [
        (RESOLVED, HAPPY),
        (TEST, HAPPY),
        (HEADS_UP, SAD),
        (INFO, SAD),
        (NEEDS_YOU, ALARMED),
        (None, SAD),  # fail closed: never happy by mistake
        ("purple", SAD),
        (["resolved"], SAD),
    ],
)
def test_message_mood(tone, mood):
    assert butter.message_mood(tone) == mood


def test_every_tone_has_a_face_a_colour_and_an_emoji():
    assert set(butter.MOOD_BY_TONE) == set(TONES) == set(discord.COLOURS)
    assert set(words.TONE_EMOJI) >= set(TONES) - {TEST}


@pytest.mark.parametrize(
    ("lines", "tone"),
    [
        ([resolved("a")], RESOLVED),
        ([resolved("a"), resolved("b")], RESOLVED),
        ([yellow("a")], HEADS_UP),
        ([info("a")], INFO),
        ([red("a")], NEEDS_YOU),
        ([resolved("a"), yellow("b")], HEADS_UP),  # one still open: not happy
        ([info("a"), yellow("b")], HEADS_UP),
        ([yellow("a"), red("b"), resolved("c")], NEEDS_YOU),  # worst wins
        ([("?", ": ", "x")], HEADS_UP),  # an unknown line counts as a problem
        ([], HEADS_UP),
    ],
)
def test_the_tone_is_the_worst_line(lines, tone):
    assert words.subject_message("nas", lines).tone == tone


def test_offline_and_now_red_lines_alarm_him():
    offline = words.line("open", "connectivity.offline", "no report for 5 min", "red")
    escalate = words.line("escalate", "disk.usage", "Disk / at 97%", "red")
    for line in (offline, escalate):
        assert butter.message_mood(words.subject_message("nas", [line]).tone) == ALARMED
    back = words.line("resolve", "connectivity.offline", "", "red")
    assert butter.message_mood(words.subject_message("nas", [back]).tone) == HAPPY


@pytest.mark.django_db
def test_the_face_reads_no_database(alice, django_assert_num_queries):
    from prefs.models import Prefs

    prefs = Prefs(owner=alice)
    with django_assert_num_queries(0):
        assert butter.for_message(prefs, None) == PER_MESSAGE
        assert butter.message_mood(NEEDS_YOU) == ALARMED


# --- 2. The words: headline for the push preview, box for the details -----------------------


def test_one_line_keeps_todays_text_as_the_headline():
    message = words.subject_message("nas", [yellow("Disk / at 91%")])
    assert isinstance(message, Message) and isinstance(message, str)
    assert message == "🟡 nas: Disk / at 91%"  # what the outbox tests and logs see
    assert message.headline == "🟡 nas: Disk / at 91%"
    assert message.title == "nas"
    assert message.description == "🟡 Disk / at 91%"


def test_several_lines_get_a_one_line_headline_and_every_line_in_the_box():
    message = words.subject_message("nas", [red("x.service failed"), resolved("Disk / at 91%")])
    assert message.headline == "🔴 nas: 2 changes"
    assert "\n" not in message.headline
    assert message.description == "🔴 x.service failed\n🟢 Resolved: Disk / at 91%"
    assert message == "nas:\n🔴 x.service failed\n🟢 Resolved: Disk / at 91%"


def test_the_bundle_is_one_box():
    message = words.bundle_message([("nas", [yellow("a")]), ("pi", [resolved("b"), info("c")])])
    assert message.headline == "🌙 While you were asleep: 3 changes"
    assert message.title == words.QUIET_TITLE
    assert message.tone == HEADS_UP
    assert message.description == "nas:\n🟡 a\npi:\n🟢 Resolved: b\n⚪ c"


@pytest.mark.parametrize(
    ("items", "tone"),
    [
        ([("nas", "Disk / at 91%", True)], RESOLVED),
        ([("nas", "Disk / at 91%", False), ("pi", "x", True)], INFO),
    ],
)
def test_the_summary_is_happy_only_when_nothing_is_open(items, tone):
    message = words.summary_message([("Hosts", items)])
    assert message.tone == tone
    assert message.title == words.SUMMARY_TITLE
    assert message.headline.startswith(words.SUMMARY_TITLE)
    assert "\n" not in message.headline


def test_the_test_message_is_a_happy_box():
    assert words.TEST_MESSAGE.tone == TEST
    assert butter.message_mood(words.TEST_MESSAGE.tone) == HAPPY
    assert words.TEST_MESSAGE.headline == str(words.TEST_MESSAGE)


# --- 3. Escaping and limits (agent text is untrusted) -----------------------------------------


HOSTILE = "[click](https://evil.example) **URGENT** <@123> @everyone `x` # h"


def test_agent_text_is_escaped_in_the_title_and_the_box():
    message = words.subject_message(HOSTILE, [yellow(HOSTILE), resolved(HOSTILE)])
    for part in (message.title, message.description, message.headline):
        assert "[click](https" not in part
        assert "**URGENT**" not in part
        assert "<@123>" not in part
        assert "https://" not in part  # links are broken with a zero-width space
    payload, _ = send(message)
    assert payload["allowed_mentions"] == {"parse": []}


def test_a_name_cannot_forge_a_second_headline_line():
    message = words.subject_message("nas\n@everyone", [yellow("a\nb")])
    assert "\n" not in message.headline and "\n" not in message.title


def test_a_hostile_agent_cannot_push_the_box_past_discords_limits():
    lines = [yellow("x" * 5000) for _ in range(500)]
    message = words.subject_message("n" * 10_000, lines)
    payload, _ = send(message)
    (embed,) = payload["embeds"]
    assert len(payload["content"]) <= MAX_CONTENT_LENGTH
    assert len(embed["title"]) <= TITLE_MAX
    assert len(embed["description"]) <= DESCRIPTION_MAX
    assert embed["description"].endswith("more")  # says what was cut
    assert embed_text_size(embed) <= EMBED_TOTAL_MAX

    bundle = words.bundle_message([(f"h{i}" * 50, lines[:20]) for i in range(50)])
    (embed,) = send(bundle)[0]["embeds"]
    assert len(embed["description"]) <= DESCRIPTION_MAX
    assert embed_text_size(embed) <= EMBED_TOTAL_MAX


def test_the_box_never_carries_more_than_the_box():
    """No URL, author, fields or images from anywhere: only the fixed shape below."""
    payload, _ = send(words.subject_message("nas", [red("x")]))
    (embed,) = payload["embeds"]
    assert set(embed) == {"title", "description", "color", "footer", "thumbnail"}
    assert embed["footer"] == {"text": "CronRack"}
    assert embed["thumbnail"] == {"url": "attachment://butter-alarmed.png"}


@override_settings(ALLOWED_HOSTS=["cronrack.home.example"], CSRF_TRUSTED_ORIGINS=[])
def test_no_server_address_ever_leaves_in_a_message():
    for message in (
        words.subject_message("nas", [red("x"), resolved("y")]),
        words.bundle_message([("nas", [yellow("a")])]),
        words.summary_message([("Hosts", [("nas", "a", False)])]),
        words.TEST_MESSAGE,
    ):
        payload, _ = send(message)
        raw = json.dumps(payload)
        assert "cronrack.home.example" not in raw
        # The only URL in the payload is the attachment reference.
        assert re.findall(r"[a-z]+://", raw) == ["attachment://"]


# --- 4. The transport ---------------------------------------------------------------------


@pytest.mark.parametrize(
    ("lines", "file", "colour"),
    [
        ([resolved("Disk / at 91%")], "happy", discord.COLOURS[RESOLVED]),
        ([yellow("Disk / at 91%")], "sad", discord.COLOURS[HEADS_UP]),
        ([red("x.service failed")], "alarmed", discord.COLOURS[NEEDS_YOU]),
    ],
)
def test_butter_sits_inside_the_box_as_an_attachment(lines, file, colour):
    message = words.subject_message("nas", lines)
    payload, parts = send(message)
    assert payload["content"] == message.headline  # the push preview has text
    (embed,) = payload["embeds"]
    assert embed["color"] == colour
    assert embed["thumbnail"] == {"url": f"attachment://butter-{file}.png"}
    assert payload["attachments"] == [
        {"id": 0, "filename": f"butter-{file}.png", "description": butter.DISCORD_ALT[file]}
    ]
    head, png = parts["files[0]"]
    assert f'filename="butter-{file}.png"' in head
    assert png == (STATIC / "img" / "butter" / "discord" / f"{file}.png").read_bytes()


def test_switched_off_the_box_goes_out_without_butter():
    message = words.subject_message("nas", [yellow("a")])
    payload, parts = send(message, mood=None)
    assert parts is None
    (embed,) = payload["embeds"]
    assert "thumbnail" not in embed and "attachments" not in payload
    assert payload["content"] == message.headline


def test_a_missing_picture_keeps_the_box(tmp_path, monkeypatch):
    monkeypatch.setattr(discord, "BUTTER_DISCORD_DIR", tmp_path)
    payload, parts = send(words.subject_message("nas", [yellow("a")]))
    assert parts is None and "thumbnail" not in payload["embeds"][0]


def test_a_broken_box_still_sends_the_whole_text(monkeypatch, caplog):
    monkeypatch.setattr(discord, "_embed", mock.Mock(side_effect=RuntimeError("boom")))
    message = words.subject_message("nas", [red("a"), yellow("b")])
    payload, _ = send(message)
    assert payload["content"] == str(message)  # every line, as before boxes
    assert "embeds" not in payload
    assert "abcDEF" not in caplog.text


def test_a_broken_face_still_sends_the_box(monkeypatch):
    monkeypatch.setattr(butter, "message_mood", mock.Mock(side_effect=RuntimeError("boom")))
    payload, _ = send(words.subject_message("nas", [resolved("a")]))
    assert payload["embeds"][0]["thumbnail"] == {"url": "attachment://butter-sad.png"}


def test_plain_text_with_per_message_mood_is_sad_not_happy():
    payload, _ = send("something")
    assert payload["attachments"][0]["filename"] == "butter-sad.png"
    assert "embeds" not in payload


def test_the_ssrf_check_runs_before_any_box_is_built(monkeypatch):
    monkeypatch.setattr(discord, "_embed", mock.Mock(side_effect=AssertionError("built")))
    with mock.patch("alerts.discord._opener") as opener:
        message = words.subject_message("nas", [red("a")])
        assert send_discord("https://evil.example/api/webhooks/1/a", message) is False
    opener.open.assert_not_called()


# --- 5. The pictures and the overview -----------------------------------------------------


@pytest.mark.parametrize("name", ["happy", "sad"])
def test_the_new_faces_are_rgba_pngs_at_their_sizes(name):
    assert png_header(STATIC / "img" / "butter" / f"{name}.png") == (40, 40, 8, 6)
    big = STATIC / "img" / "butter" / "discord" / f"{name}.png"
    assert png_header(big) == (80, 80, 8, 6)
    assert big.stat().st_size < 4096


def test_every_discord_face_has_a_picture_and_alt_text():
    faces = set(butter.MOOD_BY_TONE.values()) | set(butter.MOODS)
    assert set(butter.DISCORD_FILES) == set(butter.DISCORD_ALT) == faces
    for name in butter.DISCORD_FILES.values():
        assert Path(discord.BUTTER_DISCORD_DIR / f"{name}.png").is_file()
    for alt in butter.DISCORD_ALT.values():
        assert alt.startswith("Butter the Cat, ")


@pytest.mark.parametrize("mood", [HAPPY, SAD])
def test_the_overview_never_shows_the_discord_faces(mood):
    assert mood not in butter.MOODS and mood not in butter.FILES
    html = render_to_string("components/butter.html", {"butter": {"mood": mood}})
    assert f'data-mood="{mood}"' not in html and 'data-mood="on_call"' in html


# --- 6. Review follow-ups --------------------------------------------------------------------


def test_emoji_count_double_like_discord_counts_them():
    assert words.discord_len("🔴a") == 3
    lines = [yellow("🔥" * 299) for _ in range(40)]
    message = words.subject_message("nas", lines)
    assert words.discord_len(message.description) <= DESCRIPTION_MAX
    assert words.discord_len(message) <= MAX_CONTENT_LENGTH
    assert words.discord_len(message.headline) <= MAX_CONTENT_LENGTH


def test_a_long_title_is_cut_as_discord_counts():
    message = words.subject_message("🔥" * 300, [yellow("a")])
    assert words.discord_len(message.title) <= TITLE_MAX
    assert message.title.endswith("…")


def test_the_box_survives_copy_and_pickle():
    import copy
    import pickle

    message = words.subject_message("nas", [red("a"), resolved("b")])
    for clone in (
        copy.copy(message),
        copy.deepcopy(message),
        pickle.loads(pickle.dumps(message)),
    ):
        assert isinstance(clone, Message) and clone == message
        assert (clone.headline, clone.title, clone.description, clone.tone) == (
            message.headline,
            message.title,
            message.description,
            message.tone,
        )


def test_a_plain_str_with_butter_on_is_logged(caplog):
    with caplog.at_level("INFO", logger="alerts.discord"):
        send("plain")
    assert "without a box" in caplog.text


@pytest.mark.django_db
def test_a_real_delivery_sends_a_box_with_butter(
    alice, host, monkeypatch, django_capture_on_commit_callbacks
):
    """End to end: dispatch.deliver -> notifications.text -> the real send_discord."""
    from hosts.services import save_report
    from prefs.models import Prefs

    from .sample import make_report

    Prefs.objects.create(
        owner=alice, discord_webhook_url=GOOD_URL, timezone="UTC", quiet_hours_enabled=False
    )
    monkeypatch.setattr("alerts.discord.ALERT_COOLDOWN_SECONDS", 0)
    with mock.patch("alerts.discord._opener") as opener:
        opener.open.return_value = fake_response()
        with django_capture_on_commit_callbacks(execute=True):
            save_report(host, make_report(failed_units=["x.service"]))
    parts = parse_multipart(opener.open.call_args.args[0])
    payload = json.loads(parts["payload_json"][1])
    (embed,) = payload["embeds"]
    assert embed["title"] == host.name
    assert embed["color"] == discord.COLOURS[NEEDS_YOU]
    assert embed["thumbnail"] == {"url": "attachment://butter-alarmed.png"}
    assert "\n" not in payload["content"]
