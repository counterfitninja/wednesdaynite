# Admin Contract: Player Score Recalculation

This feature exposes an authenticated, server-rendered admin workflow rather
than a public API.

## Admin settings controls

The existing admin settings page provides:

- Source season year, defaulting to the active season.
- Target season year, defaulting to the next season and requiring a later year
  than the source year.
- A confirmation step explaining that same-target-season results will be
  recalculated while earlier history remains unchanged.

## Recalculation action

**Method**: `POST`

**Path**: `/admin/player-scores/recalculate`

**Form fields**:

- `source_season_year`: integer calendar year in the existing 2000–2100 range.
- `target_season_year`: integer calendar year greater than the source year.
- CSRF token accepted through the existing form-token mechanism.

**Authorization**:

- Unauthenticated requests are redirected or rejected by the existing
  `login_required` behavior.
- Missing or invalid CSRF tokens are rejected before any write.

**Success behavior**:

- The action calculates all player snapshots from eligible source games.
- It atomically writes target-season history rows and current ratings.
- The response renders or redirects to a review page containing:
  - source and target years;
  - eligible games used;
  - players recalculated;
  - players carried forward;
  - skipped/ineligible game counts;
  - each player's games, wins, losses, draws, previous rating, new rating,
    and source marker.

**Failure behavior**:

- Invalid year ranges return a clear admin validation message without writes.
- A database or calculation failure rolls back the full operation and reports a
  generic failure message without exposing secrets or SQL details.
- Existing current ratings and all historical snapshots remain unchanged.

## History review

The admin review surface lists a player's target-season snapshot and prior
snapshots in descending season order. Public player, leaderboard, share-link,
and unauthenticated team pages do not expose internal rating history.
