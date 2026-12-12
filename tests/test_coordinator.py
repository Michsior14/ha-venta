"""Tests for the Venta data update coordinator and device readiness."""

from __future__ import annotations

from datetime import timedelta
from json import JSONDecodeError
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from aiohttp import ClientConnectionError
from homeassistant.helpers.update_coordinator import UpdateFailed

from custom_components.venta.venta import (
    STALE_DATA_TIMEOUT,
    VentaData,
    VentaDataUpdateCoordinator,
    VentaDevice,
    VentaDeviceNotReadyError,
)

GOOD = VentaData(header={"MacAdress": "AA"}, action={"Power": True})
EMPTY = VentaData(is_empty=True)


def _coordinator(
    responses: list[VentaData | Exception], interval: int = 10
) -> VentaDataUpdateCoordinator:
    """Create a coordinator, bypassing the Home Assistant constructor."""
    coordinator = VentaDataUpdateCoordinator.__new__(VentaDataUpdateCoordinator)
    coordinator.api = MagicMock()
    coordinator.api.device.host = "192.168.1.100"
    coordinator.api.device.update_interval = timedelta(seconds=interval)
    coordinator.api.async_update = AsyncMock(side_effect=responses)
    coordinator.data = VentaData()
    coordinator._last_update = 1000.0
    return coordinator


async def _update(coordinator: VentaDataUpdateCoordinator, now: float) -> VentaData:
    with patch("custom_components.venta.venta.monotonic", return_value=now):
        return await coordinator._async_update_data()


class TestCoordinatorStaleData:
    """Tests for handling empty responses."""

    async def test_good_data_is_stored(self) -> None:
        """Test a good response replaces the data."""
        coordinator = _coordinator([GOOD])

        assert await _update(coordinator, 1010.0) is GOOD
        assert coordinator._last_update == 1010.0

    async def test_empty_response_keeps_old_data(self) -> None:
        """Test sporadic empty responses keep the last data."""
        coordinator = _coordinator([GOOD, EMPTY])
        await _update(coordinator, 1010.0)

        assert await _update(coordinator, 1010.0 + STALE_DATA_TIMEOUT) is GOOD

    async def test_long_silence_makes_device_unavailable(self) -> None:
        """Test no data for too long raises UpdateFailed."""
        coordinator = _coordinator([GOOD, EMPTY])
        await _update(coordinator, 1010.0)

        with pytest.raises(UpdateFailed):
            await _update(coordinator, 1010.0 + STALE_DATA_TIMEOUT + 1)

    async def test_long_scan_interval_tolerates_empty_polls(self) -> None:
        """Test the window grows with the scan interval."""
        coordinator = _coordinator([GOOD, EMPTY, EMPTY], interval=600)
        await _update(coordinator, 1010.0)

        assert await _update(coordinator, 1010.0 + 600) is GOOD
        with pytest.raises(UpdateFailed):
            await _update(coordinator, 1010.0 + 3 * 600 + 1)

    async def test_recovers_after_failure(self) -> None:
        """Test a good response after a long silence recovers the device."""
        coordinator = _coordinator([EMPTY, GOOD, EMPTY])
        with pytest.raises(UpdateFailed):
            await _update(coordinator, 1000.0 + STALE_DATA_TIMEOUT + 1)

        recovered = 2000.0
        assert await _update(coordinator, recovered) is GOOD
        assert await _update(coordinator, recovered + 10) is GOOD

    async def test_malformed_response_keeps_old_data(self) -> None:
        """Test a non-JSON response is handled like an empty one."""
        coordinator = _coordinator(
            [GOOD, JSONDecodeError("bad json", "", 0), JSONDecodeError("bad", "", 0)]
        )
        await _update(coordinator, 1010.0)

        assert await _update(coordinator, 1020.0) is GOOD
        with pytest.raises(UpdateFailed):
            await _update(coordinator, 1010.0 + STALE_DATA_TIMEOUT + 1)

    async def test_connection_error_fails(self) -> None:
        """Test connection errors still fail the update immediately."""
        coordinator = _coordinator([ClientConnectionError()])

        with pytest.raises(UpdateFailed):
            await _update(coordinator, 1001.0)


class TestDeviceNotReady:
    """Tests for VentaDevice.init without data."""

    async def test_init_without_data_raises(self) -> None:
        """Test init fails when the device does not answer."""
        device = VentaDevice("192.168.1.100", timedelta(seconds=10), None)
        device.status = AsyncMock(return_value=EMPTY)

        with pytest.raises(VentaDeviceNotReadyError):
            await device.init()

        assert device.mac is None
