"""Tests for Kress Fleet setup, migration and entities."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock
from urllib.parse import parse_qs, urlparse

import pytest
from homeassistant.components.application_credentials import ClientCredential
from homeassistant.components.lawn_mower import (
    LawnMowerActivity,
    LawnMowerEntityFeature,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from pyworxcloud.exceptions import ForbiddenError, MowerListForbiddenError
from pyworxcloud.kress_fleet import FleetCommand, FleetTaskBusy

from custom_components import landroid_cloud
from custom_components.landroid_cloud import application_credentials, config_flow
from custom_components.landroid_cloud.const import CONF_CLOUD, CONF_FLEET_USER_ID
from custom_components.landroid_cloud.fleet import (
    FleetBatteryEntity,
    FleetLocationEntity,
    FleetMowerEntity,
    FleetStopButton,
    KressFleetCoordinator,
)

from custom_components.landroid_cloud.lawn_mower import _async_fleet_start_mowing

SERIAL = "01234567890123456789"


@pytest.mark.asyncio
async def test_fleet_authorize_url_uses_pkce_and_fleet_scopes(tmp_path):
    """Use Home Assistant's callback and keep the client secret off the URL."""
    hass = HomeAssistant(str(tmp_path))
    hass.config.components.add("my")
    implementation = await application_credentials.async_get_auth_implementation(
        hass, "example", ClientCredential("client", "secret")
    )
    flow = config_flow.LandroidCloudConfigFlow()
    flow.flow_id = "fleet-flow"
    flow.flow_impl = implementation
    url = urlparse(await flow.async_generate_authorize_url())

    assert url.netloc == "id.kress.com"
    assert url.path == "/oauth/authorize"
    query = parse_qs(url.query)
    assert query["code_challenge_method"] == ["S256"]
    assert query["redirect_uri"] == ["https://my.home-assistant.io/redirect/oauth"]
    assert set(query["scope"][0].split()) == {
        "api:locations:list",
        "api:product_items:list",
        "api:product_items:view",
        "api:product_items:control",
        "api:product_items:ping",
    }
    assert "client_secret" not in query


@pytest.mark.asyncio
async def test_fleet_can_be_selected_without_a_password():
    """Fleet selection opens the OAuth consent instructions."""
    flow = config_flow.LandroidCloudConfigFlow()
    result = await flow.async_step_user({CONF_CLOUD: "kress_fleet"})
    assert result["step_id"] == "fleet_authorize"


@pytest.mark.asyncio
async def test_fleet_checks_the_oauth_account_before_saving(monkeypatch):
    """Proceed only after a mower is found for the entered Kress user ID."""
    get_mowers = AsyncMock(side_effect=[{}, {SERIAL: {}}])
    monkeypatch.setattr(
        config_flow, "KressFleetAPI", lambda _: SimpleNamespace(get_mowers=get_mowers)
    )
    flow = config_flow.LandroidCloudConfigFlow()
    flow.hass = SimpleNamespace()
    flow.context = {"source": "user"}
    flow._async_save_fleet = AsyncMock(return_value={"type": "create_entry"})

    start = await flow.async_oauth_create_entry({"token": {"access_token": "fixture"}})
    assert start["step_id"] == "fleet_account"
    first = await flow.async_step_fleet_account({CONF_FLEET_USER_ID: 123})
    assert first["errors"] == {"base": "no_mowers"}
    flow._async_save_fleet.assert_not_awaited()

    assert (await flow.async_step_fleet_account({CONF_FLEET_USER_ID: 123}))[
        "type"
    ] == "create_entry"
    flow._async_save_fleet.assert_awaited_once_with(123, {SERIAL})


@pytest.mark.asyncio
async def test_kress_mower_list_forbidden_offers_oauth(monkeypatch):
    """The consumer API 403 opens the same flow as explicit Fleet selection."""
    monkeypatch.setattr(
        config_flow, "_validate_input", AsyncMock(side_effect=MowerListForbiddenError)
    )
    flow = config_flow.LandroidCloudConfigFlow()
    flow.async_set_unique_id = AsyncMock()
    flow._abort_if_unique_id_configured = MagicMock()

    result = await flow.async_step_user(
        {
            CONF_CLOUD: "kress",
            CONF_EMAIL: "user@example.com",
            CONF_PASSWORD: "example",
        }
    )

    assert result["step_id"] == "fleet_authorize"
    flow.async_set_unique_id.assert_awaited_with(None)


@pytest.mark.asyncio
async def test_existing_kress_entry_reauths_through_fleet(monkeypatch):
    """An existing entry opens Fleet reauth after the Kress list is denied."""
    monkeypatch.setattr(
        landroid_cloud, "async_connect", AsyncMock(side_effect=MowerListForbiddenError)
    )
    monkeypatch.setattr(landroid_cloud, "WorxCloud", MagicMock())
    monkeypatch.setattr(
        landroid_cloud,
        "async_get_integration",
        AsyncMock(return_value=SimpleNamespace(version="7.2.0")),
    )
    hass = SimpleNamespace(config=SimpleNamespace(time_zone="UTC"))
    entry = SimpleNamespace(
        data={
            CONF_CLOUD: "kress",
            CONF_EMAIL: "user@example.com",
            CONF_PASSWORD: "example",
        },
        options={},
        async_start_reauth=MagicMock(),
    )

    with pytest.raises(ConfigEntryAuthFailed):
        await landroid_cloud.async_setup_entry(hass, entry)
    entry.async_start_reauth.assert_called_once_with(
        hass, data={CONF_CLOUD: "kress_fleet"}
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("serials", [{SERIAL}, {"unrelated"}])
async def test_fleet_migration_reuses_entry_only_for_matching_mowers(
    monkeypatch, serials
):
    """Reject a different mower account and replace a matched entry's password."""
    flow = config_flow.LandroidCloudConfigFlow()
    flow.context = {"source": SOURCE_REAUTH}
    flow.hass = SimpleNamespace(
        config_entries=SimpleNamespace(async_entries=lambda _: [])
    )
    entry = SimpleNamespace(entry_id="legacy", data={CONF_PASSWORD: "old-password"})
    flow._get_reauth_entry = MagicMock(return_value=entry)
    flow.async_update_reload_and_abort = MagicMock(return_value={"type": "migrated"})
    flow._fleet_data = {CONF_CLOUD: "kress_fleet", "token": {"access_token": "fixture"}}
    monkeypatch.setattr(config_flow.dr, "async_get", MagicMock())
    monkeypatch.setattr(
        config_flow.dr,
        "async_entries_for_config_entry",
        MagicMock(
            return_value=[SimpleNamespace(identifiers={("landroid_cloud", SERIAL)})]
        ),
    )

    result = await flow._async_save_fleet(123, serials)

    if SERIAL in serials:
        assert result["type"] == "migrated"
        args = flow.async_update_reload_and_abort.call_args
        assert args.args == (entry,)
        assert args.kwargs["data"][CONF_FLEET_USER_ID] == 123
        assert CONF_PASSWORD not in args.kwargs["data"]
    else:
        assert result["reason"] == "wrong_account"
        flow.async_update_reload_and_abort.assert_not_called()


def test_fleet_entities_reuse_legacy_ids_and_expose_supported_controls():
    """Expose start and dock using the existing mower entity ID."""
    coordinator = SimpleNamespace(
        last_update_success=True,
        data={
            SERIAL: {
                "product_item": {
                    "product": {"code": "KR233E"},
                    "preferences": {"name": "Mower"},
                    "firmware_version": "3.38.0",
                },
                "status": {
                    "state": "home",
                    "battery": {"charge_level": 75},
                    "position": {"latitude": 56.0, "longitude": 10.0},
                },
            },
        },
    )
    mower = FleetMowerEntity(coordinator, SERIAL)
    battery = FleetBatteryEntity(coordinator, SERIAL)
    location = FleetLocationEntity(coordinator, SERIAL)

    assert mower.unique_id == f"{SERIAL}_mower"
    assert mower.activity == LawnMowerActivity.DOCKED
    assert mower.supported_features == (
        LawnMowerEntityFeature.START_MOWING | LawnMowerEntityFeature.DOCK
    )
    assert mower.device_info["identifiers"] == {("landroid_cloud", SERIAL)}
    assert battery.unique_id == f"{SERIAL}_battery"
    assert battery.native_value == 75
    assert location.unique_id == f"{SERIAL}_location"
    assert location.available and (location.latitude, location.longitude) == (
        56.0,
        10.0,
    )
    coordinator.data.clear()
    assert not mower.available and not battery.available and not location.available


@pytest.mark.asyncio
async def test_fleet_entities_send_supported_commands_and_options():
    """Native actions, the stop button and the Fleet service use the same client."""
    send = AsyncMock()
    coordinator = SimpleNamespace(async_send_command=send)
    mower = FleetMowerEntity(coordinator, SERIAL)
    stop = FleetStopButton(coordinator, SERIAL)
    await mower.async_start_mowing()
    await mower.async_dock()
    await stop.async_press()
    await _async_fleet_start_mowing(
        mower, SimpleNamespace(data={"border": True, "zones": [1, 8]})
    )
    assert send.await_args_list == [
        ((SERIAL, FleetCommand.START), {}),
        ((SERIAL, FleetCommand.HOME), {}),
        ((SERIAL, FleetCommand.STOP), {}),
        ((SERIAL, FleetCommand.START), {"border": True, "zones": [1, 8]}),
    ]
    with pytest.raises(ServiceValidationError):
        await _async_fleet_start_mowing(object(), SimpleNamespace(data={}))


@pytest.mark.parametrize(
    ("error", "translation_key", "reauth"),
    [
        (None, None, False),
        (ForbiddenError, "fleet_command_auth", True),
        (FleetTaskBusy, "fleet_command_busy", False),
        (TimeoutError, "fleet_command_unconfirmed", False),
    ],
)
@pytest.mark.asyncio
async def test_fleet_command_refreshes_only_on_success(error, translation_key, reauth):
    """Refresh after success and surface command errors without resubmitting."""
    coordinator = SimpleNamespace(
        data={SERIAL: {"product_item": {"uuid": "fixture-product"}}},
        command_timeout=30.0,
        session=SimpleNamespace(async_ensure_token_valid=AsyncMock(), token={}),
        client=SimpleNamespace(execute_command=AsyncMock(side_effect=error)),
        async_request_refresh=AsyncMock(),
        config_entry=SimpleNamespace(async_start_reauth=MagicMock()),
        hass=object(),
    )
    if error is None:
        await KressFleetCoordinator.async_send_command(
            coordinator, SERIAL, FleetCommand.HOME
        )
        coordinator.async_request_refresh.assert_awaited_once()
    else:
        with pytest.raises(HomeAssistantError) as raised:
            await KressFleetCoordinator.async_send_command(
                coordinator, SERIAL, FleetCommand.HOME
            )
        assert raised.value.translation_key == translation_key
        coordinator.async_request_refresh.assert_not_awaited()
    coordinator.client.execute_command.assert_awaited_once_with(
        "fixture-product", FleetCommand.HOME, border=None, zones=None, timeout=30.0
    )
    assert coordinator.config_entry.async_start_reauth.call_count == int(reauth)
