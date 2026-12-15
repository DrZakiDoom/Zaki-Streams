// LOAD_COMPETITIONS (blueprint 7.1)
import { api } from "../api.js";
import { crest, emptyState, html } from "../ui.js";

export default async function competitions(ctx) {
  const d = await api("/api/competitions");
  ctx.render(html`
    <div class="page-head"><div><h1>Competitions</h1><p class="muted">Leagues and cups with matches in the current data window.</p></div></div>
    ${d.competitions.length ? html`
      <div class="comp-grid">
        ${d.competitions.map((c) => html`
          <a class="card comp-card" href="/competitions/${c.id}" data-link>
            ${crest(c.logo, c.name)}
            <div>
              <strong>${c.name}</strong>
              <div class="muted">${c.country || ""}${c.season ? ` · ${c.season}` : ""}</div>
              ${c.featured ? html`<span class="chip">Featured</span>` : ""}
            </div>
          </a>`)}
      </div>` : emptyState("No competitions yet", "Competitions appear once match data has been loaded from football-data.org.")}`);
}
