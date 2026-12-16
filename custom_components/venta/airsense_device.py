"""AirSense settings and capability discovery."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from json import JSONDecodeError
from typing import Any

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
LED_BRIGHTNESS = "LedBrightness"
SETTINGS_READ_TIMEOUT = 5
SETTINGS_WRITE_TIMEOUT = 15
SETTINGS_UNSUPPORTED_AFTER = 3


def _is_percent(value: Any) -> bool:  # noqa: ANN401
    """Return whether the value is a usable LED brightness."""
    try:
        int(value)
    except (TypeError, ValueError):
        return False
    return True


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
        self._initializing = False

    @property
    def settings_supported(self) -> bool | None:
        """Return whether the firmware has settings, or None while unknown."""
        if self._settings_loaded:
            return True
        if self._settings_misses >= SETTINGS_UNSUPPORTED_AFTER:
            return False
        return None

    async def init(self) -> None:
        """Initialize the device from its measurements only.

        The optional settings are read by the first refresh, so they cannot
        use up the time the setup allows.
        """
        self._initializing = True
        try:
            await super().init()
        finally:
            self._initializing = False

    async def status(self) -> VentaData:
        """Update the Venta device.

        Settings are optional: the measurements stay available when the
        settings cannot be read, or are being written.
        """
        data = await super().status()
        if not data.is_empty:
            if not self._initializing and not self._settings_lock.locked():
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
        settings = response.get("Settings") if isinstance(response, dict) else None
        if not isinstance(settings, dict):
            self._settings_misses += 1
            return
        settings = dict(settings)
        if not _is_percent(settings.get(LED_BRIGHTNESS)):
            settings.pop(LED_BRIGHTNESS, None)
            if LED_BRIGHTNESS in self._settings:
                settings[LED_BRIGHTNESS] = self._settings[LED_BRIGHTNESS]
        self._settings = settings
        self._settings_loaded = True
        self._settings_misses = 0

    async def set_settings(
        self,
        settings: dict[str, str],
        coordinator: "VentaDataUpdateCoordinator",
    ) -> None:
        """Apply, verify and persist AirSense settings serially.

        The device is always written: the cached settings may be outdated, as
        they can also change on the device or in the Venta app.
        """
        async with self._settings_lock:
            async with asyncio.timeout(SETTINGS_WRITE_TIMEOUT):
                await self._write_settings(settings)
            self._settings_loaded = True
            coordinator.data.settings = dict(self._settings)
            coordinator.async_set_updated_data(coordinator.data)
        await coordinator.async_request_refresh()

    async def _write_settings(self, settings: dict[str, str]) -> None:
        """Send the settings, then save them, checking what the device reports."""
        response = await self._strategy.send_action(
            "POST",
            "settings.json",
            {"action": "setVariable", "settings": settings},
        )
        self._confirmed(
            response, settings, "AirSense did not accept the requested settings."
        )
        response = await self._strategy.send_action(
            "POST", "settings.json", {"action": "saveSettings"}
        )
        self._settings.update(
            self._confirmed(
                response, settings, "AirSense did not confirm saving its settings."
            )
        )

    @staticmethod
    def _confirmed(
        response: Any,  # noqa: ANN401
        requested: dict[str, str],
        error: str,
    ) -> dict[str, str]:
        """Return the settings the device reports, if they match the request."""
        reported = response.get("Settings") if isinstance(response, dict) else None
        if not isinstance(reported, dict) or any(
            key not in reported or str(reported[key]) != str(value)
            for key, value in requested.items()
        ):
            raise ValueError(error)
        return reported
