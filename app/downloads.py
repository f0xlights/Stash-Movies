"""Search for wanted movies in Jackett and NZBHydra, and send the chosen release to qBittorrent or SABnzbd.

The addresses of the releases contain the API keys of the indexers, so they stay on the server: the page
only gets an id for each one.
"""

from __future__ import annotations

import base64
import hashlib
import re
import threading
import time
import urllib.parse
from collections import OrderedDict
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from typing import Any

import requests
from lxml import etree

from .db import Database
from .logger import log
from .matching import parse_title, score_title
from .scanner import DVD5_MAX_BYTES, DVD9_MAX_BYTES

NAMES = {"jackett": "Jackett", "nzbhydra": "NZBHydra", "qbittorrent": "qBittorrent", "sabnzbd": "SABnzbd"}
SOURCES = {"jackett": "torrent", "nzbhydra": "nzb"}
CLIENTS = {"torrent": "qbittorrent", "nzb": "sabnzbd"}
SECRETS = ("api_key", "password")
FIELDS = {
    "jackett": ("url", "api_key"),
    "nzbhydra": ("url", "api_key"),
    "qbittorrent": ("url", "api_key", "username", "password", "category"),
    "sabnzbd": ("url", "api_key", "category"),
}
ADULT_CATEGORY = "6000"
SEARCH_TIMEOUT = 100  # both ask all of their indexers before they answer
TIMEOUT = 20
MAX_FILE_BYTES = 64 * 1024 * 1024  # of a .torrent or .nzb file
KEPT_RELEASES = 3000
REFRESH_SECONDS = 30
MISSING_AFTER = timedelta(minutes=2)  # a client may need a moment to list a new download
MAX_DISCS = 4  # of one movie, with its extras. Anything larger is a collection
USABLE_SCORE = 80  # the same title, in a release without a year


class ServiceError(RuntimeError):
    """What went wrong with a service, in words that never contain its address with the API key."""


# ---------- Settings ----------
def clean_url(text: str, name: str) -> str:
    """The base address of a service, also from the address of one of its pages or feeds."""
    url = str(text or "").strip()
    if not url:
        return ""
    if "://" not in url:
        url = f"http://{url}"
    try:
        parts = urllib.parse.urlsplit(url)
        valid = parts.scheme in ("http", "https") and parts.hostname and not parts.username and (parts.port or 1)
    except ValueError:
        valid = False
    if not valid or re.search(r"\s", url):
        raise ValueError(f"Enter the address of {name}, for example http://192.168.0.10:8080")
    path = re.split(r"/(?:UI|api)(?:/|$)", parts.path)[0].rstrip("/")
    return f"{parts.scheme}://{parts.netloc}{path}"


def checked_settings(body: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    """Validate the form. A saved key or password stays unless a new one is typed or the service is removed."""
    out = {}
    for service, fields in FIELDS.items():
        old = saved.get(service) or {}
        if not isinstance(body.get(service), dict):
            out[service] = old
            continue
        new = {f: str(body[service].get(f) or "").strip() for f in fields}
        new["url"] = clean_url(new["url"], NAMES[service])
        for secret in SECRETS:
            if secret in fields and not new[secret] and new["url"]:
                new[secret] = old.get(secret, "")
        if service == "qbittorrent":
            if body[service].get("login") == "key":
                new["username"] = new["password"] = ""
            else:
                new["api_key"] = ""
                new["password"] = new["password"] if new["username"] else ""
        out[service] = new
    return out


def public_settings(saved: dict[str, Any]) -> dict[str, Any]:
    out = {}
    for service, fields in FIELDS.items():
        values = saved.get(service) or {}
        shown = {f: values.get(f, "") for f in fields if f not in SECRETS}
        out[service] = {**shown, **{f"has_{f}": bool(values.get(f)) for f in fields if f in SECRETS}}
    return out


def _service(db: Database, service: str) -> dict[str, Any]:
    values = db.get_settings()["downloads"].get(service) or {}
    if not values.get("url"):
        raise ServiceError(f"Set up {NAMES[service]} in Settings, under Downloads")
    return values


# ---------- Requests ----------
def _session() -> requests.Session:
    session = requests.Session()
    session.trust_env = False  # these services are in the local network, never behind the proxy
    return session


def _call(service: str, method: str, url: str, session: requests.Session | None = None, **kwargs: Any) -> requests.Response:
    """A request whose errors do not repeat the address, because it contains the API key."""
    name, timeout = NAMES[service], kwargs.pop("timeout", TIMEOUT)
    try:
        return (session or _session()).request(method, url, timeout=timeout, **kwargs)
    except requests.exceptions.SSLError:
        raise ServiceError(f"The certificate of {name} is not valid. Use its http:// address") from None
    except requests.Timeout:
        raise ServiceError(f"{name} did not answer within {timeout} seconds") from None
    except (requests.RequestException, ValueError):
        parts = urllib.parse.urlsplit(url)
        raise ServiceError(f"{name} does not answer at {parts.scheme}://{parts.netloc}") from None


def _feed(service: str, values: dict[str, Any], params: dict[str, Any], timeout: int = TIMEOUT) -> Any:
    """The answer of Jackett or NZBHydra, as XML."""
    path = "/api/v2.0/indexers/all/results/torznab/api" if service == "jackett" else "/api"
    res = _call(service, "GET", values["url"] + path, params={"apikey": values["api_key"], **params}, timeout=timeout)
    try:
        root = etree.fromstring(res.content, etree.XMLParser(resolve_entities=False, no_network=True, recover=True))
    except (etree.XMLSyntaxError, ValueError):
        root = None
    if root is not None and root.tag == "error":
        raise ServiceError(f"{NAMES[service]}: {root.get('description') or 'error ' + str(root.get('code'))}")
    if res.status_code in (401, 403):
        raise ServiceError(f"{NAMES[service]} refused the API key")
    if not res.ok:
        raise ServiceError(f"{NAMES[service]} answered with HTTP {res.status_code}")
    if root is None or root.tag not in ("rss", "caps", "indexers"):
        raise ServiceError(f"The answer does not come from {NAMES[service]}. Check the address and the API key")
    return root


# ---------- Release names ----------
_RIP = re.compile(r"\b(?:(?:dvd|bd|br|web|hd|vhs)-?rip|web-?dl|web|[xh] ?26[45]|hevc|xvid|divx|(?:2160|1080|720|576|540|480)p|mp4|mkv|avi|wmv)\b", re.I)
_BLURAY = re.compile(r"\b(?:bd ?(?:25|50|66|100)|bdmv|complete (?:uhd )?blu-?ray|(?:full|untouched) blu-?ray)\b", re.I)
_DVD = re.compile(r"\b(?:dvd-?r|dvd|iso|video ts|ntsc|untouched)\b", re.I)
_END_OF_TITLE = re.compile(
    r"[\s(\[-]+(?:(?P<year>(?:19[5-9]|20[0-4])\d)\b|(?:xxx|dvd(?:-?rip|-?r|[59]|scr)?|(?:bd|br|web|hd|vhs)-?rip|bdmv|web-?dl|(?:complete|full|untouched) "
    r"|blu-?ray|(?:2160|1080|720|576|540|480)p|[xh] ?26[45]|hevc|xvid|divx|mpeg-?2|ntsc|iso|mp4|mkv|avi|wmv|split scenes?)\b)",
    re.I,
)


def read_name(name: str) -> tuple[list[str], int | None]:
    """The titles a release name can stand for, and its year: "Studio.-.Title.13.XXX.2009.DVD9-GRP"."""
    text = re.sub(r"[._\s]+", " ", name).strip()
    text = re.sub(r"^(?:\[[^\]]*\]\s*)+", "", text) or text
    end = _END_OF_TITLE.search(text, 1)
    years = [m.group("year") for m in _END_OF_TITLE.finditer(text, 1) if m.group("year")]
    title = (text[: end.start()] if end else text).strip(" -([")
    parts = re.split(r"\s+-\s+", title)
    titles = [title, *(" - ".join(parts[i:]) for i in range(1, len(parts)))]
    return [t for t in titles if t], int(years[0]) if years else None


def read_format(name: str, size: int, nzb: bool = False) -> str:
    """BD | DVD9 | DVD5 | DVD | Rip, or nothing when the name does not say it."""
    text = re.sub(r"[._\s]+", " ", name)
    if _BLURAY.search(text):
        return "BD"
    for disc in ("DVD9", "DVD5"):
        if re.search(rf"\b{disc[:3]}-?{disc[3]}\b", text, re.I):
            return disc
    if _RIP.search(text):
        return "Rip"
    if not _DVD.search(text):
        return ""
    if not size or size > DVD9_MAX_BYTES * 1.15:
        return "DVD"
    if size <= DVD5_MAX_BYTES:
        return "DVD5"
    # Posts are about a tenth larger than the files in them
    return "DVD" if nzb and size <= DVD5_MAX_BYTES * 1.15 else "DVD9"


def judge(release: dict[str, Any], movie: dict[str, Any]) -> dict[str, Any]:
    """Compare a release with the wanted movie: what speaks against it, and its place in the list."""
    titles, year = read_name(release["title"])
    wanted_year, target, size = movie.get("year"), movie.get("wanted") or "Any DVD", release["size_bytes"]
    score = max((score_title(t, year, movie["title"], wanted_year) for t in titles), default=0)
    ours, notes = parse_title(movie["title"]), []
    volumes = [p.number for p in map(parse_title, titles) if "".join(p.words) == "".join(ours.words)]
    if score < USABLE_SCORE:
        words = " ".join([*ours.words, *([str(ours.number)] if ours.number else [])])
        text = " ".join(re.findall(r"[a-z0-9]+", release["title"].lower().replace("'", "")))
        pack = re.search(r"(\d{1,3}) ?(?:-|to|thru) ?(\d{1,3})\b", " ".join(titles[:1]), re.I)
        if pack and ours.number and int(pack.group(1)) <= ours.number <= int(pack.group(2)) and f" {' '.join(ours.words)} " in f" {text} ":
            score = 60
            notes.append(f"Volumes {pack.group(1)} to {pack.group(2)}")
        elif volumes and ours.number not in volumes and score < 60:
            notes.append(f"Volume {volumes[0]}" if volumes[0] else "No volume number")
        elif year and wanted_year and abs(year - int(wanted_year)) > 1 and volumes:
            notes.append(f"Year {year} instead of {wanted_year}")
        elif score >= 60 or f" {words} " in f" {text} ":
            score = max(score, 60)
            notes.append("Check the title")
        else:
            notes.append("Another title")
    title_level = 2 if score >= USABLE_SCORE else 1 if score >= 60 else 0

    kind, problem, info = release["format"], "", ""
    several_discs = size > DVD9_MAX_BYTES * 1.15
    if kind == "Rip":
        problem = "Not a full DVD"
    elif kind != "BD":
        if several_discs and (not kind or size > DVD9_MAX_BYTES * 1.15 * MAX_DISCS):
            problem = "Larger than one DVD"
        elif target == "DVD9" and (kind == "DVD5" or 0 < size <= DVD5_MAX_BYTES):
            problem = "Too small for a DVD9" if kind != "DVD5" else "DVD5, not DVD9"
        elif not kind and 0 < size < 2_000_000_000:
            problem = "Small for a full DVD"
        elif several_discs:
            info = "Several discs"
    if problem:
        notes.append(problem)
    dead = release["protocol"] == "torrent" and release["seeders"] == 0
    if dead:
        notes.append("No seeders")
    rank = title_level * 10 + (0 if problem else 4) + (2 if kind and not problem else 0) - (3 if dead else 0)
    return {"notes": notes, "info": info, "rank": rank, "suitable": title_level == 2 and not problem and not dead}


# ---------- Search ----------
_releases: OrderedDict[str, dict[str, Any]] = OrderedDict()  # found lately, with their private addresses
_releases_lock = threading.Lock()


def _number(text: Any) -> int | None:
    try:
        return max(0, int(float(text)))
    except (TypeError, ValueError, OverflowError):
        return None


def _web_link(url: str) -> str:
    """A page to show, unless its address is private."""
    return url if re.match(r"https?://", url, re.I) and not re.search(r"api_?key|passkey|token|/getnzb|[?&]r=", url, re.I) else ""


def _read_item(item: Any, source: str) -> dict[str, Any] | None:
    attrs: dict[str, str] = {}
    for node in item.iterchildren():
        if isinstance(node.tag, str) and etree.QName(node).localname == "attr" and node.get("name"):
            attrs.setdefault(node.get("name").lower(), node.get("value") or "")
    text = lambda tag: (item.findtext(tag) or "").strip()
    enclosure = item.find("enclosure")
    length = enclosure.get("length") if enclosure is not None else None
    link = (enclosure.get("url") if enclosure is not None else "") or text("link")
    magnet = attrs.get("magneturl", "")
    title, link = text("title"), link or magnet
    if not title or not re.match(r"https?://|magnet:", link, re.I):
        return None
    protocol = SOURCES[source]
    size = next((n for n in map(_number, (attrs.get("size"), text("size"), length)) if n), 0)
    try:
        date = parsedate_to_datetime(attrs.get("usenetdate") or text("pubDate"))
        published = (date if date.tzinfo else date.replace(tzinfo=timezone.utc)).astimezone(timezone.utc).isoformat()
    except (TypeError, ValueError, OverflowError):
        published = ""
    guid = text("guid") or link
    return {
        "id": hashlib.sha256(f"{source}\n{guid}\n{title}".encode()).hexdigest()[:20],
        "title": title,
        "protocol": protocol,
        "indexer": text("jackettindexer") or attrs.get("hydraindexername") or text("indexer") or NAMES[source],
        "size_bytes": size,
        "seeders": _number(attrs.get("seeders")) if protocol == "torrent" else None,
        "peers": _number(attrs.get("peers")) if protocol == "torrent" else None,
        "grabs": _number(attrs.get("grabs") or text("grabs")),
        "published": published,
        "page": _web_link(text("comments")),
        "format": read_format(title, size, protocol == "nzb"),
        "_link": link,
        "_magnet": magnet if magnet.lower().startswith("magnet:") else "",
    }


def search(db: Database, movie: dict[str, Any], source: str, query: str, all_categories: bool = False) -> list[dict[str, Any]]:
    """Ask one source for a text, and compare what it finds with the movie."""
    values = _service(db, source)
    query = " ".join(re.sub(r"[^\w\s'&-]+", " ", query).split())
    if not query:
        raise ServiceError("Type what to search for")
    params = {"t": "search", "q": query, **({} if all_categories else {"cat": ADULT_CATEGORY})}
    if source == "nzbhydra":
        params["limit"] = 100
    found = {}
    for item in _feed(source, values, params, SEARCH_TIMEOUT).iter("item"):
        release = _read_item(item, source)
        if release:
            found[release["id"]] = release
    with _releases_lock:
        for key, release in found.items():
            _releases[key] = release
            _releases.move_to_end(key)
        while len(_releases) > KEPT_RELEASES:
            _releases.popitem(last=False)
    grabbed = {d["release_id"]: d["status"] for d in reversed(db.list_downloads(movie["id"]))}
    log("INFO", "downloads", f"{NAMES[source]}: {len(found)} result(s) for '{query}'")
    return [
        {**{k: v for k, v in r.items() if not k.startswith("_")}, **judge(r, movie), "grabbed": grabbed.get(r["id"], "")}
        for r in found.values()
    ]


# ---------- Torrent files ----------
def _skip(data: bytes, i: int, depth: int = 0) -> int:
    """The position after the bencoded value at i."""
    if depth > 50:
        raise ValueError("nested too deeply")
    kind = data[i : i + 1]
    if kind == b"i":
        return data.index(b"e", i) + 1
    if kind in (b"d", b"l"):
        i += 1
        while data[i : i + 1] != b"e":
            i = _skip(data, i, depth + 1)
        return i + 1
    colon = data.index(b":", i, i + 12)
    end = colon + 1 + int(data[i:colon])
    if end > len(data):
        raise ValueError("cut off")
    return end


def torrent_hashes(data: bytes) -> list[str]:
    """The ids qBittorrent can give to a .torrent file, which depend on its version for hybrid torrents."""
    if data[:1] != b"d":
        raise ValueError("not a torrent")
    i = 1
    while data[i : i + 1] != b"e":
        start = data.index(b":", i, i + 12) + 1
        value = _skip(data, i)
        key, end = data[start:value], _skip(data, value)
        if key == b"info":
            info = data[value:end]
            hashes = [hashlib.sha1(info).hexdigest()] if b"6:pieces" in info else []
            return hashes + ([hashlib.sha256(info).hexdigest()[:40]] if b"12:meta versioni2e" in info else [])
        i = end
    raise ValueError("no info")


def magnet_hashes(magnet: str) -> list[str]:
    out = []
    for topic in urllib.parse.parse_qs(urllib.parse.urlsplit(magnet).query).get("xt", []):
        kind, _, value = topic.removeprefix("urn:").partition(":")
        if kind == "btih" and re.fullmatch(r"[0-9a-fA-F]{40}", value):
            out.append(value.lower())
        elif kind == "btih" and re.fullmatch(r"[A-Za-z2-7]{32}", value):
            out.append(base64.b32decode(value.upper()).hex())
        elif kind == "btmh" and re.fullmatch(r"1220[0-9a-fA-F]{64}", value):
            out.append(value[4:44].lower())
    return out


def _fetch(source: str, url: str) -> bytes | str:
    """The .torrent or .nzb file of a release, or the magnet link its address leads to."""
    session = _session()
    for _ in range(6):
        if url.lower().startswith("magnet:"):
            return url
        if not re.match(r"https?://", url, re.I):
            break
        with _call(source, "GET", url, session, timeout=60, allow_redirects=False, stream=True) as res:
            if res.is_redirect:
                url = urllib.parse.urljoin(url, res.headers["Location"])
                continue
            if not res.ok:
                raise ServiceError(f"The indexer did not give the file (HTTP {res.status_code}). Try another release")
            data = b""
            try:
                for chunk in res.iter_content(256 * 1024):
                    data += chunk
                    if len(data) > MAX_FILE_BYTES:
                        raise ServiceError("The file of this release is too large")
            except requests.RequestException:
                raise ServiceError("The file of this release was cut off. Try again") from None
            return data
    raise ServiceError("The indexer did not give the file. Try another release")


# ---------- qBittorrent ----------
_logins: dict[tuple[str, ...], requests.Session] = {}


def _qbittorrent(values: dict[str, Any], method: str, path: str, **kwargs: Any) -> requests.Response:
    login = tuple(values.get(k, "") for k in ("url", "username", "password", "api_key"))
    for fresh in (False, True):
        session = None if fresh else _logins.get(login)
        if session is None:
            session = _session()
            session.headers["Referer"] = values["url"]  # it refuses requests that seem to come from another site
            if values.get("api_key"):
                session.headers["Authorization"] = f"Bearer {values['api_key']}"
            elif values.get("username"):
                data = {"username": values["username"], "password": values.get("password", "")}
                res = _call("qbittorrent", "POST", f"{values['url']}/api/v2/auth/login", session, data=data)
                if res.status_code == 403:
                    raise ServiceError("qBittorrent has blocked this app after too many wrong passwords. Restart it, or wait")
                if res.status_code == 401 or res.text.strip() == "Fails.":
                    raise ServiceError("qBittorrent refused the user name or password")
                if not res.ok:
                    raise ServiceError(f"qBittorrent answered with HTTP {res.status_code}. Check the address")
            _logins.clear()
            _logins[login] = session
        res = _call("qbittorrent", method, f"{values['url']}/api/v2/{path}", session, **kwargs)
        if res.status_code not in (401, 403):
            return res
    raise ServiceError("qBittorrent refused the login. Check the user name and password, or the API key")


def _qbittorrent_json(values: dict[str, Any], path: str, **kwargs: Any) -> Any:
    res = _qbittorrent(values, "GET", path, **kwargs)
    try:
        if res.ok:
            return res.json()
    except ValueError:
        pass
    raise ServiceError(f"The answer does not come from qBittorrent (HTTP {res.status_code}). Check the address")


def _torrents(values: dict[str, Any], hashes: list[str]) -> list[dict[str, Any]]:
    return _qbittorrent_json(values, "torrents/info", params={"hashes": "|".join(hashes)}) if hashes else []


def _add_torrent(values: dict[str, Any], release: dict[str, Any], content: bytes | str) -> str:
    """Returns the possible ids of the torrent, separated by |."""
    if isinstance(content, str):
        hashes, kwargs = magnet_hashes(content), {"files": {"urls": (None, content)}}
    else:
        try:
            hashes = torrent_hashes(content)
        except (ValueError, IndexError):
            hashes = []
        kwargs = {"files": {"torrents": (_file_name(release["title"], "torrent"), content, "application/x-bittorrent")}}
    if not hashes:
        raise ServiceError("The indexer did not give a torrent. Try another release")
    if _torrents(values, hashes):
        return "|".join(hashes)  # already there, for example for another movie of the same pack
    data = {"category": values["category"]} if values.get("category") else {}
    res = _qbittorrent(values, "POST", "torrents/add", data=data, **kwargs)
    if (not res.ok or res.text.strip() == "Fails.") and not _torrents(values, hashes):
        raise ServiceError("qBittorrent did not accept the torrent")
    return "|".join(hashes)


_QBITTORRENT_STATES = {
    "error": "Error", "missingFiles": "Its files are missing", "metaDL": "Getting the file list", "forcedMetaDL": "Getting the file list",
    "stalledDL": "Waiting for seeders", "queuedDL": "In the queue", "pausedDL": "Paused", "stoppedDL": "Paused",
    "checkingDL": "Checking", "checkingResumeData": "Checking", "allocating": "Preparing", "moving": "Moving",
}


def _torrent_status(torrent: dict[str, Any]) -> dict[str, Any]:
    state, progress = str(torrent.get("state") or ""), float(torrent.get("progress") or 0)
    status = "failed" if state in ("error", "missingFiles") else "completed" if state.endswith("UP") else "downloading"
    detail = _QBITTORRENT_STATES.get(state, "")
    eta = _number(torrent.get("eta"))
    if state in ("downloading", "forcedDL") and eta and eta < 8640000:  # which means never
        detail = f"{_duration(eta)} left"
    return {"status": status, "progress": 100 if status == "completed" else min(99, int(progress * 100)), "detail": detail}


def _duration(seconds: int) -> str:
    minutes = max(1, round(seconds / 60))
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60} min"


# ---------- SABnzbd ----------
def _sabnzbd(values: dict[str, Any], mode: str, files: Any = None, **params: Any) -> dict[str, Any]:
    data = {"mode": mode, "output": "json", "apikey": values["api_key"], **params}
    res = _call("sabnzbd", "POST", f"{values['url']}/api", data=data, files=files, timeout=60 if files else TIMEOUT)
    try:
        answer = res.json()
    except ValueError:
        answer = None
    error = answer.get("error") if isinstance(answer, dict) else res.text[:200] if res.status_code in (401, 403) else ""
    if error:
        raise ServiceError(f"SABnzbd: {str(error).replace(values['api_key'] or chr(0), '***')}")
    if not res.ok or not isinstance(answer, dict):
        raise ServiceError(f"The answer does not come from SABnzbd (HTTP {res.status_code}). Check the address")
    return answer


def _add_nzb(values: dict[str, Any], release: dict[str, Any], content: bytes | str) -> str:
    if isinstance(content, str) or b"<nzb" not in content[:4096].lower():
        raise ServiceError("The indexer did not give an NZB file. Its daily limit may be used up, or try another release")
    files = {"name": (_file_name(release["title"], "nzb"), content, "application/x-nzb")}
    answer = _sabnzbd(values, "addfile", files, **({"cat": values["category"]} if values.get("category") else {}))
    ids = answer.get("nzo_ids") or []
    if answer.get("status") is False or not ids:
        raise ServiceError("SABnzbd did not accept the NZB file. It may already have it")
    return str(ids[0])


def _nzb_statuses(values: dict[str, Any], ids: list[str]) -> dict[str, dict[str, Any]]:
    out, wanted = {}, ",".join(ids)
    for slot in _sabnzbd(values, "queue", nzo_ids=wanted, limit=500).get("queue", {}).get("slots", []):
        state, left = str(slot.get("status") or ""), str(slot.get("timeleft") or "")
        detail = f"{left} left" if state == "Downloading" and left.strip("0:") else "" if state == "Downloading" else "In the queue" if state == "Queued" else state
        out[slot.get("nzo_id")] = {"status": "downloading", "progress": min(99, _number(slot.get("percentage")) or 0), "detail": detail}
    if set(ids) - set(out):  # also while it is unpacked
        for slot in _sabnzbd(values, "history", nzo_ids=wanted, limit=500).get("history", {}).get("slots", []):
            state = str(slot.get("status") or "")
            if state == "Completed":
                found = {"status": "completed", "progress": 100, "detail": ""}
            elif state == "Failed":
                found = {"status": "failed", "progress": 0, "detail": str(slot.get("fail_message") or "")[:300]}
            else:
                found = {"status": "downloading", "progress": 99, "detail": state}
            out.setdefault(slot.get("nzo_id"), found)
    return out


def _file_name(title: str, ext: str) -> str:
    name = title.encode("ascii", "ignore").decode()
    return (re.sub(r'[\\/:*?"<>|\x00-\x1f]+', " ", name).strip(" .")[:180] or "release") + f".{ext}"


# ---------- Downloads ----------
_grab_lock = threading.Lock()
_refresh_lock = threading.Lock()
_last_refresh = 0.0
_problems: dict[str, str] = {}  # the clients that did not answer the last time


def grab(db: Database, movie: dict[str, Any], release_id: str) -> dict[str, Any]:
    """Send a release found before to its client. The file is fetched here, as the client may not reach the indexer."""
    with _releases_lock:
        release = _releases.get(release_id)
    if not release:
        raise ServiceError("This result has expired. Search again")
    client = CLIENTS[release["protocol"]]
    values = _service(db, client)
    source = next(s for s, protocol in SOURCES.items() if protocol == release["protocol"])
    with _grab_lock:  # a second click finds the first one's download
        for d in db.list_downloads(movie["id"]):
            if d["release_id"] == release_id and d["status"] == "downloading":
                return d
        try:
            content = _fetch(source, release["_link"])
        except ServiceError:
            if not release["_magnet"]:
                raise
            content = release["_magnet"]
        client_id = (_add_torrent if client == "qbittorrent" else _add_nzb)(values, release, content)
        row = db.add_download(movie["id"], release, client_id)
    log("INFO", "downloads", f"Sent '{release['title']}' to {NAMES[client]} for '{movie['title']}'")
    return row


def refresh(db: Database, max_age: float = 0) -> dict[str, str]:
    """Ask the clients about the downloads that are not finished. Returns the clients with a problem."""
    global _last_refresh
    with _refresh_lock:
        if max_age and time.monotonic() - _last_refresh < max_age:
            return dict(_problems)
        active = [d for d in db.list_downloads() if d["status"] == "downloading"]
        _problems.clear()
        for protocol, client in CLIENTS.items():
            rows = [d for d in active if d["protocol"] == protocol]
            if not rows:
                continue
            try:
                found = _statuses(client, _service(db, client), rows)
            except ServiceError as exc:
                _problems[client] = str(exc)
                continue
            for row in rows:
                new = found.get(row["id"])
                if new is None:
                    age = datetime.now(timezone.utc) - datetime.fromisoformat(row["created_at"])
                    if age < MISSING_AFTER:
                        continue
                    new = {"status": "removed", "progress": row["progress"], "detail": f"No longer in {NAMES[client]}"}
                db.update_download(row["id"], **new)
                if new["status"] != "downloading":
                    level = "ERROR" if new["status"] == "failed" else "INFO"
                    log(level, "downloads", f"'{row['title']}' {new['status']}" + (f": {new['detail']}" if new["detail"] else ""))
        _last_refresh = time.monotonic()
        return dict(_problems)


def _statuses(client: str, values: dict[str, Any], rows: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    if client == "sabnzbd":
        found = _nzb_statuses(values, [d["client_id"] for d in rows])
        return {d["id"]: found[d["client_id"]] for d in rows if d["client_id"] in found}
    torrents = {str(t.get("hash")).lower(): t for t in _torrents(values, [h for d in rows for h in d["client_id"].split("|")])}
    out = {}
    for d in rows:
        torrent = next((torrents[h] for h in d["client_id"].split("|") if h in torrents), None)
        if torrent:
            out[d["id"]] = _torrent_status(torrent)
    return out


def start_refresher(db: Database) -> None:
    def run() -> None:
        while True:
            time.sleep(REFRESH_SECONDS)
            try:
                refresh(db, REFRESH_SECONDS / 2)
            except Exception as exc:
                log("WARN", "downloads", f"The downloads could not be checked: {exc}")

    threading.Thread(target=run, name="downloads", daemon=True).start()


# ---------- Test ----------
def test_service(db: Database, service: str) -> str:
    """Connect with the saved settings. Returns what was found."""
    values = _service(db, service)
    if service == "jackett":
        count = len(_feed(service, values, {"t": "indexers", "configured": "true"}).findall("indexer"))
        if not count:
            raise ServiceError("Connected, but Jackett has no indexers yet. Add them in Jackett")
        return f"Connected, {count} indexer{'s' if count > 1 else ''}"
    if service == "nzbhydra":
        _feed(service, values, {"t": "caps"})
        return "Connected"
    category = values.get("category")
    if service == "qbittorrent":
        version = _qbittorrent(values, "GET", "app/version")
        if not version.ok or not re.match(r"v?\d", version.text):
            raise ServiceError("The answer does not come from qBittorrent. Check the address")
        known = not category or category in _qbittorrent_json(values, "torrents/categories")
        return f"Connected, {version.text.strip()[:20]}" + ("" if known else f'. The category "{category}" is created with the first download')
    known = _sabnzbd(values, "get_cats").get("categories") or []
    if category and category not in known:
        raise ServiceError(f'Connected, but SABnzbd has no category "{category}". Create it there, or its default folder is used')
    return "Connected"
