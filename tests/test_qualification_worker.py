import time
import unittest

from contextlib import contextmanager
from threading import Event, get_ident
from unittest.mock import Mock

from src.wildlife_station.ingestion.qualification_worker import (
    QualificationWorker,
)


class TestQualificationWorker(unittest.TestCase):

    def setUp(self):

        self.engine = Mock()

        self.engine.run_cycle.return_value = {
            "qualified": 1,
        }

        self.context_threads = []

    def create_worker(self):

        @contextmanager
        def engine_context():

            self.context_threads.append(get_ident())

            try:
                yield self.engine
            finally:
                self.context_threads.append(get_ident())

        worker = QualificationWorker(engine_context)

        worker.start()
        self.addCleanup(worker.close)

        return worker

    def wait_report(self, worker):

        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:

            report = worker.poll()

            if report is not None:
                return report

            time.sleep(0.005)

        self.fail("Worker report timeout")

    def wait_failure(self, worker):

        deadline = time.monotonic() + 3

        while time.monotonic() < deadline:

            try:
                worker.poll()
            except RuntimeError as error:
                return error

            time.sleep(0.005)

        self.fail("Worker failure was not reported")

    def test_worker_report(self):

        worker = self.create_worker()

        worker.submit(True)

        report = self.wait_report(worker)

        self.assertEqual(report["qualified"], 1)
        self.assertIsNone(worker.poll())

        self.assertTrue(
            self.engine.run_cycle.call_args.kwargs[
                "logs_ready"
            ]
        )

    def test_engine_context_owned_by_worker(self):

        main_thread = get_ident()

        worker = self.create_worker()
        worker.submit(True)

        self.wait_report(worker)
        worker.close()

        self.assertEqual(len(self.context_threads), 2)

        self.assertNotEqual(
            self.context_threads[0],
            main_thread,
        )

        self.assertEqual(
            self.context_threads[0],
            self.context_threads[1],
        )

    def test_blocked_logs(self):

        worker = self.create_worker()

        worker.submit(False)
        self.wait_report(worker)

        self.assertFalse(
            self.engine.run_cycle.call_args.kwargs[
                "logs_ready"
            ]
        )

    def test_busy_worker_coalesces_requests(self):

        started = Event()
        release = Event()
        second = Event()

        calls = []

        def run_cycle(**kwargs):

            calls.append(kwargs["logs_ready"])

            if len(calls) == 1:

                started.set()

                if not release.wait(3):
                    raise RuntimeError("Test timeout")

            else:
                second.set()

            return {"qualified": 1}

        self.engine.run_cycle.side_effect = run_cycle

        worker = self.create_worker()
        self.addCleanup(release.set)

        worker.submit(True)

        self.assertTrue(started.wait(2))

        for _ in range(10):
            worker.submit(True)

        release.set()

        self.assertTrue(second.wait(2))

        worker.close()

        self.assertEqual(calls, [True, True])

    def test_blocked_state_is_not_lost(self):

        started = Event()
        release = Event()
        completed = Event()

        calls = []

        def run_cycle(**kwargs):

            calls.append(kwargs["logs_ready"])

            if len(calls) == 1:

                started.set()

                if not release.wait(3):
                    raise RuntimeError("Test timeout")

            elif len(calls) == 3:
                completed.set()

            return {"qualified": 0}

        self.engine.run_cycle.side_effect = run_cycle

        worker = self.create_worker()
        self.addCleanup(release.set)

        worker.submit(True)

        self.assertTrue(started.wait(2))

        worker.submit(False)
        worker.submit(True)

        release.set()

        self.assertTrue(completed.wait(2))

        worker.close()

        self.assertEqual(
            calls,
            [True, False, True],
        )

    def test_worker_failure_is_reported(self):

        self.engine.run_cycle.side_effect = (
            ValueError("Simulated qualification failure")
        )

        worker = self.create_worker()

        worker.submit(True)

        error = self.wait_failure(worker)

        self.assertIsInstance(
            error.__cause__,
            ValueError,
        )

    def test_close_idle_worker(self):

        worker = self.create_worker()

        worker.close()

        with self.assertRaises(RuntimeError):
            worker.submit(True)

        self.engine.run_cycle.assert_not_called()

    def test_invalid_readiness(self):

        worker = self.create_worker()

        for value in (None, 1, 0, "True"):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):
                    worker.submit(value)

    def test_completed_reports_are_preserved(self):

        started = Event()
        release = Event()
        completed = Event()

        calls = []

        def run_cycle(**kwargs):

            calls.append(kwargs["logs_ready"])

            if len(calls) == 1:

                started.set()

                if not release.wait(3):
                    raise RuntimeError("Test timeout")

                return {
                    "qualified": 1,
                    "deep_decodes": 1,
                }

            completed.set()

            return {
                "qualified": 0,
                "cache_hits": 1,
            }

        self.engine.run_cycle.side_effect = run_cycle

        worker = self.create_worker()
        self.addCleanup(release.set)

        worker.submit(True)

        self.assertTrue(started.wait(2))

        worker.submit(True)

        release.set()

        self.assertTrue(completed.wait(2))

        worker.close()

        first = worker.poll()
        second = worker.poll()

        self.assertEqual(first["deep_decodes"], 1)
        self.assertEqual(second["cache_hits"], 1)
        self.assertIsNone(worker.poll())

    def test_report_overflow_is_reported(self):

        started = Event()
        release = Event()

        def run_cycle(**kwargs):

            started.set()

            if not release.wait(3):
                raise RuntimeError("Test timeout")

            return {"qualified": 1}

        self.engine.run_cycle.side_effect = run_cycle

        worker = self.create_worker()
        self.addCleanup(release.set)

        worker.MAX_REPORTS = 1

        worker.submit(True)

        self.assertTrue(started.wait(2))

        worker.submit(True)

        release.set()

        error = self.wait_failure(worker)

        self.assertIn(
            "report backlog exceeded",
            str(error.__cause__),
        )

if __name__ == "__main__":
    unittest.main()