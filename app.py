from flask import Flask, render_template, request, redirect, url_for, jsonify, session, make_response, abort
import sqlite3
from datetime import datetime, timedelta
import os
import random
import secrets
import base64
import hashlib
import re
import logging
import shutil
import tempfile
from contextlib import contextmanager
from functools import wraps
import html
from io import BytesIO, StringIO
import csv
import io
import json
import urllib.error
import urllib.parse
import urllib.request
from collections import defaultdict
from urllib.parse import urlparse
from itsdangerous import BadSignature, SignatureExpired, URLSafeTimedSerializer
from PIL import Image, ImageDraw, ImageFont, UnidentifiedImageError


def cleanup_removed_ocr_artifacts():
    """Remove model caches left by the retired server-side OCR feature."""
    home = os.path.expanduser('~')
    cache_roots = {
        os.path.join(home, '.EasyOCR'),
        os.path.join(home, '.cache', 'easyocr'),
        os.path.join(home, '.cache', 'torch'),
        os.path.join(os.getcwd(), '.EasyOCR'),
        os.path.join(os.getcwd(), '.cache', 'easyocr'),
        os.path.join(os.getcwd(), '.cache', 'torch'),
    }

    for cache_path in cache_roots:
        if not os.path.isdir(cache_path):
            continue
        try:
            shutil.rmtree(cache_path)
            logging.getLogger(__name__).info('Removed retired OCR cache: %s', cache_path)
        except OSError:
            logging.getLogger(__name__).warning(
                'Could not remove retired OCR cache: %s', cache_path, exc_info=True
            )


cleanup_removed_ocr_artifacts()

app = Flask(__name__)
configured_secret = os.environ.get('SECRET_KEY')
if not configured_secret and os.environ.get('WEBSITE_INSTANCE_ID'):
    raise ValueError('SECRET_KEY environment variable must be set in Azure')
app.secret_key = configured_secret or 'change-this-to-something-secure-in-production'
csrf_serializer = URLSafeTimedSerializer(app.secret_key, salt='wnfc-csrf')
app.config['SESSION_COOKIE_HTTPONLY'] = True
app.config['SESSION_COOKIE_SAMESITE'] = 'Lax'
app.config['SESSION_COOKIE_SECURE'] = bool(os.environ.get('WEBSITE_INSTANCE_ID'))
app.config['MAX_CONTENT_LENGTH'] = MAX_SHARED_IMAGE_BYTES if 'MAX_SHARED_IMAGE_BYTES' in globals() else 8 * 1024 * 1024
logger = logging.getLogger(__name__)
log_level = os.environ.get('LOG_LEVEL', 'INFO').upper()
logging.basicConfig(level=log_level, force=True)
logger.setLevel(log_level)
logger.propagate = True
logger.info('Application logging initialized: logger=%s level=%s', __name__, log_level)
# Keep admin sessions alive longer by default; can be overridden via env var.
session_lifetime_days = int(os.environ.get('SESSION_LIFETIME_DAYS', '180'))
app.config['PERMANENT_SESSION_LIFETIME'] = timedelta(days=session_lifetime_days)
app.config['SESSION_REFRESH_EACH_REQUEST'] = True

APP_VERSION = '2026.10.15.1'
BUILD_VERSION = f"{APP_VERSION} (started {datetime.now().strftime('%Y.%m.%d.%H%M')})"

# Network config
HOST = os.environ.get('HOST', '0.0.0.0')
PORT = int(os.environ.get('PORT', os.environ.get('SERVER_PORT', 5000)))

# Admin password - require environment variable in production
ADMIN_PASSWORD = os.environ.get('ADMIN_PASSWORD')
if not ADMIN_PASSWORD:
    # Only use default if not in Azure (no WEBSITE_INSTANCE_ID)
    if not os.environ.get('WEBSITE_INSTANCE_ID'):
        ADMIN_PASSWORD = 'football2026'
    else:
        raise ValueError('ADMIN_PASSWORD environment variable must be set in Azure')

@app.context_processor
def inject_build_version():
    final_score_game_id = None
    stickers_feature_enabled = True
    try:
        with get_db() as conn:
            stickers_feature_enabled = get_bool_setting(conn, 'stickers_enabled', default=True)
            latest_pending = conn.execute('''
                SELECT id FROM games
                WHERE date <= date('now')
                    AND (is_abandoned IS NULL OR is_abandoned = 0)
                    AND (team1_score IS NULL OR team2_score IS NULL)
                ORDER BY date DESC
                LIMIT 1
            ''').fetchone()

            latest_completed = conn.execute('''
                SELECT id FROM games
                WHERE date <= date('now')
                    AND (is_abandoned IS NULL OR is_abandoned = 0)
                ORDER BY date DESC
                LIMIT 1
            ''').fetchone()

            target = latest_pending if latest_pending else latest_completed
            if target:
                final_score_game_id = target['id']
    except Exception:
        logger.exception('Final score lookup failed')

    return {
        'build_version': BUILD_VERSION,
        'is_admin': session.get('logged_in', False),
        'final_score_game_id': final_score_game_id,
        'stickers_enabled': stickers_feature_enabled
    }

@app.route('/team-balancer')
def team_balancer():
    return render_template('team_balancer.html')


@app.route('/stats/goals')
def stats_goals():
    with get_db() as conn:
        player_rows = conn.execute('''
            WITH goal_totals AS (
                SELECT ta.player_id,
                    COUNT(*) AS games,
                    SUM(CASE WHEN ta.team_number = 1
                        THEN g.team1_score ELSE g.team2_score END) AS goals_scored,
                    SUM(CASE WHEN ta.team_number = 1
                        THEN g.team2_score ELSE g.team1_score END) AS goals_conceded
                FROM team_assignments ta
                JOIN games g ON g.id = ta.game_id
                WHERE g.team1_score IS NOT NULL
                    AND g.team2_score IS NOT NULL
                    AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                    AND ta.team_number IN (1, 2)
                GROUP BY ta.player_id
            )
            SELECT p.id AS player_id, p.name,
                COALESCE(t.games, 0) AS games,
                COALESCE(t.goals_scored, 0) AS goals_scored,
                COALESCE(t.goals_conceded, 0) AS goals_conceded,
                COALESCE(ROUND(t.goals_scored * 1.0 / NULLIF(t.games, 0), 2), 0.0) AS average_scored,
                COALESCE(ROUND(t.goals_conceded * 1.0 / NULLIF(t.games, 0), 2), 0.0) AS average_conceded
            FROM players p
            LEFT JOIN goal_totals t ON t.player_id = p.id
            ORDER BY goals_scored DESC, p.name COLLATE NOCASE, p.id
        ''').fetchall()

    return render_template('stats_goals.html', player_rows=player_rows)


@app.route('/stats/matchups')
def stats_matchups():
    with get_db() as conn:
        players = conn.execute(
            'SELECT id, name FROM players ORDER BY name COLLATE NOCASE, id'
        ).fetchall()
        player_lookup = {row['id']: row for row in players}
        selected_player = None
        selected_ids = set()
        error = None
        player_id_raw = request.args.get('player_id', '')
        comparison_ids_raw = request.args.getlist('comparison_ids')
        try:
            player_id = int(player_id_raw) if player_id_raw else None
            selected_ids = {int(value) for value in comparison_ids_raw}
        except ValueError:
            player_id = None
            error = 'Choose valid players using the selectors below.'

        if not error:
            if player_id is not None and player_id not in player_lookup:
                error = 'The main player no longer exists. Choose another player.'
            elif not selected_ids.issubset(player_lookup):
                error = 'A comparison player no longer exists. Choose the combination again.'
            elif selected_ids and player_id is None:
                error = 'Choose a main player before selecting a combination.'
            elif player_id in selected_ids:
                error = 'The combination must contain other players, not the main player.'
            else:
                selected_player = player_lookup.get(player_id)

        assignments = []
        if selected_player and not error:
            assignments = conn.execute('''
                SELECT main.game_id, main.team_number AS main_team,
                    other.player_id, other.team_number
                FROM team_assignments main
                JOIN games g ON g.id = main.game_id
                JOIN team_assignments other ON other.game_id = main.game_id
                JOIN players p ON p.id = other.player_id
                WHERE main.player_id = ?
                    AND main.team_number IN (1, 2)
                    AND other.team_number IN (1, 2)
                    AND g.team1_score IS NOT NULL
                    AND g.team2_score IS NOT NULL
                    AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
            ''', (player_id,)).fetchall()

    games = {}
    for row in assignments:
        game = games.setdefault(row['game_id'], {'with': set(), 'against': set()})
        if row['player_id'] != player_id:
            side = 'with' if row['team_number'] == row['main_team'] else 'against'
            game[side].add(row['player_id'])

    player_rows = []
    if selected_player:
        for player in players:
            if player['id'] == player_id:
                continue
            with_count = sum(player['id'] in game['with'] for game in games.values())
            against_count = sum(player['id'] in game['against'] for game in games.values())
            player_rows.append({
                'player_id': player['id'], 'name': player['name'],
                'with_count': with_count, 'against_count': against_count,
                'shared_count': with_count + against_count
            })
        player_rows.sort(key=lambda row: (-row['shared_count'], row['name'].casefold(), row['player_id']))

    combination = None
    if selected_player and selected_ids:
        with_count = sum(selected_ids.issubset(game['with']) for game in games.values())
        against_count = sum(selected_ids.issubset(game['against']) for game in games.values())
        shared_count = sum(
            selected_ids.issubset(game['with'] | game['against']) for game in games.values()
        )
        combination = {
            'with_count': with_count, 'against_count': against_count,
            'shared_count': shared_count, 'split_count': shared_count - with_count - against_count
        }

    return render_template(
        'stats_matchups.html', players=players, selected_player=selected_player,
        selected_ids=selected_ids, error=error, total_games=len(games),
        player_rows=player_rows, combination=combination,
        combination_players=[player for player in players if player['id'] in selected_ids]
    ), 400 if error else 200


@app.route('/stats/margins')
def stats_margins():
    min_wins_raw = request.args.get('min_wins', '2').strip()
    min_wins_options = [1, 2, 3, 5]

    try:
        min_wins = int(min_wins_raw)
    except ValueError:
        min_wins = 2

    if min_wins not in min_wins_options:
        min_wins = 2

    with get_db() as conn:
        games = conn.execute('''
            SELECT id, date, team1_score, team2_score
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
            ORDER BY date ASC
        ''').fetchall()

        if not games:
            return render_template(
                'stats_margins.html',
                scope_label='All-Time',
                total_games=0,
                average_game_margin=0.0,
                largest_margin=0,
                player_rows=[],
                clinical_rows=[],
                blowout_rows=[],
                min_wins=min_wins,
                min_wins_options=min_wins_options
            )

        game_ids = [g['id'] for g in games]
        placeholders = ','.join('?' * len(game_ids))
        assignments = conn.execute(f'''
            SELECT ta.game_id, ta.player_id, ta.team_number, p.name
            FROM team_assignments ta
            JOIN players p ON p.id = ta.player_id
            WHERE ta.game_id IN ({placeholders})
            ORDER BY ta.game_id, ta.team_number, p.name
        ''', game_ids).fetchall()

    assignments_by_game = {}
    player_names = {}
    for row in assignments:
        assignments_by_game.setdefault(row['game_id'], []).append(row)
        player_names[row['player_id']] = row['name']

    player_stats = {
        pid: {
            'games': 0,
            'wins': 0,
            'draws': 0,
            'losses': 0,
            'goals_for': 0,
            'goals_against': 0,
            'total_margin': 0,
            'win_margin_total': 0,
            'loss_margin_total': 0,
            'biggest_win': 0,
            'biggest_loss': 0
        }
        for pid in player_names.keys()
    }

    blowout_rows = []
    game_margins = []

    for game in games:
        gid = game['id']
        team_rows = assignments_by_game.get(gid, [])
        if not team_rows:
            continue

        t1 = game['team1_score']
        t2 = game['team2_score']
        margin = abs(t1 - t2)
        game_margins.append(margin)

        if t1 == t2:
            winner_label = 'Draw'
        elif t1 > t2:
            winner_label = 'Pink'
        else:
            winner_label = 'Yellow'

        blowout_rows.append({
            'game_id': gid,
            'date': game['date'],
            'team1_score': t1,
            'team2_score': t2,
            'margin': margin,
            'winner_label': winner_label
        })

        for row in team_rows:
            pid = row['player_id']
            team_number = row['team_number']
            stats = player_stats[pid]

            goals_for = t1 if team_number == 1 else t2
            goals_against = t2 if team_number == 1 else t1
            goal_margin = goals_for - goals_against

            stats['games'] += 1
            stats['goals_for'] += goals_for
            stats['goals_against'] += goals_against
            stats['total_margin'] += goal_margin

            if goal_margin > 0:
                stats['wins'] += 1
                stats['win_margin_total'] += goal_margin
                stats['biggest_win'] = max(stats['biggest_win'], goal_margin)
            elif goal_margin < 0:
                stats['losses'] += 1
                stats['loss_margin_total'] += abs(goal_margin)
                stats['biggest_loss'] = min(stats['biggest_loss'], goal_margin)
            else:
                stats['draws'] += 1

    player_rows = []
    for pid, stats in player_stats.items():
        if stats['games'] == 0:
            continue

        win_rate = round((stats['wins'] * 100.0 / stats['games']), 1)
        avg_margin = round((stats['total_margin'] / stats['games']), 2)
        avg_win_margin = round((stats['win_margin_total'] / stats['wins']), 2) if stats['wins'] > 0 else 0.0
        avg_loss_margin = round((stats['loss_margin_total'] / stats['losses']), 2) if stats['losses'] > 0 else 0.0

        player_rows.append({
            'player_id': pid,
            'name': player_names[pid],
            'name_initial': format_name_with_initial(player_names[pid]),
            'games': stats['games'],
            'wins': stats['wins'],
            'draws': stats['draws'],
            'losses': stats['losses'],
            'goals_for': stats['goals_for'],
            'goals_against': stats['goals_against'],
            'goal_difference': stats['total_margin'],
            'win_rate': win_rate,
            'avg_margin': avg_margin,
            'avg_win_margin': avg_win_margin,
            'avg_loss_margin': avg_loss_margin,
            'biggest_win': stats['biggest_win'],
            'biggest_loss': stats['biggest_loss']
        })

    player_rows.sort(
        key=lambda row: (
            -row['avg_margin'],
            -row['goal_difference'],
            -row['wins'],
            row['name'].lower()
        )
    )

    clinical_rows = [row for row in player_rows if row['wins'] >= min_wins and row['avg_win_margin'] > 0]
    clinical_rows.sort(
        key=lambda row: (
            -row['avg_win_margin'],
            -row['win_rate'],
            -row['wins'],
            row['name'].lower()
        )
    )

    blowout_rows.sort(
        key=lambda row: (
            -row['margin'],
            row['date'],
            row['game_id']
        )
    )

    total_games = len(game_margins)
    average_game_margin = round(sum(game_margins) / total_games, 2) if total_games > 0 else 0.0
    largest_margin = max(game_margins) if game_margins else 0

    return render_template(
        'stats_margins.html',
        scope_label='All-Time',
        total_games=total_games,
        average_game_margin=average_game_margin,
        largest_margin=largest_margin,
        player_rows=player_rows,
        clinical_rows=clinical_rows[:10],
        blowout_rows=blowout_rows[:15],
        min_wins=min_wins,
        min_wins_options=min_wins_options
    )


@app.route('/stats/balance')
def stats_balance():
    with get_db() as conn:
        games = conn.execute('''
            SELECT id, date, team1_score, team2_score
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
            ORDER BY date ASC, id ASC
        ''').fetchall()

        if not games:
            return render_template(
                'stats_balance.html',
                scope_label='All-Time',
                total_games=0,
                balanced_games=0,
                uneven_games=0,
                larger_team_wins=0,
                smaller_team_wins=0,
                uneven_draws=0,
                larger_team_win_rate=0.0,
                smaller_team_win_rate=0.0,
                balance_rows=[],
                recent_uneven_games=[],
                focus_8v7=None
            )

        game_ids = [g['id'] for g in games]
        placeholders = ','.join('?' * len(game_ids))
        assignments = conn.execute(f'''
            SELECT game_id, team_number
            FROM team_assignments
            WHERE game_id IN ({placeholders})
        ''', game_ids).fetchall()

    team_sizes_by_game = {}
    for row in assignments:
        gid = row['game_id']
        team_number = row['team_number']
        if team_number not in (1, 2):
            continue
        if gid not in team_sizes_by_game:
            team_sizes_by_game[gid] = {1: 0, 2: 0}
        team_sizes_by_game[gid][team_number] += 1

    balanced_games = 0
    uneven_games = 0
    larger_team_wins = 0
    smaller_team_wins = 0
    uneven_draws = 0

    matchup_stats = {}
    recent_uneven_games = []

    for game in games:
        gid = game['id']
        sizes = team_sizes_by_game.get(gid, {1: 0, 2: 0})
        team1_size = sizes.get(1, 0)
        team2_size = sizes.get(2, 0)

        if team1_size <= 0 or team2_size <= 0:
            continue

        if team1_size == team2_size:
            balanced_games += 1
            continue

        uneven_games += 1

        larger_team_number = 1 if team1_size > team2_size else 2
        smaller_team_number = 2 if larger_team_number == 1 else 1
        larger_size = max(team1_size, team2_size)
        smaller_size = min(team1_size, team2_size)

        larger_team_score = game['team1_score'] if larger_team_number == 1 else game['team2_score']
        smaller_team_score = game['team2_score'] if larger_team_number == 1 else game['team1_score']

        matchup_key = (larger_size, smaller_size)
        if matchup_key not in matchup_stats:
            matchup_stats[matchup_key] = {
                'larger_size': larger_size,
                'smaller_size': smaller_size,
                'games': 0,
                'larger_wins': 0,
                'smaller_wins': 0,
                'draws': 0
            }

        matchup_stats[matchup_key]['games'] += 1

        if larger_team_score > smaller_team_score:
            larger_team_wins += 1
            matchup_stats[matchup_key]['larger_wins'] += 1
            result_label = 'Larger team won'
        elif larger_team_score < smaller_team_score:
            smaller_team_wins += 1
            matchup_stats[matchup_key]['smaller_wins'] += 1
            result_label = 'Smaller team won'
        else:
            uneven_draws += 1
            matchup_stats[matchup_key]['draws'] += 1
            result_label = 'Draw'

        larger_color = 'Pink' if larger_team_number == 1 else 'Yellow'
        smaller_color = 'Yellow' if larger_team_number == 1 else 'Pink'

        recent_uneven_games.append({
            'date': game['date'],
            'game_id': gid,
            'team1_score': game['team1_score'],
            'team2_score': game['team2_score'],
            'size_label': f"{larger_size}v{smaller_size}",
            'detail_label': f"{larger_color} {larger_size} vs {smaller_color} {smaller_size}",
            'result_label': result_label
        })

    balance_rows = []
    for key, stats in matchup_stats.items():
        games_count = stats['games']
        larger_win_rate = round((stats['larger_wins'] * 100.0 / games_count), 1) if games_count else 0.0
        smaller_win_rate = round((stats['smaller_wins'] * 100.0 / games_count), 1) if games_count else 0.0

        balance_rows.append({
            'larger_size': stats['larger_size'],
            'smaller_size': stats['smaller_size'],
            'size_label': f"{stats['larger_size']}v{stats['smaller_size']}",
            'player_gap': stats['larger_size'] - stats['smaller_size'],
            'games': games_count,
            'larger_wins': stats['larger_wins'],
            'smaller_wins': stats['smaller_wins'],
            'draws': stats['draws'],
            'larger_win_rate': larger_win_rate,
            'smaller_win_rate': smaller_win_rate
        })

    balance_rows.sort(
        key=lambda row: (
            -(row['player_gap']),
            -row['games'],
            -row['larger_size'],
            -row['smaller_size']
        )
    )

    recent_uneven_games.sort(key=lambda row: (row['date'], row['game_id']), reverse=True)

    larger_team_win_rate = round((larger_team_wins * 100.0 / uneven_games), 1) if uneven_games else 0.0
    smaller_team_win_rate = round((smaller_team_wins * 100.0 / uneven_games), 1) if uneven_games else 0.0

    focus_8v7 = None
    for row in balance_rows:
        if row['larger_size'] == 8 and row['smaller_size'] == 7:
            focus_8v7 = row
            break

    return render_template(
        'stats_balance.html',
        scope_label='All-Time',
        total_games=len(games),
        balanced_games=balanced_games,
        uneven_games=uneven_games,
        larger_team_wins=larger_team_wins,
        smaller_team_wins=smaller_team_wins,
        uneven_draws=uneven_draws,
        larger_team_win_rate=larger_team_win_rate,
        smaller_team_win_rate=smaller_team_win_rate,
        balance_rows=balance_rows,
        recent_uneven_games=recent_uneven_games[:20],
        focus_8v7=focus_8v7
    )


# Simple health/version endpoints for smoke testing
@app.route('/healthz')
@app.route('/status')
def healthcheck():
    try:
        with get_db() as conn:
            conn.execute('SELECT 1').fetchone()
    except sqlite3.Error:
        logger.warning('Health check failed: database unavailable')
        return {'status': 'degraded', 'build_version': BUILD_VERSION}, 503
    return {'status': 'ok', 'build_version': BUILD_VERSION}


@app.errorhandler(403)
def forbidden(_error):
    return render_template('error.html', status_code=403, message='This request is not allowed.'), 403


@app.errorhandler(404)
def not_found(_error):
    return render_template('error.html', status_code=404, message='The requested page was not found.'), 404


@app.errorhandler(500)
def internal_error(_error):
    logger.exception('Unhandled application error')
    return render_template('error.html', status_code=500, message='Something went wrong. Please try again.'), 500

@app.template_filter('ukdate')
def format_uk_date(date_string):
    """Convert YYYY-MM-DD to DD/MM/YYYY format"""
    if not date_string:
        return ''
    try:
        from datetime import datetime
        date_obj = datetime.strptime(str(date_string), '%Y-%m-%d')
        return date_obj.strftime('%d/%m/%Y')
    except:
        return date_string

@app.template_filter('name_initial')
def format_name_with_initial(full_name):
    """Format name as 'FirstName S.' (first name + surname initial)"""
    if not full_name:
        return ''
    parts = full_name.strip().split()
    if len(parts) == 1:
        return parts[0]
    elif len(parts) >= 2:
        return f"{parts[0]} {parts[-1][0]}."
    return full_name

def login_required(f):
    @wraps(f)
    def decorated_function(*args, **kwargs):
        if not session.get('logged_in'):
            return redirect(url_for('login', next=request.url))
        return f(*args, **kwargs)
    return decorated_function


def is_safe_next_url(target):
    if not target:
        return False
    parsed = urlparse(target)
    return not parsed.scheme and not parsed.netloc and target.startswith('/') and not target.startswith('//')


def safe_local_referrer(default_endpoint):
    referrer = request.referrer
    return referrer if is_safe_next_url(referrer) else url_for(default_endpoint)


def get_csrf_token():
    token = session.get('_csrf_token')
    if not token:
        token = csrf_serializer.dumps(secrets.token_urlsafe(32))
        session['_csrf_token'] = token
    return token


@app.context_processor
def inject_security_context():
    return {'csrf_token': get_csrf_token}


def csrf_fingerprint(value):
    """Return a safe short identifier for comparing CSRF values in logs."""
    if not value:
        return '-'
    return hashlib.sha256(value.encode('utf-8')).hexdigest()[:12]


@app.before_request
def validate_csrf_for_state_changes():
    if request.method not in {'POST', 'PUT', 'PATCH', 'DELETE'}:
        return None
    form_token = request.form.get('_csrf_token')
    header_token = request.headers.get('X-CSRFToken')
    supplied = form_token or header_token
    expected = session.get('_csrf_token')
    source = 'form' if form_token else 'header' if header_token else 'missing'
    valid = bool(expected and supplied and secrets.compare_digest(supplied, expected))
    validation = 'session-match' if valid else 'session-mismatch'
    logger.info(
        'CSRF request: method=%s path=%s source=%s valid=%s validation=%s '
        'supplied_fp=%s expected_fp=%s supplied_len=%s expected_len=%s logged_in=%s',
        request.method,
        request.path,
        source,
        valid,
        validation,
        csrf_fingerprint(supplied),
        csrf_fingerprint(expected),
        len(supplied) if supplied else 0,
        len(expected) if expected else 0,
        bool(session.get('logged_in')),
    )
    if not valid:
        logger.warning(
            'CSRF validation failed: method=%s path=%s source=%s validation=%s',
            request.method, request.path, source, validation,
        )
        abort(403)
    return None

# Use /home directory in Azure Web Apps for persistent storage
if os.environ.get('WEBSITE_INSTANCE_ID'):
    # Running in Azure
    DATABASE = '/home/football.db'
else:
    # Running locally
    DATABASE = 'football.db'

@contextmanager
def get_db():
    conn = sqlite3.connect(DATABASE)
    conn.row_factory = sqlite3.Row
    conn.execute('PRAGMA foreign_keys = ON')
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def get_bool_setting(conn, key, default=False):
    setting = conn.execute(
        'SELECT value FROM settings WHERE key = ?',
        (key,)
    ).fetchone()
    if not setting or setting['value'] is None:
        return default
    return str(setting['value']).strip().lower() == 'true'


def parse_season_year(value):
    try:
        year = int(str(value).strip())
    except (TypeError, ValueError):
        return None
    return year if 2000 <= year <= 2100 else None


def get_active_season_year(conn):
    setting = conn.execute(
        "SELECT value FROM settings WHERE key = 'active_season_year'"
    ).fetchone()
    year = parse_season_year(setting['value']) if setting else None
    if year is not None:
        return year

    year = datetime.now().year
    conn.execute(
        '''
        INSERT OR REPLACE INTO settings (key, value)
        VALUES ('active_season_year', ?)
        ''',
        (str(year),)
    )
    return year


def get_requested_season_year(conn=None):
    requested_year = parse_season_year(request.args.get('year'))
    if requested_year is not None:
        return requested_year

    if conn is not None:
        return get_active_season_year(conn)

    with get_db() as season_conn:
        return get_active_season_year(season_conn)


def get_available_season_years(conn):
    years = {
        row['year']
        for row in conn.execute(
            '''
            SELECT DISTINCT CAST(strftime('%Y', date) AS INTEGER) AS year
            FROM games
            WHERE date IS NOT NULL
            '''
        ).fetchall()
        if row['year'] is not None
    }
    years.update(
        row['year']
        for row in conn.execute(
            'SELECT year FROM season_archives'
        ).fetchall()
    )
    years.add(get_active_season_year(conn))
    return sorted(years, reverse=True)


PLAYER_RATING_MIN = 1
PLAYER_RATING_MAX = 5
PLAYER_SCORE_ALGORITHM_VERSION = 'v1'
PLAYER_SCORE_CONFIDENCE_GAMES = 5


def calculate_player_rating(wins, losses, draws):
    """Return the deterministic 1–5 rating for a player's completed results."""
    counts = (wins, losses, draws)
    if any(not isinstance(value, int) or value < 0 for value in counts):
        raise ValueError('Result counts must be non-negative integers.')

    games_played = wins + losses + draws
    if games_played == 0:
        return None

    performance = (wins - losses) / games_played
    confidence = min(games_played / PLAYER_SCORE_CONFIDENCE_GAMES, 1.0)
    raw_rating = 3 + (2 * performance * confidence)
    rounded_rating = int(raw_rating + 0.5)
    return max(PLAYER_RATING_MIN, min(PLAYER_RATING_MAX, rounded_rating))


def get_current_player_rating(player):
    """Return a valid current rating without consulting historical snapshots."""
    rating = player.get('skill_rating')
    if isinstance(rating, int) and PLAYER_RATING_MIN <= rating <= PLAYER_RATING_MAX:
        return rating
    return None


def aggregate_player_results(conn, source_year):
    """Aggregate valid player outcomes and source-game counts for one year."""
    source_games = conn.execute(
        '''
        SELECT id, team1_score, team2_score, is_abandoned
        FROM games
        WHERE CAST(strftime('%Y', date) AS INTEGER) = ?
        ''',
        (source_year,),
    ).fetchall()
    eligible_game_ids = {
        row['id']
        for row in source_games
        if row['team1_score'] is not None
        and row['team2_score'] is not None
        and (row['is_abandoned'] is None or row['is_abandoned'] == 0)
    }

    players = defaultdict(
        lambda: {
            'games_played': 0,
            'wins': 0,
            'losses': 0,
            'draws': 0,
        }
    )
    if eligible_game_ids:
        placeholders = ','.join('?' for _ in eligible_game_ids)
        rows = conn.execute(
            f'''
            SELECT g.id, g.team1_score, g.team2_score,
                   ta.player_id, ta.team_number
            FROM games g
            JOIN team_assignments ta ON ta.game_id = g.id
            WHERE g.id IN ({placeholders})
              AND ta.team_number IN (1, 2)
            ORDER BY g.id, ta.player_id
            ''',
            tuple(eligible_game_ids),
        ).fetchall()

        for row in rows:
            stats = players[row['player_id']]
            stats['games_played'] += 1
            if row['team1_score'] == row['team2_score']:
                stats['draws'] += 1
            elif (
                row['team_number'] == 1
                and row['team1_score'] > row['team2_score']
            ) or (
                row['team_number'] == 2
                and row['team2_score'] > row['team1_score']
            ):
                stats['wins'] += 1
            else:
                stats['losses'] += 1

    return {
        'players': dict(players),
        'eligible_games': len(eligible_game_ids),
        'skipped_games': len(source_games) - len(eligible_game_ids),
    }


def recalculate_player_scores(conn, source_year, target_year):
    """Create target-season snapshots and update current ratings atomically."""
    aggregate = aggregate_player_results(conn, source_year)
    player_rows = conn.execute(
        'SELECT id, name, skill_rating FROM players ORDER BY name COLLATE NOCASE, id'
    ).fetchall()
    prepared = []

    for player in player_rows:
        stats = aggregate['players'].get(
            player['id'],
            {'games_played': 0, 'wins': 0, 'losses': 0, 'draws': 0},
        )
        games_played = stats['games_played']
        previous_rating = player['skill_rating']
        if not isinstance(previous_rating, int) or not (
            PLAYER_RATING_MIN <= previous_rating <= PLAYER_RATING_MAX
        ):
            previous_rating = 3

        rating = calculate_player_rating(
            stats['wins'], stats['losses'], stats['draws']
        )
        source = 'recalculated' if rating is not None else 'carried_forward'
        if rating is None:
            rating = previous_rating

        prepared.append({
            'player_id': player['id'],
            'name': player['name'],
            'season_year': target_year,
            'source_season_year': source_year,
            'rating': rating,
            'games_played': games_played,
            'wins': stats['wins'],
            'losses': stats['losses'],
            'draws': stats['draws'],
            'source': source,
            'algorithm_version': PLAYER_SCORE_ALGORITHM_VERSION,
            'previous_rating': previous_rating,
        })

    for row in prepared:
        conn.execute(
            '''
            INSERT INTO player_skill_ratings
                (player_id, season_year, source_season_year, rating,
                 games_played, wins, losses, draws, source,
                 algorithm_version, calculated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(player_id, season_year) DO UPDATE SET
                source_season_year = excluded.source_season_year,
                rating = excluded.rating,
                games_played = excluded.games_played,
                wins = excluded.wins,
                losses = excluded.losses,
                draws = excluded.draws,
                source = excluded.source,
                algorithm_version = excluded.algorithm_version,
                calculated_at = CURRENT_TIMESTAMP
            ''',
            (
                row['player_id'],
                row['season_year'],
                row['source_season_year'],
                row['rating'],
                row['games_played'],
                row['wins'],
                row['losses'],
                row['draws'],
                row['source'],
                row['algorithm_version'],
            ),
        )
        conn.execute(
            'UPDATE players SET skill_rating = ? WHERE id = ?',
            (row['rating'], row['player_id']),
        )

    return {
        'source_season_year': source_year,
        'target_season_year': target_year,
        'eligible_games': aggregate['eligible_games'],
        'skipped_games': aggregate['skipped_games'],
        'players_recalculated': sum(
            row['source'] == 'recalculated' for row in prepared
        ),
        'players_carried_forward': sum(
            row['source'] == 'carried_forward' for row in prepared
        ),
        'rows': prepared,
    }


def get_player_score_history(conn, target_year=None):
    """Return administrator-only rating snapshots ordered newest first."""
    params = []
    where = ''
    if target_year is not None:
        where = 'WHERE ps.season_year <= ?'
        params.append(target_year)

    return conn.execute(
        f'''
        SELECT
            ps.*,
            p.name,
            COALESCE(
                (
                    SELECT previous.rating
                    FROM player_skill_ratings previous
                    WHERE previous.player_id = ps.player_id
                      AND previous.season_year < ps.season_year
                    ORDER BY previous.season_year DESC
                    LIMIT 1
                ),
                ps.rating
            ) AS previous_rating
        FROM player_skill_ratings ps
        JOIN players p ON p.id = ps.player_id
        {where}
        ORDER BY ps.season_year DESC, p.name COLLATE NOCASE, p.id
        ''',
        tuple(params),
    ).fetchall()


MAX_SHARED_IMAGE_BYTES = 8 * 1024 * 1024
MAX_IMPORT_BYTES = 4 * 1024 * 1024
MAX_IMPORT_ROWS = 500
MAX_IMPORT_FIELD_LENGTH = 160
NAME_STOP_WORDS = {
    'yes', 'no', 'maybe', 'responded', 'response', 'responses', 'poll', 'vote', 'votes',
    'in', 'out', 'playing', 'not playing', 'available', 'unavailable', 'attending',
    'players', 'player', 'list', 'wednesday', 'night', 'fc', 'team', 'teams'
}


def image_file_to_data_url(file_storage):
    if not file_storage:
        raise ValueError('No image was provided.')

    raw_bytes = file_storage.read(MAX_SHARED_IMAGE_BYTES + 1)
    if not raw_bytes:
        raise ValueError('The uploaded image was empty.')
    if len(raw_bytes) > MAX_SHARED_IMAGE_BYTES:
        raise ValueError('Image is too large. Please use an image smaller than 8 MB.')

    try:
        with Image.open(BytesIO(raw_bytes)) as image:
            image = image.convert('RGB')

            # Keep browser-side extraction quick on mobile by limiting very large images.
            max_side = 1800
            if max(image.size) > max_side:
                image.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)

            output_buffer = BytesIO()
            image.save(output_buffer, format='JPEG', quality=88, optimize=True)
            encoded = base64.b64encode(output_buffer.getvalue()).decode('ascii')
            return f'data:image/jpeg;base64,{encoded}'
    except UnidentifiedImageError as exc:
        raise ValueError('Uploaded file is not a valid image.') from exc
    except OSError as exc:
        raise ValueError('Could not read the uploaded image.') from exc


def stickers_enabled():
    with get_db() as conn:
        return get_bool_setting(conn, 'stickers_enabled', default=True)


def build_momentum_table(conn, year, window_days=56, min_recent_games=2):
    games = conn.execute('''
        SELECT id, date, team1_score, team2_score
        FROM games
        WHERE team1_score IS NOT NULL
            AND team2_score IS NOT NULL
            AND (is_abandoned IS NULL OR is_abandoned = 0)
            AND strftime('%Y', date) = ?
        ORDER BY date ASC
    ''', (str(year),)).fetchall()

    if not games:
        return {
            'table': [],
            'lookup': {},
            'latest_game_date': None,
            'window_days': window_days,
            'min_recent_games': min_recent_games
        }

    latest_game_date = datetime.strptime(games[-1]['date'], '%Y-%m-%d').date()
    cutoff_date = latest_game_date - timedelta(days=window_days)

    game_ids = [g['id'] for g in games]
    placeholders = ','.join('?' * len(game_ids))
    assignments = conn.execute(f'''
        SELECT ta.game_id, ta.player_id, ta.team_number, p.name
        FROM team_assignments ta
        JOIN players p ON p.id = ta.player_id
        WHERE ta.game_id IN ({placeholders})
        ORDER BY ta.game_id, p.name
    ''', game_ids).fetchall()

    assignments_by_game = {}
    player_names = {}
    for row in assignments:
        assignments_by_game.setdefault(row['game_id'], []).append(row)
        player_names[row['player_id']] = row['name']

    player_stats = {
        pid: {
            'season_games': 0,
            'season_wins': 0,
            'season_draws': 0,
            'season_losses': 0,
            'recent_games': 0,
            'recent_wins': 0,
            'recent_draws': 0,
            'recent_losses': 0
        }
        for pid in player_names.keys()
    }

    for game in games:
        game_date = datetime.strptime(game['date'], '%Y-%m-%d').date()
        is_recent = game_date >= cutoff_date
        gid = game['id']
        t1 = game['team1_score']
        t2 = game['team2_score']

        for row in assignments_by_game.get(gid, []):
            pid = row['player_id']
            team_number = row['team_number']
            stats = player_stats[pid]

            stats['season_games'] += 1
            if t1 == t2:
                stats['season_draws'] += 1
                result_key = 'draws'
            elif (team_number == 1 and t1 > t2) or (team_number == 2 and t2 > t1):
                stats['season_wins'] += 1
                result_key = 'wins'
            else:
                stats['season_losses'] += 1
                result_key = 'losses'

            if is_recent:
                stats['recent_games'] += 1
                stats[f'recent_{result_key}'] += 1

    momentum_table = []
    momentum_lookup = {}

    for pid, stats in player_stats.items():
        season_games = stats['season_games']
        recent_games = stats['recent_games']
        if season_games <= 0:
            continue

        season_win_rate = round((stats['season_wins'] * 100.0 / season_games), 1)
        recent_win_rate = round((stats['recent_wins'] * 100.0 / recent_games), 1) if recent_games > 0 else None
        momentum_delta = round(recent_win_rate - season_win_rate, 1) if recent_win_rate is not None else None

        if momentum_delta is None or recent_games < min_recent_games:
            trend = 'insufficient'
        elif momentum_delta >= 10:
            trend = 'hot'
        elif momentum_delta <= -10:
            trend = 'cooling'
        else:
            trend = 'steady'

        row = {
            'player_id': pid,
            'name': player_names.get(pid, ''),
            'name_initial': format_name_with_initial(player_names.get(pid, '')),
            'season_games': season_games,
            'season_wins': stats['season_wins'],
            'season_draws': stats['season_draws'],
            'season_losses': stats['season_losses'],
            'season_win_rate': season_win_rate,
            'recent_games': recent_games,
            'recent_wins': stats['recent_wins'],
            'recent_draws': stats['recent_draws'],
            'recent_losses': stats['recent_losses'],
            'recent_win_rate': recent_win_rate,
            'momentum_delta': momentum_delta,
            'trend': trend
        }

        momentum_table.append(row)
        momentum_lookup[pid] = {
            'trend': trend,
            'momentum_delta': momentum_delta,
            'recent_games': recent_games,
            'recent_win_rate': recent_win_rate,
            'season_win_rate': season_win_rate
        }

    momentum_table.sort(
        key=lambda row: (
            row['momentum_delta'] is None,
            -(row['momentum_delta'] if row['momentum_delta'] is not None else -999),
            -row['recent_games'],
            -row['season_games'],
            row['name'].lower()
        )
    )

    return {
        'table': momentum_table,
        'lookup': momentum_lookup,
        'latest_game_date': latest_game_date,
        'window_days': window_days,
        'min_recent_games': min_recent_games
    }


ALLOWED_FACE_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'gif'}
FACE_IMAGE_MAX_DIMENSION = 256
FACE_IMAGE_WEBP_QUALITY = 82
ALLOWED_CUSTOM_SHIELD_EXTENSIONS = {'png', 'jpg', 'jpeg', 'webp', 'svg'}
CUSTOM_SHIELD_MAX_BYTES = 4 * 1024 * 1024
STICKER_IMAGE_MAX_DIMENSION = 1200
STICKER_IMAGE_WEBP_QUALITY = 86
STICKER_PACKET_SIZE = 6
STICKER_STAT_FIELDS = (
    ('PAC', 62, 99),
    ('SHO', 58, 97),
    ('PAS', 60, 98),
    ('DRI', 61, 99),
    ('DEF', 42, 96),
    ('PHY', 55, 98),
)


def _face_storage_dir():
    return os.path.join(app.static_folder, 'player_faces')


def _wall_asset_dir():
    return os.path.join(app.static_folder, 'wall_of_praise')


def _sticker_storage_dir():
    return os.path.join(app.static_folder, 'sticker_players')


def get_custom_shield_file_path():
    base_dir = _wall_asset_dir()
    png_path = os.path.join(base_dir, 'custom_shield.png')
    svg_path = os.path.join(base_dir, 'custom_shield.svg')
    if os.path.exists(png_path):
        return png_path
    if os.path.exists(svg_path):
        return svg_path
    return None


def get_custom_shield_url():
    path = get_custom_shield_file_path()
    if not path:
        return None
    if path.endswith('.png'):
        return '/static/wall_of_praise/custom_shield.png'
    return '/static/wall_of_praise/custom_shield.svg'


def save_custom_shield(upload_file):
    if not upload_file or upload_file.filename == '':
        return False, 'Please choose a shield file to upload.'

    if '.' not in upload_file.filename:
        return False, 'Invalid file name. Use png, jpg, jpeg, webp, or svg.'

    extension = upload_file.filename.rsplit('.', 1)[1].lower()
    if extension not in ALLOWED_CUSTOM_SHIELD_EXTENSIONS:
        return False, 'Unsupported file type. Use png, jpg, jpeg, webp, or svg.'

    os.makedirs(_wall_asset_dir(), exist_ok=True)

    upload_file.stream.seek(0)
    payload = upload_file.stream.read()
    if len(payload) > CUSTOM_SHIELD_MAX_BYTES:
        return False, 'File is too large. Max upload size is 4MB.'

    if extension == 'svg':
        try:
            decoded = payload.decode('utf-8')
        except UnicodeDecodeError:
            return False, 'Invalid SVG file encoding.'

        lowered = decoded.lower()
        if '<svg' not in lowered or any(token in lowered for token in ('<script', ' onload=', ' onclick=', 'javascript:')):
            return False, 'Invalid SVG file content.'

        with tempfile.NamedTemporaryFile('w', encoding='utf-8', suffix='.svg', dir=_wall_asset_dir(), delete=False) as shield_file:
            shield_file.write(decoded)
            temp_path = shield_file.name
        target_path = os.path.join(_wall_asset_dir(), 'custom_shield.svg')
        os.replace(temp_path, target_path)
        old_png = os.path.join(_wall_asset_dir(), 'custom_shield.png')
        if os.path.exists(old_png):
            os.remove(old_png)
        return True, 'Custom shield uploaded.'

    try:
        image = Image.open(BytesIO(payload))
        if image.mode in ('RGBA', 'LA') or (image.mode == 'P' and 'transparency' in image.info):
            processed = image.convert('RGBA')
        else:
            processed = image.convert('RGB')

        max_dimension = 2400
        processed.thumbnail((max_dimension, max_dimension), Image.Resampling.LANCZOS)
        with tempfile.NamedTemporaryFile(suffix='.png', dir=_wall_asset_dir(), delete=False) as output_file:
            temp_path = output_file.name
        processed.save(temp_path, format='PNG')
        os.replace(temp_path, os.path.join(_wall_asset_dir(), 'custom_shield.png'))
        old_svg = os.path.join(_wall_asset_dir(), 'custom_shield.svg')
        if os.path.exists(old_svg):
            os.remove(old_svg)
        return True, 'Custom shield uploaded.'
    except UnidentifiedImageError:
        return False, 'Invalid image file. Please upload a valid PNG/JPG/WEBP/SVG.'
    except Exception:
        return False, 'Could not process the uploaded shield file.'


def allowed_face_file(filename):
    if '.' not in filename:
        return False
    return filename.rsplit('.', 1)[1].lower() in ALLOWED_FACE_EXTENSIONS


def get_player_face_url(player_id):
    base_dir = _face_storage_dir()
    for ext in ('png', 'jpg', 'jpeg', 'webp', 'gif'):
        path = os.path.join(base_dir, f'{player_id}.{ext}')
        if os.path.exists(path):
            return f'/static/player_faces/{player_id}.{ext}'
    return None


def save_player_face(player_id, upload_file):
    if not upload_file or upload_file.filename == '':
        return False, 'Please choose an image file.'

    if not allowed_face_file(upload_file.filename):
        return False, 'Invalid file type. Use png, jpg, jpeg, webp, or gif.'

    os.makedirs(_face_storage_dir(), exist_ok=True)

    save_path = os.path.join(_face_storage_dir(), f'{player_id}.webp')
    temp_path = None

    try:
        upload_file.stream.seek(0)
        with Image.open(upload_file.stream) as img:
            if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                processed = img.convert('RGBA')
            else:
                processed = img.convert('RGB')

            processed.thumbnail((FACE_IMAGE_MAX_DIMENSION, FACE_IMAGE_MAX_DIMENSION), Image.Resampling.LANCZOS)
            with tempfile.NamedTemporaryFile(suffix='.webp', dir=_face_storage_dir(), delete=False) as output_file:
                temp_path = output_file.name
            processed.save(temp_path, format='WEBP', quality=FACE_IMAGE_WEBP_QUALITY, method=6)
        os.replace(temp_path, save_path)
        for ext in ALLOWED_FACE_EXTENSIONS:
            old_path = os.path.join(_face_storage_dir(), f'{player_id}.{ext}')
            if old_path != save_path and os.path.exists(old_path):
                os.remove(old_path)
    except UnidentifiedImageError:
        return False, 'Invalid image file. Please upload a valid image.'
    except Exception:
        if temp_path and os.path.exists(temp_path):
            os.remove(temp_path)
        return False, 'Could not process image. Please try a different file.'

    return True, 'Face image uploaded and optimized.'


def get_sticker_image_url(sticker_id):
    path = os.path.join(_sticker_storage_dir(), f'{sticker_id}.webp')
    if os.path.exists(path):
        return f'/static/sticker_players/{sticker_id}.webp'
    return None


def save_sticker_image(sticker_id, upload_file):
    if not upload_file or upload_file.filename == '':
        return False, 'Please choose a player photo.'

    if not allowed_face_file(upload_file.filename):
        return False, 'Invalid file type. Use png, jpg, jpeg, webp, or gif.'

    os.makedirs(_sticker_storage_dir(), exist_ok=True)
    save_path = os.path.join(_sticker_storage_dir(), f'{sticker_id}.webp')

    try:
        upload_file.stream.seek(0)
        with Image.open(upload_file.stream) as img:
            if img.mode in ('RGBA', 'LA') or (img.mode == 'P' and 'transparency' in img.info):
                processed = img.convert('RGBA')
            else:
                processed = img.convert('RGB')

            processed.thumbnail((STICKER_IMAGE_MAX_DIMENSION, STICKER_IMAGE_MAX_DIMENSION), Image.Resampling.LANCZOS)
            processed.save(save_path, format='WEBP', quality=STICKER_IMAGE_WEBP_QUALITY, method=6)
    except UnidentifiedImageError:
        return False, 'Invalid image file. Please upload a valid player photo.'
    except Exception:
        return False, 'Could not process player photo. Please try a different file.'

    return True, 'Sticker player added.'


def load_sticker_players():
    with get_db() as conn:
        rows = conn.execute('''
            SELECT id, name, position
            FROM sticker_players
            ORDER BY name
        ''').fetchall()

        core_players = conn.execute('''
            SELECT id, name
            FROM players
            ORDER BY name
        ''').fetchall()

    players = []
    seen_names = set()

    for row in rows:
        image_url = get_sticker_image_url(row['id'])
        if not image_url:
            continue

        name = (row['name'] or '').strip()
        if not name:
            continue

        name_key = name.lower()
        seen_names.add(name_key)

        players.append({
            'id': f'sticker-{row["id"]}',
            'name': name,
            'position': row['position'] or 'Wildcard',
            'image_url': image_url,
        })

    for row in core_players:
        name = (row['name'] or '').strip()
        if not name:
            continue

        name_key = name.lower()
        if name_key in seen_names:
            continue

        seen_names.add(name_key)
        players.append({
            'id': f'player-{row["id"]}',
            'name': name,
            'position': 'WNFC Player',
            'image_url': get_player_face_url(row['id']) or '/static/wn.png',
        })

    return players


def build_sticker_card(player, is_shiny=False):
    stats = []
    stat_total = 0
    display_name = (player.get('name') or '').strip().split()[0] if (player.get('name') or '').strip() else 'Player'

    for label, minimum, maximum in STICKER_STAT_FIELDS:
        value = random.randint(minimum, maximum)
        if is_shiny:
            value = min(99, value + random.randint(2, 6))
        stats.append({'label': label, 'value': value})
        stat_total += value

    overall = round(stat_total / len(STICKER_STAT_FIELDS))
    if is_shiny:
        overall = min(99, overall + 2)

    return {
        'id': player['id'],
        'name': display_name,
        'position': player['position'],
        'image_url': player['image_url'],
        'overall': overall,
        'is_shiny': is_shiny,
        'headline': random.choice([
            'Big match menace',
            'Five-a-side machine',
            'Midfield magnet',
            'Box-to-box chaos',
            'Cold-blooded finisher',
            'Unexpected cult hero',
            'Touchline tyrant',
            'Pressing nightmare',
            'No-look nutmeg merchant',
            'Goalhanger with aura',
            'Counter-attack captain',
            'Last-minute lunatic',
            'Defender repellent',
            'Top bins troublemaker',
            'Shin-pad destroyer',
            'Chaos in astro boots',
            'Weekend wonderkid',
            'Silky turn specialist',
            'Pint-sized playmaker',
            'Slide tackle enthusiast',
            'Back-post bandit',
            'Keeper rattler',
            'Set-piece sorcerer',
            'Underdog enforcer',
            'Ball-carrying menace',
            'Ankles on notice',
            'Late-show specialist',
            'Drip and drive operator',
            'Crossbar conspiracy theorist',
            'Nutmeg repeat offender',
            'High press hooligan',
            'Half-volley romantic',
            'Astro assassin',
            'Terrace icon in waiting',
            'Second-ball savage',
            'Shout-first captain',
            'Pocket rocket presser',
            'Byline burglar',
            'Clean-sheet ruiner',
            'Grudge-match specialist',
            'Throw-in technician',
            'Bounce-pass visionary',
            'Subs-bench superstar',
            'Tempo thief',
            'Equaliser engineer',
            'Whistle-to-whistle pest',
        ]),
        'stats': stats,
    }

def init_db():
    with get_db() as conn:
        conn.execute('''
            CREATE TABLE IF NOT EXISTS players (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                alias TEXT,
                paypal_name TEXT,
                phone TEXT,
                email TEXT,
                skill_rating INTEGER DEFAULT 5,
                payment_exempt INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        conn.execute('''
            CREATE TABLE IF NOT EXISTS games (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                date TEXT NOT NULL,
                location TEXT,
                notes TEXT,
                team1_score INTEGER,
                team2_score INTEGER,
                is_abandoned INTEGER DEFAULT 0,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        
        conn.execute('''
            CREATE TABLE IF NOT EXISTS attendance (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id INTEGER NOT NULL,
                player_id INTEGER NOT NULL,
                status TEXT NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (game_id) REFERENCES games(id),
                FOREIGN KEY (player_id) REFERENCES players(id),
                UNIQUE(game_id, player_id)
            )
        ''')
        
        conn.execute('''
            CREATE TABLE IF NOT EXISTS team_assignments (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                game_id INTEGER NOT NULL,
                player_id INTEGER NOT NULL,
                team_number INTEGER NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (game_id) REFERENCES games(id),
                FOREIGN KEY (player_id) REFERENCES players(id),
                UNIQUE(game_id, player_id)
            )
        ''')
        
        conn.execute('CREATE INDEX IF NOT EXISTS idx_attendance_game ON attendance(game_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_attendance_player ON attendance(player_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_games_date ON games(date)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_team_assignments_game ON team_assignments(game_id)')
        
        # Create settings table for app configuration
        conn.execute('''
            CREATE TABLE IF NOT EXISTS settings (
                key TEXT PRIMARY KEY,
                value TEXT NOT NULL
            )
        ''')

        conn.execute('''
            CREATE TABLE IF NOT EXISTS season_archives (
                year INTEGER PRIMARY KEY,
                archived_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')
        conn.execute('''
            CREATE TABLE IF NOT EXISTS player_skill_ratings (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                player_id INTEGER NOT NULL,
                season_year INTEGER NOT NULL,
                source_season_year INTEGER NOT NULL,
                rating INTEGER NOT NULL CHECK (rating BETWEEN 1 AND 5),
                games_played INTEGER NOT NULL DEFAULT 0 CHECK (games_played >= 0),
                wins INTEGER NOT NULL DEFAULT 0 CHECK (wins >= 0),
                losses INTEGER NOT NULL DEFAULT 0 CHECK (losses >= 0),
                draws INTEGER NOT NULL DEFAULT 0 CHECK (draws >= 0),
                source TEXT NOT NULL CHECK (
                    source IN ('recalculated', 'carried_forward', 'manual')
                ),
                algorithm_version TEXT,
                calculated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (player_id) REFERENCES players(id),
                UNIQUE (player_id, season_year)
            )
        ''')
        conn.execute(
            '''
            CREATE INDEX IF NOT EXISTS idx_player_skill_ratings_season_player
            ON player_skill_ratings(season_year, player_id)
            '''
        )
        conn.execute(
            '''
            INSERT OR IGNORE INTO settings (key, value)
            VALUES ('active_season_year', ?)
            ''',
            (str(datetime.now().year),)
        )

        conn.execute('''
            CREATE TABLE IF NOT EXISTS sticker_players (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL UNIQUE,
                position TEXT,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            )
        ''')

        conn.execute('''
            CREATE TABLE IF NOT EXISTS player_share_tokens (
                player_id INTEGER PRIMARY KEY,
                token TEXT UNIQUE NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (player_id) REFERENCES players(id)
            )
        ''')

        conn.execute('''
            CREATE TABLE IF NOT EXISTS game_score_share_tokens (
                game_id INTEGER PRIMARY KEY,
                token TEXT UNIQUE NOT NULL,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (game_id) REFERENCES games(id)
            )
        ''')

        # PayPal reconciliation: one row per imported payment (Date + Name export)
        conn.execute('''
            CREATE TABLE IF NOT EXISTS paypal_transactions (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                txn_key TEXT UNIQUE NOT NULL,
                txn_date TEXT NOT NULL,
                raw_name TEXT NOT NULL,
                amount REAL,
                player_id INTEGER,
                created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                FOREIGN KEY (player_id) REFERENCES players(id)
            )
        ''')

        # Remembers a manual PayPal-name -> player match so future imports auto-match
        conn.execute('''
            CREATE TABLE IF NOT EXISTS paypal_name_aliases (
                paypal_name TEXT PRIMARY KEY,
                player_id INTEGER NOT NULL,
                FOREIGN KEY (player_id) REFERENCES players(id)
            )
        ''')

        conn.execute('CREATE INDEX IF NOT EXISTS idx_paypal_transactions_player ON paypal_transactions(player_id)')
        conn.execute('CREATE INDEX IF NOT EXISTS idx_paypal_transactions_date ON paypal_transactions(txn_date)')

        # ============================================================
        # DATABASE MIGRATIONS
        # ============================================================
        # IMPORTANT: When adding new columns to existing tables, ALWAYS
        # add them here with ALTER TABLE wrapped in try/except blocks.
        # This ensures existing Azure databases get updated gracefully
        # without breaking the app or requiring manual SQL commands.
        # 
        # Template for adding new columns:
        # try:
        #     conn.execute('ALTER TABLE table_name ADD COLUMN column_name TYPE')
        # except sqlite3.OperationalError:
        #     pass  # Column already exists
        # ============================================================
        
        # Migration: Add score columns if they don't exist
        try:
            conn.execute('ALTER TABLE players ADD COLUMN alias TEXT')
        except sqlite3.OperationalError:
            pass  # Column already exists

        try:
            conn.execute('ALTER TABLE players ADD COLUMN payment_exempt INTEGER DEFAULT 0')
        except sqlite3.OperationalError:
            pass  # Column already exists

        try:
            conn.execute('ALTER TABLE players ADD COLUMN one_off_ball_contributor INTEGER DEFAULT 0')
        except sqlite3.OperationalError:
            pass  # Column already exists

        try:
            conn.execute('ALTER TABLE players ADD COLUMN paypal_name TEXT')
        except sqlite3.OperationalError:
            pass  # Column already exists

        try:
            conn.execute('ALTER TABLE games ADD COLUMN team1_score INTEGER')
        except sqlite3.OperationalError:
            pass  # Column already exists
        
        try:
            conn.execute('ALTER TABLE games ADD COLUMN team2_score INTEGER')
        except sqlite3.OperationalError:
            pass  # Column already exists

        try:
            conn.execute('ALTER TABLE games ADD COLUMN is_abandoned INTEGER DEFAULT 0')
        except sqlite3.OperationalError:
            pass  # Column already exists

        try:
            conn.execute('ALTER TABLE attendance ADD COLUMN paid INTEGER DEFAULT 0')
        except sqlite3.OperationalError:
            pass  # Column already exists

        # Legacy status column values: 0 active, 1 abandoned, 2 not played.
        # Keep the existing column for backwards compatibility with deployed DBs.
        conn.execute('UPDATE games SET is_abandoned = 0 WHERE is_abandoned IS NULL')

        # Migration: an earlier, never-wired-up attempt at paypal_transactions used a
        # different column layout (txn_id/name/email/currency/status). The table was
        # never populated by any reachable route, so it's safe to recreate on the new
        # schema (txn_key/raw_name) if we detect the old shape.
        existing_paypal_cols = {row['name'] for row in conn.execute('PRAGMA table_info(paypal_transactions)').fetchall()}
        if existing_paypal_cols and 'raw_name' not in existing_paypal_cols:
            conn.execute('DROP TABLE paypal_transactions')
            conn.execute('''
                CREATE TABLE paypal_transactions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    txn_key TEXT UNIQUE NOT NULL,
                    txn_date TEXT NOT NULL,
                    raw_name TEXT NOT NULL,
                    amount REAL,
                    player_id INTEGER,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (player_id) REFERENCES players(id)
                )
            ''')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_paypal_transactions_player ON paypal_transactions(player_id)')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_paypal_transactions_date ON paypal_transactions(txn_date)')

        # Ensure default alias for known mapping
        conn.execute("UPDATE players SET alias = 'you' WHERE name = 'Dave Bird' AND (alias IS NULL OR alias = '')")

        conn.commit()

# Initialize database on module load (for Gunicorn/Azure)
init_db()

@app.route('/login', methods=['GET', 'POST'])
def login():
    if request.method == 'POST':
        password = request.form.get('password')
        if password == ADMIN_PASSWORD:
            session.clear()
            session.permanent = True
            session['logged_in'] = True
            get_csrf_token()
            logger.info('Authentication event: event=login outcome=success')
            requested_next = request.args.get('next')
            next_url = requested_next if is_safe_next_url(requested_next) else url_for('admin')
            return redirect(next_url)
        else:
            logger.info('Authentication event: event=login outcome=failure')
            return render_template('login.html', error='Incorrect password')
    return render_template('login.html')

@app.route('/logout', methods=['POST'])
def logout():
    session.pop('logged_in', None)
    session.pop('_csrf_token', None)
    logger.info('Authentication event: event=logout outcome=success')
    return redirect(url_for('index'))


WEATHER_CODE_SYMBOLS = {
    0: ('🌙', 'Clear'),
    1: ('🌤️', 'Mostly clear'),
    2: ('☁️', 'Partly cloudy'),
    3: ('☁️', 'Overcast'),
    45: ('🌫️', 'Fog'),
    48: ('🌫️', 'Rime fog'),
    51: ('🌦️', 'Light drizzle'),
    53: ('🌦️', 'Drizzle'),
    55: ('🌧️', 'Heavy drizzle'),
    56: ('🌧️', 'Freezing drizzle'),
    57: ('🌧️', 'Heavy freezing drizzle'),
    61: ('🌧️', 'Light rain'),
    63: ('🌧️', 'Rain'),
    65: ('🌧️', 'Heavy rain'),
    66: ('🌧️', 'Freezing rain'),
    67: ('🌧️', 'Heavy freezing rain'),
    71: ('🌨️', 'Light snow'),
    73: ('🌨️', 'Snow'),
    75: ('❄️', 'Heavy snow'),
    77: ('❄️', 'Snow grains'),
    80: ('🌦️', 'Light showers'),
    81: ('🌧️', 'Showers'),
    82: ('🌧️', 'Heavy showers'),
    85: ('🌨️', 'Snow showers'),
    86: ('🌨️', 'Heavy snow showers'),
    95: ('⛈️', 'Thunderstorm'),
    96: ('⛈️', 'Thunderstorm with hail'),
    99: ('⛈️', 'Thunderstorm with heavy hail'),
}


def get_historical_weather_symbols(game_dates):
    """Fetch only the 9pm historical weather symbol for past game dates."""
    today = datetime.now().date()
    dates = set()
    for game_date in game_dates:
        try:
            parsed_date = datetime.strptime(game_date, '%Y-%m-%d').date()
        except (TypeError, ValueError):
            continue
        if parsed_date < today:
            dates.add(parsed_date)

    if not dates:
        return {}

    ordered_dates = sorted(dates)
    date_groups = []
    for game_date in ordered_dates:
        if not date_groups or (game_date - date_groups[-1][0]).days > 90:
            date_groups.append([game_date])
        else:
            date_groups[-1].append(game_date)

    symbols = {}
    for date_group in date_groups:
        params = urllib.parse.urlencode({
            'latitude': os.environ.get('WEATHER_LATITUDE', '51.22834'),
            'longitude': os.environ.get('WEATHER_LONGITUDE', '-2.32211'),
            'start_date': date_group[0].isoformat(),
            'end_date': date_group[-1].isoformat(),
            'hourly': 'weather_code,temperature_2m',
            'temperature_unit': 'celsius',
            'timezone': 'Europe/London',
        })
        url = f'https://archive-api.open-meteo.com/v1/archive?{params}'
        try:
            with urllib.request.urlopen(url, timeout=4) as response:
                weather_data = json.loads(response.read().decode('utf-8'))
            times = weather_data['hourly']['time']
            weather_codes = weather_data['hourly']['weather_code']
            temperatures = weather_data['hourly']['temperature_2m']
            group_dates = {date.isoformat() for date in date_group}
            for timestamp, weather_code, temperature in zip(times, weather_codes, temperatures):
                if timestamp.endswith('T21:00') and weather_code is not None and temperature is not None:
                    game_date = timestamp[:10]
                    code = int(weather_code)
                    if game_date in group_dates:
                        symbol, description = WEATHER_CODE_SYMBOLS.get(code, ('☁️', 'Weather'))
                        symbols[game_date] = {
                            'symbol': symbol,
                            'description': description,
                            'temperature': temperature,
                        }
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError, TypeError, ValueError) as exc:
            logger.warning('Could not load historical weather for %s: %s', date_group[0], exc)

    return symbols


@app.route('/')
def index():
    from datetime import datetime, timedelta
    page = request.args.get('page', 1, type=int)
    if page < 1:
        page = 1
    per_page = 10
    offset = (page - 1) * per_page
    
    with get_db() as conn:
        # Auto-create next Wednesday game if it doesn't exist. This is retained
        # for the established weekly workflow; reads never create arbitrary games.
        today = datetime.now()
        days_until_wednesday = (2 - today.weekday()) % 7  # 2 = Wednesday (0=Monday)
        if days_until_wednesday == 0 and today.hour >= 21:  # After 9pm Wednesday, create next week
            days_until_wednesday = 7
        
        next_wednesday = today + timedelta(days=days_until_wednesday)
        next_wednesday_str = next_wednesday.strftime('%Y-%m-%d')
        
        # Check if game already exists for this Wednesday
        existing = conn.execute('SELECT id FROM games WHERE date = ?', (next_wednesday_str,)).fetchone()
        
        if not existing:
            conn.execute(
                'INSERT INTO games (date, location, notes) VALUES (?, ?, ?)',
                (next_wednesday_str, 'Selwood School', 'Weekly Wednesday 9pm game - Auto-created')
            )
            conn.commit()
        
        total_games = conn.execute('SELECT COUNT(*) as count FROM games').fetchone()['count']
        next_game = conn.execute('''
            SELECT * FROM games
            WHERE date >= date('now')
                AND (is_abandoned IS NULL OR is_abandoned = 0)
            ORDER BY date ASC
            LIMIT 1
        ''').fetchone()
        next_game_summary = None
        if next_game:
            summary = conn.execute('''
                SELECT
                    COUNT(CASE WHEN a.status = 'playing' THEN 1 END) AS playing_count,
                    COUNT(CASE WHEN a.status = 'maybe' THEN 1 END) AS maybe_count,
                    COUNT(CASE WHEN a.status = 'playing' AND COALESCE(a.paid, 0) = 1 THEN 1 END) AS paid_count
                FROM attendance a
                WHERE a.game_id = ?
            ''', (next_game['id'],)).fetchone()
            next_game_summary = {
                'id': next_game['id'],
                'date': next_game['date'],
                'location': next_game['location'],
                'playing_count': summary['playing_count'] or 0,
                'maybe_count': summary['maybe_count'] or 0,
                'paid_count': summary['paid_count'] or 0,
            }
        games = conn.execute(
            'SELECT * FROM games ORDER BY date DESC LIMIT ? OFFSET ?',
            (per_page, offset)
        ).fetchall()
        
        game_ids = [game['id'] for game in games]
        attendance_by_game = {}
        if game_ids:
            placeholders = ','.join('?' for _ in game_ids)
            attendance_rows = conn.execute(f'''
                SELECT game_id, COUNT(*) AS count
                FROM attendance
                WHERE status = 'playing' AND game_id IN ({placeholders})
                GROUP BY game_id
            ''', game_ids).fetchall()
            attendance_by_game = {row['game_id']: row['count'] for row in attendance_rows}

        game_data = []
        for game in games:
            
            # Safely get score fields (may not exist in older databases)
            try:
                team1_score = game['team1_score']
                team2_score = game['team2_score']
            except (KeyError, IndexError):
                team1_score = None
                team2_score = None
            
            game_data.append({
                'id': game['id'],
                'date': game['date'],
                'location': game['location'],
                'notes': game['notes'],
                'players_count': attendance_by_game.get(game['id'], 0),
                'team1_score': team1_score,
                'team2_score': team2_score,
                'is_abandoned': game['is_abandoned'] if 'is_abandoned' in game.keys() else 0,
                'status': (
                    'not_played' if game['is_abandoned'] == 2
                    else 'abandoned' if game['is_abandoned'] == 1
                    else 'active'
                )
            })
    
    has_prev = page > 1
    has_next = (offset + len(game_data)) < total_games
    weather_symbols = get_historical_weather_symbols(game['date'] for game in game_data)
    for game in game_data:
        game['weather'] = weather_symbols.get(game['date'])

    return render_template(
        'index.html',
        games=game_data,
        is_admin=session.get('logged_in'),
        page=page,
        has_prev=has_prev,
        has_next=has_next
        ,next_game=next_game_summary
    )

@app.route('/admin')
@login_required
def admin():
    return redirect(url_for('admin_games'))

@app.route('/admin/games')
@login_required
def admin_games():
    status_filter = request.args.get('status', 'all')
    if status_filter not in ('all', 'active', 'abandoned', 'not_played'):
        status_filter = 'all'
    page = request.args.get('page', 1, type=int)
    if page < 1:
        page = 1
    per_page = 20
    offset = (page - 1) * per_page

    with get_db() as conn:
        if status_filter == 'active':
            total_games = conn.execute('''
                SELECT COUNT(*) as count
                FROM games
                WHERE is_abandoned = 0 OR is_abandoned IS NULL
            ''').fetchone()['count']
            games = conn.execute('''
                SELECT * FROM games
                WHERE is_abandoned = 0 OR is_abandoned IS NULL
                ORDER BY date DESC
                LIMIT ? OFFSET ?
            ''', (per_page, offset)).fetchall()
        elif status_filter == 'abandoned':
            total_games = conn.execute('''
                SELECT COUNT(*) as count
                FROM games
                WHERE is_abandoned = 1
            ''').fetchone()['count']
            games = conn.execute('''
                SELECT * FROM games
                WHERE is_abandoned = 1
                ORDER BY date DESC
                LIMIT ? OFFSET ?
            ''', (per_page, offset)).fetchall()
        elif status_filter == 'not_played':
            total_games = conn.execute('''
                SELECT COUNT(*) as count
                FROM games
                WHERE is_abandoned = 2
            ''').fetchone()['count']
            games = conn.execute('''
                SELECT * FROM games
                WHERE is_abandoned = 2
                ORDER BY date DESC
                LIMIT ? OFFSET ?
            ''', (per_page, offset)).fetchall()
        else:
            total_games = conn.execute('SELECT COUNT(*) as count FROM games').fetchone()['count']
            games = conn.execute(
                'SELECT * FROM games ORDER BY date DESC LIMIT ? OFFSET ?',
                (per_page, offset)
            ).fetchall()
        
        game_ids = [game['id'] for game in games]
        attendance_by_game = {}
        if game_ids:
            placeholders = ','.join('?' for _ in game_ids)
            attendance_rows = conn.execute(f'''
                SELECT
                    a.game_id,
                    COUNT(*) as players_count,
                    SUM(CASE
                        WHEN COALESCE(p.payment_exempt, 0) = 0
                            AND COALESCE(a.paid, 0) = 0
                        THEN 1 ELSE 0
                    END) as unpaid_count
                FROM attendance a
                JOIN players p ON p.id = a.player_id
                WHERE a.game_id IN ({placeholders}) AND a.status = 'playing'
                GROUP BY a.game_id
            ''', game_ids).fetchall()
            attendance_by_game = {row['game_id']: row for row in attendance_rows}

        game_data = []
        for game in games:
            attendance = attendance_by_game.get(game['id'])
            
            game_data.append({
                'id': game['id'],
                'date': game['date'],
                'location': game['location'],
                'notes': game['notes'],
                'players_count': attendance['players_count'] if attendance else 0,
                'unpaid_count': attendance['unpaid_count'] if attendance and attendance['unpaid_count'] is not None else 0,
                'is_abandoned': game['is_abandoned'] if 'is_abandoned' in game.keys() else 0,
                'status': (
                    'not_played' if game['is_abandoned'] == 2
                    else 'abandoned' if game['is_abandoned'] == 1
                    else 'active'
                )
            })
    
    has_prev = page > 1
    has_next = (offset + len(game_data)) < total_games

    return render_template(
        'admin_games.html',
        games=game_data,
        status_filter=status_filter,
        page=page,
        has_prev=has_prev,
        has_next=has_next
    )

@app.route('/admin/players')
@login_required
def admin_players():
    with get_db() as conn:
        total_games_count = conn.execute("""
            SELECT COUNT(*) as count
            FROM games
            WHERE date <= date('now')
                AND (is_abandoned IS NULL OR is_abandoned = 0)
        """).fetchone()['count']
        payment_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'weekly_payment_amount'"
        ).fetchone()
        try:
            weekly_payment_amount = float(payment_setting['value']) if payment_setting and payment_setting['value'] is not None else 0.0
        except (TypeError, ValueError):
            weekly_payment_amount = 0.0

        # Attendance denominator is all non-abandoned past games.
        players = conn.execute('''
            SELECT 
                p.id,
                p.name,
                p.alias,
                p.phone,
                p.email,
                p.skill_rating,
                COALESCE(p.payment_exempt, 0) as payment_exempt,
                COALESCE(p.one_off_ball_contributor, 0) as one_off_ball_contributor,
                COUNT(DISTINCT CASE
                    WHEN a.status = 'playing'
                        AND g.date <= date('now')
                        AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                    THEN a.game_id END) as games_played,
                COUNT(DISTINCT CASE
                    WHEN a.status = 'playing'
                        AND COALESCE(a.paid, 0) = 1
                        AND g.date <= date('now')
                        AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                    THEN a.game_id END) as paid_games,
                ? as total_games,
                CASE 
                    WHEN ? > 0 
                    THEN ROUND((COUNT(DISTINCT CASE
                        WHEN a.status = 'playing'
                            AND g.date <= date('now')
                            AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                        THEN a.game_id END) * 100.0 / ?), 1)
                    ELSE 0 
                END as attendance_rate
            FROM players p
            LEFT JOIN attendance a ON p.id = a.player_id
            LEFT JOIN games g ON a.game_id = g.id
            GROUP BY p.id, p.name, p.alias, p.phone, p.email, p.skill_rating, p.payment_exempt, p.one_off_ball_contributor
            ORDER BY p.name
        ''', (total_games_count, total_games_count, total_games_count)).fetchall()

    player_faces = {player['id']: get_player_face_url(player['id']) for player in players}

    return render_template(
        'admin_players.html',
        players=players,
        player_faces=player_faces,
        weekly_payment_amount=weekly_payment_amount,
        shield_upload_error=request.args.get('shield_upload_error'),
        shield_upload_success=request.args.get('shield_upload_success'),
        custom_shield_url=get_custom_shield_url()
    )


@app.route('/admin/wall-of-praise/contributors', methods=['POST'])
@login_required
def update_wall_of_praise_contributors():
    selected_player_ids = {
        int(player_id)
        for player_id in request.form.getlist('contributor_ids')
        if str(player_id).isdigit()
    }

    with get_db() as conn:
        all_player_ids = [row['id'] for row in conn.execute('SELECT id FROM players').fetchall()]
        for player_id in all_player_ids:
            conn.execute(
                'UPDATE players SET one_off_ball_contributor = ? WHERE id = ?',
                (1 if player_id in selected_player_ids else 0, player_id)
            )
        conn.commit()

    return redirect(url_for('admin_players'))


@app.route('/admin/wall-of-praise/shield-upload', methods=['POST'])
@login_required
def upload_wall_of_praise_shield():
    shield_file = request.files.get('shield_file')
    ok, message = save_custom_shield(shield_file)
    if ok:
        return redirect(url_for('admin_players', shield_upload_success=message))
    return redirect(url_for('admin_players', shield_upload_error=message))


@app.route('/admin/player-faces', methods=['GET', 'POST'])
@login_required
def admin_player_faces():
    if request.method == 'POST':
        player_id = request.form.get('player_id', type=int)
        file = request.files.get('face_image')

        if not player_id:
            return redirect(url_for('admin_player_faces', error='Please choose a player and an image file.'))

        ok, message = save_player_face(player_id, file)
        if ok:
            return redirect(url_for('admin_player_faces', success=message))
        return redirect(url_for('admin_player_faces', error=message))

    with get_db() as conn:
        players = conn.execute('SELECT id, name FROM players ORDER BY name').fetchall()

    player_faces = {player['id']: get_player_face_url(player['id']) for player in players}
    return render_template(
        'admin_player_faces.html',
        players=players,
        player_faces=player_faces,
        error=request.args.get('error'),
        success=request.args.get('success')
    )


@app.route('/players/<int:player_id>/face', methods=['POST'])
@login_required
def upload_player_face(player_id):
    file = request.files.get('face_image')
    ok, _ = save_player_face(player_id, file)
    return redirect(url_for('edit_player', player_id=player_id))

@app.route('/admin/player-scores')
@login_required
def admin_player_scores():
    with get_db() as conn:
        target_year = parse_season_year(request.args.get('year'))
        if target_year is None:
            target_year = get_active_season_year(conn)
        rows = [
            dict(row)
            for row in get_player_score_history(conn, target_year=target_year)
        ]

    return render_template(
        'admin_player_scores.html',
        summary=None,
        rows=rows,
        error=request.args.get('error'),
    )


@app.route('/admin/player-scores/recalculate', methods=['POST'])
@login_required
def recalculate_player_scores_route():
    source_year = parse_season_year(request.form.get('source_season_year'))
    target_year = parse_season_year(request.form.get('target_season_year'))
    if (
        source_year is None
        or target_year is None
        or target_year <= source_year
    ):
        return redirect(url_for(
            'admin_settings',
            score_error='Choose valid seasons with the target year after the source year.',
        ))

    try:
        with get_db() as conn:
            summary = recalculate_player_scores(conn, source_year, target_year)
            rows = [dict(row) for row in summary['rows']]
    except Exception:
        logger.exception(
            'Player score recalculation failed: source_year=%s target_year=%s',
            source_year,
            target_year,
        )
        return redirect(url_for(
            'admin_settings',
            score_error='Player score recalculation failed. Existing ratings were not changed.',
        ))

    logger.info(
        'Player score recalculation completed: source_year=%s target_year=%s '
        'eligible_games=%s players_recalculated=%s players_carried_forward=%s',
        summary['source_season_year'],
        summary['target_season_year'],
        summary['eligible_games'],
        summary['players_recalculated'],
        summary['players_carried_forward'],
    )
    return render_template(
        'admin_player_scores.html',
        summary=summary,
        rows=rows,
        error=None,
    )


@app.route('/admin/settings', methods=['GET', 'POST'])
@login_required
def admin_settings():
    with get_db() as conn:
        if request.method == 'POST':
            notifications_enabled = request.form.get('notifications_enabled') == 'on'
            stickers_feature_enabled = request.form.get('stickers_enabled') == 'on'
            weekly_payment_amount_raw = request.form.get('weekly_payment_amount', '').strip()
            rankings_face_size_raw = request.form.get('rankings_face_size', '').strip()

            try:
                weekly_payment_amount = float(weekly_payment_amount_raw) if weekly_payment_amount_raw else 0.0
            except ValueError:
                weekly_payment_amount = 0.0
            weekly_payment_amount = max(0.0, weekly_payment_amount)

            try:
                rankings_face_size = int(rankings_face_size_raw) if rankings_face_size_raw else 16
            except ValueError:
                rankings_face_size = 16
            rankings_face_size = max(8, min(36, rankings_face_size))
            
            # Update or insert setting
            conn.execute('''
                INSERT OR REPLACE INTO settings (key, value) 
                VALUES ('notifications_enabled', ?)
            ''', ('true' if notifications_enabled else 'false',))
            conn.execute('''
                INSERT OR REPLACE INTO settings (key, value)
                VALUES ('stickers_enabled', ?)
            ''', ('true' if stickers_feature_enabled else 'false',))
            conn.execute('''
                INSERT OR REPLACE INTO settings (key, value)
                VALUES ('weekly_payment_amount', ?)
            ''', (str(weekly_payment_amount),))
            conn.execute('''
                INSERT OR REPLACE INTO settings (key, value)
                VALUES ('rankings_face_size', ?)
            ''', (str(rankings_face_size),))
            conn.commit()
            
            return redirect(url_for('admin_settings'))
        
        # GET request - fetch current setting
        setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'notifications_enabled'"
        ).fetchone()
        stickers_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'stickers_enabled'"
        ).fetchone()
        payment_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'weekly_payment_amount'"
        ).fetchone()
        face_size_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'rankings_face_size'"
        ).fetchone()
        
        notifications_enabled = setting['value'] == 'true' if setting else False
        stickers_feature_enabled = stickers_setting['value'] == 'true' if stickers_setting else True
        try:
            weekly_payment_amount = float(payment_setting['value']) if payment_setting and payment_setting['value'] is not None else 0.0
        except (TypeError, ValueError):
            weekly_payment_amount = 0.0
        try:
            rankings_face_size = int(face_size_setting['value']) if face_size_setting and face_size_setting['value'] is not None else 16
        except (TypeError, ValueError):
            rankings_face_size = 16
        rankings_face_size = max(8, min(36, rankings_face_size))
        active_season_year = get_active_season_year(conn)
    
    return render_template(
        'admin_settings.html',
        notifications_enabled=notifications_enabled,
        stickers_enabled=stickers_feature_enabled,
        weekly_payment_amount=weekly_payment_amount,
        rankings_face_size=rankings_face_size,
        active_season_year=active_season_year,
        next_season_year=active_season_year + 1,
        season_reset=request.args.get('season_reset'),
        season_error=request.args.get('season_error'),
        score_error=request.args.get('score_error'),
    )


@app.route('/admin/seasons/reset', methods=['POST'])
@login_required
def reset_season():
    with get_db() as conn:
        active_year = get_active_season_year(conn)
        target_year = parse_season_year(request.form.get('season_year'))
        if target_year is None or target_year <= active_year:
            return redirect(url_for(
                'admin_settings',
                season_error=f'Enter a new season year after {active_year}.'
            ))

        conn.execute(
            'INSERT OR REPLACE INTO season_archives (year) VALUES (?)',
            (active_year,)
        )
        conn.execute(
            '''
            INSERT OR REPLACE INTO settings (key, value)
            VALUES ('active_season_year', ?)
            ''',
            (str(target_year),)
        )
        conn.commit()

    return redirect(url_for('admin_settings', season_reset=target_year))


@app.route('/api/settings/notifications')
def get_notification_setting():
    """API endpoint for JavaScript to check if notifications are enabled"""
    with get_db() as conn:
        setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'notifications_enabled'"
        ).fetchone()
        
        enabled = setting['value'] == 'true' if setting else False
    
    return jsonify({'enabled': enabled})
    with get_db() as conn:
        players = conn.execute('''
            SELECT p.*,
                COUNT(a.id) as total_games,
                SUM(CASE WHEN a.status = 'playing' THEN 1 ELSE 0 END) as games_played,
                CASE 
                    WHEN COUNT(a.id) > 0 
                    THEN CAST(SUM(CASE WHEN a.status = 'playing' THEN 1 ELSE 0 END) AS REAL) / COUNT(a.id) * 100
                    ELSE 0
                END as attendance_rate
            FROM players p
            LEFT JOIN attendance a ON p.id = a.player_id
            GROUP BY p.id
            ORDER BY attendance_rate DESC, p.name
        ''').fetchall()
    
    return render_template('admin_players.html', players=players)

@app.route('/players')
def players():
    # Check if user is logged in
    if session.get('logged_in'):
        return redirect(url_for('admin_players'))
    else:
        # Public view - only show player names
        with get_db() as conn:
            players = conn.execute('SELECT id, name FROM players ORDER BY name').fetchall()
        return render_template('players_public.html', players=players)

@app.route('/seasons')
def seasons():
    with get_db() as conn:
        active_year = get_active_season_year(conn)
        season_years = get_available_season_years(conn)
        season_rows = []
        for year in season_years:
            summary = conn.execute(
                '''
                SELECT
                    COUNT(*) AS total_games,
                    SUM(
                        CASE
                            WHEN team1_score IS NOT NULL AND team2_score IS NOT NULL
                            THEN 1 ELSE 0
                        END
                    ) AS scored_games
                FROM games
                WHERE strftime('%Y', date) = ?
                    AND (is_abandoned IS NULL OR is_abandoned = 0)
                ''',
                (str(year),)
            ).fetchone()
            season_rows.append({
                'year': year,
                'total_games': summary['total_games'] or 0,
                'scored_games': summary['scored_games'] or 0,
                'is_active': year == active_year
            })

    return render_template(
        'seasons.html',
        active_year=active_year,
        season_rows=season_rows
    )


@app.route('/leaderboard')
def leaderboard():
    from datetime import datetime
    form_guide_lookup = {}
    best_active_streak = None
    best_synergy_pair = None
    momentum_lookup = {}
    top_hot_player = None
    color_win_totals = {'pink_wins': 0, 'yellow_wins': 0, 'draws': 0}
    color_player_leaders = []
    top_pink_winner = None
    top_yellow_winner = None
    
    with get_db() as conn:
        if request.args.get('year') == 'all-time':
            data = build_all_time_leaderboard_data(conn)
            return render_template(
                'leaderboard.html',
                leaderboard=data['leaderboard'],
                form_guide_lookup={},
                attendance_leaderboard=data['attendance'],
                total_games=data['completed_games'],
                total_players=len(data['leaderboard']),
                average_players_per_game=data['average_players_per_game'],
                average_games_per_player=data['average_games_per_player'],
                year='All-Time',
                all_time=True,
                best_active_streak=None,
                best_synergy_pair=None,
                momentum_lookup={},
                top_hot_player=None,
                color_win_totals=color_win_totals,
                color_player_leaders=[],
                top_pink_winner=None,
                top_yellow_winner=None,
                available_seasons=get_available_season_years(conn),
                final_score_game_id=None
            )

        current_year = get_requested_season_year(conn)
        latest_pending = conn.execute('''
            SELECT id, date FROM games
            WHERE date <= date('now')
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND (team1_score IS NULL OR team2_score IS NULL)
            ORDER BY date DESC
            LIMIT 1
        ''').fetchone()

        latest_completed = conn.execute('''
            SELECT id, date FROM games
            WHERE date <= date('now')
                AND (is_abandoned IS NULL OR is_abandoned = 0)
            ORDER BY date DESC
            LIMIT 1
        ''').fetchone()

        final_score_target = latest_pending if latest_pending else latest_completed

        # Get all games with scores from this year
        leaderboard_data = conn.execute('''
            SELECT 
                p.id,
                p.name,
                SUM(CASE 
                    WHEN (ta.team_number = 1 AND g.team1_score > g.team2_score) OR
                         (ta.team_number = 2 AND g.team2_score > g.team1_score)
                    THEN 1 ELSE 0 
                END) as wins,
                SUM(CASE 
                    WHEN (ta.team_number = 1 AND g.team1_score < g.team2_score) OR
                         (ta.team_number = 2 AND g.team2_score < g.team1_score)
                    THEN 1 ELSE 0 
                END) as losses,
                SUM(CASE 
                    WHEN g.team1_score = g.team2_score
                    THEN 1 ELSE 0
                END) as draws,
                COUNT(*) as total_games
            FROM players p
            JOIN team_assignments ta ON p.id = ta.player_id
            JOIN games g ON ta.game_id = g.id
            WHERE g.team1_score IS NOT NULL 
                AND g.team2_score IS NOT NULL
                AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                AND strftime('%Y', g.date) = ?
            GROUP BY p.id, p.name
            HAVING total_games > 0
            ORDER BY wins DESC, total_games DESC, p.name
        ''', (str(current_year),)).fetchall()
        
        # Calculate win percentages
        leaderboard = []
        for row in leaderboard_data:
            win_pct = round((row['wins'] / row['total_games'] * 100) if row['total_games'] > 0 else 0, 1)
            loss_pct = round((row['losses'] / row['total_games'] * 100) if row['total_games'] > 0 else 0, 1)
            non_loss_pct = round(((row['wins'] + row['draws']) / row['total_games'] * 100) if row['total_games'] > 0 else 0, 1)
            leaderboard.append({
                'id': row['id'],
                'name': row['name'],
                'wins': row['wins'],
                'draws': row['draws'],
                'losses': row['losses'],
                'total_games': row['total_games'],
                'win_percentage': win_pct,
                'loss_percentage': loss_pct,
                'non_loss_percentage': non_loss_pct
            })

        year_start = f"{current_year}-01-01"
        next_year_start = f"{current_year + 1}-01-01"
        form_rows = conn.execute('''
            WITH player_results AS (
                SELECT DISTINCT
                    ta.player_id,
                    g.id as game_id,
                    g.date,
                    CASE
                        WHEN (ta.team_number = 1 AND g.team1_score > g.team2_score) OR
                             (ta.team_number = 2 AND g.team2_score > g.team1_score)
                        THEN 'W'
                        WHEN g.team1_score = g.team2_score
                        THEN 'D'
                        ELSE 'L'
                    END as result
                FROM team_assignments ta
                JOIN games g ON g.id = ta.game_id
                WHERE g.team1_score IS NOT NULL
                    AND g.team2_score IS NOT NULL
                    AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                    AND g.date >= ?
                    AND g.date < ?
            ),
            ranked AS (
                SELECT
                    player_id,
                    result,
                    ROW_NUMBER() OVER (
                        PARTITION BY player_id
                        ORDER BY date DESC, game_id DESC
                    ) as rn
                FROM player_results
            )
            SELECT player_id, result
            FROM ranked
            WHERE rn <= 5
            ORDER BY player_id ASC, rn ASC
        ''', (year_start, next_year_start)).fetchall()

        for row in form_rows:
            form_guide_lookup.setdefault(row['player_id'], []).append(row['result'])
        
        # Get total games with scores
        total_games = conn.execute('''
            SELECT COUNT(*) as count 
            FROM games 
            WHERE team1_score IS NOT NULL 
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
        ''', (str(current_year),)).fetchone()['count']
        
        total_games_year = conn.execute('''
            SELECT COUNT(*) as count
            FROM games
            WHERE date <= date('now')
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
        ''', (str(current_year),)).fetchone()['count']

        color_totals_row = conn.execute('''
            SELECT
                SUM(CASE WHEN team1_score > team2_score THEN 1 ELSE 0 END) as pink_wins,
                SUM(CASE WHEN team2_score > team1_score THEN 1 ELSE 0 END) as yellow_wins,
                SUM(CASE WHEN team1_score = team2_score THEN 1 ELSE 0 END) as draws
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
        ''', (str(current_year),)).fetchone()

        if color_totals_row:
            color_win_totals = {
                'pink_wins': color_totals_row['pink_wins'] or 0,
                'yellow_wins': color_totals_row['yellow_wins'] or 0,
                'draws': color_totals_row['draws'] or 0
            }

        color_player_rows = conn.execute('''
            SELECT
                p.id,
                p.name,
                SUM(CASE
                    WHEN ta.team_number = 1 AND g.team1_score > g.team2_score
                    THEN 1 ELSE 0
                END) as pink_wins,
                SUM(CASE
                    WHEN ta.team_number = 2 AND g.team2_score > g.team1_score
                    THEN 1 ELSE 0
                END) as yellow_wins,
                SUM(CASE
                    WHEN (ta.team_number = 1 AND g.team1_score > g.team2_score) OR
                         (ta.team_number = 2 AND g.team2_score > g.team1_score)
                    THEN 1 ELSE 0
                END) as total_wins
            FROM players p
            JOIN team_assignments ta ON p.id = ta.player_id
            JOIN games g ON ta.game_id = g.id
            WHERE g.team1_score IS NOT NULL
                AND g.team2_score IS NOT NULL
                AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                AND strftime('%Y', g.date) = ?
            GROUP BY p.id, p.name
            HAVING total_wins > 0
            ORDER BY total_wins DESC, p.name
        ''', (str(current_year),)).fetchall()

        for row in color_player_rows:
            pink_wins = row['pink_wins'] or 0
            yellow_wins = row['yellow_wins'] or 0
            best_color = 'Pink'
            if yellow_wins > pink_wins:
                best_color = 'Yellow'
            elif yellow_wins == pink_wins:
                best_color = 'Even'

            color_player_leaders.append({
                'id': row['id'],
                'name': row['name'],
                'name_initial': format_name_with_initial(row['name']),
                'pink_wins': pink_wins,
                'yellow_wins': yellow_wins,
                'total_wins': row['total_wins'] or 0,
                'best_color': best_color
            })

        if color_player_leaders:
            top_pink_winner = sorted(
                color_player_leaders,
                key=lambda row: (-row['pink_wins'], -row['total_wins'], row['name'].lower())
            )[0]
            top_yellow_winner = sorted(
                color_player_leaders,
                key=lambda row: (-row['yellow_wins'], -row['total_wins'], row['name'].lower())
            )[0]

        momentum_payload = build_momentum_table(conn, current_year)
        momentum_lookup = momentum_payload['lookup']
        momentum_table = momentum_payload['table']
        hot_players = [row for row in momentum_table if row['trend'] == 'hot']
        if hot_players:
            top_hot_player = hot_players[0]

        # Attendance leaderboard for current year.
        # Denominator is all non-abandoned games in the year.
        # Explicitly filter out abandoned games to ensure they're never included.
        attendance_data = conn.execute('''
            SELECT 
                p.id,
                p.name,
                COUNT(DISTINCT CASE
                    WHEN a.status = 'playing'
                        AND g.date <= date('now')
                        AND g.is_abandoned = 0
                        AND strftime('%Y', g.date) = ?
                    THEN a.game_id END) as games_played,
                ? as total_games,
                CASE 
                    WHEN ? > 0 
                    THEN ROUND(COUNT(DISTINCT CASE
                        WHEN a.status = 'playing'
                            AND g.date <= date('now')
                            AND g.is_abandoned = 0
                            AND strftime('%Y', g.date) = ?
                        THEN a.game_id END) * 100.0 / ?, 1)
                    ELSE 0 
                END as attendance_rate
            FROM players p
            LEFT JOIN attendance a ON p.id = a.player_id
            LEFT JOIN games g ON a.game_id = g.id
            WHERE g.id IS NULL OR g.is_abandoned = 0
            GROUP BY p.id, p.name
            ORDER BY attendance_rate DESC, games_played DESC, p.name
        ''', (str(current_year), total_games_year, total_games_year, str(current_year), total_games_year)).fetchall()

        participation_summary = conn.execute('''
            WITH qualifying_games AS (
                SELECT id
                FROM games
                WHERE date <= date('now')
                    AND (is_abandoned IS NULL OR is_abandoned = 0)
                    AND strftime('%Y', date) = ?
            ),
            qualifying_appearances AS (
                SELECT a.game_id, a.player_id
                FROM attendance a
                JOIN qualifying_games g ON g.id = a.game_id
                WHERE a.status = 'playing'
            )
            SELECT
                (SELECT COUNT(*) FROM qualifying_games) AS game_count,
                COUNT(*) AS appearance_count,
                COUNT(DISTINCT player_id) AS active_player_count
            FROM qualifying_appearances
        ''', (str(current_year),)).fetchone()

        participation_game_count = participation_summary['game_count']
        appearance_count = participation_summary['appearance_count']
        active_player_count = participation_summary['active_player_count']
        average_players_per_game = round(
            appearance_count / participation_game_count, 1
        ) if participation_game_count else 0.0
        average_games_per_player = round(
            appearance_count / active_player_count, 1
        ) if active_player_count else 0.0

        scored_games = conn.execute('''
            SELECT id, date, team1_score, team2_score
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
            ORDER BY date ASC
        ''', (str(current_year),)).fetchall()

        if scored_games:
            game_ids = [g['id'] for g in scored_games]
            placeholders = ','.join('?' * len(game_ids))
            assignments = conn.execute(f'''
                SELECT ta.game_id, ta.player_id, ta.team_number, p.name
                FROM team_assignments ta
                JOIN players p ON p.id = ta.player_id
                WHERE ta.game_id IN ({placeholders})
                ORDER BY ta.game_id, ta.team_number, p.name
            ''', game_ids).fetchall()

            game_teams = {}
            player_names = {}
            for row in assignments:
                game_teams.setdefault(row['game_id'], {}).setdefault(row['team_number'], []).append(row['player_id'])
                player_names[row['player_id']] = row['name']

            streaks = {pid: 0 for pid in player_names.keys()}
            for game in scored_games:
                gid = game['id']
                t1 = game['team1_score']
                t2 = game['team2_score']

                for team_number in (1, 2):
                    for pid in game_teams.get(gid, {}).get(team_number, []):
                        won = (team_number == 1 and t1 > t2) or (team_number == 2 and t2 > t1)
                        if won:
                            streaks[pid] += 1
                        else:
                            streaks[pid] = 0

            if streaks:
                best_pid, best_value = max(
                    streaks.items(),
                    key=lambda item: (item[1], player_names.get(item[0], '').lower())
                )
                best_active_streak = {
                    'player_id': best_pid,
                    'name': player_names.get(best_pid, ''),
                    'name_initial': format_name_with_initial(player_names.get(best_pid, '')),
                    'streak': best_value
                }

            pair_stats = {}

            def bump_pair(pid_a, pid_b, result_key):
                key = (pid_a, pid_b) if pid_a < pid_b else (pid_b, pid_a)
                if key not in pair_stats:
                    pair_stats[key] = {'games': 0, 'wins': 0, 'draws': 0, 'losses': 0}
                pair_stats[key]['games'] += 1
                pair_stats[key][result_key] += 1

            games_by_id = {g['id']: g for g in scored_games}
            for gid, teams in game_teams.items():
                game = games_by_id.get(gid)
                if not game:
                    continue

                t1_players = teams.get(1, [])
                t2_players = teams.get(2, [])
                t1 = game['team1_score']
                t2 = game['team2_score']

                if t1 == t2:
                    team1_result = 'draws'
                    team2_result = 'draws'
                elif t1 > t2:
                    team1_result = 'wins'
                    team2_result = 'losses'
                else:
                    team1_result = 'losses'
                    team2_result = 'wins'

                for i in range(len(t1_players)):
                    for j in range(i + 1, len(t1_players)):
                        bump_pair(t1_players[i], t1_players[j], team1_result)

                for i in range(len(t2_players)):
                    for j in range(i + 1, len(t2_players)):
                        bump_pair(t2_players[i], t2_players[j], team2_result)

            min_pair_games = 2
            eligible_pairs = []
            for (pid_a, pid_b), stats in pair_stats.items():
                if stats['games'] < min_pair_games:
                    continue
                win_rate = round((stats['wins'] * 100.0 / stats['games']), 1) if stats['games'] > 0 else 0.0
                eligible_pairs.append({
                    'pid_a': pid_a,
                    'pid_b': pid_b,
                    'player_a': player_names.get(pid_a, ''),
                    'player_b': player_names.get(pid_b, ''),
                    'wins': stats['wins'],
                    'draws': stats['draws'],
                    'losses': stats['losses'],
                    'games': stats['games'],
                    'win_rate': win_rate
                })

            if eligible_pairs:
                best_synergy_pair = sorted(
                    eligible_pairs,
                    key=lambda row: (
                        -row['win_rate'],
                        -row['games'],
                        row['player_a'].lower(),
                        row['player_b'].lower()
                    )
                )[0]
                best_synergy_pair['pair_name'] = (
                    f"{format_name_with_initial(best_synergy_pair['player_a'])} + "
                    f"{format_name_with_initial(best_synergy_pair['player_b'])}"
                )

        available_seasons = get_available_season_years(conn)
    
    return render_template('leaderboard.html', 
                         leaderboard=leaderboard,
                         form_guide_lookup=form_guide_lookup,
                         attendance_leaderboard=attendance_data,
                         total_games=total_games,
                         total_players=len(leaderboard),
                         average_players_per_game=average_players_per_game,
                         average_games_per_player=average_games_per_player,
                         year=current_year,
                         all_time=False,
                         best_active_streak=best_active_streak,
                         best_synergy_pair=best_synergy_pair,
                         momentum_lookup=momentum_lookup,
                         top_hot_player=top_hot_player,
                         color_win_totals=color_win_totals,
                         color_player_leaders=color_player_leaders,
                         top_pink_winner=top_pink_winner,
                         top_yellow_winner=top_yellow_winner,
                         available_seasons=available_seasons,
                         final_score_game_id=final_score_target['id'] if final_score_target else None)


def build_all_time_leaderboard_data(conn):
    leaderboard_rows = conn.execute('''
            SELECT
                p.id,
                p.name,
                SUM(CASE
                    WHEN (ta.team_number = 1 AND g.team1_score > g.team2_score) OR
                         (ta.team_number = 2 AND g.team2_score > g.team1_score)
                    THEN 1 ELSE 0
                END) AS wins,
                SUM(CASE
                    WHEN g.team1_score = g.team2_score
                    THEN 1 ELSE 0
                END) AS draws,
                SUM(CASE
                    WHEN (ta.team_number = 1 AND g.team1_score < g.team2_score) OR
                         (ta.team_number = 2 AND g.team2_score < g.team1_score)
                    THEN 1 ELSE 0
                END) AS losses,
                COUNT(*) AS total_games
            FROM players p
            JOIN team_assignments ta ON ta.player_id = p.id
            JOIN games g ON g.id = ta.game_id
            WHERE g.team1_score IS NOT NULL
                AND g.team2_score IS NOT NULL
                AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
            GROUP BY p.id, p.name
            ORDER BY wins DESC, total_games DESC, p.name COLLATE NOCASE, p.id
        ''').fetchall()

    leaderboard = []
    for row in leaderboard_rows:
        total_games = row['total_games'] or 0
        wins = row['wins'] or 0
        draws = row['draws'] or 0
        losses = row['losses'] or 0
        leaderboard.append({
            'id': row['id'],
            'name': row['name'],
            'wins': wins,
            'draws': draws,
            'losses': losses,
            'total_games': total_games,
            'win_percentage': round(wins * 100.0 / total_games, 1) if total_games else 0.0,
            'non_loss_percentage': round((wins + draws) * 100.0 / total_games, 1) if total_games else 0.0
        })

    completed_games = conn.execute('''
            SELECT COUNT(*) AS count
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
        ''').fetchone()['count']

    attendance_total_games = conn.execute('''
            SELECT COUNT(*) AS count
            FROM games
            WHERE date <= date('now')
                AND (is_abandoned IS NULL OR is_abandoned = 0)
        ''').fetchone()['count']

    attendance_rows = conn.execute('''
            SELECT
                p.id,
                p.name,
                COUNT(DISTINCT CASE
                    WHEN a.status = 'playing'
                        AND g.date <= date('now')
                        AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                    THEN a.game_id END) AS games_played
            FROM players p
            LEFT JOIN attendance a ON a.player_id = p.id
            LEFT JOIN games g ON g.id = a.game_id
            GROUP BY p.id, p.name
            ORDER BY games_played DESC, p.name COLLATE NOCASE, p.id
        ''').fetchall()

    attendance = [
        {
            'id': row['id'],
            'name': row['name'],
            'games_played': row['games_played'] or 0,
            'attendance_rate': round(
                (row['games_played'] or 0) * 100.0 / attendance_total_games, 1
            ) if attendance_total_games else 0.0
        }
        for row in attendance_rows
    ]

    participation = conn.execute('''
        WITH qualifying_games AS (
            SELECT id
            FROM games
            WHERE date <= date('now')
                AND (is_abandoned IS NULL OR is_abandoned = 0)
        ),
        qualifying_appearances AS (
            SELECT a.game_id, a.player_id
            FROM attendance a
            JOIN qualifying_games g ON g.id = a.game_id
            WHERE a.status = 'playing'
        )
        SELECT
            (SELECT COUNT(*) FROM qualifying_games) AS game_count,
            COUNT(*) AS appearance_count,
            COUNT(DISTINCT player_id) AS active_player_count
        FROM qualifying_appearances
    ''').fetchone()
    game_count = participation['game_count'] or 0
    appearance_count = participation['appearance_count'] or 0
    active_player_count = participation['active_player_count'] or 0

    return {
        'leaderboard': leaderboard,
        'attendance': attendance,
        'completed_games': completed_games,
        'attendance_total_games': attendance_total_games,
        'average_players_per_game': round(appearance_count / game_count, 1) if game_count else 0.0,
        'average_games_per_player': round(appearance_count / active_player_count, 1) if active_player_count else 0.0
    }


@app.route('/leaderboard/all-time')
def all_time_leaderboard():
    with get_db() as conn:
        data = build_all_time_leaderboard_data(conn)
    return render_template('leaderboard_all_time.html', **data)


@app.route('/players/<int:player_id>/stats')
def player_stats(player_id):
    with get_db() as conn:
        current_year = get_requested_season_year(conn)
        player = conn.execute('SELECT id, name FROM players WHERE id = ?', (player_id,)).fetchone()
        if not player:
            return "Player not found", 404

        h2h_targets = conn.execute('''
            SELECT id, name
            FROM players
            WHERE id != ?
            ORDER BY name ASC
        ''', (player_id,)).fetchall()

        games = conn.execute('''
            SELECT
                g.id,
                g.date,
                g.team1_score,
                g.team2_score,
                ta.team_number,
                CASE
                    WHEN (ta.team_number = 1 AND g.team1_score > g.team2_score) OR
                         (ta.team_number = 2 AND g.team2_score > g.team1_score)
                    THEN 'win'
                    WHEN g.team1_score = g.team2_score
                    THEN 'draw'
                    ELSE 'loss'
                END as result,
                CASE WHEN ta.team_number = 1 THEN g.team1_score ELSE g.team2_score END as player_score,
                CASE WHEN ta.team_number = 1 THEN g.team2_score ELSE g.team1_score END as opponent_score
            FROM games g
            JOIN team_assignments ta ON g.id = ta.game_id AND ta.player_id = ?
            WHERE g.team1_score IS NOT NULL
                AND g.team2_score IS NOT NULL
                AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                AND strftime('%Y', g.date) = ?
            ORDER BY g.date DESC
        ''', (player_id, str(current_year))).fetchall()

    return render_template('player_stats.html',
                           player=player,
                           games=games,
                           year=current_year,
                           h2h_targets=h2h_targets)

@app.route('/help')
def help_page():
    return render_template('help.html')


@app.route('/stickers', methods=['GET', 'POST'])
@login_required
def stickers():
    if not stickers_enabled():
        return redirect(url_for('index'))

    if request.method == 'POST':
        if not session.get('logged_in'):
            return redirect(url_for('stickers'))

        name = (request.form.get('name') or '').strip()
        position = (request.form.get('position') or '').strip()
        photo = request.files.get('photo')

        if not name:
            return redirect(url_for('stickers', error='Give the sticker player a name before uploading.'))

        with get_db() as conn:
            try:
                cursor = conn.execute(
                    'INSERT INTO sticker_players (name, position) VALUES (?, ?)',
                    (name, position or None)
                )
                sticker_id = cursor.lastrowid
                ok, message = save_sticker_image(sticker_id, photo)
                if not ok:
                    conn.execute('DELETE FROM sticker_players WHERE id = ?', (sticker_id,))
                    conn.commit()
                    return redirect(url_for('stickers', error=message))

                conn.commit()
            except sqlite3.IntegrityError:
                return redirect(url_for('stickers', error='That player name already exists in the sticker pool.'))

        return redirect(url_for('stickers', success=f'{name} is ready for packets.'))

    sticker_players = load_sticker_players()
    return render_template(
        'stickers.html',
        sticker_players=sticker_players,
        packet=None,
        error=request.args.get('error'),
        success=request.args.get('success')
    )


@app.route('/stickers/open', methods=['POST'])
@login_required
def open_sticker_packet():
    if not stickers_enabled():
        return redirect(url_for('index'))

    sticker_players = load_sticker_players()
    if len(sticker_players) < STICKER_PACKET_SIZE:
        return redirect(
            url_for(
                'stickers',
                error=(
                    f'Need at least {STICKER_PACKET_SIZE} players in the packet pool '
                    '(uploaded stickers + WNFC player list).'
                )
            )
        )

    selected_players = random.sample(sticker_players, STICKER_PACKET_SIZE)
    shiny_index = random.randrange(STICKER_PACKET_SIZE)
    packet = [
        build_sticker_card(player, is_shiny=index == shiny_index)
        for index, player in enumerate(selected_players)
    ]

    return render_template(
        'stickers.html',
        sticker_players=sticker_players,
        packet=packet,
        error=None,
        success=None
    )


@app.route('/wall-of-praise')
def wall_of_praise():
    with get_db() as conn:
        contributors = conn.execute('''
            SELECT
                p.name
            FROM players p
            WHERE COALESCE(p.one_off_ball_contributor, 0) = 1
            ORDER BY p.name
        ''').fetchall()

    custom_shield_url = get_custom_shield_url()
    shield_preview_url = custom_shield_url if custom_shield_url else '/wall-of-praise/shield.png?preview=1'

    return render_template(
        'wall_of_praise.html',
        contributors=contributors,
        shield_preview_url=shield_preview_url
    )


@app.route('/wall-of-praise/shield.svg')
def wall_of_praise_shield():
    custom_png = os.path.join(_wall_asset_dir(), 'custom_shield.png')
    custom_svg = os.path.join(_wall_asset_dir(), 'custom_shield.svg')
    if os.path.exists(custom_svg):
        with open(custom_svg, 'r', encoding='utf-8') as shield_file:
            response = make_response(shield_file.read())
        response.headers['Content-Type'] = 'image/svg+xml; charset=utf-8'
        response.headers['Content-Disposition'] = 'attachment; filename="wall-of-praise-shield.svg"'
        return response

    if os.path.exists(custom_png):
        with open(custom_png, 'rb') as shield_file:
            response = make_response(shield_file.read())
        response.headers['Content-Type'] = 'image/png'
        response.headers['Content-Disposition'] = 'attachment; filename="wall-of-praise-shield.png"'
        return response

    with get_db() as conn:
        contributors = conn.execute('''
            SELECT p.name
            FROM players p
            WHERE COALESCE(p.one_off_ball_contributor, 0) = 1
            ORDER BY p.name
        ''').fetchall()

    names = [row['name'] for row in contributors]
    display_names = names[:28]

    start_y = 232
    line_height = 34
    base_height = 340
    dynamic_height = max(base_height, start_y + (max(len(display_names), 1) * line_height) + 58)

    if display_names:
        name_lines = '\n'.join(
            f'<text x="400" y="{start_y + (idx * line_height)}" text-anchor="middle" font-size="21" fill="#f8f9fa" font-family="Trebuchet MS, Segoe UI, sans-serif">{html.escape(name)}</text>'
            for idx, name in enumerate(display_names)
        )
    else:
        name_lines = (
            '<text x="400" y="232" text-anchor="middle" font-size="21" '
            'fill="#f8f9fa" font-family="Trebuchet MS, Segoe UI, sans-serif">'
            'No contributors selected yet</text>'
        )

    truncated_note = ''
    if len(names) > len(display_names):
        truncated_note = (
            f'<text x="400" y="{dynamic_height - 26}" text-anchor="middle" font-size="14" '
            'fill="#d9e0ea" font-family="Trebuchet MS, Segoe UI, sans-serif">'
            f'+{len(names) - len(display_names)} more supporter(s)</text>'
        )

    generated_on = datetime.now().strftime('%d %b %Y')

    svg = f'''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" width="800" height="{dynamic_height}" viewBox="0 0 800 {dynamic_height}">
  <defs>
    <linearGradient id="bg" x1="0" y1="0" x2="1" y2="1">
      <stop offset="0%" stop-color="#0d1b2a"/>
      <stop offset="60%" stop-color="#1b263b"/>
      <stop offset="100%" stop-color="#415a77"/>
    </linearGradient>
    <linearGradient id="gold" x1="0" y1="0" x2="1" y2="0">
      <stop offset="0%" stop-color="#c89f2f"/>
      <stop offset="50%" stop-color="#f4d35e"/>
      <stop offset="100%" stop-color="#c89f2f"/>
    </linearGradient>
  </defs>

  <rect width="800" height="{dynamic_height}" fill="url(#bg)"/>
  <rect x="28" y="28" width="744" height="{dynamic_height - 56}" rx="22" fill="rgba(255,255,255,0.06)" stroke="url(#gold)" stroke-width="3"/>

  <text x="400" y="88" text-anchor="middle" font-size="42" font-weight="bold" fill="url(#gold)" font-family="Trebuchet MS, Segoe UI, sans-serif">WALL OF PRAISE</text>
  <text x="400" y="122" text-anchor="middle" font-size="20" fill="#f5f3ee" font-family="Trebuchet MS, Segoe UI, sans-serif">One-off supporters for the new ball</text>
  <text x="400" y="158" text-anchor="middle" font-size="14" fill="#d9e0ea" font-family="Trebuchet MS, Segoe UI, sans-serif">Generated {generated_on}</text>

  {name_lines}
  {truncated_note}
</svg>
'''

    response = make_response(svg)
    response.headers['Content-Type'] = 'image/svg+xml; charset=utf-8'
    response.headers['Content-Disposition'] = 'attachment; filename="wall-of-praise-shield.svg"'
    return response


@app.route('/wall-of-praise/shield.png')
def wall_of_praise_shield_png():
    preview_mode = request.args.get('preview') == '1'

    custom_png = os.path.join(_wall_asset_dir(), 'custom_shield.png')
    if os.path.exists(custom_png):
        with open(custom_png, 'rb') as shield_file:
            response = make_response(shield_file.read())
        response.headers['Content-Type'] = 'image/png'
        if not preview_mode:
            response.headers['Content-Disposition'] = 'attachment; filename="wall-of-praise-shield.png"'
        return response

    with get_db() as conn:
        contributors = conn.execute('''
            SELECT p.name
            FROM players p
            WHERE COALESCE(p.one_off_ball_contributor, 0) = 1
            ORDER BY p.name
        ''').fetchall()

    names = [row['name'] for row in contributors]
    display_names = names[:28]

    width = 1000
    start_y = 290
    line_height = 42
    base_height = 460
    height = max(base_height, start_y + (max(len(display_names), 1) * line_height) + 70)

    image = Image.new('RGB', (width, height), '#0d1b2a')
    draw = ImageDraw.Draw(image)

    # Vertical gradient background.
    top = (13, 27, 42)
    bottom = (65, 90, 119)
    for y in range(height):
        t = y / max(height - 1, 1)
        r = int(top[0] + (bottom[0] - top[0]) * t)
        g = int(top[1] + (bottom[1] - top[1]) * t)
        b = int(top[2] + (bottom[2] - top[2]) * t)
        draw.line([(0, y), (width, y)], fill=(r, g, b))

    panel_margin = 34
    panel_radius = 24
    panel_fill = (255, 255, 255, 18)
    gold = (244, 211, 94)
    draw.rounded_rectangle(
        [
            panel_margin,
            panel_margin,
            width - panel_margin,
            height - panel_margin
        ],
        radius=panel_radius,
        fill=panel_fill,
        outline=gold,
        width=4
    )

    def get_font(size):
        for candidate in ('arial.ttf', 'segoeui.ttf', 'tahoma.ttf'):
            try:
                return ImageFont.truetype(candidate, size)
            except OSError:
                continue
        return ImageFont.load_default()

    title_font = get_font(54)
    subtitle_font = get_font(28)
    meta_font = get_font(18)
    name_font = get_font(29)
    note_font = get_font(18)

    def draw_centered(text, y, font, fill):
        bbox = draw.textbbox((0, 0), text, font=font)
        text_w = bbox[2] - bbox[0]
        x = (width - text_w) // 2
        draw.text((x, y), text, font=font, fill=fill)

    draw_centered('WALL OF PRAISE', 94, title_font, gold)
    draw_centered('One-off supporters for the new ball', 158, subtitle_font, (245, 243, 238))
    draw_centered(f"Generated {datetime.now().strftime('%d %b %Y')}", 202, meta_font, (217, 224, 234))

    if display_names:
        for idx, name in enumerate(display_names):
            draw_centered(name, start_y + (idx * line_height), name_font, (248, 249, 250))
    else:
        draw_centered('No contributors selected yet', start_y, name_font, (248, 249, 250))

    if len(names) > len(display_names):
        draw_centered(
            f"+{len(names) - len(display_names)} more supporter(s)",
            height - 52,
            note_font,
            (217, 224, 234)
        )

    png_bytes = BytesIO()
    image.save(png_bytes, format='PNG')
    png_bytes.seek(0)

    response = make_response(png_bytes.getvalue())
    response.headers['Content-Type'] = 'image/png'
    if not preview_mode:
        response.headers['Content-Disposition'] = 'attachment; filename="wall-of-praise-shield.png"'
    return response

@app.route('/players/add', methods=['GET', 'POST'])
@login_required
def add_player():
    if request.method == 'POST':
        name = request.form['name']
        alias = request.form.get('alias', '').strip() or None
        paypal_name = request.form.get('paypal_name', '').strip() or None
        phone = request.form.get('phone', '')
        email = request.form.get('email', '')
        skill_rating = request.form.get('skill_rating', 5, type=int)
        payment_exempt = 1 if request.form.get('payment_exempt') == 'on' else 0
        
        # Validate skill rating is between 1-5
        if skill_rating < 1 or skill_rating > 5:
            return render_template('add_player.html', error='Skill rating must be between 1 and 5')
        
        try:
            with get_db() as conn:
                conn.execute('INSERT INTO players (name, alias, paypal_name, phone, email, skill_rating, payment_exempt) VALUES (?, ?, ?, ?, ?, ?, ?)',
                           (name, alias, paypal_name, phone, email, skill_rating, payment_exempt))
                conn.commit()
            return redirect(url_for('admin_players'))
        except sqlite3.IntegrityError:
            return render_template('add_player.html', error='Player already exists')
    
    return render_template('add_player.html')

@app.route('/players/<int:player_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_player(player_id):
    with get_db() as conn:
        if request.method == 'POST':
            name = request.form['name']
            alias = request.form.get('alias', '').strip() or None
            paypal_name = request.form.get('paypal_name', '').strip() or None
            phone = request.form.get('phone', '')
            email = request.form.get('email', '')
            skill_rating = request.form.get('skill_rating', 5, type=int)
            payment_exempt = 1 if request.form.get('payment_exempt') == 'on' else 0
            
            # Validate skill rating is between 1-5
            if skill_rating < 1 or skill_rating > 5:
                player = conn.execute('SELECT * FROM players WHERE id = ?', (player_id,)).fetchone()
                return render_template(
                    'edit_player.html',
                    player=player,
                    face_url=get_player_face_url(player_id),
                    error='Skill rating must be between 1 and 5'
                )
            
            conn.execute('UPDATE players SET name = ?, alias = ?, paypal_name = ?, phone = ?, email = ?, skill_rating = ?, payment_exempt = ? WHERE id = ?',
                       (name, alias, paypal_name, phone, email, skill_rating, payment_exempt, player_id))
            conn.commit()
            return redirect(url_for('admin_players'))
        
        player = conn.execute('SELECT * FROM players WHERE id = ?', (player_id,)).fetchone()
        if not player:
            return "Player not found", 404
        
        return render_template('edit_player.html', player=player, face_url=get_player_face_url(player_id))
    return render_template('add_player.html')

def _get_outstanding_payments_data(sort):
    with get_db() as conn:
        payment_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'weekly_payment_amount'"
        ).fetchone()
        try:
            weekly_payment_amount = float(payment_setting['value']) if payment_setting and payment_setting['value'] is not None else 0.0
        except (TypeError, ValueError):
            weekly_payment_amount = 0.0

        rows = conn.execute('''
            SELECT
                p.id as player_id,
                p.name,
                p.alias,
                g.id as game_id,
                g.date,
                g.location
            FROM attendance a
            JOIN players p ON p.id = a.player_id
            JOIN games g ON g.id = a.game_id
            WHERE a.status = 'playing'
              AND COALESCE(a.paid, 0) = 0
              AND COALESCE(p.payment_exempt, 0) = 0
              AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
              AND g.date <= date('now')
            ORDER BY p.name, g.date DESC
        ''').fetchall()

    players_by_id = {}
    for row in rows:
        entry = players_by_id.setdefault(row['player_id'], {
            'id': row['player_id'],
            'name': row['name'],
            'alias': row['alias'],
            'dates': []
        })
        entry['dates'].append({'game_id': row['game_id'], 'date': row['date'], 'location': row['location']})

    outstanding = list(players_by_id.values())
    for player in outstanding:
        player['unpaid_count'] = len(player['dates'])
        player['owed_amount'] = round(player['unpaid_count'] * weekly_payment_amount, 2)

    if sort == 'owed':
        outstanding.sort(key=lambda p: p['unpaid_count'], reverse=True)
    else:
        outstanding.sort(key=lambda p: p['name'].lower())

    return outstanding, weekly_payment_amount

@app.route('/payments/outstanding')
@login_required
def outstanding_payments():
    sort = request.args.get('sort', 'name')
    outstanding, weekly_payment_amount = _get_outstanding_payments_data(sort)

    with get_db() as conn:
        for player in outstanding:
            player_token = _get_or_create_player_share_token(conn, player['id'])
            player['share_url'] = request.host_url.rstrip('/') + url_for('shared_player_payments', token=player_token)

    return render_template(
        'outstanding_payments.html',
        outstanding=outstanding,
        weekly_payment_amount=weekly_payment_amount,
        sort=sort,
        public=False
    )

@app.route('/payments/export.csv')
@login_required
def export_payments_csv():
    with get_db() as conn:
        rows = conn.execute('''
            SELECT
                p.name,
                p.alias,
                g.date,
                g.location,
                COALESCE(a.paid, 0) as paid
            FROM attendance a
            JOIN players p ON p.id = a.player_id
            JOIN games g ON g.id = a.game_id
            WHERE a.status = 'playing'
              AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
            ORDER BY p.name, g.date
        ''').fetchall()

    output = StringIO()
    writer = csv.writer(output)
    writer.writerow(['Player', 'Alias', 'Date', 'Location', 'Paid'])
    for row in rows:
        writer.writerow([
            row['name'],
            row['alias'] or '',
            row['date'],
            row['location'] or '',
            'Yes' if row['paid'] else 'No'
        ])

    response = make_response(output.getvalue())
    response.headers['Content-Type'] = 'text/csv'
    response.headers['Content-Disposition'] = 'attachment; filename=player_payment_dates.csv'
    return response

def _get_or_create_player_share_token(conn, player_id):
    row = conn.execute(
        'SELECT token FROM player_share_tokens WHERE player_id = ?', (player_id,)
    ).fetchone()
    if row:
        return row['token']
    token = secrets.token_urlsafe(24)
    conn.execute(
        'INSERT INTO player_share_tokens (player_id, token) VALUES (?, ?)',
        (player_id, token)
    )
    conn.commit()
    return token

def _get_player_payments_data(conn, player_id):
    payment_setting = conn.execute(
        "SELECT value FROM settings WHERE key = 'weekly_payment_amount'"
    ).fetchone()
    try:
        weekly_payment_amount = float(payment_setting['value']) if payment_setting and payment_setting['value'] is not None else 0.0
    except (TypeError, ValueError):
        weekly_payment_amount = 0.0

    weeks = conn.execute('''
        SELECT
            a.id as attendance_id,
            a.game_id,
            COALESCE(a.paid, 0) as paid,
            g.date,
            g.location
        FROM attendance a
        JOIN games g ON a.game_id = g.id
        WHERE a.player_id = ?
          AND a.status = 'playing'
          AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
        ORDER BY g.date DESC
    ''', (player_id,)).fetchall()

    total_weeks = len(weeks)
    paid_weeks = sum(1 for week in weeks if week['paid'])
    total_paid_amount = round(paid_weeks * weekly_payment_amount, 2)

    return weeks, total_weeks, paid_weeks, weekly_payment_amount, total_paid_amount

@app.route('/players/<int:player_id>/payments', methods=['GET', 'POST'])
@login_required
def player_payments(player_id):
    with get_db() as conn:
        player = conn.execute('SELECT * FROM players WHERE id = ?', (player_id,)).fetchone()
        if not player:
            return "Player not found", 404

        if request.method == 'POST':
            attendance_id = request.form.get('attendance_id', type=int)
            paid = 1 if request.form.get('paid') == '1' else 0

            if attendance_id:
                update = conn.execute('''
                    UPDATE attendance
                    SET paid = ?
                    WHERE id = ? AND player_id = ? AND status = 'playing'
                ''', (paid, attendance_id, player_id))
                if update.rowcount != 1:
                    conn.rollback()
                    if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                        return jsonify(ok=False, error='Attendance record was not found.'), 404
                    return redirect(url_for('player_payments', player_id=player_id))
                conn.commit()

            if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                weeks, total_weeks, paid_weeks, weekly_payment_amount, total_paid_amount = _get_player_payments_data(conn, player_id)
                total_owed_amount = (
                    0.0 if player['payment_exempt'] else round((total_weeks - paid_weeks) * weekly_payment_amount, 2)
                )
                return jsonify(
                    ok=True,
                    total_weeks=total_weeks,
                    paid_weeks=paid_weeks,
                    total_paid_amount=total_paid_amount,
                    total_owed_amount=total_owed_amount,
                )

            return redirect(url_for('player_payments', player_id=player_id))

        weeks, total_weeks, paid_weeks, weekly_payment_amount, total_paid_amount = _get_player_payments_data(conn, player_id)
        total_owed_amount = (
            0.0 if player['payment_exempt'] else round((total_weeks - paid_weeks) * weekly_payment_amount, 2)
        )
        share_token = _get_or_create_player_share_token(conn, player_id)

    share_url = request.host_url.rstrip('/') + url_for('shared_player_payments', token=share_token)

    return render_template(
        'player_payments.html',
        player=player,
        weeks=weeks,
        total_weeks=total_weeks,
        paid_weeks=paid_weeks,
        weekly_payment_amount=weekly_payment_amount,
        total_paid_amount=total_paid_amount,
        total_owed_amount=total_owed_amount,
        share_url=share_url,
        public=False
    )

@app.route('/players/<int:player_id>/payments/share/regenerate', methods=['POST'])
@login_required
def regenerate_player_payments_share_link(player_id):
    new_token = secrets.token_urlsafe(24)
    with get_db() as conn:
        conn.execute(
            'INSERT INTO player_share_tokens (player_id, token) VALUES (?, ?) '
            'ON CONFLICT(player_id) DO UPDATE SET token = excluded.token',
            (player_id, new_token)
        )
        conn.commit()
    return redirect(url_for('player_payments', player_id=player_id))

@app.route('/payments/player/shared/<token>')
def shared_player_payments(token):
    with get_db() as conn:
        token_row = conn.execute(
            'SELECT player_id FROM player_share_tokens WHERE token = ?', (token,)
        ).fetchone()
        if not token_row:
            return "Not found", 404

        player = conn.execute('SELECT * FROM players WHERE id = ?', (token_row['player_id'],)).fetchone()
        if not player:
            return "Not found", 404

        weeks, total_weeks, paid_weeks, weekly_payment_amount, total_paid_amount = _get_player_payments_data(conn, player['id'])
        total_owed_amount = (
            0.0 if player['payment_exempt'] else round((total_weeks - paid_weeks) * weekly_payment_amount, 2)
        )

    return render_template(
        'player_payments.html',
        player=player,
        weeks=weeks,
        total_weeks=total_weeks,
        paid_weeks=paid_weeks,
        weekly_payment_amount=weekly_payment_amount,
        total_paid_amount=total_paid_amount,
        total_owed_amount=total_owed_amount,
        share_url=None,
        public=True
    )

PAYPAL_RECONCILE_WINDOW_DAYS = 14


def _parse_paypal_date(value):
    """PayPal exports dates as DD/MM/YYYY (UK) or MM/DD/YYYY (US) depending on account locale."""
    value = (value or '').strip()
    if not value:
        return None
    for fmt in ('%d/%m/%Y', '%m/%d/%Y', '%Y-%m-%d', '%d-%m-%Y'):
        try:
            return datetime.strptime(value, fmt)
        except ValueError:
            continue
    return None


def _parse_paypal_amount(value):
    value = (value or '').strip().replace(',', '')
    if not value:
        return None
    negative = value.startswith('(') and value.endswith(')')
    if negative:
        value = value[1:-1]
    value = value.replace('£', '').replace('$', '').replace('€', '').strip()
    try:
        amount = float(value)
    except ValueError:
        return None
    return -amount if negative else amount


def _normalize_name_for_match(name):
    """Lowercase, strip punctuation/extra whitespace for fuzzy comparisons."""
    if not name:
        return ''
    cleaned = re.sub(r'[^a-z0-9\s]', '', name.lower())
    return re.sub(r'\s+', ' ', cleaned).strip()


def _guess_player_match(conn, raw_name):
    """Try to auto-match a PayPal payer name to a stored player.

    Order of precedence:
      1. A previously remembered paypal_name_aliases mapping.
      2. Exact (case-insensitive) match against player name, alias, or PayPal name.
      3. Normalized (punctuation/whitespace-insensitive) exact match.
      4. Unambiguous token-overlap match (e.g. "Dave B" vs "Dave Bird").
    Returns player_id or None.
    """
    remembered = conn.execute(
        'SELECT player_id FROM paypal_name_aliases WHERE paypal_name = ? COLLATE NOCASE',
        (raw_name,)
    ).fetchone()
    if remembered and remembered['player_id']:
        return remembered['player_id']

    players = conn.execute('SELECT id, name, alias, paypal_name FROM players').fetchall()

    for p in players:
        if p['name'] and p['name'].strip().lower() == raw_name.strip().lower():
            return p['id']
        if p['alias'] and p['alias'].strip().lower() == raw_name.strip().lower():
            return p['id']
        if p['paypal_name'] and p['paypal_name'].strip().lower() == raw_name.strip().lower():
            return p['id']

    norm_raw = _normalize_name_for_match(raw_name)
    if not norm_raw:
        return None

    for p in players:
        if _normalize_name_for_match(p['name']) == norm_raw:
            return p['id']
        if p['alias'] and _normalize_name_for_match(p['alias']) == norm_raw:
            return p['id']
        if p['paypal_name'] and _normalize_name_for_match(p['paypal_name']) == norm_raw:
            return p['id']

    raw_tokens = set(norm_raw.split())
    candidates = []
    for p in players:
        for candidate_name in [p['name'], p['alias'], p['paypal_name']]:
            if not candidate_name:
                continue
            candidate_tokens = set(_normalize_name_for_match(candidate_name).split())
            if not candidate_tokens:
                continue
            if raw_tokens.issubset(candidate_tokens) or candidate_tokens.issubset(raw_tokens):
                candidates.append(p['id'])
                break
    unique_candidates = set(candidates)
    if len(unique_candidates) == 1:
        return unique_candidates.pop()

    return None


def _import_paypal_csv(conn, csv_reader):
    """Import a PayPal export with at least Date and Name columns (Amount/Status/Type optional).

    Each row becomes one paypal_transactions record. Re-importing the same file is safe:
    rows are deduped by date+name+occurrence-that-day so identical re-runs don't duplicate.
    """
    if not csv_reader.fieldnames:
        raise ValueError('CSV appears to be empty')

    field_lookup = {f.strip().lower(): f for f in csv_reader.fieldnames}

    def find_field(*candidates):
        for c in candidates:
            if c in field_lookup:
                return field_lookup[c]
        return None

    name_field = find_field('name', 'from name', 'payer name')
    date_field = find_field('date', 'date/time', 'created date')
    amount_field = find_field('gross', 'amount', 'gross amount', 'net')
    status_field = find_field('status')
    type_field = find_field('type', 'transaction type')

    if not name_field or not date_field:
        raise ValueError('Could not find Date and Name columns in this CSV.')

    payment_setting = conn.execute(
        "SELECT value FROM settings WHERE key = 'weekly_payment_amount'"
    ).fetchone()
    try:
        default_amount = float(payment_setting['value']) if payment_setting and payment_setting['value'] is not None else 0.0
    except (TypeError, ValueError):
        default_amount = 0.0

    seen_today = {}
    imported = 0
    matched = 0
    skipped = 0

    for row in csv_reader:
        raw_name = (row.get(name_field) or '').strip()
        date_raw = (row.get(date_field) or '').strip()
        if not raw_name or not date_raw:
            skipped += 1
            continue

        if status_field:
            status_val = (row.get(status_field) or '').strip().lower()
            if status_val and status_val not in ('completed', 'success', 'succeeded'):
                skipped += 1
                continue

        if type_field:
            type_val = (row.get(type_field) or '').strip().lower()
            if 'refund' in type_val or 'reversal' in type_val or 'chargeback' in type_val:
                skipped += 1
                continue

        txn_date = _parse_paypal_date(date_raw)
        if not txn_date:
            skipped += 1
            continue

        if amount_field:
            amount = _parse_paypal_amount(row.get(amount_field))
            if amount is None or amount <= 0:
                skipped += 1
                continue
        else:
            # No amount column: each row is one payment at the fixed weekly rate.
            amount = default_amount

        date_key = txn_date.strftime('%Y-%m-%d')
        dedupe_key = f"{date_key}|{_normalize_name_for_match(raw_name)}"
        occurrence = seen_today.get(dedupe_key, 0)
        seen_today[dedupe_key] = occurrence + 1
        txn_key = f"{dedupe_key}|{occurrence}"

        player_id = _guess_player_match(conn, raw_name)

        conn.execute('''
            INSERT INTO paypal_transactions (txn_key, txn_date, raw_name, amount, player_id)
            VALUES (?, ?, ?, ?, ?)
            ON CONFLICT(txn_key) DO UPDATE SET
                amount = excluded.amount,
                player_id = COALESCE(paypal_transactions.player_id, excluded.player_id)
        ''', (txn_key, date_key, raw_name, amount, player_id))

        imported += 1
        if player_id:
            matched += 1

    return imported, matched, skipped


def _reconcile_player_weeks(weeks, transactions, window_days=PAYPAL_RECONCILE_WINDOW_DAYS):
    """Match each attendance week to the nearest not-yet-used PayPal payment for that player.

    A PayPal payment is expected on or up to `window_days` after the game date (payers
    are sometimes a day or two late), so we only look forward from the game date.

    weeks: sqlite rows with attendance_id, game_id, paid, date, location (any order)
    transactions: sqlite rows with id, txn_date, amount
    Returns (annotated_weeks, unmatched_transactions).

    Each week gets a 'status' of:
      - 'matched'            paid + a nearby payment was found (all good)
      - 'missing_payment'    paid, but no nearby payment found (double check this one)
      - 'unrecorded_payment' not marked paid, but a nearby payment was found (likely missed tick)
      - 'unpaid'             not marked paid and no payment found (normal outstanding week)
    """
    used_txn_ids = set()
    parsed_txns = sorted(
        [(t, datetime.strptime(t['txn_date'], '%Y-%m-%d')) for t in transactions],
        key=lambda pair: pair[1]
    )

    annotated = []
    for week in sorted(weeks, key=lambda w: w['date']):
        week_dict = dict(week)
        game_dt = datetime.strptime(week_dict['date'], '%Y-%m-%d')
        match = None
        best_delta = None
        for t, t_date in parsed_txns:
            if t['id'] in used_txn_ids:
                continue
            delta = (t_date - game_dt).days
            if -1 <= delta <= window_days:
                if best_delta is None or delta < best_delta:
                    match = t
                    best_delta = delta
        if match:
            used_txn_ids.add(match['id'])

        if week_dict['paid'] and match:
            status = 'matched'
        elif week_dict['paid'] and not match:
            status = 'missing_payment'
        elif not week_dict['paid'] and match:
            status = 'unrecorded_payment'
        else:
            status = 'unpaid'

        week_dict['paypal_match'] = dict(match) if match else None
        week_dict['status'] = status
        annotated.append(week_dict)

    unmatched_transactions = [dict(t) for t in transactions if t['id'] not in used_txn_ids]
    return annotated, unmatched_transactions


@app.route('/payments/paypal/import', methods=['GET', 'POST'])
@login_required
def paypal_import():
    if request.method == 'POST':
        file = request.files.get('file')
        if not file or file.filename == '':
            return render_template('paypal_import.html', error='No file selected')

        try:
            payload = file.stream.read(MAX_IMPORT_BYTES + 1)
            if len(payload) > MAX_IMPORT_BYTES:
                return render_template('paypal_import.html', error='Import file is too large.')
            stream = io.StringIO(payload.decode('utf-8-sig'), newline=None)
            reader = csv.DictReader(stream)
            with get_db() as conn:
                imported, matched, skipped = _import_paypal_csv(conn, reader)
                conn.commit()

            unmatched = imported - matched
            return render_template(
                'paypal_import.html',
                success=f'Imported {imported} payments ({matched} matched to players automatically, '
                        f'{unmatched} need review below). {skipped} rows skipped.'
            )
        except (UnicodeDecodeError, csv.Error, ValueError, sqlite3.Error):
            logger.warning('PayPal import rejected: validation or database error')
            return render_template('paypal_import.html', error='Import failed. Check the file format and try again.')
        except Exception:
            logger.exception('PayPal import failed')
            return render_template('paypal_import.html', error='Import failed. Please try again.')

    return render_template('paypal_import.html')


@app.route('/payments/paypal')
@login_required
def paypal_check_overview():
    with get_db() as conn:
        players = conn.execute('''
            SELECT DISTINCT p.id, p.name, p.alias
            FROM players p
            WHERE EXISTS (SELECT 1 FROM attendance a WHERE a.player_id = p.id AND a.status = 'playing')
               OR EXISTS (SELECT 1 FROM paypal_transactions pt WHERE pt.player_id = p.id)
            ORDER BY p.name
        ''').fetchall()

        summary = []
        for player in players:
            weeks = conn.execute('''
                SELECT a.id as attendance_id, a.game_id, COALESCE(a.paid, 0) as paid, g.date, g.location
                FROM attendance a
                JOIN games g ON a.game_id = g.id
                WHERE a.player_id = ? AND a.status = 'playing'
                  AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
            ''', (player['id'],)).fetchall()

            transactions = conn.execute('''
                SELECT id, txn_date, amount FROM paypal_transactions WHERE player_id = ?
            ''', (player['id'],)).fetchall()

            annotated, unmatched_txns = _reconcile_player_weeks(weeks, transactions)
            disparity_count = sum(1 for w in annotated if w['status'] in ('missing_payment', 'unrecorded_payment'))
            disparity_count += len(unmatched_txns)

            summary.append({
                'id': player['id'],
                'name': player['name'],
                'alias': player['alias'],
                'week_count': len(annotated),
                'paid_count': sum(1 for w in annotated if w['paid']),
                'disparity_count': disparity_count,
                'transaction_count': len(transactions),
            })

        summary.sort(key=lambda p: (-p['disparity_count'], p['name'].lower()))

        unmatched_names = conn.execute('''
            SELECT id, txn_date, raw_name, amount
            FROM paypal_transactions
            WHERE player_id IS NULL
            ORDER BY txn_date DESC
        ''').fetchall()

        all_players = conn.execute('SELECT id, name FROM players ORDER BY name').fetchall()

    return render_template(
        'paypal_check.html',
        summary=summary,
        unmatched_names=unmatched_names,
        all_players=all_players
    )


@app.route('/payments/paypal/<int:player_id>')
@login_required
def paypal_check_player(player_id):
    with get_db() as conn:
        player = conn.execute('SELECT * FROM players WHERE id = ?', (player_id,)).fetchone()
        if not player:
            return "Player not found", 404

        weeks = conn.execute('''
            SELECT a.id as attendance_id, a.game_id, COALESCE(a.paid, 0) as paid, g.date, g.location
            FROM attendance a
            JOIN games g ON a.game_id = g.id
            WHERE a.player_id = ? AND a.status = 'playing'
              AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
        ''', (player_id,)).fetchall()

        transactions = conn.execute('''
            SELECT id, txn_date, amount FROM paypal_transactions WHERE player_id = ? ORDER BY txn_date
        ''', (player_id,)).fetchall()

        annotated, unmatched_txns = _reconcile_player_weeks(weeks, transactions)
        annotated.reverse()

    return render_template(
        'paypal_check_player.html',
        player=player,
        weeks=annotated,
        unmatched_txns=unmatched_txns
    )


@app.route('/payments/paypal/assign/<int:txn_id>', methods=['POST'])
@login_required
def assign_paypal_transaction(txn_id):
    player_id = request.form.get('player_id', type=int)
    remember = request.form.get('remember') == 'on'
    with get_db() as conn:
        if not conn.execute('SELECT 1 FROM paypal_transactions WHERE id = ?', (txn_id,)).fetchone():
            return 'Transaction not found', 404
        if player_id and not conn.execute('SELECT 1 FROM players WHERE id = ?', (player_id,)).fetchone():
            return 'Player not found', 404
        if remember and player_id:
            txn = conn.execute('SELECT raw_name FROM paypal_transactions WHERE id = ?', (txn_id,)).fetchone()
            if txn:
                conn.execute('''
                    INSERT INTO paypal_name_aliases (paypal_name, player_id)
                    VALUES (?, ?)
                    ON CONFLICT(paypal_name) DO UPDATE SET player_id = excluded.player_id
                ''', (txn['raw_name'], player_id))
        conn.execute('UPDATE paypal_transactions SET player_id = ? WHERE id = ?', (player_id, txn_id))
        conn.commit()
    return redirect(safe_local_referrer('paypal_check_overview'))


@app.route('/payments/paypal/mark-paid', methods=['POST'])
@login_required
def paypal_mark_paid():
    """Quick action from the consolidation screen: a payment was found but the week wasn't ticked yet."""
    attendance_id = request.form.get('attendance_id', type=int)
    player_id = request.form.get('player_id', type=int)
    with get_db() as conn:
        conn.execute(
            "UPDATE attendance SET paid = 1 WHERE id = ? AND player_id = ? AND status = 'playing'",
            (attendance_id, player_id)
        )
        conn.commit()
    return redirect(url_for('paypal_check_player', player_id=player_id))


@app.route('/payments/paypal/reset', methods=['POST'])
@login_required
def reset_paypal_data():
    with get_db() as conn:
        conn.execute('DELETE FROM paypal_transactions')
        conn.execute('DELETE FROM paypal_name_aliases')
        conn.commit()
    return redirect(url_for('paypal_check_overview'))


@app.route('/players/<int:player_id>/delete', methods=['POST'])
@login_required
def delete_player(player_id):
    with get_db() as conn:
        if not conn.execute('SELECT 1 FROM players WHERE id = ?', (player_id,)).fetchone():
            return 'Player not found', 404
        conn.execute('DELETE FROM attendance WHERE player_id = ?', (player_id,))
        conn.execute('DELETE FROM team_assignments WHERE player_id = ?', (player_id,))
        conn.execute('DELETE FROM player_share_tokens WHERE player_id = ?', (player_id,))
        conn.execute('DELETE FROM paypal_transactions WHERE player_id = ?', (player_id,))
        conn.execute('DELETE FROM players WHERE id = ?', (player_id,))
        conn.commit()
    
    return redirect(url_for('admin_players'))

@app.route('/players/merge', methods=['POST'])
@login_required
def merge_players():
    source_player_id = request.form.get('source_player_id', type=int)
    target_player_id = request.form.get('target_player_id', type=int)
    
    if not source_player_id or not target_player_id:
        return redirect(url_for('admin_players'))
    
    if source_player_id == target_player_id:
        return redirect(url_for('admin_players'))
    
    with get_db() as conn:
        if not conn.execute('SELECT 1 FROM players WHERE id = ?', (source_player_id,)).fetchone():
            return 'Source player not found', 404
        if not conn.execute('SELECT 1 FROM players WHERE id = ?', (target_player_id,)).fetchone():
            return 'Target player not found', 404
        # Update all attendance records from source to target
        # First, delete any duplicate attendance records (same game)
        conn.execute('''
            DELETE FROM attendance 
            WHERE id IN (
                SELECT a1.id 
                FROM attendance a1
                INNER JOIN attendance a2 ON a1.game_id = a2.game_id
                WHERE a1.player_id = ? AND a2.player_id = ?
            )
        ''', (source_player_id, target_player_id))
        
        # Update remaining attendance records
        conn.execute('''
            UPDATE attendance 
            SET player_id = ? 
            WHERE player_id = ?
        ''', (target_player_id, source_player_id))
        
        # Update team assignments if they exist
        conn.execute('''
            UPDATE team_assignments 
            SET player_id = ?
            WHERE player_id = ?
              AND NOT EXISTS (
                  SELECT 1 FROM team_assignments existing
                  WHERE existing.game_id = team_assignments.game_id
                    AND existing.player_id = ?
              )
        ''', (target_player_id, source_player_id, target_player_id))

        conn.execute('DELETE FROM team_assignments WHERE player_id = ?', (source_player_id,))
        conn.execute('UPDATE paypal_transactions SET player_id = ? WHERE player_id = ?', (target_player_id, source_player_id))
        source_token = conn.execute(
            'SELECT token FROM player_share_tokens WHERE player_id = ?', (source_player_id,)
        ).fetchone()
        target_token = conn.execute(
            'SELECT token FROM player_share_tokens WHERE player_id = ?', (target_player_id,)
        ).fetchone()
        if source_token and not target_token:
            conn.execute(
                'UPDATE player_share_tokens SET player_id = ? WHERE player_id = ?',
                (target_player_id, source_player_id),
            )
        else:
            conn.execute('DELETE FROM player_share_tokens WHERE player_id = ?', (source_player_id,))
        
        # Delete the source player
        conn.execute('DELETE FROM players WHERE id = ?', (source_player_id,))
        
        conn.commit()
    
    return redirect(url_for('admin_players'))

@app.route('/games/add', methods=['GET', 'POST'])
@login_required
def add_game():
    if request.method == 'POST':
        date = request.form['date']
        location = request.form.get('location', '')
        notes = request.form.get('notes', '')
        
        with get_db() as conn:
            conn.execute('INSERT INTO games (date, location, notes) VALUES (?, ?, ?)',
                       (date, location, notes))
            conn.commit()
        
        return redirect(url_for('admin_games'))
    
    return render_template('add_game.html')

@app.route('/games/<int:game_id>/edit', methods=['GET', 'POST'])
@login_required
def edit_game(game_id):
    with get_db() as conn:
        if request.method == 'POST':
            date = request.form['date']
            location = request.form['location']
            notes = request.form.get('notes', '')
            team1_score = request.form.get('team1_score', None)
            team2_score = request.form.get('team2_score', None)
            game_status = request.form.get('game_status')
            if game_status == 'not_played':
                is_abandoned = 2
            elif game_status == 'abandoned' or request.form.get('is_abandoned') == 'on':
                is_abandoned = 1
            else:
                is_abandoned = 0
            
            # Convert empty strings to None for database
            team1_score = int(team1_score) if team1_score else None
            team2_score = int(team2_score) if team2_score else None

            # Matches that did not take place do not carry final scores.
            if is_abandoned in (1, 2):
                team1_score = None
                team2_score = None
            
            conn.execute('''
                UPDATE games 
                SET date = ?, location = ?, notes = ?, team1_score = ?, team2_score = ?, is_abandoned = ?
                WHERE id = ?
            ''', (date, location, notes, team1_score, team2_score, is_abandoned, game_id))
            conn.commit()
            
            return redirect(url_for('admin_games'))
        
        # GET request - show form
        game = conn.execute('SELECT * FROM games WHERE id = ?', (game_id,)).fetchone()
        
        if not game:
            return "Game not found", 404
        
        share = conn.execute(
            'SELECT token FROM game_score_share_tokens WHERE game_id = ?', (game_id,)
        ).fetchone()
        share_url = url_for('shared_game_score', token=share['token'], _external=True) if share else None
        return render_template('edit_game.html', game=game, share_url=share_url)


@app.route('/games/<int:game_id>/score-share', methods=['POST'])
@login_required
def create_game_score_share(game_id):
    with get_db() as conn:
        game = conn.execute('SELECT id, is_abandoned FROM games WHERE id = ?', (game_id,)).fetchone()
        if not game:
            return "Game not found", 404
        if game['is_abandoned']:
            status_label = 'not played' if game['is_abandoned'] == 2 else 'abandoned'
            return f"Cannot share the score of a {status_label} game", 409
        token = secrets.token_urlsafe(32)
        conn.execute(
            'INSERT INTO game_score_share_tokens (game_id, token) VALUES (?, ?) '
            'ON CONFLICT(game_id) DO UPDATE SET token = excluded.token',
            (game_id, token)
        )
        conn.commit()
    return redirect(url_for('edit_game', game_id=game_id))


@app.route('/games/score/shared/<token>', methods=['GET', 'POST'])
def shared_game_score(token):
    with get_db() as conn:
        game = conn.execute('''
            SELECT g.id, g.date, g.location, g.team1_score, g.team2_score, g.is_abandoned
            FROM game_score_share_tokens s
            JOIN games g ON g.id = s.game_id
            WHERE s.token = ?
        ''', (token,)).fetchone()
        if not game:
            return "Not found", 404
        if game['is_abandoned']:
            status_label = 'not played' if game['is_abandoned'] == 2 else 'abandoned'
            return f"This game is {status_label}; its score cannot be updated", 409

        error = None
        scores = (game['team1_score'], game['team2_score'])
        if request.method == 'POST':
            raw_scores = (request.form.get('team1_score', ''), request.form.get('team2_score', ''))
            if not all(re.fullmatch(r'\d{1,3}', value) for value in raw_scores):
                error = 'Enter both scores as whole numbers from 0 to 999.'
                scores = raw_scores
            else:
                scores = tuple(int(value) for value in raw_scores)
                conn.execute(
                    'UPDATE games SET team1_score = ?, team2_score = ? WHERE id = ?',
                    (*scores, game['id'])
                )
                conn.commit()
                response = redirect(url_for('shared_game_score', token=token, saved=1))
                response.headers['Cache-Control'] = 'no-store'
                response.headers['Referrer-Policy'] = 'no-referrer'
                return response

    response = make_response(render_template(
        'shared_game_score.html', game=game, scores=scores, error=error,
        saved=request.args.get('saved') == '1'
    ), 400 if error else 200)
    response.headers['Cache-Control'] = 'no-store'
    response.headers['Referrer-Policy'] = 'no-referrer'
    return response

@app.route('/games/<int:game_id>/abandoned', methods=['POST'])
@login_required
def toggle_game_abandoned(game_id):
    requested_status = request.form.get('status')
    if requested_status == 'not_played':
        game_status = 2
    elif requested_status == 'abandoned' or request.form.get('abandoned') == '1':
        game_status = 1
    else:
        game_status = 0

    with get_db() as conn:
        if game_status:
            conn.execute('''
                UPDATE games
                SET is_abandoned = ?,
                    team1_score = NULL,
                    team2_score = NULL
                WHERE id = ?
            ''', (game_status, game_id))
        else:
            conn.execute('UPDATE games SET is_abandoned = 0 WHERE id = ?', (game_id,))
        conn.commit()

    return redirect(url_for('admin_games'))

@app.route('/games/<int:game_id>/delete', methods=['POST'])
@login_required
def delete_game(game_id):
    with get_db() as conn:
        # Delete attendance records first (foreign key constraint)
        conn.execute('DELETE FROM attendance WHERE game_id = ?', (game_id,))
        conn.execute('DELETE FROM game_score_share_tokens WHERE game_id = ?', (game_id,))
        # Delete the game
        conn.execute('DELETE FROM games WHERE id = ?', (game_id,))
        conn.commit()
    
    return redirect(url_for('admin_games'))

@app.route('/games/<int:game_id>')
@login_required
def game_detail(game_id):
    with get_db() as conn:
        game = conn.execute('SELECT * FROM games WHERE id = ?', (game_id,)).fetchone()
        
        if not game:
            return "Game not found", 404
        
        attendance = conn.execute('''
            SELECT p.*, a.status, COALESCE(a.paid, 0) as paid
            FROM attendance a
            JOIN players p ON a.player_id = p.id
            WHERE a.game_id = ?
            ORDER BY a.status, p.name
        ''', (game_id,)).fetchall()
        
        all_players = [dict(r) for r in conn.execute('SELECT * FROM players ORDER BY name').fetchall()]

        payment_amount_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'weekly_payment_amount'"
        ).fetchone()
        try:
            weekly_payment_amount = float(payment_amount_setting['value']) if payment_amount_setting and payment_amount_setting['value'] is not None else 0.0
        except (TypeError, ValueError):
            weekly_payment_amount = 0.0
    
    playing = [a for a in attendance if a['status'] == 'playing']
    not_playing = [a for a in attendance if a['status'] == 'not_playing']
    maybe = [a for a in attendance if a['status'] == 'maybe']
    
    return render_template('game_detail.html', 
                         game=game, 
                         playing=playing,
                         not_playing=not_playing,
                         maybe=maybe,
                         all_players=all_players,
                         weekly_payment_amount=weekly_payment_amount)

@app.route('/games/<int:game_id>/teams', methods=['GET'])
def view_teams(game_id):
    with get_db() as conn:
        game = conn.execute('SELECT * FROM games WHERE id = ?', (game_id,)).fetchone()
        if not game:
            return 'Game not found', 404
        existing_teams = conn.execute('''
            SELECT p.*, ta.team_number
            FROM team_assignments ta
            JOIN players p ON ta.player_id = p.id
            WHERE ta.game_id = ?
            ORDER BY ta.team_number, p.name
        ''', (game_id,)).fetchall()

    team1 = [dict(player) for player in existing_teams if player['team_number'] == 1]
    team2 = [dict(player) for player in existing_teams if player['team_number'] == 2]
    return render_template(
        'teams.html',
        game=game,
        team1=team1,
        team2=team2,
        teams_generated=bool(existing_teams),
        is_admin=session.get('logged_in'),
    )


@app.route('/games/<int:game_id>/teams', methods=['POST'])
@login_required
def generate_teams(game_id):
    import random

    with get_db() as conn:
        game = conn.execute('SELECT * FROM games WHERE id = ?', (game_id,)).fetchone()

        if not game:
            return "Game not found", 404

        # Check if team_assignments table exists, if not create it
        try:
            conn.execute('SELECT 1 FROM team_assignments LIMIT 1')
        except:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS team_assignments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_id INTEGER NOT NULL,
                    player_id INTEGER NOT NULL,
                    team_number INTEGER NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (game_id) REFERENCES games(id),
                    FOREIGN KEY (player_id) REFERENCES players(id),
                    UNIQUE(game_id, player_id)
                )
            ''')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_team_assignments_game ON team_assignments(game_id)')
            conn.commit()

        # Check if teams have already been generated for this game
        existing_teams = conn.execute('''
            SELECT p.*, ta.team_number
            FROM team_assignments ta
            JOIN players p ON ta.player_id = p.id
            WHERE ta.game_id = ?
            ORDER BY ta.team_number, p.name
        ''', (game_id,)).fetchall()

        if existing_teams:
            team1 = [dict(p) for p in existing_teams if p['team_number'] == 1]
            team2 = [dict(p) for p in existing_teams if p['team_number'] == 2]

            return render_template('teams.html',
                                 game=game,
                                 team1=team1,
                                 team2=team2,
                                 teams_generated=True,
                                 is_admin=session.get('logged_in'))

        # The POST route is the only path that generates and persists teams.
        playing = conn.execute('''
            SELECT p.*, a.status
            FROM attendance a
            JOIN players p ON a.player_id = p.id
            WHERE a.game_id = ? AND a.status = 'playing'
            ORDER BY p.name
        ''', (game_id,)).fetchall()

        if len(playing) < 2:
            return render_template('teams.html', game=game, error='Need at least 2 players to create teams', is_admin=True, teams_generated=False)

        players_list = [dict(player) for player in playing]
        players_list.sort(
            key=lambda x: get_current_player_rating(x) or 0,
            reverse=True,
        )

        from itertools import groupby
        shuffled_list = []
        for _, group in groupby(
            players_list,
            key=lambda x: get_current_player_rating(x) or 0,
        ):
            group_list = list(group)
            random.shuffle(group_list)
            shuffled_list.extend(group_list)

        team1 = []
        team2 = []

        for i, player in enumerate(shuffled_list):
            if i % 4 == 0 or i % 4 == 3:
                team1.append(player)
            else:
                team2.append(player)

        for player in team1:
            conn.execute('''
                INSERT INTO team_assignments (game_id, player_id, team_number)
                VALUES (?, ?, 1)
                ON CONFLICT(game_id, player_id) DO UPDATE SET team_number = 1
            ''', (game_id, player['id']))

        for player in team2:
            conn.execute('''
                INSERT INTO team_assignments (game_id, player_id, team_number)
                VALUES (?, ?, 2)
                ON CONFLICT(game_id, player_id) DO UPDATE SET team_number = 2
            ''', (game_id, player['id']))

        conn.commit()

        return render_template('teams.html',
                             game=game,
                             team1=team1,
                             team2=team2,
                             teams_generated=True,
                             is_admin=session.get('logged_in'))


@app.route('/games/<int:game_id>/teams/regenerate', methods=['POST'])
@login_required
def regenerate_teams(game_id):
    with get_db() as conn:
        conn.execute('DELETE FROM team_assignments WHERE game_id = ?', (game_id,))
        conn.commit()

    return redirect(url_for('view_teams', game_id=game_id))


@app.route('/games/<int:game_id>/teams/manual', methods=['GET', 'POST'])
@login_required
def manual_teams(game_id):
    with get_db() as conn:
        game = conn.execute('SELECT * FROM games WHERE id = ?', (game_id,)).fetchone()

        if not game:
            return "Game not found", 404

        try:
            conn.execute('SELECT 1 FROM team_assignments LIMIT 1')
        except:
            conn.execute('''
                CREATE TABLE IF NOT EXISTS team_assignments (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    game_id INTEGER NOT NULL,
                    player_id INTEGER NOT NULL,
                    team_number INTEGER NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    FOREIGN KEY (game_id) REFERENCES games(id),
                    FOREIGN KEY (player_id) REFERENCES players(id),
                    UNIQUE(game_id, player_id)
                )
            ''')
            conn.execute('CREATE INDEX IF NOT EXISTS idx_team_assignments_game ON team_assignments(game_id)')
            conn.commit()

        if request.method == 'POST':
            team1_ids = request.form.getlist('team1_players')
            team2_ids = request.form.getlist('team2_players')

            conn.execute('DELETE FROM team_assignments WHERE game_id = ?', (game_id,))

            for player_id in team1_ids:
                conn.execute('''
                    INSERT INTO team_assignments (game_id, player_id, team_number)
                    VALUES (?, ?, 1)
                ''', (game_id, player_id))

            for player_id in team2_ids:
                conn.execute('''
                    INSERT INTO team_assignments (game_id, player_id, team_number)
                    VALUES (?, ?, 2)
                ''', (game_id, player_id))

            conn.commit()

            return redirect(url_for('view_teams', game_id=game_id))

        playing = conn.execute('''
            SELECT p.*
            FROM attendance a
            JOIN players p ON a.player_id = p.id
            WHERE a.game_id = ? AND a.status = 'playing'
            ORDER BY p.name
        ''', (game_id,)).fetchall()

        existing_teams = conn.execute('''
            SELECT p.*, ta.team_number
            FROM team_assignments ta
            JOIN players p ON ta.player_id = p.id
            WHERE ta.game_id = ?
            ORDER BY ta.team_number, p.name
        ''', (game_id,)).fetchall()

        if existing_teams:
            team1 = [dict(p) for p in existing_teams if p['team_number'] == 1]
            team2 = [dict(p) for p in existing_teams if p['team_number'] == 2]
            assigned_ids = {p['id'] for p in existing_teams}
            unassigned = [dict(p) for p in playing if p['id'] not in assigned_ids]
        else:
            team1 = []
            team2 = []
            unassigned = [dict(p) for p in playing]

        return render_template('teams_manual.html',
                             game=game,
                             team1=team1,
                             team2=team2,
                             unassigned=unassigned)


@app.route('/games/<int:game_id>/teams/watch')
def teams_watch_view(game_id):
    with get_db() as conn:
        game = conn.execute('SELECT * FROM games WHERE id = ?', (game_id,)).fetchone()

        if not game:
            return "Game not found", 404

        try:
            existing_teams = conn.execute('''
                SELECT p.*, ta.team_number
                FROM team_assignments ta
                JOIN players p ON ta.player_id = p.id
                WHERE ta.game_id = ?
                ORDER BY ta.team_number, p.name
            ''', (game_id,)).fetchall()

            if not existing_teams:
                return "No teams generated yet", 404

            team1 = [dict(p) for p in existing_teams if p['team_number'] == 1]
            team2 = [dict(p) for p in existing_teams if p['team_number'] == 2]

            return render_template('teams_watch.html',
                                 game=game,
                                 team1=team1,
                                 team2=team2)
        except:
            return "No teams generated yet", 404


@app.route('/games/<int:game_id>/attendance', methods=['POST'])
@login_required
def update_attendance(game_id):
    player_id = request.form.get('player_id', type=int)
    status = request.form.get('status', '').strip()
    paid = 1 if request.form.get('paid') == 'on' else 0

    if not player_id or status not in {'playing', 'maybe', 'not_playing'}:
        return 'Invalid attendance update.', 400
    
    with get_db() as conn:
        if not conn.execute('SELECT 1 FROM games WHERE id = ?', (game_id,)).fetchone():
            return 'Game not found', 404
        if not conn.execute('SELECT 1 FROM players WHERE id = ?', (player_id,)).fetchone():
            return 'Player not found', 404
        conn.execute('''
            INSERT INTO attendance (game_id, player_id, status, paid)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(game_id, player_id) 
            DO UPDATE SET status = excluded.status, paid = excluded.paid
        ''', (game_id, player_id, status, paid))
        conn.commit()
    
    return redirect(url_for('game_detail', game_id=game_id))

@app.route('/games/<int:game_id>/payment', methods=['POST'])
@login_required
def update_payment(game_id):
    is_ajax = request.headers.get('X-Requested-With') == 'XMLHttpRequest'
    player_id = request.form.get('player_id', type=int)
    paid = 1 if request.form.get('paid') == '1' else 0

    if not player_id:
        if is_ajax:
            return jsonify({'ok': False, 'error': 'Missing player_id'}), 400
        return redirect(url_for('game_detail', game_id=game_id))

    with get_db() as conn:
        conn.execute('''
            UPDATE attendance
            SET paid = ?
            WHERE game_id = ? AND player_id = ?
        ''', (paid, game_id, player_id))

        totals = conn.execute('''
            SELECT
                COUNT(*) as total_playing,
                SUM(CASE WHEN COALESCE(paid, 0) = 1 THEN 1 ELSE 0 END) as paid_count
            FROM attendance a
            JOIN players p ON p.id = a.player_id
            WHERE a.game_id = ?
              AND a.status = 'playing'
              AND COALESCE(p.payment_exempt, 0) = 0
        ''', (game_id,)).fetchone()

        payment_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'weekly_payment_amount'"
        ).fetchone()
        try:
            weekly_payment_amount = float(payment_setting['value']) if payment_setting and payment_setting['value'] is not None else 0.0
        except (TypeError, ValueError):
            weekly_payment_amount = 0.0

        conn.commit()

    if is_ajax:
        total_playing = totals['total_playing'] if totals and totals['total_playing'] is not None else 0
        paid_count = totals['paid_count'] if totals and totals['paid_count'] is not None else 0
        return jsonify({
            'ok': True,
            'paid': paid,
            'total_playing': total_playing,
            'paid_count': paid_count,
            'unpaid_count': max(total_playing - paid_count, 0),
            'total_paid_amount': round(paid_count * weekly_payment_amount, 2)
        })

    return redirect(url_for('game_detail', game_id=game_id))

@app.route('/games/<int:game_id>/bulk-remove', methods=['POST'])
@login_required
def bulk_remove_attendance(game_id):
    player_ids = request.form.getlist('player_ids')
    
    if not player_ids:
        return redirect(url_for('game_detail', game_id=game_id))
    
    with get_db() as conn:
        # Delete attendance records for selected players
        placeholders = ','.join('?' * len(player_ids))
        conn.execute(f'DELETE FROM attendance WHERE game_id = ? AND player_id IN ({placeholders})',
                    [game_id] + player_ids)
        conn.commit()
    
    return redirect(url_for('game_detail', game_id=game_id))

@app.route('/games/<int:game_id>/bulk-attendance', methods=['POST'])
@login_required
def bulk_attendance(game_id):
    players_text = request.form.get('players_text', '')
    
    if not players_text.strip():
        return redirect(url_for('game_detail', game_id=game_id))
    
    # Split by newlines and clean up
    playing_names = [name.strip().replace('-', '').strip() for name in players_text.split('\n') if name.strip()]
    
    with get_db() as conn:
        # Get all players
        all_players = conn.execute('SELECT id, name FROM players').fetchall()
        playing_ids = []
        
        # Process players who are playing
        for name in playing_names:
            # Get or create player
            player = conn.execute('SELECT id FROM players WHERE name = ? OR alias = ?', (name, name)).fetchone()
            
            if not player:
                try:
                    cursor = conn.execute('INSERT INTO players (name, skill_rating) VALUES (?, ?)', (name, 3))
                    player_id = cursor.lastrowid
                    playing_ids.append(player_id)
                except:
                    continue
            else:
                player_id = player['id']
                playing_ids.append(player_id)
            
            # Mark as playing
            try:
                conn.execute('''
                    INSERT INTO attendance (game_id, player_id, status) 
                    VALUES (?, ?, 'playing')
                    ON CONFLICT(game_id, player_id) 
                    DO UPDATE SET status = 'playing'
                ''', (game_id, player_id))
            except:
                continue
        
        # Don't mark others as not playing - only update the ones listed
        conn.commit()
    
    return redirect(url_for('game_detail', game_id=game_id))

@app.route('/games/<int:game_id>/bulk-attendance-confirm', methods=['POST'])
@login_required
def bulk_attendance_confirm(game_id):
    player_ids = request.form.getlist('player_ids')
    new_names = request.form.getlist('new_names')

    with get_db() as conn:
        for pid in player_ids:
            try:
                conn.execute('''
                    INSERT INTO attendance (game_id, player_id, status)
                    VALUES (?, ?, 'playing')
                    ON CONFLICT(game_id, player_id)
                    DO UPDATE SET status = 'playing'
                ''', (game_id, int(pid)))
            except Exception:
                continue

        for name in new_names:
            name = name.strip()
            if not name:
                continue
            try:
                cursor = conn.execute('INSERT INTO players (name, skill_rating) VALUES (?, ?)', (name, 3))
                new_id = cursor.lastrowid
                conn.execute('''
                    INSERT INTO attendance (game_id, player_id, status)
                    VALUES (?, ?, 'playing')
                    ON CONFLICT(game_id, player_id)
                    DO UPDATE SET status = 'playing'
                ''', (game_id, new_id))
            except Exception:
                continue

        conn.commit()

    return redirect(url_for('game_detail', game_id=game_id))


@app.route('/import', methods=['GET', 'POST'])
@login_required
def import_csv():
    if request.method == 'POST':
        if 'file' not in request.files:
            return render_template('import.html', error='No file selected')
        
        file = request.files['file']
        if file.filename == '':
            return render_template('import.html', error='No file selected')
        
        date = request.form['date']
        location = request.form.get('location', 'Weekly Game')
        
        try:
            import csv
            import io
            
            payload = file.stream.read(MAX_IMPORT_BYTES + 1)
            if len(payload) > MAX_IMPORT_BYTES:
                return render_template('import.html', error='Import file is too large.')
            stream = io.StringIO(payload.decode('utf-8-sig'), newline=None)
            csv_reader = csv.DictReader(stream)
            if not csv_reader.fieldnames:
                return render_template('import.html', error='Import failed. The file must include column headers.')
            
            with get_db() as conn:
                # Create game
                cursor = conn.execute('INSERT INTO games (date, location, notes) VALUES (?, ?, ?)',
                                    (date, location, f'Imported from CSV on {datetime.now()}'))
                game_id = cursor.lastrowid
                
                imported = 0
                for row_number, row in enumerate(csv_reader, start=2):
                    if row_number > MAX_IMPORT_ROWS + 1:
                        raise ValueError('row limit exceeded')
                    player_name = row.get('Player Name') or row.get('Name') or row.get('player')
                    status_raw = row.get('Status') or row.get('status') or row.get('Response')
                    
                    if not player_name:
                        continue
                    player_name = player_name.strip()
                    if len(player_name) > MAX_IMPORT_FIELD_LENGTH:
                        raise ValueError('name too long')

                    # Normalize alias: CSVs with "you" should map to the real name
                    if player_name.strip().lower() == 'you':
                        player_name = 'Dave Bird'
                    
                    # Normalize status
                    status_lower = (status_raw or '').lower().strip()
                    if len(status_lower) > MAX_IMPORT_FIELD_LENGTH:
                        raise ValueError('status too long')
                    if status_lower in ['yes', '✓', '✅', 'playing', 'in']:
                        status = 'playing'
                    elif status_lower in ['maybe', '?', '❓']:
                        status = 'maybe'
                    else:
                        status = 'not_playing'
                    
                    # Get or create player
                    player = conn.execute('SELECT id FROM players WHERE name = ? OR alias = ?', (player_name, player_name)).fetchone()
                    
                    if not player:
                        cursor = conn.execute('INSERT INTO players (name) VALUES (?)', (player_name,))
                        player_id = cursor.lastrowid
                    else:
                        player_id = player['id']
                    
                    # Record attendance
                    conn.execute('INSERT INTO attendance (game_id, player_id, status) VALUES (?, ?, ?)',
                               (game_id, player_id, status))
                    imported += 1
                
                conn.commit()
            
            return render_template('import.html', success=f'Imported {imported} records for game on {date}')
        
        except (UnicodeDecodeError, csv.Error, ValueError, sqlite3.Error):
            logger.warning('CSV import rejected: validation or database error')
            return render_template('import.html', error='Import failed. Check the file format and try again.')
        except Exception:
            logger.exception('CSV import failed')
            return render_template('import.html', error='Import failed. Please try again.')
    
    return render_template('import.html')


@app.route('/share-target', methods=['GET', 'POST'])
@login_required
def share_target():
    image_data_url = None
    shared_text = ''
    error = None

    requested_game_id = request.args.get('game_id', type=int)
    if request.method == 'POST':
        requested_game_id = request.form.get('game_id', type=int) or requested_game_id
        shared_text = (request.form.get('text') or request.form.get('title') or '').strip()

        uploaded_image = request.files.get('image')
        if not uploaded_image:
            file_values = list(request.files.values())
            if file_values:
                uploaded_image = file_values[0]

        if uploaded_image and uploaded_image.filename:
            try:
                image_data_url = image_file_to_data_url(uploaded_image)
            except ValueError as exc:
                error = str(exc)

    with get_db() as conn:
        games = conn.execute('''
            SELECT id, date, location
            FROM games
            ORDER BY date DESC
            LIMIT 30
        ''').fetchall()

    game_ids = {game['id'] for game in games}
    if requested_game_id not in game_ids:
        requested_game_id = games[0]['id'] if games else None

    return render_template(
        'share_import.html',
        games=games,
        selected_game_id=requested_game_id,
        image_data_url=image_data_url,
        shared_text=shared_text,
        error=error
    )


@app.route('/service-worker.js')
def service_worker():
    from flask import send_from_directory, make_response
    response = make_response(send_from_directory('static', 'service-worker.js'))
    response.headers['Content-Type'] = 'application/javascript'
    response.headers['Service-Worker-Allowed'] = '/'
    return response


@app.route('/stats/guide')
def stats_guide():
    return render_template('stats_guide.html')


@app.route('/stats/rankings')
def rankings_timeline():
    import json
    current_year = get_requested_season_year()
    player_limit_raw = request.args.get('player_limit', '10').strip().lower()
    player_limit_options = [5, 10, 15, 20]
    selected_player_limit = None

    if player_limit_raw and player_limit_raw != 'all':
        try:
            parsed_limit = int(player_limit_raw)
            if parsed_limit > 0:
                selected_player_limit = parsed_limit
        except ValueError:
            selected_player_limit = None

    def name_initial(full_name):
        if not full_name:
            return ''
        parts = full_name.strip().split()
        if len(parts) == 1:
            return parts[0]
        return f"{parts[0]} {parts[-1][0]}."

    with get_db() as conn:
        face_size_setting = conn.execute(
            "SELECT value FROM settings WHERE key = 'rankings_face_size'"
        ).fetchone()
        try:
            face_point_size = int(face_size_setting['value']) if face_size_setting and face_size_setting['value'] is not None else 16
        except (TypeError, ValueError):
            face_point_size = 16
        face_point_size = max(8, min(36, face_point_size))

        games = conn.execute('''
            SELECT id, date, team1_score, team2_score
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
            ORDER BY date ASC
        ''', (str(current_year),)).fetchall()

        if not games:
            return render_template(
                'stats_rankings.html',
                chart_data=None,
                year=current_year,
                face_point_size=face_point_size,
                selected_player_limit=selected_player_limit,
                player_limit_options=player_limit_options,
                total_players=0,
                shown_players=0
            )

        game_ids = [g['id'] for g in games]
        placeholders = ','.join('?' * len(game_ids))
        assignments = conn.execute(f'''
            SELECT ta.game_id, ta.player_id, ta.team_number, p.name
            FROM team_assignments ta
            JOIN players p ON ta.player_id = p.id
            WHERE ta.game_id IN ({placeholders})
        ''', game_ids).fetchall()

    # Build per-game team lookup
    game_teams = {}
    player_names = {}
    for a in assignments:
        game_teams.setdefault(a['game_id'], {})[a['player_id']] = a['team_number']
        player_names[a['player_id']] = a['name']

    # Walk through games in order, accumulating stats and recording rank snapshots
    cumulative = {}  # player_id -> {wins, draws, losses, total}
    timeline = []

    for game in games:
        gid = game['id']
        t1 = game['team1_score']
        t2 = game['team2_score']
        teams = game_teams.get(gid, {})

        for player_id, team_number in teams.items():
            if player_id not in cumulative:
                cumulative[player_id] = {'wins': 0, 'draws': 0, 'losses': 0, 'total': 0}
            stats = cumulative[player_id]
            stats['total'] += 1
            if t1 == t2:
                stats['draws'] += 1
            elif (team_number == 1 and t1 > t2) or (team_number == 2 and t2 > t1):
                stats['wins'] += 1
            else:
                stats['losses'] += 1

        # Rank all players who have played at least one game
        snapshot = sorted(
            [(pid, s) for pid, s in cumulative.items() if s['total'] > 0],
            key=lambda x: (-x[1]['wins'], -(x[1]['wins'] + x[1]['draws']), -x[1]['total'])
        )
        ranks = {pid: rank + 1 for rank, (pid, _) in enumerate(snapshot)}
        timeline.append({'date': game['date'], 'ranks': ranks})

    if not timeline:
        return render_template(
            'stats_rankings.html',
            chart_data=None,
            year=current_year,
            face_point_size=face_point_size,
            selected_player_limit=selected_player_limit,
            player_limit_options=player_limit_options,
            total_players=0,
            shown_players=0
        )

    labels = [t['date'] for t in timeline]
    all_player_ids = list(player_names.keys())

    # Sort players by their final rank
    final_ranks = timeline[-1]['ranks']
    all_player_ids.sort(key=lambda pid: final_ranks.get(pid, 9999))

    datasets = []
    for pid in all_player_ids:
        data = [t['ranks'].get(pid) for t in timeline]
        if any(d is not None for d in data):
            datasets.append({
                'player_id': pid,
                'name': name_initial(player_names[pid]),
                'data': data,
                'final_rank': final_ranks.get(pid, 9999),
                'face_url': get_player_face_url(pid)
            })

    total_players = len(datasets)
    if selected_player_limit:
        datasets = datasets[:selected_player_limit]

    shown_players = len(datasets)

    chart_data = json.dumps({'labels': labels, 'datasets': datasets})
    return render_template(
        'stats_rankings.html',
        chart_data=chart_data,
        year=current_year,
        face_point_size=face_point_size,
        selected_player_limit=selected_player_limit,
        player_limit_options=player_limit_options,
        total_players=total_players,
        shown_players=shown_players
    )


@app.route('/stats/streaks')
def streak_timeline():
    import json

    current_year = get_requested_season_year()
    player_limit_raw = request.args.get('player_limit', '10').strip().lower()
    player_limit_options = [5, 10, 15, 20]
    selected_player_limit = 10

    if player_limit_raw == 'all':
        selected_player_limit = None
    else:
        try:
            parsed_limit = int(player_limit_raw)
            if parsed_limit > 0:
                selected_player_limit = parsed_limit
        except ValueError:
            selected_player_limit = 10

    with get_db() as conn:
        games = conn.execute('''
            SELECT id, date, team1_score, team2_score
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
            ORDER BY date ASC
        ''', (str(current_year),)).fetchall()

        if not games:
            return render_template(
                'stats_streaks.html',
                chart_data=None,
                year=current_year,
                selected_player_limit=selected_player_limit,
                player_limit_options=player_limit_options,
                total_players=0,
                shown_players=0,
                streak_table=[]
            )

        game_ids = [g['id'] for g in games]
        placeholders = ','.join('?' * len(game_ids))
        assignments = conn.execute(f'''
            SELECT ta.game_id, ta.player_id, ta.team_number, p.name
            FROM team_assignments ta
            JOIN players p ON p.id = ta.player_id
            WHERE ta.game_id IN ({placeholders})
            ORDER BY ta.game_id, p.name
        ''', game_ids).fetchall()

    assignments_by_game = {}
    player_names = {}
    for row in assignments:
        assignments_by_game.setdefault(row['game_id'], []).append(row)
        player_names[row['player_id']] = row['name']

    all_player_ids = sorted(player_names.keys(), key=lambda pid: player_names[pid].lower())
    labels = [g['date'] for g in games]

    streak_state = {pid: {'current': 0, 'max': 0, 'games': 0} for pid in all_player_ids}
    timeline_points = {pid: [] for pid in all_player_ids}

    for game in games:
        gid = game['id']
        t1 = game['team1_score']
        t2 = game['team2_score']

        for pid in all_player_ids:
            timeline_points[pid].append(None)

        for row in assignments_by_game.get(gid, []):
            pid = row['player_id']
            team_number = row['team_number']

            won = (team_number == 1 and t1 > t2) or (team_number == 2 and t2 > t1)
            if won:
                streak_state[pid]['current'] += 1
            else:
                streak_state[pid]['current'] = 0

            streak_state[pid]['games'] += 1
            if streak_state[pid]['current'] > streak_state[pid]['max']:
                streak_state[pid]['max'] = streak_state[pid]['current']

            timeline_points[pid][-1] = streak_state[pid]['current']

    ranked_player_ids = sorted(
        all_player_ids,
        key=lambda pid: (
            -streak_state[pid]['max'],
            -streak_state[pid]['current'],
            -streak_state[pid]['games'],
            player_names[pid].lower()
        )
    )

    total_players = len(ranked_player_ids)
    displayed_player_ids = ranked_player_ids if selected_player_limit is None else ranked_player_ids[:selected_player_limit]

    datasets = []
    for pid in displayed_player_ids:
        datasets.append({
            'player_id': pid,
            'name': format_name_with_initial(player_names[pid]),
            'data': timeline_points[pid],
            'max_streak': streak_state[pid]['max']
        })

    streak_table = [
        {
            'player_id': pid,
            'name': player_names[pid],
            'max_streak': streak_state[pid]['max'],
            'current_streak': streak_state[pid]['current'],
            'games_played': streak_state[pid]['games']
        }
        for pid in ranked_player_ids
    ]

    chart_data = json.dumps({'labels': labels, 'datasets': datasets})
    return render_template(
        'stats_streaks.html',
        chart_data=chart_data,
        year=current_year,
        selected_player_limit=selected_player_limit,
        player_limit_options=player_limit_options,
        total_players=total_players,
        shown_players=len(displayed_player_ids),
        streak_table=streak_table
    )


@app.route('/stats/synergy')
def synergy_matrix():
    current_year = get_requested_season_year()
    player_limit_raw = request.args.get('player_limit', '10').strip().lower()
    min_games_raw = request.args.get('min_games', '2').strip()

    player_limit_options = [8, 10, 12, 16, 20]
    selected_player_limit = 10
    min_games = 2

    if player_limit_raw == 'all':
        selected_player_limit = None
    else:
        try:
            parsed_limit = int(player_limit_raw)
            if parsed_limit > 0:
                selected_player_limit = parsed_limit
        except ValueError:
            selected_player_limit = 10

    try:
        parsed_min_games = int(min_games_raw)
        if parsed_min_games >= 1:
            min_games = parsed_min_games
    except ValueError:
        min_games = 2

    with get_db() as conn:
        games = conn.execute('''
            SELECT id, date, team1_score, team2_score
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
            ORDER BY date ASC
        ''', (str(current_year),)).fetchall()

        if not games:
            return render_template(
                'stats_synergy.html',
                year=current_year,
                matrix_rows=[],
                selected_players=[],
                pair_rankings=[],
                selected_player_limit=selected_player_limit,
                player_limit_options=player_limit_options,
                min_games=min_games
            )

        game_ids = [g['id'] for g in games]
        placeholders = ','.join('?' * len(game_ids))
        assignments = conn.execute(f'''
            SELECT ta.game_id, ta.player_id, ta.team_number, p.name
            FROM team_assignments ta
            JOIN players p ON p.id = ta.player_id
            WHERE ta.game_id IN ({placeholders})
            ORDER BY ta.game_id, ta.team_number, p.name
        ''', game_ids).fetchall()

    games_by_id = {g['id']: g for g in games}
    game_teams = {}
    player_names = {}
    player_appearances = {}

    for row in assignments:
        gid = row['game_id']
        team_number = row['team_number']
        pid = row['player_id']

        game_teams.setdefault(gid, {}).setdefault(team_number, []).append(pid)
        player_names[pid] = row['name']
        player_appearances[pid] = player_appearances.get(pid, 0) + 1

    pair_stats = {}

    def update_pair(pid_a, pid_b, result_key):
        key = (pid_a, pid_b) if pid_a < pid_b else (pid_b, pid_a)
        if key not in pair_stats:
            pair_stats[key] = {'games': 0, 'wins': 0, 'draws': 0, 'losses': 0}
        pair_stats[key]['games'] += 1
        pair_stats[key][result_key] += 1

    for gid, teams in game_teams.items():
        game = games_by_id.get(gid)
        if not game:
            continue

        t1_players = teams.get(1, [])
        t2_players = teams.get(2, [])
        t1 = game['team1_score']
        t2 = game['team2_score']

        if t1 == t2:
            t1_result = 'draws'
            t2_result = 'draws'
        elif t1 > t2:
            t1_result = 'wins'
            t2_result = 'losses'
        else:
            t1_result = 'losses'
            t2_result = 'wins'

        for i in range(len(t1_players)):
            for j in range(i + 1, len(t1_players)):
                update_pair(t1_players[i], t1_players[j], t1_result)

        for i in range(len(t2_players)):
            for j in range(i + 1, len(t2_players)):
                update_pair(t2_players[i], t2_players[j], t2_result)

    sorted_players = sorted(
        player_appearances.keys(),
        key=lambda pid: (-player_appearances.get(pid, 0), player_names[pid].lower())
    )
    selected_players = sorted_players if selected_player_limit is None else sorted_players[:selected_player_limit]

    matrix_rows = []
    for row_pid in selected_players:
        cells = []
        for col_pid in selected_players:
            if row_pid == col_pid:
                cells.append({'type': 'self'})
                continue

            key = (row_pid, col_pid) if row_pid < col_pid else (col_pid, row_pid)
            stats = pair_stats.get(key)
            if not stats or stats['games'] < min_games:
                cells.append({'type': 'empty'})
                continue

            win_rate = round((stats['wins'] * 100.0 / stats['games']), 1) if stats['games'] > 0 else 0.0
            cells.append({
                'type': 'data',
                'win_rate': win_rate,
                'games': stats['games'],
                'wins': stats['wins'],
                'draws': stats['draws'],
                'losses': stats['losses']
            })

        matrix_rows.append({
            'player_id': row_pid,
            'name': player_names[row_pid],
            'name_initial': format_name_with_initial(player_names[row_pid]),
            'games_played': player_appearances.get(row_pid, 0),
            'cells': cells
        })

    pair_rankings = []
    for (pid_a, pid_b), stats in pair_stats.items():
        if stats['games'] < min_games:
            continue
        win_rate = round((stats['wins'] * 100.0 / stats['games']), 1) if stats['games'] > 0 else 0.0
        pair_rankings.append({
            'player_a': player_names[pid_a],
            'player_b': player_names[pid_b],
            'wins': stats['wins'],
            'draws': stats['draws'],
            'losses': stats['losses'],
            'games': stats['games'],
            'win_rate': win_rate
        })

    pair_rankings.sort(key=lambda r: (-r['win_rate'], -r['games'], r['player_a'].lower(), r['player_b'].lower()))

    selected_headers = [
        {
            'player_id': pid,
            'name': player_names[pid],
            'name_initial': format_name_with_initial(player_names[pid])
        }
        for pid in selected_players
    ]

    return render_template(
        'stats_synergy.html',
        year=current_year,
        matrix_rows=matrix_rows,
        selected_players=selected_headers,
        pair_rankings=pair_rankings,
        selected_player_limit=selected_player_limit,
        player_limit_options=player_limit_options,
        min_games=min_games
    )


@app.route('/stats/rivals')
def rival_matrix():
    current_year = get_requested_season_year()
    player_limit_raw = request.args.get('player_limit', '10').strip().lower()
    min_games_raw = request.args.get('min_games', '2').strip()

    player_limit_options = [8, 10, 12, 16, 20]
    selected_player_limit = 10
    min_games = 2

    if player_limit_raw == 'all':
        selected_player_limit = None
    else:
        try:
            parsed_limit = int(player_limit_raw)
            if parsed_limit > 0:
                selected_player_limit = parsed_limit
        except ValueError:
            selected_player_limit = 10

    try:
        parsed_min_games = int(min_games_raw)
        if parsed_min_games >= 1:
            min_games = parsed_min_games
    except ValueError:
        min_games = 2

    with get_db() as conn:
        games = conn.execute('''
            SELECT id, date, team1_score, team2_score
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
            ORDER BY date ASC
        ''', (str(current_year),)).fetchall()

        if not games:
            return render_template(
                'stats_rivals.html',
                year=current_year,
                matrix_rows=[],
                selected_players=[],
                rivalry_rankings=[],
                selected_player_limit=selected_player_limit,
                player_limit_options=player_limit_options,
                min_games=min_games
            )

        game_ids = [g['id'] for g in games]
        placeholders = ','.join('?' * len(game_ids))
        assignments = conn.execute(f'''
            SELECT ta.game_id, ta.player_id, ta.team_number, p.name
            FROM team_assignments ta
            JOIN players p ON p.id = ta.player_id
            WHERE ta.game_id IN ({placeholders})
            ORDER BY ta.game_id, ta.team_number, p.name
        ''', game_ids).fetchall()

    games_by_id = {g['id']: g for g in games}
    game_teams = {}
    player_names = {}
    player_appearances = {}

    for row in assignments:
        gid = row['game_id']
        team_number = row['team_number']
        pid = row['player_id']

        game_teams.setdefault(gid, {}).setdefault(team_number, []).append(pid)
        player_names[pid] = row['name']
        player_appearances[pid] = player_appearances.get(pid, 0) + 1

    matchup_stats = {}

    def update_matchup(winner_pid, loser_pid, result_key):
        key = (winner_pid, loser_pid)
        if key not in matchup_stats:
            matchup_stats[key] = {'games': 0, 'wins': 0, 'draws': 0, 'losses': 0}
        matchup_stats[key]['games'] += 1
        matchup_stats[key][result_key] += 1

    for gid, teams in game_teams.items():
        game = games_by_id.get(gid)
        if not game:
            continue

        t1_players = teams.get(1, [])
        t2_players = teams.get(2, [])
        t1 = game['team1_score']
        t2 = game['team2_score']

        for t1_pid in t1_players:
            for t2_pid in t2_players:
                if t1 == t2:
                    update_matchup(t1_pid, t2_pid, 'draws')
                    update_matchup(t2_pid, t1_pid, 'draws')
                elif t1 > t2:
                    update_matchup(t1_pid, t2_pid, 'wins')
                    update_matchup(t2_pid, t1_pid, 'losses')
                else:
                    update_matchup(t1_pid, t2_pid, 'losses')
                    update_matchup(t2_pid, t1_pid, 'wins')

    sorted_players = sorted(
        player_appearances.keys(),
        key=lambda pid: (-player_appearances.get(pid, 0), player_names[pid].lower())
    )
    selected_players = sorted_players if selected_player_limit is None else sorted_players[:selected_player_limit]

    matrix_rows = []
    for row_pid in selected_players:
        cells = []
        for col_pid in selected_players:
            if row_pid == col_pid:
                cells.append({'type': 'self'})
                continue

            stats = matchup_stats.get((row_pid, col_pid))
            if not stats or stats['games'] < min_games:
                cells.append({'type': 'empty'})
                continue

            win_rate = round((stats['wins'] * 100.0 / stats['games']), 1) if stats['games'] > 0 else 0.0
            cells.append({
                'type': 'data',
                'win_rate': win_rate,
                'games': stats['games'],
                'wins': stats['wins'],
                'draws': stats['draws'],
                'losses': stats['losses']
            })

        matrix_rows.append({
            'player_id': row_pid,
            'name': player_names[row_pid],
            'name_initial': format_name_with_initial(player_names[row_pid]),
            'games_played': player_appearances.get(row_pid, 0),
            'cells': cells
        })

    rivalry_rankings = []
    for (pid_a, pid_b), stats in matchup_stats.items():
        if stats['games'] < min_games:
            continue
        win_rate = round((stats['wins'] * 100.0 / stats['games']), 1) if stats['games'] > 0 else 0.0
        rivalry_rankings.append({
            'player_a': player_names[pid_a],
            'player_b': player_names[pid_b],
            'wins': stats['wins'],
            'draws': stats['draws'],
            'losses': stats['losses'],
            'games': stats['games'],
            'win_rate': win_rate
        })

    rivalry_rankings.sort(key=lambda r: (-r['win_rate'], -r['games'], r['player_a'].lower(), r['player_b'].lower()))

    selected_headers = [
        {
            'player_id': pid,
            'name': player_names[pid],
            'name_initial': format_name_with_initial(player_names[pid])
        }
        for pid in selected_players
    ]

    return render_template(
        'stats_rivals.html',
        year=current_year,
        matrix_rows=matrix_rows,
        selected_players=selected_headers,
        rivalry_rankings=rivalry_rankings,
        selected_player_limit=selected_player_limit,
        player_limit_options=player_limit_options,
        min_games=min_games
    )


@app.route('/stats/colors')
def color_stats():
    current_year = get_requested_season_year()
    color_win_totals = {'pink_wins': 0, 'yellow_wins': 0, 'draws': 0}
    color_player_leaders = []
    top_pink_winner = None
    top_yellow_winner = None

    with get_db() as conn:
        color_totals_row = conn.execute('''
            SELECT
                SUM(CASE WHEN team1_score > team2_score THEN 1 ELSE 0 END) as pink_wins,
                SUM(CASE WHEN team2_score > team1_score THEN 1 ELSE 0 END) as yellow_wins,
                SUM(CASE WHEN team1_score = team2_score THEN 1 ELSE 0 END) as draws
            FROM games
            WHERE team1_score IS NOT NULL
                AND team2_score IS NOT NULL
                AND (is_abandoned IS NULL OR is_abandoned = 0)
                AND strftime('%Y', date) = ?
        ''', (str(current_year),)).fetchone()

        if color_totals_row:
            color_win_totals = {
                'pink_wins': color_totals_row['pink_wins'] or 0,
                'yellow_wins': color_totals_row['yellow_wins'] or 0,
                'draws': color_totals_row['draws'] or 0
            }

        color_player_rows = conn.execute('''
            SELECT
                p.id,
                p.name,
                SUM(CASE
                    WHEN ta.team_number = 1 AND g.team1_score > g.team2_score
                    THEN 1 ELSE 0
                END) as pink_wins,
                SUM(CASE
                    WHEN ta.team_number = 2 AND g.team2_score > g.team1_score
                    THEN 1 ELSE 0
                END) as yellow_wins,
                SUM(CASE
                    WHEN (ta.team_number = 1 AND g.team1_score > g.team2_score) OR
                         (ta.team_number = 2 AND g.team2_score > g.team1_score)
                    THEN 1 ELSE 0
                END) as total_wins
            FROM players p
            JOIN team_assignments ta ON p.id = ta.player_id
            JOIN games g ON ta.game_id = g.id
            WHERE g.team1_score IS NOT NULL
                AND g.team2_score IS NOT NULL
                AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                AND strftime('%Y', g.date) = ?
            GROUP BY p.id, p.name
            HAVING total_wins > 0
            ORDER BY total_wins DESC, p.name
        ''', (str(current_year),)).fetchall()

        for row in color_player_rows:
            pink_wins = row['pink_wins'] or 0
            yellow_wins = row['yellow_wins'] or 0
            best_color = 'Pink'
            if yellow_wins > pink_wins:
                best_color = 'Yellow'
            elif yellow_wins == pink_wins:
                best_color = 'Even'

            color_player_leaders.append({
                'id': row['id'],
                'name': row['name'],
                'name_initial': format_name_with_initial(row['name']),
                'pink_wins': pink_wins,
                'yellow_wins': yellow_wins,
                'total_wins': row['total_wins'] or 0,
                'best_color': best_color
            })

        if color_player_leaders:
            top_pink_winner = sorted(
                color_player_leaders,
                key=lambda row: (-row['pink_wins'], -row['total_wins'], row['name'].lower())
            )[0]
            top_yellow_winner = sorted(
                color_player_leaders,
                key=lambda row: (-row['yellow_wins'], -row['total_wins'], row['name'].lower())
            )[0]

    return render_template(
        'stats_colors.html',
        year=current_year,
        color_win_totals=color_win_totals,
        color_player_leaders=color_player_leaders,
        top_pink_winner=top_pink_winner,
        top_yellow_winner=top_yellow_winner
    )


@app.route('/stats/h2h')
def head_to_head_stats():
    current_year = get_requested_season_year()
    selected_a = request.args.get('a', type=int)
    selected_b = request.args.get('b', type=int)

    with get_db() as conn:
        players = conn.execute(
            'SELECT id, name FROM players ORDER BY name ASC'
        ).fetchall()

    players_list = [{'id': row['id'], 'name': row['name']} for row in players]
    player_ids = [row['id'] for row in players]

    if not players_list:
        return render_template(
            'stats_h2h.html',
            year=current_year,
            players=[],
            selected_a=None,
            selected_b=None,
            player_a=None,
            player_b=None,
            comparison_ready=False,
            together_stats=None,
            versus_stats=None,
            meetings=[]
        )

    if selected_a not in player_ids:
        selected_a = player_ids[0]

    if selected_b not in player_ids:
        if len(player_ids) > 1:
            selected_b = player_ids[1] if player_ids[1] != selected_a else player_ids[0]
        else:
            selected_b = player_ids[0]

    player_lookup = {row['id']: row['name'] for row in players_list}
    player_a = {'id': selected_a, 'name': player_lookup.get(selected_a, '')}
    player_b = {'id': selected_b, 'name': player_lookup.get(selected_b, '')}

    comparison_ready = selected_a is not None and selected_b is not None and selected_a != selected_b
    together_stats = None
    versus_stats = None
    meetings = []

    if comparison_ready:
        with get_db() as conn:
            rows = conn.execute('''
                SELECT
                    g.id,
                    g.date,
                    g.team1_score,
                    g.team2_score,
                    ta1.team_number as team_a,
                    ta2.team_number as team_b
                FROM games g
                JOIN team_assignments ta1 ON ta1.game_id = g.id AND ta1.player_id = ?
                JOIN team_assignments ta2 ON ta2.game_id = g.id AND ta2.player_id = ?
                WHERE g.team1_score IS NOT NULL
                    AND g.team2_score IS NOT NULL
                    AND (g.is_abandoned IS NULL OR g.is_abandoned = 0)
                    AND strftime('%Y', g.date) = ?
                ORDER BY g.date DESC, g.id DESC
            ''', (selected_a, selected_b, str(current_year))).fetchall()

        together = {'games': 0, 'wins': 0, 'draws': 0, 'losses': 0}
        versus = {'games': 0, 'wins': 0, 'draws': 0, 'losses': 0}

        for row in rows:
            team1_score = row['team1_score']
            team2_score = row['team2_score']

            a_score = team1_score if row['team_a'] == 1 else team2_score
            b_score = team1_score if row['team_b'] == 1 else team2_score

            if a_score > b_score:
                a_result = 'win'
            elif a_score < b_score:
                a_result = 'loss'
            else:
                a_result = 'draw'

            same_team = row['team_a'] == row['team_b']
            target = together if same_team else versus
            target['games'] += 1
            if a_result == 'win':
                target['wins'] += 1
            elif a_result == 'draw':
                target['draws'] += 1
            else:
                target['losses'] += 1

            meetings.append({
                'game_id': row['id'],
                'date': row['date'],
                'same_team': same_team,
                'matchup_label': 'Same team' if same_team else 'Opponents',
                'team_score_label': f"{team1_score} - {team2_score}",
                'a_vs_b_label': f"{a_score} - {b_score}",
                'result_label': 'Win' if a_result == 'win' else ('Draw' if a_result == 'draw' else 'Loss')
            })

        together_stats = {
            **together,
            'win_rate': round((together['wins'] * 100.0 / together['games']), 1) if together['games'] > 0 else 0.0
        }
        versus_stats = {
            **versus,
            'win_rate': round((versus['wins'] * 100.0 / versus['games']), 1) if versus['games'] > 0 else 0.0
        }

    return render_template(
        'stats_h2h.html',
        year=current_year,
        players=players_list,
        selected_a=selected_a,
        selected_b=selected_b,
        player_a=player_a,
        player_b=player_b,
        comparison_ready=comparison_ready,
        together_stats=together_stats,
        versus_stats=versus_stats,
        meetings=meetings
    )


@app.route('/stats/momentum')
def stats_momentum():
    current_year = get_requested_season_year()

    with get_db() as conn:
        payload = build_momentum_table(conn, current_year)

    table_rows = payload['table']
    eligible_rows = [row for row in table_rows if row['momentum_delta'] is not None]
    hot_rows = [row for row in eligible_rows if row['momentum_delta'] > 0][:5]
    cooling_rows = sorted(
        [row for row in eligible_rows if row['momentum_delta'] < 0],
        key=lambda row: (row['momentum_delta'], row['name'].lower())
    )[:5]

    return render_template(
        'stats_momentum.html',
        year=current_year,
        table_rows=table_rows,
        hot_rows=hot_rows,
        cooling_rows=cooling_rows,
        latest_game_date=payload['latest_game_date'],
        window_days=payload['window_days'],
        min_recent_games=payload['min_recent_games']
    )


# Initialize database on module load (for Gunicorn/Azure)
init_db()

if __name__ == '__main__':
    print(f"Starting Flask server on {HOST}:{PORT}")
    app.run(host=HOST, port=PORT, debug=True)
