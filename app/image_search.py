"""Online DVD cover search (AdultDVDMarketplace and jeedoo.com) and local cover download."""

from __future__ import annotations

import base64
import hashlib
import io
import html as htmllib
import re
import struct
import threading
import time
import urllib.parse
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import requests
from PIL import Image
from lxml import html as lxml_html

from . import net
from .logger import log
from .matching import clean_quotes, parse_title, score_title

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9",
}
MAX_IMAGE_BYTES = 15_000_000
# Of 256. The same cover differs by up to 50 between two sites, because of borders, colors and watermarks.
# The most similar covers of different movies, two volumes of a series, differ by 67
SAME_PICTURE_BITS = 56
ADMP = "AdultDVDMarketplace"
EMPIRE = "Adult Empire"
AEBN = "AEBN"
PROXY_ONLY = (EMPIRE, AEBN)
JEEDOO = "jeedoo.com"
# The preferred order of the cover sites until the user changes it. The best looking scans are not the largest ones
COVER_ORDER = (AEBN, EMPIRE, "TPDB", JEEDOO, ADMP)
JEEDOO_HOME = "https://www.jeedoo.com/"
# AdultDVDMarketplace serves these two sizes of the same scan: 200 px and 800 px wide
_ADMP_SMALL = "/ivd_med_front_image/"
_ADMP_LARGE = "/ivd_large_front_image/"


def larger_cover_url(url: str) -> str:
    return url.replace(_ADMP_SMALL, _ADMP_LARGE)


def cover_site(url: str) -> str:
    """The site a cover came from, or "" if it is not one of the cover sites."""
    if _ADMP_LARGE in url or _ADMP_SMALL in url:
        return ADMP
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    names = {"aebn.net": AEBN, "adultempire.com": EMPIRE, "theporndb.net": "TPDB", "jeedoo.com": JEEDOO}
    return next((site for name, site in names.items() if host == name or host.endswith(f".{name}")), "")


def back_cover_url(url: str) -> str:
    """Address of the back cover that belongs to a front cover, or "" if the site has none.

    The image may still be missing, because the page does not say whether the back was scanned.
    """
    if _ADMP_LARGE in url or _ADMP_SMALL in url:
        return url.replace("_front_image/", "_back_image/")
    m = re.match(r"(https?://img\d*\.jeedoo\.com/)\d+/(\d+)(\.\w+)$", url)
    if m:
        return f"{m.group(1)}600/{m.group(2)}_1{m.group(3)}"
    if "adultempire.com/products/" in url:
        return re.sub(r"/(\d+)h\.jpg$", r"/\1bh.jpg", url) if url.endswith("h.jpg") and not url.endswith("bh.jpg") else ""
    if url.endswith("_xlf.jpg"):
        return url.removesuffix("_xlf.jpg") + "_xlb.jpg"
    return ""


def _clean_query(query: str) -> str:
    query = re.sub(r"[#:!?\"()\[\]{}*^~|\\/]+", " ", clean_quotes(query))
    return re.sub(r"\s{2,}", " ", query).strip()


def _get(url: str, **kwargs: Any) -> requests.Response:
    resp = net.get(url, headers=HEADERS, timeout=15, **kwargs)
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
        if exc.response is not None and exc.response.status_code == 404:
            return []  # nothing found
        if exc.response is None or exc.response.status_code < 500:
            raise
        time.sleep(2)  # the site answers 502 now and then
        page = _get(JEEDOO_HOME, params=params).text
    return parse_jeedoo(page)


# ---------- Adult Empire and AEBN, only through the proxy ----------
EMPIRE_SEARCH = "https://www.adultempire.com/dvd/search"
AEBN_SEARCH = "https://straight.aebn.com/straight/search/movies/page/1"


def parse_empire(page: str) -> list[dict[str, Any]]:
    out = []
    for link in lxml_html.fromstring(page).xpath('//a[contains(@class, "boxcover")][.//img]'):
        m = re.match(r"\s*/(\d{3,})/", link.get("href") or "")
        title = re.sub(r"\s*Boxcover$", "", link.xpath("string(.//img/@alt)")).strip()
        if m and title:
            # .../products/74/1925774h.jpg, where 74 are the last digits. m is small, h large, bh the back
            base = f"https://imgs1cdn.adultempire.com/products/{m.group(1)[-2:]}/{m.group(1)}"
            out.append(_cover(title, f"{base}h.jpg", f"{base}m.jpg", EMPIRE, (500, 709)))
    return out


def search_empire(query: str) -> list[dict[str, Any]]:
    return parse_empire(_get(EMPIRE_SEARCH, params={"q": query}, cookies={"ageConfirmed": "true"}).text)


def parse_aebn(page: str) -> list[dict[str, Any]]:
    out = []
    for img in lxml_html.fromstring(page).xpath('//img[contains(@src, "/BoxCovers/")]'):
        src = urllib.parse.urljoin(AEBN_SEARCH, img.get("src"))
        front = src.split("?")[0]
        if front.endswith("_xlf.jpg") and img.get("title"):
            out.append(_cover(img.get("title"), front, src, AEBN, (380, 540)))
    return out


def search_aebn(query: str) -> list[dict[str, Any]]:
    return parse_aebn(_get(AEBN_SEARCH, params={"query": query}, cookies={"ageGated": "true"}).text)


COVER_SOURCES = {AEBN: search_aebn, EMPIRE: search_empire, JEEDOO: search_jeedoo, ADMP: search_admp}


def test_sites() -> list[dict[str, Any]]:
    """Whether each proxied cover site answers a search with the saved settings."""

    def _test(site: str) -> dict[str, Any]:
        try:
            count = len(COVER_SOURCES[site]("night"))
            return {"site": site, "ok": count > 0, "detail": f"{count} covers found" if count else "The site answered, but not with a list of movies"}
        except net.ProxyRequired:
            return {"site": site, "ok": False, "detail": "Switch the proxy on and save it first"}
        except (requests.exceptions.ProxyError, requests.exceptions.ConnectTimeout) as exc:
            log("WARN", "proxy", str(exc))
            refused = "407" in str(exc) or "uthentication" in str(exc)
            detail = "The proxy refused the user name or password" if refused else "The proxy did not answer. Check type, host and port"
            return {"site": site, "ok": False, "detail": detail}
        except requests.ConnectionError as exc:  # SOCKS errors arrive as these
            log("WARN", "proxy", str(exc))
            return {"site": site, "ok": False, "detail": "No connection through the proxy. Details are in Tasks & Logs"}
        except Exception as exc:
            return {"site": site, "ok": False, "detail": str(exc)[:200]}

    with ThreadPoolExecutor(max_workers=len(PROXY_ONLY)) as pool:
        return list(pool.map(_test, PROXY_ONLY))


def _cover(title: str, url: str, thumbnail: str, source: str, size: tuple[int, int]) -> dict[str, Any]:
    return {
        "title": title.strip(),
        "image_url": url,
        "thumbnail_url": thumbnail,
        "width": size[0],
        "height": size[1],
        "source": source,
        "back_url": back_cover_url(url),
    }


def search_cover_images(query: str, order: Sequence[str] = COVER_ORDER, limit: int = 36) -> dict[str, Any]:
    """Search every source at once. A source that fails is reported and does not hide the others."""
    query = _clean_query(query)
    if not query:
        return {"items": [], "errors": []}
    items: list[dict[str, Any]] = []
    errors = []
    with ThreadPoolExecutor(max_workers=len(COVER_SOURCES)) as pool:
        jobs = {
            name: pool.submit(fn, query)
            for name, fn in COVER_SOURCES.items()
            if name not in PROXY_ONLY or net.proxy_enabled()
        }
        for name, job in jobs.items():
            try:
                items.extend(job.result())
            except Exception as exc:
                log("WARN", "cover", f"{name} search failed: {exc}")
                errors.append(f"{name} is not available right now")
    unique = list({i["image_url"]: i for i in items}.values())
    words = parse_title(query).words

    def _order(item: dict[str, Any]) -> tuple[int, bool, int]:
        # Exact titles first, then the other volumes of the series, then the preferred sites.
        # Sorting is stable, so each site's own order is kept
        return -score_title(query, None, item["title"], None), parse_title(item["title"]).words != words, order.index(item["source"])

    unique.sort(key=_order)
    return {"items": unique[:limit], "errors": errors}


# ---------- Pacing for unattended searches ----------
class Pacer:
    """Keeps a minimum time between unattended requests, also when several movies are looked up at once."""

    def __init__(self, seconds: float) -> None:
        self.seconds = seconds
        self._next = 0.0
        self._lock = threading.Lock()

    def wait(self, stop: threading.Event) -> None:
        with self._lock:  # everyone takes a turn of their own, and waits for it without holding up the others
            now = time.monotonic()
            turn = max(now, self._next)
            self._next = turn + self.seconds
        if turn > now:
            stop.wait(turn - now)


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


def read_data_image(url: str) -> tuple[bytes, str, int, int] | None:
    """Read a picture that was pasted as text (data:image/...). Returns None for any other address."""
    if not url.lower().startswith("data:"):
        return None
    head, _, body = url.partition(",")
    try:
        data = base64.b64decode(body, validate=False) if head.lower().endswith(";base64") else b""
    except ValueError:
        data = b""
    info = image_info(data)
    if not info:
        raise ValueError("This is not a picture the app can read")
    return data, *info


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
        if "/ivd_large_" in url:
            return fetch_image(url.replace("/ivd_large_", "/ivd_med_"))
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
