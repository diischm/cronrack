"""Guard tests for deploy/cronrack-agent that need no container: read the file itself.

The security promises of the host command: the release hashes come from one constant
GitHub URL, nothing is read from the environment, nothing downloaded is executed before
its hash matched, and doctor reads the same log lines the agent writes.
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
COMMAND = ROOT / "deploy" / "cronrack-agent"
CONNECTION = ROOT / "agent" / "connection.py"
UNIT = ROOT / "deploy" / "cronrack-agent.service"


def text() -> str:
    return COMMAND.read_text()


def code_lines() -> list[str]:
    return [line for line in text().splitlines() if not line.lstrip().startswith("#")]


def test_github_url_is_one_constant():
    # Every URL with a host name in it (the regexes and help texts name no real host).
    urls = re.findall(r"https://[a-z0-9.-]+\.[a-z]+/[^\s\"']*", "\n".join(code_lines()))

    assert urls == ["https://github.com/diischm/cronrack/releases/download"]
    assert len(re.findall(r"^RELEASES_URL=", text(), re.MULTILINE)) == 1


def test_every_curl_ignores_curlrc_and_pins_the_protocol():
    for line in code_lines():
        if re.search(r"(?<![\w./-])curl\s", line) and not re.search(
            r"command -v curl|curl error|\"[^\"]*curl\s[^\"]*\"", line
        ):
            assert re.search(r"\bcurl -q ", line), line
            assert "--proto" in line, line
    assert "--insecure" not in text() and " -k " not in text()


def test_no_eval_no_source_and_nothing_piped_into_a_shell():
    code = "\n".join(code_lines())

    assert not re.search(r"\beval\b", code)
    assert not re.search(r"(^|[;&|]|\bthen|\bdo)\s*(source|\.)\s", code, re.MULTILINE)
    assert not re.search(r"\|\s*(ba)?sh\b", code)


def test_the_only_script_it_runs_comes_out_of_the_verified_package():
    code = "\n".join(code_lines())
    runs = re.findall(r'\bbash\s+("?\$[^\s]+)', code)

    assert sorted(runs) == ['"$copy"', '"$tmp/install.sh"']
    # install.sh is taken from the package only after the hash check.
    assert code.index('[ "$actual" != "$expected" ]') < code.index("deploy/install.sh >")


def test_no_setting_comes_from_the_environment():
    # Every variable the command reads is one it sets itself (or bash's own), and the
    # variables that could change curl's CA store or the temp directory are cleared.
    code = "\n".join(code_lines())
    assigned = set(re.findall(r"(?:^|[\s;(])([A-Za-z_][A-Za-z0-9_]*)=", code, re.MULTILINE))
    for chunk in re.findall(r"\blocal\s+([A-Za-z_][A-Za-z0-9_ ]*)", code):
        assigned |= set(chunk.split())
    for names in re.findall(
        r"\bread -r(?: -s)?(?: -p \"[^\"]*\")?((?: [A-Za-z_][A-Za-z0-9_]*)+)", code
    ):
        assigned |= set(names.split())
    used = set(re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)", code))
    builtin = {"BASH_REMATCH"}

    assert used - assigned - builtin == set()
    assert re.search(
        r"^unset CURL_CA_BUNDLE SSL_CERT_FILE SSL_CERT_DIR CURL_HOME TMPDIR$", code, re.MULTILINE
    )


def test_doctor_reads_the_lines_the_agent_writes():
    agent = CONNECTION.read_text()
    command = text()

    for needle in ("Connected; reporting every", "Disconnected: "):
        assert needle in agent and needle in command
    for reason in (
        "server refused the connection (HTTP ",
        "connection closed (code ",
        "TLS certificate check failed",
    ):
        assert reason in agent
    assert '*"TLS certificate check failed"*' in command
    assert '*"code 4410"*' in command and '*"code 4409"*' in command


def test_the_agent_unit_is_untouched_by_the_command():
    # The command is not part of the sandboxed service: no new path, user or capability.
    unit = UNIT.read_text()

    assert "cronrack-agent update" not in unit
    assert "ReadWritePaths" not in unit
    assert "ExecStart=/opt/cronrack-agent/venv/bin/python -m agent" in unit
