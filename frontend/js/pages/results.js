// LOAD_RESULTS (blueprint 3.5)
import { api } from "../api.js";
import { emptyState, groupedByDay, localDayRange } from "../ui.js";
import { filterPage } from "./filters.js";

export default async function results(ctx) {
  await filterPage(ctx, {
    title: "Results",
    intro: "Final scores, most recent first.",
    dateLabel: "Date (blank = latest)",
    async fetchAndRender(f) {
      const params = { group: "results", order: "desc", competition: f.competition, team: f.team, limit: 100 };
      if (f.date) Object.assign(params, localDayRange(f.date));
      const d = await api("/api/matches", params);
      if (!d.matches.length) return emptyState("No results found", "Try another date or clear the filters.");
      return groupedByDay(d.matches);
    },
  });
}
