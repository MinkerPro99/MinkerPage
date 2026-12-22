import json
import pathlib
import tempfile
import unittest
from unittest.mock import patch

import movies_episodes as ep


SERIES = {
    'id': 42,
    'adult': False,
    'seasons': [
        {'id': 701, 'season_number': 1, 'name': 'Season One', 'episode_count': 2,
         'overview': 'Season info', 'air_date': '2020-01-02', 'poster_path': '/poster.jpg'},
        {'id': 700, 'season_number': 0, 'name': '', 'episode_count': 1,
         'air_date': 'not a date', 'poster_path': 'https://evil.test/image.jpg'},
    ],
}
SEASON = {
    'id': 701,
    'season_number': 1,
    'episodes': [
        {'id': 801, 'show_id': 42, 'season_number': 1, 'episode_number': 1,
         'name': 'Welcome', 'overview': 'Episode info', 'runtime': 25,
         'air_date': '2020-01-02', 'still_path': '/still.jpg',
         'source_url': 'https://evil.test/video.mp4'},
        {'id': 802, 'show_id': 42, 'season_number': 1, 'episode_number': 2,
         'name': 'Second', 'runtime': None},
        {'id': 803, 'show_id': 43, 'season_number': 1, 'episode_number': 3,
         'name': 'Different show'},
        {'id': 804, 'show_id': 42, 'season_number': 2, 'episode_number': 4,
         'name': 'Different season'},
    ],
}


class SeriesEpisodesTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = pathlib.Path(self.tmp.name)
        self.token = 'mock-token-secret-123456789'
        path = self.root / 'tmdb-token.txt'
        path.write_text(self.token)
        path.chmod(0o600)

    def test_empty_with_unconfigured_token(self):
        (self.root / 'tmdb-token.txt').unlink()
        with patch.object(ep, '_fetch') as get:
            self.assertFalse(ep.seasons(self.root, 'tv:42')['configured'])
            self.assertFalse(ep.episodes(self.root, 'tv:42', 1)['configured'])
            get.assert_not_called()

    def test_reject_bad_keys_and_season_before_fetch(self):
        with patch.object(ep, '_fetch') as get:
            for key in ('movie:42', 'tv:042', 'tv:0', 'tv:42/1', 'tv:42?url=x',
                        'https://bad.test', 'tv:1234567890123', None):
                with self.subTest(key=key), self.assertRaises(ValueError):
                    ep.seasons(self.root, key)
            for season in (True, -1, 1000, '1', None, 1.5):
                with self.subTest(season=season), self.assertRaises(ValueError):
                    ep.episodes(self.root, 'tv:42', season)
            get.assert_not_called()

    def test_normalized_sorted_and_cached_seasons(self):
        with patch.object(ep, '_fetch', return_value=SERIES) as get:
            result = ep.seasons(self.root, 'tv:42')
            self.assertEqual(ep.seasons(self.root, 'tv:42'), result)
            get.assert_called_once_with(self.token, '/tv/42')
        self.assertEqual([r['season'] for r in result['seasons']], [0, 1])
        self.assertEqual(result['seasons'][0]['name'], 'Specials')
        self.assertIsNone(result['seasons'][0]['thumbnail'])
        self.assertIsNone(result['seasons'][0]['air_date'])
        self.assertFalse(result['partial'])

    def test_exact_series_season_and_episode_ids(self):
        with patch.object(ep, '_fetch', side_effect=[SERIES, SEASON]) as get:
            result = ep.episodes(self.root, 'tv:42', 1)
            self.assertEqual(ep.episodes(self.root, 'tv:42', 1), result)
            self.assertEqual([call.args for call in get.call_args_list],
                             [(self.token, '/tv/42'), (self.token, '/tv/42/season/1')])
        self.assertEqual([r['episode'] for r in result['episodes']], [1, 2])
        row = result['episodes'][0]
        self.assertEqual(row['duration'], 1500)
        self.assertEqual(row['tmdb_id'], 801)
        self.assertEqual(row['thumbnail'], 'https://image.tmdb.org/t/p/w500/still.jpg')
        self.assertNotIn('source_url', row)
        self.assertNotIn(self.token, str(result))
        self.assertTrue(result['partial'])

    def test_ambiguous_or_unknown_season_never_calls_episode_api(self):
        data = {**SERIES, 'seasons': [*SERIES['seasons'],
                                        {'id': 799, 'season_number': 1}]}
        with patch.object(ep, '_fetch', return_value=data) as get:
            with self.assertRaises(ValueError):
                ep.episodes(self.root, 'tv:42', 1)
            get.assert_called_once_with(self.token, '/tv/42')

    def test_different_series_or_season_identity_rejected(self):
        with patch.object(ep, '_fetch', return_value={**SERIES, 'id': 43}):
            with self.assertRaises(ValueError):
                ep.seasons(self.root, 'tv:42')
        with patch.object(ep, '_fetch', side_effect=[SERIES, {**SEASON, 'id': 999}]):
            with self.assertRaises(ValueError):
                ep.episodes(self.root, 'tv:42', 1)

    def test_conflicting_episode_numbers_not_returned(self):
        data = {**SEASON, 'episodes': [*SEASON['episodes'],
                                      {'id': 889, 'show_id': 42, 'season_number': 1,
                                       'episode_number': 1}]}
        with patch.object(ep, '_fetch', side_effect=[SERIES, data]):
            result = ep.episodes(self.root, 'tv:42', 1)
        self.assertEqual([r['episode'] for r in result['episodes']], [2])

    def test_fetch_has_fixed_metadata_paths(self):
        with patch.object(ep.requests, 'Session') as session:
            for path in ('/tv/42/season/1/episode/1', '/tv/42?param=x', '/tv/42/season/01',
                         'https://bad.test', '/movie/1'):
                with self.subTest(path=path), self.assertRaises(ValueError):
                    ep._fetch(self.token, path)
            session.assert_not_called()

    def test_fetch_fixed_https_origin_no_proxy_redirect_or_token_query(self):
        with patch.object(ep.requests, 'Session') as factory:
            session = factory.return_value.__enter__.return_value
            response = session.get.return_value.__enter__.return_value
            response.status_code = 200
            response.iter_content.return_value = [json.dumps(SERIES).encode()]
            self.assertEqual(ep._fetch(self.token, '/tv/42'), SERIES)
            self.assertFalse(session.trust_env)
            session.get.assert_called_once_with(
                'https://api.themoviedb.org/3/tv/42',
                params={'language': 'en-US'},
                headers={'Authorization': 'Bearer ' + self.token, 'Accept': 'application/json'},
                timeout=(3, 7), allow_redirects=False, stream=True)

    def test_fetch_rejects_oversized_response_or_redirect(self):
        with patch.object(ep.requests, 'Session') as factory:
            response = factory.return_value.__enter__.return_value.get.return_value.__enter__.return_value
            response.status_code = 302
            with self.assertRaises(RuntimeError):
                ep._fetch(self.token, '/tv/42')
            response.iter_content.assert_not_called()
            response.status_code = 200
            response.iter_content.return_value = [b'x' * (ep.MAX_RESPONSE + 1)]
            with self.assertRaises(RuntimeError):
                ep._fetch(self.token, '/tv/42')


if __name__ == '__main__':
    unittest.main()
