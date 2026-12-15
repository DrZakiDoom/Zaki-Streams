// LOAD_LIVE_MATCHES (blueprint 3.3)
import { api } from "../api.js";
import { emptyState, groupedByCompetition, html, matchList, relativeAgo } from "../ui.js";

export default async function live(ctx) {
  const load = async () => {
    const d = await api("/api/matches", { group: "live" });
    let body;
    if (d.matches.length) {
      body = groupedByCompetition(d.matches);
    } else {
      const up = await api("/api/matches", { group: "upcoming", from: new Date().toISOString(), to: new Date(Date.now() + 7 * 864e5).toISOString(), limit: 10 });
      body = html`
        ${emptyState("No live football matches", "Nothing is being played right now.")}
        <section class="section">
          <div class="section-head"><h2>Upcoming fixtures</h2><a href="/fixtures" data-link>All fixtures</a></div>
          ${up.matches.length ? matchList(up.matches, { countdown: true }) : emptyState("No upcoming fixtures loaded")}
        </section>`;
    }
    ctx.render(html`
      <div class="page-head">
        <div><h1><span class="live-dot"></span> Live</h1>
        <p class="muted"><span class="live-indicator"><span class="on">Live updates on</span><span class="off">Refreshing every 30 seconds</span></span>${d.meta.last_success ? html` · data updated ${relativeAgo(d.meta.last_success)}` : ""}</p></div>
      </div>
      ${body}`);
  };
  await load();
  ctx.live(load);
}
