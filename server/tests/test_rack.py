"""The overview's host rows, the Welcome example and /hosts/example/."""

import json
import re
from pathlib import Path

import pytest
from django.test import Client, override_settings

from hosts.models import Host
from hosts.samples import EXAMPLE_DETAIL_CONTEXT, PREVIEW_CONTEXT

from .icons import shown
from .test_host_views import headings, item_text
from .test_preview import scan

STATIC = Path(__file__).resolve().parent.parent / "static/cronrack/js"
EXAMPLE_NAME = "Welcome to CronRack!"
pytestmark = pytest.mark.django_db


# --- /hosts/example/ ---------------------------------------------------------------


def test_example_page_renders_for_a_user_without_hosts(alice_client: Client):
    response = alice_client.get("/hosts/example/")

    assert response.status_code == 200
    html = shown(response.content.decode())
    assert "This is an example. Nothing here is real." in html
    assert '<a class="btn btn--primary" href="/hosts/add/">Add your first host</a>' in html
    assert EXAMPLE_NAME in html
    # Two yellow issues (no red), so the header says "Heads up" in words.
    # Each issue row says its severity by icon shape and in (visually hidden) words.
    for issue in EXAMPLE_DETAIL_CONTEXT["issues"]:
        assert "Heads up" in item_text(html, issue["text"])
    assert "status-icon--bad" not in html
    assert "lamp" not in html
    header = html[html.index('<header class="host-unit">') :]
    header = header[: header.index("</header>")]
    assert '<span class="st st--yellow">Heads up</span>' in header
    for section in ("Docker", "Systemd", "Disks"):
        assert section in headings(html)
    # No agent and no settings behind it: both keys are hidden.
    assert "Check now" not in html
    assert "Host settings" not in html
    assert "/collect/" not in html


def test_example_page_is_csp_clean(alice_client: Client):
    page = scan(alice_client.get("/hosts/example/").content.decode())
    assert all(script.get("src") for script in page.scripts)
    assert page.inline_script_text == ""
    assert page.inline_styles == []
    assert page.event_handlers == []


def test_example_page_redirects_when_the_user_has_hosts(alice_client: Client, alice):
    Host.objects.create(owner=alice, name="nas")

    response = alice_client.get("/hosts/example/")

    assert response.status_code == 302
    assert response["Location"] == "/"


def test_example_page_only_counts_my_own_hosts(alice_client: Client, bob):
    Host.objects.create(owner=bob, name="bobs-host")  # someone else's host doesn't count
    assert alice_client.get("/hosts/example/").status_code == 200


def test_example_page_needs_login(client: Client, alice):
    response = client.get("/hosts/example/")
    assert response.status_code == 302
    assert response["Location"].startswith("/login/")


def test_example_page_is_get_only(alice_client: Client):
    assert alice_client.post("/hosts/example/").status_code == 405


def test_example_page_writes_nothing(alice_client: Client):
    alice_client.get("/hosts/example/")
    assert not Host.objects.exists()


# --- the Welcome example on the overview -------------------------------------------


def test_overview_without_hosts_shows_the_welcome_row(alice_client: Client):
    html = alice_client.get("/").content.decode()

    assert '<h1 class="ov-head__title" id="overview-title">No hosts yet</h1>' in html
    assert '<span id="overview-sub">0 hosts</span>' in html
    welcome = html[html.index('<tr class="ov-welcome">') :]
    welcome = welcome[: welcome.index("</tr>")]
    assert f'<a href="/hosts/example/">{EXAMPLE_NAME}</a>' in welcome
    assert "This is an example host. Add your own and it disappears." in welcome
    assert (
        '<a class="btn btn--primary btn--sm" href="/hosts/add/">Add your first host</a>' in welcome
    )


def test_example_is_in_no_count(alice_client: Client):
    html = alice_client.get("/").content.decode()
    data = alice_client.get("/api/v1/overview.json").json()

    assert data["hosts"] == []
    assert data["attention_count"] == 0
    assert data["status_counts"] == {"red": 0, "yellow": 0, "green": 0, "offline": 0}
    assert data["hosts_online"] == 0
    assert "Welcome" not in json.dumps(data)
    assert "example" not in json.dumps(data).lower()
    # Nothing to fix, nothing to total.
    assert 'id="problems" aria-labelledby="problems-title" hidden>' in html
    assert '<span id="total-updates">0</span>' in html
    assert '<dd id="total-containers">0</dd>' in html


def test_example_disappears_once_a_host_exists(alice_client: Client, alice):
    Host.objects.create(owner=alice, name="nas")

    html = alice_client.get("/").content.decode()

    assert EXAMPLE_NAME not in html
    assert "/hosts/example/" not in html
    assert "ov-welcome" not in html
    assert re.search(r'<span id="overview-sub">1 host · \d online · updated never</span>', html)


# --- rack units ----------------------------------------------------------------------


def host_row(html: str, name: str) -> str:
    link = re.search(r'<a class="hrow__link" href="/hosts/\d+/">' + re.escape(name) + "</a>", html)
    row = html[html.rindex('<tr class="hrow', 0, link.start()) :]
    return row[: row.index("</tr>")]


def test_offline_row_says_offline_in_words(alice_client: Client, alice):
    from .test_host_views import make_silent_host

    make_silent_host(alice, "edge-pi")

    html = alice_client.get("/").content.decode()
    row = host_row(html, "edge-pi")

    assert "hrow--offline" in row
    assert '<span class="st st--offline">Offline</span>' in row
    assert "lamp" not in row and "status-icon" not in row
    assert "28 h ago" in row
    peek = html[html.index('<tr class="peek" id="more-host-') :]
    peek = peek[: peek.index("</tr>")]
    assert "No report since 28 h ago." in peek
    assert "peek__check-off" in peek and "/collect/" not in peek


def test_waiting_row_and_header_say_waiting(alice_client: Client, alice):
    host = Host.objects.create(owner=alice, name="new-box")  # no report yet

    html = alice_client.get("/").content.decode()
    row = host_row(html, "new-box")
    detail = alice_client.get(f"/hosts/{host.pk}/").content.decode()
    header = detail[detail.index('<header class="host-unit">') :]
    header = header[: header.index("</header>")]

    for part in (row, header):
        assert '<span class="st st--waiting">Waiting</span>' in part
        assert "lamp" not in part
    assert "Waiting for the first report." in html


def test_row_names_the_host_and_its_status_in_words(alice_client: Client, alice):
    from .sample import make_report
    from .test_host_views import make_host

    host = make_host(alice, "homeserver", "red", make_report(failed_units=["x.service"]))

    html = alice_client.get("/").content.decode()
    row = host_row(html, "homeserver")

    assert f'<a class="hrow__link" href="/hosts/{host.pk}/">homeserver</a>' in row
    assert '<span class="st st--red">Needs you</span>' in row
    assert 'aria-label="More about homeserver"' in row
    assert '<li class="peek__issue">x.service failed</li>' in html
    # The problems table names the same issue.
    assert '<td class="prob__text">x.service failed</td>' in html


def test_template_copy_holds_no_host_data(alice_client: Client, alice):
    """The <template> overview.js clones is empty: no names, no links, nothing hidden."""
    Host.objects.create(owner=alice, name="secret-box")

    html = alice_client.get("/").content.decode()
    for template_id in ("host-row-template", "cluster-row-template", "problem-row-template"):
        blank = html[html.index(f'<template id="{template_id}">') :]
        blank = blank[: blank.index("</template>")]
        assert "secret-box" not in blank, template_id
        assert "href=" not in blank, template_id
        assert 'id="more-host-' not in blank, template_id
        # The only data- attribute is the fixed action name of the peek's "Check now" form;
        # overview.js adds the action, data-unit / data-id / data-status-url from the id.
        assert set(re.findall(r'data-[\w-]+="[^"]*"', blank)) <= {'data-action="check-host"'}


# --- shared sample data ----------------------------------------------------------------


def test_preview_and_example_share_one_sample_module():
    from cronrack import dev_views
    from hosts import views

    assert dev_views.PREVIEW_CONTEXT is PREVIEW_CONTEXT
    assert views.EXAMPLE_DETAIL_CONTEXT is EXAMPLE_DETAIL_CONTEXT


@override_settings(DEBUG=True)
def test_preview_xss_state_renders_as_text(alice_client: Client):
    html = alice_client.get("/dev/preview/?state=xss").content.decode()

    assert "<script>alert(1)</script>" not in html
    assert "<img src=x" not in html
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in html
    assert "&quot;&gt;&lt;img src=x onerror=alert(1)&gt;" in html
    page = scan(html)
    assert page.inline_script_text == ""
    assert page.event_handlers == []


@override_settings(DEBUG=False)
def test_preview_xss_state_is_404_without_debug(alice_client: Client):
    assert alice_client.get("/dev/preview/?state=xss").status_code == 404


# --- overview.js / actions.js -----------------------------------------------------------


@pytest.mark.parametrize("name", ["overview.js", "actions.js"])
def test_js_never_uses_inner_html_or_the_console(name: str):
    source = (STATIC / name).read_text()
    for forbidden in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert forbidden not in source, forbidden
    assert "console." not in source


def test_overview_js_is_loaded_only_on_the_overview(alice_client: Client, alice):
    tag = '<script src="/static/cronrack/js/overview.js" defer></script>'
    assert tag in alice_client.get("/").content.decode()
    assert tag not in alice_client.get("/hosts/example/").content.decode()
    assert tag not in alice_client.get("/activity/").content.decode()
