"""Polling coordinator and entities for the official Kress Fleet API."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from functools import partial
import logging
from typing import Any

from aiohttp import ClientError
from homeassistant.components.device_tracker import SourceType, TrackerEntity
from homeassistant.components.lawn_mower import LawnMowerActivity, LawnMowerEntity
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
    RequestError,
    ServiceUnavailableError,
    TooManyRequestsError,
)
from pyworxcloud.kress_fleet import KressFleetAPI

from .const import CONF_FLEET_USER_ID, DOMAIN

_LOGGER = logging.getLogger(__name__)
FLEET_PLATFORMS = [Platform.LAWN_MOWER, Platform.SENSOR, Platform.DEVICE_TRACKER]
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

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        """Fetch current data or tell Home Assistant to reauthenticate."""
        try:
            async with asyncio.timeout(60):
                await self.session.async_ensure_token_valid()
                client = KressFleetAPI(
                    partial(async_oauth2_request, self.hass, self.session.token)
                )
                return await client.get_mowers(self.user_id)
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
    """Read-only mower activity reported by Kress Fleet."""

    _attr_name = None

    def __init__(self, coordinator: KressFleetCoordinator, serial_number: str) -> None:
        """Initialize the mower entity."""
        super().__init__(coordinator, serial_number, "mower")

    @property
    def activity(self) -> str | None:
        """Return the Home Assistant activity for the documented Fleet state."""
        if self.status.get("state_is_error"):
            return LawnMowerActivity.ERROR
        return FLEET_ACTIVITY.get(self.status.get("state"))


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
