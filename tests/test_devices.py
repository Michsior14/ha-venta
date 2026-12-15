"""Smoke tests for every supported Venta device model."""

from __future__ import annotations

import importlib
from collections import Counter
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.helpers.entity import Entity

from custom_components.venta.const import ATTR_CHILD_LOCK
from custom_components.venta.venta import VentaData, VentaDeviceType

PLATFORMS = ("binary_sensor", "humidifier", "sensor", "switch", "light", "select")
MODELS = [t for t in VentaDeviceType if t is not VentaDeviceType.UNKNOWN]

REALISTIC_DATA = VentaData(
    header={"MacAdress": "00:11:22:33:44:55", "DeviceType": 1},
    action={
        "Power": True,
        "Automatic": False,
        "SleepMode": False,
        "FanSpeed": 2,
        "TargetHum": 50,
        "LEDStrip": "#ff8800",
        "LEDStripActive": True,
        "LEDStripMode": 0,
        "TempUnit": 0,
        "Boost": False,
        "Relay1": False,
        "Relay2": False,
    },
    info={
        "Warnings": 0,
        "OperationT": 100,
        "FilterT": 200,
        "DiscIonT": 300,
        "CleaningT": 400,
        "ServiceT": 500,
        "SWMain": "1.0",
    },
    measure={
        "Temperature": 22.5,
        "Humidity": 45,
        "WaterLevel": 3,
        "FanRpm": 1200,
        "PmCalc2u5": 5,
        "Co2": 600,
    },
)
READ_ONLY_PROPERTIES = (
    "is_on",
    "native_value",
    "native_unit_of_measurement",
    "current_option",
    "mode",
    "rgb_color",
    "target_humidity",
    "current_humidity",
)


def _coordinator(data: VentaData) -> MagicMock:
    coordinator = MagicMock()
    coordinator.data = data
    coordinator.api.device.mac = "00:11:22:33:44:55"
    coordinator.api.device.action = AsyncMock()
    return coordinator


async def _entities(model: VentaDeviceType, data: VentaData) -> list[Entity]:
    module = importlib.import_module(f"custom_components.venta.devices.{model.value}")
    coordinator = _coordinator(data)
    entities: list[Entity] = []
    for platform in PLATFORMS:
        setup = getattr(module, f"async_setup_{platform}")
        await setup(coordinator, entities.extend)
    return entities


def _read(entity: Entity, name: str) -> Any:  # noqa: ANN401
    return getattr(entity, name) if hasattr(type(entity), name) else None


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.name)
async def test_unique_ids_are_unique(model: VentaDeviceType) -> None:
    """Test every entity of a model has its own unique id."""
    entities = await _entities(model, VentaData())

    assert entities
    duplicates = [
        key
        for key, count in Counter(e.unique_id for e in entities).items()
        if count > 1
    ]
    assert not duplicates


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.name)
@pytest.mark.parametrize("data", [VentaData(), REALISTIC_DATA], ids=["empty", "full"])
async def test_entities_read_without_errors(
    model: VentaDeviceType, data: VentaData
) -> None:
    """Test all entity properties can be read for empty and complete responses."""
    for entity in await _entities(model, data):
        for name in READ_ONLY_PROPERTIES:
            try:
                _read(entity, name)
            except Exception as err:  # noqa: BLE001
                pytest.fail(f"{entity.entity_description.key}.{name} raised {err!r}")


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.name)
async def test_binary_sensors_return_bool_or_none(model: VentaDeviceType) -> None:
    """Test binary sensors report real booleans or unknown."""
    for data in (VentaData(), REALISTIC_DATA):
        for entity in await _entities(model, data):
            if entity.__class__.__name__ == "VentaBinarySensor":
                assert entity.is_on is None or isinstance(entity.is_on, bool), (
                    entity.entity_description.key
                )


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.name)
async def test_warning_bits_turn_binary_sensors_on(model: VentaDeviceType) -> None:
    """Test that setting every warning bit turns warning sensors on."""
    data = VentaData(info={"Warnings": 0xFFFF})
    sensors = [
        e
        for e in await _entities(model, data)
        if e.__class__.__name__ == "VentaBinarySensor"
    ]

    if sensors:
        assert any(e.is_on for e in sensors)


TIMER_MODELS = [
    VentaDeviceType.LP60,
    VentaDeviceType.LPH60,
    VentaDeviceType.LW60,
    VentaDeviceType.LW60T,
    VentaDeviceType.LW62,
    VentaDeviceType.LW62T,
    VentaDeviceType.AP902,
    VentaDeviceType.AH902,
    VentaDeviceType.AW902,
]


@pytest.mark.parametrize("model", TIMER_MODELS, ids=lambda m: m.name)
@pytest.mark.parametrize(
    ("timer", "expected"),
    [(0, "0"), (3, "3"), (None, None)],
    ids=["off", "3h", "unknown"],
)
async def test_timer_select_shows_disabled_timer(
    model: VentaDeviceType, timer: int | None, expected: str | None
) -> None:
    """Test a disabled timer (0) is shown as off instead of unknown."""
    action = {} if timer is None else {"Timer": timer}
    entities = await _entities(model, VentaData(action=action))
    selects = [e for e in entities if e.__class__.__name__ == "VentaSelect"]
    timers = [e for e in selects if "0" in e.options and "9" in e.options]

    assert len(timers) == 1
    assert timers[0].current_option == expected


@pytest.mark.parametrize(
    "model",
    [VentaDeviceType.AP902, VentaDeviceType.AH902, VentaDeviceType.AW902],
    ids=lambda m: m.name,
)
@pytest.mark.parametrize("is_on", [False, True], ids=["off", "on"])
async def test_professional_child_lock_preserves_v0_action(
    model: VentaDeviceType, is_on: bool
) -> None:
    """Send the complete V0 action, changing only the child lock field."""
    action = {
        "Power": True,
        "FanSpeed": 2,
        "TargetHum": 50,
        "Timer": 0,
        "Boost": False,
        "SleepMode": False,
        "ChildLock": not is_on,
        "Automatic": True,
        "SysLanguage": 0,
        "CleanLanguage": 1,
        "TempUnit": 0,
        "DisplayLeft": 0,
        "DisplayRight": 0,
        "Reset": 0,
        "ConINet": 3,
        "DelUser": False,
    }
    data = VentaData(action=action.copy())
    switches = [
        entity
        for entity in await _entities(model, data)
        if entity.__class__.__name__ == "VentaSwitch"
        and entity.entity_description.key == ATTR_CHILD_LOCK
    ]
    assert len(switches) == 1
    child_lock = switches[0]
    assert child_lock.is_on is not is_on

    if is_on:
        await child_lock.async_turn_on()
    else:
        await child_lock.async_turn_off()

    child_lock.coordinator.api.device.action.assert_awaited_once_with(
        {"Action": {**action, "ChildLock": is_on}}, child_lock.coordinator
    )
    assert data.action == action
