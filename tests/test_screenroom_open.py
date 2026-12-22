import email.message,io,json,os,pathlib,subprocess,tempfile,time,unittest
from unittest.mock import Mock, patch
from flask import Flask,request,jsonify
import screenroom_open as o
import private_movies as m
from screenroom_helper import Helper

class Response(io.BytesIO):
    status=200
    def __init__(self,body,declared,mime='video/webm'):
        super().__init__(body);self.headers=email.message.Message();self.headers['Content-Type']=mime;self.headers['Content-Length']=str(declared)

class OpenDownloads(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();root=pathlib.Path(self.temp.name)
        self.media=root/'media';self.state=root/'state';self.staging=root/'staging';self.helper_state=root/'helper'
        for p in (self.media,self.state,self.staging,self.helper_state,self.staging/'.screenroom-completed'):
            p.mkdir()
        self.worker=o.Downloader(self.media,self.state,self.staging,self.helper_state)
    def tearDown(self):self.temp.cleanup()
    def test_only_reviewed_source_ids(self):
        self.assertIsNone(o.source_info('movie:1'));self.assertIsNone(o.source_info('https://example.com/movie.webm'))
        self.assertNotIn('url',o.source_info('movie:45745'));self.assertEqual(o.source_info('movie:45745')['resolution'],'1080p')
        with self.assertRaises(o.Refused):self.worker.start('movie:1')
    def test_confirm_owner_and_no_arbitrary_source(self):
        with patch.dict(os.environ,{'MINKER_MOVIES_DIR':self.temp.name}):
            app=Flask(__name__)
            @app.route('/api/auth/me')
            def who_am_i():return jsonify(user={'username':'MinkerPro99' if request.headers.get('Authorization')=='Bearer good' else 'Other'})
            app.register_blueprint(m.create_movies_blueprint());c=app.test_client()
            with patch.object(o,'request') as req:
                self.assertEqual(c.post('/api/movies/open/download',json={'key':'movie:45745','confirm':True}).status_code,401)
                self.assertEqual(c.post('/api/movies/open/download',headers={'Authorization':'Bearer bad'},json={'key':'movie:45745','confirm':True}).status_code,403)
                self.assertEqual(c.post('/api/movies/open/download',headers={'Authorization':'Bearer good'},json={'key':'movie:45745'}).status_code,400)
                self.assertEqual(c.post('/api/movies/open/download',headers={'Authorization':'Bearer good'},json={'key':'movie:123','confirm':True}).status_code,404)
                self.assertEqual(c.post('/api/movies/open/download',headers={'Authorization':'Bearer good'},json={'key':'movie:45745','confirm':True,'url':'https://example.org/video.webm'}).status_code,400)
                req.assert_not_called();req.return_value={'job':{'status':'downloading'}}
                self.assertEqual(c.post('/api/movies/open/download',headers={'Authorization':'Bearer good'},json={'key':'movie:45745','confirm':True}).status_code,202)
                req.assert_called_once_with('POST','/start',{'key':'movie:45745','confirm':True})
    def test_partial_not_imported(self):
        key='movie:45745';folder=self.staging/o.canonical(key);folder.mkdir();self.worker.job={'key':key,'status':'downloading'}
        with patch.object(o,'open_source',return_value=Response(b'x',o.SOURCES[key]['size'])),patch.object(o,'helper_request') as helper:
            self.worker.run(key,folder,self.staging/'.screenroom-completed')
        self.assertEqual(self.worker.status()['status'],'error');self.assertFalse(list(folder.iterdir()));helper.assert_not_called()
    def test_e2e_real_helper_synthetic_hd(self):
        key='movie:45745';folder=self.staging/o.canonical(key);folder.mkdir();self.worker.job={'key':key,'status':'downloading'}
        generated=self.state/'synthetic.webm'
        subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','color=black:s=1920x1080:r=1','-t','1','-c:v','libvpx','-threads','1',str(generated)],check=True)
        data=generated.read_bytes()
        with patch('screenroom_helper.threading.Thread.start'):
            helper=Helper(self.media,self.helper_state,self.staging)
        def request(method,route,payload=None):
            self.assertEqual((method,route),('POST','/track'));return helper.track(payload['ids'],payload['kind'])
        def tick(_):
            for marker in (self.staging/'.screenroom-completed').glob('*.json'):os.utime(marker,(time.time()-8,time.time()-8))
            helper.check_imports()
        # Do not patch the shared time module: subprocess timers use it too.
        clock=Mock(wraps=time);clock.sleep.side_effect=tick
        with patch.dict(o.SOURCES[key],{'size':len(data)}),patch.object(o,'open_source',return_value=Response(data,len(data))),patch.object(o,'helper_request',side_effect=request),patch.object(o,'time',clock),patch('screenroom_helper.shutil.which',return_value=None):
            self.worker.run(key,folder,self.staging/'.screenroom-completed')
        self.assertEqual(self.worker.status()['status'],'complete')
        base=o.canonical(key);target=self.media/'movies'/base/(base+'.webm');self.assertEqual(target.read_bytes(),data)
        self.assertIn('[tmdbid-45745]',target.name);self.assertFalse(list(folder.iterdir()))

    def test_verified_import_matches_catalog_while_jellyfin_scans(self):
        root=pathlib.Path(self.temp.name);key='movie:45745';base=o.canonical(key)
        target=root/'library'/'movies'/base/(base+'.webm');target.parent.mkdir(parents=True);target.write_bytes(b'123')
        with patch.dict(os.environ,{'MINKER_MOVIES_DIR':str(root)}),patch.dict(o.SOURCES[key],{'size':3}),patch.object(o,'request',return_value={'job':{'key':key,'status':'complete'}}),patch.object(m.movies_jellyfin,'snapshot',return_value=({},'ready')),patch.object(m.movies_helper_client,'request',return_value={'width':1920,'height':818,'duration':888}):
            app=Flask(__name__)
            @app.route('/api/auth/me')
            def who_am_i():return jsonify(user={'username':'MinkerPro99'})
            app.register_blueprint(m.create_movies_blueprint());c=app.test_client();c.post('/api/movies/session',headers={'Authorization':'Bearer good'})
            r=c.get('/api/movies/library');self.assertEqual(r.status_code,200)
            local=[i for i in r.json['items'] if i['id'].startswith('local-')][0]
            self.assertEqual(local['catalog_key'],key);self.assertEqual(local['resolution'],'1920×818');self.assertEqual(r.json['jellyfin']['matched'],0)

    def test_expand_reviewed_catalog_and_legacy_service(self):
        import movies_tmdb_catalog as c
        root=pathlib.Path(self.temp.name);token=root/'tmdb-token.txt';token.write_text('x'*32);token.chmod(0o600)
        def api(_token,route,params):
            if route=='/configuration':return {'images':{'secure_base_url':c.IMAGE}}
            key='movie:'+route.rsplit('/',1)[-1];source=o.SOURCES[key]
            return {'id':int(key.split(':')[1]),'title':source['title'],'release_date':str(source['year'])+'-01-01','poster_path':'/poster.jpg'}
        with patch.object(c,'api',side_effect=api):
            result=c.reviewed(root,'',1,o.SOURCES)
            self.assertEqual(result['total'],9);self.assertEqual({x['catalog_key'] for x in result['items']},set(o.SOURCES))
            self.assertEqual(c.reviewed(root,'Tears',1,o.SOURCES)['items'][0]['catalog_key'],'movie:133701')
            self.assertTrue(all('url' not in x for x in result['items']))
        self.assertEqual(o.canonical('movie:1177628'),'Wing It (2023) [tmdbid-1177628]')
        with patch.dict(os.environ,{'MINKER_MOVIES_DIR':str(root)}),patch.object(o,'request',return_value={'job':None}),patch.object(m.movies_jellyfin,'snapshot',return_value=({},'ready')):
            app=Flask(__name__)
            @app.route('/api/auth/me')
            def who_am_i():return jsonify(user={'username':'MinkerPro99'})
            app.register_blueprint(m.create_movies_blueprint());cl=app.test_client();cl.post('/api/movies/session',headers={'Authorization':'Bearer good'})
            result=cl.get('/api/movies/library').json
            self.assertEqual(result['openSources'],['movie:45745','movie:9761'])
        with patch.dict(os.environ,{'MINKER_MOVIES_DIR':str(root)}),patch.object(o,'request',return_value={'job':None,'sources':list(o.SOURCES)}),patch.object(m.movies_jellyfin,'snapshot',return_value=({},'ready')):
            result=cl.get('/api/movies/library').json;self.assertEqual(set(result['openSources']),set(o.SOURCES))

    def test_reviewed_options_owner_only_exact_id_no_transfer(self):
        with patch.dict(os.environ,{'MINKER_MOVIES_DIR':self.temp.name}):
            app=Flask(__name__)
            @app.route('/api/auth/me')
            def who_am_i():return jsonify(user={'username':'MinkerPro99' if request.headers.get('Authorization')=='Bearer good' else 'Other'})
            app.register_blueprint(m.create_movies_blueprint());cl=app.test_client()
            with patch.object(o,'request') as requests_mock,patch.object(o,'open_source') as download_mock:
                self.assertEqual(cl.get('/api/movies/open/options?key=movie:45745').status_code,401)
                cl.post('/api/movies/session',headers={'Authorization':'Bearer good'})
                res=cl.get('/api/movies/open/options?key=movie:45745')
                self.assertEqual(res.status_code,200)
                option=res.json['options'][0]
                self.assertEqual(option['key'],'movie:45745')
                self.assertEqual(option['resolution'],'1080p')
                self.assertEqual(option['codec'],'VP9')
                self.assertNotIn('url',option)
                self.assertEqual(cl.get('/api/movies/open/options?key=movie:123').json['options'],[])
                self.assertEqual(cl.get('/api/movies/open/options?key=tv:1').json['options'],[])
                self.assertEqual(cl.get('/api/movies/open/options?key=https://example.org/video').status_code,400)
                self.assertEqual(cl.get('/api/movies/open/options?key=movie:45745&url=https://example.org/video').status_code,400)
                self.assertEqual(cl.get('/api/movies/open/options?key=movie:45745&key=movie:123').status_code,400)
                requests_mock.assert_not_called();download_mock.assert_not_called()

    def test_reviewed_mp4_checksum_mismatch_never_imports(self):
        key='movie:20529'
        self.assertEqual(o.source_info(key)['container'],'MP4')
        self.assertEqual(o.source_info(key)['codec'],'H264')
        self.assertNotIn('sha1',o.source_info(key))
        folder=self.staging/o.canonical(key);folder.mkdir()
        self.worker.job={'key':key,'status':'downloading'}
        self.assertTrue(o.relative_path(key).endswith('.mp4'))
        with patch.dict(o.SOURCES[key],{'size':3}),patch.object(o,'open_source',return_value=Response(b'bad',3,'video/mp4')),patch.object(o,'helper_request') as helper:
            self.worker.run(key,folder,self.staging/'.screenroom-completed')
        self.assertEqual(self.worker.status()['status'],'error')
        self.assertIn('checksum',self.worker.status()['error'])
        self.assertFalse(list(folder.iterdir()));helper.assert_not_called()
