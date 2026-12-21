# StashMovies Lite

A lightweight, **Stash-inspired full-movie organizer** built for large collections of `.mp4` files and full DVD disc images (`.iso`, `.img`, `.bin`, `.mds`) — with **zero bloat** (no sprites, no animated previews, no VTT thumbnails).

## Features

- **Selective `/media` subfolder scanning** — mount `/media` once in Docker, then pick exactly which subfolders to include (with a built-in folder browser) in **Scraper & Scan**.
- **Automatic DVD9 / DVD5 detection** — inspects ISO-9660/UDF headers and payload size (`> 4.70 GB → DVD9`, otherwise `DVD5`), and automatically pairs `.mds+.mdf` and `.bin+.cue`.
- **Multi-disc support** — automatically groups `Disc 1`, `Disc 2`, and `Extras` under a single movie entry.
- **Full-page Stash-style Movie screen** — direct MP4 playback (HTTP Range requests), on-the-fly FFmpeg main-feature streaming for DVD images, one-click `.m3u` playlist download for full DVD menus in VLC/Kodi, description, cast portraits, tags, file info, and metadata editor.
- **Full-page Performer screen** — portrait, biography, birthdate, country, height, aliases, movie grid, and per-performer scraping.
- **Scraper-powered Wishlist** — live search across enabled scrapers with poster, year, and studio preview (plus manual fallback) and target format (`DVD9` / `DVD5` / `Any DVD`).
- **Built-in & External Scrapers** — TMDB and OMDb built-in, plus support for **Stash-compatible YAML scrapers** in `/config/scrapers`, **Stash-Box GraphQL**, **External CLI scripts**, and **HTTP JSON APIs**, each with a **Test** button.

## Unraid / Docker Compose

```yaml
services:
  stash-movies:
    image: ghcr.io/YOUR_GITHUB_USER/stash-movies:latest
    container_name: stash-movies
    restart: unless-stopped
    ports:
      - "9998:9998"
    volumes:
      - /mnt/user/appdata/stash-movies:/config
      - /mnt/user/media:/media:ro
```

An Unraid XML template is included at [`unraid/stash-movies.xml`](unraid/stash-movies.xml).

## Local Run (Python 3.11+)

```bash
CONFIG_DIR=./config MEDIA_DIR=/path/to/media PORT=9998 python3 -m app.main
```

Then open `http://localhost:9998`.

## Publishing to GitHub & GHCR

1. Replace `YOUR_GITHUB_USER` in `docker-compose.yml` and `unraid/stash-movies.xml` with your GitHub username.
2. Push this repository to GitHub on branch `main`.
3. GitHub Actions (`.github/workflows/docker-publish.yml`) will automatically build a multi-arch (`linux/amd64`, `linux/arm64`) image and publish it to `ghcr.io/<your-user>/stash-movies:latest`.
