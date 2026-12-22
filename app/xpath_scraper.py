"""Lightweight Stash-compatible YAML `scrapeXPath` engine.

Supports CommunityScrapers YAML files using:
- sceneByName / performerByName (with queryURL `{}` placeholder)
- sceneByQueryFragment / sceneByURL / groupByURL / performerByURL
- xPathScrapers with `common` ($var substitution), `selector`, `concat`,
  and `postProcess` (`replace`, `parseDate`).
"""

from __future__ import annotations

import re
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

from . import net

try:
    import yaml  # type: ignore
except ImportError:
    yaml = None

try:
    from lxml import html as lxml_html  # type: ignore
except ImportError:
    lxml_html = None

_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}

_GO_DATE_MAP = {
    "Jan 02 2006": "%b %d %Y",
    "January 02, 2006": "%B %d, %Y",
    "Jan 2, 2006": "%b %d, %Y",
    "2006-01-02": "%Y-%m-%d",
    "01/02/2006": "%m/%d/%Y",
    "02/01/2006": "%d/%m/%Y",
    "2006/01/02": "%Y/%m/%d",
    "2006": "%Y",
}


def _load_yaml(path_str: str) -> dict[str, Any]:
    if yaml is None:
        raise RuntimeError("PyYAML is not installed in this environment.")
    p = Path(path_str)
    if not p.exists():
        raise FileNotFoundError(f"YAML scraper file not found: {path_str}")
    return yaml.safe_load(p.read_text(encoding="utf-8")) or {}


def movie_page_patterns(path_str: str) -> list[str]:
    """The addresses of movie pages that a scraper can read, like "iafd.com/title.rme/"."""
    try:
        spec = _load_yaml(path_str)
    except Exception:
        return []  # one broken file must not stop the others
    entries = [e for key in ("groupByURL", "movieByURL", "sceneByURL") for e in spec.get(key) or [] if isinstance(e, dict)]
    urls = [str(u) for e in entries for u in e.get("url") or []]
    return [re.sub(r"^(?:https?://)?(?:www\.)?", "", u, flags=re.IGNORECASE).lower() for u in urls if "/" in u or "." in u]


def _fetch_html(url: str, timeout: int = 18) -> str:
    resp = net.get(url, headers=_HEADERS, timeout=timeout, allow_redirects=True)
    if resp.status_code >= 400:
        raise RuntimeError(f"HTTP {resp.status_code} fetching {url}")
    return resp.text


def _substitute_vars(expr: str, common: dict[str, str]) -> str:
    out = expr
    # Replace longest variable names first to avoid partial collisions
    for k in sorted(common.keys(), key=len, reverse=True):
        out = out.replace(k, str(common[k]))
    return out


def _go_replace(value: str, pattern: str, replacement: str) -> str:
    # Convert Go-style $1, $2 capture refs into Python \1, \2
    py_repl = re.sub(r"\$(\d+)", r"\\\1", str(replacement))
    try:
        return re.sub(str(pattern), py_repl, value)
    except re.error:
        return value


def _apply_post_process(values: list[str], rules: list[dict[str, Any]] | None) -> list[str]:
    if not rules:
        return values
    out = list(values)
    for rule in rules:
        if not isinstance(rule, dict):
            continue
        if "replace" in rule and isinstance(rule["replace"], list):
            new_out = []
            for v in out:
                cur = v
                for rep in rule["replace"]:
                    if isinstance(rep, dict):
                        cur = _go_replace(cur, str(rep.get("regex", "")), str(rep.get("with", "")))
                new_out.append(cur)
            out = new_out
        if "parseDate" in rule:
            layout = str(rule["parseDate"]).strip()
            fmt = _GO_DATE_MAP.get(layout)
            if fmt:
                parsed_out = []
                for v in out:
                    try:
                        parsed_out.append(datetime.strptime(v.strip(), fmt).strftime("%Y-%m-%d"))
                    except ValueError:
                        parsed_out.append(v.strip())
                out = parsed_out
        if "trim" in rule:
            out = [v.strip() for v in out]
    return out


def _node_to_str(node: Any) -> str:
    if isinstance(node, str):
        return node.strip()
    if hasattr(node, "text_content"):
        return str(node.text_content()).strip()
    return str(node).strip()


def _eval_field(tree: Any, field_spec: Any, common: dict[str, str]) -> list[str]:
    if field_spec is None:
        return []
    if isinstance(field_spec, str):
        expr = _substitute_vars(field_spec, common)
        nodes = tree.xpath(expr)
        return [_node_to_str(n) for n in nodes if _node_to_str(n)]
    if isinstance(field_spec, dict) and "selector" in field_spec:
        expr = _substitute_vars(str(field_spec["selector"]), common)
        nodes = tree.xpath(expr)
        vals = [_node_to_str(n) for n in nodes if _node_to_str(n)]
        if "concat" in field_spec:
            vals = [str(field_spec["concat"]).join(vals)] if vals else []
        vals = _apply_post_process(vals, field_spec.get("postProcess"))
        return [v.strip() for v in vals if v.strip()]
    return []


def _extract_section(tree: Any, scraper_def: dict[str, Any], section_name: str) -> dict[str, Any]:
    common = scraper_def.get("common") or {}
    section = scraper_def.get(section_name) or {}
    out: dict[str, Any] = {}
    for key, spec in section.items():
        if isinstance(spec, dict) and "selector" not in spec:
            sub: dict[str, Any] = {}
            for sk, sspec in spec.items():
                sub[sk] = _eval_field(tree, sspec, common)
            out[key] = sub
        else:
            out[key] = _eval_field(tree, spec, common)
    return out


def _parse_duration_minutes(raw: str) -> int:
    if not raw:
        return 0
    s = raw.strip()
    parts = [p for p in re.split(r"[:\s]+", s) if p.isdigit()]
    if len(parts) == 3:
        return int(parts[0]) * 60 + int(parts[1])
    if len(parts) == 2:
        return int(parts[0])
    m = re.search(r"(\d+)\s*(?:min|m)\b", s, re.IGNORECASE)
    if m:
        return int(m.group(1))
    return 0


def _zip_list(values: list[str], idx: int) -> str:
    return values[idx] if idx < len(values) else ""


def search_scenes_yaml(path_str: str, query: str) -> list[dict[str, Any]]:
    if lxml_html is None:
        raise RuntimeError("lxml is not installed. Rebuild the Docker image to enable CommunityScrapers YAML support.")
    spec = _load_yaml(path_str)
    name = spec.get("name") or Path(path_str).stem
    sbn = spec.get("sceneByName")
    if not isinstance(sbn, dict) or sbn.get("action") != "scrapeXPath":
        # Check if scraper only supports URL scraping
        if spec.get("groupByURL") or spec.get("sceneByURL"):
            raise RuntimeError(
                f"YAML scraper '{name}' only supports direct URL scraping (groupByURL/sceneByURL), not title search."
            )
        return []

    query_url = str(sbn.get("queryURL") or "").replace("{}", urllib.parse.quote_plus(query))
    scraper_key = sbn.get("scraper")
    scraper_def = ((spec.get("xPathScrapers") or {}).get(scraper_key)) or {}
    if not query_url or not scraper_def:
        return []

    raw_html = _fetch_html(query_url)
    tree = lxml_html.fromstring(raw_html)
    extracted = _extract_section(tree, scraper_def, "scene")

    titles = extracted.get("Title") or []
    urls = extracted.get("URLs") or []
    images = extracted.get("Image") or []
    dates = extracted.get("Date") or []
    studios = (extracted.get("Studio") or {}).get("Name") or [] if isinstance(extracted.get("Studio"), dict) else []

    count = max(len(titles), len(urls))
    results: list[dict[str, Any]] = []
    for i in range(min(count, 16)):
        t = _zip_list(titles, i)
        u = _zip_list(urls, i)
        if not t and not u:
            continue
        d = _zip_list(dates, i)
        yr = d[:4] if len(d) >= 4 and d[:4].isdigit() else None
        results.append(
            {
                "title": t,
                "year": int(yr) if yr else None,
                "studio": _zip_list(studios, i),
                "director": "",
                "poster_url": _zip_list(images, i),
                "scraper_source": name,
                "scraper_id": u,  # full detail URL used for preview fetch
            }
        )
    return results


def fetch_scene_by_url_yaml(path_str: str, detail_url: str, fallback_title: str = "") -> dict[str, Any] | None:
    if lxml_html is None:
        raise RuntimeError("lxml is not installed.")
    spec = _load_yaml(path_str)
    name = spec.get("name") or Path(path_str).stem
    scrapers = spec.get("xPathScrapers") or {}

    # Prefer movieScraper/groupScraper if present (full movies!), else sceneScraper
    scraper_key = None
    section = "scene"
    for candidate_key, candidate_section in [
        ("movieScraper", "group"),
        ("groupScraper", "group"),
        ("sceneScraper", "scene"),
    ]:
        if candidate_key in scrapers:
            scraper_key = candidate_key
            section = candidate_section
            break
    if not scraper_key:
        frag = spec.get("sceneByQueryFragment")
        if isinstance(frag, dict) and frag.get("scraper") in scrapers:
            scraper_key = frag["scraper"]
            section = "scene"
    if not scraper_key:
        return None

    raw_html = _fetch_html(detail_url)
    tree = lxml_html.fromstring(raw_html)
    ext = _extract_section(tree, scrapers[scraper_key], section)

    title = (ext.get("Title") or ext.get("Name") or [fallback_title])[0]
    date_str = (ext.get("Date") or [""])[0]
    yr = date_str[:4] if len(date_str) >= 4 and date_str[:4].isdigit() else None
    director = ", ".join((ext.get("Director") or [])[:2])
    duration_raw = (ext.get("Duration") or [""])[0]
    summary = (ext.get("Details") or ext.get("Synopsis") or [""])[0]
    poster = (ext.get("FrontImage") or ext.get("Image") or [""])[0]
    studio_names = (ext.get("Studio") or {}).get("Name") or [] if isinstance(ext.get("Studio"), dict) else []
    tag_names = (ext.get("Tags") or {}).get("Name") or [] if isinstance(ext.get("Tags"), dict) else []
    perf_names = (ext.get("Performers") or {}).get("Name") or [] if isinstance(ext.get("Performers"), dict) else []

    return {
        "title": title,
        "year": int(yr) if yr else None,
        "studio": studio_names[0] if studio_names else "",
        "director": director,
        "runtime": _parse_duration_minutes(duration_raw),
        "rating": 0.0,
        "summary": summary,
        "poster_url": poster,
        "tags": list(dict.fromkeys(tag_names)),
        "scraper_source": name,
        "scraper_id": detail_url,
        "performers": [{"name": pn, "role": "", "scraper_source": name} for pn in perf_names if pn],
    }


def search_performers_yaml(path_str: str, query: str) -> list[dict[str, Any]]:
    if lxml_html is None:
        return []
    spec = _load_yaml(path_str)
    name = spec.get("name") or Path(path_str).stem
    pbn = spec.get("performerByName")
    if not isinstance(pbn, dict) or pbn.get("action") != "scrapeXPath":
        return []
    query_url = str(pbn.get("queryURL") or "").replace("{}", urllib.parse.quote_plus(query))
    scraper_def = ((spec.get("xPathScrapers") or {}).get(pbn.get("scraper"))) or {}
    if not query_url or not scraper_def:
        return []
    tree = lxml_html.fromstring(_fetch_html(query_url))
    ext = _extract_section(tree, scraper_def, "performer")
    names = ext.get("Name") or []
    urls = ext.get("URLs") or []
    images = ext.get("Image") or []
    out = []
    for i in range(min(max(len(names), len(urls)), 12)):
        n = _zip_list(names, i)
        if not n:
            continue
        out.append(
            {
                "name": n,
                "born": "",
                "country": "",
                "image_url": _zip_list(images, i),
                "scraper_source": name,
                "scraper_id": _zip_list(urls, i),
            }
        )
    return out
