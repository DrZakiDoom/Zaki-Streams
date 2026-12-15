// OPEN_MATCH (blueprint 4.1), overview (4.2), lineups (4.3), statistics (4.4)
// and stream availability (5.1/5.2).
import { api } from "../api.js";
import { countdownText, crest, emptyState, fmtDay, fmtFull, fmtTime, html, isToday, relativeAgo, statusLabel } from "../ui.js";
import { applyStatWidths, commentary, highlights, lineups, sourceNote, statistics, timeline } from "./match-details.js";
import { mountPlayer, streamPlaceholder } from "./player.js";

const TABS = [["overview", "Overview"], ["stream", "Stream"], ["lineups", "Lineups"], ["statistics", "Statistics"], ["commentary", "Commentary"]];
const DETAIL_TABS = new Set(["overview", "lineups", "statistics", "commentary"]);

function hasScore(m) { return m.score.home !== null && m.score.home !== undefined; }

// The header is a half-and-half match scarf: home half in the first club colour,
// away half in the second, the score sewn on in the middle as a patch.
function header(m) {
  const live = m.status_group === "live";
  let status, centre, sub = "";
  if (live) {
    status = html`<span class="live-dot"></span>${m.minute && m.status === "LIVE" ? `Live ${m.minute}'` : statusLabel(m.status)}`;
  } else if (m.status === "COMPLETED") {
    status = "Full time";
  } else if (m.status === "SCHEDULED") {
    status = isToday(m.kickoff) ? "Kick-off today" : `Kick-off ${fmtDay(m.kickoff)}`;
  } else {
    status = statusLabel(m.status);
  }
  if (hasScore(m) && m.status !== "SCHEDULED") {
    centre = html`<span class="ms-score score">${m.score.home}<i>-</i>${m.score.away}</span>`;
    if (m.score.pen_home !== null && m.score.pen_home !== undefined) sub = html`<span class="ms-sub">Penalties ${m.score.pen_home}-${m.score.pen_away}</span>`;
    else if (m.status === "COMPLETED" && m.score.ht_home !== null && m.score.ht_home !== undefined) sub = html`<span class="ms-sub">Half-time ${m.score.ht_home}-${m.score.ht_away}</span>`;
  } else if (m.status === "SCHEDULED") {
    centre = html`<span class="ms-score ms-time">${fmtTime(m.kickoff)}</span>`;
    sub = html`<span class="ms-sub" data-countdown="${m.kickoff}">${countdownText(m.kickoff)}</span>`;
  } else {
    centre = html`<span class="ms-score ms-time">v</span>`;
  }
  const half = (t, side) => html`
    <div class="ms-half ms-${side}">
      ${crest(t.logo, t.name, "crest crest-lg")}
      <span class="ms-name">${t.name}</span>
    </div>`;
  return html`
    <section class="match-scarf ${live ? "is-live" : ""}" data-match-id="${m.id}" aria-label="${m.home.name} v ${m.away.name}">
      <a class="ms-comp" href="/competitions/${m.competition.id}" data-link>
        ${crest(m.competition.logo, m.competition.name, "crest crest-xs")}<span>${m.competition.name}${m.matchday ? ` · Matchday ${m.matchday}` : ""}</span>
      </a>
      <div class="ms-body">
        ${half(m.home, "home")}
        <div class="ms-patch">
          <span class="ms-status">${status}</span>
          ${centre}
          ${sub}
        </div>
        ${half(m.away, "away")}
      </div>
      <div class="ms-fringe" aria-hidden="true"></div>
    </section>`;
}

const strip = (cls, title) => html`<header class="strip strip-sm ${cls}"><h2>${title}</h2></header>`;

function overview(m, details) {
  const items = [
    ["Kick-off", fmtFull(m.kickoff)],
    ["Status", statusLabel(m.status)],
    ["Half-time", m.score.ht_home !== null && m.score.ht_home !== undefined ? `${m.score.ht_home} - ${m.score.ht_away}` : null],
    ["Competition", m.competition.name],
    ["Stage", m.stage ? m.stage.replace(/_/g, " ").toLowerCase().replace(/^\w/, (c) => c.toUpperCase()) : null],
    ["Venue", m.venue],
    ["Referee", m.referee],
    ["Last updated", relativeAgo(m.last_updated)],
  ].filter(([, v]) => v);
  return html`
    ${highlights(details)}
    <section class="section">
      ${strip("strip-a", "Timeline")}
      ${timeline(details, m)}
      ${details && details.available.events === true ? sourceNote(details) : ""}
    </section>
    <section class="section">
      ${strip("strip-b", "Match information")}
      <dl class="info-list">${items.map(([k, v]) => html`<div><dt>${k}</dt><dd>${v}</dd></div>`)}</dl>
    </section>`;
}

export default async function match(ctx) {
  const id = ctx.params[0];
  let tab = TABS.some(([k]) => k === ctx.query.get("tab")) ? ctx.query.get("tab") : "overview";
  let shell = null;        // page frame, built once so the player survives score updates
  let playerFor = null;    // status the player was mounted for
  let stopPlayer = null;
  let enterPanel = false;  // animate the panel only when the visitor switches tab
  const unmountPlayer = () => { if (stopPlayer) stopPlayer(); stopPlayer = null; playerFor = null; };
  ctx.cleanups.push(unmountPlayer);

  const load = async () => {
    let m;
    try {
      m = (await api(`/api/matches/${id}`)).match;
    } catch (err) {
      if (err.status === 404) return ctx.render(emptyState("Match not found", "It may have been removed or the link is wrong."));
      throw err;
    }
    if (!ctx.current()) return m;
    ctx.setTitle(`${m.home.short_name} v ${m.away.short_name}`);
    if (!shell || !ctx.main.contains(shell)) {
      ctx.render(html`<div id="match-page" class="intro"><div id="m-header"></div>
        <div class="tabs match-tabs" role="tablist" aria-label="Match sections">
          ${TABS.map(([k, label]) => html`<button type="button" class="tab" role="tab" data-tab="${k}">${label}</button>`)}
        </div><div id="m-panel" role="tabpanel"></div></div>`);
      shell = ctx.main.querySelector("#match-page");
      // Entrance motion plays once; later score updates swap the header without replaying it.
      const intro = setTimeout(() => shell.classList.remove("intro"), 2200);
      ctx.cleanups.push(() => clearTimeout(intro));
      shell.querySelector(".tabs").addEventListener("click", (e) => {
        const b = e.target.closest("[data-tab]");
        if (!b || b.dataset.tab === tab) return;
        tab = b.dataset.tab;
        enterPanel = true;
        history.replaceState(null, "", `${location.pathname}${tab === "overview" ? "" : `?tab=${tab}`}`);
        load();
      });
    }
    shell.querySelector("#m-header").innerHTML = String(header(m));
    shell.querySelectorAll("[data-tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === tab)));
    const panelEl = shell.querySelector("#m-panel");

    if (tab === "stream") {
      // Keep a running player; remount only when the match moves between live/finished.
      const phase = m.status_group === "live" ? "live" : m.status;
      if (playerFor !== phase) {
        unmountPlayer();
        playerFor = phase;
        panelEl.innerHTML = '<div class="player-placeholder"><div><h3>Loading stream player…</h3></div></div>';
        stopPlayer = await mountPlayer(panelEl, m);
      }
      return m;
    }
    unmountPlayer();
    let details = null;
    if (DETAIL_TABS.has(tab)) {
      try {
        details = await api(`/api/matches/${id}/details`);
      } catch { /* show the "not available" state instead */ }
    }
    let panel;
    if (tab === "overview") panel = overview(m, details);
    else if (tab === "lineups") panel = lineups(details, m);
    else if (tab === "statistics") panel = statistics(details, m);
    else panel = commentary(details, m);
    if (!ctx.current() || tab === "stream") return m;
    const credit = tab !== "overview" && details && (tab !== "commentary" || details.commentary.length);
    panelEl.innerHTML = String(panel) + (credit ? String(sourceNote(details)) : "");
    applyStatWidths(panelEl);
    if (enterPanel) {
      enterPanel = false;
      panelEl.classList.remove("panel-enter");
      void panelEl.offsetWidth; // restart the entrance
      panelEl.classList.add("panel-enter");
    }
    return m;
  };

  const m = await load();
  if (m && (m.status_group === "live" || m.status === "SCHEDULED")) {
    ctx.live(load, { filter: (c) => String(c.id) === String(id) });
  }
}
