"""Identify, as in Stash: which sources to use and in which order, and what each field keeps, merges or overwrites.

The first source that recognizes the movie is used. Every source can replace the default options with its own.
"""

from __future__ import annotations

import re
from typing import Any

from .db import GENDERS, Database, _build_performer_url, _build_source_url, normalize_tags
from .scrapers import _scraper_allows
from .xpath_scraper import movie_page_patterns

STRATEGIES = ("ignore", "merge", "overwrite")
SINGLE_FIELDS = ("title", "year", "director", "runtime", "rating", "summary")
CREATABLE = ("studio", "performers", "tags")  # can be limited to names that are already in the library
FIELDS = ("title", "year", "studio", "director", "runtime", "rating", "summary", "performers", "tags", "urls", "cover")
SWITCHES = ("set_organized", "skip_multiple", "skip_single_name")
TAG_OPTIONS = ("skip_multiple_tag", "skip_single_name_tag")
GENDER_NAMES = tuple(dict.fromkeys(GENDERS.values()))

DEFAULT_OPTIONS: dict[str, Any] = {
    "fields": {f: {"strategy": "merge", **({"create_missing": True} if f in CREATABLE else {})} for f in FIELDS},
    "genders": [],  # empty: everyone
    "set_organized": False,
    "skip_multiple": True,
    "skip_multiple_tag": "",
    "skip_single_name": False,
    "skip_single_name_tag": "",
}


# ---------- Configuration ----------
def available_sources(db: Database) -> list[dict[str, Any]]:
    """The scrapers that can search movies. A keyless TMDB or OMDb, and scripts without a search mode, cannot."""
    return [
        s for s in db.list_scrapers()
        if s["enabled"] and _scraper_allows(s, "movies")
        and s["type"] != "External CLI" and (s["type"] != "Built-in" or s["api_key"])
    ]


def _clean_options(raw: Any) -> dict[str, Any]:
    """Check options sent by the page. What is missing or null is left out, and means "use the default"."""
    raw = raw if isinstance(raw, dict) else {}
    out: dict[str, Any] = {"fields": {}}
    for field, choice in (raw.get("fields") or {}).items():
        if field not in FIELDS or not choice:
            continue
        if choice.get("strategy") not in STRATEGIES:
            raise ValueError(f"Unknown strategy for {field}")
        out["fields"][field] = {"strategy": choice["strategy"]}
        if field in CREATABLE:
            out["fields"][field]["create_missing"] = bool(choice.get("create_missing", True))
    for key in SWITCHES:
        if raw.get(key) is not None:
            out[key] = bool(raw[key])
    for key in TAG_OPTIONS:
        if raw.get(key) is not None:
            out[key] = str(raw[key]).strip()
    if raw.get("genders") is not None:
        out["genders"] = [g for g in GENDER_NAMES if g in raw["genders"]]
    return out


def clean_config(raw: dict[str, Any], db: Database) -> dict[str, Any]:
    """Check a configuration. Sources that were removed or switched off are left out."""
    usable = {s["id"] for s in available_sources(db)}
    sources: dict[int, dict[str, Any]] = {}
    for source in raw.get("sources") or []:
        if source.get("scraper_id") in usable:
            sources.setdefault(source["scraper_id"], {"scraper_id": source["scraper_id"], "options": _clean_options(source.get("options"))})
    return {"sources": list(sources.values()), "options": resolve(DEFAULT_OPTIONS, _clean_options(raw.get("options")))}


def load_config(db: Database) -> dict[str, Any]:
    """The saved defaults, or every source in the order of the scrapers."""
    saved = db.get_settings().get("identify")
    return clean_config(saved or {"sources": [{"scraper_id": s["id"]} for s in available_sources(db)]}, db)


def resolve(options: dict[str, Any], own: dict[str, Any]) -> dict[str, Any]:
    """The default options with those that a source replaces."""
    own_fields = own.get("fields") or {}
    # As in Stash, an empty tag of a source does not remove the default one
    rest = {k: v for k, v in own.items() if k != "fields" and not (k in TAG_OPTIONS and not v)}
    return {**options, **rest, "fields": {**options["fields"], **own_fields}}


# ---------- One movie ----------
def known_page(scraper: dict[str, Any], movie: dict[str, Any]) -> str:
    """The id or address of the movie on this source, when an earlier match or the user already gave it."""
    urls = [u["url"] for u in movie["urls"]]
    if scraper["type"] == "YAML":
        patterns = movie_page_patterns(scraper["source"])
        for url in urls:
            address = re.sub(r"^https?://(?:www\.)?", "", url, flags=re.IGNORECASE).lower()
            if any(address.startswith(p) for p in patterns):
                return url
    elif scraper["type"] == "Stash-Box" or scraper["name"].startswith("TheMovieDB"):
        if movie["scraper_id"] and movie["scraper_source"] == scraper["name"]:
            return movie["scraper_id"]
        base = _build_source_url(scraper["name"], "0")[:-1]
        for url in urls:
            if base and url.startswith(base):
                return url[len(base):]
    return ""


def changes(
    db: Database, movie: dict[str, Any], details: dict[str, Any], options: dict[str, Any]
) -> dict[str, Any]:
    """What to save, following the strategy of each field. A field the source does not have is never emptied."""
    fields = options["fields"]
    data: dict[str, Any] = {}

    def _replaces(field: str) -> bool:
        strategy = fields[field]["strategy"]
        return strategy == "overwrite" or (strategy == "merge" and not movie[field])

    for field in SINGLE_FIELDS:
        if details.get(field) and details[field] != movie[field] and _replaces(field):
            data[field] = details[field]

    studio = str(details.get("studio") or "").strip()
    if studio and _replaces("studio"):
        known = db.known_studio(studio)
        if (known or fields["studio"]["create_missing"]) and (known or studio) != movie["studio"]:
            data["studio"] = known or studio

    tags = normalize_tags(details.get("tags") or []) if fields["tags"]["strategy"] != "ignore" else []
    if tags:
        known_tags = db.known_tags()
        tags = [known_tags.get(t.lower(), t) for t in tags if fields["tags"]["create_missing"] or t.lower() in known_tags]
        if tags and fields["tags"]["strategy"] == "merge":
            tags = normalize_tags([*movie["tags"], *tags])
        if tags and tags != movie["tags"]:
            data["tags"] = tags

    if fields["performers"]["strategy"] != "ignore":
        cast, skipped = _cast(db, movie, details, options)
        if cast:
            data["performers"] = cast
        if skipped and options["skip_single_name_tag"]:
            data["tags"] = normalize_tags([*data.get("tags", movie["tags"]), options["skip_single_name_tag"]])

    source, external_id = details.get("scraper_source") or "", str(details.get("scraper_id") or "")
    strategy = fields["urls"]["strategy"]
    if source and (strategy == "overwrite" or (strategy == "merge" and not movie["scraper_source"])):
        data.update(scraper_source=source, scraper_id=external_id, replace_urls=strategy == "overwrite")
    elif source and strategy == "merge":
        url = _build_source_url(source, external_id)
        if url and url not in [u["url"] for u in movie["urls"]]:
            data["urls"] = [{"label": source, "url": url}]
    return data


def _cast(
    db: Database, movie: dict[str, Any], details: dict[str, Any], options: dict[str, Any]
) -> tuple[list[dict[str, Any]], bool]:
    """Returns (the new cast, or nothing to keep the current one; whether someone with a single name was left out)."""
    choice = options["fields"]["performers"]
    current = {p["id"]: {"performer_id": p["id"], "name": p["name"], "role": p["role"], "tags": p["tags"]} for p in movie["performers"]}
    before = [dict(p) for p in current.values()]
    found: list[dict[str, Any]] = []
    skipped = False
    for p in details.get("performers") or []:
        name = str(p.get("name") or "").strip()
        if not name:
            continue
        page = _build_performer_url(p.get("scraper_source") or details.get("scraper_source") or "", p.get("scraper_id") or "")
        known = db.find_performer(name, str(p.get("aliases") or ""), str(p.get("born") or ""), page, frozenset(current))
        # The site is not asked again about performers that are already complete, so their gender comes from the library
        gender = GENDERS.get(str(p.get("gender") or (known or {}).get("gender") or "").strip().lower())
        if options["genders"] and gender and gender not in options["genders"]:
            continue
        if not known:
            if not choice["create_missing"]:
                continue
            if options["skip_single_name"] and " " not in name:
                skipped = True
                continue
        if known and known["id"] in current and choice["strategy"] == "merge":
            mine = current[known["id"]]
            mine["role"] = mine["role"] or p.get("role") or ""
            mine["tags"] = mine["tags"] or p.get("tags") or []
        else:
            found.append(p)
    if choice["strategy"] == "overwrite":
        return found, skipped
    merged = [*current.values(), *found]
    return ([] if merged == before else merged), skipped
