"""Verify archival sync and hourly statistics without contacting EinVault."""

from datetime import datetime
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import IsolatedAsyncioTestCase, main
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.core import Context, HomeAssistant
from homeassistant.exceptions import Unauthorized

from custom_components.einvault.api import EinVaultApiError, EinVaultClient
from custom_components.einvault.history import EinVaultHistory, history_store
from custom_components.einvault.services import async_setup_services


class HistoryTests(IsolatedAsyncioTestCase):
    """Run the actual archive against a synthetic EinVault dataset."""

    async def asyncSetUp(self) -> None:
        """Create an isolated HA storage directory and sample API responses."""
        config = TemporaryDirectory()
        self.addCleanup(config.cleanup)
        self.hass = HomeAssistant(config.name)
        self.hass.config.components.add("recorder")
        self.client = MagicMock(spec=EinVaultClient)
        self.history = EinVaultHistory(
            self.hass, "entry-one", self.client, "2026-03-19"
        )
        self.weights = [
            {
                "id": "w1",
                "companionId": "pet",
                "recordedAt": "2026-03-20T08:18:00Z",
                "weight": 12,
                "unit": "kg",
            },
            {
                "id": "w2",
                "companionId": "pet",
                "recordedAt": "2026-03-20T08:50:00Z",
                "weight": 14000,
                "unit": "g",
            },
        ]
        self.events = [
            {
                "id": "a1",
                "companionId": "pet",
                "loggedAt": "2026-03-20T07:15:00Z",
                "type": "meal",
                "notes": "Original note",
            }
        ]
        self.journal = {
            "id": "j1",
            "companionId": "pet",
            "date": "2026-03-19",
            "body": "Walk",
        }
        self.client.async_get_list = AsyncMock(side_effect=self._collection)
        self.client.async_get_object = AsyncMock(
            side_effect=lambda endpoint, **params: {
                "entry": self.journal if params["date"] == "2026-03-19" else None
            }
        )
        self.client.async_iter_records.side_effect = self._iter_collection
        self._start_patch("custom_components.einvault.history._REQUEST_DELAY", 0)
        self.import_stats = self._start_patch(
            "custom_components.einvault.history.async_add_external_statistics"
        )
        self.recorder = self._start_patch(
            "custom_components.einvault.history.get_instance"
        ).return_value
        self.recorder.async_block_till_done = AsyncMock()
        self.statistic_ids = self._start_patch(
            "custom_components.einvault.history.async_list_statistic_ids",
            return_value=[],
        )
        self.clock = self._start_patch(
            "custom_components.einvault.history.dt_util.utcnow",
            return_value=datetime.fromisoformat("2026-03-20T12:00:00Z"),
        )

    def _start_patch(self, *args, **kwargs):
        manager = patch(*args, **kwargs)
        self.addCleanup(manager.stop)
        return manager.start()

    def _collection(self, endpoint, key, **params):
        return {
            "companions": [{"id": "pet", "name": "Example pet"}],
            "health-events/inc1/updates": [{"id": "u1", "incidentId": "inc1"}],
            "health-events/inc1/links": [{"id": "l1"}],
        }.get(endpoint, [])

    async def _iter_collection(self, endpoint, key, **params):
        if endpoint == "notes":
            raise EinVaultApiError("Not permitted", 403)
        for row in {
            "logs": self.events,
            "weight": self.weights,
            "health-events": [{"id": "inc1", "type": "incident", "companionId": "pet"}],
        }.get(endpoint, []):
            yield row.copy()

    async def test_archive_roundtrip_and_weight_hours(self) -> None:
        """Retain original times and combine weight measurements for Recorder."""
        self.weights.append(self.weights[0].copy())
        await self.history.async_sync()
        snapshot = self.history.snapshot
        self.assertEqual(self.history.state, "synced")
        self.assertEqual(snapshot["records"]["activities"], self.events)
        self.assertEqual(snapshot["records"]["weight"], self.weights[:2])
        self.assertEqual(snapshot["records"]["journal"], [self.journal])
        self.assertEqual(snapshot["records"]["incident_links"][0]["companionId"], "pet")
        self.assertEqual(snapshot["unavailable"], ["notes"])
        self.assertEqual(snapshot["journal_scanned"], ["pet"])
        self.assertEqual(
            await history_store(self.hass, "entry-one").async_load(), snapshot
        )

        _, metadata, points = self.import_stats.call_args_list[0].args
        self.assertEqual(metadata["statistic_id"], "einvault:entry_one_pet_weight")
        self.assertEqual(points[0]["mean"], 13)
        self.assertEqual(points[0]["min"], 12)
        self.assertEqual(points[0]["max"], 14)
        self.assertEqual(points[0]["start"].isoformat(), "2026-03-20T08:00:00+00:00")

    async def test_daily_weight_trend_fills_gaps_and_extends(self) -> None:
        """Publish the last known weight for each day, including unmeasured days."""
        self.weights.append(
            {
                **self.weights[0],
                "id": "w3",
                "recordedAt": "2026-03-23T09:00:00Z",
                "weight": 15,
            }
        )
        self.clock.return_value = datetime.fromisoformat("2026-03-24T12:00:00Z")
        await self.history.async_sync()

        _, metadata, points = self.import_stats.call_args.args
        trend_id = "einvault:entry_one_pet_weight_trend"
        self.assertEqual(metadata["statistic_id"], trend_id)
        self.assertEqual([point["start"].day for point in points], [20, 21, 22, 23, 24])
        self.assertEqual([point["mean"] for point in points], [14, 14, 14, 15, 15])
        self.assertEqual(
            self.history.statistic_ids()[0]["trend_statistic_id"], trend_id
        )

        self.import_stats.reset_mock()
        await self.history.async_sync()
        self.import_stats.assert_not_called()
        self.clock.return_value = datetime.fromisoformat("2026-03-25T12:00:00Z")
        await self.history.async_sync()
        self.import_stats.assert_called_once()
        _, metadata, points = self.import_stats.call_args.args
        self.assertEqual(metadata["statistic_id"], trend_id)
        self.assertEqual(
            [(point["start"].day, point["mean"]) for point in points], [(25, 15)]
        )

        self.weights = self.weights[-1:]
        await self.history.async_sync()
        self.recorder.async_clear_statistics.assert_any_call([trend_id])
        _, metadata, points = self.import_stats.call_args.args
        self.assertEqual(metadata["statistic_id"], trend_id)
        self.assertEqual([point["start"].day for point in points], [23, 24, 25])

    async def test_edits_and_removed_weight_bucket(self) -> None:
        """Replace changed records and rebuild a moved weight bucket."""
        await self.history.async_sync()
        self.events[0]["notes"] = "Updated note"
        self.journal = {**self.journal, "body": "Updated journal"}
        self.weights = [{**self.weights[0], "recordedAt": "2026-03-20T10:00:00Z"}]
        await self.history.async_sync()
        self.assertEqual(self.history.snapshot["records"]["activities"], self.events)
        self.assertEqual(self.history.snapshot["records"]["journal"], [self.journal])
        self.recorder.async_clear_statistics.assert_called_once_with(
            ["einvault:entry_one_pet_weight"]
        )
        points = self.import_stats.call_args_list[-2].args[2]
        self.assertEqual(points[0]["start"].hour, 10)

    async def test_failed_scan_keeps_archive(self) -> None:
        """Do not publish partially downloaded results after a rate limit."""
        await self.history.async_sync()
        old = self.history.snapshot
        self.client.async_get_list.side_effect = EinVaultApiError("Rate limited", 429)
        await self.history.async_sync()
        self.assertEqual(self.history.state, "error")
        self.assertIs(self.history.snapshot, old)
        self.assertEqual(await history_store(self.hass, "entry-one").async_load(), old)
        self.assertEqual(self.import_stats.call_count, 2)

    async def test_archive_save_failure_leaves_recorder_intact(self) -> None:
        """A swallowed storage error must not publish the uncommitted weights."""
        await self.history.async_sync()
        old = self.history.snapshot
        original_weights = self.weights
        self.weights = [{**self.weights[0], "recordedAt": "2026-03-20T10:00:00Z"}]
        self.import_stats.reset_mock()
        with patch.object(self.history._store, "async_save", new_callable=AsyncMock):
            await self.history.async_sync()
        self.assertEqual(self.history.state, "error")
        self.assertIs(self.history.snapshot, old)
        self.import_stats.assert_not_called()
        self.recorder.async_clear_statistics.assert_not_called()

        self.weights = original_weights
        await self.history.async_sync()
        self.assertEqual(self.history.state, "synced")
        self.import_stats.assert_not_called()
        self.assertEqual(await history_store(self.hass, "entry-one").async_load(), old)

    async def test_restart_reconciles_only_its_recorder_series(self) -> None:
        """Rebuild this entry's imported series after an interrupted import."""
        ours = "einvault:entry_one_old_pet_weight"
        self.statistic_ids.return_value = [
            {"statistic_id": ours},
            {"statistic_id": "einvault:other_entry_old_pet_weight"},
        ]
        await self.history.async_sync()
        self.recorder.async_clear_statistics.assert_called_once_with([ours])
        self.recorder.async_block_till_done.assert_awaited_once()

    async def test_get_history_action_and_permissions(self) -> None:
        """Read a paged result and deny access to non-administrators."""
        await self.history.async_sync()
        async_setup_services(self.hass)
        self._start_patch(
            "custom_components.einvault.services.service.async_get_config_entry",
            return_value=SimpleNamespace(
                runtime_data=SimpleNamespace(history=self.history)
            ),
        )
        params = {"config_entry_id": "entry-one", "category": "weight", "limit": 1}
        response = await self.hass.services.async_call(
            "einvault", "get_history", params, blocking=True, return_response=True
        )
        self.assertEqual(response["records"], self.weights[:1])
        self.assertEqual(response["next_offset"], 1)

        self.hass.auth = SimpleNamespace(
            async_get_user=AsyncMock(return_value=SimpleNamespace(is_admin=False))
        )
        with self.assertRaises(Unauthorized):
            await self.hass.services.async_call(
                "einvault",
                "get_history",
                params,
                blocking=True,
                return_response=True,
                context=Context(user_id="non-admin"),
            )


if __name__ == "__main__":
    main()
