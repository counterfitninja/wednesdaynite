# Feature Specification: Player Score Recalibration

**Feature Branch**: `counterfitninja-clarify-feature-spec`

**Created**: 2026-12-20

**Status**: Draft

**Input**: User description: "based on the ammount of games played and wins/ lossed  i want give the players a new score ( while keeping the older one safe) this is to balence the teams based on who won or lost next season"

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Recalculate scores for a new season (Priority: P1)

An administrator starts a new season and recalculates each player's balancing score from the player's completed-game history, including games played and wins or losses.

**Why this priority**: Updated scores are needed to balance teams fairly in the next season.

**Independent Test**: Given players with completed game histories, an administrator can run the season recalculation and verify that each eligible player receives a new score based on the recorded results.

**Acceptance Scenarios**:

1. **Given** a player has completed games with recorded team assignments and final scores, **When** an administrator recalculates scores for the next season, **Then** the system creates a new score for that player using the configured scoring rule.
2. **Given** a player has no completed games in the source season, **When** an administrator recalculates scores, **Then** the system leaves the player eligible for the documented no-history handling and does not invent a result.
3. **Given** a game was abandoned or lacks a final score or team assignment, **When** scores are recalculated, **Then** that game is excluded from the player's win, loss, and played-game totals.

---

### User Story 2 - Preserve and review score history (Priority: P1)

An administrator reviews a player's current score alongside prior season scores without losing the historical values used for earlier team balancing.

**Why this priority**: Historical scores must remain trustworthy and auditable while the current score changes between seasons.

**Independent Test**: Recalculate a player's score twice for different seasons, then verify that both prior and current score records remain available and correctly associated with their seasons.

**Acceptance Scenarios**:

1. **Given** a player has an existing score, **When** a new season score is saved, **Then** the previous score remains unchanged in the player's score history.
2. **Given** a player has multiple season scores, **When** an administrator views the score history, **Then** each score is labeled with the season or calculation period that produced it.
3. **Given** a score recalculation is repeated for the same season, **When** the administrator confirms the operation, **Then** the system updates or replaces only that season's recalculated result and does not alter scores from other seasons.

---

### User Story 3 - Use the new score for team balancing (Priority: P2)

At the start of the next season, team balancing uses each player's new score while retaining access to historical scores for review.

**Why this priority**: The recalculated values are only useful if team balancing uses the intended season's scores.

**Independent Test**: Create players with different recalculated scores, start a new season, and verify that the balancing workflow uses the current season score for its player comparisons.

**Acceptance Scenarios**:

1. **Given** a player has a score for the new season, **When** teams are balanced for that season, **Then** the new-season score is used instead of an older score.
2. **Given** a player has no score for the new season, **When teams are balanced, **Then** the system follows the existing manual-adjustment or missing-score behavior and does not silently use an unrelated historical score.

---

### Edge Cases

- A player with zero completed games receives the documented default or manual-review treatment and is not assigned a result-based score from missing data.
- Draws count as completed games but are neither wins nor losses unless the selected scoring rule explicitly defines another treatment.
- A game with a missing final score, missing team assignment, or an abandoned status is excluded from recalculation.
- A player who changes teams during a season is evaluated using the recorded team assignment for each completed game.
- Recalculation must be safe to retry for the same season without creating duplicate active scores.
- If recalculation cannot be completed, the system reports the failure and preserves all existing scores and historical records.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST allow an authenticated administrator to start a score recalculation for a specified season or calculation period.
- **FR-002**: The system MUST calculate each eligible player's new score from completed games played during the selected period using a wins/losses adjustment moderated by a games-played confidence factor. The rule MUST increase with wins, decrease with losses, and reduce sensitivity for players with fewer games; its fixed weights and score range MUST be documented before implementation.
- **FR-003**: The system MUST count only games with a final score and recorded team assignment, and MUST exclude abandoned games from all recalculation totals.
- **FR-004**: The system MUST retain the previous score as an immutable historical record when a new season score is created.
- **FR-005**: The system MUST associate each score with the player and the season or calculation period that produced it.
- **FR-006**: The system MUST prevent duplicate active score records for the same player and season while allowing recalculation of that season after administrator confirmation.
- **FR-007**: The system MUST provide administrators with a reviewable result for each player, including the source period, games played, wins, losses, and resulting score.
- **FR-008**: The system MUST preserve existing scores and score history if a recalculation fails or is cancelled.
- **FR-009**: Team balancing for a season MUST use that season's score when one exists, while retaining the existing path for manual adjustment or missing scores.
- **FR-010**: The system MUST restrict score recalculation and score-history management to authenticated administrators.
- **FR-011**: The system MUST keep internal scores and score history out of public player views unless an existing administrator-authorized view already exposes them.

### Key Entities *(include if feature involves data)*

- **Player Score**: A player's balancing score for one season or calculation period, including the resulting score, source period, and calculation status.
- **Score History**: The ordered set of a player's prior and current Player Score records; historical records remain unchanged after later recalculations.
- **Season**: The competition or match period used to group games and identify which score team balancing should use.
- **Completed Game Result**: A played game with a final score and recorded team assignment, used as the source for games played, wins, and losses.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: An administrator can recalculate scores for a season and review the result for every eligible player in under 5 minutes for a season containing up to 500 players and 10,000 games.
- **SC-002**: In validation scenarios with known game histories, 100% of eligible players receive the score expected from the documented rule, and 100% of excluded games are omitted from the calculation.
- **SC-003**: After a new-season recalculation, 100% of sampled players retain their prior score values and can be associated with the season that produced each value.
- **SC-004**: Team balancing uses the new-season score for 100% of players who have one, with no silent fallback to an unrelated historical score.
- **SC-005**: Administrators can identify the source period, games played, wins, losses, and resulting score for every recalculated player without inspecting implementation details.

## Assumptions

- The feature is used by authenticated administrators during season setup; it does not automatically recalculate scores after every game.
- Existing game records already identify participating teams and final scores when a game is complete.
- Wins and losses are determined from the final score and recorded team assignment; draws are retained as played games but do not count as either a win or a loss by default.
- Existing team-balancing workflows can consume a player's current season score and continue to support manual adjustment.
- Completed-season results and historical scores are not rewritten by later recalculations.
- Player score history is private administrative data and is not added to public views by this feature.
- The score rule uses the selected wins/losses adjustment with a games-played confidence factor; exact weights and score range are a planning-time calibration decision, not a user-facing feature choice.
