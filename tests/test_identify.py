"""Identify: order of the sources and what each field keeps, merges or overwrites."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_autoscrape import AutoScrapeCase  # noqa: E402

from app import autoscrape, identify, scrapers  # noqa: E402


class IdentifyTests(AutoScrapeCase):
    """Two sources, First and Second, that know the movies in self.found."""

    def setUp(self) -> None:
        super().setUp()
        self.first = self.db.add_scraper({"name": "First", "type": "Stash-Box", "source": "http://first"})["id"]
        self.second = self.db.add_scraper({"name": "Second", "type": "Stash-Box", "source": "http://second"})["id"]
        self.found: dict[str, list[dict] | None] = {"First": [], "Second": []}
        self.details: dict = {}
        self.pages: list[str] = []
        for target, name, fake in (
            (scrapers, "search_one", self._search_source),
            (autoscrape, "fetch_movie_preview", self._read_page),
        ):
            patch = mock.patch.object(target, name, fake)
            patch.start()
            self.addCleanup(patch.stop)
        self.mid = self._add("Shift #2", 2005)

    def _search_source(self, scraper: dict, query: str) -> list[dict]:
        self.queries.append(scraper["name"])
        if self.found[scraper["name"]] is None:
            raise OSError("down")
        return [{"title": "Shift 2", "year": 2005, "scraper_id": "x", **i} for i in self.found[scraper["name"]]]

    def _read_page(self, db, scraper_id, external_id, title, year=None, skip=None):
        self.pages.append(external_id)
        if external_id == "gone":
            return None, "gone"
        name = db.get_scraper(scraper_id)["name"]
        return {
            "title": "Shift Two", "year": 2006, "studio": "New Studio", "director": "New Director", "runtime": 90, "rating": 0.0,
            "summary": "", "tags": ["New Tag"], "performers": [{"name": "New Person", "gender": "FEMALE"}],
            "scraper_source": name, "scraper_id": external_id, **self.details,
        }, ""

    def _run(self, sources: list | None = None, ids: list[int] | None = None, fields: dict | None = None, **options: object) -> dict:
        config = {
            "sources": sources or [{"scraper_id": self.first}, {"scraper_id": self.second}],
            "options": {"fields": {"cover": {"strategy": "ignore"}, **(fields or {})}, **options},
        }
        status, res = self._request("POST", "/api/movies/identify", {"ids": ids or [self.mid], "config": config})
        self.assertEqual(status, 202, res)
        return self._wait(res["task_id"])

    def _fill(self) -> None:
        self.db.update_movie(self.mid, {
            "studio": "Old Studio", "director": "Old Director", "tags": ["Old Tag"], "performers": [{"name": "Old Person", "role": "Lead"}],
        })

    def _values(self) -> tuple:
        m = self.db.get_movie(self.mid)
        return m["title"], m["year"], m["studio"], m["runtime"], m["tags"], [p["name"] for p in m["performers"]]

    def test_the_first_source_that_answers_is_the_only_one_used(self) -> None:
        self.found = {"First": [], "Second": [{}]}
        self._run()
        self.assertEqual(self.db.get_movie(self.mid)["scraper_source"], "Second")
        self.found["First"] = [{}]
        other = self._add("Shift #2 ", 2004)
        self.queries.clear()
        self._run(ids=[other])
        self.assertEqual(self.db.get_movie(other)["scraper_source"], "First")
        self.assertNotIn("Second", self.queries)

    def test_the_order_of_the_sources_is_followed(self) -> None:
        self.found = {"First": [{}], "Second": [{}]}
        self._run([{"scraper_id": self.second}, {"scraper_id": self.first}])
        self.assertEqual(self.db.get_movie(self.mid)["scraper_source"], "Second")

    def test_a_source_that_is_down_is_passed_over(self) -> None:
        self.found = {"First": None, "Second": [{}]}
        self._run()
        self.assertEqual(self.db.get_movie(self.mid)["scraper_source"], "Second")

    def test_merge_overwrite_and_ignore(self) -> None:
        self.found["First"] = [{}]
        self._fill()
        self._run()
        self.assertEqual(self._values(), ("Shift #2", 2005, "Old Studio", 90, ["Old Tag", "New Tag"], ["Old Person", "New Person"]))
        self.assertEqual(self.db.get_movie(self.mid)["performers"][0]["role"], "Lead")

        self._fill()
        self._run(fields={f: {"strategy": "ignore"} for f in identify.FIELDS})
        self.assertEqual(self._values()[2:], ("Old Studio", 90, ["Old Tag"], ["Old Person"]))

        self._run(fields={f: {"strategy": "overwrite"} for f in identify.FIELDS})
        self.assertEqual(self._values(), ("Shift Two", 2006, "New Studio", 90, ["New Tag"], ["New Person"]))

    def test_overwrite_does_not_empty_what_the_source_does_not_have(self) -> None:
        self.found["First"] = [{}]
        self._fill()
        self.details = {"studio": "", "tags": [], "performers": [], "director": ""}
        self._run(fields={f: {"strategy": "overwrite"} for f in identify.FIELDS})
        self.assertEqual(self._values()[2:], ("Old Studio", 90, ["Old Tag"], ["Old Person"]))

    def test_a_source_can_have_its_own_options(self) -> None:
        self.found["First"] = [{}]
        self._fill()
        own = {"fields": {"studio": {"strategy": "overwrite"}, "tags": None}, "set_organized": True}
        self._run([{"scraper_id": self.first, "options": own}])
        self.assertEqual(self._values()[2:5], ("New Studio", 90, ["Old Tag", "New Tag"]))
        self.assertTrue(self.db.get_movie(self.mid)["organized"])

    def test_missing_objects_are_created_only_when_allowed(self) -> None:
        self.found["First"] = [{}]
        other = self._add("Other", 2001)
        self.db.update_movie(other, {"tags": ["Known"], "performers": [{"name": "Known Person"}]})
        self.details = {"tags": ["known", "Unknown"], "performers": [{"name": "Known Person"}, {"name": "Unknown Person"}]}
        self._run(fields={f: {"strategy": "merge", "create_missing": False} for f in identify.CREATABLE})
        self.assertEqual(self._values()[2:], ("", 90, ["Known"], ["Known Person"]))

    def test_performers_are_chosen_by_gender_and_single_names_can_be_skipped(self) -> None:
        self.found["First"] = [{}]
        self.db.update_movie(self._add("Other", 2001), {"performers": [{"name": "Known Man", "gender": "Male"}]})
        self.details = {"performers": [
            {"name": "Some Woman", "gender": "FEMALE"}, {"name": "Some Man", "gender": "male"}, {"name": "Known Man"},
            {"name": "No Gender"}, {"name": "Veronica"},
        ]}
        self._run(genders=["Female"], skip_single_name=True, skip_single_name_tag="Check cast")
        self.assertEqual(self._values()[4:], (["New Tag", "Check cast"], ["Some Woman", "No Gender"]))

    def test_several_matches_are_skipped_and_tagged_or_the_first_is_used(self) -> None:
        self.found = {"First": [{"studio": "A", "scraper_id": "a"}, {"studio": "B", "scraper_id": "b"}], "Second": [{}]}
        self._run(skip_multiple_tag="Choose")
        movie = self.db.get_movie(self.mid)
        self.assertEqual((movie["match_status"], movie["tags"], movie["scraper_source"]), ("review", ["Choose"], ""))
        self.assertEqual(len(self.db.get_candidates(self.mid)[0]), 2)
        self._run(skip_multiple=False)
        movie = self.db.get_movie(self.mid)
        self.assertEqual((movie["match_status"], movie["scraper_id"]), ("matched", "a"))
        self.assertEqual(self.db.get_candidates(self.mid)[0], [])

    def test_uncertain_matches_are_never_saved(self) -> None:
        self.found["First"] = [{"year": 2019}]
        self._run(skip_multiple=False)
        self.assertEqual(self.db.get_movie(self.mid)["match_status"], "review")

    def test_a_movie_matched_before_is_read_from_its_own_page(self) -> None:
        self.db.update_movie(self.mid, {"scraper_source": "Second", "scraper_id": "saved"})
        self._run([{"scraper_id": self.second}])
        self.assertEqual((self.pages, self.queries), (["saved"], []))
        self.db.update_movie(self.mid, {"scraper_id": "gone"})
        self.found["Second"] = [{"scraper_id": "new"}]
        self._run([{"scraper_id": self.second}], fields={"urls": {"strategy": "overwrite"}})
        self.assertEqual(self.db.get_movie(self.mid)["scraper_id"], "new")

    def test_not_found_keeps_the_state_of_a_movie_with_metadata(self) -> None:
        self.db.update_movie(self.mid, {"scraper_source": "IAFD", "scraper_id": "http://iafd/1"})
        self.db.set_match(self.mid, match_status="matched")
        task = self._run()
        self.assertIn("1 not found", task["detail"])
        self.assertEqual(self.db.get_movie(self.mid)["match_status"], "matched")

    def test_organized_movies_are_not_changed(self) -> None:
        self.found["First"] = [{}]
        self.db.update_movie(self.mid, {"organized": True})
        self.assertIn("1 organized and skipped", self._run()["detail"])
        self.assertEqual(self.db.get_movie(self.mid)["studio"], "")

    def test_a_title_that_is_taken_does_not_lose_the_other_fields(self) -> None:
        self._add("Shift Two", 2006)
        self.found["First"] = [{}]
        self._run(fields={"title": {"strategy": "overwrite"}, "year": {"strategy": "overwrite"}})
        self.assertEqual(self._values()[:3], ("Shift #2", 2005, "New Studio"))

    def test_covers_follow_their_strategy(self) -> None:
        self.found["First"] = [{}]
        self.sites["jeedoo.com"] = [self._drawn_cover("Shift 2", "http://j/new", 1)]
        self._run()
        self.assertEqual(self.db.get_movie(self.mid)["poster_url"], "")
        self._run(fields={"cover": {"strategy": "merge"}})
        self.assertEqual(self.db.cover_url(self.mid), "http://j/new")
        self.sites["jeedoo.com"] = [self._drawn_cover("Shift 2", "http://j/newer", 2)]
        self._run(fields={"cover": {"strategy": "merge"}})
        self.assertEqual(self.db.cover_url(self.mid), "http://j/new")
        self._run(fields={"cover": {"strategy": "overwrite"}})
        self.assertEqual(self.db.cover_url(self.mid), "http://j/newer")
        self.sites["jeedoo.com"] = []
        self._run(fields={"cover": {"strategy": "overwrite"}})
        self.assertEqual(self.db.cover_url(self.mid), "http://j/newer")
        self.assertEqual(self.db.get_movie(self.mid)["match_status"], "matched")

    def test_defaults_are_saved_and_checked(self) -> None:
        _, res = self._request("GET", "/api/identify")
        self.assertEqual([s["name"] for s in res["available"]], ["IAFD", "First", "Second"])
        self.assertEqual(len(res["sources"]), 3)
        config = {"sources": [{"scraper_id": self.second}, {"scraper_id": 999}], "options": {"fields": {"title": {"strategy": "overwrite"}}}}
        self.assertEqual(self._request("PATCH", "/api/settings", {"identify": config})[0], 200)
        _, res = self._request("GET", "/api/identify")
        self.assertEqual([s["scraper_id"] for s in res["sources"]], [self.second])
        self.assertEqual((res["options"]["fields"]["title"]["strategy"], res["options"]["fields"]["year"]["strategy"]), ("overwrite", "merge"))
        config["options"]["fields"]["title"]["strategy"] = "wrong"
        self.assertEqual(self._request("PATCH", "/api/settings", {"identify": config})[0], 400)
        self.assertEqual(self._request("POST", "/api/movies/identify", {"ids": [self.mid], "config": {"sources": []}})[0], 400)

    def test_the_library_can_be_limited_to_folders(self) -> None:
        def add(title: str, path: str) -> int:
            return self.db.upsert_movie_with_file(title, 2001, {"path": path, "ext": "ISO", "size_bytes": 1, "disc_type": "DVD5"})[0]

        a, b = add("A", "/media/a/1.iso"), add("B", "/media/ab/1.iso")
        done = add("C", "/media/a/2.iso")
        self.db.update_movie(done, {"organized": True})
        self.db.add_wish("Wish", 2001, "DVD9", "High", "")
        self.assertEqual(self.db.movies_to_identify(["/media/a"]), [a])
        self.assertEqual(sorted(self.db.movies_to_identify([])), sorted([self.mid, a, b]))


if __name__ == "__main__":
    unittest.main()
