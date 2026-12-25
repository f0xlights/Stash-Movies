"""Random-access reader for Blu-ray images (UDF 2.50 directory + BDMV playlists and clip indexes)."""

from __future__ import annotations

import re
import struct
from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, BinaryIO

SECTOR = 2048
PACKET = 192  # a transport stream packet with its arrival time
UNIT = 32 * PACKET  # the discs are read and encrypted in units of 32 packets
READ_BYTES = UNIT * 40
CLOCK = 45000  # ticks a second in playlists
MAX_FILE_BYTES = 32 * 1024 * 1024  # directories, playlists and indexes are much smaller
MAX_PLAYLISTS = 2000

VIDEO_CODECS = {0x01: "MPEG-1", 0x02: "MPEG-2", 0x1B: "H.264", 0x20: "H.264", 0x24: "HEVC", 0xEA: "VC-1"}
AUDIO_CODECS = {
    0x03: "MPEG", 0x04: "MPEG", 0x80: "PCM", 0x81: "Dolby Digital", 0x82: "DTS", 0x83: "Dolby TrueHD",
    0x84: "Dolby Digital Plus", 0x85: "DTS-HD", 0x86: "DTS-HD Master Audio",
}  # fmt: skip
VIDEO_SIZES = {1: (720, 480, "480i"), 2: (720, 576, "576i"), 3: (720, 480, "480p"), 4: (1920, 1080, "1080i"),
               5: (1280, 720, "720p"), 6: (1920, 1080, "1080p"), 7: (720, 576, "576p"), 8: (3840, 2160, "2160p")}  # fmt: skip
AUDIO_CHANNELS = {1: 1, 3: 2, 6: 6, 12: 8}


class BlurayError(Exception):
    """The image cannot be read as a Blu-ray disc."""


@dataclass
class Clip:
    """The part of one stream file that a playlist plays."""

    name: str
    start: int  # ticks, on the clock of the stream
    end: int
    extents: list[tuple[int, int]] = field(default_factory=list)  # (byte position in the image, bytes)
    size: int = 0
    times: list[int] = field(default_factory=list)  # ticks at which decoding can start
    packets: list[int] = field(default_factory=list)  # and the packet where each one is

    @property
    def seconds(self) -> float:
        return (self.end - self.start) / CLOCK

    def offset(self, seconds: float) -> int:
        """Where to start reading to play from this time."""
        if self.times:
            i = max(0, bisect_right(self.times, self.start + int(seconds * CLOCK)) - 1)
            position = self.packets[i] * PACKET
        else:
            position = int(self.size * min(1.0, seconds / self.seconds)) if self.seconds else 0
        return min(position, max(0, self.size - UNIT)) // PACKET * PACKET

    def last(self) -> int:
        """The end of the played part, or of the file if it plays to the end."""
        i = bisect_right(self.times, self.end)
        return min(self.size, self.packets[i] * PACKET) if i < len(self.times) else self.size


def _u16(data: bytes, at: int) -> int:
    return struct.unpack_from(">H", data, at)[0]


def _u32(data: bytes, at: int) -> int:
    return struct.unpack_from(">I", data, at)[0]


# ---------- UDF ----------
@dataclass
class _Node:
    size: int
    extents: list[tuple[int, int]]  # (byte position in the image, bytes)
    inline: bytes | None = None


class Udf:
    """The directory of a UDF image, including the metadata partition of UDF 2.50."""

    def __init__(self, f: BinaryIO) -> None:
        self.f = f
        anchor = self._sector(256)
        if self._tag(anchor) != 2:
            raise BlurayError("The image has no UDF index")
        length, first = struct.unpack_from("<II", anchor, 16)
        physical: dict[int, int] = {}
        volume = b""
        for i in range(min(length // SECTOR, 64)):
            sector = self._sector(first + i)
            tag = self._tag(sector)
            if tag == 5:
                physical[struct.unpack_from("<H", sector, 22)[0]] = struct.unpack_from("<I", sector, 188)[0]
            elif tag == 6:
                volume = sector
            elif tag == 8:
                break
        if not volume or not physical:
            raise BlurayError("The image has no UDF volume")
        # Each partition is a list of (first block, blocks, sector), or one that starts at a sector
        self.partitions: list[int | _Node] = []
        at = 440
        for _ in range(min(struct.unpack_from("<I", volume, 268)[0], 8)):
            kind, size = volume[at], volume[at + 1]
            number = struct.unpack_from("<H", volume, at + (4 if kind == 1 else 38))[0]
            start = physical.get(number, next(iter(physical.values())))
            if kind == 2 and b"Metadata" in volume[at + 4 : at + 36]:
                main, mirror = struct.unpack_from("<II", volume, at + 40)
                self.partitions.append(start)  # the metadata file itself is in the physical partition
                index = len(self.partitions) - 1
                try:
                    node = self._node(main, index)
                except BlurayError:
                    node = self._node(mirror, index)
                self.partitions[index] = node
            else:
                self.partitions.append(start)
            at += max(size, 6)
        block, partition = struct.unpack_from("<IH", volume, 248 + 4)
        root = self._sector_of(block, partition)
        if self._tag(root) != 256:
            raise BlurayError("The image has no UDF root folder")
        self.root = self._node(*struct.unpack_from("<IH", root, 400 + 4))

    def _sector(self, number: int) -> bytes:
        self.f.seek(number * SECTOR)
        return self.f.read(SECTOR)

    @staticmethod
    def _tag(data: bytes) -> int:
        if len(data) < 16 or (sum(data[:4]) + sum(data[5:16])) & 0xFF != data[4]:
            return 0
        return struct.unpack_from("<H", data)[0]

    def _position(self, block: int, partition: int) -> int:
        """Byte position of a block of a partition."""
        if partition >= len(self.partitions):
            raise BlurayError("The UDF index of the image is damaged")
        where = self.partitions[partition]
        if isinstance(where, int):
            return (where + block) * SECTOR
        offset = block * SECTOR
        for start, length in where.extents:
            if offset < length:
                return start + offset
            offset -= length
        raise BlurayError("The UDF index of the image is damaged")

    def _sector_of(self, block: int, partition: int) -> bytes:
        self.f.seek(self._position(block, partition))
        return self.f.read(SECTOR)

    def _node(self, block: int, partition: int) -> _Node:
        data = self._sector_of(block, partition)
        tag = self._tag(data)
        if tag not in (261, 266):
            raise BlurayError("The UDF index of the image is damaged")
        base = 176 if tag == 261 else 216
        attributes, length = struct.unpack_from("<II", data, base - 8)
        kind = struct.unpack_from("<H", data, 34)[0] & 7
        size = struct.unpack_from("<Q", data, 56)[0]
        table = data[base + attributes : base + attributes + length]
        if kind == 3:
            return _Node(size, [], table[:size])
        extents: list[tuple[int, int]] = []
        step = 8 if kind == 0 else 16
        left = size
        for _ in range(1000):  # tables, each one can continue in another
            following = None
            for at in range(0, len(table) - step + 1, step):
                raw, start = struct.unpack_from("<II", table, at)
                part = partition if kind == 0 else struct.unpack_from("<H", table, at + 8)[0]
                n_bytes = raw & 0x3FFFFFFF
                if not n_bytes:
                    break
                if raw >> 30 == 3:
                    following = (start, part)
                    break
                n_bytes = min(n_bytes, left)
                if n_bytes:
                    extents.append((self._position(start, part), n_bytes))
                    left -= n_bytes
            if not following or left <= 0:
                break
            more = self._sector_of(*following)
            if self._tag(more) != 258:
                break
            table = more[24 : 24 + struct.unpack_from("<I", more, 20)[0]]
        return _Node(size, extents)

    def read(self, node: _Node) -> bytes:
        if node.inline is not None:
            return node.inline
        if node.size > MAX_FILE_BYTES:
            raise BlurayError("The UDF index of the image is damaged")
        out = b""
        for start, length in node.extents:
            self.f.seek(start)
            out += self.f.read(length)
        return out

    def children(self, node: _Node) -> dict[str, tuple[int, int]]:
        """Names in a folder, in capitals, with the place of their entry."""
        data = self.read(node)
        found = {}
        at = 0
        while at + 38 <= len(data) and struct.unpack_from("<H", data, at)[0] == 257:
            flags, name_length = data[at + 18], data[at + 19]
            block, partition = struct.unpack_from("<IH", data, at + 24)
            start = at + 38 + struct.unpack_from("<H", data, at + 36)[0]
            raw = data[start : start + name_length]
            if raw and not flags & 0x0C:  # deleted, or the parent folder
                name = raw[1:].decode("utf-16-be" if raw[0] in (16, 255) else "latin-1", errors="replace")
                found[name.upper()] = (block, partition)
            at = (start + name_length + 3) // 4 * 4
        return found

    def folder(self, *names: str) -> dict[str, tuple[int, int]]:
        children = self.children(self.root)
        for name in names:
            if name not in children:
                raise BlurayError(f"The image has no {name} folder")
            children = self.children(self._node(*children[name]))
        return children

    def file(self, entry: tuple[int, int]) -> _Node:
        return self._node(*entry)


def is_bluray(path: Path) -> bool:
    """Whether the image has the folder of a Blu-ray disc. Reads only a few sectors."""
    try:
        with open(path, "rb") as f:
            return "PLAYLIST" in Udf(f).folder("BDMV")
    except (OSError, BlurayError, struct.error, IndexError):
        return False


# ---------- BDMV ----------
def _parse_playlist(data: bytes) -> tuple[list[Clip], bytes]:
    """The clips of a playlist, and the table with the streams of the first one."""
    if data[:4] != b"MPLS":
        return [], b""
    at = _u32(data, 8)
    count = _u16(data, at + 6)
    at += 10
    clips, streams = [], b""
    for _ in range(count):
        length = _u16(data, at)
        item = data[at + 2 : at + 2 + length]
        name = item[:5].decode("ascii", errors="replace")
        start, end = _u32(item, 12), _u32(item, 16)
        if end > start:
            table = 32
            if item[10] & 0x10:  # other camera angles come first
                table = 34 + (item[32] - 1) * 10
            streams = streams or item[table:]
            clips.append(Clip(name, start, end))
        at += 2 + length
    return clips, streams


def _parse_streams(table: bytes) -> tuple[dict[str, Any] | None, list[dict[str, Any]], list[str]]:
    video, audio, subtitles = None, [], []
    n_video, n_audio, n_subtitles = table[4], table[5], table[6]
    at = 16
    for i in range(n_video + n_audio + n_subtitles):
        at += 1 + table[at]
        length = table[at]
        entry = table[at + 1 : at + 1 + length]
        at += 1 + length
        if len(entry) < 2:
            continue
        if i < n_video:
            width, height, name = VIDEO_SIZES.get(entry[1] >> 4, (0, 0, ""))
            video = video or {"codec": VIDEO_CODECS.get(entry[0], ""), "standard": name, "width": width, "height": height,
                              "aspect": "16:9" if width > 720 else ""}  # fmt: skip
            continue
        is_audio = i < n_video + n_audio
        raw = entry[2:5] if is_audio else entry[1:4]
        language = raw.decode("latin-1").lower()
        language = language if re.fullmatch("[a-z]{3}", language) and language != "und" else ""
        if is_audio:
            audio.append({"codec": AUDIO_CODECS.get(entry[0], ""), "channels": AUDIO_CHANNELS.get(entry[1] >> 4, 0), "language": language})
        else:
            subtitles.append(language)
    return video, audio, list(dict.fromkeys(subtitles))


def _parse_index(data: bytes) -> tuple[list[int], list[int]]:
    """The times of a clip at which decoding can start, with their packets."""
    if data[:4] != b"HDMV" or not _u32(data, 16):
        return [], []
    base = _u32(data, 16) + 6  # after the length and the type
    if not data[base + 1]:
        return [], []
    # The first stream is the video
    numbers = int.from_bytes(data[base + 4 : base + 10], "big")
    n_coarse, n_fine = (numbers >> 18) & 0xFFFF, numbers & 0x3FFFF
    start = base + _u32(data, base + 10)
    fine_at = start + _u32(data, start)
    coarse = struct.unpack_from(f">{n_coarse * 2}I", data, start + 4)
    fine = struct.unpack_from(f">{n_fine}I", data, fine_at)
    times, packets = [], []
    for i in range(n_coarse):
        first, packet = coarse[i * 2], coarse[i * 2 + 1]
        until = coarse[i * 2 + 2] >> 14 if i + 1 < n_coarse else n_fine
        for entry in fine[first >> 14 : until]:
            times.append((((first & 0x3FFF) & ~1) << 18) + (((entry >> 17) & 0x7FF) << 8))
            packets.append((packet & ~0x1FFFF) + (entry & 0x1FFFF))
    if times != sorted(times) or packets != sorted(packets):
        return [], []
    return times, packets


class BlurayImage:
    """Main title of a Blu-ray image, with the same methods as DvdImage. Ranges are (clip, first byte, end)."""

    def __init__(self, path: Path) -> None:
        self.path = path
        try:
            with open(path, "rb") as f:
                self._open(Udf(f))
                self.encrypted = self._is_encrypted()
        except (OSError, struct.error, IndexError) as exc:
            raise BlurayError(f"Could not read {path.name}: {exc}") from exc

    def _open(self, udf: Udf) -> None:
        streams = udf.folder("BDMV", "STREAM")
        try:
            indexes = udf.folder("BDMV", "CLIPINF")
        except BlurayError:
            indexes = {}
        playlists = udf.folder("BDMV", "PLAYLIST")
        best: list[Clip] = []
        best_key, best_table = (0.0, 0), b""
        for name in sorted(playlists)[:MAX_PLAYLISTS]:
            if not name.endswith(".MPLS"):
                continue
            try:
                clips, table = _parse_playlist(udf.read(udf.file(playlists[name])))
            except (BlurayError, struct.error, IndexError):
                continue
            names = [c.name for c in clips]
            if not clips or any(f"{n}.M2TS" not in streams for n in names):
                continue
            if len({(c.name, c.start) for c in clips}) < len(clips):
                continue  # a menu that repeats itself
            key = (round(sum(c.seconds for c in clips)), -len(clips))  # of equal ones, the simplest
            if key > best_key:
                best, best_key, best_table = clips, key, table
        if not best:
            raise BlurayError(f"{self.path.name} has no playable title")
        for clip in best:
            node = udf.file(streams[f"{clip.name}.M2TS"])
            clip.extents, clip.size = node.extents, sum(n for _, n in node.extents)
            entry = indexes.get(f"{clip.name}.CLPI")
            try:
                clip.times, clip.packets = _parse_index(udf.read(udf.file(entry))) if entry else ([], [])
            except (BlurayError, struct.error, IndexError):
                pass  # positions are then estimated
        self.clips = best
        self.programs = [best]  # one part, as the clips are played as one film
        try:
            self.video, self.audio, self.subtitles = _parse_streams(best_table)
        except IndexError:
            self.video, self.audio, self.subtitles = None, [], []

    @property
    def duration(self) -> float:
        return sum(c.seconds for c in self.clips)

    def ranges_from(self, seconds: float, _estimated_duration: float = 0.0) -> list[tuple[int, int, int]]:
        """What to read to play from the given time to the end."""
        seconds = min(max(0.0, seconds), max(0.0, self.duration - 1))
        for index, clip in enumerate(self.clips):
            if seconds < clip.seconds or index == len(self.clips) - 1:
                break
            seconds -= clip.seconds
        rest = [(i, c.offset(0), c.last()) for i, c in enumerate(self.clips) if i > index]
        return [(index, clip.offset(seconds), clip.last()), *rest]

    def read(self, ranges: list[tuple[int, int, int]]) -> Iterator[bytes]:
        with open(self.path, "rb", buffering=0) as f:
            for index, first, end in ranges:
                yield from self._read_clip(f, self.clips[index], first, end)

    @staticmethod
    def _read_clip(f: BinaryIO, clip: Clip, first: int, end: int) -> Iterator[bytes]:
        for start, length in clip.extents:
            while first < min(length, end):
                f.seek(start + first)
                data = f.read(min(READ_BYTES, length - first, end - first))
                if not data:
                    return
                yield data
                first += len(data)
            first, end = max(0, first - length), end - length
            if end <= 0:
                return

    def _is_encrypted(self) -> bool:
        """True when the packets are still scrambled (AACS): only the first of each unit is readable then."""
        clip = max(self.clips, key=lambda c: c.size)
        for part in range(1, 4):
            first = clip.size * part // 4 // UNIT * UNIT
            data = b"".join(self.read([(self.clips.index(clip), first, min(clip.size, first + UNIT))]))
            if len(data) == UNIT and data[4] == 0x47 and sum(data[i] == 0x47 for i in range(4, UNIT, PACKET)) < 16:
                return True
        return False
