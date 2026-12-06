"""Exchange tokens for the shared Landroid Cloud Kress OAuth client."""

from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import AsyncIterator
from os import environ
from pathlib import Path
import re

from aiohttp import ClientError, ClientSession, ClientTimeout, web

KRESS_TOKEN_URL = "https://id.kress.com/oauth/token"
REDIRECT_URI = "https://my.home-assistant.io/redirect/oauth"
PKCE_VERIFIER = re.compile(r"[A-Za-z0-9._~-]{43,128}")
TOKEN_FIELDS = {"access_token", "expires_in", "refresh_token", "scope", "token_type"}
NO_CACHE = {"Cache-Control": "no-store", "Pragma": "no-cache"}
HTTP_SESSION = web.AppKey("session", ClientSession)
MAX_REQUESTS_PER_MINUTE = 60
MAX_CONCURRENT_REQUESTS = 5


def _error(
    error: str, status: int, headers: dict[str, str] | None = None
) -> web.Response:
    """Return a cache-safe OAuth error without upstream details."""
    return web.json_response(
        {"error": error}, status=status, headers={**NO_CACHE, **(headers or {})}
    )


def _grant(form: dict[str, str], client_id: str) -> dict[str, str] | None:
    """Accept only the two grant types used by the Home Assistant client."""
    if form.pop("client_id", None) != client_id or form.pop("client_secret", ""):
        return None

    match form.get("grant_type"):
        case "authorization_code":
            if (
                form.keys() == {"grant_type", "code", "redirect_uri", "code_verifier"}
                and form["code"]
                and form["redirect_uri"] == REDIRECT_URI
                and PKCE_VERIFIER.fullmatch(form["code_verifier"])
            ):
                return form
        case "refresh_token":
            if form.keys() == {"grant_type", "refresh_token"} and form["refresh_token"]:
                return form
    return None


async def _http_session(app: web.Application) -> AsyncIterator[None]:
    """Reuse outbound connections while the broker is running."""
    async with ClientSession(timeout=ClientTimeout(total=10)) as session:
        app[HTTP_SESSION] = session
        yield


def _token_response(payload: dict, needs_refresh_token: bool) -> web.Response:
    """Return only usable tokens and the metadata needed to refresh them."""
    access_token = payload.get("access_token")
    refresh_token = payload.get("refresh_token")
    if not isinstance(access_token, str) or not access_token:
        return _error("temporarily_unavailable", 502)
    if (needs_refresh_token or refresh_token is not None) and not (
        isinstance(refresh_token, str) and refresh_token
    ):
        return _error("temporarily_unavailable", 502)
    try:
        expires_in = int(payload["expires_in"])
    except (KeyError, ValueError, TypeError, OverflowError):
        return _error("temporarily_unavailable", 502)
    if expires_in <= 0:
        return _error("temporarily_unavailable", 502)
    data = {key: payload[key] for key in TOKEN_FIELDS & payload.keys()}
    if refresh_token is None:
        data.pop("refresh_token", None)
    data["expires_in"] = expires_in
    return web.json_response(data, headers=NO_CACHE)


def create_app(client_id: str, client_secret: str) -> web.Application:
    """Create the token broker for exactly one Kress OAuth client."""
    if not client_id or not client_secret:
        raise ValueError("The Kress OAuth client ID and secret are required")

    app = web.Application(client_max_size=16 * 1024)
    app.cleanup_ctx.append(_http_session)
    requests: deque[float] = deque()
    concurrency = asyncio.Semaphore(MAX_CONCURRENT_REQUESTS)

    async def exchange(request: web.Request) -> web.Response:
        """Exchange a PKCE code or renew an existing token at Kress."""
        if request.content_type != "application/x-www-form-urlencoded":
            return _error("invalid_request", 400)
        form = await request.post()
        if (
            len(form) != len(set(form))
            or (grant := _grant(dict(form), client_id)) is None
        ):
            return _error("invalid_request", 400)

        now = asyncio.get_running_loop().time()
        while requests and now - requests[0] >= 60:
            requests.popleft()
        if len(requests) >= MAX_REQUESTS_PER_MINUTE or concurrency.locked():
            return _error("temporarily_unavailable", 429, {"Retry-After": "60"})

        requests.append(now)
        async with concurrency:
            try:
                async with request.app[HTTP_SESSION].post(
                    KRESS_TOKEN_URL,
                    data={
                        **grant,
                        "client_id": client_id,
                        "client_secret": client_secret,
                    },
                    headers={"Accept": "application/json"},
                    allow_redirects=False,
                ) as response:
                    upstream_status = response.status
                    if upstream_status == 429:
                        return _error(
                            "temporarily_unavailable", 429, {"Retry-After": "60"}
                        )
                    payload = await response.json()
            except (ClientError, TimeoutError, ValueError):
                return _error("temporarily_unavailable", 502)

        if not isinstance(payload, dict):
            return _error("temporarily_unavailable", 502)
        if upstream_status == 400 and payload.get("error") == "invalid_grant":
            return _error("invalid_grant", 400)
        if upstream_status != 200:
            return _error("temporarily_unavailable", 502)
        return _token_response(
            payload, needs_refresh_token=grant["grant_type"] == "authorization_code"
        )

    app.router.add_post("/oauth/token", exchange)
    return app


if __name__ == "__main__":
    web.run_app(
        create_app(
            environ["KRESS_CLIENT_ID"],
            Path(environ["KRESS_CLIENT_SECRET_FILE"]).read_text().strip(),
        ),
        port=8080,
        access_log=None,
    )
