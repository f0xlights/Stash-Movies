"""Studios and tags as things with a page, like in Stash. Movies hold only their names.

The labels table has what the user adds to a name: other names, a link, a description and an image.
"""

from __future__ import annotations

import hashlib
import json
import sqlite3
from typing import Any

from .db import Database, _lock, utc_now
from .image_search import fetch_image, read_data_image

KINDS = ("studio", "tag")
CARD_COVERS = 3


class LabelError(ValueError):
    """The change is not possible, with the reason for the user."""


def _names(conn: sqlite3.Connection, kind: str) -> dict[str, dict[str, Any]]:
    """Every studio or tag by its lowercase name, with its movies as (id, title, owned, cover)."""
    owned = {r[0] for r in conn.execute("SELECT DISTINCT movie_id FROM media_files")}
    found: dict[str, dict[str, Any]] = {}
    for r in conn.execute("SELECT id, title, studio, tags_json, poster_path, poster_url FROM movies ORDER BY id DESC"):
        names = [r["studio"]] if kind == "studio" else json.loads(r["tags_json"] or "[]")
        for name in names:
            if name and name.strip():
                entry = found.setdefault(name.strip().lower(), {"name": name.strip(), "movies": []})
                entry["movies"].append((r["id"], r["title"], r["id"] in owned, Database._asset_url("posters", r["poster_path"], r["poster_url"])))
    return found


def _row(conn: sqlite3.Connection, kind: str, name: str) -> dict[str, Any]:
    row = conn.execute("SELECT * FROM labels WHERE kind = ? AND name = ?", (kind, name)).fetchone()
    return dict(row) if row else {"url": "", "details": "", "aliases_json": "[]", "image_path": ""}


def _card(entry: dict[str, Any], row: dict[str, Any]) -> dict[str, Any]:
    owned = [m for m in entry["movies"] if m[2]]
    covers = [m[3] for m in [*owned, *(m for m in entry["movies"] if not m[2])] if m[3]]
    return {
        "name": entry["name"],
        "count": len(owned),
        "wishlist": len(entry["movies"]) - len(owned),
        "image_url": Database._asset_url("posters", row["image_path"], ""),
        "covers": covers,
    }


def list_labels(db: Database, kind: str, search: str = "") -> list[dict[str, Any]]:
    """All studios or tags, the ones with most movies first. The search also looks at their other names."""
    q = search.strip().lower()
    with db.connect() as conn:
        found = _names(conn, kind)
        rows = {r["name"].lower(): dict(r) for r in conn.execute("SELECT * FROM labels WHERE kind = ?", (kind,))}
    empty = {"aliases_json": "[]", "image_path": ""}
    out = [
        _card(entry, rows.get(key, empty))
        for key, entry in found.items()
        if not q or q in key or q in rows.get(key, empty)["aliases_json"].lower()
    ]
    out.sort(key=lambda c: (-c["count"], -c["wishlist"], c["name"].lower()))
    shown: set[str] = set()
    for card in out:  # the latest movies have many tags in common: show other covers where there are any
        card["covers"] = sorted(card["covers"], key=shown.__contains__)[:CARD_COVERS]
        shown.update(card["covers"])
    return out


def get_label(db: Database, kind: str, name: str) -> dict[str, Any] | None:
    """One studio or tag, also by one of its other names."""
    with db.connect() as conn:
        name = db.label_aliases(conn, kind).get(name.strip().lower(), name.strip())
        entry = _names(conn, kind).get(name.lower())
        if not entry:
            return None
        row = _row(conn, kind, name)
    card = _card(entry, row)
    return {**card, "covers": card["covers"][:CARD_COVERS], "kind": kind, "url": row["url"], "details": row["details"], "aliases": json.loads(row["aliases_json"])}


def _rename(conn: sqlite3.Connection, db: Database, kind: str, source: str, target: str) -> int:
    if kind == "tag":
        return db.replace_tag(conn, source, target)
    return conn.execute("UPDATE movies SET studio = ?, updated_at = ? WHERE lower(trim(studio)) = lower(?)", (target, utc_now(), source)).rowcount


def _save(conn: sqlite3.Connection, kind: str, name: str, row: dict[str, Any]) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO labels (kind, name, url, details, aliases_json, image_path, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (kind, name, row["url"], row["details"], row["aliases_json"], row["image_path"], utc_now()),
    )


def _clean_names(names: list[Any], *not_these: str) -> list[str]:
    """Other names without repeats and without the name itself."""
    skip = {n.lower() for n in not_these}
    out = {str(n).strip().lower(): str(n).strip() for n in names}
    return [n for key, n in out.items() if key and key not in skip]


def _save_image(db: Database, kind: str, name: str, url: str) -> str:
    """Download a picture, or read one pasted as text. Returns its file name."""
    data, ext, _, _ = read_data_image(url) or fetch_image(url)
    file_name = f"label_{hashlib.sha1(f'{kind}|{name}|{url}'.encode()).hexdigest()[:10]}{ext}"
    (db.posters_dir / file_name).write_bytes(data)
    return file_name


def update_label(db: Database, kind: str, name: str, data: dict[str, Any]) -> dict[str, Any] | None:
    """Change the name, on all its movies, and the details. The old name becomes another name, so scrapes keep the new one."""
    current = get_label(db, kind, name)
    if not current:
        return None
    old, new = current["name"], str(data.get("name", current["name"])).strip()
    if not new:
        raise LabelError("The name is required")
    url = str(data.get("url", current["url"]) or "").strip()
    if url and not url.lower().startswith(("http://", "https://")):
        raise LabelError("The link must start with http:// or https://")
    aliases = _clean_names([*(data["aliases"] if isinstance(data.get("aliases"), list) else current["aliases"]), *([old] if new != old else [])], new)
    image = data.get("image_url")
    image_path = None
    if image is not None and image != current["image_url"]:
        image_path = _save_image(db, kind, new, str(image).strip()) if str(image).strip() else ""
    with _lock, db.connect() as conn:
        used = _names(conn, kind)
        if new.lower() != old.lower() and new.lower() in used:
            raise LabelError(f'"{used[new.lower()]["name"]}" exists already. Use Merge to join them')
        taken = next((a for a in aliases if a.lower() in used and a.lower() != old.lower()), None)
        if taken:
            raise LabelError(f'"{taken}" has its own movies. Use Merge to join them')
        others = {a: n for a, n in db.label_aliases(conn, kind).items() if n.lower() != old.lower()}
        clash = next((a for a in [new, *aliases] if a.lower() in others), None)
        if clash:
            raise LabelError(f'"{clash}" is another name of "{others[clash.lower()]}"')
        row = _row(conn, kind, old)
        conn.execute("DELETE FROM labels WHERE kind = ? AND name = ?", (kind, old))
        if new != old:
            _rename(conn, db, kind, old, new)
        _save(conn, kind, new, {
            "url": url, "details": str(data.get("details", current["details"]) or "").strip(), "aliases_json": json.dumps(aliases),
            "image_path": row["image_path"] if image_path is None else image_path,
        })  # fmt: skip
        conn.commit()
    return get_label(db, kind, new)


def merge_labels(db: Database, kind: str, source: str, target: str) -> dict[str, Any] | None:
    """Move the movies of one studio or tag to another. Later scrapes that find the old name use the new one."""
    a, b = get_label(db, kind, source), get_label(db, kind, target)
    if not a or not b:
        return None
    if a["name"].lower() == b["name"].lower():
        raise LabelError("Choose two different ones")
    with _lock, db.connect() as conn:
        old, new = _row(conn, kind, a["name"]), _row(conn, kind, b["name"])
        conn.execute("DELETE FROM labels WHERE kind = ? AND name = ?", (kind, a["name"]))
        _rename(conn, db, kind, a["name"], b["name"])
        merged = {k: new[k] or old[k] for k in ("url", "details", "image_path")}
        merged["aliases_json"] = json.dumps(_clean_names([*b["aliases"], a["name"], *a["aliases"]], b["name"]))
        _save(conn, kind, b["name"], merged)
        conn.commit()
    return get_label(db, kind, b["name"])


def delete_tag(db: Database, name: str) -> int:
    """Remove a tag from all movies and casts."""
    with _lock, db.connect() as conn:
        updated = db.replace_tag(conn, name, "")
        conn.execute("DELETE FROM labels WHERE kind = 'tag' AND name = ?", (name.strip(),))
        conn.commit()
    return updated


def performers_of(db: Database, kind: str, name: str) -> dict[int, int]:
    """The performers in the movies of a studio, or with a tag in a cast, and in how many movies."""
    with db.connect() as conn:
        if kind == "studio":
            rows = conn.execute(
                "SELECT mp.performer_id, COUNT(*) FROM movie_performers mp JOIN movies m ON m.id = mp.movie_id "
                "WHERE lower(trim(m.studio)) = lower(?) GROUP BY mp.performer_id",
                (name,),
            )
            return {r[0]: r[1] for r in rows}
        counts: dict[int, int] = {}
        for r in conn.execute("SELECT performer_id, tags_json FROM movie_performers WHERE COALESCE(tags_json, '') NOT IN ('', '[]')"):
            if name.lower() in (t.lower() for t in json.loads(r["tags_json"])):
                counts[r["performer_id"]] = counts.get(r["performer_id"], 0) + 1
        return counts
