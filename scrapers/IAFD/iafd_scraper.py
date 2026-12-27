#!/usr/bin/env python3
"""Stash-compatible IAFD scraper plugin (stdin JSON -> stdout JSON).

Supports modes:
- search / search_movie: search titles via iafd.com/results.asp, or read the title page behind a link
- movie / movie_by_url: scrape full movie details + cast with headshots
- search_performer / performer: search performers
- performer_by_url: scrape full performer bio, birthday, country, height, aliases, headshot
"""

from __future__ import annotations

import json
import re
import sys
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any

import requests
from lxml import html as lxml_html

BASE = "https://www.iafd.com"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


_SESSION = requests.Session()
_SESSION.headers.update(HEADERS)


def _get(url: str, timeout: int = 18) -> str:
    r = _SESSION.get(url, timeout=timeout, allow_redirects=True)
    r.raise_for_status()
    return r.text


def _clean(val: str) -> str:
    return re.sub(r"\s+", " ", val or "").strip()


def _abs_url(href: str) -> str:
    href = (href or "").strip()
    if not href:
        return ""
    if href.startswith("http"):
        return href
    return f"{BASE}/{href.lstrip('/')}"


def _parse_birthday(raw: str) -> str:
    # Example: "May 21, 1981 (45 years old)"
    m = re.search(r"([A-Za-z]+\s+\d{1,2},\s+\d{4})", raw or "")
    if m:
        try:
            return datetime.strptime(m.group(1), "%B %d, %Y").strftime("%Y-%m-%d")
        except ValueError:
            pass
    m2 = re.search(r"(\d{4})", raw or "")
    return m2.group(1) if m2 else ""


def _parse_height(raw: str) -> str:
    # Example: "5 feet, 4 inches (163 cm)"
    m = re.search(r"(\d+\s*cm)", raw or "", re.IGNORECASE)
    return m.group(1) if m else _clean(raw)


def _bio_map(tree: Any) -> dict[str, str]:
    out: dict[str, str] = {}
    for heading in tree.xpath('//p[contains(@class,"bioheading")]'):
        k = _clean(heading.text_content())
        sibs = heading.xpath("following-sibling::*[1]")
        if sibs:
            v = _clean(sibs[0].text_content())
            if v and v.lower() != "no data":
                out[k] = v
    return out


def _heading(tree: Any) -> str:
    found = tree.xpath("//h1")
    text = _clean(found[0].text_content()) if found else ""
    if text.lower() == "invalid or outdated page":  # sent as a normal page
        raise ValueError("This page no longer exists on IAFD")
    return text


def _title_rows(searchtype: str, query: str) -> list[Any]:
    url = f"{BASE}/results.asp?searchtype={searchtype}&searchstring={urllib.parse.quote_plus(query)}"
    r = _SESSION.get(url, timeout=18, allow_redirects=False)
    r.raise_for_status()
    if r.is_redirect or not r.text.strip():
        return []  # query too short, or the broken address that the "title" search gives for a single result
    return lxml_html.fromstring(r.text).xpath('//table[@id="titleresult"]//tbody/tr')


def search_movies(query: str) -> list[dict[str, Any]]:
    if query.startswith("http"):
        movie = fetch_movie(query, with_cast_details=False)
        return [movie] if movie and movie["title"] else []
    # The "comprehensive" search stops after the first 50 titles in alphabetical order. The "title" search lists
    # them all, but finds nothing for very common words
    rows = _title_rows("comprehensive", query)
    if len(rows) >= 50:
        rows = _title_rows("title", query) or rows
    results: list[dict[str, Any]] = []
    for tr in rows:
        links = tr.xpath("./td[1]//a")
        if not links:
            continue
        title = _clean(links[0].text_content())
        href = _abs_url(links[0].get("href", ""))
        yr_txt = _clean(tr.xpath("./td[2]")[0].text_content()) if tr.xpath("./td[2]") else ""
        studio = _clean(tr.xpath("./td[3]")[0].text_content()) if tr.xpath("./td[3]") else ""
        aka = _clean(tr.xpath("./td[4]")[0].text_content()) if tr.xpath("./td[4]") else ""
        results.append(
            {
                "title": title,
                "aka": [aka] if aka else [],
                "year": int(yr_txt) if yr_txt.isdigit() else None,
                "studio": studio,
                "director": "",
                "poster_url": "",
                "scraper_source": "IAFD",
                "scraper_id": href,
            }
        )
    return results


def fetch_movie(url: str, skip_performers: tuple[str, ...] = (), with_cast_details: bool = True) -> dict[str, Any] | None:
    url = _abs_url(url)
    tree = lxml_html.fromstring(_get(url))
    raw_h1 = _heading(tree)
    year = None
    title = raw_h1
    ym = re.match(r"^(.*?)\s*\((\d{4})\)\s*$", raw_h1)
    if ym:
        title = ym.group(1).strip()
        year = int(ym.group(2))

    bio = _bio_map(tree)
    runtime = 0
    if bio.get("Minutes"):
        m_min = re.search(r"(\d+)", bio["Minutes"])
        if m_min:
            runtime = int(m_min.group(1))

    studio = bio.get("Studio") or bio.get("Distributor") or ""
    director = bio.get("Director") or ""
    comments = [_clean(li.text_content()) for li in tree.xpath('//div[@id="commentsection"]//li')]
    summary = "\n".join(c for c in comments if c)

    tags: list[str] = []
    if bio.get("All-Girl", "").lower() == "yes":
        tags.append("All-Girl")
    if bio.get("All-Male", "").lower() == "yes":
        tags.append("All-Male")
    if bio.get("Compilation", "").lower() == "yes":
        tags.append("Compilation")

    performers: list[dict[str, Any]] = []
    movie_tag_seen: dict[str, str] = {t.lower(): t for t in tags}
    seen: set[str] = set()
    for box in tree.xpath('//div[contains(@class,"castbox")]'):
        links = box.xpath(".//a[contains(@href,'person.rme/')]")
        if not links:
            continue
        a = links[0]
        pname = _clean(a.text_content())
        if not pname or pname in seen:
            continue
        seen.add(pname)
        phref = _abs_url(a.get("href", ""))
        imgs = box.xpath(".//img/@src")
        pimg = _abs_url(imgs[0]) if imgs else ""
        if "nophoto" in pimg.lower() or "no_photo" in pimg.lower():
            pimg = ""

        # Extract per-performer category tags (e.g. "Anal", "Creampie", "Bald", "A2M")
        # Strip <a>...</a> (performer name), <i>...</i> / <em>...</em> ("Credited: ..."),
        # and all remaining HTML tags so ONLY the pure category tokens remain.
        box_html = lxml_html.tostring(box, encoding="unicode")
        box_html = re.sub(r"<a\b[^>]*>.*?</a>", " ", box_html, flags=re.I | re.S)
        box_html = re.sub(r"<(?:i|em)\b[^>]*>.*?</(?:i|em)>", " ", box_html, flags=re.I | re.S)
        box_html = re.sub(r"<[^>]+>", " ", box_html)
        box_html = box_html.replace("&nbsp;", " ").replace("&#160;", " ").replace("\xa0", " ")
        name_words = {w.lower() for w in re.split(r"[\s\-]+", pname) if w}
        perf_tags: list[str] = []
        for tok in box_html.split():
            cleaned_tok = tok.strip(",;:/|()&")
            if not cleaned_tok:
                continue
            low_tok = cleaned_tok.lower()
            if low_tok.startswith("credited") or low_tok in name_words:
                continue
            if low_tok not in {x.lower() for x in perf_tags}:
                perf_tags.append(cleaned_tok)
            if low_tok not in movie_tag_seen:
                movie_tag_seen[low_tok] = cleaned_tok
                tags.append(cleaned_tok)

        performers.append(
            {
                "name": pname,
                "role": "",
                "tags": perf_tags,
                "image_url": pimg,
                "scraper_source": "IAFD",
                "scraper_id": phref,
            }
        )

    # Enrich each cast member with birthday, country, height, gender, aliases, and headshot from their IAFD page
    def _enrich(p: dict[str, Any]) -> dict[str, Any]:
        purl = p.get("scraper_id") or ""
        if not purl.startswith("http") or purl in skip_performers:
            return p
        try:
            detail = fetch_performer(purl, timeout=8)
            if detail:
                for k in ("born", "country", "height", "gender", "aliases", "image_urls"):
                    if detail.get(k):
                        p[k] = detail[k]
                if detail.get("image_url") and not p.get("image_url"):
                    p["image_url"] = detail["image_url"]
        except Exception:
            pass
        return p

    if performers and with_cast_details:
        with ThreadPoolExecutor(max_workers=10) as ex:
            performers = list(ex.map(_enrich, performers[:18])) + performers[18:]

    return {
        "title": title,
        "year": year,
        "studio": studio,
        "director": director,
        "runtime": runtime,
        "rating": 0.0,
        "summary": summary,
        "poster_url": "",  # IAFD has no cover images; UI keeps existing TPDB poster when merging
        "tags": tags,
        "scraper_source": "IAFD",
        "scraper_id": url,
        "performers": performers,
    }


def search_performers(query: str) -> list[dict[str, Any]]:
    url = f"{BASE}/results.asp?searchtype=comprehensive&searchstring={urllib.parse.quote_plus(query)}"
    tree = lxml_html.fromstring(_get(url))
    results: list[dict[str, Any]] = []
    seen: set[str] = set()
    for a in tree.xpath('//table//a[contains(@href,"person.rme/")]'):
        href = _abs_url(a.get("href", ""))
        name = _clean(a.text_content())
        if not name or not href or href in seen:
            continue
        seen.add(href)
        imgs = a.xpath(".//img/@src")
        img = _abs_url(imgs[0]) if imgs else ""
        if "nophoto" in img.lower():
            img = ""
        results.append(
            {
                "name": name,
                "born": "",
                "country": "",
                "image_url": img,
                "image_urls": [img] if img else [],
                "scraper_source": "IAFD",
                "scraper_id": href,
            }
        )
        if len(results) >= 15:
            break
    return results


def fetch_performer(url: str, timeout: int = 12) -> dict[str, Any] | None:
    url = _abs_url(url)
    tree = lxml_html.fromstring(_get(url, timeout=timeout))
    name = _heading(tree)
    bio = _bio_map(tree)
    imgs = [_abs_url(s) for s in tree.xpath('//img[contains(@src,"/graphics/headshots/")]/@src') if "nophoto" not in s.lower()]
    imgs = list(dict.fromkeys(imgs))
    aka_nodes = tree.xpath('//p[contains(@class,"bioheading") and normalize-space(.)="AKA"]/following-sibling::div[@class="biodata"][1]')
    aliases = ""
    if aka_nodes:
        parts = [_clean(x) for x in aka_nodes[0].xpath(".//text()") if _clean(x)]
        aliases = ", ".join(parts[:6])

    country = bio.get("Nationality") or bio.get("Birthplace") or ""
    return {
        "name": name,
        "born": _parse_birthday(bio.get("Birthday", "")),
        "country": country,
        "height": _parse_height(bio.get("Height", "")),
        "gender": bio.get("Gender", ""),
        "aliases": aliases,
        "bio": "",
        "image_url": imgs[0] if imgs else "",
        "image_urls": imgs,
        "scraper_source": "IAFD",
        "scraper_id": url,
    }


def main() -> None:
    raw = sys.stdin.read().strip()
    payload = json.loads(raw) if raw else {}
    mode = str(payload.get("mode") or "search").lower()
    query = str(payload.get("query") or "").strip()

    if mode in ("search", "search_movie"):
        out: Any = search_movies(query)
    elif mode in ("movie", "movie_by_url"):
        if query.startswith("http"):
            m = fetch_movie(query, tuple(payload.get("skip_performers") or ()))
            out = [m] if m else []
        else:
            hits = search_movies(query)
            m = fetch_movie(hits[0]["scraper_id"]) if hits else None
            out = [m] if m else []
    elif mode in ("search_performer", "performer"):
        if query.startswith("http"):
            p = fetch_performer(query)
            out = [p] if p else []
        else:
            out = search_performers(query)
    elif mode == "performer_by_url":
        p = fetch_performer(query)
        out = [p] if p else []
    else:
        out = []

    sys.stdout.write(json.dumps(out, ensure_ascii=False))


if __name__ == "__main__":
    main()
