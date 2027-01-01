"""FFmpeg helpers: encoder selection (iGPU or CPU), live streams and preview images."""

from __future__ import annotations

import collections
import hashlib
import json
import os
import re
import select
import shutil
import socket
import subprocess
import threading
from collections.abc import Callable, Iterable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from .bluray import BlurayImage
from .dvd import DvdImage
from .logger import log

SPRITE_COLS = 10
SPRITE_ROWS = 10
TILE_W = 160
TILE_H = 90
PREVIEW_VERSION = 2  # raise it to create saved previews again
FRAME_BYTES = 1_000_000  # enough for the first complete picture at any DVD bitrate
BLURAY_FRAME_BYTES = 2_500_000

_SQUARE_PIXELS = "scale=trunc(iw*sar/2)*2:ih,setsar=1"
_TILE_FILTER = (
    f"{_SQUARE_PIXELS},scale={TILE_W}:{TILE_H}:force_original_aspect_ratio=decrease,pad={TILE_W}:{TILE_H}:-1:-1"
)


def _env_enabled(name: str) -> bool:
    return os.environ.get(name, "auto").strip().lower() not in ("off", "0", "no", "false", "none", "cpu")


def previews_enabled() -> bool:
    return _env_enabled("PREVIEWS") and bool(shutil.which("ffmpeg"))


# ---------- Encoder selection ----------
def _vaapi_args(device: str, low_power: bool) -> tuple[list[str], list[str]]:
    encoder = ["-c:v", "h264_vaapi", "-qp", "22", "-bf", "0"]
    if low_power:
        encoder += ["-low_power", "1"]
    return ["-vaapi_device", device], encoder


_CPU_ARGS: tuple[list[str], list[str]] = ([], ["-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p"])
_gpu_lock = threading.Lock()
_gpu_checked = False
_gpu_args: tuple[list[str], list[str]] | None = None


def gpu_args() -> tuple[list[str], list[str]] | None:
    """Working VAAPI arguments, found once with a short test encode. None means use the CPU."""
    global _gpu_checked, _gpu_args
    with _gpu_lock:
        if not _gpu_checked:
            _gpu_args = _find_gpu()
            _gpu_checked = True
        return _gpu_args


def _find_gpu() -> tuple[list[str], list[str]] | None:
    if not _env_enabled("HWACCEL"):
        log("INFO", "transcode", "Hardware encoding is turned off (HWACCEL)")
        return None
    devices = sorted(Path("/dev/dri").glob("renderD*"))
    if not devices:
        log("INFO", "transcode", "No /dev/dri device in the container: encoding on the CPU")
        return None
    error = ""
    for device in devices:
        for low_power in (False, True):
            before, encoder = _vaapi_args(str(device), low_power)
            cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", *before]
            cmd += ["-f", "lavfi", "-i", "color=black:s=720x576:r=25:d=0.4", "-vf", "format=nv12,hwupload", *encoder, "-f", "null", "-"]
            try:
                proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, errors="replace", timeout=15)
            except (OSError, subprocess.TimeoutExpired) as exc:
                error = str(exc)
                continue
            if proc.returncode == 0:
                log("INFO", "transcode", f"Encoding on the iGPU ({device}{', low power' if low_power else ''})")
                return before, encoder
            error = proc.stderr.strip()
    log("WARN", "transcode", f"iGPU found but not usable, encoding on the CPU: {error[-300:]}")
    return None


def _shape_filter(image: DvdImage | BlurayImage | None) -> str:
    """Use the picture shape in the index of a DVD, as players do: the video of many 16:9 discs says 4:3."""
    aspect = image.video["aspect"] if isinstance(image, DvdImage) and image.video else ""
    return f"setdar={aspect.replace(':', '/')}," if aspect else ""


def _stream_command(args: tuple[list[str], list[str]], image: DvdImage | BlurayImage | None = None) -> list[str]:
    before, encoder = args
    bluray = isinstance(image, BlurayImage)
    filters = _shape_filter(image) + "bwdif=mode=send_frame:deint=interlaced"
    if bluray:  # the CPU alone may be too slow for full HD
        filters += f",scale=-2:'min({1080 if before else 720},ih)'"
    if before:
        filters += ",format=nv12,hwupload"
    return [
        "ffmpeg", "-hide_banner", "-loglevel", "error", *before,
        "-fflags", "+genpts", "-f", "mpegts" if bluray else "mpeg", "-i", "pipe:0",
        "-map", "0:v:0", "-map", "0:a:0?",
        "-vf", filters, *encoder,
        # A fragment is sent at each keyframe, so frequent keyframes make playback start sooner
        "-force_key_frames", "expr:gte(t,n_forced)",
        "-af", "aresample=async=1000", "-c:a", "aac", "-ac", "2", "-b:a", "160k",
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-f", "mp4", "pipe:1",
    ]  # fmt: skip


# ---------- Live stream ----------
def client_gone(conn: socket.socket) -> bool:
    try:
        readable, _, _ = select.select([conn], [], [], 0)
        return bool(readable) and conn.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


def _run_stream(
    args: tuple[list[str], list[str]], source: Iterable[bytes], conn: socket.socket, errors: collections.deque,
    image: DvdImage | BlurayImage | None,
) -> Iterator[bytes]:
    proc = subprocess.Popen(_stream_command(args, image), stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    assert proc.stdin and proc.stdout and proc.stderr

    def feed() -> None:
        try:
            for data in source:
                proc.stdin.write(data)
        except (OSError, ValueError):
            pass  # FFmpeg stopped, or the disc could not be read further
        finally:
            close = getattr(source, "close", None)
            if close:
                close()
            try:
                proc.stdin.close()
            except OSError:
                pass

    def drain() -> None:  # a damaged disc logs a lot: an unread pipe would block FFmpeg
        for line in proc.stderr:
            errors.append(line.decode("utf-8", errors="replace").strip())

    threads = [threading.Thread(target=feed, daemon=True), threading.Thread(target=drain, daemon=True)]
    for t in threads:
        t.start()
    try:
        while True:
            ready, _, _ = select.select([proc.stdout], [], [], 2)
            if not ready:
                if client_gone(conn):
                    return
                continue
            chunk = os.read(proc.stdout.fileno(), 65536)
            if not chunk:
                return
            yield chunk
    finally:
        proc.kill()
        proc.wait()
        for t in threads:
            t.join(timeout=5)
        proc.stdout.close()


def stream_mp4(
    name: str, open_source: Callable[[], Iterable[bytes]], conn: socket.socket, image: DvdImage | BlurayImage | None = None
) -> Iterator[bytes]:
    """Yield a fragmented MP4. Falls back to the CPU when the iGPU produces nothing."""
    gpu = gpu_args()
    for args in ([gpu] if gpu else []) + [_CPU_ARGS]:
        errors: collections.deque[str] = collections.deque(maxlen=5)
        started = False
        for chunk in _run_stream(args, open_source(), conn, errors, image):
            started = True
            yield chunk
        if started or client_gone(conn):
            return
        where = "CPU" if args is _CPU_ARGS else "iGPU, retrying on the CPU"
        log("ERROR", "dvd-stream", f"{name}: FFmpeg produced no video ({where}): {' | '.join(errors)[:300]}")


# ---------- Preview images ----------
_preview_locks: dict[str, threading.Lock] = collections.defaultdict(threading.Lock)
_sprite_slot = threading.Semaphore(1)


def _jpeg(input_args: list[str], filters: str, data: bytes | None = None) -> bytes:
    cmd = ["ffmpeg", "-hide_banner", "-loglevel", "quiet", "-threads", "1", *input_args]
    cmd += ["-frames:v", "1", "-vf", filters, "-q:v", "4", "-c:v", "mjpeg", "-f", "image2pipe", "pipe:1"]
    stdin = {"input": data} if data is not None else {"stdin": subprocess.DEVNULL}
    try:
        return subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=30, **stdin).stdout
    except (OSError, subprocess.TimeoutExpired):
        return b""


def _disc_frame(image: DvdImage | BlurayImage, seconds: float, duration: float, filters: str) -> bytes:
    bluray = isinstance(image, BlurayImage)
    data = b""
    for part in image.read(image.ranges_from(seconds, duration)):
        data += part
        if len(data) >= (BLURAY_FRAME_BYTES if bluray else FRAME_BYTES):
            break
    # Not "nokey": on interlaced discs the second half of a key frame is a P picture, and its lines would stay green
    return _jpeg(["-skip_frame", "bidir", "-f", "mpegts" if bluray else "mpeg", "-i", "pipe:0"], _shape_filter(image) + filters, data)


def _poster(path: Path, image: DvdImage | BlurayImage | None, duration: float) -> bytes:
    filters = f"{_SQUARE_PIXELS},scale='min(960,iw)':-2"
    if image:
        frames = [_disc_frame(image, duration * at, duration, filters) for at in (0.08, 0.2, 0.4)]
    else:
        frames = [_jpeg(["-ss", str(at), "-i", str(path)], filters) for at in (300, 60, 5, 0)]
    # The largest JPEG has the most detail, which avoids black frames and fades
    return max(frames, key=len)


def _sprite(image: DvdImage | BlurayImage, duration: float) -> bytes:
    count = SPRITE_COLS * SPRITE_ROWS
    with _sprite_slot, ThreadPoolExecutor(2) as pool:
        times = [duration * (i + 0.5) / count for i in range(count)]
        tiles = list(pool.map(lambda t: _disc_frame(image, t, duration, _TILE_FILTER), times))
    if not any(tiles):
        return b""
    filler = next(t for t in tiles if t)
    for i, tile in enumerate(tiles):  # keep every tile in its place when a frame is unreadable
        filler = tiles[i] = tile or filler
    return _jpeg(["-f", "image2pipe", "-c:v", "mjpeg", "-i", "pipe:0"], f"tile={SPRITE_COLS}x{SPRITE_ROWS}", b"".join(tiles))


def cached_preview(folder: Path, file_id: int, kind: str) -> Path | None:
    """The saved preview, found without looking at the media file: that would start its hard disk."""
    return next(folder.glob(f"{file_id}-{kind}-*.jpg"), None)


def preview_file(folder: Path, file_id: int, kind: str, path: Path, image: DvdImage | BlurayImage | None, duration: float) -> Path | None:
    """Cached "poster" or "sprite" JPEG of a media file, created on first use."""
    st = path.stat()
    key = f"{PREVIEW_VERSION}|{path}|{st.st_size}|{st.st_mtime_ns}"
    if "16/9" in _shape_filter(image):  # saved before the index was used, some of these have the wrong shape
        key += "|16:9"
    version = hashlib.sha1(key.encode()).hexdigest()[:12]
    target = folder / f"{file_id}-{kind}-{version}.jpg"
    with _preview_locks[f"{file_id}-{kind}"]:
        if target.exists():
            return target
        if kind == "sprite":
            data = _sprite(image, duration) if image else b""
        else:
            data = _poster(path, image, duration)
        if not data:
            return None
        folder.mkdir(parents=True, exist_ok=True)
        for old in folder.glob(f"{file_id}-{kind}-*"):
            old.unlink(missing_ok=True)
        partial = target.with_suffix(".tmp")
        partial.write_bytes(data)
        partial.replace(target)
        return target


def prune_previews(folder: Path, file_ids: set[int]) -> None:
    """Delete previews of files that are no longer in the library."""
    if not folder.is_dir():
        return
    for item in folder.iterdir():
        m = re.match(r"(\d+)-(?:poster|sprite)-", item.name)
        if m and int(m.group(1)) not in file_ids:
            item.unlink(missing_ok=True)


# ---------- File details ----------
def probe_file(path: Path) -> dict[str, Any]:
    """Length, picture, audio and subtitles of a video file, in the form used for discs."""
    info: dict[str, Any] = {"error": "", "duration": 0, "episodes": 1, "protection": "", "video": None, "audio": [], "subtitles": []}
    cmd = ["ffprobe", "-v", "error", "-of", "json", "-show_format", "-show_streams", str(path)]
    try:
        proc = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, timeout=30)
        data = json.loads(proc.stdout or b"{}")
    except (OSError, ValueError, subprocess.TimeoutExpired):
        data = {}
    for s in data.get("streams", []):
        codec = str(s.get("codec_name") or "").upper()
        language = str((s.get("tags") or {}).get("language") or "")
        language = "" if language == "und" else language
        if s.get("codec_type") == "video" and not info["video"] and not (s.get("disposition") or {}).get("attached_pic"):
            info["video"] = {"codec": codec, "standard": "", "width": s.get("width"), "height": s.get("height"),
                             "aspect": s.get("display_aspect_ratio") or ""}
        elif s.get("codec_type") == "audio":
            info["audio"].append({"codec": codec, "channels": s.get("channels") or 0, "language": language})
        elif s.get("codec_type") == "subtitle":
            info["subtitles"].append(language)
    if not info["video"]:
        info["error"] = "The details of this file cannot be read"
    else:
        info["duration"] = float((data.get("format") or {}).get("duration") or 0)
    return info
