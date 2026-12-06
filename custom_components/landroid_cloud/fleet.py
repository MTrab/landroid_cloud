"""Polling coordinator and entities for the official Kress Fleet API."""

from __future__ import annotations

import asyncio
from datetime import timedelta
import logging
from typing import Any

from aiohttp import ClientError
from homeassistant.components.button import ButtonEntity
from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.components.lawn_mower import (
    LawnMowerActivity,
    LawnMowerEntity,
    LawnMowerEntityFeature,
)
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import ATTR_BATTERY_CHARGING, PERCENTAGE, Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    OAuth2TokenRequestReauthError,
)
from homeassistant.helpers.config_entry_oauth2_flow import (
    ImplementationUnavailableError,
    OAuth2Session,
    async_get_implementations,
    async_oauth2_request,
)
from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
    UpdateFailed,
)
from pyworxcloud.exceptions import (
    APIError,
    APIException,
    AuthorizationError,
    ForbiddenError,
    InternalServerError,
    NoConnectionError,
    NotFoundError,
    OfflineError,
    RequestError,
    ServiceUnavailableError,
    TooManyRequestsError,
)
from pyworxcloud.kress_fleet import (
    CONTROL_SCOPES,
    FleetCommand,
    FleetTaskBusy,
    FleetTaskFailed,
    KressFleetAPI,
)

from .const import (
    CONF_COMMAND_TIMEOUT,
    CONF_FLEET_USER_ID,
    DEFAULT_COMMAND_TIMEOUT,
    DOMAIN,
)

_LOGGER = logging.getLogger(__name__)
FLEET_PLATFORMS = [
    Platform.LAWN_MOWER,
    Platform.SENSOR,
    Platform.DEVICE_TRACKER,
    Platform.BUTTON,
]
FLEET_REQUEST_ERRORS = (
    APIError,
    APIException,
    ForbiddenError,
    InternalServerError,
    NoConnectionError,
    NotFoundError,
    RequestError,
    ServiceUnavailableError,
    TimeoutError,
    TooManyRequestsError,
)
BATTERY_DESCRIPTION = SensorEntityDescription(
    key="battery",
    translation_key="battery",
    device_class=SensorDeviceClass.BATTERY,
    state_class=SensorStateClass.MEASUREMENT,
    native_unit_of_measurement=PERCENTAGE,
)

FLEET_ACTIVITY = {
    "charging": LawnMowerActivity.DOCKED,
    "home": LawnMowerActivity.DOCKED,
    "going_home": LawnMowerActivity.RETURNING,
    "idle": "idle",
    "manual_stop": LawnMowerActivity.PAUSED,
    "mowing": LawnMowerActivity.MOWING,
    "mowing_border": "edgecut",
    "pause": LawnMowerActivity.PAUSED,
    "rain_delay": "rain_delayed",
    "starting": "starting",
    "zone_search": "zoning",
}


class KressFleetCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    """Fetch the last reported state of each mower."""

    def __init__(
        self, hass: HomeAssistant, entry: ConfigEntry, session: OAuth2Session
    ) -> None:
        """Initialize a coordinator for one Kress user."""
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name="Kress Fleet",
            update_interval=timedelta(minutes=2),
        )
        self.session = session
        self.user_id = entry.data[CONF_FLEET_USER_ID]
        self.client = KressFleetAPI(self._async_request)
        self.command_timeout = entry.options.get(
            CONF_COMMAND_TIMEOUT, DEFAULT_COMMAND_TIMEOUT
        )

    async def _async_request(self, method: str, url: str, **kwargs: Any) -> Any:
        """Use the current access token for discovery and commands."""
        return await async_oauth2_request(
            self.hass, self.session.token, method, url, **kwargs
        )

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        """Fetch current data or tell Home Assistant to reauthenticate."""
        try:
            async with asyncio.timeout(60):
                await self.session.async_ensure_token_valid()
                return await self.client.get_mowers(self.user_id)
        except (
            AuthorizationError,
            ForbiddenError,
            OAuth2TokenRequestReauthError,
        ) as err:
            raise ConfigEntryAuthFailed("Kress Fleet authorization failed") from err
        except ConfigEntryAuthFailed:
            raise
        except (*FLEET_REQUEST_ERRORS, ClientError) as err:
            raise UpdateFailed("Kress Fleet update failed") from err

    async def async_send_command(
        self,
        serial_number: str,
        command: FleetCommand,
        *,
        border: bool | None = None,
        zones: list[int] | None = None,
    ) -> None:
        """Execute a Fleet task and refresh mower data after confirmation."""
        product = ((self.data or {}).get(serial_number) or {}).get("product_item") or {}
        product_id = product.get("uuid")
        if not isinstance(product_id, str):
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fleet_mower_unavailable"
            )
        try:
            async with asyncio.timeout(self.command_timeout):
                await self.session.async_ensure_token_valid()
                await self.client.execute_command(
                    product_id,
                    command,
                    border=border,
                    zones=zones,
                    timeout=self.command_timeout,
                )
        except (
            AuthorizationError,
            ConfigEntryAuthFailed,
            OAuth2TokenRequestReauthError,
        ) as err:
            self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fleet_command_auth"
            ) from err
        except ForbiddenError as err:
            scope = self.session.token.get("scope")
            if not isinstance(scope, str) or not set(CONTROL_SCOPES).issubset(
                scope.split()
            ):
                self.config_entry.async_start_reauth(self.hass)
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fleet_command_auth"
            ) from err
        except FleetTaskBusy as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fleet_command_busy"
            ) from err
        except OfflineError as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fleet_mower_offline"
            ) from err
        except FleetTaskFailed as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fleet_command_failed"
            ) from err
        except (*FLEET_REQUEST_ERRORS, ClientError, ValueError) as err:
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="fleet_command_unconfirmed"
            ) from err
        await self.async_request_refresh()


async def async_setup_fleet(
    hass: HomeAssistant, entry: ConfigEntry
) -> KressFleetCoordinator:
    """Set up polling with the entry's Home Assistant OAuth session."""
    try:
        implementations = await async_get_implementations(hass, DOMAIN)
    except ImplementationUnavailableError as err:
        raise ConfigEntryNotReady("Kress Fleet OAuth is unavailable") from err
    implementation = implementations.get(entry.data["auth_implementation"])
    if implementation is None:
        raise ConfigEntryAuthFailed("Kress Fleet credentials were removed")

    session = OAuth2Session(hass, entry, implementation)
    coordinator = KressFleetCoordinator(hass, entry, session)
    await coordinator.async_config_entry_first_refresh()
    return coordinator


class FleetEntity(CoordinatorEntity[KressFleetCoordinator]):
    """Common identity for Kress Fleet entities."""

    _attr_has_entity_name = True

    def __init__(
        self, coordinator: KressFleetCoordinator, serial_number: str, key: str
    ) -> None:
        """Keep entity identifiers consistent with the legacy integration."""
        super().__init__(coordinator)
        self.serial_number = serial_number
        self._attr_unique_id = f"{serial_number}_{key}"

    @property
    def available(self) -> bool:
        """Return whether the mower is still visible to the Fleet API."""
        return super().available and self.serial_number in self.coordinator.data

    @property
    def detail(self) -> dict[str, Any]:
        """Get the API response for this mower."""
        return self.coordinator.data.get(self.serial_number, {})

    @property
    def status(self) -> dict[str, Any]:
        """Get the mower's last reported status."""
        return self.detail.get("status") or {}

    @property
    def device_info(self) -> DeviceInfo:
        """Return identifiers and product metadata reported by Kress."""
        product = self.detail.get("product_item") or {}
        model = (product.get("product") or {}).get("code")
        info = DeviceInfo(
            identifiers={(DOMAIN, self.serial_number)},
            serial_number=self.serial_number,
            manufacturer="Kress",
            model=model,
            name=(product.get("preferences") or {}).get("name") or model,
            sw_version=product.get("firmware_version"),
        )
        if mac := product.get("mac_address"):
            info["connections"] = {(CONNECTION_NETWORK_MAC, mac)}
        return info


class FleetMowerEntity(FleetEntity, LawnMowerEntity):
    """Mower activity and controls for Kress Fleet."""

    _attr_name = None
    _attr_supported_features = (
        LawnMowerEntityFeature.START_MOWING | LawnMowerEntityFeature.DOCK
    )

    def __init__(self, coordinator: KressFleetCoordinator, serial_number: str) -> None:
        """Initialize the mower entity."""
        super().__init__(coordinator, serial_number, "mower")

    @property
    def activity(self) -> str | None:
        """Return the Home Assistant activity for the documented Fleet state."""
        if self.status.get("state_is_error"):
            return LawnMowerActivity.ERROR
        return FLEET_ACTIVITY.get(self.status.get("state"))

    async def async_start_mowing(self) -> None:
        """Start mowing with the mower's default options."""
        await self.coordinator.async_send_command(
            self.serial_number, FleetCommand.START
        )

    async def async_dock(self) -> None:
        """Send the mower to its charging station."""
        await self.coordinator.async_send_command(self.serial_number, FleetCommand.HOME)


class FleetStopButton(FleetEntity, ButtonEntity):
    """Stop a Kress Fleet mower."""

    _attr_translation_key = "fleet_stop"
    _attr_icon = "mdi:stop"

    def __init__(self, coordinator: KressFleetCoordinator, serial_number: str) -> None:
        """Initialize the stop button."""
        super().__init__(coordinator, serial_number, "fleet_stop")

    async def async_press(self) -> None:
        """Send the documented stop command."""
        await self.coordinator.async_send_command(self.serial_number, FleetCommand.STOP)


class FleetBatteryEntity(FleetEntity, SensorEntity):
    """Battery charge percentage for a Kress Fleet mower."""

    entity_description = BATTERY_DESCRIPTION

    def __init__(self, coordinator: KressFleetCoordinator, serial_number: str) -> None:
        """Initialize the battery entity."""
        super().__init__(coordinator, serial_number, self.entity_description.key)

    @property
    def native_value(self) -> int | None:
        """Return the last reported charge level."""
        return (self.status.get("battery") or {}).get("charge_level")

    @property
    def extra_state_attributes(self) -> dict[str, bool] | None:
        """Preserve the battery charging attribute where the state is known."""
        charging = (self.status.get("battery") or {}).get("charging_status")
        if charging in {"ok", "charging"}:
            return {ATTR_BATTERY_CHARGING: charging == "charging"}
        return None


class FleetLocationEntity(FleetEntity, TrackerEntity):
    """Last position reported by a Kress Fleet mower."""

    _attr_name = "Location"
    _attr_source_type = SourceType.GPS
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator: KressFleetCoordinator, serial_number: str) -> None:
        """Initialize the GPS tracker."""
        super().__init__(coordinator, serial_number, "location")

    @property
    def latitude(self) -> float | None:
        """Return latitude if reported."""
        return (self.status.get("position") or {}).get("latitude")

    @property
    def longitude(self) -> float | None:
        """Return longitude if reported."""
        return (self.status.get("position") or {}).get("longitude")

    @property
    def available(self) -> bool:
        """Return whether current coordinates are known."""
        return (
            super().available
            and self.latitude is not None
            and self.longitude is not None
        )
