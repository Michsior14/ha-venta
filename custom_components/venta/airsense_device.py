"""AirSense settings and capability discovery."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from json import JSONDecodeError

from aiohttp import ClientError, ClientSession

from .venta import (
    VentaData,
    VentaDataUpdateCoordinator,
    VentaDevice,
    VentaDeviceNotReadyError,
)

_LOGGER = logging.getLogger(__name__)
AIRSENSE_API_DEFINITION_ID = "3/sensordata.json/None"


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

    async def status(self) -> VentaData:
        """Update the Venta device."""
        data = await super().status()
        if not data.is_empty:
            async with self._settings_lock:
                try:
                    settings = await self._strategy.get_status("GET", "settings.json")
                    if settings and isinstance(settings.get("Settings"), dict):
                        self._settings = settings["Settings"]
                        self._settings_loaded = True
                except (ClientError, JSONDecodeError, asyncio.TimeoutError) as err:
                    _LOGGER.debug(
                        "AirSense settings unavailable for %s: %s", self.host, err
                    )
                if not self._settings_loaded:
                    raise VentaDeviceNotReadyError(
                        f"AirSense settings unavailable for {self.host}"
                    )
                data.settings = dict(self._settings)
        return data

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
