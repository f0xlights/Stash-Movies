"""DVD reader, live stream and preview tests: python -m unittest discover -s tests"""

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
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app import server as server_mod, transcode  # noqa: E402
from app.db import Database  # noqa: E402
from app.disc import open_disc  # noqa: E402
from app.dvd import SECTOR, DvdError, DvdImage  # noqa: E402
from app.scanner import scan_library  # noqa: E402
from app.server import AppServer  # noqa: E402

VOB_LBA = 40


def pad(data: bytes, sectors: int = 1) -> bytes:
    return data.ljust(sectors * SECTOR, b"\0")


def dir_record(name: bytes, lba: int, size: int) -> bytes:
    length = 33 + len(name) + (len(name) + 1) % 2
    rec = bytearray(length)
    rec[0] = length
    struct.pack_into("<I", rec, 2, lba)
    struct.pack_into("<I", rec, 10, size)
    rec[32] = len(name)
    rec[33 : 33 + len(name)] = name
    return bytes(rec)


def bcd_time(seconds: int) -> bytes:
    bcd = [int(str(v), 16) for v in (seconds // 3600, seconds // 60 % 60, seconds % 60)]
    return bytes([*bcd, 0x40])


def make_ifo(chains: list[list[tuple[int, int, int]]], time_unit: int = 0, time_map: tuple[int, ...] = (), vobus: tuple[int, ...] = ()) -> bytes:
    """chains = [[(first sector, last sector, seconds), ...], ...]"""
    bodies = []
    for cells in chains:
        pgc = bytearray(0xEC)
        pgc[3] = len(cells)
        pgc[4:8] = bcd_time(sum(c[2] for c in cells))
        struct.pack_into(">H", pgc, 0xE8, len(pgc))
        for first, last, seconds in cells:
            pgc += struct.pack(">4s4sIIII", b"\0" * 4, bcd_time(seconds), first, 0, last, last)
        bodies.append(bytes(pgc))
    table = struct.pack(">HHI", len(chains), 0, 0)
    offset = 8 + 8 * len(chains)
    for body in bodies:
        table += struct.pack(">II", 0, offset)
        offset += len(body)
    head = bytearray(SECTOR)
    head[:12] = b"DVDVIDEO-VTS"
    struct.pack_into(">I", head, 0xCC, 1)
    out = bytes(head) + pad(table + b"".join(bodies))
    if time_map:
        struct.pack_into(">I", head, 0xD4, 2)
        tmap = struct.pack(">HHII", 1, 0, 0, 12) + struct.pack(">BBH", time_unit, 0, len(time_map)) + struct.pack(f">{len(time_map)}I", *time_map)
        out = bytes(head) + out[SECTOR:] + pad(tmap)
        if vobus:
            struct.pack_into(">I", head, 0xE4, 3)
            out = bytes(head) + out[SECTOR:] + pad(struct.pack(f">I{len(vobus)}I", 4 + 4 * len(vobus) - 1, *vobus))
    return out


def make_iso(path: Path, ifo: bytes, vobs: list[bytes]) -> Path:
    files = [(b"VTS_01_0.IFO;1", 20, len(ifo))]
    lba = VOB_LBA
    for i, vob in enumerate(vobs, 1):
        files.append((b"VTS_01_%d.VOB;1" % i, lba, len(vob)))
        lba += len(vob) // SECTOR + 3  # a gap, so files are not assumed to be adjacent
    volume = bytearray(SECTOR)
    volume[1:6] = b"CD001"
    volume[156:190] = dir_record(b"\0", 18, SECTOR)
    with open(path, "wb") as f:
        for at, data in (
            (16, bytes(volume)),
            (18, dir_record(b"VIDEO_TS", 19, SECTOR)),
            (19, b"".join(dir_record(*x) for x in files)),
            (20, ifo),
            *((entry[1], vob) for entry, vob in zip(files[1:], vobs)),
        ):
            f.seek(at * SECTOR)
            f.write(pad(data, -(-len(data) // SECTOR)))
    return path


def numbered(first: int, count: int) -> bytes:
    return b"".join(pad(b"S%06d" % i) for i in range(first, first + count))


def field_coded_video(frames: int = 30, width: int = 720, height: int = 480) -> bytes:
    """MPEG-2 where each frame is two pictures, one per field, as on many interlaced NTSC discs.

    A key frame is an I picture with the even lines and a P picture, copied from it, with the odd ones.
    """
    bits: list[str] = []
    put = lambda value, size: bits.append(format(value, f"0{size}b"))

    def start(code: int) -> None:
        length = sum(map(len, bits))
        bits.append("0" * (-length % 8))
        put(0x100 | code, 32)

    columns, rows = width // 16, height // 32
    luma_sizes = ("100", "00", "01", "101", "110", "1110", "11110", "111110", "1111110")

    def picture(number: int, intra: bool, bottom: bool) -> None:
        start(0x00)
        put(number, 10), put(1 if intra else 2, 3), put(0xFFFF, 16)
        bits.append("0" if intra else "01110")
        start(0xB5)
        put(8, 4), put(0xFFFF if intra else 0x11FF, 16), put(0, 2), put(2 if bottom else 1, 2), put(0, 10)
        for row in range(rows):
            start(1 + row)
            put(2, 5), put(0, 1)
            previous = 128
            for column in range(columns):
                if not intra:  # copy the block from the even lines, without movement
                    bits.append("1" + "001" + "01" + "0" + "11")
                    continue
                bits.append("11")
                level = 60 + (column * 7 + row * 11) % 130
                for difference in (level - previous, 0, 0, 0):
                    size = abs(difference).bit_length()
                    bits.append(luma_sizes[size])
                    if size:
                        put(difference if difference > 0 else difference + (1 << size) - 1, size)
                    bits.append("10")
                bits.append("0010" * 2)
                previous = level

    for frame in range(frames):
        number = frame % 15
        if not number:
            start(0xB3)
            put(width, 12), put(height, 12), put(2, 4), put(4, 4), put(15000, 18), put(1, 1), put(112, 10), put(0, 3)
            start(0xB5)
            put(1, 4), put(0x48, 8), put(0, 1), put(1, 2), put(0, 16), put(1, 1), put(0, 16)
            start(0xB8)
            put(1 << 12, 25), put(2, 2)
        picture(number, not number, False)
        picture(number, False, True)
    start(0xB7)
    text = "".join(bits)
    return int(text, 2).to_bytes(len(text) // 8, "big")


class DvdImageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def disc(self, ifo: bytes, vobs: list[bytes] | None = None) -> DvdImage:
        return DvdImage(make_iso(self.tmp / "disc.iso", ifo, vobs or [numbered(0, 60), numbered(60, 40)]))

    def test_duration_comes_from_the_disc(self):
        self.assertEqual(self.disc(make_ifo([[(0, 49, 3600), (50, 99, 1830)]])).duration, 5430)

    def test_picture_audio_and_subtitles_come_from_the_disc(self):
        ifo = bytearray(make_ifo([[(0, 99, 100)]]))
        ifo[0x200:0x202] = bytes([0b01011100, 0])  # MPEG-2, PAL, 16:9, 720 pixels
        struct.pack_into(">H", ifo, 0x202, 2)
        ifo[0x204:0x208] = bytes([0b00000100, 5]) + b"en"
        ifo[0x20C:0x210] = bytes([0b11000000, 1]) + b"\0\0"
        struct.pack_into(">H", ifo, 0x254, 3)
        for i, code in enumerate((b"it", b"it", b"en")):
            ifo[0x258 + i * 6 : 0x25A + i * 6] = code
        image = self.disc(bytes(ifo))
        self.assertEqual(image.video, {"codec": "MPEG-2", "standard": "PAL", "width": 720, "height": 576, "aspect": "16:9"})
        self.assertEqual([(a["codec"], a["channels"], a["language"]) for a in image.audio], [("Dolby Digital", 6, "en"), ("DTS", 2, "")])
        self.assertEqual(image.subtitles, ["it", "en"])

    def test_reads_across_files_in_order(self):
        image = self.disc(make_ifo([[(0, 99, 100)]]))
        data = b"".join(image.read(image.ranges_from(0)))
        self.assertEqual(data, numbered(0, 100))

    def test_seek_uses_time_map_and_starts_on_a_video_unit(self):
        # Low bitrate for 20 s, then high: 10 s is sector 10, not sector 50
        image = self.disc(make_ifo([[(0, 99, 40)]], 10, (10, 20, 60), (0, 8, 18, 55)))
        self.assertEqual(image.ranges_from(10), [(8, 99)])
        self.assertEqual(image.ranges_from(30), [(55, 99)])
        self.assertEqual(next(iter(image.read(image.ranges_from(30))))[:7], b"S000055")

    def test_seek_without_time_map_uses_cells(self):
        image = self.disc(make_ifo([[(0, 9, 100), (10, 99, 100)]]))
        self.assertEqual(image.ranges_from(100), [(10, 99)])
        self.assertEqual(image.ranges_from(50), [(4, 9), (10, 99)])

    def test_episodes_are_joined_and_repeated_chains_skipped(self):
        image = self.disc(make_ifo([[(0, 49, 600)], [(50, 99, 600)], [(50, 59, 60)]]))
        self.assertEqual(image.duration, 1200)
        self.assertEqual(image.ranges_from(600), [(50, 99)])

    def test_damaged_navigation_falls_back_to_an_estimate(self):
        image = self.disc(b"garbage")
        self.assertEqual(image.duration, 0)
        self.assertEqual(image.ranges_from(50, 100), [(50, 99)])

    def test_encrypted_disc_is_reported(self):
        pack = pad(b"\0\0\1\xba" + b"\0" * 10 + b"\0\0\1\xe0\0\0\xb0")
        path = make_iso(self.tmp / "css.iso", make_ifo([[(0, 99, 60)]]), [pack * 100])
        self.assertIn("copy-protected", open_disc(path).error)

    def test_not_a_dvd(self):
        path = self.tmp / "x.iso"
        path.write_bytes(b"\0" * SECTOR * 40)
        with self.assertRaises(DvdError):
            DvdImage(path)
        self.assertTrue(open_disc(path).error)


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
class PlaybackTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp())
        cls.addClassCleanup(shutil.rmtree, cls.tmp)
        media = cls.tmp / "media"
        media.mkdir()
        vob = cls.tmp / "v.vob"
        cmd = ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x576:r=25", "-f", "lavfi", "-i", "sine=r=48000"]
        subprocess.run([*cmd, "-t", "20", "-target", "pal-dvd", "-b:v", "2M", str(vob)], check=True)
        data = vob.read_bytes()
        last = len(data) // SECTOR - 1
        make_iso(media / "Good (2001).iso", make_ifo([[(0, last, 20)]]), [data])
        (media / "Broken (2002).iso").write_bytes(b"\0" * SECTOR * 40)

        cls.db = Database(cls.tmp / "config")
        cls.db.add_folder(path=str(media), label="Mixed", recursive=True)
        scan_library(cls.db)
        cls.ids = {Path(r["path"]).name[:4]: r["id"] for r in cls.db.list_media_file_paths()}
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

    def seconds(self, mp4: bytes) -> float:
        out = self.tmp / "out.mp4"
        out.write_bytes(mp4)
        cmd = ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(out)]
        return float(subprocess.run(cmd, capture_output=True, text=True, check=True).stdout)

    def test_playback_info(self):
        info = json.loads(self.get(f"/api/files/{self.ids['Good']}/playback")[1])
        self.assertTrue(info["ok"])
        self.assertEqual((info["duration"], info["exact"]), (20, True))
        info = json.loads(self.get(f"/api/files/{self.ids['Brok']}/playback")[1])
        self.assertFalse(info["ok"])
        self.assertTrue(info["error"])

    def test_stream_from_a_position(self):
        status, body = self.get(f"/api/stream/{self.ids['Good']}?start=10")
        self.assertEqual(status, 200)
        self.assertAlmostEqual(self.seconds(body), 10, delta=2)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg is not installed")
    def test_previews_of_field_coded_discs_have_all_lines(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        (folder / "a.m2v").write_bytes(field_coded_video())
        subprocess.run(["ffmpeg", "-v", "error", "-r", "30000/1001", "-i", str(folder / "a.m2v"), "-c", "copy", "-f", "dvd", str(folder / "a.vob")], check=True)
        image = mock.Mock()
        image.read.return_value = [(folder / "a.vob").read_bytes()]
        jpeg = transcode._disc_frame(image, 0, 1, "null")
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", "pipe:0", "-pix_fmt", "gray", "-f", "rawvideo", "pipe:1"], input=jpeg, capture_output=True).stdout
        even, odd = raw[200 * 720 : 201 * 720], raw[201 * 720 : 202 * 720]
        self.assertLess(max(abs(a - b) for a, b in zip(even, odd)), 12)

    @unittest.skipUnless(shutil.which("ffprobe"), "ffprobe is not installed")
    def test_details_of_a_video_file(self):
        path = Path(tempfile.mkdtemp()) / "a.mp4"
        self.addCleanup(shutil.rmtree, path.parent)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=s=320x240:d=2", "-f", "lavfi", "-i", "sine=d=2",
                        "-c:v", "mpeg4", "-c:a", "aac", str(path)], check=True)
        info = transcode.probe_file(path)
        self.assertEqual((info["video"]["codec"], info["video"]["width"], round(info["duration"])), ("MPEG4", 320, 2))
        self.assertEqual(info["audio"][0]["codec"], "AAC")
        path.write_bytes(b"x")
        self.assertTrue(transcode.probe_file(path)["error"])

    def test_picture_shape_comes_from_the_index_of_the_disc(self):
        # The video says 4:3, as on many 16:9 discs
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder)
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc2=s=720x480:r=30000/1001", "-t", "2", "-aspect", "4:3",
                        "-target", "ntsc-dvd", str(folder / "a.vob")], check=True)
        data = (folder / "a.vob").read_bytes()
        for code, aspect, width in ((0b01001100, "16:9", 852), (0b01000000, "4:3", 640)):
            ifo = bytearray(make_ifo([[(0, len(data) // SECTOR - 1, 2)]]))
            ifo[0x200] = code
            image = DvdImage(make_iso(folder / "a.iso", bytes(ifo), [data]))
            out = subprocess.run(transcode._stream_command(transcode._CPU_ARGS, image), input=data, capture_output=True, check=True).stdout
            (folder / "a.mp4").write_bytes(out)
            self.assertEqual(transcode.probe_file(folder / "a.mp4")["video"]["aspect"], aspect)
            (folder / "a.jpg").write_bytes(transcode._disc_frame(image, 0, 2, transcode._SQUARE_PIXELS))
            self.assertAlmostEqual(transcode.probe_file(folder / "a.jpg")["video"]["width"], width, delta=2)

    def test_unusable_gpu_falls_back_to_cpu(self):
        with mock.patch.object(transcode, "gpu_args", return_value=transcode._vaapi_args("/dev/dri/none", False)):
            status, body = self.get(f"/api/stream/{self.ids['Good']}?start=15")
        self.assertEqual(status, 200)
        self.assertGreater(self.seconds(body), 3)

    def test_unreadable_disc_returns_an_error(self):
        self.assertEqual(self.get(f"/api/stream/{self.ids['Brok']}")[0], 422)
        self.assertEqual(self.get(f"/api/files/{self.ids['Brok']}/poster.jpg?create=1")[0], 404)

    def test_previews_are_cached_and_pruned(self):
        for kind in ("poster", "sprite"):
            address = f"/api/files/{self.ids['Good']}/{kind}.jpg"
            # Opening the page of a movie must not start its hard disk, before and after the preview exists
            with mock.patch.object(server_mod.Handler, "_movie_file", side_effect=AssertionError("file read")):
                self.assertEqual(self.get(address)[0], 404)
            status, body = self.get(f"{address}?create=1")
            self.assertEqual((status, body[:2]), (200, b"\xff\xd8"))
            with mock.patch.object(server_mod.Handler, "_movie_file", side_effect=AssertionError("file read")):
                self.assertEqual(self.get(address), (200, body))
        self.assertEqual(len(list(self.db.previews_dir.iterdir())), 2)
        with mock.patch.object(transcode, "_jpeg", side_effect=AssertionError("not cached")):
            self.assertEqual(self.get(f"/api/files/{self.ids['Good']}/sprite.jpg?create=1")[0], 200)
        with mock.patch.dict("os.environ", PREVIEWS="off"):
            self.assertEqual(self.get(f"/api/files/{self.ids['Good']}/poster.jpg")[0], 404)
        transcode.prune_previews(self.db.previews_dir, set())
        self.assertEqual(list(self.db.previews_dir.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
