"""AirSense settings and capability discovery."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from json import JSONDecodeError

from aiohttp import ClientError, ClientSession

from .venta import (
    API_DEFINITIONS,
    VentaData,
    VentaDataUpdateCoordinator,
    VentaDevice,
)

_LOGGER = logging.getLogger(__name__)
AIRSENSE_API_DEFINITION_ID = next(
    d.id for d in API_DEFINITIONS if d.status.url == "sensordata.json"
)
SETTINGS_READ_TIMEOUT = 5
SETTINGS_UNSUPPORTED_AFTER = 3


class AirSenseDevice(VentaDevice):
    """Handle the AirSense measurements and verified LED settings."""

    def __init__(
        self,
        host: str,
        update_interval: timedelta,
        api_definition_id: str | None,
        session: ClientSession | None = None,
    ) -> None:
        """Initialize the AirSense settings cache and write lock."""
        super().__init__(host, update_interval, api_definition_id, session)
        self._settings_lock = asyncio.Lock()
        self._settings: dict[str, str] = {}
        self._settings_loaded = False
        self._settings_misses = 0

    @property
    def settings_supported(self) -> bool | None:
        """Return whether the firmware has settings, or None while unknown."""
        if self._settings_loaded:
            return True
        if self._settings_misses >= SETTINGS_UNSUPPORTED_AFTER:
            return False
        return None

    async def status(self) -> VentaData:
        """Update the Venta device.

        Settings are optional: the measurements stay available when the
        settings cannot be read.
        """
        data = await super().status()
        if not data.is_empty:
            async with self._settings_lock:
                await self._read_settings()
                data.settings = dict(self._settings)
        return data

    async def _read_settings(self) -> None:
        """Refresh the settings cache, keeping the last settings on failure."""
        if self.settings_supported is False:
            return
        try:
            async with asyncio.timeout(SETTINGS_READ_TIMEOUT):
                response = await self._strategy.get_status("GET", "settings.json")
        except (ClientError, asyncio.TimeoutError) as err:
            _LOGGER.debug("AirSense settings unavailable for %s: %s", self.host, err)
            return
        except JSONDecodeError as err:
            _LOGGER.debug("AirSense settings malformed for %s: %s", self.host, err)
            self._settings_misses += 1
            return
        if response is None:
            return
        settings = response.get("Settings")
        if isinstance(settings, dict):
            self._settings = settings
            self._settings_loaded = True
            self._settings_misses = 0
        else:
            self._settings_misses += 1

    async def set_settings(
        self,
        settings: dict[str, str],
        coordinator: "VentaDataUpdateCoordinator",
    ) -> None:
        """Apply, verify and persist AirSense settings serially."""
        async with self._settings_lock:
            if all(self._settings.get(k) == v for k, v in settings.items()):
                return
            response = await self._strategy.send_action(
                "POST",
                "settings.json",
                {"action": "setVariable", "settings": settings},
            )
            if not response or any(
                response.get("Settings", {}).get(key) != value
                for key, value in settings.items()
            ):
                raise ValueError("AirSense did not accept the requested settings.")
            response = await self._strategy.send_action(
                "POST", "settings.json", {"action": "saveSettings"}
            )
            if not response or any(
                response.get("Settings", {}).get(key) != value
                for key, value in settings.items()
            ):
                raise ValueError("AirSense did not confirm saving its settings.")
            self._settings.update(response["Settings"])
            self._settings_loaded = True
            coordinator.data.settings = dict(self._settings)
            coordinator.async_set_updated_data(coordinator.data)
        await coordinator.async_request_refresh()
