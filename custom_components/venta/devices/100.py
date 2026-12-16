"""Venta AS100 setup functions."""

from __future__ import annotations

from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import (
    ATTR_TEMPERATURE,
    PERCENTAGE,
    UnitOfRatio,
    UnitOfTemperature,
)
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from ..airsense import async_setup_airsense_light
from ..const import (
    ATTR_HUMIDITY,
    ATTR_TOLUENE,
    ATTR_VOC,
)
from ..utils import skip_zeros
from ..venta import VentaDataUpdateCoordinator
from ..venta_entity import (
    VentaSensor,
    VentaSensorEntityDescription,
)


async def async_setup_humidifier(
    coordinator: VentaDataUpdateCoordinator, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up humidifiers for Venta AS100."""
    pass


async def async_setup_binary_sensor(
    coordinator: VentaDataUpdateCoordinator, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up binary sensors for Venta AS100."""
    pass


async def async_setup_sensor(
    coordinator: VentaDataUpdateCoordinator, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up sensors for Venta AS100."""
    descriptions = [
        VentaSensorEntityDescription(
            key=ATTR_TEMPERATURE,
            translation_key=ATTR_TEMPERATURE,
            device_class=SensorDeviceClass.TEMPERATURE,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfTemperature.CELSIUS,
            suggested_display_precision=1,
            value_func=lambda coordinator: coordinator.data.measure.get("Temperature"),
        ),
        VentaSensorEntityDescription(
            key=ATTR_HUMIDITY,
            translation_key=ATTR_HUMIDITY,
            state_class=SensorStateClass.MEASUREMENT,
            device_class=SensorDeviceClass.HUMIDITY,
            native_unit_of_measurement=PERCENTAGE,
            suggested_display_precision=1,
            value_func=lambda coordinator: coordinator.data.measure.get("Humidity"),
        ),
        VentaSensorEntityDescription(
            key=ATTR_VOC,
            translation_key=ATTR_VOC,
            device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
            state_class=SensorStateClass.MEASUREMENT,
            native_unit_of_measurement=UnitOfRatio.PARTS_PER_BILLION,
            value_func=lambda coordinator: skip_zeros(
                coordinator.data.measure.get("Voc")
            ),
        ),
    ]
    if "Toluene" in coordinator.data.measure:
        descriptions.append(
            VentaSensorEntityDescription(
                key=ATTR_TOLUENE,
                translation_key=ATTR_TOLUENE,
                device_class=SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS,
                native_unit_of_measurement=UnitOfRatio.PARTS_PER_BILLION,
                state_class=SensorStateClass.MEASUREMENT,
                value_func=lambda coordinator: coordinator.data.measure.get("Toluene"),
            )
        )
    async_add_entities(
        [VentaSensor(coordinator, description) for description in descriptions]
    )


async def async_setup_switch(
    coordinator: VentaDataUpdateCoordinator, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up switches for Venta AS100."""
    pass


async def async_setup_light(
    coordinator: VentaDataUpdateCoordinator, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up LED brightness when the AS100 firmware exposes it."""
    await async_setup_airsense_light(coordinator, async_add_entities)


async def async_setup_select(
    coordinator: VentaDataUpdateCoordinator, async_add_entities: AddEntitiesCallback
) -> None:
    """Set up selects for Venta AS100."""
    pass
