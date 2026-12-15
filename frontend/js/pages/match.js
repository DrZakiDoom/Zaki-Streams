// OPEN_MATCH (blueprint 4.1), overview (4.2), lineups (4.3), statistics (4.4)
// and stream availability (5.1/5.2).
import { api } from "../api.js";
import { countdownText, crest, emptyState, fmtFull, html, relativeAgo, statusChip, statusLabel } from "../ui.js";
import { applyStatWidths, commentary, highlights, lineups, sourceNote, statistics, timeline } from "./match-details.js";
import { mountPlayer, streamPlaceholder } from "./player.js";

const TABS = [["overview", "Overview"], ["stream", "Stream"], ["lineups", "Lineups"], ["statistics", "Statistics"], ["commentary", "Commentary"]];
const DETAIL_TABS = new Set(["overview", "lineups", "statistics", "commentary"]);

function hasScore(m) { return m.score.home !== null && m.score.home !== undefined; }

function header(m) {
  const centre = hasScore(m) && m.status !== "SCHEDULED"
    ? html`<div class="hero-score">${m.score.home}<span class="sep">-</span>${m.score.away}</div>`
    : html`<div><div class="hero-score">vs</div>${m.status === "SCHEDULED" ? html`<div class="countdown" data-countdown="${m.kickoff}">${countdownText(m.kickoff)}</div>` : ""}</div>`;
  const team = (t) => html`<div class="hero-team">${crest(t.logo, t.name, "crest crest-lg")}<span>${t.name}</span></div>`;
  return html`
    <section class="card match-hero ${m.status_group === "live" ? "is-live" : ""}" data-match-id="${m.id}">
      <a class="comp-line" href="/competitions/${m.competition.id}" data-link>${crest(m.competition.logo, m.competition.name, "crest crest-sm")}${m.competition.name}${m.matchday ? ` · Matchday ${m.matchday}` : ""}</a>
      <div class="match-hero-grid">${team(m.home)}${centre}${team(m.away)}</div>
      <div>${statusChip(m)}</div>
      ${m.score.pen_home !== null && m.score.pen_home !== undefined ? html`<p class="muted">Penalties ${m.score.pen_home}-${m.score.pen_away}</p>` : ""}
    </section>`;
}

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
      <div class="section-head"><h2>Timeline</h2></div>
      ${timeline(details, m)}
      ${details && details.available.events === true ? sourceNote(details) : ""}
    </section>
    <section class="section">
      <div class="section-head"><h2>Match information</h2></div>
      <dl class="info-grid">${items.map(([k, v]) => html`<div class="card info-item"><dt>${k}</dt><dd>${v}</dd></div>`)}</dl>
    </section>`;
}

export default async function match(ctx) {
  const id = ctx.params[0];
  let tab = TABS.some(([k]) => k === ctx.query.get("tab")) ? ctx.query.get("tab") : "overview";
  let shell = null;        // page frame, built once so the player survives score updates
  let playerFor = null;    // status the player was mounted for
  let stopPlayer = null;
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
      ctx.render(html`<div id="match-page"><div id="m-header"></div>
        <div class="tabs" role="tablist">
          ${TABS.map(([k, label]) => html`<button class="tab" role="tab" data-tab="${k}">${label}</button>`)}
        </div><div id="m-panel" role="tabpanel"></div></div>`);
      shell = ctx.main.querySelector("#match-page");
      shell.querySelector(".tabs").addEventListener("click", (e) => {
        const b = e.target.closest("[data-tab]");
        if (!b || b.dataset.tab === tab) return;
        tab = b.dataset.tab;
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
        if (m.status_group === "live" || m.status === "COMPLETED") {
          panelEl.innerHTML = '<div class="player-placeholder"><div><h3>Checking authorised streams…</h3></div></div>';
          stopPlayer = await mountPlayer(panelEl, m);
        } else {
          panelEl.innerHTML = String(streamPlaceholder(m));
        }
      } else if (m.status === "SCHEDULED") {
        panelEl.innerHTML = String(streamPlaceholder(m));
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
    return m;
  };

  const m = await load();
  if (m && (m.status_group === "live" || m.status === "SCHEDULED")) {
    ctx.live(load, { filter: (c) => String(c.id) === String(id) });
  }
}
