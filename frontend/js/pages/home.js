// LOAD_HOMEPAGE (blueprint 3.2)
// The home page is a supporters' scarf: knitted bands carrying the name and the
// real scores, a match tag hanging off the fringe, then lists headed by scarf strips.
// The shell renders once; live updates only refill the data parts, so motion never restarts.
import { api } from "../api.js";
import { crest, fmtDay, fmtTime, groupedByCompetition, html, isToday, scoreText, statusLabel } from "../ui.js";
import { startScarf } from "./home-motion.js";

const HOUSEHOLD = "These football streams are only reserved for the GILL HOUSEHOLD";

const listOrEmpty = (matches, empty) => (matches.length ? groupedByCompetition(matches) : html`<p class="home-empty">${empty}</p>`);

// ---------- scarf pieces ----------
const arrow = html`<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 4v15M5.5 12.5 12 19l6.5-6.5"/></svg>`;

function band(cls, dir, speed, unit) {
  return html`
    <div class="band ${cls}" data-dir="${dir}" data-speed="${speed}" aria-hidden="true">
      <div class="band-track"><span class="band-unit">${unit}</span></div>
    </div>`;
}

const repeatWord = (word, n) => html`${Array.from({ length: n }, () => html`<span class="bw">${word}</span><i class="knot"></i>`)}`;

function tickerItem(m) {
  const name = (t) => t.short_name || t.name;
  if (m.status_group === "live") {
    const label = m.minute && m.status === "LIVE" ? `${m.minute}'` : statusLabel(m.status);
    return html`<span class="tk"><b class="tk-live">${label}</b>${name(m.home)} ${scoreText(m) ?? "-"} ${name(m.away)}</span><i class="knot"></i>`;
  }
  if (m.status === "COMPLETED") {
    return html`<span class="tk"><b>FT</b>${name(m.home)} ${scoreText(m) ?? "-"} ${name(m.away)}</span><i class="knot"></i>`;
  }
  const t = isToday(m.kickoff) ? fmtTime(m.kickoff) : `${fmtDay(m.kickoff)} ${fmtTime(m.kickoff)}`;
  return html`<span class="tk"><b>${t}</b>${name(m.home)} v ${name(m.away)}</span><i class="knot"></i>`;
}

function ticker(d) {
  const items = [...d.live, ...d.upcoming.slice(0, 5), ...d.recent.slice(0, 4)];
  if (!items.length) return repeatWord("Live · Fixtures · Results", 2);
  return html`${items.map(tickerItem)}`;
}

function tag(d) {
  const m = d.live[0] || d.upcoming[0] || d.recent[0];
  if (!m) return "";
  const name = (t) => t.short_name || t.name;
  let label, centre;
  if (m.status_group === "live") {
    label = html`<span class="live-dot"></span>Live now · ${m.minute && m.status === "LIVE" ? `${m.minute}'` : statusLabel(m.status)}`;
    centre = scoreText(m) ?? "-";
  } else if (m.status === "COMPLETED") {
    label = "Latest result · Full time";
    centre = scoreText(m) ?? "-";
  } else {
    label = html`Next up · ${isToday(m.kickoff) ? "Today" : fmtDay(m.kickoff)} ${fmtTime(m.kickoff)}`;
    centre = "v";
  }
  return html`
    <a class="scarf-tag" href="/match/${m.id}" data-link data-match-id="${m.id}">
      <span class="tag-label">${label}</span>
      <span class="tag-fixture">
        <span class="tag-team">${crest(m.home.logo, m.home.name, "crest")}<span>${name(m.home)}</span></span>
        <span class="tag-score score">${centre}</span>
        <span class="tag-team">${crest(m.away.logo, m.away.name, "crest")}<span>${name(m.away)}</span></span>
      </span>
      <span class="tag-foot"><span>${m.competition.name}</span><span class="tag-go">Open match ${arrow}</span></span>
    </a>`;
}

function strip(cls, title, link, linkText, { live = false } = {}) {
  return html`
    <header class="strip ${cls}">
      <h2>${live ? html`<span class="live-dot"></span>` : ""}${title}</h2>
      <a href="${link}" data-link>${linkText}</a>
    </header>`;
}

function shell() {
  return html`
    <section class="scarf" aria-labelledby="home-title">
      <div class="scarf-stage">
        ${band("band-c band-thin", -1, 30, repeatWord("Gill Household", 6))}
        ${band("band-a band-name", 1, 46, repeatWord("Zaki Streams", 2))}
        <div class="band band-b band-ticker" data-dir="-1" data-speed="60">
          <div class="band-track"><span class="band-unit" id="scarf-ticker">${repeatWord("Live · Fixtures · Results", 2)}</span></div>
        </div>
        ${band("band-a band-name", -1, 38, repeatWord("Zaki Streams", 2))}
        ${band("band-c band-thin", 1, 30, repeatWord("Gill Household", 6))}
        <div class="scarf-fringe" aria-hidden="true"></div>
      </div>
      <div class="scarf-tag-slot" id="scarf-tag"></div>
      <div class="scarf-foot">
        <h1 id="home-title" class="home-title">${HOUSEHOLD}</h1>
        <a class="scarf-down" href="#home-lists">Today's matches ${arrow}</a>
      </div>
    </section>

    <div class="home-lists" id="home-lists">
      <section class="home-block home-live">
        <div id="home-live-strip">${strip("strip-a", "Live now", "/live", "All live")}</div>
        <div class="home-body" id="home-live"></div>
      </section>

      <div class="home-pair">
        <section class="home-block">
          ${strip("strip-b", "Upcoming", "/fixtures", "All fixtures")}
          <div class="home-body" id="home-upcoming"></div>
        </section>
        <section class="home-block">
          ${strip("strip-c", "Recent results", "/results", "All results")}
          <div class="home-body" id="home-recent"></div>
        </section>
      </div>

      <section class="home-block patches-wrap">
        ${strip("strip-a", "Featured competitions", "/competitions", "All")}
        <div class="home-body" id="home-comps"></div>
      </section>
    </div>

    <div class="scarf-end" aria-hidden="true">
      ${band("band-a band-end", 1, 34, repeatWord("Zaki Streams · Gill Household", 3))}
      <div class="scarf-fringe"></div>
    </div>`;
}

export default async function home(ctx) {
  const d0 = await api("/api/home");
  ctx.render(shell());
  const main = ctx.main;
  const motion = startScarf(main);
  ctx.cleanups.push(() => motion.stop());

  const $ = (id) => main.querySelector(`#${id}`);
  let lastTicker = "";

  const fill = (d) => {
    if (!ctx.current()) return;
    const notConnected = d.meta.api_status === "not_configured";

    const t = String(ticker(d));
    if (t !== lastTicker) {
      lastTicker = t;
      $("scarf-ticker").innerHTML = t;
      motion.refresh(main.querySelector(".band-ticker"));
    }
    $("scarf-tag").innerHTML = String(tag(d));
    $("home-live-strip").innerHTML = String(strip("strip-a", "Live now", "/live", "All live", { live: d.live.length > 0 }));
    $("home-live").innerHTML = String(listOrEmpty(d.live,
      notConnected ? "No live matches. Scores appear here once football data is connected." : "No live matches right now."));
    $("home-upcoming").innerHTML = String(listOrEmpty(d.upcoming, "No upcoming fixtures loaded."));
    $("home-recent").innerHTML = String(listOrEmpty(d.recent, "No results loaded yet."));
    $("home-comps").innerHTML = String(d.competitions.length ? html`
      <ul class="patches">
        ${d.competitions.map((c) => html`
          <li><a class="patch" href="/competitions/${c.id}" data-link>${crest(c.logo, c.name, "crest")}<span>${c.name}</span></a></li>`)}
      </ul>` : html`<p class="home-empty">Competitions appear once match data has been loaded.</p>`);
  };

  fill(d0);
  ctx.live(async () => fill(await api("/api/home")));
}
