// Admin area (blueprint Part 10): login, dashboard, authorised streams, competitions,
// announcements, settings, users and the audit log. All data comes from /api/admin.
import { api } from "../api.js";
import { emptyState, fmtFull, html, relativeAgo } from "../ui.js";

const SECTIONS = [
  ["", "Dashboard"], ["streams", "Streams"], ["highlights", "Highlights"], ["competitions", "Competitions"],
  ["announcements", "Announcements"], ["settings", "Settings", "admin"], ["users", "Users", "admin"], ["audit", "Audit log", "admin"],
];

const formData = (form) => Object.fromEntries(new FormData(form).entries());
const toIso = (local) => (local ? new Date(local).toISOString() : null);
const toLocalInput = (iso) => {
  if (!iso) return "";
  const d = new Date(iso);
  const pad = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}T${pad(d.getHours())}:${pad(d.getMinutes())}`;
};

function notice(el, msg, ok = false) {
  el.innerHTML = String(html`<p class="form-msg ${ok ? "ok" : "err"}" role="${ok ? "status" : "alert"}">${msg}</p>`);
}

export default async function admin(ctx) {
  const section = ctx.params[0] || "";
  let me;
  try {
    me = (await api("/api/admin/me")).user;
  } catch (err) {
    ctx.render(emptyState("Admin unavailable", err.message));
    return;
  }
  if (!me) return loginView(ctx);
  const allowed = SECTIONS.filter(([, , role]) => !role || me.role === "admin");
  if (!allowed.some(([k]) => k === section)) {
    ctx.render(emptyState("Not allowed", "Only administrators can open this section."));
    return;
  }
  ctx.setTitle(`Admin · ${SECTIONS.find(([k]) => k === section)[1]}`);
  ctx.render(html`<div id="admin-page" class="admin">
    <div class="page-head admin-head"><div><h1>Admin</h1><p class="muted">Signed in as ${me.username} (${me.role})</p></div>
      <button class="btn" id="logout-btn">Sign out</button></div>
    <nav class="chip-tabs" aria-label="Admin sections">
      ${allowed.map(([k, label]) => html`<a class="chip-tab" href="/admin${k ? `/${k}` : ""}" data-link aria-selected="${k === section}">${label}</a>`)}
    </nav>
    <div id="admin-body"></div></div>`);
  if (!ctx.current()) return;
  const page = ctx.main.querySelector("#admin-page");
  page.querySelector("#logout-btn").addEventListener("click", async () => {
    try { await api("/api/admin/logout", { method: "POST" }); } catch { /* signed out anyway */ }
    admin(ctx);
  });
  const body = page.querySelector("#admin-body");
  const views = { "": dashboard, streams, highlights, competitions, announcements, settings, users, audit };
  await views[section](ctx, body, me);
}

// -- login --------------------------------------------------------------------------
function loginView(ctx) {
  ctx.setTitle("Admin sign-in");
  ctx.render(html`<section class="card admin-login">
    <h1>Admin sign-in</h1>
    <p class="muted">For site administrators only.</p>
    <form id="login-form" class="admin-form" autocomplete="on">
      <label>Username or email<input name="username" required autocomplete="username" maxlength="100"></label>
      <label>Password<input name="password" type="password" required autocomplete="current-password" maxlength="300"></label>
      <div id="login-msg"></div>
      <button class="btn btn-primary" type="submit">Sign in</button>
    </form>
    <p class="muted small">No account yet? Create the first administrator on the server with <code>python manage.py create-admin</code>.</p>
  </section>`);
  const form = ctx.main.querySelector("#login-form");
  form.addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = form.querySelector("button");
    btn.disabled = true;
    try {
      await api("/api/admin/login", { method: "POST", body: formData(form) });
      admin(ctx);
    } catch (err) {
      notice(form.querySelector("#login-msg"), err.message);
      btn.disabled = false;
    }
  });
}

// -- dashboard (10.2) ------------------------------------------------------------------
async function dashboard(ctx, body, me) {
  const load = async () => {
    const d = await api("/api/admin/dashboard");
    const c = d.counts;
    const apiState = d.api.configured ? d.api.status : "not configured";
    body.innerHTML = String(html`
      <div class="stat-grid">
        ${[["Live now", c.live], ["Matches today", c.today], ["Matches stored", c.matches], ["Competitions", c.competitions],
           ["Active streams", c.streams_active], ["Streams failing", c.streams_problem], ["Sync errors (24h)", c.sync_errors_24h],
           ["Live visitors", d.live_clients ?? "–"]].map(([k, v]) => html`<div class="card stat"><span class="stat-value">${v}</span><span class="muted">${k}</span></div>`)}
      </div>
      <section class="section card admin-card">
        <div class="section-head"><h2>Football data API</h2></div>
        <dl class="kv">
          <dt>Status</dt><dd><span class="pill pill-${d.api.configured && d.api.status === "connected" ? "ok" : "warn"}">${apiState}</span></dd>
          <dt>Last success</dt><dd>${d.api.last_success ? `${fmtFull(d.api.last_success)} (${relativeAgo(d.api.last_success)})` : "never"}</dd>
          <dt>Last error</dt><dd>${d.api.last_error || "none"}</dd>
          <dt>Requests in the last minute</dt><dd>${d.api.requests_last_minute ?? "–"} of ${d.api.rate_limit_per_minute}</dd>
          <dt>Match details in plan</dt><dd>${d.api.details_supported === false ? "no" : d.api.details_supported ? "yes" : "not checked yet"}</dd>
          <dt>ESPN (lineups, events, stats, commentary)</dt><dd>${d.details_source && d.details_source.enabled
            ? `${d.details_source.status}${d.details_source.last_error ? ` – ${d.details_source.last_error}` : ""} · ${d.details_source.requests_last_minute} requests in the last minute · ${d.details_source.watched_matches} matches open`
            : "off (ESPN_DETAILS)"}</dd>
          <dt>YouTube highlights</dt><dd>${d.highlights && d.highlights.enabled
            ? `on · last search ${d.highlights.last_run ? relativeAgo(d.highlights.last_run) : "not yet"}${d.highlights.last_error ? ` – ${d.highlights.last_error}` : ""}`
            : "off (YOUTUBE_HIGHLIGHTS)"}</dd>
          <dt>Scheduler</dt><dd>${d.scheduler.running ? "running" : d.scheduler.enabled ? "stopped" : "disabled"}</dd>
        </dl>
        <div class="btn-row" id="sync-buttons">
          ${[["today", "Sync today"], ["fixtures", "Sync fixtures"], ["details", "Sync match details"], ["standings", "Sync tables"]]
            .map(([job, label]) => html`<button class="btn" data-job="${job}" ${d.api.configured ? "" : "disabled"}>${label}</button>`)}
          ${me.role === "admin" ? html`<button class="btn" id="backup-btn">Back up database</button>` : ""}
        </div>
        <div id="sync-msg"></div>
      </section>
      <section class="section">
        <div class="section-head"><h2>Recent sync log</h2></div>
        <div class="table-wrap"><table class="standings admin-table">
          <thead><tr><th>When</th><th>Operation</th><th>Result</th><th class="num">Time</th><th>Error</th></tr></thead>
          <tbody>${d.sync_logs.length ? d.sync_logs.map((l) => html`<tr>
            <td>${relativeAgo(l.created_at)}</td><td>${l.operation}</td>
            <td><span class="pill pill-${l.status === "success" ? "ok" : "err"}">${l.status}</span></td>
            <td class="num">${l.execution_time != null ? `${Number(l.execution_time).toFixed(2)}s` : ""}</td>
            <td class="wrap">${l.error_message || ""}</td></tr>`) : html`<tr><td colspan="5" class="muted">No syncs yet.</td></tr>`}</tbody>
        </table></div>
      </section>
      ${d.backups.length ? html`<p class="muted small">Latest backup: ${d.backups[0].name} (${relativeAgo(d.backups[0].created)})</p>` : ""}`);
  };
  await load();
  body.addEventListener("click", async (e) => {
    const msg = body.querySelector("#sync-msg");
    const job = e.target.closest("[data-job]");
    if (job) {
      try {
        await api("/api/admin/sync", { method: "POST", body: { job: job.dataset.job } });
        notice(msg, "Sync started. The log below updates in a few seconds.", true);
        setTimeout(() => { if (ctx.current()) load().catch(() => {}); }, 4000);
      } catch (err) { notice(msg, err.message); }
    }
    if (e.target.closest("#backup-btn")) {
      try {
        const r = await api("/api/admin/backup", { method: "POST" });
        notice(msg, `Backup saved: ${r.backup}`, true);
      } catch (err) { notice(msg, err.message); }
    }
  });
  ctx.every(30000, load);
}

// -- streams (10.3) ---------------------------------------------------------------------
function streamForm(s = {}) {
  const regions = (s.regions || []).join(", ");
  return html`<form class="admin-form form-grid" id="stream-form" data-id="${s.id || ""}">
    ${s.id ? "" : html`<fieldset class="full"><legend>Match</legend>
      <div class="inline"><input id="match-q" placeholder="Search team or competition" aria-label="Search matches">
      <input id="match-date" type="date" aria-label="Match date"><button type="button" class="btn" id="match-find">Find</button></div>
      <div id="match-results" class="match-pick"></div><input type="hidden" name="match_id" required></fieldset>`}
    <label>Broadcaster<input name="provider" required maxlength="80" value="${s.provider || ""}"></label>
    <label>Authorisation / licence reference<input name="authorization_reference" required maxlength="120" value="${s.authorization_reference || ""}"></label>
    <label class="full">Official stream or embed URL (https)<input name="url" type="url" required maxlength="2000" value="${s.url || ""}" placeholder="https://"></label>
    <label>Type<select name="type">${["HLS", "DASH", "EMBED"].map((t) => html`<option ${s.type === t ? "selected" : ""}>${t}</option>`)}</select></label>
    <label>Content<select name="kind">${[["LIVE", "Live"], ["REPLAY", "Replay / highlights"]].map(([v, l]) => html`<option value="${v}" ${s.kind === v ? "selected" : ""}>${l}</option>`)}</select></label>
    <label>Language<input name="language" maxlength="40" value="${s.language || ""}"></label>
    <label>Quality<input name="quality" maxlength="20" value="${s.quality || ""}" placeholder="1080p"></label>
    <label>Allowed countries<input name="regions" value="${regions}" placeholder="e.g. GB, IE (empty = anywhere)"></label>
    <label>Rights expire<input name="expires_at" type="datetime-local" value="${toLocalInput(s.expires_at)}"></label>
    <label>Status<select name="status">${["DISABLED", "ACTIVE"].map((t) => html`<option ${s.status === t ? "selected" : ""}>${t}</option>`)}</select></label>
    ${s.id ? "" : html`<label class="full check"><input type="checkbox" name="confirm_authorised" required> The broadcaster has authorised this stream to be shown on this platform, for this match and these countries.</label>`}
    <div class="full btn-row"><button class="btn btn-primary" type="submit">${s.id ? "Save changes" : "Add stream"}</button>
      ${s.id ? html`<button class="btn" type="button" data-cancel>Cancel</button>` : ""}</div>
    <div class="full" id="stream-msg"></div>
  </form>`;
}

async function streams(ctx, body, me) {
  let list = [];
  const load = async () => {
    list = (await api("/api/admin/streams")).streams;
    body.querySelector("#stream-list").innerHTML = String(list.length ? html`<div class="table-wrap"><table class="standings admin-table">
      <thead><tr><th>Match</th><th>Broadcaster</th><th>Type</th><th>Status</th><th>Checked</th><th></th></tr></thead>
      <tbody>${list.map((s) => html`<tr>
        <td><a href="/match/${s.match_id}" data-link>${s.match.home || "TBD"} v ${s.match.away || "TBD"}</a><div class="muted small">${fmtFull(s.match.kickoff)}</div></td>
        <td>${s.provider}<div class="muted small">${s.authorization_reference}</div></td>
        <td>${s.type} · ${s.kind === "REPLAY" ? "Replay" : "Live"}${s.regions ? html`<div class="muted small">${s.regions.join(", ")}</div>` : ""}</td>
        <td><span class="pill pill-${s.status === "ACTIVE" ? "ok" : s.status === "UNAVAILABLE" ? "err" : "warn"}">${s.status}</span>${s.last_error ? html`<div class="muted small">${s.last_error}</div>` : ""}</td>
        <td class="small">${s.last_checked ? relativeAgo(s.last_checked) : "never"}</td>
        <td class="actions"><button class="btn btn-sm" data-edit="${s.id}">Edit</button>
          <button class="btn btn-sm" data-check="${s.id}">Test</button>
          <button class="btn btn-sm" data-toggle="${s.id}">${s.status === "ACTIVE" ? "Disable" : "Enable"}</button>
          ${me.role === "admin" ? html`<button class="btn btn-sm btn-danger" data-delete="${s.id}">Delete</button>` : ""}</td></tr>`)}</tbody></table></div>`
      : emptyState("No streams yet", "Add a stream only when a broadcaster has given you the right to show it."));
  };
  const showForm = (s) => {
    body.querySelector("#stream-form-host").innerHTML = String(streamForm(s));
    body.querySelector("#stream-form").scrollIntoView({ block: "nearest" });
  };
  body.innerHTML = String(html`
    <section class="card admin-card notice-card"><p><strong>Authorised streams only.</strong> Add a stream only if the rights holder or an official broadcaster has authorised it for this platform. Record the licence or agreement reference. Region limits you set are enforced; visitors outside them are refused, and we never bypass broadcaster sign-in or geo-blocking.</p></section>
    <section class="section card admin-card"><div class="section-head"><h2 id="stream-form-title">Add a stream</h2></div><div id="stream-form-host"></div></section>
    <section class="section"><div class="section-head"><h2>All streams</h2></div><div id="stream-list"></div></section>`);
  showForm();
  await load();

  body.addEventListener("click", async (e) => {
    const t = e.target;
    const id = (attr) => { const el = t.closest(`[${attr}]`); return el ? Number(el.getAttribute(attr)) : null; };
    if (t.closest("#match-find")) {
      const q = body.querySelector("#match-q").value;
      const date = body.querySelector("#match-date").value;
      const res = body.querySelector("#match-results");
      try {
        const { matches } = await api("/api/admin/matches", { q, date });
        res.innerHTML = String(matches.length ? html`${matches.map((m) => html`<button type="button" class="match-option" data-pick="${m.id}">
          <strong>${m.home.name} v ${m.away.name}</strong><span class="muted small">${m.competition.name} · ${fmtFull(m.kickoff)} · ${m.status}</span></button>`)}`
          : html`<p class="muted">No matches found.</p>`);
      } catch (err) { notice(res, err.message); }
      return;
    }
    const pick = id("data-pick");
    if (pick) {
      body.querySelector("[name=match_id]").value = pick;
      body.querySelectorAll("[data-pick]").forEach((b) => b.classList.toggle("selected", Number(b.dataset.pick) === pick));
      return;
    }
    if (t.closest("[data-cancel]")) { body.querySelector("#stream-form-title").textContent = "Add a stream"; showForm(); return; }
    const edit = id("data-edit");
    if (edit) { body.querySelector("#stream-form-title").textContent = "Edit stream"; showForm(list.find((s) => s.id === edit)); return; }
    const check = id("data-check");
    if (check) {
      t.disabled = true; t.textContent = "Testing…";
      try {
        const r = await api(`/api/admin/streams/${check}/check`, { method: "POST" });
        t.textContent = r.ok ? "Reachable ✓" : `Failed: ${r.error}`;
      } catch (err) { t.textContent = err.message; }
      return;
    }
    const toggle = id("data-toggle");
    if (toggle) {
      const s = list.find((x) => x.id === toggle);
      try { await api(`/api/admin/streams/${toggle}`, { method: "PUT", body: { status: s.status === "ACTIVE" ? "DISABLED" : "ACTIVE" } }); } catch (err) { alert(err.message); }
      return load();
    }
    const del = id("data-delete");
    if (del && confirm("Delete this stream permanently? This can't be undone.")) {
      try { await api(`/api/admin/streams/${del}`, { method: "DELETE" }); } catch (err) { alert(err.message); }
      return load();
    }
  });
  body.addEventListener("submit", async (e) => {
    if (e.target.id !== "stream-form") return;
    e.preventDefault();
    const form = e.target;
    const d = formData(form);
    const payload = { provider: d.provider, authorization_reference: d.authorization_reference, url: d.url, type: d.type,
      kind: d.kind, language: d.language, quality: d.quality, regions: d.regions, expires_at: toIso(d.expires_at), status: d.status };
    const msg = form.querySelector("#stream-msg");
    try {
      if (form.dataset.id) {
        await api(`/api/admin/streams/${form.dataset.id}`, { method: "PUT", body: payload });
      } else {
        if (!d.match_id) return notice(msg, "Pick a match first.");
        await api("/api/admin/streams", { method: "POST", body: { ...payload, match_id: Number(d.match_id), confirm_authorised: d.confirm_authorised === "on" } });
      }
      body.querySelector("#stream-form-title").textContent = "Add a stream";
      showForm();
      notice(body.querySelector("#stream-msg"), "Saved.", true);
      await load();
    } catch (err) { notice(msg, err.message); }
  });
}

// -- highlights ---------------------------------------------------------------------------
async function highlights(ctx, body) {
  let list = [];
  const load = async () => {
    const data = await api("/api/admin/highlights");
    list = data.highlights;
    const st = data.status;
    body.querySelector("#hl-status").textContent = st.enabled
      ? `Automatic search is on: ${st.channels} official channels, every 15 minutes. Last run ${st.last_run ? relativeAgo(st.last_run) : "not yet"}.${st.last_error ? ` Last problem: ${st.last_error}` : ""}`
      : "Automatic search is off (YOUTUBE_HIGHLIGHTS=off). Videos you add here are still shown.";
    body.querySelector("#hl-list").innerHTML = String(list.length ? html`<div class="table-wrap"><table class="standings admin-table">
      <thead><tr><th>Match</th><th>Video</th><th>Found by</th><th></th></tr></thead>
      <tbody>${list.map((h) => html`<tr class="${h.hidden ? "muted" : ""}">
        <td><a href="/match/${h.match_id}" data-link>${h.match.home || "TBD"} v ${h.match.away || "TBD"}</a><div class="muted small">${fmtFull(h.match.kickoff)}</div></td>
        <td class="wrap"><a href="${h.url}" target="_blank" rel="noopener noreferrer">${h.title || h.video_id}</a><div class="muted small">${h.channel || ""}</div></td>
        <td>${h.source === "admin" ? "Admin" : "Automatic"}${h.hidden ? html`<div class="pill pill-warn">Hidden</div>` : ""}</td>
        <td class="actions"><button class="btn btn-sm ${h.hidden ? "" : "btn-danger"}" data-hide="${h.id}" data-hidden="${h.hidden}">${h.hidden ? "Show again" : "Remove"}</button></td></tr>`)}</tbody></table></div>`
      : emptyState("No highlights yet", "Videos appear here when an official channel posts highlights of a finished match."));
  };
  body.innerHTML = String(html`
    <section class="card admin-card notice-card"><p><strong>Official videos only.</strong> Highlights are found in the YouTube feeds of leagues and rights-holding broadcasters and shown with YouTube's own player, so the uploader's embedding and country settings apply. Add a video by hand only if it comes from the rights holder. Removing a video hides it, so the automatic search won't add it again.</p>
      <p class="muted small" id="hl-status"></p>
      <div class="btn-row"><button class="btn" id="hl-find">Search channels now</button><span id="hl-find-msg" class="muted small"></span></div></section>
    <section class="section card admin-card"><div class="section-head"><h2>Add a video</h2></div>
      <form class="admin-form form-grid" id="hl-form">
        <fieldset class="full"><legend>Match</legend>
          <div class="inline"><input id="match-q" placeholder="Search team or competition" aria-label="Search matches">
          <input id="match-date" type="date" aria-label="Match date"><button type="button" class="btn" id="match-find">Find</button></div>
          <div id="match-results" class="match-pick"></div><input type="hidden" name="match_id"></fieldset>
        <label class="full">YouTube link<input name="url" required maxlength="300" placeholder="https://www.youtube.com/watch?v=…"></label>
        <label>Title<input name="title" maxlength="300" placeholder="Match highlights"></label>
        <label>Channel<input name="channel" maxlength="80" placeholder="e.g. Premier League"></label>
        <div class="full btn-row"><button class="btn btn-primary" type="submit">Add video</button></div>
        <div class="full" id="hl-msg"></div>
      </form></section>
    <section class="section"><div class="section-head"><h2>All highlights</h2></div><div id="hl-list"></div></section>`);
  await load();

  body.addEventListener("click", async (e) => {
    const t = e.target;
    if (t.closest("#match-find")) {
      const res = body.querySelector("#match-results");
      try {
        const { matches } = await api("/api/admin/matches", { q: body.querySelector("#match-q").value, date: body.querySelector("#match-date").value });
        res.innerHTML = String(matches.length ? html`${matches.map((m) => html`<button type="button" class="match-option" data-pick="${m.id}">
          <strong>${m.home.name} v ${m.away.name}</strong><span class="muted small">${m.competition.name} · ${fmtFull(m.kickoff)} · ${m.status}</span></button>`)}`
          : html`<p class="muted">No matches found.</p>`);
      } catch (err) { notice(res, err.message); }
      return;
    }
    const pick = t.closest("[data-pick]");
    if (pick) {
      body.querySelector("[name=match_id]").value = pick.dataset.pick;
      body.querySelectorAll("[data-pick]").forEach((b) => b.classList.toggle("selected", b === pick));
      return;
    }
    if (t.closest("#hl-find")) {
      const msg = body.querySelector("#hl-find-msg");
      t.disabled = true; msg.textContent = "Searching…";
      try {
        const r = await api("/api/admin/highlights/find", { method: "POST" });
        msg.textContent = r.found ? `Found ${r.found} new video${r.found === 1 ? "" : "s"}.` : "Nothing new found.";
        await load();
      } catch (err) { msg.textContent = err.message; }
      t.disabled = false;
      return;
    }
    const hide = t.closest("[data-hide]");
    if (hide) {
      try { await api(`/api/admin/highlights/${hide.dataset.hide}`, { method: "PUT", body: { hidden: hide.dataset.hidden !== "true" } }); } catch (err) { alert(err.message); }
      await load();
    }
  });
  body.addEventListener("submit", async (e) => {
    if (e.target.id !== "hl-form") return;
    e.preventDefault();
    const d = formData(e.target);
    const msg = body.querySelector("#hl-msg");
    if (!d.match_id) return notice(msg, "Pick a match first.");
    try {
      await api("/api/admin/highlights", { method: "POST", body: { match_id: Number(d.match_id), url: d.url, title: d.title, channel: d.channel } });
      e.target.reset();
      body.querySelector("#match-results").innerHTML = "";
      notice(msg, "Added.", true);
      await load();
    } catch (err) { notice(msg, err.message); }
  });
}

// -- competitions ------------------------------------------------------------------------
async function competitions(ctx, body) {
  const load = async () => {
    const { competitions: list } = await api("/api/admin/competitions");
    body.innerHTML = String(list.length ? html`<p class="muted">Hidden competitions disappear from the public site. Their data is kept.</p>
      <div class="table-wrap"><table class="standings admin-table">
      <thead><tr><th>Competition</th><th>Code</th><th class="num">Matches</th><th>Table</th><th>Visible</th></tr></thead>
      <tbody>${list.map((c) => html`<tr><td>${c.competition_name}<div class="muted small">${c.country || ""}</div></td><td>${c.competition_code || ""}</td>
        <td class="num">${c.match_count}</td><td class="small">${c.standings_available === 0 ? "not provided" : c.standings_synced_at ? relativeAgo(c.standings_synced_at) : "not loaded"}</td>
        <td><label class="switch"><input type="checkbox" data-comp="${c.competition_id}" ${c.is_active ? "checked" : ""}> <span>${c.is_active ? "Shown" : "Hidden"}</span></label></td></tr>`)}</tbody></table></div>`
      : emptyState("No competitions yet", "They appear after the first sync with football-data.org."));
  };
  await load();
  body.addEventListener("change", async (e) => {
    const box = e.target.closest("[data-comp]");
    if (!box) return;
    try { await api(`/api/admin/competitions/${box.dataset.comp}`, { method: "PUT", body: { is_active: box.checked } }); } catch (err) { alert(err.message); }
    load();
  });
}

// -- announcements ----------------------------------------------------------------------
async function announcements(ctx, body) {
  let list = [];
  const form = (a = {}) => html`<form class="admin-form form-grid" id="ann-form" data-id="${a.announcement_id || ""}">
    <label class="full">Title<input name="title" required maxlength="120" value="${a.title || ""}"></label>
    <label class="full">Text<textarea name="description" maxlength="500" rows="2">${a.description || ""}</textarea></label>
    <label>Show from<input name="start_date" type="datetime-local" value="${toLocalInput(a.start_date)}"></label>
    <label>Show until<input name="end_date" type="datetime-local" value="${toLocalInput(a.end_date)}"></label>
    <label class="check full"><input type="checkbox" name="is_active" ${a.is_active === 0 ? "" : "checked"}> Active</label>
    <div class="full btn-row"><button class="btn btn-primary">${a.announcement_id ? "Save" : "Publish announcement"}</button></div>
    <div class="full" id="ann-msg"></div></form>`;
  const load = async () => {
    list = (await api("/api/admin/announcements")).announcements;
    body.querySelector("#ann-list").innerHTML = String(list.length ? html`<div class="table-wrap"><table class="standings admin-table">
      <thead><tr><th>Title</th><th>Active</th><th>Window</th><th></th></tr></thead>
      <tbody>${list.map((a) => html`<tr><td>${a.title}<div class="muted small wrap">${a.description || ""}</div></td><td>${a.is_active ? "yes" : "no"}</td>
        <td class="small">${a.start_date ? fmtFull(a.start_date) : "now"} → ${a.end_date ? fmtFull(a.end_date) : "no end"}</td>
        <td class="actions"><button class="btn btn-sm" data-edit="${a.announcement_id}">Edit</button><button class="btn btn-sm btn-danger" data-delete="${a.announcement_id}">Delete</button></td></tr>`)}</tbody></table></div>`
      : html`<p class="muted">No announcements.</p>`);
  };
  body.innerHTML = String(html`<section class="card admin-card"><div class="section-head"><h2>New announcement</h2></div><div id="ann-form-host">${form()}</div></section>
    <section class="section"><div class="section-head"><h2>Announcements</h2></div><div id="ann-list"></div></section>`);
  await load();
  body.addEventListener("click", async (e) => {
    const edit = e.target.closest("[data-edit]");
    if (edit) { body.querySelector("#ann-form-host").innerHTML = String(form(list.find((a) => a.announcement_id === Number(edit.dataset.edit)))); return; }
    const del = e.target.closest("[data-delete]");
    if (del && confirm("Delete this announcement?")) {
      try { await api(`/api/admin/announcements/${del.dataset.delete}`, { method: "DELETE" }); } catch (err) { alert(err.message); }
      load();
    }
  });
  body.addEventListener("submit", async (e) => {
    e.preventDefault();
    const f = e.target;
    const d = formData(f);
    const payload = { title: d.title, description: d.description, is_active: d.is_active === "on", start_date: toIso(d.start_date), end_date: toIso(d.end_date) };
    try {
      if (f.dataset.id) await api(`/api/admin/announcements/${f.dataset.id}`, { method: "PUT", body: payload });
      else await api("/api/admin/announcements", { method: "POST", body: payload });
      body.querySelector("#ann-form-host").innerHTML = String(form());
      notice(body.querySelector("#ann-msg"), "Saved.", true);
      load();
    } catch (err) { notice(f.querySelector("#ann-msg"), err.message); }
  });
}

// -- settings (10.5) ------------------------------------------------------------------------
async function settings(ctx, body) {
  const { settings: s, themes } = await api("/api/admin/settings");
  body.innerHTML = String(html`<section class="card admin-card"><form class="admin-form form-grid" id="settings-form">
    <label class="full">Website name<input name="website_name" required maxlength="60" value="${s.website_name}"></label>
    <label class="full">Featured competitions (codes, in order)<input name="featured_competitions" value="${s.featured_competitions}" placeholder="PL,PD,BL1,SA,FL1,CL"></label>
    <label>Default theme<select name="default_theme">${themes.map((t) => html`<option ${s.default_theme === t ? "selected" : ""}>${t}</option>`)}</select></label>
    <div class="full btn-row"><button class="btn btn-primary">Save settings</button></div>
    <div class="full" id="settings-msg"></div>
  </form><p class="muted small">The API key, database and security options live in the server's .env file and can't be changed here.</p></section>`);
  body.querySelector("#settings-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = body.querySelector("#settings-msg");
    try {
      await api("/api/admin/settings", { method: "PUT", body: formData(e.target) });
      notice(msg, "Saved. Visitors see the change on their next page load.", true);
    } catch (err) { notice(msg, err.message); }
  });
}

// -- users ----------------------------------------------------------------------------------
async function users(ctx, body, me) {
  const load = async () => {
    const { users: list } = await api("/api/admin/users");
    body.querySelector("#user-list").innerHTML = String(html`<div class="table-wrap"><table class="standings admin-table">
      <thead><tr><th>User</th><th>Role</th><th>Status</th><th></th></tr></thead>
      <tbody>${list.map((u) => html`<tr><td>${u.username}<div class="muted small">${u.email}</div></td><td>${u.role}</td>
        <td><span class="pill pill-${u.account_status === "active" ? "ok" : "warn"}">${u.account_status}</span></td>
        <td class="actions">${u.user_id === me.user_id ? html`<span class="muted small">you</span>` : html`
          <button class="btn btn-sm" data-role="${u.user_id}" data-value="${u.role === "admin" ? "editor" : "admin"}">Make ${u.role === "admin" ? "editor" : "admin"}</button>
          <button class="btn btn-sm" data-status="${u.user_id}" data-value="${u.account_status === "active" ? "disabled" : "active"}">${u.account_status === "active" ? "Disable" : "Enable"}</button>`}
          <button class="btn btn-sm" data-password="${u.user_id}">Set password</button></td></tr>`)}</tbody></table></div>`);
  };
  body.innerHTML = String(html`<section class="card admin-card"><div class="section-head"><h2>Add a user</h2></div>
    <form class="admin-form form-grid" id="user-form" autocomplete="off">
      <label>Username<input name="username" required pattern="[A-Za-z0-9_.\\-]{3,40}" maxlength="40"></label>
      <label>Email<input name="email" type="email" required maxlength="254"></label>
      <label>Role<select name="role"><option value="editor">editor (streams, announcements, sync)</option><option value="admin">admin (everything)</option></select></label>
      <label>Password (12+ characters)<input name="password" type="password" required minlength="12" autocomplete="new-password"></label>
      <div class="full btn-row"><button class="btn btn-primary">Create user</button></div><div class="full" id="user-msg"></div>
    </form></section>
    <section class="section"><div class="section-head"><h2>Users</h2></div><div id="user-list"></div></section>`);
  await load();
  body.addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = body.querySelector("#user-msg");
    try {
      await api("/api/admin/users", { method: "POST", body: formData(e.target) });
      e.target.reset();
      notice(msg, "User created.", true);
      load();
    } catch (err) { notice(msg, err.message); }
  });
  body.addEventListener("click", async (e) => {
    const b = e.target.closest("[data-role],[data-status],[data-password]");
    if (!b) return;
    let payload;
    let uid;
    if (b.dataset.role) { uid = b.dataset.role; payload = { role: b.dataset.value }; }
    else if (b.dataset.status) { uid = b.dataset.status; payload = { account_status: b.dataset.value }; }
    else {
      uid = b.dataset.password;
      const pw = prompt("New password (at least 12 characters). The user is signed out everywhere.");
      if (!pw) return;
      payload = { password: pw };
    }
    try { await api(`/api/admin/users/${uid}`, { method: "PUT", body: payload }); } catch (err) { alert(err.message); }
    load();
  });
}

// -- audit -------------------------------------------------------------------------------------
async function audit(ctx, body) {
  const { entries } = await api("/api/admin/audit");
  body.innerHTML = String(entries.length ? html`<div class="table-wrap"><table class="standings admin-table">
    <thead><tr><th>When</th><th>User</th><th>Action</th><th>Target</th><th>Details</th><th>IP</th></tr></thead>
    <tbody>${entries.map((a) => html`<tr><td class="small">${fmtFull(a.created_at)}</td><td>${a.username || "–"}</td><td>${a.action}</td>
      <td>${a.target || ""}</td><td class="small wrap">${a.details || ""}</td><td class="small">${a.ip || ""}</td></tr>`)}</tbody></table></div>`
    : html`<p class="muted">Nothing logged yet.</p>`);
}
