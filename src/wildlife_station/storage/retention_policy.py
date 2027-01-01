"""Read-only retention planning. Never removes recording locations."""

from dataclasses import dataclass

from .disk_capacity import DiskCapacity, classify_capacity, CapacityThresholds


@dataclass(frozen=True)
class RetentionPolicy:
    trigger_percent: int = 20
    target_percent: int = 30
    minimum_age_seconds: int = 7 * 86400

    def __post_init__(self):
        if not (
            type(self.trigger_percent) is int
            and type(self.target_percent) is int
            and 0 < self.trigger_percent < self.target_percent <= 100
            and type(self.minimum_age_seconds) is int
            and self.minimum_age_seconds >= 0
        ):
            raise ValueError("Invalid retention policy")


@dataclass(frozen=True)
class RetentionRecording:
    recording_id: str
    size_bytes: int
    catalogued: bool = False
    protected: bool = True
    qualified: bool = False
    archive_confirmed: bool = False
    independent_remote_copy_verified: bool = False
    archived_at: int | None = None

    def __post_init__(self):
        if not isinstance(self.recording_id, str) or not self.recording_id:
            raise ValueError("Invalid recording identifier")

        if type(self.size_bytes) is not int or self.size_bytes <= 0:
            raise ValueError("Invalid recording size")

        for value in (
            self.catalogued,
            self.protected,
            self.qualified,
            self.archive_confirmed,
            self.independent_remote_copy_verified,
        ):
            if type(value) is not bool:
                raise ValueError("Invalid recording evidence")

        if self.archived_at is not None and (
            type(self.archived_at) is not int
            or self.archived_at < 0
        ):
            raise ValueError("Invalid archive timestamp")


@dataclass(frozen=True)
class RetentionDecision:
    recording_id: str
    selected: bool
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class RetentionPreview:
    pressure: bool
    target_release_bytes: int
    estimated_release_bytes: int
    decisions: tuple[RetentionDecision, ...]


def preview_retention(
    recordings,
    capacity,
    *,
    now,
    policy=RetentionPolicy(),
):
    """Estimate a retention plan. This is not deletion authorization."""

    if type(now) is not int or now < 0:
        raise ValueError("Invalid current timestamp")

    if not isinstance(policy, RetentionPolicy):
        raise ValueError("Invalid retention policy")

    if not isinstance(capacity, DiskCapacity):
        raise ValueError("Missing capacity information")

    classify_capacity(capacity, CapacityThresholds())

    recordings = tuple(recordings)

    if not all(isinstance(r, RetentionRecording) for r in recordings):
        raise ValueError("Invalid recording evidence")

    if len({r.recording_id for r in recordings}) != len(recordings):
        raise ValueError("Duplicate recording identifiers")

    pressure = (
        capacity.available_bytes * 100
        < capacity.total_bytes * policy.trigger_percent
    )

    target = (
        capacity.total_bytes * policy.target_percent + 99
    ) // 100

    needed = max(0, target - capacity.available_bytes) if pressure else 0
    estimated = 0
    decisions = []

    for r in sorted(
        recordings,
        key=lambda r: (
            r.archived_at is None,
            r.archived_at if r.archived_at is not None else 0,
            r.recording_id,
        ),
    ):
        reasons = []

        if capacity.read_only:
            reasons.append("READ_ONLY_VOLUME")
        if not pressure:
            reasons.append("NO_CAPACITY_PRESSURE")
        if not r.catalogued:
            reasons.append("NOT_CATALOGUED")
        if r.protected:
            reasons.append("PROTECTED")
        if not r.qualified:
            reasons.append("NOT_QUALIFIED")
        if not r.archive_confirmed:
            reasons.append("NO_CONFIRMED_ARCHIVE")
        if not r.independent_remote_copy_verified:
            reasons.append("NO_VERIFIED_INDEPENDENT_REMOTE_COPY")

        if r.archived_at is None:
            reasons.append("UNKNOWN_ARCHIVE_AGE")
        elif r.archived_at > now:
            reasons.append("CLOCK_UNCERTAIN")
        elif now - r.archived_at < policy.minimum_age_seconds:
            reasons.append("MINIMUM_AGE_NOT_REACHED")

        if not reasons and estimated >= needed:
            reasons.append("TARGET_ALREADY_REACHED")

        selected = not reasons

        if selected:
            estimated += r.size_bytes

        decisions.append(
            RetentionDecision(
                recording_id=r.recording_id,
                selected=selected,
                reasons=tuple(reasons),
            )
        )

    return RetentionPreview(
        pressure=pressure,
        target_release_bytes=needed,
        estimated_release_bytes=estimated,
        decisions=tuple(decisions),
    )
