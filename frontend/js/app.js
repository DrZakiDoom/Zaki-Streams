// Client-side router and app shell (blueprint 3.1 + Part 17 main loop).
import { api } from "./api.js";
import { countdownText, errorState, flashMatches, html, relativeAgo, skeleton } from "./ui.js";
import { isLiveConnected, onLiveStatus, onLiveUpdate, startLiveUpdates } from "./live-updates.js";
import home from "./pages/home.js";
import live from "./pages/live.js";
import fixtures from "./pages/fixtures.js";
import results from "./pages/results.js";
import competitions from "./pages/competitions.js";
import competition from "./pages/competition.js";
import standings from "./pages/standings.js";
import match from "./pages/match.js";
import search from "./pages/search.js";
import notFound from "./pages/notfound.js";
import admin from "./pages/admin.js";

const ROUTES = [
  [/^\/$/, home, "home", "Home"],
  [/^\/live\/?$/, live, "live", "Live"],
  [/^\/fixtures\/?$/, fixtures, "fixtures", "Fixtures"],
  [/^\/results\/?$/, results, "results", "Results"],
  [/^\/competitions\/?$/, competitions, "competitions", "Competitions"],
  [/^\/competitions\/(\d+)\/?$/, competition, "competitions", "Competition"],
  [/^\/standings\/?$/, standings, "standings", "Standings"],
  [/^\/match\/(\d+)\/?$/, match, null, "Match"],
  [/^\/search\/?$/, search, null, "Search"],
  [/^\/admin(?:\/(streams|competitions|announcements|settings|users|audit))?\/?$/, admin, null, "Admin"],
];

const main = document.getElementById("main");
const nav = document.getElementById("main-nav");
const menuBtn = document.getElementById("menu-btn");
let siteName = "Zaki Streams";
let current = null; // { token, timers: [] }
let renderToken = 0;

function setActiveNav(key) {
  nav.querySelectorAll("a[data-nav]").forEach((a) => {
    if (a.dataset.nav === key) a.setAttribute("aria-current", "page");
    else a.removeAttribute("aria-current");
  });
}

function closeMenu() {
  nav.classList.remove("open");
  menuBtn.setAttribute("aria-expanded", "false");
}

async function render({ focus = false } = {}) {
  if (current) {
    current.timers.forEach(clearInterval);
    current.cleanups.forEach((fn) => fn());
  }
  const token = ++renderToken;
  const path = location.pathname;
  let route = ROUTES.find(([re]) => re.test(path));
  const params = route ? path.match(route[0]).slice(1) : [];
  const [, page, navKey, title] = route || [null, notFound, null, "Not found"];
  setActiveNav(navKey);
  document.title = `${title} · ${siteName}`;
  closeMenu();

  const ctx = {
    main, params,
    query: new URLSearchParams(location.search),
    timers: [],
    cleanups: [],
    current: () => token === renderToken,
    render(content) { if (token === renderToken) main.innerHTML = String(content); },
    every(ms, fn) { this.timers.push(setInterval(() => { if (token === renderToken) fn().catch(() => {}); }, ms)); },
    setTitle(t) { if (token === renderToken) document.title = `${t} · ${siteName}`; },
    /**
     * Keep a page fresh: reload on pushed updates (score changes flash),
     * and poll every `fallbackMs` only while the push connection is down.
     */
    live(load, { fallbackMs = 30000, filter = () => true, standings = null } = {}) {
      let pending = [];
      let timer = null;
      const run = async () => {
        const changes = pending;
        pending = [];
        if (token !== renderToken) return;
        try { await load(); } catch { return; }
        if (token === renderToken) flashMatches(main, changes);
      };
      this.cleanups.push(onLiveUpdate((u) => {
        // standings(competitionId) -> true when this page shows that competition's table
        if (u.type === "standings" && !(standings && standings(u.competitionId))) return;
        if (u.type === "matches" && !u.changes.some(filter)) return;
        pending.push(...u.changes);
        clearTimeout(timer);
        timer = setTimeout(run, 400); // coalesce bursts into one reload
      }));
      this.cleanups.push(() => clearTimeout(timer));
      this.every(fallbackMs, () => (isLiveConnected() ? Promise.resolve() : load()));
    },
  };
  current = ctx;
  main.innerHTML = String(html`<div aria-busy="true">${skeleton(5)}</div>`);
  try {
    await page(ctx);
  } catch (err) {
    console.error(err);
    ctx.render(errorState(err));
  }
  if (focus && token === renderToken) {
    window.scrollTo(0, 0);
    main.focus({ preventScroll: true });
  }
}

export function navigate(url, { replace = false } = {}) {
  if (replace) history.replaceState(null, "", url);
  else history.pushState(null, "", url);
  render({ focus: true });
}

// Internal links
document.addEventListener("click", (e) => {
  const a = e.target.closest("a[data-link]");
  if (!a || e.defaultPrevented || e.button !== 0 || e.metaKey || e.ctrlKey || e.shiftKey || e.altKey) return;
  const url = new URL(a.href, location.href);
  if (url.origin !== location.origin) return;
  e.preventDefault();
  if (url.pathname + url.search !== location.pathname + location.search) navigate(url.pathname + url.search);
  else closeMenu();
});
window.addEventListener("popstate", () => render({ focus: true }));

// Broken crest images -> initials badge (inline onerror is blocked by CSP)
document.addEventListener("error", (e) => {
  const img = e.target;
  if (!(img instanceof HTMLImageElement) || !img.dataset.fallback) return;
  const span = document.createElement("span");
  span.className = `${img.className} crest-fallback`;
  span.setAttribute("aria-hidden", "true");
  span.textContent = img.dataset.fallback;
  img.replaceWith(span);
}, true);

// Mobile menu
menuBtn.addEventListener("click", () => {
  const open = nav.classList.toggle("open");
  menuBtn.setAttribute("aria-expanded", String(open));
});

// Theme settings
const THEMES = ["crimson-navy", "scarlet-gold", "emerald-silver", "blue-bronze", "yellow-black"];
const dialog = document.getElementById("theme-dialog");
function syncThemeButtons() {
  const active = document.documentElement.dataset.theme;
  dialog.querySelectorAll("[data-theme-value]").forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeValue === active)));
}
document.getElementById("theme-btn").addEventListener("click", () => { syncThemeButtons(); dialog.showModal(); });
dialog.addEventListener("click", (e) => {
  const btn = e.target.closest("[data-theme-value]");
  if (!btn || !THEMES.includes(btn.dataset.themeValue)) return;
  document.documentElement.dataset.theme = btn.dataset.themeValue;
  try { localStorage.setItem("fp-theme", btn.dataset.themeValue); } catch { /* ignore */ }
  syncThemeButtons();
});

// Countdowns tick once a second everywhere
setInterval(() => {
  document.querySelectorAll("[data-countdown]").forEach((el) => { el.textContent = countdownText(el.dataset.countdown); });
}, 1000);

// API health banner + live badge (blueprint 1.1: "data may be outdated")
const banner = document.getElementById("status-banner");
const badge = document.getElementById("live-badge");
async function refreshStatus() {
  try {
    const s = await api("/api/status");
    badge.hidden = !s.live_count;
    badge.textContent = s.live_count || "";
    let msg = "";
    if (s.api_status === "not_configured") {
      msg = "Football data isn't connected yet. The site shows no scores or fixtures until a football-data.org API key is configured.";
    } else if (s.stale) {
      msg = s.last_success
        ? `Football data may be outdated. Last successful update ${relativeAgo(s.last_success)}.`
        : "Football data is temporarily unavailable. We'll keep trying.";
    }
    banner.hidden = !msg;
    banner.innerHTML = msg ? String(html`<div class="container">${msg}</div>`) : "";
  } catch {
    banner.hidden = false;
    banner.innerHTML = String(html`<div class="container">Can't reach the server right now.</div>`);
  }
}

async function loadConfig() {
  try {
    const cfg = await api("/api/config");
    siteName = cfg.website_name || siteName;
    document.getElementById("brand-name").textContent = siteName;
    document.getElementById("footer-name").textContent = siteName;
    let saved = null;
    try { saved = localStorage.getItem("fp-theme"); } catch { /* ignore */ }
    if (!saved && THEMES.includes(cfg.default_theme)) document.documentElement.dataset.theme = cfg.default_theme;
  } catch { /* keep default name */ }
}

// Site announcements (managed in the admin area)
async function loadAnnouncements() {
  const box = document.getElementById("announcements");
  if (!box) return;
  try {
    const { announcements } = await api("/api/announcements");
    let dismissed = [];
    try { dismissed = JSON.parse(sessionStorage.getItem("fp-dismissed") || "[]"); } catch { /* ignore */ }
    const shown = announcements.filter((a) => !dismissed.includes(a.id));
    box.hidden = !shown.length;
    box.innerHTML = String(html`${shown.map((a) => html`<div class="container announcement"><div><strong>${a.title}</strong>${a.description ? html` <span>${a.description}</span>` : ""}</div><button class="icon-btn" data-dismiss="${a.id}" aria-label="Dismiss announcement">×</button></div>`)}`);
  } catch { box.hidden = true; }
}
document.getElementById("announcements")?.addEventListener("click", (e) => {
  const b = e.target.closest("[data-dismiss]");
  if (!b) return;
  let dismissed = [];
  try { dismissed = JSON.parse(sessionStorage.getItem("fp-dismissed") || "[]"); } catch { /* ignore */ }
  dismissed.push(Number(b.dataset.dismiss));
  try { sessionStorage.setItem("fp-dismissed", JSON.stringify(dismissed)); } catch { /* ignore */ }
  loadAnnouncements();
});

// Pushed updates keep the nav badge current between status polls
onLiveUpdate((u) => {
  if (typeof u.liveCount === "number") {
    badge.hidden = !u.liveCount;
    badge.textContent = u.liveCount || "";
  }
});
onLiveStatus((on) => document.documentElement.classList.toggle("live-connected", on));

loadConfig().finally(() => render());
loadAnnouncements();
refreshStatus();
setInterval(refreshStatus, 30000);
startLiveUpdates();
