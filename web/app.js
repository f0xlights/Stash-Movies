/* StashMovies Lite — Frontend SPA (Zero build step, English UI) */

const state = {
  tab: "movies",
  search: "",
  format: "ALL",
  ext: "ALL",
  organized: "ALL",
  sort: "title",
  page: 1,
  perPage: 40,
  selectMode: false,
  selectedIds: new Set(),
  navHistory: [], // stack of { view: "tab"|"movie"|"performer", tab, id }
  viewMode: "grid",
  tagFilter: "",
  performerFilter: "",
  movies: [],
  performers: [],
  tags: [],
  wishlist: [],
  folders: [],
  mediaDir: "/media",
  scrapers: [],
  scraperRepos: [],
  activeRepoId: null,
  scrapersDir: "/config/scrapers",
  scraperTestResult: null,
  scraperTestQuery: "Heat",
  logs: [],
  tasks: [],
  logLevel: "ALL",
  scrapeCtx: null, // { kind: "movie"|"performer", id, candidates: [], preview: null }
  selectedMovie: null,
  selectedFileIdx: 0,
  detailTab: "details",
  streamDvdActive: false,
  dvdSeekSec: 0,
  selectedPerformer: null,
  perfDetailTab: "movies",
  wlResults: [],
  wlSelected: null,
  fbCurrentPath: "/media",
  fbRoot: "/media",
};

const esc = (s) =>
  String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");

const sanitizeQuery = (s) =>
  String(s || "")
    .replace(/[#:!?"'()\[\]{}*^~`|\\/]+/g, " ")
    .replace(/\s{2,}/g, " ")
    .trim();

function badgeClass(type) {
  if (type === "DVD9") return "badge badge-dvd9";
  if (type === "DVD5") return "badge badge-dvd5";
  if (type === "MP4") return "badge badge-mp4";
  return "badge";
}

function priorityClass(p) {
  if (p === "High") return "badge badge-high";
  if (p === "Medium") return "badge badge-mp4";
  return "badge";
}

let toastTimer = null;
function toast(msg) {
  const el = document.getElementById("toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.add("hidden"), 3000);
}

async function api(url, opts = {}) {
  const res = await fetch(url, {
    headers: { "Content-Type": "application/json", ...(opts.headers || {}) },
    ...opts,
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `HTTP ${res.status}`);
  return data;
}

function posterHtml(movie, cls = "poster-box") {
  if (movie.poster_url) {
    return `<div class="${cls}"><img src="${esc(movie.poster_url)}" alt="${esc(movie.title)}" loading="lazy" /></div>`;
  }
  return `
    <div class="${cls}">
      <div class="poster-fallback">
        <strong>${esc(movie.title)}</strong>
        <span>${movie.year || "Unknown Year"}</span>
      </div>
    </div>`;
}

function portraitHtml(perf, cls = "portrait-box") {
  if (perf.image_url) {
    return `<div class="${cls}"><img src="${esc(perf.image_url)}" alt="${esc(perf.name)}" loading="lazy" /></div>`;
  }
  const init = (perf.name || "?").split(" ").map((w) => w[0]).join("").slice(0, 2).toUpperCase();
  return `
    <div class="${cls}">
      <div class="poster-fallback">
        <strong style="font-size:28px;opacity:.75">${esc(init)}</strong>
        <span>${esc(perf.name)}</span>
      </div>
    </div>`;
}

// ---------- Data Loading ----------
async function loadCurrentTab() {
  try {
    if (state.tab === "movies") {
      const qs = new URLSearchParams({
        search: state.search,
        format: state.format,
        ext: state.ext,
        organized: state.organized,
        sort: state.sort,
        tag: state.tagFilter,
        performer: state.performerFilter,
      });
      const data = await api(`/api/movies?${qs}`);
      state.movies = data.items || [];
      const maxPage = Math.max(1, Math.ceil(state.movies.length / state.perPage));
      if (state.page > maxPage) state.page = maxPage;
    } else if (state.tab === "wishlist") {
      const data = await api(`/api/wishlist?search=${encodeURIComponent(state.search)}`);
      state.wishlist = data.items || [];
    } else if (state.tab === "performers") {
      const data = await api(`/api/performers?search=${encodeURIComponent(state.search)}`);
      state.performers = data.items || [];
    } else if (state.tab === "tags") {
      const data = await api(`/api/tags?search=${encodeURIComponent(state.search)}`);
      state.tags = data.items || [];
    } else if (state.tab === "tasks") {
      const [t, l] = await Promise.all([
        api("/api/tasks"),
        api(`/api/logs?level=${encodeURIComponent(state.logLevel)}`),
      ]);
      state.tasks = t.items || [];
      state.logs = l.items || [];
    } else if (state.tab === "settings") {
      const [f, s, r] = await Promise.all([api("/api/folders"), api("/api/scrapers"), api("/api/scraper-repos")]);
      state.folders = f.items || [];
      state.mediaDir = f.media_dir || "/media";
      state.scrapers = s.items || [];
      state.scrapersDir = s.scrapers_dir || "/config/scrapers";
      state.scraperRepos = r.items || [];
    }
  } catch (err) {
    toast(`Error: ${err.message}`);
  }
  render();
}

// ---------- Views ----------
function renderMoviesView() {
  const pills = [
    ["ALL", "All Formats"],
    ["DVD9", "DVD9"],
    ["DVD5", "DVD5"],
    ["MP4_ONLY", "MP4 Only"],
    ["BOTH", "DVD + MP4"],
  ];
  const exts = ["ALL", "ISO", "IMG", "BIN", "MP4"];

  const chips = [];
  if (state.tagFilter) chips.push({ k: "tag", label: `Tag: ${state.tagFilter}` });
  if (state.performerFilter) chips.push({ k: "performer", label: `Performer: ${state.performerFilter}` });

  const total = state.movies.length;
  const perPage = state.perPage;
  const totalPages = Math.max(1, Math.ceil(total / perPage));
  const curPage = Math.min(state.page, totalPages);
  const startIdx = (curPage - 1) * perPage;
  const pageMovies = state.movies.slice(startIdx, startIdx + perPage);
  const selCount = state.selectedIds.size;

  let html = `
    <div class="stack gap-md">
      <div class="toolbar">
        <div class="row wrap gap-xs">
          ${pills.map(([k, lbl]) => `<button data-fmt="${k}" class="btn-pill ${state.format === k ? "active" : ""}">${lbl}</button>`).join("")}
        </div>
        <div class="row wrap gap-sm">
          <select id="orgSelect" class="select">
            <option value="ALL" ${state.organized === "ALL" ? "selected" : ""}>Organized: All</option>
            <option value="YES" ${state.organized === "YES" ? "selected" : ""}>Organized: Yes</option>
            <option value="NO" ${state.organized === "NO" ? "selected" : ""}>Organized: No</option>
          </select>
          <select id="extSelect" class="select">
            ${exts.map((e) => `<option value="${e}" ${state.ext === e ? "selected" : ""}>${e === "ALL" ? "All Extensions" : "." + e}</option>`).join("")}
          </select>
          <select id="sortSelect" class="select">
            <option value="title" ${state.sort === "title" ? "selected" : ""}>Sort: Title A–Z</option>
            <option value="year" ${state.sort === "year" ? "selected" : ""}>Sort: Release Year</option>
            <option value="size" ${state.sort === "size" ? "selected" : ""}>Sort: File Size</option>
            <option value="status" ${state.sort === "status" ? "selected" : ""}>Sort: DVD Tier</option>
          </select>
          <button id="toggleSelectModeBtn" class="btn-pill ${state.selectMode ? "active" : ""}">${state.selectMode ? "Cancel Select" : "Select"}</button>
          <div class="row gap-xs">
            <button id="viewGridBtn" class="btn-pill ${state.viewMode === "grid" ? "active" : ""}">Grid</button>
            <button id="viewTableBtn" class="btn-pill ${state.viewMode === "table" ? "active" : ""}">Table</button>
          </div>
        </div>
      </div>

      ${state.selectMode ? `
        <div class="toolbar" style="border-color:var(--primary)">
          <div class="row wrap gap-sm">
            <strong>${selCount} selected</strong>
            <button id="selAllPageBtn" class="btn btn-secondary">Select Page (${pageMovies.length})</button>
            <button id="selClearBtn" class="btn btn-secondary">Clear</button>
          </div>
          <div class="row wrap gap-sm">
            <button id="bulkIdentifyBtn" class="btn btn-primary" ${selCount ? "" : "disabled"}>Identify Selected</button>
            <button id="bulkOrgYesBtn" class="btn btn-secondary" ${selCount ? "" : "disabled"}>Mark Organized</button>
            <button id="bulkOrgNoBtn" class="btn btn-secondary" ${selCount ? "" : "disabled"}>Mark Unorganized</button>
          </div>
        </div>` : ""}

      <div class="row wrap justify-between gap-sm small muted">
        <span>${total ? `Showing ${startIdx + 1}–${Math.min(startIdx + perPage, total)} of ${total} movie(s)` : "0 movies"}</span>
        <div class="row gap-xs">
          <select id="perPageSelect" class="select" style="min-width:86px;padding:4px 8px">
            ${[20, 40, 80, 500].map((n) => `<option value="${n}" ${perPage === n ? "selected" : ""}>${n === 500 ? "All" : n + " / page"}</option>`).join("")}
          </select>
          <button id="prevPageBtn" class="btn-pill" ${curPage <= 1 ? "disabled" : ""}>‹ Prev</button>
          <span class="mono" style="padding:0 6px">${curPage} / ${totalPages}</span>
          <button id="nextPageBtn" class="btn-pill" ${curPage >= totalPages ? "disabled" : ""}>Next ›</button>
        </div>
      </div>

      ${chips.length ? `
        <div class="row wrap gap-sm">
          ${chips.map((c) => `<button data-clear="${c.k}" class="chip">${esc(c.label)} ×</button>`).join("")}
        </div>` : ""}
  `;

  if (!total) {
    html += `
      <div class="empty">
        <h3>No movies in library yet</h3>
        <p>Add your subfolders under <span class="mono">/media</span> in <strong>Scraper &amp; Scan</strong>, then click <strong>Scan</strong>.</p>
      </div></div>`;
    return html;
  }

  if (state.viewMode === "grid") {
    html += `<div class="poster-grid">
      ${pageMovies.map((m) => {
        const st = m.status;
        const primary = m.files[0] || { ext: "" };
        const isSel = state.selectedIds.has(m.id);
        return `
          <button class="movie-card" style="${isSel ? "border-color:var(--primary);box-shadow:0 0 0 2px var(--primary)" : ""}" data-open-movie="${m.id}">
            <div style="position:relative">
              ${posterHtml(m)}
              <div class="badges-tl">
                ${state.selectMode ? `<span class="badge ${isSel ? "badge-dvd9" : "badge-dark"}">${isSel ? "✓" : "○"}</span>` : ""}
                <span class="${badgeClass(st.best_format)}">${st.best_format}</span>
                ${st.dvd_count > 1 ? `<span class="badge badge-dark">${st.dvd_count} Discs</span>` : ""}
                ${st.has_both ? `<span class="badge badge-dark">+MP4</span>` : ""}
                ${m.organized ? `<span class="badge badge-dvd9" title="Organized">✓</span>` : ""}
              </div>
              <span class="badge badge-dark badge-tr mono">${esc(primary.ext)}</span>
            </div>
            <div class="card-body">
              <div class="card-title">${esc(m.title)}</div>
              <div class="muted small">${m.year || "—"} ${m.studio ? "· " + esc(m.studio) : ""}</div>
              <div class="card-foot">
                <span class="mono">${st.total_size_gb.toFixed(2)} GB</span>
                <span>${esc(m.scraper_source || "Unscraped")}</span>
              </div>
            </div>
          </button>`;
      }).join("")}
    </div>`;
  } else {
    html += `<div class="table-wrap"><table>
      <thead><tr>${state.selectMode ? "<th></th>" : ""}<th>Title</th><th>Year</th><th>Studio</th><th>Format</th><th>Organized</th><th class="right">Size</th><th class="right">Scraper</th></tr></thead>
      <tbody>
        ${pageMovies.map((m) => {
          const isSel = state.selectedIds.has(m.id);
          return `
          <tr class="clickable" data-open-movie="${m.id}">
            ${state.selectMode ? `<td>${isSel ? "☑" : "☐"}</td>` : ""}
            <td><strong>${esc(m.title)}</strong></td>
            <td class="muted">${m.year || "—"}</td>
            <td class="muted">${esc(m.studio || "—")}</td>
            <td><span class="${badgeClass(m.status.best_format)}">${m.status.best_format}</span>${m.status.dvd_count > 1 ? ` <span class="badge">${m.status.dvd_count} Discs</span>` : ""}</td>
            <td>${m.organized ? `<span class="badge badge-dvd9">✓ Yes</span>` : `<span class="muted small">No</span>`}</td>
            <td class="right mono small">${m.status.total_size_gb.toFixed(2)} GB</td>
            <td class="right muted small">${esc(m.scraper_source || "—")}</td>
          </tr>`;
        }).join("")}
      </tbody>
    </table></div>`;
  }
  html += `</div>`;
  return html;
}

function fmtTime(sec) {
  const s = Math.max(0, Math.floor(sec || 0));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  const p = (n) => String(n).padStart(2, "0");
  return h > 0 ? `${h}:${p(m)}:${p(r)}` : `${p(m)}:${p(r)}`;
}

function scraperLinkHtml(source, id) {
  const s = source || "";
  const extId = String(id || "");
  if (!extId) return esc(s || "—");
  let url = "";
  if (extId.startsWith("http://") || extId.startsWith("https://")) {
    url = extId;
  } else if (s.toUpperCase().includes("TMDB") && /^\d+$/.test(extId)) {
    url = `https://www.themoviedb.org/movie/${extId}`;
  } else if (s.toUpperCase().includes("OMDB") && /^tt\d+$/i.test(extId)) {
    url = `https://www.imdb.com/title/${extId}/`;
  }
  if (url) {
    return `<a href="${esc(url)}" target="_blank" rel="noopener noreferrer">${esc(s || "Link")} ↗</a>`;
  }
  return `<span class="mono small">${esc(s)}:${esc(extId)}</span>`;
}

function renderMovieDetailView() {
  const m = state.selectedMovie;
  if (!m) return renderMoviesView();
  const st = m.status;
  const idx = Math.min(state.selectedFileIdx, Math.max(0, m.files.length - 1));
  const f = m.files[idx];
  const isMp4 = f && f.disc_type === "MP4";
  const dvdDurSec = (m.runtime && m.runtime > 0 ? m.runtime * 60 : 5400);

  return `
    <div class="stack gap-md">
      <div class="row wrap justify-between gap-sm divider-bottom">
        <div class="row wrap gap-sm">
          <button id="backMoviesBtn" class="btn btn-secondary">← Back</button>
          <div>
            <div class="row wrap gap-xs">
              <h1 style="margin:0;font-size:20px">${esc(m.title)}</h1>
              <span class="muted">(${m.year || "—"})</span>
              <span class="${badgeClass(st.best_format)}">${st.best_format}</span>
              ${st.dvd_count > 1 ? `<span class="badge">${st.dvd_count} Discs</span>` : ""}
            </div>
            <div class="muted small">${esc(m.studio || "Unknown Studio")} ${m.director ? "· Directed by " + esc(m.director) : ""} ${m.runtime ? "· " + m.runtime + " min" : ""}</div>
          </div>
        </div>
        <div class="row wrap gap-sm">
          <button id="toggleOrganizedBtn" class="btn ${m.organized ? "btn-secondary" : "btn-secondary"}" style="${m.organized ? "border-color:var(--dvd9-bd);color:var(--dvd9-fg)" : ""}">
            ${m.organized ? "✓ Organized" : "Mark Organized"}
          </button>
          <button id="scrapeMovieBtn" class="btn btn-primary">Scrape with…</button>
          ${!st.has_dvd9 ? `<button id="movieToWishlistBtn" class="btn btn-secondary">${st.has_dvd5 ? "Seek DVD9 Upgrade" : "Add Full DVD to Wishlist"}</button>` : ""}
        </div>
      </div>

      <div class="detail-layout">
        <div class="stack gap-md">
          ${m.files.length ? `
            <div class="row wrap justify-between gap-sm">
              <div class="row wrap gap-xs">
                <span class="muted small">Source:</span>
                ${m.files.map((file, i) => `
                  <button data-select-file="${i}" class="btn-pill ${i === idx ? "active" : ""}">
                    ${file.disc_label ? esc(file.disc_label) + " · " : ""}${file.disc_type} (.${esc(file.ext)} · ${file.size_gb.toFixed(2)} GB)
                  </button>
                `).join("")}
              </div>
            </div>

            <div class="player-shell">
              ${isMp4 ? `
                <video controls preload="metadata" src="/api/stream/${f.id}"></video>
              ` : state.streamDvdActive ? `
                <video id="dvdVideoEl" controls autoplay src="/api/stream/${f.id}?start=${Math.floor(state.dvdSeekSec)}&duration=${dvdDurSec}"></video>
                <div class="panel" style="border:none;border-top:1px solid var(--border);border-radius:0;padding:10px 14px">
                  <div class="stack gap-xs">
                    <div class="row justify-between small">
                      <span class="muted">DVD Seek: <strong id="dvdSeekReadout" class="mono" style="color:var(--fg)">${fmtTime(state.dvdSeekSec)}</strong> / <span class="mono">${fmtTime(dvdDurSec)}</span></span>
                      <span class="muted small">${m.runtime ? "" : "Est. 90m (scrape for exact runtime)"}</span>
                    </div>
                    <input id="dvdSeekRange" type="range" min="0" max="${dvdDurSec}" value="${Math.floor(state.dvdSeekSec)}" style="width:100%;accent-color:var(--primary);cursor:pointer" />
                    <div class="row wrap gap-xs">
                      <button type="button" class="btn btn-secondary" data-dvd-jump="-300">−5m</button>
                      <button type="button" class="btn btn-secondary" data-dvd-jump="-30">−30s</button>
                      <button type="button" class="btn btn-secondary" data-dvd-jump="-10">−10s</button>
                      <button type="button" class="btn btn-secondary" data-dvd-jump="10">+10s</button>
                      <button type="button" class="btn btn-secondary" data-dvd-jump="30">+30s</button>
                      <button type="button" class="btn btn-secondary" data-dvd-jump="300">+5m</button>
                    </div>
                  </div>
                </div>
              ` : `
                <div class="disc-player">
                  <div class="disc-icon">
                    <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
                      <circle cx="12" cy="12" r="10"></circle>
                      <circle cx="12" cy="12" r="3"></circle>
                    </svg>
                  </div>
                  <div class="row gap-xs" style="margin-bottom:8px">
                    <span class="${badgeClass(f.disc_type)}">${f.disc_type} FULL DISC</span>
                    ${f.disc_label ? `<span class="badge badge-dark">${esc(f.disc_label)}</span>` : ""}
                  </div>
                  <strong style="font-size:16px">${esc(f.path.split("/").pop())}</strong>
                  <p class="muted small" style="max-width:460px;margin:8px 0 14px">
                    Stream the main feature live in the browser via FFmpeg, or download an .M3U playlist to open the full disc with menus in VLC / Kodi.
                  </p>
                  <div class="row wrap gap-sm" style="justify-content:center">
                    <button id="streamDvdBtn" class="btn btn-primary">Play Main Feature in Browser</button>
                    <a class="btn btn-secondary" href="/api/files/${f.id}/playlist.m3u">Open Full Disc (VLC / M3U)</a>
                    <button id="copyPathBtn" class="btn btn-secondary">Copy Path</button>
                  </div>
                </div>
              `}
            </div>
          ` : ""}

          <div class="panel" style="padding:0;overflow:hidden">
            <div class="subtabs">
              <button data-detail-tab="details" class="tab-btn ${state.detailTab === "details" ? "active" : ""}">Details</button>
              <button data-detail-tab="files" class="tab-btn ${state.detailTab === "files" ? "active" : ""}">File Info (${m.files.length})</button>
              <button data-detail-tab="edit" class="tab-btn ${state.detailTab === "edit" ? "active" : ""}">Edit &amp; Scrape</button>
            </div>
            <div class="subtab-panel">
              ${state.detailTab === "details" ? `
                <div class="stack gap-md">
                  <div>
                    <div class="muted small" style="font-weight:700;text-transform:uppercase;margin-bottom:6px">Description</div>
                    <p style="margin:0">${esc(m.summary || "No description yet. Click Re-Scrape or edit metadata manually.")}</p>
                  </div>

                  <div>
                    <div class="row justify-between" style="margin-bottom:10px">
                      <div class="muted small" style="font-weight:700;text-transform:uppercase">Cast &amp; Performers (${m.performers.length})</div>
                    </div>
                    ${m.performers.length ? `
                      <div class="cast-grid">
                        ${m.performers.map((p) => `
                          <div class="movie-card" style="position:relative">
                            <button type="button" data-remove-cast="${p.id}" title="Remove from this movie" style="position:absolute;top:6px;right:6px;z-index:2;width:24px;height:24px;border-radius:999px;border:1px solid rgba(255,255,255,.25);background:rgba(0,0,0,.72);color:#fff;cursor:pointer;font-size:14px;line-height:1">×</button>
                            <button type="button" data-open-performer="${p.id}" style="display:block;width:100%;background:none;border:none;padding:0;text-align:left;cursor:pointer;color:inherit">
                              ${portraitHtml(p)}
                              <div class="card-body">
                                <div class="card-title">${esc(p.name)}</div>
                                <div class="muted small">${esc(p.role || "Cast")}${p.age_at_movie ? ` · <strong style="color:var(--fg)">${p.age_at_movie} yo</strong>` : ""}</div>
                                ${(p.tags && p.tags.length) ? `<div class="row wrap gap-xs" style="margin-top:4px">${p.tags.map((t) => `<span class="badge" style="font-size:10.5px;padding:1px 6px">${esc(t)}</span>`).join("")}</div>` : ""}
                              </div>
                            </button>
                          </div>
                        `).join("")}
                      </div>
                    ` : `<p class="muted small">No performers linked yet.</p>`}
                    <form id="addCastForm" class="row wrap gap-xs" style="margin-top:12px">
                      <input id="addCastName" class="input flex-1" type="text" placeholder="Add performer name to cast..." required />
                      <input id="addCastRole" class="input" style="max-width:160px" type="text" placeholder="Role (opt)" />
                      <button type="submit" class="btn btn-secondary">+ Add to Cast</button>
                    </form>
                  </div>

                  <div>
                    <div class="muted small" style="font-weight:700;text-transform:uppercase;margin-bottom:8px">Tags</div>
                    <div class="row wrap gap-xs">
                      ${m.tags.length ? m.tags.map((t) => `<button class="chip" data-filter-tag="${esc(t)}"># ${esc(t)}</button>`).join("") : `<span class="muted small">No tags</span>`}
                    </div>
                  </div>
                </div>
              ` : state.detailTab === "files" ? `
                <div class="stack gap-sm">
                  ${m.files.map((file) => `
                    <div class="list-item">
                      <div class="stack gap-xs" style="min-width:0">
                        <div class="row wrap gap-xs">
                          ${file.disc_label ? `<span class="badge">${esc(file.disc_label)}</span>` : ""}
                          <span class="mono" style="word-break:break-all;font-weight:600">${esc(file.path)}</span>
                        </div>
                        <div class="muted small">
                          Size: <strong class="mono">${file.size_gb.toFixed(2)} GB</strong> · Ext: <strong class="mono">.${esc(file.ext)}</strong> · ${esc(file.detected_by)}
                          ${file.paired_file ? ` · Paired: <span class="mono">${esc(file.paired_file)}</span>` : ""}
                        </div>
                      </div>
                      <span class="${badgeClass(file.disc_type)}">${file.disc_type}</span>
                    </div>
                  `).join("")}
                </div>
              ` : `
                <form id="editMovieForm" class="stack gap-md">
                  <div class="grid-2 gap-sm">
                    <label class="field"><span>Title</span><input name="title" class="input" value="${esc(m.title)}" /></label>
                    <label class="field"><span>Year</span><input name="year" type="number" class="input" value="${m.year || ""}" /></label>
                    <label class="field"><span>Studio</span><input name="studio" class="input" value="${esc(m.studio)}" /></label>
                    <label class="field"><span>Director</span><input name="director" class="input" value="${esc(m.director)}" /></label>
                    <label class="field"><span>Runtime (min)</span><input name="runtime" type="number" class="input" value="${m.runtime || 0}" /></label>
                    <label class="field"><span>Tags (comma separated)</span><input name="tags" class="input" value="${esc(m.tags.join(", "))}" /></label>
                  </div>
                  <label class="field"><span>Poster / Cover URL</span><input name="poster_url" class="input mono" placeholder="https://..." value="${esc(m.poster_url)}" /></label>
                  <label class="field"><span>Description</span><textarea name="summary" rows="3" class="textarea">${esc(m.summary)}</textarea></label>
                  <div class="row gap-sm">
                    <button type="submit" class="btn btn-primary">Save Changes</button>
                    <button type="button" id="editScrapeBtn" class="btn btn-secondary">Scrape Now</button>
                  </div>
                </form>
              `}
            </div>
          </div>
        </div>

        <aside class="stack gap-md">
          <div class="panel" style="padding:0;overflow:hidden">
            ${posterHtml(m)}
            <div class="stack gap-xs" style="padding:14px">
              <div class="kv"><span class="kv-label">Rating</span><strong>${m.rating ? "★ " + Number(m.rating).toFixed(1) : "—"}</strong></div>
              <div class="kv"><span class="kv-label">Year</span><span>${m.year || "—"}</span></div>
              <div class="kv"><span class="kv-label">Runtime</span><span>${m.runtime ? m.runtime + " min" : "—"}</span></div>
              <div class="kv"><span class="kv-label">Studio</span><span>${esc(m.studio || "—")}</span></div>
              <div class="kv"><span class="kv-label">Director</span><span>${esc(m.director || "—")}</span></div>
              <div class="kv"><span class="kv-label">Best Format</span><span class="${badgeClass(st.best_format)}">${st.best_format}</span></div>
              <div class="kv"><span class="kv-label">Total Size</span><span class="mono">${st.total_size_gb.toFixed(2)} GB</span></div>
              <div class="kv divider-top pt-md" style="align-items:flex-start">
                <span class="kv-label">Sources</span>
                <div class="row wrap gap-xs" style="justify-content:flex-end">
                  ${(m.urls && m.urls.length)
                    ? m.urls.map((u) => `<a class="badge" href="${esc(u.url)}" target="_blank" rel="noopener noreferrer" title="${esc(u.url)}">${esc(u.label)} ↗</a>`).join("")
                    : scraperLinkHtml(m.scraper_source, m.scraper_id)}
                </div>
              </div>
              <form id="quickCoverForm" class="stack gap-xs divider-top pt-md">
                <span class="kv-label small">Set Cover by URL</span>
                <div class="row gap-xs">
                  <input id="quickCoverUrl" class="input flex-1 mono" style="font-size:11.5px" placeholder="https://.../cover.jpg" value="${esc(m.poster_url && m.poster_url.startsWith('http') ? m.poster_url : '')}" />
                  <button type="submit" class="btn btn-secondary" style="padding:6px 10px">Save</button>
                </div>
                <button type="button" id="openDdgCoverBtn" class="btn btn-secondary" style="width:100%">Search Cover Online</button>
              </form>
            </div>
          </div>
        </aside>
      </div>
    </div>`;
}

function renderPerformersView() {
  if (!state.performers.length) {
    return `<div class="empty"><h3>No performers yet</h3><p>Scrape a movie to automatically import its cast and portraits.</p></div>`;
  }
  return `
    <div class="poster-grid">
      ${state.performers.map((p) => `
        <button class="movie-card" data-open-performer="${p.id}">
          ${portraitHtml(p)}
          <div class="card-body">
            <div class="card-title">${esc(p.name)}</div>
            <div class="muted small">${esc(p.country || "—")} ${p.born ? "· " + esc(p.born.slice(0, 4)) : ""}</div>
            <div class="card-foot">
              <span>${p.movie_count} ${p.movie_count === 1 ? "movie" : "movies"}</span>
              <span>${p.dvd9} DVD9${p.dvd5 ? " · " + p.dvd5 + " DVD5" : ""}${p.mp4 ? " · " + p.mp4 + " MP4" : ""}</span>
            </div>
          </div>
        </button>`).join("")}
    </div>`;
}

function renderPerformerDetailView() {
  const p = state.selectedPerformer;
  if (!p) return renderPerformersView();
  return `
    <div class="stack gap-md">
      <div class="row wrap justify-between gap-sm divider-bottom">
        <div class="row gap-sm">
          <button id="backPerformersBtn" class="btn btn-secondary">← Back</button>
          <div>
            <h1 style="margin:0;font-size:20px">${esc(p.name)}</h1>
            <div class="muted small">${esc(p.country || "")} ${p.born ? "· Born " + esc(p.born) : ""} · ${p.movie_count} movies</div>
          </div>
        </div>
        <div class="row gap-sm">
          <button id="deletePerformerBtn" class="btn btn-danger">Delete</button>
          <button id="mergePerformerBtn" class="btn btn-secondary">Merge into…</button>
          <button id="scrapePerformerBtn" class="btn btn-primary">Scrape with…</button>
        </div>
      </div>

      <div class="performer-layout">
        <aside class="panel" style="padding:0;overflow:hidden">
          ${portraitHtml(p)}
          <div class="stack gap-xs" style="padding:14px">
            <div class="kv"><span class="kv-label">Born</span><span>${esc(p.born || "—")}</span></div>
            <div class="kv"><span class="kv-label">Country</span><span>${esc(p.country || "—")}</span></div>
            <div class="kv"><span class="kv-label">Height</span><span>${esc(p.height || "—")}</span></div>
            <div class="kv"><span class="kv-label">Gender</span><span>${esc(p.gender || "—")}</span></div>
            <div class="kv"><span class="kv-label">Aliases</span><span>${esc(p.aliases || "—")}</span></div>
            <div class="kv divider-top pt-md" style="align-items:flex-start">
              <span class="kv-label">Sources</span>
              <div class="row wrap gap-xs" style="justify-content:flex-end">
                ${(p.urls && p.urls.length)
                  ? p.urls.map((u) => `<a class="badge" href="${esc(u.url)}" target="_blank" rel="noopener noreferrer" title="${esc(u.url)}">${esc(u.label)} ↗</a>`).join("")
                  : scraperLinkHtml(p.scraper_source, p.scraper_id)}
              </div>
            </div>
            ${p.bio ? `<p class="muted small divider-top pt-md" style="margin:0">${esc(p.bio)}</p>` : ""}
            <div class="row wrap gap-xs divider-top pt-md">
              <span class="badge badge-dvd9">${p.dvd9} DVD9</span>
              <span class="badge badge-dvd5">${p.dvd5} DVD5</span>
              <span class="badge badge-mp4">${p.mp4} MP4</span>
            </div>
          </div>
        </aside>

        <div class="stack gap-md">
          <div class="subtabs" style="padding:0">
            <button data-perf-tab="movies" class="tab-btn ${state.perfDetailTab === "movies" ? "active" : ""}">Movies (${(p.movies || []).length})</button>
            <button data-perf-tab="edit" class="tab-btn ${state.perfDetailTab === "edit" ? "active" : ""}">Edit &amp; Scrape</button>
          </div>
          ${state.perfDetailTab === "movies" ? `
            <div class="poster-grid" style="grid-template-columns:repeat(auto-fill,minmax(160px,1fr))">
              ${(p.movies || []).map((m) => `
                <button class="movie-card" data-open-movie="${m.id}">
                  <div style="position:relative">
                    ${posterHtml(m)}
                    <div class="badges-tl"><span class="${badgeClass(m.status.best_format)}">${m.status.best_format}</span></div>
                  </div>
                  <div class="card-body">
                    <div class="card-title">${esc(m.title)}</div>
                    <div class="muted small">${m.year || "—"} ${m.role ? "· as " + esc(m.role) : ""}</div>
                  </div>
                </button>`).join("")}
            </div>
          ` : `
            <form id="editPerformerForm" class="panel stack gap-md">
              <div class="grid-2 gap-sm">
                <label class="field"><span>Name</span><input name="name" class="input" value="${esc(p.name)}" /></label>
                <label class="field"><span>Aliases</span><input name="aliases" class="input" value="${esc(p.aliases)}" /></label>
                <label class="field"><span>Birthdate</span><input name="born" class="input" value="${esc(p.born)}" /></label>
                <label class="field"><span>Country</span><input name="country" class="input" value="${esc(p.country)}" /></label>
                <label class="field"><span>Height</span><input name="height" class="input" value="${esc(p.height)}" /></label>
                <label class="field"><span>Gender</span><input name="gender" class="input" value="${esc(p.gender)}" /></label>
              </div>
              <label class="field"><span>Image URL</span><input name="image_url" class="input mono" placeholder="https://..." value="${esc(p.image_url)}" /></label>
              <label class="field"><span>Biography</span><textarea name="bio" rows="3" class="textarea">${esc(p.bio)}</textarea></label>
              <div class="row gap-sm">
                <button type="submit" class="btn btn-primary">Save Changes</button>
                <button type="button" id="editScrapePerformerBtn" class="btn btn-secondary">Scrape Now</button>
              </div>
            </form>
          `}
        </div>
      </div>
    </div>`;
}

function renderWishlistView() {
  if (!state.wishlist.length) {
    return `<div class="empty"><h3>Wishlist is empty</h3><p>Click <strong>+ Add Wishlist</strong> to search movies via your scrapers.</p></div>`;
  }
  return `
    <div class="table-wrap"><table>
      <thead><tr><th>Title</th><th>Year</th><th>Studio</th><th>Target</th><th>Priority</th><th>Notes</th><th class="right">Action</th></tr></thead>
      <tbody>
        ${state.wishlist.map((w) => `
          <tr>
            <td><strong>${esc(w.title)}</strong></td>
            <td class="muted">${w.year || "—"}</td>
            <td class="muted">${esc(w.studio || "—")}</td>
            <td><span class="${badgeClass(w.target_format === "DVD9" ? "DVD9" : "DVD5")}">${esc(w.target_format)}</span></td>
            <td><span class="${priorityClass(w.priority)}">${esc(w.priority)}</span></td>
            <td class="muted small">${esc(w.notes || "—")}</td>
            <td class="right"><button class="btn btn-secondary" data-del-wl="${w.id}">Remove</button></td>
          </tr>`).join("")}
      </tbody>
    </table></div>`;
}

function renderTagsView() {
  if (!state.tags.length) {
    return `<div class="empty"><h3>No tags yet</h3><p>Tags are automatically imported when you scrape movies.</p></div>`;
  }
  return `
    <div class="stack gap-md">
      <form id="mergeTagsForm" class="toolbar">
        <div class="row wrap gap-sm flex-1">
          <strong class="small">Merge Tags</strong>
          <select id="mergeTagSource" class="select">
            <option value="">Source tag…</option>
            ${state.tags.map((t) => `<option value="${esc(t.name)}">${esc(t.name)} (${t.count})</option>`).join("")}
          </select>
          <span class="muted small">→</span>
          <input id="mergeTagTarget" class="input" style="max-width:220px" placeholder="Target tag (e.g. Creampie)" required />
          <button type="submit" class="btn btn-primary">Merge</button>
        </div>
      </form>
      <div class="panel stack gap-md">
        <div class="row wrap gap-sm">
          ${state.tags.map((t) => `
            <span class="chip" style="padding-right:6px">
              <button type="button" data-filter-tag="${esc(t.name)}" style="background:none;border:none;padding:0;cursor:pointer;color:inherit"># ${esc(t.name)}</button>
              <span class="badge">${t.count}</span>
              <button type="button" data-del-tag="${esc(t.name)}" title="Delete tag" style="background:none;border:none;padding:0 3px;cursor:pointer;color:var(--muted);font-size:14px">×</button>
            </span>`).join("")}
        </div>
      </div>
    </div>`;
}

function renderTasksView() {
  const levels = ["ALL", "INFO", "WARN", "ERROR"];
  return `
    <div class="stack gap-md">
      <div class="panel stack gap-sm">
        <div class="row wrap justify-between gap-sm">
          <h2 style="margin:0;font-size:16px">Tasks</h2>
          <div class="row gap-sm">
            <button id="tasksRefreshBtn" class="btn btn-secondary">Refresh</button>
            <button id="tasksScanBtn" class="btn btn-primary">Scan Library</button>
          </div>
        </div>
        ${state.tasks.length ? `
          <div class="stack gap-xs">
            ${state.tasks.map((t) => `
              <div class="list-item">
                <div class="stack gap-xs">
                  <div class="row gap-xs">
                    <strong>#${t.id} ${esc(t.name)}</strong>
                    <span class="${t.status === "error" ? "badge badge-high" : (t.status === "running" ? "badge badge-mp4" : "badge badge-dvd9")}">${esc(t.status)}</span>
                  </div>
                  <div class="muted small">${esc(t.detail || "")}</div>
                </div>
                <span class="mono muted small">${esc(t.started_at)}</span>
              </div>`).join("")}
          </div>
        ` : `<div class="muted small">No tasks executed yet.</div>`}
      </div>

      <div class="panel stack gap-sm">
        <div class="row wrap justify-between gap-sm">
          <h2 style="margin:0;font-size:16px">Logs (${state.logs.length})</h2>
          <div class="row wrap gap-xs">
            ${levels.map((lv) => `<button data-log-level="${lv}" class="btn-pill ${state.logLevel === lv ? "active" : ""}">${lv}</button>`).join("")}
            <button id="clearLogsBtn" class="btn btn-secondary">Clear Logs</button>
          </div>
        </div>
        ${state.logs.length ? `
          <div class="table-wrap">
            <table>
              <thead><tr><th>Time</th><th>Level</th><th>Component</th><th>Message</th></tr></thead>
              <tbody>
                ${state.logs.map((e) => `
                  <tr>
                    <td class="mono muted small" style="white-space:nowrap">${esc(e.time)}</td>
                    <td><span class="${e.level === "ERROR" ? "badge badge-high" : (e.level === "WARN" ? "badge badge-mp4" : "badge")}">${esc(e.level)}</span></td>
                    <td class="mono small">${esc(e.component)}</td>
                    <td class="mono small" style="word-break:break-word">${esc(e.message)}</td>
                  </tr>`).join("")}
              </tbody>
            </table>
          </div>
        ` : `<div class="muted small">No log entries.</div>`}
      </div>
    </div>`;
}

function renderSettingsView() {
  const activeFolders = state.folders.filter((f) => f.enabled).length;
  return `
    <div class="grid-2">
      <!-- /media Subfolders -->
      <div class="panel stack gap-md">
        <div class="row justify-between wrap gap-sm">
          <div>
            <h2 style="margin:0;font-size:16px">Library Folders (<span class="mono">${esc(state.mediaDir)}</span>)</h2>
            <p class="muted small" style="margin:2px 0 0">Only checked subfolders are scanned.</p>
          </div>
          <span class="badge">${activeFolders} / ${state.folders.length} active</span>
        </div>

        <div class="stack gap-xs">
          ${state.folders.length ? state.folders.map((f) => `
            <div class="list-item ${f.enabled ? "" : "excluded"}">
              <label class="row gap-sm" style="cursor:pointer;min-width:0;flex:1">
                <input type="checkbox" data-toggle-folder="${f.id}" ${f.enabled ? "checked" : ""} />
                <div style="min-width:0">
                  <div class="mono folder-path" style="font-size:12.5px;word-break:break-all">${esc(f.path)}</div>
                  <div class="muted small">${esc(f.label)} · ${f.enabled ? f.last_file_count + " files" : "Excluded"}</div>
                </div>
              </label>
              <button class="icon-btn" data-del-folder="${f.id}" title="Remove">×</button>
            </div>`).join("") : `<div class="muted small">No folders added yet. Click <strong>Browse /media</strong> below.</div>`}
        </div>

        <form id="addFolderForm" class="row wrap gap-sm">
          <input id="newFolderPath" class="input flex-1 mono" type="text" placeholder="/media/movies/dvd" />
          <select id="newFolderLabel" class="select">
            <option value="Mixed">Mixed</option>
            <option value="DVD Images">DVD Images</option>
            <option value="MP4">MP4</option>
          </select>
          <button type="submit" class="btn btn-primary">+ Add</button>
          <button type="button" id="openFolderBrowserBtn" class="btn btn-secondary">Browse /media</button>
        </form>
      </div>

      <!-- Scrapers & External Sources -->
      <div class="panel stack gap-md">
        <div class="row justify-between wrap gap-sm">
          <div>
            <h2 style="margin:0;font-size:16px">Scrapers &amp; External Sources</h2>
            <p class="muted small" style="margin:2px 0 0">Drop YAML scrapers into <span class="mono">${esc(state.scrapersDir)}</span> or add GraphQL / CLI endpoints.</p>
          </div>
          <span class="badge">${state.scrapers.filter((s) => s.enabled).length} enabled</span>
        </div>

        <div class="row gap-sm">
          <input id="scraperTestQueryInput" class="input flex-1" type="text" value="${esc(state.scraperTestQuery)}" placeholder="Test query (e.g. 5 guy cream pie 10)" />
        </div>

        <div class="stack gap-xs">
          ${state.scrapers.map((s) => `
            <div class="list-item">
              <div class="stack gap-xs" style="min-width:0;flex:1">
                <div class="row wrap gap-xs">
                  <input type="checkbox" data-toggle-scraper="${s.id}" ${s.enabled ? "checked" : ""} />
                  <strong>${esc(s.name)}</strong>
                  <span class="badge">${esc(s.type)}</span>
                  <select class="select" data-scraper-scope="${s.id}" style="min-width:110px;padding:3px 6px;font-size:11.5px" title="Scraper scope">
                    <option value="both" ${(s.scope || "both") === "both" ? "selected" : ""}>Movies + Performers</option>
                    <option value="movies" ${s.scope === "movies" ? "selected" : ""}>Movies only</option>
                    <option value="performers" ${s.scope === "performers" ? "selected" : ""}>Performers only</option>
                  </select>
                </div>
                <div class="mono muted small" style="word-break:break-all">${esc(s.source)}</div>
                ${s.builtin ? `
                  <div class="row gap-xs" style="margin-top:4px">
                    <input type="password" class="input" data-scraper-key="${s.id}" placeholder="${s.has_api_key ? "API key saved (paste to replace)" : "Paste API key..."}" />
                    <button type="button" class="btn btn-secondary" data-save-key="${s.id}">Save Key</button>
                  </div>
                ` : ""}
              </div>
              <div class="row gap-xs">
                <button type="button" class="btn btn-secondary" data-test-scraper="${s.id}">Test</button>
                ${!s.builtin ? `<button type="button" class="icon-btn" data-del-scraper="${s.id}" title="Remove">×</button>` : ""}
              </div>
            </div>`).join("")}
        </div>

        ${state.scraperTestResult ? `
          <div class="list-item" style="border-color:${state.scraperTestResult.ok ? "var(--dvd9-bd)" : "var(--danger-bd)"}">
            <div class="stack gap-xs">
              <strong style="color:${state.scraperTestResult.ok ? "var(--dvd9-fg)" : "var(--danger-fg)"}">
                ${state.scraperTestResult.ok ? "Scraper Test Passed" : "Scraper Test Failed"} (${state.scraperTestResult.elapsed_ms || 0} ms)
              </strong>
              <span class="mono small">${esc(state.scraperTestResult.match || state.scraperTestResult.error || "")}</span>
              ${state.scraperTestResult.details ? `<span class="muted small">${esc(state.scraperTestResult.details)}</span>` : ""}
            </div>
            <button id="clearTestBtn" class="icon-btn">×</button>
          </div>` : ""}

        <form id="addScraperForm" class="stack gap-sm divider-top pt-md">
          <strong class="small">Add External Scraper</strong>
          <div class="grid-2 gap-sm">
            <input id="newScraperName" class="input" required placeholder="Scraper Name" />
            <select id="newScraperType" class="select" style="width:100%">
              <option value="YAML">YAML (Stash-compatible)</option>
              <option value="Stash-Box">Stash-Box GraphQL</option>
              <option value="External CLI">External Script / CLI</option>
              <option value="JSON API">HTTP JSON API</option>
            </select>
          </div>
          <div class="row wrap gap-sm">
            <input id="newScraperSource" class="input flex-1 mono" required placeholder="/config/scrapers/my.yml or https://..." />
            <input id="newScraperKey" class="input" style="max-width:160px" placeholder="API Key (opt)" />
            <button type="submit" class="btn btn-primary">+ Add</button>
          </div>
        </form>
      </div>

      <!-- GitHub Scraper Repositories -->
      <div class="panel stack gap-md" style="grid-column: 1 / -1">
        <div class="row wrap justify-between gap-sm">
          <div>
            <h2 style="margin:0;font-size:16px">GitHub Scraper Repositories</h2>
            <p class="muted small" style="margin:2px 0 0">Browse, install, and update YAML scrapers from GitHub repositories directly into <span class="mono">${esc(state.scrapersDir)}</span>.</p>
          </div>
        </div>

        <div class="stack gap-xs">
          ${state.scraperRepos.map((r) => `
            <div class="list-item">
              <div class="stack gap-xs" style="min-width:0;flex:1">
                <div class="row wrap gap-xs">
                  <strong>${esc(r.name)}</strong>
                  ${r.update_available ? `<span class="badge badge-mp4">Update available</span>` : (r.remote_commit ? `<span class="badge badge-dvd9">Up to date</span>` : "")}
                </div>
                <div class="mono muted small" style="word-break:break-all">${esc(r.url)}</div>
                <div class="muted small">
                  Branch: <span class="mono">${esc(r.branch)}</span>
                  ${r.local_commit ? ` · Installed: <span class="mono">${esc(r.local_commit)}</span>` : ""}
                  ${r.remote_commit ? ` · Latest: <span class="mono">${esc(r.remote_commit)}</span>` : ""}
                </div>
              </div>
              <div class="row wrap gap-xs">
                <button type="button" class="btn btn-secondary" data-check-repo="${r.id}">Check Updates</button>
                <button type="button" class="btn btn-primary" data-browse-repo="${r.id}">Browse &amp; Install</button>
                <button type="button" class="icon-btn" data-del-repo="${r.id}" title="Remove repository">×</button>
              </div>
            </div>`).join("")}
        </div>

        <form id="addRepoForm" class="row wrap gap-sm divider-top pt-md">
          <input id="newRepoUrl" class="input flex-1 mono" required placeholder="https://github.com/stashapp/CommunityScrapers/tree/master/scrapers" />
          <button type="submit" class="btn btn-secondary">+ Add Repository</button>
        </form>
      </div>

      <!-- Danger Zone: Clear Database -->
      <div class="panel stack gap-sm" style="grid-column: 1 / -1; border-color: var(--danger-bd)">
        <div class="row wrap justify-between gap-sm">
          <div>
            <h2 style="margin:0;font-size:16px;color:var(--danger-fg)">Clear Database</h2>
            <p class="muted small" style="margin:2px 0 0">Delete all movies, performers, wishlist items, and downloaded images in <span class="mono">/config/posters</span> and <span class="mono">/config/performers</span>.</p>
          </div>
          <button type="button" id="openClearDbBtn" class="btn btn-danger">Clear Database</button>
        </div>
      </div>
    </div>`;
}

// ---------- Main Render & Events ----------
function render() {
  document.querySelectorAll(".tab-btn[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.tab));
  const out = document.getElementById("tabContent");
  if (state.selectedMovie) out.innerHTML = renderMovieDetailView();
  else if (state.selectedPerformer) out.innerHTML = renderPerformerDetailView();
  else if (state.tab === "movies") out.innerHTML = renderMoviesView();
  else if (state.tab === "wishlist") out.innerHTML = renderWishlistView();
  else if (state.tab === "performers") out.innerHTML = renderPerformersView();
  else if (state.tab === "tags") out.innerHTML = renderTagsView();
  else if (state.tab === "tasks") out.innerHTML = renderTasksView();
  else if (state.tab === "settings") out.innerHTML = renderSettingsView();
  bindEvents();
}

function bindEvents() {
  // Movies filters, pagination & multi-select
  document.querySelectorAll("[data-fmt]").forEach((b) => (b.onclick = () => { state.format = b.dataset.fmt; state.page = 1; loadCurrentTab(); }));
  const orgSel = document.getElementById("orgSelect");
  if (orgSel) orgSel.onchange = (e) => { state.organized = e.target.value; state.page = 1; loadCurrentTab(); };
  const extSel = document.getElementById("extSelect");
  if (extSel) extSel.onchange = (e) => { state.ext = e.target.value; state.page = 1; loadCurrentTab(); };
  const sortSel = document.getElementById("sortSelect");
  if (sortSel) sortSel.onchange = (e) => { state.sort = e.target.value; state.page = 1; loadCurrentTab(); };
  const perPageSel = document.getElementById("perPageSelect");
  if (perPageSel) perPageSel.onchange = (e) => { state.perPage = Number(e.target.value); state.page = 1; render(); };
  const prevBtn = document.getElementById("prevPageBtn");
  if (prevBtn) prevBtn.onclick = () => { if (state.page > 1) { state.page--; render(); window.scrollTo({ top: 0, behavior: "smooth" }); } };
  const nextBtn = document.getElementById("nextPageBtn");
  if (nextBtn) nextBtn.onclick = () => {
    const maxP = Math.max(1, Math.ceil(state.movies.length / state.perPage));
    if (state.page < maxP) { state.page++; render(); window.scrollTo({ top: 0, behavior: "smooth" }); }
  };
  const toggleSelMode = document.getElementById("toggleSelectModeBtn");
  if (toggleSelMode) toggleSelMode.onclick = () => {
    state.selectMode = !state.selectMode;
    if (!state.selectMode) state.selectedIds.clear();
    render();
  };
  const selAllPage = document.getElementById("selAllPageBtn");
  if (selAllPage) selAllPage.onclick = () => {
    const startIdx = (state.page - 1) * state.perPage;
    state.movies.slice(startIdx, startIdx + state.perPage).forEach((m) => state.selectedIds.add(m.id));
    render();
  };
  const selClear = document.getElementById("selClearBtn");
  if (selClear) selClear.onclick = () => { state.selectedIds.clear(); render(); };
  const bulkOrg = async (val) => {
    const ids = [...state.selectedIds];
    if (!ids.length) return;
    try {
      await api("/api/movies/bulk-organized", { method: "POST", body: JSON.stringify({ ids, organized: val }) });
      toast(`${ids.length} movie(s) marked ${val ? "Organized" : "Unorganized"}`);
      state.selectedIds.clear();
      loadCurrentTab();
    } catch (e) { toast(e.message); }
  };
  const bulkOrgYes = document.getElementById("bulkOrgYesBtn");
  if (bulkOrgYes) bulkOrgYes.onclick = () => bulkOrg(true);
  const bulkOrgNo = document.getElementById("bulkOrgNoBtn");
  if (bulkOrgNo) bulkOrgNo.onclick = () => bulkOrg(false);
  const bulkIdentify = document.getElementById("bulkIdentifyBtn");
  if (bulkIdentify) bulkIdentify.onclick = async () => {
    const ids = [...state.selectedIds];
    if (!ids.length) return;
    try {
      const res = await api("/api/movies/identify", { method: "POST", body: JSON.stringify({ ids }) });
      toast(`Identify started for ${res.queued} movie(s) — check Tasks & Logs`);
      state.selectMode = false;
      state.selectedIds.clear();
      render();
    } catch (e) { toast(e.message); }
  };

  const vg = document.getElementById("viewGridBtn");
  if (vg) vg.onclick = () => { state.viewMode = "grid"; render(); };
  const vt = document.getElementById("viewTableBtn");
  if (vt) vt.onclick = () => { state.viewMode = "table"; render(); };
  document.querySelectorAll("[data-clear]").forEach((b) => (b.onclick = () => {
    if (b.dataset.clear === "tag") state.tagFilter = "";
    if (b.dataset.clear === "performer") state.performerFilter = "";
    state.page = 1;
    loadCurrentTab();
  }));

  const pushHistory = () => {
    if (state.selectedMovie) {
      state.navHistory.push({ view: "movie", id: state.selectedMovie.id, detailTab: state.detailTab });
    } else if (state.selectedPerformer) {
      state.navHistory.push({ view: "performer", id: state.selectedPerformer.id, perfDetailTab: state.perfDetailTab });
    } else {
      state.navHistory.push({ view: "tab", tab: state.tab });
    }
  };

  const goBack = async () => {
    const prev = state.navHistory.pop();
    if (!prev || prev.view === "tab") {
      state.selectedMovie = null;
      state.selectedPerformer = null;
      state.tab = (prev && prev.tab) || state.tab || "movies";
      await loadCurrentTab();
      return;
    }
    try {
      if (prev.view === "movie") {
        state.selectedPerformer = null;
        state.selectedMovie = await api(`/api/movies/${prev.id}`);
        state.detailTab = prev.detailTab || "details";
      } else if (prev.view === "performer") {
        state.selectedMovie = null;
        state.selectedPerformer = await api(`/api/performers/${prev.id}`);
        state.perfDetailTab = prev.perfDetailTab || "movies";
      }
      render();
    } catch (e) {
      state.selectedMovie = null;
      state.selectedPerformer = null;
      loadCurrentTab();
    }
  };

  // Open Movie / Performer (respects multi-select mode in Movies grid)
  document.querySelectorAll("[data-open-movie]").forEach((el) => (el.onclick = async () => {
    const mid = Number(el.dataset.openMovie);
    if (state.selectMode && !state.selectedMovie && !state.selectedPerformer && state.tab === "movies") {
      if (state.selectedIds.has(mid)) state.selectedIds.delete(mid);
      else state.selectedIds.add(mid);
      render();
      return;
    }
    try {
      pushHistory();
      state.selectedPerformer = null;
      state.selectedMovie = await api(`/api/movies/${mid}`);
      state.selectedFileIdx = 0;
      state.detailTab = "details";
      state.streamDvdActive = false;
      state.dvdSeekSec = 0;
      render();
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) { toast(e.message); }
  }));
  document.querySelectorAll("[data-open-performer]").forEach((el) => (el.onclick = async () => {
    try {
      pushHistory();
      state.selectedMovie = null;
      state.selectedPerformer = await api(`/api/performers/${el.dataset.openPerformer}`);
      state.perfDetailTab = "movies";
      render();
      window.scrollTo({ top: 0, behavior: "smooth" });
    } catch (e) { toast(e.message); }
  }));

  // Movie detail controls
  const backM = document.getElementById("backMoviesBtn");
  if (backM) backM.onclick = goBack;
  const toggleOrgBtn = document.getElementById("toggleOrganizedBtn");
  if (toggleOrgBtn) toggleOrgBtn.onclick = async () => {
    const next = !state.selectedMovie.organized;
    try {
      state.selectedMovie = await api(`/api/movies/${state.selectedMovie.id}`, {
        method: "PATCH",
        body: JSON.stringify({ organized: next }),
      });
      toast(next ? "Marked as Organized" : "Marked as Unorganized");
      render();
    } catch (e) { toast(e.message); }
  };
  document.querySelectorAll("[data-select-file]").forEach((b) => (b.onclick = () => {
    state.selectedFileIdx = Number(b.dataset.selectFile);
    state.streamDvdActive = false;
    state.dvdSeekSec = 0;
    render();
  }));
  document.querySelectorAll("[data-detail-tab]").forEach((b) => (b.onclick = () => { state.detailTab = b.dataset.detailTab; render(); }));
  const streamDvd = document.getElementById("streamDvdBtn");
  if (streamDvd) streamDvd.onclick = () => { state.streamDvdActive = true; state.dvdSeekSec = 0; render(); };
  const dvdSeekRange = document.getElementById("dvdSeekRange");
  if (dvdSeekRange) {
    dvdSeekRange.oninput = (e) => {
      const readout = document.getElementById("dvdSeekReadout");
      if (readout) readout.textContent = fmtTime(Number(e.target.value));
    };
    dvdSeekRange.onchange = (e) => {
      state.dvdSeekSec = Number(e.target.value);
      render();
    };
  }
  document.querySelectorAll("[data-dvd-jump]").forEach((btn) => (btn.onclick = () => {
    const m = state.selectedMovie;
    const maxDur = (m && m.runtime > 0 ? m.runtime * 60 : 5400);
    state.dvdSeekSec = Math.max(0, Math.min(maxDur - 5, state.dvdSeekSec + Number(btn.dataset.dvdJump)));
    render();
  }));
  const copyPath = document.getElementById("copyPathBtn");
  if (copyPath) copyPath.onclick = () => {
    const f = state.selectedMovie.files[state.selectedFileIdx];
    navigator.clipboard?.writeText(f.path).catch(() => {});
    toast(`Copied: ${f.path}`);
  };
  const scrapeMovie = () => openScrapeModal("movie", state.selectedMovie);
  const smBtn = document.getElementById("scrapeMovieBtn");
  if (smBtn) smBtn.onclick = scrapeMovie;
  const esmBtn = document.getElementById("editScrapeBtn");
  if (esmBtn) esmBtn.onclick = scrapeMovie;
  const movieToWl = document.getElementById("movieToWishlistBtn");
  if (movieToWl) movieToWl.onclick = async () => {
    const m = state.selectedMovie;
    try {
      await api("/api/wishlist", {
        method: "POST",
        body: JSON.stringify({
          title: m.title,
          year: m.year,
          studio: m.studio,
          target_format: m.status.has_dvd5 ? "DVD9" : "Any DVD",
          priority: m.status.has_dvd5 ? "Low" : "High",
          notes: m.status.has_dvd5 ? "Upgrade DVD5 to DVD9" : "Missing full DVD image",
        }),
      });
      toast(`Added "${m.title}" to Wishlist`);
    } catch (e) { toast(e.message); }
  };
  const editMovieForm = document.getElementById("editMovieForm");
  if (editMovieForm) editMovieForm.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(editMovieForm);
    try {
      state.selectedMovie = await api(`/api/movies/${state.selectedMovie.id}`, {
        method: "PATCH",
        body: JSON.stringify({
          title: fd.get("title"),
          year: fd.get("year") ? Number(fd.get("year")) : null,
          studio: fd.get("studio"),
          director: fd.get("director"),
          runtime: Number(fd.get("runtime") || 0),
          summary: fd.get("summary"),
          poster_url: fd.get("poster_url") || "",
          tags: String(fd.get("tags") || "").split(",").map((t) => t.trim()).filter(Boolean),
        }),
      });
      toast("Movie saved");
      render();
    } catch (err) { toast(err.message); }
  };

  const quickCoverForm = document.getElementById("quickCoverForm");
  if (quickCoverForm) quickCoverForm.onsubmit = async (e) => {
    e.preventDefault();
    const url = document.getElementById("quickCoverUrl").value.trim();
    if (!url) return;
    try {
      state.selectedMovie = await api(`/api/movies/${state.selectedMovie.id}/cover-from-url`, {
        method: "POST",
        body: JSON.stringify({ url }),
      });
      toast("Cover image downloaded and updated");
      render();
    } catch (dlErr) {
      try {
        state.selectedMovie = await api(`/api/movies/${state.selectedMovie.id}`, {
          method: "PATCH",
          body: JSON.stringify({ poster_url: url }),
        });
        toast("Cover URL updated (could not cache locally)");
        render();
      } catch (err) { toast(err.message); }
    }
  };

  const openDdgBtn = document.getElementById("openDdgCoverBtn");
  if (openDdgBtn) openDdgBtn.onclick = () => {
    const m = state.selectedMovie;
    document.getElementById("ddgQueryInput").value = sanitizeQuery(m.title);
    document.getElementById("ddgModal").classList.remove("hidden");
    runDdgSearch();
  };

  document.querySelectorAll("[data-remove-cast]").forEach((btn) => (btn.onclick = async (e) => {
    e.stopPropagation();
    try {
      state.selectedMovie = await api(`/api/movies/${state.selectedMovie.id}/performers/${btn.dataset.removeCast}`, { method: "DELETE" });
      toast("Removed performer from cast");
      render();
    } catch (err) { toast(err.message); }
  }));

  const addCastForm = document.getElementById("addCastForm");
  if (addCastForm) addCastForm.onsubmit = async (e) => {
    e.preventDefault();
    const name = document.getElementById("addCastName").value.trim();
    const role = document.getElementById("addCastRole").value.trim();
    if (!name) return;
    try {
      state.selectedMovie = await api(`/api/movies/${state.selectedMovie.id}/performers`, {
        method: "POST",
        body: JSON.stringify({ name, role }),
      });
      toast(`Added "${name}" to cast`);
      render();
    } catch (err) { toast(err.message); }
  };

  // Performer detail controls
  const backP = document.getElementById("backPerformersBtn");
  if (backP) backP.onclick = goBack;
  const delPBtn = document.getElementById("deletePerformerBtn");
  if (delPBtn) delPBtn.onclick = async () => {
    const p = state.selectedPerformer;
    if (!p || !confirm(`Delete performer "${p.name}" from the database?`)) return;
    try {
      await api(`/api/performers/${p.id}`, { method: "DELETE" });
      toast(`Deleted performer "${p.name}"`);
      goBack();
    } catch (err) { toast(err.message); }
  };
  const mergePBtn = document.getElementById("mergePerformerBtn");
  if (mergePBtn) mergePBtn.onclick = () => openMergePerformerModal();
  document.querySelectorAll("[data-perf-tab]").forEach((b) => (b.onclick = () => { state.perfDetailTab = b.dataset.perfTab; render(); }));
  const scrapePerf = () => openScrapeModal("performer", state.selectedPerformer);
  const spBtn = document.getElementById("scrapePerformerBtn");
  if (spBtn) spBtn.onclick = scrapePerf;
  const espBtn = document.getElementById("editScrapePerformerBtn");
  if (espBtn) espBtn.onclick = scrapePerf;
  const editPerfForm = document.getElementById("editPerformerForm");
  if (editPerfForm) editPerfForm.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(editPerfForm);
    try {
      state.selectedPerformer = await api(`/api/performers/${state.selectedPerformer.id}`, {
        method: "PATCH",
        body: JSON.stringify(Object.fromEntries(fd.entries())),
      });
      toast("Performer saved");
      render();
    } catch (err) { toast(err.message); }
  };

  // Tasks & Logs controls
  document.querySelectorAll("[data-log-level]").forEach((b) => (b.onclick = () => { state.logLevel = b.dataset.logLevel; loadCurrentTab(); }));
  const trBtn = document.getElementById("tasksRefreshBtn");
  if (trBtn) trBtn.onclick = loadCurrentTab;
  const tsBtn = document.getElementById("tasksScanBtn");
  if (tsBtn) tsBtn.onclick = () => document.getElementById("scanBtn").click();
  const clBtn = document.getElementById("clearLogsBtn");
  if (clBtn) clBtn.onclick = async () => { await api("/api/logs", { method: "DELETE" }); toast("Logs cleared"); loadCurrentTab(); };

  // Tags filter, delete & merge
  document.querySelectorAll("[data-filter-tag]").forEach((b) => (b.onclick = () => {
    state.selectedMovie = null;
    state.selectedPerformer = null;
    state.tagFilter = b.dataset.filterTag;
    state.tab = "movies";
    loadCurrentTab();
  }));
  document.querySelectorAll("[data-del-tag]").forEach((b) => (b.onclick = async (e) => {
    e.stopPropagation();
    const name = b.dataset.delTag;
    if (!confirm(`Delete tag "${name}" from all movies?`)) return;
    try {
      const res = await api("/api/tags/delete", { method: "POST", body: JSON.stringify({ name }) });
      toast(`Deleted tag "${name}" from ${res.updated} movie(s)`);
      loadCurrentTab();
    } catch (err) { toast(err.message); }
  }));
  const mergeTagsForm = document.getElementById("mergeTagsForm");
  if (mergeTagsForm) mergeTagsForm.onsubmit = async (e) => {
    e.preventDefault();
    const source = document.getElementById("mergeTagSource").value;
    const target = document.getElementById("mergeTagTarget").value.trim();
    if (!source || !target) return;
    try {
      const res = await api("/api/tags/merge", { method: "POST", body: JSON.stringify({ source, target }) });
      toast(`Merged "${source}" → "${target}" across ${res.updated} movie(s)`);
      loadCurrentTab();
    } catch (err) { toast(err.message); }
  };

  // Wishlist delete
  document.querySelectorAll("[data-del-wl]").forEach((b) => (b.onclick = async () => {
    await api(`/api/wishlist/${b.dataset.delWl}`, { method: "DELETE" });
    toast("Removed from Wishlist");
    loadCurrentTab();
  }));

  // Settings: folders
  document.querySelectorAll("[data-toggle-folder]").forEach((chk) => (chk.onchange = async () => {
    await api(`/api/folders/${chk.dataset.toggleFolder}`, { method: "PATCH", body: JSON.stringify({ enabled: chk.checked }) });
    loadCurrentTab();
  }));
  document.querySelectorAll("[data-del-folder]").forEach((b) => (b.onclick = async () => {
    await api(`/api/folders/${b.dataset.delFolder}`, { method: "DELETE" });
    loadCurrentTab();
  }));
  const addFolderForm = document.getElementById("addFolderForm");
  if (addFolderForm) addFolderForm.onsubmit = async (e) => {
    e.preventDefault();
    const path = document.getElementById("newFolderPath").value.trim();
    const label = document.getElementById("newFolderLabel").value;
    if (!path) return;
    await api("/api/folders", { method: "POST", body: JSON.stringify({ path, label }) });
    toast(`Added ${path}`);
    loadCurrentTab();
  };
  const openFb = document.getElementById("openFolderBrowserBtn");
  if (openFb) openFb.onclick = () => openFolderBrowser(state.mediaDir);

  // Settings: scrapers
  document.querySelectorAll("[data-toggle-scraper]").forEach((chk) => (chk.onchange = async () => {
    await api(`/api/scrapers/${chk.dataset.toggleScraper}`, { method: "PATCH", body: JSON.stringify({ enabled: chk.checked }) });
    loadCurrentTab();
  }));
  document.querySelectorAll("[data-scraper-scope]").forEach((sel) => (sel.onchange = async () => {
    await api(`/api/scrapers/${sel.dataset.scraperScope}`, { method: "PATCH", body: JSON.stringify({ scope: sel.value }) });
    toast(`Scraper scope set to: ${sel.value}`);
    loadCurrentTab();
  }));
  document.querySelectorAll("[data-save-key]").forEach((btn) => (btn.onclick = async () => {
    const id = btn.dataset.saveKey;
    const val = document.querySelector(`[data-scraper-key="${id}"]`).value.trim();
    await api(`/api/scrapers/${id}`, { method: "PATCH", body: JSON.stringify({ api_key: val }) });
    toast("API key saved");
    loadCurrentTab();
  }));
  const testQueryInp = document.getElementById("scraperTestQueryInput");
  if (testQueryInp) testQueryInp.oninput = (e) => { state.scraperTestQuery = e.target.value; };
  document.querySelectorAll("[data-test-scraper]").forEach((btn) => (btn.onclick = async () => {
    const q = (state.scraperTestQuery || "Heat").trim() || "Heat";
    try {
      state.scraperTestResult = await api(`/api/scrapers/${btn.dataset.testScraper}/test`, { method: "POST", body: JSON.stringify({ query: q }) });
    } catch (e) {
      state.scraperTestResult = { ok: false, error: e.message };
    }
    render();
  }));
  // Settings: GitHub scraper repositories
  document.querySelectorAll("[data-check-repo]").forEach((btn) => (btn.onclick = async () => {
    try {
      const res = await api(`/api/scraper-repos/${btn.dataset.checkRepo}/check`, { method: "POST", body: "{}" });
      toast(res.update_available ? `Update available (${res.remote_commit})` : `Checked: latest commit ${res.remote_commit || "ok"}`);
      loadCurrentTab();
    } catch (e) { toast(e.message); }
  }));
  document.querySelectorAll("[data-browse-repo]").forEach((btn) => (btn.onclick = () => openRepoModal(Number(btn.dataset.browseRepo))));
  document.querySelectorAll("[data-del-repo]").forEach((btn) => (btn.onclick = async () => {
    await api(`/api/scraper-repos/${btn.dataset.delRepo}`, { method: "DELETE" });
    toast("Repository removed");
    loadCurrentTab();
  }));
  const addRepoForm = document.getElementById("addRepoForm");
  if (addRepoForm) addRepoForm.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/scraper-repos", { method: "POST", body: JSON.stringify({ url: document.getElementById("newRepoUrl").value.trim() }) });
      toast("GitHub repository added");
      loadCurrentTab();
    } catch (err) { toast(err.message); }
  };

  const openClearDb = document.getElementById("openClearDbBtn");
  if (openClearDb) openClearDb.onclick = () => {
    document.getElementById("clearIncludeConfig").checked = false;
    document.getElementById("clearDbModal").classList.remove("hidden");
  };
  const clearTest = document.getElementById("clearTestBtn");
  if (clearTest) clearTest.onclick = () => { state.scraperTestResult = null; render(); };
  document.querySelectorAll("[data-del-scraper]").forEach((btn) => (btn.onclick = async () => {
    await api(`/api/scrapers/${btn.dataset.delScraper}`, { method: "DELETE" });
    toast("Scraper removed");
    loadCurrentTab();
  }));
  const addScraperForm = document.getElementById("addScraperForm");
  if (addScraperForm) addScraperForm.onsubmit = async (e) => {
    e.preventDefault();
    try {
      await api("/api/scrapers", {
        method: "POST",
        body: JSON.stringify({
          name: document.getElementById("newScraperName").value.trim(),
          type: document.getElementById("newScraperType").value,
          source: document.getElementById("newScraperSource").value.trim(),
          api_key: document.getElementById("newScraperKey").value.trim(),
        }),
      });
      toast("External scraper added");
      loadCurrentTab();
    } catch (err) { toast(err.message); }
  };
}

// ---------- Wishlist Live Search Modal ----------
async function runWishlistSearch() {
  const q = document.getElementById("wlSearchInput").value.trim();
  const scraper = document.getElementById("wlScraperSelect").value;
  const box = document.getElementById("wlSearchResults");
  if (!q) {
    box.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px;text-align:center">Type a movie title to search your enabled scrapers.</div>`;
    return;
  }
  box.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px;text-align:center">Searching scrapers...</div>`;
  try {
    const data = await api(`/api/scrapers/search?q=${encodeURIComponent(q)}&scraper=${encodeURIComponent(scraper)}`);
    state.wlResults = data.items || [];
    if (!state.wlResults.length) {
      box.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px;text-align:center">No scraper matches (verify API keys in Scraper &amp; Scan, or enter details manually below).</div>`;
      return;
    }
    box.innerHTML = state.wlResults.map((r, i) => `
      <button type="button" class="wl-card ${state.wlSelected && state.wlSelected.scraper_id === r.scraper_id && state.wlSelected.scraper_source === r.scraper_source ? "selected" : ""}" data-pick-wl="${i}">
        <div class="wl-thumb">${r.poster_url ? `<img src="${esc(r.poster_url)}" alt="" />` : esc((r.title || "?").slice(0, 2).toUpperCase())}</div>
        <div style="min-width:0;flex:1">
          <div style="font-weight:700;font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(r.title)}</div>
          <div class="muted small">${r.year || "—"} ${r.studio ? "· " + esc(r.studio) : ""}</div>
          <span class="badge" style="margin-top:4px">${esc(r.scraper_source)}</span>
        </div>
      </button>`).join("");
    box.querySelectorAll("[data-pick-wl]").forEach((b) => (b.onclick = () => {
      state.wlSelected = state.wlResults[Number(b.dataset.pickWl)];
      renderSelectedWl();
      runWishlistSearch();
    }));
  } catch (e) {
    box.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px;text-align:center">${esc(e.message)}</div>`;
  }
}

function renderSelectedWl() {
  const el = document.getElementById("wlSelectedPreview");
  const s = state.wlSelected;
  if (!s) { el.classList.add("hidden"); el.innerHTML = ""; return; }
  el.classList.remove("hidden");
  el.innerHTML = `
    <div class="wl-thumb">${s.poster_url ? `<img src="${esc(s.poster_url)}" alt="" />` : esc((s.title || "?").slice(0, 2).toUpperCase())}</div>
    <div class="flex-1" style="min-width:0">
      <strong>${esc(s.title)}</strong> <span class="muted">(${s.year || "—"})</span>
      <div class="muted small">${esc(s.studio || "")} · ${esc(s.scraper_source)} ${esc(s.scraper_id || "")}</div>
    </div>
    <button type="button" id="clearWlSel" class="icon-btn">×</button>`;
  document.getElementById("clearWlSel").onclick = () => { state.wlSelected = null; renderSelectedWl(); };
}

// ---------- /media Folder Browser Modal ----------
async function openFolderBrowser(path) {
  const modal = document.getElementById("folderBrowserModal");
  modal.classList.remove("hidden");
  const data = await api(`/api/folders/browse?path=${encodeURIComponent(path)}`);
  state.fbRoot = data.root;
  state.fbCurrentPath = data.path;
  document.getElementById("fbCurrentPath").textContent = data.path;
  const list = document.getElementById("fbList");
  list.innerHTML = data.dirs.length
    ? data.dirs.map((d) => `<button type="button" class="fb-row" data-fb-dir="${esc(d.path)}">📁 ${esc(d.name)}</button>`).join("")
    : `<div class="muted small" style="padding:12px">No subfolders here.</div>`;
  list.querySelectorAll("[data-fb-dir]").forEach((b) => (b.onclick = () => openFolderBrowser(b.dataset.fbDir)));
}

// ---------- Global Listeners ----------
document.getElementById("brandHome").onclick = () => { state.navHistory = []; state.selectedMovie = null; state.selectedPerformer = null; state.tab = "movies"; loadCurrentTab(); };
document.querySelectorAll(".tab-btn[data-tab]").forEach((b) => (b.onclick = () => {
  state.navHistory = [];
  state.selectedMovie = null;
  state.selectedPerformer = null;
  state.tab = b.dataset.tab;
  loadCurrentTab();
}));

let searchDebounce = null;
function onSearch(val) {
  state.search = val;
  document.getElementById("searchInput").value = val;
  document.getElementById("searchInputMobile").value = val;
  if (state.selectedMovie || state.selectedPerformer) {
    state.selectedMovie = null;
    state.selectedPerformer = null;
    state.tab = "movies";
  }
  clearTimeout(searchDebounce);
  searchDebounce = setTimeout(loadCurrentTab, 200);
}
document.getElementById("searchInput").oninput = (e) => onSearch(e.target.value);
document.getElementById("searchInputMobile").oninput = (e) => onSearch(e.target.value);

document.getElementById("scanBtn").onclick = async () => {
  toast("Scanning selected /media subfolders...");
  try {
    const res = await api("/api/scan", { method: "POST", body: "{}" });
    toast(`Scan done: ${res.folders_scanned} folder(s), +${res.files_added} added, ${res.files_updated} updated, ${res.files_removed} removed${res.errors.length ? `. ${res.errors.join(". ")}` : ""}`);
    loadCurrentTab();
  } catch (e) { toast(e.message); }
};

document.getElementById("addWishlistBtn").onclick = () => {
  state.wlSelected = null;
  renderSelectedWl();
  document.getElementById("wlSearchInput").value = "";
  document.getElementById("wishlistModal").classList.remove("hidden");
  runWishlistSearch();
  setTimeout(() => document.getElementById("wlSearchInput").focus(), 40);
};
document.getElementById("closeWishlistModal").onclick = () => document.getElementById("wishlistModal").classList.add("hidden");
document.getElementById("cancelWishlistModal").onclick = () => document.getElementById("wishlistModal").classList.add("hidden");
document.getElementById("wlSearchBtn").onclick = runWishlistSearch;
document.getElementById("wlScraperSelect").onchange = runWishlistSearch;
document.getElementById("wlSearchInput").onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); runWishlistSearch(); } };

document.getElementById("wishlistForm").onsubmit = async (e) => {
  e.preventDefault();
  const s = state.wlSelected;
  const title = s ? s.title : document.getElementById("wlTitle").value.trim();
  if (!title) { toast("Pick a scraper result or enter a title manually"); return; }
  await api("/api/wishlist", {
    method: "POST",
    body: JSON.stringify({
      title,
      year: s ? s.year : (document.getElementById("wlYear").value ? Number(document.getElementById("wlYear").value) : null),
      studio: s ? s.studio : document.getElementById("wlStudio").value.trim(),
      director: s ? s.director : "",
      poster_url: s ? s.poster_url : "",
      scraper_source: s ? s.scraper_source : "",
      scraper_id: s ? s.scraper_id : "",
      target_format: document.getElementById("wlTarget").value,
      priority: document.getElementById("wlPriority").value,
      notes: document.getElementById("wlNotes").value.trim(),
    }),
  });
  document.getElementById("wishlistModal").classList.add("hidden");
  e.target.reset();
  state.wlSelected = null;
  state.tab = "wishlist";
  toast(`Added "${title}" to Wishlist`);
  loadCurrentTab();
};

document.getElementById("closeFolderBrowser").onclick = () => document.getElementById("folderBrowserModal").classList.add("hidden");
document.getElementById("fbUpBtn").onclick = () => {
  if (state.fbCurrentPath === state.fbRoot) return;
  const parent = state.fbCurrentPath.replace(/\/[^/]+$/, "") || state.fbRoot;
  openFolderBrowser(parent);
};
document.getElementById("fbSelectBtn").onclick = async () => {
  await api("/api/folders", { method: "POST", body: JSON.stringify({ path: state.fbCurrentPath, label: document.getElementById("fbLabel").value }) });
  document.getElementById("folderBrowserModal").classList.add("hidden");
  toast(`Added ${state.fbCurrentPath}`);
  loadCurrentTab();
};

const closeClearDb = () => document.getElementById("clearDbModal").classList.add("hidden");
document.getElementById("closeClearDbModal").onclick = closeClearDb;
document.getElementById("cancelClearDbBtn").onclick = closeClearDb;
document.getElementById("confirmClearDbBtn").onclick = async () => {
  const includeConfig = document.getElementById("clearIncludeConfig").checked;
  try {
    const res = await api("/api/database/clear", {
      method: "POST",
      body: JSON.stringify({ include_config: includeConfig }),
    });
    closeClearDb();
    state.selectedMovie = null;
    state.selectedPerformer = null;
    state.scraperTestResult = null;
    toast(`Cleared: ${res.movies_removed} movies, ${res.performers_removed} performers, ${res.cached_files_removed} cached files`);
    loadCurrentTab();
  } catch (e) {
    toast(e.message);
  }
};

// ---------- Stash-Style Scrape With Preview Modal ----------
async function openScrapeModal(kind, entity) {
  if (!state.scrapers.length) {
    try {
      const s = await api("/api/scrapers");
      state.scrapers = s.items || [];
    } catch (e) {}
  }
  state.scrapeCtx = { kind, id: entity.id, candidates: [], preview: null };
  document.getElementById("scrapeModalTitle").textContent = kind === "movie" ? `Scrape Movie: ${entity.title}` : `Scrape Performer: ${entity.name}`;
  document.getElementById("smQueryInput").value = String(kind === "movie" ? entity.title : entity.name).replace(/[#:!?"'()\[\]{}*^~`|\\/]+/g, " ").replace(/\s{2,}/g, " ").trim();
  const sel = document.getElementById("smScraperSelect");
  const enabled = state.scrapers.filter((s) => {
    if (!s.enabled) return false;
    const sc = (s.scope || "both").toLowerCase();
    return sc === "both" || (kind === "movie" ? sc === "movies" : sc === "performers");
  });
  sel.innerHTML = `<option value="ALL">All Enabled Scrapers</option>` + enabled.map((s) => `<option value="${s.id}">${esc(s.name)} (${esc(s.type)})</option>`).join("");
  document.getElementById("smCandidates").innerHTML = `<div class="muted small" style="padding:8px">Click <strong>Search</strong> to fetch candidates.</div>`;
  document.getElementById("smPreviewPane").innerHTML = `<div class="muted small">Select a candidate on the left to preview full details before applying.</div>`;
  document.getElementById("applyScrapeBtn").disabled = true;
  document.getElementById("scrapeModal").classList.remove("hidden");
  runScrapeSearch();
}

async function runScrapeSearch() {
  const ctx = state.scrapeCtx;
  if (!ctx) return;
  const q = document.getElementById("smQueryInput").value.trim();
  const scraper = document.getElementById("smScraperSelect").value;
  const box = document.getElementById("smCandidates");
  if (!q) return;
  box.innerHTML = `<div class="muted small" style="padding:8px">Searching…</div>`;
  try {
    const endpoint = ctx.kind === "movie" ? "/api/scrapers/search" : "/api/scrapers/search-performers";
    const data = await api(`${endpoint}?q=${encodeURIComponent(q)}&scraper=${encodeURIComponent(scraper)}`);
    ctx.candidates = data.items || [];
    if (!ctx.candidates.length) {
      box.innerHTML = `<div class="muted small" style="padding:8px">No matches found for "${esc(q)}". Try editing the query or picking another scraper.</div>`;
      return;
    }
    box.innerHTML = ctx.candidates.map((c, i) => `
      <button type="button" class="wl-card" data-sm-pick="${i}">
        <div class="wl-thumb">${(c.poster_url || c.image_url) ? `<img src="${esc(c.poster_url || c.image_url)}" alt="" />` : esc((c.title || c.name || "?").slice(0, 2).toUpperCase())}</div>
        <div style="min-width:0;flex:1">
          <div style="font-weight:700;font-size:12.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(c.title || c.name)}</div>
          <div class="muted small">${esc(c.year || c.born || "—")} ${c.studio || c.country ? "· " + esc(c.studio || c.country) : ""}</div>
          <span class="badge" style="margin-top:4px">${esc(c.scraper_source || "")}</span>
        </div>
      </button>`).join("");
    box.querySelectorAll("[data-sm-pick]").forEach((btn) => (btn.onclick = () => previewScrapeCandidate(Number(btn.dataset.smPick))));
  } catch (e) {
    box.innerHTML = `<div class="muted small" style="padding:8px;color:var(--danger-fg)">${esc(e.message)}</div>`;
  }
}

async function previewScrapeCandidate(idx) {
  const ctx = state.scrapeCtx;
  if (!ctx) return;
  ctx.pickedInlineCover = false;
  const cand = ctx.candidates[idx];
  document.querySelectorAll("[data-sm-pick]").forEach((el) => el.classList.toggle("selected", Number(el.dataset.smPick) === idx));
  const pane = document.getElementById("smPreviewPane");
  pane.innerHTML = `<div class="muted small">Loading full preview…</div>`;
  document.getElementById("applyScrapeBtn").disabled = true;
  try {
    const res = ctx.kind === "movie"
      ? await api("/api/scrapers/preview-movie", {
          method: "POST",
          body: JSON.stringify({
            scraper_db_id: cand.scraper_db_id,
            external_id: cand.scraper_id,
            title: cand.title,
            year: cand.year,
          }),
        })
      : await api("/api/scrapers/preview-performer", {
          method: "POST",
          body: JSON.stringify({
            scraper_db_id: cand.scraper_db_id,
            external_id: cand.scraper_id,
            name: cand.name,
          }),
        });
    ctx.preview = res;
    document.getElementById("applyScrapeBtn").disabled = false;
    if (ctx.kind === "movie") {
      const cur = state.selectedMovie || {};
      const hasExistingPoster = Boolean(cur.poster_url);
      // Default field selection (Stash-style): KEEP existing poster by default!
      const fields = [
        { key: "poster_url", label: "Poster / Cover", cur: cur.poster_url ? "Current cover" : "None", next: res.poster_url ? "New cover" : "None", checked: !hasExistingPoster && Boolean(res.poster_url), isImg: true },
        { key: "title", label: "Title", cur: cur.title || "—", next: res.title || "—", checked: Boolean(res.title) },
        { key: "year", label: "Year", cur: cur.year || "—", next: res.year || "—", checked: Boolean(res.year) },
        { key: "studio", label: "Studio", cur: cur.studio || "—", next: res.studio || "—", checked: Boolean(res.studio) },
        { key: "director", label: "Director", cur: cur.director || "—", next: res.director || "—", checked: Boolean(res.director) },
        { key: "runtime", label: "Runtime", cur: cur.runtime ? cur.runtime + " min" : "—", next: res.runtime ? res.runtime + " min" : "—", checked: Boolean(res.runtime) },
        { key: "summary", label: "Description", cur: (cur.summary || "—").slice(0, 90), next: (res.summary || "—").slice(0, 140), checked: Boolean(res.summary) },
        { key: "tags", label: "Tags", cur: (cur.tags || []).join(", ") || "—", next: (res.tags || []).join(", ") || "—", checked: Boolean(res.tags && res.tags.length) },
        { key: "performers", label: `Performers (${(res.performers || []).length})`, cur: `${(cur.performers || []).length} linked`, next: (res.performers || []).slice(0, 6).map((p) => p.name).join(", ") || "—", checked: Boolean(res.performers && res.performers.length) },
      ];
      ctx.movieFields = fields;

      pane.innerHTML = `
        <div class="stack gap-md">
          <div class="row wrap justify-between gap-sm">
            <div class="row wrap gap-xs">
              <strong style="font-size:15px">${esc(res.title)} ${res.year ? "(" + res.year + ")" : ""}</strong>
              <span class="badge">${esc(res.scraper_source || "")}</span>
            </div>
            <div class="row gap-xs">
              <button type="button" id="smFieldsAll" class="btn-pill">All</button>
              <button type="button" id="smFieldsMissing" class="btn-pill">Only Missing</button>
              <button type="button" id="smFieldsNone" class="btn-pill">None</button>
            </div>
          </div>

          <div class="row wrap gap-md" style="align-items:flex-start">
            <div class="wl-thumb" style="width:92px;height:138px">
              <img id="smChosenCoverImg" src="${esc(res.poster_url || "")}" alt="" style="${res.poster_url ? "" : "display:none"}" />
              <span id="smNoCoverTxt" class="muted small" style="${res.poster_url ? "display:none" : ""}">No Cover</span>
            </div>
            ${cur.poster_url ? `
              <div class="stack gap-xs">
                <span class="muted small">Current cover</span>
                <div class="wl-thumb" style="width:68px;height:102px;border:1px solid var(--dvd9-bd)">
                  <img src="${esc(cur.poster_url)}" alt="" />
                </div>
              </div>` : ""}
            <div class="stack gap-xs" style="justify-content:center">
              <button type="button" id="smInlineFindCoverBtn" class="btn btn-secondary">${res.poster_url ? "Find Another Cover" : "Find Cover Online"}</button>
              <span class="muted small">Pick a cover here to apply it in one click with the metadata.</span>
            </div>
          </div>

          <div id="smInlineCoversBox" class="hidden stack gap-xs panel" style="padding:10px">
            <div class="row justify-between small">
              <strong>Select Cover Online</strong>
              <button type="button" id="smCloseInlineCovers" class="icon-btn" style="font-size:16px">×</button>
            </div>
            <div id="smInlineCoversGrid" style="display:flex;flex-wrap:nowrap;gap:12px;overflow-x:auto;padding-bottom:8px;align-items:stretch"></div>
          </div>

          <div class="stack gap-xs">
            ${fields.map((f) => `
              <label class="list-item" style="cursor:pointer;padding:8px 10px;align-items:flex-start">
                <div class="row gap-sm" style="flex:1;min-width:0;align-items:flex-start">
                  <input type="checkbox" data-sm-field="${f.key}" ${f.checked ? "checked" : ""} style="margin-top:3px" />
                  <div class="stack gap-xs" style="min-width:0;flex:1">
                    <strong class="small">${esc(f.label)}</strong>
                    <div class="muted small" style="word-break:break-word">Current: ${esc(f.cur)}</div>
                    <div class="small" style="color:var(--dvd9-fg);word-break:break-word">New: ${esc(f.next)}</div>
                  </div>
                </div>
              </label>`).join("")}
          </div>
        </div>`;

      const setChecks = (fn) => {
        pane.querySelectorAll("[data-sm-field]").forEach((chk) => { chk.checked = fn(chk.dataset.smField); });
      };
      document.getElementById("smFieldsAll").onclick = () => setChecks((k) => Boolean(res[k] && (!Array.isArray(res[k]) || res[k].length)));
      document.getElementById("smFieldsNone").onclick = () => setChecks(() => false);
      document.getElementById("smFieldsMissing").onclick = () => setChecks((k) => {
        const cv = cur[k];
        const nv = res[k];
        const curEmpty = !cv || (Array.isArray(cv) && !cv.length) || cv === 0;
        const nextHas = Boolean(nv) && (!Array.isArray(nv) || nv.length > 0);
        return curEmpty && nextHas;
      });

      const loadInlineCovers = async () => {
        const box = document.getElementById("smInlineCoversBox");
        const grid = document.getElementById("smInlineCoversGrid");
        if (!box || !grid) return;
        box.classList.remove("hidden");
        grid.innerHTML = `<div class="muted small" style="grid-column:1/-1">Searching DVD covers…</div>`;
        try {
          const q = sanitizeQuery(res.title || cur.title || "");
          const data = await api(`/api/images/search?q=${encodeURIComponent(q)}`);
          const items = data.items || [];
          if (!items.length) {
            grid.innerHTML = `<div class="muted small" style="grid-column:1/-1">No covers found for "${esc(q)}".</div>`;
            return;
          }
          grid.innerHTML = items.slice(0, 14).map((it, i) => `
            <button type="button" class="movie-card" data-sm-cover-pick="${i}" title="${esc(it.title)}" style="display:block;flex:0 0 180px;width:180px">
              <div style="width:180px;height:260px;background:#0a0e16;display:flex;align-items:center;justify-content:center;overflow:hidden">
                <img src="${esc(it.thumbnail_url || it.image_url)}" alt="" loading="lazy" style="max-width:100%;max-height:100%;width:auto;height:auto;object-fit:contain;display:block" />
              </div>
              <div style="padding:6px 8px;font-size:11.5px;line-height:1.25;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">${esc(it.title || "")}</div>
            </button>`).join("");
          grid.querySelectorAll("[data-sm-cover-pick]").forEach((btn) => (btn.onclick = () => {
            const picked = items[Number(btn.dataset.smCoverPick)];
            ctx.preview.poster_url = picked.image_url;
            ctx.pickedInlineCover = true;
            const imgEl = document.getElementById("smChosenCoverImg");
            const noEl = document.getElementById("smNoCoverTxt");
            if (imgEl) { imgEl.src = picked.image_url; imgEl.style.display = "block"; }
            if (noEl) noEl.style.display = "none";
            const posterChk = pane.querySelector('[data-sm-field="poster_url"]');
            if (posterChk) posterChk.checked = true;
            grid.querySelectorAll("[data-sm-cover-pick]").forEach((el) => {
              el.style.borderColor = Number(el.dataset.smCoverPick) === Number(btn.dataset.smCoverPick) ? "var(--primary)" : "var(--border)";
            });
            toast("Cover selected — click Apply Match to save & download");
          }));
        } catch (err) {
          grid.innerHTML = `<div class="small" style="grid-column:1/-1;color:var(--danger-fg)">${esc(err.message)}</div>`;
        }
      };

      const findCoverBtn = document.getElementById("smInlineFindCoverBtn");
      if (findCoverBtn) findCoverBtn.onclick = loadInlineCovers;
      const closeInlineCovers = document.getElementById("smCloseInlineCovers");
      if (closeInlineCovers) closeInlineCovers.onclick = () => document.getElementById("smInlineCoversBox").classList.add("hidden");

      // Automatically search online covers if the scraper returned no poster (e.g. IAFD)
      if (!res.poster_url) {
        loadInlineCovers();
      }
    } else {
      const imgs = (res.image_urls && res.image_urls.length) ? res.image_urls : (res.image_url ? [res.image_url] : []);
      if (!res.image_url && imgs.length) res.image_url = imgs[0];
      pane.innerHTML = `
        <div class="stack gap-md">
          <div class="row wrap gap-md" style="align-items:flex-start">
            <div class="wl-thumb" style="width:120px;height:160px"><img id="smPerfSelectedImg" src="${esc(res.image_url || "")}" alt="" /></div>
            <div class="stack gap-xs flex-1" style="min-width:180px">
              <strong style="font-size:16px">${esc(res.name)}</strong>
              <div class="muted small">${esc(res.born || "Unknown birth date")} · ${esc(res.country || "—")} ${res.height ? "· " + esc(res.height) : ""}</div>
              <div class="badge" style="align-self:flex-start">${esc(res.scraper_source || "")} · ${esc(res.scraper_id || "")}</div>
              ${res.aliases ? `<div class="muted small">Aliases: ${esc(res.aliases)}</div>` : ""}
              <p class="small" style="margin:6px 0">${esc(res.bio || "No biography.")}</p>
            </div>
          </div>
          ${imgs.length > 1 ? `
            <div class="stack gap-xs divider-top pt-md">
              <strong class="small">Choose Performer Image (${imgs.length} available)</strong>
              <div class="row wrap gap-sm">
                ${imgs.map((u, i) => `
                  <button type="button" data-pick-perf-img="${i}" style="padding:0;border-radius:8px;overflow:hidden;border:2px solid ${u === res.image_url ? "var(--primary)" : "var(--border)"};cursor:pointer;background:var(--bg);width:76px;height:102px">
                    <img src="${esc(u)}" alt="" style="width:100%;height:100%;object-fit:cover;display:block" />
                  </button>`).join("")}
              </div>
            </div>` : ""}
        </div>`;
      pane.querySelectorAll("[data-pick-perf-img]").forEach((btn) => (btn.onclick = () => {
        const picked = imgs[Number(btn.dataset.pickPerfImg)];
        ctx.preview.image_url = picked;
        const mainImg = document.getElementById("smPerfSelectedImg");
        if (mainImg) mainImg.src = picked;
        pane.querySelectorAll("[data-pick-perf-img]").forEach((el) => {
          el.style.borderColor = Number(el.dataset.pickPerfImg) === Number(btn.dataset.pickPerfImg) ? "var(--primary)" : "var(--border)";
        });
      }));
    }
  } catch (e) {
    pane.innerHTML = `<div class="muted small" style="color:var(--danger-fg)">${esc(e.message)}</div>`;
  }
}

document.getElementById("closeScrapeModal").onclick = () => document.getElementById("scrapeModal").classList.add("hidden");
document.getElementById("cancelScrapeModal").onclick = () => document.getElementById("scrapeModal").classList.add("hidden");
document.getElementById("smSearchBtn").onclick = runScrapeSearch;
document.getElementById("smScraperSelect").onchange = runScrapeSearch;
document.getElementById("smQueryInput").onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); runScrapeSearch(); } };
document.getElementById("applyScrapeBtn").onclick = async () => {
  const ctx = state.scrapeCtx;
  if (!ctx || !ctx.preview) return;
  const keepExisting = document.getElementById("keepExistingPosterChk").checked;
  try {
    if (ctx.kind === "movie") {
      const checked = new Set(
        [...document.querySelectorAll("#smPreviewPane [data-sm-field]")]
          .filter((el) => el.checked)
          .map((el) => el.dataset.smField)
      );
      const payload = {
        scraper_source: ctx.preview.scraper_source || "",
        scraper_id: ctx.preview.scraper_id || "",
      };
      checked.forEach((k) => {
        if (k in ctx.preview) payload[k] = ctx.preview[k];
      });
      state.selectedMovie = await api(`/api/movies/${ctx.id}`, { method: "PATCH", body: JSON.stringify(payload) });
      // If user picked a cover inline from online search, download & cache it locally in /config/posters
      if (ctx.pickedInlineCover && checked.has("poster_url") && payload.poster_url && payload.poster_url.startsWith("http")) {
        try {
          state.selectedMovie = await api(`/api/movies/${ctx.id}/cover-from-url`, {
            method: "POST",
            body: JSON.stringify({ url: payload.poster_url }),
          });
        } catch (e) {
          toast(`Cover URL saved, but local download failed: ${e.message}`);
        }
      }
      ctx.pickedInlineCover = false;
      toast(`Applied ${checked.size} selected field(s) to "${state.selectedMovie.title}"`);
    } else {
      const payload = { ...ctx.preview };
      delete payload.image_urls;
      if (keepExisting && !payload.image_url && state.selectedPerformer && state.selectedPerformer.image_url) {
        payload.image_url = state.selectedPerformer.image_url;
      }
      state.selectedPerformer = await api(`/api/performers/${ctx.id}`, { method: "PATCH", body: JSON.stringify(payload) });
      toast(`Applied match "${state.selectedPerformer.name}"`);
    }
    document.getElementById("scrapeModal").classList.add("hidden");
    render();
  } catch (e) { toast(e.message); }
};

// ---------- GitHub Scraper Repository Browser Modal ----------
async function openRepoModal(repoId) {
  state.activeRepoId = repoId;
  const repo = state.scraperRepos.find((r) => r.id === repoId);
  document.getElementById("repoModalTitle").textContent = repo ? `Scrapers: ${repo.name}` : "Browse GitHub Scrapers";
  document.getElementById("repoSearchInput").value = "";
  document.getElementById("repoModal").classList.remove("hidden");
  loadRepoItems();
}

async function loadRepoItems() {
  const repoId = state.activeRepoId;
  if (!repoId) return;
  const q = document.getElementById("repoSearchInput").value.trim();
  const box = document.getElementById("repoItemsList");
  box.innerHTML = `<div class="muted small" style="padding:12px">Loading repository contents from GitHub…</div>`;
  try {
    const data = await api(`/api/scraper-repos/${repoId}/items?q=${encodeURIComponent(q)}`);
    const items = data.items || [];
    if (!items.length) {
      box.innerHTML = `<div class="muted small" style="padding:12px">No scrapers match "${esc(q)}".</div>`;
      return;
    }
    box.innerHTML = items.map((it) => `
      <div class="list-item">
        <div class="stack gap-xs" style="min-width:0">
          <div class="row wrap gap-xs">
            <strong>${esc(it.name)}</strong>
            <span class="badge">${it.kind === "dir" ? "Folder" : "YAML"}</span>
            ${it.installed ? `<span class="badge badge-dvd9">Installed</span>` : ""}
          </div>
          <span class="mono muted small">${esc(it.path)}</span>
        </div>
        <button type="button" class="btn ${it.installed ? "btn-secondary" : "btn-primary"}" data-install-repo-item='${esc(JSON.stringify({ path: it.path, name: it.name, kind: it.kind }))}'>
          ${it.installed ? "Update" : "Install"}
        </button>
      </div>`).join("");
    box.querySelectorAll("[data-install-repo-item]").forEach((btn) => (btn.onclick = async () => {
      const payload = JSON.parse(btn.dataset.installRepoItem);
      btn.disabled = true;
      btn.textContent = "Installing…";
      try {
        await api(`/api/scraper-repos/${repoId}/install`, { method: "POST", body: JSON.stringify(payload) });
        toast(`${payload.name} installed into /config/scrapers`);
        await loadRepoItems();
        loadCurrentTab();
      } catch (e) {
        btn.disabled = false;
        btn.textContent = "Install";
        toast(e.message);
      }
    }));
  } catch (e) {
    box.innerHTML = `<div class="muted small" style="padding:12px;color:var(--danger-fg)">${esc(e.message)}</div>`;
  }
}

document.getElementById("closeRepoModal").onclick = () => document.getElementById("repoModal").classList.add("hidden");
document.getElementById("repoSearchBtn").onclick = loadRepoItems;
document.getElementById("repoSearchInput").onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); loadRepoItems(); } };

// ---------- Online Cover Search Modal (No API Key) ----------
async function runDdgSearch() {
  const q = document.getElementById("ddgQueryInput").value.trim();
  const grid = document.getElementById("ddgResultsGrid");
  const extLink = document.getElementById("ddgExternalLink");
  if (extLink) extLink.href = `https://duckduckgo.com/?q=${encodeURIComponent(q + " dvd cover")}&iax=images&ia=images`;
  if (!q) return;
  grid.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px">Searching DVD covers…</div>`;
  try {
    const data = await api(`/api/images/search?q=${encodeURIComponent(q)}`);
    const items = data.items || [];
    if (!items.length) {
      grid.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px">No images found for "${esc(q)}".</div>`;
      return;
    }
    grid.innerHTML = items.map((it, i) => `
      <button type="button" class="movie-card" data-ddg-pick="${i}" title="${esc(it.title)}" style="display:block;width:100%">
        <div style="width:100%;height:300px;background:#0a0e16;display:flex;align-items:center;justify-content:center;overflow:hidden">
          <img src="${esc(it.thumbnail_url || it.image_url)}" alt="" loading="lazy" style="max-width:100%;max-height:100%;width:auto;height:100%;object-fit:contain;display:block" />
        </div>
        <div class="card-body" style="min-height:48px">
          <div class="card-title" style="font-size:12.5px;white-space:normal;line-height:1.3">${esc(it.title || it.source || "Image")}</div>
        </div>
      </button>`).join("");
    grid.querySelectorAll("[data-ddg-pick]").forEach((btn) => (btn.onclick = async () => {
      const picked = items[Number(btn.dataset.ddgPick)];
      toast("Downloading cover image…");
      try {
        state.selectedMovie = await api(`/api/movies/${state.selectedMovie.id}/cover-from-url`, {
          method: "POST",
          body: JSON.stringify({ url: picked.image_url }),
        });
        document.getElementById("ddgModal").classList.add("hidden");
        toast("Cover downloaded and saved!");
        render();
      } catch (e) { toast(`Download failed: ${e.message}`); }
    }));
  } catch (e) {
    const ddgUrl = `https://duckduckgo.com/?q=${encodeURIComponent(q)}&iax=images&ia=images`;
    grid.innerHTML = `
      <div class="stack gap-sm" style="grid-column:1/-1;padding:16px">
        <div class="small" style="color:var(--danger-fg)">${esc(e.message)}</div>
        <div>
          <a class="btn btn-primary" href="${esc(ddgUrl)}" target="_blank" rel="noopener noreferrer">Open in DuckDuckGo ↗</a>
        </div>
      </div>`;
  }
}

document.getElementById("closeDdgModal").onclick = () => document.getElementById("ddgModal").classList.add("hidden");
document.getElementById("ddgSearchBtn").onclick = runDdgSearch;
document.getElementById("ddgQueryInput").onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); runDdgSearch(); } };

// ---------- Merge Performer Modal ----------
let allPerformersCache = [];
async function openMergePerformerModal() {
  const src = state.selectedPerformer;
  if (!src) return;
  document.getElementById("mergePerfTitle").textContent = `Merge "${src.name}" into…`;
  document.getElementById("mergePerfSearch").value = "";
  document.getElementById("mergePerfModal").classList.remove("hidden");
  const data = await api("/api/performers");
  allPerformersCache = (data.items || []).filter((p) => p.id !== src.id);
  renderMergePerfList();
}

function renderMergePerfList() {
  const q = document.getElementById("mergePerfSearch").value.trim().toLowerCase();
  const list = document.getElementById("mergePerfList");
  const matches = allPerformersCache.filter((p) => !q || `${p.name} ${p.aliases}`.toLowerCase().includes(q)).slice(0, 40);
  if (!matches.length) {
    list.innerHTML = `<div class="muted small" style="padding:10px">No matching performers.</div>`;
    return;
  }
  list.innerHTML = matches.map((p) => `
    <button type="button" class="list-item" style="cursor:pointer;text-align:left;width:100%" data-merge-target="${p.id}">
      <div class="stack gap-xs">
        <strong>${esc(p.name)}</strong>
        <span class="muted small">${p.born || "—"} ${p.country ? "· " + esc(p.country) : ""} · ${p.movie_count} movie(s)</span>
        ${p.aliases ? `<span class="muted small">AKA: ${esc(p.aliases)}</span>` : ""}
      </div>
      <span class="badge">Merge</span>
    </button>`).join("");
  list.querySelectorAll("[data-merge-target]").forEach((btn) => (btn.onclick = async () => {
    const src = state.selectedPerformer;
    try {
      state.selectedPerformer = await api("/api/performers/merge", {
        method: "POST",
        body: JSON.stringify({ source_id: src.id, target_id: Number(btn.dataset.mergeTarget) }),
      });
      document.getElementById("mergePerfModal").classList.add("hidden");
      toast(`Merged "${src.name}" into "${state.selectedPerformer.name}"`);
      render();
    } catch (e) { toast(e.message); }
  }));
}

document.getElementById("closeMergePerfModal").onclick = () => document.getElementById("mergePerfModal").classList.add("hidden");
document.getElementById("mergePerfSearch").oninput = renderMergePerfList;

// Initial load
loadCurrentTab();
