"""Tests for scripts/ci/pr_scans.py: scans fail closed, findings are marked new or existing."""

import importlib.util
import json
import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "ci" / "pr_scans.py"
spec = importlib.util.spec_from_file_location("pr_scans", SCRIPT)
pr_scans = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pr_scans)

GIT_ENV = {
    **os.environ,
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    **{f"GIT_{who}_NAME": "test" for who in ("AUTHOR", "COMMITTER")},
    **{f"GIT_{who}_EMAIL": "test@example.com" for who in ("AUTHOR", "COMMITTER")},
}
SEMGREP_OK = {
    "results": [],
    "errors": [],
    "paths": {"scanned": ["app.py", "Dockerfile"]},
}
TRIVY_OK = {"SchemaVersion": 2}


def git(*args):
    subprocess.run(["git", *args], env=GIT_ENV, check=True, capture_output=True, timeout=30)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A repo whose last commit changes line 50 of app.py and adds a Dockerfile."""
    monkeypatch.chdir(tmp_path)
    git("init", "-q")
    lines = [f"x{n} = {n}" for n in range(1, 101)]
    Path("app.py").write_text("\n".join(lines) + "\n")
    git("add", ".")
    git("commit", "-qm", "base")
    lines[49] = "x50 = eval(y)"
    Path("app.py").write_text("\n".join(lines) + "\n")
    Path("Dockerfile").write_text("FROM scratch\n")
    git("add", ".")
    git("commit", "-qm", "change")
    return tmp_path


class Tools:
    """Stands in for the scanners; git really runs."""

    def __init__(self):
        self.semgrep = SEMGREP_OK
        self.gitleaks = []
        self.trivy = TRIVY_OK
        self.codes = {}
        self.raises = {}
        self.calls = []

    def run(self, cmd, **kwargs):
        if cmd[0] == "git":
            return REAL_RUN(cmd, **{**kwargs, "env": GIT_ENV})
        self.calls.append(cmd)
        tool = "semgrep" if cmd[0] == "docker" else cmd[0]
        if tool in self.raises:
            raise self.raises[tool]
        if cmd[:2] == ["docker", "rm"]:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        output = getattr(self, tool)
        if tool == "gitleaks":
            report = next(a for a in cmd if a.startswith("--report-path=")).split("=", 1)[1]
            if output is not None:
                Path(report).write_text(output if isinstance(output, str) else json.dumps(output))
            output = ""
        text = output if isinstance(output, str) else json.dumps(output)
        return subprocess.CompletedProcess(cmd, self.codes.get(tool, 0), text, "")


REAL_RUN = subprocess.run


@pytest.fixture
def tools(monkeypatch):
    fake = Tools()
    monkeypatch.setattr(pr_scans.subprocess, "run", fake.run)
    return fake


def scan():
    return pr_scans.main(["pr_scans.py", "HEAD^1"])


def results():
    return json.loads(Path("scan-results.json").read_text())


def semgrep_finding(path, line, end=None):
    return {
        "path": path,
        "check_id": "python.eval",
        "start": {"line": line},
        "end": {"line": end or line},
        "extra": {"severity": "ERROR", "message": "eval"},
    }


def test_clean_scan_writes_all_files(repo, tools):
    assert scan() == 0
    assert set(results()) == {
        f"{tool}_{scope}"
        for tool in ("semgrep", "gitleaks", "checkov")
        for scope in ("new", "existing")
    }
    assert not any(results().values())
    assert Path("changed-files.txt").read_text().split() == ["Dockerfile", "app.py"]
    assert "+x50 = eval(y)" in Path("pr-diff.txt").read_text()


def test_findings_are_marked_new_or_existing(repo, tools):
    tools.semgrep = SEMGREP_OK | {
        "results": [
            semgrep_finding("app.py", 50),
            semgrep_finding("app.py", 3),
            semgrep_finding("app.py", 30, 60),  # a long call with line 50 inside it
        ]
    }
    tools.codes["gitleaks"] = pr_scans.GITLEAKS_FOUND
    tools.gitleaks = [
        {"File": "app.py", "StartLine": 52, "RuleID": "key", "Description": "API key"},
        {"File": "./app.py", "StartLine": 90, "RuleID": "key", "Description": "API key"},
    ]
    # No line number: about the whole file, which this pull request added.
    tools.trivy = TRIVY_OK | {
        "Results": [
            {
                "Target": "Dockerfile",
                "Misconfigurations": [{"ID": "DS-0002", "Severity": "HIGH", "Title": "root"}],
            }
        ]
    }
    assert scan() == 0
    found = results()
    assert [f["line"] for f in found["semgrep_new"]] == [50, 30]
    assert [f["line"] for f in found["semgrep_existing"]] == [3]
    assert [f["line"] for f in found["gitleaks_new"]] == [52]
    assert [f["line"] for f in found["gitleaks_existing"]] == [90]
    assert [(f["tool"], f["rule"], f["severity"]) for f in found["checkov_new"]] == [
        ("Trivy", "DS-0002", "HIGH")
    ]
    assert {f["severity"] for f in found["gitleaks_new"]} == {"CRITICAL"}


@pytest.mark.parametrize("tool", ["semgrep", "gitleaks", "trivy"])
@pytest.mark.parametrize(
    "failure",
    [
        FileNotFoundError(),
        subprocess.TimeoutExpired("tool", 1),
        PermissionError(),
        "exit code",
        "broken json",
        "wrong shape",
        "odd finding",
    ],
    ids=str,
)
def test_scanner_that_did_not_run_properly_fails_the_job(repo, tools, capsys, tool, failure):
    Path("scan-results.json").write_text("{}")  # left over or committed by the pull request
    if isinstance(failure, Exception):
        tools.raises[tool] = failure
    elif failure == "exit code":
        tools.codes[tool] = 1
    elif failure == "broken json":
        setattr(tools, tool, "{")
    elif failure == "wrong shape":
        setattr(tools, tool, {} if tool != "gitleaks" else {"a": 1})
    else:
        odd = {
            "semgrep": SEMGREP_OK | {"results": [{"path": "app.py"}]},
            "gitleaks": [{"StartLine": 1}],
            "trivy": TRIVY_OK | {"Results": [{"Misconfigurations": [{}]}]},
        }
        setattr(tools, tool, odd[tool])
    assert scan() == 1
    assert not Path("scan-results.json").exists()
    assert "::error::Security scan did not complete" in capsys.readouterr().out


def test_gitleaks_without_a_report_fails(repo, tools):
    tools.gitleaks = None
    assert scan() == 1


@pytest.mark.parametrize(
    "error",
    [
        {"type": "SemgrepError", "level": "error", "message": "Failed to download configuration"},
        {"type": "Timeout", "level": "warn", "message": "rule timed out"},
        {"type": "OutOfMemory", "level": "warn", "message": "oom"},
        {"type": ["PartialParsing", []], "level": "error", "message": "x"},
        {"level": "warn"},
    ],
)
def test_incomplete_semgrep_scan_fails(repo, tools, error):
    tools.semgrep = SEMGREP_OK | {"errors": [error]}
    assert scan() == 1


def test_file_semgrep_cannot_fully_parse_is_only_a_note(repo, tools, capsys):
    tools.semgrep = SEMGREP_OK | {
        "errors": [{"type": ["PartialParsing", []], "level": "warn", "path": "app.py"}]
    }
    assert scan() == 0
    assert "could not fully parse app.py" in capsys.readouterr().out


def test_file_semgrep_skipped_fails(repo, tools, capsys):
    tools.semgrep = SEMGREP_OK | {"paths": {"scanned": ["Dockerfile"]}}
    assert scan() == 1
    assert "semgrep skipped app.py" in capsys.readouterr().out


def test_unknown_base_and_empty_diff_fail(repo, tools):
    assert pr_scans.main(["pr_scans.py", "no-such-ref"]) == 1
    assert pr_scans.main(["pr_scans.py", "HEAD"]) == 1
    assert pr_scans.main(["pr_scans.py", "--output=x"]) == 2


def test_semgrep_runs_isolated_without_secrets(repo, tools):
    scan()
    cmd = next(call for call in tools.calls if call[:2] == ["docker", "run"])
    for option in ("--read-only", "no-new-privileges", "ALL", "--metrics=off", "--disable-nosem"):
        assert option in cmd
    assert [a for a in cmd if a.endswith(":/src:ro")]
    assert [cmd[i + 1] for i, a in enumerate(cmd) if a in ("--env", "-e")] == ["HOME=/tmp"]
    assert "@sha256:" in pr_scans.SEMGREP_IMAGE
    assert {"p/django", "p/owasp-top-ten", "p/security-audit"} <= set(pr_scans.SEMGREP_RULES)


def test_pull_request_cannot_configure_or_mislead_the_scanners(repo, tools, monkeypatch):
    configs = [".gitleaks.toml", ".semgrepignore", ".trivyignore.yaml", "trivy.yaml"]
    for name in configs:
        Path(name).write_text("secret")
    Path("app.tf").write_text("#trivy:ignore:AWS-0001\n")
    Path("link.py").symlink_to("/etc/hostname")
    victim = Path("victim.txt")
    victim.write_text("untouched")
    Path("pr-diff.txt").symlink_to(victim)
    git("add", ".")
    git("commit", "-qm", "configure")
    seen = {}

    def look(root, files):
        seen.update({path.name: path.read_text() for path in root.rglob("*")})
        return [pr_scans.finding("Gitleaks", files[0], 1, 1, "CRITICAL", "", "")]

    monkeypatch.setattr(pr_scans, "SCANNERS", (("gitleaks", "gitleaks", look),))
    assert scan() == 0
    assert set(seen) == {*(f"{name}.scanned" for name in configs), "app.tf", "victim.txt"}
    assert "trivy:ignore" not in seen["app.tf"]
    assert results()["gitleaks_new"][0]["file"] == ".gitleaks.toml"  # under its real name
    assert victim.read_text() == "untouched"
    assert not Path("pr-diff.txt").is_symlink()


def test_gitleaks_ignores_allow_comments(repo, tools):
    scan()
    cmd = next(call for call in tools.calls if call[0] == "gitleaks")
    assert "--ignore-gitleaks-allow" in cmd
    assert "--redact" in cmd


def test_code_that_looks_like_a_diff_header_is_still_new():
    diff = """\
diff --git a/a.py b/a.py
--- a/a.py
+++ b/a.py
@@ -1,2 +1,4 @@
 one
+++ b/other.py
+@@ -1 +900 @@
 two
@@ -10 +12 @@ def f():
-old
+new
\\ No newline at end of file
diff --git a/b c.py b/b c.py
--- a/b c.py\t
+++ b/b c.py\t
@@ -3 +2,0 @@
-gone
diff --git a/old.py b/moved.py
similarity index 100%
rename from old.py
rename to moved.py
"""
    assert pr_scans.added_lines(diff) == {"a.py": {2, 3, 12}, "b c.py": set(), "moved.py": set()}


def test_finding_in_a_file_the_diff_does_not_list_counts_as_new():
    found = {"file": "logo.bin", "line": 4, "end": 4}
    assert pr_scans.is_new(found, {"a.py": {1}})
    assert not pr_scans.is_new(found, {"logo.bin": set()})  # only lines removed
