"""Automatic matching, covers, review and backups. Run: python -m unittest discover -s tests"""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
import random
import sqlite3
import struct
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from app import autoscrape, identify, image_search, logger, net, scrapers, server as server_mod  # noqa: E402
import requests  # noqa: E402
from PIL import Image  # noqa: E402

from app.db import Database  # noqa: E402
from app.logger import get_tasks  # noqa: E402
from app.matching import ACCEPT_SCORE, confident, rank, score_title, search_queries  # noqa: E402


def png(width: int, height: int) -> bytes:
    return b"\x89PNG\r\n\x1a\n" + struct.pack(">I", 13) + b"IHDR" + struct.pack(">II", width, height) + b"\0" * 9


class MatchingTests(unittest.TestCase):
    def test_same_movie_is_accepted(self) -> None:
        for title, year, other, other_year in [
            ("Jack's Trip #13", 2009, "Jack\u2019s Trip 13", 2009),
            ("Mr Smith Returns #7", 2005, "Mr. Smith Returns Vol. 7", 2005),
            ("The Road Girl #29", 2001, "Road Girl 29, The", None),
            ("A Good Source #3", 2004, "Good Source #3, a", 2004),
            ("Night Shift #1", 2003, "Night Shift 1: The Beginning", 2003),
            ("Night Shift #1", 2003, "Night Shift", 2003),
            ("Night Shift Stories #12", 2008, "Night Shift 12", 2008),
            ("Night Shift #9", 2008, "Night Shift 09 (Re-release)", None),
        ]:
            with self.subTest(title=title, other=other):
                self.assertGreaterEqual(score_title(title, year, other, other_year), ACCEPT_SCORE)

    def test_other_movies_are_not_accepted(self) -> None:
        for title, year, other, other_year in [
            ("Night Shift #8", 2005, "Night Shift 9", 2005),
            ("Night Shift #8", 2005, "Old Night Shift 8", 2007),
            ("Night Shift #2", 1999, "Night Shift 2", 2015),
            ("Night Shift", 1999, "Night Shift", None),
            ("Night Shift", 1999, "Night Shift 4", 1999),
            ("Night Shift #9", 2006, "Night Shift #09, Scene #02", 2006),
        ]:
            with self.subTest(title=title, other=other):
                self.assertLess(score_title(title, year, other, other_year), ACCEPT_SCORE)

    def test_two_equal_movies_need_a_choice(self) -> None:
        items = [{"title": "Idol 2", "year": 2005, "studio": s} for s in ("One", "Two")]
        self.assertIsNone(confident(rank("Idol #2", 2005, items)))
        self.assertIsNotNone(confident(rank("Idol #2", 2005, items[:1] * 2)))

    def test_queries_keep_apostrophes_and_leave_out_the_year(self) -> None:
        self.assertEqual(search_queries("Jack\u2019s Trip #13")[0], "Jack's Trip 13")
        self.assertIn("Mr. Smith Returns 7", search_queries("Mr Smith Returns #7"))
        self.assertEqual(scrapers._sanitize_query("Jack\u2019s Trip #13"), "Jack's Trip 13")


class TitleSearchTests(unittest.TestCase):
    LINK = "https://www.iafd.com/title.rme/id=1"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name))
        with self.db.connect() as conn:
            conn.execute("UPDATE scrapers SET enabled = 0 WHERE name != 'IAFD'")

    def _iafd(self) -> object:
        spec = importlib.util.spec_from_file_location("iafd", ROOT / "scrapers" / "IAFD" / "iafd_scraper.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module

    def _titles_found(self, comprehensive: int, title: int | None) -> tuple[int, int]:
        """Returns (movies found, requests). None is the redirect to a broken address."""
        def _get(url: str, **kwargs: object) -> mock.Mock:
            self.assertFalse(kwargs["allow_redirects"])
            count = comprehensive if "searchtype=comprehensive" in url else title
            rows = "".join(f'<tr><td><a href="/title.rme/id={i}">Shift {i}</a></td><td>2002</td><td>One</td><td></td></tr>' for i in range(count or 0))
            return mock.Mock(is_redirect=count is None, text=f'<table id="titleresult"><tbody>{rows}</tbody></table>')

        iafd = self._iafd()
        with mock.patch.object(iafd._SESSION, "get", side_effect=_get) as get:
            return len(iafd.search_movies("Shift 2")), get.call_count

    def test_all_titles_are_read_from_iafd(self) -> None:
        self.assertEqual(self._titles_found(1, None), (1, 1))
        self.assertEqual(self._titles_found(50, 150), (150, 2))
        self.assertEqual(self._titles_found(50, 0), (50, 2))
        self.assertEqual(self._titles_found(50, None), (50, 2))

    def test_outdated_iafd_pages_are_an_error(self) -> None:
        iafd = self._iafd()
        with mock.patch.object(iafd, "_get", return_value="<h1>invalid or outdated page</h1>"):
            for read in (iafd.fetch_movie, iafd.fetch_performer):
                with self.assertRaisesRegex(ValueError, autoscrape.PAGE_GONE):
                    read(self.LINK)

    def test_script_errors_show_the_reason(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            Path(folder, "x.yml").write_text("name: X\nexec: [python3, x.py]\n")
            Path(folder, "x.py").write_text("raise ValueError('the reason')")
            with self.assertRaisesRegex(RuntimeError, "^ValueError: the reason$"):
                scrapers._yaml_exec_only(f"{folder}/x.yml", "search", "q")

    def test_a_link_gives_the_movie_without_reading_the_cast_pages(self) -> None:
        iafd = self._iafd()
        page = '<h1>Shift 2 (2002)</h1><div class="castbox"><a href="/person.rme/id=2">Person One</a></div>'
        with mock.patch.object(iafd, "_get", return_value=page) as get:
            movie = iafd.search_movies(self.LINK)[0]
        self.assertEqual((movie["title"], movie["year"], get.call_count), ("Shift 2", 2002, 1))

    def test_the_closest_titles_come_first(self) -> None:
        items = [{"title": f"Big Shift {i}", "year": 2002} for i in range(100)]
        items += [{"title": "Shift 2", "year": 1995}, {"title": "Shift 2", "year": 2002}]
        with mock.patch.object(scrapers, "search_one", return_value=items):
            found = scrapers.search_movies(self.db, "Shift #2", year=2002)
        self.assertEqual([(i["title"], i["year"]) for i in found[:2]], [("Shift 2", 2002), ("Shift 2", 1995)])

    def test_links_are_read_only_from_supported_sites(self) -> None:
        with mock.patch.object(scrapers, "_yaml_exec_only", return_value=[{"title": "Shift 2"}]) as run:
            found = scrapers.search_movies(self.db, "www.iafd.com/title.rme/id=1")
            self.assertEqual((found[0]["scraper_id"], bool(found[0]["scraper_db_id"])), (self.LINK, True))
            run.reset_mock()
            for link in ("https://evil.test/iafd.com/title.rme/id=1", "https://www.iafd.com.evil.test/title.rme/1", "https://www.iafd.com/person.rme/id=1"):
                with self.subTest(link=link), self.assertRaises(ValueError):
                    scrapers.search_movies(self.db, link)
            run.assert_not_called()

    def test_movies_not_found_are_searched_again_once_after_the_update(self) -> None:
        mid = self.db.upsert_movie_with_file("Shift #2", 2002, {"path": "/m/a.iso", "ext": "ISO", "size_bytes": 1, "disc_type": "DVD9"})[0]
        self.db.set_match(mid, match_status="missing", scraped_at="9", cover_searched_at="9")
        folder = self.db.posters_dir.parent
        self.assertEqual(Database(folder).movies_to_scrape("5"), [])
        with self.db.connect() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'iafd_search_fixed'")
            conn.commit()
        self.assertEqual(Database(folder).movies_to_scrape("5"), [mid])


class CoverSearchTests(unittest.TestCase):
    ADMP = (
        '<a href="/dvd_view_1.html"><img src="https://x.test/images/ivd_med_front_image/1.jpg" alt="Shift 2"></a>'
        '<a href="/dvd_view_2.html"><img src="https://x.test/images/medium/2.jpg" alt="Shift 3"></a>'
    )
    JEEDOO = (
        '<a href="/product/5-Shift-2/"><img src="https://img1.jeedoo.com/180/5.webp" alt="DVD Shift 2"></a>'
        '<a href="/stream-download/vod_ms_6/"><img src="data:image/gif;base64,AA" '
        'data-srcset="https://vod.jeedoo.com/180/6_1.webp 180w, https://vod.jeedoo.com/600/6_1.webp 600w" alt="Shift  3"></a>'
        '<a href="/login/"><img src="https://img1.jeedoo.com/180/9.webp" alt="Banner"></a>'
    )

    def _get(self, url: str, **_kwargs: object) -> mock.Mock:
        return mock.Mock(text=self.JEEDOO if "jeedoo" in url else self.ADMP)

    def test_sources_are_combined_with_the_large_images(self) -> None:
        with mock.patch.object(image_search, "_get", self._get):
            res = image_search.search_cover_images("Shift 2")
        self.assertEqual(res["errors"], [])
        self.assertEqual(
            [(i["source"], i["image_url"]) for i in res["items"][:2]],
            [
                ("jeedoo.com", "https://img1.jeedoo.com/600/5.webp"),
                ("AdultDVDMarketplace", "https://x.test/images/ivd_large_front_image/1.jpg"),
            ],
        )
        self.assertIn("https://vod.jeedoo.com/600/6_1.webp", [i["image_url"] for i in res["items"]])
        self.assertEqual(len(res["items"]), 4)

    def test_proxied_sites_are_read_with_their_back_covers(self) -> None:
        empire = image_search.parse_empire(
            '<a href=" /1234567/shift-2-movies.html" class="boxcover"><img src="https://x/movie/1234567" alt="Shift 2 Boxcover"></a>'
            '<a href="/account/" class="boxcover"><img alt="Banner"></a>'
        )
        aebn = image_search.parse_aebn(
            '<a href="/straight/movies/1/x"><img src="//pic.aebn.net/dis/i/Stream/Movie/BoxCovers/a15_xlf.jpg?s=430h" title="Shift 2"></a>'
        )
        self.assertEqual(
            [(i["title"], i["image_url"], i["back_url"]) for i in empire + aebn],
            [
                ("Shift 2", "https://imgs1cdn.adultempire.com/products/67/1234567h.jpg", "https://imgs1cdn.adultempire.com/products/67/1234567bh.jpg"),
                ("Shift 2", "https://pic.aebn.net/dis/i/Stream/Movie/BoxCovers/a15_xlf.jpg", "https://pic.aebn.net/dis/i/Stream/Movie/BoxCovers/a15_xlb.jpg"),
            ],
        )
        self.assertEqual(image_search.back_cover_url("https://img1.jeedoo.com/600/5.webp"), "https://img1.jeedoo.com/600/5_1.webp")
        self.assertEqual(image_search.back_cover_url("https://vod.jeedoo.com/600/6_1.webp"), "")

    def test_other_volumes_come_before_unrelated_titles(self) -> None:
        items = [image_search._cover(t, f"http://x/{t}", "", "jeedoo.com", (w, 1)) for t, w in (("Other", 900), ("Shift 9", 200), ("The Shift 2", 200))]
        with mock.patch.dict(image_search.COVER_SOURCES, {"jeedoo.com": lambda q: items, "AdultDVDMarketplace": lambda q: []}):
            found = image_search.search_cover_images("Shift 2")["items"]
        self.assertEqual([i["title"] for i in found], ["The Shift 2", "Shift 9", "Other"])

    def test_one_source_down_does_not_hide_the_other(self) -> None:
        def _get(url: str, **kwargs: object) -> mock.Mock:
            if "jeedoo" in url:
                raise OSError("502")
            return self._get(url)

        with mock.patch.object(image_search, "_get", _get):
            res = image_search.search_cover_images("Shift 2")
        self.assertEqual(len(res["items"]), 2)
        self.assertEqual(res["errors"], ["jeedoo.com is not available right now"])

    def test_image_sizes_come_from_the_header(self) -> None:
        jpeg = b"\xff\xd8\xff\xe0\x00\x04ab\xff\xc0\x00\x11\x08" + struct.pack(">HH", 1132, 800) + b"\0" * 12
        webp = b"RIFF\0\0\0\0WEBPVP8 " + b"\0" * 10 + struct.pack("<HH", 560, 800)
        self.assertEqual(image_search.image_info(jpeg), (".jpg", 800, 1132))
        self.assertEqual(image_search.image_info(webp), (".webp", 560, 800))
        self.assertEqual(image_search.image_info(png(3, 4)), (".png", 3, 4))
        self.assertIsNone(image_search.image_info(b"<html>"))


EMPIRE_PAGE = """<html><head><meta property="og:image" content="https://imgs4cdn.adultempire.com/movie/1520452?w=500"></head><body>
<h1 class="movie-page__heading__title"> Shift #13 <span> - On Sale! <a href="/s1/sale.html">Winter Sale</a></span></h1>
<a data-href="https://imgs4cdn.adultempire.com/movie/1520452?w=500&amp;h=700&amp;fit=cover" id="front-cover"></a>
<div class="movie-page__content-tags">
<div class="movie-page__content-tags__performers m-b-1"><strong>Starring:</strong>
<a href="/porn-videos/22/person-one-pornstars.html"><div> Person One <div><img src="https://imgs4cdn.adultempire.com/performer/22?v=body"></div></div></a>,
<a href="/porn-videos/33/person-two-pornstars.html"> Person Two </a></div>
<div class="movie-page__content-tags__directors m-b-1">Director: <a href="/44/some-director-directors.html">Some Director</a></div>
<div class="movie-page__content-tags__categories m-b-1">Categories: <a href="/1/c.html">Compilation</a>, <a href="/2/c.html">Swallowing</a></div>
<div class="movie-page__content-tags__sales m-b-1">Sale: <a href="/s1/sale.html">Winter Sale</a></div></div>
<div class="synopsis-content"><p>**</p><p>**First  part.</p><p>Second part.</p></div>
<ul><li><small>Length: </small> 2 hrs. 30 mins. </li><li><small>Released:</small> Feb 23 2011 </li>
<li><small>Production Year:</small> 2010 </li><li><small>Studio: </small><a href="/170/studio/one.html">Studio One </a></li></ul>
<ul><li><a href="/22/person-one-pornstars.html">Person One</a><small> - <a href="/interview/22/x.html">Interview</a></small></li>
<li><a href="/44/some-director-directors.html">Some Director</a> <small>Director</small></li></ul></body></html>"""


class EmpireTests(unittest.TestCase):
    LINK = "https://www.adultempire.com/1521955/shift-13-porn-videos.html"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name))
        spec = importlib.util.spec_from_file_location("adultempire", ROOT / "scrapers" / "AdultEmpire" / "adultempire.py")
        self.script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.script)
        self.addCleanup(net.configure, {})

    def _proxy_on(self) -> None:
        net.configure({"enabled": True, "host": "10.0.0.1", "port": 1080})

    @contextlib.contextmanager
    def _page(self, text: str, url: str = LINK) -> Iterator[mock.Mock]:
        """A fake site. The script runs in this process, with what the app sends to it."""
        def run(cmd: list[str], input: str, env: dict, cwd: str, **_: object) -> mock.Mock:  # noqa: A002
            self.assertEqual((cmd[1], Path(cwd).name), ("adultempire.py", "AdultEmpire"))
            self.assertEqual(env["HTTPS_PROXY"], "http://10.0.0.1:1080")
            out = io.StringIO()
            try:
                with mock.patch("sys.stdin", io.StringIO(input)), contextlib.redirect_stdout(out):
                    self.script.main()
            except SystemExit as exc:
                return mock.Mock(returncode=1, stdout="", stderr=f"{exc}\n")
            return mock.Mock(returncode=0, stdout=out.getvalue(), stderr="")

        self._proxy_on()
        with mock.patch.object(scrapers.subprocess, "run", run), mock.patch.object(
            self.script.requests, "get", return_value=mock.Mock(ok=True, text=text, url=url)
        ) as get:
            yield get

    def test_a_link_gives_all_the_data(self) -> None:
        with self._page(EMPIRE_PAGE) as get:
            found = scrapers.search_movies(self.db, "adultempire.com/1521955/shift-13-porn-videos.html?partner=1")
            movie, _ = scrapers.fetch_movie_preview(self.db, found[0]["scraper_db_id"], found[0]["scraper_id"], "")
        self.assertEqual(get.call_args.kwargs["cookies"], {"ageConfirmed": "true"})
        people = movie.pop("performers")
        self.assertEqual(movie, {
            "title": "Shift #13", "year": 2010, "studio": "Studio One", "director": "Some Director", "runtime": 150, "rating": 0.0,
            "summary": "First part.\n\nSecond part.", "tags": ["Compilation", "Swallowing"],
            "poster_url": "https://imgs1cdn.adultempire.com/products/52/1520452h.jpg",
            "scraper_source": "Adult Empire", "scraper_id": self.LINK,
        })
        self.assertTrue(image_search.back_cover_url(movie["poster_url"]).endswith("/1520452bh.jpg"))
        self.assertEqual([p["name"] for p in people], ["Person One", "Person Two"])
        self.assertEqual([bool(p["image_url"]) for p in people], [True, False])
        # The same person has one address on the pages of DVDs and videos
        self.assertEqual(people[0]["scraper_id"], "https://www.adultempire.com/22/person-one-pornstars.html")

    def test_pages_without_a_movie_are_explained(self) -> None:
        with self._page("<h1>Porn Videos and DVDs</h1>", "https://www.adultempire.com/?aspxerrorpath=/9/none.html"):
            with self.assertRaisesRegex(RuntimeError, "^No movie found on this Adult Empire page$"):
                scrapers.search_movies(self.db, "https://www.adultempire.com/9/none.html")

    def test_the_site_is_read_only_through_the_proxy(self) -> None:
        with self.assertRaises(net.ProxyRequired):
            scrapers.search_movies(self.db, self.LINK)

    def test_other_addresses_are_not_read(self) -> None:
        with self._page("") as get:
            for link in ("https://evil.test/www.adultempire.com/1/a.html", "https://www.adultempire.com.evil.test/1/a.html", "https://www.adultempire.com/dvd/search?q=1"):
                with self.subTest(link=link), self.assertRaises((ValueError, RuntimeError)):
                    scrapers.search_movies(self.db, link)
            get.assert_not_called()

    def test_the_tags_of_each_performer_are_kept(self) -> None:
        mid = self.db.upsert_movie_with_file("Shift #13", 2010, {"path": "/m/a.iso", "ext": "ISO", "size_bytes": 1, "disc_type": "DVD9"})[0]
        page = "https://www.iafd.com/person.rme/id=1"
        self.db.update_movie(mid, {"performers": [{"name": "Person One", "tags": ["Facial"], "scraper_source": "IAFD", "scraper_id": page}]})
        with self._page(EMPIRE_PAGE), mock.patch("app.db._cache_performer_image", return_value=""):
            self.db.update_movie(mid, self.script.fetch_movie(self.LINK))
        movie = self.db.get_movie(mid)
        self.assertEqual([(p["name"], p["tags"]) for p in movie["performers"]], [("Person One", ["Facial"]), ("Person Two", [])])
        one = self.db.performer_record(movie["performers"][0]["id"])
        self.assertEqual(list(one["pages"].values()), [page])  # still recognized on IAFD
        self.db.update_movie(mid, {"performers": [{"name": "Person One", "tags": []}]})  # removed on purpose
        self.assertEqual(self.db.get_movie(mid)["performers"][0]["tags"], [])

    def test_a_wish_can_be_added_from_a_link(self) -> None:
        wish = self.db.add_wish("Shift #13", 2010, "Any DVD", "Medium", "")
        scraper = autoscrape.AutoScraper(self.db)
        with self._page(EMPIRE_PAGE), mock.patch("app.db._cache_performer_image", return_value=""), mock.patch.object(scraper, "scrape_movie", return_value=("", False)):
            status, _ = scraper.complete_wish(wish, scrapers.search_movies(self.db, self.LINK)[0])
        self.assertEqual((status, self.db.get_movie(wish)["studio"]), ("matched", "Studio One"))

    def test_it_is_never_searched_by_title(self) -> None:
        row = next(s for s in self.db.list_scrapers() if s["name"] == "Adult Empire")
        self.assertNotIn(row["id"], [s["id"] for s in identify.available_sources(self.db)])
        self.assertEqual(self.db.update_scraper(row["id"], {"enabled": True, "scope": "both"})["scope"], "links")
        with mock.patch.object(scrapers, "search_one", return_value=[]) as search:
            scrapers.search_movies(self.db, "Shift #13")
        self.assertNotIn("Adult Empire", [call.args[0]["name"] for call in search.call_args_list])


class PacerTests(unittest.TestCase):
    def test_threads_take_turns(self) -> None:
        pace, stop, times = image_search.Pacer(0.05), threading.Event(), []

        def work() -> None:
            pace.wait(stop)
            times.append(time.monotonic())

        threads = [threading.Thread(target=work) for _ in range(5)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertGreaterEqual(max(times) - min(times), 0.18)


class AutoScrapeCase(unittest.TestCase):
    """A server with fake sites."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Database(Path(tmp.name))
        with self.db.connect() as conn:
            conn.execute("UPDATE scrapers SET enabled = 0 WHERE name != 'IAFD'")
        self.server = server_mod.AppServer(("127.0.0.1", 0), self.db, Path(tmp.name))
        self.scraper = self.server.scraper
        for pace in (self.scraper._source_pace, self.scraper._image_pace):
            pace.seconds = 0
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.sites: dict[str, list[dict]] = {"iafd": [], "jeedoo.com": [], "AdultDVDMarketplace": [], "Adult Empire": [], "AEBN": []}
        self.addCleanup(net.configure, {})
        self.images: dict[str, bytes] = {}
        self.queries: list[str] = []
        patches = [
            mock.patch.object(scrapers, "search_one", self._search),
            mock.patch.object(autoscrape, "fetch_movie_preview", self._details),
            mock.patch.object(server_mod, "fetch_movie_preview", self._details),
            mock.patch.object(autoscrape, "fetch_image", self._image),
            mock.patch.object(autoscrape, "search_performers", lambda db, name: []),
            mock.patch.dict(
                autoscrape.COVER_SOURCES,
                {n: (lambda q, n=n: self._covers(n)) for n in ("jeedoo.com", "AdultDVDMarketplace", "Adult Empire", "AEBN")},
            ),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    # ---------- Fake sites ----------
    def _search(self, scraper: dict, query: str) -> list[dict]:
        self.queries.append(query)
        if self.sites["iafd"] is None:
            raise OSError("down")
        return [{"scraper_db_id": scraper["id"], "scraper_source": "IAFD", **i} for i in self.sites["iafd"]]

    def _details(self, db, scraper_id, external_id, title, year=None, skip=None):
        return {
            "title": title, "year": year, "studio": "Site Studio", "director": "Site Director", "runtime": 90,
            "rating": 0.0, "summary": "", "tags": ["Swallow", "DP"], "scraper_source": "IAFD",
            "scraper_id": external_id, "performers": [{"name": "Some One"}],
        }, ""

    def _covers(self, name: str) -> list[dict]:
        if self.sites[name] is None:
            raise OSError("502")
        return self.sites[name]

    def _image(self, url: str) -> tuple:
        if url not in self.images:
            raise requests.HTTPError("404")
        data = self.images[url]
        return data, *image_search.image_info(data)

    # ---------- Helpers ----------
    def _add(self, title: str, year: int | None) -> int:
        info = {"path": f"/media/{title}.iso", "ext": "ISO", "size_bytes": 1, "disc_type": "DVD5"}
        return self.db.upsert_movie_with_file(title, year, info)[0]

    def _cover(self, title: str, url: str, width: int, height: int) -> dict:
        self.images[url] = png(width, height)
        return {"title": title, "image_url": url, "thumbnail_url": url, "source": "x"}

    def _wait(self, tid: int) -> dict:
        deadline = time.time() + 10
        while time.time() < deadline:
            task = next(t for t in get_tasks(50) if t["id"] == tid)
            if task["status"] != "running":
                return task
            time.sleep(0.02)
        self.fail("The task never finished")

    def _request(self, method: str, path: str, body: dict | None = None) -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.server.server_port}{path}"
        data = json.dumps(body).encode() if body is not None else None
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, method=method), timeout=10) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def _drawn_cover(self, title: str, url: str, seed: int, width: int = 400, quality: int = 90) -> dict:
        rng = random.Random(seed)
        img = Image.new("L", (8, 12))
        img.putdata([rng.randrange(256) for _ in range(96)])
        out = io.BytesIO()
        img.resize((width, width * 3 // 2), Image.Resampling.BICUBIC).convert("RGB").save(out, "JPEG", quality=quality)
        self.images[url] = out.getvalue()
        return {"title": title, "image_url": url, "thumbnail_url": url, "source": "x"}


class AutoScrapeTests(AutoScrapeCase):
    def test_metadata_and_cover_are_filled_in(self) -> None:
        mid = self._add("Shift #2", 2005)
        self.db.update_movie(mid, {"director": "Typed By Hand"})
        self.sites["iafd"] = [
            {"title": "Old Shift 2", "year": 2005, "scraper_id": "http://iafd/old"},
            {"title": "Shift 2", "year": 2005, "scraper_id": "http://iafd/2"},
        ]
        self.sites["jeedoo.com"] = [self._cover("Shift 2", "http://j/2", 200, 285)]
        self.sites["AdultDVDMarketplace"] = [self._cover("Shift 2", "http://a/2", 800, 1132)]
        task = self._wait(self.scraper.start())
        movie = self.db.get_movie(mid)
        self.assertEqual((task["status"], task["done"], task["total"]), ("done", 1, 1))
        self.assertEqual((movie["title"], movie["year"]), ("Shift 2", 2005))  # the # follows the site
        self.assertEqual((movie["scraper_id"], movie["studio"], movie["director"]), ("http://iafd/2", "Site Studio", "Typed By Hand"))
        self.assertEqual(movie["tags"], ["Cum Swallowing", "DP"])
        self.assertEqual(movie["match_status"], "matched")
        saved = self.db.posters_dir / Path(movie["poster_url"]).name
        self.assertEqual(image_search.image_info(saved.read_bytes())[1], 800)
        self.assertEqual(len(self.db.list_backups()), 1)
        self.assertEqual(self.db.movies_to_scrape("2000-01-01"), [])
        self.assertNotIn("2005", " ".join(self.queries))

    def test_uncertain_match_waits_for_review_and_can_be_applied(self) -> None:
        mid = self._add("Shift #2", 1999)
        self.sites["iafd"] = [{"title": "Shift 2", "year": 2015, "studio": "S", "scraper_id": "http://iafd/2"}]
        self._wait(self.scraper.start())
        movie = self.db.get_movie(mid)
        self.assertEqual((movie["match_status"], movie["scraper_source"]), ("review", ""))
        _, res = self._request("GET", "/api/review")
        self.assertEqual(res["items"][0]["candidates"][0]["year"], 2015)
        self.assertEqual(len(self._request("GET", "/api/movies?missing=review")[1]["items"]), 1)
        self.assertEqual(self._request("POST", f"/api/movies/{mid}/review", {"action": "match", "index": 5})[0], 409)
        status, movie = self._request("POST", f"/api/movies/{mid}/review", {"action": "match", "index": 0})
        self.assertEqual((status, movie["match_status"], movie["studio"], movie["year"]), (200, "matched", "Site Studio", 1999))

    def test_dismissed_and_organized_movies_are_left_alone(self) -> None:
        dismissed, organized = self._add("Shift #2", 1999), self._add("Shift #3", 1999)
        self._request("POST", f"/api/movies/{dismissed}/review", {"action": "dismiss"})
        self.db.update_movie(organized, {"organized": True})
        self.assertEqual(self.db.movies_to_scrape("9999"), [])

    def test_failed_searches_are_not_repeated_until_later(self) -> None:
        mid = self._add("Shift #2", 1999)
        self._wait(self.scraper.start())
        self.assertEqual(self.db.get_movie(mid)["match_status"], "missing")
        self.assertEqual(self.db.movies_to_scrape("2000-01-01"), [])
        self.assertEqual(self.db.movies_to_scrape("9999"), [mid])

    def test_cover_source_that_is_down_is_tried_again(self) -> None:
        mid = self._add("Shift #2", 1999)
        self.sites["jeedoo.com"] = None
        self._wait(self.scraper.start())
        self.assertEqual(self.db.movies_to_scrape("2000-01-01"), [mid])

    def test_scene_stills_and_unnumbered_titles_are_not_used_as_covers(self) -> None:
        still, plain = self._add("Shift #2", 2005), self._add("Plain", 2005)
        self.sites["jeedoo.com"] = [
            self._cover("Shift 2", "http://j/still", 800, 450),
            self._cover("Plain", "http://j/plain", 560, 800),
        ]
        self._wait(self.scraper.start())
        self.assertEqual(self.db.get_movie(still)["poster_url"], "")
        movie = self.db.get_movie(plain)
        self.assertEqual((movie["poster_url"], movie["match_status"]), ("", "review"))

    def test_repeated_listings_of_the_first_volume_need_no_choice(self) -> None:
        mid = self._add("Shift #1", 2003)
        self.sites["jeedoo.com"] = [
            self._drawn_cover("Shift", f"http://j/{i}", 1, width, quality)
            for i, (width, quality) in enumerate([(400, 90), (200, 60), (300, 75), (400, 40)])
        ]
        self._wait(self.scraper.start())
        movie = self.db.get_movie(mid)
        self.assertTrue(movie["poster_url"].startswith("/assets/posters/"))
        self.assertNotEqual(movie["match_status"], "review")

    def test_only_different_covers_are_offered(self) -> None:
        mid = self._add("Shift #1", 2003)
        self.sites["jeedoo.com"] = [self._drawn_cover("Shift", f"http://j/{i}", seed) for i, seed in enumerate((1, 1, 2, 2))]
        self._wait(self.scraper.start())
        self.assertEqual([c["image_url"] for c in self.db.get_candidates(mid)[1]], ["http://j/0", "http://j/2"])

    def test_choices_saved_by_earlier_versions_are_cleaned(self) -> None:
        mid = self._add("Shift #1", 2003)
        covers = [self._drawn_cover("Shift", f"http://j/{i}", 1) for i in range(4)]
        self.db.set_match(mid, match_status="review", cover_candidates_json=json.dumps(covers), scraped_at="9999", cover_searched_at="9999")
        self._wait(self.scraper.start())
        movie = self.db.get_movie(mid)
        self.assertEqual(movie["match_status"], "matched")
        self.assertTrue(movie["poster_url"])

    def test_run_stops_when_no_source_answers(self) -> None:
        for n in range(1, 31):
            self._add(f"Shift #{n}", 2000)
        self.sites["iafd"] = None
        task = self._wait(self.scraper.start())
        self.assertEqual(task["status"], "error")
        # Those in progress are finished
        self.assertIn(task["done"], range(autoscrape.MAX_MOVIE_FAILURES, autoscrape.MAX_MOVIE_FAILURES + autoscrape.PARALLEL_MOVIES))
        self.assertIn(f"{task['done']} failed", task["detail"])
        self.assertEqual(len(self.db.movies_to_scrape("2000-01-01")), 30)

    def test_five_movies_are_looked_up_at_once(self) -> None:
        ids = [self._add(f"Shift #{n}", 2000) for n in range(1, 11)]
        together = threading.Barrier(5)
        lock = threading.Lock()
        running, most = 0, 0

        def work(_movie_id: int, _config: dict | None = None) -> tuple[str, bool]:
            nonlocal running, most
            with lock:
                running += 1
                most = max(most, running)
            together.wait(10)  # fails unless five of them get here
            time.sleep(0.02)
            with lock:
                running -= 1
            return "matched", False

        with mock.patch.object(self.scraper, "scrape_movie", work), mock.patch.object(self.scraper, "identify_movie", work):
            for job in ({"ids": [*ids, ids[0]], "config": {"sources": []}}, {}):  # Identify, and an automatic run
                task = self._wait(self.scraper.start(**job))
                self.assertEqual((task["status"], task["done"]), ("done", 10))
                self.assertIn("10 matched", task["detail"])
        self.assertEqual(most, 5)

    def test_movies_saved_at_once_share_their_performers(self) -> None:
        ids = [self._add(f"Shift #{n}", 2000 + n) for n in range(1, 6)]
        self.sites["iafd"] = [{"title": f"Shift {n}", "year": 2000 + n, "scraper_id": f"http://iafd/{n}"} for n in range(1, 6)]
        together = threading.Barrier(5)
        names = [f"Person {n}" for n in range(12)]

        def details(*args: object) -> tuple[dict, str]:
            found, error = self._details(*args)
            cast = [{"name": n, "scraper_source": "IAFD", "scraper_id": f"https://www.iafd.com/person.rme/id={n[7:]}"} for n in names]
            together.wait(10)
            return {**found, "performers": cast}, error

        with mock.patch.object(autoscrape, "fetch_movie_preview", details):
            task = self._wait(self.scraper.start(ids, identify.load_config(self.db)))
        self.assertIn("5 matched", task["detail"])
        self.assertEqual(sorted(p["name"] for p in self.db.performer_names()), sorted(names))
        for mid in ids:
            self.assertEqual([p["name"] for p in self.db.get_movie(mid)["performers"]], names)

    def test_a_movie_removed_during_identify_is_passed_over(self) -> None:
        mid = self._add("Shift #1", 2001)
        self.sites["iafd"] = [{"title": "Shift 1", "year": 2001, "scraper_id": "http://iafd/1"}]

        def details(*args: object) -> tuple[dict, str]:
            with self.db.connect() as conn:
                conn.execute("DELETE FROM movies WHERE id = ?", (mid,))
            return self._details(*args)

        with mock.patch.object(autoscrape, "fetch_movie_preview", details):
            task = self._wait(self.scraper.start([mid], identify.load_config(self.db)))
        self.assertNotIn("failed", task["detail"])

    def test_cancel(self) -> None:
        ids = [self._add(f"Shift #{n}", 2000) for n in range(1, 30)]
        started = threading.Event()

        def slow(_movie_id: int) -> tuple[str, bool]:
            started.set()
            time.sleep(0.05)
            return "matched", False

        with mock.patch.object(self.scraper, "scrape_movie", slow):
            tid = self.scraper.start(ids)
            started.wait(5)
            self.assertEqual(self._request("POST", f"/api/tasks/{tid}/cancel", {})[0], 200)
            task = self._wait(tid)
        self.assertEqual(task["status"], "cancelled")
        self.assertLess(task["done"], len(ids))

    def test_linked_covers_are_saved(self) -> None:
        mid = self._add("Shift #2", 2005)
        self._cover("", "http://t/images/ivd_large_front_image/1.jpg", 800, 1132)
        self.db.update_movie(mid, {"poster_url": "http://t/images/ivd_med_front_image/1.jpg", "scraper_source": "TPDB"})
        self._wait(self.scraper.start())
        self.assertTrue(self.db.get_movie(mid)["poster_url"].startswith("/assets/posters/"))
        self.assertEqual(self.db.remote_covers(), [])

    def test_backups_are_downloaded_and_deleted(self) -> None:
        self._add("Plain", 2000)
        names = [self.db.backup() for _ in range(3)]
        url = f"http://127.0.0.1:{self.server.server_port}/api/backups/download?name="
        with urllib.request.urlopen(url + names[0], timeout=10) as res:
            self.assertIn(names[0].replace(".db", ".zip"), res.headers["Content-Disposition"])
            with zipfile.ZipFile(io.BytesIO(res.read())) as archive:
                self.assertEqual(archive.namelist(), [names[0]])
                self.assertEqual(archive.read(names[0]), (self.db.backups_dir / names[0]).read_bytes())
        self.assertEqual(self._request("GET", "/api/backups/download?name=../stash_movies.db")[0], 404)
        self.assertEqual(self._request("POST", "/api/backups/delete", {"names": []})[0], 400)
        res = self._request("POST", "/api/backups/delete", {"names": [*names[:2], "../stash_movies.db"]})
        self.assertEqual(res, (200, {"deleted": 2}))
        self.assertEqual([b["name"] for b in self.db.list_backups()], names[2:])
        self.assertTrue((self.db.backups_dir.parent / "stash_movies.db").exists())

    def _full_library(self) -> int:
        mid = self._add("Plain", 2000)
        self.db.update_movie(mid, {"tags": ["Beach"], "performers": [{"name": "Some One"}]})
        with self.db.connect() as conn:
            conn.execute("UPDATE movies SET poster_url='http://x/front.png', poster_path='front.png', back_path='back.png'")
            conn.execute("UPDATE performers SET image_url='http://x/photo.png', image_path='photo.png'")
        for path in (self.db.posters_dir / "front.png", self.db.posters_dir / "back.png", self.db.performers_dir / "photo.png"):
            path.write_bytes(png(400, 600))
        (self.db.scrapers_dir / "My").mkdir()
        (self.db.scrapers_dir / "My" / "my.yml").write_text("name: My")
        return mid

    def _full_backup(self) -> bytes:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.server.server_port}/api/backups/full", timeout=10) as res:
            return res.read()

    def _upload(self, data: bytes, kind: str = "application/octet-stream") -> tuple[int, dict]:
        url = f"http://127.0.0.1:{self.server.server_port}/api/backups/upload"
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data, {"Content-Type": kind}), timeout=10) as res:
                return res.status, json.load(res)
        except urllib.error.HTTPError as exc:
            with exc:
                return exc.code, json.load(exc)

    def _wipe(self) -> None:
        self.db.clear_database()
        shutil.rmtree(self.db.scrapers_dir / "My")

    def test_full_backup_restores_everything(self) -> None:
        mid = self._full_library()
        data = self._full_backup()
        self._wipe()
        status, res = self._upload(data)
        self.assertEqual((status, res["files"]), (200, 4))
        movie = self.db.get_movie(mid)
        self.assertEqual((movie["tags"], movie["poster_url"], movie["back_url"]), (["Beach"], "/assets/posters/front.png", "/assets/posters/back.png"))
        self.assertEqual(movie["performers"][0]["image_url"], "/assets/performers/photo.png")
        self.assertEqual((self.db.scrapers_dir / "My" / "my.yml").read_text(), "name: My")
        self.assertEqual(list(self.db.backups_dir.glob("*.partial")), [])

    def test_wrong_or_damaged_uploads_change_nothing(self) -> None:
        mid = self._full_library()
        data = bytearray(self._full_backup())
        at = data.index(b"posters/front.png") + 20  # inside the image
        data[at] ^= 0xFF
        other = self.db.backups_dir.parent / "other.db"
        with sqlite3.connect(other) as conn:
            conn.execute("CREATE TABLE x (y)")
        conn.close()
        for upload in (bytes(data), bytes(data[: len(data) // 2]), b"hello", other.read_bytes()):
            self.assertEqual(self._upload(upload)[0], 400)
        self.assertEqual(self._upload(b"hello", "text/plain")[0], 415)
        self.assertEqual(self.db.get_movie(mid)["title"], "Plain")

    def test_archive_cannot_write_outside_its_folders(self) -> None:
        self._full_library()
        out = io.BytesIO(self._full_backup())
        with zipfile.ZipFile(out, "a") as archive:
            for name in ("../evil.png", "posters/../../evil.png", "/posters/evil.png", "posters/evil.html", "evil.png", "scrapers/../evil.yml"):
                archive.writestr(name, "x")
        self.assertEqual(self._upload(out.getvalue())[1]["files"], 4)
        self.assertEqual([p for p in self.db.config_dir.parent.rglob("evil*")], [])

    def _generated(self, folder: Path, name: str, age: int = 7200) -> Path:
        folder.mkdir(exist_ok=True)
        path = folder / name
        path.write_bytes(png(400, 600))
        os.utime(path, (time.time() - age,) * 2)
        return path

    def _clean(self, **body: object) -> dict:
        status, res = self._request("POST", "/api/maintenance/clean", {"kinds": ["covers", "photos", "previews"], **body})
        self.assertEqual(status, 200, res)
        return {i["kind"]: i for i in res["items"]}

    def test_only_unused_images_are_cleaned(self) -> None:
        mid = self._add("Plain", 2000)
        self.db.update_movie(mid, {"performers": [{"name": "Some One"}]})
        file_id = self.db.list_media_file_paths()[0]["id"]
        covers, photos, previews = self.db.posters_dir, self.db.performers_dir, self.db.previews_dir
        kept = [
            self._generated(covers, f"movie_{mid}_{'a' * 10}.jpg"),
            self._generated(covers, f"movie_{mid}_{'b' * 10}.jpg"),
            self._generated(photos, f"perf_{'a' * 12}.jpg"),
            self._generated(previews, f"{file_id}-poster-{'a' * 12}.jpg"),
            self._generated(covers, "my own picture.jpg"),
            self._generated(covers, f"movie_{mid}_{'c' * 10}.jpg", age=0),
        ]
        with self.db.connect() as conn:
            conn.execute("UPDATE movies SET poster_path=?, back_path=?", (kept[0].name, kept[1].name))
            conn.execute("UPDATE performers SET image_path=?", (kept[2].name,))
        unused = [
            self._generated(covers, f"movie_{mid}_{'d' * 10}.jpg"),
            self._generated(covers, "front.jpg.partial"),
            self._generated(photos, f"perf_{'d' * 12}.png"),
            self._generated(previews, f"{file_id + 1}-sprite-{'d' * 12}.jpg"),
        ]
        found = self._clean()
        self.assertEqual({k: v["unused"] for k, v in found.items()}, {"covers": 2, "photos": 1, "previews": 1})
        self.assertEqual((found["covers"]["unknown"], found["covers"]["recent"], found["covers"]["files"]), (1, 1, 6))
        self.assertTrue(all(p.exists() for p in unused))  # a check deletes nothing
        self.assertEqual(self._clean(dry_run=False, kinds=["photos"])["photos"]["deleted"], 1)
        self.assertEqual([p.exists() for p in unused], [True, True, False, True])
        self._clean(dry_run=False)
        self.assertFalse(any(p.exists() for p in unused))
        self.assertTrue(all(p.exists() for p in kept))

    def test_images_in_backups_are_kept_unless_asked(self) -> None:
        mid = self._add("Plain", 2000)
        old = self._generated(self.db.posters_dir, f"movie_{mid}_{'a' * 10}.jpg")
        self.db.set_match(mid, back_path=old.name)
        self.db.backup()
        (self.db.backups_dir / "stash_movies_damaged.db").write_bytes(b"not a database" * 100)
        self.db.set_match(mid, back_path="")
        self.assertEqual(self._clean(dry_run=False)["covers"]["for_backups"], 1)
        self.assertTrue(old.exists())
        self.assertEqual(self._clean(dry_run=False, keep_for_backups=False)["covers"]["deleted"], 1)
        self.assertFalse(old.exists())
        self.assertEqual(list(self.db.backups_dir.glob("*-wal")), [])

    def test_maintenance_waits_for_other_tasks(self) -> None:
        self.assertEqual(self._request("POST", "/api/maintenance/clean", {"kinds": ["config"]})[0], 400)
        tid = logger.start_task("Auto-Scrape")
        try:
            self.assertEqual(self._request("POST", "/api/maintenance/clean", {"kinds": ["covers"], "dry_run": False})[0], 409)
            self.assertEqual(self._request("POST", "/api/maintenance/optimize", {})[0], 409)
            self.assertEqual(self._request("POST", "/api/maintenance/clean", {"kinds": ["covers"]})[0], 200)
        finally:
            logger.finish_task(tid)

    def test_optimize_database(self) -> None:
        mid = self._add("Plain", 2000)
        self.db.update_movie(mid, {"summary": "x" * 3_000_000})
        self.db.update_movie(mid, {"summary": "short"})
        status, res = self._request("POST", "/api/maintenance/optimize", {})
        self.assertEqual(status, 200, res)
        self.assertLess(res["after"], res["before"])
        self.assertEqual(self.db.get_movie(mid)["summary"], "short")

    def test_sources_are_edited(self) -> None:
        mid = self._add("Plain", 2000)
        iafd, tpdb = "https://www.iafd.com/title.rme/id=1", "https://theporndb.net/movies/1"
        self.db.update_movie(mid, {"scraper_source": "IAFD", "scraper_id": iafd, "urls": [{"label": "TPDB", "url": tpdb}]})
        path = f"/api/movies/{mid}"
        sources = [{"label": "TPDB", "url": tpdb}, {"url": "www.example.com/movie"}, {"url": " "}]
        status, movie = self._request("PATCH", path, {"sources": sources})
        self.assertEqual(status, 200)
        expected = [{"label": "TPDB", "url": tpdb}, {"label": "example.com", "url": "https://www.example.com/movie"}]
        self.assertEqual(movie["urls"], expected)
        self.assertEqual(self._request("PATCH", path, {"title": "Plain 2"})[1]["urls"], expected)  # the removed one stays away
        self.assertEqual(self._request("PATCH", path, {"sources": [{"url": "javascript:alert(1)"}]})[0], 400)
        self.assertEqual(self._request("PATCH", path, {"sources": [{"url": iafd}]})[1]["urls"], [{"label": "IAFD", "url": iafd}])
        self.assertEqual(self._request("PATCH", path, {"sources": []})[1]["urls"], [])

    def test_backup_and_restore(self) -> None:
        mid = self._add("Shift #2", 2005)
        name = self._request("POST", "/api/backups", {})[1]["name"]
        self.db.update_movie(mid, {"title": "Changed"})
        self.assertEqual(self._request("POST", "/api/backups/restore", {"name": "../x.db"})[0], 400)
        status, res = self._request("POST", "/api/backups/restore", {"name": name})
        self.assertEqual((status, self.db.get_movie(mid)["title"]), (200, "Shift #2"))
        self._request("POST", "/api/backups/restore", {"name": res["previous"]})
        self.assertEqual(self.db.get_movie(mid)["title"], "Changed")

    def test_api_keys_are_not_sent_to_the_page(self) -> None:
        sid = self.db.list_scrapers()[0]["id"]
        _, updated = self._request("PATCH", f"/api/scrapers/{sid}", {"api_key": "secret-value"})
        _, listed = self._request("GET", "/api/scrapers")
        self.assertNotIn("secret-value", json.dumps([updated, listed]))
        self.assertTrue(updated["has_api_key"])
        self.assertEqual(self.db.get_scraper(sid)["api_key"], "secret-value")

    def test_series_show_missing_volumes(self) -> None:
        for n in (1, 2, 5):
            self._add(f"Shift #{n}", 2000 + n)
        self._add("Alone #4", 2000)
        _, res = self._request("GET", "/api/series")
        self.assertEqual([(s["name"], s["missing"]) for s in res["items"]], [("Shift", [3, 4])])

    # ---------- Wishlist ----------
    def _wish(self, **values: object) -> tuple[int, dict]:
        """Add one movie and wait for its details. Returns the status, and the movie or the error."""
        target = values.pop("target_format", "Any DVD")
        movie = {"title": "Shift 2", "year": 2005, "scraper_db_id": 1, "scraper_id": "http://iafd/2", **values}
        status, res = self._request("POST", "/api/wishlist", {"movies": [movie], "target_format": target})
        if status != 201:
            return status, res
        self._wait(res["task_id"])
        return status, self.db.get_movie(res["added"][0])

    def test_collections_of_different_studios_are_separate(self) -> None:
        def add(title: str, studio: str, wish: bool = False, year: int = 2005) -> int:
            mid = self.db.add_wish(title, year, "Any DVD", "Medium", "") if wish else self._add(title, year)
            self.db.update_movie(mid, {"studio": studio})
            return mid

        first, second = add("Inside #2", "Diabolic Video"), add("Inside #4", "Devil's Film", year=2011)  # after the 7
        wish = add("Inside #3", "Diabolic", wish=True)
        add("Inside #7", "Diabolic Video")
        unknown = add("Inside #9", "")
        alone, plain = add("Harbor #1", "One"), add("Shift", "One")
        numbered = add("Shift #2", "One")
        collection = lambda mid: self.db.get_movie(mid)["collection"]
        self.assertEqual(collection(first), {"key": "inside|diabolic", "label": "Inside (Diabolic Video)", "count": 3})
        self.assertEqual(collection(wish), collection(first))
        self.assertEqual(collection(second)["label"], "Inside (Devil's Film)")
        self.assertEqual(collection(unknown)["label"], "Inside")
        self.assertIsNone(collection(alone))
        self.assertEqual((collection(plain), collection(plain)["label"]), (collection(numbered), "Shift"))
        items = self._request("GET", "/api/movies?collection=inside%7Cdiabolic")[1]["items"]
        self.assertEqual([m["title"] for m in items], ["Inside #2", "Inside #3", "Inside #7"])
        self.assertEqual(self._request("GET", "/api/movies?collection=nothing")[1]["items"], [])
        series = {(s["name"], s["studio"]): (s["missing"], s["wanted"]) for s in self.db.list_series()}
        self.assertEqual(series, {("Inside", "Diabolic Video"): ([1, 3, 4, 5, 6], [3])})
        res = self._request("POST", "/api/wishlist/bulk", {"titles": ["Inside #3", "Inside #4"], "studio": "Diabolic Video"})[1]
        self.assertEqual(res["added"], 1)  # the 4 of the other studio is another movie
        self._wait(get_tasks(1)[0]["id"])

    def _covers_of(self, title: str, preferred: list[dict], other: list[dict], year: int = 2003, current: dict | None = None) -> str:
        """Look for a cover with jeedoo.com before AdultDVDMarketplace. Returns the address that is used."""
        self.sites.update({"jeedoo.com": preferred, "AdultDVDMarketplace": other})
        mid = self._add(title, year)
        if current:
            path = image_search.save_cover(self.db.posters_dir, mid, current["image_url"], self.images[current["image_url"]], ".jpg")
            self.db.update_movie(mid, {"poster_url": current["image_url"], "poster_path": path})
        self.scraper._add_cover(self.db.get_movie(mid), [], "matched")
        return self.db.cover_url(mid)

    def test_preferred_site_is_used_when_it_writes_the_title_differently(self) -> None:
        cover = self._drawn_cover
        for title, on_site in (("Bombshell Nights 4", "Bomb Shell Nights 4"), ("Bring 'um Home 5", "Bring'um Home 5")):
            with self.subTest(title):
                url = self._covers_of(title, [cover(on_site, f"http://j/{on_site}", 1)], [cover(title, f"http://a/{title}", 1)])
                self.assertEqual(url, f"http://j/{on_site}")

    def test_preferred_site_lists_the_first_volume_without_its_number(self) -> None:
        cover = self._drawn_cover
        numbered = [cover("Shift 1", "http://a/1", 1)]
        # With the rest of the series, the one without a number is the first
        self.assertEqual(self._covers_of("Shift #1", [cover("Shift 3", "http://j/3", 3), cover("Shift", "http://j/1", 1)], numbered), "http://j/1")
        # Without it, the picture of the other site tells
        self.assertEqual(self._covers_of("Drift #1", [cover("Drift", "http://j/d", 2, quality=50)], [cover("Drift 1", "http://a/d", 2)]), "http://j/d")
        self.assertEqual(self._covers_of("Swift #1", [cover("Swift", "http://j/s", 4)], [cover("Swift 1", "http://a/s", 5)]), "http://a/s")

    def test_titles_without_a_number_need_the_same_picture_on_two_sites(self) -> None:
        cover = self._drawn_cover
        same = self._covers_of("Night Shift Stories", [cover("Night Shift Stories", "http://j/1", 1)], [cover("Night Shift Stories", "http://a/1", 1, 300)])
        self.assertEqual(same, "http://j/1")
        different = self._covers_of("Day Shift Stories", [cover("Day Shift Stories", "http://j/2", 2)], [cover("Day Shift Stories", "http://a/2", 3)])
        self.assertEqual(different, "")

    def test_overwriting_keeps_to_the_picture_of_the_movie(self) -> None:
        cover = self._drawn_cover
        # Two series with the same name, as on AEBN: the current cover tells which one it is
        current = cover("Inside 2", "http://a/2", 7)
        listed = [cover("Inside 2", "http://j/other", 8), cover("Inside 2", "http://j/this", 7, quality=60)]
        self.assertEqual(self._covers_of("Inside #2", listed, [current], current=current), "http://j/this")
        # A cover that is not certain is accepted when it shows the current one
        current = cover("Alone", "http://a/alone", 9)
        self.assertEqual(self._covers_of("Alone At Home", [cover("Alone At Home", "http://j/alone", 9, quality=60)], [], current=current), "http://j/alone")

    def test_a_second_part_is_not_the_movie(self) -> None:
        cover = self._drawn_cover
        listed = [cover("Shift 7: Part 2", "http://j/part2", 1), cover("Shift 7", "http://j/7", 2)]
        self.assertEqual(self._covers_of("Shift #7", listed, []), "http://j/7")

    def test_missing_data_is_counted_among_the_filtered_movies(self) -> None:
        def add(title: str, studio: str, wish: bool = False, **values: object) -> int:
            mid = self.db.add_wish(title, 2005, "Any DVD", "Medium", "") if wish else self._add(title, 2005)
            self.db.update_movie(mid, {"studio": studio})
            with self.db.connect() as conn:
                conn.execute(f"UPDATE movies SET {', '.join(f'{k}=?' for k in values)} WHERE id=?", (*values.values(), mid))
            return mid

        complete = {"poster_path": "a.jpg", "back_path": "b.jpg", "poster_width": 500, "scraper_source": "IAFD"}
        add("Inside #1", "One", **complete)
        add("Inside #2", "One", **{**complete, "back_path": ""})
        add("Inside #3", "One", wish=True, **complete)
        add("Other", "Two", **{**complete, "poster_path": "", "back_path": ""}, match_status="review")
        small = add("Small", "Two", **{**complete, "poster_width": 200, "scraper_source": ""})

        def counts(query: str) -> tuple[list[int], int]:
            res = self._request("GET", f"/api/movies?{query}")[1]
            return [res["missing_counts"][k] for k in ("COVER", "SMALL", "BACK", "METADATA", "REVIEW")], res["total"]

        self.assertEqual(counts(""), ([1, 1, 1, 1, 1], 4))
        self.assertEqual(counts("collection=inside"), ([0, 0, 1, 0, 0], 3))
        self.assertEqual(counts("collection=inside&missing=COVER"), ([0, 0, 1, 0, 0], 0))  # the other choices stay counted
        self.assertEqual(counts("studio=Two"), ([1, 1, 0, 1, 1], 2))
        self.assertEqual(counts("wishlist=1"), ([0, 0, 0, 0, 0], 1))
        for kind, n in zip(("COVER", "SMALL", "BACK", "METADATA", "REVIEW"), counts("")[0]):
            self.assertEqual(counts(f"missing={kind}")[1], n)
        self.assertEqual([m["id"] for m in self.db.list_movies(missing="SMALL")], [small])

    def test_a_series_that_changes_studio_stays_together(self) -> None:
        for number, year, studio in [(1, 2001, "Red Light"), (4, 2002, "Luger Productions"), (9, 2003, "Red Light"), (12, 2002, "Third")]:
            self.db.update_movie(self._add(f"Eighteen #{number}", year), {"studio": studio})
        series = self.db.list_series()
        self.assertEqual([(s["key"], s["studio"], len(s["owned"])) for s in series], [("eighteen", "Red Light", 4)])
        self.db.update_movie(self._add("Eighteen 4", 2008), {"studio": "Other Films"})  # the same volume twice
        self.assertEqual([(s["key"], len(s["owned"])) for s in self.db.list_series()], [("eighteen|red light", 4)])
        labels = {m["studio"]: self.db.get_movie(m["id"])["collection"]["label"] for m in self.db.list_movies()}
        self.assertEqual((labels["Luger Productions"], labels["Other Films"]), ("Eighteen (Red Light)", "Eighteen (Other Films)"))

    def test_the_same_title_and_year_is_one_movie_whatever_the_studio(self) -> None:
        owned = self._add("Eighteen #4", 2002)
        self.db.update_movie(owned, {"studio": "Luger Productions"})
        self.assertEqual(self.db.find_same_movie("Eighteen 4", 2002, studio="Red Light")["id"], owned)
        self.assertIsNone(self.db.find_same_movie("Eighteen 4", 2003, studio="Red Light"))

    def test_the_same_title_of_another_studio_is_another_movie(self) -> None:
        def item(year: int, studio: str) -> dict:
            return {"title": "Inside 1", "year": year, "studio": studio, "scraper_db_id": 1, "scraper_id": f"http://iafd/{year}"}

        self.sites["iafd"] = [item(2007, "Diabolic Video"), item(2010, "Devil's Film")]
        with mock.patch.object(self.scraper, "start"):  # as after "Add missing to Wishlist", before its details arrive
            self._request("POST", "/api/wishlist/bulk", {"titles": ["Inside #1"], "studio": "Diabolic Video"})
        first = self.db.list_movies(wishlist=True)[0]["id"]
        self.assertIsNone(self.db.get_movie(first)["year"])

        status, res = self._request("POST", "/api/wishlist", {"movies": [item(2010, "Devil's Film")]})
        self.assertEqual((status, len(res["added"]), res["errors"]), (201, 1, []))
        self._wait(res["task_id"])
        self.assertEqual(self._request("POST", "/api/wishlist", {"movies": [item(2010, "Devil's Film")]})[0], 409)
        self.assertEqual(
            self._request("POST", "/api/wishlist", {"movies": [item(2007, "Diabolic")]})[1]["error"], '"Inside #1" (Diabolic Video) is already in your Wishlist'
        )
        self._wait(self.scraper.start([first]))  # the studio decides between the two results
        movie = self.db.get_movie(first)
        self.assertEqual((movie["year"], movie["scraper_id"], movie["match_status"]), (2007, "http://iafd/2007", "matched"))

    def test_a_file_does_not_take_the_wish_of_another_studio(self) -> None:
        wish = self.db.add_wish("Inside #1", None, "Any DVD", "High", "", studio="Diabolic Video")
        owned = self._add("disc backup 07", None)
        self.db.update_movie(owned, {"title": "Inside 1", "year": 2010, "studio": "Devil's Film"})
        self.assertEqual(self.db.get_movie(wish)["wanted"], "Any DVD")
        self.db.update_movie(self._add("disc backup 08", None), {"title": "Inside 1", "year": 2007, "studio": "Diabolic"})
        self.assertIsNone(self.db.get_movie(wish))

    def test_wishes_are_completed_by_one_task(self) -> None:
        self._add("Shift #9", 2005)
        entered, go = threading.Event(), threading.Event()

        def details(*args: object, **kwargs: object) -> tuple:
            entered.set()
            go.wait(5)
            return self._details(*args, **kwargs)

        movies = [{"title": f"Shift {n}", "year": 2005, "scraper_db_id": 1, "scraper_id": f"http://iafd/{n}"} for n in (2, 9, 3)]
        with mock.patch.object(autoscrape, "fetch_movie_preview", details):
            status, res = self._request("POST", "/api/wishlist", {"movies": [*movies, {"title": " "}]})
            entered.wait(5)
            self.assertEqual((status, len(res["added"])), (201, 2))  # answered while the task was still working
            self.assertEqual(res["errors"], ['"Shift #9" is already in your library'])
            self.assertEqual([m["studio"] for m in self.db.list_movies(wishlist=True)], ["", ""])
            go.set()
            task = self._wait(res["task_id"])
        self.assertEqual((task["name"], task["status"], task["done"]), ("Add to Wishlist", "done", 2))
        self.assertIn("2 matched", task["detail"])
        self.assertEqual([m["scraper_id"] for m in self.db.list_movies(wishlist=True)], ["http://iafd/2", "http://iafd/3"])
        self.assertEqual(self.queries, [])  # the chosen pages were read, nothing was searched by title
        self.assertEqual(self.db.list_backups(), [])

    def test_wish_is_a_complete_movie_outside_the_library(self) -> None:
        self.sites["jeedoo.com"] = [self._cover("Shift 2", "http://j/2", 560, 800)]
        status, movie = self._wish()
        self.assertEqual((status, movie["wanted"], movie["files"], movie["studio"]), (201, "Any DVD", [], "Site Studio"))
        self.assertEqual([p["name"] for p in movie["performers"]], ["Some One"])
        self.assertTrue(movie["poster_url"].startswith("/assets/posters/"))
        self.assertEqual(self._request("GET", "/api/movies")[1]["items"], [])
        self.assertEqual(len(self._request("GET", "/api/movies?wishlist=1")[1]["items"]), 1)
        self.assertEqual(self._wish(title="Shift #2")[0], 409)

    def test_wish_becomes_a_library_movie_when_the_file_arrives(self) -> None:
        wish = self._wish()[1]
        self.assertEqual(self._add("Shift #2", 2005), wish["id"])
        movie = self.db.get_movie(wish["id"])
        self.assertEqual((movie["title"], movie["wanted"], movie["studio"]), ("Shift 2", "", "Site Studio"))
        self.assertEqual(self._request("GET", "/api/movies?wishlist=1")[1]["items"], [])

    def test_file_without_a_year_also_fulfils_a_wish(self) -> None:
        wish = self._wish(title="Plain", year=2005)[1]
        self.assertEqual(self._add("plain", None), wish["id"])
        self.assertEqual(self.db.get_movie(wish["id"])["year"], 2005)

    def test_file_with_another_name_is_joined_when_scraped(self) -> None:
        wish = self._wish(target_format="DVD9")[1]
        owned = self._add("disc backup 07", None)
        self.assertEqual(len(self.db.list_movies(wishlist=True)), 1)
        details = {"scraper_source": wish["scraper_source"], "scraper_id": wish["scraper_id"]}
        status, movie = self._request("PATCH", f"/api/movies/{owned}", details)  # Edit & Scrape
        self.assertEqual((status, movie["studio"], movie["wanted"]), (200, "Site Studio", "DVD9"))
        self.assertEqual([p["name"] for p in movie["performers"]], ["Some One"])
        self.assertIsNone(self.db.get_movie(wish["id"]))

    def test_renaming_a_movie_to_a_wish_joins_them(self) -> None:
        wish = self._wish()[1]
        owned = self._add("disc backup 07", None)
        status, movie = self._request("PATCH", f"/api/movies/{owned}", {"title": "Shift 2", "year": 2005})
        self.assertEqual((status, movie["title"], movie["wanted"]), (200, "Shift 2", ""))
        self.assertIsNone(self.db.get_movie(wish["id"]))

    def test_other_volume_does_not_take_the_wish(self) -> None:
        wish = self._wish()[1]
        owned = self._add("disc backup 07", None)
        self._request("PATCH", f"/api/movies/{owned}", {"title": "Shift 3", "year": 2005, "scraper_id": "http://iafd/3", "scraper_source": "IAFD"})
        self.assertEqual(self.db.get_movie(wish["id"])["wanted"], "Any DVD")

    def test_dvd9_wish_stays_until_a_dvd9_arrives(self) -> None:
        wish = self._wish(target_format="DVD9")[1]
        self._add("Shift #2", 2005)
        self.assertEqual(self.db.get_movie(wish["id"])["wanted"], "DVD9")
        info = {"path": "/media/b.iso", "ext": "ISO", "size_bytes": 1, "disc_type": "DVD9"}
        self.db.upsert_movie_with_file("Shift #2", 2005, info)
        self.assertEqual(self.db.get_movie(wish["id"])["wanted"], "")

    def test_removing_a_wish_keeps_owned_movies(self) -> None:
        wish, owned = self._wish()[1]["id"], self._add("Other #4", 2001)
        self._request("POST", "/api/wishlist", {"movie_id": owned, "target_format": "DVD9"})
        for movie_id in (wish, owned):
            self.assertEqual(self._request("DELETE", f"/api/wishlist/{movie_id}")[0], 200)
        self.assertIsNone(self.db.get_movie(wish))
        self.assertEqual(self.db.get_movie(owned)["wanted"], "")

    def test_old_wishlist_rows_become_movies(self) -> None:
        with self.db.connect() as conn:
            conn.execute("INSERT INTO wishlist (title, year, target_format, notes, created_at) VALUES ('Old Wish', 1999, 'DVD5', 'n', '2020')")
        self.db._init_schema()
        self.db._init_schema()
        items = self.db.list_movies(wishlist=True)
        self.assertEqual([(m["title"], m["year"], m["wanted"], m["wanted_notes"]) for m in items], [("Old Wish", 1999, "DVD5", "n")])

    def test_missing_volumes_are_added_and_scraped(self) -> None:
        self._add("Shift #1", 2001), self._add("Shift #4", 2004)
        self.sites["iafd"] = [{"title": "Shift 3", "year": 2003, "scraper_id": "http://iafd/3"}]
        titles = ["Shift #2", "Shift #3", "Shift #4"]
        _, res = self._request("POST", "/api/wishlist/bulk", {"titles": titles})
        self.assertEqual(res["added"], 2)
        self._wait(get_tasks(1)[0]["id"])
        third = next(m for m in self.db.list_movies(wishlist=True) if m["title"] == "Shift 3")
        self.assertEqual((third["year"], third["studio"]), (2003, "Site Studio"))
        self.assertEqual(self.db.list_series()[0]["wanted"], [2, 3])

    def _chosen_during_an_automatic_run(self, cancel: bool) -> tuple[list[int], dict, dict]:
        """Returns (movies in the order they were started, the automatic task, the task of the chosen movie)."""
        for n in range(1, 13):
            self._add(f"Shift #{n}", 2000)
        order: list[int] = []
        entered, go, chosen_entered, chosen_go = (threading.Event() for _ in range(4))

        def scrape(movie_id: int) -> tuple[str, bool]:
            order.append(movie_id)
            if movie_id == 999:
                chosen_entered.set()
                chosen_go.wait(5)
            elif len(order) >= autoscrape.PARALLEL_MOVIES:
                entered.set()
            go.wait(5)
            return "matched", False

        with mock.patch.object(self.scraper, "scrape_movie", scrape):
            automatic = self.scraper.start()
            entered.wait(5)
            chosen = self.scraper.start([999, 999_999] if cancel else [999])
            go.set()
            chosen_entered.wait(5)
            if cancel:
                self.assertTrue(self.scraper.cancel(chosen))
            chosen_go.set()
            return order, self._wait(automatic), self._wait(chosen)

    def test_chosen_movies_go_ahead_of_an_automatic_run(self) -> None:
        order, automatic, chosen = self._chosen_during_an_automatic_run(cancel=False)
        self.assertEqual((automatic["status"], automatic["done"], chosen["status"]), ("done", 12, "done"))
        self.assertEqual(order.index(999), autoscrape.PARALLEL_MOVIES)  # after those in progress

    def test_cancelling_chosen_movies_does_not_stop_the_automatic_run(self) -> None:
        _, automatic, _ = self._chosen_during_an_automatic_run(cancel=True)
        self.assertEqual((automatic["status"], automatic["done"]), ("done", 12))

    # ---------- Order, performers, review ----------
    def test_titles_with_and_without_a_hash_are_in_order(self) -> None:
        for title in ("Shift #10", "Shift 2", "Shift #1", "Shift: Extra", "Shaft 3"):
            self._add(title, 2000)
        titles = lambda: [m["title"] for m in self.db.list_movies()]
        self.assertEqual(titles(), ["Shaft 3", "Shift #1", "Shift 2", "Shift #10", "Shift: Extra"])
        self.assertEqual(self.db.unify_series_titles(), 1)
        self.assertEqual(titles()[2], "Shift #2")
        self.assertEqual(titles()[0], "Shaft 3")

    def test_unify_keeps_both_when_both_spellings_exist(self) -> None:
        self._add("Shift 2", 2000)
        self.db.update_movie(self._add("Other", 2000), {"title": "Shift #2"})
        self.assertEqual(self.db.unify_series_titles(), 0)

    def _found(self, title: str, year: int) -> int:
        mid = self._add(title, year)
        self.db.update_movie(mid, {"scraper_source": "IAFD", "scraper_id": f"http://iafd/{title}"})
        return mid

    def test_unify_follows_the_spelling_of_the_site(self) -> None:
        self._found("Shift 1", 2001), self._found("Shift 2", 2002)
        wish = self.db.add_wish("Shift #3", None, "Any DVD", "Medium", "")
        self.assertEqual(self.db.unify_series_titles(), 1)
        self.assertEqual(self.db.get_movie(wish)["title"], "Shift 3")
        self.assertEqual(sorted(m["title"] for m in self.db.list_movies()), ["Shift 1", "Shift 2"])

    def test_missing_volumes_are_written_like_the_owned_ones(self) -> None:
        self._found("Shift 1", 2001), self._found("Shift 3", 2003)
        self._add("Night #1", 2001), self._add("Night #3", 2003)
        self.assertEqual({s["name"]: s["prefix"] for s in self.db.list_series()}, {"Shift": "", "Night": "#"})

    def test_another_file_joins_a_movie_renamed_like_on_the_site(self) -> None:
        mid = self._found("Shift 2", 2002)
        self.assertEqual(self._add("Shift #2", 2002), mid)
        info = {"path": "/media/remake.iso", "ext": "ISO", "size_bytes": 1, "disc_type": "DVD5"}
        self.assertNotEqual(self.db.upsert_movie_with_file("Shift #2", 2015, info)[0], mid)

    def test_wishes_saved_with_a_hash_get_the_title_of_the_site(self) -> None:
        self._found("Shift 1", 2001), self._found("Shift 3", 2003)
        wish = self.db.add_wish("Shift #2", 2002, "Any DVD", "Medium", "Missing from series")
        self.db.update_movie(wish, {"scraper_source": "IAFD", "scraper_id": "http://iafd/2"})
        self.db.set_match(wish, match_status="matched", scraped_at="2020")
        with self.db.connect() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'wish_titles_fixed'")
        self.db._init_schema()
        self.sites["iafd"] = [{"title": "Shift 2", "year": 2002, "scraper_id": "http://iafd/2"}]
        self._wait(self.scraper.start())
        self.assertEqual((self.db.get_movie(wish)["title"], self.db.get_movie(wish)["wanted"]), ("Shift 2", "Any DVD"))
        self.assertEqual(self.db.list_series()[0]["wanted"], [2])

    def test_movies_and_performers_come_in_pages(self) -> None:
        cast = [{"name": f"Person {n:02}", "gender": "Woman" if n % 2 else "MALE", "country": "Italy" if n < 4 else ""} for n in range(10)]
        for n in range(1, 6):
            self.db.update_movie(self._add(f"Shift #{n}", 2000), {"performers": cast[: n * 2]})
        page = self._request("GET", "/api/movies?per_page=2&page=3")[1]
        self.assertEqual((page["total"], [m["title"] for m in page["items"]]), (5, ["Shift #5"]))
        page = self._request("GET", "/api/performers?per_page=3&page=2&sort=movies")[1]
        self.assertEqual((page["total"], [(p["name"], p["movie_count"]) for p in page["items"]]),
                         (10, [("Person 03", 4), ("Person 04", 3), ("Person 05", 3)]))
        self.assertEqual((page["genders"], page["countries"]), (["Female", "Male"], ["Italy"]))
        self.assertEqual(self._request("GET", "/api/performers?gender=Female&country=Italy")[1]["total"], 2)
        self.assertEqual(self._request("GET", "/api/performers?min_movies=5&search=person")[1]["total"], 2)

    def test_filters_order_and_neighbours(self) -> None:
        for n, (studio, tags) in enumerate((("Beta", ["A", "B"]), ("", ["A"]), ("Alpha", ["B", "A"])), 1):
            self.db.update_movie(self._add(f"Shift {n}", 2000 + n), {"studio": studio, "tags": tags, "performers": [{"name": f"P{n % 2}"}]})
        titles = lambda query: [m["title"][-1] for m in self._request("GET", f"/api/movies?{query}")[1]["items"]]
        self.assertEqual(titles("tag=A&tag=B"), ["1", "3"])
        self.assertEqual((titles("sort=year"), titles("sort=year&reverse=1"), titles("reverse=1")), (["3", "2", "1"], ["1", "2", "3"], ["3", "2", "1"]))
        self.assertEqual(titles("sort=studio"), ["3", "1", "2"])  # without a studio last
        ids = self._request("GET", "/api/movies?ids=1&tag=B&sort=year")[1]["ids"]
        self.assertEqual([self.db.get_movie(i)["title"] for i in ids], ["Shift 3", "Shift 1"])
        self.assertEqual(self._request("GET", "/api/performers/names")[1]["items"], [{"name": "P1", "count": 2}, {"name": "P0", "count": 1}])

    def test_tags_of_several_movies(self) -> None:
        ids = [self._add(f"Shift {n}", 2000) for n in (1, 2)]
        self.db.update_movie(ids[0], {"tags": ["Old", "Beach"]})
        body = {"ids": [*ids, 999], "add": ["beach", "New"], "remove": ["old"]}
        self.assertEqual(self._request("POST", "/api/movies/bulk-tags", body)[1], {"updated": 2})
        self.assertEqual([self.db.get_movie(i)["tags"] for i in ids], [["Beach", "New"], ["Beach", "New"]])
        self.assertEqual(self._request("POST", "/api/movies/bulk-tags", body)[1], {"updated": 0})

    def test_tags_of_one_performer_in_a_movie(self) -> None:
        mid = self._add("Shift #1", 2000)
        self.db.update_movie(mid, {"tags": ["Bald"], "performers": [{"name": "Some One"}, {"name": "Other One"}]})
        one, other = (p["id"] for p in self.db.get_movie(mid)["performers"])
        url = f"/api/movies/{mid}/performers/{one}"
        movie = self._request("PATCH", url, {"tags": ["bald", "Swallow", "New"]})[1]
        self.assertEqual([p["tags"] for p in movie["performers"]], [["Bald", "Cum Swallowing", "New"], []])
        self.assertEqual(movie["tags"], ["Bald", "Cum Swallowing", "New"])
        movie = self._request("PATCH", url, {"tags": ["New"]})[1]
        self.assertEqual((movie["performers"][0]["tags"], movie["tags"]), (["New"], ["Bald", "Cum Swallowing", "New"]))
        self.assertEqual(self.db.add_movie_performer(mid, "Some One")["performers"][0]["tags"], ["New"])
        self.assertEqual(self._request("PATCH", f"/api/movies/{mid}/performers/9999", {"tags": []})[0], 404)
        self.db.remove_movie_performer(mid, other)
        self.db.merge_performers(one, other)
        self.assertEqual(self.db.get_movie(mid)["performers"][0]["tags"], ["New"])

    def test_movies_not_found_are_in_review_until_handled(self) -> None:
        missing, no_cover = self._add("Unknown", 2001), self._add("Shift #2", 2005)
        self.sites["iafd"] = [{"title": "Shift 2", "year": 2005, "scraper_id": "http://iafd/2"}]
        self._wait(self.scraper.start())
        items = self._request("GET", "/api/review")[1]["items"]
        self.assertEqual({m["id"]: m["reason"] for m in items}, {missing: "not_found", no_cover: "no_cover"})
        self.assertEqual(self._request("GET", "/api/summary")[1]["review"], 2)
        self._request("PATCH", f"/api/movies/{missing}", {"scraper_source": "IAFD", "scraper_id": "http://iafd/9", "poster_url": ""})
        self.assertEqual(self.db.get_movie(missing)["match_status"], "matched")
        self._request("POST", f"/api/movies/{no_cover}/review", {"action": "dismiss"})
        self.assertNotIn(no_cover, [m["id"] for m in self.db.list_review()])

    def test_finished_tasks_leave_the_list(self) -> None:
        done, failed = logger.start_task("Done"), logger.start_task("Failed")
        logger.finish_task(done), logger.finish_task(failed, "error", "x")
        shown = lambda: {t["id"] for t in self._request("GET", "/api/tasks")[1]["items"]}
        self.assertLessEqual({done, failed}, shown())
        with mock.patch.object(logger, "SHOW_FINISHED_SECONDS", -1):
            self.assertNotIn(done, shown())
            self.assertIn(failed, shown())
            self._request("DELETE", f"/api/tasks/{failed}")
            self.assertNotIn(failed, shown())

    # ---------- Performers with the same name ----------
    PERSON = "https://www.iafd.com/person.rme/id={}"

    def _cast(self, *people: tuple[str, str, str]) -> list[dict]:
        return [{"name": n, "born": born, "scraper_source": "IAFD", "scraper_id": self.PERSON.format(i)} for n, i, born in people]

    def _ids(self, mid: int) -> list[int]:
        return [p["id"] for p in self.db.get_movie(mid)["performers"]]

    def test_the_iafd_page_tells_performers_with_one_name_apart(self) -> None:
        a, b, c = (self._add(f"Shift #{n}", 2000) for n in (1, 2, 3))
        self.db.update_movie(a, {"performers": self._cast(("Veronica", "1", ""))})
        self.db.update_movie(b, {"performers": self._cast(("Veronica", "2", ""), ("Veronica", "3", ""))})
        self.db.update_movie(c, {"performers": self._cast(("Veronica", "2", ""))})
        self.assertEqual(len({*self._ids(a), *self._ids(b)}), 3)
        self.assertEqual(self._ids(c), self._ids(b)[:1])
        # Without a page the movie's own performer is kept
        self.db.update_movie(c, {"performers": [{"name": "Veronica"}]})
        self.assertEqual(self._ids(c), self._ids(b)[:1])

    def test_one_person_on_two_sites_stays_one(self) -> None:
        a, b = self._add("Shift #1", 2000), self._add("Shift #2", 2000)
        self.db.update_movie(a, {"performers": self._cast(("Ann Example", "1", "1977-01-01"))})
        self.db.update_movie(b, {"performers": [{"name": "Ann Example", "born": "1980-01-01", "scraper_source": "StashDB", "scraper_id": "x"}]})
        self.assertEqual(self._ids(a), self._ids(b))

    def test_merged_performers_are_recognized_by_both_pages(self) -> None:
        a, b = self._add("Shift #1", 2000), self._add("Shift #2", 2000)
        self.db.update_movie(a, {"performers": self._cast(("Vera", "1", ""))})
        self.db.update_movie(b, {"performers": self._cast(("Vera", "2", ""))})
        kept = self._ids(a)
        self.db.merge_performers(self._ids(b)[0], kept[0])
        self.db.update_movie(b, {"performers": self._cast(("Vera", "2", ""))})
        self.assertEqual(self._ids(b), kept)

    def _mixed(self) -> tuple[list[int], int]:
        """Three movies whose two different performers were joined."""
        mids = [self._add(f"Shift #{n}", 2000) for n in (1, 2, 3)]
        for n, mid in enumerate(mids):
            self.db.update_movie(mid, {"performers": [{"name": "Veronica"}], "scraper_source": "IAFD",
                                       "scraper_id": f"https://www.iafd.com/title.rme/id={n}"})
        pid = self._ids(mids[0])[0]
        urls = [{"label": "IAFD", "url": self.PERSON.format(i)} for i in ("1", "2")]
        with self.db.connect() as conn:
            conn.execute("UPDATE performers SET urls_json = ?, born = '1950-01-01', image_url = 'http://x/wrong.jpg'", (json.dumps(urls),))
            conn.commit()
        self.db.set_setting("performers_to_check", [pid])
        return mids, pid

    def _iafd_pages(self, casts: list[str | None]) -> list:
        def _movie(_db: object, link: str) -> list[dict]:
            person = casts[int(link[-1])]
            if person is None:
                raise RuntimeError("HTTP 503")
            return [{"performers": [{**p, "tags": ["DP"]} for p in self._cast(("Veronica", person, ""))]}]

        def _person(_db: object, _sid: int, url: str, name: str) -> tuple[dict, str]:
            return {"name": name, "born": f"197{url[-1]}-01-01", "image_url": ""}, ""

        return [mock.patch.object(autoscrape, "search_movies", _movie), mock.patch.object(autoscrape, "fetch_performer_preview", _person)]

    def test_joined_performers_are_separated(self) -> None:
        mids, pid = self._mixed()
        broken, good = self._iafd_pages(["1", None, "2"]), self._iafd_pages(["1", "2", "2"])
        with broken[0], broken[1]:
            self._wait(self.scraper.start())
        self.assertEqual((self._ids(mids[2]), self.db.get_settings()["performers_to_check"]), ([pid], [pid]))
        with good[0], good[1]:
            self._wait(self.scraper.start())
        first, second, third = (self._ids(m) for m in mids)
        self.assertEqual((second, third), ([pid], [pid]))  # the more frequent one keeps the entry
        self.assertNotEqual(first, [pid])
        self.assertEqual([self.db.get_performer(i)["born"] for i in (*first, pid)], ["1971-01-01", "1972-01-01"])
        self.assertEqual(self.db.get_performer(pid)["image_url"], "")
        self.assertEqual(self.db.get_settings()["performers_to_check"], [])

    def test_photo_of_a_namesake_is_removed(self) -> None:
        mid = self._add("Shift #1", 2000)
        self.db.update_movie(mid, {"performers": self._cast(("Veronica", "1", "1950-01-01"), ("Rita", "2", "1972-01-01"))})
        with self.db.connect() as conn:
            conn.execute("UPDATE performers SET image_url = 'http://x/other.jpg'")
            conn.execute("DELETE FROM settings WHERE key = 'performers_to_check'")
            conn.commit()
        self.db._init_schema()
        ids = self._ids(mid)
        self.assertEqual(self.db.get_settings()["performers_to_check"], ids)
        pages = self._iafd_pages([])
        with pages[0], pages[1]:
            self._wait(self.scraper.start())
        found = [self.db.get_performer(i) for i in ids]
        self.assertEqual([(p["born"], bool(p["image_url"])) for p in found], [("1971-01-01", False), ("1972-01-01", True)])

    def test_outdated_pages_change_nothing(self) -> None:
        mid = self._add("Shift #1", 2000)
        self.db.update_movie(mid, {"performers": self._cast(("Veronica", "1", "1971-01-01"))})
        pid = self._ids(mid)[0]
        self.db.set_setting("performers_to_check", [pid])
        gone = (None, "ValueError: This page no longer exists on IAFD")
        with mock.patch.object(autoscrape, "fetch_performer_preview", return_value=gone):
            self._wait(self.scraper.start())
        self.assertEqual((self.db.get_performer(pid)["name"], self.db.get_settings()["performers_to_check"]), ("Veronica", []))
        # Entries that were already overwritten come back
        self.db.backup()
        with self.db.connect() as conn:
            conn.execute("UPDATE performers SET name = 'invalid or outdated page', born = ''")
            conn.commit()
        self.db.backup()
        found = Database(self.db.config_dir).get_performer(pid)
        self.assertEqual((found["name"], found["born"]), ("Veronica", "1971-01-01"))

    def test_common_names_take_no_details_from_a_namesake(self) -> None:
        mid = self._add("Shift #1", 2000)
        self.db.update_movie(mid, {"performers": [{"name": "Veronica"}, {"name": "Ann Example"}]})
        hit = lambda db, name: [{"name": name, "born": "1980-01-01", "image_url": "", "scraper_source": "TPDB"}]
        with mock.patch.object(autoscrape, "search_performers", hit):
            self._wait(self.scraper.start())
        self.assertEqual([p["born"] for p in self.db.get_movie(mid)["performers"]], ["", "1980-01-01"])

    def test_old_databases_accept_equal_names_and_keep_every_cast(self) -> None:
        mid = self._add("Shift #1", 2000)
        self.db.update_movie(mid, {"performers": [{"name": "Vera", "bio": ""}, {"name": "Rita"}]})
        with self.db.connect() as conn:
            conn.execute("PRAGMA foreign_keys=OFF")
            sql = conn.execute("SELECT sql FROM sqlite_master WHERE name = 'performers'").fetchone()[0]
            old = sql.replace("name TEXT NOT NULL", "name TEXT NOT NULL UNIQUE", 1).replace("performers", "p_old", 1)
            conn.executescript(f"{old}; INSERT INTO p_old SELECT * FROM performers; DROP TABLE performers; ALTER TABLE p_old RENAME TO performers;")
            self.assertRaises(sqlite3.IntegrityError, conn.execute, "INSERT INTO performers (name, created_at, updated_at) VALUES ('Vera', '', '')")
            conn.rollback()
        backups, cast = len(self.db.list_backups()), self._ids(mid)
        db = Database(self.db.config_dir)
        self.assertEqual([p["name"] for p in db.get_movie(mid)["performers"]], ["Vera", "Rita"])
        self.assertEqual(self._ids(mid), cast)
        self.assertEqual(len(db.list_backups()), backups + 1)
        with db.connect() as conn:
            conn.execute("INSERT INTO performers (name, created_at, updated_at) VALUES ('Vera', '', '')")
            conn.execute("DELETE FROM performers WHERE id = ?", (cast[1],))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM movie_performers").fetchone()[0], 1)  # links still work
        Database(self.db.config_dir)
        self.assertEqual(len(db.list_backups()), backups + 1)

    # ---------- Back covers and better covers ----------
    A_FRONT = "http://a/images/ivd_large_front_image/{}.jpg"
    A_BACK = "http://a/images/ivd_large_back_image/{}.jpg"

    def _with_cover(self, title: str, url: str, seed: int, width: int) -> int:
        mid = self._add(title, 2005)
        self._drawn_cover(title, url, seed, width)
        name = image_search.save_cover(self.db.posters_dir, mid, url, self.images[url], ".jpg")
        self.db.update_movie(mid, {"poster_url": url, "poster_path": name, "scraper_source": "IAFD"})
        return mid

    def test_back_cover_is_added_to_existing_covers(self) -> None:
        mid = self._with_cover("Shift #2", self.A_FRONT.format(1), 1, 800)
        other = self._with_cover("Shift #3", self.A_FRONT.format(2), 2, 800)
        self._drawn_cover("", self.A_BACK.format(1), 7, 800)
        self._drawn_cover("", self.A_BACK.format(2), 2, 800)  # the front once more
        self._wait(self.scraper.start())
        self.assertTrue(self.db.get_movie(mid)["back_url"].startswith("/assets/posters/"))
        self.assertEqual(self.db.get_movie(other)["back_url"], "")
        self.assertEqual(self.db.movies_without_back(), [])

    AEBN = "https://pic.aebn.net/{}_xlf.jpg"

    def _proxy_on(self) -> None:
        self.db.set_setting("proxy", {**net.DEFAULT_PROXY, "enabled": True, "host": "10.0.0.1", "port": 1080})
        self.db.apply_proxy()

    def test_the_first_site_in_the_order_is_used_whatever_its_size(self) -> None:
        self._proxy_on()
        for title, order, width in (("Shift #2", ["AEBN"], 380), ("Shift #3", ["AdultDVDMarketplace"], 800)):
            self.db.set_cover_order(order)
            name = title.replace("#", "")
            self.sites["AEBN"] = [self._drawn_cover(name, self.AEBN.format(title[-1]), 1, 380)]
            self.sites["AdultDVDMarketplace"] = [self._drawn_cover(name, self.A_FRONT.format(title[-1]), 1, 800)]
            mid = self._add(title, 2005)
            self.db.set_setting("improve_covers", False)
            self._wait(self.scraper.start())
            self.assertEqual(self.db.get_movie(mid)["poster_width"], width)

    def test_a_preferred_site_replaces_a_larger_cover_and_its_back(self) -> None:
        self._proxy_on()
        mid = self._with_cover("Shift #2", self.A_FRONT.format(1), 1, 800)
        self._drawn_cover("", self.A_BACK.format(1), 7, 800)
        self.sites["AEBN"] = [self._drawn_cover("Shift 2", self.AEBN.format(2), 1, 380)]
        self._drawn_cover("", self.AEBN.format(2).replace("_xlf", "_xlb"), 7, 380)
        self._wait(self.scraper.start())
        self.assertEqual(self.db.cover_url(mid), self.AEBN.format(2))
        self.assertIn("_xlb", self._back_url(mid))
        # Another order brings the other one back
        self.sites["AdultDVDMarketplace"] = [self._drawn_cover("Shift 2", self.A_FRONT.format(1), 1, 800)]
        self._request("PATCH", "/api/settings", {"cover_order": ["AdultDVDMarketplace", "nonsense"]})
        self.assertEqual(self.db.get_settings()["cover_order"][:2], ["AdultDVDMarketplace", "AEBN"])
        self._wait(self.scraper.start())
        self.assertEqual(self.db.cover_url(mid), self.A_FRONT.format(1))

    def test_uploaded_and_organized_covers_are_kept(self) -> None:
        self._proxy_on()
        uploaded = self._with_cover("Shift #2", self.A_FRONT.format(1), 1, 800)
        organized = self._with_cover("Shift #3", self.A_FRONT.format(1), 1, 800)
        with self.db.connect() as conn:
            conn.execute("UPDATE movies SET poster_url = '' WHERE id = ?", (uploaded,))
            conn.execute("UPDATE movies SET organized = 1 WHERE id = ?", (organized,))
            conn.commit()
        self.sites["AEBN"] = [self._drawn_cover(f"Shift {n}", self.AEBN.format(n), 1, 380) for n in (2, 3)]
        self._wait(self.scraper.start())
        self.assertEqual([self.db.get_movie(i)["poster_width"] for i in (uploaded, organized)], [800, 800])

    def _back_url(self, mid: int) -> str:
        with self.db.connect() as conn:
            return conn.execute("SELECT back_url FROM movies WHERE id = ?", (mid,)).fetchone()[0]

    def test_update_looks_again_for_covers(self) -> None:
        mid = self._with_cover("Shift #2", self.A_FRONT.format(1), 1, 800)
        self.db.set_match(mid, improve_sources="AEBN")
        with self.db.connect() as conn:
            conn.execute("DELETE FROM settings WHERE key = 'cover_order'")
            conn.commit()
        db = Database(self.db.posters_dir.parent)
        self.assertEqual(db.covers_to_improve()[0]["improve_sources"], "")
        db.set_match(mid, improve_sources="AEBN")
        self.assertEqual(Database(db.posters_dir.parent).covers_to_improve()[0]["improve_sources"], "AEBN")

    def test_same_cover_in_a_larger_size_replaces_a_small_one(self) -> None:
        mid = self._with_cover("Shift #2", "http://t/small", 1, 200)
        wrong = self._with_cover("Shift #3", "http://t/other", 5, 200)
        self.sites["AdultDVDMarketplace"] = [
            self._drawn_cover("Shift 2", self.A_FRONT.format(8), 9, 800),  # another edition
            self._drawn_cover("Shift 2", self.A_FRONT.format(9), 1, 800),
            self._drawn_cover("Shift 3", self.A_FRONT.format(10), 6, 800),
        ]
        self._drawn_cover("", self.A_BACK.format(9), 7, 800)
        self._wait(self.scraper.start())
        movie = self.db.get_movie(mid)
        self.assertEqual((movie["poster_width"], self.db.cover_url(mid)), (800, self.A_FRONT.format(9)))
        self.assertTrue(movie["back_url"])
        self.assertEqual(self.db.get_movie(wrong)["poster_width"], 200)

        def left() -> dict[int, list[str]]:
            order = self.scraper.cover_order()
            return {m["id"]: self.scraper._sites_to_search(m, order) for m in self.db.covers_to_improve()}

        self.assertEqual(left(), {mid: [], wrong: []})
        self._proxy_on()  # new sites are worth a look
        self.assertEqual(left(), {mid: ["AEBN", "Adult Empire"], wrong: ["AEBN", "Adult Empire"]})

    def test_every_site_is_searched_once(self) -> None:
        self._with_cover("Shift #2", "http://t/2", 1, 300)
        order: list[str] = []
        with mock.patch.object(self.scraper, "_search_covers", lambda source, movie: order.append(source) or []):
            self._wait(self.scraper.start())
            self._wait(self.scraper.start())
        self.assertEqual(sorted(order), ["AdultDVDMarketplace", "jeedoo.com"])

    def test_a_new_cover_drops_the_old_back(self) -> None:
        mid = self._with_cover("Shift #2", self.A_FRONT.format(1), 1, 800)
        self._drawn_cover("", self.A_BACK.format(1), 7, 800)
        self._wait(self.scraper.start())
        self.db.update_movie(mid, {"poster_url": "http://x/1.jpg", "poster_path": ""})
        self.assertEqual(self.db.get_movie(mid)["back_url"], "")

    def test_a_back_cover_set_by_hand_is_kept(self) -> None:
        self._proxy_on()
        mid = self._with_cover("Shift #2", self.A_FRONT.format(1), 1, 800)
        self._drawn_cover("", self.A_BACK.format(1), 7, 800)
        self._drawn_cover("", "http://t/back", 9, 800)
        self.sites["AEBN"] = [self._drawn_cover("Shift 2", self.AEBN.format(2), 1, 380)]
        self._drawn_cover("", self.AEBN.format(2).replace("_xlf", "_xlb"), 7, 380)
        send = lambda **body: self._request("POST", f"/api/movies/{mid}/cover-from-url", body)
        with mock.patch.object(image_search, "fetch_image", self._image):
            self.assertEqual(send(url="nonsense", side="back")[0], 400)
            self.assertEqual(send(url="http://t/back", side="back")[0], 200)
            self.assertEqual((self.db.cover_url(mid), self._back_url(mid)), (self.A_FRONT.format(1), "http://t/back"))
            back = self.db.get_movie(mid)["back_url"]
            self._wait(self.scraper.start())
            self.assertEqual((self.db.cover_url(mid), self.db.get_movie(mid)["back_url"]), (self.AEBN.format(2), back))
            send(url=self.A_FRONT.format(1))  # another front, by hand
            self.assertEqual(self.db.get_movie(mid)["back_url"], back)
            send(url="", side="back")
            self._wait(self.scraper.start())
        self.assertEqual(self.db.get_movie(mid)["back_url"], "")

    # ---------- Proxy ----------
    def test_proxy_settings(self) -> None:
        self.assertNotIn("AEBN", self.scraper.cover_order())
        with self.assertRaises(net.ProxyRequired):
            net.proxies_for("https://straight.aebn.com/x")
        form = {"enabled": True, "type": "socks5", "host": "10.0.0.1", "port": "1080", "username": "u@x", "password": "p:1"}
        status, res = self._request("PATCH", "/api/settings", {"proxy": form})
        self.assertEqual((status, res["proxy"]["has_password"]), (200, True))
        self.assertNotIn("password", res["proxy"])
        self.assertEqual(net.proxies_for("https://www.adultempire.com/")["https"], "socks5h://u%40x:p%3A1@10.0.0.1:1080")
        self.assertIsNone(net.proxies_for("https://www.iafd.com/"))
        self.assertIsNone(net.proxies_for("https://notaebn.com/"))
        self.assertEqual(self.scraper.cover_order()[0], "AEBN")
        self._request("PATCH", "/api/settings", {"proxy": {**form, "password": "", "type": "http", "scope": "all"}})
        self.assertEqual(net.proxies_for("https://www.iafd.com/")["https"], "http://u%40x:p%3A1@10.0.0.1:1080")
        self.assertEqual(net.script_env()["HTTPS_PROXY"], "http://u%40x:p%3A1@10.0.0.1:1080")
        self.assertEqual(self._request("PATCH", "/api/settings", {"proxy": {**form, "port": ""}})[0], 400)
        self._request("PATCH", "/api/settings", {"proxy": {**form, "username": ""}})
        self.assertEqual(self.db.get_settings()["proxy"]["password"], "")

    def test_remote_images_are_only_for_the_proxied_sites(self) -> None:
        for url in ("https://example.com/a.jpg", "http://pic.aebn.net/a.jpg", "https://aebn.net.evil.test/a.jpg"):
            self.assertEqual(self._request("GET", "/api/images/remote?url=" + url)[0], 400)

    def test_settings_are_checked_and_saved(self) -> None:
        body = {"auto_scrape": False, "scan_interval_hours": 6, "cover_sources": ["jeedoo.com", "other"]}
        self._request("PATCH", "/api/settings", body)
        _, res = self._request("GET", "/api/settings")
        self.assertEqual((res["auto_scrape"], res["scan_interval_hours"], res["cover_sources"]), (False, 6, ["jeedoo.com"]))


if __name__ == "__main__":
    unittest.main()
