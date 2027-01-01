# <img src="web/logo.svg" width="32" alt=""> Stash-Movies

A lightweight, **Stash-inspired full-movie organizer** built for large libraries of `.mp4` files and full DVD disc images (`.iso`, `.img`, `.bin`, `.mds`). Preview images are small, created only for the films you play, and can be turned off.

[![Build and Publish Docker Image](https://github.com/f0xlights/Stash-Movies/actions/workflows/docker-publish.yml/badge.svg)](https://github.com/f0xlights/Stash-Movies/actions/workflows/docker-publish.yml)

---

## How It Works

1. **Mount `/media` once (read-only)** — Inside **Settings → Library**, use the built-in folder browser to select **only** the subfolders you want indexed. Everything else in `/media` is ignored.
2. **Fast zero-bloat scanning** — Parses movie title, year, and multi-disc labels (`Disc 1`, `Disc 2`, `Extras`) directly from filenames, grouping multiple discs and paired copies (`DVD + MP4`) under a **single movie entry**. `Part 2` is read as part of the title, so sequels stay separate. Files deleted from disk are removed on the next scan, except when their folder is missing, unreadable, or empty (for example, an unmounted share).
3. **Automatic Blu-ray / `DVD9` / `DVD5` detection** — Images with a `BDMV` folder are marked `BD`. For the others it reads ISO-9660/UDF headers and payload size (`> 4.70 GB → DVD9`, otherwise `DVD5`) and automatically pairs multi-file disc images (`.mds+.mdf`, `.bin+.cue`).
4. **Hybrid playback directly from the browser**:
   - **MP4 files**: instant native HTML5 playback with HTTP `Range` seeking.
   - **Blu-ray and DVD images (`.iso`, `.img`, `.bin`, `.mds`)**: choose between **Play Main Feature in Browser** (live FFmpeg conversion on the CPU or Intel iGPU, exact seeking, seek-bar thumbnails) or **Open Full Disc (VLC / M3U)** (downloads a `.m3u` playlist to launch the full disc with menus in VLC/Kodi/MPV).
5. **Flexible Scraping (Built-in & External)** — Configure **TMDB** and **OMDb** API keys **inside the app UI** (no keys in the Unraid template), or drop Stash-compatible **YAML scrapers** into `/config/scrapers`, connect **Stash-Box GraphQL**, **External CLI scripts**, or **HTTP JSON APIs**. Every scraper includes a **Test** button.

---

## UI Preview & Screens

| Screen | What it includes |
| --- | --- |
| **Movies** | Clean poster grid or compact table view, format filters (`All`, `Blu-ray`, `DVD9`, `DVD5`, `MP4 Only`, `DVD + MP4`), a **Filters** panel (several tags at once, performer, studio, missing data, Organized, file type), `2 Discs` badges, sorting, also by clicking the table columns, and **Select** to identify, tag or mark several movies. |
| **Movie Detail** *(full-page Stash-style)* | Source switcher next to the title (`Disc 1`, `Disc 2 · Extras`, `MP4`), built-in video/DVD player, full description, cast portrait cards (clickable to open performer pages) with their own tags, clickable tags, a `File Info` tab with length, picture format, audio and subtitle languages read from the disc, and an `Edit & Scrape` tab. **‹ ›** go through the list the movie was opened from. |
| **Performers & Performer Detail** *(full-page Stash-style)* | Portrait grid with movie counts; dedicated performer page with portrait, bio, birthdate, country, height, aliases, movie grid, and per-performer scraping. |
| **Wishlist** | Movies you do not own yet, organized like the others: search, pick one or more, and they are added with details, cast and cover, but no player. Each has a target (`DVD9`, `DVD5`, `Any DVD`), a priority and notes. When a scan or a scrape recognizes the file, the entry moves to **Movies**. A `DVD9` target stays listed until a DVD9 arrives. **Search Downloads** looks for the movie on torrent and NZB indexers. |
| **Review** | Movies that need you: several possible matches or covers to pick from, movies not found on any site, and movies without a cover. |
| **Discs with several movies** | **This disc has more movies…** on the movie page gives one file to several movies. Each has its own page, cast and collection, and links to the others. |
| **Collections** | Numbered series with the covers of the volumes you own and the numbers of the missing ones, which can be added to the Wishlist together. |
| **Studios** / **Tags** | A page with all of them, and one page for each with its movies, wishes, series and performers. Rename or merge them, and add other names, a website, a picture and a description. When a site returns one of the other names, yours is used. |
| **Settings** | Selective `/media` subfolder manager + live folder browser, built-in API key management, external scraper manager (`/config/scrapers` YAML, Stash-Box, CLI, JSON API), and **Test** button. |

---

## Install on Unraid

> **Tip:** Make sure the GHCR package (`github.com/f0xlights` → **Packages** → `stash-movies` → **Package settings**) is set to **Public** so Unraid can pull the image without authentication.

### Method A — Directly from Unraid Docker UI (Recommended)

1. Go to **Docker** → **Add Container**.
2. Fill in the main fields:
   - **Name:** `Stash-Movies`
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
   /boot/config/plugins/dockerMan/templates-user/my-Stash-Movies.xml
   ```
2. Open **Docker** → **Add Container** → select **Stash-Movies** from the template dropdown → click **Apply**.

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

1. On Unraid, open **Docker** → **Stash-Movies** → **Edit** → **Add another Path, Port, Variable, Label or Device**.
2. Choose **Device**, enter `/dev/dri` as the value, and click **Apply**.
3. Play a DVD. The player shows `iGPU` or `CPU` next to the time, and **Tasks & Logs** gives the reason when the iGPU cannot be used.

Add the device only if `/dev/dri` exists on the server, otherwise the container does not start. With Docker Compose, uncomment the `devices` lines.

---

## First-Run Setup

1. Open `http://<UNRAID_IP>:9998`.
2. Go to **Settings → Library**.
3. Click **Browse /media** and add only the movie subfolders you want indexed.
4. *(Optional)* Paste your **TMDB** / **OMDb** API keys inside the scraper rows of **Settings → Scrapers** (saved in SQLite under `/config`), or add external YAML / Stash-Box / CLI / JSON API scrapers, then click **Test**.
5. Click **Scan**.

---

## Automation

New files are added about half a minute after they are complete, without a scan. Linux reports them to the app, so no hard disk is started. Use **Scan** for what cannot be seen this way: files added while the container was stopped, a second disc put in the folder of a movie you already have, and files written directly to a disk (`/mnt/disk1`) instead of the share (`/mnt/user`). A scan reads every folder, which starts all hard disks, but opens only files that are new or have another size. It runs on a schedule only if you choose one in **Settings → Library**.

Opening a movie does not read its file either. The still frame and the thumbnails are created the first time it plays, and kept in `/config/previews`. **File Info** reads the file when you open that tab.

After files are added and at startup, the app looks up movies without metadata, then covers and performer details. **Settings → Library** has the switch for automatic scraping and the schedule for scans, **Settings → Covers & Proxy** the cover sites.

- Only empty fields are filled in. Titles and years from your files are kept, except for the `#` before a volume number, which is written as on the site. Movies marked **Organized** are skipped.
- Volumes that no site has recognized yet are written like the rest of their series: `Title #2` becomes `Title 2` when the recognized volumes have no `#`, and the other way round. Missing volumes added to the Wishlist follow the same rule, then take the title of the site. File names are not changed.
- Uncertain matches are never saved. They go to **Review**.
- If a movie is not found, paste the link to its page on IAFD or Adult Empire in **Edit → Get the data from a movie page**, or in the search box of the scrape window. You see the data before it is saved. Adult Empire also has the description and both covers, and is read through the proxy set in **Settings → Covers & Proxy**. Its cast comes without the tags of each performer, so those already saved from IAFD are kept.
- Performers are recognized by their IAFD page, so two people called `Veronica` stay two entries. Use **Merge into…** if one person has two.
- Covers come from AEBN, Adult Empire, TPDB, jeedoo.com and AdultDVDMarketplace, and are saved in `/config`. The first site in the list that has the cover is used, whatever its size. Change the order in **Settings → Covers & Proxy**: the next run then checks the covers again. Five movies are looked up at once, with no pause between the searches on a cover site. A site that starts refusing them can be switched off there. The `robots.txt` of AdultDVDMarketplace asks automated clients for 10 seconds between requests and not to use its search, so turn it off if you prefer.
- A cover is replaced by the one from a site higher in the list only if it shows the same picture. Covers you uploaded are kept, and so is a back cover you set by URL. Back covers are added when a site has them: on the movie page, hover the cover to see the back and click to enlarge it.
- Adult Empire and AEBN are searched only through the proxy set in **Settings → Covers & Proxy** (HTTP or SOCKS5, user name and password optional). The proxy can also be used for all scraping. Adult Empire's `robots.txt` also asks automated clients not to use its search, so it can be turned off like the others. The password is stored in the database in `/config`, and is included in its backups.
- A long run shows its progress at the top of the page and can be stopped. It continues from there the next time.
- The database is saved to `/config/backups` before each scrape or Identify and before other large changes, such as **Clear Database**. The latest 5 copies are kept, and the last one of each day for two weeks. In **Settings → Backups** you can restore them, download them as a ZIP, or delete the old ones. They contain your API keys and passwords, but no images. **Download Full Backup** makes one ZIP that also has the covers, performer photos and installed scrapers. **Restore from File…** accepts both kinds of ZIP, also on a new installation, which then only needs the same `/media` folders.

---

## Downloads

**Search Downloads**, on the page of a movie in the Wishlist, works like the interactive search of Radarr. Set up the services you use in **Settings → Downloads**, each with its address and API key:

| Service | What it does |
| --- | --- |
| **Jackett** | Searches torrents in all its indexers |
| **NZBHydra** | Searches NZB files in all its indexers |
| **qBittorrent** | Downloads the torrents. Logs in with user name and password, or with an API key from version 5.2 |
| **SABnzbd** | Downloads the NZB files. Use the API key, not the NZB key, which cannot read the progress |

- The results are sorted by how well they fit the title, the year and the wanted format. What speaks against one is shown next to it, for example `Volume 12`, `Too small for a DVD9` or `No seeders`, but you can download it anyway. If nothing is found, change the text or search all categories.
- **Download** sends the file to the client with the category you chose. The progress is shown on the movie page and in the Wishlist.
- Finished downloads are not moved or renamed. Put the movie in your library folder, and it is added as usual. DVDs as a `VIDEO_TS` folder and packed `.rar` files are not recognized by the library.
- The app talks to these services directly, without the proxy. The API keys and passwords are stored in the database in `/config` and are included in its backups.

---

## Maintenance

**Settings → Maintenance** works like the maintenance tasks in Stash.

- **Clean Generated Files** finds covers, performer photos and player previews in `/config` that nothing uses any more, for example the old cover after you chose another one. **Check** only counts and lists them. They are deleted after you confirm. Your movie files are never touched, and neither are files with names the app does not use or images less than an hour old.
- The automatic backups hold no images, so images they still refer to are kept unless you turn that off.
- **Optimize Database** rebuilds the database file without its empty space.

To remove movies whose files are gone, use **Scan**.

---

## Identify

Works like **Identify** in Stash. Open it from **Movies → Select → Identify…** for the selected movies, or from **Tasks & Logs → Identify…** for the whole library or some folders.

- **Sources**: choose the scrapers and their order. The first one that recognizes the movie is used and the others are not asked. If the movie already has a page on that source, that page is read instead of searching by title.
- **Fields**: each field has a strategy. **Ignore** never changes it. **Merge** fills it in if it is empty, and adds to performers, tags and links. **Overwrite** replaces it when the source has a value.
- **Create missing** (studio, performers, tags): when off, only names that are already in your library are used.
- **Options**: mark as Organized, performer genders, movies with more than one match, and new performers with a single name. Skipped ones can get a tag of your choice.
- Each source can have its own options, which replace the default ones.
- Movies marked **Organized** are never changed. Uncertain matches go to **Review**.
- The cover comes from the cover sites in **Settings → Covers & Proxy**. With **Merge**, a cover that is already there stays.

**Save as Default** keeps the settings for the next time. They do not change the automatic runs, which fill in only empty fields.

---

## External Scrapers (`/config/scrapers`)

Drop Stash-compatible YAML scraper files into:

```text
/mnt/user/appdata/stash-movies/scrapers/
```

Then register them in **Settings → Scrapers → Add a scraper by address or file** with type `YAML (Stash-compatible)` and path `/config/scrapers/<your-file>.yml`. You can also add:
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
| `PREVIEWS` | `auto` | `auto` creates a still frame and seek-bar thumbnails the first time a film plays, in `/config/previews`; `off` disables them |

---

## Local Development (Python 3.11+)

```bash
CONFIG_DIR=./config MEDIA_DIR=/path/to/media PORT=9998 python3 -m app.main
```

Then open `http://localhost:9998`.
