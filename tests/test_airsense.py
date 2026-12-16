"""AirSense firmware capability and settings regression tests."""

import asyncio
from datetime import timedelta
from importlib import import_module
from json import JSONDecodeError
from unittest.mock import AsyncMock, MagicMock, call

import pytest
from aiohttp import ClientConnectionError
from homeassistant.components.sensor import SensorDeviceClass, SensorStateClass
from homeassistant.const import UnitOfRatio
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.restore_state import RestoredExtraData

from custom_components.venta.airsense import AirSenseLight
from custom_components.venta.airsense_device import (
    AIRSENSE_API_DEFINITION_ID,
    AirSenseDevice,
)
from custom_components.venta.venta import (
    API_DEFINITIONS,
    VentaData,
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
    assert sensors["voc"].native_value is None  # a false 0 reading, see issue #18
    assert sensors["co2"].native_value == 1500
    assert (
        sensors["voc"].device_class
        is SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS
    )
    assert sensors["voc"].native_unit_of_measurement == UnitOfRatio.PARTS_PER_BILLION
    assert sensors["voc"].state_class is SensorStateClass.MEASUREMENT
    assert sensors["voc"].unique_id == f"{air.api.device.mac}-voc"
    assert sensors["hcho"].native_value is None
    air.data.measure["Co2"] = 0
    await import_module("custom_components.venta.devices.150").async_setup_sensor(
        air, add
    )
    co2 = next(e for e in add.call_args.args[0] if e.entity_description.key == "co2")
    assert co2.native_value is None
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
@pytest.mark.parametrize(("value", "expected"), [(0, None), (42.5, 42.5)])
async def test_airsense_voc_ppb_without_rescaling(air, model, value, expected):
    air.data.measure["Voc"] = value
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_sensor(
        air, add
    )
    sensors = {e.entity_description.key: e for e in add.call_args.args[0]}
    voc = sensors["voc"]
    assert voc.entity_description.translation_key == "voc"
    assert voc.native_value == expected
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
async def test_airsense_led_capability(air, air_device, model, supported):
    air.api.device = air_device
    air_device._settings_loaded = True
    if not supported:
        air.data.settings.pop("LedBrightness")
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_light(
        air, add
    )
    air.async_add_listener.assert_not_called()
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
    assert writes.await_count == 12  # the cache may be outdated, so always write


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


def _settings_device(mock_coordinator, air_device, model, settings_reads):
    """Serve measurements normally and the given settings reads in order."""
    device = mock_coordinator.api.device = air_device
    device.api_definition = next(
        d for d in API_DEFINITIONS if d.status.url == "sensordata.json"
    )
    device._strategy = MagicMock()
    reads = iter(settings_reads)

    async def read(method, url):
        if url == "settings.json":
            result = next(reads)
            if isinstance(result, Exception):
                raise result
            return result
        return {
            "Header": {"MacAdress": "AA", "DeviceType": int(model)},
            "Measure": {"Voc": 42},
        }

    device._strategy.get_status = AsyncMock(side_effect=read)
    return device


@pytest.mark.parametrize("model", ["100", "150"])
@pytest.mark.parametrize(
    "failed_read",
    [
        None,
        ClientConnectionError(),
        asyncio.TimeoutError(),
        JSONDecodeError("bad", "", 0),
        {},
        {"Settings": None},
    ],
)
async def test_unreadable_settings_keep_measurements_and_retry_discovery(
    mock_coordinator, air_device, model, failed_read
):
    """Settings are optional: sensors work, and the light is added once readable."""
    device = _settings_device(
        mock_coordinator,
        air_device,
        model,
        [failed_read, {"Settings": {"LedBrightness": "80"}}],
    )
    await device.init()
    device._strategy.get_status.assert_awaited_once()  # measurements only
    mock_coordinator.data = await device.status()  # the first coordinator refresh
    assert mock_coordinator.data.measure == {"Voc": 42}
    assert mock_coordinator.data.settings == {}
    assert device.settings_supported is None
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_light(
        mock_coordinator, add
    )
    add.assert_not_called()
    discover = mock_coordinator.async_add_listener.call_args.args[0]
    unsub = mock_coordinator.async_add_listener.return_value
    discover()
    add.assert_not_called()
    unsub.assert_not_called()
    mock_coordinator.data = await device.status()
    discover()
    assert isinstance(add.call_args.args[0][0], AirSenseLight)
    unsub.assert_called_once_with()


@pytest.mark.parametrize("model", ["100", "150"])
@pytest.mark.parametrize("answer", [JSONDecodeError("bad", "", 0), {}])
async def test_firmware_without_settings_stays_usable(
    mock_coordinator, air_device, model, answer
):
    """Repeated definite answers mean no settings: no light, and no more reads."""
    device = _settings_device(mock_coordinator, air_device, model, [answer] * 3)

    def settings_reads() -> int:
        return sum(
            c.args[1] == "settings.json"
            for c in device._strategy.get_status.await_args_list
        )

    await device.init()
    assert settings_reads() == 0
    for _ in range(3):
        assert (await device.status()).measure == {"Voc": 42}
    assert device.settings_supported is False
    assert settings_reads() == 3
    mock_coordinator.data = await device.status()
    assert mock_coordinator.data.measure == {"Voc": 42}
    assert settings_reads() == 3
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_light(
        mock_coordinator, add
    )
    add.assert_not_called()
    mock_coordinator.async_add_listener.assert_not_called()


async def test_sporadic_bad_settings_reply_does_not_disable_light(
    mock_coordinator, air_device
):
    """A few bad replies in a row are not mistaken for missing support."""
    reads = [{}, {}, {"Settings": {"LedBrightness": "80"}}, {}, {}, {}, {}]
    device = _settings_device(mock_coordinator, air_device, "150", reads)
    for _ in reads:
        data = await device.status()
    assert device.settings_supported is True
    assert data.settings == {"LedBrightness": "80"}


async def test_slow_settings_do_not_block_measurements(
    mock_coordinator, air_device, monkeypatch
):
    """A hanging settings endpoint times out on its own."""
    monkeypatch.setattr(
        "custom_components.venta.airsense_device.SETTINGS_READ_TIMEOUT", 0.01
    )
    device = _settings_device(mock_coordinator, air_device, "150", [])
    read = device._strategy.get_status.side_effect

    async def slow(method, url):
        if url == "settings.json":
            await asyncio.sleep(10)
        return await read(method, url)

    device._strategy.get_status.side_effect = slow
    data = await asyncio.wait_for(device.status(), timeout=2)
    assert data.measure == {"Voc": 42} and data.settings == {}
    assert device.settings_supported is None


@pytest.mark.parametrize("model", ["100", "150"])
async def test_successful_settings_read_without_led_is_unsupported(
    mock_coordinator, air_device, model
):
    """An explicit response without brightness does not create a light."""
    device = _settings_device(mock_coordinator, air_device, model, [{"Settings": {}}])
    mock_coordinator.data = await device.status()
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_light(
        mock_coordinator, add
    )
    add.assert_not_called()
    mock_coordinator.async_add_listener.assert_not_called()


@pytest.mark.parametrize("model", ["100", "150"])
async def test_toluene_reports_ppb(air, model):
    """The optional Toluene sensor is a valid VOC sensor with a unit."""
    air.data.measure["Toluene"] = 1.2
    add = MagicMock()
    await import_module(f"custom_components.venta.devices.{model}").async_setup_sensor(
        air, add
    )
    toluene = next(
        e for e in add.call_args.args[0] if e.entity_description.key == "toluene"
    )
    assert toluene.native_unit_of_measurement == UnitOfRatio.PARTS_PER_BILLION
    assert toluene.device_class is SensorDeviceClass.VOLATILE_ORGANIC_COMPOUNDS_PARTS


@pytest.mark.parametrize(
    "error", [ValueError("rejected"), ClientConnectionError(), asyncio.TimeoutError()]
)
async def test_failed_led_write_is_reported_to_the_user(air, error):
    air.api.device.set_settings.side_effect = error
    light = AirSenseLight(air)
    with pytest.raises(HomeAssistantError):
        await light.async_turn_off()
    with pytest.raises(HomeAssistantError):
        await light.async_turn_on(brightness=10)


async def test_light_follows_brightness_changed_on_the_device(air):
    """The restored/last brightness tracks the device, not only HA commands."""
    light = AirSenseLight(air)
    light.async_write_ha_state = MagicMock()
    air.data.settings["LedBrightness"] = "30"
    light._handle_coordinator_update()
    air.data.settings["LedBrightness"] = "0"
    light._handle_coordinator_update()
    assert not light.is_on
    await light.async_turn_on()
    air.api.device.set_settings.assert_awaited_with({"LedBrightness": "30"}, air)


@pytest.mark.parametrize(
    ("device_percent", "stored", "expected"),
    [("0", 40, "40"), ("0", None, "80"), ("0", 500, "80"), ("60", 40, "60")],
)
async def test_last_brightness_is_restored_only_when_device_is_off(
    air, device_percent, stored, expected
):
    air.data.settings["LedBrightness"] = device_percent
    light = AirSenseLight(air)
    light.async_get_last_extra_data = AsyncMock(
        return_value=None
        if stored is None
        else RestoredExtraData({"last_brightness": stored})
    )
    await light.async_added_to_hass()
    assert light.extra_restore_state_data.as_dict() == {
        "last_brightness": int(expected)
    }
    if device_percent == "0":
        await light.async_turn_on()
        air.api.device.set_settings.assert_awaited_with(
            {"LedBrightness": expected}, air
        )


async def test_same_led_value_is_written_when_device_changed_behind_ha(writable_air):
    """The cache can be outdated, e.g. after a change in the Venta app."""
    coordinator, physical = writable_air
    physical["LedBrightness"] = "0"
    light = AirSenseLight(coordinator)
    await light.async_turn_on(brightness=204)
    assert physical["LedBrightness"] == "80"


async def test_failed_save_does_not_block_a_retry(writable_air):
    """A rejected save must not make the next identical command a no-op."""
    coordinator, physical = writable_air
    device = coordinator.api.device
    send = device._strategy.send_action.side_effect
    fail = {"save": True}

    async def flaky(method, url, payload):
        if payload["action"] == "saveSettings" and fail["save"]:
            fail["save"] = False
            return {"Settings": {"LedBrightness": "80"}}
        return await send(method, url, payload)

    device._strategy.send_action.side_effect = flaky
    light = AirSenseLight(coordinator)
    with pytest.raises(HomeAssistantError):
        await light.async_turn_off()
    assert light.is_on  # the cache is only updated by a confirmed save
    await light.async_turn_off()
    assert not light.is_on and physical["LedBrightness"] == "0"


@pytest.mark.parametrize("bad", [{}, {"LedBrightness": "x"}, {"LedBrightness": None}])
async def test_reply_without_valid_brightness_keeps_the_last_one(
    mock_coordinator, air_device, bad
):
    reads = [{"Settings": {"LedBrightness": "80"}}, {"Settings": bad}]
    device = _settings_device(mock_coordinator, air_device, "150", reads)
    await device.status()
    data = await device.status()
    assert data.settings == {"LedBrightness": "80"}
    mock_coordinator.data = data
    assert AirSenseLight(mock_coordinator).brightness == 204


async def test_invalid_first_brightness_does_not_create_a_light(
    mock_coordinator, air_device
):
    device = _settings_device(
        mock_coordinator, air_device, "150", [{"Settings": {"LedBrightness": "x"}}]
    )
    mock_coordinator.data = await device.status()
    assert mock_coordinator.data.settings == {}
    add = MagicMock()
    await import_module("custom_components.venta.devices.150").async_setup_light(
        mock_coordinator, add
    )
    add.assert_not_called()


async def test_light_is_unavailable_without_brightness(air):
    light = AirSenseLight(air)
    light.async_write_ha_state = MagicMock()
    air.data.settings.pop("LedBrightness")
    assert not light.available
    light._handle_coordinator_update()
    light.async_write_ha_state.assert_called_once()


@pytest.mark.parametrize("shape", [[], "settings", 5])
async def test_non_mapping_settings_read_keeps_measurements(
    mock_coordinator, air_device, shape
):
    device = _settings_device(
        mock_coordinator,
        air_device,
        "150",
        [{"Settings": {"LedBrightness": "80"}}, shape],
    )
    await device.status()
    data = await device.status()
    assert data.measure == {"Voc": 42}
    assert data.settings == {"LedBrightness": "80"}


@pytest.mark.parametrize("reply", [None, [], {"Settings": None}, {"Settings": []}])
@pytest.mark.parametrize("step", ["setVariable", "saveSettings"])
async def test_malformed_write_reply_is_a_rejected_write(writable_air, reply, step):
    coordinator, physical = writable_air
    device = coordinator.api.device
    send = device._strategy.send_action.side_effect

    async def malformed(method, url, payload):
        if payload["action"] == step:
            return reply
        return await send(method, url, payload)

    device._strategy.send_action.side_effect = malformed
    with pytest.raises(HomeAssistantError):
        await AirSenseLight(coordinator).async_turn_off()


async def test_stalled_write_times_out_and_releases_the_lock(writable_air, monkeypatch):
    monkeypatch.setattr(
        "custom_components.venta.airsense_device.SETTINGS_WRITE_TIMEOUT", 0.01
    )
    coordinator, physical = writable_air
    device = coordinator.api.device
    send = device._strategy.send_action.side_effect
    stall = {"on": True}

    async def stalled(method, url, payload):
        if stall["on"]:
            await asyncio.sleep(10)
        return await send(method, url, payload)

    device._strategy.send_action.side_effect = stalled
    light = AirSenseLight(coordinator)
    with pytest.raises(HomeAssistantError):
        await light.async_turn_off()
    stall["on"] = False
    await light.async_turn_off()
    assert physical["LedBrightness"] == "0"


async def test_polling_does_not_wait_for_a_pending_write(writable_air):
    coordinator, physical = writable_air
    device = coordinator.api.device
    started, release = asyncio.Event(), asyncio.Event()
    send = device._strategy.send_action.side_effect

    async def blocked(method, url, payload):
        started.set()
        await release.wait()
        return await send(method, url, payload)

    device._strategy.send_action.side_effect = blocked
    device._strategy.get_status = AsyncMock(
        return_value={"Header": {"DeviceType": 150}, "Measure": {"Voc": 42}}
    )
    write = asyncio.create_task(AirSenseLight(coordinator).async_turn_off())
    await started.wait()
    data = await asyncio.wait_for(device.status(), timeout=1)
    assert data.measure == {"Voc": 42}
    assert data.settings["LedBrightness"] == "80"
    assert device._strategy.get_status.await_count == 1  # no settings read
    release.set()
    await write


async def test_newer_observed_brightness_is_not_overwritten_by_a_finishing_command(air):
    light = AirSenseLight(air)
    light.async_write_ha_state = MagicMock()

    async def refresh_observes_30(settings, coordinator):
        air.data.settings["LedBrightness"] = "30"
        light._handle_coordinator_update()

    air.api.device.set_settings.side_effect = refresh_observes_30
    await light.async_turn_on(brightness=204)
    assert light.extra_restore_state_data.as_dict() == {"last_brightness": 30}


async def test_numeric_values_in_a_write_reply_are_accepted(writable_air):
    """Some firmware may report numbers instead of strings."""
    coordinator, physical = writable_air
    device = coordinator.api.device
    send = device._strategy.send_action.side_effect

    async def numeric(method, url, payload):
        reply = await send(method, url, payload)
        return {
            "Settings": {
                k: int(v) if v.isdigit() else v for k, v in reply["Settings"].items()
            }
        }

    device._strategy.send_action.side_effect = numeric
    light = AirSenseLight(coordinator)
    await light.async_turn_off()
    assert not light.is_on
    await light.async_turn_on(brightness=128)
    assert light.is_on and light.brightness == 128
