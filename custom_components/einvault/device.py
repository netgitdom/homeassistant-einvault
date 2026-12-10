"""Share device registry metadata across EinVault platforms."""

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_URL
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo

from .const import CONF_BROWSER_URL, DOMAIN


def instance_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Describe the configured EinVault instance."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title,
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=entry.options.get(CONF_BROWSER_URL) or entry.data[CONF_URL],
    )


def companion_device_info(entry: ConfigEntry, pet_id: str, name: str) -> DeviceInfo:
    """Identify a pet consistently and expose the EinVault link on its device."""
    return DeviceInfo(
        identifiers={(DOMAIN, f"{entry.entry_id}:{pet_id}")},
        name=name,
        manufacturer="EinVault",
        configuration_url=entry.options.get(CONF_BROWSER_URL) or entry.data[CONF_URL],
    )
