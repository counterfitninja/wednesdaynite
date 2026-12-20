# Wednesday Night FC Improvement Backlog

## Completed work from main

### OCR Import Mobile and Ignore Text
- [x] Identify the image-share OCR workflow and its extraction paths.
- [x] Stack the preview and extraction panels on smaller screens and make controls easy to tap.
- [x] Add a persistent, configurable exact-match ignore list for browser, server, and text extraction.
- [x] Run focused validation and review the final diff.

Review: Focused candidate filtering, syntax validation, editor diagnostics, and
`git diff --check` passed.

### Admin Games Unpaid Count
- [x] Reuse existing payment rules to calculate unpaid playing players per game.
- [x] Display the unpaid count on the admin games screen.
- [x] Run focused validation and review the final diff.

Review: Admin game rows show unpaid playing players, excluding exempt players
and paid attendance.

### Sticker Packet Feature
- [x] Add sticker player data model and image storage helpers.
- [x] Build routes to manage uploads and open a six-player packet.
- [x] Create the sticker packet page with upload form and reveal UI.
- [x] Link the feature from navigation/help text.
- [x] Run focused validation and note results.

Review: Added `/stickers` management and `/stickers/open` packet generation;
`python -m py_compile app.py` passed.

### Season Momentum Stat
- [x] Add reusable momentum calculator using last 8 weeks vs season win rate.
- [x] Add `/stats/momentum` route with leaderboard-style trend table and highlights.
- [x] Add a "Hot right now" stat card and row badge to main wins leaderboard.
- [x] Link momentum page from base nav and all stats quick-nav bars.
- [x] Run focused validation and note results.

Review: Added the reusable momentum calculation, stats page, and leaderboard
highlights; syntax validation passed.

### Form Guide (Last 5)
- [x] Add leaderboard-side query logic to compute each player's last five scored outcomes (W/D/L).
- [x] Pass a per-player form guide map into leaderboard template rendering.
- [x] Add a new `Form (L5)` column with compact W/D/L dots in the wins table.
- [x] Keep leaderboard sorting behavior unchanged.
- [x] Run focused validation and note results.

Review: Added the current-year five-result W/D/L form guide; syntax validation
and editor diagnostics passed.

Prioritized backlog based on the codebase and UI review. Work from top to bottom unless a task is intentionally deferred.

## Phase 1 — Safety and foundations

- [ ] Remove password-related debug logging from the login flow.
- [ ] Add CSRF protection to all state-changing forms and POST routes.
- [ ] Configure secure session cookies and validate the login `next` URL.
- [ ] Replace `print()` diagnostics with structured application logging.
- [ ] Add basic error pages for 403, 404, and 500 responses.
- [ ] Add focused automated tests for authentication, attendance, scores, payments, teams, imports, and abandoned games.
- [ ] Replace homepage/admin game-list N+1 attendance queries with grouped aggregate queries.

## Phase 2 — Matchday experience

- [ ] Redesign the home page as a matchday dashboard centered on the next game.
- [ ] Add next-match details, attendance counts, payment status, and primary matchday actions.
- [ ] Add quick actions for attendance, teams, final score, leaderboard, and help.
- [ ] Restructure the game detail page into clear Attendance, Payments, Teams, and Result sections.
- [ ] Add a sticky mobile match summary and action bar to the game detail page.
- [ ] Add clear success, error, loading, and empty-state feedback to admin workflows.

## Phase 3 — Navigation and responsive UI

- [ ] Simplify the main navigation into Matchday, Stats, and Admin groups.
- [ ] Rename or fix confusing navigation labels, especially the visible `Teams` link.
- [ ] Add a mobile-friendly navigation pattern for Home, Games, Stats, and Admin.
- [ ] Replace key mobile tables with responsive cards where appropriate.
- [ ] Improve the admin games view for mobile-first scanning and actions.
- [ ] Add visible focus states, semantic landmarks, keyboard support, and accessible form errors.
- [ ] Ensure status and team colors are not the only way information is communicated.

## Phase 4 — Shared visual system

- [ ] Move repeated inline styles from templates into `static/app.css`.
- [ ] Define shared color, spacing, typography, button, badge, card, table, and form styles.
- [ ] Create reusable template partials for page headers, alerts, pagination, empty states, and status badges.
- [ ] Standardize button hierarchy and terminology across public and admin pages.
- [ ] Add concise helper text below settings and controls where behavior is not obvious.

## Phase 5 — Team and attendance workflows

- [ ] Make manual team assignment usable without drag and drop on mobile.
- [ ] Add explicit move-to-team, unassign, and optional swap controls.
- [ ] Show live team player counts, skill totals, and balance difference.
- [ ] Add attendance editing controls that are easier to use than large multi-select lists.
- [ ] Add undo or safer recovery for destructive player/game actions.

## Phase 6 — Backend maintainability

- [ ] Split `app.py` into blueprints, database helpers, route modules, and service modules.
- [ ] Extract team balancing, statistics, OCR, payment, and image-processing logic into services.
- [ ] Introduce a lightweight versioned migration system instead of growing `init_db()` conditionals.
- [ ] Enable SQLite foreign keys and review cascade/delete behavior.
- [ ] Add an application factory and test database configuration.
- [ ] Add request and database timing instrumentation for slow pages.

## Phase 7 — PWA, notifications, and deployment

- [ ] Replace browser-only timer reminders with reliable scheduled or Web Push notifications.
- [ ] Request notification permission only after an explicit user action.
- [ ] Improve service-worker cache versioning, activation cleanup, and offline fallback behavior.
- [x] Remove server-side OCR and heavyweight OCR model dependencies; keep image extraction browser-only with text fallback.
- [x] Remove known retired OCR model caches during application startup.
- [ ] Add an admin backup/export workflow and document restore verification.

## Review checklist

- [ ] Run focused regression tests after each feature group.
- [ ] Test desktop and mobile layouts at representative widths.
- [ ] Run `python -m py_compile app.py` and editor diagnostics.
- [ ] Run `git diff --check`.
- [ ] Update `README.md`, `HOW_IT_WORKS.md`, and `CHANGELOG.md` when behavior changes.

## Completed work archive

- Admin games unpaid count.
- Sticker packet feature.
- Season momentum statistic.
- Leaderboard form guide for the last five games.