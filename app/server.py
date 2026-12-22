"""HTTP server & REST API for StashMovies Lite."""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shutil
import subprocess
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from .db import Database, DuplicateMovieError
from .image_search import download_cover_image, search_ddg_images
from .logger import clear_logs, finish_task, get_logs, get_tasks, log, start_task
from .repo_scrapers import (
    check_repo_updates,
    install_repo_scraper,
    list_repo_scrapers,
    parse_github_repo_url,
)
from .scanner import scan_library
from .scrapers import (
    fetch_movie_details,
    fetch_movie_preview,
    fetch_performer_details,
    fetch_performer_preview,
    search_movies,
    search_performers,
    test_scraper,
)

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


class AppServer(ThreadingHTTPServer):
    allow_reuse_address = True

    def __init__(self, server_address: tuple[str, int], db: Database, media_dir: Path) -> None:
        self.db = db
        self.media_dir = media_dir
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

    def _serve_file(self, path: Path, content_type: str | None = None, as_attachment: bool = False) -> None:
        if not path.exists() or not path.is_file():
            self._send_json({"error": "File not found"}, 404)
            return
        size = path.stat().st_size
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
        self.send_header("Cache-Control", "no-cache")
        if as_attachment:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        with open(path, "rb") as f:
            while True:
                buf = f.read(65536)
                if not buf:
                    break
                self.wfile.write(buf)

    def _find_main_vobs_in_iso(self, iso_path: Path) -> tuple[list[str], int]:
        """Inspect a DVD ISO/IMG with 7z and return (ordered VTS_XX_1..N.VOB entries, total bytes)."""
        seven_z = shutil.which("7z")
        if not seven_z:
            return [], 0
        proc = subprocess.run([seven_z, "l", "-slt", str(iso_path)], text=True, capture_output=True, timeout=20)
        if proc.returncode != 0:
            log("ERROR", "dvd-stream", f"7z could not list {iso_path.name}: {proc.stderr.strip()[:240]}")
            return [], 0
        groups: dict[str, list[tuple[str, int]]] = {}
        cur_path = ""
        cur_size = 0
        for line in proc.stdout.splitlines():
            if line.startswith("Path = "):
                cur_path = line[7:].strip()
            elif line.startswith("Size = "):
                try:
                    cur_size = int(line[7:].strip())
                except ValueError:
                    cur_size = 0
                m = re.search(r"(VIDEO_TS/VTS_(\d{2})_([1-9])\.VOB)$", cur_path.replace("\\", "/"), re.IGNORECASE)
                if m:
                    groups.setdefault(m.group(2), []).append((cur_path, cur_size))
        if not groups:
            return [], 0
        best_ts = max(groups.keys(), key=lambda ts: sum(sz for _, sz in groups[ts]))
        ordered = sorted(groups[best_ts], key=lambda x: x[0])
        total_bytes = sum(sz for _, sz in ordered)
        return [p for p, _ in ordered], total_bytes

    def _stream_dvd_ffmpeg(self, file_path: Path, start_sec: float = 0.0, duration_sec: float = 0.0) -> None:
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            msg = "FFmpeg is not installed. Use the Docker image or Open Full Disc (M3U/VLC)."
            log("ERROR", "dvd-stream", msg)
            self._send_json({"error": msg}, 501)
            return

        ext = file_path.suffix.lower()
        seven_z = shutil.which("7z")
        vobs: list[str] = []
        total_vob_bytes = 0
        if ext in (".iso", ".img") and seven_z:
            vobs, total_vob_bytes = self._find_main_vobs_in_iso(file_path)
            if not vobs:
                msg = f"No playable VIDEO_TS/VTS_XX_1.VOB found inside {file_path.name}. Try Open Full Disc (VLC / M3U)."
                log("ERROR", "dvd-stream", msg)
                self._send_json({"error": msg}, 422)
                return
        elif ext in (".iso", ".img", ".bin"):
            msg = f"In-browser DVD streaming requires 7z (p7zip-full) for {ext} images. Use Open Full Disc (VLC / M3U)."
            log("ERROR", "dvd-stream", msg)
            self._send_json({"error": msg}, 501)
            return

        # Fast byte-offset seeking aligned to 2048-byte MPEG-2 DVD packs
        skip_bytes = 0
        if start_sec > 0 and total_vob_bytes > 0:
            est_duration = duration_sec if duration_sec > 0 else 5400.0
            ratio = max(0.0, min(0.98, start_sec / est_duration))
            skip_bytes = (int(total_vob_bytes * ratio) // 2048) * 2048

        log("INFO", "dvd-stream", f"Streaming {file_path.name} ({', '.join(vobs)}) start={int(start_sec)}s skip={skip_bytes // (1024*1024)}MB")
        extractor = subprocess.Popen([seven_z, "e", "-so", str(file_path), *vobs], stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel",
            "error",
            "-fflags",
            "+genpts",
            "-i",
            "pipe:0",
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "23",
            "-c:a",
            "aac",
            "-b:a",
            "160k",
            "-movflags",
            "frag_keyframe+empty_moov+default_base_moof",
            "-f",
            "mp4",
            "pipe:1",
        ]
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()

        proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

        def _feeder() -> None:
            try:
                assert extractor.stdout is not None and proc.stdin is not None
                rem = skip_bytes
                while rem > 0:
                    skipped = extractor.stdout.read(min(1024 * 1024, rem))
                    if not skipped:
                        break
                    rem -= len(skipped)
                while True:
                    buf = extractor.stdout.read(65536)
                    if not buf:
                        break
                    proc.stdin.write(buf)
            except (BrokenPipeError, OSError, ValueError):
                pass
            finally:
                try:
                    if proc.stdin:
                        proc.stdin.close()
                except OSError:
                    pass

        import threading as _t
        feeder = _t.Thread(target=_feeder, daemon=True)
        feeder.start()
        try:
            assert proc.stdout is not None
            while True:
                chunk = proc.stdout.read(65536)
                if not chunk:
                    break
                self.wfile.write(chunk)
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            for p in (proc, extractor):
                try:
                    p.terminate()
                except OSError:
                    pass
                try:
                    p.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    p.kill()
            if proc.returncode not in (0, -15, None) and proc.stderr:
                err_txt = proc.stderr.read().decode("utf-8", errors="replace").strip()
                if err_txt:
                    log("ERROR", "dvd-stream", f"{file_path.name}: {err_txt[:300]}")

    # ---------- HTTP Verbs ----------
    def do_GET(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)
        q = lambda k, default="": (qs.get(k) or [default])[0]

        # API routes
        if path == "/api/health":
            return self._send_json({"ok": True, "media_dir": str(self.server.media_dir), "ffmpeg": bool(shutil.which("ffmpeg"))})

        if path == "/api/movies":
            movies = self.server.db.list_movies(
                search=q("search"),
                fmt=q("format", "ALL"),
                ext=q("ext", "ALL"),
                tag=q("tag"),
                performer=q("performer"),
                organized=q("organized", "ALL"),
                sort=q("sort", "title"),
            )
            return self._send_json({"items": movies})

        m = re.fullmatch(r"/api/movies/(\d+)", path)
        if m:
            movie = self.server.db.get_movie(int(m.group(1)))
            return self._send_json(movie, 200 if movie else 404)

        if path == "/api/performers":
            return self._send_json({"items": self.server.db.list_performers(search=q("search"))})

        m = re.fullmatch(r"/api/performers/(\d+)", path)
        if m:
            perf = self.server.db.get_performer(int(m.group(1)))
            return self._send_json(perf, 200 if perf else 404)

        if path == "/api/tags":
            return self._send_json({"items": self.server.db.list_tags(search=q("search"))})

        if path == "/api/wishlist":
            return self._send_json({"items": self.server.db.list_wishlist(search=q("search"))})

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
                    "items": self.server.db.list_scrapers(),
                }
            )

        if path == "/api/scrapers/search":
            items = search_movies(self.server.db, q("q"), q("scraper", "ALL"))
            return self._send_json({"items": items})

        if path == "/api/scrapers/search-performers":
            items = search_performers(self.server.db, q("q"), q("scraper", "ALL"))
            return self._send_json({"items": items})

        if path == "/api/logs":
            return self._send_json({"items": get_logs(level=q("level", "ALL"), limit=200)})

        if path == "/api/tasks":
            return self._send_json({"items": get_tasks(limit=30)})

        if path == "/api/scraper-repos":
            return self._send_json({"items": self.server.db.list_scraper_repos()})

        if path == "/api/images/search":
            try:
                items = search_ddg_images(q("q"), limit=24)
                return self._send_json({"items": items})
            except Exception as exc:
                log("WARN", "image-search", f"DuckDuckGo search failed: {exc}")
                return self._send_json({"error": str(exc)}, 502)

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
            try:
                start_sec = float(q("start", "0") or 0)
            except ValueError:
                start_sec = 0.0
            try:
                duration_sec = float(q("duration", "0") or 0)
            except ValueError:
                duration_sec = 0.0
            return self._stream_dvd_ffmpeg(fp, start_sec=start_sec, duration_sec=duration_sec)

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
            if fp and fp.exists():
                return self._serve_file(fp)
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
        try:
            body = self._read_json()
        except Exception:
            return self._send_json({"error": "Invalid JSON body"}, 400)

        if path == "/api/scan":
            tid = start_task("Scan Library", "Scanning selected /media subfolders")
            try:
                res = scan_library(self.server.db)
                finish_task(tid, "done", f"{res['folders_scanned']} folder(s), +{res['files_added']} added, {res['files_updated']} updated, {res['files_removed']} removed" + "".join(f"; {e}" for e in res["errors"]))
                return self._send_json(res)
            except Exception as exc:
                finish_task(tid, "error", str(exc))
                return self._send_json({"error": str(exc)}, 500)

        if path == "/api/movies/bulk-organized":
            ids = [int(i) for i in (body.get("ids") or [])]
            count = self.server.db.bulk_set_organized(ids, bool(body.get("organized", True)))
            return self._send_json({"updated": count})

        if path == "/api/movies/identify":
            ids = [int(i) for i in (body.get("ids") or [])]
            scraper_id = body.get("scraper_id")
            if not ids:
                return self._send_json({"error": "No movies selected"}, 400)
            tid = start_task("Identify Movies", f"Scraping {len(ids)} selected movie(s)")

            def _run_identify() -> None:
                matched = 0
                missed = 0
                failed = 0
                status = "error"
                try:
                    for mid in ids:
                        label = f"movie #{mid}"
                        try:
                            mv = self.server.db.get_movie(mid)
                            if not mv:
                                continue
                            label = f"'{mv['title']}'"
                            res, err = fetch_movie_details(self.server.db, mv["title"], mv["year"], scraper_id)
                            if res:
                                self.server.db.update_movie(mid, res)
                                matched += 1
                                log("INFO", "identify", f"Matched {label} via {res.get('scraper_source', '?')}")
                            else:
                                missed += 1
                                log("WARN", "identify", f"No match for {label}" + (f" ({err})" if err else ""))
                        except Exception as exc:
                            # One bad item must not stop the rest of the batch
                            failed += 1
                            log("ERROR", "identify", f"Could not update {label}: {exc}")
                    status = "done"
                finally:
                    detail = f"Matched {matched}/{len(ids)}, missed {missed}"
                    if failed:
                        detail += f", failed {failed} (see logs)"
                    finish_task(tid, status, detail)

            import threading as _t
            _t.Thread(target=_run_identify, daemon=True).start()
            return self._send_json({"task_id": tid, "queued": len(ids)}, 202)

        if path == "/api/database/clear":
            tid = start_task("Clear Database", "Deleting records and cached images")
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
            count = self.server.db.delete_tag(str(body.get("name") or ""))
            return self._send_json({"updated": count})

        if path == "/api/tags/merge":
            count = self.server.db.merge_tags(str(body.get("source") or ""), str(body.get("target") or ""))
            return self._send_json({"updated": count})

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
            updated = self.server.db.add_movie_performer(
                int(m.group(1)),
                str(body.get("name") or ""),
                str(body.get("role") or ""),
            )
            return self._send_json(updated, 200 if updated else 400)

        m = re.fullmatch(r"/api/movies/(\d+)/cover-from-url", path)
        if m:
            mid = int(m.group(1))
            img_url = str(body.get("url") or "").strip()
            if not img_url.startswith(("http://", "https://")):
                return self._send_json({"error": "Valid image URL required"}, 400)
            try:
                fname = download_cover_image(self.server.db.posters_dir, mid, img_url)
                updated = self.server.db.update_movie(mid, {"poster_path": fname, "poster_url": img_url})
                log("INFO", "cover", f"Downloaded cover for movie #{mid} -> {fname}")
                return self._send_json(updated)
            except Exception as exc:
                log("ERROR", "cover", f"Failed downloading cover for movie #{mid}: {exc}")
                return self._send_json({"error": str(exc)}, 502)

        if path == "/api/wishlist":
            if not str(body.get("title", "")).strip():
                return self._send_json({"error": "Title is required"}, 400)
            return self._send_json(self.server.db.add_wishlist(body), 201)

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
                return self._send_json(created, 201)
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

        m = re.fullmatch(r"/api/movies/(\d+)", path)
        if m:
            try:
                updated = self.server.db.update_movie(int(m.group(1)), body)
                return self._send_json(updated, 200 if updated else 404)
            except DuplicateMovieError as exc:
                log("WARN", "api", f"PATCH /api/movies/{m.group(1)} rejected: {exc}")
                return self._send_json({"error": str(exc)}, 409)
            except Exception as exc:
                log("ERROR", "api", f"PATCH /api/movies/{m.group(1)} failed: {exc}")
                return self._send_json({"error": str(exc)}, 500)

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
            return self._send_json(updated, 200 if updated else 404)

        return self._send_json({"error": "Endpoint not found"}, 404)

    def do_DELETE(self) -> None:  # noqa: N802
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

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

        m = re.fullmatch(r"/api/wishlist/(\d+)", path)
        if m:
            ok = self.server.db.delete_wishlist(int(m.group(1)))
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
