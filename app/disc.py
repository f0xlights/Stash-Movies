"""Open disc images for playback: direct reads when possible, 7-Zip for UDF-only images."""

from __future__ import annotations

import re
import shutil
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from .bluray import BlurayError, BlurayImage, is_bluray
from .dvd import SECTOR, DvdError, DvdImage


@dataclass
class Disc:
    path: Path
    image: DvdImage | BlurayImage | None = None
    vobs: list[str] = field(default_factory=list)  # 7-Zip fallback
    vob_bytes: int = 0
    error: str = ""

    def read_from(self, seconds: float, duration: float) -> Iterator[bytes]:
        if self.image:
            return self.image.read(self.image.ranges_from(seconds, duration))
        return self._extract(seconds, duration)

    def _extract(self, seconds: float, duration: float) -> Iterator[bytes]:
        """7-Zip cannot seek inside a file, so everything before the position is read and dropped."""
        skip = int(self.vob_bytes * min(0.98, seconds / duration)) // SECTOR * SECTOR
        cmd = ["7z", "e", "-so", str(self.path), *self.vobs]
        proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
        assert proc.stdout
        try:
            while data := proc.stdout.read(min(1024 * 1024, skip) if skip else 65536):
                if skip:
                    skip -= len(data)
                else:
                    yield data
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()


def open_disc(path: Path) -> Disc:
    try:
        st = path.stat()
        return _open_disc(path, st.st_size, st.st_mtime_ns)
    except (OSError, DvdError, BlurayError) as exc:
        return Disc(path, error=f"{exc}. Try Open Full Disc (VLC / M3U).")


@lru_cache(maxsize=64)
def _open_disc(path: Path, _size: int, _mtime: int) -> Disc:
    try:
        image = _open_image(path)
    except DvdError:
        vobs, total = _list_vobs(path)
        if vobs:
            return Disc(path, vobs=vobs, vob_bytes=total)
        raise  # not cached, so a temporary read error can be retried
    error = ""
    if image.encrypted:
        error = f"This disc image is still copy-protected ({'AACS' if isinstance(image, BlurayImage) else 'CSS'}), so it cannot be played in the browser. Try Open Full Disc (VLC / M3U)."
    return Disc(path, image=image, error=error)


def _open_image(path: Path) -> DvdImage | BlurayImage:
    try:
        return DvdImage(path)
    except DvdError as exc:
        if not is_bluray(path):
            raise
        not_a_dvd = exc
    try:
        return BlurayImage(path)
    except BlurayError as exc:
        raise exc from not_a_dvd  # not a DvdError, as there are no VOB files to look for


def _list_vobs(path: Path) -> tuple[list[str], int]:
    """Return the largest title set's (VOB entries, total bytes) as listed by 7-Zip."""
    if not shutil.which("7z"):
        return [], 0
    try:
        proc = subprocess.run(["7z", "l", "-slt", str(path)], stdin=subprocess.DEVNULL, text=True, errors="replace", capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return [], 0
    groups: dict[str, list[tuple[str, int]]] = {}
    name = ""
    for line in proc.stdout.splitlines():
        if line.startswith("Path = "):
            name = line[7:].strip()
        elif line.startswith("Size = ") and line[7:].strip().isdigit():
            m = re.search(r"VIDEO_TS/VTS_(\d{2})_[1-9]\.VOB$", name.replace("\\", "/"), re.IGNORECASE)
            if m:
                groups.setdefault(m.group(1), []).append((name, int(line[7:])))
    if not groups:
        return [], 0
    best = sorted(max(groups.values(), key=lambda g: sum(size for _, size in g)))
    return [n for n, _ in best], sum(size for _, size in best)
