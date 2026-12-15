// Standings page: pick a competition, see its table (blueprint 7.3).
import { api } from "../api.js";
import { crest, emptyState, errorState, html, skeleton } from "../ui.js";
import { standingsView } from "./tables.js";

export default async function standings(ctx) {
  const all = (await api("/api/competitions")).competitions;
  const comps = all.filter((c) => c.has_table !== false);
  if (!comps.length) {
    return ctx.render(html`
      <div class="page-head"><div><h1>Standings</h1></div></div>
      ${emptyState("No league tables yet", "Tables appear once competitions and their standings have been loaded from football-data.org.")}`);
  }
  const wanted = Number(ctx.query.get("competition"));
  let current = comps.find((c) => c.id === wanted) || comps.find((c) => c.featured) || comps[0];

  ctx.render(html`
    <div class="page-head"><div><h1>Standings</h1><p class="muted">Official positions as published by the data provider.</p></div></div>
    <div class="chip-tabs" role="tablist" aria-label="Competition">
      ${comps.map((c) => html`<button type="button" class="chip-tab" role="tab" data-comp="${c.id}" aria-selected="${c.id === current.id}">${crest(c.logo, c.name, "crest crest-sm")}${c.name}</button>`)}
    </div>
    <div id="table-panel" role="tabpanel"></div>`);
  if (!ctx.current()) return;
  const panel = ctx.main.querySelector("#table-panel");

  const load = async (quiet = false) => {
    if (!quiet) panel.innerHTML = String(skeleton(6));
    try {
      const d = await api(`/api/competitions/${current.id}/standings`);
      if (!ctx.current()) return;
      panel.innerHTML = String(html`
        <div class="section-head table-head"><h2>${crest(current.logo, current.name, "crest crest-sm")} ${current.name}</h2>
          <a href="/competitions/${current.id}" data-link>Fixtures &amp; results</a></div>
        ${standingsView(d)}`);
    } catch (err) {
      if (ctx.current()) panel.innerHTML = String(errorState(err));
    }
  };

  ctx.main.querySelector(".chip-tabs").addEventListener("click", (e) => {
    const b = e.target.closest("[data-comp]");
    if (!b || Number(b.dataset.comp) === current.id) return;
    current = comps.find((c) => c.id === Number(b.dataset.comp));
    ctx.main.querySelectorAll("[data-comp]").forEach((x) => x.setAttribute("aria-selected", String(x === b)));
    history.replaceState(null, "", `/standings?competition=${current.id}`);
    load();
  });
  await load();
  ctx.live(() => load(true), { fallbackMs: 300000, filter: () => false, standings: (id) => id === current.id });
}
