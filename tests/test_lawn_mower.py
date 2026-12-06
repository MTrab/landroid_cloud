"""Tests for mower activity mapping."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

from homeassistant.components.lawn_mower import (
    LawnMowerActivity,
    LawnMowerEntityFeature,
)
from homeassistant.exceptions import HomeAssistantError
import pytest
from pyworxcloud import ScheduleEntry, ScheduleModel
from pyworxcloud.exceptions import NoOneTimeScheduleError
import voluptuous as vol

from custom_components.landroid_cloud.const import (
    MOWER_STATE_EDGECUT,
    MOWER_STATE_ESCAPED_DIGITAL_FENCE,
    MOWER_STATE_IDLE,
    MOWER_STATE_RAIN_DELAY,
    MOWER_STATE_SEARCHING_ZONE,
    MOWER_STATE_STARTING,
    MOWER_STATE_ZONING,
)
from custom_components.landroid_cloud.lawn_mower import (
    LandroidCloudMowerEntity,
    STATUS_ACTIVITY_MAP,
    SERVICE_ADD_SCHEDULE,
    SERVICE_ADD_EXCLUSION_SCHEDULE,
    SERVICE_CLEAR_NUTRITION,
    SERVICE_DELETE_SCHEDULE,
    SERVICE_DELETE_EXCLUSION_SCHEDULE,
    SERVICE_EDIT_SCHEDULE,
    SERVICE_EDIT_EXCLUSION_SCHEDULE,
    SERVICE_OTS,
    SERVICE_SET_BORDER_CUT_SETTINGS,
    SERVICE_SET_EXCLUSION_DAY,
    SERVICE_SET_NUTRITION,
    async_setup_entry,
)


def test_start_sequence_states_map_to_starting() -> None:
    """Start-sequence related status codes should map to the restored starting state."""
    assert STATUS_ACTIVITY_MAP[2] == MOWER_STATE_STARTING
    assert STATUS_ACTIVITY_MAP[3] == MOWER_STATE_STARTING
    assert STATUS_ACTIVITY_MAP[33] == MOWER_STATE_STARTING


def test_restored_legacy_states_are_exposed() -> None:
    """Legacy mower states should map to dedicated mower activities again."""
    assert STATUS_ACTIVITY_MAP[0] == MOWER_STATE_IDLE
    assert STATUS_ACTIVITY_MAP[13] == MOWER_STATE_ESCAPED_DIGITAL_FENCE
    assert STATUS_ACTIVITY_MAP[31] == MOWER_STATE_ZONING
    assert STATUS_ACTIVITY_MAP[32] == MOWER_STATE_EDGECUT
    assert STATUS_ACTIVITY_MAP[103] == MOWER_STATE_SEARCHING_ZONE


def test_unknown_state_defaults_to_error() -> None:
    """Unknown status ids should not map to non-standard activities."""
    assert (
        STATUS_ACTIVITY_MAP.get(999, LawnMowerActivity.ERROR) is LawnMowerActivity.ERROR
    )


def test_rain_delay_activity_overrides_docked_when_remaining_minutes_exist() -> None:
    """Rain delay should win over docked when a countdown is still active."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        data={
            "serial": SimpleNamespace(
                raindelay_active=False,
                rainsensor={"remaining": 16},
                status=SimpleNamespace(id=1),
            )
        }
    )

    assert entity.activity == MOWER_STATE_RAIN_DELAY


def test_mower_restores_legacy_location_attributes() -> None:
    """The mower entity should keep latitude/longitude for compatibility."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        data={
            "serial": SimpleNamespace(
                gps={"latitude": 51.815106289, "longitude": 5.855785009666666}
            )
        }
    )

    assert entity.extra_state_attributes == {
        "latitude": 51.815106289,
        "longitude": 5.855785009666666,
    }


@pytest.mark.asyncio
async def test_ots_service_calls_cloud_ots() -> None:
    """OTS service should call the cloud command with legacy arguments."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        cloud=SimpleNamespace(ots=AsyncMock()),
        data={"serial": SimpleNamespace(serial_number="serial")},
    )

    await entity._async_service_ots(boundary=True, runtime=45)

    entity.coordinator.cloud.ots.assert_awaited_once_with("serial", True, 45)


@pytest.mark.asyncio
async def test_set_border_cut_settings_service_prefers_combined_cloud_helper() -> None:
    """Border-cut settings service should send both values in one cloud command."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        cloud=SimpleNamespace(
            set_border_cut_settings=AsyncMock(),
            set_cut_over_border=AsyncMock(),
            set_border_distance=AsyncMock(),
        ),
        data={"serial": SimpleNamespace(serial_number="serial")},
    )

    await entity._async_service_set_border_cut_settings(
        cut_over_border=False,
        border_distance_cm=15,
    )

    entity.coordinator.cloud.set_border_cut_settings.assert_awaited_once_with(
        "serial",
        cut_over_border=False,
        border_distance=150,
    )
    entity.coordinator.cloud.set_cut_over_border.assert_not_awaited()
    entity.coordinator.cloud.set_border_distance.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_border_cut_settings_service_supports_private_beta_helper() -> None:
    """Border-cut settings service should support the beta combined helper."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        cloud=SimpleNamespace(_set_border_cut_settings=AsyncMock()),
        data={"serial": SimpleNamespace(serial_number="serial")},
    )

    await entity._async_service_set_border_cut_settings(
        cut_over_border=False,
        border_distance_cm=15,
    )

    entity.coordinator.cloud._set_border_cut_settings.assert_awaited_once_with(
        "serial",
        cut_over_border=False,
        border_distance=150,
    )


@pytest.mark.asyncio
async def test_set_border_cut_settings_service_falls_back_to_separate_helpers() -> None:
    """Border-cut settings service should support older separate cloud helpers."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        cloud=SimpleNamespace(
            set_cut_over_border=AsyncMock(),
            set_border_distance=AsyncMock(),
        ),
        data={"serial": SimpleNamespace(serial_number="serial")},
    )

    await entity._async_service_set_border_cut_settings(
        cut_over_border=False,
        border_distance_cm=15,
    )

    entity.coordinator.cloud.set_cut_over_border.assert_awaited_once_with(
        "serial",
        False,
    )
    entity.coordinator.cloud.set_border_distance.assert_awaited_once_with(
        "serial",
        150,
    )


@pytest.mark.asyncio
async def test_set_border_cut_settings_service_raises_clear_error_when_unsupported() -> (
    None
):
    """Border-cut settings service should hide pyworxcloud unsupported errors."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        cloud=SimpleNamespace(
            set_cut_over_border=AsyncMock(
                side_effect=ValueError(
                    "Border-cut settings are only supported for protocol 1 devices"
                )
            ),
            set_border_distance=AsyncMock(),
        ),
        data={"serial": SimpleNamespace(serial_number="serial")},
    )

    with pytest.raises(
        HomeAssistantError,
        match="Your mower doesn't support this function",
    ):
        await entity._async_service_set_border_cut_settings(
            cut_over_border=False,
            border_distance_cm=15,
        )

    entity.coordinator.cloud.set_border_distance.assert_not_awaited()


@pytest.mark.asyncio
async def test_set_border_cut_settings_service_raises_clear_error_when_helper_missing() -> (
    None
):
    """Border-cut settings service should not leak AttributeError for old runtimes."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        cloud=SimpleNamespace(),
        data={"serial": SimpleNamespace(serial_number="serial")},
    )

    with pytest.raises(
        HomeAssistantError,
        match="Installed pyworxcloud version does not support border-cut settings",
    ):
        await entity._async_service_set_border_cut_settings(
            cut_over_border=False,
            border_distance_cm=15,
        )


@pytest.mark.asyncio
async def test_set_border_cut_settings_service_handles_no_one_time_schedule_error() -> (
    None
):
    """Border-cut settings service should map pyworxcloud support errors."""
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        cloud=SimpleNamespace(
            set_cut_over_border=AsyncMock(
                side_effect=NoOneTimeScheduleError(
                    "This device does not support border-cut settings"
                )
            ),
            set_border_distance=AsyncMock(),
        ),
        data={"serial": SimpleNamespace(serial_number="serial")},
    )

    with pytest.raises(
        HomeAssistantError,
        match="Your mower doesn't support this function",
    ):
        await entity._async_service_set_border_cut_settings(
            cut_over_border=False,
            border_distance_cm=15,
        )


def _entity_with_cloud(protocol: int = 0) -> LandroidCloudMowerEntity:
    """Return a minimally initialized mower entity for service tests."""
    schedule = _schedule_model(protocol=protocol, entries=[])
    entity = object.__new__(LandroidCloudMowerEntity)
    entity._serial_number = "serial"
    entity.coordinator = SimpleNamespace(
        cloud=SimpleNamespace(
            ots=AsyncMock(),
            add_schedule_entry=AsyncMock(),
            clear_auto_schedule_nutrition=AsyncMock(),
            set_auto_schedule_exclusion_day=AsyncMock(),
            set_auto_schedule_exclusion_slots=AsyncMock(),
            set_auto_schedule_nutrition=AsyncMock(),
            set_schedule=AsyncMock(),
            update_schedule_entry=AsyncMock(),
            delete_schedule_entry=AsyncMock(),
            get_schedule=lambda serial_number: schedule,
        ),
        data={
            "serial": SimpleNamespace(
                serial_number="serial",
                schedules={
                    "auto_schedule": {
                        "enabled": True,
                        "settings": {
                            "exclusion_scheduler": {
                                "exclude_nights": False,
                                "days": [
                                    {"exclude_day": False, "slots": []}
                                    for _ in range(7)
                                ],
                            }
                        },
                    }
                },
            )
        },
    )
    return entity


def _schedule_model(*, protocol: int, entries: list[ScheduleEntry]) -> ScheduleModel:
    """Build a normalized schedule model for tests."""
    return ScheduleModel(
        enabled=False,
        time_extension=0 if protocol == 0 else None,
        entries=entries,
        protocol=protocol,
    )


@pytest.mark.asyncio
async def test_add_schedule_service_calls_cloud_add_schedule_entry() -> None:
    """Add schedule should persist one selected day through one schedule update."""
    entity = _entity_with_cloud(protocol=0)

    await entity._async_service_add_schedule(
        days=["monday"],
        start="09:00",
        duration=60,
        boundary=False,
    )

    entity.coordinator.cloud.set_schedule.assert_awaited_once()
    serial_number, schedule = entity.coordinator.cloud.set_schedule.await_args.args
    assert serial_number == "serial"
    assert schedule == ScheduleModel(
        enabled=False,
        time_extension=0,
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:primary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="primary",
                secondary=False,
            )
        ],
    )


@pytest.mark.asyncio
async def test_add_schedule_service_accepts_day_alias() -> None:
    """Add schedule should accept the legacy single-day alias."""
    entity = _entity_with_cloud(protocol=1)

    await entity._async_service_add_schedule(
        day="tuesday",
        start="12:00",
        duration=50,
        boundary=None,
    )

    _, schedule = entity.coordinator.cloud.set_schedule.await_args.args
    assert schedule.entries == [
        ScheduleEntry(
            entry_id="p1:0",
            day="tuesday",
            start="12:00",
            duration=50,
            boundary=None,
            source="slot",
            secondary=False,
        )
    ]


@pytest.mark.asyncio
async def test_add_schedule_service_rejects_invalid_start_with_clear_error() -> None:
    """Add schedule should fail with a Home Assistant error for malformed time."""
    entity = _entity_with_cloud(protocol=0)

    with pytest.raises(HomeAssistantError, match="start must be in HH:MM format"):
        await entity._async_service_add_schedule(
            days=["monday"],
            start="25:00",
            duration=30,
        )


@pytest.mark.asyncio
async def test_add_schedule_service_uses_secondary_when_primary_exists() -> None:
    """Add schedule should use the second slot when the first one is already taken."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:primary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="primary",
                secondary=False,
            )
        ],
    )

    await entity._async_service_add_schedule(
        days=["monday"],
        start="12:00",
        duration=45,
        boundary=True,
    )

    _, schedule = entity.coordinator.cloud.set_schedule.await_args.args
    assert schedule.entries == [
        ScheduleEntry(
            entry_id="p0:monday:primary",
            day="monday",
            start="09:00",
            duration=60,
            boundary=False,
            source="primary",
            secondary=False,
        ),
        ScheduleEntry(
            entry_id="p0:monday:secondary",
            day="monday",
            start="12:00",
            duration=45,
            boundary=True,
            source="secondary",
            secondary=True,
        ),
    ]


@pytest.mark.asyncio
async def test_add_schedule_service_raises_when_day_is_full() -> None:
    """Add schedule should fail clearly when both slots on a day are already used."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:primary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="primary",
                secondary=False,
            ),
            ScheduleEntry(
                entry_id="p0:monday:secondary",
                day="monday",
                start="13:00",
                duration=45,
                boundary=True,
                source="secondary",
                secondary=True,
            ),
        ],
    )

    with pytest.raises(
        HomeAssistantError,
        match="This day already has two schedules; delete one before adding another",
    ):
        await entity._async_service_add_schedule(
            days=["monday"],
            start="15:00",
            duration=30,
            boundary=True,
        )


@pytest.mark.asyncio
async def test_add_schedule_service_allows_multiple_protocol_one_slots_per_day() -> (
    None
):
    """Add schedule should allow another same-day entry on multi-slot mowers."""
    entity = _entity_with_cloud(protocol=1)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=1,
        entries=[
            ScheduleEntry(
                entry_id="p1:0",
                day="monday",
                start="09:00",
                duration=60,
                boundary=None,
                source="slot",
                secondary=False,
            ),
            ScheduleEntry(
                entry_id="p1:1",
                day="monday",
                start="13:00",
                duration=45,
                boundary=None,
                source="slot",
                secondary=False,
            ),
        ],
    )

    await entity._async_service_add_schedule(
        days=["monday"],
        start="16:00",
        duration=30,
    )

    _, schedule = entity.coordinator.cloud.set_schedule.await_args.args
    assert schedule.entries[-1] == ScheduleEntry(
        entry_id="p1:2",
        day="monday",
        start="16:00",
        duration=30,
        boundary=None,
        source="slot",
        secondary=False,
    )


@pytest.mark.asyncio
async def test_add_schedule_service_supports_multiple_days_in_one_call() -> None:
    """Add schedule should create one entry per selected day in a single update."""
    entity = _entity_with_cloud(protocol=0)

    await entity._async_service_add_schedule(
        days=["monday", "wednesday"],
        start="09:00",
        duration=60,
        boundary=False,
    )

    entity.coordinator.cloud.set_schedule.assert_awaited_once()
    _, schedule = entity.coordinator.cloud.set_schedule.await_args.args
    assert schedule.entries == [
        ScheduleEntry(
            entry_id="p0:monday:primary",
            day="monday",
            start="09:00",
            duration=60,
            boundary=False,
            source="primary",
            secondary=False,
        ),
        ScheduleEntry(
            entry_id="p0:wednesday:primary",
            day="wednesday",
            start="09:00",
            duration=60,
            boundary=False,
            source="primary",
            secondary=False,
        ),
    ]


@pytest.mark.asyncio
async def test_edit_schedule_service_calls_cloud_update_schedule_entry() -> None:
    """Edit schedule should resolve the current entry from day and start."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:primary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="primary",
                secondary=False,
            )
        ],
    )

    await entity._async_service_edit_schedule(
        current_day="monday",
        day="monday",
        start="10:00",
        duration=45,
        boundary=True,
        current_start="09:00",
    )

    entity.coordinator.cloud.update_schedule_entry.assert_awaited_once()
    serial_number, entry_id, entry = (
        entity.coordinator.cloud.update_schedule_entry.await_args.args
    )
    assert serial_number == "serial"
    assert entry_id == "p0:monday:primary"
    assert entry == ScheduleEntry(
        entry_id="p0:monday:primary",
        day="monday",
        start="10:00",
        duration=45,
        boundary=True,
        source="primary",
        secondary=False,
    )


@pytest.mark.asyncio
async def test_edit_schedule_service_reassigns_free_slot_on_new_day() -> None:
    """Edit should choose the free target-day slot when moving a two-slot schedule."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:secondary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="secondary",
                secondary=True,
            ),
            ScheduleEntry(
                entry_id="p0:tuesday:primary",
                day="tuesday",
                start="08:00",
                duration=30,
                boundary=False,
                source="primary",
                secondary=False,
            ),
        ],
    )

    await entity._async_service_edit_schedule(
        current_day="monday",
        current_start="09:00",
        day="tuesday",
        start="10:00",
        duration=45,
        boundary=True,
    )

    _, entry_id, entry = entity.coordinator.cloud.update_schedule_entry.await_args.args
    assert entry_id == "p0:monday:secondary"
    assert entry == ScheduleEntry(
        entry_id="p0:monday:secondary",
        day="tuesday",
        start="10:00",
        duration=45,
        boundary=True,
        source="secondary",
        secondary=True,
    )


@pytest.mark.asyncio
async def test_edit_schedule_service_raises_when_target_day_is_full() -> None:
    """Edit should fail clearly when moving to a full two-slot day."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:primary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="primary",
                secondary=False,
            ),
            ScheduleEntry(
                entry_id="p0:tuesday:primary",
                day="tuesday",
                start="08:00",
                duration=30,
                boundary=False,
                source="primary",
                secondary=False,
            ),
            ScheduleEntry(
                entry_id="p0:tuesday:secondary",
                day="tuesday",
                start="14:00",
                duration=45,
                boundary=True,
                source="secondary",
                secondary=True,
            ),
        ],
    )

    with pytest.raises(
        HomeAssistantError,
        match="This day already has two schedules; delete one before adding another",
    ):
        await entity._async_service_edit_schedule(
            current_day="monday",
            current_start="09:00",
            day="tuesday",
            start="10:00",
            duration=45,
            boundary=True,
        )


@pytest.mark.asyncio
async def test_delete_schedule_service_calls_cloud_delete_schedule_entry() -> None:
    """Delete schedule should resolve a same-day entry from day and start."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:secondary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="secondary",
                secondary=True,
            )
        ],
    )

    await entity._async_service_delete_schedule(
        day="monday",
        start="09:00",
    )

    entity.coordinator.cloud.delete_schedule_entry.assert_awaited_once_with(
        "serial", "p0:monday:secondary"
    )


@pytest.mark.asyncio
async def test_delete_schedule_service_can_clear_all_schedules() -> None:
    """Delete schedule should be able to clear all schedules in one call."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:primary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="primary",
                secondary=False,
            )
        ],
    )

    await entity._async_service_delete_schedule(all_schedules=True)

    entity.coordinator.cloud.set_schedule.assert_awaited_once()
    serial_number, schedule = entity.coordinator.cloud.set_schedule.await_args.args
    assert serial_number == "serial"
    assert schedule == ScheduleModel(
        enabled=False,
        time_extension=0,
        entries=[],
        protocol=0,
    )


@pytest.mark.asyncio
async def test_delete_schedule_service_raises_for_ambiguous_same_day_slots() -> None:
    """Delete should ask for start time when a day has multiple schedules."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:primary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="primary",
                secondary=False,
            ),
            ScheduleEntry(
                entry_id="p0:monday:secondary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=True,
                source="secondary",
                secondary=True,
            ),
        ],
    )

    with pytest.raises(HomeAssistantError, match="Select a start time"):
        await entity._async_service_delete_schedule(
            day="monday",
        )


@pytest.mark.asyncio
async def test_delete_schedule_service_requires_day_without_delete_all() -> None:
    """Delete schedule should require a day unless all schedules is selected."""
    entity = _entity_with_cloud(protocol=0)

    with pytest.raises(
        HomeAssistantError,
        match="Select a day or enable all schedules to delete everything",
    ):
        await entity._async_service_delete_schedule()


@pytest.mark.asyncio
async def test_delete_schedule_service_resolves_same_day_entry_by_start() -> None:
    """Delete should resolve same-day entries by start time when needed."""
    entity = _entity_with_cloud(protocol=1)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=1,
        entries=[
            ScheduleEntry(
                entry_id="p1:0",
                day="monday",
                start="09:00",
                duration=60,
                boundary=None,
                source="slot",
                secondary=False,
            ),
            ScheduleEntry(
                entry_id="p1:1",
                day="monday",
                start="13:00",
                duration=45,
                boundary=None,
                source="slot",
                secondary=False,
            ),
        ],
    )

    await entity._async_service_delete_schedule(
        day="monday",
        start="13:00",
    )

    entity.coordinator.cloud.delete_schedule_entry.assert_awaited_once_with(
        "serial", "p1:1"
    )


@pytest.mark.asyncio
async def test_delete_schedule_service_raises_for_ambiguous_same_day_start() -> None:
    """Delete should ask for start time when a day has multiple schedules."""
    entity = _entity_with_cloud(protocol=1)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=1,
        entries=[
            ScheduleEntry(
                entry_id="p1:0",
                day="monday",
                start="09:00",
                duration=60,
                boundary=None,
                source="slot",
                secondary=False,
            ),
            ScheduleEntry(
                entry_id="p1:1",
                day="monday",
                start="13:00",
                duration=45,
                boundary=None,
                source="slot",
                secondary=False,
            ),
        ],
    )

    with pytest.raises(HomeAssistantError, match="Select a start time"):
        await entity._async_service_delete_schedule(day="monday")


@pytest.mark.asyncio
async def test_delete_schedule_service_raises_for_duplicate_same_day_and_start() -> (
    None
):
    """Delete should fail clearly when two schedules share day and start time."""
    entity = _entity_with_cloud(protocol=0)
    entity.coordinator.cloud.get_schedule = lambda serial_number: _schedule_model(
        protocol=0,
        entries=[
            ScheduleEntry(
                entry_id="p0:monday:primary",
                day="monday",
                start="09:00",
                duration=60,
                boundary=False,
                source="primary",
                secondary=False,
            ),
            ScheduleEntry(
                entry_id="p0:monday:secondary",
                day="monday",
                start="09:00",
                duration=45,
                boundary=True,
                source="secondary",
                secondary=True,
            ),
        ],
    )

    with pytest.raises(
        HomeAssistantError,
        match="More than one schedule uses that day and start time",
    ):
        await entity._async_service_delete_schedule(day="monday", start="09:00")


@pytest.mark.asyncio
async def test_protocol_zero_schedule_defaults_boundary_to_false() -> None:
    """Protocol 0 schedule writes should default boundary to false."""
    entity = _entity_with_cloud(protocol=0)

    await entity._async_service_add_schedule(
        days=["monday"],
        start="09:00",
        duration=30,
    )

    _, schedule = entity.coordinator.cloud.set_schedule.await_args.args
    assert schedule.entries == [
        ScheduleEntry(
            entry_id="p0:monday:primary",
            day="monday",
            start="09:00",
            duration=30,
            boundary=False,
            source="primary",
            secondary=False,
        )
    ]


@pytest.mark.asyncio
async def test_protocol_one_schedule_forces_slot_source() -> None:
    """Protocol 1 schedule writes should always use slot source."""
    entity = _entity_with_cloud(protocol=1)

    await entity._async_service_add_schedule(
        days=["tuesday"],
        start="12:00",
        duration=50,
    )

    _, schedule = entity.coordinator.cloud.set_schedule.await_args.args
    assert schedule.entries == [
        ScheduleEntry(
            entry_id="p1:0",
            day="tuesday",
            start="12:00",
            duration=50,
            boundary=None,
            source="slot",
            secondary=False,
        )
    ]


@pytest.mark.asyncio
async def test_set_nutrition_service_calls_cloud_helper() -> None:
    """Nutrition service should forward N/P/K values to pyworxcloud."""
    entity = _entity_with_cloud()

    await entity._async_service_set_nutrition(n=10, p=20, k=5)

    entity.coordinator.cloud.set_auto_schedule_nutrition.assert_awaited_once_with(
        "serial", 10, 20, 5
    )


@pytest.mark.asyncio
async def test_clear_nutrition_service_calls_cloud_helper() -> None:
    """Clear nutrition should call the dedicated pyworxcloud helper."""
    entity = _entity_with_cloud()

    await entity._async_service_clear_nutrition()

    entity.coordinator.cloud.clear_auto_schedule_nutrition.assert_awaited_once_with(
        "serial"
    )


@pytest.mark.asyncio
async def test_auto_schedule_services_require_auto_schedule_enabled() -> None:
    """Auto-schedule services should fail clearly when auto schedule is disabled."""
    entity = _entity_with_cloud()
    entity.coordinator.data["serial"].schedules["auto_schedule"]["enabled"] = False

    with pytest.raises(
        HomeAssistantError,
        match="Enable auto schedule before changing auto-schedule settings",
    ):
        await entity._async_service_set_nutrition(n=1, p=2, k=3)


@pytest.mark.asyncio
async def test_set_exclusion_day_service_calls_cloud_helper() -> None:
    """Exclusion day service should translate weekday names to day indexes."""
    entity = _entity_with_cloud()

    await entity._async_service_set_exclusion_day(day="monday", exclude_day=True)

    entity.coordinator.cloud.set_auto_schedule_exclusion_day.assert_awaited_once_with(
        "serial", 1, True
    )


@pytest.mark.asyncio
async def test_add_exclusion_schedule_calls_cloud_helper() -> None:
    """Add exclusion service should send one normalized slot list."""
    entity = _entity_with_cloud()

    await entity._async_service_add_exclusion_schedule(
        day="monday",
        start="09:00",
        duration=45,
        reason="generic",
    )

    entity.coordinator.cloud.set_auto_schedule_exclusion_slots.assert_awaited_once_with(
        "serial",
        1,
        [{"start_time": 540, "duration": 45, "reason": "generic"}],
    )


@pytest.mark.asyncio
async def test_edit_exclusion_schedule_replaces_same_day_slot() -> None:
    """Edit exclusion service should replace the selected same-day slot."""
    entity = _entity_with_cloud()
    entity.coordinator.data["serial"].schedules["auto_schedule"]["settings"][
        "exclusion_scheduler"
    ]["days"][1]["slots"] = [{"start_time": 540, "duration": 45, "reason": "generic"}]

    await entity._async_service_edit_exclusion_schedule(
        current_day="monday",
        current_start="09:00",
        day="monday",
        start="10:30",
        duration=60,
        reason="irrigation",
    )

    entity.coordinator.cloud.set_auto_schedule_exclusion_slots.assert_awaited_once_with(
        "serial",
        1,
        [{"start_time": 630, "duration": 60, "reason": "irrigation"}],
    )


@pytest.mark.asyncio
async def test_edit_exclusion_schedule_moves_slot_across_days() -> None:
    """Edit exclusion service should update both weekdays when moving a slot."""
    entity = _entity_with_cloud()
    entity.coordinator.data["serial"].schedules["auto_schedule"]["settings"][
        "exclusion_scheduler"
    ]["days"][1]["slots"] = [{"start_time": 540, "duration": 45, "reason": "generic"}]

    await entity._async_service_edit_exclusion_schedule(
        current_day="monday",
        current_start="09:00",
        day="wednesday",
        start="14:00",
        duration=30,
        reason="generic",
    )

    assert entity.coordinator.cloud.set_auto_schedule_exclusion_slots.await_args_list[
        0
    ].args == ("serial", 1, [])
    assert entity.coordinator.cloud.set_auto_schedule_exclusion_slots.await_args_list[
        1
    ].args == (
        "serial",
        3,
        [{"start_time": 840, "duration": 30, "reason": "generic"}],
    )


@pytest.mark.asyncio
async def test_delete_exclusion_schedule_removes_selected_slot() -> None:
    """Delete exclusion service should remove one matching slot."""
    entity = _entity_with_cloud()
    entity.coordinator.data["serial"].schedules["auto_schedule"]["settings"][
        "exclusion_scheduler"
    ]["days"][1]["slots"] = [
        {"start_time": 540, "duration": 45, "reason": "generic"},
        {"start_time": 720, "duration": 30, "reason": "irrigation"},
    ]

    await entity._async_service_delete_exclusion_schedule(
        day="monday",
        start="12:00",
    )

    entity.coordinator.cloud.set_auto_schedule_exclusion_slots.assert_awaited_once_with(
        "serial",
        1,
        [{"start_time": 540, "duration": 45, "reason": "generic"}],
    )


@pytest.mark.asyncio
async def test_delete_exclusion_schedule_requires_start_when_day_has_multiple() -> None:
    """Delete exclusion service should ask for a start time on ambiguous days."""
    entity = _entity_with_cloud()
    entity.coordinator.data["serial"].schedules["auto_schedule"]["settings"][
        "exclusion_scheduler"
    ]["days"][1]["slots"] = [
        {"start_time": 540, "duration": 45, "reason": "generic"},
        {"start_time": 720, "duration": 30, "reason": "irrigation"},
    ]

    with pytest.raises(HomeAssistantError, match="Select a start time"):
        await entity._async_service_delete_exclusion_schedule(day="monday")


@pytest.mark.asyncio
async def test_async_setup_entry_registers_schedule_services(monkeypatch) -> None:
    """Setup should register OTS and schedule services on the mower platform."""
    registrations: list[tuple[str, dict, str]] = []

    class FakePlatform:
        def async_register_entity_service(
            self, name, schema, method, *, required_features
        ):
            assert required_features == [LawnMowerEntityFeature.START_MOWING]
            registrations.append((name, schema, method))

    monkeypatch.setattr(
        "custom_components.landroid_cloud.lawn_mower.entity_platform.async_get_current_platform",
        lambda: FakePlatform(),
    )

    entry = SimpleNamespace(
        runtime_data=SimpleNamespace(coordinator=SimpleNamespace(data={})),
    )

    await async_setup_entry(
        SimpleNamespace(),
        entry,
        lambda entities: None,
    )

    assert [(name, method) for name, _, method in registrations] == [
        (SERVICE_OTS, "_async_service_ots"),
        (
            SERVICE_SET_BORDER_CUT_SETTINGS,
            "_async_service_set_border_cut_settings",
        ),
        (SERVICE_ADD_SCHEDULE, "_async_service_add_schedule"),
        (SERVICE_EDIT_SCHEDULE, "_async_service_edit_schedule"),
        (SERVICE_DELETE_SCHEDULE, "_async_service_delete_schedule"),
        (SERVICE_SET_NUTRITION, "_async_service_set_nutrition"),
        (SERVICE_CLEAR_NUTRITION, "_async_service_clear_nutrition"),
        (SERVICE_SET_EXCLUSION_DAY, "_async_service_set_exclusion_day"),
        (SERVICE_ADD_EXCLUSION_SCHEDULE, "_async_service_add_exclusion_schedule"),
        (SERVICE_EDIT_EXCLUSION_SCHEDULE, "_async_service_edit_exclusion_schedule"),
        (SERVICE_DELETE_EXCLUSION_SCHEDULE, "_async_service_delete_exclusion_schedule"),
    ]

    ots_schema = next(
        schema for name, schema, _ in registrations if name == SERVICE_OTS
    )
    runtime_validator = next(
        validator
        for marker, validator in ots_schema.items()
        if marker.schema == "runtime"
    )
    assert runtime_validator(480) == 480
    with pytest.raises(vol.Invalid):
        runtime_validator(481)
