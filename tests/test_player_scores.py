import sqlite3

import pytest

from conftest import connect, csrf_token, login


def add_player(db_path, name, skill_rating=3):
    with connect(db_path) as conn:
        return conn.execute(
            'INSERT INTO players (name, skill_rating) VALUES (?, ?)',
            (name, skill_rating),
        ).lastrowid


def add_game(db_path, date, assignments, scores=(2, 1), abandoned=0):
    with connect(db_path) as conn:
        game_id = conn.execute(
            '''
            INSERT INTO games (date, team1_score, team2_score, is_abandoned)
            VALUES (?, ?, ?, ?)
            ''',
            (date, *scores, abandoned),
        ).lastrowid
        conn.executemany(
            '''
            INSERT INTO team_assignments (game_id, player_id, team_number)
            VALUES (?, ?, ?)
            ''',
            [(game_id, player_id, team) for player_id, team in assignments],
        )
        return game_id


def test_player_skill_rating_schema_is_idempotent_and_preserves_current_rating(app, db_path):
    import app as application

    player_id = add_player(db_path, 'Existing Player', skill_rating=4)
    application.init_db()
    application.init_db()

    with connect(db_path) as conn:
        columns = {
            row['name']
            for row in conn.execute('PRAGMA table_info(player_skill_ratings)')
        }
        current = conn.execute(
            'SELECT skill_rating FROM players WHERE id = ?', (player_id,)
        ).fetchone()['skill_rating']

    assert {
        'player_id',
        'season_year',
        'source_season_year',
        'rating',
        'games_played',
        'wins',
        'losses',
        'draws',
        'source',
        'algorithm_version',
        'calculated_at',
    }.issubset(columns)
    assert current == 4


def test_rating_formula_moderates_small_samples_and_clamps_to_existing_range(app):
    import app as application

    assert application.calculate_player_rating(0, 0, 0) is None
    assert application.calculate_player_rating(1, 0, 0) == 3
    assert application.calculate_player_rating(1, 1, 1) == 3
    assert application.calculate_player_rating(5, 0, 0) == 5
    assert application.calculate_player_rating(0, 5, 0) == 1


def test_eligible_results_exclude_invalid_games_and_assignments(app, db_path):
    import app as application

    alice = add_player(db_path, 'Alice', skill_rating=3)
    bob = add_player(db_path, 'Bob', skill_rating=3)
    cara = add_player(db_path, 'Cara', skill_rating=2)

    add_game(db_path, '2025-01-01', [(alice, 1), (bob, 2)], scores=(3, 1))
    add_game(db_path, '2025-01-08', [(alice, 1), (cara, 2)], scores=(2, 2))
    add_game(
        db_path,
        '2025-01-15',
        [(alice, 1), (bob, 2)],
        scores=(5, 0),
        abandoned=1,
    )
    add_game(
        db_path,
        '2025-01-22',
        [(alice, 1), (bob, 2)],
        scores=(None, 0),
    )
    add_game(
        db_path,
        '2025-01-29',
        [(alice, 3), (bob, 2)],
        scores=(4, 0),
    )
    add_game(db_path, '2024-12-31', [(alice, 1), (bob, 2)], scores=(9, 0))

    with application.get_db() as conn:
        result = application.aggregate_player_results(conn, 2025)

    assert result['eligible_games'] == 3
    assert result['skipped_games'] == 2
    assert result['players'][alice]['games_played'] == 2
    assert result['players'][alice]['wins'] == 1
    assert result['players'][alice]['losses'] == 0
    assert result['players'][alice]['draws'] == 1
    assert result['players'][bob]['games_played'] == 2
    assert result['players'][bob]['wins'] == 0
    assert result['players'][bob]['losses'] == 2
    assert result['players'][cara]['games_played'] == 1


def test_recalculation_carries_forward_players_and_is_repeat_safe(app, db_path):
    import app as application

    alice = add_player(db_path, 'Alice', skill_rating=3)
    bob = add_player(db_path, 'Bob', skill_rating=4)
    cara = add_player(db_path, 'Cara', skill_rating=4)
    add_game(db_path, '2025-01-01', [(alice, 1), (bob, 2)], scores=(3, 1))

    with application.get_db() as conn:
        first = application.recalculate_player_scores(conn, 2025, 2026)
        first_rating = conn.execute(
            'SELECT skill_rating FROM players WHERE id = ?', (alice,)
        ).fetchone()['skill_rating']
        application.recalculate_player_scores(conn, 2025, 2026)
        snapshots = conn.execute(
            '''
            SELECT player_id, season_year, source, rating
            FROM player_skill_ratings
            WHERE season_year = ?
            ORDER BY player_id
            ''',
            (2026,),
        ).fetchall()

    assert first['players_recalculated'] == 2
    assert first_rating == 3
    assert len(snapshots) == 3
    assert snapshots[2]['source'] == 'carried_forward'
    assert snapshots[2]['rating'] == 4


def test_recalculation_failure_rolls_back_snapshots_and_current_ratings(app, db_path, monkeypatch):
    import app as application

    alice = add_player(db_path, 'Alice', skill_rating=4)
    bob = add_player(db_path, 'Bob', skill_rating=2)
    add_game(db_path, '2025-01-01', [(alice, 1), (bob, 2)], scores=(3, 1))

    def fail_rating(*args):
        raise RuntimeError('calculation failure')

    monkeypatch.setattr(application, 'calculate_player_rating', fail_rating)

    with pytest.raises(RuntimeError):
        with application.get_db() as conn:
            application.recalculate_player_scores(conn, 2025, 2026)

    with connect(db_path) as conn:
        assert conn.execute('SELECT COUNT(*) FROM player_skill_ratings').fetchone()[0] == 0
        assert conn.execute(
            'SELECT skill_rating FROM players WHERE id = ?', (alice,)
        ).fetchone()['skill_rating'] == 4


def test_recalculate_route_requires_login_and_csrf(client, db_path):
    response = client.post(
        '/admin/player-scores/recalculate',
        data={'source_season_year': '2025', 'target_season_year': '2026'},
    )
    assert response.status_code in (301, 302, 403)

    login(client)
    response = client.post(
        '/admin/player-scores/recalculate',
        data={'source_season_year': '2025', 'target_season_year': '2026'},
    )
    assert response.status_code == 403


def test_recalculate_route_validates_years_without_writing(client, db_path):
    token = login(client)
    response = client.post(
        '/admin/player-scores/recalculate',
        data={
            '_csrf_token': token,
            'source_season_year': '2026',
            'target_season_year': '2025',
        },
    )
    assert response.status_code in (301, 302)

    with connect(db_path) as conn:
        assert conn.execute('SELECT COUNT(*) FROM player_skill_ratings').fetchone()[0] == 0


def test_history_route_orders_snapshots_and_public_pages_do_not_expose_them(client, db_path):
    import app as application

    player_id = add_player(db_path, 'Alice', skill_rating=3)
    with connect(db_path) as conn:
        conn.executemany(
            '''
            INSERT INTO player_skill_ratings
                (player_id, season_year, source_season_year, rating,
                 games_played, wins, losses, draws, source, algorithm_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            [
                (player_id, 2025, 2024, 2, 4, 1, 2, 1, 'recalculated', 'v1'),
                (player_id, 2026, 2025, 4, 5, 4, 1, 0, 'recalculated', 'v1'),
            ],
        )

    login(client)
    response = client.get('/admin/player-scores?year=2026')
    assert response.status_code == 200
    assert response.data.index(b'2026') < response.data.index(b'2025')

    public_response = client.get('/leaderboard')
    assert public_response.status_code == 200
    assert b'player_skill_ratings' not in public_response.data


def test_team_generation_uses_current_rating_not_historical_snapshot(client, db_path):
    import app as application

    players = [
        add_player(db_path, 'Low', skill_rating=1),
        add_player(db_path, 'High', skill_rating=5),
    ]
    with connect(db_path) as conn:
        game_id = conn.execute(
            'INSERT INTO games (date) VALUES (?)', ('2026-01-01',)
        ).lastrowid
        conn.executemany(
            'INSERT INTO attendance (game_id, player_id, status) VALUES (?, ?, ?)',
            [(game_id, player_id, 'playing') for player_id in players],
        )
        conn.execute(
            '''
            INSERT INTO player_skill_ratings
                (player_id, season_year, source_season_year, rating,
                 games_played, wins, losses, draws, source, algorithm_version)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ''',
            (players[1], 2025, 2024, 1, 5, 0, 5, 0, 'recalculated', 'v1'),
        )

    token = login(client)
    response = client.post(
        f'/games/{game_id}/teams',
        data={'_csrf_token': token},
    )
    assert response.status_code == 200

    with connect(db_path) as conn:
        assignments = conn.execute(
            'SELECT COUNT(*) FROM team_assignments WHERE game_id = ?', (game_id,)
        ).fetchone()[0]
        current_rating = conn.execute(
            'SELECT skill_rating FROM players WHERE id = ?', (players[1],)
        ).fetchone()['skill_rating']

    assert assignments == 2
    assert current_rating == 5
