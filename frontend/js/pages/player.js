// OPEN_VIDEO_PLAYER (blueprint 5.2) + automatic fallback (5.3) + headless M3U8 fetcher + custom player.
import { api } from "../api.js";
import { countdownText, fmtFull, html, statusLabel } from "../ui.js";

const REASONS = {
  NOT_STARTED: ["Not started yet", "An authorised stream can appear here once the match begins."],
  NO_PLAYBACK: ["Nothing to play", "There's no video for this match."],
  NO_AUTHORISED_STREAM: ["No authorised stream available", "No broadcaster licensed to show this match has provided a stream here."],
  GEO_RESTRICTED: ["Not available in your region", "The broadcaster's rights don't cover your location. We don't bypass regional restrictions."],
  EXPIRED_TOKEN: ["Playback link expired", "Press retry to get a fresh link."],
  SOURCE_UNAVAILABLE: ["Stream unavailable", "This source stopped working. Try another source or retry later."],
};

const REFRESH_MS = 10 * 60 * 1000; // 10 minutes

const ICONS = {
  play: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5v14l11-7z" fill="currentColor"/></svg>',
  pause: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M6 5h4v14H6zm8 0h4v14h-4z" fill="currentColor"/></svg>',
  volHigh: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 9v6h4l5 5V4L7 9H3zm13.5 3A4.5 4.5 0 0 0 14 7.97v8.05c1.48-.73 2.5-2.25 2.5-4.02zM14 3.23v2.06c2.89.86 5 3.54 5 6.71s-2.11 5.85-5 6.71v2.06c4.01-.91 7-4.49 7-8.77s-2.99-7.86-7-8.77z" fill="currentColor"/></svg>',
  volMute: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M16.5 12A4.5 4.5 0 0 0 14 7.97v2.21l2.45 2.45c.03-.2.05-.41.05-.63zm2.5 0c0 .94-.2 1.82-.54 2.64l1.51 1.51A8.8 8.8 0 0 0 21 12c0-4.28-2.99-7.86-7-8.77v2.06c2.89.86 5 3.54 5 6.71zM4.27 3L3 4.27 7.73 9H3v6h4l5 5v-6.73l4.25 4.25c-.67.52-1.42.93-2.25 1.18v2.06a8.99 8.99 0 0 0 3.69-1.81L19.73 21 21 19.73l-9-9L4.27 3zM12 4L9.91 6.09 12 8.18V4z" fill="currentColor"/></svg>',
  pip: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M19 7h-8v6h8V7zm2-4H3C1.9 3 1 3.9 1 5v14c0 1.1.9 2 2 2h18c1.1 0 2-.9 2-2V5c0-1.1-.9-2-2-2zm0 16H3V5h18v14z" fill="currentColor"/></svg>',
  fsEnter: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z" fill="currentColor"/></svg>',
  fsExit: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M5 16h3v3h2v-5H5v2zm3-8H5v2h5V5H8v3zm6 11h2v-3h3v-2h-5v5zm2-11V5h-2v5h5V8h-3z" fill="currentColor"/></svg>',
};

function placeholder(title, text, retry = false) {
  return html`<div class="player-placeholder"><div><h3>${title}</h3><p class="muted">${text}</p>
    ${retry ? html`<button class="btn" data-player-retry>Retry</button>` : ""}</div></div>`;
}

function canPlay(type) {
  const v = document.createElement("video");
  if (type === "HLS") {
    return (typeof window.Hls !== "undefined" && window.Hls.isSupported())
      || v.canPlayType("application/vnd.apple.mpegurl") !== "";
  }
  if (type === "DASH") return v.canPlayType("application/dash+xml") !== "";
  return true;
}

export function streamPlaceholder(m) {
  if (m.status === "SCHEDULED") {
    return html`<div class="player-placeholder"><div><h3>Kick-off <span data-countdown="${m.kickoff}">${countdownText(m.kickoff)}</span></h3><p class="muted">${fmtFull(m.kickoff)}</p></div></div>`;
  }
  return placeholder(statusLabel(m.status), "");
}

function fmtRemaining(ms) {
  const sec = Math.max(0, Math.ceil(ms / 1000));
  const min = Math.floor(sec / 60);
  const rem = sec % 60;
  return `${String(min).padStart(2, "0")}:${String(rem).padStart(2, "0")}`;
}

function fmtTime(sec) {
  if (!Number.isFinite(sec) || sec < 0) return "00:00";
  const s = Math.floor(sec);
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const r = s % 60;
  return h > 0
    ? `${h}:${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`
    : `${String(m).padStart(2, "0")}:${String(r).padStart(2, "0")}`;
}

/** Build the advanced custom video player shell inside `stage` and wire controls. */
function buildVideoShell(stage, label, extraAttr = "") {
  stage.replaceChildren(document.createRange().createContextualFragment(`
    <div class="player">
      <div class="vp-shell" tabindex="0" data-vp-shell>
        <video class="vp-video" ${extraAttr} autoplay playsinline aria-label="${label}"></video>
        <div class="vp-spinner" data-vp-spinner hidden aria-hidden="true"></div>
        <div class="vp-controls" data-vp-controls>
          <div class="vp-seek-wrap">
            <div class="vp-seek-track">
              <div class="vp-seek-buf" data-vp-buf></div>
              <div class="vp-seek-fill" data-vp-fill></div>
            </div>
            <input class="vp-seek" type="range" min="0" max="1000" value="0" aria-label="Seek" data-vp-seek>
          </div>
          <div class="vp-bar">
            <div class="vp-group">
              <button type="button" class="vp-btn" data-vp-play aria-label="Play / Pause">${ICONS.play}</button>
              <button type="button" class="vp-btn" data-vp-mute aria-label="Mute / Unmute">${ICONS.volHigh}</button>
              <input class="vp-vol" type="range" min="0" max="1" step="0.05" value="1" aria-label="Volume" data-vp-vol>
              <button type="button" class="vp-live" data-vp-live hidden><span class="vp-dot"></span>LIVE</button>
              <span class="vp-time" data-vp-time>00:00</span>
            </div>
            <div class="vp-group">
              <select class="vp-select" data-vp-speed aria-label="Playback speed">
                <option value="0.5">0.5x</option>
                <option value="1" selected>1x</option>
                <option value="1.25">1.25x</option>
                <option value="1.5">1.5x</option>
                <option value="2">2x</option>
              </select>
              <select class="vp-select" data-vp-quality aria-label="Video quality">
                <option value="-1">Auto</option>
              </select>
              <button type="button" class="vp-btn" data-vp-pip aria-label="Picture in Picture" title="Picture in Picture">${ICONS.pip}</button>
              <button type="button" class="vp-btn" data-vp-fs aria-label="Fullscreen" title="Fullscreen (F)">${ICONS.fsEnter}</button>
            </div>
          </div>
        </div>
      </div>
      <div class="player-bar"><span class="muted">${label}</span><span class="vp-meta muted" data-vp-meta></span></div>
    </div>
  `));

  const shell = stage.querySelector("[data-vp-shell]");
  const video = stage.querySelector("video");
  const spinner = stage.querySelector("[data-vp-spinner]");
  const playBtn = stage.querySelector("[data-vp-play]");
  const muteBtn = stage.querySelector("[data-vp-mute]");
  const volInput = stage.querySelector("[data-vp-vol]");
  const seekInput = stage.querySelector("[data-vp-seek]");
  const bufBar = stage.querySelector("[data-vp-buf]");
  const fillBar = stage.querySelector("[data-vp-fill]");
  const liveBtn = stage.querySelector("[data-vp-live]");
  const timeEl = stage.querySelector("[data-vp-time]");
  const speedSel = stage.querySelector("[data-vp-speed]");
  const qualitySel = stage.querySelector("[data-vp-quality]");
  const pipBtn = stage.querySelector("[data-vp-pip]");
  const fsBtn = stage.querySelector("[data-vp-fs]");
  const metaEl = stage.querySelector("[data-vp-meta]");

  if (!document.pictureInPictureEnabled) pipBtn.hidden = true;

  let hideTimer = null;
  let hlsRef = null;

  function showControls() {
    shell.classList.add("vp-active");
    clearTimeout(hideTimer);
    if (!video.paused) {
      hideTimer = setTimeout(() => shell.classList.remove("vp-active"), 2800);
    }
  }

  function syncPlayState() {
    playBtn.innerHTML = video.paused ? ICONS.play : ICONS.pause;
    shell.classList.toggle("vp-paused", video.paused);
    if (video.paused) {
      clearTimeout(hideTimer);
      shell.classList.add("vp-active");
    } else {
      showControls();
    }
  }

  function syncVolume() {
    const muted = video.muted || video.volume === 0;
    muteBtn.innerHTML = muted ? ICONS.volMute : ICONS.volHigh;
    volInput.value = muted ? "0" : String(video.volume);
  }

  function syncTime() {
    const seekable = video.seekable;
    const isLive = !Number.isFinite(video.duration) && seekable && seekable.length > 0;
    let start = 0;
    let end = video.duration || 0;
    if (seekable && seekable.length > 0) {
      start = seekable.start(0);
      end = seekable.end(seekable.length - 1);
    }
    const span = Math.max(0.1, end - start);
    const pct = Math.max(0, Math.min(1, (video.currentTime - start) / span));
    seekInput.value = String(Math.round(pct * 1000));
    fillBar.style.width = `${(pct * 100).toFixed(2)}%`;

    if (video.buffered && video.buffered.length > 0) {
      const bEnd = video.buffered.end(video.buffered.length - 1);
      const bPct = Math.max(0, Math.min(1, (bEnd - start) / span));
      bufBar.style.width = `${(bPct * 100).toFixed(2)}%`;
    }

    if (isLive) {
      liveBtn.hidden = false;
      const behind = Math.max(0, end - video.currentTime);
      liveBtn.classList.toggle("behind", behind > 12);
      timeEl.textContent = behind > 12 ? `-${fmtTime(behind)}` : fmtTime(video.currentTime);
    } else {
      liveBtn.hidden = true;
      timeEl.textContent = Number.isFinite(video.duration)
        ? `${fmtTime(video.currentTime)} / ${fmtTime(video.duration)}`
        : fmtTime(video.currentTime);
    }
  }

  function togglePlay() {
    if (video.paused) video.play().catch(() => {});
    else video.pause();
  }

  function toggleFullscreen() {
    const fsEl = document.fullscreenElement || document.webkitFullscreenElement;
    if (fsEl === shell) {
      (document.exitFullscreen || document.webkitExitFullscreen).call(document).catch(() => {});
      return;
    }
    const req = shell.requestFullscreen || shell.webkitRequestFullscreen;
    if (req) {
      try {
        Promise.resolve(req.call(shell, { navigationUI: "hide" })).catch(() => {
          Promise.resolve(req.call(shell)).catch(() => {});
        });
      } catch {
        Promise.resolve(req.call(shell)).catch(() => {});
      }
    } else if (video.webkitEnterFullscreen) {
      video.webkitEnterFullscreen();
    }
  }

  playBtn.addEventListener("click", togglePlay);
  video.addEventListener("click", togglePlay);
  video.addEventListener("dblclick", toggleFullscreen);
  muteBtn.addEventListener("click", () => { video.muted = !video.muted; syncVolume(); });
  volInput.addEventListener("input", () => {
    video.volume = Number(volInput.value);
    video.muted = video.volume === 0;
    syncVolume();
  });
  seekInput.addEventListener("input", () => {
    const seekable = video.seekable;
    if (seekable && seekable.length > 0) {
      const s = seekable.start(0);
      const e = seekable.end(seekable.length - 1);
      video.currentTime = s + (Number(seekInput.value) / 1000) * (e - s);
    } else if (Number.isFinite(video.duration)) {
      video.currentTime = (Number(seekInput.value) / 1000) * video.duration;
    }
    syncTime();
  });
  liveBtn.addEventListener("click", () => {
    if (video.seekable && video.seekable.length > 0) {
      video.currentTime = Math.max(0, video.seekable.end(video.seekable.length - 1) - 2);
      video.play().catch(() => {});
    }
  });
  speedSel.addEventListener("change", () => { video.playbackRate = Number(speedSel.value) || 1; });
  qualitySel.addEventListener("change", () => {
    if (hlsRef) hlsRef.currentLevel = Number(qualitySel.value);
  });
  pipBtn.addEventListener("click", () => {
    if (document.pictureInPictureElement) document.exitPictureInPicture().catch(() => {});
    else video.requestPictureInPicture().catch(() => {});
  });
  fsBtn.addEventListener("click", toggleFullscreen);

  document.addEventListener("fullscreenchange", () => {
    fsBtn.innerHTML = document.fullscreenElement === shell ? ICONS.fsExit : ICONS.fsEnter;
  });

  shell.addEventListener("mousemove", showControls);
  shell.addEventListener("touchstart", showControls, { passive: true });
  shell.addEventListener("mouseleave", () => {
    if (!video.paused) shell.classList.remove("vp-active");
  });
  shell.addEventListener("keydown", (e) => {
    if (e.target.tagName === "INPUT" || e.target.tagName === "SELECT") return;
    if (e.key === " " || e.key.toLowerCase() === "k") { e.preventDefault(); togglePlay(); }
    else if (e.key.toLowerCase() === "f") { e.preventDefault(); toggleFullscreen(); }
    else if (e.key.toLowerCase() === "m") { e.preventDefault(); video.muted = !video.muted; syncVolume(); }
    else if (e.key === "ArrowLeft") { e.preventDefault(); video.currentTime = Math.max(0, video.currentTime - 10); }
    else if (e.key === "ArrowRight") { e.preventDefault(); video.currentTime += 10; }
    else if (e.key === "ArrowUp") { e.preventDefault(); video.volume = Math.min(1, video.volume + 0.1); video.muted = false; syncVolume(); }
    else if (e.key === "ArrowDown") { e.preventDefault(); video.volume = Math.max(0, video.volume - 0.1); syncVolume(); }
    showControls();
  });

  video.addEventListener("play", syncPlayState);
  video.addEventListener("pause", syncPlayState);
  video.addEventListener("timeupdate", syncTime);
  video.addEventListener("progress", syncTime);
  video.addEventListener("waiting", () => { spinner.hidden = false; });
  video.addEventListener("playing", () => { spinner.hidden = true; });
  video.addEventListener("canplay", () => { spinner.hidden = true; });
  video.addEventListener("loadedmetadata", () => {
    if (video.videoWidth && video.videoHeight) {
      metaEl.textContent = `${video.videoWidth}×${video.videoHeight}`;
    }
    syncTime();
  });

  syncPlayState();
  syncVolume();

  return {
    video,
    bindHls(hls) {
      hlsRef = hls;
      hls.on(window.Hls.Events.MANIFEST_PARSED, (_evt, data) => {
        const levels = data.levels || [];
        qualitySel.replaceChildren(new Option("Auto", "-1"));
        levels.forEach((lvl, idx) => {
          const text = lvl.height ? `${lvl.height}p` : `${Math.round((lvl.bitrate || 0) / 1000)}k`;
          qualitySel.appendChild(new Option(text, String(idx)));
        });
      });
      hls.on(window.Hls.Events.LEVEL_SWITCHED, (_evt, data) => {
        const lvl = hls.levels[data.level];
        if (lvl && lvl.height) metaEl.textContent = `${lvl.height}p`;
      });
    },
    cleanup() { clearTimeout(hideTimer); },
  };
}

/** Mounts the player into `host`. Returns a cleanup function. */
export async function mountPlayer(host, m) {
  let disposed = false;
  let failed = new Set();
  let info;
  let hlsInstance = null;
  let vp = null;
  let refreshTimer = null;
  let countdownTimer = null;
  let nextRefreshAt = 0;
  let activeUrl = "";
  let running = false;

  host.replaceChildren(document.createRange().createContextualFragment(String(html`
    <div id="player-stage"></div>
    <form class="hls-fetcher card" id="hls-form">
      <div class="hls-fetcher-row">
        <button type="button" class="btn" id="hls-auto-btn">Auto-Find</button>
        <input type="url" id="hls-url-input" placeholder="Paste stream page URL (e.g. https://www.808fubo30.com/...)" aria-label="Stream page URL" required>
        <button type="submit" class="btn btn-primary" id="hls-start-btn">Fetch &amp; Play</button>
        <button type="button" class="btn" id="hls-stop-btn" disabled>Stop</button>
      </div>
      <p class="muted hls-status" id="hls-status">Searching for a live stream automatically…</p>
    </form>
  `)));

  const stage = host.querySelector("#player-stage");
  const form = host.querySelector("#hls-form");
  const autoBtn = host.querySelector("#hls-auto-btn");
  const urlInput = host.querySelector("#hls-url-input");
  const startBtn = host.querySelector("#hls-start-btn");
  const stopBtn = host.querySelector("#hls-stop-btn");
  const statusEl = host.querySelector("#hls-status");

  const show = (tpl) => {
    if (!disposed) stage.replaceChildren(document.createRange().createContextualFragment(String(tpl)));
  };

  function destroyHls() {
    if (vp) { vp.cleanup(); vp = null; }
    if (hlsInstance) {
      try { hlsInstance.destroy(); } catch { /* ignore */ }
      hlsInstance = null;
    }
  }

  function clearTimers() {
    if (refreshTimer) { clearInterval(refreshTimer); refreshTimer = null; }
    if (countdownTimer) { clearInterval(countdownTimer); countdownTimer = null; }
  }

  function setStatus(text, isError = false) {
    if (disposed) return;
    statusEl.textContent = text;
    statusEl.classList.toggle("hls-error", isError);
  }

  function playHlsUrl(streamUrl, label) {
    if (disposed) return;
    let video = stage.querySelector("video[data-hls-custom]");
    if (!video || !vp) {
      destroyHls();
      vp = buildVideoShell(stage, label, "data-hls-custom");
      video = vp.video;
    }

    if (typeof window.Hls !== "undefined" && window.Hls.isSupported()) {
      if (!hlsInstance) {
        hlsInstance = new window.Hls({ enableWorker: false, lowLatencyMode: true });
        vp.bindHls(hlsInstance);
        hlsInstance.attachMedia(video);
        hlsInstance.on(window.Hls.Events.MANIFEST_PARSED, () => {
          video.play().catch(() => {});
        });
        hlsInstance.on(window.Hls.Events.ERROR, (_evt, data) => {
          if (!data.fatal) return;
          if (data.type === window.Hls.ErrorTypes.NETWORK_ERROR) hlsInstance.startLoad();
          else if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR) hlsInstance.recoverMediaError();
          else setStatus("Stream playback error. Waiting for next 10-minute refresh or press Fetch & Play.", true);
        });
      }
      hlsInstance.loadSource(streamUrl);
      video.play().catch(() => {});
    } else if (video.canPlayType("application/vnd.apple.mpegurl")) {
      video.src = streamUrl;
      video.play().catch(() => {});
    } else {
      setStatus("HLS playback is not supported in this browser.", true);
    }
  }

  async function runFetch(isRefresh = false) {
    if (disposed || !running) return;
    startBtn.disabled = true;
    autoBtn.disabled = true;
    stopBtn.disabled = false;
    const isAuto = !activeUrl;
    if (!isRefresh && !stage.querySelector("video")) {
      show(placeholder(
        isAuto ? "Auto-fetching stream…" : "Fetching stream…",
        isAuto
          ? "Searching 808fubo30.com and extracting .m3u8… If a CAPTCHA window opens, solve it and it will close automatically."
          : "Loading stream page… If a CAPTCHA window opens, solve it and it will close automatically.",
      ));
    }
    setStatus(isRefresh ? "Refreshing .m3u8 link…" : (isAuto ? "Searching 808fubo30.com & fetching .m3u8 (solve CAPTCHA if a window opens)…" : "Fetching .m3u8 link (solve CAPTCHA if a window opens)…"));
    try {
      const res = await api(`/api/matches/${m.id}/fetch-m3u8`, {
        method: "POST",
        body: activeUrl ? { url: activeUrl } : { auto: true },
      });
      if (disposed || !running) return;
      if (res.page_url && !activeUrl) {
        activeUrl = res.page_url;
        urlInput.value = res.page_url;
      }
      playHlsUrl(res.proxy_url, `${m.home.short_name || m.home.name} vs ${m.away.short_name || m.away.name} · Live HLS`);
      nextRefreshAt = Date.now() + REFRESH_MS;
      setStatus(`Playing (${res.status || "live"}) · Next refresh in ${fmtRemaining(REFRESH_MS)}`);
    } catch (err) {
      if (disposed || !running) return;
      const msg = (err.data && err.data.error) || err.message || "Failed to fetch .m3u8 stream.";
      if (isRefresh) {
        nextRefreshAt = Date.now() + REFRESH_MS;
        setStatus(`Refresh failed (${msg}) · Retrying in ${fmtRemaining(REFRESH_MS)}`, true);
      } else {
        if (err.data && err.data.page_url && !activeUrl) urlInput.value = err.data.page_url;
        show(placeholder("Automatic stream not found", `${msg} Paste a stream page URL below and click Fetch & Play.`));
        stopFetcher(msg, true);
        urlInput.focus();
      }
    } finally {
      if (!disposed) {
        startBtn.disabled = running;
        autoBtn.disabled = running;
      }
    }
  }

  function stopFetcher(message = "Stopped.", isError = false) {
    running = false;
    clearTimers();
    const v = stage.querySelector("video[data-hls-custom]");
    if (v) { v.pause(); v.removeAttribute("src"); v.load(); }
    destroyHls();
    if (!disposed) {
      startBtn.disabled = false;
      autoBtn.disabled = false;
      stopBtn.disabled = true;
      setStatus(message, isError);
    }
  }

  function startFetcher(url = "") {
    activeUrl = (url || "").trim();
    clearTimers();
    running = true;
    nextRefreshAt = Date.now() + REFRESH_MS;
    runFetch(false);
    refreshTimer = setInterval(() => runFetch(true), REFRESH_MS);
    countdownTimer = setInterval(() => {
      if (!running || disposed) return;
      const rem = nextRefreshAt - Date.now();
      if (statusEl.textContent.startsWith("Playing")) {
        statusEl.textContent = `Playing · Next refresh in ${fmtRemaining(rem)}`;
      }
    }, 1000);
  }

  form.addEventListener("submit", (e) => {
    e.preventDefault();
    startFetcher(urlInput.value);
  });
  autoBtn.addEventListener("click", () => {
    urlInput.value = "";
    startFetcher("");
  });
  stopBtn.addEventListener("click", () => stopFetcher("Stopped."));

  async function refresh() {
    if (running) return;
    if (m.status_group === "live" || m.status === "COMPLETED") {
      try {
        info = await api(`/api/matches/${m.id}/stream`);
        if (info && info.available) {
          const next = info.sources.find((s) => !failed.has(s.id));
          if (next) return await start(next);
        }
      } catch { /* fall through to auto-fetch */ }
    }
    if (m.status_group === "live") {
      startFetcher("");
    } else {
      show(streamPlaceholder(m));
      setStatus("Match is not live yet. You can still click Auto-Find or paste a stream URL below.");
    }
  }

  function picker(current) {
    if (info.sources.length < 2) return "";
    return html`<div class="source-picker" role="group" aria-label="Stream source">
      ${info.sources.map((s) => html`<button class="chip-tab" data-source="${s.id}" aria-selected="${s.id === current.id}">
        ${s.provider}${s.quality ? ` · ${s.quality}` : ""}${s.language ? ` · ${s.language}` : ""}</button>`)}</div>`;
  }

  async function start(source) {
    let token;
    try {
      token = await api(`/api/matches/${m.id}/stream/token`, { method: "POST", body: { stream_id: source.id } });
    } catch (err) {
      const code = err.data && err.data.code;
      if (code === "SOURCE_UNAVAILABLE") { failed.add(source.id); return refresh(); }
      const [t, d] = REASONS[code] || ["Stream unavailable", err.message];
      return show(placeholder(t, d, code !== "GEO_RESTRICTED"));
    }
    if (disposed || running) return;
    const label = `${source.provider} · ${info.kind === "REPLAY" ? "Replay" : "Live"}`;
    if (token.type !== "EMBED" && !canPlay(token.type)) {
      failed.add(source.id);
      if (info.sources.some((s) => !failed.has(s.id))) return refresh();
      return show(placeholder("Format not supported here", `This browser can't play ${token.type} video directly. Try Safari, Edge or a recent Chrome, or open the broadcaster's own app.`, true));
    }
    destroyHls();
    if (token.type === "EMBED") {
      show(html`<div class="player">
        <iframe class="player-frame" src="${token.url}" title="${label}" allow="autoplay; fullscreen; encrypted-media; picture-in-picture" allowfullscreen referrerpolicy="no-referrer"></iframe>
        <div class="player-bar"><span class="muted">${label}</span>${picker(source)}</div></div>`);
      return;
    }
    vp = buildVideoShell(stage, label);
    const bar = stage.querySelector(".player-bar");
    if (bar && info.sources.length >= 2) bar.insertAdjacentHTML("beforeend", String(picker(source)));
    const video = vp.video;
    if (token.type === "HLS" && typeof window.Hls !== "undefined" && window.Hls.isSupported()
        && !video.canPlayType("application/vnd.apple.mpegurl")) {
      hlsInstance = new window.Hls({ enableWorker: false });
      vp.bindHls(hlsInstance);
      hlsInstance.loadSource(token.url);
      hlsInstance.attachMedia(video);
    } else {
      video.src = token.url;
    }
    video.addEventListener("error", () => { failed.add(source.id); refresh(); }, { once: true });
  }

  stage.addEventListener("click", (e) => {
    if (e.target.closest("[data-player-retry]")) { failed = new Set(); refresh(); return; }
    const b = e.target.closest("[data-source]");
    if (b && info) {
      const s = info.sources.find((x) => String(x.id) === b.dataset.source);
      if (s) start(s);
    }
  });

  await refresh();
  return () => {
    disposed = true;
    running = false;
    clearTimers();
    const v = stage.querySelector("video");
    if (v) { v.pause(); v.removeAttribute("src"); v.load(); }
    destroyHls();
  };
}
