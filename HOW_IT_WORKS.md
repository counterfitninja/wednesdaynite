# How This App Works (Simple Guide)

This app helps you run weekly Wednesday football games:
- add/manage players
- record attendance
- create teams
- save scores
- track wins and attendance over time

---

## 1) What each page is for

- `/` (Home): Shows recent games. Also auto-creates the next Wednesday game if missing.
- `/login`: Admin login page.
- `/admin/games`: Main game management page.
- `/games/<id>`: Game details page (attendance + team actions).
- `/games/<id>/teams`: View or generate balanced teams.
- `/games/<id>/teams/manual`: Manually drag/split teams.
- `/admin/players`: Manage players and view attendance percentages.
- `/players`: Public player list (name-only, no admin actions).
- `/leaderboard`: Win/loss/draw leaderboard + attendance leaderboard.
- `/leaderboard/all-time`: Forever leaderboard spanning every season.
- `/seasons`: Browse the active season and archived season stats.
- `/admin/player-scores`: Review private season-based player rating snapshots.
- `/stats/goals`: All-time goals scored and conceded by each player's teams, combining pink and yellow appearances. These are team totals, not individual goals; abandoned games and games without both scores are excluded.
- `/stats/matchups`: All-time teammate/opponent frequencies for a selected player, plus optional multi-player combinations. All selected players must be on the main player's team for "with", or the opposing team for "against"; extra players are allowed. Split-team appearances are reported separately. Percentages use the main player's completed games; abandoned games, missing scores and invalid team assignments are excluded.
- `/import`: Import attendance from CSV.
- `/admin/settings`: Toggle notifications setting.

---

## 2) Weekly routine (recommended order)

Use this every week to avoid getting lost:

1. **Go to Admin Games** (`/admin/games`) and open the current game.
2. **Record attendance** on the game page:
   - Quick paste player names (bulk), or
   - Add individual player status (`playing`, `maybe`, `not_playing`).
3. **Generate teams** when enough players are marked `playing`:
   - Auto balanced teams (`/games/<id>/teams`), or
   - Manual teams (`/games/<id>/teams/manual`).
4. **After the match**, edit the game (`/games/<id>/edit`) and set the score.
5. **If the pitch is unavailable and the match never takes place**, mark it **Not played**. Use **Abandoned** if a scheduled match is cancelled or stopped.
6. **Check `/leaderboard`** to confirm wins/attendance updated.

---

## 3) Core concepts (important)

### A) Game statuses that matter

- A game can be **normal**, **Not played**, or **Abandoned**.
- Not-played and abandoned games are excluded from win and attendance stats.
- Marking either status clears the scores automatically.

### B) Attendance statuses

Each player can be marked as:
- `playing`
- `maybe`
- `not_playing`

Only `playing` counts as attendance for percentage stats.

### C) How attendance % is calculated

Attendance uses this denominator:
- all **past** games
- that are **played** (not abandoned or not played)

Formula:

`attendance % = (player playing count / total past played games) * 100`

So if someone didn’t play in one counted game, they won’t be 100%.

### D) Teams and leaderboard logic

- Team generator uses players marked `playing` and balances by `skill_rating`.
- Wins/losses/draws come from saved team assignments + final scores.
- Leaderboard is filtered to the **active season**.

### E) Season reset and archive

- Open **Admin → Settings** and use **Season reset** when the season ends.
- Enter the next season year and confirm.
- The previous season is archived, but no games, attendance or team assignments are deleted.
- Use `/seasons` to revisit any archived season's leaderboard and attendance stats.

### F) Recalculate player scores for the next season

- After the season ends, open **Admin → Settings → Recalculate player scores**.
- Select the source season and the later target season, then confirm.
- Only completed games with final scores and valid team assignments count.
  Abandoned, not-played, incomplete, and invalid-assignment records are excluded.
- Wins and losses move the rating away from the midpoint; games played moderate
  the effect so a small sample does not cause an extreme change. Draws count as
  games played but are neither wins nor losses.
- Ratings stay on the existing **1–5** scale. The previous season's rating is
  never overwritten; use `/admin/player-scores` to compare snapshots.
- A player with no eligible games carries forward their current rating and is
  marked for administrator review.
- Repeating a calculation for the same target season replaces only that
  target-season snapshot.

---

## 4) First-time setup checklist

1. Add players in `/admin/players`.
2. Confirm next game exists in `/admin/games` (home page usually auto-creates Wednesday).
3. Open game details and record attendance.
4. Generate teams.
5. Enter final score after playing.

---

## 5) Safe admin habits

- Prefer marking games **Not played** or **abandoned** over deleting historical data.
- Avoid deleting players unless necessary (it removes related attendance records).
- Use player aliases carefully for CSV import matching.
- Back up `football.db` before major edits/imports.

---

## 6) Quick troubleshooting

- **Can’t access admin pages**: Log in at `/login`.
- **Teams button not working**: Need at least 2 players marked `playing`.
- **Stats look wrong**: Check if a game is accidentally marked abandoned or not played.
- **Attendance seems low**: Remember the denominator excludes both statuses.
- **Import didn’t map names**: Check player name/alias consistency.

---

## 7) Fast "where do I click?" map

- Manage this week: `/admin/games` → open game → attendance/teams
- Enter result: `/games/<id>/edit`
- View season standings: `/leaderboard`
- Fix player records: `/admin/players`
- Bulk historical import: `/import`

---

If helpful, I can also create a **one-page “matchday cheat sheet”** version with only 8–10 steps and no technical detail.