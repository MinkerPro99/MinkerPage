"""Exercise the actual Request -> worker -> validated importer -> library route
with generated, openly licensed test-pattern bytes. No network transfer in tests."""
import email.message,hashlib,io,json,os,pathlib,subprocess,tempfile,threading,time,unittest
from unittest.mock import Mock, patch
from flask import Flask,request,jsonify
import screenroom_open as o
from screenroom_helper import Helper
import private_movies as m

class BytesResponse(io.BytesIO):
    status=200
    def __init__(self,body,mime='video/webm'):
        super().__init__(body);self.headers=email.message.Message()
        self.headers['Content-Type']=mime;self.headers['Content-Length']=str(len(body))

class RequestWorkflow(unittest.TestCase):
    def test_request_triggers_worker_and_verified_library(self):
        self.workflow('movie:1177628','libvpx','video/webm')

    def test_full_length_mp4_identity_uses_same_workflow(self):
        self.workflow('movie:20529','libx264','video/mp4')

    def workflow(self,key,codec,mime):
        with tempfile.TemporaryDirectory() as tmp:
            root=pathlib.Path(tmp);media=root/'library';state=root/'state';staging=root/'staging';helper_state=root/'helper'
            for p in (media,state,staging,helper_state,staging/'.screenroom-completed'):p.mkdir()
            generated=state/('test'+o.extension(key))
            subprocess.run(['ffmpeg','-v','error','-f','lavfi','-i','testsrc2=size=1920x1080:rate=2','-t','2','-c:v',codec,'-threads','1',str(generated)],check=True)
            data=generated.read_bytes();overrides={'size':len(data),'duration':2}
            if mime=='video/mp4':overrides['sha1']=hashlib.sha1(data).hexdigest()
            # Keep actual importer and worker; intercept only service transport & file source.
            worker=o.Downloader(media,state,staging,helper_state)
            with patch('screenroom_helper.threading.Thread.start'):helper=Helper(media,helper_state,staging)
            def worker_api(method,route,payload=None):
                if (method,route)==('GET','/status'):return {'job':worker.status(),'sources':list(o.SOURCES)}
                self.assertEqual((method,route),('POST','/start'));self.assertEqual(payload,{'key':key,'confirm':True})
                return {'job':worker.start(payload['key'])}
            def helper_api(method,route,payload=None):
                if (method,route)==('GET','/status'):return {'autoImport':True}
                self.assertEqual((method,route),('POST','/track'))
                return helper.track(payload['ids'],payload['kind'])
            def tick(_):
                for marker in (staging/'.screenroom-completed').glob('*.json'):os.utime(marker,(time.time()-10,time.time()-10))
                helper.check_imports()
                threading.Event().wait(.02)
            def inspect(method,route,payload=None):
                return helper.inspect(route.split('/')[-1])
            app=Flask(__name__)
            @app.route('/api/auth/me')
            def who_am_i():return jsonify(user={'username':'MinkerPro99'})
            app.register_blueprint(m.create_movies_blueprint());client=app.test_client()
            # Restrict the synthetic import tick to the downloader itself.
            clock=Mock(wraps=time);clock.sleep.side_effect=tick
            with patch.dict(os.environ,{'MINKER_MOVIES_DIR':tmp}),patch.dict(o.SOURCES[key],overrides),patch.object(o,'request',side_effect=worker_api),patch.object(o.shutil,'disk_usage',return_value=o.shutil._ntuple_diskusage(100*o.GIB,0,100*o.GIB)),patch.object(o,'open_source',return_value=BytesResponse(data,mime)),patch.object(o,'helper_request',side_effect=helper_api),patch.object(o,'time',clock),patch('screenroom_helper.shutil.which',return_value=None),patch.object(m.movies_jellyfin,'snapshot',return_value=({},'ready')),patch.object(m.movies_helper_client,'request',side_effect=inspect):
                client.post('/api/movies/session',headers={'Authorization':'Bearer good'})
                result=client.post('/api/movies/requests',headers={'Authorization':'Bearer good'},json={'key':key,'confirm':True,'acquire':True})
                self.assertEqual(result.status_code,200);self.assertIn(result.json['requests'][0]['status'],('downloading','importing','indexing'))
                deadline=time.monotonic()+15
                while worker.status()['status'] in o.ACTIVE and time.monotonic()<deadline:threading.Event().wait(.1)
                self.assertEqual(worker.status()['status'],'complete',(worker.status(),[f.read_text() for f in (helper_state/'tracked').glob('*.json')]))
                library=client.get('/api/movies/library');self.assertEqual(library.status_code,200)
                matches=[i for i in library.json['items'] if i.get('catalog_key')==key and i.get('stored')]
                self.assertEqual(len(matches),1,library.json)
                self.assertEqual(client.get('/api/movies/requests').json['requests'][0]['status'],'available')
                video=client.get('/api/movies/items/'+matches[0]['id']+'/stream')
                self.assertEqual(video.status_code,200);self.assertEqual(video.content_type,mime)
                self.assertEqual(video.data,data);video.close()
