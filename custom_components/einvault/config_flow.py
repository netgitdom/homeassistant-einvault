"""Configure an EinVault instance."""

from __future__ import annotations

from typing import Any

import probatio
from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlowWithReload,
)
from homeassistant.const import CONF_SCAN_INTERVAL, CONF_TOKEN, CONF_URL, UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    DateSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
    TextSelector,
    TextSelectorConfig,
    TextSelectorType,
)
from yarl import URL

from .api import EinVaultApiError, EinVaultClient
from .const import (
    ACTIVITY_LANGUAGE_AUTO,
    CONF_ACTIVITY_LANGUAGE,
    CONF_BROWSER_URL,
    CONF_HISTORY_SYNC,
    CONF_JOURNAL_START,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)

TOKEN_SELECTOR = TextSelector(TextSelectorConfig(type=TextSelectorType.PASSWORD))
USER_SCHEMA = probatio.Schema(
    {
        probatio.Required(CONF_URL): TextSelector(
            TextSelectorConfig(type=TextSelectorType.URL)
        ),
        probatio.Required(CONF_TOKEN): TOKEN_SELECTOR,
    }
)
REAUTH_SCHEMA = probatio.Schema({probatio.Required(CONF_TOKEN): TOKEN_SELECTOR})


def _normalize_url(value: str) -> URL:
    url = URL(value.strip())
    if (
        url.scheme not in {"http", "https"}
        or not url.host
        or url.user is not None
        or url.password is not None
        or url.query_string
        or url.fragment
    ):
        raise ValueError("Invalid EinVault URL")
    return url.with_path(url.raw_path.rstrip("/"), encoded=True)


class EinVaultConfigFlow(ConfigFlow, domain=DOMAIN):
    """Set up or reauthenticate a local EinVault instance."""

    async def _async_validate(self, url: str, token: str) -> str | None:
        if not token:
            return "invalid_auth"

        client = EinVaultClient(async_get_clientsession(self.hass), url, token)
        try:
            await client.async_get_list("companions", "companions")
            await client.async_get_list("reminders", "reminders", status="due", limit=1)
        except EinVaultApiError as err:
            return {
                401: "invalid_auth",
                403: "insufficient_scope",
                429: "rate_limited",
            }.get(err.status, "cannot_connect")
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Validate the API URL and the token before creating an entry."""
        errors: dict[str, str] = {}
        if user_input is not None:
            try:
                url = _normalize_url(user_input[CONF_URL])
            except ValueError:
                errors[CONF_URL] = "invalid_url"
            else:
                address = str(url).rstrip("/")
                self._async_abort_entries_match({CONF_URL: address})
                token = user_input[CONF_TOKEN].strip()
                if error := await self._async_validate(address, token):
                    errors["base"] = error
                else:
                    self._async_abort_entries_match({CONF_URL: address})
                    return self.async_create_entry(
                        title=f"EinVault ({url.raw_authority})",
                        data={CONF_URL: address, CONF_TOKEN: token},
                    )

        return self.async_show_form(
            step_id="user", data_schema=USER_SCHEMA, errors=errors
        )

    async def async_step_reauth(self, entry_data: dict[str, Any]) -> ConfigFlowResult:
        """Start the flow for a replacement token."""
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Check the replacement token against the stored instance."""
        entry = self._get_reauth_entry()
        errors: dict[str, str] = {}
        if user_input is not None:
            token = user_input[CONF_TOKEN].strip()
            if error := await self._async_validate(entry.data[CONF_URL], token):
                errors["base"] = error
            else:
                return self.async_update_reload_and_abort(
                    entry, data_updates={CONF_TOKEN: token}
                )

        return self.async_show_form(
            step_id="reauth_confirm", data_schema=REAUTH_SCHEMA, errors=errors
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> EinVaultOptionsFlow:
        """Create the polling options flow."""
        return EinVaultOptionsFlow()


class EinVaultOptionsFlow(OptionsFlowWithReload):
    """Update polling and activity display options."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Configure polling, the browser link, and optional history."""
        errors: dict[str, str] = {}
        if user_input is not None:
            browser_url = user_input.get(CONF_BROWSER_URL, "").strip()
            options = {
                CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                CONF_ACTIVITY_LANGUAGE: user_input.get(
                    CONF_ACTIVITY_LANGUAGE, ACTIVITY_LANGUAGE_AUTO
                ),
                CONF_HISTORY_SYNC: user_input.get(CONF_HISTORY_SYNC, False),
            }
            if journal_start := user_input.get(CONF_JOURNAL_START):
                options[CONF_JOURNAL_START] = journal_start
            if browser_url:
                try:
                    options[CONF_BROWSER_URL] = str(_normalize_url(browser_url))
                except ValueError:
                    errors[CONF_BROWSER_URL] = "invalid_url"
            if not errors:
                return self.async_create_entry(data=options)

        return self.async_show_form(
            step_id="init",
            errors=errors,
            data_schema=self.add_suggested_values_to_schema(
                probatio.Schema(
                    {
                        probatio.Required(
                            CONF_SCAN_INTERVAL,
                            default=self.config_entry.options.get(
                                CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL
                            ),
                        ): NumberSelector(
                            NumberSelectorConfig(
                                min=1,
                                mode=NumberSelectorMode.BOX,
                                step=1,
                                unit_of_measurement=UnitOfTime.SECONDS,
                            )
                        ),
                        probatio.Required(
                            CONF_ACTIVITY_LANGUAGE,
                            default=self.config_entry.options.get(
                                CONF_ACTIVITY_LANGUAGE, ACTIVITY_LANGUAGE_AUTO
                            ),
                        ): SelectSelector(
                            SelectSelectorConfig(
                                options=[ACTIVITY_LANGUAGE_AUTO, "de", "en"],
                                mode=SelectSelectorMode.DROPDOWN,
                                translation_key=CONF_ACTIVITY_LANGUAGE,
                            )
                        ),
                        probatio.Required(
                            CONF_HISTORY_SYNC,
                            default=self.config_entry.options.get(
                                CONF_HISTORY_SYNC, False
                            ),
                        ): BooleanSelector(),
                        probatio.Optional(CONF_JOURNAL_START): DateSelector(),
                        probatio.Optional(CONF_BROWSER_URL): TextSelector(
                            TextSelectorConfig(type=TextSelectorType.URL)
                        ),
                    }
                ),
                user_input or self.config_entry.options,
            ),
        )
