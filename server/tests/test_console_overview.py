"""The Console overview: network first, then the problems table, the hosts table (clusters
in it too) and the activity rail. Every section of the old overview is still there; only
the look changed. The data behind the new pieces comes from overview_context(), so the page
and /api/v1/overview.json can't disagree:

- problems: one row per active red/yellow issue of a host or cluster, one per offline host,
  and one for the network when it is down or slow. Worst first. "since" is the subject's
  latest status change.
- hosts[].cpu_spark: 24 h of CPU as an SVG path built from numbers only.
- network: the strip plus the Internet's latency, loss, DNS and its 24 h trend.
- totals: pending updates (security too) and running containers, summed.
- attention_count counts the network when it is down or slow (dimi, Dec 17 2026).
"""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.test import Client
from django.utils import timezone

from activity.models import StatusEvent
from hosts.models import Host
from hosts.presenters import overview_context
from metrics.models import HostSample, Resolution
from metrics.sparks import SPARK_H, SPARK_W, cpu_sparks, spark_path

from .sample import make_report
from .test_host_views import make_host, make_silent_host

pytestmark = pytest.mark.django_db

SERVER = Path(__file__).resolve().parent.parent
JS = SERVER / "static" / "cronrack" / "js"
PATH_CHARS = re.compile(r"^[ML0-9., ]*$")


def page(client: Client) -> str:
    response = client.get("/")
    assert response.status_code == 200
    return response.content.decode()


def section_order(html: str, ids: list[str]) -> list[int]:
    return [html.index(f'id="{i}"') for i in ids]


# --- 1. Spark paths: numbers only ------------------------------------------------------------


def test_spark_path_is_numbers_only_and_breaks_on_gaps():
    d = spark_path([10.0, 20.0, None, None, 50.0, 60.0])
    assert PATH_CHARS.match(d)
    assert d.count("M") == 2  # a gap starts a new segment, never a fake straight line
    assert spark_path([]) == ""
    assert spark_path([None, None]) == ""


def test_spark_path_stays_inside_the_box():
    d = spark_path([-50.0, 0.0, 100.0, 250.0])
    numbers = [float(n) for n in re.findall(r"[0-9.]+", d)]
    xs, ys = numbers[0::2], numbers[1::2]
    assert all(0 <= x <= SPARK_W for x in xs)
    assert all(0 <= y <= SPARK_H for y in ys)


def test_cpu_sparks_one_query_for_every_host(alice, django_assert_max_num_queries):
    now = timezone.now()
    hosts = [make_host(alice, f"h{i}", "green", make_report()) for i in range(5)]
    for h in hosts:
        for minutes in range(0, 24 * 60, 30):
            HostSample.objects.create(
                host=h, res=Resolution.FIVE_MIN, at=now - timedelta(minutes=minutes), cpu_pct=40.0
            )
        HostSample.objects.create(host=h, res=Resolution.RAW, at=now, cpu_pct=90.0)
    with django_assert_max_num_queries(2):
        sparks = cpu_sparks([h.pk for h in hosts], now)
    assert set(sparks) == {h.pk for h in hosts}
    for d in sparks.values():
        assert d and PATH_CHARS.match(d)


def test_cpu_sparks_a_new_host_does_not_widen_the_raw_window(alice, django_assert_max_num_queries):
    now = timezone.now()
    old = make_host(alice, "old", "green", make_report())
    new = make_host(alice, "new", "green", make_report())
    HostSample.objects.create(host=old, res=Resolution.FIVE_MIN, at=now, cpu_pct=40.0)
    HostSample.objects.create(
        host=old, res=Resolution.RAW, at=now - timedelta(hours=3), cpu_pct=99.0
    )  # covered by averages: not read, not drawn twice
    HostSample.objects.create(host=new, res=Resolution.RAW, at=now, cpu_pct=50.0)
    with django_assert_max_num_queries(3):
        sparks = cpu_sparks([old.pk, new.pk], now)
    assert sparks[old.pk] and sparks[new.pk]
    assert "99" not in sparks[old.pk].split()[0]


def test_cpu_sparks_never_read_another_owners_samples(alice, bob):
    now = timezone.now()
    mine = make_host(alice, "mine", "green", make_report())
    theirs = make_host(bob, "theirs", "green", make_report())
    HostSample.objects.create(host=theirs, res=Resolution.RAW, at=now, cpu_pct=99.0)
    data = overview_context(alice, now)
    assert [h["id"] for h in data["hosts"]] == [mine.pk]
    assert data["hosts"][0]["cpu_spark"] == ""  # alice has no samples: no line at all


# --- 2. Problems ---------------------------------------------------------------------------------


def test_problems_one_row_per_issue_worst_first(alice, alice_client):
    make_host(alice, "zz-green", "green", make_report())
    make_host(alice, "a-yellow", "yellow", make_report(reboot_required=True))
    red = make_host(alice, "b-red", "red", make_report(failed_units=["x.service", "y.service"]))
    make_silent_host(alice, "c-quiet", hours=3)
    StatusEvent.objects.create(host=red, old_status="green", new_status="red", summary="x")

    problems = alice_client.get("/api/v1/overview.json").json()["problems"]

    assert [(p["name"], p["status"]) for p in problems] == [
        ("b-red", "red"),
        ("b-red", "red"),
        ("c-quiet", "offline"),
        ("a-yellow", "yellow"),
    ]
    assert {p["text"] for p in problems[:2]} == {"x.service failed", "y.service failed"}
    assert problems[2]["text"].startswith("No report for ")
    assert problems[0]["since"]  # from the latest status change
    assert problems[3]["since"] == ""  # no event yet: no made-up duration
    assert all(p["kind"] == "host" for p in problems)
    assert problems[0]["url"] == f"/hosts/{red.pk}/"


def test_problem_since_ignores_notes_that_keep_the_status(alice):
    red = make_host(alice, "b-red", "red", make_report(failed_units=["x.service"]))
    event = StatusEvent.objects.create(host=red, old_status="green", new_status="red")
    StatusEvent.objects.filter(pk=event.pk).update(created_at=timezone.now() - timedelta(hours=5))
    StatusEvent.objects.create(host=red, old_status="red", new_status="red", summary="note")
    problems = overview_context(alice, timezone.now())["problems"]
    assert problems[0]["since"] == "5 h"


@pytest.mark.parametrize(
    ("seen", "text"),
    [
        ("3 h ago", "No report for 3 h"),
        ("never", "Never reported"),
        ("just now", "Last report just now"),
    ],
)
def test_offline_problem_text_reads_well(seen, text):
    from hosts.presenters import problems

    host = {"id": 1, "name": "h", "status": "offline", "last_seen_human": seen,
            "issues": [], "summary": "Offline", "url": "/hosts/1/"}  # fmt: skip
    rows = problems({"hosts": [host], "clusters": [], "network": None}, {}, timezone.now())
    assert [r["text"] for r in rows] == [text]


def test_problems_never_show_another_owners_hosts(alice, bob, alice_client):
    make_host(bob, "bobs-host", "red", make_report(failed_units=["x.service"]))
    assert alice_client.get("/api/v1/overview.json").json()["problems"] == []
    assert "bobs-host" not in page(alice_client)


def test_problem_text_is_escaped(alice, alice_client):
    make_host(alice, "<b>x</b>", "red", make_report(failed_units=["<script>a</script>.service"]))
    html = page(alice_client)
    assert "<script>a</script>" not in html
    assert "&lt;script&gt;a&lt;/script&gt;.service failed" in html
    assert "<b>x</b>" not in html


# --- 3. The network counts, and comes first ---------------------------------------------------


def _network_down(alice):
    from network.models import Network

    from .test_network import net, send

    reporter = make_host(alice, "nas", "green", make_report(network=net()))
    send(reporter, [net(), net(internet=0), net(internet=0), net(internet=0)])
    Host.objects.filter(pk=reporter.pk).update(latest_report=make_report(network=net(internet=0)))
    return Network.objects.get(owner=alice)


def test_network_problem_counts_and_is_a_problem_row(alice, alice_client):
    _network_down(alice)
    data = alice_client.get("/api/v1/overview.json").json()
    assert data["attention_count"] == 1
    assert data["problems"][0]["kind"] == "network"
    assert data["problems"][0]["text"] == "Internet down"
    assert data["problems"][0]["status"] == "red"
    assert data["network"]["loss"] == "100%"
    assert set(data["network"]) >= {"state", "text", "points", "url", "latency", "loss", "dns",
                                    "trend"}  # fmt: skip
    assert "1 thing needs you" in page(alice_client)


def test_network_strip_is_the_first_section(alice, alice_client):
    _network_down(alice)
    make_host(alice, "b-red", "red", make_report(failed_units=["x.service"]))
    html = page(alice_client)
    positions = section_order(html, ["net-strip", "problems", "hosts", "away"])
    assert positions == sorted(positions)


# --- 4. Every section is there, in order, with the Console rules --------------------------------


def test_every_section_in_order(alice, alice_client, live):  # noqa: F811
    red = make_host(alice, "b-red", "red", make_report(failed_units=["x.service"]))
    StatusEvent.objects.create(host=red, old_status="green", new_status="red", summary="x")
    html = page(alice_client)
    ids = ["overview-title", "problems", "hosts", "cluster-rack", "away"]
    positions = section_order(html, ids)
    assert positions == sorted(positions)
    assert 'id="butter"' in html
    assert html.index('id="butter"') < html.index('id="overview-title"')
    for key in ("Check all", "Add host", "All activity", "See all clusters"):
        assert key in html


def test_butter_is_80px_beside_the_headline(alice, alice_client):
    make_host(alice, "a", "green", make_report())
    html = page(alice_client)
    assert re.search(r'<img class="butter" id="butter" width="80" height="80"', html)


def test_no_chips_dots_lamps_or_visible_section_titles(alice, alice_client, live):  # noqa: F811
    make_host(alice, "b-red", "red", make_report(failed_units=["x.service"]))
    html = page(alice_client)
    for gone in ("g-chip", "host-filter", "lamp", "rack-ear", "rack-screw", "g-only",
                 "legacy-only", "attention-card", "host-preview"):  # fmt: skip
        assert gone not in html, gone
    # Section headings exist for screen readers only.
    for h2 in re.findall(r"<h2[^>]*>", html):
        assert "visually-hidden" in h2, h2


def test_status_is_always_a_word(alice, alice_client):
    make_host(alice, "b-red", "red", make_report(failed_units=["x.service"]))
    make_host(alice, "a-yellow", "yellow", make_report(reboot_required=True))
    make_host(alice, "c-green", "green", make_report())
    html = page(alice_client)
    for word in ("Needs you", "Heads up", "OK"):
        assert f">{word}</span>" in html


def test_host_row_links_to_host_and_has_a_compact_expand(alice, alice_client):
    host = make_host(alice, "b-red", "red", make_report(failed_units=["x.service"]))
    html = page(alice_client)
    assert f'href="/hosts/{host.pk}/"' in html
    button = re.search(rf'<button[^>]*aria-controls="more-host-{host.pk}"[^>]*>', html)
    assert button and 'aria-expanded="false"' in button.group(0)
    assert f'id="more-host-{host.pk}"' in html
    assert f'action="/hosts/{host.pk}/collect/"' in html  # Check now in the peek


def test_empty_overview_shows_the_example(alice_client):
    html = page(alice_client)
    assert "No hosts yet" in html
    assert "Welcome to CronRack!" in html
    assert "Add your first host" in html


def test_json_totals_and_hosts_fields(alice, alice_client):
    make_host(alice, "a", "green", make_report())
    data = alice_client.get("/api/v1/overview.json").json()
    assert set(data["totals"]) == {"updates", "security", "containers_running"}
    assert "cpu_spark" in data["hosts"][0]


def test_overview_js_builds_nothing_from_html_strings():
    js = (JS / "overview.js").read_text(encoding="utf-8")
    for bad in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval("):
        assert bad not in js, bad
    # The spark path from the JSON is checked against the same numbers-only pattern.
    assert "[ML0-9., ]" in js


# The live fixture lives in test_cluster_views; imported here so pytest finds it.
from .test_cluster_views import live  # noqa: F401


def test_cluster_rows_sit_under_their_own_hidden_heading(alice, alice_client, live):  # noqa: F811
    html = page(alice_client)
    rows = html[html.index('<tbody id="cluster-rack"') :]
    assert rows.index('<th scope="colgroup" colspan="9" class="visually-hidden">Clusters</th>') < (
        rows.index('<tr class="hrow crow')
    )


def test_refresh_keeps_a_running_check_now_disabled():
    overview = (JS / "overview.js").read_text(encoding="utf-8")
    actions = (JS / "actions.js").read_text(encoding="utf-8")
    assert ".peek__check button[disabled]" in overview
    assert "key = slotSelector;" in actions  # one round per host row, whatever the form


def test_headline_changes_are_announced_once():
    overview = (JS / "overview.js").read_text(encoding="utf-8")
    assert 'setText("host-announce", answer)' in overview


def test_metrics_link_opens_the_metrics_tab():
    tabs = (JS / "tabs.js").read_text(encoding="utf-8")
    assert 'window.location.hash === "#panel-metrics" && metrics >= 0' in tabs


def test_phones_hide_the_problem_duration():
    # The rule that shows every cell as a block uses two classes, so a one-class
    # "display: none" loses to it and the duration lands on a crooked third line.
    css = (JS.parent / "css" / "pages.css").read_text(encoding="utf-8")
    shows_all = css.index(".ctable.ctable--problems tr > * { display: block;")
    hides = css.index(".ctable.ctable--problems tr > .prob__since { display: none; }")
    assert shows_all < hides
