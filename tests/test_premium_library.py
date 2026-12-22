import os,tempfile,pathlib,sys,unittest
from unittest.mock import patch
from flask import Flask,request,jsonify
sys.path.insert(0,os.getcwd())
import private_movies as m,movies_discovery as d, movies_posters, screenroom_helper as helper

class LocalLibraryTests(unittest.TestCase):
 def setUp(self):
    self.temp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.temp.name)
    os.environ['MINKER_MOVIES_DIR']=str(self.root)
    folder=self.root/'library'/'movies'/'Synthetic film';folder.mkdir(parents=True)
    self.src=folder/'Synthetic Film (2021) 1080p.mp4';self.src.write_bytes(b'fixture')
    (folder/'poster.jpg').write_bytes(b'\xff\xd8\xff'+b'fixture')
    self.app=Flask(__name__)
    @self.app.route('/api/auth/me')
    def who_am_i():return jsonify(user={'username':'MinkerPro99'}) if request.headers.get('Authorization')=='Bearer good' else (jsonify(error='no'),401)
    self.app.register_blueprint(m.create_movies_blueprint());self.client=self.app.test_client()
 def tearDown(self):
    os.environ.pop('MINKER_MOVIES_DIR',None);self.temp.cleanup()
 def test_local_clean_title_private_poster_and_probe(self):
    self.assertEqual(self.client.get('/api/movies/library').status_code,401)
    self.client.post('/api/movies/session',headers={'Authorization':'Bearer good'})
    row=next(i for i in self.client.get('/api/movies/library').json['items'] if i['id'].startswith('local-'))
    self.assertEqual(row['title'],'Synthetic Film');self.assertEqual(row['year'],'2021');self.assertIn('1080p',row['file_title'])
    self.assertNotIn('poster_path',row)
    self.assertEqual(self.client.get(row['thumbnail']).status_code,200)
    with patch.object(m.movies_helper_client,'request',return_value={'width':1920,'height':800,'duration':90}) as inspect:
        details=self.client.get('/api/movies/items/'+row['id']+'/details').json
        self.assertEqual(details['resolution'],'1920×800');self.assertEqual(details['duration'],90)
        inspect.assert_called_once_with('GET','/inspect/'+row['id'])
    self.client.delete('/api/movies/session')
    self.assertEqual(self.app.test_client().get(row['thumbnail']).status_code,401)
 def test_different_years_not_collapsed(self):
    self.assertEqual(m._local_title('Synthetic.Film.2005.1080p')[1],'2005')
    self.assertEqual(m._local_title('Synthetic.Film.2020.1080p')[1],'2020')

class CatalogTests(unittest.TestCase):
 def test_dedup_title_and_year_and_tmdb_catalog_only(self):
    rows=[d.card('1','Synthetic Film','movie',year='2005'),d.card('2','Synthetic Film','movie',year='2020'),d.card('3','Synthetic Film II','movie',year='2022')]
    duplicate={'title':'Synthetic Film','type':'movie','year':'2005','thumbnail':'https://image.tmdb.org/t/p/w500/abc.jpg'}
    with patch.object(d,'_chart',return_value=[]),patch.object(d,'_wiki',return_value=rows),patch.object(movies_posters,'tmdb',return_value=[duplicate]):
        data=d.search('Synthetic Film','movie',1,metadata_key='fixture')
    self.assertEqual(data['total'],3);self.assertTrue(all(not i['downloadable'] and not i['stored'] for i in data['items']))
    self.assertEqual(data['items'][0]['source'],'TMDB')
