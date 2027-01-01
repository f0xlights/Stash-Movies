"""New files are added without a scan, and nothing else is read. Run: python -m unittest discover -s tests"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import scanner, watcher
from app.db import Database
from app.watcher import SETTLE_SECONDS, Event, LibraryWatcher, folders_to_watch


class WatcherCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.media = Path(tmp.name) / "media"
        self.media.mkdir()
        self.db = Database(Path(tmp.name) / "config")
        self.db.add_folder(str(self.media))
        self.scraper = mock.Mock()

    def write(self, name: str, text: str = "") -> str:
        path = self.media / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text or name)
        return str(path)

    def titles(self) -> list[str]:
        return sorted(m["title"] for m in self.db.list_movies())


class WatcherTests(WatcherCase):
    def setUp(self) -> None:
        super().setUp()
        self.notify = mock.Mock()
        self.watcher = LibraryWatcher(self.db, self.scraper, self.notify)

    def event(self, path: str, now: float, is_dir: bool = False, gone: bool = False) -> None:
        self.watcher.handle([Event(path, is_dir, gone)], now)

    def test_a_new_folder_is_added_when_its_file_is_complete(self) -> None:
        path = self.write("New Movie (2005)/New Movie (2005).iso")
        self.event(os.path.dirname(path), 0, is_dir=True)
        self.notify.add.assert_called_once_with(os.path.dirname(path))
        self.watcher.update(SETTLE_SECONDS - 1)
        self.assertEqual(self.titles(), [])
        self.write("New Movie (2005)/New Movie (2005).iso", "still being copied")
        self.watcher.update(SETTLE_SECONDS + 1)
        self.assertEqual(self.titles(), [])
        with mock.patch.object(os, "walk", side_effect=AssertionError("scanned")):
            self.watcher.update(2 * SETTLE_SECONDS + 1)
        self.assertEqual(self.titles(), ["New Movie"])
        self.assertFalse(self.watcher.waiting)
        self.scraper.start.assert_called_once_with()

    def test_other_files_and_hidden_folders_are_left_out(self) -> None:
        self.event(self.write("notes.txt"), 0)
        self.event(os.path.dirname(self.write(".Recycle.Bin/Old.iso")), 0, is_dir=True)
        self.event(str(self.media.parent / "elsewhere.iso"), 0)
        self.assertFalse(self.watcher.waiting)
        self.notify.add.assert_not_called()

    def test_a_moved_movie_keeps_its_data(self) -> None:
        old = self.write("Some Movie.iso")
        scanner.scan_library(self.db)
        mid = self.db.list_movies()[0]["id"]
        self.db.update_movie(mid, {"title": "Title of the Site"})
        os.makedirs(self.media / "Sub")
        new = shutil.move(old, self.media / "Sub" / "Some Movie.iso")
        self.event(old, 0, gone=True)
        self.event(str(self.media / "Sub"), 0, is_dir=True)
        self.watcher.update(SETTLE_SECONDS + 1)
        self.watcher.update(2 * SETTLE_SECONDS + 1)
        movie = self.db.get_movie(mid)
        self.assertEqual((movie["title"], [f["path"] for f in movie["files"]]), ("Title of the Site", [str(new)]))
        self.assertEqual(len(self.db.list_movies()), 1)

    def test_a_deleted_folder_is_removed_and_the_rest_stays(self) -> None:
        gone = os.path.dirname(self.write("One/One.iso"))
        self.write("One More/One More.iso")
        scanner.scan_library(self.db)
        shutil.rmtree(gone)
        self.event(gone, 0, is_dir=True, gone=True)
        self.watcher.update(2 * SETTLE_SECONDS + 1)
        self.assertEqual(self.titles(), ["One More"])
        self.scraper.start.assert_not_called()

    def test_only_folders_that_receive_movies_are_watched(self) -> None:
        for name in ("A/A.iso", "B/B Disc 1.iso", "B/B Disc 2.iso", "Studio/C/C.iso", "Many/D.iso", "Many/E.iso"):
            self.write(name)
        scanner.scan_library(self.db)
        expected = {str(self.media), str(self.media / "Studio"), str(self.media / "Many")}
        self.assertEqual(folders_to_watch(self.db.list_folders(), self.db.list_media_file_paths()), expected)
        self.notify.add.side_effect = OSError(2, "No such file")
        self.watcher.refresh()
        self.watcher.refresh()  # a folder that cannot be watched is not looked up every minute
        self.assertEqual(self.notify.add.call_count, 3)

    def test_a_scan_opens_only_new_and_changed_files(self) -> None:
        self.write("A.iso"), self.write("B.iso")
        with mock.patch.object(scanner, "inspect_iso_udf_label", return_value="ISO-9660") as opened:
            scanner.scan_library(self.db)
            self.assertEqual(opened.call_count, 2)
            opened.reset_mock()
            self.write("B.iso", "another size"), self.write("C.iso")
            scanner.scan_library(self.db)
        self.assertEqual(sorted(c.args[0].name for c in opened.call_args_list), ["B.iso", "C.iso"])


@unittest.skipUnless(sys.platform == "linux", "only Linux reports changes in folders")
class InotifyTests(WatcherCase):
    def setUp(self) -> None:
        super().setUp()
        self.notify = watcher.Inotify()
        self.addCleanup(self.notify.close)
        self.watcher = LibraryWatcher(self.db, self.scraper, self.notify)
        self.watcher.refresh()

    def run_until(self, titles: list[str]) -> None:
        end = time.monotonic() + 10
        with mock.patch.object(watcher, "SETTLE_SECONDS", 0.2):
            while self.titles() != titles and time.monotonic() < end:
                self.watcher.handle(self.notify.read(0.1), time.monotonic())
                self.watcher.update(time.monotonic())
        self.assertEqual(self.titles(), titles)

    def test_files_are_added_moved_and_removed(self) -> None:
        self.write("One.iso")
        self.run_until(["One"])
        self.write("Studio/Two/Two.iso")
        self.run_until(["One", "Two"])
        self.write("Studio/Two/Three.iso")  # in a folder that was not there at the start
        self.run_until(["One", "Three", "Two"])
        os.rename(self.media / "Studio", self.media / "Renamed")
        self.write("Renamed/Two/Four.iso")
        self.run_until(["Four", "One", "Three", "Two"])
        shutil.rmtree(self.media / "Renamed")
        self.run_until(["One"])


if __name__ == "__main__":
    unittest.main()
