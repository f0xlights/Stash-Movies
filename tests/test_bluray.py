"""Blu-ray reader, scan and playback tests: python -m unittest discover -s tests"""

from __future__ import annotations

import http.client
import json
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.bluray import CLOCK, PACKET, SECTOR, UNIT, BlurayImage, is_bluray  # noqa: E402
from app.db import Database  # noqa: E402
from app.disc import open_disc  # noqa: E402
from app.scanner import scan_library  # noqa: E402
from app.server import AppServer  # noqa: E402

PARTITION = 300


def tagged(kind: int, body: bytes) -> bytes:
    """A UDF descriptor: body starts after the 16 bytes of the tag."""
    tag = bytearray(struct.pack("<HHBBHHHI", kind, 3, 0, 0, 0, 0, 0, 0))
    tag[4] = sum(tag) & 0xFF
    return bytes(tag) + body


def sectors(data: bytes) -> int:
    return -(-len(data) // SECTOR)


def entry(size: int, allocation: bytes, kind: int) -> bytes:
    body = bytearray(200)
    struct.pack_into("<H", body, 34 - 16, kind)
    struct.pack_into("<Q", body, 56 - 16, size)
    struct.pack_into("<II", body, 208 - 16, 0, len(allocation))
    return tagged(266, bytes(body) + allocation)


def make_bluray(path: Path, files: dict[str, bytes]) -> Path:
    """files = {"BDMV/STREAM/00001.m2ts": data}. Folders are in a metadata partition, split in two extents."""
    metadata: list[bytes] = [b"", b""]  # blocks: the file set, the root folder, ...
    data: list[tuple[int, bytes]] = []
    free = 200  # blocks of the physical partition

    def add_file(content: bytes) -> bytes:
        nonlocal free
        half = sectors(content) // 2 * SECTOR
        allocation = b""
        for part in (content[:half], content[half:]):
            if part:
                data.append((free, part))
                allocation += struct.pack("<IIH6x", len(part), free, 0)
                free += sectors(part) + 2  # a gap, so files are not assumed to be contiguous
        return entry(len(content), allocation, 1)

    def add_folder(tree: dict, block: int) -> None:
        listing = tagged(257, struct.pack("<HBBIIH6xH", 1, 0x0A, 0, SECTOR, block, 1, 0)).ljust(40, b"\0")
        for name, content in tree.items():
            metadata.append(b"")
            place = len(metadata) - 1
            if isinstance(content, dict):
                add_folder(content, place)
            else:
                metadata[place] = add_file(content)
            raw = b"\x08" + name.encode()
            item = tagged(257, struct.pack("<HBBIIH6xH", 1, 2 * isinstance(content, dict), len(raw), SECTOR, place, 1, 0) + raw)
            listing += item.ljust(-(-len(item) // 4) * 4, b"\0")
        metadata.append(listing)
        metadata[block] = entry(len(listing), struct.pack("<II", len(listing), len(metadata) - 1), 0)

    tree: dict = {}
    for name, content in files.items():
        *folders, last = name.split("/")
        at = tree
        for folder in folders:
            at = at.setdefault(folder, {})
        at[last] = content
    add_folder(tree, 1)
    root = bytearray(496)
    struct.pack_into("<IIH", root, 400 - 16, SECTOR, 1, 1)
    metadata[0] = tagged(256, bytes(root))
    first = len(metadata) // 2
    allocation = struct.pack("<IIII", first * SECTOR, 10, (len(metadata) - first) * SECTOR, 100)

    volume = bytearray(600)
    struct.pack_into("<IIH", volume, 248 - 16, SECTOR, 0, 1)
    struct.pack_into("<I", volume, 268 - 16, 2)
    maps = struct.pack("<BBHH", 1, 6, 1, 0) + struct.pack("<BB2xB23s8xHHIII", 2, 64, 0, b"*UDF Metadata Partition", 1, 0, 5, 6, 0)
    volume[440 - 16 : 440 - 16 + len(maps)] = maps
    partition = bytearray(496)
    struct.pack_into("<H", partition, 22 - 16, 0)
    struct.pack_into("<I", partition, 188 - 16, PARTITION)
    with open(path, "wb") as f:
        def put(sector: int, content: bytes) -> None:
            f.seek(sector * SECTOR)
            f.write(content.ljust(sectors(content) * SECTOR, b"\0"))

        put(17, b"\0BEA01")
        put(32, tagged(5, bytes(partition)))
        put(33, tagged(6, bytes(volume)))
        put(34, tagged(8, b""))
        put(256, tagged(2, struct.pack("<II", 16 * SECTOR, 32)))
        put(PARTITION + 5, entry(len(metadata) * SECTOR, allocation, 0))
        for i, block in enumerate(metadata):
            put(PARTITION + (10 + i if i < first else 100 + i - first), block)
        for block, content in data:
            put(PARTITION + block, content)
    return path


def playlist(*clips: tuple[str, float, float]) -> bytes:
    streams = [b"\x01\x10\x11", b"\x01\x11\x00", b"\x01\x12\x00"]
    details = [b"\x1b\x61", b"\x81\x61eng", b"\x90ita"]
    table = struct.pack(">HBBBB8x", 0, 1, 1, 1, 0)
    table += b"".join(bytes([len(s)]) + s + bytes([len(d)]) + d for s, d in zip(streams, details))
    items = b""
    for name, start, end in clips:
        item = name.encode() + b"M2TS" + struct.pack(">HBII12x", 1, 0, int(start * CLOCK), int(end * CLOCK))
        item += struct.pack(">H", len(table)) + table
        items += struct.pack(">H", len(item)) + item
    return b"MPLS0200" + struct.pack(">III", 40, 0, 0).ljust(32, b"\0") + struct.pack(">IHHH", len(items) + 6, 0, len(clips), 0) + items


def index(points: list[tuple[float, int]]) -> bytes:
    """points = [(seconds, packet), ...], each one with its own coarse entry."""
    coarse, fine = b"", b""
    for i, (seconds, packet) in enumerate(points):
        ticks = int(seconds * CLOCK)
        coarse += struct.pack(">II", i << 14 | (ticks >> 18) & 0x3FFE, packet)
        fine += struct.pack(">I", ((ticks >> 8) & 0x7FF) << 17 | packet & 0x1FFFF)
    header = struct.pack(">BBH", 0, 1, 0x1011) + (1 << 34 | len(points) << 18 | len(points)).to_bytes(6, "big") + struct.pack(">I", 14)
    body = header + struct.pack(">I", 4 + len(coarse)) + coarse + fine
    return b"HDMV0200" + struct.pack(">III", 0, 0, 40).ljust(32, b"\0") + struct.pack(">IH", len(body) + 2, 1) + body


def packets(first: int, count: int) -> bytes:
    return b"".join((b"\0\0\0\0\x47" + b"P%06d" % i).ljust(PACKET, b"\0") for i in range(first, first + count))


class BlurayImageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def disc(self, **extra: bytes) -> Path:
        return make_bluray(self.tmp / "disc.iso", {
            "BDMV/PLAYLIST/00000.mpls": playlist(("00009", 0, 5)),
            "BDMV/PLAYLIST/00001.mpls": playlist(("00001", 10, 110), ("00002", 0, 50)),
            "BDMV/PLAYLIST/00002.mpls": playlist(*[("00009", 0, 5)] * 200),  # a menu in a loop
            "BDMV/PLAYLIST/00003.mpls": playlist(("00777", 0, 9999)),  # its stream does not exist
            "BDMV/CLIPINF/00001.clpi": index([(10, 0), (40, 300), (80, 700)]),
            "BDMV/STREAM/00001.m2ts": extra.get("stream", packets(0, 1000)),
            "BDMV/STREAM/00002.m2ts": packets(5000, 100),
            "BDMV/STREAM/00009.m2ts": packets(9000, 50),
        })  # fmt: skip

    def test_main_title(self) -> None:
        image = BlurayImage(self.disc())
        self.assertEqual([c.name for c in image.clips], ["00001", "00002"])
        self.assertEqual(image.duration, 150)
        self.assertEqual((image.video["codec"], image.video["standard"], image.video["width"]), ("H.264", "1080p", 1920))
        self.assertEqual(image.audio, [{"codec": "Dolby Digital", "channels": 6, "language": "eng"}])
        self.assertEqual(image.subtitles, ["ita"])
        self.assertFalse(image.encrypted)

    def test_reads_all_clips_in_order(self) -> None:
        image = BlurayImage(self.disc())
        self.assertEqual(b"".join(image.read(image.ranges_from(0))), packets(0, 1000) + packets(5000, 100))

    def test_seek_starts_where_decoding_can(self) -> None:
        image = BlurayImage(self.disc())
        for seconds, packet in ((0, 0), (29, 0), (31, 300), (75, 700), (125, 5050)):  # the second clip has no index
            with self.subTest(seconds):
                self.assertEqual(next(image.read(image.ranges_from(seconds)))[5:12], b"P%06d" % packet)

    def test_encrypted_disc_is_reported(self) -> None:
        unit = packets(0, 1) + b"\xa5" * (UNIT - PACKET)
        self.assertIn("AACS", open_disc(self.disc(stream=unit * 40)).error)

    def test_damaged_images_are_errors(self) -> None:
        path = self.disc()
        data = path.read_bytes()
        for size in range(0, len(data), len(data) // 40):
            path.write_bytes(data[:size])
            is_bluray(path)
            open_disc(path)  # never raises
        path.write_bytes(data[: 256 * SECTOR])
        self.assertTrue(open_disc(path).error)


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
class BlurayPlaybackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.tmp, ignore_errors=True)
        media = cls.tmp / "media"
        media.mkdir()
        cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=1920x1080:r=25", "-f", "lavfi", "-i", "sine=r=48000", "-t", "12"]
        cmd += ["-c:v", "mpeg2video", "-b:v", "8M", "-g", "12", "-c:a", "ac3", "-mpegts_m2ts_mode", "1", "-f", "mpegts", str(cls.tmp / "a.m2ts")]
        subprocess.run(cmd, check=True)
        make_bluray(media / "Harbor Lights (2010) BD25.iso", {
            "BDMV/PLAYLIST/00001.mpls": playlist(("00001", 1.4, 13.4)),
            "BDMV/STREAM/00001.m2ts": (cls.tmp / "a.m2ts").read_bytes(),
        })  # fmt: skip
        cls.db = Database(cls.tmp / "config")
        cls.db.add_folder(path=str(media), label="Mixed", recursive=True)
        cls.wish = cls.db.add_wish("Harbor Lights", 2010, "DVD9", "High", "")
        scan_library(cls.db)
        cls.file_id = cls.db.list_media_file_paths()[0]["id"]
        cls.server = AppServer(("127.0.0.1", 0), db=cls.db, media_dir=media)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.addClassCleanup(cls.server.server_close)
        cls.addClassCleanup(cls.server.shutdown)

    def get(self, path: str) -> tuple[int, bytes]:
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=60)
        self.addCleanup(conn.close)
        conn.request("GET", path)
        res = conn.getresponse()
        return res.status, res.read()

    def test_scan_recognizes_it(self) -> None:
        movie = self.db.get_movie(self.wish)
        self.assertEqual((movie["title"], movie["files"][0]["disc_type"]), ("Harbor Lights", "BD"))
        self.assertEqual((movie["status"]["best_format"], movie["status"]["dvd_count"], movie["wanted"]), ("BD", 1, ""))
        self.assertEqual(len(self.db.list_movies(fmt="BD")), 1)
        self.assertEqual(self.db.list_movies(fmt="DVD9") + self.db.list_movies(fmt="MP4_ONLY"), [])

    def test_information(self) -> None:
        info = json.loads(self.get(f"/api/files/{self.file_id}/playback")[1])
        self.assertEqual((info["ok"], round(info["duration"], 2), info["exact"]), (True, 12, True))
        info = json.loads(self.get(f"/api/files/{self.file_id}/info")[1])
        self.assertEqual((info["error"], info["protection"], info["video"]["height"]), ("", "", 1080))

    def test_previews(self) -> None:
        for kind in ("poster", "sprite"):
            status, body = self.get(f"/api/files/{self.file_id}/{kind}.jpg?create=1")
            self.assertEqual((status, body[:2]), (200, b"\xff\xd8"))

    def test_stream_from_a_position(self) -> None:
        status, body = self.get(f"/api/stream/{self.file_id}?start=6")
        self.assertEqual(status, 200)
        out = self.tmp / "out.mp4"
        out.write_bytes(body)
        cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_name", "-of", "json", str(out)]
        res = json.loads(subprocess.run(cmd, capture_output=True, check=True).stdout)
        self.assertEqual([s["codec_name"] for s in res["streams"]], ["h264", "aac"])
        self.assertAlmostEqual(float(res["format"]["duration"]), 6, delta=2)


if __name__ == "__main__":
    unittest.main()
