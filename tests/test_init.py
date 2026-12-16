"""Tests for Venta integration __init__ module."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from json import JSONDecodeError
from types import MappingProxyType
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import ClientConnectionError
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_VERSION,
    CONF_HOST,
    CONF_MAC,
    CONF_SCAN_INTERVAL,
)
from homeassistant.exceptions import ConfigEntryNotReady

from custom_components.venta import (
    async_migrate_entry,
    async_setup_entry,
    async_unload_entry,
    async_update_options,
    venta_api_setup,
)
from custom_components.venta.airsense_device import AIRSENSE_API_DEFINITION_ID
from custom_components.venta.config_flow import ConfigVersion
from custom_components.venta.const import CONF_API_DEFINITION_ID
from custom_components.venta.venta import VentaApiVersion, VentaDeviceNotReadyError


class TestVentaApiSetup:
    """Tests for venta_api_setup function."""

    async def test_successful_setup(self) -> None:
        """Test successful API setup."""
        hass = MagicMock()

        mock_device = MagicMock()
        mock_device.init = AsyncMock()

        with (
            patch("custom_components.venta.async_get_clientsession"),
            patch("custom_components.venta.VentaDevice", return_value=mock_device),
        ):
            result = await venta_api_setup(
                hass,
                "192.168.1.100",
                timedelta(seconds=10),
                "2/datastructure/datastructure",
            )

            assert result is not None
            mock_device.init.assert_called_once()

    async def test_device_without_data(self) -> None:
        """Test a device that returns no data makes the setup retry."""
        mock_device = MagicMock()
        mock_device.init = AsyncMock(side_effect=VentaDeviceNotReadyError())

        with (
            patch("custom_components.venta.async_get_clientsession"),
            patch("custom_components.venta.VentaDevice", return_value=mock_device),
            pytest.raises(ConfigEntryNotReady),
        ):
            await venta_api_setup(
                MagicMock(),
                "192.168.1.100",
                timedelta(seconds=10),
                "0/Complete/Action",
            )

    async def test_malformed_response(self) -> None:
        """Test a non-JSON response makes the setup retry."""
        mock_device = MagicMock()
        mock_device.init = AsyncMock(side_effect=JSONDecodeError("bad json", "", 0))

        with (
            patch("custom_components.venta.async_get_clientsession"),
            patch("custom_components.venta.VentaDevice", return_value=mock_device),
            pytest.raises(ConfigEntryNotReady),
        ):
            await venta_api_setup(
                MagicMock(),
                "192.168.1.100",
                timedelta(seconds=10),
                "2/datastructure/datastructure",
            )

    async def test_unknown_api_definition_does_not_retry(self) -> None:
        """Test an invalid stored api definition fails instead of retrying."""
        with patch("custom_components.venta.async_get_clientsession"):
            result = await venta_api_setup(
                MagicMock(),
                "192.168.1.100",
                timedelta(seconds=10),
                "9/unknown/unknown",
            )

        assert result is None

    async def test_timeout_error(self) -> None:
        """Test timeout during setup."""
        hass = MagicMock()

        mock_device = MagicMock()
        mock_device.init = AsyncMock(side_effect=asyncio.TimeoutError())

        with (
            patch("custom_components.venta.async_get_clientsession"),
            patch("custom_components.venta.VentaDevice", return_value=mock_device),
            pytest.raises(ConfigEntryNotReady),
        ):
            await venta_api_setup(
                hass,
                "192.168.1.100",
                timedelta(seconds=10),
                "2/datastructure/datastructure",
            )

    async def test_connection_error(self) -> None:
        """Test connection error during setup."""
        hass = MagicMock()

        mock_device = MagicMock()
        mock_device.init = AsyncMock(side_effect=ClientConnectionError())

        with (
            patch("custom_components.venta.async_get_clientsession"),
            patch("custom_components.venta.VentaDevice", return_value=mock_device),
            pytest.raises(ConfigEntryNotReady),
        ):
            await venta_api_setup(
                hass,
                "192.168.1.100",
                timedelta(seconds=10),
                "2/datastructure/datastructure",
            )

    async def test_unexpected_error(self) -> None:
        """Test unexpected error during setup."""
        hass = MagicMock()

        mock_device = MagicMock()
        mock_device.init = AsyncMock(side_effect=ValueError("Unexpected"))

        with (
            patch("custom_components.venta.async_get_clientsession"),
            patch("custom_components.venta.VentaDevice", return_value=mock_device),
        ):
            result = await venta_api_setup(
                hass,
                "192.168.1.100",
                timedelta(seconds=10),
                "2/datastructure/datastructure",
            )

            assert result is None


class TestAsyncSetupEntry:
    """Tests for async_setup_entry function."""

    async def test_successful_setup(self) -> None:
        """Test successful entry setup."""
        hass = MagicMock()
        hass.data = {}
        hass.config_entries.async_forward_entry_setups = AsyncMock()

        entry = MagicMock()
        entry.unique_id = "00:11:22:33:44:55"
        entry.entry_id = "test_entry"
        entry.data = {
            CONF_HOST: "192.168.1.100",
            CONF_MAC: "00:11:22:33:44:55",
            CONF_API_DEFINITION_ID: "2/datastructure/datastructure",
            CONF_SCAN_INTERVAL: 10,
        }

        mock_api = MagicMock()
        mock_coordinator = MagicMock()
        mock_coordinator.async_config_entry_first_refresh = AsyncMock()

        with (
            patch(
                "custom_components.venta.venta_api_setup",
                return_value=mock_api,
            ),
            patch(
                "custom_components.venta.VentaDataUpdateCoordinator",
                return_value=mock_coordinator,
            ),
        ):
            result = await async_setup_entry(hass, entry)

            assert result is True
            assert "venta" in hass.data
            assert entry.entry_id in hass.data["venta"]

    async def test_setup_failure(self) -> None:
        """Test entry setup failure."""
        hass = MagicMock()
        hass.data = {}

        entry = MagicMock()
        entry.unique_id = "00:11:22:33:44:55"
        entry.data = {
            CONF_HOST: "192.168.1.100",
            CONF_MAC: "00:11:22:33:44:55",
            CONF_API_DEFINITION_ID: "2/datastructure/datastructure",
        }

        with patch(
            "custom_components.venta.venta_api_setup",
            return_value=None,
        ):
            result = await async_setup_entry(hass, entry)

            assert result is False


class TestAsyncUnloadEntry:
    """Tests for async_unload_entry function."""

    async def test_successful_unload(self) -> None:
        """Test successful entry unload."""
        hass = MagicMock()
        hass.data = {"venta": {"test_entry": MagicMock()}}
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)

        entry = MagicMock()
        entry.entry_id = "test_entry"

        result = await async_unload_entry(hass, entry)

        assert result is True
        assert "test_entry" not in hass.data["venta"]

    async def test_unload_failure(self) -> None:
        """Test entry unload failure."""
        hass = MagicMock()
        hass.data = {"venta": {"test_entry": MagicMock()}}
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=False)

        entry = MagicMock()
        entry.entry_id = "test_entry"

        result = await async_unload_entry(hass, entry)

        assert result is False
        # Entry should still be present on failure
        assert "test_entry" in hass.data["venta"]


def _config_entry(version: int, data: dict[str, object]) -> ConfigEntry:
    """Create a real config entry, which forbids setting attributes directly."""
    return ConfigEntry(
        data=data,
        discovery_keys=MappingProxyType({}),
        domain="venta",
        minor_version=1,
        options={},
        source="user",
        subentries_data=None,
        title="Venta",
        unique_id=None,
        version=version,
    )


def _hass_updating_entries() -> MagicMock:
    """Create a hass whose async_update_entry updates the entry like the real one."""
    hass = MagicMock()

    def update_entry(
        entry: ConfigEntry,
        *,
        data: dict[str, object] | None = None,
        version: int | None = None,
    ) -> bool:
        if data is not None:
            object.__setattr__(entry, "data", MappingProxyType(data))
        if version is not None:
            object.__setattr__(entry, "version", version)
        return True

    hass.config_entries.async_update_entry.side_effect = update_entry
    return hass


class TestAsyncMigrateEntry:
    """Tests for async_migrate_entry function."""

    async def test_migrate_v1_to_v5(self) -> None:
        """Test migration from V1 to V5."""
        hass = _hass_updating_entries()
        entry = _config_entry(ConfigVersion.V1, {CONF_HOST: "192.168.1.100"})

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == ConfigVersion.V5
        assert entry.data[CONF_API_VERSION] == VentaApiVersion.V2.value
        assert entry.data[CONF_API_DEFINITION_ID] == "2/datastructure/datastructure"
        assert entry.data[CONF_HOST] == "192.168.1.100"

    async def test_migrate_v2_to_v5(self) -> None:
        """Test migration from V2 to V5."""
        hass = _hass_updating_entries()
        entry = _config_entry(
            ConfigVersion.V2, {CONF_HOST: "192.168.1.100", CONF_API_VERSION: 2}
        )

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == ConfigVersion.V5
        assert entry.data[CONF_API_DEFINITION_ID] == "2/datastructure/datastructure"

    async def test_migrate_v3_to_v5(self) -> None:
        """Test migration from V3 to V5."""
        hass = _hass_updating_entries()
        entry = _config_entry(
            ConfigVersion.V3, {CONF_HOST: "192.168.1.100", CONF_API_VERSION: 0}
        )

        result = await async_migrate_entry(hass, entry)

        assert result is True
        assert entry.version == ConfigVersion.V5
        assert entry.data[CONF_API_DEFINITION_ID] == "0/Complete/Action"

    async def test_current_version_is_untouched(self) -> None:
        """Test an up to date entry is not changed."""
        hass = _hass_updating_entries()
        entry = _config_entry(ConfigVersion.V5, {CONF_HOST: "192.168.1.100"})

        assert await async_migrate_entry(hass, entry) is True

        hass.config_entries.async_update_entry.assert_not_called()


class TestAsyncUpdateOptions:
    """Tests for async_update_options function."""

    async def test_update_options(self) -> None:
        """Test options update triggers reload."""
        hass = MagicMock()
        hass.config_entries.async_reload = AsyncMock()

        entry = MagicMock()
        entry.entry_id = "test_entry"

        await async_update_options(hass, entry)

        hass.config_entries.async_reload.assert_called_once_with("test_entry")


@pytest.mark.parametrize("key", ["voc", "toluene"])
@pytest.mark.parametrize(
    ("unit", "options", "expected"),
    [
        (None, {"sensor.private": {"suggested_unit_of_measurement": None}}, True),
        (None, {}, True),
        (None, {"sensor": {"unit_of_measurement": "ppm"}}, False),
        ("ppb", {}, False),
    ],
)
async def test_voc_config_migration_preserves_user_choice(key, unit, options, expected):
    """Migrate old VOC defaults once, preserving explicit user units."""
    hass = _hass_updating_entries()
    entry = _config_entry(
        ConfigVersion.V4, {CONF_API_DEFINITION_ID: AIRSENSE_API_DEFINITION_ID}
    )
    registry = MagicMock()
    voc = MagicMock(
        domain="sensor",
        unique_id=f"AA-{key}",
        entity_id=f"sensor.airsense_{key}",
        unit_of_measurement=unit,
        options=options,
    )
    other = MagicMock(domain="sensor", unique_id="AA-temperature")
    with (
        patch("custom_components.venta.er.async_get", return_value=registry),
        patch(
            "custom_components.venta.er.async_entries_for_config_entry",
            return_value=[voc, other],
        ),
    ):
        assert await async_migrate_entry(hass, entry)
        assert entry.version == ConfigVersion.V5
        assert registry.async_update_entity_options.called is expected
        if expected:
            registry.async_update_entity_options.assert_called_once_with(
                f"sensor.airsense_{key}",
                "sensor.private",
                {"suggested_unit_of_measurement": "ppb"},
            )
        registry.async_update_entity.assert_not_called()
        registry.reset_mock()
        assert await async_migrate_entry(hass, entry)
        registry.async_update_entity_options.assert_not_called()


@pytest.mark.parametrize("ready", [True, False])
async def test_airsense_setup_selects_specialized_device(ready):
    """Use the AirSense device and retry setup while capabilities are unknown."""
    device = MagicMock()
    device.init = AsyncMock(side_effect=None if ready else VentaDeviceNotReadyError())
    with (
        patch("custom_components.venta.async_get_clientsession"),
        patch(
            "custom_components.venta.AirSenseDevice", return_value=device
        ) as constructor,
    ):
        if ready:
            result = await venta_api_setup(
                MagicMock(),
                "192.168.1.100",
                timedelta(seconds=10),
                AIRSENSE_API_DEFINITION_ID,
            )
            assert result.device is device
        else:
            with pytest.raises(ConfigEntryNotReady):
                await venta_api_setup(
                    MagicMock(),
                    "192.168.1.100",
                    timedelta(seconds=10),
                    AIRSENSE_API_DEFINITION_ID,
                )
        constructor.assert_called_once()
        device.init.assert_awaited_once()
