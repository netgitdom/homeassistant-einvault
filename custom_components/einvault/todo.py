"""Expose open EinVault reminders as native Home Assistant to-do lists."""

from dataclasses import replace

from homeassistant.components.todo import (
    TodoItem,
    TodoItemStatus,
    TodoListEntity,
    TodoListEntityFeature,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

from .const import DOMAIN
from .coordinator import EinVaultConfigEntry, EinVaultCoordinator
from .device import companion_device_info
from .services import async_write_action


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EinVaultConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Create one reminder list per companion, including newly discovered pets."""
    coordinator = entry.runtime_data
    added: set[str] = set()

    @callback
    def async_discover_companions() -> None:
        pets = coordinator.data.companions
        new_pets = pets.keys() - added
        if new_pets:
            async_add_entities(
                EinVaultReminderList(entry, pet_id, pets[pet_id].name)
                for pet_id in sorted(new_pets)
            )
            added.update(new_pets)

    async_discover_companions()
    entry.async_on_unload(coordinator.async_add_listener(async_discover_companions))


class EinVaultReminderList(CoordinatorEntity[EinVaultCoordinator], TodoListEntity):
    """Display reminders and complete individual occurrences in EinVault."""

    _attr_has_entity_name = True
    _attr_translation_key = "reminders"
    _attr_supported_features = TodoListEntityFeature.UPDATE_TODO_ITEM

    def __init__(self, entry: EinVaultConfigEntry, pet_id: str, pet_name: str) -> None:
        """Associate the list with the existing pet device."""
        super().__init__(entry.runtime_data)
        self._entry = entry
        self._pet_id = pet_id
        identifier = f"{entry.entry_id}:{pet_id}"
        self._attr_unique_id = f"{identifier}:reminders"
        self._attr_device_info = companion_device_info(entry, pet_id, pet_name)

    @property
    def available(self) -> bool:
        """Become unavailable when the API no longer returns the companion."""
        return super().available and self._pet_id in self.coordinator.data.companions

    @property
    def todo_items(self) -> list[TodoItem] | None:
        """Read the same open reminders displayed by the companion sensor."""
        pet = self.coordinator.data.companions.get(self._pet_id)
        if pet is None:
            return None
        reminders = pet.attributes["open_reminders"]["reminders"]
        if not isinstance(reminders, list):
            return None
        return [
            TodoItem(
                uid=reminder["id"],
                summary=reminder["title"],
                status=TodoItemStatus.NEEDS_ACTION,
                due=dt_util.parse_datetime(reminder["due_at"]),
                description=reminder.get("description"),
            )
            for reminder in reminders
            if isinstance(reminder, dict)
        ]

    async def async_update_todo_item(self, item: TodoItem) -> None:
        """Accept completion of an open reminder and reject unsupported edits."""
        current = next(
            (
                reminder
                for reminder in self.todo_items or []
                if reminder.uid == item.uid
            ),
            None,
        )
        if current is None or item.uid is None:
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="unknown_reminder"
            )
        if item != replace(current, status=TodoItemStatus.COMPLETED):
            raise ServiceValidationError(
                translation_domain=DOMAIN, translation_key="reminder_completion_only"
            )
        await async_write_action(
            self.hass,
            self._entry,
            self._pet_id,
            "complete_reminder",
            {"reminder_id": item.uid},
        )
