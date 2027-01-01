"""Stand-ins for Jackett, NZBHydra, qBittorrent and SABnzbd, for the tests and for trying the pages by hand."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any

KEY = "test-key"
GB = 1_000_000_000
INFO = b"d6:lengthi5e4:name5:movie12:piece lengthi16384e6:pieces20:aaaaaaaaaaaaaaaaaaaae"
TORRENT = b"d8:announce10:http://x/y4:info" + INFO + b"e"
TORRENT_HASH = hashlib.sha1(INFO).hexdigest()
MAGNET_HASH = "0123456789abcdef0123456789abcdef01234567"
TORRENTS = [  # title, size, seeders, where the link leads
    ("Example.Movie.13.XXX.2009.DVD9-GRP", 7.9 * GB, 12, "file"),
    ("Example Movie 13 (2009) DVDRip x264", 1.1 * GB, 40, "magnet"),
    ("Example Movie 12 (2008) DVD9", 7.5 * GB, 5, "file"),
    ("Something Else 13 DVD9", 7.5 * GB, 5, "file"),
]
NZBS = [("Studio - Example Movie #13 DVD5", 4.4 * GB, None, "nzb"), ("Example.Movie.13.2009.NTSC.DVDR-GRP", 8.1 * GB, None, "limit")]


class FakeServices(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int = 0) -> None:
        self.calls: list[str] = []
        self.torrents: dict[str, dict[str, Any]] = {}
        self.nzbs: dict[str, dict[str, Any]] = {}
        self.added: list[bytes] = []
        self.logins = 0
        self.session = "s1"
        super().__init__(("127.0.0.1", port), Handler)
        self.url = f"http://127.0.0.1:{self.server_address[1]}"
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def settings(self) -> dict[str, Any]:
        return {
            "jackett": {"url": f"{self.url}/jackett", "api_key": KEY},
            "nzbhydra": {"url": f"{self.url}/hydra", "api_key": KEY},
            "qbittorrent": {"url": f"{self.url}/qbit", "username": "admin", "password": "test-password", "category": "movies"},
            "sabnzbd": {"url": f"{self.url}/sab", "api_key": KEY, "category": "movies"},
        }


class Handler(BaseHTTPRequestHandler):
    server: FakeServices

    def log_message(self, *args: Any) -> None:
        pass

    def answer(self, body: Any, status: int = 200, **headers: str) -> None:
        data = body if isinstance(body, bytes) else body.encode() if isinstance(body, str) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in headers.items():
            self.send_header(name.replace("_", "-"), value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def feed(self, rows: list[Any], source: str) -> None:
        items = "".join(
            f"<item><title>{title}</title><guid>{self.server.url}/{source}/{i}</guid><pubDate>Mon, 05 Jan 2026 10:00:00 +0000</pubDate>"
            f"<comments>https://example.com/details/{i}</comments>"
            + (f"<jackettindexer id='x'>Tracker {i}</jackettindexer>" if source == "jackett" else "<x:attr name='hydraIndexerName' value='Indexer A'/>")
            + f"<enclosure url='{self.server.url}/{source}/dl/{kind}?apikey={KEY}' length='{int(size)}'/>"
            + (f"<x:attr name='seeders' value='{seeders}'/><x:attr name='peers' value='{seeders + 3}'/>" if seeders is not None else "")
            + "</item>"
            for i, (title, size, seeders, kind) in enumerate(rows)
        )
        self.answer(f"<?xml version='1.0' encoding='UTF-8'?><rss xmlns:x='http://torznab.com/schemas/2015/feed'><channel>{items}</channel></rss>")

    def do_GET(self) -> None:  # noqa: N802
        self.handle_call(b"")

    def do_POST(self) -> None:  # noqa: N802
        self.handle_call(self.rfile.read(int(self.headers.get("Content-Length") or 0)))

    def handle_call(self, body: bytes) -> None:
        url = urllib.parse.urlsplit(self.path)
        q = dict(urllib.parse.parse_qsl(url.query))
        self.server.calls.append(self.path)
        _, service, rest = url.path.split("/", 2)
        if rest.startswith("dl/"):
            return self.download(rest[3:])
        if service in ("jackett", "hydra"):
            if q.get("apikey") != KEY:
                return self.answer('<error code="100" description="Invalid API Key"/>', 401)
            if q["t"] == "indexers":
                return self.answer("<indexers><indexer id='a'/><indexer id='b'/></indexers>")
            if q["t"] == "caps":
                return self.answer("<caps/>")
            return self.feed(TORRENTS if service == "jackett" else NZBS, service)
        return self.qbittorrent(rest, q, body) if service == "qbit" else self.sabnzbd(body)

    def download(self, kind: str) -> None:
        if kind == "magnet":
            return self.answer("", 302, Location=f"magnet:?xt=urn:btih:{MAGNET_HASH.upper()}&dn=movie")
        if kind == "limit":
            return self.answer("<error code='501' description='Download limit reached'/>")
        self.answer(TORRENT if kind == "file" else "<?xml version='1.0'?><nzb xmlns='http://www.newzbin.com/DTD/2003/nzb'></nzb>")

    def qbittorrent(self, path: str, q: dict[str, str], body: bytes) -> None:
        path = path.removeprefix("api/v2/")
        if path == "auth/login":
            self.server.logins += 1
            if dict(urllib.parse.parse_qsl(body.decode())) != {"username": "admin", "password": "test-password"}:
                return self.answer("Fails.")
            return self.answer("Ok.", Set_Cookie=f"SID={self.server.session}; path=/")
        if f"SID={self.server.session}" not in (self.headers.get("Cookie") or ""):
            return self.answer("Forbidden", 403)
        if path == "app/version":
            return self.answer("v5.0.2")
        if path == "torrents/categories":
            return self.answer({})
        if path == "torrents/info":
            return self.answer([t for h, t in self.server.torrents.items() if h in q["hashes"].split("|")])
        self.server.added.append(body)
        found = TORRENT_HASH if TORRENT in body else MAGNET_HASH
        self.server.torrents[found] = {"hash": found, "state": "downloading", "progress": 0.42, "eta": 1500}
        self.answer("Ok.")

    def sabnzbd(self, body: bytes) -> None:
        if (self.headers.get("Content-Type") or "").startswith("multipart"):
            q = {k.decode(): v.decode() for k, v in re.findall(rb'name="(\w+)"\r\n\r\n([^\r]*)\r\n', body)}
        else:
            q = dict(urllib.parse.parse_qsl(body.decode()))
        if q.get("apikey") != KEY:
            return self.answer({"status": False, "error": "API Key Incorrect"})
        if q["mode"] == "get_cats":
            return self.answer({"categories": ["*", "movies"]})
        if q["mode"] == "addfile":
            self.server.added.append(body)
            self.server.nzbs["SABnzbd_nzo_1"] = {"nzo_id": "SABnzbd_nzo_1", "status": "Downloading", "percentage": "30", "timeleft": "0:12:00"}
            return self.answer({"status": True, "nzo_ids": ["SABnzbd_nzo_1"]})
        slots = [s for s in self.server.nzbs.values() if (s["status"] in ("Downloading", "Queued")) == (q["mode"] == "queue")]
        self.answer({q["mode"]: {"slots": slots}})
