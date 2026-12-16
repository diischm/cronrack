"""Exited containers: only recent crashes count, and a normal stop never does."""

import pytest

from rules.docker_status import (
    RECENT_SECONDS,
    STOP_EXIT_CODES,
    exited_age_seconds,
    exited_with_error,
)

from .sample import make_report
from .test_rules_engine import container, run

RULE_ID = "docker.container_exited_error"


@pytest.mark.parametrize(
    ("status", "seconds"),
    [
        ("Exited (1) Less than a second ago", 0),
        ("Exited (1) 1 second ago", 1),
        ("Exited (1) 5 seconds ago", 5),
        ("Exited (1) About a minute ago", 60),
        ("Exited (1) 5 minutes ago", 300),
        ("Exited (1) About an hour ago", 3600),
        ("Exited (1) 2 hours ago", 2 * 3600 - 1800),
        ("Exited (1) 23 hours ago", 81000),
        ("Exited (1) 24 hours ago", 84600),
        ("Exited (1) 25 hours ago", 88200),
        ("Exited (1) 2 days ago", 2 * 86400 - 1800),
        ("Exited (1) 2 weeks ago", 2 * 604800 - 1800),
        ("Exited (1) 3 months ago", 3 * 2592000 - 1800),
        ("Exited (1) 2 years ago", 2 * 31536000),
        ("Exited (0) 5 minutes ago", 300),
        ("Exited (-1) 2 hours ago", 5400),
        ("Exited (137) 5 minutes ago", 300),
    ],
)
def test_exited_age_is_a_lower_bound(status, seconds):
    assert exited_age_seconds(status) == seconds


@pytest.mark.parametrize(
    "status",
    [
        "Up 2 hours",
        "Up 5 seconds (health: starting)",
        "Created",
        "Restarting (1) 5 seconds ago",
        "Dead",
        "Removal In Progress",
        "Paused",
        "",
        "Exited (1)",
        "Exited (1) soon",
        "Exited (x) 2 hours ago",
        "Exited (1) 2 fortnights ago",
        "Exited (1) " + "9" * 300 + " hours ago",
        "x" * 300,
    ],
)
def test_exited_age_is_none_for_other_text(status):
    assert exited_age_seconds(status) is None


def test_constants():
    assert STOP_EXIT_CODES == frozenset({0, 130, 143})
    assert RECENT_SECONDS == 86400


def box(exit_code, status):
    return {
        "name": "web",
        "state": "exited",
        "status": status,
        "health": None,
        "exit_code": exit_code,
    }


@pytest.mark.parametrize(
    ("exit_code", "status", "expected"),
    [
        (0, "Exited (0) 5 minutes ago", False),
        (130, "Exited (130) 5 minutes ago", False),
        (143, "Exited (143) 5 minutes ago", False),
        (137, "Exited (137) 5 minutes ago", True),
        (1, "Exited (1) 23 hours ago", True),
        (1, "Exited (1) 24 hours ago", True),
        (1, "Exited (1) 25 hours ago", False),
        (1, "Exited (1) 3 days ago", False),
        (137, "Exited (137) 2 weeks ago", False),
        (1, "weird text", True),
        (None, "Exited (1) 5 minutes ago", False),
        (-1, "Exited (-1) 2 hours ago", True),
    ],
)
def test_exited_with_error(exit_code, status, expected):
    assert exited_with_error(box(exit_code, status)) is expected


# --- through the real rule ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("exit_code", "status", "fires"),
    [
        (1, "Exited (1) 2 hours ago", True),
        (143, "Exited (143) 5 minutes ago", False),
        (1, "Exited (1) 3 days ago", False),
    ],
)
def test_rule_uses_age_and_exit_code(exit_code, status, fires):
    findings = run(make_report(containers=[container(**box(exit_code, status))]))

    assert [f.rule_id for f in findings] == ([RULE_ID] if fires else [])
    if fires:
        assert findings[0].subject == "container:web"
