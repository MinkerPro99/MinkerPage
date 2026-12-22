"""Private manual requests. Requests do not search sources, approve or initiate transfers."""
from __future__ import annotations
import json, os, re, sqlite3, stat, time
from contextlib import closing
import requests
import movies_tmdb_catalog

KEY=re.compile(r'(movie|tv):([1-9][0-9]{0,11})')
BASE='http://127.0.0.1:15055/api/v1'
STATUS={1:'unknown',2:'pending',3:'processing',4:'partial',5:'available',6:'deleted'}
REQUEST_STATUS={1:'pending approval',2:'approved',3:'declined'}

def valid_key(key):
    return isinstance(key,str) and KEY.fullmatch(key) is not None

def scope(key,season=None,episode=None):
    if not valid_key(key):raise ValueError('Invalid catalog identity')
    if season is None and episode is None:return ''
    if not key.startswith('tv:') or type(season) is not int or not 0<=season<=1000:raise ValueError('Invalid season')
    if episode is None:return str(season)
    if type(episode) is not int or not 1<=episode<=2000:raise ValueError('Invalid episode')
    return f'{season}:{episode}'

def database(root):
    path=root/'screenroom-requests.sqlite3'
    fd=os.open(path,os.O_CREAT|os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK,0o600)
    try:
        s=os.fstat(fd)
        if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_mode&0o077:raise RuntimeError('Private request storage unavailable')
    finally:os.close(fd)
    c=sqlite3.connect(path,timeout=3)
    c.execute('CREATE TABLE IF NOT EXISTS wanted (key TEXT NOT NULL, scope TEXT NOT NULL, card TEXT NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(key,scope))')
    return c

def title_card(root,key):
    if not valid_key(key):raise ValueError('Invalid catalog identity')
    with closing(movies_tmdb_catalog.database(root)) as c:
        record=c.execute('SELECT data FROM titles WHERE id=?',(key,)).fetchone()
        if not record:
            record=c.execute('SELECT data FROM pages WHERE key=?',('reviewed:'+key,)).fetchone()
    if record:
        card=json.loads(record[0])
        if isinstance(card,dict) and card.get('catalog_key')==key:return card
    return None

def add(root,key,season=None,episode=None):
    wanted=scope(key,season,episode)
    with closing(database(root)) as c,c:
        old=c.execute('SELECT card FROM wanted WHERE key=? AND scope=?',(key,wanted)).fetchone()
        if old:return True
        card=title_card(root,key)
        if not card:return False
        c.execute('BEGIN IMMEDIATE')
        if c.execute('SELECT count(*) FROM wanted').fetchone()[0]>=1000:raise ValueError('Request list is full')
        c.execute('INSERT OR IGNORE INTO wanted VALUES (?,?,?,?)',(key,wanted,json.dumps(card,separators=(',',':')),int(time.time())))
    return True

def remove(root,key,season=None,episode=None):
    wanted=scope(key,season,episode)
    with closing(database(root)) as c,c:c.execute('DELETE FROM wanted WHERE key=? AND scope=?',(key,wanted))

def rows(root):
    with closing(database(root)) as c:
        return [{'key':k,'scope':s,'card':json.loads(card),'created':created} for k,s,card,created in c.execute('SELECT key,scope,card,created FROM wanted ORDER BY created DESC LIMIT 1000')]

def seerr_token(root):
    try:
        fd=os.open(root/'seerr-token.txt',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        with os.fdopen(fd,'r',encoding='utf8') as f:
            s=os.fstat(f.fileno())
            if not stat.S_ISREG(s.st_mode) or s.st_uid!=os.geteuid() or s.st_mode&0o077 or s.st_size>512:return ''
            t=f.read().strip()
            # Accept printable non-space ASCII, including Base64 punctuation, but never control characters.
            return t if re.fullmatch(r'[!-~]{16,256}',t) else ''
    except (OSError,UnicodeError):return ''

def seerr_status(root,key):
    """Read ONLY exact catalog metadata & request state. No use of returned URLs,
    credentials, users, release information or service actions."""
    if not valid_key(key):raise ValueError('Invalid catalog identity')
    token=seerr_token(root)
    if not token:return {'configured':False,'key':key,'status':'not configured','requests':[]}
    kind,identifier=key.split(':')
    try:
        with requests.Session() as s:
            s.trust_env=False
            with s.get(f'{BASE}/{kind}/{identifier}',headers={'X-Api-Key':token,'Accept':'application/json'},timeout=(2,5),stream=True,allow_redirects=False) as r:
                if r.status_code!=200:raise RuntimeError('Seerr unavailable')
                buf=bytearray()
                for b in r.iter_content(32768):
                    buf.extend(b)
                    if len(buf)>2*1024*1024:raise RuntimeError('Response too large')
        d=json.loads(buf)
        if not isinstance(d,dict) or d.get('id')!=int(identifier):raise ValueError('Identity mismatch')
        info=d.get('mediaInfo') or {}
        if not isinstance(info,dict) or (info and info.get('tmdbId')!=int(identifier)):raise ValueError('Identity mismatch')
        out=[]
        for row in (info.get('requests') or [])[:50]:
            if not isinstance(row,dict) or type(row.get('id')) is not int or row['id']<=0 or row.get('status') not in REQUEST_STATUS:continue
            out.append({'id':row['id'],'status':REQUEST_STATUS[row['status']]})
        return {'configured':True,'key':key,'status':STATUS.get(info.get('status'),'unknown'),'requests':out}
    except (requests.RequestException,RuntimeError,ValueError,TypeError,AttributeError):
        return {'configured':True,'key':key,'status':'unavailable','requests':[]}
