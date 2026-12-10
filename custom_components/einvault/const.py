"""Constants for the EinVault integration."""

from homeassistant.const import UnitOfMass

DOMAIN = "einvault"
DEFAULT_SCAN_INTERVAL = 60
CONF_ACTIVITY_LANGUAGE = "activity_language"
CONF_BROWSER_URL = "browser_url"
ACTIVITY_LANGUAGE_AUTO = "auto"
CONF_HISTORY_SYNC = "history_sync"
CONF_JOURNAL_START = "journal_start_date"

WEIGHT_UNITS = {
    "kg": UnitOfMass.KILOGRAMS,
    "g": UnitOfMass.GRAMS,
    "lbs": UnitOfMass.POUNDS,
    "oz": UnitOfMass.OUNCES,
}
