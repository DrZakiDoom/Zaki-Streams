// Shared pieces for league tables and top scorers (blueprint 7.2 / 7.3).
import { crest, emptyState, html, relativeAgo, standingsTable } from "../ui.js";

export function tablesNote(comp, season) {
  const parts = [];
  if (season) parts.push(`Season ${season}`);
  if (comp && comp.tables_updated) parts.push(`updated ${relativeAgo(comp.tables_updated)}`);
  return parts.length ? html`<p class="muted table-note">${parts.join(" · ")}</p>` : "";
}

export function standingsView(data, opts = {}) {
  if (!data.groups.length) {
    if (data.competition && data.competition.has_table === false) {
      return emptyState("No league table", "football-data.org doesn't provide a table for this competition on the current plan, or it's being played as a knock-out.");
    }
    return emptyState("Table not loaded yet", "It appears here once it has been fetched from football-data.org.");
  }
  return html`
    ${opts.note === false ? "" : tablesNote(data.competition, data.season)}
    <div class="tables ${data.groups.length > 1 ? "tables-groups" : ""}">
      ${data.groups.map((g) => standingsTable(g, opts))}
    </div>`;
}

export function scorersView(data) {
  if (!data.scorers.length) {
    if (data.competition && data.competition.has_scorers === false) {
      return emptyState("No top scorers list", "football-data.org doesn't provide scorers for this competition on the current plan.");
    }
    return emptyState("Top scorers not loaded yet");
  }
  const hasAssists = data.scorers.some((s) => s.assists !== null && s.assists !== undefined);
  return html`
    ${tablesNote(data.competition, data.season)}
    <div class="table-wrap">
      <table class="standings scorers">
        <thead><tr>
          <th scope="col" class="num">#</th>
          <th scope="col" class="team-col">Player</th>
          <th scope="col" class="opt">Team</th>
          <th scope="col" class="num opt"><abbr title="Matches played">P</abbr></th>
          ${hasAssists ? html`<th scope="col" class="num"><abbr title="Assists">A</abbr></th>` : ""}
          <th scope="col" class="num opt2"><abbr title="Penalty goals">Pen</abbr></th>
          <th scope="col" class="num pts">Goals</th>
        </tr></thead>
        <tbody>
          ${data.scorers.map((s) => html`
            <tr>
              <td class="num pos">${s.rank}</td>
              <th scope="row" class="team-col"><span class="scorer-name">${s.player.name}</span>${s.player.nationality ? html`<span class="sub">${s.player.nationality}</span>` : ""}</th>
              <td class="opt">${s.team ? html`<span class="scorer-team">${crest(s.team.logo, s.team.name, "crest crest-sm")}${s.team.short_name}</span>` : ""}</td>
              <td class="num opt">${s.played ?? ""}</td>
              ${hasAssists ? html`<td class="num">${s.assists ?? "–"}</td>` : ""}
              <td class="num opt2">${s.penalties ?? "–"}</td>
              <td class="num pts">${s.goals ?? ""}</td>
            </tr>`)}
        </tbody>
      </table>
    </div>`;
}
