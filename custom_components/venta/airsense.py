"""Local AirSense LED brightness control."""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from typing import Any, cast

from aiohttp import ClientError
from homeassistant.components.light import ATTR_BRIGHTNESS, ColorMode, LightEntity
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .airsense_device import LED_BRIGHTNESS, AirSenseDevice
from .const import ATTR_LED_STRIP
from .venta import VentaDataUpdateCoordinator
from .venta_entity import VentaLightEntityDescription

DEFAULT_BRIGHTNESS = 80
MAX_BRIGHTNESS = 100


async def async_setup_airsense_light(
    coordinator: VentaDataUpdateCoordinator, async_add_entities: AddEntitiesCallback
) -> None:
    """Add the LED light once the firmware is known to expose its brightness.

    Reading the settings is optional, so while it is still unknown whether the
    firmware supports them the discovery is retried with the coordinator updates.
    """
    device = coordinator.api.device
    if not isinstance(device, AirSenseDevice):
        return

    def _resolved() -> bool:
        if LED_BRIGHTNESS in coordinator.data.settings:
            async_add_entities([AirSenseLight(coordinator)])
            return True
        return device.settings_supported is not None

    if _resolved():
        return

    unsub = None

    @callback
    def _discover() -> None:
        nonlocal unsub
        if unsub is not None and _resolved():
            unsub()
            unsub = None

    unsub = coordinator.async_add_listener(_discover)
    if coordinator.config_entry is not None:
        coordinator.config_entry.async_on_unload(
            lambda: unsub() if unsub is not None else None
        )


@dataclass
class AirSenseLightExtraData(ExtraStoredData):
    """Hold the brightness to restore, which the device cannot report while off."""

    last_brightness: int

    def as_dict(self) -> dict[str, Any]:
        """Return a dict representation of the extra data."""
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> AirSenseLightExtraData | None:
        """Initialize the extra data from a dict."""
        value = data.get("last_brightness")
        if isinstance(value, int) and 1 <= value <= MAX_BRIGHTNESS:
            return cls(value)
        return None


class AirSenseLight(
    CoordinatorEntity[VentaDataUpdateCoordinator], LightEntity, RestoreEntity
):
    """Control LED brightness while keeping the air-quality colour indication."""

    _attr_has_entity_name = True
    _attr_color_mode = ColorMode.BRIGHTNESS
    _attr_supported_color_modes = {ColorMode.BRIGHTNESS}

    entity_description = VentaLightEntityDescription(
        key=ATTR_LED_STRIP,
        translation_key=ATTR_LED_STRIP,
        icon="mdi:led-strip-variant",
    )

    def __init__(self, coordinator: VentaDataUpdateCoordinator) -> None:
        """Initialize the brightness control."""
        super().__init__(coordinator)
        self._attr_device_info = coordinator.device_info
        self._attr_unique_id = (
            f"{coordinator.api.device.mac}-{self.entity_description.key}"
        )
        self._last_brightness = self._percent or DEFAULT_BRIGHTNESS

    async def async_added_to_hass(self) -> None:
        """Restore the last brightness when the device reports the LEDs as off."""
        await super().async_added_to_hass()
        if self._percent:
            return
        if (extra := await self.async_get_last_extra_data()) is None:
            return
        if restored := AirSenseLightExtraData.from_dict(extra.as_dict()):
            self._last_brightness = restored.last_brightness

    @property
    def extra_restore_state_data(self) -> AirSenseLightExtraData:
        """Return the brightness to restore."""
        return AirSenseLightExtraData(self._last_brightness)

    @property
    def available(self) -> bool:
        """Return whether the device reports its LED brightness."""
        return super().available and LED_BRIGHTNESS in self.coordinator.data.settings

    @property
    def _percent(self) -> int:
        """Return the device's percent brightness."""
        return max(
            0, min(MAX_BRIGHTNESS, int(self.coordinator.data.settings[LED_BRIGHTNESS]))
        )

    @property
    def brightness(self) -> int:
        """Convert percent to Home Assistant's 0–255 brightness."""
        return round(self._percent * 255 / 100)

    @property
    def is_on(self) -> bool:
        """Return whether the LED strip is lit."""
        return self._percent > 0

    @callback
    def _handle_coordinator_update(self) -> None:
        """Remember the last lit brightness, whoever changed it."""
        if self.available and self._percent:
            self._last_brightness = self._percent
        super()._handle_coordinator_update()

    async def async_turn_on(self, **kwargs: int) -> None:
        """Set brightness and persist it on the device."""
        if ATTR_BRIGHTNESS in kwargs:
            percent = max(
                1, min(MAX_BRIGHTNESS, round(kwargs[ATTR_BRIGHTNESS] * 100 / 255))
            )
        else:
            percent = self._percent or self._last_brightness
        await self._set_brightness(percent)

    async def async_turn_off(self, **kwargs: int) -> None:
        """Disable LEDs without disabling any measuring hardware."""
        self._last_brightness = self._percent or self._last_brightness
        await self._set_brightness(0)

    async def _set_brightness(self, percent: int) -> None:
        """Write the brightness and surface failed writes in HA."""
        device = cast(AirSenseDevice, self.coordinator.api.device)
        try:
            await device.set_settings({LED_BRIGHTNESS: str(percent)}, self.coordinator)
        except (ValueError, ClientError, asyncio.TimeoutError) as err:
            raise HomeAssistantError(str(err)) from err
