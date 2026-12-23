"""Random-access reader for DVD-Video images (ISO-9660 directory + IFO navigation tables)."""

from __future__ import annotations

import re
import struct
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SECTOR = 2048
READ_SECTORS = 128
MAX_TABLE_BYTES = 32 * 1024 * 1024


class DvdError(Exception):
    """The image cannot be read as a DVD-Video disc."""


@dataclass
class Cell:
    first: int  # sectors, relative to the start of the title set's VOBs
    last: int
    seconds: float


@dataclass
class Program:
    """One playback chain (PGC) of the main title set."""

    seconds: float
    cells: list[Cell]
    time_unit: int = 0
    time_map: list[int] = field(default_factory=list)  # sector at (index + 1) * time_unit seconds


def _u16(data: bytes, offset: int) -> int:
    return struct.unpack_from(">H", data, offset)[0]


def _u32(data: bytes, offset: int) -> int:
    return struct.unpack_from(">I", data, offset)[0]


def _bcd(value: int) -> int:
    return (value >> 4) * 10 + (value & 0x0F)


def _dvd_time(data: bytes, offset: int) -> float:
    hours, minutes, seconds, frames = data[offset : offset + 4]
    fps = 25 if frames >> 6 == 1 else 30
    return _bcd(hours) * 3600 + _bcd(minutes) * 60 + _bcd(seconds) + _bcd(frames & 0x3F) / fps


class DvdImage:
    """Main title of a DVD image: real duration, time to sector lookup and direct sector reads."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.programs: list[Program] = []
        self.vobu_starts: list[int] = []
        self.video: dict[str, Any] | None = None
        self.audio: list[dict[str, Any]] = []
        self.subtitles: list[str] = []  # language codes, empty when the disc does not say
        try:
            with open(path, "rb") as f:
                files = self._video_ts_files(f)
                self._select_title_set(files)
                for suffix in ("IFO", "BUP"):
                    entry = files.get(f"VTS_{self.title_set}_0.{suffix}")
                    if entry and self._load_navigation(f, *entry):
                        break
                self.encrypted = self._is_encrypted(f)
        except (OSError, struct.error, IndexError) as exc:
            raise DvdError(f"Could not read {path.name}: {exc}") from exc

    # ---------- ISO-9660 ----------
    @staticmethod
    def _list_dir(f, lba: int, size: int) -> Iterator[tuple[str, int, int]]:
        f.seek(lba * SECTOR)
        data = f.read(min(size, MAX_TABLE_BYTES))
        pos = 0
        while pos < len(data):
            length = data[pos]
            if length < 34:  # records never cross a sector: the rest of this one is padding
                pos = (pos // SECTOR + 1) * SECTOR
                continue
            name = data[pos + 33 : pos + 33 + data[pos + 32]].decode("latin-1").split(";")[0].upper()
            yield name, struct.unpack_from("<I", data, pos + 2)[0], struct.unpack_from("<I", data, pos + 10)[0]
            pos += length

    def _video_ts_files(self, f) -> dict[str, tuple[int, int]]:
        f.seek(16 * SECTOR)
        volume = f.read(SECTOR)
        if volume[1:6] != b"CD001":
            raise DvdError(f"{self.path.name} has no ISO-9660 index")
        root_lba, root_size = struct.unpack_from("<I", volume, 158)[0], struct.unpack_from("<I", volume, 166)[0]
        for name, lba, size in self._list_dir(f, root_lba, root_size):
            if name == "VIDEO_TS":
                return {n: (file_lba, n_bytes) for n, file_lba, n_bytes in self._list_dir(f, lba, size)}
        raise DvdError(f"{self.path.name} has no VIDEO_TS folder")

    def _select_title_set(self, files: dict[str, tuple[int, int]]) -> None:
        sets: dict[str, list[tuple[str, int, int]]] = {}
        for name, (lba, size) in files.items():
            m = re.fullmatch(r"VTS_(\d{2})_([1-9])\.VOB", name)
            if m and size:
                sets.setdefault(m.group(1), []).append((m.group(2), lba, size // SECTOR))
        if not sets:
            raise DvdError(f"{self.path.name} has no playable VOB files")
        self.title_set = max(sets, key=lambda k: sum(n for _, _, n in sets[k]))
        self.extents = [(lba, count) for _, lba, count in sorted(sets[self.title_set])]
        self.total_sectors = sum(count for _, count in self.extents)

    # ---------- IFO ----------
    def _load_navigation(self, f, lba: int, size: int) -> bool:
        f.seek(lba * SECTOR)
        ifo = f.read(min(size, MAX_TABLE_BYTES))
        if ifo[:12] != b"DVDVIDEO-VTS":
            return False
        self._parse_streams(ifo)
        try:
            programs = self._parse_programs(ifo)
        except (struct.error, IndexError, ValueError):
            return False
        if not programs:
            return False
        self.programs = programs
        try:
            table = _u32(ifo, 0xE4) * SECTOR
            count = (_u32(ifo, table) + 1 - 4) // 4
            starts = list(struct.unpack_from(f">{count}I", ifo, table + 4)) if table and count > 0 else []
            if starts == sorted(starts):
                self.vobu_starts = starts
        except struct.error:
            pass  # only used to start exactly on a video unit
        return True

    def _parse_streams(self, ifo: bytes) -> None:
        """Picture format, audio tracks and subtitles, as declared for the whole title set."""
        if len(ifo) < SECTOR or self.video:
            return
        first, second = ifo[0x200], ifo[0x201]
        pal = (first >> 4) & 3 == 1
        size = (second >> 2) & 3
        height = 576 if pal else 480
        self.video = {
            "codec": "MPEG-2" if first >> 6 == 1 else "MPEG-1",
            "standard": "PAL" if pal else "NTSC",
            "width": (720, 704, 352, 352)[size],
            "height": height // 2 if size == 3 else height,
            "aspect": "16:9" if (first >> 2) & 3 == 3 else "4:3",
        }

        def _language(at: int) -> str:
            code = ifo[at : at + 2].decode("latin-1").lower()
            return code if re.fullmatch("[a-z]{2}", code) and code != "xx" else ""

        for i in range(min(8, _u16(ifo, 0x202))):
            at = 0x204 + i * 8
            self.audio.append({
                "codec": {0: "Dolby Digital", 2: "MPEG", 3: "MPEG", 4: "PCM", 6: "DTS"}.get(ifo[at] >> 5, ""),
                "channels": (ifo[at + 1] & 7) + 1,
                "language": _language(at + 2),
            })
        # Widescreen and letterbox versions of one language are listed separately
        self.subtitles = list(dict.fromkeys(_language(0x256 + i * 6 + 2) for i in range(min(32, _u16(ifo, 0x254)))))

    def _parse_programs(self, ifo: bytes) -> list[Program]:
        table = _u32(ifo, 0xCC) * SECTOR
        candidates: list[tuple[int, Program]] = []
        for number in range(_u16(ifo, table)):
            pgc = table + _u32(ifo, table + 8 + number * 8 + 4)
            cells = []
            cell_table = pgc + _u16(ifo, pgc + 0xE8)
            for i in range(ifo[pgc + 3]):
                at = cell_table + i * 24
                if (ifo[at] >> 4) & 3 == 1 and ifo[at] >> 6 > 1:
                    continue  # alternative camera angle of the previous cell
                cell = Cell(_u32(ifo, at + 8), _u32(ifo, at + 20), _dvd_time(ifo, at + 4))
                if cell.first <= cell.last < self.total_sectors:
                    cells.append(cell)
            seconds = sum(c.seconds for c in cells)
            if seconds > 0:
                program = Program(seconds, cells)
                self._load_time_map(ifo, number, program)
                candidates.append((number, program))

        # A film is one chain; episodes are several. Skip chains that replay the same sectors.
        chosen: list[tuple[int, Program]] = []
        for number, program in sorted(candidates, key=lambda c: -c[1].seconds):
            used = [c for _, p in chosen for c in p.cells]
            if not any(a.first <= b.last and b.first <= a.last for a in program.cells for b in used):
                chosen.append((number, program))
        return [program for _, program in sorted(chosen, key=lambda c: c[0])]

    @staticmethod
    def _load_time_map(ifo: bytes, number: int, program: Program) -> None:
        try:
            table = _u32(ifo, 0xD4) * SECTOR
            if not table or number >= _u16(ifo, table):
                return
            at = table + _u32(ifo, table + 8 + number * 4)
            entries = struct.unpack_from(f">{_u16(ifo, at + 2)}I", ifo, at + 4)
        except struct.error:
            return
        if ifo[at] and entries:
            program.time_unit = ifo[at]
            program.time_map = [e & 0x7FFFFFFF for e in entries]

    # ---------- Lookup ----------
    @property
    def duration(self) -> float:
        """Real length in seconds, or 0 when the navigation tables are unusable."""
        return sum(p.seconds for p in self.programs)

    def ranges_from(self, seconds: float, estimated_duration: float = 0.0) -> list[tuple[int, int]]:
        """Sector ranges (first, last) that play from the given time to the end."""
        seconds = max(0.0, seconds)
        if not self.programs:
            ratio = min(0.99, seconds / estimated_duration) if estimated_duration > 0 else 0.0
            return [(int(self.total_sectors * ratio), self.total_sectors - 1)]
        seconds = min(seconds, max(0.0, self.duration - 1))
        for index, program in enumerate(self.programs):
            if seconds < program.seconds or index == len(self.programs) - 1:
                break
            seconds -= program.seconds
        cell_index, sector = self._locate(program, seconds)
        following = program.cells[cell_index + 1 :] + [c for p in self.programs[index + 1 :] for c in p.cells]
        return [(sector, program.cells[cell_index].last)] + [(c.first, c.last) for c in following]

    def _locate(self, program: Program, seconds: float) -> tuple[int, int]:
        if program.time_map:
            step = int(seconds // program.time_unit)
            points = [program.cells[0].first, *program.time_map]
            if step < len(points):
                sector = points[step]
                if step + 1 < len(points) and points[step + 1] > sector:
                    sector += int((points[step + 1] - sector) * (seconds / program.time_unit - step))
                for i, cell in enumerate(program.cells):
                    if cell.first <= sector <= cell.last:
                        return i, self._align(sector, cell)
        for i, cell in enumerate(program.cells):
            if seconds < cell.seconds or i == len(program.cells) - 1:
                break
            seconds -= cell.seconds
        ratio = min(1.0, seconds / cell.seconds) if cell.seconds else 0.0
        return i, self._align(cell.first + int((cell.last - cell.first) * ratio), cell)

    def _align(self, sector: int, cell: Cell) -> int:
        i = bisect_right(self.vobu_starts, sector) - 1
        return max(cell.first, self.vobu_starts[i]) if i >= 0 else sector

    # ---------- Reading ----------
    def _read_sectors(self, f, sector: int, count: int) -> bytes:
        for lba, length in self.extents:
            if sector < length:
                f.seek((lba + sector) * SECTOR)
                return f.read(min(count, length - sector) * SECTOR)
            sector -= length
        return b""

    def read(self, ranges: list[tuple[int, int]]) -> Iterator[bytes]:
        with open(self.path, "rb", buffering=0) as f:
            for first, last in ranges:
                while first <= last:
                    data = self._read_sectors(f, first, min(READ_SECTORS, last - first + 1))
                    if not data:
                        return
                    yield data
                    first += max(1, len(data) // SECTOR)

    def _is_encrypted(self, f) -> bool:
        """True when video or audio packs are still scrambled (CSS)."""
        for part in range(1, 6):
            data = self._read_sectors(f, self.total_sectors * part // 6, READ_SECTORS)
            for at in range(0, len(data) - SECTOR + 1, SECTOR):
                pack = data[at : at + 21]
                if pack[:4] == b"\x00\x00\x01\xba" and pack[14:17] == b"\x00\x00\x01":
                    if pack[17] in (0xBD, 0xC0, 0xE0) and pack[20] & 0x30:
                        return True
        return False
