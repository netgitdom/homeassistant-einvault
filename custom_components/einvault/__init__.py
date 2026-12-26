"""The EinVault integration."""

from pathlib import Path

from homeassistant.components import websocket_api
from homeassistant.components.frontend import add_extra_js_url
from homeassistant.components.http import StaticPathConfig
from homeassistant.const import CONF_TOKEN, CONF_URL, Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType
from homeassistant.loader import async_get_integration

from .api import EinVaultClient
from .const import CONF_HISTORY_SYNC, CONF_JOURNAL_START, DOMAIN
from .coordinator import (
    EinVaultConfigEntry,
    EinVaultCoordinator,
    medication_dose_store,
)
from .history import EinVaultHistory, history_store
from .services import (
    async_setup_services,
    websocket_activity_options,
    websocket_correction_records,
)

PLATFORMS = [Platform.SENSOR, Platform.TODO, Platform.BUTTON]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register actions and offer the example dashboard in the frontend."""
    async_setup_services(hass)
    if "frontend" in hass.config.components:
        websocket_api.async_register_command(hass, websocket_activity_options)
        websocket_api.async_register_command(hass, websocket_correction_records)
        await hass.http.async_register_static_paths(
            [
                StaticPathConfig(
                    f"/einvault/{filename}",
                    str(Path(__file__).with_name(filename)),
                    False,
                )
                for filename in ("dashboard.js", "activity-dialog.js")
            ]
        )
        integration = await async_get_integration(hass, DOMAIN)
        add_extra_js_url(hass, f"/einvault/dashboard.js?v={integration.version}")
    return True


async def async_setup_entry(hass: HomeAssistant, entry: EinVaultConfigEntry) -> bool:
    """Load a configured EinVault instance."""
    client = EinVaultClient(
        async_get_clientsession(hass), entry.data[CONF_URL], entry.data[CONF_TOKEN]
    )
    coordinator = EinVaultCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()
    if entry.options.get(CONF_HISTORY_SYNC, False):
        coordinator.history = EinVaultHistory(
            hass, entry.entry_id, client, entry.options.get(CONF_JOURNAL_START)
        )
    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    if coordinator.history is not None:
        entry.async_create_background_task(
            hass, coordinator.history.async_run(), f"{DOMAIN} history sync"
        )
    return True


async def async_unload_entry(hass: HomeAssistant, entry: EinVaultConfigEntry) -> bool:
    """Unload the entities for this instance."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)


async def async_remove_entry(hass: HomeAssistant, entry: EinVaultConfigEntry) -> None:
    """Remove the local archive and observed doses with the configuration entry."""
    await history_store(hass, entry.entry_id).async_remove()
    await medication_dose_store(hass, entry.entry_id).async_remove()
