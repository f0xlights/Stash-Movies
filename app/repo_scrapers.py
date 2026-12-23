"""GitHub scraper repository browser, installer, and updater (no git CLI required)."""

from __future__ import annotations

import json
import re
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

from . import USER_AGENT
from .db import Database
from .logger import log


def parse_github_repo_url(url: str) -> dict[str, str]:
    """Parse https://github.com/<owner>/<repo>/tree/<branch>/<subpath> or plain repo URL."""
    url = url.strip().rstrip("/")
    m = re.match(r"^https?://github\.com/([^/]+)/([^/]+?)(?:\.git)?(?:/tree/([^/]+)(?:/(.*))?)?$", url)
    if not m:
        raise ValueError("Invalid GitHub repository URL. Example: https://github.com/stashapp/CommunityScrapers/tree/master/scrapers")
    owner, repo, branch, subpath = m.group(1), m.group(2), m.group(3) or "main", (m.group(4) or "").strip("/")
    return {
        "owner": owner,
        "repo": repo,
        "branch": branch,
        "subpath": subpath,
        "url": url,
        "name": f"{owner}/{repo}" + (f"/{subpath}" if subpath else ""),
    }


def _gh_get_json(url: str, timeout: int = 15) -> Any:
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "application/vnd.github+json",
        },
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")[:300]
        raise RuntimeError(f"GitHub API HTTP {exc.code}: {body}") from exc


def _download_text(url: str, timeout: int = 20) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", errors="replace")


def check_repo_updates(db: Database, repo_id: int) -> dict[str, Any]:
    r = db.get_scraper_repo(repo_id)
    if not r:
        raise ValueError("Repository not found")
    path_q = f"&path={urllib.parse.quote(r['subpath'])}" if r["subpath"] else ""
    url = f"https://api.github.com/repos/{r['owner']}/{r['repo']}/commits?sha={urllib.parse.quote(r['branch'])}{path_q}&per_page=1"
    commits = _gh_get_json(url)
    latest_sha = commits[0]["sha"][:10] if isinstance(commits, list) and commits else ""
    local_sha = r["local_commit"] or ""
    updated = db.update_scraper_repo(repo_id, local_commit=local_sha, remote_commit=latest_sha)
    log("INFO", "repo", f"Checked {r['name']}: remote={latest_sha or '?'} local={local_sha or 'none'}")
    return updated or {}


def list_repo_scrapers(db: Database, repo_id: int, search: str = "") -> list[dict[str, Any]]:
    r = db.get_scraper_repo(repo_id)
    if not r:
        raise ValueError("Repository not found")
    sub = f"/{urllib.parse.quote(r['subpath'])}" if r["subpath"] else ""
    url = f"https://api.github.com/repos/{r['owner']}/{r['repo']}/contents{sub}?ref={urllib.parse.quote(r['branch'])}"
    entries = _gh_get_json(url)
    if not isinstance(entries, list):
        return []

    installed_paths = {s["source"] for s in db.list_scrapers()}
    q = search.strip().lower()
    out: list[dict[str, Any]] = []
    for e in entries:
        etype = e.get("type")
        name = e.get("name") or ""
        if q and q not in name.lower():
            continue
        if etype == "file" and name.endswith((".yml", ".yaml")):
            local_file = str(db.scrapers_dir / name)
            out.append(
                {
                    "name": Path(name).stem,
                    "filename": name,
                    "kind": "file",
                    "path": e.get("path", ""),
                    "download_url": e.get("download_url") or "",
                    "installed": local_file in installed_paths or Path(local_file).exists(),
                }
            )
        elif etype == "dir":
            local_file = str(db.scrapers_dir / f"{name}.yml")
            out.append(
                {
                    "name": name,
                    "filename": f"{name}.yml",
                    "kind": "dir",
                    "path": e.get("path", ""),
                    "download_url": "",
                    "installed": local_file in installed_paths or Path(local_file).exists(),
                }
            )
    out.sort(key=lambda x: (not x["installed"], x["name"].lower()))
    return out


def install_repo_scraper(db: Database, repo_id: int, item_path: str, item_name: str, kind: str = "file") -> dict[str, Any]:
    r = db.get_scraper_repo(repo_id)
    if not r:
        raise ValueError("Repository not found")

    installed_files: list[Path] = []
    if kind == "dir":
        url = f"https://api.github.com/repos/{r['owner']}/{r['repo']}/contents/{urllib.parse.quote(item_path)}?ref={urllib.parse.quote(r['branch'])}"
        entries = _gh_get_json(url)
        target_dir = db.scrapers_dir / item_name
        target_dir.mkdir(parents=True, exist_ok=True)
        main_yml: Path | None = None
        for e in entries:
            if e.get("type") == "file" and e.get("download_url"):
                content = _download_text(e["download_url"])
                dest = target_dir / e["name"]
                dest.write_text(content, encoding="utf-8")
                installed_files.append(dest)
                if dest.suffix.lower() in (".yml", ".yaml") and main_yml is None:
                    main_yml = dest
        if not main_yml:
            raise RuntimeError(f"No .yml scraper file found inside {item_path}")
        dest_yml = main_yml
    else:
        raw_url = f"https://raw.githubusercontent.com/{r['owner']}/{r['repo']}/{urllib.parse.quote(r['branch'])}/{urllib.parse.quote(item_path)}"
        content = _download_text(raw_url)
        dest_yml = db.scrapers_dir / Path(item_path).name
        dest_yml.write_text(content, encoding="utf-8")
        installed_files.append(dest_yml)

    # Register in DB scrapers table if not already present
    existing = next((s for s in db.list_scrapers() if s["source"] == str(dest_yml)), None)
    if not existing:
        existing = db.add_scraper(
            {
                "name": item_name,
                "type": "YAML",
                "source": str(dest_yml),
                "detail": f"Installed from {r['name']}",
            }
        )

    # Record current remote commit as installed commit
    if r.get("remote_commit"):
        db.update_scraper_repo(repo_id, local_commit=r["remote_commit"], remote_commit=r["remote_commit"])

    log("INFO", "repo", f"Installed/updated scraper '{item_name}' from {r['name']} -> {dest_yml}")
    return {"scraper": existing, "files": [str(f) for f in installed_files]}
