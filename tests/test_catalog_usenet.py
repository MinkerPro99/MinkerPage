"""Catalog/API contract tests. External services and platform locks are isolated.

These tests run on Windows too; Linux socket, ownership and actual media import
remain covered by the existing Linux integration suites.
"""
import json
import os
import sqlite3
import sys
import tempfile
import types
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from flask import Flask, request, jsonify

# Import-only substitute: an unmocked lock operation must fail on Windows.
if os.name == 'nt' and 'fcntl' not in sys.modules:
    fcntl = types.ModuleType('fcntl')
    fcntl.LOCK_EX = 2
    fcntl.LOCK_NB = 4
    def unsupported_lock(*args):
        raise NotImplementedError('POSIX locking requires Linux')
    fcntl.flock = unsupported_lock
    sys.modules['fcntl'] = fcntl

import test_movies_providers  # imports worker with an unusable Unix server on Windows
import movies_usenet_requests as catalog
import movies_requests as state
import movies_usenet as bridge
if os.name == 'nt':
    # This unrelated Linux-only module is never used by these API routes.
    subtitles = types.ModuleType('movies_subtitles')
    def unsupported_subtitles(name):
        raise NotImplementedError('Subtitle filesystem integration requires Linux')
    subtitles.__getattr__ = unsupported_subtitles
    with patch.dict(sys.modules, {'movies_subtitles': subtitles}):
        import private_movies
else:
    import private_movies


class CatalogTests(unittest.TestCase):
    key = 'movie:1234'
    selection = 'a' * 40
    job_id = 'SABnzbd_nzo_example'

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.path = self.root / 'test.sqlite3'
        with closing(sqlite3.connect(self.path)) as db, db:
            db.executescript('''
                CREATE TABLE wanted (key TEXT, scope TEXT, card TEXT, created INTEGER, PRIMARY KEY(key,scope));
                CREATE TABLE request_flow (key TEXT,scope TEXT,state TEXT,message TEXT,attempt TEXT,job_started INTEGER,updated INTEGER,PRIMARY KEY(key,scope));
                CREATE TABLE usenet_transfer (key TEXT PRIMARY KEY,attempt TEXT,job_id TEXT,updated INTEGER);
                CREATE TABLE usenet_selection (id TEXT PRIMARY KEY,key TEXT,expires INTEGER);
                CREATE TABLE results (id TEXT PRIMARY KEY,url TEXT,title TEXT,size INTEGER,expires INTEGER,kind TEXT);
            ''')
        for target, name, value in ((state, 'database', lambda root: sqlite3.connect(self.path)),
                                    (bridge, 'db', lambda root: sqlite3.connect(self.path)),
                                    (state, 'title_card', lambda root,key: {'catalog_key':key,'title':'Example Film','year':'2020','type':'movie'})):
            p = patch.object(target, name, side_effect=value)
            p.start(); self.addCleanup(p.stop)
        p = patch.object(catalog.time, 'time', return_value=1000)
        p.start(); self.addCleanup(p.stop)
        self.app = Flask(__name__)
        @self.app.route('/api/auth/me')
        def who_am_i():
            auth=request.headers.get('Authorization')
            if auth == 'Bearer good':return jsonify(user={'username':'MinkerPro99'})
            if auth == 'Bearer other':return jsonify(user={'username':'Other'})
            return jsonify(error='unauthorized'),401
        self.app.register_blueprint(private_movies.create_movies_blueprint())
        self.client=self.app.test_client()
        self.auth={'Authorization':'Bearer good'}
        p=patch.object(private_movies,'_root',return_value=self.root)
        p.start();self.addCleanup(p.stop)

    def select(self, key=None, expires=1600):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT OR REPLACE INTO usenet_selection VALUES (?,?,?)', (self.selection,key or self.key,expires))

    def seed(self, status='downloading', job=None):
        state.add(self.root,self.key)
        state._set(self.root,self.key,'',status,'','attempt')
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute('INSERT OR REPLACE INTO usenet_transfer VALUES (?,?,?,?)', (self.key,'attempt',job or self.job_id,100))

    def current(self):return state.flow(self.root,self.key,'')[0]

    def test_auth_and_exact_payloads(self):
        endpoints=[('/requests/usenet/search',{'key':self.key,'quality':{'min':'1080','max':0}}),
                   ('/requests/usenet/download',{'key':self.key,'id':self.selection,'confirm':True})]
        with patch.object(catalog,'search') as search,patch.object(catalog,'submit') as submit:
            for route,body in endpoints:
                url='/api/movies'+route
                self.assertEqual(self.client.post(url,json=body).status_code,401)
                self.assertEqual(self.client.post(url,json=body,headers={'Authorization':'Bearer other'}).status_code,403)
                self.client.post('/api/movies/session',headers=self.auth)
                self.assertEqual(self.client.post(url,json=body).status_code,401)
                self.assertEqual(self.client.post(url,json={**body,'url':'https://evil.example'},headers=self.auth).status_code,400)
            self.assertEqual(self.client.post('/api/movies/requests/usenet/download',json={'key':self.key,'id':self.selection,'confirm':False},headers=self.auth).status_code,400)
            search.assert_not_called();submit.assert_not_called()

    def test_search_filters_quality_year_title_and_never_downloads(self):
        rows=[{'id':format(n,'040x'),'title':title,'size':size,'age':'1d','type':'movie'} for n,(title,size) in enumerate([
            ('Example.Film.2020.1080p.WEB',1000),('Example.Film.2021.1080p',1000),
            ('Other.Film.2020.1080p',1000),('Example.Film.2020.720p',1000),
            ('Example.Film.2020.2160p',3*bridge.GIB)])]
        with patch.object(bridge,'search',return_value={'items':rows,'maxSize':bridge.MAX_QUEUE_SIZE}) as search,patch.object(bridge,'enqueue') as enqueue:
            out=catalog.search(self.root,self.key,{'min':'1080','max':2})
            self.assertEqual(len(out['items']),1)
            search.assert_called_once_with(self.root,'Example Film 2020','movie')
            enqueue.assert_not_called()
            self.assertIsNone(state.flow(self.root,self.key,''))

    def test_authenticated_http_search_then_select_tracks_request(self):
        row={'id':self.selection,'title':'Example.Film.2020.1080p.WEB','size':1000,'age':'1d','type':'movie'}
        with patch.object(bridge,'search',return_value={'items':[row],'maxSize':bridge.MAX_QUEUE_SIZE}),patch.object(catalog.screenroom_open,'request',return_value={'job':None}),patch.object(bridge,'enqueue',return_value={'jobIds':[self.job_id]}) as enqueue:
            response=self.client.post('/api/movies/requests/usenet/search',headers=self.auth,json={'key':self.key,'quality':{'min':'1080','max':0}})
            self.assertEqual(response.status_code,200,response.data)
            self.assertEqual(response.json['items'][0]['id'],self.selection)
            enqueue.assert_not_called()
            response=self.client.post('/api/movies/requests/usenet/download',headers=self.auth,json={'key':self.key,'id':self.selection,'confirm':True})
            self.assertEqual(response.status_code,200,response.data)
            self.assertEqual(response.json['requests'][0]['status'],'queued')
            self.assertEqual(response.json['requests'][0]['provider'],'usenet')

    def test_wrong_identity_expired_and_replayed_selection_cannot_submit(self):
        with patch.object(bridge,'enqueue') as enqueue:
            for key,expires in [('movie:9999',1600),(self.key,999)]:
                self.select(key,expires)
                with self.assertRaises(ValueError):catalog.submit(self.root,self.key,self.selection)
            enqueue.assert_not_called()

    def test_submit_persists_exact_job_and_prevents_duplicates(self):
        self.select()
        with patch.object(catalog.screenroom_open,'request',return_value={'job':None}),patch.object(bridge,'enqueue',return_value={'jobIds':[self.job_id]}) as enqueue:
            catalog.submit(self.root,self.key,self.selection)
            self.assertEqual(self.current(),'queued')
            enqueue.assert_called_once_with(self.root,self.selection,require_import=True)
            self.select()
            with self.assertRaises(ValueError):catalog.submit(self.root,self.key,self.selection)
            self.assertEqual(enqueue.call_count,1)
        with closing(sqlite3.connect(self.path)) as db:
            self.assertEqual(db.execute('SELECT job_id FROM usenet_transfer').fetchone()[0],self.job_id)
        self.assertEqual(state.rows(self.root)[0]['provider'],'usenet')

    def test_unknown_submission_cannot_retry_or_switch_to_reviewed(self):
        self.select()
        with patch.object(catalog.screenroom_open,'request',return_value={'job':None}),patch.object(bridge,'enqueue',side_effect=bridge.SubmissionUnconfirmed('PRIVATE')) as enqueue:
            catalog.submit(self.root,self.key,self.selection)
            self.assertEqual(self.current(),'unconfirmed')
            self.assertNotIn('PRIVATE',state.flow(self.root,self.key,'')[1])
            self.select()
            with self.assertRaises(ValueError):catalog.submit(self.root,self.key,self.selection)
            state.start_reviewed(self.root,self.key,'',retry=True)
            self.assertEqual(enqueue.call_count,1)

    def test_old_helper_or_busy_worker_blocks_without_success_claim(self):
        self.select()
        with patch.object(catalog.screenroom_open,'request',return_value={'job':{'status':'importing'}}),patch.object(bridge,'enqueue') as enqueue:
            catalog.submit(self.root,self.key,self.selection)
            self.assertEqual(self.current(),'blocked');enqueue.assert_not_called()

    def test_exact_history_not_recent_or_other_jobs(self):
        self.seed()
        calls=[]
        def sab(token,mode,fields,**kwargs):
            calls.append((mode,fields))
            return {mode:{'slots':[] if mode=='queue' else [{'nzo_id':'SABnzbd_nzo_other','status':'Completed'},{'nzo_id':self.job_id,'status':'Failed'}]}}
        with patch.object(bridge,'config',return_value=('test',set())),patch.object(bridge,'sab',side_effect=sab),patch.object(catalog.helper,'request',return_value={'id':self.job_id,'status':'waiting'}):
            catalog.reconcile(self.root)
        self.assertEqual(self.current(),'failed')
        self.assertEqual(calls,[('queue',{'nzo_ids':self.job_id}),('history',{'nzo_ids':self.job_id,'limit':1})])

    def test_missing_queue_entry_is_not_success(self):
        self.assertEqual(catalog.observed_state(None,None,'waiting')[0],'unconfirmed')
        self.assertEqual(catalog.observed_state(None,{'status':'Completed'},'waiting')[0],'importing')
        self.assertEqual(catalog.observed_state(None,{'status':'Completed'},'untracked')[0],'held')
        self.assertEqual(catalog.observed_state(None,None,'imported')[0],'indexing')
        self.assertEqual(catalog.observed_state(None,None,'held')[0],'held')
        self.assertEqual(catalog.observed_state(None,{'status':'Failed'},None)[0],'failed')
        self.assertEqual(catalog.observed_state(None,{'status':'Completed'},None)[0],'unconfirmed')
        self.assertEqual(catalog.observed_state({'status':'mystery'},None,'waiting')[0],'unconfirmed')

    def test_bridge_submission_is_consumed_even_if_response_is_lost(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('INSERT INTO results VALUES (?,?,?,?,?,?)',(self.selection,'https://index.example/file','Example',1000,1600,'movie'))
        calls=[]
        def sab(token,mode,fields=None,nzb=None):
            calls.append(mode)
            if mode=='queue':return {'queue':{'slots':[]}}
            if mode=='get_scripts':return {'scripts':['screenroom-complete.py']}
            if mode=='addfile':raise bridge.BridgeError('lost response')
            raise AssertionError(mode)
        with patch.object(bridge,'config',return_value=('test',{'index.example'})),patch.object(bridge.fcntl,'flock'),patch.object(bridge.shutil,'disk_usage',return_value=types.SimpleNamespace(free=100*bridge.GIB)),patch.object(bridge,'sab',side_effect=sab),patch.object(bridge.movies_helper_client,'request',return_value={'autoImport':True,'importTracking':True}),patch.object(bridge,'fetch_nzb',return_value=(b'synthetic nzb',1000)):
            with self.assertRaises(bridge.SubmissionUnconfirmed):bridge.enqueue(self.root,self.selection,require_import=True)
            with self.assertRaises(bridge.BridgeError):bridge.enqueue(self.root,self.selection,require_import=True)
        self.assertEqual(calls.count('addfile'),1)

    def test_bridge_uses_completion_script_and_tracks_exact_job(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('INSERT INTO results VALUES (?,?,?,?,?,?)',(self.selection,'https://index.example/file','Example',1000,1600,'movie'))
        calls=[]
        def sab(token,mode,fields=None,nzb=None):
            calls.append((mode,fields))
            if mode=='queue':return {'queue':{'slots':[]}}
            if mode=='get_scripts':return {'scripts':['screenroom-complete.py']}
            if mode=='addfile':return {'status':True,'nzo_ids':[self.job_id]}
            raise AssertionError(mode)
        with patch.object(bridge,'config',return_value=('test',{'index.example'})),patch.object(bridge.fcntl,'flock'),patch.object(bridge.shutil,'disk_usage',return_value=types.SimpleNamespace(free=100*bridge.GIB)),patch.object(bridge,'sab',side_effect=sab),patch.object(bridge.movies_helper_client,'request',return_value={'autoImport':True,'importTracking':True}) as helper,patch.object(bridge,'fetch_nzb',return_value=(b'synthetic nzb',1000)):
            out=bridge.enqueue(self.root,self.selection,require_import=True)
            self.assertEqual(out['jobIds'],[self.job_id])
            self.assertEqual(calls[-1][1]['script'],'screenroom-complete.py')
            helper.assert_called_with('POST','/track',{'ids':[self.job_id],'kind':'movie','confirm':True})

    def test_reviewed_reconciler_does_not_override_usenet(self):
        self.seed('queued')
        state.reconcile(self.root,None,set(),worker_ready=False)
        self.assertEqual(self.current(),'queued')
        state.reconcile(self.root,None,{(self.key,'')},worker_ready=False)
        self.assertEqual(self.current(),'available')

    def test_interrupted_submission_becomes_unconfirmed_without_retry(self):
        self.seed('starting')
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('UPDATE usenet_transfer SET job_id=NULL,updated=950')
        with patch.object(bridge,'sab') as sab,patch.object(bridge,'enqueue') as enqueue:
            catalog.reconcile(self.root)
            self.assertEqual(self.current(),'starting')
            with closing(sqlite3.connect(self.path)) as db,db:
                db.execute('UPDATE usenet_transfer SET updated=100')
            catalog.reconcile(self.root)
            self.assertEqual(self.current(),'unconfirmed')
            sab.assert_not_called();enqueue.assert_not_called()

    def test_status_outage_recovers_using_same_job(self):
        self.seed()
        with patch.object(bridge,'config',side_effect=bridge.BridgeError('PRIVATE')):
            catalog.reconcile(self.root)
        self.assertEqual(self.current(),'unconfirmed')
        with closing(sqlite3.connect(self.path)) as db,db:db.execute('UPDATE usenet_transfer SET updated=100')
        with patch.object(bridge,'config',return_value=('test',set())),patch.object(bridge,'sab',return_value={'queue':{'slots':[{'nzo_id':self.job_id,'status':'Downloading'}]}}),patch.object(catalog.helper,'request',return_value={'id':self.job_id,'status':'waiting'}):
            catalog.reconcile(self.root)
        self.assertEqual(self.current(),'downloading')

    def test_enqueue_refuses_old_helper_before_fetch_or_submission(self):
        with closing(sqlite3.connect(self.path)) as db,db:
            db.execute('INSERT INTO results VALUES (?,?,?,?,?,?)',(self.selection,'https://index.example/file','Example',1000,1600,'movie'))
        with patch.object(bridge,'config',return_value=('test',{'index.example'})),patch.object(bridge.fcntl,'flock'),patch.object(bridge.shutil,'disk_usage',return_value=types.SimpleNamespace(free=100*bridge.GIB)),patch.object(bridge,'sab',return_value={'queue':{'slots':[]}}) as sab,patch.object(bridge.movies_helper_client,'request',return_value={'autoImport':True}),patch.object(bridge,'fetch_nzb') as fetch:
            with self.assertRaises(bridge.BridgeError):bridge.enqueue(self.root,self.selection,require_import=True)
            self.assertEqual(sab.call_count,1);fetch.assert_not_called()

    def test_tv_and_arbitrary_urls_are_rejected(self):
        for key in ('tv:123','https://example.org','movie:0'):
            with self.assertRaises(ValueError):catalog.search(self.root,key)


if __name__=='__main__':unittest.main()
