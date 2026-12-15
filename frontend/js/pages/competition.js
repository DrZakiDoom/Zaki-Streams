// OPEN_COMPETITION (blueprint 7.2): overview, fixtures, results, standings, teams, top scorers.
import { api } from "../api.js";
import { crest, emptyState, errorState, groupedByDay, html, pageScarf, sectionStrip, skeleton } from "../ui.js";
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
        ${live.matches.length ? html`<section class="section">${sectionStrip("Live now", { lead: html`<span class="live-dot"></span>` })}${groupedByDay(live.matches)}</section>` : ""}
        <section class="section">
          ${sectionStrip("Coming up", { cls: "strip-b", link: "?tab=fixtures", linkText: "All fixtures", attrs: 'data-tab-link="fixtures"' })}
          ${upcoming.matches.length ? groupedByDay(upcoming.matches) : emptyState("No fixtures in the next 7 days")}
        </section>
        <section class="section">
          ${sectionStrip("Latest results", { cls: "strip-c", link: "?tab=results", linkText: "All results", attrs: 'data-tab-link="results"' })}
          ${recent.matches.length ? groupedByDay(recent.matches) : emptyState("No results loaded yet")}
        </section>
      </div>
      <aside class="section">
        <div class="sidebar-table">
          ${sectionStrip("Table", table.groups.length ? { link: "?tab=standings", linkText: "Full table", attrs: 'data-tab-link="standings"' } : {})}
          ${table.groups.length === 1 ? standingsView(table, { limit: 8, note: false }) : standingsView(table, { limit: 4, note: false })}
        </div>
      </aside>
    </div>`;
}

async function teams(id) {
  const d = await api(`/api/competitions/${id}/teams`);
  if (!d.teams.length) return emptyState("No teams loaded yet");
  return html`<ul class="patches patches-lg">${d.teams.map((t) => html`
    <li><a class="patch" href="/fixtures?team=${encodeURIComponent(t.name)}" data-link>
      ${crest(t.logo, t.name)}<span class="patch-text"><strong>${t.name}</strong><span class="muted">See fixtures</span></span>
    </a></li>`)}</ul>`;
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
    ${pageScarf(comp.name, `${comp.country || ""}${comp.season ? ` · Season ${comp.season}` : ""}`, { side: crest(comp.logo, comp.name, "crest ps-crest") })}
    <div class="tabs match-tabs" role="tablist" aria-label="Competition sections">
      ${TABS.map(([k, label]) => html`<button type="button" class="tab" role="tab" data-tab="${k}" aria-selected="${k === tab}">${label}</button>`)}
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
        content = d.matches.length ? groupedByDay(d.matches) : emptyState("No upcoming fixtures loaded");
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
