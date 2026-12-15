// Reusable UI components. Everything interpolated through `html` is escaped
// unless wrapped in raw(), so API text can never inject markup.

class Raw { constructor(s) { this.s = s; } toString() { return this.s; } }
export const raw = (s) => new Raw(s);

const ESC = { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" };
export const escapeHtml = (s) => String(s).replace(/[&<>"']/g, (c) => ESC[c]);

function fmt(v) {
  if (v === null || v === undefined || v === false) return "";
  if (v instanceof Raw) return v.s;
  if (Array.isArray(v)) return v.map(fmt).join("");
  return escapeHtml(v);
}

export function html(strings, ...values) {
  let out = "";
  strings.forEach((s, i) => { out += s + (i < values.length ? fmt(values[i]) : ""); });
  return raw(out);
}

// ---------- formatting ----------
const timeFmt = new Intl.DateTimeFormat(undefined, { hour: "2-digit", minute: "2-digit" });
const dayFmt = new Intl.DateTimeFormat(undefined, { weekday: "short", day: "numeric", month: "short" });
const fullFmt = new Intl.DateTimeFormat(undefined, { weekday: "long", day: "numeric", month: "long", year: "numeric", hour: "2-digit", minute: "2-digit" });

export const fmtTime = (iso) => timeFmt.format(new Date(iso));
export const fmtDay = (iso) => dayFmt.format(new Date(iso));
export const fmtFull = (iso) => fullFmt.format(new Date(iso));

export function isToday(iso) {
  const d = new Date(iso), n = new Date();
  return d.getFullYear() === n.getFullYear() && d.getMonth() === n.getMonth() && d.getDate() === n.getDate();
}

export function relativeAgo(iso) {
  if (!iso) return "never";
  const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
  return fmtDay(iso);
}

export function countdownText(iso) {
  const ms = new Date(iso).getTime() - Date.now();
  if (ms <= 0) return "Kick-off due";
  const m = Math.floor(ms / 60000), d = Math.floor(m / 1440), h = Math.floor((m % 1440) / 60), mm = m % 60;
  if (d > 0) return `in ${d}d ${h}h`;
  if (h > 0) return `in ${h}h ${mm}m`;
  const s = Math.floor((ms % 60000) / 1000);
  return `in ${mm}m ${String(s).padStart(2, "0")}s`;
}

/** Local calendar day -> UTC ISO range, so the server filters in the user's timezone. */
export function localDayRange(yyyyMmDd, days = 1) {
  const [y, m, d] = yyyyMmDd.split("-").map(Number);
  const from = new Date(y, m - 1, d);
  const to = new Date(y, m - 1, d + days);
  return { from: from.toISOString(), to: to.toISOString() };
}

export function todayInput(offsetDays = 0) {
  const d = new Date();
  d.setDate(d.getDate() + offsetDays);
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
}

// ---------- status ----------
const STATUS_LABEL = {
  SCHEDULED: "Scheduled", LIVE: "Live", HALFTIME: "Half-time", SECOND_HALF: "2nd half",
  EXTRA_TIME: "Extra time", PENALTIES: "Penalties", COMPLETED: "FT", POSTPONED: "Postponed",
  CANCELLED: "Cancelled", SUSPENDED: "Suspended",
};
export const statusLabel = (s) => STATUS_LABEL[s] || s;

export function statusChip(m) {
  if (m.status_group === "live") {
    const label = m.minute && m.status === "LIVE" ? `${m.minute}'` : statusLabel(m.status);
    return html`<span class="chip chip-live"><span class="live-dot"></span>${label}</span>`;
  }
  if (m.status === "COMPLETED") return html`<span class="chip chip-done">Full time</span>`;
  if (["POSTPONED", "CANCELLED", "SUSPENDED"].includes(m.status)) return html`<span class="chip chip-warn">${statusLabel(m.status)}</span>`;
  return html`<span class="chip">${statusLabel(m.status)}</span>`;
}

// ---------- components ----------
export function crest(url, name, cls = "crest") {
  const initials = (name || "?").split(/\s+/).map((w) => w[0]).join("").slice(0, 3).toUpperCase();
  if (!url) return html`<span class="${cls} crest-fallback" aria-hidden="true">${initials}</span>`;
  return html`<img class="${cls}" src="${url}" alt="" loading="lazy" decoding="async" data-fallback="${initials}">`;
}

function team(t, side) {
  const name = t.short_name || t.name;
  const inner = side === "home"
    ? html`<span class="team-name" title="${t.name}">${name}</span>${crest(t.logo, t.name)}`
    : html`${crest(t.logo, t.name)}<span class="team-name" title="${t.name}">${name}</span>`;
  return html`<div class="team ${side}">${inner}</div>`;
}

export function scoreText(m) {
  const s = m.score;
  if (s.home === null || s.home === undefined) return null;
  return `${s.home} - ${s.away}`;
}

function centre(m, { countdown }) {
  const st = scoreText(m);
  if (m.status_group === "live" || m.status === "COMPLETED") {
    const pens = m.score.pen_home !== null && m.score.pen_home !== undefined
      ? html`<span class="sub">pens ${m.score.pen_home}-${m.score.pen_away}</span>` : "";
    const ht = m.status === "COMPLETED" && m.score.ht_home !== null && m.score.ht_home !== undefined
      ? html`<span class="sub">HT ${m.score.ht_home}-${m.score.ht_away}</span>` : "";
    return html`<div class="score-box"><span class="score">${st ?? "-"}</span>${pens}${ht}</div>`;
  }
  const cd = countdown && m.status === "SCHEDULED"
    ? html`<span class="sub countdown" data-countdown="${m.kickoff}">${countdownText(m.kickoff)}</span>`
    : html`<span class="sub">${isToday(m.kickoff) ? "Today" : fmtDay(m.kickoff)}</span>`;
  return html`<div class="score-box"><span class="kickoff">${fmtTime(m.kickoff)}</span>${cd}</div>`;
}

export function matchCard(m, opts = {}) {
  const { showCompetition = true, countdown = false } = opts;
  const live = m.status_group === "live";
  const watch = live && m.has_stream
    ? html`<a class="btn btn-primary" href="/match/${m.id}?tab=stream" data-link>Watch</a>` : "";
  return html`
    <article class="match-card ${live ? "is-live" : ""}" data-match-id="${m.id}">
      <div class="match-meta">
        <span>${showCompetition ? m.competition.name : (m.matchday ? `Matchday ${m.matchday}` : "")}</span>
        ${statusChip(m)}
      </div>
      ${team(m.home, "home")}
      ${centre(m, { countdown })}
      ${team(m.away, "away")}
      <div class="match-actions">
        ${watch}
        <a class="btn" href="/match/${m.id}" data-link aria-label="Match details: ${m.home.name} v ${m.away.name}">Details</a>
      </div>
    </article>`;
}

export function matchList(matches, opts) {
  return html`<div class="match-list">${matches.map((m) => matchCard(m, opts))}</div>`;
}

export function groupedByCompetition(matches, opts = {}) {
  const groups = new Map();
  for (const m of matches) {
    if (!groups.has(m.competition.id)) groups.set(m.competition.id, { comp: m.competition, items: [] });
    groups.get(m.competition.id).items.push(m);
  }
  return html`${[...groups.values()].map(({ comp, items }) => html`
    <section class="comp-group">
      <div class="comp-group-head">
        ${crest(comp.logo, comp.name, "crest crest-sm")}
        <a href="/competitions/${comp.id}" data-link>${comp.name}</a>
        ${comp.country ? html`<span class="muted">${comp.country}</span>` : ""}
      </div>
      ${matchList(items, { ...opts, showCompetition: false })}
    </section>`)}`;
}

export function groupedByDay(matches, opts = {}) {
  const days = new Map();
  for (const m of matches) {
    const key = new Date(m.kickoff).toDateString();
    if (!days.has(key)) days.set(key, { iso: m.kickoff, items: [] });
    days.get(key).items.push(m);
  }
  return html`${[...days.values()].map(({ iso, items }) => html`
    <section class="section">
      <div class="section-head"><h2>${isToday(iso) ? "Today" : fmtDay(iso)}</h2></div>
      ${groupedByCompetition(items, opts)}
    </section>`)}`;
}

export function emptyState(title, text = "", extra = "") {
  return html`<div class="empty-state"><h3>${title}</h3>${text ? html`<p>${text}</p>` : ""}${extra}</div>`;
}

export function errorState(err) {
  return html`<div class="empty-state error-state"><h3>Couldn't load this page</h3><p>${err.message || "Something went wrong."}</p></div>`;
}

export function skeleton(n = 4) {
  return html`${Array.from({ length: n }, () => html`<div class="skeleton"></div>`)}`;
}

// ---------- standings table (blueprint 7.3) ----------
const FORM_LABEL = { W: "Win", D: "Draw", L: "Loss" };

export function formPills(form) {
  if (!form || !form.length) return "";
  return html`<span class="form">${form.map((f) => html`<span class="form-${f}" title="${FORM_LABEL[f]}">${f}</span>`)}</span>`;
}

const groupTitle = (g) => (g.name ? g.name.replace(/_/g, " ").toLowerCase().replace(/\b\w/g, (c) => c.toUpperCase()) : "");

/** One league table. `limit` shows only the top rows (compact preview). */
export function standingsTable(group, { limit = 0, highlight = [] } = {}) {
  const rows = limit ? group.rows.slice(0, limit) : group.rows;
  const hasForm = rows.some((r) => r.form && r.form.length);
  const signed = (n) => (n > 0 ? `+${n}` : `${n ?? ""}`);
  return html`
    <div class="table-wrap">
      ${group.name ? html`<h3 class="table-title">${groupTitle(group)}</h3>` : ""}
      <table class="standings ${limit ? "compact" : ""}">
        <thead><tr>
          <th scope="col" class="num"><abbr title="Position">#</abbr></th>
          <th scope="col" class="team-col">Team</th>
          <th scope="col" class="num"><abbr title="Played">P</abbr></th>
          <th scope="col" class="num opt"><abbr title="Won">W</abbr></th>
          <th scope="col" class="num opt"><abbr title="Drawn">D</abbr></th>
          <th scope="col" class="num opt"><abbr title="Lost">L</abbr></th>
          <th scope="col" class="num opt2"><abbr title="Goals for">GF</abbr></th>
          <th scope="col" class="num opt2"><abbr title="Goals against">GA</abbr></th>
          <th scope="col" class="num"><abbr title="Goal difference">GD</abbr></th>
          <th scope="col" class="num pts"><abbr title="Points">Pts</abbr></th>
          ${hasForm && !limit ? html`<th scope="col" class="opt2">Form</th>` : ""}
        </tr></thead>
        <tbody>
          ${rows.map((r) => html`
            <tr class="${highlight.includes(r.team.id) ? "hl" : ""}">
              <td class="num pos">${r.position ?? ""}</td>
              <th scope="row" class="team-col"><a href="/fixtures?team=${encodeURIComponent(r.team.name)}" data-link>${crest(r.team.logo, r.team.name, "crest crest-sm")}<span>${r.team.short_name}</span></a></th>
              <td class="num">${r.played ?? ""}</td>
              <td class="num opt">${r.won ?? ""}</td>
              <td class="num opt">${r.drawn ?? ""}</td>
              <td class="num opt">${r.lost ?? ""}</td>
              <td class="num opt2">${r.goals_for ?? ""}</td>
              <td class="num opt2">${r.goals_against ?? ""}</td>
              <td class="num">${signed(r.goal_difference)}</td>
              <td class="num pts">${r.points ?? ""}</td>
              ${hasForm && !limit ? html`<td class="opt2">${formPills(r.form)}</td>` : ""}
            </tr>`)}
        </tbody>
      </table>
    </div>`;
}

/** Briefly highlight matches whose score (goal) or status changed in a pushed update. */
export function flashMatches(root, changes) {
  for (const c of changes) {
    if (!c.score_changed && !c.status_changed) continue;
    root.querySelectorAll(`[data-match-id="${Number(c.id)}"]`).forEach((el) => {
      el.classList.remove("flash-goal", "flash-status");
      void el.offsetWidth; // restart the animation
      el.classList.add(c.score_changed ? "flash-goal" : "flash-status");
    });
  }
}

export function debounce(fn, ms = 300) {
  let t;
  return (...args) => { clearTimeout(t); t = setTimeout(() => fn(...args), ms); };
}
