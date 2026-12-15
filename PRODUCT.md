# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Football fans following matches live, mostly on a phone while the games are on. Their job: see the current score, minute and what just happened (goals, cards, subs, lineups, commentary) at a glance, and move quickly between the matches they care about. Catching up afterwards (results, tables, highlights) is secondary.

## Product Purpose

Zaki Streams is a free-to-access football site: live scores, fixtures, results, competitions, league tables, top scorers, per-match details (events timeline, lineups with a pitch view, statistics, text commentary) and highlight videos of finished matches. Success is a fan trusting what the page shows during a live match without cross-checking elsewhere.

## Positioning

It never makes data up. When a source leaves something out, the page says "not provided" or "not covered"; when a sync fails, stored data is served under a "may be outdated" banner; a missing figure shows as a dash, never as 0. Every source is credited (football-data.org for fixtures, scores and tables; ESPN for match details; official YouTube channels for highlights). Honesty about data state is the product's claim, not a footnote.

## Operating Context

- Used during live matches: scores push to the browser over Server-Sent Events (30 s sync while live, 5 min otherwise), with polling fallback. The changed match flashes, gold for a goal.
- Kick-off times are shown in the visitor's local time zone.
- Free-tier data: football-data.org scores may be delayed; free plan covers 12 competitions (PL, ELC, PD, BL1, SA, FL1, DED, PPL, BSA, CL, EC, WC). Europa League stays empty on the free plan. Saudi Pro League schedule comes from ESPN.
- Admins and editors run the site from `/admin`: sync health, request budget, streams, highlights, competitions, announcements, settings, users, audit log.

## Capabilities and Constraints

- Stack: Python 3.12 + Flask, SQLite, vanilla JS SPA (ES modules, no build step), runs on free-tier hosts. Strict CSP: scripts and styles from this site only.
- Public pages: Home, Live, Fixtures, Results, Competitions, Competition, Standings, Match (overview, events, lineups/pitch, stats, commentary, highlights, player), Search.
- Data-state vocabulary is part of the product: "not provided", "not covered", "not available in your region", "may be outdated", "Half-time" (for every break in play), penalties shown apart from the score.
- ESPN is an unofficial, undocumented source and can stop without notice; the UI must degrade to "not covered" cleanly.
- Highlights play only in YouTube's privacy-mode player, loaded on press; some videos are region-blocked by the uploader.
- **Open decision: streaming policy.** The README, footer and admin flow state that video only comes from broadcasters authorised to stream a match (licence reference required, regions enforced, URLs never sent to the browser). The latest commit adds automatic discovery of streams on a third-party site (808fubo30.com) and a local HLS proxy. Which of these is the product's policy is undecided. Until it is settled, design work covers scores, data and official highlights, not the third-party stream discovery.

## Brand Commitments

- Name: **Zaki Streams** (site name is admin-editable).
- Footer line: "Free to access." plus the data credit and streaming statement.
- Five user-selectable dark colour themes exist; the default is crimson #8F0B0B with navy #03033B (README calls this the Zaki Streams default). Admins set the default theme.
- Voice in copy: plain, factual, short; states limits openly.

## Evidence on Hand

- Real data only, from football-data.org, ESPN and official YouTube channels. No testimonials, user counts, press or partnerships exist; do not invent any.
- 118 automated tests; pages checked in a browser on desktop and mobile (per README).

## Product Principles

1. Show the truth about the data, including when it is missing, late or unofficial.
2. Live first: the current state of a match must be readable in a glance on a phone.
3. Credit every source where its data appears.
4. Free and light: no sign-up for visitors, nothing that needs a build step or paid hosting.

## Accessibility & Inclusion

No formal standard confirmed. The existing UI has a skip link, visible focus rings and labelled controls; keep at least that.
