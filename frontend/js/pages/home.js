// LOAD_HOMEPAGE (blueprint 3.2)
import { api } from "../api.js";
import { crest, emptyState, html, matchList } from "../ui.js";

export default async function home(ctx) {
  const load = async () => {
    const d = await api("/api/home");
    const notConnected = d.meta.api_status === "not_configured";
    ctx.render(html`
      <section class="hero">
        <h1>These football streams are only reserved for the GILL HOUSEHOLD</h1>
        <div class="hero-stats">
          <div class="stat"><strong>${d.live.length}</strong><span>Live now</span></div>
          <div class="stat"><strong>${d.upcoming.length}</strong><span>Coming up</span></div>
          <div class="stat"><strong>${d.competitions.length}</strong><span>Featured competitions</span></div>
        </div>
      </section>

      <div class="layout-2">
        <div>
          <section class="section">
            <div class="section-head"><h2><span class="live-dot"></span>Live now</h2><a href="/live" data-link>All live</a></div>
            ${d.live.length ? matchList(d.live) : emptyState("No live matches right now",
              notConnected ? "Scores appear here once football data is connected." : "Check the upcoming fixtures below.")}
          </section>

          <section class="section">
            <div class="section-head"><h2>Upcoming</h2><a href="/fixtures" data-link>All fixtures</a></div>
            ${d.upcoming.length ? matchList(d.upcoming, { countdown: true }) : emptyState("No upcoming fixtures loaded")}
          </section>

          <section class="section">
            <div class="section-head"><h2>Recent results</h2><a href="/results" data-link>All results</a></div>
            ${d.recent.length ? matchList(d.recent) : emptyState("No results loaded yet")}
          </section>
        </div>

        <aside class="sidebar section">
          <div class="card">
            <div class="section-head"><h2>Featured competitions</h2><a href="/competitions" data-link>All</a></div>
            ${d.competitions.length ? html`
              <ul class="comp-list">
                ${d.competitions.map((c) => html`
                  <li><a href="/competitions/${c.id}" data-link>${crest(c.logo, c.name, "crest crest-sm")}<span>${c.name}</span></a></li>`)}
              </ul>` : html`<p class="muted">Competitions appear once match data has been loaded.</p>`}
          </div>
        </aside>
      </div>`);
  };
  await load();
  ctx.live(load);
}
