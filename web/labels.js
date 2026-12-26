/* Studios and Tags, like in Stash: a page with all of them, and one page for each. */

const LABELS = {
  studio: { tab: "studios", one: "studio", many: "studios", title: "Studios" },
  tag: { tab: "tags", one: "tag", many: "tags", title: "Tags" },
};
const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

function labelImageHtml(l) {
  if (l.image_url) return `<div class="label-image logo"><img src="${esc(l.image_url)}" alt="" loading="lazy" /></div>`;
  if (l.covers.length) return `<div class="label-image">${l.covers.map((c) => `<img src="${esc(c)}" alt="" loading="lazy" />`).join("")}</div>`;
  return `<div class="label-image"><span class="muted">${esc(l.name.slice(0, 2).toUpperCase())}</span></div>`;
}

// ---------- All studios, or all tags ----------
function renderLabelsView(kind) {
  const { many } = LABELS[kind];
  if (!state.labels.length && state.search) return nothingFound(many);
  if (!state.labels.length) return `<div class="empty"><h3>No ${many} yet</h3><p>They appear once movies have metadata.</p></div>`;
  const items = state.labelSort === "name" ? [...state.labels].sort((a, b) => a.name.localeCompare(b.name, "en", { numeric: true })) : state.labels;
  return `
    <div class="stack gap-md">
      <div class="toolbar">
        <span class="small muted">${plural(items.length, LABELS[kind].one)}</span>
        <select id="labelSortSelect" class="select" aria-label="Sort">
          <option value="movies" ${state.labelSort === "movies" ? "selected" : ""}>Sort: Most Movies</option>
          <option value="name" ${state.labelSort === "name" ? "selected" : ""}>Sort: Name A–Z</option>
        </select>
      </div>
      <div class="label-grid">
        ${items.map((l) => `
          <button type="button" class="movie-card" data-open-${kind}="${esc(l.name)}">
            ${labelImageHtml(l)}
            <div class="card-body">
              <div class="card-title" title="${esc(l.name)}">${esc(l.name)}</div>
              <div class="muted small">${plural(l.count, "movie")}${l.wishlist ? ` · ${l.wishlist} in Wishlist` : ""}</div>
            </div>
          </button>`).join("")}
      </div>
    </div>`;
}

// ---------- One studio or tag ----------
async function openLabel(kind, name, saved = {}) {
  const data = await api(`/api/labels/${kind}?name=${encodeURIComponent(name)}`);
  const series = kind === "studio" ? ((await api("/api/series")).items || []) : [];
  Object.assign(state, { selectedMovie: null, selectedPerformer: null, tab: LABELS[kind].tab, series });
  state.entity = {
    kind, data, tab: saved.labelTab || (data.count || !data.wishlist ? "movies" : "wishlist"), page: saved.labelPage || 1,
    series: series.filter((s) => s.studios.includes(data.name)), items: [], total: 0, ids: [], pages: 1,
  };
  await loadLabel();
}

async function loadLabel() {
  const e = state.entity;
  const { kind, tab, data } = e;
  if (["movies", "wishlist", "performers"].includes(tab)) {
    const qs = new URLSearchParams({ [kind]: data.name, page: e.page, per_page: state.perPage, sort: tab === "performers" ? "movies" : "title" });
    if (tab === "wishlist") qs.set("wishlist", "1");
    const res = await api(`/api/${tab === "performers" ? "performers" : "movies"}?${qs}`);
    if (state.entity !== e || e.tab !== tab) return; // another tab was opened in the meantime
    Object.assign(e, { items: res.items, total: res.total, ids: res.ids || [], pages: Math.max(1, Math.ceil(res.total / state.perPage)) });
    if (e.page > e.pages) { e.page = e.pages; return loadLabel(); }
  }
  if (tab === "series") {
    state.series = (await api("/api/series")).items || [];
    e.series = state.series.filter((s) => s.studios.includes(data.name));
    if (state.entity !== e || e.tab !== tab) return;
  }
  render();
}

function renderLabelView() {
  const e = state.entity;
  const { kind, data: l, tab } = e;
  const tabs = [["movies", `Movies (${l.count})`], ["wishlist", `Wishlist (${l.wishlist})`], ...(kind === "studio" ? [["series", `Series (${e.series.length})`]] : []), ["performers", "Performers"], ["edit", "Edit"]];
  const pager = `<div class="row wrap justify-between gap-sm small muted"><span>${plural(e.total, tab === "performers" ? "performer" : "movie")}</span>${pagerHtml(e.page, e.pages)}</div>`;
  const nothing = (text) => `<div class="empty"><h3>${text}</h3></div>`;
  const content = {
    movies: () => (e.total ? `${pager}<div class="poster-grid label-movies">${e.items.map((m) => movieCardHtml(m)).join("")}</div>` : nothing("No movies in your library")),
    wishlist: () => (e.total ? `${pager}<div class="poster-grid label-movies">${e.items.map((m) => movieCardHtml(m, { wishlist: true })).join("")}</div>` : nothing("Nothing in your Wishlist")),
    performers: () => (e.total ? `${pager}<div class="poster-grid label-movies">${e.items.map(performerCardHtml).join("")}</div>` : nothing("No performers")),
    series: () => (e.series.length ? e.series.map((s) => seriesHtml(s)).join("") : nothing("No numbered series")),
    edit: () => renderLabelEdit(l, kind),
  };
  return `
    <div class="stack gap-md">
      <div class="row wrap justify-between gap-sm divider-bottom">
        <div class="row gap-sm">
          <button id="backLabelBtn" class="btn btn-secondary">← Back</button>
          <div>
            <h1 style="margin:0;font-size:20px">${esc(l.name)}</h1>
            <div class="muted small">${plural(l.count, "movie")}${l.wishlist ? ` · ${l.wishlist} in Wishlist` : ""}</div>
          </div>
        </div>
        <div class="row gap-sm">
          ${kind === "tag" ? `<button id="deleteTagBtn" class="btn btn-danger">Delete</button>` : ""}
          <button id="filterLabelBtn" class="btn btn-secondary" title="With all filters, sorting and selection">Open in Movies</button>
        </div>
      </div>
      <div class="performer-layout">
        <aside class="panel" style="padding:0;overflow:hidden">
          ${labelImageHtml(l)}
          <div class="stack gap-xs" style="padding:14px">
            ${l.aliases.length ? `<div class="kv"><span class="kv-label">Also known as</span><span style="text-align:right">${esc(l.aliases.join(", "))}</span></div>` : ""}
            ${l.url ? `<div class="kv"><span class="kv-label">Website</span><a href="${esc(l.url)}" target="_blank" rel="noopener noreferrer">${esc(l.url.replace(/^https?:\/\/(www\.)?/, "").replace(/\/$/, ""))} ↗</a></div>` : ""}
            ${l.details ? `<p class="small" style="margin:0;white-space:pre-line">${esc(l.details)}</p>` : ""}
            ${l.aliases.length || l.url || l.details ? "" : `<span class="muted small">No details yet. Add them in Edit.</span>`}
          </div>
        </aside>
        <div class="stack gap-md" style="min-width:0">
          <div class="subtabs" style="padding:0">${tabs.map(([k, label]) => `<button data-label-tab="${k}" class="tab-btn ${tab === k ? "active" : ""}">${label}</button>`).join("")}</div>
          ${content[tab]()}
        </div>
      </div>
    </div>`;
}

function renderLabelEdit(l, kind) {
  const { one } = LABELS[kind];
  return `
    <form id="labelForm" class="panel stack gap-md">
      <div class="grid-2 gap-sm">
        <label class="field"><span>Name</span><input name="name" class="input" required value="${esc(l.name)}" /></label>
        <label class="field"><span>Also known as (separated by commas)</span><input name="aliases" class="input" value="${esc(l.aliases.join(", "))}" /></label>
        <label class="field"><span>Website</span><input name="url" class="input mono" placeholder="https://..." value="${esc(l.url)}" /></label>
        <label class="field"><span>${kind === "studio" ? "Logo" : "Image"} URL</span><input name="image_url" class="input mono" placeholder="https://..." value="${esc(l.image_url)}" /></label>
      </div>
      <label class="field"><span>Description</span><textarea name="details" rows="3" class="textarea">${esc(l.details)}</textarea></label>
      <p class="muted small" style="margin:0">A new name is written on all its movies. When a site returns one of the other names, this ${one} is used.</p>
      <div><button type="submit" class="btn btn-primary">Save Changes</button></div>
    </form>
    <form id="mergeLabelForm" class="panel stack gap-sm">
      <div>
        <strong>Merge into another ${one}</strong>
        <p class="muted small" style="margin:2px 0 0">All its movies move there, and “${esc(l.name)}” becomes another name of it.</p>
      </div>
      <div class="row wrap gap-sm"><div id="mergeLabelTarget" class="flex-1" style="min-width:200px"></div><button type="submit" class="btn btn-secondary">Merge</button></div>
    </form>`;
}

function bindLabels() {
  for (const kind of Object.keys(LABELS)) {
    document.querySelectorAll(`[data-open-${kind}]`).forEach((b) => (b.onclick = async () => {
      leavePage();
      try {
        await openLabel(kind, b.getAttribute(`data-open-${kind}`));
        window.scrollTo({ top: 0 });
      } catch (err) { toast(err.message); }
    }));
  }
  const sort = document.getElementById("labelSortSelect");
  if (sort) sort.onchange = () => { state.labelSort = sort.value; savePrefs(); render(); };
  const e = state.entity;
  if (!e || !document.getElementById("backLabelBtn")) return;
  const { kind, data } = e;
  const { one, tab } = LABELS[kind];
  const send = (url, method, body) => api(url, { method, body: JSON.stringify(body) });
  // The names in the filters and fields are read again after a change
  const changed = async (name, text) => {
    Object.keys(pickerNames).forEach((k) => delete pickerNames[k]);
    toast(text);
    await openLabel(kind, name, { labelTab: "edit" });
    history.replaceState(history.state, "", pageAddress());
  };
  document.getElementById("backLabelBtn").onclick = goBack;
  document.getElementById("filterLabelBtn").onclick = () => { leavePage(); showMoviesBy(kind === "studio" ? { studioFilter: data.name } : { tagFilters: [data.name] }); };
  document.querySelectorAll("[data-label-tab]").forEach((b) => (b.onclick = () => {
    Object.assign(e, { tab: b.dataset.labelTab, page: 1, items: [], total: 0 });
    loadLabel().catch((err) => toast(err.message));
  }));
  const del = document.getElementById("deleteTagBtn");
  if (del) del.onclick = async () => {
    if (!confirm(`Delete the tag "${data.name}" from ${plural(data.count + data.wishlist, "movie")}, and from their casts? The movies stay.`)) return;
    try {
      const res = await send("/api/tags/delete", "POST", { name: data.name });
      Object.keys(pickerNames).forEach((k) => delete pickerNames[k]);
      toast(`Tag removed from ${plural(res.updated, "movie")}`);
      Object.assign(state, { entity: null, tab });
      loadCurrentTab();
    } catch (err) { toast(err.message); }
  };
  const form = document.getElementById("labelForm");
  if (!form) return;
  form.onsubmit = async (ev) => {
    ev.preventDefault();
    const v = Object.fromEntries(new FormData(form));
    try {
      const saved = await send(`/api/labels/${kind}`, "PATCH", { ...v, current: data.name, aliases: v.aliases.split(",").map((a) => a.trim()).filter(Boolean) });
      await changed(saved.name, "Saved");
    } catch (err) { toast(err.message); }
  };
  const target = createTagPicker(document.getElementById("mergeLabelTarget"), [], undefined, { url: `/api/${LABELS[kind].many}`, max: 1, create: false, noun: one, placeholder: `Choose a ${one}…` });
  document.getElementById("mergeLabelForm").onsubmit = async (ev) => {
    ev.preventDefault();
    const [into] = target.value();
    if (!into) return toast(`Choose the ${one} to keep`);
    if (!confirm(`Move ${plural(data.count + data.wishlist, "movie")} from "${data.name}" to "${into}"?`)) return;
    try {
      const merged = await send(`/api/labels/${kind}/merge`, "POST", { source: data.name, target: into });
      await changed(merged.name, `Merged into "${merged.name}"`);
    } catch (err) { toast(err.message); }
  };
}
