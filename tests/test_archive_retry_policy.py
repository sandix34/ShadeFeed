"""Tests for archive retry scheduling policy."""

import unittest

from dataclasses import replace
from uuid import uuid4

from wildlife_station.storage.archive_execution import (
    ArchiveExecutionState,
)

from wildlife_station.storage.archive_retry_policy import (
    MAX_INTEGER,
    ArchiveRetryPolicy,
    ArchiveRetryState,
    ArchiveRetryStatus,
    RetryDecision,
    retry_delay_seconds,
    assess_archive_retry,
    update_archive_retry,
)


class ArchiveRetryPolicyTests(unittest.TestCase):

    def setUp(self):

        self.operation_id = str(uuid4())

    def assess(
        self,
        previous=None,
        *,
        event_id=1,
        now=1000,
        operation_id=None,
    ):

        return assess_archive_retry(
            previous,
            operation_id=(
                self.operation_id
                if operation_id is None
                else operation_id
            ),
            event_id=event_id,
            now=now,
        )

    def update(
        self,
        previous=None,
        *,
        before=1,
        after=None,
        outcome=ArchiveExecutionState.WAIT,
        now=1000,
        policy=ArchiveRetryPolicy(),
    ):

        return update_archive_retry(
            previous,
            operation_id=self.operation_id,
            before_event_id=before,
            after_event_id=(
                before if after is None else after
            ),
            outcome=outcome,
            now=now,
            policy=policy,
        )

    def test_default_exponential_delays(self):

        self.assertEqual(
            [
                retry_delay_seconds(number)
                for number in range(1, 8)
            ],
            [30, 60, 120, 240, 480, 900, 900],
        )

    def test_custom_policy(self):

        policy = ArchiveRetryPolicy(
            initial_delay_seconds=5,
            maximum_delay_seconds=20,
        )

        self.assertEqual(
            [
                retry_delay_seconds(number, policy)
                for number in range(1, 6)
            ],
            [5, 10, 20, 20, 20],
        )

    def test_invalid_policy_rejected(self):

        for values in (
            (0, 900),
            (30, 10),
            (30, 0),
            (True, 900),
            (30, 900.5),
        ):

            with self.subTest(values=values):

                with self.assertRaises(ValueError):

                    ArchiveRetryPolicy(*values)

    def test_large_wait_count_is_bounded(self):

        self.assertEqual(
            retry_delay_seconds(MAX_INTEGER),
            900,
        )

    def test_invalid_wait_counts_rejected(self):

        for value in (0, -1, True, 1.5):

            with self.subTest(value=value):

                with self.assertRaises(ValueError):

                    retry_delay_seconds(value)

    def test_new_operation_is_due(self):

        self.assertEqual(
            self.assess(),
            RetryDecision.DUE,
        )

    def test_first_wait_creates_delay(self):

        state = self.update()

        self.assertEqual(
            state.status,
            ArchiveRetryStatus.DEFERRED,
        )

        self.assertEqual(state.attempt_count, 1)
        self.assertEqual(state.consecutive_waits, 1)
        self.assertEqual(state.last_attempt_at, 1000)
        self.assertEqual(state.next_attempt_at, 1030)

    def test_operation_waits_before_deadline(self):

        state = self.update()

        self.assertEqual(
            self.assess(state, now=1029),
            RetryDecision.WAIT,
        )

    def test_operation_due_at_deadline(self):

        state = self.update()

        self.assertEqual(
            self.assess(state, now=1030),
            RetryDecision.DUE,
        )

    def test_consecutive_wait_increases_delay(self):

        first = self.update()

        second = self.update(
            first,
            now=1030,
        )

        self.assertEqual(second.attempt_count, 2)
        self.assertEqual(second.consecutive_waits, 2)
        self.assertEqual(second.next_attempt_at, 1090)

    def test_repeated_waits_reach_maximum_delay(self):

        state = None
        now = 1000

        for _ in range(20):

            state = self.update(
                state,
                now=now,
            )

            delay = state.next_attempt_at - now

            self.assertLessEqual(delay, 900)

            now = state.next_attempt_at

        self.assertEqual(state.attempt_count, 20)
        self.assertEqual(state.consecutive_waits, 20)

        self.assertEqual(
            state.next_attempt_at - state.last_attempt_at,
            900,
        )

    def test_successful_progress_resets_wait_count(self):

        first = self.update()

        advanced = self.update(
            first,
            before=1,
            after=2,
            outcome=ArchiveExecutionState.ADVANCED,
            now=1030,
        )

        self.assertEqual(
            advanced.status,
            ArchiveRetryStatus.READY,
        )

        self.assertEqual(advanced.consecutive_waits, 0)
        self.assertIsNone(advanced.next_attempt_at)

        waiting = self.update(
            advanced,
            before=2,
            now=1030,
        )

        self.assertEqual(waiting.attempt_count, 3)
        self.assertEqual(waiting.consecutive_waits, 1)
        self.assertEqual(waiting.next_attempt_at, 1060)

    def test_journal_progress_supersedes_delay(self):

        state = self.update()

        self.assertEqual(
            self.assess(
                state,
                event_id=2,
                now=1001,
            ),
            RetryDecision.DUE,
        )

    def test_wait_after_external_progress_resets_delay(self):

        first = self.update()

        second = self.update(
            first,
            before=2,
            now=1001,
        )

        self.assertEqual(second.event_id, 2)
        self.assertEqual(second.attempt_count, 2)
        self.assertEqual(second.consecutive_waits, 1)
        self.assertEqual(second.next_attempt_at, 1031)

    def test_wait_with_new_journal_event_resets_delay(self):

        first = self.update()

        second = self.update(
            first,
            before=1,
            after=2,
            now=1030,
        )

        self.assertEqual(second.event_id, 2)
        self.assertEqual(second.consecutive_waits, 1)
        self.assertEqual(second.next_attempt_at, 1060)

    def test_review_is_persistent_hold(self):

        state = self.update(
            outcome=ArchiveExecutionState.REVIEW,
        )

        self.assertEqual(
            state.status,
            ArchiveRetryStatus.REVIEW,
        )

        self.assertEqual(
            self.assess(state, now=999999),
            RetryDecision.HOLD_REVIEW,
        )

        self.assertIsNone(state.next_attempt_at)

    def test_review_not_cleared_by_journal_progress(self):

        state = self.update(
            outcome=ArchiveExecutionState.REVIEW,
        )

        self.assertEqual(
            self.assess(
                state,
                event_id=2,
                now=2000,
            ),
            RetryDecision.HOLD_REVIEW,
        )

    def test_completed_operation_not_retried(self):

        state = self.update(
            outcome=ArchiveExecutionState.COMPLETE,
        )

        self.assertEqual(
            state.status,
            ArchiveRetryStatus.COMPLETE,
        )

        self.assertEqual(
            self.assess(state, now=2000),
            RetryDecision.COMPLETE,
        )

    def test_complete_with_new_event_is_conflict(self):

        state = self.update(
            outcome=ArchiveExecutionState.COMPLETE,
        )

        self.assertEqual(
            self.assess(state, event_id=2),
            RetryDecision.CONFLICT,
        )

    def test_clock_rollback_detected(self):

        state = self.update()

        self.assertEqual(
            self.assess(state, now=999),
            RetryDecision.CLOCK_UNCERTAIN,
        )

    def test_wrong_operation_detected(self):

        state = self.update()

        self.assertEqual(
            self.assess(
                state,
                operation_id=str(uuid4()),
            ),
            RetryDecision.CONFLICT,
        )

    def test_journal_rollback_detected(self):

        state = self.update(
            before=2,
        )

        self.assertEqual(
            self.assess(state, event_id=1),
            RetryDecision.CONFLICT,
        )

    def test_attempt_before_deadline_rejected(self):

        state = self.update()

        with self.assertRaises(ValueError):

            self.update(state, now=1029)

    def test_review_cannot_be_retried_automatically(self):

        state = self.update(
            outcome=ArchiveExecutionState.REVIEW,
        )

        with self.assertRaises(ValueError):

            self.update(state, now=2000)

    def test_advanced_requires_journal_progress(self):

        with self.assertRaises(ValueError):

            self.update(
                outcome=ArchiveExecutionState.ADVANCED,
            )

    def test_journal_moving_backwards_rejected(self):

        with self.assertRaises(ValueError):

            self.update(
                before=2,
                after=1,
            )

    def test_complete_cannot_change_journal_event(self):

        with self.assertRaises(ValueError):

            self.update(
                before=1,
                after=2,
                outcome=ArchiveExecutionState.COMPLETE,
            )

    def test_review_cannot_change_journal_event(self):

        with self.assertRaises(ValueError):

            self.update(
                before=1,
                after=2,
                outcome=ArchiveExecutionState.REVIEW,
            )

    def test_malformed_retry_state_rejected(self):

        state = self.update()

        for changes in (
            {"next_attempt_at": None},
            {"next_attempt_at": 999},
            {"consecutive_waits": 0},
            {"consecutive_waits": 2},
            {"attempt_count": 0},
            {"status": "DEFERRED"},
            {"event_id": 0},
            {"operation_id": "invalid"},
        ):

            with self.subTest(changes=changes):

                with self.assertRaises(ValueError):

                    replace(state, **changes)

    def test_timestamp_overflow_rejected(self):

        with self.assertRaises(ValueError):

            self.update(now=MAX_INTEGER - 1)


if __name__ == "__main__":
    unittest.main()
