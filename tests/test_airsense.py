"""AirSense firmware capability and settings regression tests."""

import asyncio
from datetime import timedelta
from importlib import import_module
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from aiohttp import ClientConnectionError
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfRatio

from custom_components.venta.airsense import AirSenseLight
from custom_components.venta.airsense_device import (
    AIRSENSE_API_DEFINITION_ID,
    AirSenseDevice,
)
from custom_components.venta.venta import (
    API_DEFINITIONS,
    VentaData,
    VentaDeviceNotReadyError,
)


@pytest.fixture
def air_device(mock_session):
    """Use the production AirSense device for settings tests."""
    return AirSenseDevice(
        "192.168.1.100", timedelta(seconds=10), AIRSENSE_API_DEFINITION_ID, mock_session
    )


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


async def test_settings_write_verified_before_save(air_device):
    air_device.api_definition = next(
        d for d in API_DEFINITIONS if d.status.url == "sensordata.json"
    )
    air_device._strategy = MagicMock()
    air_device._strategy.send_action = AsyncMock(
        side_effect=[
            {"Settings": {"LedBrightness": "0"}},
            {"Settings": {"LedBrightness": "0"}},
        ]
    )
    coordinator = MagicMock()
    coordinator.async_request_refresh = AsyncMock()
    await air_device.set_settings({"LedBrightness": "0"}, coordinator)
    assert air_device._strategy.send_action.await_args_list == [
        call(
            "POST",
            "settings.json",
            {"action": "setVariable", "settings": {"LedBrightness": "0"}},
        ),
        call("POST", "settings.json", {"action": "saveSettings"}),
    ]
    coordinator.async_request_refresh.assert_awaited_once()
    air_device._strategy.send_action.reset_mock(side_effect=True)
    air_device._strategy.send_action.return_value = {
        "Settings": {"LedBrightness": "80"}
    }
    with pytest.raises(ValueError):
        await air_device.set_settings({"LedBrightness": "50"}, coordinator)
    assert air_device._strategy.send_action.await_count == 1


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
    assert voc.entity_description.translation_key == "voc"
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


@pytest.fixture
def writable_air(mock_coordinator, air_device):
    """Use a real settings writer with a device that confirms its LED state."""
    device = mock_coordinator.api.device = air_device
    device.api_definition = next(
        d for d in API_DEFINITIONS if d.status.url == "sensordata.json"
    )
    physical = {"LedBrightness": "80", "LedColor0": "00FFFF"}
    device._settings = dict(physical)
    device._settings_loaded = True
    mock_coordinator.data = VentaData(settings=dict(physical))
    mock_coordinator.async_request_refresh = AsyncMock()

    async def send(method, url, payload):
        await asyncio.sleep(0)
        if payload["action"] == "setVariable":
            physical.update(payload["settings"])
        return {"Settings": dict(physical)}

    device._strategy = MagicMock()
    device._strategy.send_action = AsyncMock(side_effect=send)
    return mock_coordinator, physical


async def test_led_commands_without_a_followup_poll(writable_air):
    """Rapid changes publish confirmed state even while refresh is deferred."""
    coordinator, physical = writable_air
    light = AirSenseLight(coordinator)
    await light.async_turn_off()
    assert not light.is_on
    assert coordinator.data.settings["LedColor0"] == "00FFFF"
    coordinator.async_set_updated_data.assert_called_once_with(coordinator.data)
    await light.async_turn_on()
    assert light.is_on and physical["LedBrightness"] == "80"
    await light.async_turn_on(brightness=128)
    await light.async_turn_off()
    await light.async_turn_on()
    assert light.brightness == 128 and physical["LedBrightness"] == "50"
    writes = coordinator.api.device._strategy.send_action
    assert writes.await_count == 10
    await light.async_turn_on(brightness=128)
    assert writes.await_count == 10


async def test_overlapping_led_commands_preserve_order(writable_air):
    """An on call arriving during an off write must still reach the device."""
    coordinator, physical = writable_air
    device = coordinator.api.device
    started, release = asyncio.Event(), asyncio.Event()
    send = device._strategy.send_action.side_effect

    async def blocked_send(method, url, payload):
        if payload.get("settings", {}).get("LedBrightness") == "0":
            started.set()
            await release.wait()
        return await send(method, url, payload)

    device._strategy.send_action.side_effect = blocked_send
    light = AirSenseLight(coordinator)
    off = asyncio.create_task(light.async_turn_off())
    await started.wait()
    on = asyncio.create_task(light.async_turn_on(brightness=204))
    release.set()
    await asyncio.gather(off, on)
    assert physical["LedBrightness"] == "80" and light.is_on
    assert device._strategy.send_action.await_count == 4


async def test_writer_compares_confirmed_settings_under_lock(writable_air):
    """Concurrent writes compare the latest confirmation after taking the lock."""
    coordinator, physical = writable_air
    device = coordinator.api.device
    await asyncio.gather(
        device.set_settings({"LedBrightness": "0"}, coordinator),
        device.set_settings({"LedBrightness": "80"}, coordinator),
    )
    assert physical["LedBrightness"] == "80"
    assert device._strategy.send_action.await_count == 4


async def test_failed_poll_retains_confirmed_led_state(writable_air):
    """A failed settings GET cannot undo a verified LED command."""
    coordinator, physical = writable_air
    device = coordinator.api.device

    async def read(method, url):
        if url == "settings.json":
            raise ClientConnectionError("temporary failure")
        return {"Header": {"DeviceType": 150}, "Measure": {"Voc": 42}}

    device._strategy.get_status = AsyncMock(side_effect=read)
    light = AirSenseLight(coordinator)
    await light.async_turn_off()
    coordinator.data = await device.status()
    assert not light.is_on
    await light.async_turn_on()
    assert light.is_on and physical["LedBrightness"] == "80"
    assert device._strategy.send_action.await_count == 4


@pytest.mark.parametrize("model", ["100", "150"])
@pytest.mark.parametrize(
    "failed_read", [None, {}, {"Settings": None}, ClientConnectionError()]
)
async def test_failed_initial_settings_read_retries_discovery(
    mock_coordinator, air_device, model, failed_read
):
    """Retry setup after unknown capabilities, then discover the supported light."""
    device = mock_coordinator.api.device = air_device
    device.api_definition = next(
        d for d in API_DEFINITIONS if d.status.url == "sensordata.json"
    )
    device._strategy = MagicMock()
    settings_reads = iter([failed_read, {"Settings": {"LedBrightness": "80"}}])

    async def read(method, url):
        if url == "settings.json":
            result = next(settings_reads)
            if isinstance(result, Exception):
                raise result
            return result
        return {"Header": {"MacAdress": "AA", "DeviceType": int(model)}}

    device._strategy.get_status = AsyncMock(side_effect=read)
    with pytest.raises(VentaDeviceNotReadyError):
        await device.init()
    mock_coordinator.data = await device.status()
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_light(
        mock_coordinator, add
    )
    assert isinstance(add.call_args.args[0][0], AirSenseLight)


@pytest.mark.parametrize("model", ["100", "150"])
async def test_successful_settings_read_without_led_is_unsupported(
    mock_coordinator, air_device, model
):
    """An explicit response without brightness does not create a light."""
    device = mock_coordinator.api.device = air_device
    device.api_definition = next(
        d for d in API_DEFINITIONS if d.status.url == "sensordata.json"
    )
    device._strategy = MagicMock()
    device._strategy.get_status = AsyncMock(
        side_effect=[{"Measure": {"Voc": 42}}, {"Settings": {}}]
    )
    mock_coordinator.data = await device.status()
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_light(
        mock_coordinator, add
    )
    add.assert_not_called()
