"""Read and interpret Linux mount table information."""

import re

from dataclasses import dataclass
from pathlib import Path


_ESCAPES = {
    "040": " ",
    "011": "\t",
    "012": "\n",
    "134": "\\",
}


@dataclass(frozen=True)
class MountEntry:
    mount_id: int
    parent_id: int
    major: int
    minor: int
    root: str
    mount_point: str
    mount_options: frozenset[str]
    optional_fields: tuple[str, ...]
    filesystem_type: str
    source: str
    super_options: frozenset[str]

    @property
    def device(self):
        return (self.major, self.minor)

    @property
    def read_only(self):
        return (
            "ro" in self.mount_options
            or "ro" in self.super_options
        )


def _decode_field(value):
    """Decode mountinfo pathname escape sequences."""

    pattern = r"\\(040|011|012|134)"

    remaining = re.sub(pattern, "", value)

    if "\\" in remaining or "\x00" in value:
        raise ValueError("Invalid mountinfo escape sequence")

    return re.sub(
        pattern,
        lambda match: _ESCAPES[match.group(1)],
        value,
    )


def parse_mount_line(line):
    """Parse one Linux mountinfo record."""

    fields = line.rstrip("\n").split(" ")

    if "" in fields:
        raise ValueError("Invalid mountinfo field separation")

    try:
        separator = fields.index("-", 6)

        if len(fields) != separator + 4:
            raise ValueError("Invalid mountinfo record length")

        mount_id = int(fields[0])
        parent_id = int(fields[1])

        major, minor = (
            int(value) for value in fields[2].split(":")
        )

        if (
            mount_id <= 0
            or parent_id < 0
            or major < 0
            or minor < 0
        ):
            raise ValueError("Invalid mount identity")

        root = _decode_field(fields[3])
        mount_point = _decode_field(fields[4])

        if not (
            root.startswith("/")
            and mount_point.startswith("/")
        ):
            raise ValueError("Invalid mount path")

        mount_options = frozenset(fields[5].split(","))
        super_options = frozenset(
            fields[separator + 3].split(",")
        )

        for options in (mount_options, super_options):

            if len(options.intersection({"ro", "rw"})) != 1:
                raise ValueError("Invalid mount access mode")

        return MountEntry(
            mount_id=mount_id,
            parent_id=parent_id,
            major=major,
            minor=minor,
            root=root,
            mount_point=mount_point,
            mount_options=mount_options,
            optional_fields=tuple(fields[6:separator]),
            filesystem_type=fields[separator + 1],
            source=_decode_field(fields[separator + 2]),
            super_options=super_options,
        )

    except (IndexError, ValueError) as error:
        raise ValueError(
            "Malformed mountinfo record"
        ) from error


def parse_mount_info(text):
    """Parse the complete mount table."""

    entries = tuple(
        parse_mount_line(line)
        for line in text.split("\n")
        if line
    )

    mount_ids = {
        entry.mount_id
        for entry in entries
    }

    if len(mount_ids) != len(entries):
        raise ValueError("Duplicate mount ID")

    return entries


def read_mount_info():
    """Read the mount namespace of the current process."""

    text = Path("/proc/self/mountinfo").read_text(
        encoding="utf-8",
        errors="surrogateescape",
    )

    return parse_mount_info(text)


def find_exact_mount(entries, mount_point):
    """Find an exact mount point without accepting a parent mount."""

    path = Path(mount_point)

    if not path.is_absolute() or ".." in path.parts:
        raise ValueError("Invalid mount point")

    matches = [
        entry
        for entry in entries
        if entry.mount_point == str(path)
    ]

    if len(matches) > 1:
        raise ValueError("Ambiguous mount point")

    return matches[0] if matches else None
