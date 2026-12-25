"""One file with several movies. Run: python -m unittest discover -s tests"""

from __future__ import annotations

import json
import shutil
import sqlite3
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_mod  # noqa: E402
from app.db import Database  # noqa: E402
from app.scanner import scan_library  # noqa: E402

DISC = "Harbor Lights & Night Harbor 2 (2006)"


class SharedDiscTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.media = self.tmp / "media"
        (self.media / DISC).mkdir(parents=True)
        (self.media / "Other (2001).iso").write_bytes(b"other")
        self.file = self.media / DISC / f"{DISC}.iso"
        self.file.write_bytes(b"double")
        self.db = Database(self.tmp / "config")
        self.db.add_folder(str(self.media))
        scan_library(self.db)
        self.disc = next(m["id"] for m in self.db.list_movies() if "&" in m["title"])

    def titles(self) -> list[tuple[str, int]]:
        return [(m["title"], m["movies_on_disc"]) for m in self.db.list_movies()]

    def split(self, keep: bool = False) -> list[int]:
        new = [{"title": t, "year": 2004, "studio": "One"} for t in ("Harbor Lights 1", "Night Harbor 2")]
        return self.db.share_files(self.disc, new, keep)

    def test_the_page_is_replaced_by_its_movies(self) -> None:
        first, second = self.split()
        self.assertEqual(self.titles(), [("Harbor Lights 1", 2), ("Night Harbor 2", 2), ("Other", 1)])
        self.assertIsNone(self.db.get_movie(self.disc))
        movie = self.db.get_movie(first)
        self.assertEqual([(x["id"], x["title"]) for x in movie["same_disc"]], [(second, "Night Harbor 2")])
        self.assertEqual(movie["files"][0]["path"], str(self.file))

    def test_scans_keep_the_movies_of_a_disc(self) -> None:
        self.split()
        before = self.titles()
        self.file.write_bytes(b"another size")
        res = scan_library(self.db)
        self.assertEqual((res["files_added"], res["files_removed"]), (0, 0))
        self.assertEqual(self.titles(), before)
        self.assertEqual({m["files"][0]["size_bytes"] for m in self.db.list_movies() if m["movies_on_disc"] == 2}, {12})

    def test_a_moved_disc_keeps_its_movies(self) -> None:
        ids = self.split()
        target = self.media / "Moved" / self.file.name
        target.parent.mkdir()
        self.file.rename(target)
        scan_library(self.db)
        self.assertEqual(self.titles(), [("Harbor Lights 1", 2), ("Night Harbor 2", 2), ("Other", 1)])
        self.assertEqual([[f["path"] for f in self.db.get_movie(i)["files"]] for i in ids], [[str(target)]] * 2)

    def test_a_deleted_disc_takes_its_movies_along(self) -> None:
        self.split()
        self.file.unlink()  # its folder stays, now empty
        self.assertEqual(scan_library(self.db)["errors"], [])
        self.assertEqual(self.titles(), [("Other", 1)])

    def test_a_movie_can_be_taken_off_the_disc(self) -> None:
        ids = self.split(keep=True)
        self.assertEqual((len(ids), ids[0]), (3, self.disc))
        self.assertTrue(self.db.unshare_files(ids[0], ids[1]))
        self.assertIsNone(self.db.get_movie(ids[1]))
        self.assertFalse(self.db.unshare_files(ids[0], ids[0]))
        other = next(m["id"] for m in self.db.list_movies() if m["title"] == "Other")
        self.assertFalse(self.db.unshare_files(ids[0], other))
        self.assertEqual(self.titles(), [("Harbor Lights & Night Harbor 2", 2), ("Night Harbor 2", 2), ("Other", 1)])

    def test_nothing_changes_when_a_movie_cannot_be_created(self) -> None:
        with self.assertRaises(ValueError):
            self.db.share_files(self.disc, [{"title": "New", "year": 1, "studio": ""}, {"title": "Other", "year": 2001, "studio": ""}], False)
        self.assertEqual(len(self.db.list_movies()), 2)

    def test_databases_of_earlier_versions_are_updated(self) -> None:
        old = self.tmp / "old"
        old.mkdir()
        shutil.copy(self.db.db_path, old / self.db.db_path.name)
        with sqlite3.connect(self.db.db_path) as src, sqlite3.connect(old / self.db.db_path.name) as conn:
            src.backup(conn)
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'media_files'").fetchone()[0]
            sql = sql.replace("path TEXT NOT NULL,  --", "path TEXT NOT NULL UNIQUE,  --").replace("UNIQUE (path, movie_id),", "")
            conn.execute("ALTER TABLE media_files RENAME TO saved")
            conn.execute(sql)
            conn.execute("INSERT INTO media_files SELECT * FROM saved")
            conn.execute("DROP TABLE saved")
        rows = lambda db: [tuple(r) for r in db.connect().execute("SELECT * FROM media_files ORDER BY id")]
        db = Database(old)
        self.assertEqual(rows(db), rows(self.db))
        self.assertEqual(len(db.list_backups()), 1)
        self.assertEqual(len(db.share_files(self.disc, [{"title": "A", "year": 1, "studio": ""}, {"title": "B", "year": 1, "studio": ""}], False)), 2)
        wish = db.add_wish("Wished", 2000, "Any DVD", "High", "")
        db.share_files(next(m["id"] for m in db.list_movies() if m["title"] == "Other"), [wish], True)
        self.assertEqual(db.get_movie(wish)["wanted"], "")  # the triggers are there again
        self.assertEqual(len(Database(old).list_backups()), 1)  # done once

    def test_share_from_the_page(self) -> None:
        server = server_mod.AppServer(("127.0.0.1", 0), self.db, self.media)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)

        def post(path: str, body: dict) -> tuple[int, dict]:
            url = f"http://127.0.0.1:{server.server_port}/api/movies/{path}"
            try:
                with urllib.request.urlopen(urllib.request.Request(url, json.dumps(body).encode(), method="POST"), timeout=10) as res:
                    return res.status, json.load(res)
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, json.load(exc)

        (self.db.posters_dir / "double.jpg").write_bytes(b"cover")
        self.db.update_movie(self.disc, {"poster_url": "http://x/double.jpg", "poster_path": "double.jpg"})
        wish = self.db.add_wish("Night Harbor #2", 2005, "Any DVD", "High", "")
        self.db.update_movie(wish, {"scraper_source": "IAFD", "scraper_id": "http://iafd/2"})
        first = {"title": "Harbor Lights", "year": 2004, "scraper_db_id": 1, "scraper_id": "http://iafd/1"}
        second = {"title": "Night Harbor 2", "year": 2005, "scraper_db_id": 1, "scraper_id": "http://iafd/2"}
        with mock.patch.object(server.scraper, "start", return_value=7) as start:
            self.assertEqual(post(f"{self.disc}/share", {"movies": [first]})[0], 400)
            self.assertEqual(post("999/share", {"movies": [first, second]})[0], 404)
            status, res = post(f"{self.disc}/share", {"movies": [first, second, second], "use_cover": True})
        self.assertEqual((status, res["task_id"], res["ids"][1]), (201, 7, wish))
        start.assert_called_once()
        self.assertEqual(start.call_args.kwargs["picks"], {res["ids"][0]: first})  # the wish has its details already
        self.assertEqual(self.db.get_movie(wish)["wanted"], "")
        for movie_id in res["ids"]:
            self.assertEqual(self.db.cover_file(movie_id), b"cover")
        status, movie = post(f"{wish}/unshare", {"movie_id": res["ids"][0]})
        self.assertEqual((status, movie["same_disc"]), (200, []))
        self.assertEqual(post(f"{wish}/unshare", {"movie_id": 999})[0], 404)


if __name__ == "__main__":
    unittest.main()
