# Research: Player Score Recalibration

## Decision: Preserve the existing 1–5 rating range

**Rationale**: `players.skill_rating` is already constrained to integers from 1
through 5 in the player create/edit flows, and team generation sorts directly on
that value. Reusing the range keeps current and recalculated ratings comparable
and avoids changing existing balancing behavior.

**Alternatives considered**:

- 0–100: rejected because it would require a compatibility conversion for the
  existing ratings and all current balancing assumptions.
- 1–10: rejected for the same compatibility reason.
- A separate range only for history: rejected because future team generation
  still consumes the current `players.skill_rating` field.

## Decision: Store immutable season snapshots and maintain the current rating

**Rationale**: Add a `player_skill_ratings` table keyed by player and target
season. Each row stores the resulting rating and the source counts used to
produce it. A successful recalculation updates the current
`players.skill_rating` after snapshots are written in the same transaction.
Older season rows remain unchanged; repeating a calculation replaces only the
same player's row for the same target season.

**Alternatives considered**:

- Overwrite `players.skill_rating` only: rejected because it destroys the
  historical value needed for auditability and comparison.
- Store only a JSON history field: rejected because it weakens uniqueness,
  filtering, and relational integrity.

## Decision: Use calendar-year seasons already used by the application

**Rationale**: Existing season behavior is controlled by
`settings.active_season_year`, derives game seasons from `games.date`, and
archives prior years without deleting records. The recalculation should accept a
source year and target year rather than introduce a second season identity
system.

**Alternatives considered**:

- Add a foreign-key season to every game: deferred because it is broader than
  this feature and would require migrating existing game data.
- Recalculate automatically after every game: rejected because the requirement
  is a next-season adjustment and administrators need a reviewable boundary.

## Decision: Deterministic wins/losses rule with confidence moderation

**Rationale**: The existing rating range and the specification require wins,
losses, games played, and reduced sensitivity for small samples. Version 1 will
use:

1. `performance = (wins - losses) / games_played` when games played is nonzero.
2. `confidence = min(games_played / 5, 1.0)`.
3. `raw_rating = 3 + (2 * performance * confidence)`.
4. Round to the nearest integer and clamp to the inclusive range 1–5.

Draws count in `games_played` and therefore reduce the magnitude of the
performance signal, but do not change the wins-minus-losses numerator. This
keeps a player near the midpoint when results are neutral and prevents a single
result from causing an extreme change.

**Alternatives considered**:

- Win rate alone: rejected because small samples can cause large swings.
- Fixed win/loss increments: rejected because it does not normalize participation.
- Margin-of-victory weighting: deferred because the request names wins/losses
  and adding score margin would create a new balancing signal.

## Decision: Carry forward the current rating for players with no eligible games

**Rationale**: A player with no valid completed games should not receive an
  invented result-based score or silently disappear from next-season balancing.
  The snapshot will copy the current 1–5 rating, record zero games/wins/losses,
  and use a `carried_forward` source marker so an administrator can identify it.

**Alternatives considered**:

- Assign the midpoint rating 3: rejected because it discards the player's
  existing manual assessment.
- Omit the player from the target season: rejected because team balancing would
  need an unclear fallback.

## Decision: Admin-only, confirmed, transactional recalculation

**Rationale**: Add a CSRF-protected administrator action in the existing settings
  workflow. The action identifies source and target years, calculates a complete
  review result, replaces same-target-season snapshots only after confirmation,
  and commits snapshots plus current ratings atomically. A failure leaves both
  the old current ratings and prior history unchanged.

**Alternatives considered**:

- Public or player-triggered recalculation: rejected by privacy and data-integrity
  requirements.
- Partial per-player commits: rejected because a failed run could create a
  mixed season with old and new ratings.
