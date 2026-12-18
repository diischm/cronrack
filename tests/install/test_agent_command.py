"""deploy/cronrack-agent, the host command, run for real as root in throwaway containers.

    sudo cronrack-agent update     verify against GitHub, then upgrade with the package's own
                                   install.sh (never the server's)
    sudo cronrack-agent doctor     read-only checks with plain fixes
         cronrack-agent status     what's installed and running
         cronrack-agent version    one line
    sudo cronrack-agent set-token  paste a token rotated in the UI
    sudo cronrack-agent uninstall  the package's own uninstall.sh

The stand-ins (see conftest.py): the server is https://localhost (its own throwaway CA),
GitHub is https://github.com on 127.0.0.3 (a CA in the system store, like the real one),
and the agent's journal is /var/log/fake-journal.log.
"""

import re
import shlex
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
TOKEN = "fake-agent-token-for-tests-only"  # conftest.TOKEN, what box.install() types in

CONFIG = "/etc/cronrack/agent.toml"
INSTALLED = "/opt/cronrack-agent/INSTALLED"
LINK = "/usr/local/bin/cronrack-agent"
TARGET = "/opt/cronrack-agent/app/deploy/cronrack-agent"
NEW_TOKEN = "a-new-token-from-the-ui-0123456789abcdef"
COMMAND = REPO_ROOT / "deploy" / "cronrack-agent"


def installed(box) -> dict[str, str]:
    lines = [line for line in box.read(INSTALLED).splitlines() if not line.startswith("#")]
    return dict(line.split("=", 1) for line in lines)


def restarts(box) -> int:
    return sum(call.startswith("restart") for call in box.systemctl_calls())


def serve(box, packages, name: str, *, publish: bool = True) -> None:
    """The server now offers package NAME; GitHub publishes its hash unless publish=False."""
    box.use_package(name)
    if publish:
        box.publish(packages.release(name), packages.sha256[name])


@pytest.fixture
def agent(box, packages):
    """An installed agent (the current package), its release published on GitHub."""
    box.install()
    box.publish(packages.release("current"), packages.sha256["current"])
    box.clear_systemctl_calls()
    return box


# --- the command is installed with the agent --------------------------------------------------


def test_install_links_the_command_from_the_verified_package(agent):
    assert agent.ok(f"readlink {LINK}").strip() == TARGET
    assert agent.mode(TARGET) == "root:root 755"
    assert agent.mode("/opt/cronrack-agent/app/deploy") == "root:root 755"


def test_install_tells_you_the_new_upgrade_command(box):
    result = box.install()

    assert "sudo cronrack-agent update" in result.out


def test_install_never_replaces_a_command_it_did_not_put_there(box):
    box.ok(f"printf '#!/bin/sh\\necho mine\\n' >{LINK} && chmod 755 {LINK}")

    result = box.install()

    assert box.ok(f"cat {LINK}") == "#!/bin/sh\necho mine\n"
    assert f"{LINK} exists and is not CronRack's" in result.out


def test_unknown_subcommand_shows_usage(agent):
    result = agent.agent_cmd("frobnicate")

    assert result.code == 2, result.out
    assert "Usage: cronrack-agent" in result.out


def test_help_lists_every_subcommand(agent):
    out = agent.ok("cronrack-agent --help")

    for sub in ("update", "doctor", "status", "version", "set-token", "uninstall"):
        assert re.search(rf"^\s+{sub}\b", out, re.MULTILINE), sub


@pytest.mark.parametrize("sub", ["update", "update --check", "doctor", "set-token", "uninstall"])
def test_commands_that_need_root_refuse_without_it(agent, sub):
    result = agent.agent_cmd(sub, user="nobody")

    assert result.code == 1, result.out
    assert "run it with sudo" in result.out


# --- version and status -------------------------------------------------------------------------


def test_version_needs_no_root(agent, packages):
    result = agent.agent_cmd("version", user="nobody")

    assert result.code == 0, result.out
    assert result.out.strip() == f"cronrack-agent {packages.current_version}"


def test_status_without_root_shows_only_public_facts(agent, packages):
    result = agent.agent_cmd("status", user="nobody")

    assert result.code == 0, result.out
    assert f"Version:    {packages.current_version}" in result.out
    assert "Service:    active" in result.out
    assert "sudo cronrack-agent status" in result.out  # how to see the settings
    assert TOKEN not in result.out


def test_status_with_root_shows_settings_but_never_values(agent):
    agent.ok(f"printf '\\n[network]\\nenabled = true\\ngateway = \"auto\"\\n' >>{CONFIG}")

    result = agent.agent_cmd("status")

    assert result.code == 0, result.out
    assert re.search(r"Network checks:\s+on", result.out)
    assert re.search(r"Docker access:\s+off", result.out)
    assert re.search(r"Host metrics:\s+on", result.out)
    assert re.search(r"Egress lock:\s+off", result.out)
    assert TOKEN not in result.out
    assert "auto" not in result.out


@pytest.mark.parametrize("sub", ["status", "version"])
def test_status_and_version_when_nothing_is_installed(box, sub):
    # The command only exists with an installed agent, so feed the repo's copy to bash.
    result = box.sh(f"bash -s -- {sub}", stdin=COMMAND.read_text())

    assert result.code == 3, result.out
    assert "no CronRack agent is installed here" in result.out


# --- update: the happy paths ----------------------------------------------------------------------


def test_update_installs_a_newer_release_verified_against_github(agent, packages):
    before = agent.read(CONFIG)
    serve(agent, packages, "next")

    result = agent.agent_cmd("update")

    assert result.code == 0, result.out
    assert (
        f"Upgraded the CronRack agent: {packages.current_version} -> {packages.next_version}"
        in result.out
    )
    assert f"matches release {packages.release('next')} on GitHub" in result.out
    assert installed(agent)["version"] == packages.next_version
    assert installed(agent)["sha256"] == packages.sha256["next"]
    assert agent.read(CONFIG) == before
    assert restarts(agent) >= 1
    # The command came along with the new code.
    assert agent.ok(f"readlink {LINK}").strip() == TARGET


def test_update_when_already_current_changes_nothing(agent, packages):
    result = agent.agent_cmd("update")

    assert result.code == 0, result.out
    assert f"Already up to date ({packages.current_version})" in result.out
    assert restarts(agent) == 0


def test_update_already_current_but_stopped_exits_7(agent):
    agent.ok("systemctl stop cronrack-agent")
    agent.clear_systemctl_calls()

    result = agent.agent_cmd("update")

    assert result.code == 7, result.out
    assert restarts(agent) == 0


def test_check_reports_an_update_and_changes_nothing(agent, packages):
    serve(agent, packages, "next")

    result = agent.agent_cmd("update --check")

    assert result.code == 10, result.out
    assert f"Update available: {packages.current_version} -> {packages.next_version}" in result.out
    assert installed(agent)["version"] == packages.current_version
    assert restarts(agent) == 0
    assert not agent.exists("/opt/cronrack-agent/app.prev")


def test_check_when_current_exits_0(agent, packages):
    result = agent.agent_cmd("update --check")

    assert result.code == 0, result.out
    assert "Up to date" in result.out


def test_offline_update_with_a_hash_you_supply(agent, packages):
    serve(agent, packages, "next", publish=False)

    result = agent.agent_cmd(f"update --expect-sha256 {packages.sha256['next']}")

    assert result.code == 0, result.out
    assert "matches --expect-sha256" in result.out
    assert installed(agent)["version"] == packages.next_version


def test_a_broken_release_is_rolled_back(agent, packages):
    serve(agent, packages, "broken")

    result = agent.agent_cmd("update")

    assert result.code == 6, result.out
    assert installed(agent)["version"] == packages.current_version


def test_update_prints_the_sandbox_score_when_systemd_analyze_exists(agent, packages):
    agent.ok(
        "printf '#!/bin/sh\\necho \"Overall exposure level for cronrack-agent.service: 1.3 OK\"\\n'"
        " >/usr/local/bin/systemd-analyze && chmod 755 /usr/local/bin/systemd-analyze"
    )
    serve(agent, packages, "next")

    result = agent.agent_cmd("update")

    assert result.code == 0, result.out
    assert "Sandbox: 1.3 OK" in result.out


# --- update: everything that must be refused, with nothing changed -----------------------------------


def assert_unchanged(box, packages) -> None:
    assert installed(box)["version"] == packages.current_version
    assert installed(box)["sha256"] == packages.sha256["current"]
    assert restarts(box) == 0
    assert not box.exists("/opt/cronrack-agent/app.prev")
    assert not box.exists("/opt/cronrack-agent/app.new")


def test_a_package_github_does_not_vouch_for_is_refused(agent, packages):
    # The server offers "next", but GitHub's hash for that release is a different one: what
    # a compromised server serving its own modified package looks like.
    agent.use_package("next")
    agent.publish(packages.release("next"), packages.sha256["broken"])

    result = agent.agent_cmd("update")

    assert result.code == 8, result.out
    assert "does not match release" in result.out
    assert "Nothing was changed" in result.out
    assert_unchanged(agent, packages)


def test_a_release_github_does_not_know_is_refused(agent, packages):
    serve(agent, packages, "next", publish=False)

    result = agent.agent_cmd("update")

    assert result.code == 8, result.out
    assert "could not get the hash of release" in result.out
    assert_unchanged(agent, packages)


def test_a_wrong_hash_you_supply_is_refused(agent, packages):
    serve(agent, packages, "next")

    result = agent.agent_cmd(f"update --expect-sha256 {packages.sha256['broken']}")

    assert result.code == 8, result.out
    assert_unchanged(agent, packages)


@pytest.mark.parametrize("bad", ["0" * 63, "x" * 64, "", "abc"])
def test_a_malformed_expected_hash_is_a_usage_error(agent, bad):
    result = agent.agent_cmd(f"update --expect-sha256 {shlex.quote(bad)}")

    assert result.code == 2, result.out


@pytest.mark.parametrize(
    "answer",
    [
        "v0.2.0;touch /pwned",
        "v0.2.0/../../x",
        "../../../etc/passwd",
        "$(touch /pwned)",
        "v1.2",
        "",
        "v" + "1" * 200 + ".0.0",
        "v0.2.0\nv0.3.0",
    ],
)
def test_a_server_answer_that_is_not_a_release_tag_is_refused(agent, packages, answer):
    # /srv/www points into the read-only /pkgs; give it a writable copy with the bad answer.
    agent.ok(
        "cp -a /pkgs/next /srv/next-copy && ln -sfn /srv/next-copy /srv/www"
        " && rm -f /srv/next-copy/agent/release"
    )
    agent.sh("cat >/srv/next-copy/agent/release", stdin=answer)

    result = agent.agent_cmd("update")

    assert result.code == 8, result.out
    assert "not a release tag" in result.out
    assert not agent.exists("/pwned")
    assert_unchanged(agent, packages)


def test_a_downgrade_is_refused(agent, packages):
    # A compromised server can't forge a package, but it could serve an OLD genuine one.
    serve(agent, packages, "old")

    result = agent.agent_cmd("update")

    assert result.code == 9, result.out
    assert "downgrade" in result.out
    assert_unchanged(agent, packages)


def test_a_downgrade_on_purpose(agent, packages):
    serve(agent, packages, "old")

    result = agent.agent_cmd("update --allow-downgrade")

    assert result.code == 0, result.out
    assert installed(agent)["version"] == packages.old_version


def test_a_token_the_server_refuses_stops_the_update(agent, packages):
    serve(agent, packages, "next")
    agent.ok("printf 'some-other-token' >/srv/expected-token")

    result = agent.agent_cmd("update")

    assert result.code == 1, result.out
    assert "refused this agent's token" in result.out
    assert "set-token" in result.out
    assert_unchanged(agent, packages)


def test_a_server_that_is_down_stops_the_update(agent, packages):
    agent.ok(f"sed -i 's|^server_url = .*|server_url = \"https://localhost:9\"|' {CONFIG}")

    result = agent.agent_cmd("update")

    assert result.code == 1, result.out
    assert "could not reach the server" in result.out
    assert_unchanged(agent, packages)


def test_update_records_the_release(agent, packages):
    serve(agent, packages, "next")

    agent.ok("cronrack-agent update")

    assert installed(agent)["release"] == packages.release("next")


def test_an_older_release_with_the_same_agent_version_is_a_downgrade(agent, packages):
    # Two releases can ship the same AGENT_VERSION (say, v0.2.0 fixed install.sh). A server
    # must not be able to bring the older release back.
    serve(agent, packages, "next")
    agent.ok("cronrack-agent update")
    agent.clear_systemctl_calls()
    serve(agent, packages, "sibling")

    result = agent.agent_cmd("update")

    assert result.code == 9, result.out
    assert "older than the installed v0.2.0" in result.out
    assert installed(agent)["sha256"] == packages.sha256["next"]
    assert restarts(agent) == 0


def test_an_unknown_installed_version_needs_allow_downgrade(agent, packages):
    agent.ok(
        f"sed -i '/^version=/d' {INSTALLED} && sed -i 's/^AGENT_VERSION = .*/X = 1/'"
        " /opt/cronrack-agent/app/agent/__init__.py"
    )
    serve(agent, packages, "next")

    result = agent.agent_cmd("update")

    assert result.code == 9, result.out
    assert "version is unknown" in result.out
    assert agent.agent_cmd("update --allow-downgrade").code == 0


def test_a_hash_file_without_a_final_newline_is_accepted(agent, packages):
    serve(agent, packages, "next", publish=False)
    directory = f"/srv/github/diischm/cronrack/releases/download/{packages.release('next')}"
    agent.ok(
        f"mkdir -p {directory} && printf '%s  cronrack-agent.tar.gz' {packages.sha256['next']}"
        f" >{directory}/cronrack-agent.tar.gz.sha256"
    )

    assert agent.agent_cmd("update").code == 0


def test_offline_update_needs_neither_github_nor_the_token(agent, packages):
    serve(agent, packages, "next", publish=False)
    agent.ok("printf 'some-other-token' >/srv/expected-token")

    result = agent.agent_cmd(f"update --expect-sha256 {packages.sha256['next']}")

    assert result.code == 0, result.out
    assert "/agent/release" not in agent.read("/var/log/fake-requests.log")


def test_curls_ca_variables_in_the_environment_are_ignored(agent, packages):
    # With a root shell or sudo -E, CURL_CA_BUNDLE could swap the CA store GitHub is
    # checked with. The command clears it: a bundle that trusts nothing changes nothing.
    agent.ok(
        "cd /tmp && openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=other"
        " -keyout k.pem -out other.crt 2>/dev/null"
    )
    serve(agent, packages, "next")

    result = agent.sh(
        "CURL_CA_BUNDLE=/tmp/other.crt SSL_CERT_FILE=/tmp/other.crt"
        " setsid -w cronrack-agent update <&-"
    )

    assert result.code == 0, result.out


def test_a_failing_systemd_analyze_does_not_fail_the_update(agent, packages):
    agent.ok(
        "printf '#!/bin/sh\\necho no bus >&2\\nexit 1\\n' >/usr/local/bin/systemd-analyze"
        " && chmod 755 /usr/local/bin/systemd-analyze"
    )
    serve(agent, packages, "next")

    result = agent.agent_cmd("update")

    assert result.code == 0, result.out
    assert installed(agent)["version"] == packages.next_version


def test_the_servers_install_sh_is_never_run(agent, packages):
    # Today's documented upgrade runs the server's install.sh as root. update must not: it
    # runs the install.sh from inside the package that GitHub vouched for.
    agent.ok(
        "cp -a /pkgs/next /srv/next-copy && ln -sfn /srv/next-copy /srv/www"
        " && printf '#!/bin/sh\\ntouch /pwned\\n' >/srv/next-copy/agent/install.sh"
    )
    agent.publish(packages.release("next"), packages.sha256["next"])

    result = agent.agent_cmd("update")

    assert result.code == 0, result.out
    assert not agent.exists("/pwned")
    assert installed(agent)["version"] == packages.next_version


CURL_SHIM = '#!/bin/sh\nprintf "%s\\n" "$*" >>/tmp/curl-args.log\nexec /usr/bin/curl "$@"\n'


def test_the_token_is_never_a_curl_argument(agent, packages):
    # A shim in front of curl logs every command line it gets.
    assert (
        agent.sh("cat >/usr/local/bin/curl && chmod 755 /usr/local/bin/curl", stdin=CURL_SHIM).code
        == 0
    )
    serve(agent, packages, "next")

    result = agent.agent_cmd("update")

    assert result.code == 0, result.out
    args = agent.read("/tmp/curl-args.log")
    assert "/agent/release" in args
    assert re.search(r"-H @/\S+/auth ", args)  # the header comes from a root-only file
    assert TOKEN not in args
    assert TOKEN not in result.out


def test_update_under_bash_x_does_not_trace_the_token(agent, packages):
    serve(agent, packages, "next")

    result = agent.sh(f"setsid -w bash -x {TARGET} update <&-")

    assert result.code == 0, result.out
    assert "+ " in result.out  # it really traced
    assert TOKEN not in result.out


def test_the_token_never_leaves_a_file_behind(agent, packages):
    serve(agent, packages, "next")
    agent.ok("cronrack-agent update")

    found = agent.sh(f"grep -rlF {shlex.quote(TOKEN)} /tmp /var/tmp /run /opt 2>/dev/null").out
    assert found.strip() == ""


def test_only_one_update_runs_at_a_time(agent, packages):
    serve(agent, packages, "next")
    script = (
        "exec 8>/run/cronrack-agent-update.lock && flock -n 8"
        " && setsid -w cronrack-agent update <&-"
    )
    result = agent.sh(script)

    assert result.code == 1, result.out
    assert "another update is running" in result.out
    assert_unchanged(agent, packages)


def test_update_ignores_curl_settings_in_roots_home(agent, packages):
    # A ~/.curlrc could switch off certificate checks; the command runs curl with -q.
    agent.ok("printf 'insecure\\n' >/root/.curlrc")
    agent.ok(
        "cd /tmp && openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=other"
        " -keyout k.pem -out other.crt 2>/dev/null && cp other.crt /etc/cronrack/ca.crt"
    )
    serve(agent, packages, "next")

    result = agent.agent_cmd("update")

    assert result.code == 1, result.out
    assert "TLS" in result.out
    assert_unchanged(agent, packages)


# --- install.sh --package-file (what update hands the verified package to) -------------------------


def test_package_file_needs_upgrade(agent, packages):
    result = agent.sh(
        "bash /install.sh --server https://localhost --package-file /pkgs/next/agent/download/"
        f"cronrack-agent.tar.gz --expect-sha256 {packages.sha256['next']} --yes"
    )

    assert result.code == 2, result.out
    assert "--package-file only works with --upgrade" in result.out


def test_package_file_needs_an_expected_hash(agent):
    result = agent.upgrade(
        "--server https://localhost --package-file /pkgs/next/agent/download/cronrack-agent.tar.gz"
    )

    assert result.code == 2, result.out
    assert "--package-file needs --expect-sha256" in result.out


def test_package_file_with_the_wrong_hash_installs_nothing(agent, packages):
    result = agent.upgrade(
        "--server https://localhost --package-file /pkgs/next/agent/download/cronrack-agent.tar.gz"
        f" --expect-sha256 {packages.sha256['broken']}"
    )

    assert result.code == 1, result.out
    assert installed(agent)["version"] == packages.current_version


def test_package_file_downloads_nothing(agent, packages):
    # The server is unreachable; the local, verified file is all it needs.
    agent.ok(f"sed -i 's|^server_url = .*|server_url = \"https://localhost:9\"|' {CONFIG}")

    result = agent.upgrade(
        "--server https://localhost:9 --package-file /pkgs/next/agent/download/"
        f"cronrack-agent.tar.gz --expect-sha256 {packages.sha256['next']}"
    )

    assert result.code == 0, result.out
    assert installed(agent)["version"] == packages.next_version


# --- doctor -------------------------------------------------------------------------------------------


CONNECTED = "Connected; reporting every 60s (updates, reboot, containers, units, timers, disks)"


def test_doctor_on_a_healthy_host(agent):
    agent.journal(CONNECTED)

    result = agent.agent_cmd("doctor")

    assert result.code == 0, result.out
    assert "No problems found" in result.out
    assert "PROBLEM" not in result.out


def test_doctor_never_prints_the_token_or_by_default_the_server(agent):
    agent.journal(CONNECTED)

    result = agent.agent_cmd("doctor")

    assert TOKEN not in result.out
    assert "localhost" not in result.out
    assert "<server>" in result.out


def test_doctor_shows_the_server_when_asked(agent):
    agent.journal(CONNECTED)

    result = agent.agent_cmd("doctor --show-host")

    assert "localhost" in result.out


def test_doctor_changes_nothing(agent):
    before = agent.ok(
        "find /etc/cronrack /opt/cronrack-agent /etc/systemd/system -type f -exec sha256sum {} +"
        " | sort"
    )
    agent.journal(CONNECTED)

    agent.agent_cmd("doctor")

    after = agent.ok(
        "find /etc/cronrack /opt/cronrack-agent /etc/systemd/system -type f -exec sha256sum {} +"
        " | sort"
    )
    assert before == after
    assert restarts(agent) == 0


def test_doctor_flags_a_stopped_service(agent):
    agent.ok("systemctl stop cronrack-agent")

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "PROBLEM" in result.out
    assert "the agent service is not running" in result.out


def test_doctor_flags_a_config_others_can_read(agent):
    agent.ok(f"chmod 0644 {CONFIG}")
    agent.journal(CONNECTED)

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "readable by other users" in result.out


@pytest.mark.parametrize(
    ("line", "advice"),
    [
        ("Disconnected: connection closed (code 4410). Reconnecting in 5.0s", "revoked"),
        (
            "Disconnected: server refused the connection (HTTP 403). Reconnecting in 5.0s",
            "did not accept the token",
        ),
        (
            "Disconnected: connection closed (code 4409). Reconnecting in 5.0s",
            "another agent is using this host's token",
        ),
        (
            (
                "Disconnected: TLS certificate check failed (wrong host name or untrusted CA;"
                " see ca_file). Reconnecting in 5.0s"
            ),
            "certificate",
        ),
    ],
)
def test_doctor_explains_the_agents_last_disconnect(agent, line, advice):
    agent.journal(CONNECTED, line)

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert advice in result.out


def test_doctor_is_fine_with_a_reconnect_that_worked(agent):
    agent.journal(
        "Disconnected: connection closed (code 1006). Reconnecting in 5.0s",
        CONNECTED,
    )

    result = agent.agent_cmd("doctor")

    assert result.code == 0, result.out


def test_doctor_says_when_there_is_no_journal_to_read(agent):
    result = agent.agent_cmd("doctor")

    assert "no connection lines in the agent's journal" in result.out


def test_doctor_flags_an_untrusted_server_certificate(agent):
    agent.journal(CONNECTED)
    agent.ok(
        "cd /tmp && openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=other"
        " -keyout k.pem -out other.crt 2>/dev/null && cp other.crt /etc/cronrack/ca.crt"
    )

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "TLS" in result.out


def test_doctor_flags_a_server_it_cannot_reach(agent):
    agent.journal(CONNECTED)
    agent.ok(f"sed -i 's|^server_url = .*|server_url = \"https://localhost:9\"|' {CONFIG}")

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "cannot reach the server" in result.out


def test_doctor_flags_clock_skew(agent):
    agent.journal(CONNECTED)
    agent.ok("printf '600' >/srv/date-offset")

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "clock" in result.out
    assert "timedatectl set-ntp true" in result.out


def test_doctor_notes_a_newer_agent_on_the_server_without_failing(agent, packages):
    agent.journal(CONNECTED)
    agent.use_package("next")

    result = agent.agent_cmd("doctor")

    assert result.code == 0, result.out
    assert "sudo cronrack-agent update" in result.out


def test_doctor_flags_an_egress_lock_that_no_longer_fits(agent):
    agent.journal(CONNECTED)
    agent.ok(
        "mkdir -p /etc/systemd/system/cronrack-agent.service.d && printf"
        " '[Service]\\nIPAddressDeny=any\\nIPAddressAllow=192.0.2.10\\n'"
        " >/etc/systemd/system/cronrack-agent.service.d/egress.conf"
    )

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "egress lock" in result.out
    assert "--egress-lock" in result.out


def test_doctor_flags_a_weak_sandbox_score(agent):
    agent.journal(CONNECTED)
    agent.ok(
        "printf '#!/bin/sh\\necho \"Overall exposure level for cronrack-agent.service: 7.8 EXPOSED\"\\n'"
        " >/usr/local/bin/systemd-analyze && chmod 755 /usr/local/bin/systemd-analyze"
    )

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "7.8" in result.out


def test_doctor_sends_no_token(agent):
    agent.journal(CONNECTED)
    agent.ok("rm -f /var/log/fake-requests.log")

    result = agent.agent_cmd("doctor")

    assert result.code == 0, result.out
    requests = agent.read("/var/log/fake-requests.log").splitlines()
    assert requests == ["/agent/download/cronrack-agent.tar.gz.sha256 auth=no"]


def test_doctor_reports_a_bad_server_url_instead_of_stopping(agent):
    agent.journal(CONNECTED)
    agent.ok(f"sed -i 's|^server_url = .*|server_url = \"ftp://example.invalid\"|' {CONFIG}")

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "server_url" in result.out
    assert "sandbox score" in result.out  # it went on to the last check


def test_doctor_hides_addresses_in_the_agents_log_line(agent):
    agent.journal(
        CONNECTED,
        "Disconnected: ConnectionRefusedError to 192.0.2.10 at localhost. Reconnecting in 5.0s",
    )

    result = agent.agent_cmd("doctor")

    assert result.code == 11, result.out
    assert "192.0.2.10" not in result.out
    assert "localhost" not in result.out
    assert "<address>" in result.out


def test_doctor_with_a_failing_systemd_analyze_still_finishes(agent):
    agent.journal(CONNECTED)
    agent.ok(
        "printf '#!/bin/sh\\nexit 1\\n' >/usr/local/bin/systemd-analyze"
        " && chmod 755 /usr/local/bin/systemd-analyze"
    )

    result = agent.agent_cmd("doctor")

    assert result.code == 0, result.out
    assert "No problems found" in result.out


# --- set-token ------------------------------------------------------------------------------------------


def set_token(box, typed: str, command: str = "cronrack-agent set-token"):
    """Type the token on a fake terminal once the prompt has turned echo off (pty_type.py:
    typed earlier, the terminal itself would echo it, which says nothing about the command)."""
    box.sh("cat >/tmp/typed", stdin=typed)
    return box.sh("python3 /usr/local/lib/installtest/pty_type.py /tmp/typed 'Token: ' " + command)


def test_set_token_replaces_only_the_token(agent):
    before = agent.read(CONFIG)
    mode = agent.mode(CONFIG)

    result = set_token(agent, f"{NEW_TOKEN}\n")

    assert result.code == 0, result.out
    after = agent.read(CONFIG)
    assert after == before.replace(TOKEN, NEW_TOKEN)
    assert after.count("token = ") == 1
    assert agent.mode(CONFIG) == mode == "root:cronrack 640"
    assert NEW_TOKEN not in result.out
    assert restarts(agent) == 1


@pytest.mark.parametrize("typed", ["not a token", "", "short", "x" * 200, 'a"b' * 10])
def test_set_token_refuses_something_that_is_not_a_token(agent, typed):
    before = agent.read(CONFIG)

    result = set_token(agent, f"{typed}\n")

    assert result.code == 1, result.out
    assert "doesn't look like a CronRack token" in result.out
    assert agent.read(CONFIG) == before
    assert restarts(agent) == 0


def test_set_token_needs_a_terminal(agent):
    before = agent.read(CONFIG)

    result = agent.agent_cmd("set-token")

    assert result.code == 1, result.out
    assert "terminal" in result.out
    assert agent.read(CONFIG) == before


def test_set_token_never_takes_the_token_as_an_argument(agent):
    result = agent.agent_cmd(f"set-token {NEW_TOKEN}")

    assert result.code == 2, result.out
    assert NEW_TOKEN not in agent.read(CONFIG)


def test_set_token_under_bash_x_does_not_trace_the_token(agent):
    result = set_token(agent, f"{NEW_TOKEN}\n", f"bash -x {TARGET} set-token")

    assert result.code == 0, result.out
    assert NEW_TOKEN not in result.out


# --- uninstall --------------------------------------------------------------------------------------------


def test_uninstall_removes_the_agent_and_the_command(agent):
    result = agent.agent_cmd("uninstall")

    assert result.code == 0, result.out
    assert not agent.exists("/opt/cronrack-agent")
    assert agent.sh(f"test -L {LINK}").code != 0
    assert agent.exists(CONFIG)  # kept without a terminal, like uninstall.sh


def test_uninstall_purge_removes_the_config_too(agent):
    result = agent.agent_cmd("uninstall --purge")

    assert result.code == 0, result.out
    assert not agent.exists("/etc/cronrack")
    assert agent.sh(f"test -L {LINK}").code != 0


def test_uninstall_sh_leaves_a_command_that_is_not_ours(agent):
    agent.ok(f"rm -f {LINK} && printf '#!/bin/sh\\n' >{LINK}")

    result = agent.sh("setsid -w bash /pkgs/current/agent/uninstall.sh <&-")

    assert result.code == 0, result.out
    assert agent.read(LINK) == "#!/bin/sh\n"
