import os,pathlib,sys,tempfile,unittest
from unittest.mock import patch
from flask import Flask,request,jsonify
sys.path.insert(0,os.getcwd())
import movies_tmdb_catalog as c,movies_jellyfin as j,private_movies as m

class Catalogue(unittest.TestCase):
 def setUp(self):
    self.temp=tempfile.TemporaryDirectory();self.root=pathlib.Path(self.temp.name)
    self.token=self.root/'tmdb-token.txt';self.token.write_text('x'*32);self.token.chmod(0o600)
 def tearDown(self):self.temp.cleanup()
 def fixture(self,key,route,params):
    self.assertEqual(key,'x'*32)
    if route=='/configuration':return {'images':{'secure_base_url':c.IMAGE,'poster_sizes':['w500'],'backdrop_sizes':['w1280']}}
    if route.endswith('/movie'):
        row={'id':1,'title':'Synthetic Film','release_date':'2000-01-01','poster_path':'/poster.jpg','backdrop_path':'/back.jpg','overview':'Description'}
        return {'results':[row,row,{**row,'id':2,'title':'Synthetic Film II','release_date':'2003-01-01'},{**row,'id':4,'title':'Adult','adult':True}],'total_results':3,'total_pages':2}
    if route.endswith('/tv'):return {'results':[{'id':1,'name':'Synthetic Series','first_air_date':'2020-01-01','poster_path':'/series.jpg'}],'total_results':1,'total_pages':1}
    raise AssertionError(route)
 def test_canonical_metadata_and_cache(self):
    with patch.object(c,'api',side_effect=self.fixture) as api:
        result=c.search(self.root,'Synthetic','all',1);self.assertEqual(api.call_count,3)
        self.assertEqual(c.search(self.root,'Synthetic','all',1),result);self.assertEqual(api.call_count,3)
    self.assertEqual([x['catalog_key'] for x in result['items']],['movie:1','movie:2','tv:1'])
    self.assertTrue(all(not x['stored'] and not x['downloadable'] and 'viewing_url' not in x for x in result['items']))
    self.assertTrue(result['hasMore']);self.assertTrue(result['configured'])
    self.assertEqual((self.root/'tmdb-catalog.sqlite3').stat().st_mode&0o777,0o600)
    self.assertNotIn('x'*32,str(result))
 def test_missing_key_no_network(self):
    self.token.unlink()
    with patch.object(c,'api') as api:
        self.assertFalse(c.search(self.root,'','all',1)['configured']);api.assert_not_called()
 def test_catalog_route_owner_only(self):
    os.environ['MINKER_MOVIES_DIR']=str(self.root)
    try:
        app=Flask(__name__)
        @app.route('/api/auth/me')
        def who_am_i():return jsonify(user={'username':'MinkerPro99' if request.headers.get('Authorization')=='Bearer good' else 'Other'})
        app.register_blueprint(m.create_movies_blueprint());cl=app.test_client()
        self.assertEqual(cl.get('/api/movies/catalog').status_code,401)
        self.assertEqual(cl.post('/api/movies/session',headers={'Authorization':'Bearer other'}).status_code,403)
        cl.post('/api/movies/session',headers={'Authorization':'Bearer good'})
        with patch.object(c,'api',side_effect=self.fixture):
            r=cl.get('/api/movies/catalog?q=Synthetic&type=movie');self.assertEqual(r.status_code,200);self.assertEqual(len(r.json['items']),2)
    finally:os.environ.pop('MINKER_MOVIES_DIR',None)
 def test_jellyfin_canonical_movie_and_series_id(self):
    sid='a'*32;eid='b'*32;mid='c'*32
    rows=[{'Type':'Series','Id':sid,'ProviderIds':{'Tmdb':'303'}},{'Type':'Episode','Id':eid,'Name':'Episode 1','SeriesName':'Synthetic Series','SeriesId':sid,'ParentIndexNumber':1,'IndexNumber':1,'Path':'/media/series/Synthetic/S01E01.mp4'},{'Type':'Movie','Id':mid,'Name':'Synthetic Film','ProviderIds':{'Tmdb':'1'},'Path':'/media/movies/Synthetic.mp4'}]
    mapping=j.map_items(rows)
    self.assertEqual(mapping[j.local_id(rows[1]['Path'])]['catalog_key'],'tv:303')
    self.assertEqual(mapping[j.local_id(rows[2]['Path'])]['catalog_key'],'movie:1')

 def test_imdb_identity_crosswalk_only_for_existing_files(self):
    local='/media/movies/Synthetic.mp4';unowned='/media/movies/Not local.mp4'
    rows=[
      {'Type':'Movie','Id':'a'*32,'Name':'Same title','ProviderIds':{'Imdb':'tt1234567'},'Path':local},
      {'Type':'Movie','Id':'b'*32,'Name':'Same title','ProviderIds':{'Imdb':'tt1234568'},'Path':unowned},
      {'Type':'Movie','Id':'c'*32,'Name':'Already matched','ProviderIds':{'Imdb':'tt1234569','Tmdb':'55'},'Path':'/media/movies/Native.mp4'},
      {'Type':'Series','Id':'d'*32,'ProviderIds':{'Imdb':'tt7654321'}},
      {'Type':'Episode','Id':'e'*32,'Name':'Episode','SeriesName':'Example','SeriesId':'d'*32,'ParentIndexNumber':1,'IndexNumber':2,'ProviderIds':{'Imdb':'tt9999999'},'Path':'/media/series/Example/ep2.mp4'},
    ]
    mapping=j.map_items(rows)
    items={j.local_id(x):{'title':'Raw','stored':True} for x in (local,'/media/movies/Native.mp4','/media/series/Example/ep2.mp4')}
    def finder(key,path,params):
        self.assertEqual(key,'x'*32);self.assertEqual(params['external_source'],'imdb_id')
        if path=='/find/tt1234567':return {'movie_results':[{'id':100,'media_type':'movie'}],'tv_results':[]}
        if path=='/find/tt7654321':return {'tv_results':[{'id':400,'media_type':'tv'}],'movie_results':[]}
        raise AssertionError(path)
    with patch.object(c,'api',side_effect=finder) as api:
        j.enrich(items,mapping,self.root)
        j.enrich(items,mapping,self.root)
        self.assertEqual(api.call_count,2)
    self.assertEqual(items[j.local_id(local)]['catalog_key'],'movie:100')
    self.assertEqual(items[j.local_id(local)]['jellyfin_group'],'movie:tmdb:100')
    self.assertEqual(items[j.local_id('/media/movies/Native.mp4')]['catalog_key'],'movie:55')
    ep=items[j.local_id('/media/series/Example/ep2.mp4')]
    self.assertEqual(ep['catalog_key'],'tv:400');self.assertEqual(ep['episode'],2)
    self.assertNotIn('_imdb_identity',ep)
    self.assertNotIn(j.local_id(unowned),items)

 def test_imdb_ambiguous_not_playable_and_cached(self):
    ids={('movie','tt1111111'),('tv','tt2222222')}
    with patch.object(c,'api',return_value={'movie_results':[{'id':1},{'id':2}],'tv_results':[]}) as api:
        self.assertEqual(c.resolve_imdb(self.root,ids),{})
        self.assertEqual(c.resolve_imdb(self.root,ids),{})
        self.assertEqual(api.call_count,2)

 def test_imdb_no_token_or_invalid_id_avoids_api(self):
    with patch.object(c,'api') as api:
        self.assertEqual(c.resolve_imdb(self.root,{('movie','../../secret'),('person','tt1234567')}),{})
        self.token.unlink()
        self.assertEqual(c.resolve_imdb(self.root,{('movie','tt1234567')}),{})
        api.assert_not_called()
