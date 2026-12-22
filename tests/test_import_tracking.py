"""Exact helper status endpoint: read-only, bounded, and no path disclosure."""
import json
import os
import socketserver
import tempfile
import threading
import types
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

if hasattr(socketserver, 'UnixStreamServer'):
    import screenroom_helper as helper
else:
    with patch.object(socketserver, 'UnixStreamServer', object, create=True):
        import screenroom_helper as helper


class ImportTrackingTests(unittest.TestCase):
    key='SABnzbd_nzo_example'

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.worker=helper.Helper.__new__(helper.Helper)
        self.worker.tracked=Path(self.temp.name)
        self.worker.import_lock=threading.Lock()

    def test_path_traversal_rejected_before_read(self):
        for value in ('../private','SABnzbd_nzo_a/../../private','https://example.org',None):
            with self.assertRaises(helper.Refused):self.worker.tracked_import(value)

    def test_http_route_reads_only_exact_import(self):
        handler=helper.Handler.__new__(helper.Handler)
        worker=Mock()
        worker.tracked_import.return_value={'id':self.key,'status':'waiting','libraryIds':[]}
        handler.server=types.SimpleNamespace(helper=worker)
        handler.answer=Mock()
        handler.path='/imports/'+self.key
        handler.do_GET()
        worker.tracked_import.assert_called_once_with(self.key)
        handler.answer.assert_called_once_with(worker.tracked_import.return_value)
        worker.track.assert_not_called();worker.import_job.assert_not_called()

    def test_http_invalid_route_does_not_touch_helper(self):
        handler=helper.Handler.__new__(helper.Handler)
        handler.server=types.SimpleNamespace(helper=Mock())
        handler.answer=Mock()
        handler.path='/imports/../private'
        handler.do_GET()
        handler.answer.assert_called_once_with({'error':'Not found'},404)
        handler.server.helper.tracked_import.assert_not_called()

    @unittest.skipUnless(hasattr(os,'O_NOFOLLOW') and hasattr(os,'O_NONBLOCK'), 'Requires POSIX file flags')
    def test_status_is_allowlisted_and_unknown_job_is_not_success(self):
        self.assertEqual(self.worker.tracked_import(self.key)['status'],'untracked')
        path=self.worker.tracked/(self.key+'.json')
        path.write_text(json.dumps({'status':'imported','libraryIds':['local-'+'a'*32,'../../private'],
                                    'output':'PRIVATE PATH','message':'PRIVATE DETAIL','kind':'movie'}))
        self.assertEqual(self.worker.tracked_import(self.key),{'id':self.key,'status':'imported','libraryIds':['local-'+'a'*32]})

    @unittest.skipUnless(hasattr(os,'O_NOFOLLOW') and hasattr(os,'O_NONBLOCK'), 'Requires POSIX file flags')
    def test_malformed_and_oversized_status_fail_closed(self):
        path=self.worker.tracked/(self.key+'.json')
        for value in ('[]','not json','x'*8193,'{"status":"complete"}','{"status":"imported","libraryIds":{}}'):
            path.write_text(value)
            with self.assertRaises(helper.Refused):self.worker.tracked_import(self.key)

    @unittest.skipUnless(hasattr(os,'O_NOFOLLOW') and hasattr(os,'O_NONBLOCK'), 'Requires POSIX file flags')
    def test_symlink_status_is_rejected(self):
        target=self.worker.tracked/'target.json'
        target.write_text('{"status":"imported"}')
        (self.worker.tracked/(self.key+'.json')).symlink_to(target)
        with self.assertRaises(helper.Refused):self.worker.tracked_import(self.key)


if __name__=='__main__':unittest.main()
