// LOAD_FIXTURES (blueprint 3.4)
import { api } from "../api.js";
import { emptyState, groupedByDay, localDayRange, todayInput } from "../ui.js";
import { filterPage } from "./filters.js";

export default async function fixtures(ctx) {
  const run = await filterPage(ctx, {
    title: "Fixtures",
    intro: "Kick-off times are shown in your local time zone.",
    dateLabel: "Date (blank = next 7 days)",
    async fetchAndRender(f) {
      const params = { competition: f.competition, team: f.team, limit: 200 };
      if (f.date) {
        Object.assign(params, localDayRange(f.date)); // a chosen day shows every match on it
      } else {
        Object.assign(params, localDayRange(todayInput(), 7), { group: "upcoming" });
      }
      const d = await api("/api/matches", params);
      if (!d.matches.length) return emptyState("No fixtures found", "Try another date or clear the filters.");
      return groupedByDay(d.matches, { countdown: !f.date });
    },
  });
  if (run) ctx.live(() => run(true), { fallbackMs: 60000 });
}
