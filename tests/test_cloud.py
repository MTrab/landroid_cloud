"""Tests for the cloud connection lifecycle."""

import asyncio
from unittest.mock import AsyncMock

import pytest
from pyworxcloud.exceptions import AuthorizationError, ForbiddenError

from custom_components.landroid_cloud.cloud import async_connect


@pytest.mark.parametrize("connected", [True, False])
@pytest.mark.asyncio
async def test_connect_closes_empty_connection(connected):
    """Only hand a successful connection back to its caller."""
    cloud = AsyncMock()
    cloud.connect.return_value = connected

    assert await async_connect(cloud) is connected
    assert cloud.disconnect.await_count == int(not connected)


@pytest.mark.parametrize(
    ("stage", "error"),
    [("authenticate", AuthorizationError), ("connect", ForbiddenError)],
)
@pytest.mark.asyncio
async def test_connect_preserves_failure_after_cleanup(stage, error):
    """Keep the original login or connection error if cleanup also fails."""
    cloud = AsyncMock()
    failure = error()
    getattr(cloud, stage).side_effect = failure
    cloud.disconnect.side_effect = RuntimeError

    with pytest.raises(error) as raised:
        await async_connect(cloud)

    assert raised.value is failure
    cloud.disconnect.assert_awaited_once()


@pytest.mark.asyncio
async def test_cancelled_connection_closes_only_its_own_client():
    """Cancel one setup while another entry finishes connecting."""
    connecting = asyncio.Event()
    cancelled_cloud = AsyncMock()
    other_cloud = AsyncMock()
    other_cloud.connect.return_value = True

    async def wait_on_connection():
        connecting.set()
        await asyncio.Future()

    cancelled_cloud.connect.side_effect = wait_on_connection
    task = asyncio.create_task(async_connect(cancelled_cloud))
    await connecting.wait()
    task.cancel()

    assert await async_connect(other_cloud)
    with pytest.raises(asyncio.CancelledError):
        await task

    cancelled_cloud.disconnect.assert_awaited_once()
    other_cloud.disconnect.assert_not_awaited()
