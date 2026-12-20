# Quickstart: Player Score Recalibration

## Prerequisites

- Use a test database or a backup copy of `football.db`; do not run the first
  schema migration against the only production database copy.
- Set `ADMIN_PASSWORD` and `SECRET_KEY` in the environment.
- Install the existing dependencies from `requirements.txt`.

## Automated validation

From the repository root:

```powershell
pytest tests/test_player_scores.py
pytest
git diff --check
```

The focused suite must cover:

1. The 1–5 deterministic formula for wins, losses, draws, low sample sizes,
   and clamping.
2. Exclusion of abandoned, incomplete-score, wrong-season, and invalid-team
   assignment records.
3. Carry-forward behavior for players with no eligible games.
4. Snapshot preservation across different target seasons and idempotent
   replacement for the same target season.
5. Atomic rollback when calculation or persistence fails.
6. Authentication and CSRF rejection for the admin action.
7. Team generation consuming the updated `players.skill_rating`.

## Manual smoke test

1. Log in as an administrator and create at least three players with different
   existing 1–5 ratings.
2. Create completed games in one source year with recorded team assignments,
   including one win, one loss, and one draw for different players.
3. Add an abandoned or incomplete game and confirm it is not eligible.
4. Open Admin → Settings, select the source year and a later target year, and
   confirm the recalculation.
5. Verify the review result shows games, wins, losses, draws, previous ratings,
   new ratings, and carried-forward markers.
6. Verify the target-season rows exist and the previous season's values are
   unchanged.
7. Generate teams for a new game and verify the updated current ratings are
   used; verify the public leaderboard and player views do not expose history.
8. Repeat the same target-year calculation and verify only that target year's
   snapshots change.
