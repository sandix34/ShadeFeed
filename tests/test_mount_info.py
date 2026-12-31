"""Tests for Linux mountinfo parsing and exact mount lookup."""

import unittest

from pathlib import Path
from unittest.mock import patch

from wildlife_station.storage.mount_info import (
    parse_mount_line,
    parse_mount_info,
    read_mount_info,
    find_exact_mount,
)


MODULE = "wildlife_station.storage.mount_info"

ROOT = (
    "25 1 179:2 / / rw,noatime shared:1 "
    "- ext4 /dev/mmcblk0p2 rw"
)

SSD = (
    "40 25 8:1 / /mnt/shadefeed rw,noatime "
    "- ext4 /dev/sda1 rw"
)


class MountInfoTests(unittest.TestCase):

    def test_root_mount_record(self):
        entry = parse_mount_line(ROOT)

        self.assertEqual(entry.mount_id, 25)
        self.assertEqual(entry.parent_id, 1)
        self.assertEqual(entry.device, (179, 2))
        self.assertEqual(entry.root, "/")
        self.assertEqual(entry.mount_point, "/")
        self.assertEqual(entry.filesystem_type, "ext4")
        self.assertEqual(entry.source, "/dev/mmcblk0p2")
        self.assertEqual(entry.optional_fields, ("shared:1",))
        self.assertFalse(entry.read_only)

    def test_mount_without_optional_fields(self):
        entry = parse_mount_line(SSD)

        self.assertEqual(entry.optional_fields, ())
        self.assertEqual(entry.device, (8, 1))
        self.assertEqual(entry.mount_point, "/mnt/shadefeed")

    def test_read_only_mount(self):
        entry = parse_mount_line(
            SSD.replace("rw,noatime", "ro,noatime")
        )

        self.assertTrue(entry.read_only)

    def test_read_only_superblock(self):
        entry = parse_mount_line(
            SSD.replace("/dev/sda1 rw", "/dev/sda1 ro")
        )

        self.assertTrue(entry.read_only)

    def test_escaped_mount_paths(self):
        entry = parse_mount_line(
            r"40 25 8:1 /dir\040name "
            r"/mnt/name\011tab\012line\134end "
            r"rw - ext4 /dev/sda1 rw"
        )

        self.assertEqual(entry.root, "/dir name")
        self.assertEqual(
            entry.mount_point,
            "/mnt/name\ttab\nline\\end",
        )

    def test_escaped_source(self):
        entry = parse_mount_line(
            r"40 25 8:1 / /mnt/shadefeed "
            r"rw - ext4 /dev/test\040disk rw"
        )

        self.assertEqual(entry.source, "/dev/test disk")

    def test_escape_sequences_are_decoded_once(self):
        entry = parse_mount_line(
            r"40 25 8:1 / /mnt/test\134040 "
            r"rw - ext4 /dev/sda1 rw"
        )

        self.assertEqual(
            entry.mount_point,
            r"/mnt/test\040",
        )

    def test_invalid_escape_rejected(self):
        with self.assertRaises(ValueError):
            parse_mount_line(
                r"40 25 8:1 / /mnt/test\999 "
                r"rw - ext4 /dev/sda1 rw"
            )

    def test_missing_separator_rejected(self):
        with self.assertRaises(ValueError):
            parse_mount_line(SSD.replace(" - ", " "))

    def test_invalid_device_identity_rejected(self):
        for device in ("invalid", "8", "8:1:2", "-1:2"):
            with self.subTest(device=device):
                with self.assertRaises(ValueError):
                    parse_mount_line(
                        SSD.replace("8:1", device)
                    )

    def test_invalid_mount_identifier_rejected(self):
        with self.assertRaises(ValueError):
            parse_mount_line(
                SSD.replace("40 25", "-1 25")
            )

    def test_relative_mount_path_rejected(self):
        with self.assertRaises(ValueError):
            parse_mount_line(
                SSD.replace("/mnt/shadefeed", "shadefeed")
            )

    def test_missing_access_mode_rejected(self):
        with self.assertRaises(ValueError):
            parse_mount_line(
                SSD.replace("rw,noatime", "noatime")
            )

    def test_conflicting_access_mode_rejected(self):
        with self.assertRaises(ValueError):
            parse_mount_line(
                SSD.replace("rw,noatime", "rw,ro")
            )

    def test_invalid_record_length_rejected(self):
        for line in ("40 25 8:1", SSD + " extra"):
            with self.subTest(line=line):
                with self.assertRaises(ValueError):
                    parse_mount_line(line)

    def test_invalid_field_separation_rejected(self):
        with self.assertRaises(ValueError):
            parse_mount_line(
                SSD.replace("40 25", "40  25")
            )

    def test_complete_mount_table(self):
        entries = parse_mount_info(ROOT + "\n" + SSD + "\n")

        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0].device, (179, 2))
        self.assertEqual(entries[1].device, (8, 1))

    def test_duplicate_mount_ids_rejected(self):
        with self.assertRaises(ValueError):
            parse_mount_info(ROOT + "\n" + ROOT)

    def test_exact_mount_lookup(self):
        entries = parse_mount_info(ROOT + "\n" + SSD)

        self.assertEqual(
            find_exact_mount(entries, "/mnt/shadefeed").mount_id,
            40,
        )

        self.assertIsNone(
            find_exact_mount(
                entries, "/mnt/shadefeed/archive"
            )
        )

        self.assertIsNone(
            find_exact_mount(entries, "/srv/shadefeed")
        )

    def test_ambiguous_mount_rejected(self):
        second = SSD.replace("40 25", "41 25")

        entries = parse_mount_info(SSD + "\n" + second)

        with self.assertRaises(ValueError):
            find_exact_mount(entries, "/mnt/shadefeed")

    def test_invalid_lookup_path_rejected(self):
        entries = parse_mount_info(ROOT)

        for path in ("relative", "/mnt/../shadefeed"):
            with self.subTest(path=path):
                with self.assertRaises(ValueError):
                    find_exact_mount(entries, path)

    def test_read_current_mount_namespace(self):
        with patch(
            MODULE + ".Path.read_text",
            autospec=True,
            return_value=ROOT + "\n" + SSD,
        ) as reader:

            entries = read_mount_info()

        reader.assert_called_once_with(
            Path("/proc/self/mountinfo"),
            encoding="utf-8",
            errors="surrogateescape",
        )

        self.assertEqual(len(entries), 2)


if __name__ == "__main__":
    unittest.main()
