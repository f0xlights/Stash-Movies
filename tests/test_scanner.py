"""Run with: python -m unittest discover -s tests"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import scanner
from app.db import Database
from app.scanner import parse_filename, scan_library


class ParseFilenameTests(unittest.TestCase):
    def test_labels_and_titles(self) -> None:
        cases = {
            "Some Movie DVD9.iso": ("Some Movie", None, ""),
            "Some_Movie_DVD5.iso": ("Some Movie", None, ""),
            "Some Movie DVD-9.iso": ("Some Movie", None, ""),
            "Some Movie (2004) [DVD9].iso": ("Some Movie", 2004, ""),
            "Some Movie DVD9 Disc 2.iso": ("Some Movie", None, "Disc 2"),
            "Some Movie DVD9 Extras.iso": ("Some Movie", None, "Extras"),
            "Some Movie DVD1.iso": ("Some Movie", None, "Disc 1"),
            "Some Movie CD2.bin": ("Some Movie", None, "Disc 2"),
            "Some Movie (2004) Disc 2 Extras.iso": ("Some Movie", 2004, "Disc 2 · Extras"),
            "Some Movie Part 2.mp4": ("Some Movie Part 2", None, ""),
            "Some.Movie.Part.02.2007.mp4": ("Some Movie Part 2", 2007, ""),
            "Some Movie (2005) Part 2.mp4": ("Some Movie Part 2", 2005, ""),
            "Some Movie (2005) Part II.mp4": ("Some Movie Part II", 2005, ""),
            "Some Movie Part 2 Disc 1.iso": ("Some Movie Part 2", None, "Disc 1"),
        }
        for name, expected in cases.items():
            with self.subTest(name):
                self.assertEqual(parse_filename(Path(name)), expected)

    def test_dvd5_is_a_disc_number_next_to_dvd4(self) -> None:
        siblings = {f"some movie dvd{n}" for n in range(1, 6)}
        self.assertEqual(parse_filename(Path("Some Movie DVD5.iso"), siblings), ("Some Movie", None, "Disc 5"))


class ScanTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        self.media = tmp / "media"
        self.media.mkdir()
        self.db = Database(tmp / "config")
        self.db.add_folder(str(self.media))

    def add(self, *names: str) -> None:
        for name in names:
            path = self.media / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(name.encode())

    def library(self) -> dict[str, list[tuple[str, str]]]:
        return {
            m["title"]: sorted((os.path.relpath(f["path"], self.media), f["disc_label"]) for f in m["files"])
            for m in self.db.list_movies()
        }

    def index_as_before(self, name: str, title: str, label: str) -> int:
        """Store a file the way the previous version did."""
        self.add(name)
        info = {"path": str(self.media / name), "ext": "MP4", "size_bytes": 1, "disc_type": "MP4", "disc_label": label}
        return self.db.upsert_movie_with_file(title, None, info)[0]

    def test_discs_grouped_and_sequel_separate(self) -> None:
        self.add("Some Movie Disc 1.iso", "Some Movie Disc 2.iso", "Some Movie.mp4", "Some Movie Part 2.mp4")
        scan_library(self.db)
        self.assertEqual(
            self.library(),
            {
                "Some Movie": [
                    ("Some Movie Disc 1.iso", "Disc 1"),
                    ("Some Movie Disc 2.iso", "Disc 2"),
                    ("Some Movie.mp4", ""),
                ],
                "Some Movie Part 2": [("Some Movie Part 2.mp4", "")],
            },
        )

    def test_existing_merged_sequel_is_separated(self) -> None:
        movie_id = self.index_as_before("Some Movie.mp4", "Some Movie", "")
        self.index_as_before("Some Movie Part 2.mp4", "Some Movie", "Disc 2")
        self.db.update_movie(movie_id, {"studio": "Kept"})
        for _ in range(2):
            scan_library(self.db)
            self.assertEqual(
                self.library(),
                {"Some Movie": [("Some Movie.mp4", "")], "Some Movie Part 2": [("Some Movie Part 2.mp4", "")]},
            )
        self.assertEqual(self.db.get_movie(movie_id)["studio"], "Kept")

    def test_existing_lone_sequel_is_renamed_in_place(self) -> None:
        movie_id = self.index_as_before("Some Movie Part 2.mp4", "Some Movie", "Disc 2")
        scan_library(self.db)
        self.assertEqual(self.db.get_movie(movie_id)["title"], "Some Movie Part 2")

    def test_existing_discs_of_a_sequel_are_joined(self) -> None:
        self.index_as_before("Some Movie Part 2 Disc 1.mp4", "Some Movie Disc 1", "Disc 2")
        self.index_as_before("Some Movie Part 2 Disc 2.mp4", "Some Movie Disc 2", "Disc 2")
        for _ in range(2):
            scan_library(self.db)
            self.assertEqual(
                self.library(),
                {
                    "Some Movie Part 2": [
                        ("Some Movie Part 2 Disc 1.mp4", "Disc 1"),
                        ("Some Movie Part 2 Disc 2.mp4", "Disc 2"),
                    ]
                },
            )

    def test_organized_movie_is_not_split(self) -> None:
        movie_id = self.index_as_before("Some Movie Part 1.mp4", "Some Movie", "Disc 1")
        self.index_as_before("Some Movie Part 2.mp4", "Some Movie", "Disc 2")
        self.db.bulk_set_organized([movie_id], True)
        before = self.library()
        scan_library(self.db)
        self.assertEqual(self.library(), before)

    def test_deleted_files_are_removed(self) -> None:
        self.add("Keep.mp4", "Set Disc 1.iso", "Set Disc 2.iso", "Gone/Gone.mp4", "Whole/Whole.mp4")
        scan_library(self.db)
        (self.media / "Set Disc 2.iso").unlink()
        (self.media / "Gone/Gone.mp4").unlink()  # leaves an empty movie folder behind
        shutil.rmtree(self.media / "Whole")
        res = scan_library(self.db)
        self.assertEqual((res["files_removed"], res["errors"]), (3, []))
        self.assertEqual(
            self.library(), {"Keep": [("Keep.mp4", "")], "Set": [("Set Disc 1.iso", "Disc 1")]}
        )

    def assert_scan_keeps_everything(self) -> None:
        before = self.library()
        res = scan_library(self.db)
        self.assertEqual(res["files_removed"], 0)
        self.assertTrue(res["errors"])
        self.assertEqual(self.library(), before)

    def test_missing_library_folder_keeps_entries(self) -> None:
        self.add("A.mp4", "B.mp4")
        scan_library(self.db)
        shutil.rmtree(self.media)
        self.assert_scan_keeps_everything()

    def test_empty_mount_point_keeps_entries(self) -> None:
        self.add("A.mp4", "sub/B.mp4")
        scan_library(self.db)
        shutil.rmtree(self.media)
        self.media.mkdir()
        self.assert_scan_keeps_everything()

    def test_empty_nested_mount_point_keeps_entries(self) -> None:
        self.add("A.mp4", "disk1/B/B.mp4", "disk1/C/C.mp4")
        scan_library(self.db)
        shutil.rmtree(self.media / "disk1")
        (self.media / "disk1").mkdir()
        self.assert_scan_keeps_everything()

    def test_unreadable_folder_keeps_entries(self) -> None:
        # Simulated, because permission bits do not apply when the tests run as root
        self.add("A.mp4", "sub/B.mp4")
        scan_library(self.db)
        real_scandir, real_lstat = os.scandir, os.lstat

        def denied(real):
            def call(path=".", *args, **kwargs):
                if str(path).startswith(str(self.media)):
                    raise PermissionError(13, "Permission denied", str(path))
                return real(path, *args, **kwargs)

            return call

        with mock.patch.object(scanner.os, "scandir", denied(real_scandir)), mock.patch.object(
            scanner.os, "lstat", denied(real_lstat)
        ):
            self.assert_scan_keeps_everything()

    def test_folder_type_change_keeps_files_still_on_disk(self) -> None:
        self.add("A.mp4", "B.iso")
        scan_library(self.db)
        self.db.update_folder(self.db.list_folders()[0]["id"], label="MP4")
        self.assertEqual(scan_library(self.db)["files_removed"], 0)

    def test_moved_file_keeps_its_movie(self) -> None:
        self.add("A.mp4", "B.mp4")
        scan_library(self.db)
        movie_id = next(m["id"] for m in self.db.list_movies() if m["title"] == "A")
        self.db.update_movie(movie_id, {"title": "Scraped Title", "studio": "Kept"})
        (self.media / "new").mkdir()
        (self.media / "A.mp4").rename(self.media / "new/A.mp4")
        scan_library(self.db)
        self.assertEqual(self.library(), {"Scraped Title": [("new/A.mp4", "")], "B": [("B.mp4", "")]})
        self.assertEqual(self.db.get_movie(movie_id)["studio"], "Kept")

    def test_moved_sequel_is_not_merged_again(self) -> None:
        self.index_as_before("Some Movie.mp4", "Some Movie", "")
        self.index_as_before("Some Movie Part 2.mp4", "Some Movie", "Disc 2")
        with self.db.connect() as conn:
            conn.execute("UPDATE media_files SET size_bytes = ?", (len("Some Movie Part 2.mp4"),))
        (self.media / "new").mkdir()
        (self.media / "Some Movie Part 2.mp4").rename(self.media / "new/Some Movie Part 2.mp4")
        scan_library(self.db)
        self.assertEqual(
            self.library(),
            {"Some Movie": [("Some Movie.mp4", "")], "Some Movie Part 2": [("new/Some Movie Part 2.mp4", "")]},
        )


if __name__ == "__main__":
    unittest.main()
