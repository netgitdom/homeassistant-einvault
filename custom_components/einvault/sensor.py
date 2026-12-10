"""Expose the latest EinVault snapshot as Home Assistant sensors."""

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import CONF_DEVICE_ID, EntityCategory, UnitOfMass, UnitOfTime
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .coordinator import (
    EinVaultConfigEntry,
    EinVaultCoordinator,
    SensorAttributes,
    SensorValue,
)
from .device import companion_device_info, instance_device_info

_TIMESTAMP = SensorDeviceClass.TIMESTAMP
_DURATION = SensorDeviceClass.DURATION
_MINUTES = UnitOfTime.MINUTES

PET_SENSORS = (
    SensorEntityDescription(key="profile", translation_key="profile", icon="mdi:paw"),
    SensorEntityDescription(
        key=CONF_DEVICE_ID,
        translation_key="device_id",
        entity_category=EntityCategory.DIAGNOSTIC,
        icon="mdi:identifier",
    ),
    SensorEntityDescription(key="last_activity", translation_key="last_activity"),
    SensorEntityDescription(
        key="last_activity_time",
        translation_key="last_activity_time",
        device_class=_TIMESTAMP,
    ),
    SensorEntityDescription(
        key="last_meal", translation_key="last_meal", device_class=_TIMESTAMP
    ),
    SensorEntityDescription(key="meals_today", translation_key="meals_today"),
    SensorEntityDescription(key="activities_today", translation_key="activities_today"),
    SensorEntityDescription(
        key="weight",
        translation_key="weight",
        device_class=SensorDeviceClass.WEIGHT,
        native_unit_of_measurement=UnitOfMass.KILOGRAMS,
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="weight_date",
        translation_key="weight_date",
        device_class=SensorDeviceClass.DATE,
    ),
    SensorEntityDescription(
        key="last_play", translation_key="last_play", device_class=_TIMESTAMP
    ),
    SensorEntityDescription(
        key="last_treat", translation_key="last_treat", device_class=_TIMESTAMP
    ),
    SensorEntityDescription(
        key="last_medication",
        translation_key="last_medication",
        device_class=_TIMESTAMP,
    ),
    SensorEntityDescription(key="open_reminders", translation_key="open_reminders"),
    SensorEntityDescription(
        key="next_reminder", translation_key="next_reminder", device_class=_TIMESTAMP
    ),
)

WALK_SENSORS = (
    SensorEntityDescription(
        key="last_walk", translation_key="last_walk", device_class=_TIMESTAMP
    ),
    SensorEntityDescription(key="walks_today", translation_key="walks_today"),
    SensorEntityDescription(
        key="walk_minutes_today",
        translation_key="walk_minutes_today",
        device_class=_DURATION,
        native_unit_of_measurement=_MINUTES,
    ),
    SensorEntityDescription(
        key="last_walk_duration",
        translation_key="last_walk_duration",
        device_class=_DURATION,
        native_unit_of_measurement=_MINUTES,
    ),
)

SYNC_SENSOR = SensorEntityDescription(
    key="last_sync",
    translation_key="last_sync",
    device_class=_TIMESTAMP,
    entity_category=EntityCategory.DIAGNOSTIC,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: EinVaultConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up current companions and discover new ones on later updates."""
    coordinator = entry.runtime_data
    async_add_entities(
        [
            EinVaultSensor(
                coordinator, SYNC_SENSOR, entry.entry_id, instance_device_info(entry)
            )
        ]
    )
    added: set[tuple[str, str]] = set()

    @callback
    def async_discover_companions() -> None:
        entities = []
        for pet_id, companion in coordinator.data.companions.items():
            identifier = f"{entry.entry_id}:{pet_id}"
            device = companion_device_info(entry, pet_id, companion.name)
            descriptions = (
                PET_SENSORS + WALK_SENSORS if companion.supports_walks else PET_SENSORS
            )
            for description in descriptions:
                key = (pet_id, description.key)
                if key not in added:
                    added.add(key)
                    entities.append(
                        EinVaultSensor(
                            coordinator, description, identifier, device, pet_id
                        )
                    )
        if entities:
            async_add_entities(entities)

    async_discover_companions()
    entry.async_on_unload(coordinator.async_add_listener(async_discover_companions))


class EinVaultSensor(CoordinatorEntity[EinVaultCoordinator], SensorEntity):
    """A sensor backed by one field of a successful snapshot."""

    _attr_has_entity_name = True
    _unrecorded_attributes = frozenset({"activities", "recent_doses", "reminders"})

    def __init__(
        self,
        coordinator: EinVaultCoordinator,
        description: SensorEntityDescription,
        identifier: str,
        device: DeviceInfo,
        pet_id: str | None = None,
    ) -> None:
        """Associate the sensor with a stable device identifier."""
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{identifier}:{description.key}"
        self._attr_device_info = device
        self._pet_id = pet_id

    @property
    def available(self) -> bool:
        """Become unavailable when the API no longer returns the companion."""
        if self.entity_description.key == CONF_DEVICE_ID:
            return self.native_value is not None
        data = self.coordinator.data
        if not super().available or data is None:
            return False
        if self._pet_id is None:
            return True
        companion = data.companions.get(self._pet_id)
        return companion is not None and (
            companion.supports_walks or self.entity_description not in WALK_SENSORS
        )

    @property
    def native_value(self) -> SensorValue:
        """Read the current state from Home Assistant or the coordinator."""
        if self.entity_description.key == CONF_DEVICE_ID:
            return self.registry_entry.device_id if self.registry_entry else None
        data = self.coordinator.data
        if data is None:
            return None
        if self._pet_id is None:
            return data.synced_at
        if companion := data.companions.get(self._pet_id):
            return companion.values.get(self.entity_description.key)
        return None

    @property
    def extra_state_attributes(self) -> SensorAttributes | None:
        """Expose the details associated with this sensor."""
        data = self.coordinator.data
        if data is None:
            return None
        if self._pet_id is None:
            attributes: SensorAttributes = {
                "custom_activities": list(data.custom_activities.values())
            }
            if history := self.coordinator.history:
                attributes["history_status"] = history.state
                attributes["weight_history"] = history.statistic_ids()
                if history.snapshot:
                    attributes["history_synced_at"] = history.snapshot["synced_at"]
            return attributes
        if companion := data.companions.get(self._pet_id):
            return companion.attributes.get(self.entity_description.key)
        return None
