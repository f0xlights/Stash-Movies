"""Searches for wanted movies and downloads, with stand-ins for the services. Run: python -m unittest discover -s tests"""

from __future__ import annotations

import json
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_services import KEY, MAGNET_HASH, TORRENT, TORRENT_HASH, FakeServices

from app import downloads
from app.db import Database
from app.downloads import ServiceError, checked_settings, clean_url, judge, magnet_hashes, read_format, read_name, torrent_hashes
from app.server import AppServer

GB = 1_000_000_000


class ReleaseNameTests(unittest.TestCase):
    def test_titles_and_years(self) -> None:
        for name, title, year in (
            ("Example.Movie.13.XXX.2009.DVD9-GRP", "Example Movie 13", 2009),
            ("[TAG] Example Movie #13 (2009) [DVD5]", "Example Movie #13", 2009),
            ("Example Movie Vol. 2 NTSC DVDR", "Example Movie Vol 2", None),
            ("2001 Nights", "2001 Nights", None),
            ("Example Movie", "Example Movie", None),
        ):
            with self.subTest(name):
                titles, found = read_name(name)
                self.assertEqual((titles[0], found), (title, year))
        self.assertIn("Example Movie 13", read_name("Studio - Example Movie 13 (2009)")[0])

    def test_formats(self) -> None:
        for name, size, expected in (
            ("Movie DVD9", 0, "DVD9"), ("Movie.DVD-5.x", 0, "DVD5"), ("Movie DVDRip x264", 1 * GB, "Rip"), ("Movie 1080p WEB-DL", 5 * GB, "Rip"),
            ("Movie COMPLETE BLURAY 1080p AVC", 30 * GB, "BD"), ("Movie NTSC DVDR", 4.3 * GB, "DVD5"), ("Movie DVD", 7 * GB, "DVD9"), ("Movie", 7 * GB, ""),
        ):
            with self.subTest(name):
                self.assertEqual(read_format(name, int(size)), expected)
        self.assertEqual(read_format("Movie DVDR", int(5 * GB), nzb=True), "DVD")  # a full DVD5 with its repair files

    def judge(self, title: str, size: float = 7.5, wanted: str = "DVD9", seeders: int | None = 5, movie: str = "Example Movie 13", year: int | None = 2009) -> dict:
        size = int(size * GB)
        release = {"title": title, "size_bytes": size, "seeders": seeders, "protocol": "torrent", "format": read_format(title, size)}
        return judge(release, {"title": movie, "year": year, "wanted": wanted})

    def test_what_speaks_against_a_release(self) -> None:
        for title, kwargs, notes in (
            ("Example.Movie.13.2009.DVD9", {}, []),
            ("Example Movie 13 DVD9", {}, []),
            ("Example Movie 12 DVD9", {}, ["Volume 12"]),
            ("Other Film 13 DVD9", {}, ["Another title"]),
            ("Somebody in Example Movie 13 DVD9", {}, ["Check the title"]),
            ("Example Movie 13 (1999) DVD9", {}, ["Year 1999 instead of 2009"]),
            ("Example Movie 13 DVDRip", {"size": 1}, ["Not a full DVD"]),
            ("Example Movie 13", {"size": 4.2}, ["Too small for a DVD9"]),
            ("Example Movie 13 DVD5", {"size": 4.2}, ["DVD5, not DVD9"]),
            ("Example Movie 13 DVD5", {"size": 4.2, "wanted": "Any DVD"}, []),
            ("Example Movie 13 DVD9", {"seeders": 0}, ["No seeders"]),
            ("Example Movie 1-13 DVD", {"size": 90}, ["Volumes 1 to 13", "Larger than one DVD"]),
        ):
            with self.subTest(title, **kwargs):
                result = self.judge(title, **kwargs)
                self.assertEqual(result["notes"], notes)
                self.assertEqual(result["suitable"], not notes)
        two_discs = self.judge("[Studio] Example Movie 13 DVD9 (2009)", size=15.8, wanted="Any DVD")
        self.assertEqual((two_discs["suitable"], two_discs["notes"], two_discs["info"]), (True, [], "Several discs"))
        self.assertEqual(self.judge("Example Movie 13 (2009)", size=15.8)["notes"], ["Larger than one DVD"])
        self.assertTrue(self.judge("Lonely.Title.DVD9", movie="Lonely Title")["suitable"])
        self.assertGreater(self.judge("Example Movie 13 DVD9")["rank"], self.judge("Example Movie 12 DVD9")["rank"])


class SettingsTests(unittest.TestCase):
    def test_addresses(self) -> None:
        for text, url in (
            ("192.168.0.10:9117", "http://192.168.0.10:9117"),
            ("http://nas:9117/UI/Dashboard#x", "http://nas:9117"),
            ("http://nas:9117/jackett/api/v2.0/indexers/all/results/torznab/", "http://nas:9117/jackett"),
            ("https://nas/sabnzbd/", "https://nas/sabnzbd"),
            ("", ""),
        ):
            self.assertEqual(clean_url(text, "Jackett"), url)
        for text in ("ftp://nas", "http://user:pw@nas", "http://nas:99999", "http://", "a b"):
            with self.assertRaises(ValueError, msg=text):
                clean_url(text, "Jackett")

    def test_secrets_are_kept_until_replaced_or_removed(self) -> None:
        saved = checked_settings({"jackett": {"url": "nas:1", "api_key": "one"}, "qbittorrent": {"url": "nas:2", "username": "u", "password": "p"}}, {})
        saved = checked_settings({"jackett": {"url": "nas:3", "api_key": ""}}, saved)
        self.assertEqual((saved["jackett"]["url"], saved["jackett"]["api_key"], saved["qbittorrent"]["password"]), ("http://nas:3", "one", "p"))
        saved = checked_settings({"qbittorrent": {"url": "nas:2", "login": "key", "api_key": "k", "username": "u"}}, saved)
        self.assertEqual([saved["qbittorrent"][k] for k in ("username", "password", "api_key")], ["", "", "k"])
        shown = json.dumps(downloads.public_settings(saved))
        self.assertNotIn('"one"', shown)
        self.assertIn('"has_api_key": true', shown)
        self.assertEqual(checked_settings({"jackett": {"url": ""}}, saved)["jackett"]["api_key"], "")


class TorrentTests(unittest.TestCase):
    def test_hashes(self) -> None:
        self.assertEqual(torrent_hashes(TORRENT), [TORRENT_HASH])
        for broken in (b"", b"<html>", TORRENT[:60], b"d4:infoe", b"d3:abci1ee"):
            with self.assertRaises(ValueError, msg=broken):
                torrent_hashes(broken)
        self.assertEqual(magnet_hashes(f"magnet:?xt=urn:btih:{MAGNET_HASH.upper()}"), [MAGNET_HASH])
        self.assertEqual(magnet_hashes("magnet:?xt=urn:btih:" + "A" * 32), ["0" * 40])
        self.assertEqual(magnet_hashes("magnet:?dn=x"), [])


class ServiceCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)  # on Windows an open database cannot be deleted
        self.addCleanup(tmp.cleanup)
        self.services = FakeServices()
        self.addCleanup(self.services.server_close)
        self.addCleanup(self.services.shutdown)
        self.db = Database(Path(tmp.name) / "config")
        self.db.set_setting("downloads", self.services.settings())
        self.movie_id = self.db.add_wish("Example Movie 13", 2009, "DVD9", "Medium", "")
        self.movie = self.db.get_movie(self.movie_id)
        downloads._logins.clear()

    def find(self, source: str, text: str) -> dict:
        return next(r for r in downloads.search(self.db, self.movie, source, "Example Movie 13") if text in r["title"])

    def latest(self) -> dict:
        downloads.refresh(self.db)
        return self.db.list_downloads(self.movie_id)[0]


class DownloadTests(ServiceCase):
    def test_search(self) -> None:
        found = downloads.search(self.db, self.movie, "jackett", "Example: Movie #13")
        self.assertIn("q=Example+Movie+13", self.services.calls[-1])
        self.assertIn("cat=6000", self.services.calls[-1])
        self.assertEqual([r["title"] for r in found if r["suitable"]], ["Example.Movie.13.XXX.2009.DVD9-GRP"])
        best = max(found, key=lambda r: r["rank"])
        self.assertEqual((best["format"], best["seeders"], best["peers"], best["indexer"]), ("DVD9", 12, 15, "Tracker 0"))
        self.assertNotIn(KEY, json.dumps(found))
        nzb = self.find("nzbhydra", "#13")
        self.assertEqual((nzb["protocol"], nzb["indexer"], nzb["seeders"], nzb["notes"]), ("nzb", "Indexer A", None, ["DVD5, not DVD9"]))
        downloads.search(self.db, self.movie, "jackett", "Example", all_categories=True)
        self.assertNotIn("cat=", self.services.calls[-1])

    def test_a_torrent_from_search_to_the_end(self) -> None:
        release = self.find("jackett", "DVD9-GRP")
        row = downloads.grab(self.db, self.movie, release["id"])
        self.assertEqual(downloads.grab(self.db, self.movie, release["id"])["id"], row["id"])  # clicked twice
        self.assertEqual(len(self.services.added), 1)
        self.assertIn(b'name="category"\r\n\r\nmovies', self.services.added[0])
        self.assertEqual(self.find("jackett", "DVD9-GRP")["grabbed"], "downloading")
        now = self.latest()
        self.assertEqual((now["status"], now["progress"], now["detail"]), ("downloading", 42, "25 min left"))
        self.services.torrents[TORRENT_HASH].update(state="stalledUP", progress=1)
        self.assertEqual(self.latest()["status"], "completed")
        calls = len(self.services.calls)
        self.latest()
        self.assertEqual(len(self.services.calls), calls)  # nothing left to ask for

    def test_a_link_that_leads_to_a_magnet(self) -> None:
        downloads.grab(self.db, self.movie, self.find("jackett", "x264")["id"])
        self.assertIn(b"magnet:?xt=urn:btih:", self.services.added[0])
        self.assertEqual(self.latest()["progress"], 42)

    def test_an_nzb_from_search_to_the_end(self) -> None:
        downloads.grab(self.db, self.movie, self.find("nzbhydra", "#13")["id"])
        self.assertIn(b"<nzb", self.services.added[0])
        now = self.latest()
        self.assertEqual((now["status"], now["progress"], now["detail"]), ("downloading", 30, "0:12:00 left"))
        job = self.services.nzbs["SABnzbd_nzo_1"]
        job["status"] = "Extracting"
        self.assertEqual((self.latest()["status"], self.latest()["detail"]), ("downloading", "Extracting"))
        job.update(status="Failed", fail_message="Not enough repair blocks")
        self.assertEqual((self.latest()["status"], self.latest()["detail"]), ("failed", "Not enough repair blocks"))

    def test_a_file_that_is_not_an_nzb(self) -> None:
        with self.assertRaisesRegex(ServiceError, "did not give an NZB"):
            downloads.grab(self.db, self.movie, self.find("nzbhydra", "NTSC")["id"])
        self.assertEqual(self.db.list_downloads(), [])

    def test_a_download_removed_in_the_client(self) -> None:
        downloads.grab(self.db, self.movie, self.find("jackett", "DVD9-GRP")["id"])
        self.services.torrents.clear()
        self.assertEqual(self.latest()["status"], "downloading")  # it may not be listed yet
        with mock.patch.object(downloads, "MISSING_AFTER", timedelta(0)):
            self.assertEqual(self.latest()["status"], "removed")

    def test_the_login_is_renewed(self) -> None:
        downloads.grab(self.db, self.movie, self.find("jackett", "DVD9-GRP")["id"])
        self.latest()
        self.assertEqual(self.services.logins, 1)
        self.services.session = "s2"
        self.assertEqual(self.latest()["progress"], 42)
        self.assertEqual(self.services.logins, 2)

    def test_errors_never_show_the_key(self) -> None:
        settings = self.services.settings()
        settings["jackett"]["api_key"] = settings["sabnzbd"]["api_key"] = "wrong-key"
        settings["qbittorrent"]["password"] = "wrong-key"
        settings["nzbhydra"] = {"url": "http://127.0.0.1:9", "api_key": "wrong-key"}
        self.db.set_setting("downloads", settings)
        for service, message in (
            ("jackett", "Invalid API Key"), ("sabnzbd", "API Key Incorrect"), ("qbittorrent", "refused the user name"), ("nzbhydra", "does not answer at http://127.0.0.1:9$"),
        ):
            with self.subTest(service), self.assertRaisesRegex(ServiceError, message) as caught:
                downloads.test_service(self.db, service)
            self.assertNotIn("wrong-key", str(caught.exception))

    def test_services_that_are_set_up_right(self) -> None:
        self.assertEqual(downloads.test_service(self.db, "jackett"), "Connected, 2 indexers")
        self.assertEqual(downloads.test_service(self.db, "nzbhydra"), "Connected")
        self.assertIn("v5.0.2", downloads.test_service(self.db, "qbittorrent"))
        self.assertEqual(downloads.test_service(self.db, "sabnzbd"), "Connected")

    def test_downloads_follow_the_wish(self) -> None:
        downloads.grab(self.db, self.movie, self.find("jackett", "DVD9-GRP")["id"])
        info = {"path": "/media/x.iso", "ext": "iso", "size_bytes": 1, "disc_type": "DVD9"}
        owned, _ = self.db.upsert_movie_with_file("unclear name", None, info)
        self.db.update_movie(owned, {"title": "Example Movie 13", "year": 2009})
        self.assertIsNone(self.db.get_movie(self.movie_id))
        self.assertEqual(len(self.db.list_downloads(owned)), 1)


class ApiTests(ServiceCase):
    def setUp(self) -> None:
        super().setUp()
        self.server = AppServer(("127.0.0.1", 0), self.db, self.db.posters_dir)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def call(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.server.server_address[1]}{path}"
        req = urllib.request.Request(url, json.dumps(body).encode() if body is not None else None, method=method)
        try:
            with urllib.request.urlopen(req) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.loads(exc.read())

    def test_settings_and_downloads(self) -> None:
        status, settings = self.call("PATCH", "/api/settings", {"downloads": {"jackett": {"url": f"{self.services.url}/jackett/UI/Dashboard"}}})
        self.assertEqual((status, settings["downloads"]["jackett"]["has_api_key"]), (200, True))
        self.assertNotIn(KEY, json.dumps(settings))
        self.assertNotIn("test-password", json.dumps(settings))
        self.assertEqual(self.call("PATCH", "/api/settings", {"downloads": {"jackett": {"url": "ftp://x"}}})[0], 400)
        self.assertTrue(self.call("POST", "/api/downloads/test/jackett")[1]["ok"])
        self.assertEqual(self.call("GET", "/api/releases?movie=999&source=jackett&q=x")[0], 404)
        _, found = self.call("GET", f"/api/releases?movie={self.movie_id}&source=jackett&q=Example")
        release = max(found["items"], key=lambda r: r["rank"])
        self.assertEqual(self.call("POST", "/api/downloads", {"movie_id": self.movie_id, "release_id": "unknown"})[0], 502)
        status, row = self.call("POST", "/api/downloads", {"movie_id": self.movie_id, "release_id": release["id"]})
        self.assertEqual((status, row["status"]), (201, "downloading"))
        self.assertNotIn("client_id", row)
        _, wishes = self.call("GET", "/api/movies?wishlist=1")
        self.assertEqual(wishes["items"][0]["download"]["id"], row["id"])
        self.assertEqual(self.call("DELETE", f"/api/downloads/{row['id']}")[1], {"deleted": True})
        self.assertEqual(self.call("GET", f"/api/downloads?movie={self.movie_id}")[1]["items"], [])


if __name__ == "__main__":
    unittest.main()
