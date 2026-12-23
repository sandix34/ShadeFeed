"""Run media qualification in a dedicated worker thread."""

from collections import deque
from threading import Condition, Event, Thread


class QualificationWorker:
    """Execute qualification cycles independently."""

    MAX_REPORTS = 64

    def __init__(self, engine_context):

        self._engine_context = engine_context

        self._condition = Condition()
        self._stop = Event()

        self._pending = None
        self._reset_required = False

        self._reports = deque()
        self._error = None

        self._thread = Thread(
            target=self._run,
            name="shadefeed-qualification",
        )

    def start(self):
        """Start the worker thread."""

        self._thread.start()

    def _check_error(self):

        if self._error is not None:

            raise RuntimeError(
                "Qualification worker failed"
            ) from self._error

    def submit(self, logs_ready):
        """Submit the latest log readiness state."""

        if type(logs_ready) is not bool:
            raise ValueError("Invalid log readiness")

        with self._condition:

            self._check_error()

            if (
                self._stop.is_set()
                or not self._thread.is_alive()
            ):
                raise RuntimeError(
                    "Qualification worker is not running"
                )

            self._pending = logs_ready

            if not logs_ready:
                self._reset_required = True

            self._condition.notify()

    def poll(self):
        """Return the oldest unread report, if any."""

        with self._condition:

            self._check_error()

            if not self._reports:
                return None

            return self._reports.popleft()

    def _run(self):

        try:

            with self._engine_context() as engine:

                while True:

                    with self._condition:

                        self._condition.wait_for(
                            lambda: (
                                self._stop.is_set()
                                or self._pending is not None
                            )
                        )

                        if self._stop.is_set():
                            return

                        ready = self._pending
                        reset_required = self._reset_required

                        self._pending = None
                        self._reset_required = False

                    if reset_required and ready:

                        engine.run_cycle(
                            logs_ready=False,
                            stop_event=self._stop,
                        )

                    if self._stop.is_set():
                        return

                    report = engine.run_cycle(
                        logs_ready=ready,
                        stop_event=self._stop,
                    )

                    with self._condition:

                        if len(self._reports) >= self.MAX_REPORTS:
                            raise RuntimeError(
                                "Qualification report backlog exceeded"
                            )

                        self._reports.append(report)

        except Exception as error:

            with self._condition:

                self._error = error
                self._stop.set()
                self._condition.notify_all()

    def close(self):
        """Request a cooperative stop and join the thread."""

        with self._condition:

            self._stop.set()
            self._condition.notify_all()

        if self._thread.ident is not None:
            self._thread.join()