// LOAD_COMPETITIONS (blueprint 7.1)
import { api } from "../api.js";
import { crest, emptyState, html, pageScarf } from "../ui.js";

export default async function competitions(ctx) {
  const d = await api("/api/competitions");
  ctx.render(html`
    ${pageScarf("Competitions", "Leagues and cups with matches in the current data window.")}
    ${d.competitions.length ? html`
      <ul class="patches patches-lg">
        ${d.competitions.map((c) => html`
          <li><a class="patch" href="/competitions/${c.id}" data-link>
            ${crest(c.logo, c.name)}
            <span class="patch-text">
              <strong>${c.name}</strong>
              <span class="muted">${c.country || ""}${c.season ? ` · ${c.season}` : ""}</span>
            </span>
            ${c.featured ? html`<span class="patch-tag">Featured</span>` : ""}
          </a></li>`)}
      </ul>` : emptyState("No competitions yet", "Competitions appear once match data has been loaded from football-data.org.")}`);
}
