"""Tests for periodic Storage V1 supervision."""

import unittest

from threading import Event
from unittest.mock import Mock, call, patch

from wildlife_station.storage import storage_service as module

from wildlife_station.storage.storage_service import (
    StorageServiceState,
    run_storage_service,
)

from wildlife_station.storage.storage_orchestrator import (
    StorageCycleReport,
    StorageCycleState,
)


class StorageServiceTests(unittest.TestCase):

    def setUp(self):

        self.connection = object()
        self.binding = object()
        self.spec = object()

        self.stop = Mock(spec=Event)
        self.stop.is_set.return_value = False
        self.stop.wait.return_value = False

        patcher = patch.object(
            module,
            "run_storage_cycle",
            return_value=self.report(StorageCycleState.IDLE),
        )

        self.runner = patcher.start()
        self.addCleanup(patcher.stop)

    def report(self, state):

        return StorageCycleReport(
            state=state,
            reason="Synthetic storage cycle",
            volume=None,
            execution=None,
            preparation=None,
            queue_before=None,
            queue_after_execution=None,
            queue_after=None,
            new_reservation_limit=None,
            next_cursor=None,
            duration_seconds=0.1,
        )

    def run_service(self, **overrides):

        options = {
            "source_volume_id": "incoming",
            "destination_volume_id": "archive",
            "camera_id": "umbra",
            "stop_event": self.stop,
            "max_cycles": 1,
        }

        options.update(overrides)

        return run_storage_service(
            self.connection,
            self.binding,
            self.spec,
            **options,
        )

    def test_normal_states_continue(self):

        states = (
            StorageCycleState.UNAVAILABLE,
            StorageCycleState.WAIT,
            StorageCycleState.BUSY,
            StorageCycleState.FINISHED,
            StorageCycleState.IDLE,
        )

        self.runner.side_effect = [
            self.report(state) for state in states
        ]

        result = self.run_service(
            max_cycles=5,
            interval_seconds=7,
        )

        self.assertTrue(result.successful)
        self.assertEqual(result.completed_cycles, 5)
        self.assertEqual(result.state, StorageServiceState.CYCLE_LIMIT)
        self.assertEqual(self.stop.wait.call_args_list, [call(7)] * 4)

    def test_stop_requested_before_first_cycle(self):

        self.stop.is_set.return_value = True

        result = self.run_service()

        self.assertEqual(result.state, StorageServiceState.STOP_REQUESTED)
        self.assertEqual(result.completed_cycles, 0)
        self.runner.assert_not_called()

    def test_stop_requested_during_cycle(self):

        def execute(*args, **kwargs):

            self.stop.is_set.return_value = True

            return self.report(StorageCycleState.FINISHED)

        self.runner.side_effect = execute

        result = self.run_service(max_cycles=5)

        self.assertEqual(result.state, StorageServiceState.STOP_REQUESTED)
        self.assertEqual(result.completed_cycles, 1)
        self.stop.wait.assert_not_called()

    def test_stop_during_interval(self):

        self.stop.wait.return_value = True

        result = self.run_service(max_cycles=5)

        self.assertEqual(result.state, StorageServiceState.STOP_REQUESTED)
        self.assertEqual(result.completed_cycles, 1)

    def test_review_stops_service(self):

        self.runner.return_value = self.report(StorageCycleState.REVIEW)

        result = self.run_service(max_cycles=5)

        self.assertFalse(result.successful)
        self.assertEqual(result.state, StorageServiceState.REVIEW_REQUIRED)
        self.assertEqual(result.completed_cycles, 1)
        self.stop.wait.assert_not_called()

    def test_failure_stops_service(self):

        self.runner.return_value = self.report(StorageCycleState.STOPPED)

        result = self.run_service(max_cycles=5)

        self.assertFalse(result.successful)
        self.assertEqual(result.state, StorageServiceState.FAILED)
        self.assertEqual(result.completed_cycles, 1)
        self.stop.wait.assert_not_called()

    def test_single_cycle_does_not_wait(self):

        result = self.run_service()

        self.assertTrue(result.successful)
        self.assertEqual(result.completed_cycles, 1)
        self.stop.wait.assert_not_called()

    def test_cycle_report_callback(self):

        callback = Mock()

        result = self.run_service(on_cycle=callback)

        callback.assert_called_once_with(result.last_cycle)

    def test_cycle_options_forwarded(self):

        self.run_service(incoming_root="/test/incoming")

        self.runner.assert_called_once_with(
            self.connection,
            self.binding,
            self.spec,
            source_volume_id="incoming",
            destination_volume_id="archive",
            camera_id="umbra",
            incoming_root="/test/incoming",
        )

    def test_invalid_interval_rejected(self):

        for value in (0, 3601, True, 1.5):

            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.run_service(interval_seconds=value)

    def test_invalid_cycle_limit_rejected(self):

        for value in (0, -1, True, 1.5):

            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.run_service(max_cycles=value)

    def test_invalid_callback_rejected(self):

        with self.assertRaises(ValueError):
            self.run_service(on_cycle="invalid")

    def test_invalid_cycle_result_rejected(self):

        self.runner.return_value = None

        with self.assertRaises(RuntimeError):
            self.run_service()


if __name__ == "__main__":
    unittest.main()
