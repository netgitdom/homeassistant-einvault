"""Verify service handlers and reminder completion with a mocked EinVault API."""

from dataclasses import replace
from datetime import UTC, datetime
from tempfile import gettempdir
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, MagicMock, patch

from aiohttp import ClientSession
from homeassistant.components.todo import TodoItemStatus
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)

from custom_components.einvault.api import EinVaultApiError, EinVaultClient
from custom_components.einvault.button import async_setup_entry as async_setup_buttons
from custom_components.einvault.coordinator import CompanionData, EinVaultData
from custom_components.einvault.services import async_setup_services
from custom_components.einvault.todo import EinVaultReminderList


class ServiceTests(IsolatedAsyncioTestCase):
    """Exercise actions registered with the Home Assistant service registry."""

    async def asyncSetUp(self) -> None:
        """Create a mock entry and inject the device lookup."""
        self.hass = HomeAssistant(gettempdir())
        self.hass.config.time_zone = "Europe/Berlin"
        self.entry = MagicMock(
            spec=ConfigEntry, entry_id="test-entry", title="EinVault"
        )
        self.entry.data = {"url": "http://einvault:3000"}
        self.entry.options = {"browser_url": "http://localhost:3000"}
        self.entry.runtime_data = self.coordinator = MagicMock()
        self.coordinator.reminder_retries = {}
        self.coordinator.client.async_post = AsyncMock()
        self.coordinator.async_request_refresh = AsyncMock()
        self.coordinator.data = EinVaultData(
            {
                "pet": CompanionData(
                    "Example pet",
                    True,
                    {},
                    {
                        "last_medication": {
                            "medications": [{"id": "med", "name": "Example"}]
                        },
                        "open_reminders": {
                            "reminders": [
                                {
                                    "id": "reminder",
                                    "title": "Feed",
                                    "due_at": "2026-12-10T11:00:00+00:00",
                                    "description": "Use the small bowl",
                                }
                            ]
                        },
                    },
                )
            },
            datetime.now(UTC),
        )
        self.entry.async_create_background_task.side_effect = lambda hass, coro, name: (
            hass.async_create_task(coro, name)
        )
        lookup = patch(
            "custom_components.einvault.services.service.async_get_device_and_config_entry",
            return_value=(
                MagicMock(identifiers={("einvault", "test-entry:pet")}),
                self.entry,
            ),
        )
        lookup.start()
        self.addCleanup(lookup.stop)
        async_setup_services(self.hass)

    async def _call(self, action: str, **data) -> None:
        await self.hass.services.async_call(
            "einvault", action, {"device_id": "test-device", **data}, blocking=True
        )

    async def test_walk_payload_and_refresh(self) -> None:
        """Send a single keyed record and update after a success."""
        await self._call(
            "log_walk",
            timestamp="2026-12-09 19:30:00",
            duration_minutes=25,
            notes="Evening walk",
            idempotency_key="walk-1",
        )
        self.coordinator.client.async_post.assert_awaited_once_with(
            "logs",
            {
                "companionId": "pet",
                "type": "walk",
                "durationMinutes": 25,
                "notes": "Evening walk",
                "loggedAt": "2026-12-09T18:30:00+00:00",
            },
            "walk-1",
            expected_status=201,
        )
        self.entry.async_create_background_task.assert_called_once()

    async def test_medication_timeout_has_no_second_attempt(self) -> None:
        """Stop after an ambiguous dose result without refreshing as success."""
        post = self.coordinator.client.async_post
        post.side_effect = EinVaultApiError("Timeout")
        with self.assertRaises(HomeAssistantError) as error:
            await self._call(
                "log_medication", medication_id="med", idempotency_key="dose-1"
            )
        self.assertEqual(error.exception.translation_key, "write_unconfirmed")
        post.assert_awaited_once_with(
            "medications/med/doses", None, "dose-1", expected_status=201
        )
        self.entry.async_create_background_task.assert_not_called()

    async def test_unknown_medication_and_reminder_are_rejected(self) -> None:
        """Reject IDs that were not discovered for the selected pet."""
        for action, field in (
            ("log_medication", "medication_id"),
            ("complete_reminder", "reminder_id"),
        ):
            with self.subTest(action=action), self.assertRaises(ServiceValidationError):
                await self._call(action, **{field: "different-pet"})
        self.coordinator.client.async_post.assert_not_awaited()

    async def test_corrections_validate_the_target_and_only_send_changed_fields(
        self,
    ) -> None:
        """Validate live ownership and preserve nullable partial update semantics."""
        client = self.coordinator.client
        client.async_correction_operations = AsyncMock(
            return_value={
                "update_activity",
                "delete_activity",
                "delete_weight",
            }
        )
        client.async_get_page = AsyncMock(
            return_value=([{"id": "entry", "companionId": "pet"}], False)
        )
        client.async_correct_record = AsyncMock()
        await self._call(
            "update_activity",
            record_id="entry",
            offset=20,
            notes=None,
            timestamp="2026-12-09 19:30:00",
            duration_minutes=None,
        )
        client.async_get_page.assert_awaited_once_with(
            "logs", "events", 20, limit=20, companionId="pet"
        )
        client.async_correct_record.assert_awaited_once_with(
            "logs/entry",
            {
                "notes": None,
                "durationMinutes": None,
                "loggedAt": "2026-12-09T18:30:00+00:00",
            },
        )
        self.coordinator.invalidate_activity_backfill.assert_called_once_with("pet")

        client.async_correct_record.reset_mock()
        client.async_get_page.return_value = (
            [{"id": "entry", "companionId": "other"}],
            False,
        )
        with self.assertRaises(ServiceValidationError) as error:
            await self._call("delete_activity", record_id="entry")
        self.assertEqual(error.exception.translation_key, "correction_record_missing")
        client.async_correct_record.assert_not_awaited()

        client.async_get_page.return_value = (
            [{"id": "entry", "companionId": "pet"}],
            False,
        )
        client.async_correct_record.side_effect = EinVaultApiError("Connection lost")
        with self.assertRaises(HomeAssistantError) as error:
            await self._call("delete_weight", record_id="entry")
        self.assertEqual(error.exception.translation_key, "write_unconfirmed")
        client.async_correct_record.assert_awaited_once_with("weight/entry", None)
        self.assertEqual(self.entry.async_create_background_task.call_count, 2)

    async def test_unsupported_correction_makes_no_write(self) -> None:
        """Fail before looking up an entry if the instance has no correction method."""
        client = self.coordinator.client
        client.async_correction_operations = AsyncMock(return_value={"delete_weight"})
        client.async_get_page = AsyncMock()
        client.async_correct_record = AsyncMock()
        with self.assertRaises(ServiceValidationError) as error:
            await self._call("delete_activity", record_id="entry")
        self.assertEqual(error.exception.translation_key, "correction_unavailable")
        client.async_get_page.assert_not_awaited()
        client.async_correct_record.assert_not_awaited()

    async def test_reminder_uses_empty_body(self) -> None:
        """Complete the selected reminder with its keyed, bodyless POST."""
        await self._call(
            "complete_reminder", reminder_id="reminder", idempotency_key="done"
        )
        self.coordinator.client.async_post.assert_awaited_once_with(
            "reminders/reminder/complete", None, "done", expected_status=200
        )

    async def test_medication_write_requires_target_control(self) -> None:
        """Check the selected pet's permission before using the EinVault token."""
        check_entity = MagicMock(return_value=False)
        self.hass.auth = SimpleNamespace(
            async_get_user=AsyncMock(
                return_value=SimpleNamespace(
                    is_active=True,
                    is_admin=False,
                    permissions=SimpleNamespace(check_entity=check_entity),
                )
            )
        )
        data = {"device_id": "test-device", "medication_id": "med"}
        context = Context(user_id="user-id")
        with patch("custom_components.einvault.services.er.async_get") as registry:
            entity_id = "sensor.pet_last_medication_dose"
            registry.return_value.async_get_entity_id.return_value = entity_id
            with self.assertRaises(Unauthorized):
                await self.hass.services.async_call(
                    "einvault", "log_medication", data, blocking=True, context=context
                )
            self.coordinator.client.async_post.assert_not_awaited()
            check_entity.assert_called_once_with(entity_id, "control")
            registry.return_value.async_get_entity_id.assert_called_once_with(
                "sensor", "einvault", "test-entry:pet:last_medication"
            )
            check_entity.return_value = True
            await self.hass.services.async_call(
                "einvault", "log_medication", data, blocking=True, context=context
            )
        self.coordinator.client.async_post.assert_awaited_once()

    async def test_device_buttons_use_pet_and_browser_address(self) -> None:
        """Discover relevant presets and use the registered pet for each write."""
        self.coordinator.data.custom_activities = {
            "zos": {"id": "zos", "name": "ZOS", "has_duration": False}
        }
        self.coordinator.data.quick_logs = {
            "quick": {"name": "Test Quick Log", "companionIds": ["pet", "other"]},
            "foreign": {"name": "Another Quick Log", "companionIds": ["other"]},
        }
        entities = []
        await async_setup_buttons(self.hass, self.entry, entities.extend)
        buttons = {button.entity_description.key: button for button in entities}
        self.assertEqual(len(entities), 4)
        for button in entities:
            button.hass = self.hass
            self.assertEqual(
                button.device_info.configuration_url, "http://localhost:3000"
            )

        await buttons["refresh"].async_press()
        self.coordinator.async_request_refresh.assert_awaited_once()
        post = self.coordinator.client.async_post
        post.assert_not_awaited()

        await buttons["walk_30_minutes"].async_press()
        post.assert_awaited_once()
        self.assertEqual(
            post.await_args.args[:2],
            ("logs", {"companionId": "pet", "type": "walk", "durationMinutes": 30}),
        )
        post.reset_mock()
        self.assertEqual(buttons["custom_activity"].name, "ZOS")
        await buttons["custom_activity"].async_press()
        post.assert_awaited_once()
        self.assertEqual(
            post.await_args.args[:2],
            (
                "logs",
                {"companionId": "pet", "type": "other", "customActivityId": "zos"},
            ),
        )

        post.reset_mock()
        self.assertEqual(buttons["quick_log"].name, "Test Quick Log")
        post.side_effect = EinVaultApiError("Timeout")
        with self.assertRaises(HomeAssistantError) as error:
            await buttons["quick_log"].async_press()
        self.assertEqual(error.exception.translation_key, "write_unconfirmed")
        post.assert_awaited_once()
        attempt = post.await_args
        self.assertEqual(
            attempt.args[:2], ("quick-logs/quick/execute", {"companionIds": ["pet"]})
        )
        self.assertEqual(
            attempt.kwargs, {"expected_status": 201, "return_response": True}
        )

        post.side_effect = None
        post.return_value = {"ids": ["confirmed"], "doses": [], "skipped": []}
        await buttons["quick_log"].async_press()
        self.assertEqual(post.await_args, attempt)

        post.return_value = {
            "ids": ["confirmed"],
            "doses": [],
            "skipped": [{"itemId": "step", "reason": "alreadyGiven"}],
        }
        with self.assertRaises(HomeAssistantError) as error:
            await buttons["quick_log"].async_press()
        self.assertEqual(error.exception.translation_key, "quick_log_incomplete")
        self.assertNotEqual(post.await_args.args[2], attempt.args[2])

    async def test_reminder_list_completes_only_and_reuses_the_key(self) -> None:
        """Check that a single checkbox action uses the same write path as the service."""
        todo = EinVaultReminderList(self.entry, "pet", "Example pet")
        todo.hass = self.hass
        item = todo.todo_items[0]
        self.assertEqual(item.summary, "Feed")
        self.assertEqual(item.due, datetime(2026, 12, 10, 11, tzinfo=UTC))
        self.assertEqual(item.description, "Use the small bowl")
        self.assertEqual(item.status, TodoItemStatus.NEEDS_ACTION)

        with self.assertRaises(ServiceValidationError):
            await todo.async_update_todo_item(replace(item, summary="Edit the title"))
        with self.assertRaises(ServiceValidationError):
            await todo.async_update_todo_item(replace(item, due=None))
        post = self.coordinator.client.async_post
        post.assert_not_awaited()

        post.side_effect = EinVaultApiError("Timeout")
        with self.assertRaises(HomeAssistantError) as error:
            await todo.async_update_todo_item(
                replace(item, status=TodoItemStatus.COMPLETED)
            )
        self.assertEqual(error.exception.translation_key, "write_unconfirmed")
        post.assert_awaited_once()
        self.entry.async_create_background_task.assert_not_called()
        attempt = post.await_args

        post.side_effect = None
        await self._call("complete_reminder", reminder_id="reminder")
        self.assertEqual(attempt.args[:2], ("reminders/reminder/complete", None))
        self.assertEqual(attempt.kwargs, {"expected_status": 200})
        self.assertEqual(attempt, post.await_args)
        self.entry.async_create_background_task.assert_called_once()

        # A fresh completion of the same (reopened) reminder is a new operation.
        await self._call("complete_reminder", reminder_id="reminder")
        self.assertNotEqual(attempt.args[2], post.await_args.args[2])

    async def test_other_write_payloads(self) -> None:
        """Use the documented endpoint and fields for the other entry types."""
        self.coordinator.data.custom_activities = {
            "training": {"id": "training", "name": "Training", "has_duration": True}
        }
        cases = (
            (
                "log_activity",
                {
                    "type": "other",
                    "custom_activity_id": "training",
                    "duration_minutes": 15,
                },
                "logs",
                {
                    "type": "other",
                    "customActivityId": "training",
                    "durationMinutes": 15,
                },
            ),
            (
                "log_meal",
                {"subtypes": ["breakfast"]},
                "logs",
                {"type": "meal", "subtypes": ["breakfast"]},
            ),
            (
                "log_weight",
                {"weight": 12.5, "unit": "kg"},
                "weight",
                {"weight": 12.5, "unit": "kg"},
            ),
            (
                "log_health_event",
                {"type": "vet_visit", "title": "Checkup", "vet_name": "Example"},
                "health-events",
                {"type": "vet_visit", "title": "Checkup", "vetName": "Example"},
            ),
        )
        post = self.coordinator.client.async_post
        for action, data, endpoint, expected in cases:
            with self.subTest(action=action):
                post.reset_mock()
                await self._call(action, **data, idempotency_key="example")
                post.assert_awaited_once_with(
                    endpoint,
                    {"companionId": "pet", **expected},
                    "example",
                    expected_status=201,
                )

    async def test_post_transport_never_retries(self) -> None:
        """Pass the key in the header and stop after one failed HTTP call."""
        session = MagicMock(spec=ClientSession)
        session.request.return_value.__aenter__.side_effect = TimeoutError
        client = EinVaultClient(session, "http://einvault:3000", "test-token")
        with self.assertRaises(EinVaultApiError):
            await client.async_post("medications/med/doses", {"note": "Note"}, "dose-1")
        session.request.assert_called_once()
        self.assertEqual(
            session.request.call_args.kwargs["headers"]["Idempotency-Key"], "dose-1"
        )
        self.assertFalse(session.request.call_args.kwargs["allow_redirects"])


if __name__ == "__main__":
    main()
