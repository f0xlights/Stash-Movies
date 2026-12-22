"""Movies that would end up with the same title and year. Run: python -m unittest discover tests"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_mod  # noqa: E402
from app.db import Database  # noqa: E402
from app.logger import get_tasks  # noqa: E402


class DuplicateTitleTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name))
        self.heat = self._add("Heat", 1995)
        self.rip = self._add("heat rip", None)
        self.alien = self._add("Alien", 1979)
        self.server = server_mod.AppServer(("127.0.0.1", 0), self.db, Path(tmp.name))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def _add(self, title: str, year: int | None) -> int:
        info = {"path": f"/media/{title}.mp4", "ext": "mp4", "size_bytes": 1, "disc_type": "MP4"}
        return self.db.upsert_movie_with_file(title, year, info)[0]

    def _request(self, method: str, path: str, body: dict) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        req = urllib.request.Request(url, json.dumps(body).encode(), method=method)
        try:
            with urllib.request.urlopen(req, timeout=10) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    @staticmethod
    def _scraper(db, title, year, scraper_id=None):
        if title == "heat rip":
            return {"title": "Heat", "year": 1995, "studio": "Scraped"}, ""
        return {"title": title, "year": year, "studio": "Scraped"}, ""

    def _identify(self, ids: list[int]) -> dict:
        status, res = self._request("POST", "/api/movies/identify", {"ids": ids})
        self.assertEqual(status, 202)
        deadline = time.time() + 5
        while time.time() < deadline:
            task = next(t for t in get_tasks() if t["id"] == res["task_id"])
            if task["status"] != "running":
                return task
            time.sleep(0.02)
        self.fail("Identify task never finished")

    def test_edit_conflict_is_explained_and_saves_nothing(self) -> None:
        status, res = self._request(
            "PATCH", f"/api/movies/{self.rip}", {"title": "HEAT", "year": 1995, "studio": "New"}
        )
        self.assertEqual(status, 409)
        self.assertIn('Another movie is already named "HEAT" (1995)', res["error"])
        movie = self.db.get_movie(self.rip)
        self.assertEqual((movie["title"], movie["studio"]), ("heat rip", ""))

    def test_same_title_with_another_year_and_resaving_itself_are_allowed(self) -> None:
        self.assertEqual(self._request("PATCH", f"/api/movies/{self.rip}", {"title": "Heat", "year": 1986})[0], 200)
        self.assertEqual(self._request("PATCH", f"/api/movies/{self.heat}", {"title": "Heat", "year": 1995})[0], 200)

    def test_single_scrape_conflict_is_explained(self) -> None:
        with mock.patch.object(server_mod, "fetch_movie_details", self._scraper):
            status, res = self._request("POST", f"/api/movies/{self.rip}/scrape", {})
        self.assertEqual(status, 409)
        self.assertIn("Another movie is already named", res["error"])

    def test_identify_continues_past_conflict(self) -> None:
        with mock.patch.object(server_mod, "fetch_movie_details", self._scraper):
            task = self._identify([self.rip, self.alien])
        self.assertEqual(task["status"], "done")
        self.assertEqual(task["detail"], "Matched 1/2, missed 0, failed 1 (see logs)")
        self.assertEqual(self.db.get_movie(self.alien)["studio"], "Scraped")

    def test_identify_continues_past_unexpected_error(self) -> None:
        def scraper(db, title, year, scraper_id=None):
            if title == "heat rip":
                raise RuntimeError("boom")
            return self._scraper(db, title, year)

        with mock.patch.object(server_mod, "fetch_movie_details", scraper):
            task = self._identify([self.rip, self.alien])
        self.assertEqual(task["status"], "done")
        self.assertEqual(self.db.get_movie(self.alien)["studio"], "Scraped")


if __name__ == "__main__":
    unittest.main()
