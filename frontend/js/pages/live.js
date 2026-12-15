// LOAD_LIVE_MATCHES (blueprint 3.3)
import { api } from "../api.js";
import { emptyState, groupedByCompetition, html, matchList, pageScarf, relativeAgo, sectionStrip } from "../ui.js";

export default async function live(ctx) {
  let first = true; // the banner knits in once, not on every live refresh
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
          ${sectionStrip("Upcoming fixtures", { cls: "strip-b", link: "/fixtures", linkText: "All fixtures", attrs: "data-link" })}
          ${up.matches.length ? matchList(up.matches) : emptyState("No upcoming fixtures loaded")}
        </section>`;
    }
    ctx.render(html`
      ${pageScarf("Live", html`<span class="live-indicator"><span class="on">Live updates on</span><span class="off">Refreshing every 30 seconds</span></span>${d.meta.last_success ? html` · data updated ${relativeAgo(d.meta.last_success)}` : ""}`, { lead: html`<span class="live-dot"></span>`, cls: first ? "" : "no-intro" })}
      <div class="list-body">${body}</div>`);
    first = false;
  };
  await load();
  ctx.live(load);
}
