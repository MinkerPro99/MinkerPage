"""Provider contracts and request transitions, without network or media acquisition."""
import sqlite3
import socketserver
import json
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch, MagicMock

# Windows lacks the server base class. These contract tests never construct a
# server or exercise sockets; keep that integration coverage in the Linux suite.
if not hasattr(socketserver, 'UnixStreamServer'):
    class UnsupportedUnixServer:
        def __init__(self, *args, **kwargs):
            raise NotImplementedError('Unix socket integration requires Linux')
    with patch.object(socketserver, 'UnixStreamServer', UnsupportedUnixServer, create=True):
        import movies_providers as providers
        import movies_requests as requests
else:
    import movies_providers as providers
    import movies_requests as requests
from movies_helper_client import HelperUnavailable


class ProviderTests(unittest.TestCase):
    key = 'movie:45745'

    def test_unknown_and_scoped_sources_never_submit(self):
        with patch.object(providers.screenroom_open, 'request') as worker:
            self.assertIsNone(providers.REVIEWED.source(self.key, '1'))
            self.assertIsNone(providers.REVIEWED.source('movie:9532', ''))
            with self.assertRaises(providers.HelperRejected):
                providers.REVIEWED.start('movie:9532')
            worker.assert_not_called()

    def test_active_exact_job_is_adopted_without_submission(self):
        job = {'key': self.key, 'status': 'downloading', 'started': 123}
        with patch.object(providers.screenroom_open, 'request', return_value={'job': job}) as worker:
            self.assertEqual(providers.REVIEWED.start(self.key), job)
            worker.assert_called_once_with('GET', '/status')

    def test_busy_or_old_registry_never_submits(self):
        for response in ({'sources': []}, {'job': {'key': 'movie:9761', 'status': 'importing'}}):
            with self.subTest(response=response), patch.object(providers.screenroom_open, 'request', return_value=response) as worker:
                with self.assertRaises(providers.ProviderBlocked):
                    providers.REVIEWED.start(self.key)
                worker.assert_called_once_with('GET', '/status')

    def test_malformed_status_never_submits(self):
        for response in ([], {'job': ['invalid']}, {'job': {'status': 'approved'}}):
            with self.subTest(response=response), patch.object(providers.screenroom_open, 'request', return_value=response) as worker:
                with self.assertRaises(HelperUnavailable):
                    providers.REVIEWED.start(self.key)
                worker.assert_called_once_with('GET', '/status')

    def test_submission_uses_fixed_payload_and_requires_exact_confirmation(self):
        valid = {'key': self.key, 'status': 'downloading', 'started': 123}
        for job in (valid, {**valid, 'key': 'movie:9761'}, {**valid, 'started': True}, {**valid, 'started': 0}, {**valid, 'status': 'approved'}):
            with self.subTest(job=job), patch.object(providers.screenroom_open, 'request', side_effect=[{'job': None}, {'job': job}]) as worker:
                if job == valid:
                    self.assertEqual(providers.REVIEWED.start(self.key), valid)
                else:
                    with self.assertRaises(HelperUnavailable):
                        providers.REVIEWED.start(self.key)
                self.assertEqual(worker.call_args.args, ('POST', '/start', {'key': self.key, 'confirm': True}))

    def test_seerr_metadata_is_allowlisted(self):
        data = {'id': 45745, 'mediaInfo': {'tmdbId': 45745, 'mediaType': 'movie', 'status': 3,
                'requests': [{'id': 2, 'status': 2, 'requestedBy': {'token': 'PRIVATE'}},
                             {'id': True, 'status': 2}, {'id': 3, 'status': True}, {'id': 4, 'status': []}]}}
        self.assertEqual(providers.seerr_projection(data, 'movie', 45745),
                         {'status': 'processing', 'requests': [{'id': 2, 'status': 'approved'}]})

    def test_seerr_rejects_conflicting_identities_and_malformed_collections(self):
        for info in ({'tmdbId': 45745, 'mediaType': 'tv'}, {'tmdbId': 1},
                     {'tmdbId': 45745, 'requests': {}}, [], False):
            with self.subTest(info=info), self.assertRaises(ValueError):
                providers.seerr_projection({'id': 45745, 'mediaInfo': info}, 'movie', 45745)
        with self.assertRaises(ValueError):
            providers.seerr_projection({'id': True}, 'movie', 1)

    def test_missing_or_unknown_metadata_is_not_availability(self):
        self.assertEqual(providers.seerr_projection({'id': 1}, 'movie', 1), {'status': 'unknown', 'requests': []})
        for status in (True, [], {}, 99):
            self.assertEqual(providers.seerr_projection({'id': 1, 'mediaInfo': {'tmdbId': 1, 'status': status}}, 'movie', 1)['status'], 'unknown')

    def test_seerr_transport_remains_fixed_read_only_and_redacted(self):
        response = MagicMock(status_code=200)
        response.iter_content.return_value = [json.dumps({'id': 45745, 'mediaInfo': {
            'tmdbId': 45745, 'status': 5, 'requests': [{'id': 2, 'status': 2, 'secret': 'PRIVATE'}]}}).encode()]
        session = MagicMock()
        session.get.return_value.__enter__.return_value = response
        with patch.object(requests, 'seerr_token', return_value='test-token'), patch.object(requests.requests, 'Session') as factory:
            factory.return_value.__enter__.return_value = session
            result = requests.seerr_status(Path('.'), self.key)
            self.assertEqual(result, {'configured': True, 'key': self.key, 'status': 'available',
                                     'requests': [{'id': 2, 'status': 'approved'}]})
            self.assertEqual(session.get.call_args.args, ('http://127.0.0.1:15055/api/v1/movie/45745',))
            self.assertFalse(session.get.call_args.kwargs['allow_redirects'])
            self.assertFalse(session.trust_env)
            session.post.assert_not_called()
            response.iter_content.return_value = [b'{"id":45745,"mediaInfo":{"tmdbId":45745,"mediaType":"tv"}}']
            self.assertEqual(requests.seerr_status(Path('.'), self.key)['status'], 'unavailable')


class RequestTransitionTests(unittest.TestCase):
    """Use real SQLite transitions; filesystem ownership is tested separately on Linux."""
    key = 'movie:45745'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'state.sqlite3'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript('''
                CREATE TABLE wanted (key TEXT, scope TEXT, card TEXT, created INTEGER, PRIMARY KEY(key, scope));
                CREATE TABLE request_flow (key TEXT, scope TEXT, state TEXT, message TEXT, attempt TEXT,
                    job_started INTEGER, updated INTEGER, PRIMARY KEY(key, scope));
                INSERT INTO wanted VALUES ('movie:45745', '', '{}', 1);
                CREATE TABLE usenet_transfer (key TEXT PRIMARY KEY, attempt TEXT, job_id TEXT, updated INTEGER);
            ''')
        self.db_patch = patch.object(requests, 'database', side_effect=lambda root: sqlite3.connect(self.path))
        self.db_patch.start()
        self.addCleanup(self.db_patch.stop)
        self.clock = patch.object(requests.time, 'time', return_value=1000)
        self.clock.start()
        self.addCleanup(self.clock.stop)

    def seed(self, state='downloading', started=123, updated=100):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT OR REPLACE INTO request_flow VALUES (?, ?, ?, ?, ?, ?, ?)',
                       (self.key, '', state, '', 'attempt', started, updated))

    def state(self):
        return requests.flow(self.root, self.key, '')[0]

    def test_outage_is_unconfirmed_and_exact_job_can_recover(self):
        self.seed()
        requests.reconcile(self.root, None, set(), worker_ready=False)
        self.assertEqual(self.state(), 'unconfirmed')
        requests.reconcile(self.root, {'key': self.key, 'status': 'importing', 'started': 123}, set())
        self.assertEqual(self.state(), 'importing')

    def test_stale_or_other_jobs_do_not_update_current_attempt(self):
        for job in ({'key': self.key, 'started': 122, 'status': 'complete'},
                    {'key': 'movie:9761', 'started': 123, 'status': 'complete'}):
            self.seed()
            requests.reconcile(self.root, job, set())
            self.assertEqual(self.state(), 'unconfirmed')

    def test_late_indexing_is_not_a_transfer_failure_or_playable(self):
        self.seed()
        job = {'key': self.key, 'started': 123, 'finished': 200, 'status': 'complete'}
        requests.reconcile(self.root, job, set())
        self.assertEqual(self.state(), 'indexing')
        self.assertIn('metadata is still missing', requests.flow(self.root, self.key, '')[1])
        requests.reconcile(self.root, job, {(self.key, '')})
        self.assertEqual(self.state(), 'available')

    def test_explicit_worker_error_is_failed(self):
        self.seed()
        requests.reconcile(self.root, {'key': self.key, 'started': 123, 'status': 'error'}, set())
        self.assertEqual(self.state(), 'failed')

    def test_unconfirmed_submission_requires_explicit_retry(self):
        with patch.object(providers.REVIEWED, 'start', side_effect=HelperUnavailable('secret internal detail')) as start:
            requests.start_reviewed(self.root, self.key, '')
            self.assertEqual(self.state(), 'unconfirmed')
            self.assertNotIn('secret', requests.flow(self.root, self.key, '')[1])
            requests.start_reviewed(self.root, self.key, '')
            start.assert_called_once()

    def test_quality_rejection_never_calls_provider(self):
        with patch.object(providers.REVIEWED, 'start') as start:
            requests.start_reviewed(self.root, self.key, '', {'min': '2160', 'max': 0})
            self.assertEqual(self.state(), 'no_source')
            start.assert_not_called()

    def test_verified_local_import_needs_no_provider(self):
        with patch.object(providers.REVIEWED, 'start') as start:
            requests.reconcile(self.root, None, {(self.key, '')}, worker_ready=False)
            self.assertEqual(self.state(), 'available')
            start.assert_not_called()
        requests.reconcile(self.root, None, set())
        self.assertIsNone(requests.flow(self.root, self.key, ''))

    def test_seerr_approval_does_not_change_no_source(self):
        self.seed('no_source', None)
        providers.seerr_projection({'id': 45745, 'mediaInfo': {'tmdbId': 45745, 'status': 5}}, 'movie', 45745)
        requests.reconcile(self.root, None, set())
        self.assertEqual(self.state(), 'no_source')

    def test_local_episode_does_not_complete_other_scopes(self):
        with closing(sqlite3.connect(self.path)) as db, db:
            for scope in ('', '1', '1:2', '1:3'):
                db.execute('INSERT INTO wanted VALUES (?, ?, ?, ?)', ('tv:123', scope, '{}', 1))
        requests.reconcile(self.root, None, {('tv:123', '1:2')}, worker_ready=False)
        self.assertEqual(requests.flow(self.root, 'tv:123', '1:2')[0], 'available')
        for scope in ('', '1', '1:3'):
            self.assertIsNone(requests.flow(self.root, 'tv:123', scope))


if __name__ == '__main__':
    unittest.main()
