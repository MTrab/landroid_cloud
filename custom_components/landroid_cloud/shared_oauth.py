"""Optional server-backed OAuth client for Kress Fleet."""

from __future__ import annotations

import voluptuous as vol
from aiohttp import ClientTimeout
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import (
    OAuth2TokenRequestError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.config_entry_oauth2_flow import (
    MY_AUTH_CALLBACK_PATH,
    LocalOAuth2ImplementationWithPkce,
    async_add_implementation_provider,
)
from yarl import URL

from .const import DOMAIN

CONF_FLEET_OAUTH = "fleet_oauth"
CONF_BROKER_URL = "broker_url"
CONF_CLIENT_ID = "client_id"
SHARED_IMPLEMENTATION = "landroid_cloud_kress_fleet_shared"


def _broker_url(value: str) -> str:
    """Validate the configured HTTPS server address."""
    url = URL(value)
    if url.scheme != "https" or not url.host or url.user or url.query or url.fragment:
        raise vol.Invalid(
            "Use an HTTPS broker URL without credentials, query or fragment"
        )
    return str(url).rstrip("/")


FLEET_OAUTH_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_BROKER_URL): vol.All(cv.string, _broker_url),
        vol.Required(CONF_CLIENT_ID): vol.All(cv.string, vol.Length(min=1)),
    }
)


class SharedKressOAuth(LocalOAuth2ImplementationWithPkce):
    """Use Kress for consent and the configured server for token requests."""

    @property
    def name(self) -> str:
        """Show the shared client separately from application credentials."""
        return "Kress Fleet"

    @property
    def redirect_uri(self) -> str:
        """Use the exact redirect URI registered for the shared client."""
        return MY_AUTH_CALLBACK_PATH

    async def _token_request(self, data: dict) -> dict:
        """Send only the public client ID and this flow's grant to the server."""
        session = async_get_clientsession(self.hass)
        async with session.post(
            self.token_url,
            data={**data, "client_id": self.client_id},
            timeout=ClientTimeout(total=15),
            allow_redirects=False,
        ) as response:
            error_type = OAuth2TokenRequestError
            if response.status in (200, 400):
                try:
                    result = await response.json()
                except ValueError:
                    result = None
                if isinstance(result, dict):
                    if (
                        response.status == 200
                        and isinstance(result.get("access_token"), str)
                        and result["access_token"]
                        and isinstance(result.get("expires_in"), int)
                        and result["expires_in"] > 0
                        and (
                            data["grant_type"] == "refresh_token"
                            or isinstance(result.get("refresh_token"), str)
                            and result["refresh_token"]
                        )
                    ):
                        return result
                    if (
                        response.status == 400
                        and result.get("error") == "invalid_grant"
                    ):
                        error_type = OAuth2TokenRequestReauthError

            raise error_type(
                request_info=response.request_info,
                status=response.status,
                domain=DOMAIN,
            )


@callback
def async_register_shared_oauth(hass: HomeAssistant, config: dict[str, str]) -> None:
    """Register a provider that creates a fresh PKCE verifier per flow."""

    async def provide(
        hass: HomeAssistant, domain: str
    ) -> list[LocalOAuth2ImplementationWithPkce]:
        if domain != DOMAIN:
            return []
        return [
            SharedKressOAuth(
                hass,
                SHARED_IMPLEMENTATION,
                config[CONF_CLIENT_ID],
                "https://id.kress.com/oauth/authorize",
                f"{config[CONF_BROKER_URL]}/oauth/token",
            )
        ]

    async_add_implementation_provider(hass, SHARED_IMPLEMENTATION, provide)
