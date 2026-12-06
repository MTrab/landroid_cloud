"""Tests for the shared Fleet OAuth client and token broker."""

import asyncio
from urllib.parse import parse_qs, urlparse

from aiohttp import web
from aiohttp.test_utils import TestClient, TestServer
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import OAuth2TokenRequestReauthError
from homeassistant.helpers.config_entry_oauth2_flow import async_get_implementations
import pytest
import voluptuous as vol

from custom_components import landroid_cloud
from custom_components.landroid_cloud import shared_oauth
from scripts.kress_oauth_broker import server

CLIENT_ID = "test-client"
HOME_ASSISTANT_CONFIG = {
    "landroid_cloud": {
        "fleet_oauth": {"broker_url": "https://broker.example/", "client_id": CLIENT_ID}
    }
}
CODE_GRANT = {
    "client_id": CLIENT_ID,
    "grant_type": "authorization_code",
    "code": "test-code",
    "redirect_uri": server.REDIRECT_URI,
    "code_verifier": "v" * 64,
}


@pytest.mark.asyncio
async def test_shared_provider_generates_a_separate_pkce_challenge_per_flow(tmp_path):
    """Home Assistant OAuth links use Kress, the fixed redirect, and fresh PKCE."""
    hass = HomeAssistant(str(tmp_path))
    config = landroid_cloud.CONFIG_SCHEMA(HOME_ASSISTANT_CONFIG)
    assert await landroid_cloud.async_setup(hass, config)

    first = await async_get_implementations(hass, "landroid_cloud")
    second = await async_get_implementations(hass, "landroid_cloud")
    implementation = first[shared_oauth.SHARED_IMPLEMENTATION]
    assert implementation.token_url == "https://broker.example/oauth/token"

    url = urlparse(await implementation.async_generate_authorize_url("first"))
    other_url = urlparse(
        await second[shared_oauth.SHARED_IMPLEMENTATION].async_generate_authorize_url(
            "second"
        )
    )
    query = parse_qs(url.query)
    assert url.netloc == "id.kress.com"
    assert url.path == "/oauth/authorize"
    assert query["client_id"] == [CLIENT_ID]
    assert query["redirect_uri"] == [server.REDIRECT_URI]
    assert query["code_challenge_method"] == ["S256"]
    assert query["code_challenge"] != parse_qs(other_url.query)["code_challenge"]
    assert "client_secret" not in query


@pytest.mark.parametrize(
    "url",
    ["http://broker.example", "https://user:pass@broker.example", "https://a/?x=1"],
)
def test_configuration_rejects_unsafe_broker_urls(url):
    """Only direct HTTPS token endpoints can receive code and refresh grants."""
    with pytest.raises(vol.Invalid):
        shared_oauth.FLEET_OAUTH_SCHEMA({"broker_url": url, "client_id": CLIENT_ID})


@pytest.mark.asyncio
async def test_home_assistant_exchanges_and_refreshes_tokens_via_the_broker(
    tmp_path, monkeypatch
):
    """Only the broker adds the secret when exchanging both Kress grants."""
    received = []

    async def kress_token(request):
        grant = dict(await request.post())
        received.append(grant)
        if grant.get("refresh_token") == "revoked":
            return web.json_response({"error": "invalid_grant"}, status=400)
        payload = {
            "access_token": "access-token",
            "expires_in": "3600",
            "extra": "discard",
        }
        if grant["grant_type"] == "authorization_code":
            payload["refresh_token"] = "refresh-token"
        return web.json_response(payload)

    upstream = web.Application()
    upstream.router.add_post("/token", kress_token)
    broker = server.create_app(CLIENT_ID, "server-only-secret")
    async with TestServer(upstream) as idp, TestClient(TestServer(broker)) as client:
        monkeypatch.setattr(server, "KRESS_TOKEN_URL", str(idp.make_url("/token")))
        monkeypatch.setattr(
            shared_oauth, "async_get_clientsession", lambda _: client.session
        )
        hass = HomeAssistant(str(tmp_path))
        oauth = shared_oauth.SharedKressOAuth(
            hass,
            shared_oauth.SHARED_IMPLEMENTATION,
            CLIENT_ID,
            "https://id.kress.com/oauth/authorize",
            str(client.make_url("/oauth/token")),
        )
        tokens = await oauth.async_resolve_external_data(
            {"code": "test-code", "state": {"redirect_uri": server.REDIRECT_URI}}
        )
        assert tokens == {
            "access_token": "access-token",
            "refresh_token": "refresh-token",
            "expires_in": 3600,
        }
        assert (await oauth.async_refresh_token(tokens))[
            "refresh_token"
        ] == "refresh-token"
        with pytest.raises(OAuth2TokenRequestReauthError):
            await oauth.async_refresh_token({**tokens, "refresh_token": "revoked"})

    assert received[0]["code_verifier"] == oauth.code_verifier
    assert received[0]["redirect_uri"] == server.REDIRECT_URI
    assert received[1]["refresh_token"] == "refresh-token"
    assert all(grant["client_secret"] == "server-only-secret" for grant in received)


@pytest.mark.parametrize(
    "override",
    [
        {"redirect_uri": "https://other.example"},
        {"code_verifier": "too-short"},
        {"client_id": "different-client"},
        {"client_secret": "unknown-secret"},
        {"grant_type": "password", "password": "unwanted"},
    ],
)
@pytest.mark.asyncio
async def test_broker_rejects_other_grants(monkeypatch, override):
    """Reject invalid requests locally without involving Kress."""
    monkeypatch.setattr(server, "KRESS_TOKEN_URL", "http://127.0.0.1:1/")
    async with TestClient(
        TestServer(server.create_app(CLIENT_ID, "fixture"))
    ) as client:
        response = await client.post("/oauth/token", data={**CODE_GRANT, **override})
        assert response.status == 400
        assert response.headers["Cache-Control"] == "no-store"
        assert await response.json() == {"error": "invalid_request"}


@pytest.mark.asyncio
async def test_broker_limits_concurrent_token_requests(monkeypatch):
    """A second request receives a retry response while the only slot is busy."""
    started = asyncio.Event()
    release = asyncio.Event()

    async def kress_token(_request):
        started.set()
        await release.wait()
        return web.json_response(
            {"access_token": "bearer", "refresh_token": "refresh", "expires_in": 60}
        )

    upstream = web.Application()
    upstream.router.add_post("/token", kress_token)
    monkeypatch.setattr(server, "MAX_CONCURRENT_REQUESTS", 1)
    async with (
        TestServer(upstream) as idp,
        TestClient(TestServer(server.create_app(CLIENT_ID, "fixture"))) as client,
    ):
        monkeypatch.setattr(server, "KRESS_TOKEN_URL", str(idp.make_url("/token")))
        first = asyncio.create_task(client.post("/oauth/token", data=CODE_GRANT))
        try:
            await asyncio.wait_for(started.wait(), timeout=2)
            second = await client.post("/oauth/token", data=CODE_GRANT)
            assert second.status == 429
            assert second.headers["Retry-After"] == "60"
        finally:
            release.set()
            assert (await first).status == 200
