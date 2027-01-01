/* Search for a wanted movie in Jackett and NZBHydra, and follow what was sent to qBittorrent or SABnzbd. */

const DOWNLOAD_SERVICES = [
  ["jackett", "Jackett", "Searches torrents, in all the indexers set up in Jackett.", "http://192.168.0.10:9117"],
  ["nzbhydra", "NZBHydra", "Searches NZB files, in all the indexers set up in NZBHydra.", "http://192.168.0.10:5076"],
  ["qbittorrent", "qBittorrent", "Downloads the torrents.", "http://192.168.0.10:8080"],
  ["sabnzbd", "SABnzbd", "Downloads the NZB files.", "http://192.168.0.10:8085"],
];
const RELEASE_SOURCES = { jackett: ["Jackett", "torrent"], nzbhydra: ["NZBHydra", "nzb"] };
const releases = { movie: null, run: 0, items: [], sources: {}, show: "all", sort: "rank", reverse: false, sending: new Set() };
const relEl = (id) => document.getElementById(id);

// ---------- Settings ----------
function downloadSettingsHtml() {
  const saved = state.settings?.downloads || {};
  const secret = (name, label, has) => `<label class="field"><span>${label}</span><input name="${name}" type="password" class="input mono" autocomplete="new-password" placeholder="${has ? "Saved. Type to replace" : ""}" /></label>`;
  return `
    <p class="muted small" style="margin:0">Used by <strong>Search Downloads</strong> on the movies in your Wishlist. Leave the address empty for a service you do not use.</p>
    ${DOWNLOAD_SERVICES.map(([key, name, about, example]) => {
      const s = saved[key] || {};
      const byKey = Boolean(s.has_api_key);
      return `
      <form class="panel stack gap-md" data-download-service="${key}">
        <div>
          <h2 style="margin:0;font-size:16px">${name}</h2>
          <p class="muted small" style="margin:2px 0 0">${about}</p>
        </div>
        <div class="grid-2 gap-sm">
          <label class="field"><span>Address</span><input name="url" class="input mono" autocomplete="off" placeholder="${example}" value="${esc(s.url)}" /></label>
          ${key === "qbittorrent" ? `
            <label class="field"><span>Log in with</span><select name="login" class="select" style="width:100%">
              <option value="user" ${byKey ? "" : "selected"}>User name and password</option>
              <option value="key" ${byKey ? "selected" : ""}>API key (qBittorrent 5.2 or later)</option></select></label>
            <label class="field" data-login="user" ${byKey ? "hidden" : ""}><span>User name</span><input name="username" class="input" autocomplete="off" value="${esc(s.username)}" /></label>
            <div data-login="user" ${byKey ? "hidden" : ""}>${secret("password", "Password", s.has_password)}</div>
            <div data-login="key" ${byKey ? "" : "hidden"}>${secret("api_key", "API key", s.has_api_key)}</div>` : secret("api_key", "API key", s.has_api_key)}
          ${RELEASE_SOURCES[key] ? "" : `<label class="field"><span>Category (optional)</span><input name="category" class="input" autocomplete="off" placeholder="stash-movies" value="${esc(s.category)}" /></label>`}
        </div>
        <div class="row wrap gap-sm">
          <button type="submit" class="btn btn-primary">Save &amp; Test</button>
          <span class="small" data-test-result role="status"></span>
        </div>
      </form>`;
    }).join("")}`;
}

function bindDownloadSettings() {
  document.querySelectorAll("[data-download-service]").forEach((form) => {
    const key = form.dataset.downloadService;
    const login = form.elements.login;
    if (login) login.onchange = () => form.querySelectorAll("[data-login]").forEach((el) => (el.hidden = el.dataset.login !== login.value));
    form.onsubmit = async (e) => {
      e.preventDefault();
      const button = form.querySelector("[type=submit]");
      const result = form.querySelector("[data-test-result]");
      const show = (ok, text) => { result.innerHTML = `<span class="badge ${ok ? "badge-dvd9" : "badge-high"}">${ok ? "OK" : "Failed"}</span> ${esc(text)}`; };
      button.disabled = true;
      result.textContent = "Saving…";
      try {
        // Only this form is updated, because something may be typed in the others
        state.settings = await api("/api/settings", { method: "PATCH", body: JSON.stringify({ downloads: { [key]: Object.fromEntries(new FormData(form)) } }) });
        const saved = state.settings.downloads[key];
        form.elements.url.value = saved.url;
        ["api_key", "password"].forEach((f) => {
          if (!form.elements[f]) return;
          form.elements[f].value = "";
          form.elements[f].placeholder = saved[`has_${f}`] ? "Saved. Type to replace" : "";
        });
        if (!saved.url) { result.textContent = "Saved. Not used"; return; }
        result.textContent = "Testing…";
        const res = await api(`/api/downloads/test/${key}`, { method: "POST" });
        show(res.ok, res.detail);
      } catch (err) { show(false, err.message); } finally { button.disabled = false; }
    };
  });
}

// ---------- Downloads of a movie ----------
const DOWNLOAD_STATES = { downloading: ["badge-mp4", "Downloading"], completed: ["badge-dvd9", "Completed"], failed: ["badge-high", "Failed"], removed: ["", "Removed"] };
const clientName = (d) => (d.protocol === "torrent" ? "qBittorrent" : "SABnzbd");
let downloadsTimer = null;

function downloadBadge(d) {
  if (!d || d.status === "removed") return "";
  const [css, label] = DOWNLOAD_STATES[d.status];
  return `<span class="badge ${css}" title="${esc(d.title)}">${d.status === "downloading" ? `↓ ${d.progress}%` : label}</span>`;
}

async function showMovieDownloads() {
  clearTimeout(downloadsTimer);
  const box = relEl("movieDownloads");
  const movie = state.selectedMovie;
  if (!box || !movie) return;
  let data;
  try { data = await api(`/api/downloads?movie=${movie.id}`); } catch (e) { return; }
  const { items, problems } = data;
  if (state.selectedMovie?.id !== movie.id || relEl("movieDownloads") !== box) return; // another page was opened
  const active = items.some((d) => d.status === "downloading");
  const shown = items.length && (movie.wanted || active);
  box.classList.toggle("hidden", !shown);
  if (!shown) return;
  box.innerHTML = `
    <div class="muted small" style="font-weight:700;text-transform:uppercase">Downloads</div>
    ${active ? problems.map((p) => `<div class="small" style="color:var(--danger-fg)">${esc(p)}</div>`).join("") : ""}
    ${items.map((d) => `
      <div class="list-item">
        <div class="stack gap-xs" style="min-width:0;flex:1">
          <span class="release-name">${esc(d.title)}</span>
          <div class="row wrap gap-sm small">
            <span class="badge ${DOWNLOAD_STATES[d.status][0]}">${DOWNLOAD_STATES[d.status][1]}</span>
            ${d.status === "downloading" ? `<div class="progress" role="progressbar" aria-valuenow="${d.progress}" aria-valuemin="0" aria-valuemax="100"><div style="width:${d.progress}%"></div></div><span class="mono">${d.progress}%</span>` : ""}
            <span class="muted">${[d.detail, clientName(d), d.indexer, d.size_bytes ? fileSize(d.size_bytes) : ""].filter(Boolean).map(esc).join(" · ")}</span>
          </div>
        </div>
        <button type="button" class="icon-btn" data-forget-download="${d.id}" title="Remove from this list. ${clientName(d)} is not changed" aria-label="Remove from this list">×</button>
      </div>`).join("")}`;
  box.querySelectorAll("[data-forget-download]").forEach((b) => (b.onclick = async () => {
    try { await api(`/api/downloads/${b.dataset.forgetDownload}`, { method: "DELETE" }); } catch (e) { toast(e.message); }
    showMovieDownloads();
  }));
  if (active) downloadsTimer = setTimeout(showMovieDownloads, 5000);
}

// ---------- Search ----------
function openReleases(movie) {
  const sources = Object.keys(RELEASE_SOURCES).filter((s) => state.settings?.downloads?.[s]?.url);
  Object.assign(releases, { movie, items: [], sources: {}, show: "all", sort: "rank", reverse: false });
  releases.sending.clear();
  relEl("releasesFor").textContent = `${movie.title}${movie.year ? ` (${movie.year})` : ""} · wanted: ${movie.wanted || "Any DVD"}`;
  relEl("releasesQuery").value = sanitizeQuery(movie.title);
  relEl("releasesModal").classList.remove("hidden");
  relEl("releasesQuery").focus();
  if (sources.length) return searchReleases();
  renderReleases();
}

function closeReleases() {
  releases.run += 1; // answers that arrive later are ignored
  relEl("releasesModal").classList.add("hidden");
}

async function searchReleases() {
  const run = (releases.run += 1);
  const { movie } = releases;
  const query = relEl("releasesQuery").value.trim();
  if (!query) return;
  const sources = Object.keys(RELEASE_SOURCES).filter((s) => state.settings?.downloads?.[s]?.url);
  Object.assign(releases, { items: [], sources: Object.fromEntries(sources.map((s) => [s, { busy: true }])) });
  renderReleases();
  // Each source shows its results as soon as it answers
  await Promise.all(sources.map(async (source) => {
    const params = new URLSearchParams({ movie: movie.id, source, q: query, all: relEl("releasesAll").checked ? "1" : "" });
    let found = [], error = "";
    try { found = (await api(`/api/releases?${params}`)).items; } catch (e) { error = e.message; }
    if (run !== releases.run) return;
    releases.items.push(...found);
    releases.sources[source] = { count: found.length, error };
    renderReleases();
  }));
}

const releaseAge = (r) => (r.published ? Math.max(0, (Date.now() - new Date(r.published)) / 86400000) : Infinity);
const ageText = (days) => (days === Infinity ? "—" : days < 1 ? "today" : days < 60 ? `${Math.floor(days)} d` : days < 730 ? `${Math.floor(days / 30.4)} mo` : `${Math.floor(days / 365)} y`);
const RELEASE_SORTS = {
  rank: (a, b) => b.rank - a.rank || (b.seeders ?? 1) - (a.seeders ?? 1) || b.size_bytes - a.size_bytes,
  title: (a, b) => a.title.localeCompare(b.title),
  indexer: (a, b) => a.indexer.localeCompare(b.indexer),
  age: (a, b) => releaseAge(a) - releaseAge(b) || 0,
  size: (a, b) => b.size_bytes - a.size_bytes,
  seeders: (a, b) => (b.seeders ?? -1) - (a.seeders ?? -1),
};
const RELEASE_FILTERS = { all: ["All", () => true], good: ["Suitable", (r) => r.suitable], torrent: ["Torrent", (r) => r.protocol === "torrent"], nzb: ["NZB", (r) => r.protocol === "nzb"] };

function renderReleases() {
  const { items, sources, show, sort, reverse, sending } = releases;
  const names = Object.keys(sources);
  relEl("releasesStatus").innerHTML = names.map((s) => {
    const { busy, error, count } = sources[s];
    return `<span>${RELEASE_SOURCES[s][0]}: ${busy ? `<span class="muted">searching…</span>` : error ? `<span style="color:var(--danger-fg)">${esc(error)}</span>` : `${count} result${count === 1 ? "" : "s"}`}</span>`;
  }).join("");
  relEl("releasesFilters").innerHTML = items.length ? Object.entries(RELEASE_FILTERS).map(([k, [label, test]]) =>
    `<button type="button" class="btn-pill ${show === k ? "active" : ""}" aria-pressed="${show === k}" data-show-releases="${k}">${label} (${items.filter(test).length})</button>`).join("") : "";
  const list = items.filter(RELEASE_FILTERS[show][1]).sort(RELEASE_SORTS[sort]);
  if (reverse) list.reverse();
  const box = relEl("releasesList");
  const note = (html) => { box.innerHTML = `<div class="muted small" style="padding:24px;text-align:center">${html}</div>`; };
  if (!names.length) note(`Set up Jackett or NZBHydra first, in <a href="#/settings/downloads" data-close-releases style="color:#60a5fa">Settings → Downloads</a>.`);
  else if (!items.length) note(names.some((s) => sources[s].busy) ? "Searching all indexers. This can take a minute…" : names.every((s) => sources[s].error) ? "The search failed." : "Nothing found. Try fewer words or another spelling, or search all categories.");
  else if (!list.length) note("No results with this filter.");
  else {
    const th = (key, label) => `<th aria-sort="${sort === key ? (reverse ? "descending" : "ascending") : "none"}"><button type="button" class="release-sort" data-sort-releases="${key}">${label}${sort === key ? (reverse ? " ↑" : " ↓") : ""}</button></th>`;
    box.innerHTML = `
      <table class="releases">
        <thead><tr>${th("rank", "Match")}${th("title", "Release")}${th("indexer", "Indexer")}${th("age", "Age")}${th("size", "Size")}${th("seeders", "Seeds")}<th></th></tr></thead>
        <tbody>${list.map((r) => {
          const state_ = sending.has(r.id) ? "Sending…" : r.grabbed === "downloading" ? "Downloading" : r.grabbed === "completed" ? "Download Again" : r.grabbed ? "Try Again" : "Download";
          return `
          <tr class="${r.suitable ? "" : "unsuitable"}">
            <td><span class="badge">${r.protocol === "nzb" ? "NZB" : "Torrent"}</span></td>
            <td class="release-cell">
              <div class="release-name">${r.page ? `<a href="${esc(r.page)}" target="_blank" rel="noopener noreferrer">${esc(r.title)}</a>` : esc(r.title)}</div>
              <div class="row wrap gap-xs">
                ${r.format ? `<span class="${badgeClass(r.format)}">${esc(r.format)}</span>` : ""}
                ${r.info ? `<span class="badge" title="Larger than one DVD, so probably with a second disc">${esc(r.info)}</span>` : ""}
                ${r.notes.map((n) => `<span class="badge badge-high">${esc(n)}</span>`).join("")}
                ${r.grabbed === "failed" ? `<span class="badge badge-high">Failed before</span>` : ""}
              </div>
            </td>
            <td class="small">${esc(r.indexer)}</td>
            <td class="small nowrap" title="${r.published ? esc(new Date(r.published).toLocaleDateString("en-GB")) : ""}">${ageText(releaseAge(r))}</td>
            <td class="mono small nowrap">${r.size_bytes ? fileSize(r.size_bytes) : "—"}</td>
            <td class="mono small nowrap" title="Seeders / peers">${r.seeders === null ? "—" : `${r.seeders} / ${r.peers ?? "?"}`}</td>
            <td class="right"><button type="button" class="btn ${r.suitable && !r.grabbed ? "btn-primary" : "btn-secondary"}" data-grab="${r.id}" ${sending.has(r.id) || r.grabbed === "downloading" ? "disabled" : ""}>${state_}</button></td>
          </tr>`;
        }).join("")}</tbody>
      </table>`;
  }
  const each = (selector, fn) => relEl("releasesModal").querySelectorAll(selector).forEach((el) => (el.onclick = () => fn(el)));
  each("[data-show-releases]", (el) => { releases.show = el.dataset.showReleases; renderReleases(); });
  each("[data-sort-releases]", (el) => {
    const key = el.dataset.sortReleases;
    Object.assign(releases, { reverse: releases.sort === key && !releases.reverse, sort: key });
    renderReleases();
  });
  each("[data-close-releases]", closeReleases);
  each("[data-grab]", (el) => grabRelease(items.find((r) => r.id === el.dataset.grab)));
}

async function grabRelease(release) {
  const { movie } = releases;
  releases.sending.add(release.id);
  renderReleases();
  try {
    const sent = await api("/api/downloads", { method: "POST", body: JSON.stringify({ movie_id: movie.id, release_id: release.id }) });
    release.grabbed = sent.status;
    toast(`Sent to ${clientName(release)}`);
  } catch (e) { toast(e.message); }
  releases.sending.delete(release.id);
  if (releases.movie === movie) renderReleases();
  showMovieDownloads();
}

function bindDownloads() {
  const button = relEl("searchReleasesBtn");
  if (button) button.onclick = async () => {
    const movie = state.selectedMovie;
    try { state.settings = await api("/api/settings"); } catch (e) { return toast(e.message); }
    openReleases(movie);
  };
  bindDownloadSettings();
  showMovieDownloads();
}

relEl("closeReleases").onclick = closeReleases;
relEl("releasesForm").onsubmit = (e) => { e.preventDefault(); searchReleases(); };
document.addEventListener("keydown", (e) => { if (e.key === "Escape" && !relEl("releasesModal").classList.contains("hidden")) closeReleases(); });
