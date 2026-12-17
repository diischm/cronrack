"""Guard: no doc, template, script or server code tells anyone to pipe a download into a shell.

Only files git tracks are scanned (`git ls-files`), so local runs and CI check the same set.
Not scanned on purpose: deploy/install.sh, tests/ and agent/tests/ (they legitimately talk about
stdin mode and hostile input).
"""

import re
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
# "| bash", "| sudo -E bash", "| sudo -u root bash", "| env sh", "| zsh", "| dash", and
# "bash <(curl ...)" (process substitution runs the download just the same).
PIPE_TO_SHELL = re.compile(
    r"\|\s*(sudo\s+(-\S+(\s+[^-\s|]\S*)?\s+)*)?(env\s+)?(ba|z|da)?sh\b"
    r"|\b(ba|z|da)?sh\s+<\(\s*(curl|wget)\b"
)
CONTINUATION = re.compile(r"\\\n\s*")


def normalise(text: str) -> str:
    """Undo Markdown's escaped pipe and join backslash-newline line continuations."""
    return CONTINUATION.sub(" ", text.replace("\\|", "|"))


def pipe_to_shell_hits(text: str) -> list[int]:
    """Line numbers (in the normalised text) where a pipe into a shell appears."""
    lines = normalise(text).splitlines()
    return [n for n, line in enumerate(lines, 1) if PIPE_TO_SHELL.search(line)]


# What is scanned, as path patterns on `git ls-files` output. Only tracked files count, so
# a local checkout and CI scan exactly the same set; ignored local folders (design mocks,
# working notes) are never part of it. Root Markdown is listed by name.
SCAN_PATTERNS = (
    "README.md",
    "CHANGELOG.md",
    "SECURITY.md",
    "scripts/**",
    "docs/**.md",
    "server/templates/**.html",
    "server/static/**.js",
    "server/**.py",
)
EXCLUDED_PREFIXES = ("server/tests/",)


def tracked_files() -> list[str]:
    """Every file git tracks, as repo-relative POSIX paths. Fails loudly outside a checkout."""
    result = subprocess.run(  # fixed argument list, no shell
        ["git", "-C", str(ROOT), "ls-files", "-z"],
        capture_output=True,
        check=True,
        timeout=30,
    )
    return [p for p in result.stdout.decode("utf-8").split("\0") if p]


def is_scanned(path: str) -> bool:
    if path.startswith(EXCLUDED_PREFIXES):
        return False
    # PurePosixPath.full_match (3.13+) isn't available on 3.12, so "**" is handled here:
    # "dir/**.ext" means any file under dir/ ending in .ext, "dir/**" any file under dir/.
    for pattern in SCAN_PATTERNS:
        if "**" not in pattern:
            if path == pattern:
                return True
            continue
        prefix, suffix = pattern.split("**", 1)
        if path.startswith(prefix) and path.endswith(suffix):
            return True
    return False


def scanned_files() -> list[Path]:
    files = (ROOT / p for p in tracked_files() if is_scanned(p))
    # A tracked file deleted in the working tree has nothing to read.
    return sorted(p for p in files if p.is_file())


@pytest.mark.parametrize(
    ("text", "hit"),
    [
        ("curl x | sudo bash -s --", True),
        ("curl x \\| sudo bash", True),
        ("curl x \\\n  | sudo bash", True),
        ("curl x | sh", True),
        ("curl x | sudo -E bash", True),
        ("curl x | sudo -u root bash", True),
        ("curl x | env bash", True),
        ("curl x | zsh", True),
        ("curl x | dash", True),
        ("bash <(curl -fsSL x)", True),
        ("curl x | tee out >/dev/null", False),
        ("ls | shasum", False),
        ('sudo bash "$f" --server x', False),
        ('f=$(mktemp) && curl -o "$f"', False),
    ],
)
def test_detector(text, hit):
    assert bool(pipe_to_shell_hits(text)) is hit


def test_there_are_files_to_scan():
    """The guard must never pass by scanning nothing."""
    files = scanned_files()
    assert files, "the guard scanned no files"
    names = {p.relative_to(ROOT).as_posix() for p in files}
    assert "README.md" in names
    assert any(n.startswith("docs/") for n in names)
    assert any(n.startswith("server/templates/") for n in names)
    assert "server/templates/components/agent_setup.html" in names
    assert not any(n.startswith("server/tests/") for n in names)
    assert not any(n.startswith("design-ref/") for n in names), "untracked mocks are not scanned"


@pytest.mark.parametrize(
    ("path", "scanned"),
    [
        ("README.md", True),
        ("docs/DEPLOY.md", True),
        ("docs/sub/page.md", True),
        ("docs/image.png", False),
        ("scripts/ci/check.sh", True),
        ("server/templates/components/agent_setup.html", True),
        ("server/static/js/copy.js", True),
        ("server/hosts/views.py", True),
        ("server/tests/test_host_views.py", False),
        ("design-ref/glass/AddHost.dc.html", False),
        ("deploy/install.sh", False),
        ("PLAN-launch-essentials.md", False),
    ],
)
def test_scan_patterns(path, scanned):
    assert is_scanned(path) is scanned


def test_no_pipe_to_shell_anywhere():
    files = scanned_files()
    assert files, "the guard scanned no files"
    found = []
    for path in files:
        for line in pipe_to_shell_hits(path.read_text(encoding="utf-8", errors="replace")):
            found.append(f"{path.relative_to(ROOT)}:{line}")
    assert not found, "pipe-to-shell found in: " + ", ".join(found)
