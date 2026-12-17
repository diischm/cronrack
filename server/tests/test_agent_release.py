"""GET /agent/release: which release this server runs, for `cronrack-agent update`.

The host command looks up the package hash for exactly this release on GitHub, so the
answer must be the server's own release tag and nothing else. Only an agent with a valid,
unrevoked token may ask: it is the one agent endpoint outside the public downloads.
"""

import re

import pytest
from django.test import Client

from cronrack import SERVER_VERSION
from hosts.models import AgentToken, Host

pytestmark = pytest.mark.django_db

URL = "/agent/release"
TAG = re.compile(r"^v[0-9]+\.[0-9]+\.[0-9]+$")


@pytest.fixture
def anonymous(alice) -> Client:
    return Client()


@pytest.fixture
def token(host) -> str:
    return AgentToken.issue(host)


def bearer(token: str) -> dict:
    return {"HTTP_AUTHORIZATION": f"Bearer {token}"}


def test_release_is_the_servers_version_as_a_tag(anonymous, token):
    response = anonymous.get(URL, **bearer(token))

    assert response.status_code == 200
    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert response.content.decode() == f"v{SERVER_VERSION}\n"
    assert TAG.fullmatch(response.content.decode()[:-1])


def test_release_is_never_cached(anonymous, token):
    response = anonymous.get(URL, **bearer(token))

    assert response["Cache-Control"] == "no-store"


def test_release_needs_a_token(anonymous):
    response = anonymous.get(URL)

    assert response.status_code == 401
    assert response["WWW-Authenticate"] == "Bearer"
    assert response.content == b""


@pytest.mark.parametrize(
    "header",
    [
        "Bearer not-a-real-token-at-all-000000000",
        "Bearer ",
        "Basic dXNlcjpwYXNz",
        "bearer",
        "Token abc",
        "Bearer " + "a" * 5000,
    ],
)
def test_release_refuses_a_bad_token(anonymous, token, header):
    response = anonymous.get(URL, HTTP_AUTHORIZATION=header)

    assert response.status_code == 401
    assert response.content == b""


def test_release_refuses_a_revoked_token(anonymous, host, token):
    AgentToken.objects.filter(host=host).update(revoked=True)

    assert anonymous.get(URL, **bearer(token)).status_code == 401


def test_release_refuses_a_rotated_token(anonymous, host, token):
    AgentToken.rotate(host)

    assert anonymous.get(URL, **bearer(token)).status_code == 401


def test_release_refuses_the_token_of_a_deleted_host(anonymous, host, token):
    host.delete()

    assert anonymous.get(URL, **bearer(token)).status_code == 401


def test_any_users_agent_gets_the_same_answer_and_nothing_about_a_host(anonymous, alice, bob):
    # Ownership: the answer is the same for every valid token and names no host, user or
    # token, so one agent can learn nothing about another (no object is addressed).
    alices = AgentToken.issue(Host.objects.create(owner=alice, name="nas-of-alice"))
    bobs = AgentToken.issue(Host.objects.create(owner=bob, name="pi-of-bob"))

    first = anonymous.get(URL, **bearer(alices))
    second = anonymous.get(URL, **bearer(bobs))

    assert first.status_code == second.status_code == 200
    assert first.content == second.content
    for secret in ("alice", "bob", alices, bobs):
        assert secret.encode() not in first.content


def test_a_logged_in_user_without_a_token_is_refused(alice_client):
    # A browser session is not an agent: no token, no answer.
    assert alice_client.get(URL).status_code == 401


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_release_is_get_only(anonymous, token, method):
    response = getattr(anonymous, method)(URL, **bearer(token))

    assert response.status_code == 405


def test_the_query_string_changes_nothing(anonymous, token):
    response = anonymous.get(URL + "?release=v9.9.9&host=1", **bearer(token))

    assert response.content.decode() == f"v{SERVER_VERSION}\n"


def test_the_bearer_scheme_is_case_insensitive_like_the_agent_connection(anonymous, token):
    response = anonymous.get(URL, HTTP_AUTHORIZATION=f"bearer {token}")

    assert response.status_code == 200


def test_asking_counts_as_using_the_token(anonymous, host, token):
    # A deliberate side effect, the same as the agent's own connection: "last used" in the
    # host's settings also moves when `cronrack-agent update` asks.
    AgentToken.objects.filter(host=host).update(last_used_at=None)

    anonymous.get(URL, **bearer(token))

    assert AgentToken.objects.get(host=host).last_used_at is not None


def test_a_refused_answer_is_plain_text_and_never_cached(anonymous):
    response = anonymous.get(URL)

    assert response["Content-Type"] == "text/plain; charset=utf-8"
    assert response["Cache-Control"] == "no-store"
