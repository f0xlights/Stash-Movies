#!/usr/bin/env python3
"""Stash-compatible Adult Empire scraper plugin (stdin JSON -> stdout JSON).

Reads the movie page behind a link, in every mode. It does not search by title.
The app gives it the proxy in the environment.
"""

from __future__ import annotations

import json
import re
import sys
import urllib.parse
from typing import Any

import requests
from lxml import html as lxml_html

NAME = "Adult Empire"
HOSTS = ("adultempire.com", "adultdvdempire.com")  # the same site
BASE = "https://www.adultempire.com"
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def _get(url: str) -> requests.Response:
    resp = requests.get(url, headers=HEADERS, cookies={"ageConfirmed": "true"}, timeout=20)
    if not resp.ok:
        raise ValueError(f"{NAME} answered with an error for this page ({resp.status_code})")
    return resp


def is_movie_page(link: str) -> bool:
    """Whether the link looks like adultempire.com/1521955/title-porn-videos.html, for a DVD or a video on demand."""
    try:
        url = urllib.parse.urlsplit(link)
        host = (url.hostname or "").removeprefix("www.")
    except ValueError:
        return False
    return url.scheme in ("http", "https") and host in HOSTS and bool(re.match(r"/\d+(/|$)", url.path))


def _text(node: Any) -> str:
    return " ".join(node.text_content().split())


def parse_movie(page: str, url: str) -> dict[str, Any] | None:
    """The movie on a page, or None if it is another kind of page."""
    if not page.strip():
        return None
    tree = lxml_html.fromstring(page)
    # The heading also has the name of the current sale, in an element of its own
    title = " ".join(" ".join(tree.xpath('//h1[contains(@class, "movie-page__heading__title")]/text()')).split())
    if not title:
        return None

    info: dict[str, str] = {}
    for row in tree.xpath('//li[small]'):
        label, _, value = _text(row).partition(":")
        info.setdefault(label.strip().lower(), value.strip())
    year = re.search(r"\b(?:19|20)\d\d\b", info.get("production year") or info.get("released") or "")
    hours, minutes = (re.search(rf"(\d+)\s*{unit}", info.get("length", "")) for unit in ("hr", "min"))

    def _links(kind: str) -> list[Any]:
        return tree.xpath(f'//div[contains(@class, "movie-page__content-tags__{kind}")]//a')

    performers: dict[str, dict[str, Any]] = {}
    for link in _links("performers"):
        m = re.search(r"/(\d+)/([^/?#]+-pornstars\.html)", link.get("href") or "")
        name = _text(link)
        if m and name:
            performers.setdefault(m.group(1), {
                "name": name,
                "role": "",
                "image_url": f"https://imgs4cdn.adultempire.com/performer/{m.group(1)}?w=435&v=head" if link.xpath(".//img") else "",
                "scraper_source": NAME,
                "scraper_id": f"{BASE}/{m.group(1)}/{m.group(2)}",
            })

    synopsis = tree.xpath('//div[contains(@class, "synopsis-content")]')
    paragraphs = [_text(p).strip("* ") for p in synopsis[0].xpath(".//p") or synopsis[:1]] if synopsis else []
    # The page of a video on demand shows the cover of the DVD, which has another number
    cover = re.search(r"/movie/(\d+)", " ".join(tree.xpath('//*[@id="front-cover"]/@data-href | //meta[@property="og:image"]/@content')))
    number = cover.group(1) if cover else ""
    return {
        "title": title,
        "year": int(year.group()) if year else None,
        "studio": info.get("studio", ""),
        "director": ", ".join(dict.fromkeys(_text(a) for a in _links("directors"))),
        "runtime": (int(hours.group(1)) * 60 if hours else 0) + (int(minutes.group(1)) if minutes else 0),
        "rating": 0.0,
        "summary": "\n\n".join(p for p in paragraphs if p),
        # The address that the cover search uses too, so the back is found as well
        "poster_url": f"https://imgs1cdn.adultempire.com/products/{number[-2:]}/{number}h.jpg" if number else "",
        "tags": list(dict.fromkeys(_text(a) for a in _links("categories"))),
        "scraper_source": NAME,
        "scraper_id": url,
        "performers": list(performers.values()),
    }


def fetch_movie(link: str) -> dict[str, Any]:
    if not is_movie_page(link):
        raise ValueError(f"This is not the address of a movie page on {NAME}")
    resp = _get(link)
    # The site sends pages that do not exist to its home page, and adds the title to an address with only the number
    movie = parse_movie(resp.text, urllib.parse.urljoin(resp.url, urllib.parse.urlsplit(resp.url).path))
    if not movie:
        raise ValueError(f"No movie found on this {NAME} page")
    return movie


def main() -> None:
    raw = sys.stdin.read().strip()
    payload = json.loads(raw) if raw else {}
    query = str(payload.get("query") or "").strip()
    try:
        out = [fetch_movie(query)] if query.startswith("http") else []
    except ValueError as exc:
        sys.exit(str(exc))  # shown to the user as it is
    sys.stdout.write(json.dumps(out))


if __name__ == "__main__":
    main()
