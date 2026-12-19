"""Guard tests: CI runs the test suite in parallel shards, and the shards drop nothing.

The suite outgrew one 20-minute job, so ci.yml runs it as a matrix of shards plus one
"Tests (pytest)" job that passes only when every shard passed. These tests hold the
promises that split makes: together the shards collect exactly the full suite, no test
twice; the install tests still fail (never skip) without Docker; no shard can fail
quietly; and the gate can't go green on a failed, cancelled or skipped shard.
"""

import os
import shlex
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CI = yaml.safe_load((ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8"))
JOBS = CI["jobs"]
SHARD_JOB = JOBS["test-shard"]
GATE = JOBS["tests"]
SHARDS = SHARD_JOB["strategy"]["matrix"]["include"]


def collect(args: list[str]) -> list[str]:
    """The test ids pytest collects for these arguments, run from the repo root.

    PYTEST_ADDOPTS is cleared: a -k or -m in it would shrink every collection alike and
    hide a gap between the shards and the suite.
    """
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "--collect-only", "-q", "-p", "no:cacheprovider", *args],
        cwd=ROOT,
        env={**os.environ, "PYTEST_ADDOPTS": ""},
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )
    assert result.returncode == 0, result.stdout[-2000:] + result.stderr[-2000:]
    return [line for line in result.stdout.splitlines() if "::" in line]


def test_the_shards_are_the_three_planned_ones():
    assert [shard["shard"] for shard in SHARDS] == ["unit", "install.sh", "agent command"]
    assert SHARD_JOB["name"] == "Tests (${{ matrix.shard }})"
    assert SHARD_JOB["strategy"]["fail-fast"] is False


def test_together_the_shards_collect_the_whole_suite_exactly_once():
    full = collect([])
    assert len(full) > 1000  # the real suite, not an empty or broken collection
    seen: list[str] = []
    for shard in SHARDS:
        ids = collect(shlex.split(shard["args"]))
        assert ids, f"shard {shard['shard']!r} collects nothing"
        seen += ids
    assert len(seen) == len(set(seen)), "a test runs in more than one shard"
    assert sorted(seen) == sorted(full)


def test_the_unit_shard_is_everything_the_install_shards_leave_out():
    # pyproject's testpaths decide what "everything" is; the unit shard only ignores the
    # one folder the install shards cover, so a new test folder lands in it by itself.
    pyproject = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert pyproject["tool"]["pytest"]["ini_options"]["testpaths"] == [
        "agent/tests",
        "server",
        "tests",
    ]
    args = {shard["shard"]: shard["args"] for shard in SHARDS}
    assert args == {
        "unit": "--ignore=tests/install",
        "install.sh": "tests/install --ignore=tests/install/test_agent_command.py",
        "agent command": "tests/install/test_agent_command.py",
    }


def test_each_shard_runs_plain_pytest_with_only_its_own_arguments():
    runs = [step["run"] for step in SHARD_JOB["steps"] if "pytest" in step.get("run", "")]
    assert runs == ["pytest -v $PYTEST_ARGS"]
    step = next(step for step in SHARD_JOB["steps"] if step.get("run") == runs[0])
    assert step["env"]["PYTEST_ARGS"] == "${{ matrix.args }}"


def test_install_tests_fail_instead_of_skipping_without_docker():
    assert SHARD_JOB["env"]["CRONRACK_REQUIRE_INSTALL_TESTS"] == "1"


@pytest.mark.parametrize("job", ["test-shard", "tests"])
def test_no_job_can_fail_quietly_or_run_forever(job):
    spec = JOBS[job]
    assert "continue-on-error" not in spec
    assert all("continue-on-error" not in step for step in spec.get("steps", []))
    assert all("|| true" not in step.get("run", "") for step in spec.get("steps", []))
    assert 0 < spec["timeout-minutes"] <= 20


def test_the_gate_passes_only_when_every_shard_passed():
    assert GATE["name"] == "Tests (pytest)"
    assert GATE["needs"] == "test-shard"
    # always(): without it a failed shard would make the gate "skipped", not failed.
    assert GATE["if"] == "always()"
    (step,) = GATE["steps"]
    assert step["env"] == {"RESULT": "${{ needs.test-shard.result }}"}
    assert step["run"].strip() == 'test "$RESULT" = success'
    assert "uses" not in step and "permissions" not in GATE
