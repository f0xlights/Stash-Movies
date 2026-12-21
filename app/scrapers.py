"""Scraper engine: built-in TMDB & OMDb, Stash-Box GraphQL, External YAML & CLI scrapers."""

from __future__ import annotations

import json
import subprocess
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from .db import Database

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None


def _http_get_json(url: str, headers: dict[str, str] | None = None, timeout: int = 12) -> Any:
    req = urllib.request.Request(url, headers={"User-Agent": "StashMoviesLite/1.0", **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def _http_post_json(url: str, payload: dict[str, Any], headers: dict[str, str] | None = None, timeout: int = 12) -> Any:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "User-Agent": "StashMoviesLite/1.0",
            **(headers or {}),
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def search_movies(db: Database, query: str, scraper_name: str = "ALL") -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []

    scrapers = [s for s in db.list_scrapers() if s["enabled"]]
    if scraper_name and scraper_name.upper() != "ALL":
        scrapers = [s for s in scrapers if scraper_name.lower() in s["name"].lower() or scraper_name.lower() == s["type"].lower()]

    results: list[dict[str, Any]] = []
    for s in scrapers:
        try:
            if s["name"].startswith("TheMovieDB"):
                results.extend(_tmdb_search_movie(query, s["api_key"]))
            elif s["name"].startswith("OMDb"):
                results.extend(_omdb_search_movie(query, s["api_key"]))
            elif s["type"] == "Stash-Box":
                results.extend(_stashbox_search_movie(query, s["source"], s["api_key"]))
            elif s["type"] == "JSON API":
                results.extend(_json_api_search(query, s["source"], s["api_key"]))
            elif s["type"] == "YAML":
                results.extend(_yaml_scraper_exec(s["source"], "search", query))
        except Exception:
            continue
    return results[:24]


def fetch_movie_details(db: Database, title: str, year: int | None = None, scraper_id: int | None = None) -> dict[str, Any] | None:
    scrapers = [s for s in db.list_scrapers() if s["enabled"]]
    if scraper_id is not None:
        one = db.get_scraper(scraper_id)
        scrapers = [one] if one else []

    for s in scrapers:
        try:
            if s["name"].startswith("TheMovieDB") and s["api_key"]:
                res = _tmdb_fetch_movie(title, year, s["api_key"])
                if res:
                    return res
            elif s["name"].startswith("OMDb") and s["api_key"]:
                res = _omdb_fetch_movie(title, year, s["api_key"])
                if res:
                    return res
            elif s["type"] == "YAML":
                items = _yaml_scraper_exec(s["source"], "movie", f"{title} {year or ''}".strip())
                if items:
                    return items[0]
            elif s["type"] == "External CLI":
                res = _cli_scraper_exec(s["source"], "movie", title, year)
                if res:
                    return res
        except Exception:
            continue
    return None


def fetch_performer_details(db: Database, name: str, scraper_id: int | None = None) -> dict[str, Any] | None:
    scrapers = [s for s in db.list_scrapers() if s["enabled"]]
    if scraper_id is not None:
        one = db.get_scraper(scraper_id)
        scrapers = [one] if one else []

    for s in scrapers:
        try:
            if s["name"].startswith("TheMovieDB") and s["api_key"]:
                res = _tmdb_fetch_person(name, s["api_key"])
                if res:
                    return res
            elif s["type"] == "YAML":
                items = _yaml_scraper_exec(s["source"], "performer", name)
                if items:
                    return items[0]
            elif s["type"] == "External CLI":
                res = _cli_scraper_exec(s["source"], "performer", name, None)
                if res:
                    return res
        except Exception:
            continue
    return None


def test_scraper(db: Database, scraper_id: int, query: str = "Heat") -> dict[str, Any]:
    s = db.get_scraper(scraper_id)
    if not s:
        return {"ok": False, "error": "Scraper not found"}
    t0 = time.monotonic()
    try:
        if s["name"].startswith("TheMovieDB"):
            if not s["api_key"]:
                return {"ok": False, "error": "Missing TMDB API key (set in scraper settings or TMDB_API_KEY env)."}
            items = _tmdb_search_movie(query, s["api_key"])
        elif s["name"].startswith("OMDb"):
            if not s["api_key"]:
                return {"ok": False, "error": "Missing OMDb API key (set in scraper settings or OMDB_API_KEY env)."}
            items = _omdb_search_movie(query, s["api_key"])
        elif s["type"] == "Stash-Box":
            items = _stashbox_search_movie(query, s["source"], s["api_key"])
        elif s["type"] == "YAML":
            p = Path(s["source"])
            if not p.exists():
                return {"ok": False, "error": f"YAML scraper file not found at {s['source']}"}
            items = _yaml_scraper_exec(s["source"], "search", query)
            if not items:
                return {"ok": True, "elapsed_ms": int((time.monotonic() - t0) * 1000), "match": f"Loaded YAML scraper: {p.name}", "details": "Valid file ready in /config/scrapers"}
        elif s["type"] == "JSON API":
            items = _json_api_search(query, s["source"], s["api_key"])
        else:
            p = Path(s["source"])
            if not p.exists():
                return {"ok": False, "error": f"External CLI script not found: {s['source']}"}
            return {"ok": True, "elapsed_ms": int((time.monotonic() - t0) * 1000), "match": f"Executable found: {p.name}", "details": "Ready to run on scrape requests"}

        ms = int((time.monotonic() - t0) * 1000)
        if not items:
            return {"ok": False, "elapsed_ms": ms, "error": f'No results returned for "{query}"'}
        top = items[0]
        return {
            "ok": True,
            "elapsed_ms": ms,
            "match": f'Matched: "{top["title"]}" ({top.get("year") or "?"}) — id: {top.get("scraper_id", "")}',
            "details": f'Source: {top.get("scraper_source", s["name"])} · Studio: {top.get("studio") or "—"} · Poster: {"OK" if top.get("poster_url") else "none"}',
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
    for r in (data.get("results") or [])[:8]:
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


def _tmdb_fetch_movie(title: str, year: int | None, api_key: str) -> dict[str, Any] | None:
    params = {"api_key": api_key, "query": title}
    if year:
        params["year"] = str(year)
    data = _http_get_json("https://api.themoviedb.org/3/search/movie?" + urllib.parse.urlencode(params))
    results = data.get("results") or []
    if not results:
        return None
    mid = results[0]["id"]
    detail = _http_get_json(
        f"https://api.themoviedb.org/3/movie/{mid}?api_key={urllib.parse.quote(api_key)}&append_to_response=credits"
    )
    crew = (detail.get("credits") or {}).get("crew") or []
    directors = [c["name"] for c in crew if c.get("job") == "Director"]
    cast = (detail.get("credits") or {}).get("cast") or []
    companies = detail.get("production_companies") or []
    yr = (detail.get("release_date") or "")[:4]
    return {
        "title": detail.get("title") or title,
        "year": int(yr) if yr.isdigit() else year,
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
    for r in (data.get("Search") or [])[:8]:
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


# ---------- Stash-Box GraphQL ----------
def _stashbox_search_movie(query: str, endpoint: str, api_key: str) -> list[dict[str, Any]]:
    headers = {"ApiKey": api_key} if api_key else {}
    gql = """
    query Search($term: String!) {
      searchScene(term: $term, limit: 8) {
        id title release_date
        studio { name }
        images { url }
      }
    }
    """
    data = _http_post_json(endpoint, {"query": gql, "variables": {"term": query}}, headers=headers)
    items = (data.get("data") or {}).get("searchScene") or []
    out = []
    for r in items:
        yr = (r.get("release_date") or "")[:4]
        out.append(
            {
                "title": r.get("title", ""),
                "year": int(yr) if yr.isdigit() else None,
                "studio": (r.get("studio") or {}).get("name", ""),
                "director": "",
                "poster_url": (r.get("images") or [{}])[0].get("url", ""),
                "scraper_source": "Stash-Box",
                "scraper_id": str(r.get("id", "")),
            }
        )
    return out


# ---------- Generic HTTP JSON API ----------
def _json_api_search(query: str, url_template: str, api_key: str) -> list[dict[str, Any]]:
    url = url_template.replace("{query}", urllib.parse.quote(query))
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    data = _http_get_json(url, headers=headers)
    items = data if isinstance(data, list) else (data.get("results") or [])
    out = []
    for r in items[:8]:
        out.append(
            {
                "title": r.get("title") or r.get("name") or "",
                "year": r.get("year"),
                "studio": r.get("studio", ""),
                "director": r.get("director", ""),
                "poster_url": r.get("poster_url") or r.get("poster") or "",
                "scraper_source": "JSON API",
                "scraper_id": str(r.get("id", "")),
            }
        )
    return out


# ---------- Stash-compatible YAML scraper ----------
def _yaml_scraper_exec(path_str: str, mode: str, query: str) -> list[dict[str, Any]]:
    p = Path(path_str)
    if not p.exists():
        return []
    if yaml is None:
        return []
    spec = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    # If YAML defines a script command, execute it with JSON over stdin/stdout (Stash convention)
    cmd = spec.get("exec")
    if isinstance(cmd, list) and cmd:
        payload = json.dumps({"mode": mode, "query": query})
        proc = subprocess.run(cmd, input=payload, text=True, capture_output=True, timeout=20, cwd=str(p.parent))
        if proc.returncode == 0 and proc.stdout.strip():
            parsed = json.loads(proc.stdout)
            return parsed if isinstance(parsed, list) else [parsed]
    return []


def _cli_scraper_exec(script_path: str, mode: str, name: str, year: int | None) -> dict[str, Any] | None:
    p = Path(script_path)
    if not p.exists():
        return None
    payload = json.dumps({"mode": mode, "query": name, "year": year})
    proc = subprocess.run([str(p)], input=payload, text=True, capture_output=True, timeout=20)
    if proc.returncode == 0 and proc.stdout.strip():
        parsed = json.loads(proc.stdout)
        return parsed[0] if isinstance(parsed, list) and parsed else parsed
    return None
