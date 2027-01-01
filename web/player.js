/* Video player for the movie page. It keeps its DOM node between renders, so using the page never restarts playback. */

let player = null; // { key, el, video, stop }

function mountPlayer(file) {
  const mount = document.getElementById("playerMount");
  const key = mount && file ? file.id : null;
  if (player && player.key !== key) {
    player.stop();
    player = null;
  }
  if (!key) return;
  if (!player) player = file.disc_type === "MP4" ? createMp4Player(file) : createDvdPlayer(file);
  mount.replaceWith(player.el);
}

function playerShell(html) {
  const el = document.createElement("div");
  el.className = "player-shell";
  el.innerHTML = html;
  return el;
}

function closeVideo(video) {
  video.removeAttribute("src");
  video.load(); // closes the connection, which stops FFmpeg on the server
}

// The still frame and the thumbnails are created once the film plays, as its hard disk is running then
const createPreview = (file, kind) => new Promise((done) => {
  const img = new Image();
  img.onload = () => done(img);
  img.onerror = () => done(null);
  img.src = `/api/files/${file.id}/${kind}.jpg?create=1`;
});

function createMp4Player(file) {
  // Nothing is read from the file before it plays
  const el = playerShell(`<video controls preload="none" poster="/api/files/${file.id}/poster.jpg" src="/api/stream/${file.id}"></video>`);
  el.querySelector("video").addEventListener("playing", () => createPreview(file, "poster"), { once: true });
  return { key: file.id, el, stop: () => closeVideo(el.querySelector("video")) };
}

function createDvdPlayer(file) {
  const el = playerShell(`
    <div class="disc-player">
      <div class="disc-icon">
        <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8">
          <circle cx="12" cy="12" r="10"></circle>
          <circle cx="12" cy="12" r="3"></circle>
        </svg>
      </div>
      <div class="row gap-xs" style="margin-bottom:8px">
        <span class="${badgeClass(file.disc_type)}">${file.disc_type} FULL DISC</span>
        ${file.disc_label ? `<span class="badge badge-dark">${esc(file.disc_label)}</span>` : ""}
      </div>
      <strong style="font-size:16px">${esc(file.path.split("/").pop())}</strong>
      <p class="muted small" data-message style="max-width:460px;margin:8px 0 14px">
        Play the main feature in the browser, or download an .M3U playlist to open the full disc with menus in VLC / Kodi.
      </p>
      <div class="row wrap gap-sm" style="justify-content:center">
        <button type="button" class="btn btn-primary" data-play>Play Main Feature in Browser</button>
        <a class="btn btn-secondary" href="/api/files/${file.id}/playlist.m3u">Open Full Disc (VLC / M3U)</a>
      </div>
    </div>`);
  const instance = { key: file.id, el, stop: () => {} };

  const frame = new Image();
  frame.className = "disc-frame";
  frame.alt = "";
  frame.onload = () => el.querySelector(".disc-player")?.prepend(frame);
  frame.src = `/api/files/${file.id}/poster.jpg`;

  const playBtn = el.querySelector("[data-play]");
  playBtn.onclick = async () => {
    playBtn.disabled = true;
    playBtn.textContent = "Opening disc…";
    let error = "";
    try {
      const info = await api(`/api/files/${file.id}/playback`);
      if (info.ok) {
        if (player === instance) startDvd(instance, file, info);
        return;
      }
      error = info.error;
    } catch (e) { error = e.message; }
    el.querySelector("[data-message]").textContent = error;
    playBtn.textContent = "Try Again";
    playBtn.disabled = false;
  };
  return instance;
}

function startDvd(instance, file, info) {
  const { el } = instance;
  const duration = info.duration;
  const jump = (sec, label) => `<button type="button" class="btn btn-secondary" data-jump="${sec}">${label}</button>`;
  el.tabIndex = 0;
  el.innerHTML = `
    <div class="dvd-stage">
      <video playsinline poster="/api/files/${file.id}/poster.jpg"></video>
      <div class="dvd-status" role="status"></div>
    </div>
    <div class="dvd-controls stack gap-xs">
      <div class="dvd-seek">
        <div class="dvd-thumb hidden"><div class="dvd-thumb-img hidden"></div><span class="mono"></span></div>
        <input type="range" min="0" max="${Math.floor(duration)}" step="1" value="0" aria-label="Position" />
      </div>
      <div class="row wrap justify-between gap-xs">
        <div class="row wrap gap-xs">
          <button type="button" class="btn btn-primary" data-toggle style="min-width:68px">Pause</button>
          ${jump(-300, "−5m")}${jump(-30, "−30s")}${jump(-10, "−10s")}${jump(10, "+10s")}${jump(30, "+30s")}${jump(300, "+5m")}
        </div>
        <div class="row wrap gap-sm small">
          <span class="mono"><strong data-time>00:00</strong> / ${info.exact ? "" : "~"}${fmtTime(duration)}</span>
          <span class="badge" title="Where the video is being converted">${info.encoder}</span>
          <button type="button" class="btn btn-secondary" data-mute>Mute</button>
          <input type="range" class="dvd-volume" min="0" max="1" step="0.05" value="1" aria-label="Volume" />
          <button type="button" class="btn btn-secondary" data-full>Fullscreen</button>
        </div>
      </div>
    </div>`;

  const $ = (s) => el.querySelector(s);
  const video = $("video");
  const status = $(".dvd-status");
  const range = $(".dvd-seek input");
  const thumb = $(".dvd-thumb");
  const thumbImg = $(".dvd-thumb-img");
  const toggleBtn = $("[data-toggle]");
  let base = 0; // film time at which the current stream starts
  let pending = null; // film time chosen but not loaded yet
  let paused = false; // what the viewer wants, also while a new position loads
  let dragging = false;
  let seekTimer = null;

  const setStatus = (text) => {
    status.textContent = text;
    status.classList.toggle("hidden", !text);
  };
  const position = () => Math.min(duration, pending ?? base + video.currentTime);
  const showPosition = () => {
    $("[data-time]").textContent = fmtTime(position());
    if (!dragging) range.value = position();
  };
  const showPaused = () => { toggleBtn.textContent = paused ? "Play" : "Pause"; };
  const resume = () => video.play().catch((e) => {
    if (e.name !== "NotAllowedError") return; // a newer position replaced this one
    paused = true;
    showPaused();
    setStatus("");
  });
  const load = () => {
    base = pending ?? 0;
    pending = null;
    video.src = `/api/stream/${file.id}?start=${base.toFixed(1)}`;
    if (paused) video.load();
    else resume();
  };
  const seek = (time) => {
    pending = Math.max(0, Math.min(duration - 2, time));
    setStatus("Loading…");
    showPosition();
    clearTimeout(seekTimer);
    seekTimer = setTimeout(load, 200); // several quick clicks become one jump
  };
  const toggle = () => {
    if (video.ended || video.error) {
      paused = false;
      showPaused();
      return seek(video.error ? position() : 0);
    }
    paused = !paused;
    showPaused();
    if (paused) video.pause();
    else if (pending === null) resume();
  };

  video.ontimeupdate = showPosition;
  video.onwaiting = () => setStatus("Loading…");
  video.onplaying = () => setStatus("");
  video.oncanplay = () => { if (paused && pending === null) setStatus(""); };
  video.onended = () => { paused = true; showPaused(); setStatus(""); };
  video.onerror = () => {
    if (video.getAttribute("src") && pending === null) setStatus("Playback stopped. See Tasks & Logs for details, or open the full disc in VLC.");
  };
  video.onclick = toggle;
  toggleBtn.onclick = toggle;
  el.querySelectorAll("[data-jump]").forEach((b) => (b.onclick = () => seek(position() + Number(b.dataset.jump))));

  $("[data-mute]").onclick = (e) => {
    video.muted = !video.muted;
    e.target.textContent = video.muted ? "Unmute" : "Mute";
  };
  $(".dvd-volume").oninput = (e) => { video.volume = Number(e.target.value); };
  $("[data-full]").onclick = () => {
    if (document.fullscreenElement) document.exitFullscreen();
    else if (el.requestFullscreen) el.requestFullscreen();
    else video.webkitEnterFullscreen?.(); // iPhone
  };
  el.onkeydown = (e) => {
    if (e.target !== el) return;
    if (e.key === " ") toggle();
    else if (e.key === "ArrowLeft") seek(position() - 10);
    else if (e.key === "ArrowRight") seek(position() + 10);
    else return;
    e.preventDefault();
  };

  const showThumb = (time, x) => {
    const width = range.clientWidth;
    thumb.classList.remove("hidden");
    thumb.style.left = `${Math.max(84, Math.min(width - 84, x))}px`;
    thumb.querySelector("span").textContent = fmtTime(time);
    const { cols, rows } = info.sprite;
    const i = Math.min(cols * rows - 1, Math.floor((time / duration) * cols * rows));
    thumbImg.style.backgroundPosition = `${-(i % cols) * 160}px ${-Math.floor(i / cols) * 90}px`;
  };
  range.onpointermove = (e) => {
    const box = range.getBoundingClientRect();
    const x = Math.max(0, Math.min(box.width, e.clientX - box.left));
    showThumb((x / box.width) * duration, x);
  };
  range.onpointerleave = () => thumb.classList.add("hidden");
  range.oninput = () => {
    dragging = true;
    const time = Number(range.value);
    showThumb(time, (time / duration) * range.clientWidth);
  };
  range.onchange = () => {
    dragging = false;
    thumb.classList.add("hidden");
    seek(Number(range.value));
  };

  if (info.previews) {
    // Requested once the film plays, so that creating thumbnails never delays the start
    video.addEventListener("playing", async () => {
      await createPreview(file, "poster");
      const sprite = await createPreview(file, "sprite");
      if (!sprite) return;
      thumbImg.style.backgroundImage = `url(${sprite.src})`;
      thumbImg.classList.remove("hidden");
    }, { once: true });
  }

  instance.stop = () => {
    clearTimeout(seekTimer);
    closeVideo(video);
  };
  setStatus("Loading…");
  el.focus({ preventScroll: true });
  load();
}
