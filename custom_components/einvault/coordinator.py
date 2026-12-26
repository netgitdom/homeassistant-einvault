"""Poll and summarize the data used by the sensors."""

import logging
from dataclasses import dataclass, field
from datetime import UTC, date, datetime, timedelta
from typing import TYPE_CHECKING

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_SCAN_INTERVAL, UnitOfMass
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.translation import async_get_translations
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util
from homeassistant.util.unit_conversion import MassConverter

from .api import MAX_OFFSET, PAGE_SIZE, EinVaultApiError, EinVaultClient, JsonRecord
from .const import (
    ACTIVITY_LANGUAGE_AUTO,
    CONF_ACTIVITY_LANGUAGE,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    WEIGHT_UNITS,
)

if TYPE_CHECKING:
    from .history import EinVaultHistory

_LOGGER = logging.getLogger(__name__)

type SensorValue = str | int | float | datetime | date | None
type SensorAttributes = dict[str, str | int | list[str] | list[JsonRecord]]
type EinVaultConfigEntry = ConfigEntry[EinVaultCoordinator]
ACTIVITY_PREVIEW_SIZE = 20
_RECENT_DOSE_LIMIT = 5
_ACTIVITY_RECHECK_INTERVAL = timedelta(days=1)
type LatestActivities = dict[str, tuple[datetime, JsonRecord]]


@dataclass(slots=True)
class _ActivityBackfill:
    """Keep the per-pet progress of searches beyond recent activity pages."""

    offset: int
    searched: set[str]
    found: LatestActivities = field(default_factory=dict)
    previous: LatestActivities = field(default_factory=dict)
    recheck_at: datetime | None = None


@dataclass(slots=True)
class CompanionData:
    """Display data for one companion."""

    name: str
    supports_walks: bool
    values: dict[str, SensorValue]
    attributes: dict[str, SensorAttributes]
    species: str = "other"


@dataclass(slots=True)
class EinVaultData:
    """The latest successful snapshot."""

    companions: dict[str, CompanionData]
    synced_at: datetime
    custom_activities: dict[str, JsonRecord] = field(default_factory=dict)
    quick_logs: dict[str, JsonRecord] = field(default_factory=dict)


def _timestamp(value: str) -> datetime:
    timestamp = dt_util.parse_datetime(value)
    if timestamp is None or timestamp.tzinfo is None:
        raise ValueError("Invalid EinVault timestamp")
    return timestamp


def medication_dose_store(
    hass: HomeAssistant, entry_id: str
) -> Store[dict[str, list[JsonRecord]]]:
    """Keep the doses observed per pet across Home Assistant restarts."""
    return Store(
        hass,
        1,
        f"{DOMAIN}.medication_doses.{entry_id}",
        private=True,
        atomic_writes=True,
    )


def _merge_recent_doses(
    previous: list[JsonRecord], observed: list[tuple[datetime, JsonRecord]]
) -> list[JsonRecord]:
    latest = {
        medication["id"]: (given_at.astimezone(UTC).isoformat(), medication["name"])
        for given_at, medication in observed
    }
    doses = {
        (dose["medication_id"], dose["given_at"]): {
            **dose,
            "name": latest[dose["medication_id"]][1],
        }
        for dose in previous
        if dose["medication_id"] in latest
        and dose["given_at"] <= latest[dose["medication_id"]][0]
    }
    for medication_id, (when, name) in latest.items():
        doses[medication_id, when] = {
            "medication_id": medication_id,
            "name": name,
            "given_at": when,
        }
    return sorted(doses.values(), key=lambda dose: dose["given_at"], reverse=True)[
        :_RECENT_DOSE_LIMIT
    ]


class EinVaultCoordinator(DataUpdateCoordinator[EinVaultData]):
    """Maintain one polled snapshot per configured EinVault instance."""

    def __init__(
        self, hass: HomeAssistant, entry: EinVaultConfigEntry, client: EinVaultClient
    ) -> None:
        """Set up polling with the selected interval."""
        self.client = client
        self.history: EinVaultHistory | None = None
        self._dose_store = medication_dose_store(hass, entry.entry_id)
        self._recent_doses: dict[str, list[JsonRecord]] = {}
        self.reminder_retries: dict[str, tuple[str, float]] = {}
        self._activity_backfill: dict[str, _ActivityBackfill] = {}
        self._activity_language = entry.options.get(
            CONF_ACTIVITY_LANGUAGE, ACTIVITY_LANGUAGE_AUTO
        )
        self._activity_translations: dict[str, str] = {}
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
        )

    async def _async_setup(self) -> None:
        self._recent_doses = await self._dose_store.async_load() or {}
        language = self._activity_language
        if language == ACTIVITY_LANGUAGE_AUTO:
            language = self.hass.config.language
        translations = await async_get_translations(
            self.hass, language, "entity", {DOMAIN}
        )
        prefix = f"component.{DOMAIN}.entity.sensor.last_activity."
        self._activity_translations = {
            key.removeprefix(prefix): value
            for key, value in translations.items()
            if key.startswith(prefix)
        }

    def invalidate_activity_backfill(self, pet_id: str) -> None:
        """Search again for older last-activity values after a correction."""
        self._activity_backfill.pop(pet_id, None)

    async def _async_update_data(self) -> EinVaultData:
        try:
            return await self._async_fetch_snapshot()
        except EinVaultApiError as err:
            if err.status == 401:
                raise ConfigEntryAuthFailed(
                    "EinVault token is no longer valid"
                ) from err
            if err.status == 429:
                raise UpdateFailed(
                    "EinVault rate limit reached", retry_after=60
                ) from err
            raise UpdateFailed(str(err)) from err
        except KeyError, TypeError, ValueError:
            raise UpdateFailed("Unexpected EinVault response fields") from None

    async def _async_fetch_snapshot(self) -> EinVaultData:
        companions = await self.client.async_get_list("companions", "companions")
        pet_ids = {pet["id"] for pet in companions}
        self._activity_backfill = {
            pet_id: backfill
            for pet_id, backfill in self._activity_backfill.items()
            if pet_id in pet_ids
        }
        if not companions:
            if self._recent_doses:
                await self._dose_store.async_save({})
                self._recent_doses = {}
            return EinVaultData({}, dt_util.utcnow())

        activities = await self.client.async_get_list(
            "custom-activities", "customActivities"
        )
        quick_logs = await self.client.async_get_list("quick-logs", "quickLogs")
        activity_names = {activity["id"]: activity["name"] for activity in activities}
        reminders = [
            row
            async for row in self.client.async_iter_records(
                "reminders", "reminders", status="due"
            )
        ]
        medications = await self.client.async_get_list(
            "medications", "medications", status="all"
        )

        now = dt_util.utcnow()
        pets: dict[str, CompanionData] = {}
        recent_doses = {}
        for companion in companions:
            pet_id = companion["id"]
            pet_name = companion["name"]
            species = companion["species"]
            supports_walks = species in {"dog", "cat"}
            values, attributes = await self._async_activities(
                pet_id, supports_walks, activity_names, now
            )
            values["profile"] = pet_name
            weights = await self.client.async_get_list(
                "weight", "entries", companionId=pet_id, limit=1
            )
            if weights:
                weight = weights[0]
                values["weight"] = MassConverter.convert(
                    weight["weight"], WEIGHT_UNITS[weight["unit"]], UnitOfMass.KILOGRAMS
                )
                values["weight_date"] = dt_util.as_local(
                    _timestamp(weight["recordedAt"])
                ).date()
                if notes := weight.get("notes"):
                    attributes["weight"] = {"notes": notes}

            pet_reminders = [
                {
                    "id": reminder["id"],
                    "title": reminder["title"],
                    "type": reminder["type"],
                    "due_at": reminder["dueAt"],
                    "description": reminder.get("description"),
                }
                for reminder in reminders
                if reminder["companionId"] == pet_id
            ]
            attributes["open_reminders"] = {"reminders": pet_reminders}
            values["open_reminders"] = len(pet_reminders)
            values["next_reminder"] = min(
                (_timestamp(reminder["due_at"]) for reminder in pet_reminders),
                default=None,
            )
            pet_medications = [
                medication
                for medication in medications
                if medication["companionId"] == pet_id
            ]
            attributes["last_medication"] = {
                "medications": [
                    {"id": medication["id"], "name": medication["name"]}
                    for medication in pet_medications
                    if medication["active"]
                ]
            }
            observed_doses = [
                (_timestamp(medication["lastGiven"]["at"]), medication)
                for medication in pet_medications
                if medication["lastGiven"] is not None
            ]
            doses = _merge_recent_doses(
                self._recent_doses.get(pet_id, []), observed_doses
            )
            attributes["last_medication"]["recent_doses"] = doses
            if doses:
                recent_doses[pet_id] = doses

            latest_medication = max(
                observed_doses, key=lambda dose: dose[0], default=None
            )
            values["last_medication"] = None
            if latest_medication:
                values["last_medication"], medication = latest_medication
                attributes["last_medication"]["medication_name"] = medication["name"]
                for key in ("dose", "instructions"):
                    if detail := medication.get(key):
                        attributes["last_medication"][key] = detail
            pets[pet_id] = CompanionData(
                pet_name, supports_walks, values, attributes, species
            )

        if recent_doses != self._recent_doses:
            await self._dose_store.async_save(recent_doses)
            self._recent_doses = recent_doses

        return EinVaultData(
            pets,
            dt_util.utcnow(),
            {
                row["id"]: {
                    "id": row["id"],
                    "name": row["name"],
                    "has_duration": row["hasDuration"],
                }
                for row in activities
                if not row["archived"]
            },
            {row["id"]: row for row in quick_logs},
        )

    async def _async_activities(
        self,
        pet_id: str,
        supports_walks: bool,
        activity_names: dict[str, str],
        now: datetime,
    ) -> tuple[dict[str, SensorValue], dict[str, SensorAttributes]]:
        today = dt_util.as_local(now).date()
        needed = {"meal", "play", "treat"}
        if supports_walks:
            needed.add("walk")
        latest: LatestActivities = {}
        values: dict[str, SensorValue] = {}
        attributes: dict[str, SensorAttributes] = {}
        today_preview: list[JsonRecord] = []
        activities_today = 0
        meals_today = 0
        walks_today = 0
        walk_minutes = 0
        missing_walk_duration = False
        offset = 0

        async for record in self.client.async_iter_records(
            "logs", "events", companionId=pet_id
        ):
            offset += 1
            timestamp = _timestamp(record["loggedAt"])
            if timestamp > now:
                continue
            activity_type = record["type"]
            is_today = dt_util.as_local(timestamp).date() == today
            first = "last_activity" not in values
            preview = is_today and len(today_preview) < ACTIVITY_PREVIEW_SIZE
            if first or preview:
                name = activity_names.get(record["customActivityId"]) or (
                    self._activity_translations.get(
                        f"state.{activity_type}", activity_type
                    )
                )
                details: SensorAttributes = {"logged_at": timestamp.isoformat()}
                if notes := record.get("notes"):
                    details["notes"] = notes
                if (duration := record["durationMinutes"]) is not None:
                    details["duration_minutes"] = duration
                if subtypes := record.get("subtypes"):
                    details["subtypes"] = [
                        self._activity_translations.get(
                            f"state_attributes.subtypes.state.{subtype}", subtype
                        )
                        for subtype in subtypes
                    ]
                if preview:
                    today_preview.append(
                        {"name": name, "duration_minutes": duration, **details}
                    )
                if first:
                    values["last_activity"] = name
                    values["last_activity_time"] = timestamp
                    attributes["last_activity"] = {
                        "activity_type": activity_type,
                        **details,
                    }
            if activity_type in needed:
                latest.setdefault(activity_type, (timestamp, record))

            if not is_today:
                if needed <= latest.keys():
                    self._activity_backfill.pop(pet_id, None)
                    break
                if offset % PAGE_SIZE == 0:
                    older = await self._async_find_older_activities(
                        pet_id, needed - latest.keys(), offset, now
                    )
                    for kind, activity in older.items():
                        latest.setdefault(kind, activity)
                    break
                continue
            activities_today += 1
            if activity_type == "meal":
                meals_today += 1
            elif activity_type == "walk":
                walks_today += 1
                if record["durationMinutes"] is None:
                    missing_walk_duration = True
                else:
                    walk_minutes += record["durationMinutes"]
        else:
            self._activity_backfill.pop(pet_id, None)

        values["meals_today"] = meals_today
        values["activities_today"] = activities_today
        attributes["activities_today"] = {"activities": today_preview}
        for activity_type, key in (
            ("meal", "last_meal"),
            ("play", "last_play"),
            ("treat", "last_treat"),
            ("walk", "last_walk"),
        ):
            if activity_type in latest:
                values[key] = latest[activity_type][0]
        if supports_walks:
            values["walks_today"] = walks_today
            values["walk_minutes_today"] = (
                None if missing_walk_duration else walk_minutes
            )
            if "walk" in latest:
                values["last_walk_duration"] = latest["walk"][1]["durationMinutes"]
        return values, attributes

    async def _async_find_older_activities(
        self, pet_id: str, needed: set[str], recent_offset: int, now: datetime
    ) -> LatestActivities:
        """Search one older page per poll and periodically verify the cached result."""
        search = self._activity_backfill.get(pet_id)
        if search is None:
            search = self._activity_backfill[pet_id] = _ActivityBackfill(
                recent_offset, needed
            )
        elif not needed <= search.searched or (
            search.recheck_at is not None
            and (now >= search.recheck_at or search.offset < recent_offset)
        ):
            search = self._activity_backfill[pet_id] = _ActivityBackfill(
                recent_offset, needed, previous=search.previous
            )
        elif search.recheck_at is not None:
            return search.previous
        search.offset = max(search.offset, recent_offset)
        has_more = False
        if search.offset <= MAX_OFFSET:
            rows, has_more = await self.client.async_get_page(
                "logs", "events", search.offset, companionId=pet_id
            )
            search.offset += len(rows)
            for record in rows:
                activity_type = record["type"]
                if activity_type in search.searched:
                    timestamp = _timestamp(record["loggedAt"])
                    if timestamp <= now:
                        search.found.setdefault(activity_type, (timestamp, record))
        if needed <= search.found.keys() or not has_more or search.offset > MAX_OFFSET:
            search.previous, search.found = search.found, {}
            search.recheck_at = now + _ACTIVITY_RECHECK_INTERVAL
        return {**search.previous, **search.found}
