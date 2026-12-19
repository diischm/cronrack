"""Tests for scripts/ci/pr_bouncer_review.py: retries, and a gate that stays closed."""

import importlib.util
import json
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "pr_bouncer_review.py"
spec = importlib.util.spec_from_file_location("pr_bouncer_review", SCRIPT)
bouncer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(bouncer)

GOOD = {"risk_score": 2, "existing_risk_score": 1, "critical_issues": []}
BAD_REVIEWS = [
    "a string",
    ["a list"],
    {},
    {"risk_score": "2"},
    {"risk_score": True},
    {"risk_score": 2.0},
    {"risk_score": 0},
    {"risk_score": -5},
    {"risk_score": 11},
    {"risk_score": None},
    GOOD | {"existing_risk_score": "low"},
    GOOD | {"critical_issues": "none"},
    GOOD | {"critical_issues": None},
    GOOD | {"critical_issues": ["bad"]},
    GOOD | {"finding_evaluations": ["bad"]},
    # PR Bouncer's plain-text fallback (after a 503 in JSON mode) can return strings here;
    # posting the review then crashes on rec.get().
    GOOD | {"recommendations": ["Add a test"]},
    GOOD | {"recommendations": "none"},
]

# What PR Bouncer's script does around call_gemini, reduced to what matters here.
FAKE_REVIEWER = """\
import json

ANSWERS = []
CALLS = []

class PRSecurityReviewer:
    def call_gemini(self, prompt):
        CALLS.append(prompt)
        return ANSWERS.pop(0)

    def run(self):
        review = self.call_gemini("prompt")
        if review:
            with open("review-result.json", "w") as f:
                json.dump(review, f)
"""


@pytest.fixture
def upstream(tmp_path, monkeypatch):
    """A workspace with scan results, a key, and a stand-in for PR Bouncer's script."""
    scripts = tmp_path / "upstream"
    scripts.mkdir()
    (scripts / "gemini_pr_reviewer.py").write_text(FAKE_REVIEWER)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [str(scripts), *sys.path])
    monkeypatch.delitem(sys.modules, "gemini_pr_reviewer", raising=False)
    monkeypatch.setenv("GEMINI_API_KEY", "fake-key-for-tests")
    Path("scan-results.json").write_text("{}")
    import gemini_pr_reviewer

    sleeps = []
    monkeypatch.setattr(bouncer.time, "sleep", sleeps.append)
    gemini_pr_reviewer.sleeps = sleeps
    yield gemini_pr_reviewer
    sys.modules.pop("gemini_pr_reviewer", None)


def review():
    return bouncer.main(["x", "review", "upstream"])


def gate(threshold="6"):
    return bouncer.main(["x", "gate", threshold])


def test_review_first_time(upstream):
    upstream.ANSWERS[:] = [GOOD]
    assert review() == 0
    assert upstream.sleeps == []
    assert gate() == 0


def test_retries_until_gemini_answers(upstream):
    upstream.ANSWERS[:] = [None, "wrong shape", GOOD]
    assert review() == 0
    assert upstream.sleeps == [30, 60]
    assert set(upstream.CALLS) == {"prompt"}
    assert gate() == 0


def test_gives_up_after_four_attempts_and_stays_closed(upstream, capsys):
    Path("review-result.json").write_text(json.dumps(GOOD))  # committed by the pull request
    upstream.ANSWERS[:] = [None] * 9
    assert review() == 1
    assert len(upstream.CALLS) == 4
    assert upstream.sleeps == [30, 60, 120]
    assert not Path("review-result.json").exists()
    assert "rerun this job later" in capsys.readouterr().out
    assert gate() == 1


@pytest.mark.parametrize("answer", BAD_REVIEWS, ids=repr)
def test_wrong_shaped_answer_never_passes(upstream, answer):
    upstream.ANSWERS[:] = [answer] * 4
    assert review() == 1
    Path("review-result.json").write_text(json.dumps(answer))
    assert gate() == 1


def test_missing_key_fails_at_once(upstream, monkeypatch, capsys):
    monkeypatch.setenv("GEMINI_API_KEY", "")
    assert review() == 1
    assert upstream.CALLS == []
    assert "Dependabot" in capsys.readouterr().out


def test_missing_scan_results_fail(upstream):
    Path("scan-results.json").unlink()
    assert review() == 1
    assert upstream.CALLS == []


def test_key_is_never_printed(upstream, capsys):
    upstream.ANSWERS[:] = [None] * 4
    review()
    gate()
    output = capsys.readouterr()
    assert "fake-key-for-tests" not in output.out + output.err


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ({"risk_score": 5}, 0),
        ({"risk_score": 6}, 1),
        ({"risk_score": 10}, 1),
        ({"critical_issues": [{"scope": "EXISTING"}]}, 0),
        ({"critical_issues": [{"scope": "NEW"}]}, 1),
        ({"critical_issues": [{}]}, 1),
        ({"critical_issues": [{"scope": "new"}]}, 1),
    ],
)
def test_gate_decision(tmp_path, monkeypatch, change, code):
    monkeypatch.chdir(tmp_path)
    Path("review-result.json").write_text(json.dumps(GOOD | change))
    assert gate() == code


def test_gate_without_a_result_and_bad_usage(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert gate() == 1
    Path("review-result.json").write_text("{")
    assert gate() == 1
    for args in ([], ["gate"], ["gate", "0"], ["gate", "11"], ["gate", "x"], ["review"]):
        assert bouncer.main(["x", *args]) == 2
