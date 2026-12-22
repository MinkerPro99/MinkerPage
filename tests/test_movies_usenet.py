import os, tempfile, json, pathlib, sys, unittest
from unittest.mock import patch
from collections import namedtuple
from flask import Flask, request, jsonify
sys.path.insert(0, os.getcwd())
import private_movies, movies_usenet as u

class Tests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.root=pathlib.Path(self.temp.name); os.environ['MINKER_MOVIES_DIR']=str(self.root)
        key='a'*32; self.link='https://index.example/api?t=get&id=1&apikey=secret-example'
        p=self.root/'usenet-settings.json';p.write_text(json.dumps({'api_key':key,'indexer_hosts':['index.example']}));p.chmod(0o600)
        self.app=Flask(__name__)
        @self.app.route('/api/auth/me')
        def who_am_i():
            h=request.headers.get('Authorization');
            if h=='Bearer good': return jsonify(user={'username':'MinkerPro99'})
            if h=='Bearer other': return jsonify(user={'username':'Other'})
            return jsonify(error='no'),401
        self.app.register_blueprint(private_movies.create_movies_blueprint());self.client=self.app.test_client();self.headers={'Authorization':'Bearer good'};self.calls=[]
    def tearDown(self):
        os.environ.pop('MINKER_MOVIES_DIR',None);self.temp.cleanup()
    def fake(self,key,mode,fields=None,nzb=None):
        self.calls.append((mode,fields,nzb))
        if mode=='nzbsearch':
            return {'nzbsearch': {'results': [
                {'title':'Open sample','url':self.link,'size_str':'1 MB','category':'Movies','age':'1d','password':False},
                {'title':'local bad','url':'https://127.0.0.1:1234/test','size_str':'1 MB'},
                {'title':'off host','url':'https://another.example/test','size_str':'1 MB'},
                {'title':'too big','url':self.link,'size_str':'20 GB'},
                {'title':'password','url':self.link,'size_str':'1 MB','password':True}]}}
        if mode=='queue': return {'queue':{'slots':[]}}
        if mode=='history': return {'history':{'slots':[]}}
        if mode=='addfile': return {'status':True,'nzo_ids':['12345678-1234-4abc-8def-123456789abc']}
        raise AssertionError(mode)
    def test_workflow(self):
        with patch.object(u,'sab',side_effect=self.fake),patch.object(u,'fetch_nzb',return_value=(b'fake-nzb',1000000)),patch.object(u.shutil,'disk_usage',return_value=namedtuple('Usage','total used free')(100*u.GIB,0,99*u.GIB)):
            self.assertEqual(self.client.post('/api/movies/usenet/search',json={'q':'test'}).status_code,401)
            self.assertEqual(self.client.post('/api/movies/usenet/search',json={'q':'test'},headers={'Authorization':'Bearer other'}).status_code,403)
            self.assertEqual(self.client.post('/api/movies/session',headers=self.headers).status_code,200)
            self.assertEqual(self.client.get('/api/movies/usenet/queue').status_code,200)
            self.assertEqual(self.client.post('/api/movies/usenet/search',json={'q':'test'}).status_code,401)
            r=self.client.post('/api/movies/usenet/search',json={'q':'open sample','type':'movie'},headers=self.headers)
            self.assertEqual(r.status_code,200,r.data);self.assertEqual(len(r.json['items']),1);self.assertNotIn('secret-example',r.get_data(as_text=True));self.assertNotIn('apikey',r.get_data(as_text=True))
            token=r.json['items'][0]['id'];self.assertNotIn('addfile',[c[0] for c in self.calls]);self.assertEqual(self.client.post('/api/movies/usenet/download',json={'id':token},headers=self.headers).status_code,400)
            self.assertEqual(self.client.post('/api/movies/usenet/download',json={'id':token,'confirm':True}).status_code,401)
            r=self.client.post('/api/movies/usenet/download',json={'id':token,'confirm':True},headers=self.headers);self.assertEqual(r.status_code,200,r.data);self.assertEqual(sum(c[0]=='addfile' for c in self.calls),1)
            self.assertEqual(self.calls[-1][1]['script'],'None')
            self.assertEqual(self.client.post('/api/movies/usenet/download',json={'id':token,'confirm':True},headers=self.headers).status_code,503)
            self.assertEqual(sum(c[0]=='addfile' for c in self.calls),1)
    def test_auto_import_is_only_tracked_after_confirmed_download(self):
        def fake_sab(key,mode,fields=None,nzb=None):
            if mode=='get_scripts':return {'scripts':['None','screenroom-complete.py']}
            return self.fake(key,mode,fields,nzb)
        bridge_calls=[]
        def helper(method,route,data=None):
            bridge_calls.append((method,route,data))
            if route=='/status':return {'autoImport':True}
            if route=='/track':return {'tracked':True}
            raise AssertionError(route)
        with patch.object(u,'sab',side_effect=fake_sab),patch.object(u,'fetch_nzb',return_value=(b'fake',1000000)),patch.object(u.movies_helper_client,'request',side_effect=helper),patch.object(u.shutil,'disk_usage',return_value=namedtuple('Usage','total used free')(100*u.GIB,0,99*u.GIB)):
            r=self.client.post('/api/movies/usenet/search',json={'q':'open sample','type':'movie'},headers=self.headers)
            id=r.json['items'][0]['id'];self.assertEqual(bridge_calls,[])
            r=self.client.post('/api/movies/usenet/download',json={'id':id,'confirm':True},headers=self.headers)
            self.assertEqual(r.status_code,200,r.data);self.assertTrue(r.json['autoImport']);self.assertEqual(self.calls[-1][1]['script'],'screenroom-complete.py');self.assertEqual(bridge_calls[-1][1],'/track')
            self.assertEqual(bridge_calls[-1][2]['kind'],'movie');self.assertEqual(bridge_calls[-1][2]['ids'],['12345678-1234-4abc-8def-123456789abc']);self.assertEqual(r.json['jobIds'],['12345678-1234-4abc-8def-123456789abc'])
    def test_helper_and_artwork_protected(self):
        self.assertEqual(self.client.get('/api/movies/helper/status').status_code,401)
        self.assertEqual(self.client.post('/api/movies/helper/compress',json={'confirm':True,'id':'local-'+'a'*32}).status_code,401)
        self.assertEqual(self.client.post('/api/movies/usenet/artwork',json={'q':'test','type':'all','ids':[]}).status_code,401)
        self.assertEqual(self.client.post('/api/movies/helper/compress',json={'id':'local-'+'a'*32},headers=self.headers).status_code,400)
        self.assertEqual(self.client.post('/api/movies/helper/delete',json={'id':'local-'+'a'*32,'confirm':True}).status_code,401)
        self.assertEqual(self.client.post('/api/movies/helper/delete',json={'id':'local-'+'a'*32,'confirm':True},headers={'Authorization':'Bearer other'}).status_code,403)
        self.assertEqual(self.client.post('/api/movies/helper/delete',json={'id':'local-'+'a'*32},headers=self.headers).status_code,400)
        self.assertEqual(self.client.post('/api/movies/helper/delete',json={'id':'../secret','confirm':True},headers=self.headers).status_code,400)


    def test_confirmed_local_delete_routes_only_selected_id(self):
        import hashlib
        library=self.root/'library';library.mkdir();video=library/'Example.mp4';video.write_bytes(b'test content')
        id='local-'+hashlib.sha256(b'Example.mp4').hexdigest()[:32]
        with patch.object(private_movies.movies_helper_client,'request',return_value={'deleted':True,'id':id}) as helper:
            r=self.client.post('/api/movies/helper/delete',json={'id':id,'confirm':True},headers=self.headers)
            self.assertEqual(r.status_code,200,r.data);helper.assert_called_once_with('POST','/delete',{'id':id,'confirm':True})
            self.assertTrue(video.exists())  # root API never unlinks the file itself
    def test_queue_progress_sanitized(self):
        def active(key,mode,fields=None,nzb=None):
            if mode=='queue':return {'queue':{'kbpersec':'1024','slots':[{'nzo_id':'12345678-1234-4abc-8def-123456789abc','filename':'Sample title','status':'Downloading','percentage':'34.2','mb':'100','mbleft':'65.8','timeleft':'0:01:02','url':'not-public','apikey':'not-public'}]}}
            raise AssertionError(mode)
        self.client.post('/api/movies/session',headers=self.headers)
        with patch.object(u,'sab',side_effect=active):
            r=self.client.get('/api/movies/usenet/queue')
            self.assertEqual(r.status_code,200);row=r.json['items'][0];self.assertEqual(row['id'],'12345678-1234-4abc-8def-123456789abc');self.assertEqual(row['progress'],34.2);self.assertEqual(row['eta'],'0:01:02');self.assertEqual(r.json['speedBytes'],1048576);self.assertNotIn('not-public',r.get_data(as_text=True))

    def test_history_failure_reason_sanitized(self):
        def finished(key,mode,fields=None,nzb=None):
            if mode=='queue':return {'queue':{'slots':[]}}
            if mode=='history':return {'history':{'slots':[{'nzo_id':'12345678-1234-4abc-8def-123456789abc','status':'Failed','fail_message':'Abgebrochen - https://sabnzbd.org/not-complete secret-example'}]}}
            raise AssertionError(mode)
        self.client.post('/api/movies/session',headers=self.headers)
        with patch.object(u,'sab',side_effect=finished):
            r=self.client.get('/api/movies/usenet/queue');self.assertEqual(r.status_code,200)
            self.assertEqual(r.json['items'],[]);self.assertEqual(r.json['recent'][0]['status'],'Failed')
            self.assertIn('Incomplete data',r.json['recent'][0]['reason']);self.assertNotIn('secret-example',r.get_data(as_text=True))

    def test_unconfigured(self):
        (self.root/'usenet-settings.json').unlink()
        with patch.object(u,'sab') as sab:
            r=self.client.post('/api/movies/usenet/search',json={'q':'test'},headers=self.headers)
            self.assertEqual(r.status_code,503);sab.assert_not_called()
    def test_validations(self):
        self.assertFalse(u.safe_url('https://index.example@evil.example/api',{'index.example'}));self.assertFalse(u.safe_url('https://index.example:8443/api',{'index.example'}));self.assertTrue(u.safe_url(self.link,{'index.example'}))
        self.assertEqual(u.parsed_size('8 GiB'),8*u.GIB)
        (self.root/'usenet-settings.json').chmod(0o644)
        with self.assertRaises(u.BridgeError):u.config(self.root)

if __name__=="__main__": unittest.main(verbosity=2)
