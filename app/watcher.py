"""Add new files to the library as they arrive, without reading the disks.

Linux reports changes in a folder by itself (inotify). Only the folders that receive new movies are watched, not the one
of each movie: looking up thousands of folders would start every hard disk.
"""

from __future__ import annotations

import ctypes
import os
import select
import struct
import threading
import time
from pathlib import Path
from typing import Any, NamedTuple

from .autoscrape import AutoScraper, run_update
from .db import Database
from .logger import log
from .scanner import SUPPORTED_EXTS, library_folder

SETTLE_SECONDS = 30  # a file that did not change for this long is complete
REFRESH_SECONDS = 60
MOVED_SECONDS = 600  # a file deleted this long after the same one was added elsewhere was moved

_CLOSE_WRITE, _MOVED_FROM, _MOVED_TO, _CREATE, _DELETE = 0x8, 0x40, 0x80, 0x100, 0x200
_OVERFLOW, _IGNORED, _ONLYDIR, _ISDIR = 0x4000, 0x8000, 0x1000000, 0x40000000


class Event(NamedTuple):
    path: str  # empty when events were lost
    is_dir: bool
    gone: bool


class Inotify:
    """The Linux interface for changes in folders. Raises OSError where it does not exist."""

    def __init__(self) -> None:
        try:
            self._libc = ctypes.CDLL(None, use_errno=True)
            self._fd = self._libc.inotify_init1(os.O_NONBLOCK | os.O_CLOEXEC)
        except (AttributeError, TypeError) as exc:
            raise OSError("this system does not report changes in folders") from exc
        if self._fd < 0:
            raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()))
        self._paths: dict[int, str] = {}

    def add(self, path: str) -> None:
        mask = _CLOSE_WRITE | _MOVED_FROM | _MOVED_TO | _CREATE | _DELETE | _ONLYDIR
        wd = self._libc.inotify_add_watch(self._fd, os.fsencode(path), ctypes.c_uint32(mask))
        if wd < 0:
            raise OSError(ctypes.get_errno(), os.strerror(ctypes.get_errno()), path)
        self._paths[wd] = path

    def remove_tree(self, path: str) -> None:
        for wd, watched in list(self._paths.items()):
            if watched == path or watched.startswith(os.path.join(path, "")):
                del self._paths[wd]
                self._libc.inotify_rm_watch(self._fd, wd)

    def read(self, timeout: float) -> list[Event]:
        if not select.select([self._fd], [], [], timeout)[0]:
            return []
        try:
            data = os.read(self._fd, 256 * 1024)
        except BlockingIOError:
            return []
        events, at = [], 0
        while at < len(data):
            wd, mask, _cookie, length = struct.unpack_from("iIII", data, at)
            name = os.fsdecode(data[at + 16 : at + 16 + length].rstrip(b"\0"))
            at += 16 + length
            if mask & _OVERFLOW:
                events.append(Event("", False, False))
            elif mask & _IGNORED:
                self._paths.pop(wd, None)
            elif name and wd in self._paths:
                events.append(Event(os.path.join(self._paths[wd], name), bool(mask & _ISDIR), bool(mask & (_MOVED_FROM | _DELETE))))
        return events

    def close(self) -> None:
        os.close(self._fd)


def folders_to_watch(folders: list[dict[str, Any]], files: list[dict[str, Any]]) -> set[str]:
    """The library folders, and the folders in them that hold several movies or folders of movies."""
    watched = {f["path"] for f in folders if f["enabled"]}
    movies: dict[str, set[int]] = {}
    for path, movie_id in {f["path"]: f["movie_id"] for f in files}.items():
        folder = library_folder(folders, path)
        if not folder or not folder["recursive"]:
            continue
        parent = os.path.dirname(path)
        movies.setdefault(parent, set()).add(movie_id)
        while parent != folder["path"] and len(parent) > len(folder["path"]):
            parent = os.path.dirname(parent)
            watched.add(parent)
    return watched | {path for path, ids in movies.items() if len(ids) > 1}


def _signature(path: str) -> tuple[int, int] | None:
    try:
        st = os.stat(path)
    except OSError:
        return None
    return st.st_size, st.st_mtime_ns


class LibraryWatcher:
    def __init__(self, db: Database, scraper: AutoScraper, notify: Any) -> None:
        self.db = db
        self.scraper = scraper
        self.notify = notify
        self._tried: set[str] = set()  # not looked up again: that could start a disk every minute
        self._pending: dict[str, tuple[tuple[int, int] | None, float]] = {}  # (size and time, unchanged since)
        self._added: dict[str, float] = {}

    def refresh(self) -> None:
        """Watch folders that are new in the library."""
        folders = self.db.list_folders()
        wanted = folders_to_watch(folders, self.db.list_media_file_paths())
        for path in sorted(wanted - self._tried):
            try:
                self.notify.add(path)
            except OSError as exc:
                log("WARN", "watcher", f"New files in {path} are only found by Scan: {exc.strerror or exc}")
        self._tried = wanted

    def handle(self, events: list[Event], now: float) -> None:
        folders = self.db.list_folders() if events else []
        for event in events:
            if not event.path:
                log("WARN", "watcher", "Too many files changed at once. Click Scan to find all of them")
                continue
            folder = library_folder(folders, event.path)
            if not folder or os.path.basename(event.path).startswith("."):
                continue
            if event.gone:
                if event.is_dir:
                    self.notify.remove_tree(event.path)
                    for path in [p for p in self._pending if p.startswith(os.path.join(event.path, ""))]:
                        del self._pending[path]
                if event.is_dir or Path(event.path).suffix.lower() in SUPPORTED_EXTS:
                    self._pending[event.path] = (None, now)
            elif not event.is_dir:
                self._expect(event.path, now)
            elif folder["recursive"]:
                self._pending.pop(event.path, None)
                self._enter(event.path, now)

    def _expect(self, path: str, now: float) -> None:
        if Path(path).suffix.lower() in SUPPORTED_EXTS:
            self._pending[path] = (_signature(path), now)

    def _enter(self, directory: str, now: float) -> None:
        """Watch a new folder first and then list it, so that no file is missed in between."""
        try:
            self.notify.add(directory)
            with os.scandir(directory) as entries:
                found = [(e.path, e.is_dir(follow_symlinks=False)) for e in entries if not e.name.startswith(".")]
        except OSError:
            return  # removed in the meantime
        for path, is_dir in found:
            if is_dir:
                self._enter(path, now)
            else:
                self._expect(path, now)

    def update(self, now: float) -> None:
        """Add the files that are complete, and remove those that are gone."""
        ready = []
        for path, (before, since) in list(self._pending.items()):
            current = _signature(path)
            if (current is None) != (before is None) or (current != before and not os.path.isdir(path)):
                self._pending[path] = (current, now)
            # Deleted files wait longer, so a file that was moved is found at its new place first
            elif now - since >= SETTLE_SECONDS * (1 if current else 2):
                ready.append(path)
                del self._pending[path]
        self._added = {p: at for p, at in self._added.items() if now - at < MOVED_SECONDS}
        if not ready:
            return
        res = run_update(self.db, ready, set(self._added))
        self._added.update(dict.fromkeys(res["added_paths"], now))
        if res["added_paths"] and self.db.get_settings()["auto_scrape"]:
            self.scraper.start()

    @property
    def waiting(self) -> bool:
        return bool(self._pending)


def start_watcher(db: Database, scraper: AutoScraper) -> threading.Thread:
    def _loop() -> None:
        watcher: LibraryWatcher | None = None
        refreshed = 0.0
        while True:
            try:
                now = time.monotonic()
                if not watcher or now - refreshed >= REFRESH_SECONDS:
                    refreshed = now
                    if not db.get_settings()["watch_library"]:
                        if watcher:
                            watcher.notify.close()
                            watcher = None
                        time.sleep(5)
                        continue
                    if not watcher:
                        try:
                            watcher = LibraryWatcher(db, scraper, Inotify())
                        except OSError as exc:
                            log("WARN", "watcher", f"New files are only found by Scan: {exc}")
                            return
                    watcher.refresh()
                events = watcher.notify.read(5 if watcher.waiting else REFRESH_SECONDS)
                watcher.handle(events, time.monotonic())
                watcher.update(time.monotonic())
            except Exception as exc:
                log("ERROR", "watcher", str(exc))
                time.sleep(REFRESH_SECONDS)

    thread = threading.Thread(target=_loop, daemon=True)
    thread.start()
    return thread
