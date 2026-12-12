"""Tests for the AH902 and AP902 maintenance countdowns."""

from __future__ import annotations

import importlib
from typing import Any
from unittest.mock import MagicMock

import pytest

from custom_components.venta.const import (
    ATTR_DISC_ION_TIME_TO_REPLACE,
    ATTR_HEPA_FILTER_LIFETIME,
    ATTR_TIME_TO_CLEAN,
    ATTR_TIME_TO_SERVICE,
)
from custom_components.venta.utils import (
    HEPA_FILTER_LIFETIME_FALLBACK,
    venta_hepa_days_left,
    venta_remaining_days,
)
from custom_components.venta.venta import VentaData

AH902 = "12"
AP902 = "11"


async def _sensors(device: str, data: VentaData) -> dict[str, Any]:
    coordinator = MagicMock()
    coordinator.data = data
    coordinator.api.device.mac = "AA"
    module = importlib.import_module(f"custom_components.venta.devices.{device}")
    entities: list[Any] = []
    await module.async_setup_sensor(coordinator, entities.extend)
    return {e.entity_description.key: e for e in entities}


def _data(info: dict[str, int], action: dict[str, int] | None = None) -> VentaData:
    return VentaData(info=info, action=action or {})


# Readings from https://github.com/Michsior14/ha-venta/issues/84, compared to the app
AH902_READINGS = [
    pytest.param(
        _data(
            {"FilterT": 37191, "DiscIonT": 2324, "CleaningT": 23289, "ServiceT": 2324},
            {"FiltLifetime": 52800},
        ),
        {
            ATTR_HEPA_FILTER_LIFETIME: 109,
            ATTR_DISC_ION_TIME_TO_REPLACE: 84,
            ATTR_TIME_TO_CLEAN: 103,
            ATTR_TIME_TO_SERVICE: 6,
        },
        id="ah902-1",
    ),
    pytest.param(
        _data(
            {"FilterT": 1154, "DiscIonT": 2307, "CleaningT": 2257, "ServiceT": 2307},
            {"FiltLifetime": 52800},
        ),
        {
            ATTR_HEPA_FILTER_LIFETIME: 359,
            ATTR_DISC_ION_TIME_TO_REPLACE: 84,
            ATTR_TIME_TO_CLEAN: 176,
            ATTR_TIME_TO_SERVICE: 6,
        },
        id="ah902-2",
    ),
]


@pytest.mark.parametrize(("data", "expected"), AH902_READINGS)
async def test_ah902_countdowns_match_the_app(
    data: VentaData, expected: dict[str, int]
) -> None:
    """Test the AH902 sensors show the same days as the Venta app."""
    sensors = await _sensors(AH902, data)

    assert {key: sensors[key].native_value for key in expected} == expected


async def test_ap902_filter_matches_the_app() -> None:
    """Test the AP902 filter countdown, which does not report its lifetime."""
    sensors = await _sensors(AP902, _data({"FilterT": 29005}))

    assert sensors[ATTR_HEPA_FILTER_LIFETIME].native_value == 166


@pytest.mark.parametrize("device", [AH902, AP902])
async def test_hepa_sensor_is_a_countdown_in_days(device: str) -> None:
    """Test the HEPA sensor is a daily countdown with its own name."""
    sensor = (await _sensors(device, _data({})))[ATTR_HEPA_FILTER_LIFETIME]

    assert sensor.native_unit_of_measurement == "d"
    assert sensor.entity_description.state_class is None
    assert sensor.entity_description.translation_key == "hepa_filter_time_to_replace"
    assert sensor.native_value is None


async def test_counters_are_unknown_when_missing() -> None:
    """Test missing counters give unknown values instead of errors."""
    sensors = await _sensors(AH902, VentaData())

    assert all(
        sensors[key].native_value is None
        for key in (
            ATTR_DISC_ION_TIME_TO_REPLACE,
            ATTR_TIME_TO_CLEAN,
            ATTR_TIME_TO_SERVICE,
            ATTR_HEPA_FILTER_LIFETIME,
        )
    )


class TestRemainingDays:
    """Tests for venta_remaining_days."""

    def test_rounds_up(self) -> None:
        """Test partial days count as a whole day."""
        assert venta_remaining_days(2324, 14, 5) == 6

    def test_exact_day_boundary(self) -> None:
        """Test no rounding happens on a full day."""
        assert venta_remaining_days(288, 14, 5) == 13
        assert venta_remaining_days(0, 14, 5) == 14

    def test_never_negative(self) -> None:
        """Test an overdue interval stops at zero."""
        assert venta_remaining_days(14 * 288, 14, 5) == 0
        assert venta_remaining_days(99999, 14, 5) == 0

    @pytest.mark.parametrize("value", [None, -1])
    def test_invalid_counter(self, value: int | None) -> None:
        """Test a missing or negative counter is unknown."""
        assert venta_remaining_days(value, 14, 5) is None


class TestHepaDaysLeft:
    """Tests for venta_hepa_days_left."""

    def test_uses_reported_lifetime(self) -> None:
        """Test the device lifetime is preferred over the fallback."""
        assert venta_hepa_days_left(0, 1440) == 10

    @pytest.mark.parametrize("lifetime", [None, 0, -5])
    def test_falls_back_when_lifetime_is_missing(self, lifetime: int | None) -> None:
        """Test the inferred lifetime is used when the device does not report one."""
        assert venta_hepa_days_left(29005, lifetime) == venta_hepa_days_left(
            29005, HEPA_FILTER_LIFETIME_FALLBACK
        )

    def test_never_negative(self) -> None:
        """Test a worn out filter stops at zero."""
        assert venta_hepa_days_left(60000, 52800) == 0

    @pytest.mark.parametrize("filter_time", [None, -1])
    def test_invalid_counter(self, filter_time: int | None) -> None:
        """Test a missing or negative counter is unknown."""
        assert venta_hepa_days_left(filter_time, 52800) is None
