"""Selective /media scanner with multi-disc grouping and Blu-ray/DVD9/DVD5 detection."""

from __future__ import annotations

import os
import re
from collections.abc import Collection
from pathlib import Path
from typing import Any

from .bluray import is_bluray
from .db import Database

SUPPORTED_EXTS = {".mp4", ".iso", ".img", ".bin"}
DVD_EXTS = {".iso", ".img", ".bin"}

# Exact single-layer DVD-5 decimal capacity threshold: 4.70 GB (4,700,000,000 bytes)
DVD5_MAX_BYTES = 4_700_000_000
DVD9_MAX_BYTES = 8_600_000_000

_DISC_PATTERN = re.compile(
    r"[\s._\-\(\[]*(?:cd|disc|disk|dvd)[\s._\-]*([0-9]+)(?:[\s._\-]*(extras?|bonus|special))?[\s._\-\)\]]*",
    re.IGNORECASE,
)
# "DVD5" / "DVD9" (or "DVD-5" / "DVD-9") name the disc format, not a disc number
_DVD_FORMAT_PATTERN = re.compile(r"(dvd-?)([59])(?![0-9a-z])", re.IGNORECASE)
# "Part 2" / "Part II" belongs to the title: it is a different movie, not another disc
_PART_PATTERN = re.compile(r"(?<![a-z])part[\s._\-]*([0-9]{1,2}|[ivx]+)(?![a-z0-9])", re.IGNORECASE)
# How earlier versions read "Part N" (as a disc number); used to repair libraries they indexed
_LEGACY_DISC_PATTERN = re.compile(_DISC_PATTERN.pattern.replace("|dvd)", "|dvd|part)"), re.IGNORECASE)
_EXTRAS_PATTERN = re.compile(r"[\s._\-\(\[]*(extras?|bonus|special[\s._\-]*features?)[\s._\-\)\]]*", re.IGNORECASE)
_YEAR_PATTERN = re.compile(r"(?:^|[\s._\-\(\[])((?:19|20)\d{2})(?:[\s._\-\)\]]|$)")
_NOISE_PATTERN = re.compile(
    r"\b(1080p|720p|480p|2160p|4k|blu-?ray|bd(?:25|50|66|100)?|dvd9|dvd5|dvdrip|dvdscr|dvd|iso|img|pal|ntsc|r1|r2|r0|x264|x265|h264|h265|hevc|ac3|dts|aac|remux|proper|extended|unrated|directors?[\s._-]*cut|final[\s._-]*cut|multi|ita|eng|sub|subbed)\b",
    re.IGNORECASE,
)


def _format_disc_label(match: re.Match[str]) -> str:
    return f"Disc {match.group(1)} · Extras" if match.group(2) else f"Disc {match.group(1)}"


def _strip_dvd_format(stem: str, siblings: Collection[str]) -> str:
    """Drop DVD5/DVD9 format tags, unless the previous disc (DVD4/DVD8) sits next to this file."""

    def _replace(m: re.Match[str]) -> str:
        previous = f"{stem[: m.start(2)]}{int(m.group(2)) - 1}{stem[m.end(2) :]}"
        return m.group(0) if previous.lower() in siblings else " "

    return _DVD_FORMAT_PATTERN.sub(_replace, stem)


def parse_filename(path: Path, siblings: Collection[str] = ()) -> tuple[str, int | None, str]:
    """Return (clean_title, year, disc_label) from a movie filename.

    `siblings` holds the lowercase stems of the files in the same directory.
    """
    stem = _strip_dvd_format(path.stem, siblings)

    disc_label = ""
    dm = _DISC_PATTERN.search(stem)
    if dm:
        disc_label = _format_disc_label(dm)
        stem = stem[: dm.start()] + " " + stem[dm.end() :]
    elif _EXTRAS_PATTERN.search(stem):
        disc_label = "Extras"
        stem = _EXTRAS_PATTERN.sub(" ", stem)

    title, year = _clean_title(stem)
    return title or path.stem, year, disc_label


def _clean_title(stem: str) -> tuple[str, int | None]:
    """Return (title, year) from a filename stem without its disc label."""
    stem = _PART_PATTERN.sub(lambda m: f"Part {m.group(1).lstrip('0') or '0'}", stem)

    year: int | None = None
    ym = _YEAR_PATTERN.search(stem)
    if ym:
        year = int(ym.group(1))
        # Prefer text before the year when present
        before = stem[: ym.start()].strip()
        if len(before) >= 2:
            # "Movie (2005) Part 2" must not collapse into "Movie (2005)"
            part = _PART_PATTERN.search(stem, ym.end(1))
            stem = f"{before} {part.group(0)}" if part and not _PART_PATTERN.search(before) else before
        else:
            stem = stem[: ym.start()] + " " + stem[ym.end() :]

    stem = _NOISE_PATTERN.sub(" ", stem)
    stem = re.sub(r"[\._]+", " ", stem)
    stem = re.sub(r"[\(\[\]\)]+", " ", stem)
    stem = re.sub(r"\s*-\s*$", "", stem)
    return re.sub(r"\s{2,}", " ", stem).strip(), year


def _repair_merged_part(db: Database, path: Path, title: str, year: int | None) -> bool:
    """Separate a "Part N" file that an earlier version indexed as disc N of another movie.

    Returns False when the file must be left exactly as it is (its movie is marked organized).
    """
    legacy = _LEGACY_DISC_PATTERN.search(path.stem)
    if not legacy or "part" not in legacy.group(0).lower():
        return True
    legacy_title, _ = _clean_title(path.stem[: legacy.start()] + " " + path.stem[legacy.end() :])

    def _same_movie(other: str) -> bool:
        other_title, other_year, _ = parse_filename(Path(other))
        return (other_title.lower(), other_year) == (title.lower(), year)

    return db.repair_merged_file(str(path), _format_disc_label(legacy), legacy_title, title, year, _same_movie)


def find_paired_file(path: Path) -> tuple[Path | None, int]:
    """Find companion file (.cue for .bin) and total payload bytes."""
    ext = path.suffix.lower()
    size = path.stat().st_size if path.exists() else 0
    if ext == ".bin":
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
    fs_sig = inspect_iso_udf_label(path) if ext in (".iso", ".img") else "Raw BIN"
    # DVDs have an ISO-9660 index and Blu-rays usually only UDF, so few images have to be opened for this
    if ext in DVD_EXTS and (total_bytes > DVD9_MAX_BYTES or fs_sig == "UDF") and is_bluray(path):
        return "BD", f"BDMV folder ({gb:.2f} GB)"
    if total_bytes > DVD5_MAX_BYTES:
        return "DVD9", f"{fs_sig} + size ({gb:.2f} GB > 4.70 GB)"
    return "DVD5", f"{fs_sig} + size ({gb:.2f} GB <= 4.70 GB)"


def _is_gone(path: str) -> bool:
    """True only when the filesystem says the file does not exist (not on permission or I/O errors)."""
    try:
        os.lstat(path)
    except (FileNotFoundError, NotADirectoryError):
        return True
    except OSError:
        return False
    return False


def _nearest_existing_dir(path: str, root: str) -> str:
    parent = os.path.dirname(path)
    while parent != root and not os.path.isdir(parent):
        parent = os.path.dirname(parent)
    return parent


def _is_empty_or_unreadable(directory: str) -> bool:
    try:
        with os.scandir(directory) as entries:
            return next(entries, None) is None
    except OSError:
        return True


def _find_deleted_files(db: Database, root: str, seen: set[str], errors: list[str]) -> list[int]:
    """Return ids of indexed files under root that were deleted from disk.

    An unmounted share usually leaves an empty directory behind, so entries are kept when the
    library folder is empty, or when several movies vanished from one directory that is now empty.
    """
    prefix = os.path.join(root, "")
    by_dir: dict[str, list[dict[str, Any]]] = {}
    for row in db.list_media_file_paths():
        if row["path"].startswith(prefix) and row["path"] not in seen and _is_gone(row["path"]):
            by_dir.setdefault(_nearest_existing_dir(row["path"], root), []).append(row)

    deleted: list[int] = []
    for directory, rows in by_dir.items():
        # A disc with several movies counts as one
        several_movies = len({min(r["movie_id"] for r in rows if r["path"] == path) for path in {r["path"] for r in rows}}) > 1
        if (directory == root or several_movies) and _is_empty_or_unreadable(directory):
            errors.append(f"Folder is empty or unreadable, kept {len(rows)} missing file(s): {directory}")
            continue
        deleted.extend(r["id"] for r in rows)
    return deleted


def _allowed_exts(folder: dict[str, Any]) -> set[str]:
    return {"DVD Images": DVD_EXTS, "MP4": {".mp4"}}.get(folder["label"], SUPPORTED_EXTS)


def library_folder(folders: list[dict[str, Any]], path: str) -> dict[str, Any] | None:
    """The enabled library folder that a path belongs to."""
    found = [f for f in folders if f["enabled"] and path.startswith(os.path.join(f["path"], ""))]
    return max(found, key=lambda f: len(f["path"]), default=None)


def _new_summary() -> dict[str, Any]:
    return {"folders_scanned": 0, "files_found": 0, "files_added": 0, "files_updated": 0, "files_removed": 0, "errors": []}


def _index_file(db: Database, fpath: Path, siblings: Collection[str], known: dict[str, dict[str, Any]], summary: dict[str, Any], added: set[str]) -> None:
    summary["files_found"] += 1
    paired, total_bytes = find_paired_file(fpath)
    before = known.get(str(fpath))
    if before and total_bytes and before["size_bytes"] == total_bytes and not before["detected_by"].startswith("Raw Disc Image"):
        disc_type, detected_by = before["disc_type"], before["detected_by"]  # opening it would start its disk
    else:
        disc_type, detected_by = classify_disc(fpath, total_bytes)
    title, year, disc_label = parse_filename(fpath, siblings)
    if not _repair_merged_part(db, fpath, title, year):
        return

    file_info = {
        "path": str(fpath),
        "ext": fpath.suffix.lower().lstrip(".").upper(),
        "size_bytes": total_bytes,
        "disc_type": disc_type,
        "disc_label": disc_label,
        "paired_file": str(paired) if paired else "",
        "codec": {"MP4": "H.264/MP4", "BD": ""}.get(disc_type, "MPEG-2"),
        "resolution": {"MP4": "", "BD": "Blu-ray"}.get(disc_type, "DVD"),
        "audio": "",
        "detected_by": detected_by,
    }
    _movie_id, created = db.upsert_movie_with_file(title, year, file_info)
    if created:
        summary["files_added"] += 1
        added.add(str(fpath))
    else:
        summary["files_updated"] += 1


def scan_library(db: Database) -> dict[str, Any]:
    """Scan ONLY enabled folders registered in library_folders (never scans all of /media)."""
    # Clean up any previously indexed .mds descriptor files (they are link files, not discs)
    db.remove_mds_files()

    folders = [f for f in db.list_folders() if f["enabled"]]
    summary = _new_summary()
    known = {r["path"]: r for r in db.list_media_file_paths()}
    seen: set[str] = set()
    added: set[str] = set()
    scanned_roots: list[str] = []

    def _on_walk_error(exc: OSError) -> None:
        summary["errors"].append(f"Cannot read folder: {exc.filename} ({exc.strerror})")

    for folder in folders:
        root = Path(folder["path"])
        if not os.path.isdir(root):
            summary["errors"].append(f"Folder not found: {root}")
            continue

        summary["folders_scanned"] += 1
        folder_files = 0
        allowed_exts = _allowed_exts(folder)
        scanned_roots.append(str(root))
        for dirpath, dirnames, filenames in os.walk(root, onerror=_on_walk_error):
            if not folder["recursive"]:
                dirnames.clear()
            siblings = {Path(name).stem.lower() for name in filenames}
            for fname in sorted(filenames):
                fpath = Path(dirpath) / fname
                if fpath.suffix.lower() not in allowed_exts:
                    continue
                folder_files += 1
                seen.add(str(fpath))
                _index_file(db, fpath, siblings, known, summary, added)

        db.update_folder(folder["id"], file_count=folder_files)

    # Only after every folder is indexed, so a file moved between folders keeps its movie
    for scanned_root in scanned_roots:
        deleted = _find_deleted_files(db, scanned_root, seen, summary["errors"])
        summary["files_removed"] += db.remove_media_files(deleted, added)

    return summary


def scan_files(db: Database, paths: list[str], added_before: Collection[str] = ()) -> dict[str, Any]:
    """Index or remove only these files and folders, which are known to have changed. Nothing else is looked up on the disks.

    added_before are files added a moment ago: a file that is gone now may have been moved there.
    """
    folders = db.list_folders()
    summary = _new_summary()
    rows = db.list_media_file_paths()
    known = {r["path"]: r for r in rows}
    added: set[str] = set()
    gone: list[str] = []
    for path in sorted(paths):
        folder = library_folder(folders, path)
        if not folder:
            continue
        if _is_gone(path):
            gone.append(path)
        elif os.path.isfile(path) and Path(path).suffix.lower() in _allowed_exts(folder):
            parent = os.path.dirname(path)
            siblings = {Path(p).stem.lower() for p in [*known, *paths] if os.path.dirname(p) == parent}
            _index_file(db, Path(path), siblings, known, summary, added)
    ids = [r["id"] for r in rows if any(r["path"] == p or r["path"].startswith(os.path.join(p, "")) for p in gone)]
    summary["files_removed"] = db.remove_media_files(ids, {*added, *added_before})
    return {**summary, "added_paths": sorted(added)}
