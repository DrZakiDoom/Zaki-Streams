// Match details components: timeline (4.2), lineups (4.3), statistics (4.4).
import { crest, emptyState, html, raw } from "../ui.js";
import { applyPitch, pitch } from "./pitch.js";

const ICONS = {
  ball: raw(`<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m12 7 4 3-1.5 4.5h-5L8 10z" class="fill"/></svg>`),
  sub: raw(`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M7 20V5m0 0L3 9m4-4 4 4M17 4v15m0 0 4-4m-4 4-4-4"/></svg>`),
};

const EVENT_META = {
  GOAL: { cls: "ev-goal", icon: ICONS.ball, label: "Goal" },
  PENALTY: { cls: "ev-goal", icon: ICONS.ball, label: "Penalty goal", suffix: " (pen)" },
  OWN_GOAL: { cls: "ev-own", icon: ICONS.ball, label: "Own goal", suffix: " (OG)" },
  MISSED_PENALTY: { cls: "ev-miss", icon: ICONS.ball, label: "Missed penalty" },
  YELLOW_CARD: { cls: "ev-yellow", icon: "", label: "Yellow card" },
  RED_CARD: { cls: "ev-red", icon: "", label: "Red card" },
  SUBSTITUTION: { cls: "ev-sub", icon: ICONS.sub, label: "Substitution" },
};

export function minuteText(e) {
  if (e.minute === null || e.minute === undefined) return "";
  return e.additional_time ? `${e.minute}+${e.additional_time}'` : `${e.minute}'`;
}

/** Explains why a section is empty, without guessing. */
export function unavailable(kind, details, m) {
  const nice = { events: "Match events", lineups: "Lineups", statistics: "Statistics" }[kind];
  if (kind === "lineups" && m.status === "SCHEDULED") {
    return emptyState("Lineups not announced yet", "Teams usually publish their lineups about an hour before kick-off.");
  }
  if (m.status === "SCHEDULED") return emptyState(`${nice} appear once the match starts`);
  if (["POSTPONED", "CANCELLED"].includes(m.status)) return emptyState(`No ${nice.toLowerCase()} for this match`);
  if (details && details.supplement_enabled) {
    if (details.coverage === "no_match" || details.coverage === "not_covered") {
      return emptyState(`${nice} not available`, "Our data providers don't cover this match in detail.");
    }
    return emptyState(`${nice} not available yet`, "They'll show up here as soon as the data provider sends them.");
  }
  if (details && details.details_supported === false) {
    return emptyState(`${nice} not available`, "Our current data plan doesn't include this data.");
  }
  return emptyState(`${nice} not available yet`, "They'll show up here as soon as the data provider sends them.");
}

/** Credits the provider of the details shown (blueprint: show data sources honestly). */
export function sourceNote(details) {
  if (!details || !details.source) return "";
  const name = details.source === "espn" ? "ESPN" : "football-data.org";
  return html`<p class="source-note muted">Match details: ${name}</p>`;
}

const PLAY = raw(`<svg viewBox="0 0 68 48" aria-hidden="true"><path d="M66.5 7.7a8.5 8.5 0 0 0-6-6C55.2.3 34 .3 34 .3s-21.2 0-26.5 1.4a8.5 8.5 0 0 0-6 6C.1 13 .1 24 .1 24s0 11 1.4 16.3a8.5 8.5 0 0 0 6 6C12.8 47.7 34 47.7 34 47.7s21.2 0 26.5-1.4a8.5 8.5 0 0 0 6-6C67.9 35 67.9 24 67.9 24s0-11-1.4-16.3z" class="yt-bg"/><path d="M45 24 27 14v20z" class="yt-arrow"/></svg>`);

/** Official YouTube highlights. The YouTube player only loads when the visitor presses play. */
export function highlights(details) {
  const list = (details && details.highlights) || [];
  if (!list.length) return "";
  const [main, ...more] = list;
  return html`
    <section class="section highlights">
      <header class="strip strip-sm strip-a"><h2>Highlights</h2></header>
      <div class="card hl-card">
        <div class="hl-frame">
          <button type="button" class="hl-play" data-video="${main.video_id}" aria-label="Play highlights: ${main.title}">
            <img src="${main.thumbnail}" alt="" loading="lazy" referrerpolicy="no-referrer">
            <span class="hl-icon">${PLAY}</span>
          </button>
        </div>
        <div class="hl-meta">
          <strong>${main.title}</strong>
          <span class="muted small">${main.channel || "YouTube"} · <a href="${main.url}" target="_blank" rel="noopener noreferrer">Watch on YouTube</a></span>
          <span class="muted small">Some channels only allow their videos in certain countries.${more.length ? " If YouTube says a video isn't available where you are, try another one below." : ""}</span>
        </div>
        ${more.length ? html`<ul class="hl-more">${list.map((v, i) => html`
          <li><button type="button" class="hl-switch" aria-current="${i === 0}" data-video="${v.video_id}" data-title="${v.title}" data-url="${v.url}" data-channel="${v.channel || "YouTube"}">
            <img src="${v.thumbnail}" alt="" loading="lazy" referrerpolicy="no-referrer"><span>${v.title}<em class="muted small">${v.channel || ""}</em></span></button></li>`)}</ul>` : ""}
      </div>
    </section>`;
}

function embed(frame, videoId) {
  const iframe = document.createElement("iframe");
  iframe.src = `https://www.youtube-nocookie.com/embed/${encodeURIComponent(videoId)}?autoplay=1&rel=0&modestbranding=1`;
  iframe.title = "Match highlights (YouTube)";
  iframe.allow = "autoplay; encrypted-media; picture-in-picture; fullscreen";
  iframe.allowFullscreen = true;
  iframe.referrerPolicy = "strict-origin-when-cross-origin";
  frame.replaceChildren(iframe);
}

/** Wires the play / switch buttons rendered by highlights(). */
export function bindHighlights(root) {
  root.querySelectorAll(".hl-card").forEach((card) => {
    const frame = card.querySelector(".hl-frame");
    card.addEventListener("click", (e) => {
      const play = e.target.closest(".hl-play");
      if (play) return embed(frame, play.dataset.video);  // first video, already marked as current
      const sw = e.target.closest(".hl-switch");
      if (!sw) return;
      embed(frame, sw.dataset.video);
      card.querySelectorAll(".hl-switch").forEach((b) => b.setAttribute("aria-current", String(b === sw)));
      const meta = card.querySelector(".hl-meta");
      meta.querySelector("strong").textContent = sw.dataset.title;
      const link = meta.querySelector("a");
      link.href = sw.dataset.url;
      link.previousSibling.textContent = `${sw.dataset.channel} · `;
    });
  });
}

/** Text commentary, newest first, exactly as the provider wrote it. */
export function commentary(details, m) {
  const items = (details && details.commentary) || [];
  if (!items.length) {
    if (m.status === "SCHEDULED") return emptyState("Commentary starts at kick-off");
    if (["POSTPONED", "CANCELLED"].includes(m.status)) return emptyState("No commentary for this match");
    if (details && details.supplement_enabled && ["no_match", "not_covered"].includes(details.coverage)) {
      return emptyState("Commentary not available", "Our data providers don't cover this match.");
    }
    return emptyState("Commentary not available yet", "It will appear here once the provider publishes it.");
  }
  return html`
    <section class="card commentary-card">
      <ol class="commentary">${items.map((c) => html`
        <li><span class="cm-minute">${c.minute || ""}</span><span class="cm-text">${c.text}</span></li>`)}
      </ol>
    </section>`;
}

function eventItem(e) {
  const meta = EVENT_META[e.type] || { cls: "", icon: "", label: e.type };
  const name = e.player || "Unknown player";
  let main, sub = [];
  if (e.type === "SUBSTITUTION") {
    main = html`<span class="sub-in">${name}</span>`;
    if (e.related_player) sub.push(html`<span class="sub-out">${e.related_player}</span>`);
  } else {
    main = html`${name}${meta.suffix || ""}`;
    if (e.related_player) sub.push(html`Assist: ${e.related_player}`);
    if (e.description) sub.push(html`${e.description}`);
  }
  return html`
    <li class="tl-event tl-${e.side || "none"}">
      <span class="tl-minute">${minuteText(e)}</span>
      <div class="tl-body">
        <span class="ev-icon ${meta.cls}" title="${meta.label}" role="img" aria-label="${meta.label}">${meta.icon}</span>
        <span class="tl-text"><strong>${main}</strong>${sub.length ? html`<span class="sub">${sub.map((s, i) => html`${i ? " · " : ""}${s}`)}</span>` : ""}</span>
      </div>
    </li>`;
}

export function timeline(details, m) {
  if (!details || details.available.events !== true) return unavailable("events", details, m);
  if (!details.events.length) return emptyState("No goals, cards or substitutions yet");
  const items = [];
  let htShown = false;
  for (const e of details.events) {
    if (!htShown && e.minute > 45 && items.length) {
      items.push(html`<li class="tl-divider"><span>Half-time${m.score.ht_home !== null && m.score.ht_home !== undefined ? ` ${m.score.ht_home}-${m.score.ht_away}` : ""}</span></li>`);
      htShown = true;
    }
    if (e.minute > 45) htShown = true;
    items.push(eventItem(e));
  }
  return html`
    <div class="tl-teams"><span>${m.home.short_name}</span><span>${m.away.short_name}</span></div>
    <ol class="timeline">${items}</ol>`;
}

function playerRow(p) {
  const e = p.events || {};
  const notes = [];
  if (e.sub_on != null) notes.push(html`<span class="lu-note sub-in" title="Came on">${e.sub_on}'</span>`);
  if (e.goals) notes.push(html`<span class="lu-note" title="Goals">${ICONS.ball}${e.goals > 1 ? ` ${e.goals}` : ""}</span>`);
  if (e.red) notes.push(html`<span class="lu-card red" title="Red card"></span>`);
  else if (e.yellow) notes.push(html`<span class="lu-card yellow" title="Yellow card"></span>`);
  return html`<li class="lu-player">
    <span class="lu-num">${p.number ?? ""}</span>
    <span class="lu-name">${p.name}${p.captain ? html` <abbr class="lu-captain" title="Captain">C</abbr>` : ""}</span>
    <span class="lu-pos muted">${notes.length ? notes : p.position || ""}</span>
  </li>`;
}

export function lineups(details, m) {
  if (!details || details.available.lineups !== true) return unavailable("lineups", details, m);
  const field = pitch(details, m);
  if (field) {
    const bench = (team, info) => html`
      <section class="card lineup-card">
        <header class="lineup-head">${crest(team.logo, team.name)}<strong>${team.name}</strong></header>
        ${info && info.bench.length ? html`<h3 class="lu-title">Substitutes</h3><ol class="lu-list">${info.bench.map(playerRow)}</ol>`
          : html`<p class="muted">${info ? "No substitutes listed." : "Lineup not announced yet."}</p>`}
      </section>`;
    return html`${field}<div class="lineups">${bench(m.home, details.lineups.home)}${bench(m.away, details.lineups.away)}</div>`;
  }
  const card = (team, info) => html`
    <section class="card lineup-card">
      <header class="lineup-head">
        ${crest(team.logo, team.name)}<strong>${team.name}</strong>
        ${info && info.formation ? html`<span class="chip">${info.formation}</span>` : ""}
      </header>
      ${info ? html`
        <h3 class="lu-title">Starting XI</h3>
        <ol class="lu-list">${info.starting.map(playerRow)}</ol>
        ${info.bench.length ? html`<h3 class="lu-title">Substitutes</h3><ol class="lu-list">${info.bench.map(playerRow)}</ol>` : ""}
      ` : html`<p class="muted">Lineup not announced yet.</p>`}
    </section>`;
  return html`<div class="lineups">${card(m.home, details.lineups.home)}${card(m.away, details.lineups.away)}</div>`;
}

const STAT_LABELS = [
  ["possession", "Possession", "%"], ["shots", "Total shots"], ["shots_on_target", "Shots on target"],
  ["corners", "Corners"], ["fouls", "Fouls"], ["offsides", "Offsides"],
  ["yellow_cards", "Yellow cards"], ["red_cards", "Red cards"],
  ["passes", "Passes"], ["pass_accuracy", "Pass accuracy", "%"],
];

const humanize = (key) => key.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

function statRow(label, h, a, unit = "") {
  if ((h === null || h === undefined) && (a === null || a === undefined)) return "";
  const hv = h ?? 0, av = a ?? 0;
  const total = hv + av;
  const hp = total ? Math.round((hv / total) * 100) : 50;
  return html`
    <div class="stat-row">
      <div class="stat-values">
        <span class="${hv > av ? "lead" : ""}">${h ?? "-"}${h !== null && h !== undefined ? unit : ""}</span>
        <span class="stat-label">${label}</span>
        <span class="${av > hv ? "lead" : ""}">${a ?? "-"}${a !== null && a !== undefined ? unit : ""}</span>
      </div>
      <div class="stat-bar" role="img" aria-label="${label}: ${h ?? "no data"} to ${a ?? "no data"}">
        <span class="stat-home" data-w="${hp}"></span><span class="stat-away" data-w="${100 - hp}"></span>
      </div>
    </div>`;
}

export function statistics(details, m) {
  if (!details || details.available.statistics !== true || !details.statistics) return unavailable("statistics", details, m);
  const home = details.statistics.home || { extra: {} };
  const away = details.statistics.away || { extra: {} };
  const extraKeys = [...new Set([...Object.keys(home.extra || {}), ...Object.keys(away.extra || {})])].sort();
  return html`
    <section class="card stats-card">
      <div class="tl-teams"><span>${m.home.short_name}</span><span>${m.away.short_name}</span></div>
      ${STAT_LABELS.map(([key, label, unit]) => statRow(label, home[key], away[key], unit))}
      ${extraKeys.map((k) => statRow(humanize(k), (home.extra || {})[k], (away.extra || {})[k]))}
    </section>`;
}

/** Bar widths are set from JS: the CSP blocks inline style attributes. */
export function applyStatWidths(root) {
  root.querySelectorAll(".stat-bar [data-w]").forEach((el) => { el.style.width = `${el.dataset.w}%`; });
  applyPitch(root);
  bindHighlights(root);
}
