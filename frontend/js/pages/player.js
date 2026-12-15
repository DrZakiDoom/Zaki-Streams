// OPEN_VIDEO_PLAYER (blueprint 5.2) + automatic fallback (5.3).
// Only plays sources an administrator registered with a broadcaster authorisation.
// The page never sees the broadcaster URL: it asks for a short-lived token and points
// the player at /api/play/<token>, which re-checks access and redirects.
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

function placeholder(title, text, retry = false) {
  return html`<div class="player-placeholder"><div><h3>${title}</h3><p class="muted">${text}</p>
    ${retry ? html`<button class="btn" data-player-retry>Retry</button>` : ""}</div></div>`;
}

function canPlay(type) {
  const v = document.createElement("video");
  if (type === "HLS") return v.canPlayType("application/vnd.apple.mpegurl") !== "";
  if (type === "DASH") return v.canPlayType("application/dash+xml") !== "";
  return true;
}

export function streamPlaceholder(m) {
  if (m.status === "SCHEDULED") {
    return html`<div class="player-placeholder"><div><h3>Kick-off <span data-countdown="${m.kickoff}">${countdownText(m.kickoff)}</span></h3><p class="muted">${fmtFull(m.kickoff)}</p></div></div>`;
  }
  return placeholder(statusLabel(m.status), "");
}

/** Mounts the player into `host`. Returns a cleanup function. */
export async function mountPlayer(host, m) {
  let disposed = false;
  let failed = new Set();
  let info;

  const show = (tpl) => { if (!disposed) host.replaceChildren(document.createRange().createContextualFragment(String(tpl))); };

  async function refresh() {
    try {
      info = await api(`/api/matches/${m.id}/stream`);
    } catch {
      show(placeholder("Couldn't check streams", "The server didn't respond. Please retry.", true));
      return;
    }
    if (!info.available) {
      const [t, d] = REASONS[info.reason] || REASONS.NO_AUTHORISED_STREAM;
      if (info.reason === "NOT_STARTED" || info.reason === "NO_PLAYBACK") return show(streamPlaceholder(m));
      return show(placeholder(t, d, info.reason !== "GEO_RESTRICTED"));
    }
    const next = info.sources.find((s) => !failed.has(s.id));
    if (!next) return show(placeholder("All sources failed", "None of the authorised sources are reachable right now.", true));
    await start(next);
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
    if (disposed) return;
    const label = `${source.provider} · ${info.kind === "REPLAY" ? "Replay" : "Live"}`;
    if (token.type !== "EMBED" && !canPlay(token.type)) {
      failed.add(source.id);
      if (info.sources.some((s) => !failed.has(s.id))) return refresh();
      return show(placeholder("Format not supported here", `This browser can't play ${token.type} video directly. Try Safari, Edge or a recent Chrome, or open the broadcaster's own app.`, true));
    }
    show(html`<div class="player">
      ${token.type === "EMBED"
        ? html`<iframe class="player-frame" src="${token.url}" title="${label}" allow="autoplay; fullscreen; encrypted-media; picture-in-picture" allowfullscreen referrerpolicy="no-referrer"></iframe>`
        : html`<video class="player-frame" controls autoplay playsinline src="${token.url}" aria-label="${label}"></video>`}
      <div class="player-bar"><span class="muted">${label}</span>${picker(source)}</div></div>`);
    const video = host.querySelector("video");
    if (video) {
      video.addEventListener("error", () => { failed.add(source.id); refresh(); }, { once: true }); // 5.3 fallback
    }
  }

  host.addEventListener("click", (e) => {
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
    const v = host.querySelector("video");
    if (v) { v.pause(); v.removeAttribute("src"); v.load(); }
  };
}
