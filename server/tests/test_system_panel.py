"""The host page's System panel: three plain rows (security, other updates, reboot)."""

import re
from datetime import timedelta
from pathlib import Path

import pytest
from django.test import Client
from django.utils import timezone

from hosts.models import Host
from rules.models import RuleOverride, Suppression

from .sample import make_report
from .test_host_views import make_host

pytestmark = pytest.mark.django_db

TEMPLATE = Path(__file__).resolve().parent.parent / "templates/components/panels/system.html"


def system_panel(client: Client, host: Host) -> str:
    html = client.get(f"/hosts/{host.pk}/").content.decode()
    start = html.index('id="panel-system"')
    return html[start : html.index("</section>", start)]


ROW_RE = re.compile(
    r'<div class="kv-line">\s*<dt>([^<]*)</dt>\s*<dd(?: class="([^"]*)")?>([^<]*)</dd>'
)


def rows(panel: str) -> list[tuple[str, str, str]]:
    """(label, value, value's class) for each row, in order."""
    return [(label, value, cls) for label, cls, value in ROW_RE.findall(panel)]


def host_with(alice, total, security, reboot=False, name="pc"):
    report = make_report(updates={"total": total, "security": security}, reboot_required=reboot)
    return make_host(alice, name, "red" if security else "green", report)


def test_rows_split_updates_like_the_attention_list(alice_client: Client, alice):
    panel = system_panel(alice_client, host_with(alice, 15, 11))
    assert rows(panel) == [
        ("Security updates", "11", "st st--red"),
        ("Other updates", "4", "st st--yellow"),
        ("Reboot needed", "No", ""),
    ]
    # "Other updates" says the same number as the yellow attention line.
    html = alice_client.get(f"/hosts/{Host.objects.get().pk}/").content.decode()
    assert "4 updates pending" in html


def test_facts_line(alice_client: Client, alice):
    panel = system_panel(alice_client, host_with(alice, 15, 11))
    assert "15 updates, 11 of them security · no reboot needed" in panel


def test_facts_line_without_security_or_updates(alice_client: Client, alice):
    assert "3 updates · reboot needed" in system_panel(
        alice_client, host_with(alice, 3, 0, reboot=True, name="a")
    )
    assert "1 update · no reboot needed" in system_panel(
        alice_client, host_with(alice, 1, 0, name="b")
    )
    assert "0 updates · no reboot needed" in system_panel(
        alice_client, host_with(alice, 0, 0, name="c")
    )


def test_healthy_host_has_no_colour(alice_client: Client, alice):
    panel = system_panel(alice_client, host_with(alice, 0, 0))
    assert rows(panel) == [
        ("Security updates", "0", ""),
        ("Other updates", "0", ""),
        ("Reboot needed", "No", ""),
    ]
    assert "st--" not in panel


def test_reboot_needed_is_yellow_word(alice_client: Client, alice):
    panel = system_panel(alice_client, host_with(alice, 0, 0, reboot=True))
    assert rows(panel)[2] == ("Reboot needed", "Yes", "st st--yellow")


def test_other_never_goes_negative(alice_client: Client, alice):
    # The serializer rejects security > total, so only a bad stored report gets here; it must
    # still not show "-2".
    panel = system_panel(alice_client, host_with(alice, 1, 3))
    assert rows(panel)[1] == ("Other updates", "0", "")


def test_no_tiles_and_no_agent_row(alice_client: Client, alice):
    panel = system_panel(alice_client, host_with(alice, 15, 11))
    assert "readout" not in panel
    assert "Agent" not in panel  # the agent version is in the page header


def test_offline_host_shows_no_status_colour(alice_client: Client, alice):
    host = host_with(alice, 15, 11, reboot=True)
    Host.objects.filter(pk=host.pk).update(
        connected=False, last_seen_at=timezone.now() - timedelta(hours=28)
    )
    panel = system_panel(alice_client, host)
    assert [value for _, value, _ in rows(panel)] == ["11", "4", "Yes"]
    assert "st--" not in panel  # last report's numbers could be stale: no red/yellow


def test_summary_json_shape_unchanged(alice_client: Client, alice):
    host = host_with(alice, 15, 11)
    data = alice_client.get(f"/api/v1/hosts/{host.pk}/summary.json").json()
    assert data["updates"] == {"total": 15, "security": 11, "reboot_required": False}


def test_other_users_host_is_not_shown(alice_client: Client, alice, bob):
    host = host_with(bob, 15, 11, name="bobs")
    assert alice_client.get(f"/hosts/{host.pk}/").status_code == 404


def test_template_has_no_unsafe_output():
    source = TEMPLATE.read_text()
    assert "|safe" not in source
    assert "autoescape off" not in source
    assert "style=" not in source


# --- colour follows the rule engine, not the raw counts ------------------------------------


def test_hidden_rule_shows_its_number_without_colour(alice_client: Client, alice):
    host = host_with(alice, 15, 11)
    Suppression.objects.create(owner=alice, host=host, rule_id="updates.pending", kind="expected")
    assert rows(system_panel(alice_client, host))[:2] == [
        ("Security updates", "11", "st st--red"),
        ("Other updates", "4", ""),
    ]


def test_severity_override_is_followed(alice_client: Client, alice):
    host = host_with(alice, 15, 11)
    RuleOverride.objects.create(owner=alice, rule_id="updates.security_pending", severity="yellow")
    assert rows(system_panel(alice_client, host))[0] == ("Security updates", "11", "st st--yellow")


def test_disabled_rule_shows_no_colour(alice_client: Client, alice):
    host = host_with(alice, 0, 0, reboot=True)
    RuleOverride.objects.create(
        owner=alice, host=host, rule_id="updates.reboot_required", enabled=False
    )
    assert rows(system_panel(alice_client, host))[2] == ("Reboot needed", "Yes", "")


def test_no_panel_without_update_data(alice_client: Client, alice):
    host = make_host(alice, "pc", "green", make_report(updates=None))
    assert 'id="panel-system"' not in alice_client.get(f"/hosts/{host.pk}/").content.decode()


def test_offline_labels_are_faint_like_the_rest_of_the_panel():
    css = (
        Path(__file__).resolve().parent.parent / "static/cronrack/css/components.css"
    ).read_text()
    assert re.search(r"\.app-panel--stale \.kv-line > dt\s*\{[^}]*--text-faint", css)
