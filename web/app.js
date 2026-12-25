/* Stash-Movies — Frontend SPA (Zero build step, English UI) */

const state = {
  tab: "movies",
  search: "",
  format: "ALL",
  ext: "ALL",
  organized: "ALL",
  missing: "",
  studioFilter: "",
  collectionFilter: "", // a series, with the movies owned and those in the Wishlist
  collectionLabel: "",
  summary: { formats: [], extensions: [], running: [] },
  review: [],
  series: [],
  studios: [],
  collection: "series",
  settings: null,
  settingsTab: "library",
  backups: [],
  clean: { kinds: ["covers", "photos", "previews"], keep: true, results: null, busy: "" }, // Settings → Maintenance
  sort: "title",
  page: 1,
  perPage: 40,
  selectMode: false,
  selectedIds: new Set(),
  viewMode: "grid",
  total: 0, // movies that match the filters, on all pages
  perf: { gender: "", country: "", missing: "", min_movies: "", sort: "name", page: 1 },
  perfTotal: 0,
  countries: [],
  genders: [],
  reviewKind: "all",
  tagFilters: [],
  filtersOpen: false,
  focusFilter: "", // the filter field that keeps the focus after the list is loaded
  sortReverse: false,
  onlyIncomplete: false,
  browse: null, // { ids }: the movies to go through with Previous and Next
  performerFilter: "",
  movies: [],
  performers: [],
  tags: [],
  folders: [],
  mediaDir: "/media",
  scrapers: [],
  scraperRepos: [],
  activeRepoId: null,
  scrapersDir: "/config/scrapers",
  scraperTestResult: null,
  scraperTestQuery: "",
  logs: [],
  tasks: [],
  logLevel: "ALL",
  scrapeCtx: null, // { kind: "movie"|"performer", id, candidates: [], preview: null }
  selectedMovie: null,
  selectedFileIdx: 0,
  detailTab: "details",
  selectedPerformer: null,
  perfDetailTab: "movies",
  wlResults: [],
  wlSelected: [], // the search results to add, also from earlier searches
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
    .replace(/[\u2018\u2019`]/g, "'")
    .replace(/[#:!?"()\[\]{}*^~|\\/]+/g, " ")
    .replace(/\s{2,}/g, " ")
    .trim();

function badgeClass(type) {
  if (type === "BD") return "badge badge-bd";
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

function formatBadge(m) {
  const owned = m.status.best_format ? `<span class="${badgeClass(m.status.best_format)}">${m.status.best_format}</span>` : "";
  const wanted = m.wanted ? `<span class="badge" title="In your Wishlist">Wanted${m.wanted === "Any DVD" ? "" : ": " + esc(m.wanted)}</span>` : "";
  return owned + (owned && wanted ? " " : "") + wanted;
}

const discMoviesBadge = (n) => (n > 1 ? `<span class="badge" title="The same file has ${n} movies">${n === 2 ? "Double Feature" : `${n} Movies on Disc`}</span>` : "");

// Kept between visits
const PREFS = ["viewMode", "perPage", "sort", "sortReverse"];
try { Object.assign(state, JSON.parse(localStorage.getItem("prefs") || "{}")); } catch (e) { /* private window */ }
function savePrefs() {
  try { localStorage.setItem("prefs", JSON.stringify(Object.fromEntries(PREFS.map((k) => [k, state[k]])))); } catch (e) { /* private window */ }
}

// Some sites open only through the proxy, so the server fetches their images
const PROXIED = /^https:\/\/[^/]*\b(aebn\.com|aebn\.net|adultempire\.com|adultdvdempire\.com)\//;
const imgSrc = (url) => (PROXIED.test(url || "") ? `/api/images/remote?url=${encodeURIComponent(url)}` : url || "");

// ---------- Copy the title ----------
const COPY_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="9" y="9" width="12" height="12" rx="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>`;
const CHECK_ICON = `<svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="3" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m4 12 6 6L20 6"></path></svg>`;
// Not a <button>, because the cards are buttons and cannot contain another one
const copyTitleHtml = (title) => `<span role="button" tabindex="0" class="copy-title" data-copy-title="${esc(title)}" title="Copy title" aria-label="Copy title">${COPY_ICON}</span>`;

async function copyText(text) {
  if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text);
  // Browsers offer the clipboard only over https, and the app is usually opened over http
  const box = document.createElement("textarea");
  const focused = document.activeElement;
  box.value = text;
  box.style.cssText = "position:fixed;top:0;opacity:0";
  document.body.appendChild(box);
  box.select();
  const ok = document.execCommand("copy");
  box.remove();
  focused?.focus?.({ preventScroll: true });
  if (!ok) throw new Error("The browser did not allow copying");
}

async function onCopyTitle(e) {
  const el = e.target.closest?.("[data-copy-title]");
  if (!el || (e.type === "keydown" && !["Enter", " "].includes(e.key))) return;
  e.preventDefault();
  e.stopPropagation(); // or the movie would open
  try {
    await copyText(el.dataset.copyTitle);
    toast(`Copied "${el.dataset.copyTitle}"`);
    el.innerHTML = CHECK_ICON;
    el.classList.add("copied");
    setTimeout(() => { el.innerHTML = COPY_ICON; el.classList.remove("copied"); }, 1500);
  } catch (err) { toast(err.message); }
}
document.addEventListener("click", onCopyTitle, true);
document.addEventListener("keydown", onCopyTitle, true);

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

// fetch does not report the progress of uploads
function uploadFile(url, file, onProgress) {
  return new Promise((resolve, reject) => {
    const xhr = new XMLHttpRequest();
    xhr.open("POST", url);
    xhr.setRequestHeader("Content-Type", "application/octet-stream");
    xhr.upload.onprogress = (e) => { if (e.lengthComputable) onProgress(e.loaded / e.total); };
    xhr.onerror = () => reject(new Error("The upload was interrupted"));
    xhr.onload = () => {
      let data = {};
      try { data = JSON.parse(xhr.responseText); } catch (e) { /* answered by a proxy */ }
      if (xhr.status < 300) resolve(data);
      else reject(new Error(data.error || `HTTP ${xhr.status}`));
    };
    xhr.send(file);
  });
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
const NO_FILTERS = { format: "ALL", ext: "ALL", organized: "ALL", missing: "", studioFilter: "", performerFilter: "", collectionFilter: "", collectionLabel: "" };
const clearFilters = () => Object.assign(state, NO_FILTERS, { tagFilters: [], page: 1 });

// The filters and the order of the movie list, for the server
function movieQuery() {
  const qs = new URLSearchParams({
    search: state.search,
    format: state.format,
    ext: state.ext,
    organized: state.organized,
    sort: state.sort,
    reverse: state.sortReverse ? "1" : "",
    performer: state.performerFilter,
    studio: state.studioFilter,
    collection: state.collectionFilter,
    missing: state.missing,
    wishlist: state.tab === "wishlist" ? "1" : "",
  });
  state.tagFilters.forEach((t) => qs.append("tag", t));
  return qs;
}

async function loadCurrentTab() {
  try {
    if (state.tab === "movies" || state.tab === "wishlist") {
      const data = await api(`/api/movies?${movieQuery()}&page=${state.page}&per_page=${state.perPage}`);
      state.movies = data.items || [];
      state.total = data.total;
      state.movieIds = data.ids;
      const maxPage = Math.max(1, Math.ceil(state.total / state.perPage));
      if (state.page > maxPage) state.page = maxPage;
    } else if (state.tab === "review") {
      const q = state.search.trim().toLowerCase();
      state.review = ((await api("/api/review")).items || []).filter((m) => !q || m.title.toLowerCase().includes(q));
    } else if (state.tab === "collections") {
      const q = state.search.trim().toLowerCase();
      const data = await api(`/api/${state.collection}`);
      state[state.collection] = (data.items || []).filter((x) => !q || `${x.name} ${x.studio || ""}`.toLowerCase().includes(q));
    } else if (state.tab === "performers") {
      const data = await api(`/api/performers?${new URLSearchParams({ ...state.perf, search: state.search, per_page: state.perPage })}`);
      const maxPage = Math.max(1, Math.ceil(data.total / state.perPage));
      if (state.perf.page > maxPage) {
        state.perf.page = maxPage;
        return loadCurrentTab();
      }
      Object.assign(state, { performers: data.items || [], perfTotal: data.total, countries: data.countries, genders: data.genders });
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
      const [f, s, r, settings, backups] = await Promise.all([
        api("/api/folders"), api("/api/scrapers"), api("/api/scraper-repos"), api("/api/settings"), api("/api/backups"),
      ]);
      state.settings = settings;
      state.backups = backups.items || [];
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
function pagerHtml(page, pages) {
  return `
        <div class="row gap-xs">
          <select id="perPageSelect" class="select" style="min-width:86px;padding:4px 8px" aria-label="Items per page">
            ${[20, 40, 80, 100000].map((n) => `<option value="${n}" ${state.perPage === n ? "selected" : ""}>${n === 100000 ? "All" : n + " / page"}</option>`).join("")}
          </select>
          <button data-page="${page - 1}" class="btn-pill" ${page <= 1 ? "disabled" : ""}>‹ Prev</button>
          <span class="mono" style="padding:0 6px">${page} / ${pages}</span>
          <button data-page="${page + 1}" class="btn-pill" ${page >= pages ? "disabled" : ""}>Next ›</button>
        </div>`;
}

function renderMoviesView() {
  const wishlist = state.tab === "wishlist";
  const pills = wishlist ? [["ALL", "All Wanted"], ["DVD9", "DVD9"], ["DVD5", "DVD5"], ["ANY DVD", "Any DVD"]] : [
    ["ALL", "All Formats"],
    ["BD", "Blu-ray"],
    ["DVD9", "DVD9"],
    ["DVD5", "DVD5"],
    ["MP4_ONLY", "MP4 Only"],
    ["BOTH", "DVD + MP4"],
  ].filter(([k]) => state.format === k || state.summary.formats.includes(k === "BD" ? "BD" : ["MP4_ONLY", "BOTH"].includes(k) ? "MP4" : k) || ["ALL", "DVD9", "DVD5"].includes(k));
  const exts = ["ALL", ...new Set([...state.summary.extensions, ...(state.ext === "ALL" ? [] : [state.ext])])];

  const missingKinds = [["", "Show all"], ["COVER", "No cover", "no_cover"], ["SMALL", "Small cover", "small_cover"], ["BACK", "No back cover", "no_back"], ["METADATA", "No metadata", "no_metadata"], ["REVIEW", "In review", "review_owned"]];
  const chips = state.tagFilters.map((t) => ({ k: "tag", v: t, label: `Tag: ${t}` }));
  if (state.collectionFilter) chips.push({ k: "collectionFilter", label: `Collection: ${state.collectionLabel}` });
  if (state.performerFilter) chips.push({ k: "performerFilter", label: `Performer: ${state.performerFilter}` });
  if (state.studioFilter) chips.push({ k: "studioFilter", label: `Studio: ${state.studioFilter}` });
  if (state.missing) chips.push({ k: "missing", label: missingKinds.find(([k]) => k === state.missing)[1] });
  if (state.organized !== "ALL") chips.push({ k: "organized", label: state.organized === "YES" ? "Organized" : "Not organized" });
  if (state.ext !== "ALL") chips.push({ k: "ext", label: `.${state.ext}` });

  const total = state.total;
  const perPage = state.perPage;
  const totalPages = Math.max(1, Math.ceil(total / perPage));
  const curPage = Math.min(state.page, totalPages);
  const startIdx = (curPage - 1) * perPage;
  const pageMovies = state.movies;
  const selCount = state.selectedIds.size;

  let html = `
    <div class="stack gap-md">
      <div class="toolbar">
        <div class="row wrap gap-xs">
          ${pills.map(([k, lbl]) => `<button data-fmt="${k}" class="btn-pill ${state.format === k ? "active" : ""}">${lbl}</button>`).join("")}
        </div>
        <div class="row wrap gap-sm">
          <select id="sortSelect" class="select" aria-label="Sort">
            <option value="title" ${state.sort === "title" ? "selected" : ""}>Sort: Title A–Z</option>
            <option value="year" ${state.sort === "year" ? "selected" : ""}>Sort: Release Year</option>
            <option value="added" ${state.sort === "added" ? "selected" : ""}>Sort: Recently Added</option>
            ${wishlist ? `<option value="priority" ${state.sort === "priority" ? "selected" : ""}>Sort: Priority</option>` : `
            <option value="size" ${state.sort === "size" ? "selected" : ""}>Sort: File Size</option>
            <option value="status" ${state.sort === "status" ? "selected" : ""}>Sort: DVD Tier</option>
            <option value="organized" ${state.sort === "organized" ? "selected" : ""}>Sort: Organized</option>`}
            <option value="studio" ${state.sort === "studio" ? "selected" : ""}>Sort: Studio</option>
          </select>
          <button id="toggleFiltersBtn" class="btn-pill ${state.filtersOpen ? "active" : ""}" aria-expanded="${state.filtersOpen}">Filters${chips.length ? ` (${chips.length})` : ""}</button>
          <button id="toggleSelectModeBtn" class="btn-pill ${state.selectMode ? "active" : ""}">${state.selectMode ? "Cancel Select" : "Select"}</button>
          <div class="row gap-xs">
            <button id="viewGridBtn" class="btn-pill ${state.viewMode === "grid" ? "active" : ""}">Grid</button>
            <button id="viewTableBtn" class="btn-pill ${state.viewMode === "table" ? "active" : ""}">Table</button>
          </div>
        </div>
      </div>

      ${state.filtersOpen ? `
        <div class="panel filter-grid">
          <div class="field"><span>Tags (all of them)</span><div id="filterTags"></div></div>
          <div class="field"><span>Performer</span><div id="filterPerformer"></div></div>
          <div class="field"><span>Studio</span><div id="filterStudio"></div></div>
          <label class="field"><span>Missing data</span><select id="missingSelect" class="select">
            ${missingKinds.map(([k, lbl, count]) => `<option value="${k}" ${state.missing === k ? "selected" : ""}>${esc(lbl)}${count && !wishlist ? ` (${state.summary[count] ?? 0})` : ""}</option>`).join("")}
          </select></label>
          ${wishlist ? "" : `<label class="field"><span>Organized</span><select id="orgSelect" class="select">
            <option value="ALL" ${state.organized === "ALL" ? "selected" : ""}>Show all</option>
            <option value="YES" ${state.organized === "YES" ? "selected" : ""}>Yes</option>
            <option value="NO" ${state.organized === "NO" ? "selected" : ""}>No</option>
          </select></label>
          <label class="field"><span>File type</span><select id="extSelect" class="select">
            ${exts.map((e) => `<option value="${e}" ${state.ext === e ? "selected" : ""}>${e === "ALL" ? "Show all" : "." + e}</option>`).join("")}
          </select></label>`}
        </div>` : ""}

      ${state.selectMode ? `
        <div class="toolbar" style="border-color:var(--primary)">
          <div class="row wrap gap-sm">
            <strong>${selCount} selected</strong>
            <button id="selAllPageBtn" class="btn btn-secondary">Select Page (${pageMovies.length})</button>
            <button id="selClearBtn" class="btn btn-secondary">Clear</button>
          </div>
          <div class="row wrap gap-sm">
            <button id="bulkIdentifyBtn" class="btn btn-primary" ${selCount ? "" : "disabled"}>Identify…</button>
            <button id="bulkTagsBtn" class="btn btn-secondary" ${selCount ? "" : "disabled"}>Edit Tags…</button>
            ${wishlist ? "" : `<button id="bulkOrgYesBtn" class="btn btn-secondary" ${selCount ? "" : "disabled"}>Mark Organized</button>
            <button id="bulkOrgNoBtn" class="btn btn-secondary" ${selCount ? "" : "disabled"}>Mark Unorganized</button>`}
          </div>
        </div>` : ""}

      <div class="row wrap justify-between gap-sm small muted">
        <span>${total ? `Showing ${startIdx + 1}–${Math.min(startIdx + perPage, total)} of ${total} movie(s)` : "0 movies"}</span>
        ${pagerHtml(curPage, totalPages)}
      </div>

      ${chips.length ? `
        <div class="row wrap gap-sm">
          ${chips.map((c) => `<button data-clear="${c.k}" data-value="${esc(c.v || "")}" class="chip">${esc(c.label)} ×</button>`).join("")}
          ${chips.length > 1 ? `<button id="clearFiltersBtn" class="chip muted">Clear all</button>` : ""}
        </div>` : ""}
  `;

  if (!total && wishlist && !state.summary.wishlist) {
    return `<div class="empty"><h3>Wishlist is empty</h3><p>Click <strong>+ Add Wishlist</strong>, search a movie and pick it. Cast, details and cover are added like for the movies you own.</p></div>`;
  }
  if (!total) {
    html += `
      <div class="empty">
        <h3>${state.summary.movies ? "No movies match these filters" : "No movies in library yet"}</h3>
        <p class="${state.summary.movies ? "hidden" : ""}">Add your subfolders under <span class="mono">/media</span> in <strong>Settings</strong>, then click <strong>Scan</strong>.</p>
      </div></div>`;
    return html;
  }

  if (state.viewMode === "grid") {
    html += `<div class="poster-grid">
      ${pageMovies.map((m) => {
        const st = m.status;
        const isSel = state.selectedIds.has(m.id);
        return `
          <button class="movie-card" style="${isSel ? "border-color:var(--primary);box-shadow:0 0 0 2px var(--primary)" : ""}" data-open-movie="${m.id}">
            <div style="position:relative">
              ${posterHtml(m)}
              ${state.selectMode ? `<div class="badges-tl"><span class="badge ${isSel ? "badge-dvd9" : "badge-dark"}">${isSel ? "✓" : "○"}</span></div>` : ""}
            </div>
            <div class="card-body">
              <div class="title-row"><div class="card-title" title="${esc(m.title)}">${esc(m.title)}</div>${copyTitleHtml(m.title)}</div>
              <div class="muted small">${m.year || "—"} ${m.studio ? "· " + esc(m.studio) : ""}</div>
              <div class="card-foot">
                ${wishlist || !m.files.length ? `<span class="${priorityClass(m.wanted_priority)}">${esc(m.wanted_priority)}</span>` : `<span class="mono">${st.total_size_gb.toFixed(2)} GB</span>`}
                <div class="card-badges">
                  ${formatBadge(m)}
                  ${st.dvd_count > 1 ? `<span class="badge">${st.dvd_count} Discs</span>` : ""}
                  ${discMoviesBadge(m.movies_on_disc)}
                  ${st.has_both ? `<span class="badge">+MP4</span>` : ""}
                  ${m.organized ? `<span class="badge badge-dvd9">✓ Organized</span>` : ""}
                </div>
              </div>
            </div>
          </button>`;
      }).join("")}
    </div>`;
  } else {
    const th = (sort, label, cls = "") => {
      const active = state.sort === sort;
      const down = ["year", "size", "status", "added", "organized"].includes(sort) !== state.sortReverse;
      return `<th class="${cls}" ${active ? `aria-sort="${down ? "descending" : "ascending"}"` : ""}><button type="button" class="th-sort ${active ? "active" : ""}" data-sort="${sort}">${label}${active ? (down ? " ▼" : " ▲") : ""}</button></th>`;
    };
    html += `<div class="table-wrap"><table>
      <thead><tr>${state.selectMode ? "<th></th>" : ""}${th("title", "Title")}${th("year", "Year")}${th("studio", "Studio")}${wishlist ? "<th>Format</th>" : th("status", "Format")}${wishlist ? `${th("priority", "Priority")}<th>Notes</th>` : `${th("organized", "Organized")}${th("size", "Size", "right")}`}<th class="right">Scraper</th></tr></thead>
      <tbody>
        ${pageMovies.map((m) => {
          const isSel = state.selectedIds.has(m.id);
          return `
          <tr class="clickable" data-open-movie="${m.id}">
            ${state.selectMode ? `<td>${isSel ? "☑" : "☐"}</td>` : ""}
            <td><strong>${esc(m.title)}</strong>${copyTitleHtml(m.title)}</td>
            <td class="muted">${m.year || "—"}</td>
            <td class="muted">${esc(m.studio || "—")}</td>
            <td>${formatBadge(m)} ${discMoviesBadge(m.movies_on_disc)}${m.status.dvd_count > 1 ? ` <span class="badge">${m.status.dvd_count} Discs</span>` : ""}</td>
            ${wishlist ? `<td><span class="${priorityClass(m.wanted_priority)}">${esc(m.wanted_priority)}</span></td><td class="muted small">${esc(m.wanted_notes || "—")}</td>` : `
            <td>${m.organized ? `<span class="badge badge-dvd9">✓ Yes</span>` : `<span class="muted small">No</span>`}</td>
            <td class="right mono small">${m.files.length ? `${m.status.total_size_gb.toFixed(2)} GB` : "—"}</td>`}
            <td class="right muted small">${esc(m.scraper_source || "—")}</td>
          </tr>`;
        }).join("")}
      </tbody>
    </table></div>`;
  }
  if (totalPages > 1) {
    html += `<div class="row justify-between small muted"><span></span>
      <div class="row gap-xs">
        <button data-page="${curPage - 1}" class="btn-pill" ${curPage <= 1 ? "disabled" : ""}>‹ Prev</button>
        <span class="mono" style="padding:0 6px">${curPage} / ${totalPages}</span>
        <button data-page="${curPage + 1}" class="btn-pill" ${curPage >= totalPages ? "disabled" : ""}>Next ›</button>
      </div></div>`;
  }
  html += `</div>`;
  return html;
}

// The server writes times in UTC
function fmtUtc(text) {
  const d = new Date(`${String(text).replace(" ", "T")}Z`);
  return isNaN(d) ? text : d.toLocaleString("en-GB");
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

// Previous and Next, through the list that the movie was opened from
function movieNavHtml() {
  const ids = state.browse?.ids || [];
  const at = ids.indexOf(state.selectedMovie.id);
  if (at < 0 || ids.length < 2) return "";
  return `
    <button type="button" class="btn btn-secondary" data-go-movie="${ids[at - 1] ?? ""}" ${at ? "" : "disabled"} aria-label="Previous movie">‹</button>
    <span class="mono muted small">${at + 1} / ${ids.length}</span>
    <button type="button" class="btn btn-secondary" data-go-movie="${ids[at + 1] ?? ""}" ${at < ids.length - 1 ? "" : "disabled"} aria-label="Next movie">›</button>`;
}

function bindMovieNav() {
  document.querySelectorAll("[data-go-movie]").forEach((b) => (b.onclick = async () => {
    if (state.editing && !confirm("Leave without saving your changes?")) return;
    try {
      const movie = await api(`/api/movies/${b.dataset.goMovie}`);
      Object.assign(state, { selectedMovie: movie, selectedFileIdx: 0 });
      if (state.detailTab === "files" && !movie.files.length) state.detailTab = "details";
      history.replaceState(history.state, "", pageAddress()); // Back returns to the list, not to the previous movie
      render();
    } catch (e) { toast(e.message); }
  }));
}

// The list is asked for once, after the page is shown
async function loadMovieNav() {
  if (state.browse) return;
  const browse = (state.browse = { ids: [] });
  try { browse.ids = (await api(`/api/movies?${movieQuery()}&ids=1`)).ids; } catch (e) { return; }
  const nav = document.getElementById("movieNav");
  if (nav && state.selectedMovie && state.browse === browse) { nav.innerHTML = movieNavHtml(); bindMovieNav(); }
}

// Which movies come before and after the one that is opened. null: the movie list with its filters
function browseFrom(id) {
  if (state.selectedPerformer) return { ids: state.selectedPerformer.movies.map((m) => m.id) };
  if (state.tab === "collections") return { ids: (state.series.find((s) => s.owned.some((o) => o.id === id))?.owned || []).map((o) => o.id) };
  if (state.tab === "review") return { ids: state.review.filter((m) => state.reviewKind === "all" || m.reason === state.reviewKind).map((m) => m.id) };
  return ["movies", "wishlist"].includes(state.tab) && !state.selectedMovie ? { ids: state.movieIds || [] } : null;
}

function renderMovieDetailView() {
  const m = state.selectedMovie;
  if (!m) return renderMoviesView();
  const st = m.status;
  const idx = Math.min(state.selectedFileIdx, Math.max(0, m.files.length - 1));
  const f = m.files[idx];

  return `
    <div class="stack gap-md">
      <div class="row wrap justify-between gap-sm divider-bottom">
        <div class="row wrap gap-sm">
          <button id="backMoviesBtn" class="btn btn-secondary">← Back</button>
          <div>
            <div class="row wrap gap-xs">
              <h1 style="margin:0;font-size:20px">${esc(m.title)}</h1>
              ${copyTitleHtml(m.title)}
              <span class="muted">(${m.year || "—"})</span>
              ${formatBadge(m)}
              ${discMoviesBadge((m.same_disc || []).length + 1)}
              ${st.dvd_count > 1 ? `<span class="badge">${st.dvd_count} Discs</span>` : ""}
              ${m.files.length === 1 ? `<span class="muted small">.${esc(f.ext)} · ${f.size_gb.toFixed(2)} GB</span>` : m.files.map((file, i) => `
                <button data-select-file="${i}" class="btn-pill ${i === idx ? "active" : ""}" title="${esc(file.path)}">
                  ${file.disc_label ? esc(file.disc_label) + " · " : ""}${file.disc_type} (.${esc(file.ext)} · ${file.size_gb.toFixed(2)} GB)
                </button>`).join("")}
              ${m.match_status === "review" ? `<button id="openReviewBtn" class="badge badge-mp4" style="cursor:pointer">Needs review</button>` : ""}
            </div>
            <div class="muted small">${esc(m.studio || "Unknown Studio")} ${m.director ? "· Directed by " + esc(m.director) : ""} ${m.runtime ? "· " + m.runtime + " min" : ""}</div>
          </div>
        </div>
        <div class="row wrap gap-sm">
          <div id="movieNav" class="row gap-xs">${movieNavHtml()}</div>
          ${!m.files.length ? "" : `<button id="toggleOrganizedBtn" class="btn ${m.organized ? "btn-secondary" : "btn-secondary"}" style="${m.organized ? "border-color:var(--dvd9-bd);color:var(--dvd9-fg)" : ""}">
            ${m.organized ? "✓ Organized" : "Mark Organized"}
          </button>`}
          ${m.files.length ? `<button id="shareDiscBtn" class="btn btn-secondary">This ${m.files[0].disc_type === "MP4" ? "file" : "disc"} has more movies…</button>` : ""}
          <button id="scrapeMovieBtn" class="btn btn-primary">Scrape with…</button>
          ${m.wanted ? `<button id="removeWishBtn" class="btn btn-secondary">Remove from Wishlist</button>` : ""}
          ${!st.has_bd && !st.has_dvd9 && !m.wanted ? `<button id="movieToWishlistBtn" class="btn btn-secondary">${st.has_dvd5 ? "Seek DVD9 Upgrade" : "Add Full DVD to Wishlist"}</button>` : ""}
        </div>
      </div>

      <div class="detail-layout">
        <div class="stack gap-md">
          ${m.files.length ? `
            <div id="playerMount"></div>
          ` : ""}

          <div class="panel" style="padding:0">
            <div class="subtabs">
              <button data-detail-tab="details" class="tab-btn ${state.detailTab === "details" ? "active" : ""}">Details</button>
              ${m.files.length ? `<button data-detail-tab="files" class="tab-btn ${state.detailTab === "files" ? "active" : ""}">File Info (${m.files.length})</button>` : ""}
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
                                <div class="muted small">${esc(p.role)}${p.role && p.age_at_movie ? " · " : ""}${p.age_at_movie ? `<strong style="color:var(--fg)">${p.age_at_movie} yo</strong>` : ""}</div>
                              </div>
                            </button>
                            <div class="cast-tags" data-cast-tags="${p.id}">${castTagsHtml(p)}</div>
                          </div>
                        `).join("")}
                      </div>
                    ` : `<p class="muted small">No performers linked yet.</p>`}
                    <form id="addCastForm" class="row wrap gap-xs" style="margin-top:12px">
                      <input id="addCastName" class="input flex-1" type="text" placeholder="Add performer name to cast..." required />
                      <button type="submit" class="btn btn-secondary">+ Add to Cast</button>
                    </form>
                  </div>

                  <div>
                    <div class="muted small" style="font-weight:700;text-transform:uppercase;margin-bottom:8px">Tags</div>
                    <div id="movieTags" class="row wrap gap-xs">${movieTagsHtml(m.tags)}</div>
                  </div>
                </div>
              ` : state.detailTab === "files" ? `
                ${renderFileInfo(m.files)}
              ` : `
                <form id="editMovieForm" class="stack gap-md">
                  <div class="grid-2 gap-sm">
                    <label class="field"><span>Title</span><input name="title" class="input" value="${esc(m.title)}" /></label>
                    <label class="field"><span>Year</span><input name="year" type="number" class="input" value="${m.year || ""}" /></label>
                    <label class="field"><span>Studio</span><input name="studio" class="input" value="${esc(m.studio)}" /></label>
                    <label class="field"><span>Director</span><input name="director" class="input" value="${esc(m.director)}" /></label>
                    <label class="field"><span>Runtime (min)</span><input name="runtime" type="number" class="input" value="${m.runtime || 0}" /></label>
                  </div>
                  <div class="field"><span>Tags</span><div id="movieTagPicker"></div></div>
                  <div class="field"><label for="moviePageLink">Get the data from a movie page</label>
                    <div class="row gap-sm">
                      <input id="moviePageLink" class="input mono flex-1" style="min-width:0" placeholder="https://www.iafd.com/title.rme/..." />
                      <button type="button" id="moviePageBtn" class="btn btn-secondary">Get Data</button>
                    </div>
                  </div>
                  <div class="field"><span>Sources</span>
                    <div id="sourceRows" class="stack gap-xs">${(m.urls || []).map(sourceRowHtml).join("")}</div>
                    <div><button type="button" id="addSourceBtn" class="btn btn-secondary">+ Add Source</button></div>
                  </div>
                  <label class="field"><span>Front Cover URL</span><input name="poster_url" class="input mono" placeholder="https://..." value="${esc(m.poster_url)}" /></label>
                  <label class="field"><span>Back Cover URL</span><input name="back_url" class="input mono" placeholder="https://..." value="${esc(m.back_url)}" /></label>
                  <div><button type="button" class="btn btn-secondary" data-search-cover>Search Cover Online</button></div>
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
            ${m.poster_url ? `
              <button type="button" id="zoomCoverBtn" class="cover-flip" aria-label="Enlarge the cover">
                ${posterHtml(m)}
                ${m.back_url ? `<div class="poster-box cover-back"><img src="${esc(m.back_url)}" alt="Back cover" /></div>` : ""}
              </button>` : posterHtml(m)}
            <div class="stack gap-xs" style="padding:14px">
              <div class="kv"><span class="kv-label">Year</span><span>${m.year || "—"}</span></div>
              <div class="kv"><span class="kv-label">Runtime</span><span>${m.runtime ? m.runtime + " min" : "—"}</span></div>
              <div class="kv"><span class="kv-label">Studio</span>${m.studio ? `<button type="button" class="kv-link" data-studio="${esc(m.studio)}">${esc(m.studio)}</button>` : "<span>—</span>"}</div>
              ${m.collection ? `<div class="kv"><span class="kv-label">Collection</span><button type="button" class="kv-link" data-collection-key="${esc(m.collection.key)}" data-label="${esc(m.collection.label)}" title="${m.collection.count} movie(s), owned and in the Wishlist">${esc(m.collection.label)}</button></div>` : ""}
              <div class="kv"><span class="kv-label">Director</span><span>${esc(m.director || "—")}</span></div>
              ${(m.same_disc || []).length ? `<div class="kv"><span class="kv-label">Same disc</span><div class="stack" style="align-items:flex-end;min-width:0">${m.same_disc.map((x) => `
                <div class="row" style="gap:2px"><button type="button" class="kv-link" data-open-movie="${x.id}">${esc(x.title)}</button><button type="button" class="icon-btn unshare" data-unshare="${x.id}" data-title="${esc(x.title)}" title="Not on this disc" aria-label="${esc(x.title)} is not on this disc">×</button></div>`).join("")}</div></div>` : ""}
              ${m.wanted ? `
              <form id="wishForm" class="stack gap-xs divider-top pt-md">
                <span class="kv-label small">Wishlist</span>
                <div class="row gap-xs">
                  <select name="target_format" class="select flex-1" aria-label="Wanted format">${["DVD9", "DVD5", "Any DVD"].map((x) => `<option ${m.wanted === x ? "selected" : ""}>${x}</option>`).join("")}</select>
                  <select name="priority" class="select flex-1" aria-label="Priority">${["High", "Medium", "Low"].map((x) => `<option ${m.wanted_priority === x ? "selected" : ""}>${x}</option>`).join("")}</select>
                </div>
                <div class="row gap-xs">
                  <input name="notes" class="input flex-1" placeholder="Notes" value="${esc(m.wanted_notes)}" />
                  <button type="submit" class="btn btn-secondary">Save</button>
                </div>
              </form>` : ""}
              <div class="kv divider-top pt-md" style="align-items:flex-start">
                <span class="kv-label">Sources</span>
                <div class="row wrap gap-xs" style="justify-content:flex-end">
                  ${(m.urls && m.urls.length)
                    ? m.urls.map((u) => `<a class="badge" href="${esc(u.url)}" target="_blank" rel="noopener noreferrer" title="${esc(u.url)}">${esc(u.label)} ↗</a>`).join("")
                    : scraperLinkHtml(m.scraper_source, m.scraper_id)}
                </div>
              </div>
              ${m.poster_url ? "" : `<button type="button" class="btn btn-secondary" data-search-cover>Search Cover Online</button>`}
            </div>
          </div>
        </aside>
      </div>
    </div>`;
}

function sourceRowHtml(u) {
  return `<div class="row gap-xs source-row" data-label="${esc(u.label)}" data-url="${esc(u.url)}">
    <input class="input mono flex-1" style="min-width:0" aria-label="Address of the source" placeholder="https://..." value="${esc(u.url)}" />
    <button type="button" class="icon-btn" data-remove-source title="Remove source" aria-label="Remove source">×</button>
  </div>`;
}

// A changed address gets a new label, chosen by the server
const editedSources = () => [...document.querySelectorAll("#sourceRows .source-row")]
  .map((row) => ({ row, url: row.querySelector("input").value.trim() })).filter((x) => x.url)
  .map(({ row, url }) => ({ label: url === row.dataset.url ? row.dataset.label : "", url }));

function renderPerformersView() {
  const f = state.perf;
  const filtered = state.search || f.gender || f.country || f.missing || f.min_movies;
  if (!state.perfTotal && !filtered) {
    return `<div class="empty"><h3>No performers yet</h3><p>Scrape a movie to automatically import its cast and portraits.</p></div>`;
  }
  const unused = state.summary.unused_performers || 0;
  const pages = Math.max(1, Math.ceil(state.perfTotal / state.perPage));
  const first = (f.page - 1) * state.perPage + 1;
  const select = (key, label, options) => `
    <select class="select" data-perf-filter="${key}" aria-label="${label}">
      ${options.map(([v, text]) => `<option value="${esc(v)}" ${f[key] === v ? "selected" : ""}>${esc(text)}</option>`).join("")}
    </select>`;
  return `
    <div class="stack gap-md">
      <div class="toolbar">
        <div class="row wrap gap-sm">
          ${select("gender", "Gender", [["", "All Genders"], ...state.genders.map((g) => [g, g])])}
          ${select("country", "Country", [["", "All Countries"], ...state.countries.map((c) => [c, c])])}
          ${select("min_movies", "Number of movies", [["", "Any Number of Movies"], ["2", "2 movies or more"], ["5", "5 movies or more"], ["10", "10 movies or more"]])}
          ${select("missing", "Missing data", [["", "Complete & incomplete"], ["PHOTO", "No photo"], ["BORN", "No birth date"]])}
        </div>
        <div class="row wrap gap-sm">
          ${select("sort", "Sort", [["name", "Sort: Name A–Z"], ["movies", "Sort: Most Movies"], ["youngest", "Sort: Youngest"], ["added", "Sort: Recently Added"]])}
        </div>
      </div>
      ${unused ? `
        <div class="toolbar">
          <span class="small muted">${unused} performer(s) are not in any movie.</span>
          <button id="delUnusedPerfBtn" class="btn btn-secondary">Remove them</button>
        </div>` : ""}
      <div class="row wrap justify-between gap-sm small muted">
        <span>${state.perfTotal ? `Showing ${first}–${first + state.performers.length - 1} of ${state.perfTotal} performer(s)` : "0 performers"}</span>
        ${pagerHtml(f.page, pages)}
      </div>
      ${state.perfTotal ? "" : `<div class="empty"><h3>No performers match these filters</h3></div>`}
      <div class="poster-grid">
        ${state.performers.map((p) => `
          <button class="movie-card" data-open-performer="${p.id}">
            ${portraitHtml(p)}
            <div class="card-body">
              <div class="card-title">${esc(p.name)}</div>
              <div class="muted small">${esc(p.country || "—")} ${p.born ? "· " + esc(p.born.slice(0, 4)) : ""}</div>
              <div class="card-foot">
                <span>${p.movie_count} ${p.movie_count === 1 ? "movie" : "movies"}</span>
              </div>
            </div>
          </button>`).join("")}
      </div>
      ${pages > 1 ? `<div class="row justify-between small muted"><span></span>
        <div class="row gap-xs">
          <button data-page="${f.page - 1}" class="btn-pill" ${f.page <= 1 ? "disabled" : ""}>‹ Prev</button>
          <span class="mono" style="padding:0 6px">${f.page} / ${pages}</span>
          <button data-page="${f.page + 1}" class="btn-pill" ${f.page >= pages ? "disabled" : ""}>Next ›</button>
        </div></div>` : ""}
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
                  ${posterHtml(m)}
                  <div class="card-body">
                    <div class="title-row"><div class="card-title" title="${esc(m.title)}">${esc(m.title)}</div>${copyTitleHtml(m.title)}</div>
                    <div class="muted small">${m.year || "—"} ${m.role ? "· as " + esc(m.role) : ""}</div>
                    <div class="card-badges" style="justify-content:flex-start">${formatBadge(m)}</div>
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

const REVIEW_KINDS = [["all", "All"], ["choice", "Choose"], ["not_found", "Not found"], ["no_cover", "No cover"]];

const nothingFound = (what) => `<div class="empty"><h3>No ${what} match "${esc(state.search)}"</h3></div>`;

function renderReviewView() {
  const count = (kind) => state.review.filter((m) => kind === "all" || m.reason === kind).length;
  if (!state.review.length && state.search) return nothingFound("movies to review");
  if (!state.review.length) {
    return `<div class="empty"><h3>Nothing to review</h3><p>Movies appear here when automatic scraping finds several matches, no match, or no cover.</p></div>`;
  }
  const items = state.review.filter((m) => state.reviewKind === "all" || m.reason === state.reviewKind);
  const shown = items.slice(0, 50);
  const note = { choice: "", not_found: "Not found on any site. Search with another title, or fill in the details by hand.", no_cover: "No cover found." };
  return `
    <div class="stack gap-md">
      <div class="toolbar">
        <div class="row wrap gap-xs">
          ${REVIEW_KINDS.map(([k, lbl]) => `<button data-review-kind="${k}" class="btn-pill ${state.reviewKind === k ? "active" : ""}">${lbl} (${count(k)})</button>`).join("")}
        </div>
        <span class="muted small">${items.length > shown.length ? `Showing the first ${shown.length}. ` : ""}Your titles and years are kept.</span>
      </div>
      ${items.length ? "" : `<div class="empty"><h3>Nothing here</h3></div>`}
      ${shown.map((m) => `
        <div class="panel stack gap-sm" data-review-row="${m.id}">
          <div class="row wrap justify-between gap-sm">
            <div style="min-width:0">
              <button class="chip" data-open-movie="${m.id}"><strong>${esc(m.title)}</strong> ${m.year || ""}</button>
              <div class="mono muted small" style="margin-top:6px;word-break:break-all">${esc((m.files[0]?.path || "").split("/").pop())}</div>
              ${note[m.reason] ? `<div class="small" style="margin-top:4px">${note[m.reason]}</div>` : ""}
            </div>
            <div class="row wrap gap-xs">
              ${m.reason === "no_cover" ? "" : `<button class="btn btn-secondary" data-review-manual="${m.id}">Search manually</button>`}
              ${m.reason === "choice" ? "" : `
                <button class="btn btn-secondary" data-review-cover="${m.id}">Find cover</button>
                <button class="btn btn-secondary" data-review-edit="${m.id}">Edit by hand</button>`}
              <button class="btn btn-secondary" data-review="${m.id}" data-action="dismiss">${m.reason === "choice" ? "None of these" : "Remove from list"}</button>
            </div>
          </div>
          ${m.candidates.length ? `
            <div class="stack gap-xs">
              <div class="row wrap justify-between gap-sm">
                <strong class="small">Which movie is it?</strong>
                ${m.candidates.some((c) => !c.poster_url) ? `<button type="button" class="btn-pill" data-candidate-covers="${m.id}">Show covers</button>` : ""}
              </div>
              ${m.candidates.map((c, i) => `
                <div class="list-item candidate">
                  <div class="candidate-cover" data-candidate-cover="${esc(c.title)}">${c.poster_url ? `<img src="${esc(imgSrc(c.poster_url))}" alt="" loading="lazy" />` : ""}</div>
                  <div class="flex-1">
                    <strong>${esc(c.title)}</strong> <span class="${c.year === m.year ? "" : "muted"}">${c.year || "no year"}</span>
                    <div class="muted small">${esc([c.studio, c.scraper_source].filter(Boolean).join(" · "))}
                      ${/^https?:/.test(c.scraper_id) ? ` · <a href="${esc(c.scraper_id)}" target="_blank" rel="noopener noreferrer">Open page ↗</a>` : ""}</div>
                  </div>
                  <button class="btn btn-primary" data-review="${m.id}" data-action="match" data-index="${i}">Use this</button>
                </div>`).join("")}
            </div>` : ""}
          ${m.cover_candidates.length ? `
            <div class="stack gap-xs">
              <strong class="small">Which cover is it?</strong>
              <div class="poster-grid">
                ${m.cover_candidates.map((c, i) => `
                  <button class="movie-card" data-review="${m.id}" data-action="cover" data-index="${i}" title="Use this cover">
                    <div class="poster-box"><img src="${esc(imgSrc(c.image_url))}" data-fallback="${esc(imgSrc(c.thumbnail_url))}" alt="" loading="lazy" /></div>
                    <div class="card-body">
                      <div class="card-title" style="white-space:normal">${esc(c.title)}</div>
                      <div class="muted small">${esc(c.source)}${c.width ? ` · ${c.width} × ${c.height}` : ""}</div>
                    </div>
                  </button>`).join("")}
              </div>
            </div>` : ""}
        </div>`).join("")}
    </div>`;
}

const MAX_MISSING = 60; // shown per series

function volumesHtml(s) {
  const owned = s.owned.map((o) => ({ n: o.number, html: `
    <button type="button" class="volume" data-open-movie="${o.id}" title="${esc(o.title)}${o.year ? ` (${o.year})` : ""}">
      ${o.poster_url ? `<img src="${esc(imgSrc(o.poster_url))}" alt="" loading="lazy" />` : ""}<span>${o.number}</span>
    </button>` }));
  const missing = s.missing.slice(0, MAX_MISSING).map((n) => ({ n, html: `
    <div class="volume missing" title="${s.wanted.includes(n) ? "In your Wishlist" : "Missing"}"><strong>${n}</strong><small>${s.wanted.includes(n) ? "Wishlist" : "Missing"}</small></div>` }));
  return [...owned, ...missing].sort((a, b) => a.n - b.n).map((v) => v.html).join("");
}

function renderCollectionsView() {
  const isSeries = state.collection === "series";
  const all = state[state.collection];
  const items = isSeries && state.onlyIncomplete ? all.filter((s) => s.missing.length) : all;
  return `
    <div class="stack gap-md">
      <div class="toolbar">
        <div class="row gap-xs">
          <button data-collection="series" class="btn-pill ${isSeries ? "active" : ""}">Series</button>
          <button data-collection="studios" class="btn-pill ${isSeries ? "" : "active"}">Studios</button>
        </div>
        <div class="row wrap gap-sm small">
          ${isSeries ? `<label class="row gap-xs" style="cursor:pointer"><input type="checkbox" id="onlyIncompleteChk" ${state.onlyIncomplete ? "checked" : ""} /> Only incomplete series</label>` : ""}
          <span class="muted">${items.length} ${isSeries ? "series" : "studios"}</span>
        </div>
      </div>
      ${!items.length && state.search ? nothingFound(isSeries ? "series" : "studios") : !items.length && all.length ? `<div class="empty"><h3>Every series is complete</h3></div>`
      : !items.length ? `<div class="empty"><h3>Nothing here yet</h3><p>${isSeries ? "Numbered titles are grouped here." : "Studios appear once movies have metadata."}</p></div>`
      : isSeries ? items.map((s) => `
        <div class="panel stack gap-sm">
          <div class="row wrap justify-between gap-sm">
            <div><button type="button" class="kv-link" data-collection-key="${esc(s.key)}" data-label="${esc(s.key.includes("|") ? `${s.name} (${s.studio})` : s.name)}"><strong>${esc(s.name)}</strong></button> <span class="muted small">${esc(s.studio)}</span>
              <div class="muted small">${s.owned.length} owned${s.missing.length ? ` · ${s.missing.length} missing up to ${s.owned[s.owned.length - 1].number}` : " · no gaps"}</div></div>
            ${s.missing.length > s.wanted.length ? `<button class="btn btn-secondary" data-wish-series="${all.indexOf(s)}">Add missing to Wishlist</button>` : ""}
          </div>
          <div class="volumes">${volumesHtml(s)}</div>
          ${s.missing.length > MAX_MISSING ? `<div class="muted small">and ${s.missing.length - MAX_MISSING} more missing volumes</div>` : ""}
        </div>`).join("")
      : `<div class="panel row wrap gap-sm">${items.map((s) => `<button class="chip" data-studio="${esc(s.name)}">${esc(s.name)} <span class="badge">${s.count}</span></button>`).join("")}</div>`}
    </div>`;
}

function renderTagsView() {
  if (!state.tags.length && state.search) return nothingFound("tags");
  if (!state.tags.length) {
    return `<div class="empty"><h3>No tags yet</h3><p>Tags are automatically imported when you scrape movies.</p></div>`;
  }
  return `
    <div class="stack gap-md">
      <form id="mergeTagsForm" class="toolbar">
        <div class="row wrap gap-sm flex-1">
          <strong class="small">Merge Tags</strong>
          <div id="mergeTagSource" class="merge-tag"></div>
          <span class="muted small">into</span>
          <div id="mergeTagTarget" class="merge-tag"></div>
          <button type="submit" class="btn btn-primary">Merge</button>
        </div>
      </form>
      <div class="panel stack gap-md">
        <input id="tagListSearch" class="input" style="max-width:300px" placeholder="Find a tag…" aria-label="Find a tag" />
        <div class="row wrap gap-sm">
          ${state.tags.map((t) => `
            <span class="chip" data-tag-name="${esc(t.name.toLowerCase())}" style="padding-right:6px">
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
          <div class="row wrap gap-sm">
            <button id="tasksRefreshBtn" class="btn btn-secondary">Refresh</button>
            <button id="identifyAllBtn" class="btn btn-secondary">Identify…</button>
            <button id="autoScrapeBtn" class="btn btn-primary">Auto-Scrape Now</button>
            <button id="tasksScanBtn" class="btn btn-secondary">Scan Library</button>
          </div>
        </div>
        ${state.tasks.length ? `
          <div class="stack gap-xs">
            ${state.tasks.map((t) => `
              <div class="list-item">
                <div class="stack gap-xs">
                  <div class="row gap-xs">
                    <strong>${esc(t.name)}</strong>
                    <span class="${["error", "interrupted", "cancelled"].includes(t.status) ? "badge badge-high" : (t.status === "running" ? "badge badge-mp4" : "badge badge-dvd9")}">${esc(t.status)}</span>
                  </div>
                  <div class="muted small">${t.total && t.status === "running" ? `${t.done} / ${t.total} · ` : ""}${esc(t.detail || "")}</div>
                </div>
                <span class="mono muted small">${esc(fmtUtc(t.started_at))}</span>
                ${t.status === "running" && t.cancellable ? `<button class="btn btn-secondary" data-cancel-task="${t.id}">Stop</button>` : ""}
                ${t.status !== "running" ? `<button class="icon-btn" data-dismiss-task="${t.id}" title="Remove from the list">×</button>` : ""}
              </div>`).join("")}
          </div>
        ` : `<div class="muted small">Nothing is running. Finished tasks leave this list after a minute, and their results stay in the logs below.</div>`}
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
                    <td class="mono muted small" style="white-space:nowrap">${esc(fmtUtc(e.time))}</td>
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

const SETTINGS_TABS = [["library", "Library"], ["scrapers", "Scrapers"], ["covers", "Covers &amp; Proxy"], ["maintenance", "Maintenance"], ["backups", "Backups"]];
const CLEAN_KINDS = [["covers", "Covers", "Front and back covers that were replaced, or whose movie is gone"], ["photos", "Performer photos", "Photos that were replaced, or whose performer is gone"], ["previews", "Video previews", "Player previews of files that are no longer in the library"]];
const fileSize = (n) => (n >= 1073741824 ? `${(n / 1073741824).toFixed(2)} GB` : n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.ceil(n / 1024)} KB`);

function cleanResultHtml(r) {
  const kept = [
    r.for_backups && `${r.for_backups} used only by backups`,
    r.recent && `${r.recent} less than an hour old`,
    r.unknown && `${r.unknown} not created by the app`,
  ].filter(Boolean);
  const folder = r.kind === "covers" ? "posters" : r.kind === "photos" ? "performers" : "";
  const name = (n) => (folder && !/\.(partial|tmp)$/.test(n) ? `<a href="/assets/${folder}/${encodeURIComponent(n)}" target="_blank" rel="noopener">${esc(n)}</a>` : esc(n));
  return `
    <div class="small"><span class="badge ${r.unused ? "badge-mp4" : "badge-dvd9"}">${r.unused ? `${r.unused} unused · ${fileSize(r.unused_bytes)}` : "Nothing to clean"}</span>
      <span class="muted">of ${r.files} files, ${fileSize(r.bytes)}${kept.length ? `. Kept: ${kept.join(", ")}` : ""}</span></div>
    ${r.names.length ? `<details class="advanced"><summary>Show the files</summary>
      <div class="mono small clean-files">${r.names.map(name).join("<br>")}${r.unused > r.names.length ? `<br>… and ${r.unused - r.names.length} more` : ""}</div></details>` : ""}`;
}
const NEEDS_KEY = ["Built-in", "Stash-Box", "JSON API"];

function renderSettingsView() {
  const auto = state.settings || { cover_sources: [] };
  const proxy = auto.proxy || { type: "http", scope: "restricted", host: "", username: "" };
  const isMainstream = (s) => s.type === "Built-in";
  const scraperRow = (s) => `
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
                ${NEEDS_KEY.includes(s.type) ? `
                  <details class="advanced" ${s.has_api_key ? "" : "open"}>
                    <summary>${s.has_api_key ? "API key saved. Change it" : "No API key"}</summary>
                    <div class="row gap-xs">
                      <input type="password" class="input flex-1" style="min-width:0" data-scraper-key="${s.id}" autocomplete="new-password" placeholder="Paste API key…" />
                      <button type="button" class="btn btn-secondary" style="white-space:nowrap" data-save-key="${s.id}">Save Key</button>
                    </div>
                  </details>` : ""}
              </div>
              <div class="row gap-xs">
                <button type="button" class="btn btn-secondary" data-test-scraper="${s.id}">Test</button>
                ${!s.builtin ? `<button type="button" class="icon-btn" data-del-scraper="${s.id}" title="Remove">×</button>` : ""}
              </div>
            </div>`;
  const activeFolders = state.folders.filter((f) => f.enabled).length;
  const sections = {
    library: () => `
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

      <div class="panel stack gap-md">
        <div>
          <h2 style="margin:0;font-size:16px">Automatic Scan and Scrape</h2>
          <p class="muted small" style="margin:2px 0 0">Scraping finds metadata, covers and performer details. Only empty fields are filled in, and movies marked Organized are skipped. Uncertain matches go to Review.</p>
        </div>
        <label class="row gap-sm small">Scan the library
          <select id="scanIntervalSelect" class="select">
            ${[[0, "only when I click Scan"], [6, "every 6 hours"], [12, "every 12 hours"], [24, "every day"], [168, "every week"]].map(([h, lbl]) => `<option value="${h}" ${Number(auto.scan_interval_hours) === h ? "selected" : ""}>${lbl}</option>`).join("")}
          </select>
        </label>
        <label class="row gap-sm small" style="cursor:pointer"><input type="checkbox" id="autoScrapeChk" ${auto.auto_scrape ? "checked" : ""} /> Scrape automatically after each scan and at startup</label>
      </div>`,
    scrapers: () => `
      <div class="panel stack gap-md">
        <div class="row justify-between wrap gap-sm">
          <div>
            <h2 style="margin:0;font-size:16px">Scrapers</h2>
            <p class="muted small" style="margin:2px 0 0">Where metadata comes from. Checked scrapers are used, and the menu chooses for what.</p>
          </div>
          <span class="badge">${state.scrapers.filter((s) => s.enabled).length} enabled</span>
        </div>

        <label class="row wrap gap-sm small"><span class="muted">Title used by Test</span>
          <input id="scraperTestQueryInput" class="input flex-1" type="text" value="${esc(state.scraperTestQuery || sanitizeQuery(state.summary.sample_title))}" placeholder="Heat" />
        </label>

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

        <div class="stack gap-xs">
          ${state.scrapers.filter((s) => !isMainstream(s)).map(scraperRow).join("")}
          ${state.scrapers.some(isMainstream) ? `
            <details class="advanced" ${state.scrapers.some((s) => isMainstream(s) && s.enabled) ? "open" : ""}>
              <summary>Mainstream movie scrapers (TMDB, OMDb)</summary>
              <div class="stack gap-xs">${state.scrapers.filter(isMainstream).map(scraperRow).join("")}</div>
            </details>` : ""}
        </div>

        <details class="advanced divider-top pt-md">
        <summary>Add a scraper by address or file</summary>
        <form id="addScraperForm" class="stack gap-sm">
          <p class="muted small" style="margin:0">YAML files go into <span class="mono">${esc(state.scrapersDir)}</span>. To install them from GitHub, use the repositories below.</p>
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
            <input id="newScraperKey" class="input" style="max-width:160px" placeholder="API key" hidden />
            <button type="submit" class="btn btn-primary">+ Add</button>
          </div>
        </form>
        </details>
      </div>

      <div class="panel stack gap-md">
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
      </div>`,
    covers: () => `
      <div class="panel stack gap-md">
        <div>
          <h2 style="margin:0;font-size:16px">Cover Sites</h2>
          <p class="muted small" style="margin:2px 0 0">The preferred one first.</p>
        </div>
        <div class="stack gap-xs small">
          <div class="stack gap-xs">
            ${(auto.cover_order || []).map((c, i, all) => `
              <div class="list-item cover-site">
                <label class="row gap-sm flex-1" style="cursor:pointer"><span class="muted">${i + 1}</span><input type="checkbox" data-cover-source="${c}" ${auto.cover_sources.includes(c) ? "checked" : ""} /> ${c}</label>
                <button type="button" class="icon-btn" data-move-cover-site="${c}" data-step="-1" title="Move up" aria-label="Move ${c} up" ${i ? "" : "disabled"}>↑</button>
                <button type="button" class="icon-btn" data-move-cover-site="${c}" data-step="1" title="Move down" aria-label="Move ${c} down" ${i < all.length - 1 ? "" : "disabled"}>↓</button>
              </div>`).join("")}
          </div>
          <span class="muted">The first site that has the cover is used, whatever its size. After you change the order, the next run checks the covers again. TPDB is used only for movies without a cover. Adult Empire and AEBN are used only through the proxy${proxy.enabled ? "" : ", which is off"}.</span>
        </div>
        <label class="row gap-sm small" style="cursor:pointer"><input type="checkbox" id="improveCoversChk" ${auto.improve_covers ? "checked" : ""} /> Replace a cover when a site higher in the list has the same picture, and look for back covers</label>
      </div>

      <form id="proxyForm" class="panel stack gap-md">
        <div class="row justify-between wrap gap-sm">
          <div>
            <h2 style="margin:0;font-size:16px">Proxy</h2>
            <p class="muted small" style="margin:2px 0 0">Needed for Adult Empire and AEBN covers. User name and password are optional.</p>
          </div>
          <label class="row gap-xs small" style="cursor:pointer"><input type="checkbox" name="enabled" ${proxy.enabled ? "checked" : ""} /> Use proxy</label>
        </div>
        <div class="grid-2 gap-sm">
          <label class="field"><span>Type</span><select name="type" class="select" style="width:100%">
            <option value="http" ${proxy.type === "http" ? "selected" : ""}>HTTP</option>
            <option value="socks5" ${proxy.type === "socks5" ? "selected" : ""}>SOCKS5</option></select></label>
          <label class="field"><span>Use it for</span><select name="scope" class="select" style="width:100%">
            <option value="restricted" ${proxy.scope === "restricted" ? "selected" : ""}>Adult Empire and AEBN only</option>
            <option value="all" ${proxy.scope === "all" ? "selected" : ""}>All scraping</option></select></label>
          <label class="field"><span>Host</span><input name="host" class="input mono" placeholder="proxy.example.com" value="${esc(proxy.host)}" /></label>
          <label class="field"><span>Port</span><input name="port" type="number" min="1" max="65535" class="input mono" placeholder="1080" value="${proxy.port || ""}" /></label>
          <label class="field"><span>User name (optional)</span><input name="username" class="input" autocomplete="off" value="${esc(proxy.username)}" /></label>
          <label class="field"><span>Password (optional)</span><input name="password" type="password" class="input" autocomplete="new-password" placeholder="${proxy.has_password ? "Saved. Type to replace" : ""}" /></label>
        </div>
        <div class="row wrap gap-sm">
          <button type="submit" class="btn btn-primary">Save Proxy</button>
          <button type="button" id="testProxyBtn" class="btn btn-secondary">Test Sites</button>
        </div>
        <div id="proxyTestResult" class="stack gap-xs small"></div>
      </form>`,
    maintenance: () => {
      const { kinds, keep, results, busy } = state.clean;
      const unused = (results || []).reduce((n, r) => n + r.unused, 0);
      const bytes = (results || []).reduce((n, r) => n + r.unused_bytes, 0);
      return `
      <div class="panel stack gap-md">
        <div>
          <h2 style="margin:0;font-size:16px">Clean Generated Files</h2>
          <p class="muted small" style="margin:2px 0 0">Delete images and previews in <span class="mono">/config</span> that nothing uses any more. Your movie files are never touched. Check first: nothing is deleted until you confirm.</p>
        </div>
        <div class="stack gap-xs">
          ${CLEAN_KINDS.map(([k, label, about]) => {
            const r = (results || []).find((x) => x.kind === k);
            return `
            <div class="list-item"><div class="stack gap-xs flex-1">
              <label class="row gap-sm" style="cursor:pointer">
                <input type="checkbox" data-clean-kind="${k}" ${kinds.includes(k) ? "checked" : ""} ${busy ? "disabled" : ""} />
                <div><strong>${label}</strong><div class="muted small">${about}</div></div>
              </label>
              ${r ? cleanResultHtml(r) : ""}
            </div></div>`;
          }).join("")}
        </div>
        <label class="row gap-sm small" style="cursor:pointer"><input type="checkbox" id="cleanKeepChk" ${keep ? "checked" : ""} ${busy ? "disabled" : ""} />
          <span>Keep images that the automatic backups still use <span class="muted">· otherwise restoring one of them can leave covers and photos missing</span></span></label>
        <div class="row wrap gap-sm">
          <button type="button" id="cleanCheckBtn" class="btn btn-secondary" ${busy || !kinds.length ? "disabled" : ""}>${busy === "check" ? "Checking…" : results ? "Check Again" : "Check"}</button>
          ${unused ? `<button type="button" id="cleanDeleteBtn" class="btn btn-danger" ${busy ? "disabled" : ""}>${busy === "delete" ? "Deleting…" : `Delete ${unused} Unused File${unused === 1 ? "" : "s"} (${fileSize(bytes)})`}</button>` : ""}
        </div>
      </div>

      <div class="panel row wrap justify-between gap-sm">
        <div class="flex-1" style="min-width:220px">
          <h2 style="margin:0;font-size:16px">Optimize Database</h2>
          <p class="muted small" style="margin:2px 0 0">Rebuild the database file to free unused space and keep the lists fast. The app may not answer for a few seconds.</p>
        </div>
        <button type="button" id="optimizeDbBtn" class="btn btn-secondary" ${busy ? "disabled" : ""}>${busy === "optimize" ? "Optimizing…" : "Optimize"}</button>
      </div>`;
    },
    backups: () => `
      <div class="panel stack gap-md">
          <div>
            <h2 style="margin:0;font-size:16px">Full Backup</h2>
            <p class="muted small" style="margin:2px 0 0">One ZIP with the database, covers, performer photos and installed scrapers. Restore it here, on this or on a new installation. Restore only files that you downloaded yourself, because scrapers can run programs.</p>
          </div>
          <div class="row wrap gap-xs">
            <a class="btn btn-secondary" href="/api/backups/full" download>Download Full Backup</a>
            <button type="button" id="uploadBackupBtn" class="btn btn-secondary">Restore from File…</button>
            <input type="file" id="uploadBackupFile" accept=".zip,.db" hidden />
          </div>
      </div>

      <div class="panel stack gap-md">
        <div class="row justify-between wrap gap-sm">
          <div>
            <h2 style="margin:0;font-size:16px">Automatic Backups</h2>
            <p class="muted small" style="margin:2px 0 0">Saved in <span class="mono">/config/backups</span> before each automatic run. The latest 10 are kept. These hold the database, with your API keys and passwords, but no images.</p>
          </div>
          <div class="row wrap gap-xs">
            ${state.backups.length > 1 ? `<button type="button" id="deleteOldBackupsBtn" class="btn btn-danger">Delete Old Backups</button>` : ""}
            <button type="button" id="backupBtn" class="btn btn-secondary">Back Up Now</button>
          </div>
        </div>
        <div class="stack gap-xs" style="max-height:420px;overflow-y:auto">
          ${state.backups.length ? state.backups.map((b) => `
            <div class="list-item wrap gap-xs">
              <span class="small">${esc(new Date(b.created_at * 1000).toLocaleString("en-GB"))} <span class="muted">· ${(b.size_bytes / 1048576).toFixed(1)} MB</span></span>
              <div class="row gap-xs">
                <a class="btn btn-secondary" href="/api/backups/download?name=${encodeURIComponent(b.name)}" download>Download ZIP</a>
                <button type="button" class="btn btn-secondary" data-restore="${esc(b.name)}">Restore</button>
                <button type="button" class="btn btn-danger" data-delete-backup="${esc(b.name)}">Delete</button>
              </div>
            </div>`).join("") : `<div class="muted small">No backups yet.</div>`}
        </div>
      </div>

      <div class="panel stack gap-sm" style="border-color: var(--danger-bd)">
        <div class="row wrap justify-between gap-sm">
          <div>
            <h2 style="margin:0;font-size:16px;color:var(--danger-fg)">Clear Database</h2>
            <p class="muted small" style="margin:2px 0 0">Delete all movies, performers, wishlist items, and downloaded images and previews in <span class="mono">/config</span>.</p>
          </div>
          <button type="button" id="openClearDbBtn" class="btn btn-danger">Clear Database</button>
        </div>
      </div>`,
  };
  return `
    <div class="stack gap-md settings">
      <nav class="subtabs" aria-label="Settings">
        ${SETTINGS_TABS.map(([k, label]) => `<button data-settings-tab="${k}" class="tab-btn ${state.settingsTab === k ? "active" : ""}">${label}</button>`).join("")}
      </nav>
      ${sections[state.settingsTab]()}
    </div>`;
}

// ---------- Main Render & Events ----------
function render() {
  document.querySelectorAll(".tab-btn[data-tab]").forEach((b) => b.classList.toggle("active", b.dataset.tab === state.tab));
  const out = document.getElementById("tabContent");
  if (state.selectedMovie) out.innerHTML = renderMovieDetailView();
  else if (state.selectedPerformer) out.innerHTML = renderPerformerDetailView();
  else if (state.tab === "movies") out.innerHTML = renderMoviesView();
  else if (state.tab === "review") out.innerHTML = renderReviewView();
  else if (state.tab === "collections") out.innerHTML = renderCollectionsView();
  else if (state.tab === "wishlist") out.innerHTML = renderMoviesView();
  else if (state.tab === "performers") out.innerHTML = renderPerformersView();
  else if (state.tab === "tags") out.innerHTML = renderTagsView();
  else if (state.tab === "tasks") out.innerHTML = renderTasksView();
  else if (state.tab === "settings") out.innerHTML = renderSettingsView();
  mountPlayer(state.selectedMovie ? state.selectedMovie.files[state.selectedFileIdx] : null);
  bindEvents();
  syncAddress();
  syncSearch();
  if (state.shownTab !== state.tab) {
    state.shownTab = state.tab;
    const nav = document.querySelector(".nav-scroll");
    const tab = nav.querySelector(".tab-btn.active");
    if (tab) nav.scrollLeft += tab.getBoundingClientRect().left - nav.getBoundingClientRect().left - (nav.clientWidth - tab.offsetWidth) / 2;
  }
}

// ---------- Cover Zoom ----------
function openCoverZoom(m) {
  const box = document.getElementById("coverZoom");
  const showBack = document.querySelector(".cover-back") && matchMedia("(hover: hover)").matches;
  const images = [["Front", m.poster_url], ["Back", m.back_url]].filter(([, url]) => url);
  let current = showBack && images.length > 1 ? 1 : 0;
  const draw = () => {
    box.innerHTML = `
      <img src="${esc(images[current][1])}" alt="${images[current][0]} cover of ${esc(m.title)}" />
      <div class="zoom-bar">
        ${images.length > 1 ? images.map(([label], i) => `<button type="button" class="btn-pill ${i === current ? "active" : ""}" data-zoom="${i}">${label}</button>`).join("") : ""}
        <button type="button" class="btn-pill" data-zoom-close>Close</button>
      </div>`;
  };
  draw();
  box.classList.remove("hidden");
  const close = () => { box.classList.add("hidden"); document.removeEventListener("keydown", onKey); };
  const onKey = (e) => {
    if (e.key === "Escape") close();
    if (["ArrowLeft", "ArrowRight"].includes(e.key) && images.length > 1) { current = 1 - current; draw(); }
  };
  document.addEventListener("keydown", onKey);
  box.onclick = (e) => {
    if (e.target.dataset.zoom === undefined) return close();
    current = Number(e.target.dataset.zoom);
    draw();
  };
}

// ---------- Addresses ----------
// Every page has an address, so the browser's Back button, reload and bookmarks work
const TABS = ["movies", "review", "collections", "wishlist", "performers", "tags", "tasks", "settings"];
const pageAddress = () => (state.selectedMovie ? `#/movie/${state.selectedMovie.id}` : state.selectedPerformer ? `#/performer/${state.selectedPerformer.id}` : state.tab === "settings" ? `#/settings/${state.settingsTab}` : `#/${state.tab}`);

function leavePage() {
  history.replaceState({ ...history.state, scroll: window.scrollY }, "");
}

function syncAddress() {
  const address = pageAddress();
  if (location.hash === address) return;
  const first = !history.state;
  history[first ? "replaceState" : "pushState"]({ tab: state.tab, depth: first ? 0 : (history.state.depth || 0) + 1 }, "", address);
}

async function openAddress() {
  const [, kind, id] = location.hash.split("/");
  const saved = history.state || {};
  Object.assign(state, { selectedMovie: null, selectedPerformer: null });
  const previous = state.tab;
  state.tab = TABS.includes(kind) ? kind : TABS.includes(saved.tab) ? saved.tab : kind === "performer" ? "performers" : "movies";
  if (state.tab !== previous) { state.search = ""; clearFilters(); }
  if (state.tab === "settings" && SETTINGS_TABS.some(([k]) => k === id)) state.settingsTab = id;
  if (!history.state) history.replaceState({ tab: state.tab, depth: 0 }, "");
  try {
    if (kind === "movie" && id) {
      Object.assign(state, { selectedMovie: await api(`/api/movies/${Number(id)}`), selectedFileIdx: 0, detailTab: "details" });
      render();
    } else if (kind === "performer" && id) {
      Object.assign(state, { selectedPerformer: await api(`/api/performers/${Number(id)}`), perfDetailTab: "movies" });
      render();
    } else await loadCurrentTab();
  } catch (e) {
    await loadCurrentTab(); // deleted in the meantime
  }
  window.scrollTo({ top: saved.scroll || 0 });
}
history.scrollRestoration = "manual";
window.addEventListener("popstate", openAddress);

function goBack() {
  if (history.state?.depth) return history.back();
  Object.assign(state, { selectedMovie: null, selectedPerformer: null });
  return loadCurrentTab();
}

// ---------- Status Bar & Automation ----------
let summaryTimer = null;
async function refreshSummary() {
  clearTimeout(summaryTimer);
  const before = state.summary;
  try { state.summary = await api("/api/summary"); } catch (e) { /* the server may be restarting */ }
  const { running, review } = state.summary;
  const libraryChanged = before.movies !== undefined && (before.movies !== state.summary.movies || before.wishlist !== state.summary.wishlist);
  const count = document.getElementById("reviewCount");
  count.textContent = review;
  count.classList.toggle("hidden", !review);
  const bar = document.getElementById("taskBar");
  const task = running.find((t) => t.total) || running[0];
  bar.classList.toggle("hidden", !task);
  if (task) {
    bar.innerHTML = `
      <div class="container">
        <strong>${esc(task.name)}</strong>
        ${task.total ? `<div class="progress"><div style="width:${Math.round((task.done / task.total) * 100)}%"></div></div><span class="mono">${task.done}/${task.total}</span>` : ""}
        <span class="task-text muted">${esc(task.detail)}</span>
        ${task.cancellable ? `<button class="btn btn-secondary" data-cancel-task="${task.id}">Stop</button>` : ""}
      </div>`;
    bindCancel(bar);
  }
  const inList = !state.selectedMovie && !state.selectedPerformer;
  const ended = before.running.some((t) => !running.some((r) => r.id === t.id));
  // Movies just added to the Wishlist show their details as soon as each one is ready
  const wishes = (list) => list.find((t) => t.name === "Add to Wishlist");
  const nextWish = state.tab === "wishlist" && wishes(before.running) && wishes(running) && wishes(before.running).done !== wishes(running).done;
  if (state.selectedMovie && !state.selectedMovie.scraper_source && (ended || nextWish)) refreshOpenMovie();
  if ((ended || nextWish) && inList && ["movies", "wishlist", "collections", "tasks"].includes(state.tab)) loadCurrentTab();
  else if (libraryChanged && inList && state.tab === "collections") loadCurrentTab();
  else if (state.tab === "tasks" && !state.selectedMovie && !state.selectedPerformer && (running.length || state.tasks.length)) loadCurrentTab();
  summaryTimer = setTimeout(refreshSummary, running.length ? 4000 : state.tab === "tasks" && state.tasks.length ? 15000 : 30000);
}

// The page of a movie whose details arrived while it was open
async function refreshOpenMovie() {
  const { id } = state.selectedMovie;
  try {
    const movie = await api(`/api/movies/${id}`);
    const busy = state.editing || state.detailTab !== "details" || document.activeElement?.matches("input, select, textarea");
    if (state.selectedMovie?.id !== id || busy || !movie.scraper_source) return;
    state.selectedMovie = movie;
    render();
  } catch (e) { /* removed in the meantime */ }
}

function bindCancel(root) {
  root.querySelectorAll("[data-cancel-task]").forEach((b) => (b.onclick = async () => {
    try { await api(`/api/tasks/${b.dataset.cancelTask}/cancel`, { method: "POST", body: "{}" }); toast("Stopping after the current movie"); } catch (e) { toast(e.message); }
    refreshSummary();
  }));
}

function showMoviesBy(filters) {
  Object.assign(state, { selectedMovie: null, selectedPerformer: null, tab: "movies", search: "", ...NO_FILTERS, tagFilters: [], page: 1, ...filters });
  loadCurrentTab();
}

function bindAutomation() {
  bindCancel(document.getElementById("tabContent"));
  const on = (id, fn) => { const el = document.getElementById(id); if (el) el[el.matches("select, input") ? "onchange" : "onclick"] = async () => { try { await fn(el); } catch (e) { toast(e.message); } }; };
  const each = (sel, fn) => document.querySelectorAll(sel).forEach((el) => {
    el[el.matches("input") ? "onchange" : "onclick"] = async () => { try { await fn(el); } catch (e) { toast(e.message); el.disabled = false; } };
  });
  const post = (url, body = {}) => api(url, { method: "POST", body: JSON.stringify(body) });
  const save = async (body) => { state.settings = await api("/api/settings", { method: "PATCH", body: JSON.stringify(body) }); toast("Saved"); };

  on("autoScrapeChk", (el) => save({ auto_scrape: el.checked }));
  on("scanIntervalSelect", (el) => save({ scan_interval_hours: Number(el.value) }));
  each("[data-cover-source]", () => save({ cover_sources: [...document.querySelectorAll("[data-cover-source]")].filter((c) => c.checked).map((c) => c.dataset.coverSource) }));
  each("[data-move-cover-site]", async (el) => {
    const order = [...state.settings.cover_order];
    const from = order.indexOf(el.dataset.moveCoverSite);
    const to = from + Number(el.dataset.step);
    [order[from], order[to]] = [order[to], order[from]];
    document.querySelectorAll("[data-move-cover-site]").forEach((b) => (b.disabled = true));
    try { await save({ cover_order: order }); } finally { render(); }
  });
  on("improveCoversChk", (el) => save({ improve_covers: el.checked }));
  const proxyForm = document.getElementById("proxyForm");
  if (proxyForm) proxyForm.onsubmit = async (e) => {
    e.preventDefault();
    const values = Object.fromEntries(new FormData(proxyForm));
    try { await save({ proxy: { ...values, enabled: proxyForm.enabled.checked } }); render(); } catch (err) { toast(err.message); }
  };
  on("testProxyBtn", async (el) => {
    const box = document.getElementById("proxyTestResult");
    el.disabled = true;
    box.textContent = "Testing with the saved settings…";
    try {
      const res = await post("/api/proxy/test");
      box.innerHTML = res.items.map((x) => `<div><span class="badge ${x.ok ? "badge-dvd9" : "badge-high"}">${x.ok ? "OK" : "Failed"}</span> <strong>${esc(x.site)}</strong> <span class="muted">${esc(x.detail)}</span></div>`).join("");
    } finally { el.disabled = false; }
  });
  const deleteBackups = async (names, question) => {
    if (!confirm(question)) return;
    const res = await post("/api/backups/delete", { names });
    toast(`Deleted ${res.deleted} backup(s)`);
    loadCurrentTab();
  };
  on("deleteOldBackupsBtn", () => {
    const old = state.backups.slice(1).map((b) => b.name);
    return deleteBackups(old, `Delete ${old.length} old backup(s) and keep only the latest one? This cannot be undone.`);
  });
  each("[data-delete-backup]", (el) => deleteBackups([el.dataset.deleteBackup], "Delete this backup? This cannot be undone."));
  const restored = () => {
    toast("Backup restored");
    refreshSummary();
    loadCurrentTab();
  };
  on("uploadBackupBtn", () => document.getElementById("uploadBackupFile").click());
  on("uploadBackupFile", async (input) => {
    const file = input.files[0];
    input.value = "";
    if (!file || !confirm(`Replace the current library data with "${file.name}"? The current data is backed up first.`)) return;
    await refreshSummary();
    const busy = state.summary.running[0];
    if (busy) throw new Error(`${busy.name} is running. Wait until it ends, or stop it, and try again`);
    const btn = document.getElementById("uploadBackupBtn");
    btn.disabled = true;
    try {
      await uploadFile("/api/backups/upload", file, (part) => { btn.textContent = part < 1 ? `Uploading ${Math.floor(part * 100)}%` : "Restoring…"; });
      restored();
    } finally {
      btn.disabled = false;
      btn.textContent = "Restore from File…";
    }
  });
  const showClean = (values) => {
    Object.assign(state.clean, values);
    if (state.tab === "settings" && state.settingsTab === "maintenance" && !state.selectedMovie && !state.selectedPerformer) render();
  };
  const clean = (dryRun) => post("/api/maintenance/clean", { kinds: state.clean.kinds, keep_for_backups: state.clean.keep, dry_run: dryRun });
  each("[data-clean-kind]", () => showClean({ kinds: [...document.querySelectorAll("[data-clean-kind]")].filter((c) => c.checked).map((c) => c.dataset.cleanKind), results: null }));
  on("cleanKeepChk", (el) => showClean({ keep: el.checked, results: null }));
  on("cleanCheckBtn", async () => {
    showClean({ busy: "check" });
    let results = null;
    try { results = (await clean(true)).items; } finally { showClean({ busy: "", results }); }
  });
  on("cleanDeleteBtn", async (el) => {
    if (!confirm(`${el.textContent}? This cannot be undone.`)) return;
    showClean({ busy: "delete" });
    let results = state.clean.results;
    try {
      const { items } = await clean(false);
      const sum = (key) => items.reduce((n, r) => n + r[key], 0);
      toast(`Deleted ${sum("deleted")} file(s)${sum("failed") ? `. ${sum("failed")} could not be deleted, see Tasks & Logs` : ""}`);
      results = null;
      results = (await clean(true)).items;
    } finally { showClean({ busy: "", results }); }
  });
  on("optimizeDbBtn", async () => {
    showClean({ busy: "optimize" });
    try {
      const res = await post("/api/maintenance/optimize");
      toast(`Database optimized: ${fileSize(res.before)} before, ${fileSize(res.after)} now`);
    } finally { showClean({ busy: "" }); }
  });
  on("backupBtn", async () => { await post("/api/backups"); toast("Backup saved"); loadCurrentTab(); });
  each("[data-restore]", async (el) => {
    if (!confirm("Replace the current library data with this backup? The current data is backed up first.")) return;
    await post("/api/backups/restore", { name: el.dataset.restore });
    restored();
  });
  on("autoScrapeBtn", async () => {
    const res = await post("/api/auto-scrape");
    toast(res.task_id ? "Auto-scrape started" : "Auto-scrape is already waiting to start");
    await refreshSummary();
    loadCurrentTab();
  });
  on("delUnusedPerfBtn", async () => {
    if (!confirm(`Remove ${state.summary.unused_performers} performer(s) that are not in any movie?`)) return;
    const res = await post("/api/performers/delete-unused");
    toast(`Removed ${res.deleted} performer(s)`);
    await refreshSummary();
    loadCurrentTab();
  });
  on("openReviewBtn", () => { state.search = state.selectedMovie.title; document.getElementById("searchInput").value = state.search; state.selectedMovie = null; state.tab = "review"; return loadCurrentTab(); });

  each("[data-review]", async (el) => {
    const { review, action, index } = el.dataset;
    el.disabled = true;
    if (action !== "dismiss") toast("Saving…");
    const movie = await post(`/api/movies/${review}/review`, { action, index: index === undefined ? undefined : Number(index) });
    toast(action === "dismiss" ? "Dismissed" : `Updated "${movie.title}"`);
    await loadCurrentTab();
    refreshSummary();
  });
  const openFromReview = async (id, detailTab = "details") => {
    leavePage();
    state.browse = browseFrom(Number(id));
    Object.assign(state, { selectedMovie: await api(`/api/movies/${id}`), selectedFileIdx: 0, detailTab });
    render();
  };
  each("[data-review-manual]", async (el) => { await openFromReview(el.dataset.reviewManual); openScrapeModal("movie", state.selectedMovie); });
  each("[data-review-cover]", async (el) => { await openFromReview(el.dataset.reviewCover); openCoverSearch(); });
  each("[data-review-edit]", (el) => openFromReview(el.dataset.reviewEdit, "edit"));
  each("[data-candidate-covers]", showCandidateCovers);
  each("[data-review-kind]", (el) => { state.reviewKind = el.dataset.reviewKind; render(); });
  each("[data-dismiss-task]", async (el) => { await api(`/api/tasks/${el.dataset.dismissTask}`, { method: "DELETE" }); return loadCurrentTab(); });
  document.querySelectorAll("img[data-fallback]").forEach((img) => (img.onerror = () => { img.onerror = null; img.src = img.dataset.fallback; }));
  on("onlyIncompleteChk", (el) => { state.onlyIncomplete = el.checked; render(); });
  each("[data-collection]", (el) => { state.collection = el.dataset.collection; return loadCurrentTab(); });
  each("[data-collection-key]", (el) => showMoviesBy({ collectionFilter: el.dataset.collectionKey, collectionLabel: el.dataset.label }));
  each("[data-studio]", (el) => showMoviesBy({ studioFilter: el.dataset.studio }));
  each("[data-wish-series]", async (el) => {
    const s = state.series[Number(el.dataset.wishSeries)];
    if (s.missing.length - s.wanted.length > 20 && !confirm(`Add ${s.missing.length - s.wanted.length} titles to the Wishlist?`)) return;
    el.disabled = true;
    const titles = s.missing.filter((n) => !s.wanted.includes(n)).map((n) => `${s.name} ${s.prefix}${n}`);
    const res = await post("/api/wishlist/bulk", { titles, studio: s.studio });
    toast(`Added ${res.added} title(s) to the Wishlist`);
    refreshSummary();
    loadCurrentTab();
  });
}

function bindTagFilters() {
  document.querySelectorAll("[data-filter-tag]").forEach((b) => (b.onclick = () => {
    showMoviesBy({ tagFilters: [b.dataset.filterTag] });
  }));
}

function bindEvents() {
  bindAutomation();
  // Movies filters, pagination & multi-select
  document.querySelectorAll("[data-fmt]").forEach((b) => (b.onclick = () => { state.format = b.dataset.fmt; state.page = 1; loadCurrentTab(); }));
  const missSel = document.getElementById("missingSelect");
  if (missSel) missSel.onchange = (e) => { state.missing = e.target.value; state.page = 1; loadCurrentTab(); };
  const orgSel = document.getElementById("orgSelect");
  if (orgSel) orgSel.onchange = (e) => { state.organized = e.target.value; state.page = 1; loadCurrentTab(); };
  const extSel = document.getElementById("extSelect");
  if (extSel) extSel.onchange = (e) => { state.ext = e.target.value; state.page = 1; loadCurrentTab(); };
  const sortSel = document.getElementById("sortSelect");
  if (sortSel) sortSel.onchange = (e) => { state.sort = e.target.value; state.sortReverse = false; state.page = 1; if (state.sort !== "priority") savePrefs(); loadCurrentTab(); };
  const perPageSel = document.getElementById("perPageSelect");
  if (perPageSel) perPageSel.onchange = (e) => { state.perPage = Number(e.target.value); state.page = 1; state.perf.page = 1; savePrefs(); loadCurrentTab(); };
  document.querySelectorAll("[data-page]").forEach((b) => (b.onclick = async () => {
    (state.tab === "performers" ? state.perf : state).page = Number(b.dataset.page);
    await loadCurrentTab();
    window.scrollTo({ top: 0 });
  }));
  document.querySelectorAll("[data-perf-filter]").forEach((el) => (el.onchange = () => {
    state.perf[el.dataset.perfFilter] = el.value;
    state.perf.page = 1;
    loadCurrentTab();
  }));
  const toggleSelMode = document.getElementById("toggleSelectModeBtn");
  if (toggleSelMode) toggleSelMode.onclick = () => {
    state.selectMode = !state.selectMode;
    if (!state.selectMode) state.selectedIds.clear();
    render();
  };
  const selAllPage = document.getElementById("selAllPageBtn");
  if (selAllPage) selAllPage.onclick = () => {
    state.movies.forEach((m) => state.selectedIds.add(m.id));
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
  if (bulkIdentify) bulkIdentify.onclick = () => openIdentify([...state.selectedIds]);
  const identifyAll = document.getElementById("identifyAllBtn");
  if (identifyAll) identifyAll.onclick = () => openIdentify();

  const vg = document.getElementById("viewGridBtn");
  if (vg) vg.onclick = () => { state.viewMode = "grid"; savePrefs(); render(); };
  const vt = document.getElementById("viewTableBtn");
  if (vt) vt.onclick = () => { state.viewMode = "table"; savePrefs(); render(); };
  document.querySelectorAll("[data-clear]").forEach((b) => (b.onclick = () => {
    const { clear, value } = b.dataset;
    if (clear === "tag") state.tagFilters = state.tagFilters.filter((t) => t !== value);
    else state[clear] = NO_FILTERS[clear];
    state.page = 1;
    loadCurrentTab();
  }));
  const clearAll = document.getElementById("clearFiltersBtn");
  if (clearAll) clearAll.onclick = () => { const { format } = state; clearFilters(); state.format = format; loadCurrentTab(); };
  const toggleFilters = document.getElementById("toggleFiltersBtn");
  if (toggleFilters) toggleFilters.onclick = () => { state.filtersOpen = !state.filtersOpen; render(); };
  const filterField = (id, chosen, apply, options) => {
    const box = document.getElementById(id);
    if (!box) return;
    const picker = createTagPicker(box, chosen, (names) => { apply(names); state.page = 1; loadCurrentTab(); }, { create: false, ...options });
    if (state.focusFilter === id) picker.input.focus();
  };
  filterField("filterTags", state.tagFilters, (names) => { state.tagFilters = names; state.focusFilter = "filterTags"; }, { placeholder: "Any" });
  state.focusFilter = "";
  filterField("filterPerformer", [state.performerFilter].filter(Boolean), ([name]) => { state.performerFilter = name || ""; }, { url: "/api/performers/names", max: 1, noun: "performer", placeholder: "Any" });
  filterField("filterStudio", [state.studioFilter].filter(Boolean), ([name]) => { state.studioFilter = name || ""; }, { url: "/api/studios", max: 1, noun: "studio", placeholder: "Any" });
  document.querySelectorAll("[data-sort]").forEach((b) => (b.onclick = () => {
    state.sortReverse = state.sort === b.dataset.sort && !state.sortReverse;
    state.sort = b.dataset.sort;
    state.page = 1;
    if (state.sort !== "priority") savePrefs();
    loadCurrentTab();
  }));
  const bulkTags = document.getElementById("bulkTagsBtn");
  if (bulkTags) bulkTags.onclick = openBulkTags;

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
      leavePage();
      state.browse = browseFrom(mid);
      state.selectedPerformer = null;
      state.selectedMovie = await api(`/api/movies/${mid}`);
      state.selectedFileIdx = 0;
      state.detailTab = "details";
      render();
      window.scrollTo({ top: 0 });
    } catch (e) { toast(e.message); }
  }));
  document.querySelectorAll("[data-open-performer]").forEach((el) => (el.onclick = async () => {
    try {
      leavePage();
      state.selectedMovie = null;
      state.selectedPerformer = await api(`/api/performers/${el.dataset.openPerformer}`);
      state.perfDetailTab = "movies";
      render();
      window.scrollTo({ top: 0 });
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
    render();
  }));
  document.querySelectorAll("[data-detail-tab]").forEach((b) => (b.onclick = () => { state.detailTab = b.dataset.detailTab; render(); }));
  const scrapeMovie = () => openScrapeModal("movie", state.selectedMovie);
  const shareBtn = document.getElementById("shareDiscBtn");
  if (shareBtn) shareBtn.onclick = () => openShareModal(state.selectedMovie);
  document.querySelectorAll("[data-unshare]").forEach((b) => (b.onclick = () => unshareMovie(Number(b.dataset.unshare), b.dataset.title)));
  const smBtn = document.getElementById("scrapeMovieBtn");
  if (smBtn) smBtn.onclick = scrapeMovie;
  const esmBtn = document.getElementById("editScrapeBtn");
  if (esmBtn) esmBtn.onclick = scrapeMovie;
  const pageLink = document.getElementById("moviePageLink");
  if (pageLink) {
    const getData = () => {
      if (isLink(pageLink.value)) openScrapeModal("movie", state.selectedMovie, pageLink.value.trim());
      else toast("Paste the address of a movie page on iafd.com");
    };
    document.getElementById("moviePageBtn").onclick = getData;
    pageLink.onkeydown = (e) => { if (e.key === "Enter") { e.preventDefault(); getData(); } };
  }
  const movieToWl = document.getElementById("movieToWishlistBtn");
  if (movieToWl) movieToWl.onclick = async () => {
    const m = state.selectedMovie;
    try {
      state.selectedMovie = await api("/api/wishlist", {
        method: "POST",
        body: JSON.stringify({
          movie_id: m.id,
          target_format: m.status.has_dvd5 ? "DVD9" : "Any DVD",
          priority: m.status.has_dvd5 ? "Low" : "High",
          notes: m.status.has_dvd5 ? "Upgrade DVD5 to DVD9" : "Missing full DVD image",
        }),
      });
      render();
      refreshSummary();
      toast(`Added "${m.title}" to Wishlist`);
    } catch (e) { toast(e.message); }
  };
  const editMovieForm = document.getElementById("editMovieForm");
  const tagPicker = editMovieForm && createTagPicker(document.getElementById("movieTagPicker"), state.selectedMovie.tags, () => { state.editing = true; });
  state.editing = false;
  if (editMovieForm) editMovieForm.oninput = (e) => { if (e.target.id !== "moviePageLink") state.editing = true; };
  const sourceRows = document.getElementById("sourceRows");
  if (sourceRows) {
    sourceRows.onclick = (e) => {
      if (!e.target.closest("[data-remove-source]")) return;
      e.target.closest(".source-row").remove();
      state.editing = true;
    };
    document.getElementById("addSourceBtn").onclick = () => {
      sourceRows.insertAdjacentHTML("beforeend", sourceRowHtml({ label: "", url: "" }));
      sourceRows.lastElementChild.querySelector("input").focus();
    };
  }
  bindMovieNav();
  if (state.selectedMovie) loadMovieNav();
  if (editMovieForm) editMovieForm.onsubmit = async (e) => {
    e.preventDefault();
    const fd = new FormData(editMovieForm);
    const oldBack = state.selectedMovie.back_url || "";
    const sources = editedSources();
    const sourcesChanged = JSON.stringify(sources.map((x) => x.url)) !== JSON.stringify((state.selectedMovie.urls || []).map((x) => x.url));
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
          tags: tagPicker.value(),
          ...(sourcesChanged ? { sources } : {}),
        }),
      });
      const back = String(fd.get("back_url") || "").trim();
      if (back !== oldBack) state.selectedMovie = await setBackCover(state.selectedMovie.id, back);
      toast("Movie saved");
      render();
    } catch (err) { toast(err.message); }
  };

  const zoomBtn = document.getElementById("zoomCoverBtn");
  if (zoomBtn) zoomBtn.onclick = () => openCoverZoom(state.selectedMovie);
  document.querySelectorAll("[data-search-cover]").forEach((b) => (b.onclick = openCoverSearch));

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
    if (!name) return;
    try {
      state.selectedMovie = await api(`/api/movies/${state.selectedMovie.id}/performers`, {
        method: "POST",
        body: JSON.stringify({ name }),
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
  bindTagFilters();
  bindCastTags();
  bindFileInfo();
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
  const mergeFrom = mergeTagsForm && createTagPicker(document.getElementById("mergeTagSource"), [], undefined, { max: 1, create: false, placeholder: "Tag to replace…" });
  const mergeInto = mergeTagsForm && createTagPicker(document.getElementById("mergeTagTarget"), [], undefined, { max: 1, placeholder: "Tag to keep…" });
  const tagListSearch = document.getElementById("tagListSearch");
  if (tagListSearch) tagListSearch.oninput = () => {
    const q = tagListSearch.value.trim().toLowerCase();
    document.querySelectorAll("[data-tag-name]").forEach((el) => el.classList.toggle("hidden", !el.dataset.tagName.includes(q)));
  };
  if (mergeTagsForm) mergeTagsForm.onsubmit = async (e) => {
    e.preventDefault();
    const [source] = mergeFrom.value();
    const [target] = mergeInto.value();
    if (!source || !target) return toast("Choose both tags");
    if (!confirm(`Replace "${source}" with "${target}" in all movies?`)) return;
    try {
      const res = await api("/api/tags/merge", { method: "POST", body: JSON.stringify({ source, target }) });
      toast(`Merged "${source}" → "${target}" across ${res.updated} movie(s)`);
      loadCurrentTab();
    } catch (err) { toast(err.message); }
  };

  const removeWishBtn = document.getElementById("removeWishBtn");
  if (removeWishBtn) removeWishBtn.onclick = async () => {
    const m = state.selectedMovie;
    if (!m.files.length && !confirm(`Remove "${m.title}" from the Wishlist?`)) return;
    try {
      await api(`/api/wishlist/${m.id}`, { method: "DELETE" });
      toast("Removed from Wishlist");
      refreshSummary();
      if (!m.files.length) return goBack();
      state.selectedMovie = await api(`/api/movies/${m.id}`);
      render();
    } catch (e) { toast(e.message); }
  };
  const wishForm = document.getElementById("wishForm");
  if (wishForm) wishForm.onsubmit = async (e) => {
    e.preventDefault();
    try {
      const values = Object.fromEntries(new FormData(wishForm));
      state.selectedMovie = await api("/api/wishlist", { method: "POST", body: JSON.stringify({ movie_id: state.selectedMovie.id, ...values }) });
      toast("Saved");
      render();
    } catch (err) { toast(err.message); }
  };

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
    if (!val) return toast("Paste the API key first");
    await api(`/api/scrapers/${id}`, { method: "PATCH", body: JSON.stringify({ api_key: val }) });
    toast("API key saved");
    loadCurrentTab();
  }));
  const testQueryInp = document.getElementById("scraperTestQueryInput");
  if (testQueryInp) testQueryInp.oninput = (e) => { state.scraperTestQuery = e.target.value; };
  document.querySelectorAll("[data-test-scraper]").forEach((btn) => (btn.onclick = async () => {
    const q = document.getElementById("scraperTestQueryInput").value.trim() || "Heat";
    btn.disabled = true;
    btn.textContent = "Testing…";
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
  document.querySelectorAll("[data-settings-tab]").forEach((b) => (b.onclick = () => { state.settingsTab = b.dataset.settingsTab; render(); }));
  const newType = document.getElementById("newScraperType");
  if (newType) newType.onchange = () => { document.getElementById("newScraperKey").hidden = !NEEDS_KEY.includes(newType.value); };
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
const wlKey = (r) => [r.scraper_source, r.scraper_id, r.title, r.year].join("|");
const isWlSelected = (r) => state.wlSelected.some((x) => wlKey(x) === wlKey(r));

function sortedResults(items) {
  const key = (r) => r.title.replace(/[^\p{L}\p{N}]+/gu, " ").trim(); // "Title #2" next to "Title 2"
  return (items || []).sort((a, b) =>
    key(a).localeCompare(key(b), "en", { numeric: true, sensitivity: "base" }) || (a.year || 0) - (b.year || 0));
}

const resultCardHtml = (r, i, selected) => `
      <button type="button" class="wl-card ${selected ? "selected" : ""}" data-pick-wl="${i}" aria-pressed="${selected}">
        <div class="wl-thumb">${r.poster_url ? `<img src="${esc(r.poster_url)}" alt="" />` : esc((r.title || "?").slice(0, 2).toUpperCase())}</div>
        <div style="min-width:0;flex:1">
          <div class="wl-title">${esc(r.title)}</div>
          <div class="muted small">${r.year || "—"} ${r.studio ? "· " + esc(r.studio) : ""}</div>
          <span class="badge" style="margin-top:4px">${esc(r.scraper_source)}</span>
        </div>
      </button>`;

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
    state.wlResults = sortedResults(data.items);
    if (!state.wlResults.length) {
      box.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px;text-align:center">No scraper matches (verify API keys in Settings → Scrapers, or enter details manually below).</div>`;
      return;
    }
    box.innerHTML = state.wlResults.map((r, i) => resultCardHtml(r, i, isWlSelected(r))).join("");
    box.querySelectorAll("[data-pick-wl]").forEach((b) => (b.onclick = () => {
      const r = state.wlResults[Number(b.dataset.pickWl)];
      state.wlSelected = isWlSelected(r) ? state.wlSelected.filter((x) => wlKey(x) !== wlKey(r)) : [...state.wlSelected, r];
      renderSelectedWl();
    }));
  } catch (e) {
    box.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px;text-align:center">${esc(e.message)}</div>`;
  }
}

function renderSelectedWl() {
  const el = document.getElementById("wlSelectedPreview");
  const list = state.wlSelected;
  el.classList.toggle("hidden", !list.length);
  el.innerHTML = `<strong class="small">${list.length} selected</strong>${list.map((s, i) => `
    <span class="chip">${esc(s.title)} <span class="muted">${s.year || ""}</span><button type="button" data-unpick-wl="${i}" aria-label="Remove ${esc(s.title)}">×</button></span>`).join("")}`;
  el.querySelectorAll("[data-unpick-wl]").forEach((b) => (b.onclick = () => {
    state.wlSelected = list.filter((_, i) => i !== Number(b.dataset.unpickWl));
    renderSelectedWl();
  }));
  document.querySelectorAll("#wlSearchResults [data-pick-wl]").forEach((b) => {
    const on = isWlSelected(state.wlResults[Number(b.dataset.pickWl)]);
    b.classList.toggle("selected", on);
    b.setAttribute("aria-pressed", on);
  });
  const submit = document.querySelector("#wishlistForm [type=submit]");
  if (!submit.disabled) submit.textContent = list.length > 1 ? `Add ${list.length} Movies to Wishlist` : "Save to Wishlist";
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

// ---------- Tags of several movies ----------
function openBulkTags() {
  const ids = [...state.selectedIds];
  document.getElementById("bulkTagsTitle").textContent = `Edit Tags of ${ids.length} Movie${ids.length === 1 ? "" : "s"}`;
  const add = createTagPicker(document.getElementById("bulkTagsAdd"), []);
  const remove = createTagPicker(document.getElementById("bulkTagsRemove"), [], undefined, { create: false });
  const modal = document.getElementById("bulkTagsModal");
  document.getElementById("bulkTagsForm").onsubmit = async (e) => {
    e.preventDefault();
    const body = { ids, add: add.value(), remove: remove.value() };
    if (!body.add.length && !body.remove.length) return toast("Choose the tags to add or remove");
    try {
      const res = await api("/api/movies/bulk-tags", { method: "POST", body: JSON.stringify(body) });
      toast(`Tags changed on ${res.updated} movie(s)`);
      modal.classList.add("hidden");
      state.selectedIds.clear();
      loadCurrentTab();
    } catch (err) { toast(err.message); }
  };
  modal.classList.remove("hidden");
}
document.getElementById("closeBulkTagsModal").onclick = () => document.getElementById("bulkTagsModal").classList.add("hidden");

// ---------- Covers of the suggestions in Review ----------
// IAFD has no covers, so they are looked for by title on the cover sites
async function showCandidateCovers(btn) {
  const row = btn.closest("[data-review-row]");
  const plain = (text) => sanitizeQuery(text).toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();
  const boxes = [...row.querySelectorAll("[data-candidate-cover]")].filter((el) => !el.querySelector("img"));
  btn.disabled = true;
  btn.textContent = "Searching…";
  let found = 0;
  for (const title of new Set(boxes.map((el) => el.dataset.candidateCover))) {
    let cover = null;
    try { cover = ((await api(`/api/images/search?q=${encodeURIComponent(sanitizeQuery(title))}`)).items || []).find((it) => plain(it.title) === plain(title)); } catch (e) { /* counted as not found */ }
    if (cover) found += 1;
    boxes.filter((el) => el.dataset.candidateCover === title).forEach((el) => {
      el.innerHTML = cover ? `<img src="${esc(imgSrc(cover.thumbnail_url || cover.image_url))}" alt="" title="Found by title on ${esc(cover.source)}, it can be of another edition" />` : `<span class="muted">No cover</span>`;
    });
  }
  btn.textContent = found ? "Covers found by title" : "No covers found";
}

// ---------- Global Listeners ----------
// Another page starts without the search and the filters of the previous one
function changeTab(tab) {
  if (state.tab === tab) return;
  Object.assign(state, { tab, search: "", selectMode: false }, state.sort === "priority" ? { sort: "title", sortReverse: false } : {});
  clearFilters();
  state.perf.page = 1;
  state.selectedIds.clear();
  clearTimeout(searchDebounce);
}

document.getElementById("brandHome").onclick = () => { state.selectedMovie = null; state.selectedPerformer = null; changeTab("movies"); loadCurrentTab(); };
document.querySelectorAll(".tab-btn[data-tab]").forEach((b) => (b.onclick = () => {
  state.selectedMovie = null;
  state.selectedPerformer = null;
  state.selectedIds.clear();
  changeTab(b.dataset.tab);
  loadCurrentTab();
}));

document.querySelectorAll(".search-clear").forEach((b) => (b.onclick = () => { onSearch(""); b.parentElement.querySelector("input").focus(); }));

// Escape closes the window on top
document.addEventListener("keydown", (e) => {
  if (e.key !== "Escape" || e.defaultPrevented) return;
  const open = [...document.querySelectorAll(".modal-backdrop:not(.hidden)")].pop();
  if (open) open.querySelector(".modal-head .icon-btn").click();
});

let searchDebounce = null;
function syncSearch() {
  document.querySelectorAll(".search-wrap").forEach((wrap) => {
    const input = wrap.querySelector("#searchInput, #searchInputMobile");
    if (!input) return;
    if (input.value !== state.search) input.value = state.search;
    wrap.querySelector(".search-clear").classList.toggle("hidden", !state.search);
  });
}

function onSearch(val) {
  state.search = val;
  state.page = 1;
  state.perf.page = 1;
  if (state.selectedMovie || state.selectedPerformer) {
    state.tab = state.selectedPerformer ? "performers" : "movies";
    state.selectedMovie = null;
    state.selectedPerformer = null;
  } else if (["tasks", "settings"].includes(state.tab)) state.tab = "movies"; // nothing to search there
  syncSearch();
  clearTimeout(searchDebounce);
  searchDebounce = setTimeout(loadCurrentTab, 200);
}
document.getElementById("searchInput").oninput = (e) => onSearch(e.target.value);
document.getElementById("searchInputMobile").oninput = (e) => onSearch(e.target.value);

document.getElementById("scanBtn").onclick = async () => {
  toast("Scanning selected /media subfolders...");
  try {
    const res = await api("/api/scan", { method: "POST", body: "{}" });
    refreshSummary();
    toast(`Scan done: ${res.folders_scanned} folder(s), +${res.files_added} added, ${res.files_updated} updated, ${res.files_removed} removed${res.errors.length ? `. ${res.errors.join(". ")}` : ""}`);
    loadCurrentTab();
  } catch (e) { toast(e.message); }
};

document.getElementById("addWishlistBtn").onclick = async () => {
  state.wlSelected = [];
  renderSelectedWl();
  document.getElementById("wlSearchInput").value = "";
  document.getElementById("wishlistModal").classList.remove("hidden");
  const scrapers = ((await api("/api/scrapers").catch(() => ({}))).items || []).filter((x) => x.enabled && x.scope !== "performers");
  document.getElementById("wlScraperSelect").innerHTML = `<option value="ALL">All Scrapers</option>` + scrapers.map((x) => `<option value="${x.id}">${esc(x.name)}</option>`).join("");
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
  const form = e.target;
  const modal = document.getElementById("wishlistModal");
  const value = (id) => document.getElementById(id).value;
  const picked = state.wlSelected.length ? [...state.wlSelected]
    : value("wlTitle").trim() ? [{ title: value("wlTitle").trim(), year: Number(value("wlYear")) || null, studio: value("wlStudio").trim() }] : [];
  if (!picked.length) { toast("Pick a movie or enter a title manually"); return; }
  const wish = { target_format: value("wlTarget"), priority: value("wlPriority"), notes: value("wlNotes").trim() };
  const submit = form.querySelector("[type=submit]");
  submit.disabled = true;
  let res;
  try {
    res = await api("/api/wishlist", {
      method: "POST",
      body: JSON.stringify({
        ...wish,
        movies: picked.map((s) => ({ title: s.title, year: s.year, studio: s.studio, scraper_db_id: s.scraper_db_id || null, scraper_id: s.scraper_id || "" })),
      }),
    });
  } catch (err) {
    toast(err.message);
    return;
  } finally { submit.disabled = false; }
  // A task gets the details, so there is nothing to wait for
  modal.classList.add("hidden");
  form.reset();
  const n = res.added.length;
  toast(`Added ${n > 1 ? `${n} movies` : "1 movie"} to Wishlist, details and covers will follow${res.errors.length ? `. Not added: ${res.errors.join("; ")}` : ""}`);
  Object.assign(state, { wlSelected: [], tab: "wishlist", selectedMovie: null, selectedPerformer: null });
  await loadCurrentTab();
  window.scrollTo({ top: 0 });
  await refreshSummary();
  if (!state.summary.running.some((t) => t.id === res.task_id)) loadCurrentTab(); // it was very quick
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
const setBackCover = (id, url) => api(`/api/movies/${id}/cover-from-url`, { method: "POST", body: JSON.stringify({ url, side: "back" }) });

const isLink = (text) => /^(https?:\/\/)?([\w-]+\.)+[a-z]{2,}\/\S+$/i.test(text.trim());

async function openScrapeModal(kind, entity, link = "") {
  if (!state.scrapers.length) {
    try {
      const s = await api("/api/scrapers");
      state.scrapers = s.items || [];
    } catch (e) {}
  }
  state.scrapeCtx = { kind, id: entity.id, year: entity.year, candidates: [], preview: null };
  document.getElementById("scrapeModalTitle").textContent = kind === "movie" ? `Scrape Movie: ${entity.title}` : `Scrape Performer: ${entity.name}`;
  document.getElementById("smQueryInput").value = link || sanitizeQuery(kind === "movie" ? entity.title : entity.name);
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
    const data = await api(`${endpoint}?q=${encodeURIComponent(q)}&scraper=${encodeURIComponent(scraper)}${ctx.kind === "movie" && ctx.year ? `&year=${ctx.year}` : ""}`);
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
    if (ctx.kind === "movie" && isLink(q)) previewScrapeCandidate(0);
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
          grid.innerHTML = items.slice(0, 20).map((it, i) => coverCardHtml(it, `data-sm-cover-pick="${i}"`, "flex:0 0 180px;width:180px")).join("");
          bindCoverCards(grid);
          grid.querySelectorAll("[data-sm-cover-pick]").forEach((btn) => (btn.onclick = () => {
            const picked = items[Number(btn.dataset.smCoverPick)];
            ctx.preview.poster_url = picked.image_url;
            ctx.pickedInlineCover = true;
            const imgEl = document.getElementById("smChosenCoverImg");
            const noEl = document.getElementById("smNoCoverTxt");
            if (imgEl) { imgEl.src = imgSrc(picked.image_url); imgEl.style.display = "block"; }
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

// ---------- Covers to choose from ----------
function coverCardHtml(it, attrs, style = "") {
  return `
    <button type="button" class="movie-card cover-card" ${attrs} title="${esc(it.title)}" style="${style}">
      <div class="cover-full"><img src="${esc(imgSrc(it.image_url))}" data-fallback="${esc(imgSrc(it.thumbnail_url))}" alt="" loading="lazy" /></div>
      <div class="card-body">
        <div class="card-title">${esc(it.title || "Untitled")}</div>
        <div class="muted small">${esc(it.source)}</div>
        <div class="small mono" data-cover-size>…</div>
      </div>
    </button>`;
}

// Shows the size of the image that was really received: some sites list a large scan that they do not have
function bindCoverCards(root) {
  root.querySelectorAll(".cover-card").forEach((card) => {
    const img = card.querySelector("img");
    const size = card.querySelector("[data-cover-size]");
    const show = () => { size.textContent = `${img.naturalWidth} × ${img.naturalHeight}`; };
    img.onload = show;
    img.onerror = () => {
      if (img.dataset.fallback && !img.dataset.failed) {
        img.dataset.failed = "1";
        img.src = img.dataset.fallback;
      } else size.textContent = "Not available";
    };
    if (img.complete && img.naturalWidth) show();
  });
}

// ---------- Online Cover Search Modal (No API Key) ----------
function openCoverSearch() {
  document.getElementById("ddgQueryInput").value = sanitizeQuery(state.selectedMovie.title);
  document.getElementById("ddgModal").classList.remove("hidden");
  runDdgSearch();
}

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
    if (data.errors?.length) toast(data.errors.join(". "));
    if (!items.length) {
      grid.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px">No images found for "${esc(q)}".</div>`;
      return;
    }
    grid.innerHTML = items.map((it, i) => coverCardHtml(it, `data-ddg-pick="${i}"`)).join("");
    bindCoverCards(grid);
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
async function openMergePerformerModal() {
  const src = state.selectedPerformer;
  if (!src) return;
  document.getElementById("mergePerfTitle").textContent = `Merge "${src.name}" into…`;
  document.getElementById("mergePerfSearch").value = "";
  document.getElementById("mergePerfModal").classList.remove("hidden");
  renderMergePerfList();
}

async function renderMergePerfList() {
  const q = document.getElementById("mergePerfSearch").value.trim();
  const list = document.getElementById("mergePerfList");
  const data = await api(`/api/performers?${new URLSearchParams({ search: q, per_page: 40 })}`);
  if (q !== document.getElementById("mergePerfSearch").value.trim()) return; // typed on in the meantime
  const matches = data.items.filter((p) => p.id !== state.selectedPerformer.id);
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

// The version is set in app/__init__.py
api("/api/health").then(({ version }) => {
  const el = document.getElementById("appVersion");
  el.textContent = `v${version}`;
  el.classList.remove("hidden");
}).catch(() => {});

// Initial load
refreshSummary().then(openAddress);
