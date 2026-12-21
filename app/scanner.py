"""Selective /media scanner with multi-disc grouping and DVD9/DVD5 detection."""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

from .db import Database

SUPPORTED_EXTS = {".mp4", ".iso", ".img", ".bin", ".mds"}
DVD_EXTS = {".iso", ".img", ".bin", ".mds"}

# Exact single-layer DVD-5 decimal capacity threshold: 4.70 GB (4,700,000,000 bytes)
DVD5_MAX_BYTES = 4_700_000_000

_DISC_PATTERN = re.compile(
    r"[\s._\-\(\[]*(?:cd|disc|disk|dvd|part)[\s._\-]*([0-9]+)(?:[\s._\-]*(extras?|bonus|special))?[\s._\-\)\]]*",
    re.IGNORECASE,
)
_EXTRAS_PATTERN = re.compile(r"[\s._\-\(\[]*(extras?|bonus|special[\s._\-]*features?)[\s._\-\)\]]*", re.IGNORECASE)
_YEAR_PATTERN = re.compile(r"(?:^|[\s._\-\(\[])((?:19|20)\d{2})(?:[\s._\-\)\]]|$)")
_NOISE_PATTERN = re.compile(
    r"\b(1080p|720p|480p|2160p|4k|dvd9|dvd5|dvdrip|dvdscr|dvd|iso|img|pal|ntsc|r1|r2|r0|x264|x265|h264|h265|hevc|ac3|dts|aac|remux|proper|extended|unrated|directors?[\s._-]*cut|final[\s._-]*cut|multi|ita|eng|sub|subbed)\b",
    re.IGNORECASE,
)


def parse_filename(path: Path) -> tuple[str, int | None, str]:
    """Return (clean_title, year, disc_label) from a movie filename."""
    stem = path.stem

    disc_label = ""
    dm = _DISC_PATTERN.search(stem)
    if dm:
        num = dm.group(1)
        extra = dm.group(2)
        disc_label = f"Disc {num} · Extras" if extra else f"Disc {num}"
        stem = stem[: dm.start()] + " " + stem[dm.end() :]
    elif _EXTRAS_PATTERN.search(stem):
        disc_label = "Extras"
        stem = _EXTRAS_PATTERN.sub(" ", stem)

    year: int | None = None
    ym = _YEAR_PATTERN.search(stem)
    if ym:
        year = int(ym.group(1))
        # Prefer text before the year when present
        before = stem[: ym.start()].strip()
        if len(before) >= 2:
            stem = before
        else:
            stem = stem[: ym.start()] + " " + stem[ym.end() :]

    stem = _NOISE_PATTERN.sub(" ", stem)
    stem = re.sub(r"[\._]+", " ", stem)
    stem = re.sub(r"[\(\[\]\)]+", " ", stem)
    stem = re.sub(r"\s*-\s*$", "", stem)
    title = re.sub(r"\s{2,}", " ", stem).strip()
    if not title:
        title = path.stem
    return title, year, disc_label


def find_paired_file(path: Path) -> tuple[Path | None, int]:
    """Find companion file (.mdf for .mds, .cue for .bin) and total payload bytes."""
    ext = path.suffix.lower()
    size = path.stat().st_size if path.exists() else 0
    if ext == ".mds":
        for cand in (path.with_suffix(".mdf"), path.with_suffix(".MDF")):
            if cand.exists():
                return cand, size + cand.stat().st_size
    elif ext == ".bin":
        for cand in (path.with_suffix(".cue"), path.with_suffix(".CUE")):
            if cand.exists():
                return cand, size
    return None, size


def inspect_iso_udf_label(path: Path) -> str:
    """Lightweight header check for ISO-9660/UDF signatures (zero full-file read)."""
    try:
        with open(path, "rb") as f:
            # Primary Volume Descriptor sits at sector 16 (32768 bytes)
            f.seek(32768)
            pvd = f.read(8)
            if pvd[1:6] == b"CD001":
                return "ISO-9660"
            f.seek(32768 + 2048)
            udf = f.read(8)
            if b"BEA01" in udf or b"NSR0" in udf:
                return "UDF"
    except OSError:
        pass
    return "Raw Disc Image"


def classify_disc(path: Path, total_bytes: int) -> tuple[str, str]:
    """Return (disc_type, detection_note)."""
    ext = path.suffix.lower()
    if ext == ".mp4":
        return "MP4", "Container MP4"

    gb = total_bytes / 1_000_000_000
    if ext == ".mds":
        if total_bytes > DVD5_MAX_BYTES:
            return "DVD9", f"MDS/MDF payload ({gb:.2f} GB > 4.70 GB)"
        return "DVD5", f"MDS/MDF payload ({gb:.2f} GB <= 4.70 GB)"

    fs_sig = inspect_iso_udf_label(path) if ext in (".iso", ".img") else "Raw BIN"
    if total_bytes > DVD5_MAX_BYTES:
        return "DVD9", f"{fs_sig} + size ({gb:.2f} GB > 4.70 GB)"
    return "DVD5", f"{fs_sig} + size ({gb:.2f} GB <= 4.70 GB)"


def scan_library(db: Database) -> dict[str, Any]:
    """Scan ONLY enabled folders registered in library_folders (never scans all of /media)."""
    folders = [f for f in db.list_folders() if f["enabled"]]
    summary = {
        "folders_scanned": 0,
        "files_found": 0,
        "files_added": 0,
        "files_updated": 0,
        "errors": [],
    }

    for folder in folders:
        root = Path(folder["path"])
        if not root.exists() or not root.is_dir():
            summary["errors"].append(f"Folder not found: {root}")
            continue

        summary["folders_scanned"] += 1
        folder_files = 0
        allowed_exts = SUPPORTED_EXTS
        if folder["label"] == "DVD Images":
            allowed_exts = DVD_EXTS
        elif folder["label"] == "MP4":
            allowed_exts = {".mp4"}

        walker = os.walk(root) if folder["recursive"] else [(str(root), [], [p.name for p in root.iterdir() if p.is_file()])]
        for dirpath, _dirnames, filenames in walker:
            for fname in sorted(filenames):
                fpath = Path(dirpath) / fname
                ext = fpath.suffix.lower()
                if ext not in allowed_exts:
                    continue

                folder_files += 1
                summary["files_found"] += 1
                paired, total_bytes = find_paired_file(fpath)
                disc_type, detected_by = classify_disc(fpath, total_bytes)
                title, year, disc_label = parse_filename(fpath)

                file_info = {
                    "path": str(fpath),
                    "ext": ext.lstrip(".").upper(),
                    "size_bytes": total_bytes,
                    "disc_type": disc_type,
                    "disc_label": disc_label,
                    "paired_file": str(paired) if paired else "",
                    "codec": "MPEG-2" if disc_type in ("DVD9", "DVD5") else "H.264/MP4",
                    "resolution": "DVD" if disc_type in ("DVD9", "DVD5") else "",
                    "audio": "",
                    "detected_by": detected_by,
                }
                _movie_id, created = db.upsert_movie_with_file(title, year, file_info)
                if created:
                    summary["files_added"] += 1
                else:
                    summary["files_updated"] += 1

        db.update_folder(folder["id"], file_count=folder_files)

    return summary
