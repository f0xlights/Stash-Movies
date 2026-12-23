/* Tag field with a searchable list, like in Stash: pick existing tags, or type a new name and press Enter. */

const MAX_OPTIONS = 100; // shown at once, the rest is found by typing
const pickerNames = {}; // by address: [{ name, count }], the most used first

// Fills `box` with the field. onChange receives the tags after each change.
// The same field also chooses a studio or a performer: `url` lists the names, `max` limits how many can be chosen
function createTagPicker(box, initial, onChange = () => {}, { url = "/api/tags", max = Infinity, create = true, noun = "tag", placeholder = "Select tags…" } = {}) {
  const names = () => pickerNames[url];
  const loadNames = async () => {
    try { pickerNames[url] = (await api(url)).items || []; } catch (e) { pickerNames[url] = names() || []; }
  };
  let tags = [...initial];
  let active = 0;
  let options = [];
  box.classList.add("tag-picker");
  box.innerHTML = `
    <div class="tag-picker-field"><input type="text" autocomplete="off" role="combobox" aria-expanded="false" aria-label="Choose a ${noun}" /></div>
    <div class="tag-picker-list hidden" role="listbox"></div>`;
  const field = box.querySelector(".tag-picker-field");
  const input = field.querySelector("input");
  const list = box.querySelector(".tag-picker-list");
  const has = (name) => tags.some((t) => t.toLowerCase() === name.toLowerCase());

  const drawTags = () => {
    field.querySelectorAll(".chip").forEach((el) => el.remove());
    input.insertAdjacentHTML("beforebegin", tags.map((t, i) => `
      <span class="chip">${esc(t)}<button type="button" data-remove="${i}" aria-label="Remove ${esc(t)}">×</button></span>`).join(""));
    input.placeholder = tags.length ? "" : placeholder;
  };

  const close = () => { list.classList.add("hidden"); input.setAttribute("aria-expanded", "false"); };

  const drawList = () => {
    const typed = input.value.trim();
    const q = typed.toLowerCase();
    const starts = (t) => (t.name.toLowerCase().startsWith(q) ? 0 : 1);
    options = (names() || []).filter((t) => !has(t.name) && t.name.toLowerCase().includes(q)).sort((a, b) => starts(a) - starts(b));
    if (create && typed && !has(typed) && !options.some((t) => t.name.toLowerCase() === q)) options.push({ name: typed, create: true });
    const more = options.length - MAX_OPTIONS;
    if (more > 0) options = options.slice(0, MAX_OPTIONS);
    active = Math.min(active, Math.max(0, options.length - 1));
    list.innerHTML = options.map((t, i) => `
      <button type="button" tabindex="-1" role="option" aria-selected="${i === active}" class="${i === active ? "active" : ""}" data-option="${i}">
        <span>${t.create ? `Create "${esc(t.name)}"` : esc(t.name)}</span>${t.create ? "" : `<span class="muted">${t.count}</span>`}
      </button>`).join("") || `<div class="muted small" style="padding:8px 10px">${!names() ? "Loading…" : create ? `No other ${noun}s. Type a name to create one.` : "Nothing found"}</div>`;
    if (more > 0) list.insertAdjacentHTML("beforeend", `<div class="muted small" style="padding:8px 10px">${more} more. Type to find them.</div>`);
    list.classList.remove("hidden");
    input.setAttribute("aria-expanded", "true");
    list.querySelector(".active")?.scrollIntoView({ block: "nearest" });
  };

  const change = (next) => { tags = next; drawTags(); onChange([...tags]); };
  const add = (added) => {
    const fresh = added.map((n) => n.trim()).filter((n, i, all) => n && !has(n) && all.findIndex((x) => x.trim().toLowerCase() === n.toLowerCase()) === i);
    input.value = "";
    active = 0;
    if (fresh.length) change([...(max === 1 ? [] : tags), ...fresh.map((n) => (names() || []).find((t) => t.name.toLowerCase() === n.toLowerCase())?.name || n)].slice(0, max));
    if (max === 1) close(); else drawList();
  };

  // Keeps the focus in the field while its buttons are used
  box.onmousedown = (e) => { if (e.target !== input) { e.preventDefault(); input.focus(); } };
  box.onclick = (e) => {
    const remove = e.target.closest("[data-remove]");
    const option = e.target.closest("[data-option]");
    if (remove) { change(tags.filter((_, i) => i !== Number(remove.dataset.remove))); drawList(); }
    else if (option) add([options[Number(option.dataset.option)].name]);
    else if (list.classList.contains("hidden")) drawList();
  };
  input.onfocus = () => { drawList(); loadNames().then(() => { if (document.activeElement === input) drawList(); }); };
  input.onblur = () => { if (!create) input.value = ""; close(); };
  input.oninput = () => {
    active = 0;
    if (max > 1 && create && input.value.includes(",")) add(input.value.split(","));
    else drawList();
  };
  input.onkeydown = (e) => {
    const open = !list.classList.contains("hidden");
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (open && options.length) active = (active + (e.key === "ArrowDown" ? 1 : options.length - 1)) % options.length;
      drawList();
    } else if (e.key === "Enter") {
      e.preventDefault(); // or the form would be saved
      if (open && options[active]) add([options[active].name]);
    } else if (e.key === "Escape") {
      if (open) { e.preventDefault(); close(); } // the window around it stays open
      else input.blur();
    } else if (e.key === "Backspace" && !input.value && tags.length) {
      change(tags.slice(0, -1));
      drawList();
    }
  };
  drawTags();
  return {
    input,
    // A name that was typed but not confirmed counts too
    value: () => { const typed = input.value.trim(); return create && typed && !has(typed) ? [...(max === 1 ? [] : tags), typed] : [...tags]; },
  };
}

// ---------- Tags of one performer in a movie ----------
const castTagsHtml = (p) => `
  ${(p.tags || []).map((t) => `<span class="badge">${esc(t)}</span>`).join("")}
  <button type="button" class="badge cast-tag-btn" data-edit-cast-tags="${p.id}" aria-label="Edit the tags of ${esc(p.name)}">${(p.tags || []).length ? "Edit" : "+ Tag"}</button>`;

const movieTagsHtml = (tags) => (tags.length ? tags.map((t) => `<button class="chip" data-filter-tag="${esc(t)}"># ${esc(t)}</button>`).join("") : `<span class="muted small">No tags</span>`);

function editCastTags(movieId, performer) {
  const box = document.querySelector(`[data-cast-tags="${performer.id}"]`);
  const card = box.closest(".movie-card");
  let saving = Promise.resolve();
  const save = (tags) => {
    saving = saving.then(async () => {
      try {
        const movie = await api(`/api/movies/${movieId}/performers/${performer.id}`, { method: "PATCH", body: JSON.stringify({ tags }) });
        if (state.selectedMovie?.id === movieId) state.selectedMovie = movie;
      } catch (e) { toast(e.message); }
    });
  };
  card.classList.add("editing");
  const picker = createTagPicker(box, performer.tags || [], save);
  picker.input.addEventListener("blur", async () => {
    const typed = picker.input.value.trim();
    if (typed) save(picker.value());
    await saving;
    if (!box.isConnected || state.selectedMovie?.id !== movieId || document.activeElement === picker.input) return;
    // Only this card and the list of tags are drawn again, so a click elsewhere on the page is not lost
    card.classList.remove("editing");
    box.classList.remove("tag-picker");
    box.onmousedown = box.onclick = null;
    box.innerHTML = castTagsHtml(state.selectedMovie.performers.find((p) => p.id === performer.id) || performer);
    const all = document.getElementById("movieTags");
    if (all) all.innerHTML = movieTagsHtml(state.selectedMovie.tags);
    bindCastTags();
    bindTagFilters();
  });
  picker.input.focus();
}

function bindCastTags() {
  document.querySelectorAll("[data-edit-cast-tags]").forEach((b) => (b.onclick = () => {
    const movie = state.selectedMovie;
    editCastTags(movie.id, movie.performers.find((p) => p.id === Number(b.dataset.editCastTags)));
  }));
}
