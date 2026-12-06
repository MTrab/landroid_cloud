"""Cloud connection shared by config validation and entry setup."""

from __future__ import annotations

import logging

from pyworxcloud import WorxCloud

_LOGGER = logging.getLogger(__name__)


async def async_connect(cloud: WorxCloud) -> bool:
    """Open the cloud connection and release it if setup does not succeed."""
    connected = False
    try:
        await cloud.authenticate()
        connected = await cloud.connect()
    finally:
        if not connected:
            try:
                await cloud.disconnect()
            except Exception:
                _LOGGER.debug("Could not close the failed cloud connection")

    return connected
