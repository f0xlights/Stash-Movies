"""Studios, tags, pictures, backups kept and nationalities. Run: python -m unittest discover -s tests"""

from __future__ import annotations

import base64
import json
import shutil
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import labels, maintenance, server as server_mod  # noqa: E402
from app.db import Database, nationalities  # noqa: E402

PNG = b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", 400, 600) + b"\0" * 9
PASTED = "data:image/png;base64," + base64.b64encode(PNG).decode()


class LabelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.db = Database(self.tmp / "config")

    def add(self, title: str, studio: str = "", tags: tuple[str, ...] = (), wish: bool = False, cast: tuple[tuple[str, list[str]], ...] = ()) -> int:
        info = {"path": f"/media/{title}.iso", "ext": "ISO", "size_bytes": 1, "disc_type": "DVD5"}
        mid = self.db.add_wish(title, 2000, "Any DVD", "Medium", "") if wish else self.db.upsert_movie_with_file(title, 2000, info)[0]
        self.db.update_movie(mid, {"studio": studio, "tags": list(tags), "performers": [{"name": n, "tags": t} for n, t in cast]})
        return mid

    def test_lists_count_movies_and_wishes(self) -> None:
        self.add("A", "Diabolic Video", ("Beach",))
        self.add("B", "diabolic video", ("Beach", "Night"))
        self.add("C", "Diabolic Video", ("Night",), wish=True)
        self.add("D", "Other", wish=True)
        found = [(x["name"].lower(), x["count"], x["wishlist"]) for x in labels.list_labels(self.db, "studio")]
        self.assertEqual(found, [("diabolic video", 2, 1), ("other", 0, 1)])
        self.assertEqual([(x["name"], x["count"], x["wishlist"]) for x in labels.list_labels(self.db, "tag")], [("Beach", 2, 0), ("Night", 1, 1)])
        self.assertEqual([x["name"] for x in labels.list_labels(self.db, "tag", "nig")], ["Night"])

    def test_merged_names_are_not_brought_back_by_scrapes(self) -> None:
        a = self.add("A", "Diabolic", ("Cumshot",), cast=(("Ann", ["Cumshot"]),))
        self.add("B", "Diabolic Video", ("Facial", "Cumshot"))
        merged = labels.merge_labels(self.db, "studio", "Diabolic", "Diabolic Video")
        self.assertEqual((merged["count"], merged["aliases"]), (2, ["Diabolic"]))
        labels.merge_labels(self.db, "tag", "Cumshot", "Facial")
        movie = self.db.get_movie(a)
        self.assertEqual((movie["studio"], movie["tags"], movie["performers"][0]["tags"]), ("Diabolic Video", ["Facial"], ["Facial"]))
        new = self.add("C", "diabolic", ("Cumshot", "Facial", "Beach"), cast=(("Bea", ["Cumshot"]),))
        movie = self.db.get_movie(new)
        self.assertEqual((movie["studio"], movie["tags"], movie["performers"][0]["tags"]), ("Diabolic Video", ["Facial", "Beach"], ["Facial"]))
        self.assertEqual(self.db.known_studio("Diabolic"), "Diabolic Video")
        self.assertEqual(labels.get_label(self.db, "studio", "diabolic")["name"], "Diabolic Video")
        self.db.bulk_edit_tags([new], ["cumshot", "Night"], [])
        self.assertEqual(self.db.get_movie(new)["tags"], ["Facial", "Beach", "Night"])

    def test_rename_and_details(self) -> None:
        a = self.add("A", "Diabolic", ("DP",))
        self.add("B", "Other")
        saved = labels.update_label(self.db, "studio", "Diabolic", {"name": "DIABOLIC", "url": "https://example.com", "details": "Since 1998"})
        self.assertEqual((saved["name"], saved["aliases"], saved["url"], saved["details"]), ("DIABOLIC", [], "https://example.com", "Since 1998"))
        saved = labels.update_label(self.db, "studio", "DIABOLIC", {"name": "Diabolic Video", "aliases": ["Diab"]})
        self.assertEqual((saved["aliases"], saved["details"]), (["Diab", "DIABOLIC"], "Since 1998"))
        self.assertEqual(self.db.get_movie(a)["studio"], "Diabolic Video")
        for change in ({"name": "Other"}, {"aliases": ["Other"]}, {"name": " "}, {"url": "javascript:alert(1)"}):
            with self.subTest(change), self.assertRaises(labels.LabelError):
                labels.update_label(self.db, "studio", "Diabolic Video", change)
        with self.assertRaises(labels.LabelError):
            labels.update_label(self.db, "studio", "Other", {"aliases": ["diab"]})
        # A tag can also be renamed to one that is usually replaced
        labels.update_label(self.db, "tag", "DP", {"name": "Double Penetration"})
        self.db.merge_synonym_tags()
        self.db.update_movie(a, {"tags": ["DP", "double penetration"]})
        self.assertEqual(self.db.get_movie(a)["tags"], ["Double Penetration"])

    def test_deleted_tags_leave_movies_and_casts(self) -> None:
        a = self.add("A", "", ("Beach", "Night"), cast=(("Ann", ["Beach"]),))
        self.assertEqual(labels.delete_tag(self.db, "beach"), 1)
        movie = self.db.get_movie(a)
        self.assertEqual((movie["tags"], movie["performers"][0]["tags"]), (["Night"], []))
        self.assertIsNone(labels.get_label(self.db, "tag", "Beach"))

    def test_performers_of_a_studio_or_tag(self) -> None:
        self.add("A", "One", cast=(("Ann", ["Beach"]), ("Bea", [])))
        self.add("B", "One", cast=(("Ann", []),))
        self.add("C", "Two", cast=(("Ann", []),))
        shown = lambda kind, name: [(p["name"], p["movie_count"]) for p in self.db.list_performers(sort="movies", only=labels.performers_of(self.db, kind, name))["items"]]
        self.assertEqual(shown("studio", "one"), [("Ann", 2), ("Bea", 1)])
        self.assertEqual(shown("tag", "Beach"), [("Ann", 1)])

    def test_pasted_pictures_become_files(self) -> None:
        a, b = self.add("A"), self.add("B", "One")
        self.db.update_movie(a, {"poster_url": PASTED})
        movie = self.db.get_movie(a)
        self.assertRegex(movie["poster_url"], rf"^/assets/posters/movie_{a}_[0-9a-f]{{10}}\.png$")
        self.assertEqual((self.db.cover_file(a), movie["poster_width"]), (PNG, 400))
        with self.assertRaises(ValueError):
            self.db.update_movie(a, {"poster_url": "data:text/html;base64,AAAA"})
        with self.db.connect() as conn:  # as earlier versions saved them
            conn.execute("UPDATE movies SET poster_url = ? WHERE id = ?", (PASTED, b))
        movie = Database(self.tmp / "config").get_movie(b)
        self.assertTrue(movie["poster_url"].startswith("/assets/posters/"))
        saved = labels.update_label(self.db, "studio", "One", {"image_url": PASTED})
        self.assertRegex(saved["image_url"], r"^/assets/posters/label_")
        used = maintenance._image_names(self.db.connect(), "covers")
        self.assertIn(Path(saved["image_url"]).name, used)
        self.assertEqual(labels.update_label(self.db, "studio", "One", {"image_url": saved["image_url"]})["image_url"], saved["image_url"])
        self.assertEqual(labels.update_label(self.db, "studio", "One", {"image_url": ""})["image_url"], "")

    def test_backups_of_earlier_days_are_kept(self) -> None:
        self.db.backups_dir.mkdir()
        now = datetime.now().replace(hour=12, minute=0)
        names = [f"stash_movies_{now - timedelta(days=d, minutes=m):%Y%m%d-%H%M%S}-000.db" for d in (0, 1, 2, 13, 20) for m in range(8)]
        for name in names:
            (self.db.backups_dir / name).write_bytes(b"x")
        with mock.patch("app.db.datetime", wraps=datetime) as clock:
            clock.now.side_effect = lambda *a: datetime.now(*a) if a else now + timedelta(minutes=1)
            newest = self.db.backup()
        kept = [b["name"] for b in self.db.list_backups()]
        self.assertEqual(kept, [newest, *names[:4], names[8], names[16], names[24]])

    def test_nationalities(self) -> None:
        self.assertEqual(nationalities("US, Irish, american,"), ["American", "Irish", "american"])
        self.assertEqual(nationalities(""), [])
        for name, country in (("Ann", "American, Irish"), ("Bea", "US"), ("Cat", "CZ")):
            mid = self.add(name, cast=((name, []),))
            self.db.update_performer(self.db.get_movie(mid)["performers"][0]["id"], {"country": country})
        res = self.db.list_performers(country="American")
        self.assertEqual(([p["name"] for p in res["items"]], res["countries"]), (["Ann", "Bea"], ["American", "Czech", "Irish"]))

    def test_api(self) -> None:
        server = server_mod.AppServer(("127.0.0.1", 0), self.db, self.tmp)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        base = f"http://127.0.0.1:{server.server_port}"

        def call(method: str, path: str, body: dict | None = None, headers: dict | None = None) -> tuple[int, dict, bytes]:
            data = json.dumps(body).encode() if body is not None else None
            try:
                with urllib.request.urlopen(urllib.request.Request(base + path, data, headers or {}, method=method), timeout=10) as res:
                    return res.status, dict(res.headers), res.read()
            except urllib.error.HTTPError as exc:
                with exc:
                    return exc.code, dict(exc.headers), exc.read()

        mid = self.add("Night 1", "A/B & Co", ("Beach",), cast=(("Ann", []),))
        self.add("Night 2", "A/B & Co")
        self.db.update_movie(mid, {"poster_url": PASTED})
        name = urllib.parse.quote("A/B & Co", safe="")
        self.assertEqual(json.loads(call("GET", f"/api/labels/studio?name={name}")[2])["count"], 2)
        self.assertEqual(json.loads(call("GET", f"/api/performers?studio={name}")[2])["total"], 1)
        self.assertEqual(json.loads(call("GET", "/api/series")[2])["items"][0]["studios"], ["A/B & Co"])
        self.assertEqual(call("GET", "/api/labels/tag?name=nothing")[0], 404)
        self.assertEqual(json.loads(call("PATCH", "/api/labels/tag", {"current": "Beach", "name": "Sea"})[2])["aliases"], ["Beach"])
        self.assertEqual(call("PATCH", "/api/labels/tag", {"current": "Sea", "name": ""})[0], 409)
        self.assertEqual(call("POST", "/api/labels/tag/merge", {"source": "Sea", "target": "Nothing"})[0], 404)
        self.assertEqual(json.loads(call("POST", "/api/tags/delete", {"name": "Sea"})[2]), {"updated": 1})
        # Pictures stay in the browser, and other files are sent again only when they change
        cover = self.db.get_movie(mid)["poster_url"]
        status, headers, body = call("GET", cover)
        self.assertEqual((status, body, headers["Cache-Control"]), (200, PNG, "max-age=2592000"))
        self.assertEqual(call("GET", cover, headers={"If-None-Match": headers["ETag"]})[0], 304)
        status, headers, _ = call("GET", "/app.js")
        self.assertEqual((status, headers["Cache-Control"]), (200, "no-cache"))
        self.assertEqual(call("GET", "/app.js", headers={"If-None-Match": headers["ETag"]})[0::2], (304, b""))


if __name__ == "__main__":
    unittest.main()
