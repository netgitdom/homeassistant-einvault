"""Verify the read path using mocked EinVault responses."""

from datetime import UTC, datetime, timedelta
from tempfile import TemporaryDirectory, gettempdir
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, MagicMock, patch
from zoneinfo import ZoneInfo

from aiohttp import ClientSession, web
from aiohttp.test_utils import TestServer
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.util import dt as dt_util

from custom_components.einvault.api import EinVaultApiError, EinVaultClient
from custom_components.einvault.config_flow import _normalize_url
from custom_components.einvault.const import CONF_ACTIVITY_LANGUAGE
from custom_components.einvault.coordinator import (
    EinVaultCoordinator,
    _merge_recent_doses,
    medication_dose_store,
)


class EinVaultTests(IsolatedAsyncioTestCase):
    """Cover response handling and sensor values without API writes."""

    def setUp(self) -> None:
        """Create a client with a mocked HTTP session."""
        self.client = EinVaultClient(
            MagicMock(spec=ClientSession), "http://einvault:3000", "test-token"
        )

    async def test_url_normalization(self) -> None:
        """Normalize duplicate URLs and disallow embedded credentials."""
        self.assertEqual(
            str(_normalize_url("  HTTP://EINVAULT:3000/ ")), "http://einvault:3000"
        )
        for invalid in (
            "einvault:3000",
            "https://user:password@einvault",
            "https://:password@einvault",
            "https://einvault?token=example",
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                _normalize_url(invalid)

    async def test_activity_pagination(self) -> None:
        """Follow offsets and defer second pages until needed."""
        responses = [
            {"events": [{"id": "first"}], "hasMore": True},
            {"events": [{"id": "second"}], "hasMore": False},
        ]
        with patch.object(
            self.client, "_async_get", new_callable=AsyncMock, side_effect=responses
        ) as get:
            rows = [
                row
                async for row in self.client.async_iter_records(
                    "logs", "events", companionId="pet"
                )
            ]
        self.assertEqual([row["id"] for row in rows], ["first", "second"])
        self.assertEqual([call.kwargs["offset"] for call in get.call_args_list], [0, 1])

    async def test_correction_capabilities_are_discovered_per_instance(self) -> None:
        """Only enable methods advertised by the API, including weight-only support."""
        with patch.object(
            self.client,
            "_async_get",
            new_callable=AsyncMock,
            return_value={"paths": {"/api/weight/{id}": {"delete": {}}}},
        ) as get:
            self.assertEqual(
                await self.client.async_correction_operations(), {"delete_weight"}
            )
            self.assertEqual(
                await self.client.async_correction_operations(), {"delete_weight"}
            )
        get.assert_awaited_once_with("openapi.json")

    async def test_delete_handles_empty_response_without_retrying_lost_response(
        self,
    ) -> None:
        """Exercise the HTTP client against a mock route that drops a response."""
        requests = []

        async def delete(request):
            entry = request.match_info["entry"]
            requests.append(entry)
            if entry == "timeout":
                request.transport.abort()
            return web.Response(status=204)

        app = web.Application()
        app.router.add_delete("/api/weight/{entry}", delete)
        async with TestServer(app) as server, ClientSession() as session:
            client = EinVaultClient(
                session, str(server.make_url("/")).rstrip("/"), "test-token"
            )
            await client.async_correct_record("weight/confirmed", None)
            with self.assertRaises(EinVaultApiError):
                await client.async_correct_record("weight/timeout", None)
        self.assertEqual(requests, ["confirmed", "timeout"])

    async def test_sensor_snapshot(self) -> None:
        """Use local dates, omit missing durations, and normalize weight units."""
        config = TemporaryDirectory()
        self.addCleanup(config.cleanup)
        hass = HomeAssistant(config.name)
        coordinator = EinVaultCoordinator(
            hass,
            MagicMock(spec=ConfigEntry, entry_id="test-doses", options={}),
            self.client,
        )
        responses = {
            "companions": {
                "companions": [{"id": "pet", "name": "Example pet", "species": "dog"}]
            },
            "custom-activities": {
                "customActivities": [
                    {
                        "id": "training",
                        "name": "Training",
                        "hasDuration": True,
                        "archived": False,
                    }
                ]
            },
            "quick-logs": {
                "quickLogs": [{"id": "test-quick-log", "companionIds": ["pet"]}]
            },
            "medications": {
                "medications": [
                    {
                        "companionId": "pet",
                        "id": "med",
                        "name": "Example medication",
                        "dose": "1 tablet",
                        "instructions": "With food",
                        "active": True,
                        "lastGiven": {"at": "2026-03-29T08:30:00Z"},
                    },
                    {"companionId": "pet", "active": False, "lastGiven": None},
                ]
            },
            "reminders": {
                "reminders": [
                    {
                        "companionId": "pet",
                        "id": "r1",
                        "title": "Vet",
                        "type": "vet",
                        "dueAt": "2026-03-30T09:00:00Z",
                        "description": "Bring vaccination record",
                    },
                    {
                        "companionId": "pet",
                        "id": "r2",
                        "title": "Medication reminder",
                        "type": "medication",
                        "dueAt": "2026-03-31T09:00:00Z",
                    },
                ],
                "hasMore": False,
            },
            "logs": {
                "events": [
                    {
                        "type": activity_type,
                        "loggedAt": timestamp,
                        "durationMinutes": duration,
                        "customActivityId": custom_id,
                    }
                    for activity_type, timestamp, duration, custom_id in (
                        ("walk", "2026-03-29T13:00:00Z", 50, None),
                        ("other", "2026-03-29T11:00:00Z", 15, "training"),
                        ("walk", "2026-03-29T09:00:00Z", None, None),
                        ("walk", "2026-03-29T08:00:00Z", 25, None),
                        ("meal", "2026-03-28T23:10:00Z", None, None),
                        ("meal", "2026-03-28T22:50:00Z", None, None),
                    )
                ],
                "hasMore": False,
            },
            "weight": {
                "entries": [
                    {
                        "unit": "g",
                        "weight": 1250,
                        "recordedAt": "2026-03-28T23:10:00Z",
                        "notes": "Before breakfast",
                    }
                ]
            },
        }
        now = datetime.fromisoformat("2026-03-29T12:00:00Z")
        with (
            patch.object(dt_util, "DEFAULT_TIME_ZONE", ZoneInfo("Europe/Berlin")),
            patch.object(dt_util, "utcnow", return_value=now),
            patch.object(
                self.client,
                "_async_get",
                new_callable=AsyncMock,
                side_effect=lambda endpoint, **params: responses[endpoint],
            ),
        ):
            snapshot = await coordinator._async_update_data()
        values = snapshot.companions["pet"].values
        self.assertIn("test-quick-log", snapshot.quick_logs)
        self.assertEqual(values["profile"], "Example pet")
        self.assertEqual(values["last_activity"], "Training")
        self.assertEqual(
            snapshot.companions["pet"].attributes["last_activity"],
            {
                "activity_type": "other",
                "logged_at": "2026-03-29T11:00:00+00:00",
                "duration_minutes": 15,
            },
        )
        self.assertEqual(values["meals_today"], 1)
        self.assertEqual(values["walks_today"], 2)
        self.assertEqual(values["activities_today"], 4)
        self.assertEqual(
            snapshot.companions["pet"].attributes["activities_today"]["activities"][0][
                "name"
            ],
            "Training",
        )
        self.assertIsNone(values["walk_minutes_today"])
        self.assertIsNone(values["last_walk_duration"])
        self.assertEqual(values["weight"], 1.25)
        self.assertEqual(str(values["weight_date"]), "2026-03-29")
        self.assertEqual(values["open_reminders"], 2)
        self.assertEqual(
            values["last_medication"], datetime.fromisoformat("2026-03-29T08:30:00Z")
        )
        attributes = snapshot.companions["pet"].attributes
        self.assertEqual(attributes["weight"]["notes"], "Before breakfast")
        self.assertEqual(
            attributes["open_reminders"]["reminders"][0]["description"],
            "Bring vaccination record",
        )
        self.assertEqual(
            attributes["last_medication"],
            {
                "medications": [{"id": "med", "name": "Example medication"}],
                "recent_doses": [
                    {
                        "medication_id": "med",
                        "name": "Example medication",
                        "given_at": "2026-03-29T08:30:00+00:00",
                    }
                ],
                "medication_name": "Example medication",
                "dose": "1 tablet",
                "instructions": "With food",
            },
        )
        self.assertEqual(
            await medication_dose_store(hass, "test-doses").async_load(),
            {"pet": attributes["last_medication"]["recent_doses"]},
        )

    def test_recent_doses_carry_across_polls(self) -> None:
        """Retain the latest five observed doses, including repeated medications."""
        medication = {"id": "med", "name": "Example medication"}
        start = datetime(2026, 3, 29, tzinfo=UTC)
        recent = []
        for day in range(7):
            recent = _merge_recent_doses(
                recent, [(start + timedelta(days=day), medication)]
            )
        self.assertEqual(len(recent), 5)
        self.assertEqual(
            [dose["given_at"] for dose in recent],
            [(start + timedelta(days=day)).isoformat() for day in range(6, 1, -1)],
        )
        unchanged = _merge_recent_doses(
            recent,
            [
                (
                    (start + timedelta(days=6)).astimezone(ZoneInfo("Europe/Berlin")),
                    medication,
                )
            ],
        )
        self.assertEqual(unchanged, recent)

    def test_removed_and_hidden_doses_are_not_retained(self) -> None:
        """Only show doses compatible with the current API-visible latest dose."""
        med = {"id": "med", "name": "Example medication"}
        hidden = {"id": "hidden", "name": "No longer visible"}
        today = datetime(2026, 3, 29, tzinfo=UTC)
        yesterday = today - timedelta(days=1)
        recent = _merge_recent_doses([], [(yesterday, med)])
        recent = _merge_recent_doses(recent, [(today, med), (today, hidden)])
        revised = _merge_recent_doses(recent, [(yesterday, med)])
        self.assertEqual(len(revised), 1)
        self.assertEqual(revised[0]["given_at"], yesterday.isoformat())
        self.assertEqual(_merge_recent_doses(revised, []), [])

    async def test_old_activities_are_backfilled_one_page_at_a_time(self) -> None:
        """Scan today's records completely without repeatedly rereading distant pages."""
        coordinator = EinVaultCoordinator(
            HomeAssistant(gettempdir()),
            MagicMock(spec=ConfigEntry, entry_id="test-backfill", options={}),
            self.client,
        )
        now = datetime(2026, 3, 29, 12, tzinfo=UTC)
        kinds = ["meal", "meal", "meal", "play", "other", "other", "treat"]
        rows = [
            {
                "type": kind,
                "loggedAt": (
                    now - timedelta(hours=index if index < 3 else index * 24)
                ).isoformat(),
                "customActivityId": None,
                "durationMinutes": None,
            }
            for index, kind in enumerate(kinds)
        ]

        def page(endpoint, *, offset, limit, **params):
            return {
                "events": rows[offset : offset + limit],
                "hasMore": offset + limit < len(rows),
            }

        with (
            patch("custom_components.einvault.api.PAGE_SIZE", 2),
            patch("custom_components.einvault.coordinator.PAGE_SIZE", 2),
            patch.object(
                self.client, "_async_get", new_callable=AsyncMock, side_effect=page
            ) as get,
        ):
            expected_offsets = ([0, 2, 4], [0, 2, 6], [0, 2])
            for index, offsets in enumerate(expected_offsets):
                get.reset_mock()
                values, _ = await coordinator._async_activities("pet", False, {}, now)
                self.assertEqual(
                    [call.kwargs["offset"] for call in get.await_args_list], offsets
                )
                self.assertEqual(values["meals_today"], 3)
                self.assertEqual("last_treat" in values, index > 0)

    async def test_activity_language_and_details(self) -> None:
        """Translate the entry and subtype while preserving the original note."""
        hass = HomeAssistant(gettempdir())
        entry = MagicMock(
            spec=ConfigEntry,
            entry_id="test-language",
            options={CONF_ACTIVITY_LANGUAGE: "de"},
        )
        coordinator = EinVaultCoordinator(hass, entry, self.client)
        prefix = "component.einvault.entity.sensor.last_activity."
        activity = {
            "type": "treat",
            "loggedAt": "2026-03-29T11:00:00Z",
            "customActivityId": None,
            "durationMinutes": None,
            "notes": "Two small bites.",
            "subtypes": ["chew"],
        }
        custom = {
            "type": "other",
            "loggedAt": "2026-03-29T10:00:00Z",
            "customActivityId": "zos",
            "durationMinutes": 5,
            "notes": "Practice with one hand.",
        }
        with (
            patch(
                "custom_components.einvault.coordinator.async_get_translations",
                new_callable=AsyncMock,
                return_value={
                    f"{prefix}state.treat": "Leckerli",
                    f"{prefix}state_attributes.subtypes.state.chew": "Kauartikel",
                },
            ) as get_translations,
            patch.object(
                self.client,
                "_async_get",
                new_callable=AsyncMock,
                return_value={"events": [activity, custom], "hasMore": False},
            ),
        ):
            await coordinator._async_setup()
            values, attributes = await coordinator._async_activities(
                "pet",
                True,
                {"zos": "ZOS"},
                datetime.fromisoformat("2026-03-29T12:00:00Z"),
            )
        get_translations.assert_awaited_once_with(hass, "de", "entity", {"einvault"})
        self.assertEqual(values["last_activity"], "Leckerli")
        self.assertEqual(
            attributes["last_activity"],
            {
                "activity_type": "treat",
                "logged_at": "2026-03-29T11:00:00+00:00",
                "notes": "Two small bites.",
                "subtypes": ["Kauartikel"],
            },
        )
        self.assertEqual(
            attributes["activities_today"]["activities"],
            [
                {
                    "name": "Leckerli",
                    "logged_at": "2026-03-29T11:00:00+00:00",
                    "duration_minutes": None,
                    "notes": "Two small bites.",
                    "subtypes": ["Kauartikel"],
                },
                {
                    "name": "ZOS",
                    "logged_at": "2026-03-29T10:00:00+00:00",
                    "duration_minutes": 5,
                    "notes": "Practice with one hand.",
                },
            ],
        )

    async def test_expired_token_requires_reauth(self) -> None:
        """Tell Home Assistant to request a new token after a 401."""
        hass = HomeAssistant(gettempdir())
        coordinator = EinVaultCoordinator(
            hass,
            MagicMock(spec=ConfigEntry, entry_id="test-auth", options={}),
            self.client,
        )
        with (
            patch.object(
                self.client,
                "_async_get",
                new_callable=AsyncMock,
                side_effect=EinVaultApiError("HTTP 401", 401),
            ),
            self.assertRaises(ConfigEntryAuthFailed),
        ):
            await coordinator._async_update_data()


if __name__ == "__main__":
    main()
