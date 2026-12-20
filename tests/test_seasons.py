import gc
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from flask import template_rendered

from test_stats_goals import stats_app


class SeasonArchiveTests(unittest.TestCase):
    def setUp(self):
        self.db_dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.cleanup_db)
        self.db_patch = patch.object(
            stats_app, 'DATABASE', str(Path(self.db_dir.name) / 'seasons.db')
        )
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        stats_app.init_db()
        self.client = stats_app.app.test_client()
        with self.client.session_transaction() as session:
            session['logged_in'] = True
            session['_csrf_token'] = 'season-test-token'

    def cleanup_db(self):
        gc.collect()
        self.db_dir.cleanup()

    def post_with_csrf(self, url, data=None):
        return self.client.post(
            url,
            data=data,
            headers={'X-CSRFToken': 'season-test-token'},
        )

    def add_player(self, name):
        with stats_app.get_db() as conn:
            return conn.execute(
                'INSERT INTO players (name) VALUES (?)',
                (name,)
            ).lastrowid

    def add_game(self, date, assignments, scores=(2, 1), abandoned=0):
        with stats_app.get_db() as conn:
            game_id = conn.execute(
                '''
                INSERT INTO games (date, team1_score, team2_score, is_abandoned)
                VALUES (?, ?, ?, ?)
                ''',
                (date, *scores, abandoned)
            ).lastrowid
            conn.executemany(
                '''
                INSERT INTO team_assignments (game_id, player_id, team_number)
                VALUES (?, ?, ?)
                ''',
                [(game_id, player_id, team) for player_id, team in assignments]
            )
            return game_id

    def test_reset_archives_current_season_without_deleting_games(self):
        with stats_app.get_db() as conn:
            active_year = int(
                conn.execute(
                    "SELECT value FROM settings WHERE key = 'active_season_year'"
                ).fetchone()['value']
            )
            conn.execute(
                '''
                INSERT INTO games (date, team1_score, team2_score)
                VALUES (?, 3, 1)
                ''',
                (f'{active_year}-01-07',)
            )

        next_year = active_year + 1
        response = self.post_with_csrf(
            '/admin/seasons/reset',
            data={'season_year': str(next_year)}
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn('season_reset=', response.headers['Location'])

        with stats_app.get_db() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT value FROM settings WHERE key = 'active_season_year'"
                ).fetchone()['value'],
                str(next_year)
            )
            self.assertIsNotNone(
                conn.execute(
                    'SELECT 1 FROM season_archives WHERE year = ?',
                    (active_year,)
                ).fetchone()
            )
            self.assertEqual(conn.execute('SELECT COUNT(*) FROM games').fetchone()[0], 1)

        current_contexts = []
        with template_rendered.connected_to(
            lambda sender, template, context, **extra: current_contexts.append(context),
            stats_app.app
        ):
            response = self.client.get('/leaderboard')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(current_contexts[0]['year'], next_year)
        self.assertEqual(current_contexts[0]['total_games'], 0)

        archived_contexts = []
        with template_rendered.connected_to(
            lambda sender, template, context, **extra: archived_contexts.append(context),
            stats_app.app
        ):
            response = self.client.get(f'/leaderboard?year={active_year}')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(archived_contexts[0]['year'], active_year)
        self.assertEqual(archived_contexts[0]['total_games'], 1)

        response = self.client.get('/seasons')
        self.assertEqual(response.status_code, 200)
        self.assertIn(str(active_year).encode(), response.data)
        self.assertIn(str(next_year).encode(), response.data)
        self.assertIn(f'/leaderboard?year={active_year}'.encode(), response.data)

    def test_reset_rejects_same_or_older_year(self):
        with stats_app.get_db() as conn:
            active_year = int(
                conn.execute(
                    "SELECT value FROM settings WHERE key = 'active_season_year'"
                ).fetchone()['value']
            )

        response = self.post_with_csrf(
            '/admin/seasons/reset',
            data={'season_year': str(active_year)}
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn('season_error=', response.headers['Location'])

        with stats_app.get_db() as conn:
            self.assertEqual(
                conn.execute(
                    "SELECT value FROM settings WHERE key = 'active_season_year'"
                ).fetchone()['value'],
                str(active_year)
            )
            self.assertIsNone(
                conn.execute(
                    'SELECT 1 FROM season_archives WHERE year = ?',
                    (active_year,)
                ).fetchone()
            )

    def test_forever_leaderboard_spans_years_and_excludes_abandoned_games(self):
        alice = self.add_player('Alice')
        bob = self.add_player('Bob')
        self.add_game(
            '2024-01-03',
            [(alice, 1), (bob, 2)],
            scores=(3, 1)
        )
        self.add_game(
            '2026-01-07',
            [(alice, 2), (bob, 1)],
            scores=(2, 0)
        )
        self.add_game(
            '2026-01-14',
            [(alice, 1), (bob, 2)],
            scores=(9, 0),
            abandoned=1
        )

        contexts = []
        with template_rendered.connected_to(
            lambda sender, template, context, **extra: contexts.append(context),
            stats_app.app
        ):
            response = self.client.get('/leaderboard/all-time')

        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Forever Leaderboard', response.data)
        rows = {row['name']: row for row in contexts[0]['leaderboard']}
        self.assertEqual(rows['Alice']['wins'], 1)
        self.assertEqual(rows['Alice']['losses'], 1)
        self.assertEqual(rows['Alice']['total_games'], 2)
        self.assertEqual(rows['Bob']['wins'], 1)
        self.assertEqual(rows['Bob']['losses'], 1)
        self.assertEqual(contexts[0]['completed_games'], 2)

        same_view_contexts = []
        with template_rendered.connected_to(
            lambda sender, template, context, **extra: same_view_contexts.append(context),
            stats_app.app
        ):
            response = self.client.get('/leaderboard?year=all-time')
        self.assertEqual(response.status_code, 200)
        self.assertTrue(same_view_contexts[0]['all_time'])
        self.assertIn(b'All-Time Win Leaderboard', response.data)

    def test_not_played_status_is_distinct_and_excluded_from_stats(self):
        alice = self.add_player('Alice')
        bob = self.add_player('Bob')
        with stats_app.get_db() as conn:
            active_year = int(
                conn.execute(
                    "SELECT value FROM settings WHERE key = 'active_season_year'"
                ).fetchone()['value']
            )
        game_id = self.add_game(
            f'{active_year}-01-07',
            [(alice, 1), (bob, 2)],
            scores=(3, 1)
        )

        response = self.post_with_csrf(
            f'/games/{game_id}/abandoned',
            data={'status': 'not_played'}
        )
        self.assertEqual(response.status_code, 302)

        with stats_app.get_db() as conn:
            game = conn.execute(
                'SELECT is_abandoned, team1_score, team2_score FROM games WHERE id = ?',
                (game_id,)
            ).fetchone()
            self.assertEqual(game['is_abandoned'], 2)
            self.assertIsNone(game['team1_score'])
            self.assertIsNone(game['team2_score'])

        response = self.client.get('/admin/games?status=not_played')
        self.assertEqual(response.status_code, 200)
        self.assertIn(b'Not played', response.data)

        contexts = []
        with template_rendered.connected_to(
            lambda sender, template, context, **extra: contexts.append(context),
            stats_app.app
        ):
            response = self.client.get('/leaderboard')
        self.assertEqual(response.status_code, 200)
        self.assertEqual(contexts[0]['total_games'], 0)

        response = self.post_with_csrf(
            f'/games/{game_id}/abandoned',
            data={'status': 'active'}
        )
        self.assertEqual(response.status_code, 302)
        with stats_app.get_db() as conn:
            self.assertEqual(
                conn.execute(
                    'SELECT is_abandoned FROM games WHERE id = ?',
                    (game_id,)
                ).fetchone()['is_abandoned'],
                0
            )


if __name__ == '__main__':
    unittest.main()
