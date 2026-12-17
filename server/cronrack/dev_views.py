"""Development-only pages. Each view returns 404 unless DEBUG is on."""

import copy
import math

from django.conf import settings
from django.contrib.staticfiles.views import serve
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.utils import timezone

from hosts import butter
from hosts.presenters import overview_totals, problems
from hosts.samples import PREVIEW_CONTEXT, PREVIEW_STATES, with_summaries
from metrics.sparks import SPARK_BUCKETS, spark_path
from network.samples import NETWORK_STATES, sample_context, sample_summary

XSS_SCRIPT = "<script>alert(1)</script>"
XSS_IMG = '"><img src=x onerror=alert(1)>'


def console_rows(context: dict) -> None:
    """What overview_context() adds for the Console overview, worked out from the sample rows:
    a made-up CPU line per host (fixed numbers, no data), meters by key, the problems table,
    the rail totals, and the network in the headline count when it is down or slow."""
    for host in context["hosts"]:
        base = 15 + host["id"] * 9 % 50
        line = [base + 12 * math.sin((i + host["id"]) / 4) for i in range(SPARK_BUCKETS)]
        host["cpu_spark"] = "" if host["status"] == "offline" else spark_path(line)
        host["meter_by_key"] = {m["key"]: m for m in host.get("meters", [])}
    network_status = butter.network_status(context.get("network"))
    if network_status and network_status[0] in ("red", "yellow"):
        context["attention_count"] += 1
    context["problems"] = problems(context, {}, timezone.now())
    context["totals"] = overview_totals(context["hosts"])


def preview(request: HttpRequest) -> HttpResponse:
    """Render the overview with sample data, so the design can be checked without hosts.

    ?state=empty shows the 0-hosts page, ?state=xss puts hostile text into the data,
    ?state=one | small | busy | healthy show other amounts of data (hosts.samples).
    ?net=ok | router | isp | internet | slow | unknown adds the network strip in that state
    (network.samples); without it there is no network data, so no strip.
    Butter the Cat's mood follows the sample data; ?butter=asleep | awake | on_call |
    alarmed shows that mood instead.
    The URL always exists, but answers 404 unless DEBUG is on, so a production
    server shows nothing here.
    """
    if not settings.DEBUG:
        raise Http404
    context = copy.deepcopy(PREVIEW_CONTEXT)
    state = request.GET.get("state")
    if state == "xss":
        # Security self-test (handoff 8.3): hostile text as a host name and as issue
        # text. The page must show both as plain text.
        context["hosts"][0]["name"] = XSS_SCRIPT
        context["hosts"][0]["issues"][0]["text"] = XSS_IMG
        context["hosts"][1]["name"] = XSS_IMG
        context["hosts"][1]["issues"][0]["text"] = XSS_SCRIPT
        context["hosts"][1]["issues"][1:] = []  # one issue: its text is the summary line
        with_summaries(context)
    elif state in PREVIEW_STATES:
        context.update(PREVIEW_STATES[state]())
    elif state == "empty":
        context.update(
            attention_count=0,
            status_counts={"red": 0, "yellow": 0, "green": 0, "offline": 0},
            hosts_online=0,
            shell_hosts={"connected": 0, "total": 0},
            hosts=[],
            clusters=[],
            activity=[],
        )
    net = request.GET.get("net")
    context["network"] = sample_summary(net) if net in NETWORK_STATES else None
    console_rows(context)
    mood = request.GET.get("butter")
    context["butter"] = {"mood": mood if mood in butter.MOODS else butter.overview_mood(context)}
    return render(request, "hosts/overview.html", context)


def preview_network(request: HttpRequest) -> HttpResponse:
    """The Network page with sample data: ?net=ok | router | isp | internet | slow | unknown,
    anything else (or none) the page without any reporting agent. 404 unless DEBUG is on."""
    if not settings.DEBUG:
        raise Http404
    net = request.GET.get("net")
    context = sample_context(net) if net in NETWORK_STATES else {"network": None, "reporters": []}
    return render(request, "network/index.html", context)


def preview_cluster(request: HttpRequest) -> HttpResponse:
    """Render the cluster page with sample data (clusters.samples), so the design can be
    checked without a cluster.

    ?state= healthy (default) | broken | xss | truncated | offline | waiting. Same guard as
    preview(): the URL always exists, but answers 404 unless DEBUG is on.
    """
    if not settings.DEBUG:
        raise Http404
    # Imported here: clusters.samples imports this module for the XSS strings.
    from clusters.samples import preview_context

    return render(request, "clusters/detail.html", preview_context(request.GET.get("state", "")))


def styleguide(request: HttpRequest) -> HttpResponse:
    """Every design-system component in every state, in both themes.

    Same guard as preview(): the URL always exists, but answers 404 unless DEBUG is on.
    """
    if not settings.DEBUG:
        raise Http404
    return render(request, "dev/styleguide.html")


def static(request: HttpRequest, path: str) -> HttpResponse:
    """Serve a static file in development, and make the browser re-check it on every load.

    With DEBUG=1 the files keep their plain names (overview.js), so a browser that cached an
    old copy would run old JavaScript against new HTML. "no-cache" doesn't mean "don't
    store": the browser keeps the file but asks first, and gets a quick 304 if it's unchanged.
    Production never reaches this view: Caddy serves the hashed files with its own headers.
    """
    if not settings.DEBUG:
        raise Http404
    response = serve(request, path)
    response["Cache-Control"] = "no-cache"
    return response
