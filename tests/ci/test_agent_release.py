"""The agent release assets: the workflow and scripts/ci/agent_release_assets.py.

The .sha256 attached to a GitHub release is what `cronrack-agent update` trusts instead of
the server, so it must be built from the tagged source, only for the tag the server will
name, and never be replaced once published.
"""

import hashlib
import re
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from agents import package
from cronrack import SERVER_VERSION

ROOT = Path(__file__).resolve().parents[2]
WORKFLOW = ROOT / ".github" / "workflows" / "agent-release.yml"
SCRIPT = ROOT / "scripts" / "ci" / "agent_release_assets.py"
COMMAND = ROOT / "deploy" / "cronrack-agent"


def run(*args: str):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=60,
        check=False,
    )


def test_assets_for_the_servers_own_tag(tmp_path):
    result = run(f"v{SERVER_VERSION}", str(tmp_path))

    assert result.returncode == 0, result.stderr
    built = package.build_package()
    data = (tmp_path / "cronrack-agent.tar.gz").read_bytes()
    assert data == built.data
    assert (tmp_path / "cronrack-agent.tar.gz.sha256").read_text() == (
        f"{hashlib.sha256(data).hexdigest()}  cronrack-agent.tar.gz\n"
    )


@pytest.mark.parametrize(
    "tag", ["v0.0.0", "v99.0.0", f"{SERVER_VERSION}", f"v{SERVER_VERSION}-rc.1"]
)
def test_any_other_tag_is_refused(tmp_path, tag):
    result = run(tag, str(tmp_path))

    assert result.returncode == 1
    assert not (tmp_path / "cronrack-agent.tar.gz.sha256").exists()


@pytest.mark.parametrize(
    "tag", ["v1.2.3;id", "../v1.2.3", "", "v1.2.3\nv1.2.4", f"v{SERVER_VERSION}\n"]
)
def test_hostile_tags_are_refused(tmp_path, tag):
    assert run(tag, str(tmp_path)).returncode == 1


def test_the_workflow_runs_only_on_published_releases_with_minimal_rights():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    triggers = workflow[True]  # PyYAML reads the "on" key as True

    assert triggers == {"release": {"types": ["published"]}}
    assert workflow["permissions"] == {"contents": "read"}
    (job,) = workflow["jobs"].values()
    assert job["permissions"] == {"contents": "write"}


def test_the_workflow_never_interpolates_the_tag_into_a_shell():
    workflow = yaml.safe_load(WORKFLOW.read_text())
    (job,) = workflow["jobs"].values()

    for step in job["steps"]:
        assert "${{" not in step.get("run", ""), step


def test_the_workflow_pins_actions_and_never_replaces_assets():
    text = WORKFLOW.read_text()

    for uses in re.findall(r"uses:\s*(\S+)", text):
        assert re.fullmatch(r"[\w./-]+@[0-9a-f]{40}", uses), uses
    assert "--clobber" not in text
    assert "persist-credentials: false" in text
    assert "scripts/ci/agent_release_assets.py" in text


def test_the_package_is_built_in_the_servers_own_base_image():
    # Same Python and zlib as the server, so the hash is the one the server's package has.
    text = WORKFLOW.read_text()
    froms = re.findall(
        r"^FROM (python:\S+@sha256:[0-9a-f]{64})",
        (ROOT / "server" / "Dockerfile").read_text(),
        re.MULTILINE,
    )

    assert froms, "server/Dockerfile must pin its python base image by digest"
    assert "server/Dockerfile" in text
    assert "docker run --rm --network none" in text
    assert 'python3 -I scripts/ci/agent_release_assets.py "$TAG" /dist' in text


def test_the_command_asks_github_for_exactly_this_asset():
    # The host fetches $RELEASES_URL/<tag>/cronrack-agent.tar.gz.sha256; the workflow must
    # attach a file of that name to the repository the command names.
    text = COMMAND.read_text()

    assert 'RELEASES_URL="https://github.com/diischm/cronrack/releases/download"' in text
    assert '"$RELEASES_URL/$release/$TARBALL_NAME.sha256"' in text
    assert "dist/cronrack-agent.tar.gz.sha256" in WORKFLOW.read_text()
