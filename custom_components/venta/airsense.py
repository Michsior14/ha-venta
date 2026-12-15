"""Local AirSense LED brightness control."""

from __future__ import annotations

import asyncio
from typing import cast

from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .airsense_device import AirSenseDevice
from .venta import VentaDataUpdateCoordinator


class AirSenseEntity(CoordinatorEntity[VentaDataUpdateCoordinator]):
    """Share the device identity and verified settings writer."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: VentaDataUpdateCoordinator, key: str) -> None:
        """Initialize an AirSense entity."""
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = f"{coordinator.api.device.mac}-{key}"

    async def _set(self, settings: dict[str, str]) -> None:
        """Send only changed fields and surface rejected writes in HA."""
        try:
            await cast(AirSenseDevice, self.coordinator.api.device).set_settings(
                settings, self.coordinator
            )
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err


class AirSenseLight(AirSenseEntity, LightEntity):
    """Control LED brightness while keeping the air-quality colour indication."""

    _attr_translation_key = "led_strip"
    _attr_icon = "mdi:led-strip-variant"
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    def __init__(self, coordinator: VentaDataUpdateCoordinator) -> None:
        """Initialize the brightness control."""
        super().__init__(coordinator, "led_strip")
        self._last_brightness = self._percent or 80
        self._command_lock = asyncio.Lock()

    @property
    def _percent(self) -> int:
        """Return the device's percent brightness."""
        return max(0, min(100, int(self.coordinator.data.settings["LedBrightness"])))

    @property
    def brightness(self) -> int:
        """Convert percent to Home Assistant's 0–255 brightness."""
        return round(self._percent * 255 / 100)

    @property
    def is_on(self) -> bool:
        """Return whether the LED strip is lit."""
        return self._percent > 0

    async def async_turn_on(self, **kwargs: int) -> None:
        """Set brightness and persist it on the device."""
        async with self._command_lock:
            if ATTR_BRIGHTNESS in kwargs:
                percent = max(1, min(100, round(kwargs[ATTR_BRIGHTNESS] * 100 / 255)))
            else:
                percent = self._percent or self._last_brightness
            await self._set({"LedBrightness": str(percent)})
            self._last_brightness = percent

    async def async_turn_off(self, **kwargs: int) -> None:
        """Disable LEDs without disabling any measuring hardware."""
        async with self._command_lock:
            self._last_brightness = self._percent or self._last_brightness
            await self._set({"LedBrightness": "0"})
