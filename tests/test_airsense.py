"""AirSense firmware capability and settings regression tests."""

from importlib import import_module
from unittest.mock import AsyncMock, MagicMock, call, patch

import pytest
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfRatio

from custom_components.venta.airsense import (
    AirSenseLight,
    migrate_voc_unit,
)
from custom_components.venta.venta import API_DEFINITIONS, VentaData


@pytest.fixture
def air(mock_coordinator):
    mock_coordinator.data = VentaData(
        settings={
            "LedBrightness": "80",
            "LedColor0": "00FFFF",
            "RemoteMac1": "",
            "ColorThresholdsCO2": "0.00,0; 700.00,1",
        },
        measure={
            "Temperature": 20,
            "Humidity": 50,
            "Co2": 1500,
            "Voc": 0,
            "Hcho": 0,
            "PmCalc1u0": 0,
            "Pm1u0": 9,
            "Particles1u0": 7,
            "SensorStatus": "0000001F",
        },
    )
    mock_coordinator.api.device.set_settings = AsyncMock()
    return mock_coordinator


async def test_real_firmware_has_no_phantom_toluene(air):
    add = MagicMock()
    await import_module("custom_components.venta.devices.150").async_setup_sensor(
        air, add
    )
    sensors = {e.entity_description.key: e for e in add.call_args.args[0]}
    assert "toluene" not in sensors
    assert sensors["particles_1_0"].native_value == 7
    assert sensors["pm_1_0"].native_value == 0  # valid calculated zero must beat raw 9
    assert sensors["voc"].native_value == 0
    assert (
        sensors["voc"].device_class
        is SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS
    )
    assert sensors["voc"].native_unit_of_measurement == UnitOfRatio.PARTS_PER_BILLION
    assert sensors["voc"].state_class is SensorStateClass.MEASUREMENT
    assert sensors["voc"].unique_id == f"{air.api.device.mac}-voc"
    assert sensors["hcho"].native_value == 0
    air.data.measure["Toluene"] = 1.2
    await import_module("custom_components.venta.devices.150").async_setup_sensor(
        air, add
    )
    assert "toluene" in {e.entity_description.key for e in add.call_args.args[0]}


async def test_led_scale_and_restoration(air):
    light = AirSenseLight(air)
    assert light.brightness == 204 and light.is_on
    assert light.icon == "mdi:led-strip-variant"
    await light.async_turn_off()
    air.api.device.set_settings.assert_awaited_with({"LedBrightness": "0"}, air)
    air.data.settings["LedBrightness"] = "0"
    assert not light.is_on
    await light.async_turn_on()
    air.api.device.set_settings.assert_awaited_with({"LedBrightness": "80"}, air)
    await light.async_turn_on(brightness=128)
    air.api.device.set_settings.assert_awaited_with({"LedBrightness": "50"}, air)


async def test_settings_write_verified_before_save(mock_device):
    mock_device.api_definition = next(
        d for d in API_DEFINITIONS if d.status.url == "sensordata.json"
    )
    mock_device._strategy = MagicMock()
    mock_device._strategy.send_action = AsyncMock(
        side_effect=[
            {"Settings": {"LedBrightness": "0"}},
            {"Settings": {"LedBrightness": "0"}},
        ]
    )
    coordinator = MagicMock()
    coordinator.async_request_refresh = AsyncMock()
    await mock_device.set_settings({"LedBrightness": "0"}, coordinator)
    assert mock_device._strategy.send_action.await_args_list == [
        call(
            "POST",
            "settings.json",
            {"action": "setVariable", "settings": {"LedBrightness": "0"}},
        ),
        call("POST", "settings.json", {"action": "saveSettings"}),
    ]
    coordinator.async_request_refresh.assert_awaited_once()
    mock_device._strategy.send_action.reset_mock(side_effect=True)
    mock_device._strategy.send_action.return_value = {
        "Settings": {"LedBrightness": "80"}
    }
    with pytest.raises(ValueError):
        await mock_device.set_settings({"LedBrightness": "0"}, coordinator)
    assert mock_device._strategy.send_action.await_count == 1


@pytest.mark.parametrize("model", ["100", "150"])
@pytest.mark.parametrize("value", [0, 42.5])
async def test_airsense_voc_ppb_without_rescaling(air, model, value):
    air.data.measure["Voc"] = value
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_sensor(
        air, add
    )
    sensors = {e.entity_description.key: e for e in add.call_args.args[0]}
    voc = sensors["voc"]
    assert voc.native_value == value
    assert voc.native_unit_of_measurement == UnitOfRatio.PARTS_PER_BILLION
    assert voc.device_class is SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS
    assert "toluene" not in sensors
    assert all(e.entity_category is None for e in sensors.values())
    assert (
        not {"sensor_status", "pm_1_0_raw", "pm_2_5_raw", "pm_10_raw"} & sensors.keys()
    )
    if model == "100":
        assert set(sensors) == {"temperature", "humidity", "voc"}


@pytest.mark.parametrize("model", ["100", "150"])
@pytest.mark.parametrize("supported", [False, True])
async def test_airsense_led_capability(air, model, supported):
    if not supported:
        air.data.settings.pop("LedBrightness")
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_light(
        air, add
    )
    if supported:
        assert isinstance(add.call_args.args[0][0], AirSenseLight)
    else:
        add.assert_not_called()


@pytest.mark.parametrize(
    ("unit", "options", "expected"),
    [
        (None, {"sensor.private": {"suggested_unit_of_measurement": None}}, True),
        (None, {"sensor": {"unit_of_measurement": "ppm"}}, False),
        ("ppb", {}, False),
    ],
)
def test_voc_unit_migration_preserves_user_choice(air, unit, options, expected):
    registry = MagicMock()
    registry.async_get_entity_id.return_value = "sensor.airsense_voc"
    registry.async_get.return_value = MagicMock(
        unit_of_measurement=unit, options=options
    )
    with patch("custom_components.venta.airsense.er.async_get", return_value=registry):
        migrate_voc_unit(air)
    assert registry.async_update_entity_options.called is expected
    if expected:
        registry.async_update_entity_options.assert_called_once_with(
            "sensor.airsense_voc",
            "sensor.private",
            {"suggested_unit_of_measurement": "ppb"},
        )
        registry.async_update_entity.assert_called_once_with(
            "sensor.airsense_voc", unit_of_measurement="ppb"
        )
