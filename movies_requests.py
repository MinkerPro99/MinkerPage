"""Private manual requests. Requests do not search sources, approve or initiate transfers."""
from __future__ import annotations
import json, math, os, re, sqlite3, stat, time, uuid
from contextlib import closing
import requests
import movies_tmdb_catalog
import screenroom_open
import movies_helper_client
import movies_jellyfin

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
    c.execute('CREATE TABLE IF NOT EXISTS request_flow (key TEXT NOT NULL, scope TEXT NOT NULL, state TEXT NOT NULL, message TEXT NOT NULL, attempt TEXT NOT NULL, job_started INTEGER, updated INTEGER NOT NULL, PRIMARY KEY(key,scope))')
    c.execute('CREATE TABLE IF NOT EXISTS index_notice (key TEXT NOT NULL, job_started INTEGER NOT NULL, stage TEXT NOT NULL, created INTEGER NOT NULL, PRIMARY KEY(key,job_started,stage))')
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
    source=screenroom_open.source_info(key)
    if source:
        return {'id':'catalog-'+key.replace(':','-'),'catalog_key':key,'title':source['title'],'year':str(source['year']),'type':'movie','stored':False,'downloadable':False}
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
    with closing(database(root)) as c,c:
        c.execute('DELETE FROM wanted WHERE key=? AND scope=?',(key,wanted))
        c.execute('DELETE FROM request_flow WHERE key=? AND scope=?',(key,wanted))

ACTIVE={'starting','downloading','importing','indexing'}
NO_REGISTERED='No reviewed authorized source is registered for this catalog identity. No search or download job was sent to Seerr, Radarr/Sonarr, the indexer or SABnzbd.'
QUALITY_MISMATCH='A reviewed source exists, but it does not meet the selected resolution or file-size preference. Change quality preferences and retry.'
SOURCE_INELIGIBLE='The registered source is not verified as Full HD or higher. No download job was submitted.'
def flow(root,key,wanted):
    with closing(database(root)) as c:
        return c.execute('SELECT state,message,attempt,job_started,updated FROM request_flow WHERE key=? AND scope=?',(key,wanted)).fetchone()

def rows(root):
    with closing(database(root)) as c:
        result=[]
        for k,s,card,created,state,message,updated in c.execute('SELECT w.key,w.scope,w.card,w.created,f.state,f.message,f.updated FROM wanted w LEFT JOIN request_flow f ON w.key=f.key AND w.scope=f.scope ORDER BY w.created DESC LIMIT 1000'):
            source=screenroom_open.source_info(k) if not s else None
            status=state or ('requested' if source else 'no_source')
            reason=None
            if status=='no_source':
                if not source:
                    reason='source_not_registered';message=NO_REGISTERED
                elif source.get('resolution') not in ('1080p','1080p class','4K'):
                    reason='source_not_verified_hd';message=SOURCE_INELIGIBLE
                elif message==NO_REGISTERED:
                    reason='source_added';message='A reviewed source is now registered. Retry to check its eligibility.'
                else:
                    reason='quality_mismatch';message=QUALITY_MISMATCH
            result.append({'key':k,'scope':s,'card':json.loads(card),'created':created,'status':status,'reason':reason,'message':message or 'Select Start download to use the reviewed source.','updated':updated or created})
        return result

def quality(value):
    if value is None:return {'min':'1080','max':0}
    if not isinstance(value,dict) or set(value)!={'min','max'} or value['min'] not in ('1080','2160') or type(value['max']) not in (int,float) or not math.isfinite(value['max']) or not 0<=value['max']<=500:raise ValueError('Invalid quality preferences')
    return value

def _set(root,key,wanted,state,message,attempt,started=None,expected=None):
    now=int(time.time())
    with closing(database(root)) as c,c:
        if expected is not None:
            c.execute('UPDATE request_flow SET state=?,message=?,job_started=?,updated=? WHERE key=? AND scope=? AND attempt=? AND state!=?',(state,message,started,now,key,wanted,expected,'available'))
        else:
            c.execute('INSERT INTO request_flow VALUES (?,?,?,?,?,?,?) ON CONFLICT(key,scope) DO UPDATE SET state=excluded.state,message=excluded.message,attempt=excluded.attempt,job_started=excluded.job_started,updated=excluded.updated',(key,wanted,state,message,attempt,started,now))

def start_reviewed(root,key,wanted,prefs=None,retry=False):
    """Only an explicit request can start the existing fixed-license downloader.
    No query, indexer, NZB selection, arbitrary URLs, or background acquisition.
    The worker's own atomic single-job lock is still authoritative."""
    pref=quality(prefs);source=screenroom_open.source_info(key) if not wanted else None
    attempt=uuid.uuid4().hex;now=int(time.time())
    existing=flow(root,key,wanted)
    if existing and existing[0] in ACTIVE and now-existing[4]<120:return
    if existing and existing[0]=='available':return
    rejection=None
    if not source:rejection=NO_REGISTERED
    elif source.get('resolution') not in ('1080p','1080p class','4K'):rejection=SOURCE_INELIGIBLE
    elif (pref['min']=='2160' and source['resolution']!='4K') or (pref['max'] and source['size']>pref['max']*1024**3):rejection=QUALITY_MISMATCH
    if rejection:
        _set(root,key,wanted,'no_source',rejection,attempt)
        return
    # Preserve idempotence across web workers. Retry is a separate explicit click.
    with closing(database(root)) as c,c:
        c.execute('BEGIN IMMEDIATE')
        previous=c.execute('SELECT state,updated FROM request_flow WHERE key=? AND scope=?',(key,wanted)).fetchone()
        if previous and (not retry or previous[0]=='available' or (previous[0] in ACTIVE and now-previous[1]<120)):return
        c.execute('INSERT INTO request_flow VALUES (?,?,?,?,?,?,?) ON CONFLICT(key,scope) DO UPDATE SET state=excluded.state,message=excluded.message,attempt=excluded.attempt,job_started=NULL,updated=excluded.updated',(key,wanted,'starting','Approved source selected; starting download.',attempt,None,now))
    try:
        result=screenroom_open.request('GET','/status')
        supported=result.get('sources')
        if isinstance(supported,list) and key not in supported:
            _set(root,key,wanted,'blocked','The reviewed source is registered, but the downloader service needs its source registry update.',attempt,expected=attempt)
            return
        job=result.get('job') or {}
        if not isinstance(job,dict):job={}
        # Adopt an existing active transfer of this exact verified identity.
        if job.get('status') in ('downloading','importing'):
            if job.get('key')!=key:
                _set(root,key,wanted,'blocked','Another download is running. Retry when it finishes.',attempt,expected=attempt);return
        else:
            result=screenroom_open.request('POST','/start',{'key':key,'confirm':True})
            job=result.get('job') or {}
        if not isinstance(job,dict) or job.get('key')!=key or type(job.get('started')) is not int or job.get('status') not in ('downloading','importing','complete','error'):
            raise movies_helper_client.HelperUnavailable('Download start not confirmed.')
        _set(root,key,wanted,{'complete':'indexing','error':'failed'}.get(job['status'],job['status']),str(job.get('error') or job.get('message') or '')[:250],attempt,job['started'],expected=attempt)
    except (movies_helper_client.HelperUnavailable,movies_helper_client.HelperRejected) as exc:
        _set(root,key,wanted,'failed',str(exc)[:250]+' Check the library before retrying.',attempt,expected=attempt)

def reconcile(root,job,available,worker_ready=True):
    """Record observed states only. No acquisition starts here."""
    now=int(time.time())
    with closing(database(root)) as c,c:
        wanted=list(c.execute('SELECT w.key,w.scope,f.state,f.attempt,f.job_started,f.updated FROM wanted w LEFT JOIN request_flow f ON w.key=f.key AND w.scope=f.scope'))
        for key,s,state,attempt,started,updated in wanted:
            if (key,s) in available:
                if state!='available':
                    c.execute('INSERT INTO request_flow VALUES (?,?,?,?,?,?,?) ON CONFLICT(key,scope) DO UPDATE SET state=excluded.state,message=excluded.message,updated=excluded.updated',(key,s,'available','Verified local media is available.',attempt or uuid.uuid4().hex,started,now))
                continue
            if state=='available':
                c.execute('DELETE FROM request_flow WHERE key=? AND scope=?',(key,s));continue
            if state not in ACTIVE:continue
            if not worker_ready:
                if updated is not None and now-updated>=120:
                    c.execute('UPDATE request_flow SET state=?,message=?,updated=? WHERE key=? AND scope=? AND attempt=?',('failed','Downloader unavailable; the transfer outcome is not confirmed. Check before retrying.',now,key,s,attempt))
                continue
            if isinstance(job,dict) and job.get('key')==key and type(job.get('started')) is int and (job['started']==started or state=='starting' and started is None and job['started']>=updated-5):
                new={'downloading':'downloading','importing':'importing','complete':'indexing','error':'failed'}.get(job.get('status'))
                if new:
                    if new=='indexing' and type(job.get('finished')) is int and now-job['finished']>180:
                        new='failed';job={**job,'message':'Import completed but verified library metadata is still missing. Check Jellyfin before retrying.'}
                    message=str(job.get('error') or job.get('message') or {'downloading':'Receiving verified-source video.','importing':'Verifying and importing the completed file.','indexing':'Download imported; checking library metadata.','failed':'Download failed.'}[new])[:250]
                    c.execute('UPDATE request_flow SET state=?,message=?,job_started=?,updated=? WHERE key=? AND scope=? AND attempt=?',(new,message,job['started'],now,key,s,attempt))
                    continue
            if updated is not None and now-updated>=120:
                c.execute('UPDATE request_flow SET state=?,message=?,updated=? WHERE key=? AND scope=? AND attempt=?',('failed','Transfer status no longer confirmed. Check the library before retrying.',now,key,s,attempt))

def claim_notice(root,key,started,stage):
    # One notification per exact completed request/job/stage, globally
    # rate-limit metadata scans to protect the other server services.
    now=int(time.time())
    with closing(database(root)) as c,c:
        c.execute('BEGIN IMMEDIATE')
        exists=c.execute('SELECT 1 FROM request_flow WHERE key=? AND scope=? AND job_started=?',(key,'',started)).fetchone()
        if not exists:return False
        if c.execute('SELECT 1 FROM index_notice WHERE stage=? AND created>?',(stage,now-120)).fetchone():return False
        changed=c.execute('INSERT OR IGNORE INTO index_notice VALUES (?,?,?,?)',(key,started,stage,now)).rowcount
        c.execute('DELETE FROM index_notice WHERE created<?',(now-90*86400,))
        return changed==1

def notify_index(root,job,verified,indexed):
    """Only notify the existing local media servers about a verified reviewed
    file from an explicit request. Metadata-only; no service/acquisition calls."""
    if not isinstance(job,dict) or job.get('status')!='complete' or not verified:return
    key=job.get('key');started=job.get('started')
    if not valid_key(key) or not screenroom_open.source_info(key) or type(started) is not int:return
    try:
        if indexed:
            token=seerr_token(root)
            if not token or not claim_notice(root,key,started,'seerr'):return
            url=BASE+'/settings/jellyfin/sync';headers={'X-Api-Key':token};payload={'start':True,'cancel':False}
        else:
            token=movies_jellyfin.key(root)
            if not token or not claim_notice(root,key,started,'jellyfin'):return
            url=movies_jellyfin.BASE+'/Library/Media/Updated'
            headers={'Authorization':f'MediaBrowser Token="{token}"'}
            payload={'Updates':[{'Path':'/media/'+screenroom_open.relative_path(key)}]}
        with requests.Session() as session:
            session.trust_env=False
            with session.post(url,headers=headers,json=payload,timeout=(1,3),allow_redirects=False,stream=True) as response:
                # Normal media watchers remain the fallback; no retry storm.
                if response.status_code not in (200,204):return
    except (requests.RequestException,sqlite3.Error,OSError,RuntimeError,ValueError):pass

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
