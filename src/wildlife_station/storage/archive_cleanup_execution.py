"""Execute one recoverable archive cleanup transition."""

import sqlite3

from dataclasses import dataclass
from enum import Enum

from .archive_preparation import _check_catalog
from .archive_assessment import ArchiveAssessmentError
from .archive_execution import (
    _exclusive_volume,
    ArchiveExecutionError,
    ArchiveExecutionWait,
)
from .archive_durability import ArchiveDurabilityError
from .archive_cleanup_store import (
    _validate_request,
    inspect_archive_cleanup,
    authorize_archive_cleanup,
    complete_archive_cleanup,
    ArchiveCleanupStoreError,
)
from .archive_cleanup_policy import ArchiveCleanupAction
from .archive_cleanup_removal import (
    remove_archive_temporary_link,
    ArchiveCleanupRemovalError,
)
from .volume_access import VolumeAccessError


class CleanupExecutionState(str, Enum):

    ADVANCED = "ADVANCED"
    COMPLETE = "COMPLETE"
    WAIT = "WAIT"
    REVIEW = "REVIEW"


@dataclass(frozen=True)
class CleanupExecutionResult:

    operation_id: str
    state: CleanupExecutionState
    reason: str
    action: ArchiveCleanupAction | None = None

    @property
    def complete(self):
        return self.state == CleanupExecutionState.COMPLETE


def execute_archive_cleanup_step(
    connection, handle, operation_id
):
    """Advance cleanup by at most one recoverable transition."""

    _check_catalog(connection)
    _validate_request(handle, operation_id)

    action = None

    def result(state, reason):
        return CleanupExecutionResult(
            operation_id=operation_id,
            state=state,
            reason=reason,
            action=action,
        )

    try:

        with _exclusive_volume(handle):

            observation = inspect_archive_cleanup(
                connection, handle, operation_id
            )

            action = observation.decision.action

            if action == ArchiveCleanupAction.WAIT:
                return result(
                    CleanupExecutionState.WAIT,
                    observation.decision.reason,
                )

            if action == ArchiveCleanupAction.REVIEW:
                return result(
                    CleanupExecutionState.REVIEW,
                    observation.decision.reason,
                )

            if action == ArchiveCleanupAction.AUTHORIZE:

                authorize_archive_cleanup(
                    connection, handle, operation_id
                )

                return result(
                    CleanupExecutionState.ADVANCED,
                    "Persistent cleanup authorization recorded",
                )

            if action == ArchiveCleanupAction.VERIFY_REMOVED:

                complete_archive_cleanup(
                    connection, handle, operation_id
                )

                return result(
                    CleanupExecutionState.COMPLETE,
                    "Cleanup durably completed",
                )

            if action == ArchiveCleanupAction.CONFIRM_COMPLETE:
                return result(
                    CleanupExecutionState.COMPLETE,
                    "Cleanup already complete",
                )

        if action == ArchiveCleanupAction.REMOVE_TEMPORARY:

            removed = remove_archive_temporary_link(
                connection, handle, operation_id
            )

            if removed.decision.action == (
                ArchiveCleanupAction.CONFIRM_COMPLETE
            ):
                return result(
                    CleanupExecutionState.COMPLETE,
                    "Cleanup already complete",
                )

            if removed.decision.action != (
                ArchiveCleanupAction.VERIFY_REMOVED
            ):
                return result(
                    CleanupExecutionState.REVIEW,
                    "Unexpected removal evidence",
                )

            return result(
                CleanupExecutionState.ADVANCED,
                "Authorized temporary link removed",
            )

        return result(
            CleanupExecutionState.REVIEW,
            "Unsupported cleanup decision",
        )

    except (
        ArchiveExecutionWait,
        VolumeAccessError,
        OSError,
        sqlite3.OperationalError,
    ) as error:

        return result(CleanupExecutionState.WAIT, str(error))

    except (
        ArchiveCleanupStoreError,
        ArchiveCleanupRemovalError,
        ArchiveExecutionError,
        ArchiveAssessmentError,
        ArchiveDurabilityError,
        sqlite3.Error,
    ) as error:

        return result(CleanupExecutionState.REVIEW, str(error))
