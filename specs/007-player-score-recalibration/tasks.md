---

description: "Executable task list for Player Score Recalibration"
---

# Tasks: Player Score Recalibration

**Input**: Design documents from `/specs/007-player-score-recalibration/`

**Prerequisites**: `plan.md`, `spec.md`, `research.md`, `data-model.md`, `contracts/player-score-recalculation.md`, `quickstart.md`

**Organization**: Tasks are grouped by user story so each story can be implemented and tested independently after the foundational schema and calculation contracts are available.

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Establish focused test and presentation touchpoints in the existing Flask application.

- [X] T001 [P] Create the focused regression test module scaffold and isolated database helpers in `tests/test_player_scores.py`.
- [X] T002 [P] Create the server-rendered admin score review template shell in `templates/admin_player_scores.html`.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Add the shared persistence and calculation foundations required by every user story.

**⚠️ CRITICAL**: No user story work can begin until this phase is complete.

- [X] T003 Add the idempotent `player_skill_ratings` schema migration, foreign key, unique key, indexes, and validation checks in `app.py`, citing `data-model.md` fields `Player Skill Rating.id`, `Player Skill Rating.player_id`, `Player Skill Rating.season_year`, `Player Skill Rating.source_season_year`, `Player Skill Rating.rating`, `Player Skill Rating.games_played`, `Player Skill Rating.wins`, `Player Skill Rating.losses`, `Player Skill Rating.draws`, `Player Skill Rating.source`, `Player Skill Rating.algorithm_version`, and `Player Skill Rating.calculated_at`.
- [X] T004 Implement shared eligible-game loading and per-player result aggregation helpers in `app.py`, using `data-model.md` fields `Game.date`, `Game.team1_score`, `Game.team2_score`, `Game.is_abandoned`, and `Team Assignment.team_number` to exclude abandoned, incomplete, wrong-season, and invalid-team records.
- [X] T005 Implement the transactional recalculation service in `app.py` that prepares one snapshot per player, carries forward the current rating for zero eligible games, updates `players.skill_rating` only after snapshot preparation succeeds, and rolls back all writes on failure.
- [X] T006 [P] Add foundational unit tests in `tests/test_player_scores.py` for schema creation on a fresh database, repeat-safe initialization, foreign-key behavior, and preservation of existing `players.skill_rating` values before a recalculation commit.

**Checkpoint**: The schema, aggregation contract, deterministic calculation service, and rollback behavior are ready for story implementation.

---

## Phase 3: User Story 1 - Recalculate Scores for a New Season (Priority: P1) 🎯 MVP

**Goal**: An administrator can select source and target seasons, calculate new 1–5 ratings from completed results, and review the run summary.

**Independent Test**: Seed completed and excluded games, authenticate as an administrator, submit the recalculation form with valid source and target years, and verify the returned player results and persisted current ratings.

### Tests for User Story 1

- [X] T007 [P] [US1] Add unit tests in `tests/test_player_scores.py` for the v1 formula from `data-model.md`: wins minus losses, games-played confidence, draw handling, nearest-integer rounding, and 1–5 clamping.
- [X] T008 [P] [US1] Add eligibility tests in `tests/test_player_scores.py` covering source-year filtering and exclusion of abandoned games, missing scores, missing assignments, and invalid team numbers.
- [X] T009 [P] [US1] Add route tests in `tests/test_player_scores.py` for unauthenticated access, missing/invalid CSRF tokens, invalid year ranges, valid recalculation, and a failed run that leaves the database unchanged.

### Implementation for User Story 1

- [X] T010 [US1] Implement the authenticated, CSRF-protected `POST /admin/player-scores/recalculate` contract in `app.py`, validating `source_season_year` and `target_season_year` and returning clear admin-facing validation or failure messages.
- [X] T011 [US1] Add source/target season controls and confirmation text to `templates/admin_settings.html`, including links to the review result and preserving the existing season reset workflow.
- [X] T012 [US1] Render the recalculation summary in `templates/admin_player_scores.html`, showing source/target years, eligible games, recalculated players, carried-forward players, skipped records, and each player's games, wins, losses, draws, previous rating, new rating, and source.

**Checkpoint**: User Story 1 is independently usable as the MVP: an administrator can run and review a safe next-season recalculation.

---

## Phase 4: User Story 2 - Preserve and Review Score History (Priority: P1)

**Goal**: Administrators can inspect current and prior season snapshots while repeated recalculation changes only the selected target season.

**Independent Test**: Seed snapshots for multiple seasons, recalculate one target season twice, and verify older rows and their ratings remain unchanged while the selected target row is replaced safely.

### Tests for User Story 2

- [X] T013 [P] [US2] Add history-preservation tests in `tests/test_player_scores.py` for immutable prior-season rows, same-target-season replacement, unique `(player_id, season_year)`, and carried-forward source markers.
- [X] T014 [P] [US2] Add admin review tests in `tests/test_player_scores.py` for descending season ordering, previous/current rating display, and exclusion of rating history from public player and leaderboard responses.

### Implementation for User Story 2

- [X] T015 [US2] Add the administrator history query and context builder in `app.py`, using `data-model.md` fields `Player Skill Rating.player_id`, `Player Skill Rating.season_year`, `Player Skill Rating.source_season_year`, `Player Skill Rating.rating`, `Player Skill Rating.games_played`, `Player Skill Rating.wins`, `Player Skill Rating.losses`, `Player Skill Rating.draws`, `Player Skill Rating.source`, `Player Skill Rating.algorithm_version`, and `Player Skill Rating.calculated_at`.
- [X] T016 [US2] Complete the history view in `templates/admin_player_scores.html` so administrators can compare the selected target snapshot with prior seasons and understand carried-forward or recalculated sources without exposing internal ratings publicly.

**Checkpoint**: User Stories 1 and 2 both work: recalculation is auditable, retryable, and does not rewrite earlier score history.

---

## Phase 5: User Story 3 - Use the New Score for Team Balancing (Priority: P2)

**Goal**: Future team generation uses the recalculated current rating while preserving existing manual assignment and regeneration behavior.

**Independent Test**: Recalculate ratings for a target season, create a new game with eligible attendance, generate teams, and verify team generation reads the updated current ratings without consulting an unrelated historical snapshot.

### Tests for User Story 3

- [X] T017 [P] [US3] Add team-generation regression tests in `tests/test_player_scores.py` proving generated teams consume updated `players.skill_rating`, historical rows do not override the current value, and manual team assignments remain available.

### Implementation for User Story 3

- [X] T018 [US3] Update the team-generation path in `app.py` to explicitly use the recalculated current `players.skill_rating` value, preserve the existing equal-rating shuffle and assignment pattern, and retain the existing manual fallback when a current rating requires administrator adjustment.

**Checkpoint**: All three user stories are complete and the next season's generated teams use the recalculated current ratings without changing historical games or assignments.

---

## Phase 6: Polish & Cross-Cutting Concerns

**Purpose**: Finish documentation, observability, and end-to-end validation.

- [X] T019 [P] Document the administrator recalculation workflow, 1–5 score range, carry-forward behavior, and rating-history privacy in `README.md` and `HOW_IT_WORKS.md`.
- [X] T020 [P] Add structured recalculation outcome logging in `app.py` that records source/target years, eligible-game count, recalculated count, carried-forward count, and failure status without logging player contact details, secrets, or raw database errors.
- [X] T021 Run the scenarios in `specs/007-player-score-recalibration/quickstart.md`, the focused `tests/test_player_scores.py` suite, the full `pytest` suite, and `git diff --check`; resolve any failures before marking the feature complete.

---

## Dependencies & Execution Order

### Phase Dependencies

- **Phase 1 (Setup)** has no dependencies and can begin immediately.
- **Phase 2 (Foundational)** depends on Phase 1 and blocks all user-story phases.
- **Phase 3 (US1)** depends on Phase 2 and is the MVP.
- **Phase 4 (US2)** depends on the snapshot behavior from Phase 2 and the recalculation contract from US1.
- **Phase 5 (US3)** depends on the current-rating update from US1 and the history safeguards from US2.
- **Phase 6 (Polish)** depends on the desired user stories being complete.

### User Story Dependencies

```mermaid
graph TD
    Setup[Phase 1 Setup] --> Foundation[Phase 2 Foundational]
    Foundation --> US1[US1 Recalculate]
    Foundation --> US2[US2 History Review]
    US1 --> US2
    US2 --> US3[US3 Team Balancing]
    US3 --> Polish[Phase 6 Polish]
```

### Within Each User Story

- Tests should be written before the corresponding implementation and should fail for the missing behavior.
- Shared schema and calculation helpers must exist before route or template integration.
- Route behavior must be complete before end-to-end template assertions.
- A story checkpoint must pass before dependent story work begins.

## Parallel Opportunities

- T001 and T002 can run in parallel because they touch different files.
- T006 can be developed alongside T003–T005 after the intended schema and calculation contracts are agreed, then run once those implementations exist.
- T007, T008, and T009 can run in parallel because they are separate test concerns in the same focused test module and do not change production code.
- T013 and T014 can run in parallel because they cover persistence and presentation behavior separately.
- T017 can run in parallel with T015–T016 because it validates the existing team-generation integration independently.
- T019 and T020 can run in parallel with each other after story behavior stabilizes.

## Parallel Example: User Story 1

```text
Task: "Add formula tests in tests/test_player_scores.py"
Task: "Add eligibility tests in tests/test_player_scores.py"
Task: "Add route authorization and rollback tests in tests/test_player_scores.py"
```

## Parallel Example: User Story 2

```text
Task: "Add history-preservation tests in tests/test_player_scores.py"
Task: "Add admin history visibility tests in tests/test_player_scores.py"
```

## Implementation Strategy

### MVP First (User Story 1 Only)

1. Complete Phase 1 setup.
2. Complete Phase 2 foundational schema, aggregation, formula, and transaction work.
3. Complete Phase 3 User Story 1.
4. Run the focused score suite and manual quickstart validation.
5. Stop for review or deployment before adding history browsing and team-balancer regression work.

### Incremental Delivery

1. Foundation ready: schema and calculation service are safe to exercise.
2. US1 delivers administrator-triggered recalculation and review.
3. US2 adds durable multi-season history and audit visibility.
4. US3 locks integration with future team generation.
5. Polish adds documentation, safe observability, and full-suite validation.
