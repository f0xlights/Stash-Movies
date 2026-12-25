/* "File Info" tab: what is on each disc or in each file, read when the tab is opened. */

const fileInfo = {}; // by file id

const languageName = (code) => {
  try { return new Intl.DisplayNames(["en"], { type: "language" }).of(code) || code; } catch (e) { return code; }
};
const channelsName = (n) => ({ 1: "Mono", 2: "Stereo", 6: "5.1", 7: "6.1", 8: "7.1" })[n] || (n ? `${n} channels` : "");

function fileFactsHtml(info) {
  if (!info) return `<div class="muted small">Reading the file…</div>`;
  if (info.error && !info.video) return `<div class="muted small">${esc(info.error)}</div>`;
  const v = info.video;
  const rows = [
    ["Length", info.duration ? fmtTime(info.duration) + (info.episodes > 1 ? ` in ${info.episodes} parts` : "") : ""],
    ["Video", v ? [v.standard, v.width && `${v.width} × ${v.height}`, v.aspect, v.codec].filter(Boolean).join(" · ") : ""],
    ["Audio", info.audio.map((a) => [a.language && languageName(a.language), a.codec, channelsName(a.channels)].filter(Boolean).join(" ")).join(", ") || "None"],
    ["Subtitles", info.subtitles.map((s) => (s ? languageName(s) : "Unknown language")).join(", ") || "None"],
    ["Protection", info.protection ? `${info.protection}, cannot be played in the browser` : ""],
  ];
  return rows.filter(([, value]) => value).map(([label, value]) => `<span class="kv-label">${label}</span><span>${esc(value)}</span>`).join("");
}

function renderFileInfo(files) {
  return `<div class="stack gap-sm">${files.map((f) => {
    const cut = f.path.lastIndexOf("/") + 1;
    return `
      <div class="list-item file-card">
        <div class="row wrap justify-between gap-sm">
          <div class="row wrap gap-xs" style="min-width:0">
            <strong style="overflow-wrap:anywhere">${esc(f.path.slice(cut))}</strong>
            ${f.disc_label ? `<span class="badge">${esc(f.disc_label)}</span>` : ""}
            <span class="${badgeClass(f.disc_type)}">${f.disc_type}</span>
          </div>
          ${f.disc_type === "MP4" ? "" : `<a class="btn btn-secondary" href="/api/files/${f.id}/playlist.m3u">Open in VLC</a>`}
        </div>
        <div class="file-facts">
          <span class="kv-label">Folder</span><span class="mono" style="overflow-wrap:anywhere">${esc(f.path.slice(0, cut - 1) || "/")}</span>
          <span class="kv-label">Size</span><span>${f.size_gb.toFixed(2)} GB</span>
          ${f.paired_file ? `<span class="kv-label">Paired file</span><span class="mono" style="overflow-wrap:anywhere">${esc(f.paired_file.split("/").pop())}</span>` : ""}
        </div>
        <div class="file-facts" data-file-facts="${f.id}">${fileFactsHtml(fileInfo[f.id])}</div>
      </div>`;
  }).join("")}</div>`;
}

function bindFileInfo() {
  document.querySelectorAll("[data-file-facts]").forEach(async (el) => {
    const id = el.dataset.fileFacts;
    if (fileInfo[id]) return;
    let info;
    try {
      info = fileInfo[id] = await api(`/api/files/${id}/info`);
    } catch (e) {
      info = { error: `The file cannot be read right now: ${e.message}` }; // tried again the next time
    }
    const now = document.querySelector(`[data-file-facts="${id}"]`);
    if (now) now.innerHTML = fileFactsHtml(info);
  });
}
