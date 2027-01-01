"""Unattended work: scheduled scans, metadata and cover scraping, and routine clean-up. Also runs Identify.

Automatic runs fill in only empty fields, so titles from file names and manual edits are never replaced.
Identify follows the options chosen by the user (see identify.py).
Movies without one clear match go to the Review list instead of being guessed.
"""

from __future__ import annotations

import json
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from datetime import datetime, timedelta, timezone
from typing import Any

import requests

from . import identify, net
from .db import SMALL_COVER_WIDTH, Database, DuplicateMovieError, _build_source_url, normalize_tags, person_key, utc_now
from .image_search import (
    COVER_SOURCES,
    PROXY_ONLY,
    Pacer,
    back_cover_url,
    cover_site,
    fetch_image,
    larger_cover_url,
    picture_hash,
    same_picture,
    save_cover,
)
from .logger import finish_task, log, start_task, update_task
from .matching import ACCEPT_SCORE, confident, parse_title, rank, search_queries, without_hash
from .scanner import scan_files, scan_library
from .scrapers import fetch_movie_preview, fetch_performer_preview, find_movie, iafd_scraper, search_movies, search_performers
from .transcode import prune_previews

RETRY_AFTER = timedelta(days=30)
MIN_COVER_WIDTH = 150
SAME_TITLE_SCORE = 80  # the same title without a number, on a site that does not say the year
MAX_FAILURES = 5  # in a row, for work done one at a time
PARALLEL_MOVIES = 5  # nearly all the time is spent waiting for the sites
# Movies in a row that no source answered for. A short interruption fails all those in progress at once
MAX_MOVIE_FAILURES = MAX_FAILURES + PARALLEL_MOVIES
PAGE_GONE = "no longer exists"  # from the IAFD script
FILL_FIELDS = ("studio", "director", "runtime", "rating", "summary")

_scan_lock = threading.Lock()


class SourcesDown(RuntimeError):
    """No metadata source answered."""


def run_scan(db: Database) -> dict[str, Any]:
    with _scan_lock:
        tid = start_task("Scan Library", "Scanning selected /media subfolders")
        try:
            res = scan_library(db)
            prune_previews(db.previews_dir, {r["id"] for r in db.list_media_file_paths()})
            db.unify_series_titles()
            db.set_setting("last_scan_at", utc_now())
        except Exception as exc:
            finish_task(tid, "error", str(exc))
            raise
        detail = (
            f"{res['folders_scanned']} folder(s), +{res['files_added']} added, "
            f"{res['files_updated']} updated, {res['files_removed']} removed"
        )
        finish_task(tid, "done", "; ".join([detail, *res["errors"]]))
        return res


def run_update(db: Database, paths: list[str], added_before: set[str]) -> dict[str, Any]:
    """Update the library for files that changed, without a scan."""
    with _scan_lock:
        res = scan_files(db, paths, added_before)
        if res["files_removed"]:
            prune_previews(db.previews_dir, {r["id"] for r in db.list_media_file_paths()})
    for path in res["added_paths"]:
        log("INFO", "library", f"Added {path}")
    if res["files_added"] or res["files_removed"]:
        finish_task(start_task("Update Library"), "done", f"+{res['files_added']} added, {res['files_removed']} removed")
    return res


def cache_cover(db: Database, movie: dict[str, Any]) -> bool:
    """Save a linked cover in /config, so it stays available when the site is not."""
    url = larger_cover_url(movie["poster_url"])
    data, ext, width, _ = fetch_image(url)
    if width < MIN_COVER_WIDTH and movie.get("poster_path"):
        return False
    path = save_cover(db.posters_dir, movie["id"], url, data, ext)
    db.update_movie(movie["id"], {"poster_url": url, "poster_path": path})
    return True


def _duration(seconds: float) -> str:
    minutes = max(1, round(seconds / 60))
    return f"about {minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"about {minutes} min"


def save_back_cover(db: Database, movie_id: int, front_url: str) -> bool:
    """Save the back that belongs to the movie's front cover, or to the same front on another site."""
    movie = db.get_movie(movie_id)
    url = back_cover_url(front_url)
    if not movie or not url or db.has_manual_back(movie_id):
        return False
    try:
        data, ext, width, height = fetch_image(url)
    except requests.HTTPError:
        return False  # this disc has no scan of the back
    front = db.cover_file(movie_id)
    same_shape = abs(width / height - movie["poster_width"] / (movie["poster_height"] or 1)) < 0.15
    if width < MIN_COVER_WIDTH or not same_shape or (front and same_picture(picture_hash(front), picture_hash(data))):
        return False  # a photo of the disc, or the front once more
    db.set_match(movie_id, back_url=url, back_path=save_cover(db.posters_dir, movie_id, url, data, ext))
    return True


class AutoScraper:
    def __init__(self, db: Database) -> None:
        self.db = db
        self._cond = threading.Condition()
        # (task id, movies or None for an automatic run, options of Identify, pages chosen for new wishes)
        self._jobs: deque[tuple[int, list[int] | None, dict[str, Any] | None, dict[int, dict[str, Any]] | None]] = deque()
        self._current: int | None = None
        self._worker: threading.Thread | None = None
        self._stop = threading.Event()  # cancels the current job
        self._source_pace = Pacer(0.3)  # metadata sites
        self._image_pace = Pacer(0.3)

    # ---------- Jobs ----------
    def start(
        self,
        ids: list[int] | None = None,
        config: dict[str, Any] | None = None,
        picks: dict[int, dict[str, Any]] | None = None,
        name: str = "",
    ) -> int | None:
        """Queue a job for the given movies, or for everything that is missing. Returns the task id.

        config has the sources and options of Identify. Without it only empty fields are filled in.
        picks are the search results that new movies were added from, by movie id.
        """
        with self._cond:
            if ids is None and any(job[1] is None for job in self._jobs):
                return None
            name = name or ("Auto-Scrape" if ids is None else "Add to Wishlist" if picks is not None else "Identify Movies")
            tid = start_task(name, "Waiting to start", total=len(ids or []), cancellable=True)
            self._jobs.append((tid, ids, config, picks))
            if not self._worker:
                self._worker = threading.Thread(target=self._work, daemon=True)
                self._worker.start()
            return tid

    def cancel(self, task_id: int) -> bool:
        with self._cond:
            if task_id == self._current:
                self._stop.set()
                update_task(task_id, detail="Stopping after the current movies")
                return True
            for job in list(self._jobs):
                if job[0] == task_id:
                    self._jobs.remove(job)
                    finish_task(task_id, "cancelled", "Cancelled before it started")
                    return True
        return False

    def _work(self) -> None:
        while True:
            with self._cond:
                self._current = None
                self._stop.clear()
                if not self._jobs:
                    self._worker = None
                    return
                job = self._jobs.popleft()
                tid = self._current = job[0]
            try:
                self._run(*job)
            except Exception as exc:
                log("ERROR", "auto-scrape", f"Stopped: {exc}")
                finish_task(tid, "error", str(exc))

    def _run_requested(self, automatic_tid: int) -> None:
        """Let the movies chosen by the user go ahead of a long automatic run."""
        while not self._stop.is_set():
            with self._cond:
                job = next((j for j in self._jobs if j[1] is not None), None)
                if not job:
                    return
                self._jobs.remove(job)
                self._current = job[0]
            try:
                self._run(*job)
            except Exception as exc:
                finish_task(job[0], "error", str(exc))
            with self._cond:
                self._current = automatic_tid
                self._stop.clear()

    def _in_parallel(
        self, items: Iterable[Any], work: Callable[[Any], Any], automatic_tid: int | None = None, enough: Callable[[], bool] = lambda: False
    ) -> Iterator[Future[Any]]:
        """Do the work for several movies at once, and give each result as soon as it is there.

        After a cancel, or when enough() says so, no other movie is started and those in progress are finished.
        In an automatic run, movies chosen by the user wait for those in progress and then go ahead of the rest.
        """
        waiting = deque(items)
        running: set[Future[Any]] = set()

        def _may_start() -> bool:
            if automatic_tid is not None and not self._stop.is_set():
                with self._cond:
                    requested = any(job[1] is not None for job in self._jobs)
                if requested:
                    if running:
                        return False  # a cancel of that job must not reach the movies of this one
                    self._run_requested(automatic_tid)
            return not self._stop.is_set() and not enough()

        with ThreadPoolExecutor(max_workers=PARALLEL_MOVIES) as pool:
            while True:
                while waiting and len(running) < PARALLEL_MOVIES and _may_start():
                    running.add(pool.submit(work, waiting.popleft()))
                if not running:
                    return
                done, running = wait(running, return_when=FIRST_COMPLETED)
                yield from done

    @staticmethod
    def _retry_before() -> str:
        return (datetime.now(timezone.utc) - RETRY_AFTER).isoformat(timespec="seconds")

    def _run(
        self, tid: int, ids: list[int] | None, config: dict[str, Any] | None = None, picks: dict[int, dict[str, Any]] | None = None
    ) -> None:
        automatic = ids is None
        if automatic:
            ids = self.db.movies_to_scrape(self._retry_before())
        ids = list(dict.fromkeys(ids or []))  # never the same movie twice at once
        if ids and picks is None:  # new wishes change no other movie
            log("INFO", "auto-scrape", f"Database saved as {self.db.backup()}")
        update_task(tid, total=len(ids), detail="Starting")
        rechecked = self._recheck_reviews() if automatic else 0

        counts = {"matched": 0, "review": 0, "missing": 0, "covers": rechecked, "skipped": 0, "failed": 0}
        summary = lambda: (
            f"{counts['matched']} matched, {counts['covers']} covers added, {counts['review']} to review, "
            f"{counts['missing']} not found" + (f", {counts['skipped']} organized and skipped" if counts["skipped"] else "") + (f", {counts['failed']} failed (see logs)" if counts["failed"] else "")
        )

        def _one(movie_id: int) -> tuple[str, bool]:
            try:
                if picks is not None:
                    return self.complete_wish(movie_id, picks.get(movie_id) or {})
                if config:
                    return self.identify_movie(movie_id, config)
                result = self.scrape_movie(movie_id)
                if not automatic:
                    self.improve_cover(movie_id)
                return result
            except SourcesDown:
                raise
            except Exception as exc:
                raise RuntimeError(f"Could not update movie #{movie_id}: {exc}") from exc

        done = down_in_a_row = 0
        down = lambda: down_in_a_row >= MAX_MOVIE_FAILURES
        for job in self._in_parallel(ids, _one, tid if automatic else None, down):
            done += 1
            try:
                status, cover = job.result()
                if not down():
                    down_in_a_row = 0
                counts["covers"] += cover
                if status in counts:
                    counts[status] += 1
            except SourcesDown as exc:
                counts["failed"] += 1
                down_in_a_row += 1
                log("WARN", "auto-scrape", str(exc))
            except Exception as exc:
                counts["failed"] += 1
                log("ERROR", "auto-scrape", str(exc))
            update_task(tid, done=done, detail=summary())
        if down():
            return finish_task(tid, "error", f"The sources are not answering, the next run will continue. {summary()}")
        if self._stop.is_set() and done < len(ids):
            return finish_task(tid, "cancelled", summary())
        if automatic:
            self._maintain(tid, summary())
            extra = self._improve_all(tid, summary()) if self.db.get_settings()["improve_covers"] else ""
            update_task(tid, done=len(ids), total=len(ids))
            return finish_task(tid, "cancelled" if self._stop.is_set() else "done", summary() + extra)
        finish_task(tid, "done", summary())

    # ---------- One movie ----------
    def complete_wish(self, movie_id: int, pick: dict[str, Any]) -> tuple[str, bool]:
        """Fill in a new wish from the search result it was added from, or by its title."""
        movie = self.db.get_movie(movie_id)
        if not movie:
            return "", False  # removed in the meantime
        posters: list[dict[str, Any]] = []
        filled = False
        if pick.get("scraper_db_id") and pick.get("scraper_id"):
            self._source_pace.wait(self._stop)
            try:
                details, error = fetch_movie_preview(
                    self.db, int(pick["scraper_db_id"]), str(pick["scraper_id"]), movie["title"], movie["year"], self.db.known_performer_urls()
                )
                if details:
                    self.fill(movie_id, details)
                    filled = True
                    if details.get("poster_url"):
                        posters.append({"title": movie["title"], "year": movie["year"], "image_url": details["poster_url"],
                                        "thumbnail_url": details["poster_url"], "source": details["scraper_source"]})
                elif error:
                    log("WARN", "wishlist", f"Could not read the page of '{movie['title']}': {error}")
            except Exception as exc:
                log("WARN", "wishlist", f"Could not read the page of '{movie['title']}': {exc}")
        status, cover = self.scrape_movie(movie_id, posters)
        return status or ("matched" if filled else ""), cover

    def scrape_movie(self, movie_id: int, posters: list[dict[str, Any]] | None = None) -> tuple[str, bool]:
        """Find metadata and cover. Returns (match status, whether a cover was added).

        posters are covers that came with metadata chosen by the user.
        """
        movie = self.db.get_movie(movie_id)
        if not movie:
            return "", False
        status = movie["match_status"]
        posters = list(posters or [])
        candidates: list[dict[str, Any]] = []
        now = utc_now()

        scrapers = identify.available_sources(self.db)
        if not movie["scraper_source"] and scrapers:
            answered = False
            matched = False
            for s in scrapers:
                self._source_pace.wait(self._stop)
                try:
                    best, ranked = find_movie(s, movie["title"], movie["year"], movie["studio"])
                    answered = True
                    # Movie pages list the front cover, so the search results double as cover results
                    posters += self._posters(s, ranked)
                    if best:
                        details, _ = fetch_movie_preview(
                            self.db, s["id"], str(best["scraper_id"]), best["title"], best.get("year"),
                            self.db.known_performer_urls(),
                        )
                        if details:
                            self.fill(movie_id, details)
                            matched = True
                            log("INFO", "auto-scrape", f"Matched '{movie['title']}' with '{details['title']}' ({details.get('year') or '?'}) on {s['name']}")
                            continue
                    candidates += ranked[:6]
                except Exception as exc:
                    log("WARN", "auto-scrape", f"{s['name']} failed for '{movie['title']}': {exc}")
            if not answered:
                raise SourcesDown(f"No source answered for '{movie['title']}'")
            status = "matched" if matched else ("review" if candidates else "missing")
            if matched:
                candidates = []
            self.db.set_match(
                movie_id,
                match_status=status,
                match_note="" if matched else ("Several or uncertain matches" if candidates else "Not found on any source"),
                candidates_json=json.dumps(candidates[:12]),
                scraped_at=now,
            )

        if not movie["poster_url"]:
            return self._add_cover(movie, posters, status)
        return status, False

    @staticmethod
    def _posters(scraper: dict[str, Any], items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [
            {"title": c["title"], "year": c.get("year"), "image_url": c["poster_url"],
             "thumbnail_url": c["poster_url"], "source": scraper["name"]}
            for c in items if c.get("poster_url")
        ]

    def _add_cover(self, movie: dict[str, Any], posters: list[dict[str, Any]], status: str) -> tuple[str, bool]:
        """Find a cover, also for a movie that has one already. Returns (match status, whether it was saved)."""
        movie_id = movie["id"]
        added, covers, complete = self._find_cover(movie, posters)
        if added:
            self._add_back(movie_id)
        elif movie["poster_url"]:
            return status, False  # the current cover stays
        elif covers:
            status = "review"
        self.db.set_match(
            movie_id,
            match_status=status,
            cover_candidates_json=json.dumps([] if added else [{**c, "compared": True} for c in covers[:12]]),
            # A source that was down is tried again on the next run
            **({"cover_searched_at": utc_now()} if added or complete else {}),
        )
        return status, added

    # ---------- Identify ----------
    def _recognize(
        self, scraper: dict[str, Any], movie: dict[str, Any], skip_multiple: bool
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]], bool]:
        """Returns (details, plausible movies, whether several fit equally well) from one source."""
        performers = self.db.known_performer_urls()
        page = identify.known_page(scraper, movie)
        if page:
            details, error = fetch_movie_preview(self.db, scraper["id"], page, movie["title"], movie["year"], performers)
            if details:
                return details, [], False
            log("WARN", "identify", f"The saved {scraper['name']} page of '{movie['title']}' cannot be read, searching by title: {error}")
        best, ranked = find_movie(scraper, movie["title"], movie["year"], movie["studio"])
        if not best and ranked and ranked[0]["score"] >= ACCEPT_SCORE:
            if skip_multiple:
                return None, ranked, True
            best = ranked[0]
        if not best:
            return None, ranked, False
        details, error = fetch_movie_preview(self.db, scraper["id"], str(best["scraper_id"]), best["title"], best.get("year"), performers)
        if not details:
            raise RuntimeError(error or "the page has no details")
        if not details.get("poster_url"):
            details = {**details, "poster_url": best.get("poster_url") or ""}
        return details, ranked, False

    def identify_movie(self, movie_id: int, config: dict[str, Any]) -> tuple[str, bool]:
        """Use the first source that recognizes the movie. Returns (match status, whether a cover was saved)."""
        movie = self.db.get_movie(movie_id)
        if not movie:
            return "", False
        if movie["organized"]:
            return "skipped", False
        options = config["options"]
        details = None
        answered = several = False
        candidates: list[dict[str, Any]] = []
        posters: list[dict[str, Any]] = []
        for source in config["sources"]:
            scraper = self.db.get_scraper(source["scraper_id"])
            if not scraper:
                continue
            self._source_pace.wait(self._stop)
            if self._stop.is_set():
                return "", False
            own = identify.resolve(config["options"], source["options"])
            try:
                details, ranked, several = self._recognize(scraper, movie, own["skip_multiple"])
            except Exception as exc:
                log("WARN", "identify", f"{scraper['name']} failed for '{movie['title']}': {exc}")
                continue
            answered = True
            if details:
                options = own
                # The match is certain, so its cover needs no comparison of the titles
                posters = self._posters(scraper, [{**details, "title": movie["title"]}])
                break
            candidates += ranked[:6]
            posters += self._posters(scraper, ranked)
            if several:
                options = own
                break
        if not answered:
            raise SourcesDown(f"No source answered for '{movie['title']}'")

        status = "matched" if details else ("review" if candidates else "missing")
        if details:
            self._save_identified(movie, details, options)
        elif several and options["skip_multiple_tag"]:
            self.db.update_movie(movie_id, {"tags": [*movie["tags"], options["skip_multiple_tag"]]})
        if details or not movie["scraper_source"]:
            covers = [] if movie["poster_url"] else self.db.get_candidates(movie_id)[1]
            self.db.set_match(
                movie_id,
                match_status="review" if covers else status,
                match_note={"matched": "", "missing": "Not found on any source"}.get(status, "Several or uncertain matches"),
                candidates_json=json.dumps([] if details else candidates[:12]),
                scraped_at=utc_now(),
            )
        else:
            status = "missing"  # it has data from an earlier match, which stays

        strategy = options["fields"]["cover"]["strategy"]
        cover_added = False
        if strategy != "ignore":
            movie = self.db.get_movie(movie_id)
            if not movie:
                return status, False  # a wish that was joined to its file in the meantime
            if not movie["poster_url"] or (details and strategy == "overwrite"):
                now = status
                if not details and movie["scraper_source"]:  # only its cover was still open
                    now = "matched" if movie["match_status"] == "review" else movie["match_status"]
                saved_status, cover_added = self._add_cover(movie, posters, now)
                status = status if status == "missing" else saved_status
            if strategy == "overwrite":
                self.db.set_match(movie_id, improve_sources="")  # asked by the user, so sites that were searched before count again
            self.improve_cover(movie_id, keep_front=strategy != "overwrite" or not details)
        if details and options["set_organized"] and movie["files"]:
            self.db.update_movie(movie_id, {"organized": True})
        return status, cover_added

    def _save_identified(self, movie: dict[str, Any], details: dict[str, Any], options: dict[str, Any]) -> None:
        data = identify.changes(self.db, movie, details, options)
        try:
            self.db.update_movie(movie["id"], data)
        except DuplicateMovieError as exc:
            log("WARN", "identify", f"Title and year of '{movie['title']}' were not changed: {exc}")
            self.db.update_movie(movie["id"], {k: v for k, v in data.items() if k not in ("title", "year")})
        changed = ", ".join(k for k in data if k not in ("scraper_id", "scraper_source", "replace_urls"))
        log("INFO", "identify", f"Identified '{movie['title']}' as '{details['title']}' on {details.get('scraper_source')}. Changed: {changed or 'nothing'}")

    def _add_back(self, movie_id: int) -> None:
        url = self.db.cover_url(movie_id)
        try:
            save_back_cover(self.db, movie_id, url)
            self.db.set_match(movie_id, back_checked_url=url)
        except Exception as exc:
            log("WARN", "cover", f"Could not look for the back cover: {exc}")

    def fill(self, movie_id: int, details: dict[str, Any]) -> None:
        """Copy details into the fields of a movie that are still empty.

        The title keeps its words, but the volume number is written as on the site ("Title 2" or "Title #2").
        """
        movie = self.db.get_movie(movie_id)
        if not movie:
            return
        data: dict[str, Any] = {k: details[k] for k in FILL_FIELDS if details.get(k) and not movie[k]}
        if details.get("tags"):
            data["tags"] = normalize_tags([*movie["tags"], *details["tags"]])
        if details.get("performers") and not movie["performers"]:
            data["performers"] = details["performers"]
        if not movie["scraper_source"]:
            data["scraper_source"] = details.get("scraper_source") or ""
            data["scraper_id"] = details.get("scraper_id") or ""
        else:
            url = _build_source_url(details.get("scraper_source") or "", details.get("scraper_id") or "")
            if url:
                data["urls"] = [{"label": details.get("scraper_source") or "", "url": url}]
        names: dict[str, Any] = {}
        title = str(details.get("title") or "").strip()
        if title and title != movie["title"] and not movie["scraper_source"]:
            if without_hash(title) == without_hash(movie["title"]) or (
                # The title of a missing volume was only a guess, there is no file with that name
                not movie["files"] and parse_title(title) == parse_title(movie["title"])
            ):
                names["title"] = title
        if details.get("year") and not movie["year"]:
            names["year"] = details["year"]
        if names:
            try:
                self.db.update_movie(movie_id, {**data, **names})
                return
            except DuplicateMovieError:
                pass  # the same movie exists with this title and year: keep the entry as it is
        self.db.update_movie(movie_id, data)

    # ---------- Covers ----------
    def _cover_score(self, movie: dict[str, Any], item: dict[str, Any]) -> int:
        """Covers list a re-release year or none, so a numbered title counts more than the year."""
        ranked = rank(movie["title"], movie["year"], [item])
        score = ranked[0]["score"] if ranked else 0
        ours, theirs = parse_title(movie["title"]), parse_title(item["title"])
        if ours == theirs and (ours.number or 0) >= 2:
            score = max(score, 86)
        return score

    def _picture(self, cover: dict[str, Any]) -> int | None:
        """The fingerprint of a cover found on a site."""
        self._image_pace.wait(self._stop)
        try:
            return picture_hash(fetch_image(cover["thumbnail_url"])[0])
        except Exception as exc:
            log("WARN", "cover", f"Could not compare a cover from {cover['source']}: {exc}")
            return None

    def _front_cover(self, movie: dict[str, Any], cover: dict[str, Any]) -> tuple[int, str, bytes, str] | None:
        """Download a cover as (width, url, data, extension). None for a scene still or a placeholder."""
        try:
            data, ext, width, height = fetch_image(cover["image_url"])
        except Exception as exc:
            log("WARN", "cover", f"Could not download a cover for '{movie['title']}' from {cover['source']}: {exc}")
            return None
        return (width, cover["image_url"], data, ext) if width < height and width >= MIN_COVER_WIDTH else None

    def _pick_cover(
        self, movie: dict[str, Any], scored: list[dict[str, Any]], known: list[int], unsure: list[tuple[dict[str, Any], int]]
    ) -> dict[str, Any] | None:
        """The cover of this movie among those of one site, best title first, or None if it is not certain.

        Titles alone are often not enough: the first volume is listed without its number, and a year is rarely given.
        A cover is certain too when it shows a known picture, or the one that another site has for the same title.
        Covers that are not certain are added to unsure, for the sites that follow.
        """
        if not scored:
            return None
        ours = parse_title(movie["title"])
        top = [c for c in scored if c["score"] == scored[0]["score"]][:4]
        # Several scans of the same numbered movie are fine, the first one is used
        sure = scored[0] if ours.number else confident(scored)
        sure = sure if sure and sure["score"] >= ACCEPT_SCORE else None
        if sure and (len(top) == 1 or not known):
            return sure
        for c in top if sure else scored[:3]:
            if self._stop.is_set():
                return None
            picture = self._picture(c)
            if picture is None:
                continue
            if any(same_picture(picture, other) for other in known):
                return c
            same_title = c["score"] >= SAME_TITLE_SCORE and len(ours.words) > 1
            for other, seen in unsure:  # the site of the other one is preferred
                if same_title and other["score"] >= SAME_TITLE_SCORE and other["site"] != c["site"] and same_picture(picture, seen):
                    return other
            if not sure:
                unsure.append((c, picture))
        return sure

    def _find_cover(
        self, movie: dict[str, Any], posters: list[dict[str, Any]]
    ) -> tuple[bool, list[dict[str, Any]], bool]:
        """Returns (saved, covers to choose from, whether every source answered)."""
        complete = True
        candidates: list[dict[str, Any]] = []
        best: tuple[int, str, bytes, str] | None = None  # (width, url, data, extension)
        current = picture_hash(self.db.cover_file(movie["id"]) or b"")
        known = [current] if current is not None else []
        unsure: list[tuple[dict[str, Any], int]] = []
        for source in self.cover_order():
            if self._stop.is_set():
                complete = False
                break
            try:
                found = posters if source == "TPDB" else self._search_covers(source, movie)
            except Exception as exc:
                complete = False
                log("WARN", "cover", f"{source} failed for '{movie['title']}': {exc}")
                continue
            scored = [{**c, "site": source, "score": self._cover_score(movie, c)} for c in found]
            if self._lists_series(movie, found):
                scored = [{**c, "score": max(c["score"], ACCEPT_SCORE)} if parse_title(c["title"]).number is None and c["score"] >= 60 else c for c in scored]
            # Of equal titles the shortest first: "Title 7" before "Title 7: Part 2"
            scored = sorted((c for c in scored if c["score"] >= 60), key=lambda c: (-c["score"], len(c["title"].split())))
            candidates += scored[:6]
            picked = self._pick_cover(movie, scored, known, unsure)
            cover = self._front_cover(movie, picked) if picked else None
            if not cover:
                continue
            picture = picture_hash(cover[2])
            # A preferred site may have the same cover, under a title that was not certain
            for c, seen in unsure:
                if picked is not c and same_picture(picture, seen) and (preferred := self._front_cover(movie, c)):
                    cover = preferred
                    break
            if not best or cover[0] > best[0]:
                best = cover
            if cover[0] >= SMALL_COVER_WIDTH:
                best = cover
                break  # the sites that follow are less preferred
        if best:
            width, url, data, ext = best
            path = save_cover(self.db.posters_dir, movie["id"], url, data, ext)
            self.db.update_movie(movie["id"], {"poster_url": url, "poster_path": path})
            log("INFO", "cover", f"Added a {width} px cover from {cover_site(url) or 'the match'} to '{movie['title']}'")
            return True, [], True
        if self._stop.is_set():
            return False, candidates, False
        candidates = self._distinct_covers(sorted(candidates, key=lambda c: -c["score"]))
        if self._use_only_cover(movie, candidates):
            return True, [], True
        return False, candidates, complete

    @staticmethod
    def _lists_series(movie: dict[str, Any], found: list[dict[str, Any]]) -> bool:
        """Whether a site has the series of a first volume, with the first one listed once and without its number."""
        ours = parse_title(movie["title"])
        if ours.number != 1:
            return False
        numbers = [t.number for t in (parse_title(c["title"]) for c in found) if t.words == ours.words]
        return numbers.count(None) == 1 and 1 not in numbers and any(n and n > 1 for n in numbers)

    def _distinct_covers(self, candidates: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Shops list the same disc several times. Keep each picture once, so there is a real choice."""
        by_url: dict[str, dict[str, Any]] = {}
        for c in candidates:
            by_url.setdefault(c["image_url"], c)
        candidates = list(by_url.values())
        if len(candidates) < 2:
            return candidates
        kept: list[tuple[int | None, dict[str, Any]]] = []
        for c in candidates:
            fingerprint = None
            if not self._stop.is_set():
                self._image_pace.wait(self._stop)
                try:
                    fingerprint = picture_hash(fetch_image(c["thumbnail_url"])[0])
                except Exception as exc:
                    log("WARN", "cover", f"Could not compare a cover from {c['source']}: {exc}")
            if not any(same_picture(fingerprint, other) for other, _ in kept):
                kept.append((fingerprint, c))
        return [c for _, c in kept]

    def _use_only_cover(self, movie: dict[str, Any], candidates: list[dict[str, Any]]) -> bool:
        """The first volume is often listed without its number: use that cover if there is only one."""
        ours = parse_title(movie["title"])
        same = [c for c in candidates if parse_title(c["title"]).words == ours.words]
        if ours.number != 1 or len(same) != 1:
            return False
        try:
            data, ext, width, height = fetch_image(same[0]["image_url"])
        except Exception as exc:
            log("WARN", "cover", f"Could not download a cover for '{movie['title']}': {exc}")
            return False
        if width >= height or width < MIN_COVER_WIDTH:
            return False
        path = save_cover(self.db.posters_dir, movie["id"], same[0]["image_url"], data, ext)
        self.db.update_movie(movie["id"], {"poster_url": same[0]["image_url"], "poster_path": path})
        log("INFO", "cover", f"Added the only cover found to '{movie['title']}'")
        return True

    def _recheck_reviews(self) -> int:
        """Remove repeated covers from choices saved by earlier versions. Returns the covers added."""
        added = 0
        for movie in self.db.list_review():
            covers = movie["cover_candidates"]
            if self._stop.is_set():
                break
            if not covers or movie["poster_url"] or all(c.get("compared") for c in covers):
                continue
            covers = self._distinct_covers(covers)
            if self._stop.is_set():
                break
            used = self._use_only_cover(movie, covers)
            added += used
            waiting = movie["candidates"] or not used
            self.db.set_match(
                movie["id"],
                match_status="review" if waiting else "matched",
                cover_candidates_json=json.dumps([] if used else [{**c, "compared": True} for c in covers]),
            )
        return added

    def cover_order(self) -> list[str]:
        """The cover sites that are switched on and can be reached, the preferred one first."""
        settings = self.db.get_settings()
        enabled = settings["cover_sources"]
        return [s for s in settings["cover_order"] if s in enabled and (s not in PROXY_ONLY or net.proxy_enabled())]

    # ---------- Better covers and back covers ----------
    @staticmethod
    def _rank(url: str, order: list[str]) -> int:
        """The place of a cover's site in the preferred order. 0 is the best."""
        site = cover_site(url)
        return order.index(site) if site in order else len(order)

    def _sites_to_search(self, movie: dict[str, Any], order: list[str]) -> list[str]:
        """The sites that may have a better front than the current one, or the back if it is missing."""
        sites = order
        if movie["back_path"]:
            if movie["organized"] or not movie["poster_url"]:
                return []  # nothing to replace: the movie is finished, or the cover was uploaded
            if movie["poster_width"] >= SMALL_COVER_WIDTH:
                sites = order[: self._rank(movie["poster_url"], order)]
        done = (movie["improve_sources"] or "").split("|")
        return [s for s in sites if s in COVER_SOURCES and s not in done]

    def improve_cover(
        self, movie_id: int, skip: set[str] | None = None, sources: list[str] | None = None, keep_front: bool = False
    ) -> tuple[bool, bool]:
        """Look for the same front cover on a preferred site, and for its back, on several sites at once.

        Only the same picture is accepted, so a cover is never replaced by the one of another movie or edition.
        Returns (front cover replaced, back cover saved). Sites that fail are added to skip.
        With keep_front only the back is looked for, if it is missing.
        """
        movie = self.db.get_movie(movie_id)
        front = self.db.cover_file(movie_id)
        current = picture_hash(front) if front else None
        if not movie or current is None:
            return False, False
        order = self.cover_order()
        url, old_back = self.db.cover_url(movie_id), self.db.back_file_name(movie_id)
        has_back = bool(old_back) or self.db.has_manual_back(movie_id)
        if keep_front and has_back:
            return False, False
        wanted = self._sites_to_search({**movie, "poster_url": url, "back_path": has_back}, order)
        sources = [s for s in wanted if (sources is None or s in sources) and s not in (skip or ())]
        if not sources:
            return False, False

        def _same_cover(source: str) -> tuple[int, str, bytes, str] | None:
            found = [{**c, "score": self._cover_score(movie, c)} for c in self._search_covers(source, movie)]
            found = sorted((c for c in found if c["score"] >= 60), key=lambda c: -c["score"])[:3]
            for c in found:
                if self._stop.is_set():
                    break
                if same_picture(current, picture_hash(fetch_image(c["thumbnail_url"])[0])):
                    data, ext, width, _ = fetch_image(c["image_url"])
                    if same_picture(current, picture_hash(data)):
                        return width, c["image_url"], data, ext
            return None

        width = movie["poster_width"]
        covers: list[tuple[int, str, bytes, str]] = []
        searched = set()
        with ThreadPoolExecutor(max_workers=len(sources)) as pool:
            jobs = {source: pool.submit(_same_cover, source) for source in sources}
        for source, job in jobs.items():
            try:
                cover = job.result()
                searched.add(source)
                if cover:
                    covers.append(cover)
            except Exception as exc:
                log("WARN", "cover", f"{source} failed for '{movie['title']}': {exc}")
                if skip is not None:
                    skip.add(source)
        if self._stop.is_set():
            return False, False
        covers.sort(key=lambda c: (c[0] < SMALL_COVER_WIDTH, self._rank(c[1], order)))
        best = covers[0] if covers and url and not movie["organized"] and not keep_front else None
        if best:
            preferred = best[0] >= SMALL_COVER_WIDTH and self._rank(best[1], order) < self._rank(url, order)
            if not preferred and not (width < SMALL_COVER_WIDTH and best[0] > width):
                best = None
        if best:
            back = {"back_url": movie["back_url"], "back_path": old_back}
            path = save_cover(self.db.posters_dir, movie_id, best[1], best[2], best[3])
            self.db.update_movie(movie_id, {"poster_url": best[1], "poster_path": path})
            self.db.set_match(movie_id, **back)
            log("INFO", "cover", f"Replaced the cover of '{movie['title']}' with the one from {cover_site(best[1])}")
        back_saved = False
        # A new front brings its own back. The old back stays if the site has none
        for _, front_url, _, _ in covers[:1] if best and old_back else covers if not old_back else []:
            try:
                back_saved = save_back_cover(self.db, movie_id, front_url)
            except Exception as exc:
                log("WARN", "cover", f"Could not save the back cover of '{movie['title']}': {exc}")
            if back_saved:
                break
        if not keep_front:  # otherwise a better front on these sites was not considered
            done = set((movie["improve_sources"] or "").split("|")) | searched
            self.db.set_match(movie_id, improve_sources="|".join(sorted(done - {""})))
        return bool(best), back_saved

    def _improve_all(self, tid: int, summary: str) -> str:
        """Returns the text to add to the summary."""
        better = backs = 0

        def waiting() -> bool:
            with self._cond:  # new movies are more important, the next run continues from here
                return self._stop.is_set() or any(job[1] is None for job in self._jobs)

        def _back(movie: dict[str, Any]) -> bool:
            saved = False
            if back_cover_url(movie["poster_url"]):
                self._image_pace.wait(self._stop)
                try:
                    saved = save_back_cover(self.db, movie["id"], movie["poster_url"])
                except Exception as exc:
                    log("WARN", "cover", f"Could not look for the back cover of '{movie['title']}': {exc}")
                    return False  # tried again on the next run
            self.db.set_match(movie["id"], back_checked_url=movie["poster_url"])
            return saved

        movies = self.db.movies_without_back()
        for i, job in enumerate(self._in_parallel(movies, _back, tid, waiting)):
            backs += job.result()
            update_task(tid, done=i + 1, total=len(movies), detail=f"{summary}. Back covers: {backs} added")

        order = self.cover_order()
        sources = [s for s in order if s in COVER_SOURCES]
        movies = [m for m in self.db.covers_to_improve() if self._sites_to_search(m, order)]
        movies.sort(key=lambda m: (m["poster_width"] >= SMALL_COVER_WIDTH, -self._rank(m["poster_url"], order)))
        failing = dict.fromkeys(sources, 0)

        def _improve(movie: dict[str, Any]) -> tuple[tuple[bool, bool], list[str], set[str]]:
            active = [s for s in self._sites_to_search(movie, order) if failing[s] < MAX_MOVIE_FAILURES]
            failed: set[str] = set()
            return self.improve_cover(movie["id"], failed, active), active, failed

        enough = lambda: waiting() or all(count >= MAX_MOVIE_FAILURES for count in failing.values())
        started = time.monotonic()
        update_task(tid, done=0, total=len(movies), detail=f"Looking for better and back covers. {summary}")
        for i, job in enumerate(self._in_parallel(movies, _improve, tid, enough), 1):
            res, active, failed = job.result()
            better += res[0]
            backs += res[1]
            for s in active:
                if failing[s] < MAX_MOVIE_FAILURES:  # given up for this run
                    failing[s] = failing[s] + 1 if s in failed else 0
            left = f", {_duration((time.monotonic() - started) / i * (len(movies) - i))} left" if 5 <= i < len(movies) else ""
            update_task(
                tid, done=i, total=len(movies),
                detail=f"Looking for better and back covers{left}. {better} better, {backs} backs so far. {summary}",
            )
        return f", {better} better covers, {backs} back covers" if better or backs else ""

    def _search_covers(self, source: str, movie: dict[str, Any]) -> list[dict[str, Any]]:
        queries = search_queries(movie["title"])
        if parse_title(movie["title"]).number == 1 and len(queries) > 1:
            queries = [queries[0], queries[-1]]  # the first volume is often listed without its number
        else:
            queries = queries[:1]
        found: list[dict[str, Any]] = []
        for query in queries:
            if self._stop.is_set():
                break
            found += COVER_SOURCES[source](query)
            if any(self._cover_score(movie, c) >= 85 for c in found):
                break
        return found

    # ---------- Routine work ----------
    def _maintain(self, tid: int, summary: str) -> None:
        update_task(tid, detail=f"{summary}. Saving linked images")
        saved = 0
        for movie in self.db.remote_covers():
            if self._stop.is_set():
                return
            try:
                saved += cache_cover(self.db, movie)
            except Exception as exc:
                log("WARN", "cover", f"Could not save the cover of '{movie['title']}': {exc}")
        renamed = self.db.unify_series_titles()
        if renamed:
            log("INFO", "auto-scrape", f"Wrote {renamed} title(s) like the rest of their series")
        photos = self.db.cache_performer_photos()
        tags = self.db.merge_synonym_tags()
        if saved or photos or tags:
            log("INFO", "auto-scrape", f"Saved {saved} cover(s) and {photos} performer photo(s), unified tags on {tags} movie(s)")

        self._check_equal_names(tid, summary)
        performers = self.db.performers_to_scrape(self._retry_before())
        for i, perf in enumerate(performers):
            if self._stop.is_set():
                return
            self._run_requested(tid)
            update_task(tid, detail=f"{summary}. Performer details {i + 1}/{len(performers)}")
            self._source_pace.wait(self._stop)
            self._complete_performer(perf)

    def _iafd_details(self, url: str, name: str) -> dict[str, Any]:
        scraper = iafd_scraper(self.db)
        self._source_pace.wait(self._stop)
        details, err = fetch_performer_preview(self.db, scraper["id"], url, name) if scraper else (None, "IAFD is switched off")
        if not details or not details.get("name"):
            raise RuntimeError(err or "IAFD did not answer")
        return {**details, "scraper_id": url}

    def _check_equal_names(self, tid: int, summary: str) -> None:
        """Separate the performers that earlier versions joined because they have the same name."""
        todo = list(self.db.get_settings()["performers_to_check"])
        if not todo or not iafd_scraper(self.db):
            return
        casts: dict[str, list[dict[str, Any]]] = {}
        total, separated, failed = len(todo), 0, 0
        for i, perf_id in enumerate(list(todo)):
            if self._stop.is_set() or failed >= MAX_FAILURES:
                break
            update_task(tid, detail=f"{summary}. Checking performers with common names {i + 1}/{total}")
            try:
                separated += self._check_identity(perf_id, casts)
                failed = 0
            except Exception as exc:
                if self._stop.is_set():
                    break
                failed += 1
                log("WARN", "performer", f"Could not check performer #{perf_id}: {exc}")
                todo.append(perf_id)  # tried again on the next run, after the others
            todo.remove(perf_id)
            self.db.set_setting("performers_to_check", todo)
        if separated:
            log("INFO", "performer", f"Corrected {separated} performer(s) that were mixed up with others of the same name")

    def _check_identity(self, perf_id: int, casts: dict[str, list[dict[str, Any]]]) -> bool:
        """Returns whether the performer had to be corrected."""
        perf = self.db.performer_record(perf_id)
        if not perf or not perf["pages"]:
            return False
        if len(perf["pages"]) == 1:
            [(key, url)] = perf["pages"].items()
            try:
                details = self._iafd_details(url, perf["name"])
            except RuntimeError as exc:
                if PAGE_GONE in str(exc):
                    return False
                raise
            born, known = perf["born"][:4], str(details.get("born") or "")[:4]
            if born == known and (born or not perf["image_url"] or "iafd.com" in perf["image_url"]):
                return False
            # Birth date or photo came from someone with the same name on another site
            self.db.separate_performers(perf_id, {key: details}, {})
            return True

        movies: dict[int, list[dict[str, Any]]] = {}
        for movie in self.db.get_performer(perf_id)["movies"]:
            link = next((u["url"] for u in movie["urls"] if "iafd.com/title.rme/" in u["url"].lower()), "")
            if not link:
                continue  # nothing says who it is: stays with the most frequent one
            if link not in casts:
                self._source_pace.wait(self._stop)
                if self._stop.is_set():
                    raise RuntimeError("stopped")
                casts[link] = self._iafd_cast(link)
            members = [{**c, "key": person_key(c.get("scraper_id") or "")} for c in casts[link]]
            members = [c for c in members if c["key"] in perf["pages"]]
            if members:
                movies[movie["id"]] = members
        count = Counter(c["key"] for members in movies.values() for c in members)
        if not count:
            return False
        people = {key: self._iafd_details(perf["pages"][key], perf["name"]) for key, _ in count.most_common()}
        self.db.separate_performers(perf_id, people, movies)
        return True

    def _iafd_cast(self, link: str) -> list[dict[str, Any]]:
        try:
            return search_movies(self.db, link)[0].get("performers") or []
        except Exception as exc:
            if "404" in str(exc) or PAGE_GONE in str(exc):
                return []
            raise

    def _complete_performer(self, perf: dict[str, Any]) -> None:
        data: dict[str, Any] = {}
        keys = ("born", "country", "height", "gender", "image_url")
        pages = list((self.db.performer_record(perf["id"]) or {"pages": {}})["pages"].values())
        if pages and iafd_scraper(self.db):
            try:
                details = self._iafd_details(pages[0], perf["name"])
                data = {k: details[k] for k in keys if details.get(k) and not perf[k]}
            except Exception as exc:
                log("WARN", "performer", f"Could not read the page of {perf['name']}: {exc}")
        born_here = perf["born"] or data.get("born", "")
        hits = search_performers(self.db, perf["name"])
        exact = [h for h in hits if h["name"].strip().lower() == perf["name"].strip().lower()]
        for source in dict.fromkeys(h["scraper_source"] for h in exact):
            same = [h for h in exact if h["scraper_source"] == source]
            if len(same) > 1 or (pages and source == "IAFD"):
                continue  # namesakes, or read above
            born = str(same[0].get("born") or "")
            if born_here and born and born_here[:4] != born[:4]:
                continue
            if " " not in perf["name"].strip() and not (born_here and born):
                continue  # too many people are called just "Veronica"
            for key in keys:
                if same[0].get(key) and not perf[key]:
                    data.setdefault(key, same[0][key])
        if data:
            self.db.update_performer(perf["id"], data)
        self.db.mark_performer_scraped(perf["id"])


def start_scheduler(db: Database, scraper: AutoScraper) -> threading.Thread:
    """Continue unfinished scraping after a restart, and scan the library at the chosen interval."""

    def _loop() -> None:
        pause = threading.Event()
        db.measure_covers()
        pause.wait(30)
        if db.get_settings()["auto_scrape"]:
            scraper.start()
        while True:
            try:
                settings = db.get_settings()
                hours = float(settings["scan_interval_hours"] or 0)
                last = settings.get("last_scan_at")
                if not last:
                    db.set_setting("last_scan_at", utc_now())
                elif hours and datetime.now(timezone.utc) - datetime.fromisoformat(last) >= timedelta(hours=hours):
                    db.set_setting("last_scan_at", utc_now())
                    run_scan(db)
                    if settings["auto_scrape"]:
                        scraper.start()
            except Exception as exc:
                log("ERROR", "scheduler", str(exc))
            pause.wait(60)

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    return thread
