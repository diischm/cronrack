"""The install snippet on the Add-host page: download, read, then run (never pipe to a shell)."""

import html as html_lib
import re

import pytest

from agents.package import agent_package

pytestmark = pytest.mark.django_db

PIPE_TO_SHELL = re.compile(r"\|\s*(sudo\s+)?(ba)?sh\b")
RELEASES = "https://github.com/diischm/cronrack/releases"
TRUST_DOC = (
    "https://github.com/diischm/cronrack/blob/main/docs/trust-the-agent.md"
    "#installing-it-the-verifiable-way"
)


def install_snippet(server: str, *, ca: bool = False) -> str:
    """The exact text the page must show (SERVER and HASH filled in)."""
    cacert = " --cacert cronrack-ca.crt" if ca else ""
    ca_file = " --ca-file cronrack-ca.crt" if ca else ""
    return "\n".join(
        [
            "f=$(mktemp) \\",
            f'  && curl -fsSL{cacert} "{server}/agent/install.sh" -o "$f" \\',
            '  && less "$f" \\',
            (
                f'  && sudo bash "$f" --server "{server}"{ca_file}'
                f' --expect-sha256 "{agent_package().sha256}"; rm -f "$f"'
            ),
        ]
    )


@pytest.fixture
def page(alice_client) -> str:
    response = alice_client.post("/hosts/add/", {"name": "pi-01"})
    assert response.status_code == 200
    return html_lib.unescape(response.content.decode())


def test_snippet_is_download_read_verify_run(page):
    assert install_snippet("http://testserver") in page


def test_page_has_no_pipe_to_shell(page):
    assert PIPE_TO_SHELL.search(page) is None


def test_hash_is_shown_in_its_own_element(page):
    match = re.search(r'id="package-sha256"[^>]*>([^<]*)<', page)
    assert match, "the hash needs an element with id=package-sha256"
    assert match.group(1).strip() == agent_package().sha256


@pytest.mark.parametrize(
    "text",
    [
        "This is the hash your server reports. Compare it with the agent hash on the",
        "or build from source and compare.",
    ],
)
def test_hash_label_text(page, text):
    assert text in page


@pytest.mark.parametrize("link", [RELEASES, TRUST_DOC])
def test_page_links_to_the_verification_docs(page, link):
    assert f'href="{link}"' in page


def test_token_still_shown_once(page):
    match = re.search(r'id="agent-token"[^>]*>([A-Za-z0-9_-]{40,})<', page)
    assert match
    assert page.count(match.group(1)) == 1
