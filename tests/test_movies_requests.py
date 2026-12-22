import json,os,tempfile,unittest
from pathlib import Path
from contextlib import closing
from unittest.mock import patch,MagicMock
from flask import Flask,request,jsonify
import movies_requests as r
import movies_tmdb_catalog as catalog
import private_movies as m

class RequestsTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
        self.env=patch.dict(os.environ,{'MINKER_MOVIES_DIR':str(self.root)})
        self.env.start()
        self.app=Flask(__name__)
        @self.app.route('/api/auth/me')
        def who_am_i():return jsonify(user={'username':'MinkerPro99' if request.headers.get('Authorization')=='Bearer good' else 'Other'})
        self.app.register_blueprint(m.create_movies_blueprint())
        self.client=self.app.test_client()
        self.good={'Authorization':'Bearer good'}
        self.bad={'Authorization':'Bearer bad'}
        self.key='movie:45745'
        with closing(catalog.database(self.root)) as c,c:
            for key,kind,title in [(self.key,'movie','Sintel'),('tv:123','tv','Example series')]:
                card={'catalog_key':key,'id':'catalog-'+key.replace(':','-'),'title':title,'type':'movie' if kind=='movie' else 'series','stored':False}
                c.execute('INSERT INTO titles VALUES (?,?,?)',(key,json.dumps(card),1))
    def tearDown(self):
        self.env.stop();self.temp.cleanup()
    def signin(self):self.client.post('/api/movies/session',headers=self.good)
    def post(self,body,headers=None):return self.client.post('/api/movies/requests',json=body,headers=self.good if headers is None else headers)
    def test_owner_only_get_and_write(self):
        self.assertEqual(self.client.get('/api/movies/requests').status_code,401)
        self.assertEqual(self.post({'key':self.key,'confirm':True},{}).status_code,401)
        self.assertEqual(self.post({'key':self.key,'confirm':True},self.bad).status_code,403)
        self.signin()
        self.assertEqual(self.client.get('/api/movies/requests').status_code,200)
        self.assertEqual(self.post({'key':self.key,'confirm':True},{}).status_code,401)
    def test_idempotence_and_no_acquisition(self):
        self.signin()
        with patch.object(m.screenroom_open,'request') as transfer,patch.object(m.movies_usenet,'request',create=True) as usenet,patch.object(r,'seerr_status') as seerr:
            for _ in range(2):
                d=self.post({'key':self.key,'confirm':True})
                self.assertEqual(d.status_code,200)
                self.assertEqual(len(d.json['requests']),1)
            self.assertEqual(self.client.get('/api/movies/requests').json['requests'][0]['key'],self.key)
            self.assertEqual(self.client.delete('/api/movies/requests',headers=self.good,json={'key':self.key,'confirm':True}).json['requests'],[])
            transfer.assert_not_called();usenet.assert_not_called();seerr.assert_not_called()
    def test_scopes_and_invalid_identity(self):
        for bad in [{'key':'https://example.org','confirm':True},{'key':self.key,'confirm':True,'url':'x'},{'key':self.key,'confirm':False},{'key':self.key,'season':1,'confirm':True},{'key':'tv:123','episode':2,'confirm':True},{'key':'tv:123','season':True,'confirm':True}]:
            self.assertEqual(self.post(bad).status_code,400)
        self.assertEqual(self.post({'key':'movie:999999','confirm':True}).status_code,404)
        self.assertEqual(self.post({'key':'tv:123','season':1,'episode':2,'confirm':True}).json['requests'][0]['scope'],'1:2')
        self.assertEqual(len(self.post({'key':'tv:123','season':2,'confirm':True}).json['requests']),2)
    def test_seerr_no_token_and_fixed_read_only_redacted(self):
        self.signin()
        self.assertEqual(self.client.get('/api/movies/seerr/status?key='+self.key).json['configured'],False)
        t=self.root/'seerr-token.txt';t.write_text('a'*32);t.chmod(0o600)
        resp=MagicMock();resp.status_code=200
        resp.iter_content.return_value=[json.dumps({'id':45745,'mediaInfo':{'tmdbId':45745,'status':5,'requests':[{'id':1,'status':2,'requestedBy':{'jellyfinAuthToken':'SECRET'}}]}}).encode()]
        sess=MagicMock();sess.get.return_value.__enter__.return_value=resp
        with patch.object(r.requests,'Session') as session:
            session.return_value.__enter__.return_value=sess
            d=self.client.get('/api/movies/seerr/status?key='+self.key).json
            self.assertEqual(d,{'configured':True,'key':self.key,'status':'available','requests':[{'id':1,'status':'approved'}]})
            self.assertEqual(sess.get.call_args.args[0],'http://127.0.0.1:15055/api/v1/movie/45745')
            self.assertFalse(sess.get.call_args.kwargs['allow_redirects']);sess.post.assert_not_called()
            self.assertEqual(self.client.get('/api/movies/seerr/status?key='+self.key+'&url=https://example.org').status_code,400)
            self.assertEqual(self.client.get('/api/movies/seerr/status?key=tv:123').json['status'],'unavailable')
    def test_episode_endpoint_validation(self):
        self.assertEqual(self.client.get('/api/movies/series?key=tv:123').status_code,401)
        self.signin()
        with patch.object(m.movies_episodes,'episodes',return_value={'key':'tv:123','season':1,'episodes':[]}) as ep:
            self.assertEqual(self.client.get('/api/movies/series?key=movie:123').status_code,400)
            self.assertEqual(self.client.get('/api/movies/series?key=tv:123&season=-1').status_code,400)
            self.assertEqual(self.client.get('/api/movies/series?key=tv:123&season=1&season=2').status_code,400)
            self.assertEqual(self.client.get('/api/movies/series?key=tv:123&season=1').status_code,200)
            ep.assert_called_once_with(self.root,'tv:123',1)

    def test_playback_requires_owned_local_file(self):
        self.signin()
        folder=self.root/'library'/'movies'
        folder.mkdir(parents=True);(folder/'Sintel.webm').write_bytes(b'video')
        identifier=next(k for k in m._library(self.root) if k.startswith('local-'))
        self.assertEqual(self.client.post('/api/movies/playback',json={'id':identifier,'position':12,'duration':20}).status_code,401)
        self.assertEqual(self.client.post('/api/movies/playback',headers=self.good,json={'id':'local-'+'f'*32,'position':12,'duration':20}).status_code,404)
        d=self.client.post('/api/movies/playback',headers=self.good,json={'id':identifier,'position':12,'duration':20})
        self.assertEqual(d.status_code,200);self.assertEqual(d.json['history']['resumePosition'],12)
        self.assertEqual(self.client.get('/api/movies/playback').json['history'][0]['id'],identifier)
        self.assertEqual(self.client.post('/api/movies/playback',headers=self.good,json={'id':identifier,'position':21,'duration':20}).status_code,400)

    def test_subtitle_endpoints_private_and_exact(self):
        self.signin()
        folder=self.root/'library'/'movies'
        folder.mkdir(parents=True)
        (folder/'Sintel.webm').write_bytes(b'video')
        (folder/'Sintel.en.srt').write_text('1\n00:00:00,000 --> 00:00:01,000\nTest caption\n')
        identifier=next(k for k in m._library(self.root) if k.startswith('local-'))
        path='/api/movies/items/'+identifier+'/subtitles'
        other=self.app.test_client()
        self.assertEqual(other.get(path).status_code,401)
        d=self.client.get(path); self.assertEqual(d.status_code,200)
        track=d.json['tracks'][0];self.assertEqual(track['language'],'en')
        v=self.client.get(path+'/'+track['id']);self.assertEqual(v.status_code,200);self.assertTrue(v.data.startswith(b'WEBVTT'));self.assertIn(b'Test caption',v.data)
        self.assertEqual(other.get(path+'/'+track['id']).status_code,401)
        self.assertEqual(self.client.get(path+'/sub-'+'f'*32).status_code,404)

    def test_seerr_token_accepts_punctuation_not_header_injection(self):
        p=self.root/'seerr-token.txt'
        token='A'*65+'+/='
        p.write_text(token+'\n');p.chmod(0o600)
        self.assertEqual(len(token),68)
        self.assertEqual(r.seerr_token(self.root),token)
        p.write_text('A'*20+'\nX-Injected: bad')
        self.assertEqual(r.seerr_token(self.root),'')
        p.write_text('A'*20+' bad')
        self.assertEqual(r.seerr_token(self.root),'')
        p.write_text(token);p.chmod(0o644)
        self.assertEqual(r.seerr_token(self.root),'')

    def test_request_runs_verified_source_and_status_updates(self):
        self.signin()
        with patch.object(m.screenroom_open,'request',side_effect=[{'job':None},{'job':{'key':self.key,'status':'downloading','started':123}}]) as worker:
            out=self.post({'key':self.key,'confirm':True,'acquire':True})
            self.assertEqual(out.status_code,200);self.assertEqual(out.json['requests'][0]['status'],'downloading')
            self.assertEqual(worker.call_count,2);self.assertEqual(worker.call_args.args,('POST','/start',{'key':self.key,'confirm':True}))
            again=self.post({'key':self.key,'confirm':True,'acquire':True})
            self.assertEqual(again.json['requests'][0]['status'],'downloading');self.assertEqual(worker.call_count,2)
        r.reconcile(self.root,{'key':self.key,'status':'importing','started':123},set())
        self.assertEqual(r.rows(self.root)[0]['status'],'importing')
        r.reconcile(self.root,{'key':self.key,'status':'complete','started':123},set())
        self.assertEqual(r.rows(self.root)[0]['status'],'indexing')
        r.reconcile(self.root,{'key':self.key,'status':'complete','started':123},{(self.key,'')})
        self.assertEqual(r.rows(self.root)[0]['status'],'available')
    def test_unknown_or_quality_mismatch_never_acquires(self):
        self.signin()
        with patch.object(m.screenroom_open,'request') as worker:
            a=self.post({'key':'tv:123','season':1,'episode':2,'confirm':True,'acquire':True})
            self.assertEqual(a.json['requests'][0]['status'],'no_source')
            a=self.post({'key':self.key,'confirm':True,'acquire':True,'quality':{'min':'2160','max':0}})
            self.assertEqual(next(x for x in a.json['requests'] if x['key']==self.key)['status'],'no_source')
            self.assertEqual(self.post({'key':self.key,'confirm':True,'acquire':True,'quality':{'min':'1080','max':-1}}).status_code,400)
            worker.assert_not_called()
    def test_no_duplicate_or_unconfirmed_retry(self):
        self.signin()
        with patch.object(m.screenroom_open,'request',return_value={'job':{'key':'movie:9761','status':'downloading','started':123}}) as worker:
            a=self.post({'key':self.key,'confirm':True,'acquire':True})
            self.assertEqual(a.json['requests'][0]['status'],'blocked');self.assertEqual(worker.call_count,1)
            self.post({'key':self.key,'confirm':True,'acquire':True});self.assertEqual(worker.call_count,1)
        with patch.object(m.screenroom_open,'request',side_effect=[{'job':None},{'job':{'key':self.key,'status':'downloading','started':124}}]):
            a=self.post({'key':self.key,'confirm':True,'acquire':True,'retry':True})
            self.assertEqual(a.json['requests'][0]['status'],'downloading')

    def test_completed_request_notifies_only_existing_local_indexers_once(self):
        self.signin()
        with patch.object(m.screenroom_open,'request',side_effect=[{'job':None},{'job':{'key':self.key,'status':'downloading','started':123}}]):
            self.post({'key':self.key,'confirm':True,'acquire':True})
        job={'key':self.key,'status':'complete','started':123}
        token=self.root/'jellyfin-token.txt';token.write_text('a'*32);token.chmod(0o600)
        token=self.root/'seerr-token.txt';token.write_text('b'*68);token.chmod(0o600)
        sess=MagicMock();sess.post.return_value.__enter__.return_value.status_code=204
        with patch.object(r.requests,'Session') as mock:
            mock.return_value.__enter__.return_value=sess
            r.notify_index(self.root,job,False,False);sess.post.assert_not_called()
            r.notify_index(self.root,job,True,False);r.notify_index(self.root,job,True,False)
            self.assertEqual(sess.post.call_count,1)
            self.assertEqual(sess.post.call_args.args[0],'http://127.0.0.1:18096/Library/Media/Updated')
            self.assertEqual(sess.post.call_args.kwargs['json'],{'Updates':[{'Path':'/media/movies/Sintel (2010) [tmdbid-45745]/Sintel (2010) [tmdbid-45745].webm'}]})
            r.notify_index(self.root,job,True,True);r.notify_index(self.root,job,True,True)
            self.assertEqual(sess.post.call_count,2)
            self.assertEqual(sess.post.call_args.args[0],'http://127.0.0.1:15055/api/v1/settings/jellyfin/sync')
            self.assertEqual(sess.post.call_args.kwargs['json'],{'start':True,'cancel':False})
            r.notify_index(self.root,{'key':'movie:9999','status':'complete','started':123},True,True)
            self.assertEqual(sess.post.call_count,2)

    def test_missing_registration_not_an_indexer_rejection(self):
        key='movie:9532'
        with closing(catalog.database(self.root)) as c,c:
            c.execute('INSERT INTO titles VALUES (?,?,?)',(key,json.dumps({'catalog_key':key,'id':'catalog-movie-9532','title':'Final Destination','year':'2000','type':'movie'}),1))
        self.signin()
        with patch.object(m.screenroom_open,'request') as worker,patch.object(r.requests,'Session') as http:
            a=self.post({'key':key,'confirm':True,'acquire':True})
            self.assertEqual(a.status_code,200)
            row=a.json['requests'][0]
            self.assertEqual(row['reason'],'source_not_registered')
            self.assertIn('This request did not submit a download',row['message'])
            self.assertEqual(self.client.get('/api/movies/requests').json['requests'][0]['reason'],'source_not_registered')
            b=self.post({'key':self.key,'confirm':True,'acquire':True,'quality':{'min':'2160','max':0}})
            mismatch=next(x for x in b.json['requests'] if x['key']==self.key)
            self.assertEqual(mismatch['reason'],'quality_mismatch')
            self.assertIn('resolution or file-size',mismatch['message'])
            worker.assert_not_called();http.assert_not_called()

    def test_newly_registered_source_with_old_worker_has_clear_blocker(self):
        self.signin()
        with patch.object(m.screenroom_open,'request',return_value={'job':None,'sources':['movie:45745']}) as worker:
            a=self.post({'key':'movie:20529','confirm':True,'acquire':True})
            self.assertEqual(a.status_code,200)
            row=a.json['requests'][0]
            self.assertEqual(row['status'],'blocked')
            self.assertIn('registry update',row['message'])
            worker.assert_called_once_with('GET','/status')
