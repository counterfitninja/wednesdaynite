# Implementation Plan: Player Score Recalibration

**Branch**: `007-player-score-recalibration` | **Date**: 2026-12-20 | **Spec**: [spec.md](spec.md)

**Input**: Feature specification from `/specs/007-player-score-recalibration/spec.md`

## Summary

Add an administrator-controlled season recalculation that derives each player's new
1–5 balancing rating from completed game results while preserving prior ratings in
season-specific history. The implementation will reuse the existing Flask,
SQLite, session authentication, CSRF protection, season-year handling, and
team-generation path. A deterministic v1 rule will use wins minus losses,
moderated by a games-played confidence factor, then update the current
`players.skill_rating` only after the historical snapshot transaction succeeds.

## Technical Context

**Language/Version**: Python 3.10+ (existing application baseline)

**Primary Dependencies**: Flask 3.1.x, Werkzeug 3.1.x, SQLite standard library, Jinja templates, pytest

**Storage**: SQLite file database; additive schema migration from `init_db()`

**Testing**: pytest with the existing isolated SQLite fixtures and focused route/service regression tests

**Target Platform**: Server-rendered Flask web application on the existing Linux/Azure deployment target

**Project Type**: Web application

**Performance Goals**: Complete calculation and review generation within 5 minutes for up to 500 players and 10,000 games; use one bounded read/calculation/write transaction for normal operation

**Constraints**: Preserve the existing 1–5 rating range; do not mutate historical games or team assignments; admin authentication and CSRF are mandatory; no new runtime dependency or external service

**Scale/Scope**: One active calendar-year season at a time, with archived years retained; up to 500 players and 10,000 source games per calculation

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

- **Matchday Value First**: PASS — the feature directly improves next-season team balancing and keeps the action in the existing admin workflow.
- **Data Integrity Over Convenience**: PASS — completed-game eligibility is explicit, abandoned games are excluded, prior ratings are immutable snapshots, and same-season recalculation is idempotent.
- **Secure by Default**: PASS — recalculation and history management are administrator-only state changes protected by the existing CSRF requirement; no private ratings are exposed publicly.
- **Tested, Observable, and Verifiable**: PASS — focused calculation, migration, authorization, retry, and historical-preservation tests are required; the admin result includes source counts and outcome totals.
- **Simple, Accessible, and Maintainable**: PASS — the design uses existing Flask/SQLite/Jinja patterns, keeps calculation logic independently testable, and presents results in readable text rather than color-only cues.
- **Privacy and Scoped Sharing**: PASS — ratings and history stay in authenticated admin views and are excluded from public player views.
- **Operational constraints**: PASS — the additive migration is idempotent, foreign keys remain enabled, and the quickstart includes a backup-before-schema-change reminder.

## Project Structure

### Documentation (this feature)

```text
specs/007-player-score-recalibration/
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   └── player-score-recalculation.md
└── tasks.md
```

### Source Code (repository root)

```text
app.py                              # schema migration, calculation helpers, admin routes
templates/
├── admin_settings.html             # season recalculation controls
└── admin_player_scores.html        # reviewable recalculation results/history
tests/
└── test_player_scores.py           # calculation, route, migration, and preservation coverage
```

**Structure Decision**: Extend the existing single-file Flask application and
server-rendered admin templates. Keep score calculation in pure helpers inside
`app.py` until a broader service extraction is justified; expose no public API.
Add one focused test module rather than spreading feature behavior across
unrelated statistics tests.

## Complexity Tracking

No constitution violations require a complexity exception.
