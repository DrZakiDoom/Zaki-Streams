// SEARCH_WEBSITE (blueprint Part 9)
import { api } from "../api.js";
import { crest, debounce, emptyState, errorState, html, matchList } from "../ui.js";

export default async function search(ctx) {
  const initial = ctx.query.get("q") || "";
  ctx.render(html`
    <div class="page-head"><div><h1>Search</h1><p class="muted">Find matches, teams and competitions.</p></div></div>
    <form role="search" id="search-form">
      <label class="visually-hidden" for="q">Search</label>
      <input class="search-input" id="q" type="search" name="q" placeholder="e.g. Arsenal, Serie A, Bayern" maxlength="60" autocomplete="off" value="${initial}">
    </form>
    <div id="search-results" class="search-results" aria-live="polite"></div>`);
  if (!ctx.current()) return;

  const input = ctx.main.querySelector("#q");
  const out = ctx.main.querySelector("#search-results");

  const run = async (q) => {
    history.replaceState(null, "", q ? `/search?q=${encodeURIComponent(q)}` : "/search");
    if (q.length < 2) {
      out.innerHTML = String(html`<p class="muted section">Type at least 2 characters to search.</p>`);
      return;
    }
    try {
      const d = await api("/api/search", { q });
      if (!ctx.current() || input.value.trim() !== q) return;
      const r = d.results;
      if (!r.teams.length && !r.competitions.length && !r.matches.length) {
        out.innerHTML = String(html`<div class="section">${emptyState("No results found", `Nothing matches "${q}".`)}</div>`);
        return;
      }
      out.innerHTML = String(html`
        ${r.matches.length ? html`<h2>Matches</h2>${matchList(r.matches)}` : ""}
        ${r.teams.length ? html`<h2>Teams</h2><div class="result-list">${r.teams.map((t) => html`
          <a class="card result-item" href="/fixtures?team=${encodeURIComponent(t.name)}" data-link>${crest(t.logo, t.name)}<strong>${t.name}</strong><span class="muted">See fixtures</span></a>`)}</div>` : ""}
        ${r.competitions.length ? html`<h2>Competitions</h2><div class="result-list">${r.competitions.map((c) => html`
          <a class="card result-item" href="/competitions/${c.id}" data-link>${crest(c.logo, c.name)}<strong>${c.name}</strong><span class="muted">${c.country || ""}</span></a>`)}</div>` : ""}`);
    } catch (err) {
      if (ctx.current()) out.innerHTML = String(errorState(err));
    }
  };

  ctx.main.querySelector("#search-form").addEventListener("submit", (e) => { e.preventDefault(); run(input.value.trim()); });
  input.addEventListener("input", debounce(() => run(input.value.trim()), 300));
  input.focus();
  await run(initial.trim());
}
