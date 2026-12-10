"""Synchronize documented EinVault records into a local Home Assistant archive."""

import asyncio
import logging
from collections import defaultdict
from datetime import UTC, date, datetime, time, timedelta, tzinfo
from statistics import mean
from typing import NotRequired, TypedDict
from urllib.parse import quote

from homeassistant.components.recorder import get_instance
from homeassistant.components.recorder.models import (
    StatisticData,
    StatisticMeanType,
    StatisticMetaData,
)
from homeassistant.components.recorder.statistics import (
    async_add_external_statistics,
    async_list_statistic_ids,
)
from homeassistant.const import UnitOfMass
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.storage import Store
from homeassistant.util import dt as dt_util
from homeassistant.util import slugify
from homeassistant.util.unit_conversion import MassConverter

from .api import EinVaultApiError, EinVaultClient, JsonRecord
from .const import DOMAIN, WEIGHT_UNITS

_LOGGER = logging.getLogger(__name__)
_REQUEST_DELAY = 5
_SYNC_INTERVAL = 15 * 60
_JOURNAL_BATCH_SIZE = 7
_DAY = timedelta(days=1)
_HOUR = timedelta(hours=1)
_WEIGHT_TREND = "weight_trend"

# Category, endpoint, collection key, and whether the endpoint is paginated.
_INSTANCE_COLLECTIONS = (
    ("companions", "companions", "companions", False),
    ("custom_activities", "custom-activities", "customActivities", False),
    ("quick_logs", "quick-logs", "quickLogs", False),
    ("medications", "medications", "medications", False),
    ("reminders", "reminders", "reminders", True),
    ("shifts", "shifts", "shifts", True),
    ("users", "users", "users", True),
)
_COMPANION_COLLECTIONS = (
    ("activities", "logs", "events"),
    ("weight", "weight", "entries"),
    ("health_events", "health-events", "events"),
    ("notes", "notes", "notes"),
)
_INCIDENT_COLLECTIONS = (("incident_updates", "updates"), ("incident_links", "links"))
HISTORY_CATEGORIES = (
    *(category for category, *_ in _INSTANCE_COLLECTIONS),
    *(category for category, *_ in _COMPANION_COLLECTIONS),
    *(category for category, _ in _INCIDENT_COLLECTIONS),
    "journal",
)


class HistorySnapshot(TypedDict):
    """Persist only API data and the progress of the date-based journal scan."""

    synced_at: str
    records: dict[str, list[JsonRecord]]
    unavailable: list[str]
    journal_start: str | None
    journal_cursor: dict[str, str]
    journal_scanned: list[str]
    trend_timezone: NotRequired[str]


def history_store(hass: HomeAssistant, entry_id: str) -> Store[HistorySnapshot]:
    """Return the private archive Store for this config entry."""
    return Store(
        hass,
        1,
        f"{DOMAIN}.history.{entry_id}",
        private=True,
        atomic_writes=True,
        serialize_in_event_loop=False,
    )


def _weight_statistics(
    rows: list[JsonRecord], through: date, zone: tzinfo
) -> dict[tuple[str, str], list[StatisticData]]:
    """Keep hourly measurements and a separate daily last-known-weight series."""
    buckets: dict[str, dict[datetime, list[tuple[datetime, float]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    daily: dict[str, dict[date, tuple[datetime, float]]] = defaultdict(dict)
    for row in rows:
        timestamp = dt_util.parse_datetime(row["recordedAt"])
        if timestamp is None or timestamp.tzinfo is None:
            raise ValueError("Invalid weight timestamp")
        timestamp = timestamp.astimezone(UTC)
        hour = timestamp.replace(minute=0, second=0, microsecond=0)
        weight = MassConverter.convert(
            row["weight"], WEIGHT_UNITS[row["unit"]], UnitOfMass.KILOGRAMS
        )
        pet_id = row["companionId"]
        buckets[pet_id][hour].append((timestamp, weight))
        day = timestamp.astimezone(zone).date()
        if day not in daily[pet_id] or timestamp > daily[pet_id][day][0]:
            daily[pet_id][day] = (timestamp, weight)

    result: dict[tuple[str, str], list[StatisticData]] = {}
    for pet_id, hours in buckets.items():
        points: list[StatisticData] = []
        for hour, samples in sorted(hours.items()):
            weights = [weight for _, weight in samples]
            points.append(
                {
                    "start": hour,
                    "mean": mean(weights),
                    "min": min(weights),
                    "max": max(weights),
                    "state": max(samples, key=lambda sample: sample[0])[1],
                }
            )
        result[pet_id, "weight"] = points

        days = daily[pet_id]
        day = min(days)
        weight = days[day][1]
        trend: list[StatisticData] = []
        while day <= through:
            if day in days:
                weight = days[day][1]
            # Recorder accepts whole UTC hours. Use the first one on this local day.
            midnight = datetime.combine(day, time.min, tzinfo=zone).astimezone(UTC)
            start = midnight.replace(minute=0, second=0, microsecond=0)
            if start < midnight:
                start += _HOUR
            if start.astimezone(zone).date() == day:
                trend.append(
                    {"start": start, "mean": weight, "min": weight, "max": weight}
                )
            day += _DAY
        if trend:
            result[pet_id, _WEIGHT_TREND] = trend
    return result


class EinVaultHistory:
    """Archive historical records without blocking the live coordinator."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        client: EinVaultClient,
        journal_start: str | None,
    ) -> None:
        """Create an independent archive worker on the shared API client."""
        self.hass = hass
        self.client = client
        self._entry_id = entry_id
        self._journal_start = journal_start
        self._store = history_store(hass, entry_id)
        self.snapshot: HistorySnapshot | None = None
        self.state = "waiting"
        self._statistics_through: date | None = None
        self._statistics_snapshot: HistorySnapshot | None = None

    async def async_run(self) -> None:
        """Restore the archive and keep it current while the entry is loaded."""
        self.snapshot = await self._store.async_load()
        while True:
            await self.async_sync()
            await asyncio.sleep(_SYNC_INTERVAL)

    async def async_sync(self) -> None:
        """Commit a complete result after all successful reads."""
        self.state = "syncing"
        try:
            archive = await self._async_fetch()
            zone = dt_util.get_default_time_zone()
            if "recorder" in self.hass.config.components:
                archive["trend_timezone"] = str(zone)
            if self.snapshot is None or any(
                archive.get(key) != self.snapshot.get(key)
                for key in (
                    "records",
                    "unavailable",
                    "journal_start",
                    "journal_cursor",
                    "journal_scanned",
                    "trend_timezone",
                )
            ):
                await self._store.async_save(archive)
                # Store logs certain write failures instead of raising them.
                if await self._store.async_load() != archive:
                    raise OSError("EinVault archive was not saved")
            self.snapshot = archive
            try:
                await self._async_publish_weights(archive, zone)
            except Exception:
                # Reconcile the actual series if Recorder accepted only part of the update.
                self._statistics_snapshot = None
                self._statistics_through = None
                raise
        except (
            EinVaultApiError,
            HomeAssistantError,
            OSError,
            KeyError,
            TypeError,
            ValueError,
        ):
            self.state = "error"
            _LOGGER.warning("EinVault history sync could not complete")
            return
        self.state = "synced"

    async def _async_collection(
        self,
        endpoint: str,
        key: str,
        paginated: bool,
        **params: str | int,
    ) -> list[JsonRecord]:
        await asyncio.sleep(_REQUEST_DELAY)
        if not paginated:
            return await self.client.async_get_list(endpoint, key, **params)
        return [
            row
            async for row in self.client.async_iter_records(
                endpoint, key, page_delay=_REQUEST_DELAY, **params
            )
        ]

    async def _async_fetch(self) -> HistorySnapshot:
        records: dict[str, list[JsonRecord]] = {
            category: [] for category in HISTORY_CATEGORIES
        }
        unavailable: set[str] = set()
        for category, endpoint, key, paginated in _INSTANCE_COLLECTIONS:
            params = (
                {"status": "all"} if category in {"medications", "reminders"} else {}
            )
            records[category] = await self._async_collection(
                endpoint, key, paginated, **params
            )

        for companion in records["companions"]:
            for category, endpoint, key in _COMPANION_COLLECTIONS:
                try:
                    records[category].extend(
                        await self._async_collection(
                            endpoint, key, True, companionId=companion["id"]
                        )
                    )
                except EinVaultApiError as err:
                    if category != "notes" or err.status != 403:
                        raise
                    unavailable.add(category)

        for event in records["health_events"]:
            if event["type"] != "incident":
                continue
            for category, key in _INCIDENT_COLLECTIONS:
                endpoint = f"health-events/{quote(event['id'], safe='')}/{key}"
                try:
                    rows = await self._async_collection(endpoint, key, False)
                    records[category].extend(
                        {
                            **row,
                            "companionId": event["companionId"],
                            "incidentId": event["id"],
                        }
                        for row in rows
                    )
                except EinVaultApiError as err:
                    if err.status not in {403, 404}:
                        raise
                    unavailable.add(category)

        records["journal"], cursor, scanned = await self._async_journals(
            [row["id"] for row in records["companions"]]
        )
        return {
            "synced_at": dt_util.utcnow().isoformat(),
            "records": {
                category: list(
                    {(row.get("incidentId"), row["id"]): row for row in rows}.values()
                )
                for category, rows in records.items()
            },
            "unavailable": sorted(unavailable),
            "journal_start": self._journal_start,
            "journal_cursor": cursor,
            "journal_scanned": scanned,
        }

    async def _async_journals(
        self, pet_ids: list[str]
    ) -> tuple[list[JsonRecord], dict[str, str], list[str]]:
        today = dt_util.as_local(dt_util.utcnow()).date()
        start = date.fromisoformat(self._journal_start) if self._journal_start else None
        previous = self.snapshot
        records = {
            (row["companionId"], row["date"]): row
            for row in (previous["records"]["journal"] if previous else [])
            if row["companionId"] in pet_ids
        }
        same_range = (
            previous is not None and previous["journal_start"] == self._journal_start
        )
        old_cursor = previous["journal_cursor"] if previous and same_range else {}
        scanned = set(previous["journal_scanned"]) if previous and same_range else set()
        cursor = {}

        for pet_id in pet_ids:
            days = [today]
            if start is not None and start <= today:
                day = (
                    date.fromisoformat(old_cursor[pet_id])
                    if pet_id in old_cursor
                    else today - _DAY
                )
                for _ in range(_JOURNAL_BATCH_SIZE):
                    if day < start:
                        break
                    days.append(day)
                    day -= _DAY
                if day < start:
                    scanned.add(pet_id)
                    day = today - _DAY
                cursor[pet_id] = day.isoformat()

            for day in days:
                await asyncio.sleep(_REQUEST_DELAY)
                day_string = day.isoformat()
                response = await self.client.async_get_object(
                    "journal", companionId=pet_id, date=day_string
                )
                if (journal_entry := response["entry"]) is not None:
                    records[pet_id, day_string] = journal_entry
                else:
                    records.pop((pet_id, day_string), None)

        return (
            sorted(records.values(), key=lambda row: row["date"], reverse=True),
            cursor,
            sorted(scanned.intersection(pet_ids)),
        )

    def _statistic_id(self, pet_id: str, series: str = "weight") -> str:
        return f"{DOMAIN}:{slugify(self._entry_id)}_{slugify(pet_id)}_{series}"

    def statistic_ids(self) -> list[JsonRecord]:
        """Identify the imported weight series for the dashboard."""
        if self.snapshot is None or self._statistics_through is None:
            return []
        companions = {
            row["id"]: row["name"] for row in self.snapshot["records"]["companions"]
        }
        return [
            {
                "companion_id": pet_id,
                "name": companions[pet_id],
                "statistic_id": self._statistic_id(pet_id),
                "trend_statistic_id": self._statistic_id(pet_id, _WEIGHT_TREND),
            }
            for pet_id in sorted(
                {row["companionId"] for row in self.snapshot["records"]["weight"]}
            )
        ]

    async def _async_publish_weights(
        self, archive: HistorySnapshot, zone: tzinfo
    ) -> None:
        if "recorder" not in self.hass.config.components:
            return
        current_hour = dt_util.utcnow().replace(minute=0, second=0, microsecond=0)
        through = current_hour.astimezone(zone).date()
        published = self._statistics_snapshot
        previous = published["records"] if published else None
        timezone_changed = (
            published is not None
            and published.get("trend_timezone") != archive["trend_timezone"]
        )
        companions_unchanged = (
            previous is not None
            and archive["records"]["companions"] == previous["companions"]
        )
        if (
            previous is not None
            and self._statistics_through == through
            and companions_unchanged
            and not timezone_changed
            and archive["records"]["weight"] == previous["weight"]
        ):
            return

        companions = {
            row["id"]: row["name"] for row in archive["records"]["companions"]
        }
        weights = await self.hass.async_add_executor_job(
            _weight_statistics, archive["records"]["weight"], through, zone
        )
        old_weights = (
            await self.hass.async_add_executor_job(
                _weight_statistics,
                previous["weight"],
                self._statistics_through or through,
                zone,
            )
            if previous
            else {}
        )

        recorder = get_instance(self.hass)
        if published is None:
            # A restart can interrupt publication after the new archive was saved.
            prefix = f"{DOMAIN}:{slugify(self._entry_id)}_"
            existing = [
                row["statistic_id"]
                for row in await async_list_statistic_ids(self.hass)
                if row["statistic_id"].startswith(prefix)
            ]
            if existing:
                recorder.async_clear_statistics(existing)

        for key in sorted(weights.keys() | old_weights.keys()):
            pet_id, series = key
            points = weights.get(key, [])
            old = {point["start"]: point for point in old_weights.get(key, [])}
            statistic_id = self._statistic_id(pet_id, series)
            if (series == _WEIGHT_TREND and timezone_changed) or old.keys() - {
                point["start"] for point in points
            }:
                recorder.async_clear_statistics([statistic_id])
            elif self._statistics_through is not None and companions_unchanged:
                points = [point for point in points if point != old.get(point["start"])]
            if not points:
                continue
            name = f"{companions[pet_id]} · EinVault"
            metadata: StatisticMetaData = {
                "statistic_id": statistic_id,
                "source": DOMAIN,
                "name": f"{name} trend" if series == _WEIGHT_TREND else name,
                "mean_type": StatisticMeanType.ARITHMETIC,
                "has_sum": False,
                "unit_class": MassConverter.UNIT_CLASS,
                "unit_of_measurement": UnitOfMass.KILOGRAMS,
            }
            async_add_external_statistics(self.hass, metadata, points)
        await recorder.async_block_till_done()
        self._statistics_through = through
        self._statistics_snapshot = archive
