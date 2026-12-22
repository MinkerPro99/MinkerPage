import json,os,pathlib,sys,tempfile,unittest
from unittest.mock import patch
from flask import Flask,request,jsonify
sys.path.insert(0,os.getcwd())
import movies_jellyfin as j,private_movies as m

ID='a'*32; BACK='b'*32
def row(path,tmdb='99',year=2021):
    return {'Id':ID,'Name':'Synthetic Film','Type':'Movie','ProductionYear':year,'Overview':'Example overview',
            'ProviderIds':{'Tmdb':tmdb},'ImageTags':{'Primary':'example'},'BackdropImageTags':['back'],
            'MediaSources':[{'Path':path,'MediaStreams':[{'Type':'Video','Codec':'hevc','Width':1920,'Height':800}],'RunTimeTicks':900000000}]}
class Mapping(unittest.TestCase):
    def test_local_identity_and_safe_versions(self):
        a='/media/movies/Synthetic Film (2021)/One.mkv';b='/media/movies/Synthetic Film (2021)/Two.mp4'
        data=j.map_items([row(a),row(b),row('/etc/passwd'),row('/media/../private/movie.mkv'),row('https://example.com/movie')])
        self.assertEqual(set(data),{j.local_id(a),j.local_id(b)})
        self.assertEqual(data[j.local_id(a)]['jellyfin_group'],data[j.local_id(b)]['jellyfin_group'])
        self.assertEqual(data[j.local_id(a)]['resolution'],'1920×800')
        self.assertEqual(data[j.local_id(a)]['duration'],90)
        self.assertIsNone(j.local_id('/media/movies/../private.mp4'))
        self.assertIsNone(j.local_id('/media/other/test.mp4'))
        existing={j.local_id(a):{'title':'raw filename','id':j.local_id(a)}}
        j.enrich(existing,data)
        self.assertEqual(len(existing),1);self.assertEqual(existing[j.local_id(a)]['title'],'Synthetic Film')
        self.assertEqual(existing[j.local_id(a)]['backdrop'],'/api/movies/backdrop/'+j.local_id(a))
        self.assertNotIn('poster_ref',existing[j.local_id(a)])
    def test_episode_metadata(self):
        movie=row('/media/series/Synthetic/Season 01/Episode.mkv');movie.update(Type='Episode',SeriesName='Synthetic Series',SeriesId=BACK,ParentIndexNumber=1,IndexNumber=2,ImageTags={},BackdropImageTags=[],SeriesPrimaryImageTag='tag',ParentBackdropItemId=BACK,ParentBackdropImageTags=['tag'])
        result=j.map_items([movie])[j.local_id(movie['MediaSources'][0]['Path'])]
        self.assertEqual(result['type'],'series');self.assertEqual(result['title'],'Synthetic Series');self.assertEqual(result['episode'],2);self.assertEqual(result['poster_ref'],BACK)
class Routes(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.tmp.name);os.environ['MINKER_MOVIES_DIR']=str(self.root)
        self.file=self.root/'library/movies/Synthetic.mp4';self.file.parent.mkdir(parents=True);self.file.write_bytes(b'fixture')
        self.id=j.local_id('/media/movies/Synthetic.mp4')
        key=self.root/'jellyfin-token.txt';key.write_text('x'*32);key.chmod(0o600);j.CACHE.clear()
        self.app=Flask(__name__)
        @self.app.route('/api/auth/me')
        def who_am_i():return jsonify(user={'username':'MinkerPro99'}) if request.headers.get('Authorization')=='Bearer good' else (jsonify(error='no'),401)
        self.app.register_blueprint(m.create_movies_blueprint());self.c=self.app.test_client()
    def tearDown(self):
        j.CACHE.clear();os.environ.pop('MINKER_MOVIES_DIR',None);self.tmp.cleanup()
    def test_config_security(self):
        p=self.root/'jellyfin-token.txt';p.chmod(0o644);self.assertEqual(j.key(self.root),'');self.assertEqual(j.snapshot(self.root),({},'not_configured'))
    def test_auth_and_local_images_only(self):
        self.assertEqual(self.c.get('/api/movies/library').status_code,401)
        self.assertEqual(self.c.get('/api/movies/backdrop/'+self.id).status_code,401)
        self.c.post('/api/movies/session',headers={'Authorization':'Bearer good'})
        def get(token,route,params,limit):
            self.assertEqual(token,'x'*32)
            if route=='/Items':return json.dumps({'Items':[row('/media/movies/Synthetic.mp4'),row('/media/movies/Unowned-not-local.mp4')]}).encode(),'application/json'
            self.assertIn(route,('/Items/'+ID+'/Images/Primary','/Items/'+ID+'/Images/Backdrop/0'))
            return b'\xff\xd8\xfffixture','image/jpeg'
        with patch.object(j,'get',side_effect=get):
            r=self.c.get('/api/movies/library');self.assertEqual(r.status_code,200)
            self.assertEqual(r.json['jellyfin']['matched'],1)
            local=[i for i in r.json['items'] if i.get('id','').startswith('local-')]
            self.assertEqual(len(local),1);self.assertEqual(local[0]['title'],'Synthetic Film');self.assertEqual(local[0]['resolution'],'1920×800')
            self.assertNotIn('x'*32,r.get_data(as_text=True));self.assertNotIn('poster_ref',r.get_data(as_text=True))
            self.assertEqual(self.c.get(local[0]['thumbnail']).status_code,200)
            self.assertEqual(self.c.get(local[0]['backdrop']).status_code,200)
            self.assertEqual(self.c.get('/api/movies/backdrop/'+j.local_id('/media/movies/Unowned-not-local.mp4')).status_code,404)
    def test_unavailable_is_not_fatal(self):
        self.c.post('/api/movies/session',headers={'Authorization':'Bearer good'})
        with patch.object(j,'get',side_effect=RuntimeError('Unavailable')):
            data=self.c.get('/api/movies/library').json
            self.assertEqual(data['jellyfin']['status'],'unavailable')
            self.assertTrue(any(i['id']==self.id for i in data['items']))
