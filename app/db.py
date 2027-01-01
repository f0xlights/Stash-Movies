"""SQLite database layer for Stash-Movies."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import urllib.parse
import zipfile
import zlib
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from . import net
from .image_search import COVER_ORDER, image_info, read_data_image
from .matching import ACCEPT_SCORE, one_series, other_studio, parse_title, score_title, series_name, studio_key, without_hash

_lock = threading.Lock()

# Names that different sites use for the same tag
TAG_SYNONYMS = {
    "double penetration (dp)": "DP",
    "double penetration": "DP",
    "ass to mouth": "A2M",
    "ass to mouth (atm)": "A2M",
    "swallow": "Cum Swallowing",
    "swallowing": "Cum Swallowing",
    "double anal penetration (dap)": "DAP",
    "double anal": "DAP",
    "double pussy penetration (dpp)": "DPP",
    "double vaginal penetration (dvp)": "DPP",
    "cumswap": "Cum Swap",
    "cum swapping": "Cum Swap",
    "big black cock": "BBC",
}
DEFAULT_SETTINGS = {
    "auto_scrape": True,
    "scan_interval_hours": 0,  # a scan reads every folder, which starts all hard disks
    "watch_library": True,  # add new files as they arrive
    "cover_sources": list(COVER_ORDER),  # the ones switched on
    "cover_order": list(COVER_ORDER),  # all of them, the preferred one first
    "improve_covers": True,
    "proxy": net.DEFAULT_PROXY,
    "downloads": {},  # the services to search and download with, see downloads.py
}
MANUAL_BACK = "manual"  # in back_checked_url: the user chose the back cover, or removed it
SMALL_COVER_WIDTH = 300  # narrower covers look blurred on the movie page
GENDERS = {"woman": "Female", "female": "Female", "f": "Female", "man": "Male", "male": "Male", "m": "Male",
           "transgender_female": "Trans", "transgender_male": "Trans", "trans": "Trans", "transsexual": "Trans"}
# Sites give the nationality, or only the code of the country
NATIONALITIES = {
    "us": "American", "usa": "American", "united states": "American", "cz": "Czech", "hu": "Hungarian", "ca": "Canadian",
    "de": "German", "gb": "British", "uk": "British", "ro": "Romanian", "romania": "Romanian", "it": "Italian", "ph": "Filipino",
    "hr": "Croatian", "vn": "Vietnamese", "sk": "Slovak", "sicily": "Sicilian", "ve": "Venezuelan", "china": "Chinese", "cn": "Chinese",
    "fr": "French", "br": "Brazilian", "co": "Colombian", "in": "Indian", "tw": "Taiwanese", "ru": "Russian", "at": "Austrian",
    "mx": "Mexican", "es": "Spanish", "nl": "Dutch", "pr": "Puerto Rican", "pl": "Polish", "ua": "Ukrainian", "se": "Swedish",
    "jp": "Japanese", "th": "Thai", "au": "Australian", "pt": "Portuguese", "be": "Belgian", "ch": "Swiss", "dk": "Danish",
    "no": "Norwegian", "fi": "Finnish", "gr": "Greek", "ar": "Argentinian", "cu": "Cuban", "lv": "Latvian", "lt": "Lithuanian",
    "salvadorean": "Salvadoran", "navaho": "Navajo",
}  # fmt: skip
NO_POSTER = "COALESCE(poster_url, '') = '' AND COALESCE(poster_path, '') = ''"
# Movies the user has to look at: a choice to make, not found on any site, or no cover found
IN_REVIEW = (
    "(match_status IN ('review', 'missing') OR "
    f"(match_status != 'dismissed' AND {NO_POSTER} AND COALESCE(cover_searched_at, '') != ''))"
)
MISSING_KINDS = ("COVER", "SMALL", "BACK", "METADATA", "REVIEW")  # the choices of the "Missing data" filter
KEEP_BACKUPS = 5  # the latest ones
KEEP_BACKUP_DAYS = 14  # and the last one of each day
IMAGE_SUFFIXES = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".avif")
HAS_FILES = "EXISTS (SELECT 1 FROM media_files WHERE media_files.movie_id = movies.id)"


def normalize_tags(tags: list[Any]) -> list[str]:
    """Use one name per tag and drop repeats."""
    out: dict[str, str] = {}
    for tag in tags:
        name = TAG_SYNONYMS.get(str(tag).strip().lower(), str(tag).strip())
        if name:
            out.setdefault(name.lower(), name)
    return list(out.values())


def _cache_performer_image(performers_dir: Path, image_url: str) -> str:
    """Download a remote performer headshot locally into /config/performers to avoid hotlink blocks."""
    if not image_url or not image_url.startswith(("http://", "https://")):
        return ""
    try:
        digest = hashlib.sha1(image_url.encode("utf-8")).hexdigest()[:12]
        # Reuse already cached file if present
        for ext in (".jpg", ".jpeg", ".png", ".webp"):
            cand = performers_dir / f"perf_{digest}{ext}"
            if cand.exists() and cand.stat().st_size > 0:
                try:
                    os.utime(cand)  # in use again: maintenance leaves recent files alone
                except FileNotFoundError:
                    continue
                except OSError:
                    pass
                return cand.name
        headers = {
            "User-Agent": (
                "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
                "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
            ),
        }
        if "iafd.com" in image_url.lower():
            headers["Referer"] = "https://www.iafd.com/"
        resp = net.get(image_url, headers=headers, timeout=5, allow_redirects=True)
        if resp.status_code != 200 or not resp.content:
            return ""
        ctype = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if not ctype.startswith("image/"):
            return ""
        ext = mimetypes.guess_extension(ctype) or Path(urllib.parse.urlparse(image_url).path).suffix.lower()
        if ext not in (".jpg", ".jpeg", ".png", ".webp"):
            ext = ".jpg"
        fname = f"perf_{digest}{ext}"
        (performers_dir / fname).write_bytes(resp.content)
        return fname
    except Exception:
        return ""


def nationalities(text: str | None) -> list[str]:
    """The nationalities of a performer, one by one: "US, Irish" is American and Irish."""
    names = [part.strip() for part in (text or "").split(",")]
    return list(dict.fromkeys(NATIONALITIES.get(n.lower(), n) for n in names if n))


def _missing_data(movie: dict[str, Any], in_review: bool) -> list[str]:
    """What a movie lacks, as MISSING_KINDS."""
    lacks = {
        "COVER": not movie["poster_url"],
        "SMALL": 0 < movie["poster_width"] < SMALL_COVER_WIDTH,
        "BACK": bool(movie["poster_url"]) and not movie["back_url"],
        "METADATA": not movie["scraper_source"],
        "REVIEW": in_review,
    }
    return [kind for kind in MISSING_KINDS if lacks[kind]]


def _natural_key(text: str) -> list[Any]:
    """Sort key where 2 comes before 10, and "Title 2" and "Title #2" are the same."""
    text = re.sub(r"[^\w]+|_+", " ", (text or "").lower()).strip()
    return [int(part) if part.isdigit() else part.strip() for part in re.split(r"([0-9]+)", text)]


def _uses_hash(matches: list[re.Match[str]]) -> bool:
    """Whether most titles of a series have a # before the number."""
    return 2 * sum(bool(m.group(2)) for m in matches) >= len(matches)


def _build_source_url(source: str, ext_id: str) -> str:
    s = (source or "").lower()
    eid = str(ext_id or "").strip()
    if not eid:
        return ""
    if eid.startswith(("http://", "https://")):
        return eid
    if "tmdb" in s and eid.isdigit():
        return f"https://www.themoviedb.org/movie/{eid}"
    if "omdb" in s and eid.lower().startswith("tt"):
        return f"https://www.imdb.com/title/{eid}/"
    if "stashdb" in s:
        return f"https://stashdb.org/scenes/{eid}"
    if "tpdb" in s or "theporndb" in s:
        return f"https://theporndb.net/scenes/{eid}"
    return ""


def _build_performer_url(source: str, ext_id: str) -> str:
    s = (source or "").lower()
    eid = str(ext_id or "").strip()
    if not eid:
        return ""
    if eid.startswith(("http://", "https://")):
        return eid
    if "tmdb" in s:
        pid = eid.replace("person/", "").strip()
        if pid.isdigit():
            return f"https://www.themoviedb.org/person/{pid}"
    if "stashdb" in s:
        return f"https://stashdb.org/performers/{eid}"
    if "tpdb" in s or "theporndb" in s:
        return f"https://theporndb.net/performers/{eid}"
    return ""


def _short_source_label(source: str, url: str) -> str:
    low = f"{source} {url}".lower()
    if "iafd" in low:
        return "IAFD"
    if "theporndb" in low or "tpdb" in low or "metadataapi" in low:
        return "TPDB"
    if "stashdb" in low:
        return "StashDB"
    if "themoviedb" in low or "tmdb" in low:
        return "TMDB"
    if "imdb" in low or "omdb" in low:
        return "IMDb"
    if "adultempire" in low:
        return "AdultEmpire"
    if "adultdvdmarketplace" in low:
        return "ADMP"
    return (source or "Link").strip()


def _merge_source_urls(existing: list[dict[str, str]], new_source: str, new_url: str) -> list[dict[str, str]]:
    out = [dict(x) for x in existing if isinstance(x, dict) and x.get("url")]
    if not new_url:
        return out
    seen = {x["url"] for x in out}
    if new_url not in seen:
        out.append({"label": _short_source_label(new_source, new_url), "url": new_url})
    return out


def _edited_sources(sources: list[Any]) -> list[dict[str, str]]:
    """Links typed by the user. The label of a new one comes from its address."""
    out: dict[str, dict[str, str]] = {}
    for source in sources:
        url = str(source.get("url") or "").strip() if isinstance(source, dict) else ""
        if not url:
            continue
        if not re.match(r"[a-z][a-z0-9+.-]*:", url, re.IGNORECASE):
            url = f"https://{url}"
        try:
            host = urllib.parse.urlparse(url).hostname or ""
        except ValueError:
            host = ""
        if not url.lower().startswith(("http://", "https://")) or "." not in host or re.search(r"\s", url):
            raise ValueError(f"This is not the address of a page: {url}")
        site = host.removeprefix("www.")
        out.setdefault(url, {"label": str(source.get("label") or "").strip() or _short_source_label(site, url), "url": url})
    return list(out.values())


def person_key(url: str) -> tuple[str, str] | None:
    """Identifies a performer page on IAFD, where each person has exactly one. None for other addresses."""
    m = re.search(r"iafd\.com/person\.rme/(id|perfid)=([^/?#]+)", url or "", re.IGNORECASE)
    return (m.group(1).lower(), m.group(2).lower()) if m else None


def _person_pages(row: sqlite3.Row) -> dict[tuple[str, str], str]:
    """The IAFD pages of a performer row, by key."""
    urls = [u.get("url", "") for u in json.loads(row["urls_json"] or "[]")] + [row["scraper_id"] or ""]
    return {key: url for url in urls if (key := person_key(url))}


def _split_aliases(raw: str) -> list[str]:
    return [a.strip() for a in re.split(r"[,;\n|]+", raw or "") if a.strip()]


def _merge_aliases(target_name: str, target_aliases: str, other_name: str, other_aliases: str) -> str:
    seen: set[str] = {target_name.strip().lower()}
    out: list[str] = []
    for candidate in [*_split_aliases(target_aliases), other_name.strip(), *_split_aliases(other_aliases)]:
        if not candidate:
            continue
        low = candidate.lower()
        if low in seen:
            continue
        seen.add(low)
        out.append(candidate)
    return ", ".join(out)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def get_db_path(config_dir: Path) -> Path:
    config_dir.mkdir(parents=True, exist_ok=True)
    return config_dir / "stash_movies.db"


class DuplicateMovieError(ValueError):
    """Another movie already has the same title (ignoring case) and year."""

    def __init__(self, title: str, year: int | None) -> None:
        super().__init__(
            f'Another movie is already named "{title}" ({year or "no year"}). '
            "Nothing was saved. Use a different title or year."
        )


class Database:
    def __init__(self, config_dir: Path) -> None:
        self.config_dir = config_dir
        self.db_path = get_db_path(config_dir)
        self.posters_dir = config_dir / "posters"
        self.performers_dir = config_dir / "performers"
        self.previews_dir = config_dir / "previews"
        self.scrapers_dir = config_dir / "scrapers"
        self.posters_dir.mkdir(parents=True, exist_ok=True)
        self.performers_dir.mkdir(parents=True, exist_ok=True)
        self.scrapers_dir.mkdir(parents=True, exist_ok=True)
        self.backups_dir = config_dir / "backups"
        for unfinished in self.backups_dir.glob("*.partial"):
            unfinished.unlink(missing_ok=True)
        self._init_schema()
        self._restore_overwritten_performers()
        self._save_embedded_images()

    def connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=30, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        conn.execute("PRAGMA foreign_keys=ON;")
        return conn

    def _allow_equal_performer_names(self) -> None:
        """Earlier versions allowed each performer name once. SQLite can only change that by copying the table."""
        with self.connect() as conn:
            table = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'performers'").fetchone()
        if not table or not re.search(r"\bname TEXT NOT NULL UNIQUE", table["sql"]):
            return
        self.backup()
        sql = re.sub(r"\bname TEXT NOT NULL UNIQUE", "name TEXT NOT NULL", table["sql"])
        sql = re.sub(r"^CREATE TABLE\s+\"?performers\"?", "CREATE TABLE performers_new", sql)
        with _lock:
            conn = self.connect()
            try:
                conn.isolation_level = None
                conn.execute("PRAGMA foreign_keys=OFF")  # or dropping the old table would empty every cast
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(sql)
                conn.execute("INSERT INTO performers_new SELECT * FROM performers")
                conn.execute("DROP TABLE performers")
                conn.execute("ALTER TABLE performers_new RENAME TO performers")
                if conn.execute("PRAGMA foreign_key_check(movie_performers)").fetchone():
                    raise sqlite3.IntegrityError("The performers could not be copied")
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def _allow_shared_files(self) -> None:
        """Earlier versions allowed each file in one movie only. SQLite can only change that by copying the table."""
        with self.connect() as conn:
            table = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'media_files'").fetchone()
        if not table or not re.search(r"\bpath TEXT NOT NULL UNIQUE", table["sql"]):
            return
        self.backup()
        sql = re.sub(r"\bpath TEXT NOT NULL UNIQUE", "path TEXT NOT NULL", table["sql"])
        sql = re.sub(r"FOREIGN KEY\s*\(movie_id\)", "UNIQUE (path, movie_id), FOREIGN KEY (movie_id)", sql)
        sql = re.sub(r"^CREATE TABLE\s+\"?media_files\"?", "CREATE TABLE media_files_new", sql)
        with _lock:
            conn = self.connect()
            try:
                conn.isolation_level = None
                conn.execute("BEGIN IMMEDIATE")
                conn.execute(sql)
                conn.execute("INSERT INTO media_files_new SELECT * FROM media_files")
                conn.execute("DROP TABLE media_files")  # with its triggers, which are created again below
                conn.execute("ALTER TABLE media_files_new RENAME TO media_files")
                conn.execute("COMMIT")
            except Exception:
                if conn.in_transaction:
                    conn.execute("ROLLBACK")
                raise
            finally:
                conn.close()

    def _embedded_image(self, prefix: str, url: str, folder: Path) -> str:
        """Save a picture that was pasted as text. Returns its file name."""
        found = read_data_image(url)
        if not found:
            raise ValueError("This is not a picture")
        name = f"{prefix}_{hashlib.sha1(found[0]).hexdigest()[: 12 if prefix == 'perf' else 10]}{found[1]}"
        (folder / name).write_bytes(found[0])
        return name

    def _save_embedded_images(self) -> None:
        """Earlier versions kept pasted pictures in the database, and sent them with every list. Move them to files."""
        columns = [("movies", "poster_url", "poster_path"), ("movies", "back_url", "back_path"), ("performers", "image_url", "image_path")]
        with _lock, self.connect() as conn:
            for table, url, path in columns:
                for r in conn.execute(f"SELECT id, {url} AS url, {path} AS path FROM {table} WHERE {url} LIKE 'data:%'").fetchall():
                    prefix, folder = ("perf", self.performers_dir) if table == "performers" else (f"movie_{r['id']}", self.posters_dir)
                    try:
                        name = r["path"] or self._embedded_image(prefix, r["url"], folder)
                    except (ValueError, OSError):
                        continue
                    conn.execute(f"UPDATE {table} SET {url} = '', {path} = ? WHERE id = ?", (name, r["id"]))
                    if path == "poster_path":
                        self._measure_cover(conn, r["id"], name)
            conn.commit()

    @staticmethod
    def label_aliases(conn: sqlite3.Connection, kind: str) -> dict[str, str]:
        """The other names of studios or tags, in lowercase, with the name to use."""
        rows = conn.execute("SELECT name, aliases_json FROM labels WHERE kind = ? AND aliases_json != '[]'", (kind,)).fetchall()
        return {alias.lower(): r["name"] for r in rows for alias in json.loads(r["aliases_json"])}

    def _tags(self, conn: sqlite3.Connection, tags: list[Any]) -> str:
        """Tags as they are saved, under the names chosen by the user."""
        aliases = self.label_aliases(conn, "tag")
        return json.dumps(list({(name := aliases.get(t.lower(), t)).lower(): name for t in normalize_tags(tags)}.values()))

    def _restore_overwritten_performers(self) -> None:
        """One version saved IAFD's page for outdated links as a performer. Bring those back from the backups."""
        wrong = "invalid or outdated page"
        with self.connect() as conn:
            lost = {r["id"] for r in conn.execute("SELECT id FROM performers WHERE lower(name) = ?", (wrong,))}
        for backup in self.list_backups() if lost else []:
            old = sqlite3.connect(str(self.backups_dir / backup["name"]))
            old.row_factory = sqlite3.Row
            try:
                marks = ", ".join("?" * len(lost))
                rows = old.execute(f"SELECT * FROM performers WHERE id IN ({marks}) AND lower(name) != ?", (*lost, wrong)).fetchall()
            except sqlite3.DatabaseError:
                continue  # a damaged backup
            finally:
                old.close()
            with _lock, self.connect() as conn:
                for r in rows:
                    columns = [c for c in r.keys() if c != "id"]
                    conn.execute(f"UPDATE performers SET {', '.join(f'{c}=?' for c in columns)} WHERE id=?", [*(r[c] for c in columns), r["id"]])
                    lost.discard(r["id"])
                conn.commit()
            if not lost:
                break

    def _init_schema(self) -> None:
        self._allow_equal_performer_names()
        self._allow_shared_files()
        with _lock, self.connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS movies (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    sort_title TEXT NOT NULL DEFAULT '',
                    year INTEGER,
                    studio TEXT DEFAULT '',
                    director TEXT DEFAULT '',
                    runtime INTEGER DEFAULT 0,
                    rating REAL DEFAULT 0.0,
                    summary TEXT DEFAULT '',
                    poster_url TEXT DEFAULT '',
                    poster_path TEXT DEFAULT '',
                    scraper_source TEXT DEFAULT '',
                    scraper_id TEXT DEFAULT '',
                    tags_json TEXT DEFAULT '[]',
                    organized INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE UNIQUE INDEX IF NOT EXISTS idx_movies_title_year
                ON movies(lower(title), COALESCE(year, 0));

                CREATE TABLE IF NOT EXISTS media_files (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    movie_id INTEGER NOT NULL,
                    path TEXT NOT NULL,  -- more than once when a disc has several movies
                    ext TEXT NOT NULL,
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    disc_type TEXT NOT NULL DEFAULT 'MP4',   -- BD | DVD9 | DVD5 | MP4
                    disc_label TEXT DEFAULT '',              -- e.g. Disc 1, Disc 2 · Extras
                    paired_file TEXT DEFAULT '',             -- e.g. .cue / .mdf path
                    codec TEXT DEFAULT '',
                    resolution TEXT DEFAULT '',
                    audio TEXT DEFAULT '',
                    detected_by TEXT DEFAULT '',
                    last_scanned TEXT NOT NULL,
                    UNIQUE (path, movie_id),
                    FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_media_files_movie ON media_files(movie_id);

                CREATE TABLE IF NOT EXISTS performers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,  -- not unique: different people use the same name
                    born TEXT DEFAULT '',
                    country TEXT DEFAULT '',
                    height TEXT DEFAULT '',
                    gender TEXT DEFAULT '',
                    aliases TEXT DEFAULT '',
                    bio TEXT DEFAULT '',
                    image_url TEXT DEFAULT '',
                    image_path TEXT DEFAULT '',
                    tags_json TEXT DEFAULT '[]',
                    scraper_source TEXT DEFAULT '',
                    scraper_id TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS movie_performers (
                    movie_id INTEGER NOT NULL,
                    performer_id INTEGER NOT NULL,
                    role TEXT DEFAULT '',
                    billing_order INTEGER DEFAULT 0,
                    PRIMARY KEY (movie_id, performer_id),
                    FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE CASCADE,
                    FOREIGN KEY (performer_id) REFERENCES performers(id) ON DELETE CASCADE
                );

                CREATE TABLE IF NOT EXISTS wishlist (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    year INTEGER,
                    studio TEXT DEFAULT '',
                    director TEXT DEFAULT '',
                    poster_url TEXT DEFAULT '',
                    scraper_source TEXT DEFAULT '',
                    scraper_id TEXT DEFAULT '',
                    target_format TEXT DEFAULT 'DVD9',
                    priority TEXT DEFAULT 'Medium',
                    notes TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS library_folders (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    path TEXT NOT NULL UNIQUE,
                    label TEXT DEFAULT 'Mixed',   -- Mixed | DVD Images | MP4
                    enabled INTEGER NOT NULL DEFAULT 1,
                    recursive INTEGER NOT NULL DEFAULT 1,
                    last_file_count INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scrapers (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL UNIQUE,
                    type TEXT NOT NULL,           -- Built-in | YAML | Stash-Box | External CLI | JSON API
                    source TEXT NOT NULL,
                    api_key TEXT DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    scope TEXT NOT NULL DEFAULT 'both',  -- both | movies | performers | links (reads pasted links, is never searched)
                    priority INTEGER NOT NULL DEFAULT 10,
                    detail TEXT DEFAULT '',
                    builtin INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS scraper_repos (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    name TEXT NOT NULL,
                    url TEXT NOT NULL UNIQUE,
                    owner TEXT NOT NULL,
                    repo TEXT NOT NULL,
                    branch TEXT NOT NULL DEFAULT 'master',
                    subpath TEXT NOT NULL DEFAULT '',
                    local_commit TEXT DEFAULT '',
                    remote_commit TEXT DEFAULT '',
                    last_checked TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );

                -- What the user adds to the studios and tags of the movies
                CREATE TABLE IF NOT EXISTS labels (
                    kind TEXT NOT NULL,              -- studio | tag
                    name TEXT NOT NULL COLLATE NOCASE,
                    url TEXT DEFAULT '',
                    details TEXT DEFAULT '',
                    aliases_json TEXT DEFAULT '[]',  -- other names, replaced by this one when a site returns them
                    image_path TEXT DEFAULT '',
                    updated_at TEXT DEFAULT '',
                    PRIMARY KEY (kind, name)
                );

                CREATE TABLE IF NOT EXISTS settings (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );

                -- Releases sent to a download client for a wanted movie
                CREATE TABLE IF NOT EXISTS downloads (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    movie_id INTEGER NOT NULL,
                    release_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    protocol TEXT NOT NULL,          -- torrent | nzb
                    indexer TEXT DEFAULT '',
                    size_bytes INTEGER NOT NULL DEFAULT 0,
                    client_id TEXT NOT NULL,         -- in qBittorrent its possible hashes, separated by |
                    status TEXT NOT NULL DEFAULT 'downloading',  -- downloading | completed | failed | removed
                    progress INTEGER NOT NULL DEFAULT 0,
                    detail TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (movie_id) REFERENCES movies(id) ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS downloads_movie ON downloads (movie_id);
                """
            )
            # Safe migrations for existing Unraid SQLite databases
            movie_cols = {r[1] for r in conn.execute("PRAGMA table_info(movies)").fetchall()}
            if "organized" not in movie_cols:
                conn.execute("ALTER TABLE movies ADD COLUMN organized INTEGER NOT NULL DEFAULT 0")
            if "urls_json" not in movie_cols:
                conn.execute("ALTER TABLE movies ADD COLUMN urls_json TEXT DEFAULT '[]'")
            # Automatic scraping: match_status is '' | matched | review | missing | dismissed
            for column, kind in (
                ("match_status", "TEXT DEFAULT ''"),
                ("match_note", "TEXT DEFAULT ''"),
                ("candidates_json", "TEXT DEFAULT '[]'"),
                ("cover_candidates_json", "TEXT DEFAULT '[]'"),
                ("scraped_at", "TEXT DEFAULT ''"),
                ("cover_searched_at", "TEXT DEFAULT ''"),
                ("poster_width", "INTEGER DEFAULT 0"),
                ("poster_height", "INTEGER DEFAULT 0"),
                ("back_url", "TEXT DEFAULT ''"),
                ("back_path", "TEXT DEFAULT ''"),
                ("back_checked_url", "TEXT DEFAULT ''"),  # the front cover whose back was already looked for
                ("improve_sources", "TEXT DEFAULT ''"),  # the sites already searched for a better cover
                # Wishlist entries are movies without files. Owned movies can also be wanted, as an upgrade
                ("wanted", "TEXT DEFAULT ''"),  # '' | DVD9 | DVD5 | Any DVD
                ("wanted_priority", "TEXT DEFAULT ''"),
                ("wanted_notes", "TEXT DEFAULT ''"),
            ):
                if column not in movie_cols:
                    conn.execute(f"ALTER TABLE movies ADD COLUMN {column} {kind}")
            # A wish is fulfilled as soon as a file in the wanted format (or a better one) is added
            for event in ("INSERT", "UPDATE OF movie_id"):
                name = f"wish_fulfilled_{event.split()[0].lower()}"
                conn.execute(f"DROP TRIGGER IF EXISTS {name}")  # earlier versions did not know Blu-rays
                conn.execute(
                    f"""
                    CREATE TRIGGER {name} AFTER {event} ON media_files
                    BEGIN
                        UPDATE movies SET wanted = '', wanted_priority = '', wanted_notes = ''
                        WHERE id = NEW.movie_id AND wanted != '' AND (
                            NEW.disc_type IN ('BD', 'DVD9') OR (NEW.disc_type = 'DVD5' AND wanted != 'DVD9')
                        );
                    END
                    """
                )
            self._move_old_wishlist(conn)
            if not conn.execute("SELECT 1 FROM settings WHERE key = 'cover_order'").fetchone():
                # Earlier versions preferred the largest cover: look again on the sites that are preferred now
                conn.execute("UPDATE movies SET improve_sources = ''")
                conn.execute("INSERT INTO settings (key, value) VALUES ('cover_order', ?)", (json.dumps(COVER_ORDER),))
            if not conn.execute("SELECT 1 FROM settings WHERE key = 'cover_match_fixed'").fetchone():
                # Earlier versions did not recognize many covers on the preferred sites: these can be looked at again
                conn.execute("UPDATE movies SET improve_sources = ''")
                conn.execute("INSERT INTO settings (key, value) VALUES ('cover_match_fixed', 'true')")
            if not conn.execute("SELECT 1 FROM settings WHERE key = 'iafd_search_fixed'").fetchone():
                # Earlier versions missed titles on IAFD, common or unique ones: search again for what was not found
                conn.execute("UPDATE movies SET scraped_at = '' WHERE match_status = 'missing'")
                conn.execute("INSERT INTO settings (key, value) VALUES ('iafd_search_fixed', 'true')")
            if not conn.execute("SELECT 1 FROM settings WHERE key = 'wish_titles_fixed'").fetchone():
                # Earlier versions added missing volumes with a # and kept it: read their titles from the site again
                conn.execute(
                    "UPDATE movies SET scraper_source = '', scraper_id = '', scraped_at = '' WHERE wanted_notes = 'Missing from series' "
                    f"AND title GLOB '*#[0-9]*' AND match_status = 'matched' AND organized = 0 AND NOT {HAS_FILES}"
                )
                conn.execute("INSERT INTO settings (key, value) VALUES ('wish_titles_fixed', 'true')")
            if not conn.execute("SELECT 1 FROM settings WHERE key = 'performers_to_check'").fetchone():
                # Earlier versions joined performers with the same name. The next runs check these against IAFD
                rows = [(r, len(_person_pages(r))) for r in conn.execute("SELECT * FROM performers ORDER BY id").fetchall()]
                mixed = [r["id"] for r, pages in rows if pages > 1]
                common_names = [r["id"] for r, pages in rows if pages == 1 and " " not in r["name"].strip()]
                conn.execute("INSERT INTO settings (key, value) VALUES ('performers_to_check', ?)", (json.dumps(mixed + common_names),))
            scraper_cols = {r[1] for r in conn.execute("PRAGMA table_info(scrapers)").fetchall()}
            if "scope" not in scraper_cols:
                conn.execute("ALTER TABLE scrapers ADD COLUMN scope TEXT NOT NULL DEFAULT 'both'")
            mp_cols = {r[1] for r in conn.execute("PRAGMA table_info(movie_performers)").fetchall()}
            if "tags_json" not in mp_cols:
                conn.execute("ALTER TABLE movie_performers ADD COLUMN tags_json TEXT DEFAULT '[]'")
            perf_cols = {r[1] for r in conn.execute("PRAGMA table_info(performers)").fetchall()}
            if "urls_json" not in perf_cols:
                conn.execute("ALTER TABLE performers ADD COLUMN urls_json TEXT DEFAULT '[]'")
            if "scraped_at" not in perf_cols:
                conn.execute("ALTER TABLE performers ADD COLUMN scraped_at TEXT DEFAULT ''")

            now = utc_now()
            # Pre-seed StashApp CommunityScrapers repository if none exist
            repo_count = conn.execute("SELECT COUNT(*) FROM scraper_repos").fetchone()[0]
            if repo_count == 0:
                conn.executemany(
                    """
                    INSERT INTO scraper_repos (name, url, owner, repo, branch, subpath, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "StashApp CommunityScrapers",
                            "https://github.com/stashapp/CommunityScrapers/tree/master/scrapers",
                            "stashapp",
                            "CommunityScrapers",
                            "master",
                            "scrapers",
                            now,
                        ),
                        (
                            "f0xlights Stash-Movies Scrapers (IAFD)",
                            "https://github.com/f0xlights/Stash-Movies/tree/main/scrapers",
                            "f0xlights",
                            "Stash-Movies",
                            "main",
                            "scrapers",
                            now,
                        ),
                    ],
                )
            else:
                conn.execute(
                    """
                    INSERT OR IGNORE INTO scraper_repos (name, url, owner, repo, branch, subpath, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        "f0xlights Stash-Movies Scrapers (IAFD)",
                        "https://github.com/f0xlights/Stash-Movies/tree/main/scrapers",
                        "f0xlights",
                        "Stash-Movies",
                        "main",
                        "scrapers",
                        now,
                    ),
                )
            # Ensure bundled scrapers are registered for existing & new DBs
            bundled = Path(__file__).resolve().parent.parent / "scrapers"
            for name, file, scope, detail in (
                ("IAFD", "IAFD/IAFD.yml", "both", "Bundled Stash-compatible IAFD scraper (movie details, cast, headshots, birthdays)"),
                ("Adult Empire", "AdultEmpire/AdultEmpire.yml", "links", "Bundled scraper for links to movie pages (details, cast, covers, description, tags)"),
            ):
                if not (bundled / file).exists():
                    continue
                conn.execute(
                    """
                    INSERT OR IGNORE INTO scrapers (name, type, source, api_key, enabled, scope, priority, detail, builtin, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        name,
                        "YAML",
                        str(bundled / file),
                        "",
                        1,
                        scope,
                        3,
                        detail,
                        1,
                        now,
                    ),
                )
            # Remove any previously indexed .mds descriptor files
            conn.execute("DELETE FROM media_files WHERE lower(ext) = 'mds' OR lower(path) LIKE '%.mds'")
            # Seed default built-in scrapers if table is empty
            count = conn.execute("SELECT COUNT(*) FROM scrapers").fetchone()[0]
            if count == 0:
                conn.executemany(
                    """
                    INSERT INTO scrapers (name, type, source, api_key, enabled, priority, detail, builtin, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    [
                        (
                            "TheMovieDB (TMDB)",
                            "Built-in",
                            "https://api.themoviedb.org/3",
                            "",
                            1,
                            1,
                            "Posters, cast portraits, director, synopsis, genres/tags",
                            1,
                            now,
                        ),
                        (
                            "OMDb / IMDb ID",
                            "Built-in",
                            "https://www.omdbapi.com",
                            "",
                            1,
                            2,
                            "Ratings, runtime, fallback release info",
                            1,
                            now,
                        ),
                    ],
                )
            conn.commit()

    @staticmethod
    def _move_old_wishlist(conn: sqlite3.Connection) -> None:
        """Earlier versions kept the wishlist in its own table: turn its rows into movies."""
        for w in conn.execute("SELECT * FROM wishlist ORDER BY id").fetchall():
            wish = (w["target_format"] or "Any DVD", w["priority"] or "Medium", w["notes"] or "")
            movie = conn.execute(
                "SELECT id FROM movies WHERE lower(title) = lower(?) AND COALESCE(year, 0) = COALESCE(?, 0)",
                (w["title"], w["year"]),
            ).fetchone()
            if movie:
                conn.execute("UPDATE movies SET wanted=?, wanted_priority=?, wanted_notes=? WHERE id=?", (*wish, movie["id"]))
            else:
                conn.execute(
                    """
                    INSERT INTO movies (title, sort_title, year, studio, director, wanted, wanted_priority, wanted_notes, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (w["title"], w["title"].lower(), w["year"], w["studio"], w["director"], *wish, w["created_at"], w["created_at"]),
                )
            conn.execute("DELETE FROM wishlist WHERE id = ?", (w["id"],))

    # ---------- Movies ----------
    def list_movies(
        self,
        search: str = "",
        fmt: str = "ALL",
        ext: str = "ALL",
        tags: list[str] | None = None,
        performer: str = "",
        organized: str = "ALL",
        sort: str = "title",
        studio: str = "",
        missing: str = "",
        wishlist: bool = False,
        reverse: bool = False,
        collection: str = "",
    ) -> list[dict[str, Any]]:
        """Movies with files or, with wishlist=True, the movies that are wanted. They need all of the given tags.

        A collection has both. Each movie comes with the data it lacks, to filter and count them.
        """
        with self.connect() as conn:
            only = "wanted != ''" if wishlist else HAS_FILES
            if collection:
                members = self._collections(conn).get(collection, {}).get("movies", [])
                only = f"id IN ({', '.join(str(int(r['id'])) for r in members)})"
            rows = conn.execute(f"SELECT *, {IN_REVIEW} AS in_review FROM movies WHERE {only} ORDER BY lower(title) ASC").fetchall()
            movies = [self._hydrate_movie(conn, r) for r in rows]
            for m, r in zip(movies, rows):
                m["missing"] = _missing_data(m, bool(r["in_review"]))
            on_disc = dict(conn.execute("SELECT path, COUNT(*) FROM media_files GROUP BY path HAVING COUNT(*) > 1").fetchall())
        for m in movies:
            m["movies_on_disc"] = max((on_disc.get(f["path"], 1) for f in m["files"]), default=1) if on_disc else 1

        q = search.strip().lower()
        fmt = fmt.upper()
        ext = ext.upper()
        org = organized.upper()

        result = []
        for m in movies:
            st = m["status"]
            if wishlist:
                if fmt != "ALL" and m["wanted"].upper() != fmt:
                    continue
            elif fmt == "BD" and not st["has_bd"]:
                continue
            elif fmt == "DVD9" and not st["has_dvd9"]:
                continue
            elif fmt == "DVD5" and not st["has_dvd5"]:
                continue
            elif fmt == "MP4_ONLY" and (st["has_dvd"] or not m["files"]):
                continue
            elif fmt == "BOTH" and not st["has_both"]:
                continue
            if ext != "ALL" and not any(f["ext"].upper() == ext for f in m["files"]):
                continue
            if org == "YES" and not m["organized"]:
                continue
            if org == "NO" and m["organized"]:
                continue
            if studio and m["studio"].lower() != studio.lower():
                continue
            if missing in MISSING_KINDS and missing not in m["missing"]:
                continue
            if tags and not set(tags) <= set(m["tags"]):
                continue
            if performer and not any(p["name"] == performer for p in m["performers"]):
                continue
            if q:
                hay = " ".join(
                    [
                        m["title"],
                        str(m["year"] or ""),
                        m["studio"],
                        m["director"],
                        " ".join(m["tags"]),
                        " ".join(p["name"] for p in m["performers"]),
                        " ".join(f["path"] + " " + f["disc_type"] + " " + f["disc_label"] for f in m["files"]),
                    ]
                ).lower()
                if q not in hay:
                    continue
            result.append(m)

        # Sorting is stable, so movies that are equal stay in the order of their titles
        priority = {"High": 0, "Medium": 1, "Low": 2}
        result.sort(key=lambda x: (_natural_key(x["title"]), x["year"] or 0))
        keys: dict[str, tuple[Callable[[dict[str, Any]], Any], bool]] = {  # (key, whether the highest comes first)
            "year": (lambda x: x["year"] or 0, True),
            "size": (lambda x: x["status"]["total_size_gb"], True),
            "priority": (lambda x: priority.get(x["wanted_priority"], 1), False),
            "status": (lambda x: 4 if x["status"]["has_bd"] else 3 if x["status"]["has_dvd9"] else (2 if x["status"]["has_dvd5"] else 1), True),
            "added": (lambda x: x["id"], True),
            "studio": (lambda x: (x["studio"] or "\uffff").lower(), False),
            "organized": (lambda x: x["organized"], True),
        }
        if sort in keys:
            key, highest_first = keys[sort]
            result.sort(key=key, reverse=highest_first != reverse)
        elif reverse:
            result.reverse()
        return result

    def get_movie(self, movie_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()
            return {**self._hydrate_movie(conn, row), "collection": self._collection_of(conn, row), "same_disc": self._same_disc(conn, movie_id)} if row else None

    def _hydrate_movie(self, conn: sqlite3.Connection, row: sqlite3.Row) -> dict[str, Any]:
        files_rows = conn.execute(
            "SELECT * FROM media_files WHERE movie_id = ? ORDER BY disc_label ASC, path ASC",
            (row["id"],),
        ).fetchall()
        files = []
        for f in files_rows:
            size_gb = round((f["size_bytes"] or 0) / (1024 ** 3), 2)
            files.append(
                {
                    "id": f["id"],
                    "movie_id": f["movie_id"],
                    "path": f["path"],
                    "ext": f["ext"],
                    "size_bytes": f["size_bytes"],
                    "size_gb": size_gb,
                    "disc_type": f["disc_type"],
                    "disc_label": f["disc_label"] or "",
                    "paired_file": f["paired_file"] or "",
                    "codec": f["codec"] or "",
                    "resolution": f["resolution"] or "",
                    "audio": f["audio"] or "",
                    "detected_by": f["detected_by"] or "",
                    "last_scanned": f["last_scanned"],
                }
            )

        perf_rows = conn.execute(
            """
            SELECT p.id, p.name, p.born, p.image_url, p.image_path, mp.role, mp.tags_json AS cast_tags_json
            FROM movie_performers mp
            JOIN performers p ON p.id = mp.performer_id
            WHERE mp.movie_id = ?
            ORDER BY mp.billing_order ASC, p.name ASC
            """,
            (row["id"],),
        ).fetchall()
        movie_year = row["year"]
        performers = []
        for p in perf_rows:
            born_str = (p["born"] or "").strip()
            age_at_movie = None
            if movie_year and len(born_str) >= 4 and born_str[:4].isdigit():
                calc = int(movie_year) - int(born_str[:4])
                if 10 <= calc <= 110:
                    age_at_movie = calc
            try:
                cast_tags = json.loads(p["cast_tags_json"] or "[]")
            except json.JSONDecodeError:
                cast_tags = []
            performers.append(
                {
                    "id": p["id"],
                    "name": p["name"],
                    "born": born_str,
                    "age_at_movie": age_at_movie,
                    "role": p["role"] or "",
                    "tags": cast_tags if isinstance(cast_tags, list) else [],
                    "image_url": self._asset_url("performers", p["image_path"], p["image_url"]),
                }
            )

        has_bd = any(f["disc_type"] == "BD" for f in files)
        has_dvd9 = any(f["disc_type"] == "DVD9" for f in files)
        has_dvd5 = any(f["disc_type"] == "DVD5" for f in files)
        has_mp4 = any(f["disc_type"] == "MP4" for f in files)
        has_dvd = has_bd or has_dvd9 or has_dvd5  # any full disc
        dvd_count = sum(1 for f in files if f["disc_type"] in ("BD", "DVD9", "DVD5"))
        total_size_gb = round(sum(f["size_gb"] for f in files), 2)
        best_format = "BD" if has_bd else "DVD9" if has_dvd9 else ("DVD5" if has_dvd5 else ("MP4" if has_mp4 else ""))

        try:
            tags = json.loads(row["tags_json"] or "[]")
        except json.JSONDecodeError:
            tags = []

        try:
            urls = json.loads(row["urls_json"] or "[]") if "urls_json" in row.keys() else []
        except json.JSONDecodeError:
            urls = []
        # Always include current scraper source/id link if not yet present
        cur_url = _build_source_url(row["scraper_source"] or "", row["scraper_id"] or "")
        urls = _merge_source_urls(urls, row["scraper_source"] or "", cur_url)

        return {
            "id": row["id"],
            "title": row["title"],
            "year": row["year"],
            "studio": row["studio"] or "",
            "director": row["director"] or "",
            "runtime": row["runtime"] or 0,
            "rating": row["rating"] or 0.0,
            "summary": row["summary"] or "",
            "poster_url": self._asset_url("posters", row["poster_path"], row["poster_url"]),
            "poster_width": row["poster_width"] or 0,
            "poster_height": row["poster_height"] or 0,
            "improve_sources": row["improve_sources"] or "",
            "back_url": self._asset_url("posters", row["back_path"], ""),
            "scraper_source": row["scraper_source"] or "",
            "scraper_id": row["scraper_id"] or "",
            "urls": urls,
            "tags": tags,
            "organized": bool(row["organized"]) if "organized" in row.keys() else False,
            "match_status": row["match_status"] or "",
            "match_note": row["match_note"] or "",
            "wanted": row["wanted"] or "",
            "wanted_priority": row["wanted_priority"] or "",
            "wanted_notes": row["wanted_notes"] or "",
            "files": files,
            "performers": performers,
            "status": {
                "has_bd": has_bd,
                "has_dvd9": has_dvd9,
                "has_dvd5": has_dvd5,
                "has_mp4": has_mp4,
                "has_dvd": has_dvd,
                "has_both": has_dvd and has_mp4,
                "dvd_count": dvd_count,
                "best_format": best_format,
                "total_size_gb": total_size_gb,
            },
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }

    @staticmethod
    def _asset_url(bucket: str, local_path: str | None, remote_url: str | None) -> str:
        if local_path:  # not looked for on the disk: lists have thousands of images, and shares are slow
            return f"/assets/{bucket}/{Path(local_path).name}"
        return remote_url or ""

    def upsert_movie_with_file(
        self,
        title: str,
        year: int | None,
        file_info: dict[str, Any],
    ) -> tuple[int, bool]:
        """Returns (movie_id, created_file)."""
        now = utc_now()
        with _lock, self.connect() as conn:
            existing_file = conn.execute(
                "SELECT id, movie_id FROM media_files WHERE path = ?", (file_info["path"],)
            ).fetchone()
            if existing_file:
                conn.execute(
                    """
                    UPDATE media_files
                    SET size_bytes = ?, disc_type = ?, disc_label = ?, paired_file = ?,
                        detected_by = ?, last_scanned = ?
                    WHERE path = ?
                    """,
                    (
                        file_info["size_bytes"],
                        file_info["disc_type"],
                        file_info.get("disc_label", ""),
                        file_info.get("paired_file", ""),
                        file_info.get("detected_by", ""),
                        now,
                        file_info["path"],
                    ),
                )
                conn.commit()
                return existing_file["movie_id"], False

            movie_row = conn.execute(
                "SELECT id FROM movies WHERE lower(title) = lower(?) AND COALESCE(year, 0) = COALESCE(?, 0)",
                (title, year or 0),
            ).fetchone()
            if not movie_row:  # "Title #2" may have been renamed to "Title 2", as on its site
                same_year = conn.execute("SELECT id, title FROM movies WHERE COALESCE(year, 0) = ?", (year or 0,)).fetchall()
                movie_row = next((r for r in same_year if without_hash(r["title"]) == without_hash(title)), None)
            wish = None if movie_row else self._find_wish(conn, title, year)
            if movie_row:
                movie_id = movie_row["id"]
            elif wish:
                movie_id = wish  # keeps its cast and cover
                row = conn.execute("SELECT title, scraper_source FROM movies WHERE id = ?", (wish,)).fetchone()
                if row["scraper_source"] and parse_title(row["title"]) == parse_title(title):
                    title = row["title"]  # the spelling of the site
                conn.execute(
                    "UPDATE movies SET title=?, sort_title=?, year=COALESCE(?, year), updated_at=? WHERE id=?",
                    (title, title.lower(), year, now, movie_id),
                )
            else:
                cur = conn.execute(
                    """
                    INSERT INTO movies (title, sort_title, year, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (title, title.lower(), year, now, now),
                )
                movie_id = cur.lastrowid

            conn.execute(
                """
                INSERT INTO media_files
                (movie_id, path, ext, size_bytes, disc_type, disc_label, paired_file, codec, resolution, audio, detected_by, last_scanned)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    movie_id,
                    file_info["path"],
                    file_info["ext"],
                    file_info["size_bytes"],
                    file_info["disc_type"],
                    file_info.get("disc_label", ""),
                    file_info.get("paired_file", ""),
                    file_info.get("codec", ""),
                    file_info.get("resolution", ""),
                    file_info.get("audio", ""),
                    file_info.get("detected_by", ""),
                    now,
                ),
            )
            conn.commit()
            return movie_id, True

    @staticmethod
    def _find_wish(conn: sqlite3.Connection, title: str, year: int | None) -> int | None:
        """The wishlist entry for a new file, whose name is often spelled differently ("Title #2", "Title 2")."""
        rows = conn.execute(f"SELECT id, title, year FROM movies WHERE wanted != '' AND NOT {HAS_FILES}").fetchall()
        scored = [(score_title(title, year, r["title"], r["year"]), r["id"]) for r in rows]
        score, movie_id = max(scored, default=(0, None))
        # 80 is the same title in a file name without a year
        return movie_id if score >= 80 else None

    @staticmethod
    def _claim_wish(conn: sqlite3.Connection, movie: sqlite3.Row, data: dict[str, Any]) -> bool:
        """Join a wishlist entry to the owned movie that turns out to be the same one.

        This happens when a file name says little about the movie, which is only recognised
        when it is scraped or renamed.
        """
        if not conn.execute("SELECT 1 FROM media_files WHERE movie_id = ?", (movie["id"],)).fetchone():
            return False
        source, external = (str(data.get(k, movie[k]) or "") for k in ("scraper_source", "scraper_id"))
        title, year = data.get("title", movie["title"]), data.get("year", movie["year"])
        studio = str(data.get("studio") or movie["studio"] or "")
        wish = None
        for w in conn.execute(f"SELECT * FROM movies WHERE wanted != '' AND NOT {HAS_FILES}").fetchall():
            if external and source == w["scraper_source"]:
                same = external == w["scraper_id"]
            else:
                same = score_title(title, year, w["title"], w["year"]) >= ACCEPT_SCORE and (
                    not other_studio(studio, w["studio"]) or bool(year and year == w["year"])
                )
            if same or (title.lower(), year or 0) == (w["title"].lower(), w["year"] or 0):
                wish = w
                break
        if not wish:
            return False
        copied = {
            k: wish[k]
            for k in ("studio", "director", "runtime", "rating", "summary", "scraper_source", "scraper_id")
            if wish[k] and not movie[k]
        }
        if "scraper_id" in copied and movie["scraper_source"]:
            del copied["scraper_id"]
        if not movie["poster_url"] and not movie["poster_path"]:
            copied.update({k: wish[k] for k in ("poster_url", "poster_path", "poster_width", "poster_height", "back_url", "back_path")})
        if movie["tags_json"] in (None, "", "[]"):
            copied["tags_json"] = wish["tags_json"]
        formats = {f["disc_type"] for f in conn.execute("SELECT disc_type FROM media_files WHERE movie_id = ?", (movie["id"],))}
        fulfilled = bool(formats & {"BD", "DVD9"}) or ("DVD5" in formats and wish["wanted"] != "DVD9")
        if not fulfilled and not movie["wanted"]:
            copied.update({k: wish[k] for k in ("wanted", "wanted_priority", "wanted_notes")})
        if copied:
            conn.execute(
                f"UPDATE movies SET {', '.join(f'{k}=?' for k in copied)} WHERE id = ?", (*copied.values(), movie["id"])
            )
        if not conn.execute("SELECT 1 FROM movie_performers WHERE movie_id = ?", (movie["id"],)).fetchone():
            conn.execute("UPDATE movie_performers SET movie_id = ? WHERE movie_id = ?", (movie["id"], wish["id"]))
        conn.execute("UPDATE downloads SET movie_id = ? WHERE movie_id = ?", (movie["id"], wish["id"]))
        conn.execute("DELETE FROM movies WHERE id = ?", (wish["id"],))
        return True

    def repair_merged_file(
        self,
        path: str,
        old_label: str,
        old_title: str,
        title: str,
        year: int | None,
        is_same_movie: Callable[[str], bool],
    ) -> bool:
        """Give a file indexed under the wrong movie its own (title, year) entry.

        Acts only while the file still carries old_label. Returns False, changing nothing,
        when the movie is marked organized.
        """
        find_movie = "SELECT id FROM movies WHERE lower(title) = lower(?) AND COALESCE(year, 0) = COALESCE(?, 0)"
        now = utc_now()
        with _lock, self.connect() as conn:
            row = conn.execute(
                """
                SELECT f.id, f.movie_id, m.title, m.year, m.organized
                FROM media_files f JOIN movies m ON m.id = f.movie_id
                WHERE f.path = ? AND f.disc_label = ?
                """,
                (path, old_label),
            ).fetchone()
            if not row or conn.execute("SELECT COUNT(*) FROM media_files WHERE path = ?", (path,)).fetchone()[0] > 1:
                return True  # the movies of a shared disc were chosen by the user
            others = conn.execute(
                "SELECT path FROM media_files WHERE movie_id = ? AND id != ?", (row["movie_id"], row["id"])
            ).fetchall()
            merged = any(not is_same_movie(o["path"]) for o in others)
            if not merged and row["title"].lower() != old_title.lower():
                return True
            if row["organized"]:
                return False

            target = conn.execute(find_movie, (title, year)).fetchone()
            if not merged and not target:
                target = conn.execute(find_movie, (title, row["year"])).fetchone()
                if not target:
                    # Nothing else shares this entry: correct its title and keep its metadata
                    conn.execute(
                        "UPDATE movies SET title = ?, sort_title = ?, updated_at = ? WHERE id = ?",
                        (title, title.lower(), now, row["movie_id"]),
                    )
                    conn.commit()
                    return True

            if target:
                target_id = target["id"]
            else:
                target_id = conn.execute(
                    "INSERT INTO movies (title, sort_title, year, created_at, updated_at) VALUES (?, ?, ?, ?, ?)",
                    (title, title.lower(), year, now, now),
                ).lastrowid
            conn.execute("UPDATE media_files SET movie_id = ? WHERE id = ?", (target_id, row["id"]))
            self._delete_movie_if_empty(conn, row["movie_id"])
            conn.commit()
            return True

    @staticmethod
    def _delete_movie_if_empty(conn: sqlite3.Connection, movie_id: int) -> None:
        conn.execute(
            "DELETE FROM movies WHERE id = ? AND wanted = '' AND NOT EXISTS (SELECT 1 FROM media_files WHERE movie_id = ?)",
            (movie_id, movie_id),
        )

    # ---------- Discs with several movies ----------
    @staticmethod
    def _share_file(conn: sqlite3.Connection, file_id: int, movie_id: int) -> None:
        """Add a file of a movie to another movie too."""
        columns = [r[1] for r in conn.execute("PRAGMA table_info(media_files)") if r[1] not in ("id", "movie_id")]
        conn.execute(
            f"INSERT OR IGNORE INTO media_files (movie_id, {', '.join(columns)}) SELECT ?, {', '.join(columns)} FROM media_files WHERE id = ?",
            (movie_id, file_id),
        )

    def share_files(self, movie_id: int, movies: list[int | dict[str, Any]], keep: bool) -> list[int]:
        """Give the files of a movie to other movies too: existing ones by id, or new ones (title, year, studio).

        Without keep, they replace it. Returns the ids of all movies on the disc.
        """
        now = utc_now()
        with _lock, self.connect() as conn:
            files = [r["id"] for r in conn.execute("SELECT id FROM media_files WHERE movie_id = ? ORDER BY id", (movie_id,))]
            if not files:
                raise ValueError("This movie has no files")
            ids = [movie_id] if keep else []
            try:
                for m in movies:
                    if isinstance(m, dict):
                        m = conn.execute(
                            "INSERT INTO movies (title, sort_title, year, studio, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                            (m["title"], m["title"].lower(), m["year"], m["studio"], now, now),
                        ).lastrowid
                    if m not in ids:
                        ids.append(m)
                        for file_id in files:
                            self._share_file(conn, file_id, m)
            except sqlite3.IntegrityError as exc:
                conn.rollback()
                raise ValueError("One of these movies exists already with the same title and year") from exc
            if not keep:
                conn.execute("DELETE FROM movies WHERE id = ?", (movie_id,))  # and its entries for the files
            conn.commit()
        return ids

    def unshare_files(self, movie_id: int, other_id: int) -> bool:
        """Take another movie off the files it shares with this one. Without other files it is deleted."""
        with _lock, self.connect() as conn:
            if movie_id == other_id:
                return False
            cur = conn.execute(
                "DELETE FROM media_files WHERE movie_id = ? AND path IN (SELECT path FROM media_files WHERE movie_id = ?)", (other_id, movie_id)
            )
            if cur.rowcount:
                self._delete_movie_if_empty(conn, other_id)
            conn.commit()
            return cur.rowcount > 0

    @staticmethod
    def _same_disc(conn: sqlite3.Connection, movie_id: int) -> list[dict[str, Any]]:
        """The other movies on the files of a movie."""
        rows = conn.execute(
            """
            SELECT DISTINCT m.id, m.title, m.year FROM media_files own
            JOIN media_files other ON other.path = own.path AND other.movie_id != own.movie_id
            JOIN movies m ON m.id = other.movie_id
            WHERE own.movie_id = ? ORDER BY m.sort_title
            """,
            (movie_id,),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_media_file_paths(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute("SELECT id, movie_id, path, size_bytes, disc_type, COALESCE(detected_by, '') AS detected_by FROM media_files").fetchall()]

    def remove_media_files(self, file_ids: list[int], added_paths: set[str]) -> int:
        """Remove deleted files, and movies left without any file.

        A file in added_paths with the same name and size is the same file at a new location,
        so it takes over the old entry's movie and its metadata.
        """
        removed = 0
        taken: set[str] = set()  # new locations that already have the movie of an old entry
        with _lock, self.connect() as conn:
            for file_id in file_ids:
                old = conn.execute("SELECT * FROM media_files WHERE id = ?", (file_id,)).fetchone()
                if not old:
                    continue
                name = Path(old["path"]).name
                same_size = conn.execute(
                    "SELECT id, movie_id, path, disc_label FROM media_files WHERE size_bytes = ? AND id != ?",
                    (old["size_bytes"], file_id),
                ).fetchall()
                moved = next((r for r in same_size if r["path"] in added_paths and Path(r["path"]).name == name), None)
                conn.execute("DELETE FROM media_files WHERE id = ?", (file_id,))
                if moved and moved["disc_label"] != (old["disc_label"] or ""):
                    # Labelled differently now (e.g. "Part 2" was "Disc 2"): trust the new entry
                    # unless the old movie, and its metadata, would be left without any file
                    remaining = conn.execute(
                        "SELECT id FROM media_files WHERE movie_id = ?", (old["movie_id"],)
                    ).fetchall()
                    if any(r["id"] not in file_ids for r in remaining):
                        moved = None
                if moved and moved["path"] in taken:  # a disc with several movies
                    self._share_file(conn, moved["id"], old["movie_id"])
                elif moved:
                    taken.add(moved["path"])
                    conn.execute("UPDATE media_files SET movie_id = ? WHERE id = ?", (old["movie_id"], moved["id"]))
                    self._delete_movie_if_empty(conn, moved["movie_id"])
                self._delete_movie_if_empty(conn, old["movie_id"])
                removed += 1
            conn.commit()
        return removed

    def update_movie(self, movie_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
        now = utc_now()
        if str(data.get("poster_url") or "").startswith("data:"):  # pasted, not a link
            data = {**data, "poster_url": "", "poster_path": self._embedded_image(f"movie_{movie_id}", data["poster_url"], self.posters_dir)}
        # Pre-download new performer images in parallel OUTSIDE the DB lock so PATCH never stalls
        cached_images: dict[str, str] = {}
        if isinstance(data.get("performers"), list):
            urls_to_cache = list({
                (p.get("image_url") or "").strip()
                for p in data["performers"]
                if isinstance(p, dict) and (p.get("image_url") or "").strip().startswith(("http://", "https://"))
            })
            if urls_to_cache:
                def _dl(u: str) -> tuple[str, str]:
                    return u, _cache_performer_image(self.performers_dir, u)
                with ThreadPoolExecutor(max_workers=8) as ex:
                    for u, fname in ex.map(_dl, urls_to_cache[:80]):  # compilations have a large cast
                        if fname:
                            cached_images[u] = fname

        with _lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()
            if not row:
                return None
            if data.keys() & {"title", "year", "scraper_id"} and self._claim_wish(conn, row, data):
                row = conn.execute("SELECT * FROM movies WHERE id = ?", (movie_id,)).fetchone()

            title = data.get("title", row["title"])
            year = data.get("year", row["year"])
            studio = data.get("studio", row["studio"])
            if studio:
                studio = self.label_aliases(conn, "studio").get(studio.strip().lower(), studio.strip())
            director = data.get("director", row["director"])
            runtime = data.get("runtime", row["runtime"])
            rating = data.get("rating", row["rating"])
            summary = data.get("summary", row["summary"])
            raw_poster_url = data.get("poster_url")
            current_asset_url = self._asset_url("posters", row["poster_path"], row["poster_url"])
            if "poster_path" in data:
                poster_url = data.get("poster_url", row["poster_url"])
                poster_path = data["poster_path"]
            elif "poster_url" in data:
                poster_url = str(raw_poster_url or "").strip()
                if poster_url == "":
                    # Explicitly cleared cover -> always drop cached file too
                    poster_path = ""
                elif row["poster_path"] and poster_url == current_asset_url:
                    # Form re-submitted unchanged local /assets/... URL -> keep existing DB values
                    poster_url = row["poster_url"]
                    poster_path = row["poster_path"]
                elif poster_url != (row["poster_url"] or ""):
                    # New cover URL provided without a local file -> clear stale cached poster_path
                    poster_path = ""
                elif poster_url.startswith(("http://", "https://")) and row["poster_path"]:
                    # Verify existing cached file matches this URL (heals stale DB rows)
                    expected_prefix = f"movie_{movie_id}_{hashlib.sha1(poster_url.encode('utf-8')).hexdigest()[:10]}"
                    cached_name = Path(row["poster_path"]).name
                    if cached_name.startswith(expected_prefix) and (self.posters_dir / cached_name).exists():
                        poster_path = row["poster_path"]
                    else:
                        poster_path = ""
                else:
                    poster_path = row["poster_path"]
            else:
                poster_url = row["poster_url"]
                poster_path = row["poster_path"]
            scraper_source = data.get("scraper_source", row["scraper_source"])
            scraper_id = data.get("scraper_id", row["scraper_id"])
            tags = data.get("tags")
            tags_json = self._tags(conn, tags) if isinstance(tags, list) else row["tags_json"]
            organized = row["organized"] if "organized" not in data else (1 if data["organized"] else 0)

            try:
                existing_urls = json.loads(row["urls_json"] or "[]") if "urls_json" in row.keys() else []
            except json.JSONDecodeError:
                existing_urls = []
            # Preserve prior scraper URL (e.g. IAFD) before merging new one (e.g. TPDB / StashDB)
            old_url = _build_source_url(row["scraper_source"] or "", row["scraper_id"] or "")
            existing_urls = _merge_source_urls(existing_urls, row["scraper_source"] or "", old_url)
            new_url = _build_source_url(scraper_source or "", scraper_id or "")
            if data.get("replace_urls"):
                existing_urls = []
            merged_urls = _merge_source_urls(existing_urls, scraper_source or "", new_url)
            if isinstance(data.get("urls"), list):
                for u in data["urls"]:
                    if isinstance(u, dict) and u.get("url"):
                        merged_urls = _merge_source_urls(merged_urls, u.get("label", ""), u["url"])
                    elif isinstance(u, str) and u.startswith(("http://", "https://")):
                        merged_urls = _merge_source_urls(merged_urls, "", u)
            if isinstance(data.get("sources"), list):  # the whole list, as edited by the user
                merged_urls = _edited_sources(data["sources"])
                if new_url and new_url not in {u["url"] for u in merged_urls}:
                    scraper_id = ""  # or the page of the last match would come back
            urls_json = json.dumps(merged_urls)

            try:
                conn.execute(
                    """
                    UPDATE movies
                    SET title=?, sort_title=?, year=?, studio=?, director=?, runtime=?, rating=?,
                        summary=?, poster_url=?, poster_path=?, scraper_source=?, scraper_id=?,
                        tags_json=?, organized=?, urls_json=?, updated_at=?
                    WHERE id=?
                    """,
                    (
                        title,
                        title.lower(),
                        year,
                        studio,
                        director,
                        runtime,
                        rating,
                        summary,
                        poster_url,
                        poster_path,
                        scraper_source,
                        scraper_id,
                        tags_json,
                        organized,
                        urls_json,
                        now,
                        movie_id,
                    ),
                )
            except sqlite3.IntegrityError as exc:
                if "idx_movies_title_year" not in str(exc):
                    raise
                raise DuplicateMovieError(title, year) from exc

            if (poster_url or "", poster_path or "") != (row["poster_url"] or "", row["poster_path"] or ""):
                # The back cover and the size belong to the previous picture
                conn.execute("UPDATE movies SET improve_sources='', poster_width=0, poster_height=0 WHERE id=?", (movie_id,))
                conn.execute(
                    "UPDATE movies SET back_url='', back_path='', back_checked_url='' WHERE id=? AND back_checked_url != ?",
                    (movie_id, MANUAL_BACK),
                )
                self._measure_cover(conn, movie_id, poster_path)

            if isinstance(data.get("performers"), list):
                tags_before = {
                    r["performer_id"]: r["tags_json"]
                    for r in conn.execute("SELECT performer_id, tags_json FROM movie_performers WHERE movie_id = ?", (movie_id,))
                }
                cast = frozenset(tags_before)
                conn.execute("DELETE FROM movie_performers WHERE movie_id = ?", (movie_id,))
                for idx, p in enumerate(data["performers"]):
                    pname = (p.get("name") if isinstance(p, dict) else str(p)).strip()
                    if not pname:
                        continue
                    prole = p.get("role", "") if isinstance(p, dict) else ""
                    pimg = p.get("image_url", "") if isinstance(p, dict) else ""
                    pborn = str(p.get("born", "")) if isinstance(p, dict) else ""
                    pcountry = str(p.get("country", "")) if isinstance(p, dict) else ""
                    pheight = str(p.get("height", "")) if isinstance(p, dict) else ""
                    pgender = str(p.get("gender", "")) if isinstance(p, dict) else ""
                    paliases = str(p.get("aliases", "")) if isinstance(p, dict) else ""
                    ptags = p.get("tags", []) if isinstance(p, dict) else []
                    ptags_json = self._tags(conn, ptags) if isinstance(ptags, list) else "[]"
                    if isinstance(p, dict) and p.get("performer_id") in cast:
                        # Someone who stays in the cast: nothing to look up or complete
                        conn.execute(
                            "INSERT OR REPLACE INTO movie_performers (movie_id, performer_id, role, billing_order, tags_json) VALUES (?, ?, ?, ?, ?)",
                            (movie_id, p["performer_id"], prole, idx, ptags_json),
                        )
                        continue
                    psrc = p.get("scraper_source", scraper_source) if isinstance(p, dict) else scraper_source
                    pid_ext = str(p.get("scraper_id", "")) if isinstance(p, dict) else ""
                    new_purl = _build_performer_url(psrc or "", pid_ext or "")
                    prow = self._find_performer_match(conn, pname, paliases, pborn, new_purl, cast)
                    cached_pimg = cached_images.get(pimg.strip(), "") if pimg else ""
                    if prow:
                        perf_id = prow["id"]
                        merged_aliases = _merge_aliases(
                            prow["name"],
                            prow["aliases"] or "",
                            pname,
                            paliases,
                        )
                        try:
                            existing_purls = json.loads(prow["urls_json"] or "[]") if "urls_json" in prow.keys() else []
                        except json.JSONDecodeError:
                            existing_purls = []
                        old_purl = _build_performer_url(prow["scraper_source"] or "", prow["scraper_id"] or "") if "scraper_source" in prow.keys() else ""
                        merged_purls = _merge_source_urls(existing_purls, prow["scraper_source"] if "scraper_source" in prow.keys() else "", old_purl)
                        merged_purls = _merge_source_urls(merged_purls, psrc or "", new_purl)
                        merged_purls_json = json.dumps(merged_purls)

                        updates = []
                        params: list[Any] = []
                        for col, val in (
                            ("image_url", pimg),
                            ("image_path", cached_pimg),
                            ("born", pborn),
                            ("country", pcountry),
                            ("height", pheight),
                            ("gender", pgender),
                        ):
                            if val and not prow[col]:
                                updates.append(f"{col}=?")
                                params.append(val)
                        if merged_aliases != (prow["aliases"] or ""):
                            updates.append("aliases=?")
                            params.append(merged_aliases)
                        if merged_purls_json != (prow["urls_json"] or "[]"):
                            updates.append("urls_json=?")
                            params.append(merged_purls_json)
                        if updates:
                            updates.extend(["scraper_source=?", "scraper_id=?", "updated_at=?"])
                            params.extend([psrc, pid_ext, now, perf_id])
                            conn.execute(f"UPDATE performers SET {', '.join(updates)} WHERE id=?", params)
                    else:
                        init_purls = _merge_source_urls([], psrc or "", new_purl)
                        perf_id = conn.execute(
                            """
                            INSERT INTO performers (name, born, country, height, gender, aliases, image_url, image_path, urls_json, scraper_source, scraper_id, created_at, updated_at)
                            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (pname, pborn, pcountry, pheight, pgender, paliases, pimg, cached_pimg, json.dumps(init_purls), psrc, pid_ext, now, now),
                        ).lastrowid
                    if isinstance(p, dict) and "tags" not in p:  # only IAFD has tags for each performer
                        ptags_json = tags_before.get(perf_id) or "[]"
                    conn.execute(
                        """
                        INSERT OR REPLACE INTO movie_performers (movie_id, performer_id, role, billing_order, tags_json)
                        VALUES (?, ?, ?, ?, ?)
                        """,
                        (movie_id, perf_id, prole, idx, ptags_json),
                    )
            conn.commit()
        return self.get_movie(movie_id)

    def get_media_file(self, file_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM media_files WHERE id = ?", (file_id,)).fetchone()
            return dict(row) if row else None

    # ---------- Performers ----------
    def list_performers(
        self,
        search: str = "",
        gender: str = "",
        country: str = "",
        missing: str = "",
        min_movies: int = 0,
        sort: str = "name",
        page: int = 1,
        per_page: int = 0,
        only: dict[int, int] | None = None,
    ) -> dict[str, Any]:
        """One page of performers, with the total and the values for the filters. per_page=0 returns everyone.

        only limits them to some ids, with the number of movies to show for each.
        """
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT p.*, COUNT(mp.movie_id) AS movie_count
                FROM performers p
                LEFT JOIN movie_performers mp ON mp.performer_id = p.id
                GROUP BY p.id
                """
            ).fetchall()
        if only is not None:
            rows = [{**dict(r), "movie_count": only[r["id"]]} for r in rows if r["id"] in only]
        label = lambda r: GENDERS.get((r["gender"] or "").strip().lower(), r["gender"] or "")
        countries: dict[str, int] = {}
        for r in rows:
            for name in nationalities(r["country"]):
                countries[name] = countries.get(name, 0) + 1
        q = search.strip().lower()
        found = [
            r
            for r in rows
            if (not q or q in f"{r['name']} {r['aliases'] or ''}".lower())
            and (not gender or label(r) == gender)
            and (not country or country in nationalities(r["country"]))
            and (missing != "PHOTO" or not (r["image_url"] or r["image_path"]))
            and (missing != "BORN" or not r["born"])
            and r["movie_count"] >= min_movies
        ]
        found.sort(key=lambda r: r["name"].lower())
        if sort == "movies":
            found.sort(key=lambda r: -r["movie_count"])
        elif sort == "youngest":
            found.sort(key=lambda r: r["born"] or "", reverse=True)
        elif sort == "added":
            found.sort(key=lambda r: -r["id"])
        shown = found[(max(1, page) - 1) * per_page :][:per_page] if per_page else found
        return {
            "items": [self._serialize_performer(r, r["movie_count"]) for r in shown],
            "total": len(found),
            "countries": sorted(countries, key=lambda c: (-countries[c], c)),
            "genders": sorted({label(r) for r in rows} - {""}),
        }

    def performer_names(self) -> list[dict[str, Any]]:
        """Names with their number of movies, the most frequent first."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT p.name, COUNT(*) AS count FROM performers p JOIN movie_performers mp ON mp.performer_id = p.id "
                "GROUP BY p.name ORDER BY count DESC, lower(p.name)"
            ).fetchall()
        return [dict(r) for r in rows]

    def get_performer(self, perf_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            r = conn.execute("SELECT * FROM performers WHERE id = ?", (perf_id,)).fetchone()
            if not r:
                return None
            mrows = conn.execute(
                """
                SELECT m.*, mp.role
                FROM movies m
                JOIN movie_performers mp ON mp.movie_id = m.id
                WHERE mp.performer_id = ?
                ORDER BY COALESCE(m.year, 0) DESC, lower(m.title) ASC
                """,
                (perf_id,),
            ).fetchall()
            movies = []
            for mr in mrows:
                hydrated = self._hydrate_movie(conn, mr)
                hydrated["role"] = mr["role"] or ""
                movies.append(hydrated)
            obj = self._serialize_performer(r, len(movies))
            obj["movies"] = movies
            return obj

    def _serialize_performer(self, r: sqlite3.Row, movie_count: int) -> dict[str, Any]:
        try:
            tags = json.loads(r["tags_json"] or "[]")
        except json.JSONDecodeError:
            tags = []
        try:
            urls = json.loads(r["urls_json"] or "[]") if "urls_json" in r.keys() else []
        except json.JSONDecodeError:
            urls = []
        cur_url = _build_performer_url(r["scraper_source"] or "", r["scraper_id"] or "")
        urls = _merge_source_urls(urls, r["scraper_source"] or "", cur_url)
        return {
            "id": r["id"],
            "name": r["name"],
            "born": r["born"] or "",
            "country": r["country"] or "",
            "height": r["height"] or "",
            "gender": GENDERS.get((r["gender"] or "").strip().lower(), r["gender"] or ""),
            "aliases": r["aliases"] or "",
            "bio": r["bio"] or "",
            "image_url": self._asset_url("performers", r["image_path"], r["image_url"]),
            "tags": tags,
            "urls": urls,
            "scraper_source": r["scraper_source"] or "",
            "scraper_id": r["scraper_id"] or "",
            "movie_count": movie_count,
        }

    def _find_performer_match(
        self,
        conn: sqlite3.Connection,
        name: str,
        aliases_raw: str = "",
        born: str = "",
        page: str = "",
        cast: frozenset[int] = frozenset(),
    ) -> sqlite3.Row | None:
        """Strict Stash-style performer matching: never collide two different performers on a shared name or alias.

        page is the address the performer was read from, cast the ids of the movie's performers until now.
        """
        clean_name = name.strip()
        in_born_yr = born.strip()[:4] if born and len(born.strip()) >= 4 and born.strip()[:4].isdigit() else ""
        in_born_full = born.strip()[:10] if born and len(born.strip()) >= 10 else ""
        key = person_key(page)

        def _born_compatible(existing_born: str) -> bool:
            eb = (existing_born or "").strip()
            ex_yr = eb[:4] if len(eb) >= 4 and eb[:4].isdigit() else ""
            if in_born_yr and ex_yr:
                return abs(int(in_born_yr) - int(ex_yr)) <= 1
            return True

        rows = conn.execute(
            "SELECT id, name, image_url, image_path, born, country, height, gender, aliases, urls_json, scraper_source, scraper_id "
            "FROM performers ORDER BY id"
        ).fetchall()

        # 1. The same page is the same person. Another page on the same site is another person, whatever the name
        if key:
            pages = {r["id"]: _person_pages(r) for r in rows}
            for r in rows:
                if key in pages[r["id"]]:
                    return r
            rows = [r for r in rows if not any(kind == key[0] for kind, _ in pages[r["id"]])]

        # 2. Exact case-insensitive name match. Sources can disagree on the birth year of one person,
        #    so the year only counts for names that many people use, like "Veronica".
        same = [r for r in rows if r["name"].strip().lower() == clean_name.lower()]
        same = [r for r in same if " " in clean_name or _born_compatible(r["born"])]
        if same:
            return next((r for r in same if r["id"] in cast), same[0])

        # 3. Alias match: ONLY allow strong multi-word aliases (>= 6 chars with a space),
        #    OR exact alias + exact same full birthdate (YYYY-MM-DD).
        #    Never merge on single-word generic aliases like "Tara", "Bella", "Mia", "Dennis"!
        all_incoming = [clean_name.lower()] + [a.lower() for a in _split_aliases(aliases_raw)]
        strong_incoming = {a for a in all_incoming if len(a) >= 6 and " " in a}
        any_incoming = {a for a in all_incoming if len(a) >= 3}

        for r in rows:
            eb = (r["born"] or "").strip()
            ex_born_full = eb[:10] if len(eb) >= 10 else ""
            all_existing = [(r["name"] or "").strip().lower()] + [a.lower() for a in _split_aliases(r["aliases"] or "")]
            strong_existing = {a for a in all_existing if len(a) >= 6 and " " in a}
            any_existing = {a for a in all_existing if len(a) >= 3}

            # Rule 3a: Exact full birthdate + any alias overlap
            if in_born_full and ex_born_full and in_born_full == ex_born_full and (any_incoming & any_existing):
                return r
            # Rule 3b: Strong multi-word alias overlap + birth-year compatible
            if (strong_incoming & strong_existing) and _born_compatible(eb):
                return r
        return None

    def find_performer(
        self, name: str, aliases: str, born: str, page: str, cast: frozenset[int] = frozenset()
    ) -> dict[str, Any] | None:
        """The performer that a scraped one would be saved as, if there is one already."""
        with self.connect() as conn:
            row = self._find_performer_match(conn, name, aliases, born, page, cast)
        return dict(row) if row else None

    def delete_performer(self, perf_id: int) -> bool:
        with _lock, self.connect() as conn:
            row = conn.execute("SELECT image_path FROM performers WHERE id = ?", (perf_id,)).fetchone()
            if not row:
                return False
            img_path = row["image_path"] or ""
            conn.execute("DELETE FROM movie_performers WHERE performer_id = ?", (perf_id,))
            cur = conn.execute("DELETE FROM performers WHERE id = ?", (perf_id,))
            conn.commit()
            if img_path:
                other = conn.execute("SELECT 1 FROM performers WHERE image_path = ? LIMIT 1", (img_path,)).fetchone()
                if not other:
                    f = self.performers_dir / img_path
                    if f.exists():
                        try:
                            f.unlink()
                        except OSError:
                            pass
            return cur.rowcount > 0

    def add_movie_performer(self, movie_id: int, name: str) -> dict[str, Any] | None:
        clean_name = name.strip()
        if not clean_name:
            return None
        now = utc_now()
        with _lock, self.connect() as conn:
            if not conn.execute("SELECT 1 FROM movies WHERE id = ?", (movie_id,)).fetchone():
                return None
            prow = conn.execute(
                """
                SELECT id FROM performers p WHERE lower(name) = lower(?)
                ORDER BY (SELECT COUNT(*) FROM movie_performers mp WHERE mp.performer_id = p.id) DESC, id
                """,
                (clean_name,),
            ).fetchone()
            if prow:
                perf_id = prow["id"]
            else:
                cur = conn.execute(
                    "INSERT INTO performers (name, created_at, updated_at) VALUES (?, ?, ?)",
                    (clean_name, now, now),
                )
                perf_id = cur.lastrowid
            max_order = conn.execute(
                "SELECT COALESCE(MAX(billing_order), 0) FROM movie_performers WHERE movie_id = ?",
                (movie_id,),
            ).fetchone()[0]
            conn.execute(
                "INSERT OR IGNORE INTO movie_performers (movie_id, performer_id, billing_order) VALUES (?, ?, ?)",
                (movie_id, perf_id, max_order + 1),
            )
            conn.commit()
        return self.get_movie(movie_id)

    def set_cast_tags(self, movie_id: int, perf_id: int, tags: list[Any]) -> dict[str, Any] | None:
        """Save the tags of one performer in a movie. New ones are added to the movie too, as when it is scraped."""
        known = self.known_tags()
        tags = [known.get(t.lower(), t) for t in normalize_tags(tags)]
        with _lock, self.connect() as conn:
            row = conn.execute(
                "SELECT m.tags_json, mp.tags_json AS cast_json FROM movie_performers mp JOIN movies m ON m.id = mp.movie_id "
                "WHERE mp.movie_id = ? AND mp.performer_id = ?",
                (movie_id, perf_id),
            ).fetchone()
            if not row:
                return None
            before = {t.lower() for t in json.loads(row["cast_json"] or "[]")}
            added = [t for t in tags if t.lower() not in before]
            conn.execute(
                "UPDATE movie_performers SET tags_json=? WHERE movie_id=? AND performer_id=?", (self._tags(conn, tags), movie_id, perf_id)
            )
            conn.execute(
                "UPDATE movies SET tags_json=?, updated_at=? WHERE id=?",
                (self._tags(conn, [*json.loads(row["tags_json"] or "[]"), *added]), utc_now(), movie_id),
            )
            conn.commit()
        return self.get_movie(movie_id)

    def remove_movie_performer(self, movie_id: int, perf_id: int) -> dict[str, Any] | None:
        with _lock, self.connect() as conn:
            conn.execute(
                "DELETE FROM movie_performers WHERE movie_id = ? AND performer_id = ?",
                (movie_id, perf_id),
            )
            conn.commit()
        return self.get_movie(movie_id)

    def merge_performers(self, source_id: int, target_id: int) -> dict[str, Any] | None:
        """Merge source performer into target performer (re-links movies, unions aliases, fills missing fields)."""
        if source_id == target_id:
            return self.get_performer(target_id)
        now = utc_now()
        with _lock, self.connect() as conn:
            src = conn.execute("SELECT * FROM performers WHERE id = ?", (source_id,)).fetchone()
            tgt = conn.execute("SELECT * FROM performers WHERE id = ?", (target_id,)).fetchone()
            if not src or not tgt:
                return None

            merged_aliases = _merge_aliases(tgt["name"], tgt["aliases"] or "", src["name"], src["aliases"] or "")
            merged_urls: list[dict[str, str]] = []
            for r in (tgt, src):  # with both pages known, later scrapes recognize the merged performer
                for u in json.loads(r["urls_json"] or "[]"):
                    merged_urls = _merge_source_urls(merged_urls, u.get("label", ""), u.get("url", ""))
                merged_urls = _merge_source_urls(
                    merged_urls, r["scraper_source"] or "", _build_performer_url(r["scraper_source"] or "", r["scraper_id"] or "")
                )
            conn.execute(
                """
                UPDATE performers
                SET born = CASE WHEN born = '' THEN ? ELSE born END,
                    country = CASE WHEN country = '' THEN ? ELSE country END,
                    height = CASE WHEN height = '' THEN ? ELSE height END,
                    gender = CASE WHEN gender = '' THEN ? ELSE gender END,
                    bio = CASE WHEN bio = '' THEN ? ELSE bio END,
                    image_url = CASE WHEN image_url = '' THEN ? ELSE image_url END,
                    image_path = CASE WHEN image_path = '' THEN ? ELSE image_path END,
                    aliases = ?,
                    urls_json = ?,
                    updated_at = ?
                WHERE id = ?
                """,
                (
                    src["born"] or "",
                    src["country"] or "",
                    src["height"] or "",
                    src["gender"] or "",
                    src["bio"] or "",
                    src["image_url"] or "",
                    src["image_path"] or "",
                    merged_aliases,
                    json.dumps(merged_urls),
                    now,
                    target_id,
                ),
            )

            # Re-link movies without violating PRIMARY KEY
            for mp in conn.execute("SELECT movie_id, role, billing_order, tags_json FROM movie_performers WHERE performer_id = ?", (source_id,)).fetchall():
                conn.execute(
                    """
                    INSERT OR IGNORE INTO movie_performers (movie_id, performer_id, role, billing_order, tags_json)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (mp["movie_id"], target_id, mp["role"], mp["billing_order"], mp["tags_json"]),
                )
            conn.execute("DELETE FROM movie_performers WHERE performer_id = ?", (source_id,))
            conn.execute("DELETE FROM performers WHERE id = ?", (source_id,))
            conn.commit()
        return self.get_performer(target_id)

    def update_performer(self, perf_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
        now = utc_now()
        if str(data.get("image_url") or "").startswith("data:"):  # pasted, not a link
            data = {**data, "image_url": "", "image_path": self._embedded_image("perf", data["image_url"], self.performers_dir)}
        with _lock, self.connect() as conn:
            r = conn.execute("SELECT * FROM performers WHERE id = ?", (perf_id,)).fetchone()
            if not r:
                return None
            tags = data.get("tags")
            tags_json = json.dumps(tags) if isinstance(tags, list) else r["tags_json"]
            current_img_asset = self._asset_url("performers", r["image_path"], r["image_url"])
            if "image_path" in data:
                new_img_url = data.get("image_url", r["image_url"])
                new_img_path = data["image_path"]
            elif "image_url" in data:
                new_img_url = str(data.get("image_url") or "").strip()
                if new_img_url == "":
                    # Explicitly cleared portrait -> always drop cached file too
                    new_img_path = ""
                elif r["image_path"] and new_img_url == current_img_asset:
                    # Form re-submitted unchanged local /assets/... URL -> keep existing DB values
                    new_img_url = r["image_url"]
                    new_img_path = r["image_path"]
                elif new_img_url != (r["image_url"] or ""):
                    dl = _cache_performer_image(self.performers_dir, new_img_url) if new_img_url.startswith(("http://", "https://")) else ""
                    # Clear stale cached image_path even if download fails so the new image_url renders immediately
                    new_img_path = dl
                elif new_img_url.startswith(("http://", "https://")) and r["image_path"]:
                    # Verify existing cached file matches this URL (heals stale DB rows)
                    expected_prefix = f"perf_{hashlib.sha1(new_img_url.encode('utf-8')).hexdigest()[:12]}"
                    cached_name = Path(r["image_path"]).name
                    if cached_name.startswith(expected_prefix) and (self.performers_dir / cached_name).exists():
                        new_img_path = r["image_path"]
                    else:
                        new_img_path = _cache_performer_image(self.performers_dir, new_img_url)
                else:
                    new_img_path = r["image_path"]
            else:
                new_img_url = r["image_url"]
                new_img_path = r["image_path"]
            try:
                existing_purls = json.loads(r["urls_json"] or "[]") if "urls_json" in r.keys() else []
            except json.JSONDecodeError:
                existing_purls = []
            old_purl = _build_performer_url(r["scraper_source"] or "", r["scraper_id"] or "")
            existing_purls = _merge_source_urls(existing_purls, r["scraper_source"] or "", old_purl)
            nsrc = data.get("scraper_source", r["scraper_source"])
            nid = data.get("scraper_id", r["scraper_id"])
            merged_purls = _merge_source_urls(existing_purls, nsrc or "", _build_performer_url(nsrc or "", nid or ""))
            conn.execute(
                """
                UPDATE performers
                SET name=?, born=?, country=?, height=?, gender=?, aliases=?, bio=?,
                    image_url=?, image_path=?, tags_json=?, urls_json=?, scraper_source=?, scraper_id=?, updated_at=?
                WHERE id=?
                """,
                (
                    data.get("name", r["name"]),
                    data.get("born", r["born"]),
                    data.get("country", r["country"]),
                    data.get("height", r["height"]),
                    data.get("gender", r["gender"]),
                    data.get("aliases", r["aliases"]),
                    data.get("bio", r["bio"]),
                    new_img_url,
                    new_img_path,
                    tags_json,
                    json.dumps(merged_purls),
                    nsrc,
                    nid,
                    now,
                    perf_id,
                ),
            )
            conn.commit()
        return self.get_performer(perf_id)

    # ---------- Tags ----------
    def known_tags(self) -> dict[str, str]:
        """Every tag in use, wishlist included, by its lowercase name."""
        with self.connect() as conn:
            rows = conn.execute("SELECT DISTINCT tags_json FROM movies WHERE COALESCE(tags_json, '') NOT IN ('', '[]')").fetchall()
        return {t.lower(): t for r in rows for t in json.loads(r["tags_json"])}

    @staticmethod
    def replace_tag(conn: sqlite3.Connection, source: str, target: str) -> int:
        """Rename a tag in movies and casts, or remove it without a target. Returns how many movies changed."""
        old, target = source.strip().lower(), target.strip()
        updated = 0
        for table, keys in (("movies", ("id",)), ("movie_performers", ("movie_id", "performer_id"))):
            for row in conn.execute(f"SELECT {', '.join(keys)}, tags_json FROM {table} WHERE COALESCE(tags_json, '') NOT IN ('', '[]')").fetchall():
                tags = json.loads(row["tags_json"])
                renamed = [target if t.strip().lower() == old else t for t in tags]
                after = list({t.lower(): t for t in reversed(renamed) if t}.values())[::-1]
                if any(t.strip().lower() == old for t in tags) and after != tags:
                    where = " AND ".join(f"{k} = ?" for k in keys)
                    conn.execute(f"UPDATE {table} SET tags_json = ? WHERE {where}", (json.dumps(after), *(row[k] for k in keys)))
                    updated += table == "movies"
        return updated

    def merge_tags(self, source: str, target: str) -> int:
        if not source.strip() or not target.strip() or source.strip().lower() == target.strip().lower():
            return 0
        with _lock, self.connect() as conn:
            updated = self.replace_tag(conn, source, target)
            conn.commit()
        return updated

    # ---------- Wishlist ----------
    def find_same_movie(self, title: str, year: int | None, external_id: str = "", studio: str = "", besides: int = 0) -> dict[str, Any] | None:
        """A movie that is already in the library or in the wishlist, whatever the spelling.

        With a studio, movies of another one with the same title but not the same year are different.
        """
        with self.connect() as conn:
            rows = conn.execute("SELECT id, title, year, scraper_id, studio FROM movies WHERE id != ?", (besides,)).fetchall()
        for row in rows:
            if external_id and row["scraper_id"] == external_id:
                return self.get_movie(row["id"])
        # Sources can name the studio or the distributor, so with the same year it is the same movie
        rows = [r for r in rows if not other_studio(studio, r["studio"]) or (year and year == r["year"])]
        scored = [(score_title(title, year, r["title"], r["year"]), r["id"]) for r in rows]
        score, movie_id = max(scored, default=(0, None))
        return self.get_movie(movie_id) if score >= ACCEPT_SCORE else None

    def add_wish(self, title: str, year: int | None, target: str, priority: str, notes: str, studio: str = "") -> int:
        """Create a movie without files. Returns its id."""
        now = utc_now()
        with _lock, self.connect() as conn:
            try:
                cur = conn.execute(
                    "INSERT INTO movies (title, sort_title, year, studio, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?)",
                    (title, title.lower(), year, studio, now, now),
                )
            except sqlite3.IntegrityError as exc:
                raise DuplicateMovieError(title, year) from exc
            conn.commit()
        self.set_wish(cur.lastrowid, target, priority, notes)
        return cur.lastrowid

    def set_wish(self, movie_id: int, target: str, priority: str, notes: str) -> dict[str, Any] | None:
        target = target if target in ("DVD9", "DVD5") else "Any DVD"
        priority = priority if priority in ("High", "Low") else "Medium"
        with _lock, self.connect() as conn:
            conn.execute(
                "UPDATE movies SET wanted=?, wanted_priority=?, wanted_notes=? WHERE id=?",
                (target, priority, notes.strip(), movie_id),
            )
            conn.commit()
        return self.get_movie(movie_id)

    def remove_wish(self, movie_id: int) -> bool:
        """Stop looking for a movie. An entry without files disappears, an owned movie stays."""
        with _lock, self.connect() as conn:
            cur = conn.execute(
                "UPDATE movies SET wanted='', wanted_priority='', wanted_notes='' WHERE id=? AND wanted != ''", (movie_id,)
            )
            if cur.rowcount:
                self._delete_movie_if_empty(conn, movie_id)
            conn.commit()
            return cur.rowcount > 0

    # ---------- Downloads ----------
    def list_downloads(self, movie_id: int | None = None) -> list[dict[str, Any]]:
        """The releases sent to a download client, the latest first."""
        where, args = ("WHERE movie_id = ?", (movie_id,)) if movie_id is not None else ("", ())
        with self.connect() as conn:
            return [dict(r) for r in conn.execute(f"SELECT * FROM downloads {where} ORDER BY id DESC", args)]

    def add_download(self, movie_id: int, release: dict[str, Any], client_id: str) -> dict[str, Any]:
        values = (movie_id, *(release[k] for k in ("id", "title", "protocol", "indexer", "size_bytes")), client_id, utc_now())
        with _lock, self.connect() as conn:
            cur = conn.execute(
                "INSERT INTO downloads (movie_id, release_id, title, protocol, indexer, size_bytes, client_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                values,
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM downloads WHERE id = ?", (cur.lastrowid,)).fetchone())

    def update_download(self, download_id: int, status: str, progress: int, detail: str) -> None:
        with _lock, self.connect() as conn:
            conn.execute("UPDATE downloads SET status=?, progress=?, detail=? WHERE id=?", (status, progress, detail, download_id))
            conn.commit()

    def delete_download(self, download_id: int) -> bool:
        with _lock, self.connect() as conn:
            cur = conn.execute("DELETE FROM downloads WHERE id = ?", (download_id,))
            conn.commit()
            return cur.rowcount > 0

    # ---------- Library Folders ----------
    def list_folders(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [dict(r) for r in conn.execute("SELECT * FROM library_folders ORDER BY path ASC").fetchall()]

    def add_folder(self, path: str, label: str = "Mixed", recursive: bool = True) -> dict[str, Any]:
        now = utc_now()
        with _lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO library_folders (path, label, enabled, recursive, last_file_count, created_at)
                VALUES (?, ?, 1, ?, 0, ?)
                ON CONFLICT(path) DO UPDATE SET label=excluded.label, enabled=1, recursive=excluded.recursive
                """,
                (path, label, 1 if recursive else 0, now),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM library_folders WHERE path = ?", (path,)).fetchone())

    def update_folder(self, folder_id: int, enabled: bool | None = None, label: str | None = None, file_count: int | None = None) -> dict[str, Any] | None:
        with _lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM library_folders WHERE id = ?", (folder_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE library_folders SET enabled=?, label=?, last_file_count=? WHERE id=?",
                (
                    row["enabled"] if enabled is None else (1 if enabled else 0),
                    row["label"] if label is None else label,
                    row["last_file_count"] if file_count is None else file_count,
                    folder_id,
                ),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM library_folders WHERE id = ?", (folder_id,)).fetchone())

    def delete_folder(self, folder_id: int) -> bool:
        with _lock, self.connect() as conn:
            cur = conn.execute("DELETE FROM library_folders WHERE id = ?", (folder_id,))
            conn.commit()
            return cur.rowcount > 0

    # ---------- Scrapers ----------
    def list_scrapers(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM scrapers ORDER BY priority ASC, id ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["has_api_key"] = bool(d.get("api_key"))
                out.append(d)
            return out

    # ---------- Settings ----------
    def get_settings(self) -> dict[str, Any]:
        with self.connect() as conn:
            saved = {r["key"]: json.loads(r["value"]) for r in conn.execute("SELECT * FROM settings").fetchall()}
        return {**DEFAULT_SETTINGS, **saved}

    def apply_proxy(self) -> None:
        net.configure(self.get_settings()["proxy"])

    def set_setting(self, key: str, value: Any) -> None:
        with _lock, self.connect() as conn:
            conn.execute("INSERT OR REPLACE INTO settings (key, value) VALUES (?, ?)", (key, json.dumps(value)))
            conn.commit()

    def set_cover_order(self, order: list[Any]) -> None:
        """Save the preferred order of the cover sites. Sites that are missing from it go last."""
        order = list(dict.fromkeys([*(s for s in order if s in COVER_ORDER), *COVER_ORDER]))
        if order == self.get_settings()["cover_order"]:
            return
        self.set_setting("cover_order", order)
        with _lock, self.connect() as conn:  # a site that was less preferred may now have the better cover
            conn.execute("UPDATE movies SET improve_sources = ''")
            conn.commit()

    # ---------- Backups ----------
    def backup(self) -> str:
        """Copy the database to /config/backups and keep the latest copies."""
        self.backups_dir.mkdir(parents=True, exist_ok=True)
        name = f"stash_movies_{datetime.now().strftime('%Y%m%d-%H%M%S-%f')[:-3]}.db"
        partial = self.backups_dir / f"{name}.partial"
        src, dst = self.connect(), sqlite3.connect(str(partial))
        try:
            src.backup(dst)
        finally:
            dst.close()
            src.close()
        partial.replace(self.backups_dir / name)
        for old in self._expired_backups():
            (self.backups_dir / old).unlink(missing_ok=True)
        return name

    def _expired_backups(self) -> list[str]:
        """All but the latest backups and the last one of each day. Many can be made in one evening."""
        oldest = (datetime.now() - timedelta(days=KEEP_BACKUP_DAYS)).strftime("%Y%m%d")
        expired, days = [], set()
        for i, backup in enumerate(self.list_backups()):  # the latest first
            day = re.match(r"stash_movies_(\d{8})-", backup["name"])
            if not day:
                continue
            if i >= KEEP_BACKUPS and (day.group(1) in days or day.group(1) < oldest):
                expired.append(backup["name"])
            days.add(day.group(1))
        return expired

    def list_backups(self) -> list[dict[str, Any]]:
        if not self.backups_dir.is_dir():
            return []
        files = sorted(self.backups_dir.glob("stash_movies_*.db"), reverse=True)
        return [{"name": f.name, "size_bytes": f.stat().st_size, "created_at": f.stat().st_mtime} for f in files]

    def zip_backup(self, name: str, folder: Path) -> Path | None:
        """Write a backup as a zip file in the folder. Returns None if the backup does not exist."""
        if name not in {b["name"] for b in self.list_backups()}:
            return None
        target = folder / f"{Path(name).stem}.zip"
        with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.write(self.backups_dir / name, name)
        return target

    def delete_backups(self, names: list[str]) -> int:
        """Delete the given backups. Returns how many existed."""
        found = {b["name"] for b in self.list_backups()} & set(names)
        for name in found:
            (self.backups_dir / name).unlink(missing_ok=True)
        return len(found)

    def restore_backup(self, name: str) -> str:
        """Replace the database with a backup. Returns the name of a new backup of the replaced data."""
        if name not in {b["name"] for b in self.list_backups()}:
            raise ValueError("Backup not found")
        return self._restore_from(self.backups_dir / name)

    def _restore_from(self, path: Path) -> str:
        src = sqlite3.connect(str(path))
        try:
            try:
                healthy = src.execute("PRAGMA quick_check").fetchone()[0] == "ok"
                tables = {r[0] for r in src.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
            except sqlite3.DatabaseError:
                healthy, tables = False, set()
            if not healthy:
                raise ValueError("This backup is damaged and was not restored")
            if not {"movies", "media_files", "performers", "settings"} <= tables:
                raise ValueError("This is not a Stash-Movies backup")
            previous = self.backup()
            with _lock:
                dst = self.connect()
                try:
                    src.backup(dst)
                finally:
                    dst.close()
        finally:
            src.close()
        self._init_schema()
        self._restore_overwritten_performers()
        self._save_embedded_images()
        return previous

    # ---------- Full backups ----------
    def _backup_files(self) -> list[tuple[Path, str]]:
        """Images and installed scrapers as (file, name in the archive)."""
        folders = {"posters": self.posters_dir, "performers": self.performers_dir, "scrapers": self.scrapers_dir}
        return [
            (f, f"{name}/{f.relative_to(folder).as_posix()}")
            for name, folder in folders.items()
            for f in sorted(folder.rglob("*"))
            if f.is_file() and not f.is_symlink() and f.suffix != ".partial" and "__pycache__" not in f.parts
        ]

    def write_full_backup(self, out: Any) -> None:
        """Write the database, the images and the scrapers as one zip file. The output does not have to be seekable."""
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / f"stash_movies_{datetime.now().strftime('%Y%m%d-%H%M%S')}.db"
            src, dst = self.connect(), sqlite3.connect(str(copy))
            try:
                src.backup(dst)
            finally:
                dst.close()
                src.close()
            with zipfile.ZipFile(out, "w", strict_timestamps=False) as archive:
                archive.write(copy, copy.name, zipfile.ZIP_DEFLATED)
                for path, name in self._backup_files():
                    try:
                        archive.write(path, name)  # images are compressed already
                    except FileNotFoundError:
                        pass  # replaced in the meantime

    def _archive_target(self, name: str) -> Path | None:
        """Where a file of a full backup belongs, or None for anything that is not part of one."""
        parts = name.split("/")
        if "\\" in name or ":" in name or any(p in ("", ".", "..") for p in parts):
            return None
        if len(parts) == 2 and parts[0] in ("posters", "performers"):
            folder = self.posters_dir if parts[0] == "posters" else self.performers_dir
            return folder / parts[1] if Path(parts[1]).suffix.lower() in IMAGE_SUFFIXES else None
        return self.scrapers_dir.joinpath(*parts[1:]) if len(parts) > 1 and parts[0] == "scrapers" else None

    def restore_file(self, path: Path) -> dict[str, Any]:
        """Restore an uploaded backup: a zip file with or without images, or just the database."""
        if not zipfile.is_zipfile(path):
            return {"previous": self._restore_from(path), "files": 0}
        with zipfile.ZipFile(path) as archive, tempfile.TemporaryDirectory(dir=self.backups_dir) as folder:
            databases = [i for i in archive.infolist() if re.fullmatch(r"stash_movies_[\w-]+\.db", i.filename)]
            if len(databases) != 1:
                raise ValueError("This is not a Stash-Movies backup")
            files = [(i, target) for i in archive.infolist() if (target := self._archive_target(i.filename))]
            if sum(i.file_size for i in (databases[0], *(i for i, _ in files))) > shutil.disk_usage(self.config_dir).free:
                raise ValueError("There is not enough free space in /config")
            try:
                damaged = archive.testzip()
            except (zipfile.BadZipFile, zlib.error, EOFError, RuntimeError, NotImplementedError) as exc:
                raise ValueError("This backup is damaged and was not restored") from exc
            if damaged:
                raise ValueError("This backup is damaged and was not restored")
            previous = self._restore_from(Path(archive.extract(databases[0], folder)))
            for info, target in files:
                target.parent.mkdir(parents=True, exist_ok=True)
                partial = target.with_name(f"{target.name}.partial")
                with archive.open(info) as src, open(partial, "wb") as dst:
                    shutil.copyfileobj(src, dst)
                partial.replace(target)
        return {"previous": previous, "files": len(files)}

    # ---------- Automatic scraping ----------
    def movies_to_scrape(self, retry_before: str) -> list[int]:
        """Movies without metadata or cover. Failed searches are repeated only once they are older than retry_before."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id FROM movies
                WHERE organized = 0 AND match_status NOT IN ('review', 'dismissed') AND (
                    (COALESCE(scraper_source, '') = '' AND COALESCE(scraped_at, '') < ?)
                    OR (COALESCE(poster_url, '') = '' AND COALESCE(poster_path, '') = '' AND COALESCE(cover_searched_at, '') < ?)
                )
                ORDER BY id DESC
                """,
                (retry_before, retry_before),
            ).fetchall()
            return [r["id"] for r in rows]

    def movies_to_identify(self, folders: list[str]) -> list[int]:
        """Movies with files in the given folders, or in all of them. Organized movies are left out."""
        inside = " OR ".join("substr(f.path, 1, ?) = ?" for _ in folders) or "1"
        prefixes = [f"{folder.rstrip('/')}/" for folder in folders]
        with self.connect() as conn:
            rows = conn.execute(
                f"""
                SELECT id FROM movies WHERE organized = 0
                AND EXISTS (SELECT 1 FROM media_files f WHERE f.movie_id = movies.id AND ({inside}))
                ORDER BY sort_title
                """,
                [value for prefix in prefixes for value in (len(prefix), prefix)],
            ).fetchall()
            return [r["id"] for r in rows]

    def set_match(self, movie_id: int, **values: Any) -> None:
        allowed = {
            "match_status", "match_note", "candidates_json", "cover_candidates_json", "scraped_at", "cover_searched_at",
            "back_url", "back_path", "back_checked_url", "improve_sources",
        }
        columns = [k for k in values if k in allowed]
        with _lock, self.connect() as conn:
            conn.execute(
                f"UPDATE movies SET {', '.join(f'{c}=?' for c in columns)} WHERE id=?",
                [values[c] for c in columns] + [movie_id],
            )
            conn.commit()

    def get_candidates(self, movie_id: int) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        with self.connect() as conn:
            row = conn.execute("SELECT candidates_json, cover_candidates_json FROM movies WHERE id=?", (movie_id,)).fetchone()
        return (json.loads(row[0] or "[]"), json.loads(row[1] or "[]")) if row else ([], [])

    def list_review(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM movies WHERE {IN_REVIEW} ORDER BY lower(title)"
            ).fetchall()
            out = []
            for r in rows:
                movie = self._hydrate_movie(conn, r)
                movie["candidates"] = json.loads(r["candidates_json"] or "[]")
                movie["cover_candidates"] = json.loads(r["cover_candidates_json"] or "[]")
                if movie["candidates"] or movie["cover_candidates"]:
                    movie["reason"] = "choice"
                else:
                    movie["reason"] = "not_found" if not movie["scraper_source"] else "no_cover"
                out.append(movie)
        out.sort(key=lambda m: _natural_key(m["title"]))
        return out

    def _measure_cover(self, conn: sqlite3.Connection, movie_id: int, poster_path: str) -> None:
        try:
            info = image_info((self.posters_dir / poster_path).read_bytes()) if poster_path else None
        except OSError:
            info = None
        if info:
            conn.execute("UPDATE movies SET poster_width=?, poster_height=? WHERE id=?", (info[1], info[2], movie_id))

    def measure_covers(self) -> None:
        """Read the size of covers saved by earlier versions."""
        with self.connect() as conn:
            rows = conn.execute("SELECT id, poster_path FROM movies WHERE poster_path != '' AND poster_width = 0").fetchall()
        for r in rows:
            with _lock, self.connect() as conn:
                self._measure_cover(conn, r["id"], r["poster_path"])
                conn.commit()

    def _cover_columns(self, movie_id: int) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT poster_url, poster_path, back_path FROM movies WHERE id=?", (movie_id,)).fetchone()
        return dict(row) if row else {"poster_url": "", "poster_path": "", "back_path": ""}

    def cover_url(self, movie_id: int) -> str:
        """The address the cover came from."""
        return self._cover_columns(movie_id)["poster_url"] or ""

    def cover_file(self, movie_id: int) -> bytes | None:
        name = self._cover_columns(movie_id)["poster_path"]
        try:
            return (self.posters_dir / name).read_bytes() if name else None
        except OSError:
            return None

    def set_back_cover(self, movie_id: int, url: str, path: str) -> None:
        """Save the back cover the user chose, or none. Automatic runs leave it alone."""
        self.set_match(movie_id, back_url=url, back_path=path, back_checked_url=MANUAL_BACK)

    def has_manual_back(self, movie_id: int) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT back_checked_url FROM movies WHERE id = ?", (movie_id,)).fetchone()
        return bool(row) and row[0] == MANUAL_BACK

    def back_file_name(self, movie_id: int) -> str:
        return self._cover_columns(movie_id)["back_path"] or ""

    def movies_without_back(self) -> list[dict[str, Any]]:
        """Movies whose cover comes from a known address, and whose back cover was not looked for yet."""
        with self.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, title, poster_url FROM movies
                    WHERE COALESCE(back_path, '') = '' AND poster_url LIKE 'http%' AND back_checked_url NOT IN (poster_url, 'manual')
                    ORDER BY id DESC
                    """
                ).fetchall()
            ]

    def covers_to_improve(self) -> list[dict[str, Any]]:
        """What is known about the cover of every movie that has one and is not waiting for a choice."""
        with self.connect() as conn:
            rows = conn.execute(
                """
                SELECT id, title, organized, poster_url, poster_width, improve_sources,
                    CASE WHEN back_checked_url = 'manual' THEN 'manual' ELSE COALESCE(back_path, '') END AS back_path
                FROM movies WHERE poster_path != '' AND match_status != 'review' ORDER BY id DESC
                """
            ).fetchall()
        return [dict(r) for r in rows]

    def unify_series_titles(self) -> int:
        """Write the volumes of a series in one way, with or without a # before the number.

        Movies that were found on a site decide, and are never renamed. Without any, the # is used if one volume has it.
        """
        groups: dict[tuple[str, ...], list[tuple[sqlite3.Row, re.Match[str]]]] = {}
        renamed = 0
        with _lock, self.connect() as conn:
            for r in conn.execute("SELECT id, title, scraper_source FROM movies").fetchall():
                m = re.fullmatch(r"(.*[^\s#\d.:-])\s+(#?)(\d{1,3})", r["title"])
                if m:
                    groups.setdefault(parse_title(r["title"]).words, []).append((r, m))
            for rows in groups.values():
                found = [m for r, m in rows if r["scraper_source"]]
                use_hash = _uses_hash(found) if found else any(m.group(2) for _, m in rows)
                for r, m in rows:
                    if r["scraper_source"] or bool(m.group(2)) == use_hash:
                        continue
                    title = f"{m.group(1)} {'#' if use_hash else ''}{int(m.group(3))}"
                    try:
                        conn.execute("UPDATE movies SET title=?, sort_title=? WHERE id=?", (title, title.lower(), r["id"]))
                        renamed += 1
                    except sqlite3.IntegrityError:
                        pass  # both spellings exist for this year
            conn.commit()
        return renamed

    def remote_covers(self) -> list[dict[str, Any]]:
        """Covers that are only linked, or that are saved in the small size although a larger one may exist."""
        with self.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, title, poster_url, poster_path FROM movies
                    WHERE poster_url LIKE 'http%' AND (
                        COALESCE(poster_path, '') = '' OR poster_url LIKE '%/ivd_med_front_image/%'
                    )
                    """
                ).fetchall()
            ]

    def cache_performer_photos(self, limit: int = 0) -> int:
        """Save performer photos that are only linked."""
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT id, image_url FROM performers WHERE image_url LIKE 'http%' AND COALESCE(image_path, '') = ''"
            ).fetchall()
        saved = 0
        for r in rows[: limit or None]:
            fname = _cache_performer_image(self.performers_dir, r["image_url"])
            if fname:
                with _lock, self.connect() as conn:
                    conn.execute("UPDATE performers SET image_path=? WHERE id=? AND image_url=?", (fname, r["id"], r["image_url"]))
                    conn.commit()
                saved += 1
        return saved

    def performer_record(self, perf_id: int) -> dict[str, Any] | None:
        """The stored values of a performer, with the IAFD pages by key in `pages`."""
        with self.connect() as conn:
            r = conn.execute("SELECT * FROM performers WHERE id = ?", (perf_id,)).fetchone()
            return {**dict(r), "pages": _person_pages(r)} if r else None

    def separate_performers(
        self, perf_id: int, people: dict[tuple[str, str], dict[str, Any]], casts: dict[int, list[dict[str, Any]]]
    ) -> None:
        """Give each person in people a performer of their own.

        people has the details by page key. The first one keeps the entry perf_id, with its description and tags.
        casts has, for each movie, the cast members that were all linked to perf_id.
        """
        now = utc_now()
        images = {key: _cache_performer_image(self.performers_dir, p.get("image_url") or "") for key, p in people.items()}
        columns = ("name", "born", "country", "height", "gender", "aliases", "image_url", "image_path", "urls_json", "scraper_source", "scraper_id", "updated_at")
        with _lock, self.connect() as conn:
            owners = {key: r["id"] for r in conn.execute("SELECT * FROM performers WHERE id != ?", (perf_id,)) for key in _person_pages(r)}
            ids: dict[tuple[str, str], int] = {}
            for i, (key, p) in enumerate(people.items()):
                values = [
                    *(str(p.get(c) or "") for c in columns[:7]), images[key],
                    json.dumps([{"label": "IAFD", "url": p["scraper_id"]}]), "IAFD", p["scraper_id"], now,
                ]
                if i == 0:
                    conn.execute(f"UPDATE performers SET {', '.join(f'{c}=?' for c in columns)} WHERE id=?", [*values, perf_id])
                    ids[key] = perf_id
                elif key in owners:
                    ids[key] = owners[key]
                else:
                    cur = conn.execute(
                        f"INSERT INTO performers ({', '.join(columns)}, created_at) VALUES ({', '.join('?' * (len(columns) + 1))})", [*values, now]
                    )
                    ids[key] = cur.lastrowid
            for movie_id, members in casts.items():
                old = conn.execute(
                    "SELECT * FROM movie_performers WHERE movie_id = ? AND performer_id = ?", (movie_id, perf_id)
                ).fetchone()
                if not old:
                    continue
                conn.execute("DELETE FROM movie_performers WHERE movie_id = ? AND performer_id = ?", (movie_id, perf_id))
                for member in members:
                    conn.execute(
                        "INSERT OR IGNORE INTO movie_performers (movie_id, performer_id, role, billing_order, tags_json) VALUES (?, ?, ?, ?, ?)",
                        (movie_id, ids[member["key"]], old["role"], old["billing_order"], json.dumps(normalize_tags(member.get("tags") or []))),
                    )
            conn.commit()

    def performers_to_scrape(self, retry_before: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            return [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT * FROM performers p
                    WHERE COALESCE(scraped_at, '') < ? AND (born = '' OR image_url = '')
                      AND EXISTS (SELECT 1 FROM movie_performers mp WHERE mp.performer_id = p.id)
                    ORDER BY id
                    """,
                    (retry_before,),
                ).fetchall()
            ]

    def mark_performer_scraped(self, perf_id: int) -> None:
        with _lock, self.connect() as conn:
            conn.execute("UPDATE performers SET scraped_at=? WHERE id=?", (utc_now(), perf_id))
            conn.commit()

    def known_performer_urls(self) -> list[str]:
        """Pages of performers whose birth date and photo are already known."""
        urls: set[str] = set()
        with self.connect() as conn:
            for r in conn.execute("SELECT scraper_id, urls_json FROM performers WHERE born != '' AND image_url != ''").fetchall():
                urls.add(r["scraper_id"] or "")
                urls.update(u.get("url", "") for u in json.loads(r["urls_json"] or "[]"))
        return sorted(u for u in urls if u.startswith("http"))

    def merge_synonym_tags(self) -> int:
        with self.connect() as conn:
            aliases = self.label_aliases(conn, "tag")
        present = self.known_tags()
        return sum(self.merge_tags(old, aliases.get(new.lower(), new)) for old, new in TAG_SYNONYMS.items() if old in present)

    def delete_unused_performers(self) -> int:
        with self.connect() as conn:
            ids = [
                r["id"]
                for r in conn.execute(
                    "SELECT id FROM performers WHERE id NOT IN (SELECT performer_id FROM movie_performers)"
                ).fetchall()
            ]
        return sum(self.delete_performer(i) for i in ids)

    def summary(self) -> dict[str, Any]:
        """Counts for the filters and badges."""
        with self.connect() as conn:
            count = lambda sql: conn.execute(f"SELECT COUNT(*) FROM {sql}").fetchone()[0]
            sample = conn.execute("SELECT title FROM movies ORDER BY id LIMIT 1").fetchone()
            return {
                "movies": count(f"movies WHERE {HAS_FILES}"),
                "wishlist": count("movies WHERE wanted != ''"),
                "review": count(f"movies WHERE {IN_REVIEW}"),
                "unused_performers": count("performers WHERE id NOT IN (SELECT performer_id FROM movie_performers)"),
                "formats": [r[0] for r in conn.execute("SELECT DISTINCT disc_type FROM media_files").fetchall()],
                "extensions": sorted({r[0].upper() for r in conn.execute("SELECT DISTINCT ext FROM media_files").fetchall()}),
                "sample_title": sample["title"] if sample else "",
            }

    # ---------- Collections ----------
    @staticmethod
    def _collections(conn: sqlite3.Connection, words: tuple[str, ...] | None = None) -> dict[str, dict[str, Any]]:
        """Numbered series by key, with the movies owned or wanted. Two series with the same name are separate.

        words limits them to one title.
        """
        titles: dict[tuple[str, ...], list[sqlite3.Row]] = {}
        rows = conn.execute("SELECT id, title, year, studio, wanted, poster_path, poster_url FROM movies ORDER BY id").fetchall()
        for r in rows:
            parsed = parse_title(r["title"])
            if (words is None or parsed.words == words) and (parsed.number or 0) <= 999:
                titles.setdefault(parsed.words, []).append(r)
        out = {}
        for title_words, movies in titles.items():
            numbered = [r for r in movies if parse_title(r["title"]).number is not None]
            if not numbered or len(movies) < 2:
                continue
            studios: dict[str, list[sqlite3.Row]] = {}
            for r in movies:
                studios.setdefault(studio_key(r["studio"] or ""), []).append(r)
            unknown = studios.pop("", [])
            volumes = lambda members: [(parse_title(r["title"]).number or 1, r["year"]) for r in members]
            series: list[tuple[str, list[sqlite3.Row]]] = []  # (key of the main studio, movies)
            for key, members in sorted(studios.items(), key=lambda s: -len(s[1])):
                known = next((s for _, s in series if one_series(volumes(s), volumes(members))), None)
                if known is None:
                    series.append((key, list(members)))
                else:
                    known.extend(members)
            name = series_name(numbered[0]["title"])
            title_key = " ".join(title_words)
            if len(series) <= 1:
                studio = series[0][1][0]["studio"] if series else ""
                out[title_key] = {"key": title_key, "name": name, "label": name, "studio": studio, "movies": movies}
                continue
            for key, members in series:
                studio = members[0]["studio"]
                out[f"{title_key}|{key}"] = {
                    "key": f"{title_key}|{key}", "name": name, "label": f"{name} ({studio})", "studio": studio, "movies": members,
                }  # fmt: skip
            if unknown:  # without a studio it could belong to any of them
                out[title_key] = {"key": title_key, "name": name, "label": name, "studio": "", "movies": unknown}
        return out

    def _collection_of(self, conn: sqlite3.Connection, movie: sqlite3.Row) -> dict[str, Any] | None:
        """The series of a movie, to link to it."""
        for c in self._collections(conn, parse_title(movie["title"]).words).values():
            if any(r["id"] == movie["id"] for r in c["movies"]):
                return {"key": c["key"], "label": c["label"], "count": len(c["movies"])}
        return None

    def list_series(self) -> list[dict[str, Any]]:
        """Numbered series, with the volumes that are missing up to the highest one owned."""
        with self.connect() as conn:
            collections = self._collections(conn)
            with_files = {r[0] for r in conn.execute("SELECT DISTINCT movie_id FROM media_files")}
        out = []
        for c in collections.values():
            owned: dict[int, dict[str, Any]] = {}
            wanted = set()
            for r in c["movies"]:
                number = parse_title(r["title"]).number
                if number is None:
                    continue
                if r["wanted"]:
                    wanted.add(number)
                if r["id"] in with_files:
                    owned.setdefault(number, {
                        "id": r["id"], "title": r["title"], "year": r["year"],
                        "poster_url": self._asset_url("posters", r["poster_path"], r["poster_url"]),
                    })
            if len(owned) < 2:
                continue
            missing = [n for n in range(1, max(owned)) if n not in owned]
            numbers = [m for v in owned.values() if (m := re.search(r"(\s)(#?)\d+$", v["title"]))]
            out.append(
                {
                    "key": c["key"],
                    "name": c["name"],
                    "studio": c["studio"],
                    "studios": sorted({r["studio"] for r in c["movies"] if r["studio"]}),
                    "owned": [{"number": n, **owned[n]} for n in sorted(owned)],
                    "prefix": "#" if _uses_hash(numbers) else "",  # how the missing titles are written
                    "missing": missing,
                    "wanted": [n for n in missing if n in wanted],
                }
            )
        out.sort(key=lambda g: (_natural_key(g["name"]), g["studio"].lower()))
        return out

    def known_studio(self, name: str) -> str:
        """The studio as it is written in the library, or an empty text."""
        with self.connect() as conn:
            name = self.label_aliases(conn, "studio").get(name.strip().lower(), name)
            row = conn.execute("SELECT studio FROM movies WHERE lower(studio) = lower(?) LIMIT 1", (name,)).fetchone()
        return row["studio"] if row else ""

    def get_scraper(self, scraper_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM scrapers WHERE id = ?", (scraper_id,)).fetchone()
            return dict(row) if row else None

    def add_scraper(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        with _lock, self.connect() as conn:
            max_p = conn.execute("SELECT COALESCE(MAX(priority), 0) FROM scrapers").fetchone()[0]
            cur = conn.execute(
                """
                INSERT INTO scrapers (name, type, source, api_key, enabled, priority, detail, builtin, created_at)
                VALUES (?, ?, ?, ?, 1, ?, ?, 0, ?)
                """,
                (
                    data["name"].strip(),
                    data.get("type", "YAML"),
                    data["source"].strip(),
                    data.get("api_key", "").strip(),
                    max_p + 1,
                    data.get("detail", f"Custom {data.get('type', 'YAML')} scraper"),
                    now,
                ),
            )
            sid = cur.lastrowid
            conn.commit()
            return dict(conn.execute("SELECT * FROM scrapers WHERE id = ?", (sid,)).fetchone())

    def update_scraper(self, scraper_id: int, data: dict[str, Any]) -> dict[str, Any] | None:
        with _lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM scrapers WHERE id = ?", (scraper_id,)).fetchone()
            if not row:
                return None
            enabled = row["enabled"] if "enabled" not in data else (1 if data["enabled"] else 0)
            api_key = row["api_key"] if "api_key" not in data else str(data["api_key"]).strip()
            source = row["source"] if "source" not in data else str(data["source"]).strip()
            scope = row["scope"] if "scope" not in data else str(data["scope"]).strip().lower()
            if row["scope"] == "links":
                scope = "links"
            elif scope not in ("both", "movies", "performers"):
                scope = "both"
            conn.execute(
                "UPDATE scrapers SET enabled=?, api_key=?, source=?, scope=? WHERE id=?",
                (enabled, api_key, source, scope, scraper_id),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM scrapers WHERE id = ?", (scraper_id,)).fetchone())

    def bulk_set_organized(self, movie_ids: list[int], organized: bool) -> int:
        if not movie_ids:
            return 0
        now = utc_now()
        placeholders = ",".join("?" for _ in movie_ids)
        with _lock, self.connect() as conn:
            cur = conn.execute(
                f"UPDATE movies SET organized=?, updated_at=? WHERE id IN ({placeholders})",
                [1 if organized else 0, now, *[int(i) for i in movie_ids]],
            )
            conn.commit()
            return cur.rowcount

    def bulk_edit_tags(self, movie_ids: list[int], add: list[Any], remove: list[Any]) -> int:
        """Add and remove tags on several movies. Returns how many changed."""
        known = self.known_tags()
        add = [known.get(t.lower(), t) for t in normalize_tags(add)]
        unwanted = {t.lower() for t in normalize_tags(remove)}
        changed = 0
        with _lock, self.connect() as conn:
            for movie_id in dict.fromkeys(movie_ids):
                row = conn.execute("SELECT tags_json FROM movies WHERE id = ?", (movie_id,)).fetchone()
                if not row:
                    continue
                before = json.loads(row["tags_json"] or "[]")
                after = json.loads(self._tags(conn, [*(t for t in before if t.lower() not in unwanted), *add]))
                if after != before:
                    conn.execute("UPDATE movies SET tags_json=?, updated_at=? WHERE id=?", (json.dumps(after), utc_now(), movie_id))
                    changed += 1
            conn.commit()
        return changed

    def delete_scraper(self, scraper_id: int) -> bool:
        with _lock, self.connect() as conn:
            cur = conn.execute("DELETE FROM scrapers WHERE id = ? AND builtin = 0", (scraper_id,))
            conn.commit()
            return cur.rowcount > 0

    def clear_database(self, include_config: bool = False) -> dict[str, int]:
        """Delete all library rows and cached poster/performer files."""
        removed_files = 0
        for folder in (self.posters_dir, self.performers_dir, self.previews_dir):
            if folder.exists():
                for item in folder.iterdir():
                    if item.is_file():
                        try:
                            item.unlink()
                            removed_files += 1
                        except OSError:
                            pass

        with _lock, self.connect() as conn:
            movies_n = conn.execute("SELECT COUNT(*) FROM movies").fetchone()[0]
            files_n = conn.execute("SELECT COUNT(*) FROM media_files").fetchone()[0]
            perfs_n = conn.execute("SELECT COUNT(*) FROM performers").fetchone()[0]
            wl_n = conn.execute("SELECT COUNT(*) FROM movies WHERE wanted != ''").fetchone()[0]

            conn.execute("DELETE FROM movie_performers")
            conn.execute("DELETE FROM media_files")
            conn.execute("DELETE FROM movies")
            conn.execute("DELETE FROM performers")
            conn.execute("DELETE FROM labels")

            if include_config:
                conn.execute("DELETE FROM library_folders")
                conn.execute("DELETE FROM scrapers WHERE builtin = 0")

            conn.commit()

        return {
            "movies_removed": movies_n,
            "media_files_removed": files_n,
            "performers_removed": perfs_n,
            "wishlist_removed": wl_n,
            "cached_files_removed": removed_files,
        }

    def remove_mds_files(self) -> int:
        with _lock, self.connect() as conn:
            cur = conn.execute("DELETE FROM media_files WHERE lower(ext) = 'mds' OR lower(path) LIKE '%.mds'")
            conn.commit()
            return cur.rowcount

    # ---------- GitHub Scraper Repositories ----------
    def list_scraper_repos(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM scraper_repos ORDER BY id ASC").fetchall()
            out = []
            for r in rows:
                d = dict(r)
                d["update_available"] = bool(d["remote_commit"] and d["local_commit"] and d["remote_commit"] != d["local_commit"])
                out.append(d)
            return out

    def get_scraper_repo(self, repo_id: int) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM scraper_repos WHERE id = ?", (repo_id,)).fetchone()
            return dict(row) if row else None

    def add_scraper_repo(self, data: dict[str, Any]) -> dict[str, Any]:
        now = utc_now()
        with _lock, self.connect() as conn:
            conn.execute(
                """
                INSERT INTO scraper_repos (name, url, owner, repo, branch, subpath, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(url) DO UPDATE SET name=excluded.name, branch=excluded.branch, subpath=excluded.subpath
                """,
                (data["name"], data["url"], data["owner"], data["repo"], data["branch"], data["subpath"], now),
            )
            conn.commit()
            return dict(conn.execute("SELECT * FROM scraper_repos WHERE url = ?", (data["url"],)).fetchone())

    def update_scraper_repo(self, repo_id: int, local_commit: str | None = None, remote_commit: str | None = None) -> dict[str, Any] | None:
        now = utc_now()
        with _lock, self.connect() as conn:
            row = conn.execute("SELECT * FROM scraper_repos WHERE id = ?", (repo_id,)).fetchone()
            if not row:
                return None
            conn.execute(
                "UPDATE scraper_repos SET local_commit=?, remote_commit=?, last_checked=? WHERE id=?",
                (
                    row["local_commit"] if local_commit is None else local_commit,
                    row["remote_commit"] if remote_commit is None else remote_commit,
                    now,
                    repo_id,
                ),
            )
            conn.commit()
            d = dict(conn.execute("SELECT * FROM scraper_repos WHERE id = ?", (repo_id,)).fetchone())
            d["update_available"] = bool(d["remote_commit"] and d["local_commit"] and d["remote_commit"] != d["local_commit"])
            return d

    def delete_scraper_repo(self, repo_id: int) -> bool:
        with _lock, self.connect() as conn:
            cur = conn.execute("DELETE FROM scraper_repos WHERE id = ?", (repo_id,))
            conn.commit()
            return cur.rowcount > 0
