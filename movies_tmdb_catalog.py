"""Bounded, owner-only TMDB metadata catalogue. No media source search or downloads."""
from __future__ import annotations
import json,os,re,sqlite3,stat,time
from contextlib import closing
from concurrent.futures import ThreadPoolExecutor
import requests
import movies_posters

BASE='https://api.themoviedb.org/3'
IMAGE='https://image.tmdb.org/t/p/'
ALLOWED={'/search/movie','/search/tv','/discover/movie','/discover/tv','/configuration'}
TTL=900
PAGE_SIZE=20

def clean(value,limit=180):
    return ' '.join(value.split())[:limit] if isinstance(value,str) else ''

def api(token,path,params):
    if path not in ALLOWED and not re.fullmatch(r'/movie/[1-9][0-9]{0,11}|/find/tt[0-9]{5,15}',path):raise ValueError('Unsupported metadata request')
    with requests.Session() as sess:
        sess.trust_env=False
        with sess.get(BASE+path,params=params,headers={'Authorization':'Bearer '+token,'Accept':'application/json'},timeout=(3,7),stream=True,allow_redirects=False) as response:
            if response.status_code!=200:raise RuntimeError('TMDB metadata unavailable')
            data=bytearray()
            for chunk in response.iter_content(32768):
                data.extend(chunk)
                if len(data)>2*1024*1024:raise RuntimeError('TMDB response too large')
            result=json.loads(data)
            if not isinstance(result,dict):raise ValueError('Invalid metadata')
            return result

def database(root):
    path=root/'tmdb-catalog.sqlite3'
    fd=os.open(path,os.O_CREAT|os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        meta=os.fstat(fd)
        if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=os.geteuid() or meta.st_mode&0o077:
            raise RuntimeError('Catalogue cache unavailable')
    finally:os.close(fd)
    conn=sqlite3.connect(path,timeout=3)
    conn.execute('CREATE TABLE IF NOT EXISTS pages (key TEXT PRIMARY KEY, data TEXT NOT NULL, expires INTEGER NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS titles (id TEXT PRIMARY KEY, data TEXT NOT NULL, touched INTEGER NOT NULL)')
    conn.execute('CREATE TABLE IF NOT EXISTS imdb_links (kind TEXT NOT NULL, imdb TEXT NOT NULL, catalog_key TEXT NOT NULL, expires INTEGER NOT NULL, PRIMARY KEY(kind,imdb))')
    return conn

def cached(root,cache_key,loader,ttl,title_records=False):
    now=int(time.time())
    try:
        with closing(database(root)) as conn:
            row=conn.execute('SELECT data FROM pages WHERE key=? AND expires>=?',(cache_key,now)).fetchone()
            if row:return json.loads(row[0])
    except (sqlite3.Error,OSError,RuntimeError,ValueError):pass
    data=loader()
    try:
        with closing(database(root)) as conn,conn:
            conn.execute('INSERT INTO pages VALUES (?,?,?) ON CONFLICT(key) DO UPDATE SET data=excluded.data,expires=excluded.expires',(cache_key,json.dumps(data,separators=(',',':')),now+ttl))
            if title_records:
                conn.executemany('INSERT INTO titles VALUES (?,?,?) ON CONFLICT(id) DO UPDATE SET data=excluded.data,touched=excluded.touched',[(r['catalog_key'],json.dumps(r,separators=(',',':')),now) for r in data['items']])
                conn.execute('DELETE FROM titles WHERE touched<?',(now-7*86400,))
                conn.execute('DELETE FROM titles WHERE id IN (SELECT id FROM titles ORDER BY touched DESC LIMIT -1 OFFSET 10000)')
            conn.execute('DELETE FROM pages WHERE expires<?',(now,))
            conn.execute('DELETE FROM pages WHERE key IN (SELECT key FROM pages ORDER BY expires DESC LIMIT -1 OFFSET 200)')
    except (sqlite3.Error,OSError,RuntimeError,ValueError):pass
    return data

def images(root,token):
    def load():
        img=api(token,'/configuration',{}).get('images',{})
        if img.get('secure_base_url')!=IMAGE:raise ValueError('Unknown image origin')
        posters=img.get('poster_sizes',[]);backs=img.get('backdrop_sizes',[])
        return {'poster':'w500' if 'w500' in posters else 'w500','backdrop':'w1280' if 'w1280' in backs else 'w1280'}
    try:return cached(root,'configuration',load,86400)
    except (requests.RequestException,RuntimeError,ValueError,TypeError,AttributeError):
        # Documented TMDB CDN formats; metadata lookup remains available during configuration outages.
        return {'poster':'w500','backdrop':'w1280'}

def image_url(path,size):
    if size not in ('w500','w1280','original'):return None
    if not isinstance(path,str) or not re.fullmatch(r'/[A-Za-z0-9_-]+\.(?:jpg|jpeg|png|webp)',path,re.I):return None
    return IMAGE+size+path

def card(row,kind,sizes):
    if not isinstance(row,dict) or row.get('adult') is True:return None
    identifier=row.get('id');title=clean(row.get('title' if kind=='movie' else 'name'))
    if type(identifier) is not int or not 0<identifier<10**12 or not title:return None
    year=clean(row.get('release_date' if kind=='movie' else 'first_air_date'),4)
    return {'id':f'catalog-{kind}-{identifier}','catalog_key':f'{kind}:{identifier}','title':title,
            'type':'movie' if kind=='movie' else 'series','year':year if re.fullmatch(r'\d{4}',year) else None,
            'description':clean(row.get('overview'),1200),'thumbnail':image_url(row.get('poster_path'),sizes['poster']),
            'backdrop':image_url(row.get('backdrop_path'),sizes['backdrop']),'source':'TMDB',
            'source_link':'https://www.themoviedb.org','stored':False,'downloadable':False,'managed':False}

def search(root,query,kind,page):
    token=movies_posters.token(root)
    if not token:return {'items':[],'total':0,'page':1,'pageSize':PAGE_SIZE,'hasMore':False,'configured':False}
    if kind not in ('all','movie','series') or not 1<=page<=500:raise ValueError('Invalid search')
    query=clean(query,100);sizes=images(root,token);types=('movie','tv') if kind=='all' else (('movie',) if kind=='movie' else ('tv',))
    items=[];total=0;more=False;failures=0
    for media in types:
        def load(media=media):
            path=('/search/' if query else '/discover/')+media
            params={'page':page,'language':'en-US','include_adult':'false'}
            if query:params['query']=query
            else:params['sort_by']='popularity.desc'
            data=api(token,path,params);rows=data.get('results',[])
            if not isinstance(rows,list):raise ValueError('Invalid catalogue results')
            found=[];seen=set()
            for r in rows[:PAGE_SIZE]:
                c=card(r,media,sizes)
                if c and c['catalog_key'] not in seen:found.append(c);seen.add(c['catalog_key'])
            return {'items':found,'total':max(0,int(data.get('total_results') or 0)),
                    'hasMore':page<min(500,max(0,int(data.get('total_pages') or 0)))}
        try:
            data=cached(root,json.dumps(['page',media,query.casefold(),page]),load,TTL,title_records=True)
            items.extend(data['items']);total+=data['total'];more=more or data['hasMore']
        except (requests.RequestException,RuntimeError,ValueError,TypeError,KeyError,AttributeError):failures+=1
    if failures==len(types):raise RuntimeError('TMDB catalogue unavailable')
    return {'items':items,'total':total,'page':page,'pageSize':PAGE_SIZE*len(types),'hasMore':more,'configured':True,'partial':failures>0}


def reviewed(root,query,page,sources):
    """Browse reviewed identities only. Never resolve or fetch video URLs here."""
    token=movies_posters.token(root)
    if not token:return {'items':[],'total':0,'page':1,'pageSize':PAGE_SIZE,'hasMore':False,'configured':False}
    q=clean(query,100).casefold();sizes=images(root,token)
    selected=[(key,source) for key,source in sources.items() if not q or q in (source['title']+' '+str(source['year'])).casefold()]
    selected.sort(key=lambda x:(-x[1]['year'],x[1]['title']))
    total=len(selected);selected=selected[(page-1)*PAGE_SIZE:page*PAGE_SIZE]
    def load_title(arg):
        key,source=arg;identifier=int(key.split(':')[1])
        def load():
            raw=api(token,'/movie/'+str(identifier),{'language':'en-US'})
            data=card(raw,'movie',sizes)
            if not data or data['catalog_key']!=key or data['year']!=str(source['year']):raise ValueError('Reviewed identity mismatch')
            return data
        try:return cached(root,'reviewed:'+key,load,86400)
        except (requests.RequestException,RuntimeError,ValueError,TypeError,KeyError,AttributeError):
            # Explicit reviewed source identity is still valid if TMDB is offline.
            return {'id':'catalog-movie-'+str(identifier),'catalog_key':key,'title':source['title'],'year':str(source['year']),'type':'movie','stored':False,'downloadable':False,'managed':False}
    with ThreadPoolExecutor(max_workers=4) as pool:items=list(pool.map(load_title,selected))
    return {'items':items,'total':total,'page':page,'pageSize':PAGE_SIZE,'hasMore':page*PAGE_SIZE<total,'configured':True}


def resolve_imdb(root, identities):
    """Metadata-only IMDb -> TMDB lookup for existing local library items.

    The source is Jellyfin's verified provider ID, not a title or filename.
    Never map an ambiguous result; never return a playable media/source URL.
    Cache independently of browse pages; limit uncached lookups per refresh.
    """
    token=movies_posters.token(root)
    if not token:return {}
    identities=sorted({(k,i) for k,i in identities if k in ('movie','tv') and isinstance(i,str) and re.fullmatch(r'tt[0-9]{5,15}',i)})
    if not identities:return {}
    now=int(time.time());found={};missing=[]
    try:
        with closing(database(root)) as conn:
            for kind,imdb in identities:
                row=conn.execute('SELECT catalog_key FROM imdb_links WHERE kind=? AND imdb=? AND expires>=?',(kind,imdb,now)).fetchone()
                if row is not None:
                    if re.fullmatch(kind+r':[1-9][0-9]{0,11}',row[0]):found[(kind,imdb)]=row[0]
                else:missing.append((kind,imdb))
    except (sqlite3.Error,OSError,RuntimeError,ValueError):
        # If private persistent caching is unavailable, do not repeatedly hit TMDB.
        return found
    def lookup(identity):
        kind,imdb=identity
        try:
            data=api(token,'/find/'+imdb,{'external_source':'imdb_id','language':'en-US'})
            rows=data.get('movie_results' if kind=='movie' else 'tv_results')
            if not isinstance(rows,list):raise ValueError('Invalid find results')
            ids={r['id'] for r in rows if isinstance(r,dict) and r.get('adult') is not True and type(r.get('id')) is int and 0<r['id']<10**12 and r.get('media_type',kind)==kind}
            # Distinct provider IDs are never guessed between; malformed rows also
            # cannot create a verified identity.
            catalog_key=kind+':'+str(next(iter(ids))) if len(ids)==1 else ''
            return kind,imdb,catalog_key,now+(30*86400 if catalog_key else 3600)
        except (requests.RequestException,RuntimeError,TypeError,ValueError,AttributeError):
            return kind,imdb,'',now+120
    if missing:
        with ThreadPoolExecutor(max_workers=4) as pool:resolved=list(pool.map(lookup,missing[:4]))
        for kind,imdb,key,expiry in resolved:
            if key:found[(kind,imdb)]=key
        try:
            with closing(database(root)) as conn,conn:
                conn.executemany('INSERT INTO imdb_links VALUES (?,?,?,?) ON CONFLICT(kind,imdb) DO UPDATE SET catalog_key=excluded.catalog_key,expires=excluded.expires',resolved)
                conn.execute('DELETE FROM imdb_links WHERE expires<?',(now,))
                conn.execute('DELETE FROM imdb_links WHERE rowid IN (SELECT rowid FROM imdb_links ORDER BY expires DESC LIMIT -1 OFFSET 10000)')
        except (sqlite3.Error,OSError,RuntimeError,ValueError):pass
    return found
