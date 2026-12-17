"""Guard tests: the security review stays pinned, strict, and careful with its secrets."""

import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
WORKFLOWS = ROOT / ".github" / "workflows"
REVIEW = (WORKFLOWS / "security-review.yml").read_text(encoding="utf-8")
COMMANDS = (WORKFLOWS / "pr-bouncer-commands.yml").read_text(encoding="utf-8")
REQUIREMENTS = (ROOT / "scripts" / "ci" / "pr-bouncer-requirements.txt").read_text(encoding="utf-8")
SHA = re.compile(r"[0-9a-f]{40}")


def values(name, text):
    return re.findall(rf"^\s*(?:- )?{name}: *\"?([^\s\"#]+)", text, re.MULTILINE)


def steps(text):
    return re.split(r"^      - ", text, flags=re.MULTILINE)[1:]


@pytest.mark.parametrize("text", [REVIEW, COMMANDS], ids=["review", "commands"])
def test_workflows_are_valid_yaml_with_minimal_permissions(text):
    workflow = yaml.safe_load(text)
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {
        "contents": "read",
        "pull-requests": "write",
        "statuses": "write",
    }
    assert all("run" in step or "uses" in step for step in job["steps"])


@pytest.mark.parametrize("text", [REVIEW, COMMANDS], ids=["review", "commands"])
def test_actions_and_scripts_are_pinned_to_commits(text):
    uses = values("uses", text)
    assert uses
    for action in uses:
        assert SHA.fullmatch(action.partition("@")[2]), action
    checkouts = [s for s in steps(text) if "repository: BeyondMachines/pr-bouncer" in s]
    assert len(checkouts) == 1
    assert all(SHA.fullmatch(ref) for ref in values("ref", checkouts[0]))
    assert len(values("ref", checkouts[0])) == 1


def test_both_workflows_use_the_same_pr_bouncer_commit():
    assert values("ref", REVIEW) == values("ref", COMMANDS)


@pytest.mark.parametrize(
    ("other", "names"),
    [
        ("ci.yml", ["GITLEAKS_VERSION", "GITLEAKS_SHA256"]),
        ("image.yml", ["TRIVY_VERSION", "TRIVY_SHA256"]),
    ],
)
def test_scanner_versions_match_the_other_workflows(other, names):
    text = (WORKFLOWS / other).read_text(encoding="utf-8")
    for name in names:
        assert values(name, REVIEW) == values(name, text) != []


def test_every_download_is_checked():
    assert REVIEW.count("curl ") == REVIEW.count("sha256sum --check") == 2
    assert "wget" not in REVIEW
    assert re.findall(r"pip install.*", REVIEW + COMMANDS) == [
        "pip install --require-hashes --only-binary=:all: -r scripts/ci/pr-bouncer-requirements.txt"
    ]


def test_requirements_are_pinned_audited_and_without_the_vulnerable_scanners():
    packages = re.findall(r"^([a-z0-9._-]+)(==\S+)? \\$", REQUIREMENTS, re.MULTILINE)
    assert packages
    assert all(version for _, version in packages)
    assert not {"semgrep", "checkov", "boto3"} & {name for name, _ in packages}
    ci = (WORKFLOWS / "ci.yml").read_text(encoding="utf-8")
    assert "pip-audit -r scripts/ci/pr-bouncer-requirements.txt" in ci


def test_gate_is_strict():
    assert re.findall(r"pr_bouncer_review\.py gate (\S+)", REVIEW) == ["6"]
    assert "continue-on-error" not in REVIEW
    assert "|| true" not in REVIEW
    assert "pull_request_target" not in REVIEW
    assert re.findall(r"if: always\(\)", REVIEW) == ["if: always()"]  # only the status step


def test_only_the_review_step_gets_the_key():
    with_key = [step for step in steps(REVIEW) if "secrets." in step]
    assert len(with_key) == 1
    assert with_key[0].startswith("name: Gemini review\n")
    scan = next(step for step in steps(REVIEW) if "pr_scans.py" in step)
    assert "env:" not in scan
    assert "token" not in scan
    assert "secrets" not in COMMANDS


@pytest.mark.parametrize("text", [REVIEW, COMMANDS], ids=["review", "commands"])
def test_no_expressions_inside_shell_commands(text):
    """A branch name or comment must reach a script as a variable, never as code."""
    for step in steps(text):
        _, found, script = step.partition("run:")
        assert not found or "${{" not in script
