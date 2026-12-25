/* "This disc has more movies…": one file that belongs to several movie pages. */

const share = { movie: null, results: [], picked: [] };
const shareEl = (id) => document.getElementById(id);
const isShared = (r) => share.picked.some((x) => wlKey(x) === wlKey(r));

function openShareModal(movie) {
  const parts = movie.title.split(/\s+(?:&|\+|\/)\s+/i).filter((p) => p.trim().length > 2);
  Object.assign(share, { movie, results: [], picked: [] });
  shareEl("shareResults").innerHTML = "";
  // A page with data is one of the movies, and one without is only the name of the file
  shareEl("shareKeep").checked = Boolean(movie.scraper_source);
  shareEl("shareKeepTitle").textContent = movie.title;
  shareEl("shareCover").checked = false;
  shareEl("shareCoverRow").classList.toggle("hidden", !movie.poster_url);
  shareEl("shareParts").innerHTML = parts.length > 1 ? `<span class="muted small">Search</span>${parts.map((p) => `<button type="button" class="chip" data-share-part="${esc(p)}">${esc(p)}</button>`).join("")}` : "";
  shareEl("shareParts").querySelectorAll("button").forEach((b) => (b.onclick = () => searchShared(b.dataset.sharePart)));
  renderShared();
  shareEl("shareModal").classList.remove("hidden");
  searchShared(parts[0] || movie.title);
}

async function searchShared(query) {
  const box = shareEl("shareResults");
  const note = (text) => { box.innerHTML = `<div class="muted small" style="grid-column:1/-1;padding:12px;text-align:center">${esc(text)}</div>`; };
  shareEl("shareQuery").value = query;
  if (!query.trim()) return note("Type the title of one of the movies.");
  note("Searching…");
  try {
    const { items } = await api(`/api/scrapers/search?q=${encodeURIComponent(query)}`);
    if (shareEl("shareQuery").value !== query) return; // a newer search
    share.results = sortedResults(items);
    if (!share.results.length) return note("Nothing found. Try fewer words, or paste the link to the movie page.");
    box.innerHTML = share.results.map((r, i) => resultCardHtml(r, i, isShared(r))).join("");
    box.querySelectorAll("[data-pick-wl]").forEach((b) => (b.onclick = () => {
      const r = share.results[Number(b.dataset.pickWl)];
      share.picked = isShared(r) ? share.picked.filter((x) => wlKey(x) !== wlKey(r)) : [...share.picked, r];
      renderShared();
    }));
  } catch (e) { note(e.message); }
}

function renderShared() {
  const el = shareEl("sharePicked");
  const total = share.picked.length + (shareEl("shareKeep").checked ? 1 : 0);
  el.classList.toggle("hidden", !share.picked.length);
  el.innerHTML = `<strong class="small">${share.picked.length} selected</strong>${share.picked.map((s, i) => `
    <span class="chip">${esc(s.title)} <span class="muted">${s.year || ""}</span><button type="button" data-unpick="${i}" aria-label="Remove ${esc(s.title)}">×</button></span>`).join("")}`;
  el.querySelectorAll("[data-unpick]").forEach((b) => (b.onclick = () => { share.picked.splice(Number(b.dataset.unpick), 1); renderShared(); }));
  shareEl("shareResults").querySelectorAll("[data-pick-wl]").forEach((b) => {
    const on = isShared(share.results[Number(b.dataset.pickWl)]);
    b.classList.toggle("selected", on);
    b.setAttribute("aria-pressed", on);
  });
  const ready = share.picked.length && total > 1;
  shareEl("shareSave").disabled = !ready;
  shareEl("shareSave").textContent = ready ? `Save ${total} Movies on This Disc` : "Select the movies on this disc";
}

async function saveShared() {
  const { movie, picked } = share;
  const keep = shareEl("shareKeep").checked;
  if (!keep && !confirm(`The page "${movie.title}" is replaced by the ${picked.length} movies you selected. The file on the disk is not changed. Continue?`)) return;
  shareEl("shareSave").disabled = true;
  try {
    const res = await api(`/api/movies/${movie.id}/share`, {
      method: "POST",
      body: JSON.stringify({
        keep, use_cover: shareEl("shareCover").checked,
        movies: picked.map((s) => ({ title: s.title, year: s.year, studio: s.studio, scraper_db_id: s.scraper_db_id || null, scraper_id: s.scraper_id || "" })),
      }),
    });
    shareEl("shareModal").classList.add("hidden");
    toast(`${res.ids.length} movies share this disc now${res.task_id ? ", details and covers will follow" : ""}`);
    state.selectedMovie = await api(`/api/movies/${res.ids[0]}`);
    Object.assign(state, { selectedFileIdx: 0, detailTab: "details", browse: null });
    render();
    history.replaceState(history.state, "", pageAddress()); // the previous page may not exist any more
    window.scrollTo({ top: 0 });
    await refreshSummary();
    if (res.task_id && !state.summary.running.some((t) => t.id === res.task_id)) refreshOpenMovie(); // it was very quick
  } catch (e) {
    toast(e.message);
    renderShared();
  }
}

async function unshareMovie(id, title) {
  const { id: current } = state.selectedMovie;
  if (!confirm(`"${title}" is not on this disc? Its page is removed too, unless it has other files or is in the Wishlist.`)) return;
  try {
    state.selectedMovie = await api(`/api/movies/${current}/unshare`, { method: "POST", body: JSON.stringify({ movie_id: id }) });
    render();
    refreshSummary();
  } catch (e) { toast(e.message); }
}

shareEl("closeShareModal").onclick = shareEl("cancelShare").onclick = () => shareEl("shareModal").classList.add("hidden");
shareEl("shareForm").onsubmit = (e) => { e.preventDefault(); searchShared(shareEl("shareQuery").value); };
shareEl("shareKeep").onchange = renderShared;
shareEl("shareSave").onclick = saveShared;
