"""Optional, attributed poster metadata for explicit searches. No media retrieval."""
from __future__ import annotations
import concurrent.futures
import os
import re
import stat
import unicodedata
from urllib.parse import quote, unquote, urlsplit
import requests
import movies_discovery


def words(value):
    s=unicodedata.normalize('NFKD',str(value or '')).casefold()
    return re.findall(r'[a-z0-9]+',''.join(c for c in s if not unicodedata.combining(c)))


def matching(candidate,release,kind):
    name=words(candidate.get('title')); label=words(release)
    if not name or not label or label[:len(name)]!=name or candidate.get('type')!=kind:return False
    after=label[len(name):]
    if after and not re.fullmatch(r'(?:19|20)\d{2}|s\d{1,2}e\d{1,3}|s\d{1,2}|\d{3,4}[pi]|4k|uhd|web|webrip|bluray|bdrip|hdtv|remux|hdr|dv|x264|x265|hevc|h264|h265|dvd|multi|german|english|complete',after[0]):return False
    year=str(candidate.get('year') or '')
    if kind=='movie' and after and re.fullmatch(r'(?:19|20)\d{2}',after[0]) and year and after[0]!=year:return False
    return True


def token(root):
    path=root/'tmdb-token.txt'
    try:
        fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'r',encoding='utf-8') as file:
            meta=os.fstat(file.fileno())
            if not stat.S_ISREG(meta.st_mode) or meta.st_uid!=os.geteuid() or meta.st_mode&0o077 or meta.st_size>4096:return ''
            value=file.read().strip()
            return value if re.fullmatch(r'[A-Za-z0-9._-]{20,4096}',value) else ''
    except (OSError,UnicodeError):return ''


def tmdb(query,key,kind):
    data=[]
    choices=('movie','tv') if kind=='all' else ('movie',) if kind=='movie' else ('tv',)
    for choice in choices:
        with requests.get(f'https://api.themoviedb.org/3/search/{choice}',params={'query':query,'include_adult':'false','language':'en-US'},headers={'Authorization':'Bearer '+key,'Accept':'application/json','User-Agent':'Screenroom/1.0 (private media metadata)'},timeout=(3,5),allow_redirects=False,stream=True) as response:
            if response.status_code!=200:continue
            raw=bytearray()
            for chunk in response.iter_content(16384):
                raw.extend(chunk)
                if len(raw)>512*1024:raise ValueError('Metadata response too large')
            import json
            results=json.loads(raw).get('results',[])
        for item in results[:20]:
            if not isinstance(item,dict) or item.get('adult') is True:continue
            poster=item.get('poster_path'); name=item.get('title' if choice=='movie' else 'name'); year=str(item.get('release_date' if choice=='movie' else 'first_air_date') or '')[:4]
            if not isinstance(name,str) or not isinstance(poster,str) or not re.fullmatch(r'/[a-zA-Z0-9_-]+\.(?:jpg|png|webp)',poster):continue
            data.append({'title':name,'type':'movie' if choice=='movie' else 'series','year':year,'thumbnail':'https://image.tmdb.org/t/p/w500'+poster,'source':'TMDB','source_link':'https://www.themoviedb.org'})
    return data


def public_candidates(query,kind,key=''):
    # Only send the explicit user search text, never indexer links/release IDs/credentials.
    query=re.sub(r'\s+',' ',query).strip()[:100]
    if not query:return []
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as pool:
        work=[]
        if key:work.append(pool.submit(tmdb,query,key,kind))
        if kind!='series':work.append(pool.submit(movies_discovery._wiki,query))
        if kind!='movie':work.append(pool.submit(movies_discovery._tv,query))
        rows=[]
        for task in work:
            try:rows.extend(task.result())
            except (requests.RequestException,RuntimeError,ValueError,TypeError,KeyError,AttributeError):pass
    out=[]
    for item in rows:
        if not isinstance(item,dict) or not isinstance(item.get('title'),str):continue
        image=item.get('thumbnail')
        if not isinstance(image,str):continue
        try:u=urlsplit(image)
        except ValueError:continue
        if u.scheme!='https' or u.username or u.password:continue
        if u.hostname=='upload.wikimedia.org' and u.path.startswith('/wikipedia/commons/'):
            file=unquote(u.path.rsplit('/',1)[-1]);source='Wikimedia Commons';link='https://commons.wikimedia.org/wiki/File:'+quote(file)
        elif u.hostname=='static.tvmaze.com':source='TVmaze (CC BY-SA)';link=item.get('source_link') or 'https://www.tvmaze.com/'
        elif u.hostname=='image.tmdb.org' and key:source='TMDB';link='https://www.themoviedb.org'
        else:continue
        out.append({'title':item['title'][:180],'type':item.get('type'),'year':str(item.get('year') or '')[:4],'thumbnail':image,'source':source,'source_link':link,'duration':item.get('duration')})
    return out


def choose(candidates,release,kind):
    matched=[i for i in candidates if matching(i,release,kind)]
    if not matched:return None
    # Longest exact name wins. Refuse ambiguous same-title releases with different years.
    longest=max(len(words(i['title'])) for i in matched);matched=[i for i in matched if len(words(i['title']))==longest]
    years={i['year'] for i in matched if i.get('year')}
    if kind=='movie' and len(years)>1:return None
    return matched[0]
