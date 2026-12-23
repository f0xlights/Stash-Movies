/* Identify dialog: sources in order, and what each field keeps, merges or overwrites. Uses the helpers of app.js */

const IDENTIFY_FIELDS = [
  ["title", "Title"], ["year", "Year"], ["studio", "Studio"], ["director", "Director"], ["runtime", "Runtime"],
  ["rating", "Rating"], ["summary", "Description"], ["performers", "Performers"], ["tags", "Tags"],
  ["urls", "Source links"], ["cover", "Cover"],
];
const IDENTIFY_CREATABLE = ["studio", "performers", "tags"];
const IDENTIFY_STRATEGIES = [["ignore", "Ignore"], ["merge", "Merge"], ["overwrite", "Overwrite"]];
const IDENTIFY_SWITCHES = [
  ["set_organized", "Mark identified movies as Organized", ""],
  ["skip_multiple", "Skip movies with more than one match", "They go to Review. When this is off, the first match is used."],
  ["skip_single_name", "Skip new performers with a single name", "Names like \u201cVeronica\u201d are shared by many people. Performers already in your library are always added."],
];
const IDENTIFY_TAGS = { skip_multiple: "skip_multiple_tag", skip_single_name: "skip_single_name_tag" };

let identify = null; // { ids: null for the whole library, folders: Set, info, sources, options, open: scraper id }

async function openIdentify(ids = null) {
  if (ids && !ids.length) return;
  try {
    const info = await api("/api/identify");
    identify = { ids, folders: new Set(), info, sources: info.sources, options: info.options, open: null };
  } catch (e) { return toast(e.message); }
  document.getElementById("identifyModal").classList.remove("hidden");
  document.getElementById("identifyBody").scrollTop = 0;
  renderIdentify();
}

const closeIdentify = () => document.getElementById("identifyModal").classList.add("hidden");
const identifySource = (id) => identify.sources.find((s) => s.scraper_id === id);
const sourceName = (id) => identify.info.available.find((s) => s.id === id).name;

// The options being edited: the defaults, or those of one source, where a missing value means "use the default"
const identifyOptions = (owner) => (owner === "default" ? identify.options : identifySource(Number(owner)).options);

function identifyFieldsHtml(owner) {
  const own = owner !== "default";
  const options = identifyOptions(owner);
  return `
    <div class="identify-fields">
      ${IDENTIFY_FIELDS.map(([key, label]) => {
        const choice = options.fields[key];
        const choices = own ? [["", "Default"], ...IDENTIFY_STRATEGIES] : IDENTIFY_STRATEGIES;
        const creates = IDENTIFY_CREATABLE.includes(key) && choice && choice.strategy !== "ignore";
        return `
          <div class="identify-field">
            <span>${label}</span>
            <div class="row wrap gap-xs" role="group" aria-label="${label}">
              ${choices.map(([value, text]) => {
                const active = (choice ? choice.strategy : "") === value;
                return `<button type="button" class="btn-pill ${active ? "active" : ""}" aria-pressed="${active}" data-key="${owner}-${key}-${value}" data-owner="${owner}" data-strategy="${value}" data-field="${key}">${text}</button>`;
              }).join("")}
            </div>
            ${creates ? `<label class="row gap-xs small muted"><input type="checkbox" data-key="${owner}-${key}-create" data-owner="${owner}" data-create="${key}" ${choice.create_missing ? "checked" : ""} /> Create missing</label>` : "<span></span>"}
          </div>`;
      }).join("")}
    </div>`;
}

function identifyOptionsHtml(owner) {
  const own = owner !== "default";
  const options = identifyOptions(owner);
  const genders = options.genders || [];
  return `
    <div class="stack gap-sm">
      ${identifyFieldsHtml(owner)}
      <div class="stack gap-xs small">
        ${IDENTIFY_SWITCHES.map(([key, label, hint]) => {
          const value = options[key];
          const on = value ?? identify.options[key];
          const tag = IDENTIFY_TAGS[key];
          return `
            <div class="stack gap-xs">
              <label class="row gap-sm">
                ${own ? `<select class="select" data-key="${owner}-${key}" data-owner="${owner}" data-switch="${key}">
                  ${[["", `Default (${identify.options[key] ? "yes" : "no"})`], ["yes", "Yes"], ["no", "No"]].map(([v, text]) => `<option value="${v}" ${v === (value === undefined ? "" : value ? "yes" : "no") ? "selected" : ""}>${text}</option>`).join("")}
                </select>` : `<input type="checkbox" data-key="${owner}-${key}" data-owner="${owner}" data-switch="${key}" ${value ? "checked" : ""} />`}
                <span>${label}${hint ? `<span class="muted"> · ${hint}</span>` : ""}</span>
              </label>
              ${tag && on ? `<label class="row gap-sm identify-tag"><span class="muted">and add this tag</span><input class="input" list="identifyTags" placeholder="${own ? esc(identify.options[tag]) || "No tag" : "No tag"}" data-key="${owner}-${tag}" data-owner="${owner}" data-tag-option="${tag}" value="${esc(options[tag] || "")}" /></label>` : ""}
            </div>`;
        }).join("")}
        <div class="row wrap gap-sm">
          <span>Only performers of this gender</span>
          ${own ? `<label class="row gap-xs"><input type="checkbox" data-key="${owner}-gender-default" data-owner="${owner}" data-gender-default ${options.genders ? "" : "checked"} /> Use default</label>` : ""}
          ${own && !options.genders ? "" : identify.info.genders.map((g) => `<label class="row gap-xs"><input type="checkbox" data-key="${owner}-gender-${g}" data-owner="${owner}" data-gender="${g}" ${genders.includes(g) ? "checked" : ""} /> ${g}</label>`).join("")}
          <span class="muted">None selected: everyone</span>
        </div>
      </div>
    </div>`;
}

function identifySourcesHtml() {
  const unused = identify.info.available.filter((s) => !identifySource(s.id));
  return `
    <div class="stack gap-xs">
      ${identify.sources.map(({ scraper_id: id, options }, i, all) => {
        const open = identify.open === id;
        const custom = Object.keys(options.fields).length || Object.keys(options).length > 1;
        const name = esc(sourceName(id));
        return `
          <div class="identify-source">
            <div class="row gap-xs">
              <span class="muted">${i + 1}</span>
              <strong class="flex-1">${name}</strong>
              <button type="button" class="btn-pill ${open ? "active" : ""}" data-key="open-${id}" data-open-source="${id}" aria-expanded="${open}">${custom ? "Own options" : "Options"}</button>
              <button type="button" class="icon-btn" data-key="up-${id}" data-move-source="${i}" data-step="-1" aria-label="Move ${name} up" ${i ? "" : "disabled"}>↑</button>
              <button type="button" class="icon-btn" data-key="down-${id}" data-move-source="${i}" data-step="1" aria-label="Move ${name} down" ${i < all.length - 1 ? "" : "disabled"}>↓</button>
              <button type="button" class="icon-btn" data-remove-source="${i}" aria-label="Remove ${name}">×</button>
            </div>
            ${open ? `<div class="divider-top pt-md">${identifyOptionsHtml(String(id))}</div>` : ""}
          </div>`;
      }).join("") || `<div class="muted small">${identify.info.available.length ? "No sources. Add at least one." : "No scraper can search movies. Switch one on in Settings → Scrapers, or add its API key."}</div>`}
      ${unused.length ? `<div class="row wrap gap-xs">${unused.map((s) => `<button type="button" class="btn btn-secondary" data-add-source="${s.id}">+ ${esc(s.name)}</button>`).join("")}</div>` : ""}
    </div>`;
}

function renderIdentify() {
  const { ids, folders, info } = identify;
  document.getElementById("identifyScope").textContent = ids
    ? `${ids.length} selected movie${ids.length === 1 ? "" : "s"}. Organized movies are never changed.`
    : "The whole library, or the folders you tick. Organized movies are never changed.";
  const body = document.getElementById("identifyBody");
  const focused = body.contains(document.activeElement) ? document.activeElement.dataset.key : "";
  body.innerHTML = `
    ${ids || !info.folders.length ? "" : `
      <section class="stack gap-xs">
        <h4>Folders</h4>
        ${info.folders.map((f, i) => `<label class="row gap-sm small mono"><input type="checkbox" data-key="folder-${i}" data-identify-folder="${esc(f)}" ${folders.has(f) ? "checked" : ""} /> ${esc(f)}</label>`).join("")}
      </section>`}
    <section class="stack gap-xs">
      <h4>Sources</h4>
      <p class="muted small">Tried from the top. The first one that recognizes the movie is used, and the others are not asked.</p>
      ${identifySourcesHtml()}
    </section>
    <section class="stack gap-xs">
      <h4>Default options</h4>
      <p class="muted small"><strong>Ignore</strong> never changes the field. <strong>Merge</strong> fills it in if it is empty, and adds to performers, tags and links. <strong>Overwrite</strong> replaces it when the source has a value. Covers come from your cover sites, in the order set in Settings → Covers &amp; Proxy.</p>
      ${identifyOptionsHtml("default")}
    </section>
    <datalist id="identifyTags">${info.tags.map((t) => `<option value="${esc(t)}"></option>`).join("")}</datalist>`;
  document.getElementById("runIdentifyBtn").disabled = !identify.sources.length;
  bindIdentify(body);
  if (focused) body.querySelector(`[data-key="${CSS.escape(focused)}"]`)?.focus({ preventScroll: true });
}

function bindIdentify(body) {
  const each = (selector, event, change) => body.querySelectorAll(selector).forEach((el) => {
    el[event] = () => { change(el, el.dataset.owner && identifyOptions(el.dataset.owner)); renderIdentify(); };
  });
  const setOrClear = (options, key, value) => { if (value === undefined) delete options[key]; else options[key] = value; };

  each("[data-identify-folder]", "onchange", (el) => identify.folders[el.checked ? "add" : "delete"](el.dataset.identifyFolder));
  each("[data-strategy]", "onclick", (el, options) => {
    const { field, strategy } = el.dataset;
    if (!strategy) return delete options.fields[field];
    const before = options.fields[field] || identify.options.fields[field];
    options.fields[field] = { ...before, strategy };
  });
  each("[data-create]", "onchange", (el, options) => (options.fields[el.dataset.create].create_missing = el.checked));
  each("[data-switch]", "onchange", (el, options) => setOrClear(options, el.dataset.switch, el.type === "checkbox" ? el.checked : { yes: true, no: false }[el.value]));
  each("[data-gender-default]", "onchange", (el, options) => setOrClear(options, "genders", el.checked ? undefined : [...identify.options.genders]));
  each("[data-gender]", "onchange", (el, options) => {
    options.genders = options.genders.filter((g) => g !== el.dataset.gender).concat(el.checked ? el.dataset.gender : []);
  });
  // Typing must not redraw the dialog
  body.querySelectorAll("[data-tag-option]").forEach((el) => (el.oninput = () => (identifyOptions(el.dataset.owner)[el.dataset.tagOption] = el.value)));

  each("[data-open-source]", "onclick", (el) => {
    const id = Number(el.dataset.openSource);
    identify.open = identify.open === id ? null : id;
  });
  each("[data-move-source]", "onclick", (el) => {
    const from = Number(el.dataset.moveSource);
    identify.sources.splice(from + Number(el.dataset.step), 0, ...identify.sources.splice(from, 1));
  });
  each("[data-remove-source]", "onclick", (el) => identify.sources.splice(Number(el.dataset.removeSource), 1));
  each("[data-add-source]", "onclick", (el) => identify.sources.push({ scraper_id: Number(el.dataset.addSource), options: { fields: {} } }));
}

document.getElementById("closeIdentifyModal").onclick = closeIdentify;
document.getElementById("cancelIdentifyBtn").onclick = closeIdentify;
document.getElementById("saveIdentifyBtn").onclick = async () => {
  const { sources, options } = identify;
  try {
    await api("/api/settings", { method: "PATCH", body: JSON.stringify({ identify: { sources, options } }) });
    toast("Saved as default");
  } catch (e) { toast(e.message); }
};
document.getElementById("runIdentifyBtn").onclick = async (event) => {
  const { ids, folders, sources, options } = identify;
  const button = event.currentTarget;
  button.disabled = true;
  try {
    const target = ids ? { ids } : { all: true, paths: [...folders] };
    const res = await api("/api/movies/identify", { method: "POST", body: JSON.stringify({ ...target, config: { sources, options } }) });
    closeIdentify();
    toast(`Identify started for ${res.queued} movie(s)`);
    if (ids) {
      state.selectMode = false;
      state.selectedIds.clear();
      render();
    }
    refreshSummary();
  } catch (e) { toast(e.message); } finally { button.disabled = false; }
};
