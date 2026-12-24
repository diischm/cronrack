"""Hide a problem / show it again (rules.hiding). All are POST only, need a login and a
CSRF token (CsrfViewMiddleware), and load the host, cluster or suppression only through its
owner: anyone else's answers the same 404 as a missing one (IDOR protection)."""

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse, HttpResponseBadRequest
from django.shortcuts import get_object_or_404, redirect
from django.utils import timezone
from django.views.decorators.http import require_POST

from clusters.access import get_owned_cluster
from hosts.access import get_owned_host
from rules import hiding
from rules.forms import HideForm
from rules.models import Suppression

GONE = "That problem isn't on this host any more, so there is nothing to hide."
CLUSTER_GONE = "That problem isn't in this cluster any more, so there is nothing to hide."


def _hide(request: HttpRequest, subject, gone: str) -> HttpResponse | None:
    """Hide one problem of `subject` (already the requester's own) from the posted form.
    A 400 response for a hand-made request; None after it worked or set an error message."""
    form = HideForm(request.POST)
    if not form.is_valid():
        # Only a hand-made request gets here: the page's form always sends valid values.
        return HttpResponseBadRequest("Bad request.")
    data = form.cleaned_data
    hidden = hiding.hide(subject, data["fingerprint"], data["choice"], data["note"], timezone.now())
    if hidden is None:
        messages.error(request, gone)
    elif hidden.suppression.kind == Suppression.Kind.EXPECTED:
        messages.success(request, f"Hidden: {hidden.finding.text}. Show it again any time below.")
    else:
        messages.success(request, f"Snoozed: {hidden.finding.text}.")
    return None


@login_required
@require_POST
def host_hide(request: HttpRequest, host_id: int) -> HttpResponse:
    host = get_owned_host(request.user, host_id)
    return _hide(request, host, GONE) or redirect("host-detail", host_id=host.pk)


@login_required
@require_POST
def cluster_hide(request: HttpRequest, cluster_id: int) -> HttpResponse:
    cluster = get_owned_cluster(request.user, cluster_id)
    return _hide(request, cluster, CLUSTER_GONE) or redirect(
        "cluster-detail", cluster_id=cluster.pk
    )


@login_required
@require_POST
def suppression_show(request: HttpRequest, suppression_id: int) -> HttpResponse:
    row = get_object_or_404(Suppression, pk=suppression_id, owner=request.user)
    host_id, cluster_id = row.host_id, row.cluster_id
    hiding.show_again(row, timezone.now())
    messages.success(request, "Shown again.")
    if host_id is not None:
        return redirect("host-detail", host_id=host_id)
    return redirect("cluster-detail", cluster_id=cluster_id)
