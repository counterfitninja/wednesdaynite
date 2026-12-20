# Data Model: Player Score Recalibration

## Existing entities used as inputs

### Player

- Existing table: `players`
- Existing fields used: `id`, `name`, `skill_rating`
- `skill_rating` remains the current balancing value and stays within 1–5.
- A successful target-season recalculation updates this field only after the
  corresponding history snapshots are ready.

### Game

- Existing table: `games`
- Fields used: `id`, `date`, `team1_score`, `team2_score`, `is_abandoned`
- Eligible source games have a selected calendar year, both final scores, and an
  active status (`is_abandoned` is `NULL` or `0`).

### Team Assignment

- Existing table: `team_assignments`
- Fields used: `game_id`, `player_id`, `team_number`
- Only assignments for team 1 or team 2 contribute to a player's result.
- The existing unique `(game_id, player_id)` relationship prevents counting one
  player twice for the same game.

### Settings

- Existing table: `settings`
- Field used: `active_season_year`
- The target year defaults to the next active season year but is submitted
  explicitly with each recalculation.

## New entity

### Player Skill Rating

Table: `player_skill_ratings`

| Field | Type | Rules |
|-------|------|-------|
| `id` | integer | Primary key |
| `player_id` | integer | Required foreign key to `players.id` |
| `season_year` | integer | Required target season year; part of unique key |
| `source_season_year` | integer | Required source results year |
| `rating` | integer | Required, inclusive range 1–5 |
| `games_played` | integer | Required, non-negative |
| `wins` | integer | Required, non-negative, no greater than games played |
| `losses` | integer | Required, non-negative, no greater than games played |
| `draws` | integer | Required, non-negative, and consistent with games played |
| `source` | text | `recalculated`, `carried_forward`, or `manual` |
| `algorithm_version` | text | Required for recalculated snapshots; identifies formula |
| `calculated_at` | timestamp | Required creation/update timestamp |

Constraints and indexes:

- Unique `(player_id, season_year)`; same-season recalculation updates only that
  row.
- Foreign key to `players` with explicit delete handling that preserves or
  reconciles history during player merge/delete operations.
- Index `(season_year, player_id)` for season review and current-season lookup.
- Check constraints enforce rating and non-negative count ranges where SQLite
  supports the required expression; application validation remains mandatory.

## Relationships and lifecycle

```text
Player 1 ────< Player Skill Rating >──── 1 target Season Year
   │
   └────< Team Assignment >──── Game
                                │
                                └── source Season Year from date
```

1. A player starts with the existing current rating.
2. An administrator selects source and target years.
3. Eligible game results are aggregated by player.
4. One snapshot is prepared for every player: `recalculated` when games exist,
   otherwise `carried_forward`.
5. The target-season snapshot rows and current `players.skill_rating` values are
   committed together.
6. Repeating the same target season replaces only that target-season snapshot;
   earlier seasons remain immutable.

## Derived calculation

For a player with `games_played > 0`:

```text
performance = (wins - losses) / games_played
confidence = min(games_played / 5, 1.0)
raw_rating = 3 + (2 * performance * confidence)
rating = clamp(round(raw_rating), 1, 5)
```

For zero eligible games, `rating` is the player's current 1–5 value and
`source` is `carried_forward`.
