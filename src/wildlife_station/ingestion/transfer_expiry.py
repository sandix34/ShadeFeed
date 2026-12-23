"""Track pending transfer observation time."""

import math
import time


DEFAULT_TIMEOUT_SECONDS = 600
EXPIRY_REASON = "No upload outcome before timeout"

class TransferExpiry:

    def __init__(
        self,
        timeout_seconds=DEFAULT_TIMEOUT_SECONDS,
        clock=time.monotonic,
    ):
        if (
            not math.isfinite(timeout_seconds)
            or timeout_seconds <= 0
        ):
            raise ValueError("Invalid transfer timeout")

        self.timeout_seconds = timeout_seconds
        self.clock = clock
        self.first_seen = {}

    def observe(self, pending_ids):
        """Return pending attempts whose observation expired."""

        now = self.clock()
        pending = set(pending_ids)

        self.first_seen = {
            event_id: first_seen
            for event_id, first_seen in self.first_seen.items()
            if event_id in pending
        }

        for event_id in pending:
            self.first_seen.setdefault(event_id, now)

        return sorted(
            event_id
            for event_id, first_seen in self.first_seen.items()
            if now - first_seen >= self.timeout_seconds
        )