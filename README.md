# ⚽ Wednesday Night FC Tracker

Simple Flask app for managing weekly casual football games:
- track attendance
- generate/manual teams
- record scores
- view win + attendance leaderboards
- view all-time team goals scored and conceded per player
- mark matches as abandoned or not played (both excluded from stats)

## Tech Stack
- Python + Flask
- SQLite (local file DB)
- Server-rendered HTML templates (Jinja)
- Optional Gunicorn for deployment
- Browser-based image text extraction where supported; the server does not run OCR models.

## Prerequisites
- Python 3.10+ (recommended)
- `pip`
- PowerShell (for Windows setup commands below)

## Project Layout
- `app.py` — main Flask app, routes, DB init/migrations
- `templates/` — HTML pages
- `static/` — service worker, manifest, client JS
- `requirements.txt` — Python dependencies
- `Procfile` — deployment entry (`gunicorn app:app`)

## Project Docs
- [CHANGELOG.md](CHANGELOG.md) — tracked release history and notable changes
- [RELEASE_CHECKLIST.md](RELEASE_CHECKLIST.md) — pre-release and post-deploy verification steps
- [HOW_IT_WORKS.md](HOW_IT_WORKS.md) — plain-English walkthrough of weekly app flow

## Local Setup (Windows / PowerShell)
1. Open terminal in project root.
2. Create and activate virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

3. Install dependencies:

```powershell
pip install -r requirements.txt
```

The application removes known EasyOCR/Torch model-cache directories at startup. The
next dependency installation will not reinstall those packages because they are no
longer listed in `requirements.txt`. If the server environment already has the old
packages installed, remove them once with `pip uninstall -y easyocr torch torchvision`.

4. Set environment variables (recommended):

```powershell
$env:ADMIN_PASSWORD = "choose-a-strong-password"
$env:SECRET_KEY = "choose-a-strong-secret-key"
```

5. Run app:

```powershell
python app.py
```

App runs on `http://localhost:5000` by default.

## Running in Production Mode (Local Test)
If you want to run closer to deployment behavior:

```powershell
pip install gunicorn
gunicorn app:app --bind 0.0.0.0:5000
```

## Running Tests

Run the isolated regression suite from the repository root:

```powershell
pytest
```

## Environment Variables
- `ADMIN_PASSWORD` — admin login password.
	- If missing locally, app falls back to default password (`football2026`).
	- In Azure, this **must** be set.
- `SECRET_KEY` — Flask session signing key.
	- Set this in all real environments.
- `WEBSITE_INSTANCE_ID` — set automatically by Azure (used for environment detection).

## Configuration Notes
- `HOST` and `PORT` are currently defined in `app.py` (`0.0.0.0:5000`).
- Admin session/auth uses Flask `session` with `SECRET_KEY`.
- Notifications toggle is stored in the `settings` table (`notifications_enabled`).

## Database Notes
- Local DB file: `football.db`.
- In Azure: DB path is `/home/football.db`.
- Schema is initialized and lightweight migrations run automatically on app startup.

### Core Tables
- `players` — player profiles and skill rating
- `games` — game metadata, scores, and game status
- `attendance` — per-game player status
- `team_assignments` — generated/manual team splits
- `player_skill_ratings` — season snapshots of the 1–5 balancing rating
- `settings` — app-level toggles

## Key Features
- Auto-creates the next Wednesday game (9pm cadence logic in `index`).
- Attendance statuses: `playing`, `maybe`, `not_playing`.
- Team generation + manual team assignment.
- Score tracking for team 1/team 2.
- **Cancelled match support**:
	- Use **Abandoned** for a scheduled match that is cancelled or stopped.
	- Use **Not played** when the pitch is unavailable and the match never takes place.
	- Both statuses clear scores and exclude the game from attendance and win stats.
	- Final-score shortcut skips games with either status.
- **Not played support**:
	- Use when the pitch is unavailable and the match never takes place.
	- Scores are cleared and the game is excluded from attendance and win stats.
	- Remains distinct from abandoned in the admin and game history.

## Admin Workflows
### Match day flow
1. Open game from `/admin/games`.
2. Record attendance (bulk or individual).
3. Generate teams or set manual teams.
4. After match, edit score.
   - To let someone enter the final score without an admin login, open the game's **Edit** page and create a private score link. Copy and share it only with someone you trust; anyone with the link can change that game's score. Use **Revoke & regenerate link** to invalidate the old link. Abandoned games cannot be updated through it.
5. If the match is cancelled or stopped, mark it **Abandoned**. If the pitch is unavailable and it never takes place, mark it **Not played**.

### Player management flow
1. Add/edit players in `/admin/players`.
2. Use merge if duplicates exist.
3. Keep aliases consistent for imports.

### Import flow
1. Use `/import` to upload CSV.
2. Confirm date/location before import.
3. Review imported game and clean up player names if needed.

## Useful Routes
- `/` — games list
- `/login` — admin login
- `/admin/games` — manage games
- `/admin/players` — manage players + attendance stats
- `/admin/settings` — notifications toggle
- `/admin/player-scores` — review season-based player rating snapshots
- `/leaderboard` — wins + attendance leaderboards
- `/leaderboard/all-time` — forever wins and attendance leaderboard across every season
- `/seasons` — browse active and archived seasons
- `/stats/goals` — all-time goals scored and conceded by each player's teams, combining both team colours (not individual goals), plus the number of games included; excludes abandoned games and games without both scores
- `/stats/matchups` — pick a main player to see all-time with/against frequencies for each other player; optionally select a combination that must all be teammates or all opponents in the same match (extra players are allowed). Shows split combinations separately and percentages of the main player's completed games; excludes abandoned games, missing scores and invalid team assignments
- `/import` — CSV import page
- `/share-import` — browser-side image/text attendance import
- `/healthz` or `/status` — health/version check

Season stats use the active season selected in Admin → Settings. Starting a new season archives the previous year without deleting games, attendance or team assignments. Archived seasons remain available from `/seasons`.

At the end of a season, an administrator can use Admin → Settings → Recalculate
player scores. The calculation uses completed games with final scores and valid
team assignments, counts wins/losses/draws, and produces a new 1–5 rating for
the target season. Abandoned or incomplete games are excluded. Earlier season
ratings remain available in `/admin/player-scores`; players with no eligible
games carry forward their current rating for review.

The footer and health endpoints show release version `2026.10.15.1` followed by the app's startup timestamp. The service worker refreshes old app caches and loads pages from the network so a cached homepage cannot hide a deployed update.

### Security and data-safety behavior

- All state-changing requests require a session-bound CSRF token; AJAX mutations
	send the token in the request body or `X-CSRFToken` header.
- Administrative mutations require login. Team pages are readable without login,
	but team generation and regeneration require an authenticated POST.
- Uploads and CSV imports are size-bounded and validated before processing. Failed
	asset replacements preserve the previous valid file, and import failures use
	generic messages without exposing parser or database details.
- `/healthz` and `/status` return only `status` and `build_version`; database
	failure returns a non-sensitive `503` degraded response.
- SQLite connections enable foreign keys. Before destructive changes, back up
	`football.db`; player merge/delete operations must preserve or explicitly
	reconcile attendance, teams, payments, and share-token relationships.

## Data Backup & Restore
### Backup (recommended before major admin changes)
- Stop the app (or ensure no active writes).
- Copy `football.db` to a safe location with date in filename.

### Restore
- Replace `football.db` with backup copy.
- Restart app so fresh connections read restored DB.

## Deployment
`Procfile` is set for Gunicorn:

```text
web: gunicorn app:app
```

If deploying with Gunicorn, ensure it is installed in the environment.

### Pelican Panel (Egg)
If deploying via Pelican/Pterodactyl, import:

- [egg-wednesdaynite.json](egg-wednesdaynite.json)

Set these variables before first start:

- `ADMIN_PASSWORD` (required)
- `SECRET_KEY` (recommended; generate with `python -c "import secrets; print(secrets.token_hex(32))"`)
- `GIT_ADDRESS` (your repository URL)

Optional:

- `BRANCH` (defaults to `main` if blank)
- `AUTO_UPDATE` (`1` to pull latest on startup, `0` to disable)

Note:

- This app uses SQLite (`football.db`) on local/container filesystem storage.
- Make sure your server has persistent storage mounted, and back up `football.db` regularly.

### Azure Notes
- App detects Azure using `WEBSITE_INSTANCE_ID`.
- In Azure, DB is stored under `/home/football.db` for persistence.
- In Azure, `ADMIN_PASSWORD` must be set or app startup will fail.

## First 5 Minutes (Quick Onboarding)
1. Open `http://localhost:5000`.
2. Click **Admin Login** and sign in.
	- If you did not set `ADMIN_PASSWORD`, use the local fallback: `football2026`.
3. Go to **Admin → Players** and add your regular players.
4. Go to **Admin → Manage Games** and confirm the next Wednesday game exists (auto-created), or add one manually.
5. Open a game with **Manage** and record attendance:
	- quick paste names in bulk, or
	- add individual status (`playing`, `maybe`, `not_playing`).
6. When enough players are marked `playing`, generate teams from the game page.
7. After the match, edit the game and enter scores (or mark as abandoned if it was cancelled/stopped).
8. Check **Leaderboard** to verify wins and attendance stats updated.

## Troubleshooting
- **App won’t start, password error in Azure:** set `ADMIN_PASSWORD` env var.
- **Session/login issues:** set a stable `SECRET_KEY`.
- **Port already in use:** change `PORT` in `app.py` or stop conflicting process.
- **`gunicorn` not found:** install it in the active environment (`pip install gunicorn`).
- **Template changes not visible:** hard refresh browser / restart app.
- **Stats look wrong after cancellation:** verify the match is marked **Abandoned** or **Not played** in admin.

## Maintenance
- Keep migrations additive in `init_db()`.
- Avoid destructive schema changes on live DB without backup.
- Prefer soft status changes (e.g., **Abandoned** or **Not played**) over deleting historical games.
- Review and rotate admin credentials periodically.

## Good Practice Checklist
- Set `ADMIN_PASSWORD` and `SECRET_KEY` in every non-local environment.
- Back up `football.db` before major data/admin changes.
- Keep `app.py` migrations additive (new columns via guarded `ALTER TABLE`).
- Use the game status instead of deleting historically relevant cancelled matches.

## Future Improvements (Optional)
- Add automated tests for leaderboard and attendance calculations.
- Add structured logging for admin actions.
- Add export endpoint for backups from UI.
