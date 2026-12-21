"""DuckDuckGo image search helper + local cover downloader."""

from __future__ import annotations

import hashlib
import mimetypes
import re
import urllib.parse
from pathlib import Path
from typing import Any

import requests

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "en-US,en;q=0.9",
}


def search_ddg_images(query: str, limit: int = 24) -> list[dict[str, Any]]:
    query = query.strip()
    if not query:
        return []

    sess = requests.Session()
    sess.headers.update(HEADERS)

    # Step 1: Fetch vqd token from DuckDuckGo search page
    r1 = sess.get("https://duckduckgo.com/", params={"q": query, "iax": "images", "ia": "images"}, timeout=15)
    r1.raise_for_status()
    m = re.search(r"vqd=([\d-]+)", r1.text) or re.search(r'vqd="([^"]+)"', r1.text) or re.search(r"vqd='([^']+)'", r1.text)
    if not m:
        raise RuntimeError("Could not obtain DuckDuckGo search token (service may have rate-limited this IP).")
    vqd = m.group(1)

    # Step 2: Query DuckDuckGo image JSON endpoint (p=-1 = safe search off for movie covers)
    r2 = sess.get(
        "https://duckduckgo.com/i.js",
        params={"l": "us-en", "o": "json", "q": query, "vqd": vqd, "f": ",,,", "p": "-1"},
        headers={"Referer": "https://duckduckgo.com/"},
        timeout=15,
    )
    if r2.status_code == 202:
        raise RuntimeError(
            "DuckDuckGo is gating automated requests with an anti-bot challenge (HTTP 202). "
            "Use 'Open in DuckDuckGo ↗' in your browser, copy the image URL, and paste it into Set Cover by URL."
        )
    r2.raise_for_status()
    data = r2.json()
    if isinstance(data, dict) and data.get("challenge"):
        raise RuntimeError(
            "DuckDuckGo is gating automated requests with an anti-bot challenge. "
            "Use 'Open in DuckDuckGo ↗' in your browser, copy the image URL, and paste it into Set Cover by URL."
        )
    out: list[dict[str, Any]] = []
    for item in (data.get("results") or [])[:limit]:
        img_url = item.get("image") or ""
        if not img_url:
            continue
        out.append(
            {
                "title": item.get("title") or "",
                "image_url": img_url,
                "thumbnail_url": item.get("thumbnail") or img_url,
                "width": item.get("width") or 0,
                "height": item.get("height") or 0,
                "source": item.get("source") or "",
            }
        )
    return out


def download_cover_image(posters_dir: Path, movie_id: int, image_url: str) -> str:
    """Download image_url into /config/posters and return saved filename."""
    posters_dir.mkdir(parents=True, exist_ok=True)
    resp = requests.get(image_url, headers=HEADERS, timeout=20, allow_redirects=True)
    resp.raise_for_status()
    ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
    ext = mimetypes.guess_extension(ctype) or Path(urllib.parse.urlparse(image_url).path).suffix.lower()
    if ext not in (".jpg", ".jpeg", ".png", ".webp", ".gif"):
        ext = ".jpg"
    digest = hashlib.sha1(image_url.encode("utf-8")).hexdigest()[:10]
    filename = f"movie_{movie_id}_{digest}{ext}"
    dest = posters_dir / filename
    dest.write_bytes(resp.content)
    return filename
