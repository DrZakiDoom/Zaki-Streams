// Lineups drawn on a pitch: home team in the bottom half attacking up, away team in the top
// half attacking down. Players are placed only from what the provider sent (formation and each
// player's role); if that isn't enough to place a team, the caller falls back to plain lists.
import { html, raw } from "../ui.js";

const BALL = raw(`<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="9"/><path d="m12 7 4 3-1.5 4.5h-5L8 10z" class="fill"/></svg>`);
const SUB_OFF = raw(`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 5v14m0 0-5-5m5 5 5-5"/></svg>`);

const MARKINGS = raw(`<svg class="pitch-lines" viewBox="0 0 68 105" preserveAspectRatio="none" aria-hidden="true">
  <rect x="1" y="1" width="66" height="103"/>
  <line x1="1" y1="52.5" x2="67" y2="52.5"/>
  <circle cx="34" cy="52.5" r="9.15"/><circle cx="34" cy="52.5" r="0.6" class="spot"/>
  <rect x="13.84" y="1" width="40.32" height="16.5"/><rect x="24.84" y="1" width="18.32" height="5.5"/>
  <rect x="13.84" y="87.5" width="40.32" height="16.5"/><rect x="24.84" y="98.5" width="18.32" height="5.5"/>
  <circle cx="34" cy="12" r="0.6" class="spot"/><circle cx="34" cy="93" r="0.6" class="spot"/>
  <path d="M26.7 17.5a9.15 9.15 0 0 0 14.6 0M26.7 87.5a9.15 9.15 0 0 1 14.6 0"/>
</svg>`);

/** How far up the pitch a role sits: 0 keeper ... 5 striker. */
export function depth(p) {
  const a = (p.role || "").toUpperCase();
  if (a === "G" || a === "GK" || (!a && p.position === "Goalkeeper")) return 0;
  if (!a) return { Defence: 1, Midfield: 3, Offence: 5 }[p.position] ?? 3;
  if (a.includes("WB")) return 1.5;
  if (/^(CD|CB|LB|RB|SW|D)/.test(a)) return 1;
  if (/^DM/.test(a)) return 2;
  if (/^AM/.test(a)) return 4;
  if (/^(F|CF|ST|SS|LW|RW|LF|RF)/.test(a)) return 5;
  if (/M/.test(a)) return 3;
  return 3;
}

/** Left (-) to right (+) from the team's own point of view. Wide roles (LB, RM ...) sit outside -L/-R ones. */
export function lateral(p) {
  const a = (p.role || "").toUpperCase();
  if (/^L/.test(a)) return -2;
  if (/^R/.test(a)) return 2;
  if (/-L$/.test(a)) return -1;
  if (/-R$/.test(a)) return 1;
  return 0;
}

/** Split the starting XI into lines (keeper first). Returns null when the data can't place them. */
export function lines(team) {
  const xi = (team && team.starting) || [];
  if (xi.length < 7 || !xi.some((p) => p.role || p.position)) return null;
  const order = (p, i) => (p.place ?? 50) * 100 + i;
  const sorted = xi.map((p, i) => ({ p, d: depth(p), o: order(p, i) }))
    .sort((a, b) => a.d - b.d || a.o - b.o);
  const keepers = sorted.filter((x) => x.d === 0);
  if (keepers.length !== 1) return null;
  const outfield = sorted.filter((x) => x.d !== 0);

  let sizes = String(team.formation || "").split("-").map(Number).filter((n) => n > 0);
  if (sizes.reduce((s, n) => s + n, 0) !== outfield.length) {
    sizes = [];  // no usable formation: one line per depth
    for (const x of outfield) {
      if (!sizes.length || x.d !== outfield[outfield.indexOf(x) - 1].d) sizes.push(0);
      sizes[sizes.length - 1] += 1;
    }
  }
  const result = [[keepers[0].p]];
  let at = 0;
  for (const n of sizes) {
    const line = outfield.slice(at, at + n)
      .sort((a, b) => lateral(a.p) - lateral(b.p) || a.o - b.o).map((x) => x.p);
    result.push(line);
    at += n;
  }
  return result;
}

const surname = (name) => {
  const parts = String(name || "").trim().split(/\s+/);
  return parts.length > 1 ? parts.slice(1).join(" ") : parts[0] || "";
};

function playerDot(p, side, x, y) {
  const e = p.events || {};
  const label = [`${p.number ?? ""} ${p.name}`, p.captain && "captain", e.goals && `${e.goals} goal${e.goals > 1 ? "s" : ""}`,
    e.own_goals && "own goal", e.yellow && "yellow card", e.red && "red card",
    e.sub_off != null && `substituted ${e.sub_off}'`].filter(Boolean).join(", ");
  return html`
    <div class="pp pp-${side}${depth(p) === 0 ? " pp-gk" : ""}" data-x="${x}" data-y="${y}" role="listitem" aria-label="${label}" title="${label}">
      <span class="pp-shirt">${p.number ?? ""}
        ${p.captain ? html`<span class="pp-c">C</span>` : ""}
        ${e.red ? html`<span class="pp-card red"></span>` : e.yellow ? html`<span class="pp-card yellow"></span>` : ""}
        ${e.goals ? html`<span class="pp-goal">${BALL}${e.goals > 1 ? html`<b>${e.goals}</b>` : ""}</span>` : ""}
        ${e.own_goals ? html`<span class="pp-goal og">${BALL}</span>` : ""}
        ${e.sub_off != null ? html`<span class="pp-sub">${SUB_OFF}<b>${e.sub_off}'</b></span>` : ""}
      </span>
      <span class="pp-name">${surname(p.name)}</span>
    </div>`;
}

/** Positions (in % of the pitch) for one team. Home fills the bottom half, away the top half. */
function placed(team, side) {
  const rows = lines(team);
  if (!rows) return null;
  const out = [];
  const n = rows.length - 1;  // outfield lines
  rows.forEach((row, i) => {
    // keeper on the goal line area, last line just short of halfway
    const fromGoal = i === 0 ? 5 : 5 + (i * 37) / Math.max(n, 1);
    const y = side === "home" ? 100 - fromGoal : fromGoal;
    row.forEach((p, j) => {
      let x = ((j + 1) * 100) / (row.length + 1);
      if (side === "away") x = 100 - x;  // facing down the screen, their left is our right
      out.push(playerDot(p, side, x.toFixed(2), y.toFixed(2)));
    });
  });
  return out;
}

/** The pitch, or null if neither team can be placed. */
export function pitch(details, m) {
  const home = placed(details.lineups.home, "home");
  const away = placed(details.lineups.away, "away");
  if (!home && !away) return null;
  const bar = (team, info, side) => html`
    <div class="pitch-bar pitch-bar-${side}">
      <strong>${team.short_name || team.name}</strong>
      ${info && info.formation ? html`<span class="chip">${info.formation}</span>` : ""}
    </div>`;
  return html`
    <section class="card pitch-card" aria-label="Lineups on the pitch">
      ${bar(m.away, details.lineups.away, "away")}
      <div class="pitch" role="list">
        ${MARKINGS}
        ${away || html`<p class="pitch-missing pitch-missing-away">Lineup not announced yet</p>`}
        ${home || html`<p class="pitch-missing pitch-missing-home">Lineup not announced yet</p>`}
      </div>
      ${bar(m.home, details.lineups.home, "home")}
    </section>`;
}

/** Positions are set from JS because the CSP blocks inline style attributes. */
export function applyPitch(root) {
  root.querySelectorAll(".pp[data-x]").forEach((el) => {
    el.style.left = `${el.dataset.x}%`;
    el.style.top = `${el.dataset.y}%`;
  });
}
