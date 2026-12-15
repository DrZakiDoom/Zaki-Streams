// OPEN_COMPETITION (blueprint 7.2): overview, fixtures, results, standings, teams, top scorers.
import { api } from "../api.js";
import { crest, emptyState, errorState, groupedByDay, html, skeleton } from "../ui.js";
import { scorersView, standingsView } from "./tables.js";

const TABS = [
  ["overview", "Overview"], ["fixtures", "Fixtures"], ["results", "Results"],
  ["standings", "Standings"], ["teams", "Teams"], ["scorers", "Top scorers"],
];
const DAY = 864e5;

async function overview(id) {
  const [table, recent, upcoming] = await Promise.all([
    api(`/api/competitions/${id}/standings`),
    api("/api/matches", { competition: id, group: "results", order: "desc", limit: 6 }),
    api("/api/matches", { competition: id, group: "upcoming", from: new Date().toISOString(), to: new Date(Date.now() + 7 * DAY).toISOString(), limit: 6 }),
  ]);
  const live = await api("/api/matches", { competition: id, group: "live" });
  return html`
    <div class="layout-2 layout-flush">
      <div>
        ${live.matches.length ? html`<section class="section"><div class="section-head"><h2><span class="live-dot"></span>Live now</h2></div>${groupedByDay(live.matches)}</section>` : ""}
        <section class="section">
          <div class="section-head"><h2>Coming up</h2><a href="?tab=fixtures" data-tab-link="fixtures">All fixtures</a></div>
          ${upcoming.matches.length ? groupedByDay(upcoming.matches, { countdown: true }) : emptyState("No fixtures in the next 7 days")}
        </section>
        <section class="section">
          <div class="section-head"><h2>Latest results</h2><a href="?tab=results" data-tab-link="results">All results</a></div>
          ${recent.matches.length ? groupedByDay(recent.matches) : emptyState("No results loaded yet")}
        </section>
      </div>
      <aside class="section">
        <div class="card sidebar-table">
          <div class="section-head"><h2>Table</h2>${table.groups.length ? html`<a href="?tab=standings" data-tab-link="standings">Full table</a>` : ""}</div>
          ${table.groups.length === 1 ? standingsView(table, { limit: 8, note: false }) : standingsView(table, { limit: 4, note: false })}
        </div>
      </aside>
    </div>`;
}

async function teams(id) {
  const d = await api(`/api/competitions/${id}/teams`);
  if (!d.teams.length) return emptyState("No teams loaded yet");
  return html`<div class="comp-grid">${d.teams.map((t) => html`
    <a class="card comp-card" href="/fixtures?team=${encodeURIComponent(t.name)}" data-link>
      ${crest(t.logo, t.name)}<div><strong>${t.name}</strong><div class="muted">See fixtures</div></div>
    </a>`)}</div>`;
}

export default async function competition(ctx) {
  const id = ctx.params[0];
  let comp;
  try {
    comp = (await api(`/api/competitions/${id}`)).competition;
  } catch (err) {
    if (err.status === 404) return ctx.render(emptyState("Competition not found"));
    throw err;
  }
  ctx.setTitle(comp.name);
  let tab = TABS.some(([k]) => k === ctx.query.get("tab")) ? ctx.query.get("tab") : "overview";

  ctx.render(html`<div id="competition-page">
    <section class="card match-hero">
      ${crest(comp.logo, comp.name, "crest crest-lg")}
      <h1>${comp.name}</h1>
      <p class="muted">${comp.country || ""}${comp.season ? ` · Season ${comp.season}` : ""}</p>
    </section>
    <div class="tabs" role="tablist">
      ${TABS.map(([k, label]) => html`<button class="tab" role="tab" data-tab="${k}" aria-selected="${k === tab}">${label}</button>`)}
    </div>
    <div id="tab-panel" role="tabpanel"></div></div>`);
  if (!ctx.current()) return;

  const page = ctx.main.querySelector("#competition-page");
  const panel = page.querySelector("#tab-panel");
  const show = async (key, quiet = false) => {
    tab = key;
    ctx.main.querySelectorAll("[data-tab]").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === key)));
    history.replaceState(null, "", `${location.pathname}${key === "overview" ? "" : `?tab=${key}`}`);
    if (!quiet) panel.innerHTML = String(skeleton(3));
    try {
      let content;
      if (key === "overview") {
        content = await overview(id);
      } else if (key === "fixtures") {
        const d = await api("/api/matches", { competition: id, group: "upcoming", from: new Date().toISOString(), to: new Date(Date.now() + 14 * DAY).toISOString() });
        content = d.matches.length ? groupedByDay(d.matches, { countdown: true }) : emptyState("No upcoming fixtures loaded");
      } else if (key === "results") {
        const d = await api("/api/matches", { competition: id, group: "results", order: "desc", limit: 50 });
        content = d.matches.length ? groupedByDay(d.matches) : emptyState("No results loaded yet");
      } else if (key === "standings") {
        content = standingsView(await api(`/api/competitions/${id}/standings`));
      } else if (key === "scorers") {
        content = scorersView(await api(`/api/competitions/${id}/scorers`));
      } else {
        content = await teams(id);
      }
      if (ctx.current() && tab === key) panel.innerHTML = String(content);
    } catch (err) {
      if (ctx.current() && tab === key) panel.innerHTML = String(errorState(err));
    }
  };
  page.addEventListener("click", (e) => {
    const b = e.target.closest("[data-tab], [data-tab-link]");
    if (!b) return;
    e.preventDefault();
    const key = b.dataset.tab || b.dataset.tabLink;
    if (key !== tab) show(key);
  });
  await show(tab);
  ctx.live(() => show(tab, true), {
    fallbackMs: 60000,
    filter: (c) => String(c.competition_id) === String(id),
    standings: (cid) => String(cid) === String(id) && ["overview", "standings", "scorers", "teams"].includes(tab),
  });
}
