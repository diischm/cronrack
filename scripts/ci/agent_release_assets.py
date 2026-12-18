#!/usr/bin/env python3
"""Build the agent package for a GitHub release and the .sha256 that hosts check it with.

    python3 scripts/ci/agent_release_assets.py TAG OUTDIR

Writes OUTDIR/cronrack-agent.tar.gz and OUTDIR/cronrack-agent.tar.gz.sha256 (sha256sum
format). `cronrack-agent update` on a host downloads the package from its own server, then
fetches the .sha256 of the server's release from GitHub and refuses anything else, so this
file is the one thing a compromised server can't forge.

Refuses (exit 1) unless TAG is exactly "v" + SERVER_VERSION: the server answers
/agent/release with that tag, so a release under any other tag could never be checked
against. The package is built from this checkout the same way the server builds it, byte
for byte (server/agents/package.py). Standard library only; nothing from the network.
"""

import hashlib
import importlib.util
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
TAG = re.compile(r"^v[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}$")


def server_version() -> str:
    text = (REPO / "server" / "cronrack" / "__init__.py").read_text(encoding="utf-8")
    match = re.search(r'^SERVER_VERSION = "([0-9]+\.[0-9]+\.[0-9]+)"$', text, re.MULTILINE)
    if match is None:
        raise SystemExit("error: no SERVER_VERSION in server/cronrack/__init__.py")
    return match.group(1)


def load_package_module():
    # Loaded by file path, so nothing else from server/ (and no Django) is imported.
    spec = importlib.util.spec_from_file_location(
        "cronrack_agent_package", REPO / "server" / "agents" / "package.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def main(argv: list[str]) -> int:
    if len(argv) != 3:
        print(__doc__.strip().splitlines()[2], file=sys.stderr)
        return 2
    tag, outdir = argv[1], Path(argv[2])
    if not TAG.fullmatch(tag):
        print(f"error: {tag!r} is not a release tag (vX.Y.Z)", file=sys.stderr)
        return 1
    expected = f"v{server_version()}"
    if tag != expected:
        print(
            f"error: the tag is {tag}, but this checkout's SERVER_VERSION makes the server"
            f" answer {expected}; hosts could never check this release",
            file=sys.stderr,
        )
        return 1
    package = load_package_module()
    built = package.build_package()
    if hashlib.sha256(built.data).hexdigest() != built.sha256:
        print("error: the package hash doesn't match its data", file=sys.stderr)
        return 1
    outdir.mkdir(parents=True, exist_ok=True)
    (outdir / package.TARBALL_NAME).write_bytes(built.data)
    (outdir / f"{package.TARBALL_NAME}.sha256").write_text(
        f"{built.sha256}  {package.TARBALL_NAME}\n", encoding="ascii"
    )
    print(f"{built.sha256}  {package.TARBALL_NAME}  ({tag})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
