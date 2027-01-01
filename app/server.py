"""HTTP server & REST API for Stash-Movies."""

from __future__ import annotations

import io
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import tempfile
import urllib.parse
from datetime import datetime
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from . import APP_NAME, __version__, downloads, identify, labels, maintenance, net
from .autoscrape import AutoScraper, cache_cover, run_scan, save_back_cover
from .bluray import BlurayImage
from .db import MISSING_KINDS, Database, DuplicateMovieError
from .disc import open_disc
from .dvd import DvdImage
from .image_search import COVER_ORDER, PROXY_ONLY, download_cover_image, fetch_image, save_cover, search_cover_images, test_sites
from .logger import clear_logs, dismiss_task, finish_task, get_logs, get_tasks, log, start_task, visible_tasks
from .matching import parse_title
from .repo_scrapers import (
    check_repo_updates,
    install_repo_scraper,
    list_repo_scrapers,
    parse_github_repo_url,
)
from .scrapers import (
    fetch_movie_details,
    fetch_movie_preview,
    fetch_performer_details,
    fetch_performer_preview,
    search_movies,
    search_performers,
    test_scraper,
)
from .transcode import (
    SPRITE_COLS,
    SPRITE_ROWS,
    cached_preview,
    gpu_args,
    preview_file,
    previews_enabled,
    probe_file,
    stream_mp4,
)

DEFAULT_DVD_SECONDS = 5400.0
STATIC_DIR = Path(__file__).resolve().parent.parent / "web"


def _json_bytes(obj: Any) -> bytes:
    return json.dumps(obj, ensure_ascii=False).encode("utf-8")


def _safe_child(base: Path, target: str) -> Path | None:
    try:
        resolved_base = base.resolve()
        resolved = Path(target).resolve()
        if resolved == resolved_base or resolved_base in resolved.parents:
            return resolved
    except OSError:
        pass
    return None


def _public_scraper(row: dict[str, Any] | None) -> dict[str, Any] | None:
    """API keys stay on the server: the page only needs to know whether one is saved."""
    if row is None:
        return None
    return {**{k: v for k, v in row.items() if k != "api_key"}, "has_api_key": bool(row.get("api_key"))}


def _public_settings(settings: dict[str, Any]) -> dict[str, Any]:
    proxy = settings["proxy"]
    shown = {k: v for k, v in proxy.items() if k != "password"}
    return {
        **settings,
        "proxy": {**shown, "has_password": bool(proxy.get("password"))},
        "downloads": downloads.public_settings(settings["downloads"]),
    }


def _public_download(row: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in row.items() if k != "client_id"}


def _int(text: str, default: int = 0) -> int:
    return int(text) if text.isdigit() else default


def _checked_proxy(body: dict[str, Any], saved: dict[str, Any]) -> dict[str, Any]:
    """Validate the proxy form. The saved password is kept unless a new one or an empty user name is sent."""
    host = str(body.get("host") or "").strip()
    host = re.sub(r"^\w+://", "", host).rstrip("/")
    port = _int(str(body.get("port") or "").strip())
    enabled = bool(body.get("enabled"))
    if re.search(r"[\s/@?#]", host) or (enabled and not host):
        raise ValueError("Enter the proxy host, for example 192.168.0.10 or proxy.example.com")
    if port > 65535 or (enabled and not port):
        raise ValueError("Enter a proxy port between 1 and 65535")
    username = str(body.get("username") or "").strip()
    return {
        "enabled": enabled,
        "type": "socks5" if body.get("type") == "socks5" else "http",
        "host": host,
        "port": port,
        "username": username,
        "password": (str(body.get("password") or "") or saved.get("password", "")) if username else "",
        "scope": "all" if body.get("scope") == "all" else "restricted",
    }


class _Download(io.RawIOBase):
    """Response body as a file, in chunks if the client supports them."""

    def __init__(self, wfile: Any, chunked: bool) -> None:
        self._wfile, self._chunked = wfile, chunked

    def writable(self) -> bool:
        return True

    def write(self, data: Any) -> int:
        size = len(data)
        if size:
            self._wfile.write(b"%x\r\n%b\r\n" % (size, bytes(data)) if self._chunked else data)
        return size


class AppServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], db: Database, media_dir: Path) -> None:
        self.db = db
        self.media_dir = media_dir
        self.scraper = AutoScraper(db)
        db.apply_proxy()
        super().__init__(server_address, Handler)


class Handler(BaseHTTPRequestHandler):
    server: AppServer

    def log_message(self, fmt: str, *args: Any) -> None:  # quieter logs
        pass

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = _json_bytes(payload)
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _serve_file(self, path: Path, content_type: str | None = None, as_attachment: bool = False, cache: str = "no-cache") -> None:
        if not path.exists() or not path.is_file():
            self._send_json({"error": "File not found"}, 404)
            return
        st = path.stat()
        size = st.st_size
        etag = f'"{st.st_mtime_ns:x}-{size:x}"'
        if self.headers.get("If-None-Match") == etag and not as_attachment:
            self.send_response(HTTPStatus.NOT_MODIFIED)
            self.send_header("ETag", etag)
            self.send_header("Cache-Control", cache)
            self.end_headers()
            return
        ctype = content_type or mimetypes.guess_type(str(path))[0] or "application/octet-stream"
        range_header = self.headers.get("Range")

        if range_header and not as_attachment:
            m = re.match(r"bytes=(\d*)-(\d*)", range_header)
            if m:
                start = int(m.group(1)) if m.group(1) else 0
                end = int(m.group(2)) if m.group(2) else size - 1
                end = min(end, size - 1)
                if start >= size or start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
                chunk_len = end - start + 1
                self.send_response(HTTPStatus.PARTIAL_CONTENT)
                self.send_header("Content-Type", ctype)
                self.send_header("Accept-Ranges", "bytes")
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
                self.send_header("Content-Length", str(chunk_len))
                self.end_headers()
                with open(path, "rb") as f:
                    f.seek(start)
                    remaining = chunk_len
                    while remaining > 0:
                        buf = f.read(min(65536, remaining))
                        if not buf:
                            break
                        self.wfile.write(buf)
                        remaining -= len(buf)
                return

        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype)
        self.send_header("Accept-Ranges", "bytes")
        self.send_header("Content-Length", str(size))
        self.send_header("Cache-Control", cache)
        self.send_header("ETag", etag)
        if as_attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        with open(path, "rb") as f:
            while True:
                buf = f.read(65536)
                if not buf:
                    break
                self.wfile.write(buf)

    # ---------- Backups ----------
    def _send_full_backup(self) -> None:
        """Send the zip file while it is written, because a second copy of all images may not fit on the disk."""
        chunked = self.request_version == "HTTP/1.1"
        if chunked:  # lets the browser notice an interrupted download
            self.protocol_version = "HTTP/1.1"
        self.close_connection = True
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "application/zip")
        self.send_header("Content-Disposition", f'attachment; filename="stash_movies_full_{datetime.now():%Y%m%d-%H%M%S}.zip"')
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        if chunked:
            self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        out = io.BufferedWriter(_Download(self.wfile, chunked), 256 * 1024)
        try:
            self.server.db.write_full_backup(out)
            out.flush()
            if chunked:
                self.wfile.write(b"0\r\n\r\n")
            log("INFO", "backup", "Full backup downloaded")
        except (BrokenPipeError, ConnectionResetError):
            pass  # the download was cancelled
        except Exception as exc:
            log("ERROR", "backup", f"The full backup is not complete: {exc}")

    @staticmethod
    def _check_idle() -> None:
        running = [t["name"] for t in get_tasks() if t["status"] == "running"]
        if running:
            raise ValueError(f"{running[0]} is running. Wait until it ends, or stop it, and try again")

    def _restore_upload(self) -> None:
        # Other websites cannot send this type without the browser asking first
        if self.headers.get("Content-Type") != "application/octet-stream":
            return self._send_json({"error": "Send the backup as application/octet-stream"}, 415)
        db = self.server.db
        left = _int(self.headers.get("Content-Length") or "")
        if left <= 0:
            return self._send_json({"error": "The file is empty"}, 400)
        db.backups_dir.mkdir(parents=True, exist_ok=True)
        fits = left < shutil.disk_usage(db.backups_dir).free
        fd, name = tempfile.mkstemp(".partial", "upload-", db.backups_dir)
        upload = Path(name)
        try:
            with os.fdopen(fd, "wb") as f:
                while left:
                    data = self.rfile.read(min(1024 * 1024, left))
                    if not data:
                        return None  # the upload was cancelled
                    left -= len(data)
                    if fits:  # otherwise read to the end, or the browser would not show the answer
                        f.write(data)
            if not fits:
                raise ValueError("There is not enough free space in /config")
            self._check_idle()
            res = db.restore_file(upload)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 400)
        except OSError as exc:
            log("ERROR", "backup", f"Restoring the uploaded backup failed: {exc}")
            return self._send_json({"error": f"The backup could not be restored: {exc}"}, 500)
        finally:
            upload.unlink(missing_ok=True)
        log("INFO", "backup", f"Restored an uploaded backup with {res['files']} image and scraper file(s). The previous data was saved as {res['previous']}")
        db.apply_proxy()
        return self._send_json(res)

    # ---------- Maintenance ----------
    def _clean_generated(self, body: dict[str, Any]) -> None:
        kinds = [k for k in maintenance.KINDS if k in (body.get("kinds") or [])]
        if not kinds:
            return self._send_json({"error": "Choose what to clean"}, 400)
        db, keep = self.server.db, body.get("keep_for_backups") is not False
        if body.get("dry_run") is not False:
            return self._send_json({"items": maintenance.clean_generated(db, kinds, keep)})
        try:
            self._check_idle()
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 409)
        tid = start_task("Clean Generated Files", ", ".join(kinds))
        try:
            items = maintenance.clean_generated(db, kinds, keep, dry_run=False)
        except Exception as exc:
            finish_task(tid, "error", str(exc))
            return self._send_json({"error": str(exc)}, 500)
        failed = sum(i["failed"] for i in items)
        detail = ", ".join(f"{i['deleted']} {i['kind']}" for i in items)
        finish_task(tid, "error" if failed else "done", f"Deleted {detail}" + (f". {failed} could not be deleted, see the logs" if failed else ""))
        return self._send_json({"items": items})

    def _optimize_database(self) -> None:
        try:
            self._check_idle()
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 409)
        tid = start_task("Optimize Database", "Rebuilding the database file")
        try:
            res = maintenance.optimize_database(self.server.db)
        except (ValueError, OSError, sqlite3.Error) as exc:
            finish_task(tid, "error", str(exc))
            return self._send_json({"error": str(exc)}, 500)
        finish_task(tid, "done", f"{res['before'] / 1048576:.1f} MB before, {res['after'] / 1048576:.1f} MB now")
        return self._send_json(res)

    # ---------- DVD playback ----------
    def _movie_file(self, file_id: int) -> tuple[dict[str, Any], Path] | None:
        mf = self.server.db.get_media_file(file_id)
        if mf and Path(mf["path"]).is_file():
            return mf, Path(mf["path"])
        self._send_json({"error": "File not found"}, 404)
        return None

    def _dvd_duration(self, mf: dict[str, Any], image: DvdImage | BlurayImage | None) -> tuple[float, bool]:
        """Return (seconds, exact). Discs with unreadable navigation use the scraped runtime."""
        if image and image.duration > 0:
            return image.duration, True
        movie = self.server.db.get_movie(mf["movie_id"])
        return float((movie or {}).get("runtime") or 0) * 60 or DEFAULT_DVD_SECONDS, False

    def _playback_info(self, mf: dict[str, Any], fp: Path) -> dict[str, Any]:
        if mf["disc_type"] == "MP4":
            return {"ok": True, "previews": previews_enabled()}
        disc = open_disc(fp)
        duration, exact = self._dvd_duration(mf, disc.image)
        return {
            "ok": not disc.error,
            "error": disc.error,
            "duration": duration,
            "exact": exact,
            "encoder": "iGPU" if gpu_args() else "CPU",
            "previews": previews_enabled() and disc.image is not None and not disc.error,
            "sprite": {"cols": SPRITE_COLS, "rows": SPRITE_ROWS},
        }

    @staticmethod
    def _file_info(mf: dict[str, Any], fp: Path) -> dict[str, Any]:
        """Length, picture, audio and subtitles, read from the file itself."""
        if mf["disc_type"] == "MP4":
            return probe_file(fp)
        disc = open_disc(fp)
        image = disc.image
        return {
            "error": disc.error if not image else ("" if image.video else "The details of this disc cannot be read"),
            "duration": image.duration if image else 0,
            "episodes": len(image.programs) if image else 0,
            "protection": ("AACS" if isinstance(image, BlurayImage) else "CSS") if image and image.encrypted else "",
            "video": image.video if image else None,
            "audio": image.audio if image else [],
            "subtitles": image.subtitles if image else [],
        }

    def _send_preview(self, mf: dict[str, Any], fp: Path, kind: str) -> None:
        image = None
        duration = 0.0
        available = previews_enabled()
        if mf["disc_type"] == "MP4":
            available = available and kind == "poster"
        elif available:
            disc = open_disc(fp)
            image = disc.image
            available = image is not None and not disc.error
            duration, _ = self._dvd_duration(mf, image)
        preview = preview_file(self.server.db.previews_dir, mf["id"], kind, fp, image, duration) if available else None
        if not preview:
            return self._send_json({"error": "No preview available"}, 404)
        self._serve_file(preview, content_type="image/jpeg")

    def _stream_dvd(self, mf: dict[str, Any], fp: Path, start_sec: float) -> None:
        disc = open_disc(fp)
        error = disc.error if shutil.which("ffmpeg") else "FFmpeg is not installed. Use the Docker image or Open Full Disc (M3U/VLC)."
        if error:
            log("ERROR", "dvd-stream", f"{fp.name}: {error}")
            return self._send_json({"error": error}, 422)
        duration, _ = self._dvd_duration(mf, disc.image)
        log("INFO", "dvd-stream", f"Streaming {fp.name} from {int(start_sec)}s of {int(duration)}s")
        started = False
        chunks = stream_mp4(fp.name, lambda: disc.read_from(start_sec, duration), self.connection, isinstance(disc.image, BlurayImage))
        try:
            for chunk in chunks:
                if not started:
                    started = True
                    self.send_response(HTTPStatus.OK)
                    self.send_header("Content-Type", "video/mp4")
                    self.send_header("Cache-Control", "no-store")
                    self.end_headers()
                self.wfile.write(chunk)
            if not started:
                self._send_json({"error": "FFmpeg could not read any video from this disc. See Tasks & Logs."}, 500)
        except (BrokenPipeError, ConnectionResetError):
            pass  # the player was closed or moved to another position
        finally:
            chunks.close()

    # ---------- Covers through the proxy ----------
    def _send_remote_image(self, url: str) -> None:
        """Show an image from a site that the browser cannot open without the proxy."""
        if not url.startswith("https://") or not net.is_proxy_only(url):
            return self._send_json({"error": "Not allowed"}, 400)
        try:
            data, ext, _, _ = fetch_image(url)
        except Exception as exc:
            return self._send_json({"error": str(exc)}, 502)
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mimetypes.types_map.get(ext) or "image/webp")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def _add_back(self, movie_id: int, front_url: str) -> None:
        try:
            save_back_cover(self.server.db, movie_id, front_url)
        except Exception as exc:
            log("WARN", "cover", f"Could not look for the back cover: {exc}")

    # ---------- Wishlist ----------
    def _add_wish(self, body: dict[str, Any]) -> None:
        """Want a movie of the library, or add movies that are not owned yet. A task gets their details and covers."""
        db = self.server.db
        wish = (str(body.get("target_format") or ""), str(body.get("priority") or ""), str(body.get("notes") or ""))
        if body.get("movie_id"):
            movie = db.set_wish(int(body["movie_id"]), *wish)
            return self._send_json(movie, 200 if movie else 404)
        picks: dict[int, dict[str, Any]] = {}
        errors: list[str] = []
        for item in body.get("movies") or []:
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            year = int(item["year"]) if item.get("year") else None
            same = db.find_same_movie(title, year, str(item.get("scraper_id") or ""), str(item.get("studio") or ""))
            if same:
                studio = f" ({same['studio']})" if same["studio"] else ""
                errors.append(f'"{same["title"]}"{studio} is already in your {"library" if same["files"] else "Wishlist"}')
                continue
            try:
                picks[db.add_wish(title, year, *wish, studio=str(item.get("studio") or "").strip())] = item
            except DuplicateMovieError as exc:
                errors.append(str(exc))
        if not picks:
            return self._send_json({"error": "; ".join(errors)}, 409) if errors else self._send_json({"error": "Title is required"}, 400)
        task_id = self.server.scraper.start(list(picks), picks=picks)
        return self._send_json({"added": list(picks), "errors": errors, "task_id": task_id}, 201)

    # ---------- Discs with several movies ----------
    def _share_disc(self, movie_id: int, body: dict[str, Any]) -> None:
        """Give the files of a movie to other movies too. A task gets the details of the new ones."""
        db = self.server.db
        movie = db.get_movie(movie_id)
        if not movie:
            return self._send_json({"error": "Movie not found"}, 404)
        keep = bool(body.get("keep"))
        movies: list[int | dict[str, Any]] = []
        picks: list[dict[str, Any]] = []
        own_pick: dict[int, dict[str, Any]] = {}
        for item in body.get("movies") or []:
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            year, external_id = int(item["year"]) if item.get("year") else None, str(item.get("scraper_id") or "")
            if (external_id and external_id == movie["scraper_id"]) or parse_title(title) == parse_title(movie["title"]):
                keep = True  # this page is one of them already
                own_pick = {movie_id: item}
                continue
            same = db.find_same_movie(title, year, external_id, str(item.get("studio") or ""), besides=movie_id)
            if same and same["id"] in movies:
                continue
            movies.append(same["id"] if same else {"title": title, "year": year, "studio": str(item.get("studio") or "").strip()})
            picks.append(item)
        if len(movies) + keep < 2:
            return self._send_json({"error": "Select at least two movies"}, 400)
        cover = db.cover_file(movie_id) if body.get("use_cover") else None
        cover_url = db.cover_url(movie_id)
        try:
            ids = db.share_files(movie_id, movies, keep)
        except ValueError as exc:
            return self._send_json({"error": str(exc)}, 409)
        added = ids[1:] if keep else ids
        if cover:
            for new_id in added:
                if not db.cover_url(new_id) and not db.cover_file(new_id):
                    path = save_cover(db.posters_dir, new_id, cover_url, cover, Path(movie["poster_url"]).suffix or ".jpg")
                    db.update_movie(new_id, {"poster_url": cover_url, "poster_path": path})
        waiting = {i: pick for i, pick in [*own_pick.items(), *zip(added, picks)] if not db.get_movie(i)["scraper_source"]}
        task_id = self.server.scraper.start(list(waiting), picks=waiting, name="Add Movies of a Disc") if waiting else None
        log("INFO", "library", f"The disc of '{movie['title']}' has {len(ids)} movies now")
        return self._send_json({"ids": ids, "task_id": task_id}, 201)

    # ---------- Review ----------
    def _settle_review(self, movie_id: int) -> None:
        """Take a movie off the Review list once the user has completed it by hand."""
        db = self.server.db
        movie = db.get_movie(movie_id)
        if not movie or movie["match_status"] not in ("review", "missing") or not movie["scraper_source"]:
            return
        covers = [] if movie["poster_url"] else db.get_candidates(movie_id)[1]
        db.set_match(
            movie_id,
            match_status="review" if covers else "matched",
            candidates_json="[]",
            cover_candidates_json=json.dumps(covers),
        )

    def _review_movie(self, movie_id: int, body: dict[str, Any]) -> None:
        """Apply the match or cover chosen by the user, or dismiss the suggestions."""
        db = self.server.db
        movie = db.get_movie(movie_id)
        if not movie:
            return self._send_json({"error": "Movie not found"}, 404)
        candidates, covers = db.get_candidates(movie_id)
        action = body.get("action")
        if action == "dismiss":
            db.set_match(movie_id, match_status="dismissed", candidates_json="[]", cover_candidates_json="[]")
            return self._send_json(db.get_movie(movie_id))
        options = {"match": candidates, "cover": covers}.get(str(action), [])
        index = body.get("index")
        if not isinstance(index, int) or not 0 <= index < len(options):
            return self._send_json({"error": "This suggestion is no longer available. Reload the page."}, 409)
        picked = options[index]
        try:
            if action == "match":
                details, err = fetch_movie_preview(
                    db, picked.get("scraper_db_id"), str(picked.get("scraper_id") or ""), picked["title"],
                    picked.get("year"), db.known_performer_urls(),
                )
                if not details:
                    return self._send_json({"error": err or "Could not load the details"}, 502)
                self.server.scraper.fill(movie_id, details)
                candidates = []
                if details.get("poster_url") and not movie["poster_url"]:
                    covers = [{"title": picked["title"], "image_url": details["poster_url"],
                               "thumbnail_url": details["poster_url"], "source": picked["scraper_source"]}, *covers]
            else:
                fname = download_cover_image(db.posters_dir, movie_id, picked["image_url"])
                db.update_movie(movie_id, {"poster_path": fname, "poster_url": picked["image_url"]})
                self._add_back(movie_id, picked["image_url"])
                covers = []
        except Exception as exc:
            log("ERROR", "review", f"Could not update '{movie['title']}': {exc}")
            return self._send_json({"error": str(exc)}, 502)
        db.set_match(
            movie_id,
            match_status="review" if candidates or covers else "matched",
            candidates_json=json.dumps(candidates),
            cover_candidates_json=json.dumps(covers),
        )
        return self._send_json(db.get_movie(movie_id))

    # ---------- HTTP Verbs ----------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        q = lambda k, default="": (qs.get(k) or [default])[0]

        # API routes
        if path == "/api/health":
            return self._send_json({"ok": True, "name": APP_NAME, "version": __version__, "media_dir": str(self.server.media_dir), "ffmpeg": bool(shutil.which("ffmpeg"))})

        if path == "/api/movies":
            movies = self.server.db.list_movies(
                search=q("search"),
                fmt=q("format", "ALL"),
                ext=q("ext", "ALL"),
                tags=[t for t in qs.get("tag", []) if t],
                performer=q("performer"),
                organized=q("organized", "ALL"),
                sort=q("sort", "title"),
                studio=q("studio"),
                wishlist=q("wishlist") == "1",
                reverse=q("reverse") == "1",
                collection=q("collection"),
            )
            # Counted before this filter is applied, to show what each of its choices would find among these movies
            missing_counts = {kind: sum(kind in m["missing"] for m in movies) for kind in MISSING_KINDS}
            missing = q("missing").upper()
            if missing in MISSING_KINDS:
                movies = [m for m in movies if missing in m["missing"]]
            ids = [m["id"] for m in movies]  # to go from one movie to the next
            if q("ids") == "1":
                return self._send_json({"ids": ids})
            total, per_page = len(movies), _int(q("per_page"))
            if per_page:
                pages = max(1, -(-total // per_page))
                page = min(max(1, _int(q("page"), 1)), pages)
                movies = movies[(page - 1) * per_page : page * per_page]
            if q("wishlist") == "1":
                latest = {d["movie_id"]: _public_download(d) for d in reversed(self.server.db.list_downloads())}
                movies = [{**m, "download": latest.get(m["id"])} for m in movies]
            return self._send_json({"items": movies, "total": total, "ids": ids, "missing_counts": missing_counts})

        m = re.fullmatch(r"/api/movies/(\d+)", path)
        if m:
            movie = self.server.db.get_movie(int(m.group(1)))
            return self._send_json(movie, 200 if movie else 404)

        if path == "/api/performers/names":
            return self._send_json({"items": self.server.db.performer_names()})

        if path == "/api/performers":
            kind = "studio" if q("studio") else "tag"
            only = labels.performers_of(self.server.db, kind, q(kind)) if q(kind) else None
            return self._send_json(
                self.server.db.list_performers(
                    search=q("search"),
                    gender=q("gender"),
                    country=q("country"),
                    missing=q("missing").upper(),
                    min_movies=_int(q("min_movies")),
                    sort=q("sort", "name"),
                    page=_int(q("page"), 1),
                    per_page=_int(q("per_page")),
                    only=only,
                )
            )

        m = re.fullmatch(r"/api/performers/(\d+)", path)
        if m:
            perf = self.server.db.get_performer(int(m.group(1)))
            return self._send_json(perf, 200 if perf else 404)

        if path == "/api/tags":
            return self._send_json({"items": labels.list_labels(self.server.db, "tag", q("search"))})

        m = re.fullmatch(r"/api/labels/(studio|tag)", path)
        if m:
            label = labels.get_label(self.server.db, m.group(1), q("name"))
            return self._send_json(label or {"error": f"This {m.group(1)} has no movies any more"}, 200 if label else 404)

        if path == "/api/summary":
            running = [t for t in get_tasks() if t["status"] == "running"]
            return self._send_json({**self.server.db.summary(), "running": running})

        if path == "/api/review":
            return self._send_json({"items": self.server.db.list_review()})

        if path == "/api/series":
            return self._send_json({"items": self.server.db.list_series()})

        if path == "/api/studios":
            return self._send_json({"items": labels.list_labels(self.server.db, "studio", q("search"))})

        if path == "/api/settings":
            return self._send_json(_public_settings(self.server.db.get_settings()))

        if path == "/api/releases":
            movie = self.server.db.get_movie(_int(q("movie")))
            if not movie or q("source") not in downloads.SOURCES:
                return self._send_json({"error": "Not found"}, 404)
            try:
                items = downloads.search(self.server.db, movie, q("source"), q("q"), q("all") == "1")
            except downloads.ServiceError as exc:
                return self._send_json({"error": str(exc)}, 502)
            return self._send_json({"items": items})

        if path == "/api/downloads":
            problems = downloads.refresh(self.server.db, 4)
            items = self.server.db.list_downloads(_int(q("movie")) if q("movie") else None)
            return self._send_json({"items": [_public_download(d) for d in items], "problems": list(problems.values())})

        if path == "/api/images/remote":
            return self._send_remote_image(q("url"))

        if path == "/api/identify":
            db = self.server.db
            return self._send_json({
                **identify.load_config(db),
                "available": [{"id": s["id"], "name": s["name"], "type": s["type"]} for s in identify.available_sources(db)],
                "genders": identify.GENDER_NAMES,
                "tags": sorted(db.known_tags().values(), key=str.lower),
                "folders": [f["path"] for f in db.list_folders() if f["enabled"]],
            })

        if path == "/api/backups":
            return self._send_json({"items": self.server.db.list_backups()})

        if path == "/api/backups/full":
            return self._send_full_backup()

        if path == "/api/backups/download":
            with tempfile.TemporaryDirectory() as folder:
                archive = self.server.db.zip_backup(q("name"), Path(folder))
                if not archive:
                    return self._send_json({"error": "Backup not found"}, 404)
                return self._serve_file(archive, content_type="application/zip", as_attachment=True)

        if path == "/api/folders":
            return self._send_json({"media_dir": str(self.server.media_dir), "items": self.server.db.list_folders()})

        if path == "/api/folders/browse":
            req_path = q("path", str(self.server.media_dir))
            target = _safe_child(self.server.media_dir, req_path)
            if not target or not target.exists() or not target.is_dir():
                return self._send_json({"root": str(self.server.media_dir), "path": str(self.server.media_dir), "dirs": []})
            dirs = []
            try:
                for entry in sorted(target.iterdir(), key=lambda p: p.name.lower()):
                    if entry.is_dir() and not entry.name.startswith("."):
                        dirs.append({"name": entry.name, "path": str(entry)})
            except OSError:
                pass
            return self._send_json({"root": str(self.server.media_dir), "path": str(target), "dirs": dirs})

        if path == "/api/scrapers":
            return self._send_json(
                {
                    "scrapers_dir": str(self.server.db.scrapers_dir),
                    "items": [_public_scraper(x) for x in self.server.db.list_scrapers()],
                }
            )

        if path == "/api/scrapers/search":
            try:
                items = search_movies(self.server.db, q("q"), q("scraper", "ALL"), _int(q("year")) or None)
            except Exception as exc:  # only for links: a title search reports its errors in the log
                return self._send_json({"error": str(exc)}, 400)
            return self._send_json({"items": items})

        if path == "/api/scrapers/search-performers":
            items = search_performers(self.server.db, q("q"), q("scraper", "ALL"))
            return self._send_json({"items": items})

        if path == "/api/logs":
            return self._send_json({"items": get_logs(level=q("level", "ALL"), limit=200)})

        if path == "/api/tasks":
            return self._send_json({"items": visible_tasks()})

        if path == "/api/scraper-repos":
            return self._send_json({"items": self.server.db.list_scraper_repos()})

        if path == "/api/images/search":
            return self._send_json(search_cover_images(q("q"), self.server.db.get_settings()["cover_order"]))

        m = re.fullmatch(r"/api/scraper-repos/(\d+)/items", path)
        if m:
            try:
                items = list_repo_scrapers(self.server.db, int(m.group(1)), search=q("q"))
                return self._send_json({"items": items})
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)

        # Media streaming / playback
        m = re.fullmatch(r"/api/stream/(\d+)", path)
        if m:
            mf = self.server.db.get_media_file(int(m.group(1)))
            if not mf:
                return self._send_json({"error": "File not found"}, 404)
            fp = Path(mf["path"])
            if mf["disc_type"] == "MP4":
                return self._serve_file(fp, content_type="video/mp4")
            if q("mode") == "raw":
                return self._serve_file(fp, content_type="application/octet-stream")
            if not fp.is_file():
                return self._send_json({"error": "File not found"}, 404)
            try:
                start_sec = max(0.0, float(q("start", "0") or 0))
            except ValueError:
                start_sec = 0.0
            return self._stream_dvd(mf, fp, start_sec)

        m = re.fullmatch(r"/api/files/(\d+)/(playback|info|poster\.jpg|sprite\.jpg)", path)
        if m:
            if m.group(2).endswith(".jpg") and q("create") != "1":  # only the player has them created
                saved = cached_preview(self.server.db.previews_dir, int(m.group(1)), m.group(2).removesuffix(".jpg")) if previews_enabled() else None
                return self._serve_file(saved, content_type="image/jpeg") if saved else self._send_json({"error": "No preview yet"}, 404)
            found = self._movie_file(int(m.group(1)))
            if not found:
                return None
            if m.group(2) == "playback":
                return self._send_json(self._playback_info(*found))
            if m.group(2) == "info":
                return self._send_json(self._file_info(*found))
            return self._send_preview(*found, kind=m.group(2).removesuffix(".jpg"))

        m = re.fullmatch(r"/api/files/(\d+)/playlist\.m3u", path)
        if m:
            mf = self.server.db.get_media_file(int(m.group(1)))
            if not mf:
                return self._send_json({"error": "File not found"}, 404)
            host = self.headers.get("Host", "localhost:9998")
            scheme = "https" if self.headers.get("X-Forwarded-Proto") == "https" else "http"
            stream_url = f"{scheme}://{host}/api/stream/{mf['id']}?mode=raw"
            title = Path(mf["path"]).stem
            m3u = f"#EXTM3U\n#EXTINF:-1,{title}\n{stream_url}\n".encode("utf-8")
            self.send_response(HTTPStatus.OK)
            self.send_header("Content-Type", "audio/x-mpegurl; charset=utf-8")
            self.send_header("Content-Disposition", f'attachment; filename="{title}.m3u"')
            self.send_header("Content-Length", str(len(m3u)))
            self.end_headers()
            self.wfile.write(m3u)
            return

        # Cached local images
        m = re.fullmatch(r"/assets/(posters|performers)/([^/]+)", path)
        if m:
            bucket = self.server.db.posters_dir if m.group(1) == "posters" else self.server.db.performers_dir
            fp = _safe_child(bucket, str(bucket / m.group(2)))
            if fp and fp.exists():  # another picture gets another name, so the browser can keep them
                return self._serve_file(fp, cache="max-age=2592000")
            return self._send_json({"error": "Not found"}, 404)

        # Static SPA assets
        if path == "/":
            return self._serve_file(STATIC_DIR / "index.html", content_type="text/html; charset=utf-8")
        candidate = _safe_child(STATIC_DIR, str(STATIC_DIR / path.lstrip("/")))
        if candidate and candidate.exists() and candidate.is_file():
            return self._serve_file(candidate)
        return self._serve_file(STATIC_DIR / "index.html", content_type="text/html; charset=utf-8")

    def do_POST(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        if path == "/api/backups/upload":
            return self._restore_upload()
        try:
            body = self._read_json()
        except Exception:
            return self._send_json({"error": "Invalid JSON body"}, 400)

        if path == "/api/scan":
            try:
                res = run_scan(self.server.db)
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 500)
            if self.server.db.get_settings()["auto_scrape"]:
                self.server.scraper.start()
            return self._send_json(res)

        if path == "/api/auto-scrape":
            return self._send_json({"task_id": self.server.scraper.start()}, 202)

        m = re.fullmatch(r"/api/tasks/(\d+)/cancel", path)
        if m:
            ok = self.server.scraper.cancel(int(m.group(1)))
            return self._send_json({"cancelled": ok}, 200 if ok else 404)

        m = re.fullmatch(r"/api/downloads/test/(\w+)", path)
        if m:
            if m.group(1) not in downloads.NAMES:
                return self._send_json({"error": "Not found"}, 404)
            try:
                return self._send_json({"ok": True, "detail": downloads.test_service(self.server.db, m.group(1))})
            except downloads.ServiceError as exc:
                return self._send_json({"ok": False, "detail": str(exc)})

        if path == "/api/downloads":
            movie = self.server.db.get_movie(_int(str(body.get("movie_id") or "")))
            if not movie:
                return self._send_json({"error": "This movie no longer exists"}, 404)
            try:
                row = downloads.grab(self.server.db, movie, str(body.get("release_id") or ""))
            except downloads.ServiceError as exc:
                log("ERROR", "downloads", f"'{movie['title']}': {exc}")
                return self._send_json({"error": str(exc)}, 502)
            return self._send_json(_public_download(row), 201)

        if path == "/api/proxy/test":
            return self._send_json({"items": test_sites()})

        if path == "/api/backups":
            return self._send_json({"name": self.server.db.backup()}, 201)

        if path == "/api/backups/delete":
            names = body.get("names")
            if not isinstance(names, list) or not names:
                return self._send_json({"error": "No backups selected"}, 400)
            deleted = self.server.db.delete_backups([str(n) for n in names])
            log("INFO", "backup", f"Deleted {deleted} backup(s)")
            return self._send_json({"deleted": deleted})

        if path == "/api/backups/restore":
            try:
                self._check_idle()
                previous = self.server.db.restore_backup(str(body.get("name") or ""))
            except ValueError as exc:
                return self._send_json({"error": str(exc)}, 400)
            log("INFO", "backup", f"Restored {body['name']}. The previous data was saved as {previous}")
            self.server.db.apply_proxy()
            return self._send_json({"restored": body["name"], "previous": previous})

        if path == "/api/maintenance/clean":
            return self._clean_generated(body)

        if path == "/api/maintenance/optimize":
            return self._optimize_database()

        if path == "/api/performers/delete-unused":
            log("INFO", "backup", f"Database saved as {self.server.db.backup()}")
            return self._send_json({"deleted": self.server.db.delete_unused_performers()})

        m = re.fullmatch(r"/api/movies/(\d+)/share", path)
        if m:
            return self._share_disc(int(m.group(1)), body)

        m = re.fullmatch(r"/api/movies/(\d+)/unshare", path)
        if m:
            done = self.server.db.unshare_files(int(m.group(1)), int(body.get("movie_id") or 0))
            return self._send_json(self.server.db.get_movie(int(m.group(1))) if done else {"error": "This movie is not on the disc"}, 200 if done else 404)

        m = re.fullmatch(r"/api/movies/(\d+)/review", path)
        if m:
            return self._review_movie(int(m.group(1)), body)

        if path == "/api/movies/bulk-tags":
            ids = [int(i) for i in (body.get("ids") or [])]
            return self._send_json({"updated": self.server.db.bulk_edit_tags(ids, body.get("add") or [], body.get("remove") or [])})

        if path == "/api/movies/bulk-organized":
            ids = [int(i) for i in (body.get("ids") or [])]
            count = self.server.db.bulk_set_organized(ids, bool(body.get("organized", True)))
            return self._send_json({"updated": count})

        if path == "/api/movies/identify":
            db = self.server.db
            try:
                config = identify.clean_config(body["config"], db) if body.get("config") else identify.load_config(db)
            except ValueError as exc:
                return self._send_json({"error": str(exc)}, 400)
            if not config["sources"]:
                return self._send_json({"error": "Choose at least one source"}, 400)
            if body.get("all"):
                ids = db.movies_to_identify([str(p) for p in body.get("paths") or []])
            else:
                ids = [int(i) for i in (body.get("ids") or [])]
            if not ids:
                return self._send_json({"error": "No movies to identify"}, 400)
            return self._send_json({"task_id": self.server.scraper.start(ids, config), "queued": len(ids)}, 202)

        if path == "/api/database/clear":
            tid = start_task("Clear Database", "Deleting records and cached images")
            log("INFO", "backup", f"Database saved as {self.server.db.backup()}")
            res = self.server.db.clear_database(include_config=bool(body.get("include_config", False)))
            finish_task(tid, "done", f"Removed {res['movies_removed']} movies, {res['cached_files_removed']} cached files")
            return self._send_json(res)

        if path == "/api/scrapers/preview-movie":
            res, err = fetch_movie_preview(
                self.server.db,
                body.get("scraper_db_id"),
                str(body.get("external_id") or ""),
                str(body.get("title") or ""),
                body.get("year"),
            )
            if not res:
                return self._send_json({"error": err or "Could not load preview details"}, 404)
            return self._send_json(res)

        if path == "/api/scrapers/preview-performer":
            res, err = fetch_performer_preview(
                self.server.db,
                body.get("scraper_db_id"),
                str(body.get("external_id") or ""),
                str(body.get("name") or ""),
            )
            if not res:
                return self._send_json({"error": err or "Could not load performer preview"}, 404)
            return self._send_json(res)

        m = re.fullmatch(r"/api/movies/(\d+)/scrape", path)
        if m:
            mid = int(m.group(1))
            movie = self.server.db.get_movie(mid)
            if not movie:
                return self._send_json({"error": "Movie not found"}, 404)
            res, err = fetch_movie_details(self.server.db, movie["title"], movie["year"], body.get("scraper_id"))
            if not res:
                detail = f" ({err})" if err else ""
                return self._send_json({"error": f"No scraper matched \"{movie['title']}\"{detail}"}, 404)
            try:
                updated = self.server.db.update_movie(mid, res)
            except DuplicateMovieError as exc:
                log("WARN", "api", f"Scrape for movie #{mid} not saved: {exc}")
                return self._send_json({"error": str(exc)}, 409)
            return self._send_json(updated)

        m = re.fullmatch(r"/api/performers/(\d+)/scrape", path)
        if m:
            pid = int(m.group(1))
            perf = self.server.db.get_performer(pid)
            if not perf:
                return self._send_json({"error": "Performer not found"}, 404)
            res, err = fetch_performer_details(self.server.db, perf["name"], body.get("scraper_id"))
            if not res:
                detail = f" ({err})" if err else ""
                return self._send_json({"error": f"No scraper matched \"{perf['name']}\"{detail}"}, 404)
            updated = self.server.db.update_performer(pid, res)
            return self._send_json(updated)

        if path == "/api/tags/delete":
            return self._send_json({"updated": labels.delete_tag(self.server.db, str(body.get("name") or ""))})

        m = re.fullmatch(r"/api/labels/(studio|tag)/merge", path)
        if m:
            try:
                merged = labels.merge_labels(self.server.db, m.group(1), str(body.get("source") or ""), str(body.get("target") or ""))
            except labels.LabelError as exc:
                return self._send_json({"error": str(exc)}, 409)
            if merged:
                log("INFO", "library", f"Merged the {m.group(1)} '{body['source']}' into '{merged['name']}'")
            return self._send_json(merged or {"error": "Not found"}, 200 if merged else 404)

        if path == "/api/performers/merge":
            try:
                source_id = int(body.get("source_id"))
                target_id = int(body.get("target_id"))
                merged = self.server.db.merge_performers(source_id, target_id)
                if not merged:
                    return self._send_json({"error": "Performer not found"}, 404)
                log("INFO", "performer", f"Merged performer #{source_id} into #{target_id} ({merged['name']})")
                return self._send_json(merged)
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)

        m = re.fullmatch(r"/api/movies/(\d+)/performers", path)
        if m:
            updated = self.server.db.add_movie_performer(int(m.group(1)), str(body.get("name") or ""))
            return self._send_json(updated, 200 if updated else 400)

        m = re.fullmatch(r"/api/movies/(\d+)/cover-from-url", path)
        if m:
            mid = int(m.group(1))
            img_url = str(body.get("url") or "").strip()
            back = body.get("side") == "back"
            if back and not img_url:
                self.server.db.set_back_cover(mid, "", "")
                return self._send_json(self.server.db.get_movie(mid))
            if not img_url.startswith(("http://", "https://")):
                return self._send_json({"error": "Valid image URL required"}, 400)
            try:
                if back:
                    self.server.db.set_back_cover(mid, img_url, download_cover_image(self.server.db.posters_dir, mid, img_url))
                    return self._send_json(self.server.db.get_movie(mid))
                fname = download_cover_image(self.server.db.posters_dir, mid, img_url)
                self.server.db.update_movie(mid, {"poster_path": fname, "poster_url": img_url})
                self._add_back(mid, img_url)
                self._settle_review(mid)
                updated = self.server.db.get_movie(mid)
                log("INFO", "cover", f"Downloaded cover for movie #{mid} -> {fname}")
                return self._send_json(updated)
            except Exception as exc:
                log("ERROR", "cover", f"Failed downloading cover for movie #{mid}: {exc}")
                return self._send_json({"error": str(exc)}, 502)

        if path == "/api/wishlist":
            return self._add_wish(body)

        if path == "/api/wishlist/bulk":
            ids = []
            for title in body.get("titles") or []:
                if not self.server.db.find_same_movie(str(title), None, studio=str(body.get("studio") or "")):
                    ids.append(self.server.db.add_wish(str(title).strip(), None, "Any DVD", "Medium", "Missing from series", str(body.get("studio") or "")))
            if ids:
                self.server.scraper.start(ids)
            return self._send_json({"added": len(ids)}, 201)

        if path == "/api/folders":
            raw = str(body.get("path", "")).strip()
            if not raw:
                return self._send_json({"error": "Folder path is required"}, 400)
            media_str = str(self.server.media_dir)
            normalized = raw if raw.startswith("/") else os.path.join(media_str, raw)
            folder = self.server.db.add_folder(
                path=normalized,
                label=body.get("label", "Mixed"),
                recursive=bool(body.get("recursive", True)),
            )
            return self._send_json(folder, 201)

        if path == "/api/scrapers":
            if not str(body.get("name", "")).strip() or not str(body.get("source", "")).strip():
                return self._send_json({"error": "Name and source are required"}, 400)
            try:
                created = self.server.db.add_scraper(body)
                return self._send_json(_public_scraper(created), 201)
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)

        m = re.fullmatch(r"/api/scrapers/(\d+)/test", path)
        if m:
            res = test_scraper(self.server.db, int(m.group(1)), str(body.get("query") or "Heat"))
            return self._send_json(res, 200 if res.get("ok") else 400)

        if path == "/api/scraper-repos":
            try:
                parsed_repo = parse_github_repo_url(str(body.get("url") or ""))
                if body.get("name"):
                    parsed_repo["name"] = str(body["name"]).strip()
                created = self.server.db.add_scraper_repo(parsed_repo)
                return self._send_json(created, 201)
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)

        m = re.fullmatch(r"/api/scraper-repos/(\d+)/check", path)
        if m:
            try:
                res = check_repo_updates(self.server.db, int(m.group(1)))
                return self._send_json(res)
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)

        m = re.fullmatch(r"/api/scraper-repos/(\d+)/install", path)
        if m:
            try:
                res = install_repo_scraper(
                    self.server.db,
                    int(m.group(1)),
                    str(body.get("path") or ""),
                    str(body.get("name") or ""),
                    str(body.get("kind") or "file"),
                )
                return self._send_json(res, 201)
            except Exception as exc:
                return self._send_json({"error": str(exc)}, 400)

        return self._send_json({"error": "Endpoint not found"}, 404)

    def do_PATCH(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()
        except Exception:
            return self._send_json({"error": "Invalid JSON body"}, 400)

        m = re.fullmatch(r"/api/movies/(\d+)/performers/(\d+)", path)
        if m:
            if not isinstance(body.get("tags"), list):
                return self._send_json({"error": "Tags are required"}, 400)
            updated = self.server.db.set_cast_tags(int(m.group(1)), int(m.group(2)), body["tags"])
            return self._send_json(updated or {"error": "Not in the cast"}, 200 if updated else 404)

        m = re.fullmatch(r"/api/movies/(\d+)", path)
        if m:
            try:
                updated = self.server.db.update_movie(int(m.group(1)), body)
                if updated and str(updated["poster_url"]).startswith("http"):
                    try:
                        cache_cover(self.server.db, updated)
                    except Exception as exc:
                        log("WARN", "cover", f"The cover stays linked, it could not be saved: {exc}")
                    updated = self.server.db.get_movie(updated["id"])
                if updated and "scraper_source" in body:
                    self._settle_review(updated["id"])
                    updated = self.server.db.get_movie(updated["id"])
                return self._send_json(updated, 200 if updated else 404)
            except DuplicateMovieError as exc:
                log("WARN", "api", f"PATCH /api/movies/{m.group(1)} rejected: {exc}")
                return self._send_json({"error": str(exc)}, 409)
            except ValueError as exc:
                return self._send_json({"error": str(exc)}, 400)
            except Exception as exc:
                log("ERROR", "api", f"PATCH /api/movies/{m.group(1)} failed: {exc}")
                return self._send_json({"error": str(exc)}, 500)

        m = re.fullmatch(r"/api/labels/(studio|tag)", path)
        if m:
            try:
                label = labels.update_label(self.server.db, m.group(1), str(body.get("current") or ""), body)
            except labels.LabelError as exc:
                return self._send_json({"error": str(exc)}, 409)
            except Exception as exc:
                return self._send_json({"error": f"The image could not be saved: {exc}"}, 502)
            return self._send_json(label or {"error": "Not found"}, 200 if label else 404)

        if path == "/api/settings":
            db = self.server.db
            if "auto_scrape" in body:
                db.set_setting("auto_scrape", bool(body["auto_scrape"]))
            if "watch_library" in body:
                db.set_setting("watch_library", bool(body["watch_library"]))
            if "scan_interval_hours" in body:
                db.set_setting("scan_interval_hours", max(0, min(168, int(body["scan_interval_hours"] or 0))))
            if "improve_covers" in body:
                db.set_setting("improve_covers", bool(body["improve_covers"]))
            if isinstance(body.get("identify"), dict):
                try:
                    db.set_setting("identify", identify.clean_config(body["identify"], db))
                except ValueError as exc:
                    return self._send_json({"error": str(exc)}, 400)
            if isinstance(body.get("proxy"), dict):
                before = db.get_settings()
                try:
                    db.set_setting("proxy", _checked_proxy(body["proxy"], before["proxy"]))
                except ValueError as exc:
                    return self._send_json({"error": str(exc)}, 400)
                db.apply_proxy()
                if net.proxy_enabled() and not before["proxy"]["enabled"]:
                    # The sites that needed it are now of use
                    db.set_setting("cover_sources", list(dict.fromkeys([*before["cover_sources"], *PROXY_ONLY])))
            if isinstance(body.get("downloads"), dict):
                try:
                    db.set_setting("downloads", downloads.checked_settings(body["downloads"], db.get_settings()["downloads"]))
                except ValueError as exc:
                    return self._send_json({"error": str(exc)}, 400)
            if isinstance(body.get("cover_sources"), list):
                db.set_setting("cover_sources", [c for c in COVER_ORDER if c in body["cover_sources"]])
            if isinstance(body.get("cover_order"), list):
                db.set_cover_order(body["cover_order"])
            return self._send_json(_public_settings(db.get_settings()))

        m = re.fullmatch(r"/api/performers/(\d+)", path)
        if m:
            try:
                updated = self.server.db.update_performer(int(m.group(1)), body)
                return self._send_json(updated, 200 if updated else 404)
            except Exception as exc:
                log("ERROR", "api", f"PATCH /api/performers/{m.group(1)} failed: {exc}")
                return self._send_json({"error": str(exc)}, 500)

        m = re.fullmatch(r"/api/folders/(\d+)", path)
        if m:
            updated = self.server.db.update_folder(
                int(m.group(1)),
                enabled=body.get("enabled"),
                label=body.get("label"),
            )
            return self._send_json(updated, 200 if updated else 404)

        m = re.fullmatch(r"/api/scrapers/(\d+)", path)
        if m:
            updated = self.server.db.update_scraper(int(m.group(1)), body)
            return self._send_json(_public_scraper(updated), 200 if updated else 404)

        return self._send_json({"error": "Endpoint not found"}, 404)

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        m = re.fullmatch(r"/api/tasks/(\d+)", path)
        if m:
            ok = dismiss_task(int(m.group(1)))
            return self._send_json({"ok": ok}, 200 if ok else 404)

        if path == "/api/logs":
            clear_logs()
            return self._send_json({"cleared": True})

        m = re.fullmatch(r"/api/performers/(\d+)", path)
        if m:
            ok = self.server.db.delete_performer(int(m.group(1)))
            return self._send_json({"deleted": ok}, 200 if ok else 404)

        m = re.fullmatch(r"/api/movies/(\d+)/performers/(\d+)", path)
        if m:
            updated = self.server.db.remove_movie_performer(int(m.group(1)), int(m.group(2)))
            return self._send_json(updated, 200 if updated else 404)

        m = re.fullmatch(r"/api/downloads/(\d+)", path)
        if m:
            ok = self.server.db.delete_download(int(m.group(1)))
            return self._send_json({"deleted": ok}, 200 if ok else 404)

        m = re.fullmatch(r"/api/wishlist/(\d+)", path)
        if m:
            ok = self.server.db.remove_wish(int(m.group(1)))
            return self._send_json({"deleted": ok}, 200 if ok else 404)

        m = re.fullmatch(r"/api/folders/(\d+)", path)
        if m:
            ok = self.server.db.delete_folder(int(m.group(1)))
            return self._send_json({"deleted": ok}, 200 if ok else 404)

        m = re.fullmatch(r"/api/scrapers/(\d+)", path)
        if m:
            ok = self.server.db.delete_scraper(int(m.group(1)))
            return self._send_json({"deleted": ok}, 200 if ok else 404)

        m = re.fullmatch(r"/api/scraper-repos/(\d+)", path)
        if m:
            ok = self.server.db.delete_scraper_repo(int(m.group(1)))
            return self._send_json({"deleted": ok}, 200 if ok else 404)

        return self._send_json({"error": "Endpoint not found"}, 404)
