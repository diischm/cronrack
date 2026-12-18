"""Downloads for installing the agent on a host, and the release it belongs to.

The downloads are public: a fresh host has no session, and nothing in them is secret (the
token is typed in at install time). /agent/release is the exception: only an installed
agent, with a valid and unrevoked token, may ask it (`cronrack-agent update`).
"""

from django.http import HttpRequest, HttpResponse
from django.views.decorators.http import require_GET

from agents.package import TARBALL_NAME, agent_package, install_script, uninstall_script
from cronrack import SERVER_VERSION
from hosts.models import AgentToken


def _no_cache(response: HttpResponse) -> HttpResponse:
    # Always revalidate, so a re-run of install.sh after a server upgrade gets the new agent.
    response["Cache-Control"] = "no-cache"
    return response


@require_GET
def install_sh(request: HttpRequest) -> HttpResponse:
    """GET /agent/install.sh — plain text, so it can be read before it's run."""
    return _no_cache(HttpResponse(install_script(), content_type="text/plain; charset=utf-8"))


@require_GET
def uninstall_sh(request: HttpRequest) -> HttpResponse:
    """GET /agent/uninstall.sh — plain text, so it can be read before it's run."""
    return _no_cache(HttpResponse(uninstall_script(), content_type="text/plain; charset=utf-8"))


@require_GET
def tarball(request: HttpRequest) -> HttpResponse:
    """GET /agent/download/cronrack-agent.tar.gz"""
    response = HttpResponse(agent_package().data, content_type="application/gzip")
    response["Content-Disposition"] = f'attachment; filename="{TARBALL_NAME}"'
    return _no_cache(response)


@require_GET
def tarball_sha256(request: HttpRequest) -> HttpResponse:
    """GET /agent/download/cronrack-agent.tar.gz.sha256 — `sha256sum` format."""
    body = f"{agent_package().sha256}  {TARBALL_NAME}\n"
    return _no_cache(HttpResponse(body, content_type="text/plain; charset=utf-8"))


def _bearer_token(request: HttpRequest) -> str | None:
    """The token from an "Authorization: Bearer <token>" header, or None."""
    scheme, _, token = request.headers.get("Authorization", "").partition(" ")
    token = token.strip()
    if scheme.lower() != "bearer" or not token:
        return None
    return token


@require_GET
def release(request: HttpRequest) -> HttpResponse:
    """GET /agent/release — this server's release tag, e.g. "v0.1.0".

    `cronrack-agent update` looks up the package hash for exactly this release on GitHub,
    so a host never trusts the server's own word about the package. The answer is the same
    for every agent and names no host, user or token; the token check only keeps it to
    installed agents (AgentToken.verify also refuses revoked tokens and deleted hosts).
    Like the agent's connection, a valid token updates the token's last_used_at.
    """
    token = _bearer_token(request)
    if token is None or AgentToken.verify(token) is None:
        response = HttpResponse(status=401, content_type="text/plain; charset=utf-8")
        response["WWW-Authenticate"] = "Bearer"
        response["Cache-Control"] = "no-store"
        return response
    response = HttpResponse(f"v{SERVER_VERSION}\n", content_type="text/plain; charset=utf-8")
    response["Cache-Control"] = "no-store"
    return response
