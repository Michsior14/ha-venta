"""Tests for the translation files."""

from __future__ import annotations

import importlib
import json
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import pytest
from homeassistant.generated.languages import LANGUAGES

from custom_components.venta.venta import VentaDeviceType

COMPONENT = Path(__file__).parent.parent / "custom_components" / "venta"
TRANSLATIONS = COMPONENT / "translations"
PLATFORMS = ("binary_sensor", "humidifier", "sensor", "switch", "light", "select")
MODELS = [t for t in VentaDeviceType if t is not VentaDeviceType.UNKNOWN]


def _load(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text())


def _flatten(data: Any, prefix: str = "") -> dict[str, str]:  # noqa: ANN401
    if not isinstance(data, dict):
        return {prefix: data}
    flat: dict[str, str] = {}
    for key, value in data.items():
        flat.update(_flatten(value, f"{prefix}.{key}" if prefix else key))
    return flat


LANGUAGE_FILES = sorted(p for p in TRANSLATIONS.glob("*.json") if p.stem != "en")


def test_strings_match_english_translation() -> None:
    """Test strings.json is a copy of the english translation, the weblate source."""
    assert _load(COMPONENT / "strings.json") == _load(TRANSLATIONS / "en.json")


@pytest.mark.parametrize("path", LANGUAGE_FILES, ids=lambda p: p.stem)
def test_language_is_known_to_home_assistant(path: Path) -> None:
    """Test the file name is a language code Home Assistant loads."""
    assert path.stem in LANGUAGES


@pytest.mark.parametrize("path", LANGUAGE_FILES, ids=lambda p: p.stem)
def test_no_unknown_keys(path: Path) -> None:
    """Test translations do not contain keys that are missing in english."""
    english = _flatten(_load(TRANSLATIONS / "en.json"))

    assert set(_flatten(_load(path))) <= set(english)


@pytest.mark.parametrize("model", MODELS, ids=lambda m: m.name)
async def test_entity_names_are_translated(model: VentaDeviceType) -> None:
    """Test every translation key used by an entity exists in english."""
    english = _flatten(_load(TRANSLATIONS / "en.json"))
    module = importlib.import_module(f"custom_components.venta.devices.{model.value}")
    coordinator = MagicMock()
    coordinator.api.device.mac = "00:11:22:33:44:55"
    coordinator.api.device.action = AsyncMock()

    missing = []
    for platform in PLATFORMS:
        entities: list[Any] = []
        await getattr(module, f"async_setup_{platform}")(coordinator, entities.extend)
        for entity in entities:
            key = entity.entity_description.translation_key
            if f"entity.{platform}.{key}.name" not in english:
                missing.append(f"{platform}.{key}")

    assert not missing
