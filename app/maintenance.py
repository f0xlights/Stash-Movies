"""Maintenance as in Stash: delete generated files that nothing uses any more, and optimize the database."""

from __future__ import annotations

import re
import shutil
import sqlite3
import time
from pathlib import Path
from typing import Any

from .db import Database, _lock
from .logger import log

KINDS = ("covers", "photos", "previews")
MIN_AGE_SECONDS = 3600  # a new image is written before the database refers to it
MAX_LISTED = 200
IMAGE_COLUMNS = {
    "covers": (("movies", ("poster_path", "back_path", "poster_url", "back_url")), ("labels", ("image_path",))),
    "photos": (("performers", ("image_path", "image_url")),),
}
# Only files with the names this app gives them are ever deleted
OWN_NAMES = {
    "covers": re.compile(r"(?:movie_\d+|label)_[0-9a-f]{10}\.\w+"),
    "photos": re.compile(r"perf_[0-9a-f]{12}\.\w+"),
    "previews": re.compile(r"(\d+)-(?:poster|sprite)-[0-9a-f]+\.jpg"),
}
UNFINISHED = (".partial", ".tmp")


def _image_names(conn: sqlite3.Connection, kind: str) -> set[str]:
    """The images the database refers to."""
    names = set()
    for table, wanted in IMAGE_COLUMNS[kind]:
        columns = [r[1] for r in conn.execute(f"PRAGMA table_info({table})") if r[1] in wanted]
        for column in columns:  # backups of earlier versions do not have all of them
            for (value,) in conn.execute(f"SELECT {column} FROM {table} WHERE COALESCE({column}, '') != ''"):
                if column.endswith("_path") or value.startswith("/assets/"):
                    names.add(Path(value).name)
    return names


def _backup_names(db: Database, kind: str) -> set[str]:
    """The images that the automatic backups refer to. They hold no images, so restoring one needs these."""
    names: set[str] = set()
    for backup in db.list_backups():
        path = (db.backups_dir / backup["name"]).resolve()
        try:
            conn = sqlite3.connect(f"{path.as_uri()}?mode=ro&immutable=1", uri=True)
            try:
                names |= _image_names(conn, kind)
            finally:
                conn.close()
        except sqlite3.DatabaseError as exc:
            log("WARN", "maintenance", f"The backup {backup['name']} cannot be read: {exc}")
    return names


def _clean_kind(db: Database, kind: str, keep_for_backups: bool, dry_run: bool) -> dict[str, Any]:
    folder = {"covers": db.posters_dir, "photos": db.performers_dir, "previews": db.previews_dir}[kind]
    # The files are listed before the database is read, so an image saved in between is not in the list
    found = []
    for f in folder.iterdir() if folder.is_dir() else ():
        try:
            if f.is_file() and not f.is_symlink():
                found.append((f, f.stat()))
        except OSError:
            pass  # deleted in the meantime

    if kind == "previews":
        file_ids = {r["id"] for r in db.list_media_file_paths()}
        used, in_backups = set(), set()
    else:
        file_ids = set()
        with db.connect() as conn:
            used = _image_names(conn, kind)
        in_backups = _backup_names(db, kind) - used if keep_for_backups else set()

    res: dict[str, Any] = {
        "kind": kind, "files": len(found), "bytes": sum(st.st_size for _, st in found),
        "unused": 0, "unused_bytes": 0, "names": [], "for_backups": 0, "recent": 0, "unknown": 0, "deleted": 0, "failed": 0,
    }  # fmt: skip
    newest = time.time() - MIN_AGE_SECONDS
    for f, st in sorted(found, key=lambda item: item[0].name):
        own = OWN_NAMES[kind].fullmatch(f.name)
        if f.name in used or (kind == "previews" and own and int(own.group(1)) in file_ids):
            continue
        if not own and f.suffix not in UNFINISHED:
            res["unknown"] += 1
        elif f.name in in_backups:
            res["for_backups"] += 1
        elif st.st_mtime > newest:
            res["recent"] += 1
        else:
            res["unused"] += 1
            res["unused_bytes"] += st.st_size
            if len(res["names"]) < MAX_LISTED:
                res["names"].append(f.name)
            if not dry_run:
                try:
                    if f.stat().st_mtime <= newest:  # otherwise it was just saved again
                        f.unlink()
                        res["deleted"] += 1
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    res["failed"] += 1
                    log("WARN", "maintenance", f"Could not delete {f}: {exc}")
    return res


def clean_generated(db: Database, kinds: list[str], keep_for_backups: bool = True, dry_run: bool = True) -> list[dict[str, Any]]:
    """Find, and unless it is a dry run delete, the images and previews that nothing uses."""
    return [_clean_kind(db, kind, keep_for_backups, dry_run) for kind in KINDS if kind in kinds]


def optimize_database(db: Database) -> dict[str, int]:
    """Update the statistics that make queries fast, and rebuild the file without its empty space."""
    size = lambda: sum(p.stat().st_size for p in (db.db_path, Path(f"{db.db_path}-wal")) if p.exists())
    before = size()
    if shutil.disk_usage(db.config_dir).free < before * 2:  # the database is copied while it is rebuilt
        raise ValueError("There is not enough free space in /config")
    with _lock:
        conn = db.connect()
        try:
            conn.isolation_level = None  # VACUUM does not work in a transaction
            conn.execute("ANALYZE")
            conn.execute("VACUUM")
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            conn.close()
    return {"before": before, "after": size()}
