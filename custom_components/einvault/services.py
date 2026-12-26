"""Handle Home Assistant actions for the EinVault API."""

import math
import re
from asyncio import CancelledError
from collections.abc import Mapping
from datetime import UTC, datetime
from time import monotonic
from typing import Any, NoReturn
from urllib.parse import quote
from uuid import uuid4

import probatio as vol
from homeassistant.auth.permissions.const import POLICY_CONTROL
from homeassistant.components import websocket_api
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_DEVICE_ID
from homeassistant.core import (
    Context,
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
    callback,
)
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import service
from homeassistant.helpers.device_registry import DeviceEntry
from homeassistant.util import dt as dt_util

from .api import MAX_OFFSET, EinVaultApiError, JsonRecord
from .const import DOMAIN
from .coordinator import CompanionData, EinVaultCoordinator
from .history import HISTORY_CATEGORIES

ACTIVITY_TYPES = (
    "walk",
    "meal",
    "bathroom",
    "litter",
    "treat",
    "play",
    "grooming",
    "other",
)
HEALTH_TYPES = (
    "vet_visit",
    "vaccination",
    "medication",
    "procedure",
    "other",
    "incident",
)
CONF_CONFIG_ENTRY_ID = "config_entry_id"
_TEXT = vol.All(cv.string, vol.Length(max=5000))
_NONEMPTY_TEXT = vol.All(_TEXT, str.strip, vol.Length(min=1))
_TARGET = {
    vol.Required(CONF_DEVICE_ID): cv.string,
    vol.Optional("idempotency_key"): vol.All(
        cv.string, str.strip, vol.Length(min=1, max=200), vol.Match(r"[\x20-\x7e]+\Z")
    ),
}
_TIMED = {
    **_TARGET,
    vol.Optional("timestamp"): cv.datetime,
    vol.Optional("notes"): _TEXT,
}
_SUBTYPES = vol.All(cv.ensure_list, [cv.string], vol.Length(max=10))
_CORRECTION_PAGE_SIZE = 20
_RECORD_OFFSET = vol.All(cv.positive_int, vol.Range(max=MAX_OFFSET))
_RECORD_ID = vol.Match(r"[A-Za-z0-9_-]{1,128}\Z")
_CORRECTION_TARGET = {
    vol.Required(CONF_DEVICE_ID): cv.string,
    vol.Required("record_id"): _RECORD_ID,
    vol.Optional("offset", default=0): _RECORD_OFFSET,
}
_CORRECTION_SCHEMAS = {
    "update_activity": vol.Schema(
        {
            **_CORRECTION_TARGET,
            vol.Optional("timestamp"): cv.datetime,
            vol.Optional("notes"): vol.Any(None, _TEXT),
            vol.Optional("duration_minutes"): vol.Any(
                None, vol.All(vol.Coerce(float), vol.Range(min=1, max=480))
            ),
        }
    ),
    "delete_activity": vol.Schema(_CORRECTION_TARGET),
    "delete_weight": vol.Schema(_CORRECTION_TARGET),
}
_WALK = {
    **_TIMED,
    vol.Optional("duration_minutes"): vol.All(
        vol.Coerce(float), vol.Range(min=1, max=480)
    ),
    vol.Optional("subtypes"): _SUBTYPES,
}
ACTION_SCHEMAS = {
    "log_activity": vol.Schema(
        {
            **_WALK,
            vol.Required("type"): vol.In(ACTIVITY_TYPES),
            vol.Optional("custom_activity_id"): vol.Match(r"[A-Za-z0-9_-]{1,64}\Z"),
        }
    ),
    "log_walk": vol.Schema(_WALK),
    "log_meal": vol.Schema({**_TIMED, vol.Optional("subtypes"): _SUBTYPES}),
    "log_weight": vol.Schema(
        {
            **_TIMED,
            vol.Required("weight"): vol.Coerce(float),
            vol.Required("unit"): vol.In(("kg", "lbs", "g", "oz")),
        }
    ),
    "log_health_event": vol.Schema(
        {
            **_TIMED,
            vol.Required("type"): vol.In(HEALTH_TYPES),
            vol.Required("title"): _NONEMPTY_TEXT,
            vol.Optional("vet_name"): _TEXT,
            vol.Optional("vet_clinic"): _TEXT,
            vol.Optional("severity"): vol.In(("mild", "moderate", "severe")),
        }
    ),
    "log_medication": vol.Schema(
        {**_TIMED, vol.Required("medication_id"): _NONEMPTY_TEXT}
    ),
    "complete_reminder": vol.Schema(
        {**_TARGET, vol.Required("reminder_id"): _NONEMPTY_TEXT}
    ),
    "refresh": vol.Schema({vol.Required(CONF_CONFIG_ENTRY_ID): cv.string}),
}
HISTORY_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_CONFIG_ENTRY_ID): cv.string,
        vol.Optional(CONF_DEVICE_ID): cv.string,
        vol.Optional("category", default="summary"): vol.In(
            ("summary", *HISTORY_CATEGORIES)
        ),
        vol.Optional("limit", default=100): vol.All(
            vol.Coerce(int), vol.Range(min=1, max=500)
        ),
        vol.Optional("offset", default=0): cv.positive_int,
    }
)
_CONTROL_ENTITY = {
    "log_activity": ("sensor", "last_activity"),
    "log_walk": ("sensor", "last_walk"),
    "log_meal": ("sensor", "last_meal"),
    "log_weight": ("sensor", "weight"),
    "log_health_event": ("sensor", "profile"),
    "log_medication": ("sensor", "last_medication"),
    "complete_reminder": ("todo", "reminders"),
    "update_activity": ("sensor", "last_activity"),
    "delete_activity": ("sensor", "last_activity"),
    "delete_weight": ("sensor", "weight"),
}
_REMINDER_RETRY_WINDOW = 60


def _validation_error(key: str) -> ServiceValidationError:
    return ServiceValidationError(translation_domain=DOMAIN, translation_key=key)


def _companion_id(device: DeviceEntry, entry: ConfigEntry) -> str:
    prefix = f"{entry.entry_id}:"
    for domain, identifier in device.identifiers:
        if domain == DOMAIN and identifier.startswith(prefix):
            return identifier.removeprefix(prefix)
    raise _validation_error("unknown_pet")


async def _async_check_control(
    hass: HomeAssistant, context: Context, platform: str, unique_id: str
) -> None:
    if context.user_id is None:
        return
    user = await hass.auth.async_get_user(context.user_id)
    if user is not None and not user.is_active:
        user = None
    if user is not None and user.is_admin:
        return
    entity_id = er.async_get(hass).async_get_entity_id(platform, DOMAIN, unique_id)
    if (
        user is None
        or entity_id is None
        or not user.permissions.check_entity(entity_id, POLICY_CONTROL)
    ):
        raise Unauthorized(
            context=context, entity_id=entity_id, permission=POLICY_CONTROL
        )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "einvault/activity_options",
        vol.Required(CONF_DEVICE_ID): cv.string,
    }
)
@websocket_api.async_response
async def websocket_activity_options(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return the current activity choices for a companion the user can control."""
    device, entry = service.async_get_device_and_config_entry(
        hass, DOMAIN, msg[CONF_DEVICE_ID]
    )
    pet_id = _companion_id(device, entry)
    platform, key = _CONTROL_ENTITY["log_activity"]
    await _async_check_control(
        hass, connection.context(msg), platform, f"{entry.entry_id}:{pet_id}:{key}"
    )
    data = entry.runtime_data.data
    if (pet := data.companions.get(pet_id)) is None:
        raise _validation_error("unknown_pet")
    medications = pet.attributes.get("last_medication", {}).get("medications", [])
    if medications:
        platform, key = _CONTROL_ENTITY["log_medication"]
        try:
            await _async_check_control(
                hass,
                connection.context(msg),
                platform,
                f"{entry.entry_id}:{pet_id}:{key}",
            )
        except Unauthorized:
            medications = []
    connection.send_result(
        msg["id"],
        {
            "name": device.name_by_user or pet.name,
            "species": pet.species,
            "custom_activities": list(data.custom_activities.values()),
            "medications": medications,
        },
    )


def _timestamp(hass: HomeAssistant, value: datetime) -> str:
    if value.tzinfo is None:
        zone = dt_util.get_time_zone(hass.config.time_zone) or UTC
        local = value.replace(tzinfo=zone)
        if local.utcoffset() != local.replace(fold=1).utcoffset():
            raise _validation_error("ambiguous_timestamp")
        value = local
    return value.astimezone(UTC).isoformat()


def _raise_api_error(
    hass: HomeAssistant,
    entry: ConfigEntry,
    err: EinVaultApiError,
    *,
    read: bool = False,
) -> NoReturn:
    if err.status == 401:
        entry.async_start_reauth(hass)
        raise _validation_error("invalid_token") from None
    if (
        err.status is None
        or err.status < 400
        or err.status >= 500
        or err.code == "idempotencyInFlight"
    ):
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="correction_read_failed" if read else "write_unconfirmed",
        ) from None
    if err.status == 429:
        raise HomeAssistantError(
            translation_domain=DOMAIN, translation_key="rate_limited"
        ) from None
    code = (
        err.code
        if err.code and re.fullmatch(r"[a-zA-Z][a-zA-Z0-9]{0,63}", err.code)
        else str(err.status)
    )
    raise ServiceValidationError(
        translation_domain=DOMAIN,
        translation_key="write_rejected",
        translation_placeholders={"code": code},
    ) from None


def _raise_correction_error(
    hass: HomeAssistant,
    entry: ConfigEntry,
    err: EinVaultApiError,
    *,
    read: bool = False,
) -> NoReturn:
    if err.status == 403:
        raise _validation_error("correction_forbidden") from None
    _raise_api_error(hass, entry, err, read=read)


async def _async_correction_page(
    coordinator: EinVaultCoordinator, pet_id: str, kind: str, offset: int
) -> tuple[list[JsonRecord], int | None]:
    path, key = ("logs", "events") if kind == "activity" else ("weight", "entries")
    rows, has_more = await coordinator.client.async_get_page(
        path, key, offset, limit=_CORRECTION_PAGE_SIZE, companionId=pet_id
    )
    next_offset = offset + len(rows)
    return (
        [row for row in rows if row.get("companionId") == pet_id],
        next_offset if has_more and next_offset <= MAX_OFFSET else None,
    )


@websocket_api.websocket_command(
    {
        vol.Required("type"): "einvault/correction_records",
        vol.Required(CONF_DEVICE_ID): cv.string,
        vol.Required("kind"): vol.In(("activity", "weight")),
        vol.Optional("offset", default=0): _RECORD_OFFSET,
    }
)
@websocket_api.async_response
async def websocket_correction_records(
    hass: HomeAssistant, connection: websocket_api.ActiveConnection, msg: dict[str, Any]
) -> None:
    """Return one live page of correction candidates for this companion."""
    device, entry = service.async_get_device_and_config_entry(
        hass, DOMAIN, msg[CONF_DEVICE_ID]
    )
    pet_id = _companion_id(device, entry)
    kind = msg["kind"]
    action = "delete_activity" if kind == "activity" else "delete_weight"
    platform, key = _CONTROL_ENTITY[action]
    await _async_check_control(
        hass, connection.context(msg), platform, f"{entry.entry_id}:{pet_id}:{key}"
    )
    coordinator: EinVaultCoordinator = entry.runtime_data
    if (pet := coordinator.data.companions.get(pet_id)) is None:
        raise _validation_error("unknown_pet")
    try:
        supported = await coordinator.client.async_correction_operations()
        operations = sorted(
            supported
            & (
                {"update_activity", "delete_activity"}
                if kind == "activity"
                else {"delete_weight"}
            )
        )
        rows, next_offset = (
            await _async_correction_page(coordinator, pet_id, kind, msg["offset"])
            if operations
            else ([], None)
        )
    except EinVaultApiError as err:
        _raise_correction_error(hass, entry, err, read=True)
    zone = dt_util.get_time_zone(hass.config.time_zone) or UTC
    records = []
    for row in rows:
        at = row["loggedAt" if kind == "activity" else "recordedAt"]
        when = cv.datetime(at).astimezone(zone)
        record = {"id": row["id"], "time": when.isoformat(), "notes": row.get("notes")}
        if kind == "activity":
            custom = coordinator.data.custom_activities.get(
                row.get("customActivityId"), {}
            )
            record.update(
                type=row["type"],
                name=custom.get("name"),
                subtypes=row.get("subtypes") or [],
                duration_minutes=row.get("durationMinutes"),
                has_duration=bool(
                    custom.get("has_duration")
                    or row["type"] in {"walk", "play", "grooming"}
                    or row.get("durationMinutes") is not None
                ),
            )
        else:
            record.update(weight=row["weight"], unit=row["unit"])
        records.append(record)
    connection.send_result(
        msg["id"],
        {
            "name": device.name_by_user or pet.name,
            "records": records,
            "operations": operations,
            "next_offset": next_offset,
        },
    )


async def _async_correct_record(
    hass: HomeAssistant,
    entry: ConfigEntry,
    pet_id: str,
    action: str,
    data: Mapping[str, Any],
) -> None:
    coordinator: EinVaultCoordinator = entry.runtime_data
    if pet_id not in coordinator.data.companions:
        raise _validation_error("unknown_pet")
    kind = "weight" if action == "delete_weight" else "activity"
    record_id = data["record_id"]
    body = None
    if action == "update_activity":
        body = {
            api_key: data[key]
            for key, api_key in (
                ("notes", "notes"),
                ("duration_minutes", "durationMinutes"),
            )
            if key in data
        }
        if "timestamp" in data:
            body["loggedAt"] = _timestamp(hass, data["timestamp"])
        if (duration := data.get("duration_minutes")) is not None:
            if not float(duration).is_integer():
                raise _validation_error("invalid_duration")
            body["durationMinutes"] = int(duration)
        if not body:
            raise _validation_error("no_correction_fields")
    try:
        if action not in await coordinator.client.async_correction_operations():
            raise _validation_error("correction_unavailable")
        rows, _ = await _async_correction_page(
            coordinator, pet_id, kind, data["offset"]
        )
        if not any(row["id"] == record_id for row in rows):
            raise _validation_error("correction_record_missing")
    except EinVaultApiError as err:
        _raise_correction_error(hass, entry, err, read=True)
    endpoint = "weight" if kind == "weight" else "logs"
    refresh = True
    try:
        await coordinator.client.async_correct_record(
            f"{endpoint}/{quote(record_id, safe='')}", body
        )
    except EinVaultApiError as err:
        # A write may have succeeded. Refresh the read side, never repeat it.
        refresh = err.status is None or err.status == 404 or err.status >= 500
        if err.status == 404:
            raise _validation_error("correction_record_missing") from None
        _raise_correction_error(hass, entry, err)
    finally:
        if refresh:
            if kind == "activity":
                coordinator.invalidate_activity_backfill(pet_id)
            entry.async_create_background_task(
                hass,
                coordinator.async_request_refresh(),
                f"{DOMAIN} refresh after correction",
            )


def _payload(
    hass: HomeAssistant,
    action: str,
    data: Mapping[str, Any],
    pet_id: str,
    pet: CompanionData,
) -> tuple[str, JsonRecord | None, int]:
    body: JsonRecord = {"companionId": pet_id}
    if "notes" in data:
        body["note" if action == "log_medication" else "notes"] = data["notes"]
    if "timestamp" in data:
        timestamp_field = {
            "log_weight": "recordedAt",
            "log_health_event": "occurredAt",
            "log_medication": "givenAt",
        }.get(action, "loggedAt")
        body[timestamp_field] = _timestamp(hass, data["timestamp"])

    match action:
        case "log_activity" | "log_walk" | "log_meal":
            activity_type = {"log_walk": "walk", "log_meal": "meal"}.get(
                action, data.get("type")
            )
            if activity_type == "walk" and not pet.supports_walks:
                raise _validation_error("walk_not_supported")
            body["type"] = activity_type
            if "duration_minutes" in data:
                duration = data["duration_minutes"]
                if not duration.is_integer():
                    raise _validation_error("invalid_duration")
                if (
                    activity_type not in {"walk", "play", "grooming"}
                    and "custom_activity_id" not in data
                ):
                    raise _validation_error("duration_not_supported")
                body["durationMinutes"] = int(duration)
            if "custom_activity_id" in data:
                if activity_type != "other":
                    raise _validation_error("invalid_custom_activity_type")
                body["customActivityId"] = data["custom_activity_id"]
            if "subtypes" in data:
                body["subtypes"] = data["subtypes"]
            return "logs", body, 201

        case "log_weight":
            weight = data["weight"]
            if not math.isfinite(weight) or weight <= 0:
                raise _validation_error("invalid_weight")
            body.update(weight=weight, unit=data["unit"])
            return "weight", body, 201

        case "log_health_event":
            body.update(type=data["type"], title=data["title"])
            for key, api_key in (
                ("vet_name", "vetName"),
                ("vet_clinic", "vetClinic"),
                ("severity", "severity"),
            ):
                if key in data:
                    body[api_key] = data[key]
            return "health-events", body, 201

        case "log_medication" | "complete_reminder":
            is_dose = action == "log_medication"
            sensor, rows_key, item_id = (
                ("last_medication", "medications", data["medication_id"])
                if is_dose
                else ("open_reminders", "reminders", data["reminder_id"])
            )
            items = pet.attributes[sensor][rows_key]
            if not isinstance(items, list) or not any(
                isinstance(item, dict) and item["id"] == item_id for item in items
            ):
                raise _validation_error(
                    "unknown_medication" if is_dose else "unknown_reminder"
                )
            item_path = quote(item_id, safe="")
            if is_dose:
                body.pop("companionId")
                return f"medications/{item_path}/doses", body or None, 201
            return f"reminders/{item_path}/complete", None, 200

    raise _validation_error("invalid_action")


async def async_write_action(
    hass: HomeAssistant,
    entry: ConfigEntry,
    pet_id: str,
    action: str,
    data: Mapping[str, Any],
) -> None:
    """Run one validated EinVault write and schedule a refresh on success."""
    coordinator: EinVaultCoordinator = entry.runtime_data
    pet = coordinator.data.companions.get(pet_id)
    if pet is None:
        raise _validation_error("unknown_pet")
    if "custom_activity_id" in data:
        custom = coordinator.data.custom_activities.get(data["custom_activity_id"])
        if custom is None:
            raise _validation_error("unknown_custom_activity")
        if "duration_minutes" in data and not custom["has_duration"]:
            raise _validation_error("duration_not_supported")
    is_quick_log = action == "run_quick_log"
    if is_quick_log:
        quick_log_id = data["quick_log_id"]
        quick_log = coordinator.data.quick_logs.get(quick_log_id)
        if quick_log is None or pet_id not in quick_log["companionIds"]:
            raise _validation_error("unknown_quick_log")
        endpoint = f"quick-logs/{quote(quick_log_id, safe='')}/execute"
        body = {"companionIds": [pet_id]}
        status = 201
    else:
        endpoint, body, status = _payload(hass, action, data, pet_id, pet)
    idempotency_key = data.get("idempotency_key")
    tracked_reminder = action == "complete_reminder" and not idempotency_key
    retries = coordinator.reminder_retries
    if tracked_reminder:
        now = monotonic()
        for existing in [
            path for path, (_, expires) in retries.items() if expires <= now
        ]:
            retries.pop(existing)
        # Concurrent completions and an explicit retry of an ambiguous result share a key.
        idempotency_key = retries.get(endpoint, (None, 0))[0] or uuid4().hex
        retries[endpoint] = (idempotency_key, math.inf)
    if not idempotency_key:
        idempotency_key = uuid4().hex
    incomplete_quick_log = None
    try:
        response = await coordinator.client.async_post(
            endpoint,
            body,
            idempotency_key,
            expected_status=status,
            **({"return_response": True} if is_quick_log else {}),
        )
        if is_quick_log:
            ids, doses, skipped = (
                response.get(key) for key in ("ids", "doses", "skipped")
            )
            if (
                not isinstance(ids, list)
                or not isinstance(doses, list)
                or not isinstance(skipped, list)
                or not all(isinstance(item, dict) for item in skipped)
            ):
                raise EinVaultApiError("Invalid EinVault Quick Log result")
            written = len(ids) + len(doses)
            # Dose steps for other pets are intentionally outside this button's scope.
            skipped_count = sum(item.get("reason") != "notTargeted" for item in skipped)
            if skipped_count or not written:
                incomplete_quick_log = {
                    "written": str(written),
                    "skipped": str(skipped_count or len(skipped)),
                }
    except CancelledError:
        if tracked_reminder and retries.get(endpoint, (None, 0))[0] == idempotency_key:
            retries[endpoint] = (idempotency_key, monotonic() + _REMINDER_RETRY_WINDOW)
        raise
    except EinVaultApiError as err:
        ambiguous = (
            err.code == "idempotencyInFlight"
            or err.status is None
            or (err.status < 400 or err.status >= 500)
        )
        if tracked_reminder and retries.get(endpoint, (None, 0))[0] == idempotency_key:
            if ambiguous:
                retries[endpoint] = (
                    idempotency_key,
                    monotonic() + _REMINDER_RETRY_WINDOW,
                )
            else:
                retries.pop(endpoint)
        _raise_api_error(hass, entry, err)

    if tracked_reminder and retries.get(endpoint, (None, 0))[0] == idempotency_key:
        retries.pop(endpoint)
    entry.async_create_background_task(
        hass, coordinator.async_request_refresh(), f"{DOMAIN} refresh after write"
    )
    if incomplete_quick_log is not None:
        raise HomeAssistantError(
            translation_domain=DOMAIN,
            translation_key="quick_log_incomplete",
            translation_placeholders=incomplete_quick_log,
        )


@callback
def async_setup_services(hass: HomeAssistant) -> None:
    """Register actions once for all configuration entries."""

    async def async_handle(call: ServiceCall) -> None:
        if call.service == "refresh":
            entry = service.async_get_config_entry(
                hass, DOMAIN, call.data[CONF_CONFIG_ENTRY_ID]
            )
            await _async_check_control(
                hass, call.context, "button", f"{entry.entry_id}:refresh"
            )
            await entry.runtime_data.async_request_refresh()
            return

        device, entry = service.async_get_device_and_config_entry(
            hass, DOMAIN, call.data[CONF_DEVICE_ID]
        )
        pet_id = _companion_id(device, entry)
        platform, key = _CONTROL_ENTITY[call.service]
        await _async_check_control(
            hass, call.context, platform, f"{entry.entry_id}:{pet_id}:{key}"
        )
        if call.service in _CORRECTION_SCHEMAS:
            await _async_correct_record(hass, entry, pet_id, call.service, call.data)
        else:
            await async_write_action(hass, entry, pet_id, call.service, call.data)

    async def async_get_history(call: ServiceCall) -> ServiceResponse:
        entry = service.async_get_config_entry(
            hass, DOMAIN, call.data[CONF_CONFIG_ENTRY_ID]
        )
        history = entry.runtime_data.history
        if history is None:
            raise _validation_error("history_disabled")
        snapshot = history.snapshot
        response: ServiceResponse = {
            "status": history.state,
            "last_sync": snapshot["synced_at"] if snapshot else None,
        }
        category = call.data["category"]
        if category == "summary":
            response["counts"] = {
                name: len(rows)
                for name, rows in (snapshot["records"].items() if snapshot else [])
            }
            response["unavailable"] = snapshot["unavailable"] if snapshot else []
            response["journal_start_date"] = (
                snapshot["journal_start"] if snapshot else None
            )
            response["journal_scan_complete_for"] = (
                snapshot["journal_scanned"] if snapshot else []
            )
            response["weight_statistics"] = history.statistic_ids()
            return response

        rows = snapshot["records"][category] if snapshot else []
        if CONF_DEVICE_ID in call.data:
            device, device_entry = service.async_get_device_and_config_entry(
                hass, DOMAIN, call.data[CONF_DEVICE_ID]
            )
            if device_entry.entry_id != entry.entry_id:
                raise _validation_error("unknown_pet")
            pet_id = _companion_id(device, entry)
            rows = [
                row
                for row in rows
                if pet_id
                == row.get("id" if category == "companions" else "companionId")
                or pet_id in row.get("companionIds", [])
            ]

        offset, limit = call.data["offset"], call.data["limit"]
        response.update(
            category=category,
            records=rows[offset : offset + limit],
            total=len(rows),
            next_offset=offset + limit if offset + limit < len(rows) else None,
        )
        return response

    for action, schema in (ACTION_SCHEMAS | _CORRECTION_SCHEMAS).items():
        hass.services.async_register(DOMAIN, action, async_handle, schema=schema)
    service.async_register_admin_service(
        hass,
        DOMAIN,
        "get_history",
        async_get_history,
        schema=HISTORY_SCHEMA,
        supports_response=SupportsResponse.ONLY,
    )
