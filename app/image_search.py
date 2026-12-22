"""Online DVD cover search (AdultDVDMarketplace and jeedoo.com) and local cover download."""

from __future__ import annotations

import hashlib
import io
import html as htmllib
import re
import struct
import threading
import time
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
from PIL import Image
from lxml import html as lxml_html

from .logger import log
from .matching import clean_quotes, score_title

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
MAX_IMAGE_BYTES = 15_000_000
SAME_PICTURE_BITS = 24  # of 256. Different covers differ by about 100
ADMP = "AdultDVDMarketplace"
JEEDOO = "jeedoo.com"
JEEDOO_HOME = "https://www.jeedoo.com/"
# AdultDVDMarketplace serves these two sizes of the same scan: 200 px and 800 px wide
_ADMP_SMALL = "/ivd_med_front_image/"
_ADMP_LARGE = "/ivd_large_front_image/"


def larger_cover_url(url: str) -> str:
    return url.replace(_ADMP_SMALL, _ADMP_LARGE)


def _clean_query(query: str) -> str:
    query = re.sub(r"[#:!?\"()\[\]{}*^~|\\/]+", " ", clean_quotes(query))
    return re.sub(r"\s{2,}", " ", query).strip()


def _get(url: str, **kwargs: Any) -> requests.Response:
    resp = requests.get(url, headers=HEADERS, timeout=15, **kwargs)
    resp.raise_for_status()
    return resp


# ---------- AdultDVDMarketplace ----------
def search_admp(query: str) -> list[dict[str, Any]]:
    page = _get("https://www.adultdvdmarketplace.com/search", params={"type": "title", "search": query}).text
    pattern = re.compile(
        r'<a[^>]*href="[^"]*dvd_view[^"]*"[^>]*>(?:(?!</a>).)*?<img[^>]+src="(https?://[^"]+)"[^>]*alt="([^"]*)"',
        re.IGNORECASE | re.DOTALL,
    )
    out = []
    for img_url, alt in pattern.findall(page):
        if re.search(r"logo|icon|no_image", img_url, re.IGNORECASE):
            continue
        large = larger_cover_url(img_url)
        size = (800, 1132) if large != img_url else (200, 285)
        out.append(_cover(htmllib.unescape(alt), large, img_url, ADMP, size))
    return out


# ---------- jeedoo.com ----------
def parse_jeedoo(page: str) -> list[dict[str, Any]]:
    out = []
    for img in lxml_html.fromstring(page).xpath('//a[contains(@href, "/product/") or contains(@href, "/stream-download/")]//img'):
        # Images further down the page load lazily and keep their address in data- attributes
        attrs = " ".join(img.get(name) or "" for name in ("src", "data-src", "srcset", "data-srcset"))
        # https://img1.jeedoo.com/600/123.webp, where 600 is the size
        m = re.search(r"(https?://(?:img\d*|vod)\.jeedoo\.com)/\d+/([^\s,\"]+)", attrs)
        title = re.sub(r"^(?:DVD|Blu-?ray)\s+", "", (img.get("alt") or "").strip(), flags=re.IGNORECASE)
        if m and title:
            base, name = m.groups()
            out.append(_cover(title, f"{base}/600/{name}", f"{base}/180/{name}", JEEDOO, (560, 800)))
    return out


def search_jeedoo(query: str) -> list[dict[str, Any]]:
    params = {"search": query}
    try:
        page = _get(JEEDOO_HOME, params=params).text
    except requests.HTTPError as exc:
        if exc.response is None or exc.response.status_code < 500:
            raise
        time.sleep(2)  # the site answers 502 now and then
        page = _get(JEEDOO_HOME, params=params).text
    return parse_jeedoo(page)


COVER_SOURCES = {JEEDOO: search_jeedoo, ADMP: search_admp}


def _cover(title: str, url: str, thumbnail: str, source: str, size: tuple[int, int]) -> dict[str, Any]:
    return {
        "title": title.strip(),
        "image_url": url,
        "thumbnail_url": thumbnail,
        "width": size[0],
        "height": size[1],
        "source": source,
    }


def search_cover_images(query: str, limit: int = 36) -> dict[str, Any]:
    """Search every source at once. A source that fails is reported and does not hide the others."""
    query = _clean_query(query)
    if not query:
        return {"items": [], "errors": []}
    items: list[dict[str, Any]] = []
    errors = []
    with ThreadPoolExecutor(max_workers=len(COVER_SOURCES)) as pool:
        jobs = {name: pool.submit(fn, query) for name, fn in COVER_SOURCES.items()}
        for name, job in jobs.items():
            try:
                items.extend(job.result())
            except Exception as exc:
                log("WARN", "cover", f"{name} search failed: {exc}")
                errors.append(f"{name} is not available right now")
    unique = list({i["image_url"]: i for i in items}.values())
    # Exact titles first, then the largest images. Sorting is stable, so each site's own order is kept
    unique.sort(key=lambda i: (-score_title(query, None, i["title"], None), -i["width"]))
    return {"items": unique[:limit], "errors": errors}


# ---------- Pacing for unattended searches ----------
class Pacer:
    """Keeps a minimum time between two unattended requests to the same site."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._last = 0.0

    def wait(self, stop: threading.Event) -> None:
        delay = self._last + self.seconds - time.monotonic()
        if delay > 0:
            stop.wait(delay)
        self._last = time.monotonic()


# ---------- Download ----------
def image_info(data: bytes) -> tuple[str, int, int] | None:
    """Return (extension, width, height) from the file header, or None if it is not a known image."""
    try:
        if data[:8] == b"\x89PNG\r\n\x1a\n":
            return ".png", *struct.unpack(">II", data[16:24])
        if data[:3] == b"GIF":
            return ".gif", *struct.unpack("<HH", data[6:10])
        if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            kind = data[12:16]
            if kind == b"VP8 ":
                w, h = struct.unpack("<HH", data[26:30])
                return ".webp", w & 0x3FFF, h & 0x3FFF
            if kind == b"VP8L":
                bits = struct.unpack("<I", data[21:25])[0]
                return ".webp", (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if kind == b"VP8X":
                return ".webp", int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1
        if data[:2] == b"\xff\xd8":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):
                    h, w = struct.unpack(">HH", data[i + 5 : i + 9])
                    return ".jpg", w, h
                if marker == 0xFF or 0xD0 <= marker <= 0xD9:
                    i += 1 if marker == 0xFF else 2
                    continue
                i += 2 + struct.unpack(">H", data[i + 2 : i + 4])[0]
    except (struct.error, IndexError):
        pass
    return None


def picture_hash(data: bytes) -> int | None:
    """A 256-bit fingerprint that stays nearly the same when a picture is resized or compressed again."""
    try:
        with Image.open(io.BytesIO(data)) as img:
            pixels = list(img.convert("L").resize((17, 16), Image.Resampling.LANCZOS).tobytes())
    except Exception:
        return None
    bits = 0
    for y in range(16):
        for x in range(16):
            bits = bits << 1 | (pixels[y * 17 + x] > pixels[y * 17 + x + 1])
    return bits


def same_picture(a: int | None, b: int | None) -> bool:
    return a is not None and b is not None and (a ^ b).bit_count() <= SAME_PICTURE_BITS


def fetch_image(url: str) -> tuple[bytes, str, int, int]:
    """Download an image and return (data, extension, width, height)."""
    try:
        resp = _get(url, stream=True)
        with resp:
            data = b"".join(_limited(resp))
        info = image_info(data)
        if not info:
            raise ValueError("The address did not return an image")
        return data, *info
    except Exception:
        if _ADMP_LARGE in url:
            return fetch_image(url.replace(_ADMP_LARGE, _ADMP_SMALL))
        raise


def _limited(resp: requests.Response) -> Any:
    total = 0
    for chunk in resp.iter_content(65536):
        total += len(chunk)
        if total > MAX_IMAGE_BYTES:
            raise ValueError("The image is too large")
        yield chunk


def save_cover(posters_dir: Path, movie_id: int, image_url: str, data: bytes, ext: str) -> str:
    posters_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha1(image_url.encode("utf-8")).hexdigest()[:10]
    filename = f"movie_{movie_id}_{digest}{ext}"
    (posters_dir / filename).write_bytes(data)
    return filename


def download_cover_image(posters_dir: Path, movie_id: int, image_url: str) -> str:
    """Download image_url into /config/posters and return the saved filename."""
    data, ext, _w, _h = fetch_image(image_url)
    return save_cover(posters_dir, movie_id, image_url, data, ext)
