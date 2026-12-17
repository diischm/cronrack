"""Promises from the retired Glass / Legacy test files that still hold in the Console skin:
the one summary function, the dev preview states, the "Reduce animations" storage key, the
shipped fonts and their licences, and the CHANGELOG version check. The Console layout itself
is covered by test_console_overview.py, the skin rules by test_console_skin.py."""

import re
from pathlib import Path

import pytest
from django.test import Client, override_settings

from hosts.presenters import short_summary

from .test_deploy import NEWEST_VERSION_RE

SERVER = Path(__file__).resolve().parent.parent
STATIC = SERVER / "static" / "cronrack"
JS = STATIC / "js"
NOTICES = SERVER.parent / "THIRD_PARTY_NOTICES.md"


def page(client: Client, url: str = "/") -> str:
    response = client.get(url)
    assert response.status_code == 200, url
    return response.content.decode()


def without_templates(html: str) -> str:
    """The rendered page, without the inert <template> copies."""
    return re.sub(r"<template\b.*?</template>", "", html, flags=re.DOTALL)


def service(name: str) -> dict:
    return {"text": f"{name} failed", "rule_id": "systemd.unit_failed", "subject": f"unit:{name}"}


@pytest.mark.parametrize(
    ("status", "issues", "expected"),
    [
        ("green", [], "All good"),
        ("offline", [], "Offline"),
        ("offline", [{"text": "3 security updates"}], "Offline"),
        ("red", [{"text": "immich-server exited (code 137)"}], "immich-server exited"),
        ("yellow", [{"text": "Reboot required"}], "Reboot required"),
        ("red", [{"text": "web (a) exited (137) now"}], "web exited now"),
        ("red", [{"text": "(only details)"}], "(only details)"),
        ("red", [service("backup.service")], "backup.service failed"),
        ("red", [service("a.service"), service("b.service")], "2 services failed"),
        ("red", [service("a.service"), {"text": "disk / at 94%"}], "2 issues"),
        ("red", [service("a.timer"), service("b.timer")], "2 issues"),
        ("yellow", [{"text": "x"}, {"text": "y"}, {"text": "z"}], "3 issues"),
        ("waiting", [], "Waiting for the first report"),
        ("maintenance", [{"text": "x"}], "Maintenance"),
    ],
)
def test_short_summary(status, issues, expected):
    assert short_summary(status, issues) == expected


@pytest.mark.django_db
@override_settings(DEBUG=True)
@pytest.mark.parametrize(
    ("state", "hosts", "attention"),
    [("one", 1, 0), ("small", 3, 2), ("busy", 7, 4), ("healthy", 4, 0)],
)
@pytest.mark.usefixtures("alice")  # a user exists, so the preview isn't sent to /setup/
def test_preview_states_render_and_agree(client: Client, state, hosts, attention):
    html = without_templates(page(client, f"/dev/preview/?state={state}"))
    assert len(re.findall(r'<tr class="hrow hrow--\w+" data-unit="host"', html)) == hosts
    if attention:
        assert f">{attention} things need you</h1>" in html
        assert html.count('<tr class="prob prob--') >= attention
    else:
        assert ">All good</h1>" in html
        assert '<tr class="prob prob--' not in html


@pytest.mark.django_db
@override_settings(DEBUG=True)
@pytest.mark.usefixtures("alice")
def test_busy_preview_activity_rail_is_filled(client: Client):
    html = without_templates(page(client, "/dev/preview/?state=busy"))
    rail = html[html.index('id="away-list"') :]
    assert 1 <= rail[: rail.index("</ol>")].count('<li class="activity__row">') <= 10


def test_old_moving_background_key_is_never_read():
    for name in ("theme-init.js", "theme.js"):
        code = re.sub(r"^\s*//.*$", "", (JS / name).read_text(encoding="utf-8"), flags=re.MULTILINE)
        assert "cronrack-motion" not in code, name
        assert "cronrack-reduce-motion" in code, name


def test_shipped_fonts_have_their_licences():
    for font, licence in (
        ("InterVariable.woff2", "OFL-Inter.txt"),
        ("jetbrains-mono-latin-wght.woff2", "OFL-JetBrainsMono.txt"),
    ):
        assert (STATIC / "fonts" / font).is_file(), font
        text = (STATIC / "fonts" / licence).read_text(encoding="utf-8")
        assert "SIL OPEN FONT LICENSE" in text.upper(), licence
    assert not list((STATIC / "fonts").glob("manrope*")), "Manrope is no longer used"


def test_third_party_notices_list_only_what_ships():
    notices = NOTICES.read_text(encoding="utf-8")
    assert "Inter" in notices and "JetBrains Mono" in notices
    assert "SIL Open Font License" in notices
    assert "SmoothUI" not in notices  # no SmoothUI code is left
    assert "Manrope" not in notices
    for path in JS.glob("*.js"):
        assert "SmoothUI" not in path.read_text(encoding="utf-8"), path.name


def test_unreleased_heading_is_not_taken_for_the_newest_version():
    sample = "# Changelog\n\n## [Unreleased]\n\n- x\n\n## [1.2.3] - 2026-01-01\n"
    assert NEWEST_VERSION_RE.search(sample).group(1) == "1.2.3"
