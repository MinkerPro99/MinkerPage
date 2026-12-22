"""Read-only Jellyfin metadata enrichment for existing local media files.
No library acquisition, remote streaming URLs, admin actions or arbitrary proxy paths.
"""
from __future__ import annotations
import hashlib,json,math,os,re,stat,threading,time
from pathlib import PurePosixPath
import requests
import movies_tmdb_catalog

BASE='http://127.0.0.1:18096'
GUID=re.compile(r'^[0-9a-fA-F]{32}$|^[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}$')
LOCK=threading.Lock()
CACHE={}
VIDEO_CODECS={'h264','hevc','mpeg2video','mpeg4','vp8','vp9','av1','vc1','h263'}

def key(root):
    try:
        fd=os.open(root/'jellyfin-token.txt',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'r',encoding='utf-8') as f:
            info=os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid!=os.geteuid() or info.st_mode&0o077 or info.st_size>512:return ''
            value=f.read().strip()
            return value if re.fullmatch(r'[A-Za-z0-9_-]{16,256}',value) else ''
    except (OSError,UnicodeError):return ''

def get(token,route,params,limit):
    if route!='/Items' and not re.fullmatch(r'/Items/[0-9a-fA-F-]{32,36}/Images/(?:Primary|Backdrop/0)',route):
        raise ValueError('Unsupported Jellyfin metadata request')
    headers={'Authorization':f'MediaBrowser Client="Screenroom", Device="MinkerPage", DeviceId="screenroom-metadata", Version="1.0", Token="{token}"'}
    with requests.Session() as sess:
        sess.trust_env=False
        with sess.get(BASE+route,params=params,headers=headers,timeout=(1.5,3),stream=True,allow_redirects=False) as response:
            if response.status_code!=200:raise RuntimeError('Jellyfin metadata unavailable')
            raw=bytearray()
            for chunk in response.iter_content(65536):
                raw.extend(chunk)
                if len(raw)>limit:raise RuntimeError('Jellyfin metadata exceeded limits')
            return bytes(raw),response.headers.get('Content-Type','')

def local_id(value):
    if not isinstance(value,str) or not value.startswith('/media/') or '\\' in value:return None
    relative=PurePosixPath(value[7:])
    if relative.is_absolute() or len(relative.parts)<2 or relative.parts[0] not in ('movies','series') or any(p.startswith('.') for p in relative.parts):return None
    return 'local-'+hashlib.sha256(str(relative).encode()).hexdigest()[:32]

def clean(value,limit=180):
    return ' '.join(value.split())[:limit] if isinstance(value,str) else ''

def guid(value):
    return value if isinstance(value,str) and GUID.fullmatch(value) else None

def metadata(row,source,series_catalog=None):
    kind=row.get('Type')
    jid=guid(row.get('Id'))
    if not jid or kind not in ('Movie','Episode'):return {}
    name=clean(row.get('Name'))
    if not name:return {}
    result={'title':name,'source':'Jellyfin','type':'series' if kind=='Episode' else 'movie'}
    year=row.get('ProductionYear')
    if type(year) is int and 1880<=year<=2100:result['year']=str(year)
    if overview:=clean(row.get('Overview'),1200):result['description']=overview
    if kind=='Episode':
        series=clean(row.get('SeriesName'));sid=guid(row.get('SeriesId'))
        season=row.get('ParentIndexNumber');episode=row.get('IndexNumber')
        if series:result.update(series=series,title=series)
        if type(season) is int and 0<=season<=999:result['season']=season
        if type(episode) is int and 0<=episode<=9999:result['episode']=episode
        if sid and 'season' in result and 'episode' in result:result['jellyfin_group']=f'episode:{sid}:{season}:{episode}'
        series_ids=(series_catalog or {}).get(sid,{})
        if series_ids.get('tmdb'):result['catalog_key']='tv:'+series_ids['tmdb']
        elif series_ids.get('imdb'):result['_imdb_identity']=('tv',series_ids['imdb'])
    else:
        ids=row.get('ProviderIds') if isinstance(row.get('ProviderIds'),dict) else {}
        tmdb=str(ids.get('Tmdb') or '');imdb=str(ids.get('Imdb') or '')
        result['jellyfin_group']='movie:tmdb:'+tmdb if re.fullmatch(r'\d{1,12}',tmdb) else 'movie:imdb:'+imdb if re.fullmatch(r'tt\d{5,15}',imdb) else 'movie:jellyfin:'+jid
        if re.fullmatch(r'[1-9]\d{0,11}',tmdb):result['catalog_key']='movie:'+tmdb
        elif re.fullmatch(r'tt\d{5,15}',imdb):result['_imdb_identity']=('movie',imdb)
    streams=source.get('MediaStreams') if isinstance(source,dict) else None
    if isinstance(streams,list):
        for v in streams:
            if not isinstance(v,dict) or v.get('Type')!='Video' or str(v.get('Codec','')).lower() not in VIDEO_CODECS:continue
            w,h=v.get('Width'),v.get('Height')
            if type(w) is int and type(h) is int and 0<w<=8192 and 0<h<=4320:
                result['resolution']=f'{w}×{h}';break
    ticks=source.get('RunTimeTicks') if isinstance(source,dict) else None
    if type(ticks) in (float,int) and math.isfinite(ticks) and 0<ticks<=28800*10**7:result['duration']=round(ticks/10**7)
    images=row.get('ImageTags') if isinstance(row.get('ImageTags'),dict) else {}
    if images.get('Primary'):result['poster_ref']=jid
    elif kind=='Episode' and guid(row.get('SeriesId')) and row.get('SeriesPrimaryImageTag'):result['poster_ref']=row['SeriesId']
    if isinstance(row.get('BackdropImageTags'),list) and row['BackdropImageTags']:result['backdrop_ref']=jid
    elif guid(row.get('ParentBackdropItemId')) and isinstance(row.get('ParentBackdropImageTags'),list) and row['ParentBackdropImageTags']:result['backdrop_ref']=row['ParentBackdropItemId']
    return result

def map_items(rows):
    result={}
    series_catalog={}
    for row in rows:
        if not isinstance(row,dict) or row.get('Type')!='Series':continue
        id=guid(row.get('Id'));ids=row.get('ProviderIds') if isinstance(row.get('ProviderIds'),dict) else {}
        tmdb=str(ids.get('Tmdb') or '')
        imdb=str(ids.get('Imdb') or '')
        if id:
            series_catalog[id]={'tmdb':tmdb if re.fullmatch(r'[1-9]\d{0,11}',tmdb) else '',
                                'imdb':imdb if re.fullmatch(r'tt\d{5,15}',imdb) else ''}
    for row in rows:
        if not isinstance(row,dict) or row.get('Type') not in ('Movie','Episode') or row.get('IsPlaceHolder') is True or row.get('IsMissing') is True:continue
        sources=row.get('MediaSources') if isinstance(row.get('MediaSources'),list) else []
        valid=[s for s in sources if isinstance(s,dict) and local_id(s.get('Path'))]
        if not valid and local_id(row.get('Path')):valid=[row]
        for source in valid:
            id=local_id(source.get('Path'));info=metadata(row,source,series_catalog)
            if id and info:result.setdefault(id,info)
    return result

def snapshot(root):
    token=key(root)
    if not token:return {},'not_configured'
    cache_id=hashlib.sha256(token.encode()).digest()
    with LOCK:
        old=CACHE.get(cache_id)
        if old and time.monotonic()-old[0]<30:return old[1],old[2]
        items=[];status='ready'
        try:
            begin=time.monotonic()
            for offset in range(0,3000,250):
                raw,_=get(token,'/Items',{'Recursive':'true','IncludeItemTypes':'Movie,Episode,Series','Fields':'Path,Overview,ProviderIds,MediaSources,MediaStreams','EnableImages':'true','EnableUserData':'false','StartIndex':offset,'Limit':250},5*1024**2)
                data=json.loads(raw);rows=data.get('Items')
                if not isinstance(rows,list):raise ValueError('Invalid metadata response')
                items.extend(rows[:250])
                if len(rows)<250 or time.monotonic()-begin>6:break
            result=map_items(items)
        except (requests.RequestException,RuntimeError,ValueError,TypeError,AttributeError):
            result={};status='unavailable'
        CACHE.clear();CACHE[cache_id]=(time.monotonic(),result,status)
        return result,status

def image(root,ref,backdrop=False):
    token=key(root)
    if not token or not guid(ref):raise RuntimeError('Artwork unavailable')
    raw,_=get(token,f'/Items/{ref}/Images/'+('Backdrop/0' if backdrop else 'Primary'),
              {'maxWidth':1280 if backdrop else 600,'quality':82,'format':'Jpg'},2*1024**2)
    if raw.startswith(b'\xff\xd8\xff'):return raw,'image/jpeg'
    if raw.startswith(b'\x89PNG\r\n\x1a\n'):return raw,'image/png'
    raise RuntimeError('Artwork unavailable')

def enrich(items,mapping,root=None):
    """Only attach metadata to files already validated by the authenticated local library."""
    # Only query external identifiers belonging to actual local files, never catalog search results.
    needed={mapping[id]['_imdb_identity'] for id in items if id in mapping and '_imdb_identity' in mapping[id] and not mapping[id].get('catalog_key')}
    crosswalk=movies_tmdb_catalog.resolve_imdb(root,needed) if root is not None and needed else {}
    for id,item in items.items():
        matched=mapping.get(id)
        if not matched:continue
        item.update({k:v for k,v in matched.items() if k not in ('poster_ref','backdrop_ref','_imdb_identity')})
        if not matched.get('catalog_key') and (resolved:=crosswalk.get(matched.get('_imdb_identity'))):
            item['catalog_key']=resolved
            if resolved.startswith('movie:'):item['jellyfin_group']='movie:tmdb:'+resolved.split(':')[1]
        if matched.get('poster_ref'):
            item.update(thumbnail='/api/movies/thumbnail/'+id,artwork_kind='poster')
        if matched.get('backdrop_ref'):
            item['backdrop']='/api/movies/backdrop/'+id
    return items
