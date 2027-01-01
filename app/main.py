"""Entrypoint for Stash-Movies."""

from __future__ import annotations

import os
from pathlib import Path

from . import APP_NAME, __version__
from .autoscrape import start_scheduler
from .db import Database
from .downloads import start_refresher
from .logger import persist_to
from .server import AppServer
from .watcher import start_watcher


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "9998"))
    config_dir = Path(os.environ.get("CONFIG_DIR", "./config"))
    media_dir = Path(os.environ.get("MEDIA_DIR", "/media"))

    db = Database(config_dir)
    persist_to(config_dir)
    server = AppServer((host, port), db=db, media_dir=media_dir)
    print(f"{APP_NAME} {__version__} listening on http://{host}:{port} (config={config_dir}, media={media_dir})", flush=True)
    start_scheduler(db, server.scraper)
    start_watcher(db, server.scraper)
    start_refresher(db)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...", flush=True)
        server.server_close()


if __name__ == "__main__":
    main()
