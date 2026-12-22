# StashMovies Lite

A lightweight, **Stash-inspired full-movie organizer** built for large libraries of `.mp4` files and full DVD disc images (`.iso`, `.img`, `.bin`, `.mds`). Preview images are small, created only for the discs you open, and can be turned off.

[![Build and Publish Docker Image](https://github.com/f0xlights/Stash-Movies/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/f0xlights/Stash-Movies/actions/workflows/docker-publish.yml)

---

## How It Works

1. **Mount `/media` once (read-only)** — Inside **Scraper & Scan**, use the built-in folder browser to select **only** the subfolders you want indexed. Everything else in `/media` is ignored.
2. **Fast zero-bloat scanning** — Parses movie title, year, and multi-disc labels (`Disc 1`, `Disc 2`, `Extras`) directly from filenames, grouping multiple discs and paired copies (`DVD + MP4`) under a **single movie entry**. `Part 2` is read as part of the title, so sequels stay separate. Files deleted from disk are removed on the next scan, except when their folder is missing, unreadable, or empty (for example, an unmounted share).
3. **Automatic `DVD9` / `DVD5` detection** — Reads ISO-9660/UDF headers and payload size (`> 4.70 GB → DVD9`, otherwise `DVD5`) and automatically pairs multi-file disc images (`.mds+.mdf`, `.bin+.cue`).
4. **Hybrid playback directly from the browser**:
   - **MP4 files**: instant native HTML5 playback with HTTP `Range` seeking.
   - **DVD images (`.iso`, `.img`, `.bin`, `.mds`)**: choose between **Play Main Feature in Browser** (live FFmpeg conversion on the CPU or Intel iGPU, exact seeking, seek-bar thumbnails) or **Open Full Disc (VLC / M3U)** (downloads a `.m3u` playlist to launch the full disc with menus in VLC/Kodi/MPV).
5. **Flexible Scraping (Built-in & External)** — Configure **TMDB** and **OMDb** API keys **inside the app UI** (no keys in the Unraid template), or drop Stash-compatible **YAML scrapers** into `/config/scrapers`, connect **Stash-Box GraphQL**, **External CLI scripts**, or **HTTP JSON APIs**. Every scraper includes a **Test** button.

---

## UI Preview & Screens

| Screen | What it includes |
| --- | --- |
| **Movies** | Clean poster grid or compact table view, format filters (`All`, `DVD9`, `DVD5`, `MP4 Only`, `DVD + MP4`), extension filters (`.ISO`, `.IMG`, `.BIN`, `.MDS`, `.MP4`), `2 Discs` badges, and sorting. |
| **Movie Detail** *(full-page Stash-style)* | Source switcher (`Disc 1`, `Disc 2 · Extras`, `MP4`), built-in video/DVD player, full description, cast portrait cards (clickable to open performer pages), clickable tags, `File Info` tab, and `Edit & Scrape` tab. |
| **Performers & Performer Detail** *(full-page Stash-style)* | Portrait grid with movie counts and `DVD9 / DVD5 / MP4` breakdown; dedicated performer page with portrait, bio, birthdate, country, height, aliases, movie grid, and per-performer scraping. |
| **Wishlist** | Missing movies & upgrade targets (`DVD9`, `DVD5`, `Any DVD`) with priority and notes. **Add Wishlist** uses live scraper search (poster, year, studio preview) with an optional manual fallback. |
| **Tags** | Clickable tag index populated from scrapers to filter your library instantly. |
| **Scraper & Scan** | Selective `/media` subfolder manager + live folder browser, built-in API key management, external scraper manager (`/config/scrapers` YAML, Stash-Box, CLI, JSON API), and **Test** button. |

---

## Install on Unraid

> **Tip:** Make sure the GHCR package (`github.com/f0xlights` → **Packages** → `stash-movies` → **Package settings**) is set to **Public** so Unraid can pull the image without authentication.

### Method A — Directly from Unraid Docker UI (Recommended)

1. Go to **Docker** → **Add Container**.
2. Fill in the main fields:
   - **Name:** `StashMovies-Lite`
   - **Repository:** `ghcr.io/f0xlights/stash-movies:latest`
   - **Network Type:** `Bridge`
   - **WebUI:** `http://[IP]:[PORT:9998]/`
3. Add these **3 mappings** (click **Add another Path, Port, Variable...**):
   - **Port:** Container `9998` → Host `9998` (`TCP`)
   - **Path:** Container `/config` → Host `/mnt/user/appdata/stash-movies` (`Read/Write`)
   - **Path:** Container `/media` → Host `/mnt/user/media` (`Read Only`)
4. Click **Apply**.

*(No API key variables are required in the Unraid template — configure them inside the web UI after launch.)*

### Method B — Using the Unraid XML Template

1. Copy [`unraid/stash-movies.xml`](unraid/stash-movies.xml) to:
   ```text
   /boot/config/plugins/dockerMan/templates-user/my-StashMovies-Lite.xml
   ```
2. Open **Docker** → **Add Container** → select **StashMovies-Lite** from the template dropdown → click **Apply**.

### Method C — Docker Compose

```yaml
services:
  stash-movies:
    image: ghcr.io/f0xlights/stash-movies:latest
    container_name: stash-movies
    restart: unless-stopped
    ports:
      - "9998:9998"
    volumes:
      - /mnt/user/appdata/stash-movies:/config
      - /mnt/user/media:/media:ro
```

---

### Intel iGPU (optional)

DVDs are converted to H.264 while they play. To do that on an Intel iGPU instead of the CPU:

1. On Unraid, open **Docker** → **StashMovies-Lite** → **Edit** → **Add another Path, Port, Variable, Label or Device**.
2. Choose **Device**, enter `/dev/dri` as the value, and click **Apply**.
3. Play a DVD. The player shows `iGPU` or `CPU` next to the time, and **Tasks & Logs** gives the reason when the iGPU cannot be used.

Add the device only if `/dev/dri` exists on the server, otherwise the container does not start. With Docker Compose, uncomment the `devices` lines.

---

## First-Run Setup

1. Open `http://<UNRAID_IP>:9998`.
2. Go to **Scraper & Scan**.
3. Click **Browse /media** and add only the movie subfolders you want indexed.
4. *(Optional)* Paste your **TMDB** / **OMDb** API keys inside the scraper rows (saved in SQLite under `/config`), or add external YAML / Stash-Box / CLI / JSON API scrapers, then click **Test**.
5. Click **Scan**.

---

## External Scrapers (`/config/scrapers`)

Drop Stash-compatible YAML scraper files into:

```text
/mnt/user/appdata/stash-movies/scrapers/
```

Then register them in **Scraper & Scan → Add External Scraper** with type `YAML (Stash-compatible)` and path `/config/scrapers/<your-file>.yml`. You can also add:
- **Stash-Box GraphQL** endpoints (e.g. `https://example.org/graphql`)
- **External Script / CLI** executables (JSON over stdin/stdout)
- **HTTP JSON API** URLs with `{query}` placeholder

---

## Volumes & Environment

| Setting | Default | Description |
| --- | --- | --- |
| `/config` | `/config` | SQLite database (`stash_movies.db`), cached posters/portraits, and `scrapers/` folder |
| `/media` | `/media` | Root media path mounted read-only (only selected subfolders are scanned) |
| `PORT` | `9998` | Web UI & API port |
| `HWACCEL` | `auto` | `auto` uses the iGPU when `/dev/dri` is available and working; `off` always uses the CPU |
| `PREVIEWS` | `auto` | `auto` creates a still frame and seek-bar thumbnails on first use in `/config/previews`; `off` disables them |

---

## Local Development (Python 3.11+)

```bash
CONFIG_DIR=./config MEDIA_DIR=/path/to/media PORT=9998 python3 -m app.main
```

Then open `http://localhost:9998`.
