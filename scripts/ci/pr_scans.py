"""Scan the files a pull request changes, for the PR Security Review workflow.

Runs semgrep, gitleaks and trivy, and writes three files for PR Bouncer's reviewer into the
current directory: pr-diff.txt, changed-files.txt and scan-results.json.

It fails closed: a scanner that is missing, times out, exits with an error or gives output
that can't be read stops the job. "0 findings" always means the scan really ran.

The scanners see a copy of the changed files in which ignore comments and scanner config
files have no effect, so a pull request can't switch a rule off for itself. A finding that
is fine after all can be overruled with /accept-risk or /false-positive on the pull request.

Usage: pr_scans.py <base ref>     (run in the repository, on the pull request's commit)
"""

import contextlib
import json
import os
import re
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

# The newest semgrep still depends on packages with known vulnerabilities (mcp, wcmatch), so
# it is not installed next to anything else: it runs in this container, with the code
# mounted read-only and no secrets. Upgrade on purpose: change the tag and digest together.
SEMGREP_IMAGE = (
    "semgrep/semgrep:1.189.0"
    "@sha256:2408c330d17e5454690bb878ecbe48161ca20dca131c763128f0dc4b01e27d40"
)
SEMGREP_RULES = (
    "p/security-audit",
    "p/owasp-top-ten",
    "p/python",
    "p/django",
    "p/javascript",
)
SEMGREP_TIMEOUT = 600
TOOL_TIMEOUT = 180

# gitleaks exits 1 both for "secrets found" and for its own errors; this tells them apart.
GITLEAKS_FOUND = 42

# Files that configure a scanner are scanned under another name, so they do nothing.
SCANNER_CONFIG = re.compile(
    r"\.semgrepignore|\.gitleaks\.toml|\.gitleaksignore|trivy\.yaml|\.trivyignore.*"
)
RENAMED = ".scanned"
INFRA_SUFFIXES = {".yaml", ".yml", ".json", ".tf"}

# A finding this many lines from a changed line still counts as new: tools often report the
# function's first line when its body changed.
PROXIMITY = 5

HUNK = re.compile(r"^@@ -\d+(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class ScanError(Exception):
    """A scan didn't run properly, so its result can't be trusted."""


def run(cmd: list[str], *, timeout: int, ok: tuple[int, ...] = (0,), cwd=None) -> str:
    """Run a command and return its stdout; anything unexpected is a ScanError."""
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=timeout, cwd=cwd, check=False
        )
    except FileNotFoundError:
        raise ScanError(f"{cmd[0]} is not installed") from None
    except subprocess.TimeoutExpired:
        raise ScanError(f"{cmd[0]} took longer than {timeout}s") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise ScanError(f"{cmd[0]} could not run: {type(exc).__name__}") from None
    if result.returncode not in ok:
        detail = (result.stderr.strip() or result.stdout.strip())[-1000:]
        raise ScanError(f"{cmd[0]} exited with {result.returncode}: {detail}")
    return result.stdout


def parse_json(tool: str, text: str | bytes, kind: type):
    try:
        data = json.loads(text)
    except ValueError:
        raise ScanError(f"{tool} did not print valid JSON") from None
    if not isinstance(data, kind):
        raise ScanError(f"{tool} printed JSON of an unexpected shape")
    return data


# --- which lines are new -------------------------------------------------------------------


def added_lines(diff: str) -> dict[str, set[int]]:
    """The line numbers each file gained, from a unified diff.

    Counts the lines of every hunk, so code that looks like a diff header ("+++ b/other")
    is never mistaken for one.
    """
    added: dict[str, set[int]] = {}
    current: set[int] | None = None
    old_left = new_left = line_no = 0
    for line in diff.split("\n"):
        if old_left > 0 or new_left > 0:
            if line.startswith("+"):
                if current is not None:
                    current.add(line_no)
                line_no += 1
                new_left -= 1
            elif line.startswith("-"):
                old_left -= 1
            elif not line.startswith("\\"):  # "\ No newline at end of file"
                line_no += 1
                old_left -= 1
                new_left -= 1
        elif line.startswith("rename to "):
            added.setdefault(line.removeprefix("rename to "), set())  # moved, maybe unchanged
        elif line.startswith("+++ "):
            name = line[4:].removesuffix("\t")
            current = added.setdefault(name[2:], set()) if name.startswith("b/") else None
        elif match := HUNK.match(line):
            old_left = int(match[1] or 1)
            line_no = int(match[2])
            new_left = int(match[3] or 1)
    return added


def is_new(finding: dict, added: dict[str, set[int]]) -> bool:
    """Whether the pull request introduced a finding. When unsure: yes, so that it counts."""
    lines = added.get(finding["file"])
    if lines is None:
        return True  # e.g. a binary file or an odd file name: the diff has no line numbers
    if finding["line"] < 1:
        return bool(lines)  # about the whole file
    first, last = finding["line"] - PROXIMITY, max(finding["line"], finding["end"]) + PROXIMITY
    return any(first <= line <= last for line in lines)


# --- scanners ------------------------------------------------------------------------------


def finding(tool: str, file: str, line, end, severity, message, rule) -> dict:
    """One finding in the format PR Bouncer's reviewer reads."""
    return {
        "tool": tool,
        "file": str(file).removeprefix("./").removesuffix(RENAMED),
        "line": line if isinstance(line, int) else 0,
        "end": end if isinstance(end, int) else 0,
        "severity": str(severity or "MEDIUM"),
        "message": str(message or ""),
        "rule": str(rule or ""),
    }


def semgrep_error_type(error: dict) -> str:
    kind = error.get("type")
    return str(kind[0] if isinstance(kind, list) and kind else kind)


def run_semgrep(root: Path, files: list[str]) -> list[dict]:
    name = f"pr-scans-semgrep-{uuid.uuid4().hex[:12]}"
    cmd = ["docker", "run", "--rm", "--name", name]
    cmd += ["--read-only", "--tmpfs", "/tmp:exec", "--env", "HOME=/tmp"]
    cmd += ["--cap-drop", "ALL", "--security-opt", "no-new-privileges"]
    cmd += ["--user", f"{os.getuid()}:{os.getgid()}"]
    cmd += ["--volume", f"{root}:/src:ro", "--workdir", "/src", SEMGREP_IMAGE]
    cmd += ["semgrep", "scan", "--json", "--metrics=off", "--disable-version-check"]
    cmd += ["--disable-nosem", "--max-target-bytes=0", "--timeout=30"]
    cmd += [*(f"--config={rules}" for rules in SEMGREP_RULES), "--", *files]
    try:
        output = run(cmd, timeout=SEMGREP_TIMEOUT)
    finally:
        # Only does something after a timeout, when the container is still running.
        with contextlib.suppress(OSError, subprocess.SubprocessError):
            subprocess.run(
                ["docker", "rm", "--force", name], capture_output=True, timeout=60, check=False
            )
    data = parse_json("semgrep", output, dict)
    if not isinstance(data.get("results"), list) or not isinstance(data.get("errors"), list):
        raise ScanError("semgrep printed JSON of an unexpected shape")
    for error in data["errors"]:
        kind = semgrep_error_type(error)
        # A file semgrep can't fully parse is worth a note. Anything else (a rule that timed
        # out, a rule set that didn't download) means part of the scan is missing.
        if error.get("level") != "warn" or not re.search(r"PartialParsing|[Ss]yntax|Lexical", kind):
            raise ScanError(f"semgrep reported {kind}: {str(error.get('message'))[:500]}")
        print(f"::warning::semgrep could not fully parse {error.get('path')}")
    missed = set(files) - {str(path) for path in data["paths"]["scanned"]}
    if missed:
        raise ScanError(f"semgrep skipped {', '.join(sorted(missed))}")
    return [
        finding(
            "Semgrep",
            item["path"],
            item["start"]["line"],
            item["end"]["line"],
            item["extra"].get("severity"),
            item["extra"].get("message"),
            item["check_id"],
        )
        for item in data["results"]
    ]


def run_gitleaks(root: Path, files: list[str]) -> list[dict]:
    with tempfile.TemporaryDirectory(prefix="gitleaks-") as tmp:
        report = Path(tmp) / "report.json"
        cmd = [
            "gitleaks",
            "dir",
            "--no-banner",
            "--redact",
            "--ignore-gitleaks-allow",
            f"--exit-code={GITLEAKS_FOUND}",
        ]
        cmd += ["--report-format=json", f"--report-path={report}", "."]
        run(cmd, timeout=TOOL_TIMEOUT, ok=(0, GITLEAKS_FOUND), cwd=root)
        if not report.is_file():
            raise ScanError("gitleaks wrote no report")
        leaks = parse_json("gitleaks", report.read_bytes(), list)
    return [
        finding(
            "Gitleaks",
            leak["File"],
            leak.get("StartLine"),
            leak.get("EndLine"),
            "CRITICAL",
            f"Potential secret: {leak.get('Description')}",
            leak.get("RuleID"),
        )
        for leak in leaks
    ]


def is_infra(name: str) -> bool:
    path = Path(name)
    return path.suffix.lower() in INFRA_SUFFIXES or "dockerfile" in path.name.lower()


def run_trivy(root: Path, files: list[str]) -> list[dict]:
    """Dockerfile, Kubernetes and Terraform mistakes, with the checks built into trivy."""
    if not any(is_infra(name) for name in files):
        print("  no infrastructure files")
        return []
    cmd = ["trivy", "config", "--quiet", "--format=json", "--ignorefile="]
    cmd += ["--skip-check-update", "--skip-version-check", "--disable-telemetry", "."]
    data = parse_json("trivy", run(cmd, timeout=TOOL_TIMEOUT, cwd=root), dict)
    if "SchemaVersion" not in data:
        raise ScanError("trivy printed JSON of an unexpected shape")
    return [
        finding(
            "Trivy",
            result["Target"],
            (item.get("CauseMetadata") or {}).get("StartLine"),
            (item.get("CauseMetadata") or {}).get("EndLine"),
            item.get("Severity"),
            item.get("Title"),
            item.get("ID"),
        )
        for result in data.get("Results") or []
        for item in result.get("Misconfigurations") or []
    ]


# The reviewer only knows these three names, so trivy's findings go in checkov's place.
SCANNERS = (
    ("semgrep", "semgrep", run_semgrep),
    ("gitleaks", "gitleaks", run_gitleaks),
    ("trivy", "checkov", run_trivy),
)


# --- main ----------------------------------------------------------------------------------


def git_diff(base: str, *options: str) -> str:
    cmd = ["git", "-c", "core.quotePath=false", "diff", "--no-ext-diff", "--no-textconv"]
    return run([*cmd, *options, f"{base}...HEAD", "--"], timeout=TOOL_TIMEOUT)


def copy_for_scan(files: list[str], root: Path) -> list[str]:
    copied = []
    for name in files:
        source = Path(name)
        if source.is_symlink() or not source.is_file():
            print(f"  not scanned (not a regular file): {name}")
        else:
            if SCANNER_CONFIG.fullmatch(source.name):
                name += RENAMED
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            # trivy has no option to switch its ignore comments off; same length, so the line
            # and column numbers stay right.
            target.write_bytes(source.read_bytes().replace(b"trivy:ignore", b"trivy-ignore"))
            copied.append(name)
    return copied


def write_output(name: str, text: str) -> None:
    path = Path(name)
    path.unlink(missing_ok=True)  # never write through a symlink the pull request added
    path.write_text(text, encoding="utf-8")


def scan(base: str) -> dict[str, list[dict]]:
    diff = git_diff(base, "-U15")
    changed = [name for name in git_diff(base, "--name-only", "-z").split("\0") if name]
    present = [
        name for name in git_diff(base, "--name-only", "-z", "--diff-filter=d").split("\0") if name
    ]
    if not changed:
        raise ScanError(f"no changed files compared with {base}")
    print(f"{len(changed)} changed files")
    added = added_lines(diff)
    results: dict[str, list[dict]] = {}
    with tempfile.TemporaryDirectory(prefix="pr-scans-") as tmp:
        root = Path(tmp)
        files = copy_for_scan(present, root)
        for label, key, scanner in SCANNERS:
            print(f"{label}:")
            try:
                findings = scanner(root, files) if files else []
            except (KeyError, TypeError, AttributeError) as exc:
                raise ScanError(f"{label} gave a finding of an unexpected shape") from exc
            new = [item | {"scope": "new"} for item in findings if is_new(item, added)]
            old = [item | {"scope": "existing"} for item in findings if not is_new(item, added)]
            results[f"{key}_new"], results[f"{key}_existing"] = new, old
            print(f"  {len(new)} new, {len(old)} existing findings")
    write_output("pr-diff.txt", diff)
    write_output("changed-files.txt", "\n".join(changed) + "\n")
    return results


def main(argv: list[str]) -> int:
    if len(argv) != 2 or argv[1].startswith("-"):
        print("usage: pr_scans.py <base ref>", file=sys.stderr)
        return 2
    Path("scan-results.json").unlink(missing_ok=True)  # only a full scan leaves one behind
    try:
        results = scan(argv[1])
    except ScanError as exc:
        print(f"::error::Security scan did not complete: {exc}".replace("\n", " "))
        return 1
    write_output("scan-results.json", json.dumps(results, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
