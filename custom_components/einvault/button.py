"""Provide one-press actions on EinVault devices."""

import asyncio
from time import monotonic
from uuid import uuid4

from homeassistant.components.button import ButtonEntity, ButtonEntityDescription
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import JsonRecord
from .const import DOMAIN
from .coordinator import EinVaultConfigEntry, EinVaultCoordinator
from .device import companion_device_info, instance_device_info
from .services import async_write_action

_RETRY_WINDOW = 60
_REFRESH = ButtonEntityDescription(
    key="refresh", translation_key="refresh", icon="mdi:sync"
)
_WALK = ButtonEntityDescription(
    key="walk_30_minutes", translation_key="walk_30_minutes", icon="mdi:dog-side"
)
_ACTIVITY = ButtonEntityDescription(key="custom_activity", icon="mdi:paw")
_QUICK_LOG = ButtonEntityDescription(key="quick_log", icon="mdi:lightning-bolt")


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EinVaultConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the instance button and discover pet actions on each update."""
    coordinator = entry.runtime_data
    async_add_entities([EinVaultButton(entry, _REFRESH)])
    added: set[tuple[str, str, str | None]] = set()

    @callback
    def async_discover_buttons() -> None:
        entities = []
        for pet_id, pet in coordinator.data.companions.items():
            buttons = [(_WALK, None)] if pet.supports_walks else []
            buttons.extend(
                (_ACTIVITY, item_id) for item_id in coordinator.data.custom_activities
            )
            buttons.extend(
                (_QUICK_LOG, item_id)
                for item_id, quick_log in coordinator.data.quick_logs.items()
                if pet_id in quick_log["companionIds"]
            )
            for description, item_id in buttons:
                key = (pet_id, description.key, item_id)
                if key not in added:
                    added.add(key)
                    entities.append(EinVaultButton(entry, description, pet_id, item_id))
        if entities:
            async_add_entities(entities)

    async_discover_buttons()
    entry.async_on_unload(coordinator.async_add_listener(async_discover_buttons))


class EinVaultButton(CoordinatorEntity[EinVaultCoordinator], ButtonEntity):
    """Run a single refresh or write for an EinVault device."""

    _attr_has_entity_name = True

    def __init__(
        self,
        entry: EinVaultConfigEntry,
        description: ButtonEntityDescription,
        pet_id: str | None = None,
        item_id: str | None = None,
    ) -> None:
        """Associate the button with an existing EinVault device."""
        super().__init__(entry.runtime_data)
        self.entity_description = description
        self._entry = entry
        self._pet_id = pet_id
        self._item_id = item_id
        self._attr_unique_id = ":".join(
            part for part in (entry.entry_id, pet_id, description.key, item_id) if part
        )
        self._attr_device_info = (
            instance_device_info(entry)
            if pet_id is None
            else companion_device_info(
                entry, pet_id, self.coordinator.data.companions[pet_id].name
            )
        )
        if preset := self._preset:
            self._attr_name = preset["name"]
        self._press_lock = asyncio.Lock()
        self._retry: tuple[str, float] | None = None

    @property
    def _preset(self) -> JsonRecord | None:
        if self._item_id is None:
            return None
        if self.entity_description == _ACTIVITY:
            return self.coordinator.data.custom_activities.get(self._item_id)
        quick_log = self.coordinator.data.quick_logs.get(self._item_id)
        if quick_log is not None and self._pet_id in quick_log["companionIds"]:
            return quick_log
        return None

    @property
    def name(self) -> str | None:
        """Keep a preset's EinVault name."""
        if preset := self._preset:
            return preset["name"]
        return super().name

    @property
    def available(self) -> bool:
        """Keep refresh usable and disable unavailable pet presets."""
        if self._pet_id is None:
            return True
        pet = self.coordinator.data.companions.get(self._pet_id)
        if not super().available or pet is None:
            return False
        if self.entity_description == _WALK:
            return pet.supports_walks
        return self._preset is not None

    async def async_press(self) -> None:
        """Execute just the action requested by this press."""
        if self._pet_id is None:
            await self.coordinator.async_request_refresh()
            return

        if self.entity_description == _WALK:
            action, data = "log_walk", {"duration_minutes": 30}
        elif self.entity_description == _ACTIVITY:
            action, data = (
                "log_activity",
                {
                    "type": "other",
                    "custom_activity_id": self._item_id,
                },
            )
        else:
            action, data = "run_quick_log", {"quick_log_id": self._item_id}

        if self._press_lock.locked():
            raise HomeAssistantError(
                translation_domain=DOMAIN, translation_key="write_in_progress"
            )
        async with self._press_lock:
            key = (
                self._retry[0]
                if self._retry and monotonic() < self._retry[1]
                else uuid4().hex
            )
            self._retry = None
            try:
                await async_write_action(
                    self.hass,
                    self._entry,
                    self._pet_id,
                    action,
                    {**data, "idempotency_key": key},
                )
            except HomeAssistantError as err:
                if err.translation_key == "write_unconfirmed":
                    self._retry = (key, monotonic() + _RETRY_WINDOW)
                raise
