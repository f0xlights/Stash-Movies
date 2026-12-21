"""No-API online DVD cover search (AdultDVDMarketplace) + local cover downloader."""

from __future__ import annotations

import hashlib
import html as htmllib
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
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}


def search_cover_images(query: str, limit: int = 24) -> list[dict[str, Any]]:
    """Search real DVD front covers without any API key via AdultDVDMarketplace."""
    query = re.sub(r"[#:!?\"'()\[\]{}*^~`|\\/]+", " ", query or "")
    query = re.sub(r"\s{2,}", " ", query).strip()
    if not query:
        return []

    resp = requests.get(
        "https://www.adultdvdmarketplace.com/search",
        params={"type": "title", "search": query},
        headers=HEADERS,
        timeout=15,
    )
    resp.raise_for_status()

    out: list[dict[str, Any]] = []
    seen: set[str] = set()
    # Primary match: anchor linking to /dvd_view containing cover img + alt title
    pattern = re.compile(
        r'<a[^>]*href="([^"]*dvd_view[^"]*)"[^>]*>.*?<img[^>]+src="(https?://[^"]+)"[^>]*alt="([^"]*)"',
        re.IGNORECASE | re.DOTALL,
    )
    for _href, img_url, alt in pattern.findall(resp.text):
        low = img_url.lower()
        if "logo" in low or "icon" in low or "no_image" in low or img_url in seen:
            continue
        seen.add(img_url)
        # Upgrade tiny thumbs to medium when possible
        full_url = img_url
        out.append(
            {
                "title": htmllib.unescape(alt).strip() or query,
                "image_url": full_url,
                "thumbnail_url": img_url,
                "width": 0,
                "height": 0,
                "source": "AdultDVDMarketplace",
            }
        )
        if len(out) >= limit:
            break
    return out


# Backward-compatible alias
search_ddg_images = search_cover_images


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
