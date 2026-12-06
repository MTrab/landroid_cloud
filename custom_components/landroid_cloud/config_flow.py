"""Config flow for Landroid Cloud."""

from __future__ import annotations

import asyncio
from functools import partial
import logging
from typing import Any

import voluptuous as vol
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.config_entry_oauth2_flow import (
    AbstractOAuth2FlowHandler,
    async_oauth2_request,
)
from homeassistant.helpers.selector import SelectSelector, SelectSelectorConfig
from pyworxcloud import WorxCloud
from pyworxcloud.exceptions import (
    APIException,
    AuthorizationError,
    ForbiddenError,
    InternalServerError,
    MowerListForbiddenError,
    NoConnectionError,
    NotFoundError,
    RequestError,
    ServiceUnavailableError,
    TooManyRequestsError,
)
from pyworxcloud.kress_fleet import CONTROL_SCOPES, KressFleetAPI, READ_SCOPES

from .cloud import async_connect
from .const import (
    CloudProvider,
    CONF_CLOUD,
    CONF_FLEET_USER_ID,
    DEFAULT_CLOUD,
    DOMAIN,
)
from .fleet import FLEET_REQUEST_ERRORS

_LOGGER = logging.getLogger(__name__)

STEP_USER_DATA_SCHEMA = vol.Schema(
    {
        vol.Optional(CONF_EMAIL): str,
        vol.Optional(CONF_PASSWORD): str,
        vol.Required(CONF_CLOUD, default=DEFAULT_CLOUD): SelectSelector(
            SelectSelectorConfig(
                options=[provider.value for provider in CloudProvider],
                translation_key="cloud",
            )
        ),
    }
)


def _target_unique_id(email: str, cloud: str) -> str:
    """Return the canonical config entry unique id."""
    return f"{email.lower()}::{cloud}"


def _unique_id_conflicts(hass, config_entry, unique_id: str) -> bool:
    """Return whether another config entry already uses the target unique id."""
    for other_entry in hass.config_entries.async_entries(DOMAIN):
        if (
            other_entry.entry_id != config_entry.entry_id
            and other_entry.unique_id == unique_id
        ):
            return True

    return False


async def _validate_input(user_input: dict[str, Any]) -> dict[str, Any]:
    """Validate the user input allows us to connect."""
    cloud = WorxCloud(
        user_input[CONF_EMAIL],
        user_input[CONF_PASSWORD],
        user_input[CONF_CLOUD],
    )

    if not await async_connect(cloud):
        return {"title": user_input[CONF_EMAIL], "device_count": 0}

    try:
        return {
            "title": f"{user_input[CONF_EMAIL]} ({user_input[CONF_CLOUD]})",
            "device_count": len(cloud.devices),
        }
    finally:
        await cloud.disconnect()


class LandroidCloudConfigFlow(AbstractOAuth2FlowHandler, domain=DOMAIN):
    """Handle a config flow for Landroid Cloud."""

    DOMAIN = DOMAIN
    VERSION = 2

    @property
    def logger(self) -> logging.Logger:
        """Return the logger used by the OAuth flow."""
        return _LOGGER

    @property
    def extra_authorize_data(self) -> dict[str, str]:
        """Request the scopes required by Fleet polling and control tasks."""
        return {"scope": " ".join((*READ_SCOPES, *CONTROL_SCOPES))}

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Handle the initial step."""
        errors: dict[str, str] = {}

        if (
            user_input is not None
            and user_input[CONF_CLOUD] == CloudProvider.KRESS_FLEET
        ):
            return await self.async_step_fleet_authorize()

        if user_input is not None and not (
            user_input.get(CONF_EMAIL) and user_input.get(CONF_PASSWORD)
        ):
            errors["base"] = "invalid_auth"
        elif user_input is not None:
            unique_id = _target_unique_id(
                user_input[CONF_EMAIL], user_input[CONF_CLOUD]
            )
            await self.async_set_unique_id(unique_id)
            self._abort_if_unique_id_configured()

            try:
                info = await _validate_input(user_input)
            except MowerListForbiddenError:
                await self.async_set_unique_id(None)
                return await self.async_step_fleet_authorize()
            except AuthorizationError:
                errors["base"] = "invalid_auth"
            except TooManyRequestsError:
                errors["base"] = "too_many_requests"
            except (
                NoConnectionError,
                ServiceUnavailableError,
            ):
                errors["base"] = "cannot_connect"
            except (
                RequestError,
                ForbiddenError,
                NotFoundError,
                InternalServerError,
            ):
                errors["base"] = "api_error"
            except APIException:
                errors["base"] = "unknown"
            except TimeoutError:
                errors["base"] = "timeout"
            else:
                return self.async_create_entry(title=info["title"], data=user_input)

        return self.async_show_form(
            step_id="user", data_schema=STEP_USER_DATA_SCHEMA, errors=errors
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Recover an existing entry using the appropriate login flow."""
        if entry_data.get(CONF_CLOUD) == CloudProvider.KRESS_FLEET:
            return await self.async_step_fleet_authorize()
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Renew the password for the existing legacy account."""
        errors: dict[str, str] = {}
        entry = self._get_reauth_entry()
        if user_input is not None:
            data = {**entry.data, **user_input}
            data.setdefault(CONF_CLOUD, DEFAULT_CLOUD)
            try:
                await _validate_input(data)
            except MowerListForbiddenError:
                return await self.async_step_fleet_authorize()
            except AuthorizationError:
                errors["base"] = "invalid_auth"
            except FLEET_REQUEST_ERRORS:
                errors["base"] = "cannot_connect"
            else:
                return self.async_update_reload_and_abort(entry, data=data)
        return self.async_show_form(
            step_id="reauth_confirm",
            data_schema=vol.Schema({vol.Required(CONF_PASSWORD): str}),
            errors=errors,
        )

    async def async_step_fleet_authorize(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Explain the Fleet login before opening the Kress consent screen."""
        if user_input is None:
            return self.async_show_form(
                step_id="fleet_authorize", data_schema=vol.Schema({})
            )
        return await self.async_step_pick_implementation()

    async def async_oauth_create_entry(self, data: dict[str, Any]) -> ConfigFlowResult:
        """Validate the OAuth account before creating or replacing an entry."""
        self._fleet_data = {**data, CONF_CLOUD: CloudProvider.KRESS_FLEET}
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if CONF_FLEET_USER_ID in entry.data:
                return await self.async_step_fleet_account(
                    {CONF_FLEET_USER_ID: entry.data[CONF_FLEET_USER_ID]}
                )
        return await self.async_step_fleet_account()

    async def async_step_fleet_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Verify the numeric user ID against the authorized Kress account."""
        errors: dict[str, str] = {}
        if user_input is not None:
            user_id = user_input[CONF_FLEET_USER_ID]
            client = KressFleetAPI(
                partial(async_oauth2_request, self.hass, self._fleet_data["token"])
            )
            try:
                async with asyncio.timeout(60):
                    mowers = await client.get_mowers(user_id)
            except (AuthorizationError, ForbiddenError):
                errors["base"] = "fleet_access_denied"
            except FLEET_REQUEST_ERRORS:
                errors["base"] = "cannot_connect"
            else:
                if mowers or self.source == SOURCE_REAUTH:
                    return await self._async_save_fleet(user_id, set(mowers))
                errors["base"] = "no_mowers"

        return self.async_show_form(
            step_id="fleet_account",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_FLEET_USER_ID): vol.All(
                        vol.Coerce(int), vol.Range(min=1)
                    )
                }
            ),
            errors=errors,
        )

    async def _async_save_fleet(
        self, user_id: int, serials: set[str]
    ) -> ConfigFlowResult:
        """Save Fleet credentials while keeping a migrated config entry."""
        data = {**self._fleet_data, CONF_FLEET_USER_ID: user_id}
        unique_id = f"{CloudProvider.KRESS_FLEET}::{user_id}"
        title = f"Kress Fleet ({user_id})"
        if self.source == SOURCE_REAUTH:
            entry = self._get_reauth_entry()
            if entry.data.get(CONF_FLEET_USER_ID, user_id) != user_id:
                return self.async_abort(reason="wrong_account")
            if CONF_FLEET_USER_ID not in entry.data:
                registry = dr.async_get(self.hass)
                known_serials = {
                    serial
                    for device in dr.async_entries_for_config_entry(
                        registry, entry.entry_id
                    )
                    for domain, serial in device.identifiers
                    if domain == DOMAIN
                }
                if known_serials and known_serials.isdisjoint(serials):
                    return self.async_abort(reason="wrong_account")
            if _unique_id_conflicts(self.hass, entry, unique_id):
                return self.async_abort(reason="already_exists")
            return self.async_update_reload_and_abort(
                entry, unique_id=unique_id, title=title, data=data
            )
        await self.async_set_unique_id(unique_id)
        self._abort_if_unique_id_configured()
        return self.async_create_entry(title=title, data=data)

    @classmethod
    def async_supports_options_flow(cls, config_entry: ConfigEntry) -> bool:
        """Keep legacy account options available for password-based entries."""
        return config_entry.data.get(CONF_CLOUD) != CloudProvider.KRESS_FLEET

    @staticmethod
    def async_get_options_flow(config_entry):
        """Get the options flow for this handler."""
        return LandroidCloudOptionsFlow(config_entry)


class LandroidCloudOptionsFlow(OptionsFlow):
    """Handle Landroid Cloud options."""

    def __init__(self, config_entry) -> None:
        """Initialize options flow."""
        self._config_entry = config_entry

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Manage options."""
        errors: dict[str, str] = {}

        if user_input is not None:
            updated_data = {
                **self._config_entry.data,
                CONF_EMAIL: user_input[CONF_EMAIL],
                CONF_PASSWORD: user_input[CONF_PASSWORD],
            }
            cloud = updated_data.get(CONF_CLOUD, DEFAULT_CLOUD)
            updated_data[CONF_CLOUD] = cloud
            unique_id = _target_unique_id(user_input[CONF_EMAIL], cloud)

            if _unique_id_conflicts(self.hass, self._config_entry, unique_id):
                errors["base"] = "already_exists"
            else:
                try:
                    info = await _validate_input(updated_data)
                except AuthorizationError:
                    errors["base"] = "invalid_auth"
                except TooManyRequestsError:
                    errors["base"] = "too_many_requests"
                except (
                    NoConnectionError,
                    ServiceUnavailableError,
                ):
                    errors["base"] = "cannot_connect"
                except (
                    RequestError,
                    ForbiddenError,
                    NotFoundError,
                    InternalServerError,
                ):
                    errors["base"] = "api_error"
                except APIException:
                    errors["base"] = "unknown"
                except TimeoutError:
                    errors["base"] = "timeout"
                else:
                    self.hass.config_entries.async_update_entry(
                        self._config_entry,
                        data=updated_data,
                        title=info["title"],
                        unique_id=unique_id,
                    )
                    return self.async_create_entry(title="", data={})

        current_email = self._config_entry.data[CONF_EMAIL]

        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_EMAIL, default=current_email): str,
                    vol.Required(CONF_PASSWORD): str,
                }
            ),
            errors=errors,
        )
