"""Scraper engine: built-in TMDB & OMDb, Stash-Box GraphQL (StashDB / TPDB), External YAML, JSON API & CLI."""

from __future__ import annotations

import json
import re
import subprocess
import time
import urllib.parse
from pathlib import Path
from typing import Any

from . import USER_AGENT, net
from .db import Database
from .logger import log
from .matching import clean_quotes, confident, other_studio, rank, score_title, search_queries
from .xpath_scraper import (
    fetch_scene_by_url_yaml,
    movie_page_patterns,
    search_performers_yaml,
    search_scenes_yaml,
)

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None


def _http_get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 15) -> Any:
    resp = net.get(url, headers={"User-Agent": USER_AGENT, **(headers or {})}, timeout=timeout)
    if not resp.ok:
        raise RuntimeError(f"HTTP Error {resp.status_code}: {resp.reason}")
    return resp.json()


def _http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, timeout: int = 15) -> Any:
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT, **(headers or {})}
    resp = net.request("POST", url, json=payload, headers=headers, timeout=timeout)
    if not resp.ok:
        raise RuntimeError(f"HTTP {resp.status_code}: {resp.text[:400]}")
    return resp.json()


def _stashbox_headers(endpoint: str, api_key: str) -> dict[str, str]:
    headers: dict[str, str] = {}
    if not api_key:
        return headers
    # StashDB uses ApiKey; some TPDB / proxy endpoints also accept Authorization: Bearer
    headers["ApiKey"] = api_key
    if "theporndb" in endpoint.lower() or "metadataapi" in endpoint.lower():
        headers["Authorization"] = f"Bearer {api_key}"
    return headers


def _scraper_allows(s: dict[str, Any], target: str) -> bool:
    scope = (s.get("scope") or "both").lower()
    return scope == "both" or scope == target


def _sanitize_query(query: str) -> str:
    """Strip special characters like #, :, !, ?, quotes, brackets before searching scrapers."""
    # Apostrophes stay: IAFD finds "Jack's POV" only when it is spelled exactly like that
    q = re.sub(r"[#:!?\"()\[\]{}*^~|\\/]+", " ", clean_quotes(query))
    q = re.sub(r"\s{2,}", " ", q).strip()
    return q or (query or "").strip()


_LINK = re.compile(r"(?:https?://)?(?:[\w-]+\.)+[a-z]{2,}/\S+", re.IGNORECASE)


def _linked_movie(db: Database, link: str) -> dict[str, Any]:
    """The movie on a page of a site that one of the YAML scrapers can read."""
    link = link if link.lower().startswith("http") else f"https://{link}"
    address = re.sub(r"^https?://(?:www\.)?", "", link, flags=re.IGNORECASE).lower()
    for s in db.list_scrapers():
        if s["type"] != "YAML" or not any(address.startswith(p) for p in movie_page_patterns(s["source"])):
            continue
        found = _yaml_exec_only(s["source"], "search", link) or _yaml_exec_only(s["source"], "movie_by_url", link)
        movie = found[0] if found else fetch_scene_by_url_yaml(s["source"], link)
        if not movie or not movie.get("title"):
            raise ValueError(f"No movie found on this {s['name']} page")
        return {**movie, "scraper_db_id": s["id"], "scraper_id": movie.get("scraper_id") or link}
    raise ValueError("This link is not supported. Paste the address of a movie page on iafd.com or adultempire.com")


def search_movies(db: Database, query: str, scraper_name: str = "ALL", year: int | None = None) -> list[dict[str, Any]]:
    """Search by title, best match first, or read the movie page behind a link."""
    if _LINK.fullmatch(query.strip()):
        return [_linked_movie(db, query.strip())]
    query = _sanitize_query(query)
    if not query:
        return []

    scrapers = [s for s in db.list_scrapers() if s["enabled"] and _scraper_allows(s, "movies")]
    if scraper_name and scraper_name.upper() != "ALL":
        target = scraper_name.lower()
        scrapers = [
            s for s in scrapers
            if str(s["id"]) == target or target in s["name"].lower() or target == s["type"].lower()
        ]

    results: list[dict[str, Any]] = []
    for s in scrapers:
        try:
            results.extend(search_one(s, query))
        except Exception as exc:
            log("WARN", "scraper", f"Search failed on {s['name']}: {exc}")
            continue
    # Sites list common titles alphabetically, so the right one can be far down

    def _score(item: dict[str, Any]) -> int:
        names = [item.get("title") or "", *(item.get("aka") or [])]
        return max(score_title(query, year, name, item.get("year")) for name in names)

    return sorted(results, key=_score, reverse=True)[:60]


def search_one(s: dict[str, Any], query: str) -> list[dict[str, Any]]:
    """Search movies with one scraper. Raises when the source cannot be reached."""
    query = _sanitize_query(query)
    batch: list[dict[str, Any]] = []
    if s["name"].startswith("TheMovieDB"):
        batch = _tmdb_search_movie(query, s["api_key"])
    elif s["name"].startswith("OMDb"):
        batch = _omdb_search_movie(query, s["api_key"])
    elif s["type"] == "Stash-Box":
        batch = _stashbox_search_movie(query, s["source"], s["api_key"], s["name"])
    elif s["type"] == "JSON API":
        batch = _json_api_search(query, s["source"], s["api_key"], s["name"])
    elif s["type"] == "YAML":
        batch = _yaml_scraper_exec(s["source"], "search", query)
    for item in batch:
        item.setdefault("scraper_db_id", s["id"])
    return batch


def find_movie(
    s: dict[str, Any], title: str, year: int | None, studio: str = ""
) -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    """Return (the one movie that surely matches, plausible movies) from one scraper.

    The studio, if known, decides between movies that fit equally well.
    """
    seen: dict[str, dict[str, Any]] = {}
    for query in search_queries(title):
        for item in rank(title, year, search_one(s, query)):
            seen.setdefault(str(item.get("scraper_id")), item)
        ranked = sorted(seen.values(), key=lambda i: -i["score"])
        best = confident(ranked)
        if not best and studio:
            best = confident([i for i in ranked if i.get("studio") and not other_studio(i["studio"], studio)])
        if best:
            return best, ranked
    return None, sorted(seen.values(), key=lambda i: -i["score"])


def search_performers(db: Database, query: str, scraper_name: str = "ALL") -> list[dict[str, Any]]:
    query = _sanitize_query(query)
    if not query:
        return []
    scrapers = [s for s in db.list_scrapers() if s["enabled"] and _scraper_allows(s, "performers")]
    if scraper_name and scraper_name.upper() != "ALL":
        target = scraper_name.lower()
        scrapers = [s for s in scrapers if str(s["id"]) == target or target in s["name"].lower() or target == s["type"].lower()]

    results: list[dict[str, Any]] = []
    for s in scrapers:
        try:
            if s["name"].startswith("TheMovieDB") and s["api_key"]:
                data = _http_get_json(
                    f"https://api.themoviedb.org/3/search/person?api_key={urllib.parse.quote(s['api_key'])}&query={urllib.parse.quote(query)}"
                )
                for r in (data.get("results") or [])[:10]:
                    results.append(
                        {
                            "name": r.get("name", ""),
                            "country": "",
                            "born": "",
                            "image_url": f"https://image.tmdb.org/t/p/w300{r['profile_path']}" if r.get("profile_path") else "",
                            "scraper_db_id": s["id"],
                            "scraper_source": "TMDB",
                            "scraper_id": str(r.get("id", "")),
                        }
                    )
            elif s["type"] == "Stash-Box":
                gql = """
                query SearchPerf($term: String!, $limit: Int!) {
                  searchPerformer(term: $term, limit: $limit) {
                    id name birth_date country height gender aliases images { url }
                  }
                }
                """
                data = _stashbox_query(s["source"], s["api_key"], gql, {"term": query, "limit": 10})
                for p in (data.get("searchPerformer") or []):
                    results.append(
                        {
                            "name": p.get("name") or "",
                            "country": p.get("country") or "",
                            "born": p.get("birth_date") or "",
                            "height": f"{p['height']} cm" if p.get("height") else "",
                            "gender": p.get("gender") or "",
                            "aliases": ", ".join(p["aliases"][:4]) if isinstance(p.get("aliases"), list) else str(p.get("aliases") or ""),
                            "image_url": (p.get("images") or [{}])[0].get("url", ""),
                            "scraper_db_id": s["id"],
                            "scraper_source": s["name"],
                            "scraper_id": str(p.get("id", "")),
                        }
                    )
            elif s["type"] == "YAML":
                for p in search_performers_yaml(s["source"], query):
                    p["scraper_db_id"] = s["id"]
                    results.append(p)
        except Exception as exc:
            log("WARN", "scraper", f"Performer search failed on {s['name']}: {exc}")
            continue
    return results[:25]


def fetch_movie_preview(
    db: Database,
    scraper_db_id: int | None,
    external_id: str,
    title: str,
    year: int | None = None,
    skip_performers: list[str] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Fetch full movie details for user preview before saving.

    skip_performers lists performer pages that need not be read again.
    """
    s = db.get_scraper(int(scraper_db_id)) if scraper_db_id else None
    if not s:
        return fetch_movie_details(db, title, year)
    try:
        if s["name"].startswith("TheMovieDB") and s["api_key"] and external_id.isdigit():
            return _tmdb_fetch_movie_by_id(int(external_id), s["api_key"], title, year), ""
        if s["name"].startswith("OMDb") and s["api_key"]:
            return _omdb_fetch_movie(title, year, s["api_key"]), ""
        if s["type"] == "Stash-Box" and external_id:
            return _stashbox_fetch_scene_by_id(external_id, title, s["source"], s["api_key"], s["name"]), ""
        if s["type"] == "JSON API":
            return _json_api_fetch_movie(title, year, s["source"], s["api_key"], s["name"]), ""
        if s["type"] == "YAML" and external_id.startswith("http"):
            # Try exec-based YAML plugin first (e.g. bundled IAFD), then XPath scraper
            exec_items = _yaml_exec_only(s["source"], "movie_by_url", external_id, skip_performers)
            if exec_items:
                return exec_items[0], ""
            return fetch_scene_by_url_yaml(s["source"], external_id, title), ""
        return fetch_movie_details(db, title, year, s["id"])
    except Exception as exc:
        log("ERROR", "scraper", f"Preview failed on {s['name']} ({external_id}): {exc}")
        return None, str(exc)


def iafd_scraper(db: Database) -> dict[str, Any] | None:
    return next((s for s in db.list_scrapers() if s["enabled"] and s["type"] == "YAML" and s["name"] == "IAFD"), None)


def fetch_performer_preview(
    db: Database,
    scraper_db_id: int | None,
    external_id: str,
    name: str,
) -> tuple[dict[str, Any] | None, str]:
    s = db.get_scraper(int(scraper_db_id)) if scraper_db_id else None
    if not s:
        return fetch_performer_details(db, name)
    try:
        if s["name"].startswith("TheMovieDB") and s["api_key"]:
            pid = external_id.replace("person/", "").strip()
            if pid.isdigit():
                detail = _http_get_json(f"https://api.themoviedb.org/3/person/{pid}?api_key={urllib.parse.quote(s['api_key'])}")
                imgs_data = _http_get_json(f"https://api.themoviedb.org/3/person/{pid}/images?api_key={urllib.parse.quote(s['api_key'])}")
                img_urls = [
                    f"https://image.tmdb.org/t/p/w500{p['file_path']}"
                    for p in (imgs_data.get("profiles") or [])[:12]
                    if p.get("file_path")
                ]
                main_img = f"https://image.tmdb.org/t/p/w500{detail['profile_path']}" if detail.get("profile_path") else (img_urls[0] if img_urls else "")
                if main_img and main_img not in img_urls:
                    img_urls.insert(0, main_img)
                gender_map = {1: "Female", 2: "Male", 3: "Non-binary"}
                return {
                    "name": detail.get("name") or name,
                    "born": detail.get("birthday") or "",
                    "country": detail.get("place_of_birth") or "",
                    "gender": gender_map.get(detail.get("gender"), ""),
                    "aliases": ", ".join((detail.get("also_known_as") or [])[:4]),
                    "bio": detail.get("biography") or "",
                    "image_url": main_img,
                    "image_urls": img_urls,
                    "scraper_source": "TMDB",
                    "scraper_id": f"person/{pid}",
                }, ""
        if s["type"] == "Stash-Box":
            if external_id:
                res = _stashbox_fetch_performer_by_id(external_id, name, s["source"], s["api_key"], s["name"])
                if res:
                    return res, ""
            return _stashbox_fetch_performer(name, s["source"], s["api_key"], s["name"]), ""
        if s["type"] == "YAML" and external_id.startswith("http"):
            exec_items = _yaml_exec_only(s["source"], "performer_by_url", external_id)
            if exec_items:
                return exec_items[0], ""
        return fetch_performer_details(db, name, s["id"])
    except Exception as exc:
        log("ERROR", "scraper", f"Performer preview failed on {s['name']}: {exc}")
        return None, str(exc)


def fetch_movie_details(
    db: Database,
    title: str,
    year: int | None = None,
    scraper_id: int | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Return (movie_data, last_error)."""
    scrapers = [s for s in db.list_scrapers() if s["enabled"] and _scraper_allows(s, "movies")]
    if scraper_id is not None:
        one = db.get_scraper(scraper_id)
        scrapers = [one] if one else []

    last_error = ""
    for s in scrapers:
        try:
            if s["type"] == "External CLI":
                res = _cli_scraper_exec(s["source"], "movie", title, year)
                if res:
                    return res, ""
                continue
            best, _ = find_movie(s, title, year)
            if best:
                res, last_error = fetch_movie_preview(db, s["id"], str(best["scraper_id"]), best["title"], best.get("year"))
                if res:
                    return res, ""
        except Exception as exc:
            last_error = f"{s['name']}: {exc}"
            continue
    return None, last_error


def fetch_performer_details(
    db: Database,
    name: str,
    scraper_id: int | None = None,
) -> tuple[dict[str, Any] | None, str]:
    scrapers = [s for s in db.list_scrapers() if s["enabled"] and _scraper_allows(s, "performers")]
    if scraper_id is not None:
        one = db.get_scraper(scraper_id)
        scrapers = [one] if one else []

    last_error = ""
    for s in scrapers:
        try:
            if s["name"].startswith("TheMovieDB") and s["api_key"]:
                res = _tmdb_fetch_person(name, s["api_key"])
                if res:
                    return res, ""
            elif s["type"] == "Stash-Box":
                res = _stashbox_fetch_performer(name, s["source"], s["api_key"], s["name"])
                if res:
                    return res, ""
            elif s["type"] == "YAML":
                items = _yaml_scraper_exec(s["source"], "performer", name)
                if items:
                    return items[0], ""
            elif s["type"] == "External CLI":
                res = _cli_scraper_exec(s["source"], "performer", name, None)
                if res:
                    return res, ""
        except Exception as exc:
            last_error = f"{s['name']}: {exc}"
            continue
    return None, last_error


def test_scraper(db: Database, scraper_id: int, query: str = "Heat") -> dict[str, Any]:
    s = db.get_scraper(scraper_id)
    if not s:
        return {"ok": False, "error": "Scraper not found"}
    t0 = time.monotonic()
    try:
        if s["name"].startswith("TheMovieDB"):
            if not s["api_key"]:
                return {"ok": False, "error": "Missing TMDB API key."}
            items = _tmdb_search_movie(query, s["api_key"])
        elif s["name"].startswith("OMDb"):
            if not s["api_key"]:
                return {"ok": False, "error": "Missing OMDb API key."}
            items = _omdb_search_movie(query, s["api_key"])
        elif s["type"] == "Stash-Box":
            items = _stashbox_search_movie(query, s["source"], s["api_key"], s["name"])
        elif s["type"] == "YAML":
            p = Path(s["source"])
            if not p.exists():
                return {"ok": False, "error": f"YAML scraper file not found at {s['source']}"}
            items = _yaml_scraper_exec(s["source"], "search", query)
            if not items:
                return {"ok": False, "elapsed_ms": int((time.monotonic() - t0) * 1000), "error": f'YAML scraper "{p.name}" returned 0 results for "{query}".'}
        elif s["type"] == "JSON API":
            items = _json_api_search(query, s["source"], s["api_key"], s["name"])
        else:
            p = Path(s["source"])
            if not p.exists():
                return {"ok": False, "error": f"External CLI script not found: {s['source']}"}
            return {
                "ok": True,
                "elapsed_ms": int((time.monotonic() - t0) * 1000),
                "match": f"Executable found: {p.name}",
                "details": "Ready to run on scrape requests",
            }

        ms = int((time.monotonic() - t0) * 1000)
        if not items:
            return {"ok": False, "elapsed_ms": ms, "error": f'Connected, but 0 results returned for "{query}"'}
        top = items[0]
        return {
            "ok": True,
            "elapsed_ms": ms,
            "match": f'Matched: "{top["title"]}" ({top.get("year") or "?"}) — id: {top.get("scraper_id", "")}',
            "details": f'Source: {top.get("scraper_source", s["name"])} · Studio: {top.get("studio") or "—"} · Poster: {"OK" if top.get("poster_url") else "none"} · ({len(items)} results)',
        }
    except Exception as exc:
        return {"ok": False, "elapsed_ms": int((time.monotonic() - t0) * 1000), "error": str(exc)}


# ---------- TMDB ----------
def _tmdb_search_movie(query: str, api_key: str) -> list[dict[str, Any]]:
    if not api_key:
        return []
    url = f"https://api.themoviedb.org/3/search/movie?api_key={urllib.parse.quote(api_key)}&query={urllib.parse.quote(query)}"
    data = _http_get_json(url)
    out = []
    for r in (data.get("results") or [])[:10]:
        yr = r.get("release_date", "")[:4]
        out.append(
            {
                "title": r.get("title", ""),
                "year": int(yr) if yr.isdigit() else None,
                "studio": "",
                "director": "",
                "poster_url": f"https://image.tmdb.org/t/p/w500{r['poster_path']}" if r.get("poster_path") else "",
                "scraper_source": "TMDB",
                "scraper_id": str(r.get("id", "")),
            }
        )
    return out



def _tmdb_fetch_movie_by_id(mid: int, api_key: str, fallback_title: str = "", fallback_year: int | None = None) -> dict[str, Any]:
    detail = _http_get_json(
        f"https://api.themoviedb.org/3/movie/{mid}?api_key={urllib.parse.quote(api_key)}&append_to_response=credits"
    )
    crew = (detail.get("credits") or {}).get("crew") or []
    directors = [c["name"] for c in crew if c.get("job") == "Director"]
    cast = (detail.get("credits") or {}).get("cast") or []
    companies = detail.get("production_companies") or []
    yr = (detail.get("release_date") or "")[:4]
    return {
        "title": detail.get("title") or fallback_title,
        "year": int(yr) if yr.isdigit() else fallback_year,
        "studio": companies[0]["name"] if companies else "",
        "director": ", ".join(directors[:2]),
        "runtime": int(detail.get("runtime") or 0),
        "rating": round((detail.get("vote_average") or 0.0) / 2.0, 1),
        "summary": detail.get("overview") or "",
        "poster_url": f"https://image.tmdb.org/t/p/w500{detail['poster_path']}" if detail.get("poster_path") else "",
        "tags": [g["name"] for g in (detail.get("genres") or [])],
        "scraper_source": "TMDB",
        "scraper_id": str(mid),
        "performers": [
            {
                "name": c.get("name", ""),
                "role": c.get("character", ""),
                "image_url": f"https://image.tmdb.org/t/p/w300{c['profile_path']}" if c.get("profile_path") else "",
                "scraper_source": "TMDB",
                "scraper_id": f"person/{c.get('id', '')}",
            }
            for c in cast[:12]
        ],
    }


def _tmdb_fetch_person(name: str, api_key: str) -> dict[str, Any] | None:
    data = _http_get_json(
        f"https://api.themoviedb.org/3/search/person?api_key={urllib.parse.quote(api_key)}&query={urllib.parse.quote(name)}"
    )
    results = data.get("results") or []
    if not results:
        return None
    pid = results[0]["id"]
    detail = _http_get_json(f"https://api.themoviedb.org/3/person/{pid}?api_key={urllib.parse.quote(api_key)}")
    gender_map = {1: "Female", 2: "Male", 3: "Non-binary"}
    return {
        "name": detail.get("name") or name,
        "born": detail.get("birthday") or "",
        "country": detail.get("place_of_birth") or "",
        "gender": gender_map.get(detail.get("gender"), ""),
        "aliases": ", ".join((detail.get("also_known_as") or [])[:4]),
        "bio": detail.get("biography") or "",
        "image_url": f"https://image.tmdb.org/t/p/w500{detail['profile_path']}" if detail.get("profile_path") else "",
        "scraper_source": "TMDB",
        "scraper_id": f"person/{pid}",
    }


# ---------- OMDb ----------
def _omdb_search_movie(query: str, api_key: str) -> list[dict[str, Any]]:
    if not api_key:
        return []
    url = f"https://www.omdbapi.com/?apikey={urllib.parse.quote(api_key)}&type=movie&s={urllib.parse.quote(query)}"
    data = _http_get_json(url)
    out = []
    for r in (data.get("Search") or [])[:10]:
        yr = str(r.get("Year", ""))[:4]
        poster = r.get("Poster", "")
        out.append(
            {
                "title": r.get("Title", ""),
                "year": int(yr) if yr.isdigit() else None,
                "studio": "",
                "director": "",
                "poster_url": poster if poster and poster != "N/A" else "",
                "scraper_source": "OMDb",
                "scraper_id": r.get("imdbID", ""),
            }
        )
    return out


def _omdb_fetch_movie(title: str, year: int | None, api_key: str) -> dict[str, Any] | None:
    params = {"apikey": api_key, "t": title, "plot": "full"}
    if year:
        params["y"] = str(year)
    data = _http_get_json("https://www.omdbapi.com/?" + urllib.parse.urlencode(params))
    if data.get("Response") != "True":
        return None
    runtime_str = str(data.get("Runtime", "")).split(" ")[0]
    rating_str = data.get("imdbRating", "0")
    try:
        rating = round(float(rating_str) / 2.0, 1)
    except ValueError:
        rating = 0.0
    yr = str(data.get("Year", ""))[:4]
    poster = data.get("Poster", "")
    return {
        "title": data.get("Title") or title,
        "year": int(yr) if yr.isdigit() else year,
        "studio": data.get("Production", "") if data.get("Production") != "N/A" else "",
        "director": data.get("Director", "") if data.get("Director") != "N/A" else "",
        "runtime": int(runtime_str) if runtime_str.isdigit() else 0,
        "rating": rating,
        "summary": data.get("Plot", "") if data.get("Plot") != "N/A" else "",
        "poster_url": poster if poster and poster != "N/A" else "",
        "tags": [g.strip() for g in str(data.get("Genre", "")).split(",") if g.strip() and g.strip() != "N/A"],
        "scraper_source": "OMDb",
        "scraper_id": data.get("imdbID", ""),
        "performers": [
            {"name": a.strip(), "role": "", "scraper_source": "OMDb"}
            for a in str(data.get("Actors", "")).split(",")
            if a.strip() and a.strip() != "N/A"
        ],
    }


# ---------- Stash-Box GraphQL (StashDB / ThePornDB / compatible) ----------
def _stashbox_query(endpoint: str, api_key: str, query: str, variables: dict[str, Any]) -> dict[str, Any]:
    headers = _stashbox_headers(endpoint, api_key)
    data = _http_post_json(endpoint, {"query": query, "variables": variables}, headers=headers)
    if data.get("errors"):
        msg = "; ".join(str(e.get("message", e)) for e in data["errors"][:3])
        raise RuntimeError(f"GraphQL error: {msg}")
    return data.get("data") or {}


def _stashbox_search_movie(query: str, endpoint: str, api_key: str, source_label: str = "Stash-Box") -> list[dict[str, Any]]:
    # Note: Stash-Box schema uses `date` (not `release_date`) on Scene.
    gql = """
    query SearchScenes($term: String!, $limit: Int!) {
      searchScene(term: $term, limit: $limit) {
        id
        title
        date
        release_date
        director
        studio { name }
        images { url }
      }
    }
    """
    try:
        data = _stashbox_query(endpoint, api_key, gql, {"term": query, "limit": 12})
    except RuntimeError:
        # Fallback for strict StashDB schema without `release_date`
        gql_minimal = """
        query SearchScenes($term: String!, $limit: Int!) {
          searchScene(term: $term, limit: $limit) {
            id
            title
            date
            director
            studio { name }
            images { url }
          }
        }
        """
        data = _stashbox_query(endpoint, api_key, gql_minimal, {"term": query, "limit": 12})

    items = data.get("searchScene") or []
    out = []
    for r in items:
        raw_date = r.get("date") or r.get("release_date") or ""
        yr = str(raw_date)[:4]
        out.append(
            {
                "title": r.get("title") or "",
                "year": int(yr) if yr.isdigit() else None,
                "studio": (r.get("studio") or {}).get("name", ""),
                "director": r.get("director") or "",
                "poster_url": (r.get("images") or [{}])[0].get("url", ""),
                "scraper_source": source_label,
                "scraper_id": str(r.get("id", "")),
            }
        )
    return out



def _stashbox_fetch_scene_by_id(scene_id: str, fallback_title: str, endpoint: str, api_key: str, source_label: str) -> dict[str, Any] | None:
    gql_detail = """
    query FindScene($id: ID!) {
      findScene(id: $id) {
        id
        title
        details
        date
        duration
        director
        studio { name }
        tags { name }
        images { url }
        performers {
          as
          performer {
            id
            name
            birth_date
            images { url }
          }
        }
      }
    }
    """
    data = _stashbox_query(endpoint, api_key, gql_detail, {"id": scene_id})
    sc = data.get("findScene")
    if not sc:
        return None
    raw_date = sc.get("date") or ""
    yr = str(raw_date)[:4]
    duration_sec = int(sc.get("duration") or 0)
    runtime_min = round(duration_sec / 60) if duration_sec > 0 else 0
    return {
        "title": sc.get("title") or fallback_title,
        "year": int(yr) if yr.isdigit() else None,
        "studio": (sc.get("studio") or {}).get("name", ""),
        "director": sc.get("director") or "",
        "runtime": runtime_min,
        "rating": 0.0,
        "summary": sc.get("details") or "",
        "poster_url": (sc.get("images") or [{}])[0].get("url", ""),
        "tags": [t["name"] for t in (sc.get("tags") or []) if t.get("name")],
        "scraper_source": source_label,
        "scraper_id": str(sc.get("id", scene_id)),
        "performers": [
            {
                "name": (pa.get("performer") or {}).get("name", ""),
                "role": pa.get("as") or "",
                "born": str((pa.get("performer") or {}).get("birth_date") or ""),
                "image_url": ((pa.get("performer") or {}).get("images") or [{}])[0].get("url", ""),
                "scraper_source": source_label,
                "scraper_id": str((pa.get("performer") or {}).get("id", "")),
            }
            for pa in (sc.get("performers") or [])
            if (pa.get("performer") or {}).get("name")
        ],
    }


def _stashbox_fetch_performer_by_id(perf_id: str, fallback_name: str, endpoint: str, api_key: str, source_label: str) -> dict[str, Any] | None:
    gql = """
    query FindPerf($id: ID!) {
      findPerformer(id: $id) {
        id
        name
        birth_date
        country
        height
        gender
        aliases
        images { url }
      }
    }
    """
    data = _stashbox_query(endpoint, api_key, gql, {"id": perf_id})
    p = data.get("findPerformer")
    if not p:
        return None
    aliases = p.get("aliases")
    aliases_str = ", ".join(str(a) for a in aliases[:6]) if isinstance(aliases, list) else str(aliases or "")
    height = f"{p['height']} cm" if p.get("height") else ""
    img_urls = [im["url"] for im in (p.get("images") or []) if im.get("url")]
    return {
        "name": p.get("name") or fallback_name,
        "born": str(p.get("birth_date") or ""),
        "country": str(p.get("country") or ""),
        "height": height,
        "gender": str(p.get("gender") or ""),
        "aliases": aliases_str,
        "image_url": img_urls[0] if img_urls else "",
        "image_urls": img_urls,
        "scraper_source": source_label,
        "scraper_id": str(p.get("id", perf_id)),
    }


def _stashbox_fetch_performer(name: str, endpoint: str, api_key: str, source_label: str) -> dict[str, Any] | None:
    gql = """
    query SearchPerf($term: String!, $limit: Int!) {
      searchPerformer(term: $term, limit: $limit) {
        id
        name
        birth_date
        country
        height
        gender
        aliases
        images { url }
      }
    }
    """
    data = _stashbox_query(endpoint, api_key, gql, {"term": name, "limit": 5})
    items = data.get("searchPerformer") or []
    if not items:
        return None
    p = items[0]
    aliases = p.get("aliases")
    if isinstance(aliases, list):
        aliases_str = ", ".join(str(a) for a in aliases[:5])
    else:
        aliases_str = str(aliases or "")
    height = f"{p['height']} cm" if p.get("height") else ""
    img_urls = [im["url"] for im in (p.get("images") or []) if im.get("url")]
    return {
        "name": p.get("name") or name,
        "born": str(p.get("birth_date") or ""),
        "country": str(p.get("country") or ""),
        "height": height,
        "gender": str(p.get("gender") or ""),
        "aliases": aliases_str,
        "image_url": img_urls[0] if img_urls else "",
        "image_urls": img_urls,
        "scraper_source": source_label,
        "scraper_id": str(p.get("id", "")),
    }


# ---------- Generic HTTP JSON API (incl. ThePornDB REST /movies or /scenes) ----------
def _json_api_search(query: str, url_template: str, api_key: str, source_label: str = "JSON API") -> list[dict[str, Any]]:
    if "{query}" in url_template:
        url = url_template.replace("{query}", urllib.parse.quote(query))
    else:
        sep = "&" if "?" in url_template else "?"
        url = f"{url_template}{sep}q={urllib.parse.quote(query)}"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    data = _http_get_json(url, headers=headers)
    items = data if isinstance(data, list) else (data.get("data") or data.get("results") or [])
    out = []
    for r in items[:12]:
        raw_date = str(r.get("date") or r.get("release_date") or r.get("year") or "")
        yr = raw_date[:4]
        site = r.get("site")
        studio = r.get("studio") or (site.get("name") if isinstance(site, dict) else "") or ""
        poster = r.get("poster_url") or r.get("poster") or r.get("image") or ""
        out.append(
            {
                "title": r.get("title") or r.get("name") or "",
                "year": int(yr) if yr.isdigit() else None,
                "studio": studio,
                "director": r.get("director") or "",
                "poster_url": poster,
                "scraper_source": source_label,
                "scraper_id": str(r.get("id", "")),
            }
        )
    return out


def _json_api_fetch_movie(title: str, year: int | None, url_template: str, api_key: str, source_label: str) -> dict[str, Any] | None:
    query = f"{title} {year}" if year else title
    if "{query}" in url_template:
        url = url_template.replace("{query}", urllib.parse.quote(query))
    else:
        sep = "&" if "?" in url_template else "?"
        url = f"{url_template}{sep}q={urllib.parse.quote(query)}"
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    data = _http_get_json(url, headers=headers)
    items = data if isinstance(data, list) else (data.get("data") or data.get("results") or [])
    if not items:
        return None
    r = items[0]
    raw_date = str(r.get("date") or r.get("release_date") or r.get("year") or "")
    yr = raw_date[:4]
    site = r.get("site")
    studio = r.get("studio") or (site.get("name") if isinstance(site, dict) else "") or ""
    duration_sec = int(r.get("duration") or 0)
    runtime_min = round(duration_sec / 60) if duration_sec > 180 else duration_sec
    raw_tags = r.get("tags") or r.get("genres") or []
    tags = [t["name"] if isinstance(t, dict) else str(t) for t in raw_tags if t]
    raw_perfs = r.get("performers") or []
    performers = []
    for p in raw_perfs:
        if isinstance(p, dict):
            pname = p.get("name") or ""
            if pname:
                performers.append(
                    {
                        "name": pname,
                        "role": p.get("role") or "",
                        "image_url": p.get("image") or p.get("image_url") or "",
                        "scraper_source": source_label,
                        "scraper_id": str(p.get("id", "")),
                    }
                )
    return {
        "title": r.get("title") or title,
        "year": int(yr) if yr.isdigit() else year,
        "studio": studio,
        "director": r.get("director") or "",
        "runtime": runtime_min,
        "rating": 0.0,
        "summary": r.get("description") or r.get("details") or r.get("summary") or "",
        "poster_url": r.get("poster_url") or r.get("poster") or r.get("image") or "",
        "tags": tags,
        "scraper_source": source_label,
        "scraper_id": str(r.get("id", "")),
        "performers": performers,
    }


# ---------- Stash-compatible YAML scraper ----------
def _yaml_exec_only(
    path_str: str, mode: str, query: str, skip_performers: list[str] | None = None
) -> list[dict[str, Any]]:
    p = Path(path_str)
    if not p.exists() or yaml is None:
        return []
    spec = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    cmd = spec.get("exec")
    if isinstance(cmd, list) and cmd:
        payload = json.dumps({"mode": mode, "query": query, "skip_performers": skip_performers or []})
        proxied = next((page for page in movie_page_patterns(path_str) if net.is_proxy_only(f"https://{page}")), "")
        env = net.script_env(f"https://{proxied}" if proxied else "")
        proc = subprocess.run(cmd, input=payload, text=True, capture_output=True, timeout=60, cwd=str(p.parent), env=env)
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = json.loads(proc.stdout)
            return parsed if isinstance(parsed, list) else [parsed]
        if proc.stderr.strip():
            # The last line of a traceback says what went wrong
            raise RuntimeError(net.hide_password(proc.stderr.strip().splitlines()[-1])[:260])
    return []


def _yaml_scraper_exec(path_str: str, mode: str, query: str) -> list[dict[str, Any]]:
    p = Path(path_str)
    if not p.exists() or yaml is None:
        return []
    spec = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    # 1. Script-based YAML scraper (`exec: [...]`)
    if isinstance(spec.get("exec"), list) and spec["exec"]:
        return _yaml_exec_only(path_str, mode, query)
    # 2. Stash CommunityScrapers XPath YAML scraper (`scrapeXPath`)
    if mode in ("search", "movie"):
        hits = search_scenes_yaml(path_str, query)
        if mode == "movie" and hits and hits[0].get("scraper_id", "").startswith("http"):
            detail = fetch_scene_by_url_yaml(path_str, hits[0]["scraper_id"], hits[0]["title"])
            return [detail] if detail else hits
        return hits
    if mode == "performer":
        return search_performers_yaml(path_str, query)
    return []


def _cli_scraper_exec(script_path: str, mode: str, name: str, year: int | None) -> dict[str, Any] | None:
    p = Path(script_path)
    if not p.exists():
        return None
    payload = json.dumps({"mode": mode, "query": name, "year": year})
    proc = subprocess.run([str(p)], input=payload, text=True, capture_output=True, timeout=20, env=net.script_env())
    if proc.returncode == 0 and proc.stdout.strip():
        parsed = json.loads(proc.stdout)
        return parsed[0] if isinstance(parsed, list) and parsed else parsed
    return None
