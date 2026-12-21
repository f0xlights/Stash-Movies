"""Entrypoint for StashMovies Lite."""

from __future__ import annotations

import os
from pathlib import Path

from .db import Database
from .server import AppServer


def main() -> None:
    host = os.environ.get("HOST", "0.0.0.0")
    port = int(os.environ.get("PORT", "9998"))
    config_dir = Path(os.environ.get("CONFIG_DIR", "./config"))
    media_dir = Path(os.environ.get("MEDIA_DIR", "/media"))

    db = Database(config_dir)
    server = AppServer((host, port), db=db, media_dir=media_dir)
    print(f"StashMovies Lite listening on http://{host}:{port} (config={config_dir}, media={media_dir})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...", flush=True)
        server.server_close()


if __name__ == "__main__":
    main()
