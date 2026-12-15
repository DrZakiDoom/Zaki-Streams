// Shared filter bar for Fixtures and Results (blueprint 3.4, 3.5, Part 9 FILTER_MATCHES).
import { api } from "../api.js";
import { debounce, errorState, html, skeleton } from "../ui.js";

let competitionsCache = null;
async function competitionOptions() {
  if (!competitionsCache) competitionsCache = api("/api/competitions").then((d) => d.competitions).catch(() => []);
  return competitionsCache;
}

/**
 * Renders the page heading, filter bar and a results container, then calls
 * `fetchAndRender(filters)` whenever a filter changes. Filters live in the URL.
 */
export async function filterPage(ctx, { title, intro, dateLabel, fetchAndRender }) {
  const comps = await competitionOptions();
  const q = ctx.query;
  const state = { date: q.get("date") || "", competition: q.get("competition") || "", team: q.get("team") || "" };

  ctx.render(html`
    <div class="page-head"><div><h1>${title}</h1><p class="muted">${intro}</p></div></div>
    <form class="filters card" id="filters" role="search">
      <label class="field">${dateLabel}<input type="date" name="date" value="${state.date}"></label>
      <label class="field">Competition
        <select name="competition">
          <option value="">All competitions</option>
          ${comps.map((c) => html`<option value="${c.id}" ${String(c.id) === state.competition ? html`selected` : ""}>${c.name}</option>`)}
        </select>
      </label>
      <label class="field">Team<input type="search" name="team" placeholder="Search a team" maxlength="60" value="${state.team}"></label>
      <div class="field"><span>&nbsp;</span><button type="reset" class="btn">Clear</button></div>
    </form>
    <div id="results" aria-live="polite"></div>`);
  if (!ctx.current()) return;

  const form = ctx.main.querySelector("#filters");
  const out = ctx.main.querySelector("#results");

  // quiet = background refresh: keep the current list on screen instead of a skeleton
  const run = async (quiet = false) => {
    const qs = new URLSearchParams(Object.entries(state).filter(([, v]) => v));
    history.replaceState(null, "", location.pathname + (qs.toString() ? `?${qs}` : ""));
    if (!quiet) out.innerHTML = String(skeleton(4));
    try {
      const content = await fetchAndRender({ ...state });
      if (ctx.current()) out.innerHTML = String(content);
    } catch (err) {
      if (ctx.current()) out.innerHTML = String(errorState(err));
    }
  };

  form.addEventListener("submit", (e) => e.preventDefault());
  form.addEventListener("change", (e) => {
    if (e.target.name === "team") return;
    state[e.target.name] = e.target.value;
    run();
  });
  form.querySelector("[name=team]").addEventListener("input", debounce((e) => { state.team = e.target.value.trim(); run(); }, 350));
  form.addEventListener("reset", () => {
    Object.keys(state).forEach((k) => { state[k] = ""; });
    setTimeout(run, 0);
  });
  await run();
  return run;
}
