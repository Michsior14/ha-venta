"""The Venta integration."""

from __future__ import annotations

import asyncio
import logging
from datetime import timedelta
from json import JSONDecodeError

from aiohttp import ClientConnectionError
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import (
    CONF_API_VERSION,
    CONF_HOST,
    CONF_MAC,
    CONF_SCAN_INTERVAL,
    Platform,
    UnitOfRatio,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .airsense_device import AIRSENSE_API_DEFINITION_ID, AirSenseDevice
from .config_flow import ConfigVersion
from .const import CONF_API_DEFINITION_ID, DEFAULT_SCAN_INTERVAL, DOMAIN
from .venta import (
    API_DEFINITIONS,
    VentaApi,
    VentaApiVersion,
    VentaDataUpdateCoordinator,
    VentaDevice,
    VentaDeviceNotReadyError,
)

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.HUMIDIFIER,
    Platform.SENSOR,
    Platform.LIGHT,
    Platform.SELECT,
    Platform.BINARY_SENSOR,
    Platform.SWITCH,
]


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Set up Venta from a config entry."""
    conf = entry.data
    if entry.unique_id is None:
        hass.config_entries.async_update_entry(entry, unique_id=conf[CONF_MAC])

    api = await venta_api_setup(
        hass,
        conf[CONF_HOST],
        timedelta(seconds=conf.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)),
        conf[CONF_API_DEFINITION_ID],
    )
    if not api:
        return False

    coordinator = VentaDataUpdateCoordinator(hass, api)

    await coordinator.async_config_entry_first_refresh()

    hass.data.setdefault(DOMAIN, {})
    hass.data[DOMAIN][entry.entry_id] = coordinator

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_on_unload(entry.add_update_listener(async_update_options))

    return True


async def async_unload_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Unload a config entry."""
    if unload_ok := await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        hass.data[DOMAIN].pop(entry.entry_id)

    return unload_ok


async def venta_api_setup(
    hass: HomeAssistant,
    host: str,
    update_interval: timedelta,
    api_definition_id: str,
) -> VentaApi | None:
    """Create a Venta instance only once."""
    session = async_get_clientsession(hass)
    try:
        async with asyncio.timeout(10):
            device_class = (
                AirSenseDevice
                if api_definition_id == AIRSENSE_API_DEFINITION_ID
                else VentaDevice
            )
            device = device_class(host, update_interval, api_definition_id, session)
            await device.init()
    except asyncio.TimeoutError as err:
        _LOGGER.debug("Connection to %s timed out", host, exc_info=err)
        raise ConfigEntryNotReady from err
    except (ClientConnectionError, VentaDeviceNotReadyError, JSONDecodeError) as err:
        _LOGGER.debug("Unable to connect to %s", host, exc_info=err)
        raise ConfigEntryNotReady from err
    except Exception as err:  # pylint: disable=broad-except
        _LOGGER.error("Unexpected error creating device %s", host, exc_info=err)
        return None

    api = VentaApi(device)

    return api


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Migrate old entry."""
    _LOGGER.debug("Migrating from version %s", entry.version)

    if entry.version == ConfigVersion.V1:
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_API_VERSION: VentaApiVersion.V2.value},
            version=ConfigVersion.V2,
        )
    if entry.version == ConfigVersion.V2:
        hass.config_entries.async_update_entry(entry, version=ConfigVersion.V3)
    if entry.version == ConfigVersion.V3:
        api_version = entry.data[CONF_API_VERSION]
        api_definition = [
            api for api in API_DEFINITIONS if api.version.value == api_version
        ][0]
        hass.config_entries.async_update_entry(
            entry,
            data={**entry.data, CONF_API_DEFINITION_ID: api_definition.id},
            version=ConfigVersion.V4,
        )

    if entry.version == ConfigVersion.V4:
        if entry.data.get(CONF_API_DEFINITION_ID) == AIRSENSE_API_DEFINITION_ID:
            registry = er.async_get(hass)
            for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
                if (
                    entity.domain != "sensor"
                    or not entity.unique_id.endswith("-voc")
                    or entity.unit_of_measurement is not None
                    or "unit_of_measurement" in entity.options.get("sensor", {})
                ):
                    continue
                registry.async_update_entity_options(
                    entity.entity_id,
                    "sensor.private",
                    {
                        **entity.options.get("sensor.private", {}),
                        "suggested_unit_of_measurement": UnitOfRatio.PARTS_PER_BILLION,
                    },
                )
                registry.async_update_entity(
                    entity.entity_id, unit_of_measurement=UnitOfRatio.PARTS_PER_BILLION
                )
        hass.config_entries.async_update_entry(entry, version=ConfigVersion.V5)

    _LOGGER.debug("Migration to version %s successful", entry.version)

    return True


async def async_update_options(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Update options."""
    await hass.config_entries.async_reload(entry.entry_id)
