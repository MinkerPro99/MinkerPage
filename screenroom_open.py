#!/usr/bin/env python3
"""Explicit opt-in downloads of a fixed set of reviewed, openly licensed films.
No arbitrary URL, indexer search, automatic acquisition, or executable content.
The unprivileged helper performs the existing video validation and publication.
"""
from __future__ import annotations
import argparse
import http.client
import hashlib
import http.server
import json
import os
import shutil
import socketserver
import tempfile
import threading
import time
import urllib.request
import uuid
from pathlib import Path

from movies_helper_client import LocalConnection, request as helper_request, HelperUnavailable, HelperRejected

GIB=1024**3
ACTIVE={'downloading','importing'}
SOCKET='/home/minkerpro99/.local/share/screenroom-open/control.sock'
# Fixed file identities, verified public file pages and HTTP Content-Length.
SOURCES={
    'movie:45745': dict(title='Sintel',year=2010,size=253111686,resolution='1080p',duration=888,
        url='https://upload.wikimedia.org/wikipedia/commons/transcoded/f/f1/Sintel_movie_4K.webm/Sintel_movie_4K.webm.1080p.vp9.webm',
        credit='Blender Foundation / Durian Open Movie project · CC BY 3.0',
        license='https://creativecommons.org/licenses/by/3.0/',
        source_link='https://commons.wikimedia.org/wiki/File:Sintel_movie_4K.webm'),
    'movie:9761': dict(title='Elephants Dream',year=2006,size=825466073,resolution='1080p',duration=658,
        url='https://upload.wikimedia.org/wikipedia/commons/2/28/Elephants_Dream_%282006%29_1080p24.webm',
        credit='Orange Open Movie Project / Blender Foundation · CC BY 2.5',
        license='https://creativecommons.org/licenses/by/2.5/',
        source_link='https://commons.wikimedia.org/wiki/File:Elephants_Dream_(2006)_1080p24.webm'),
    'movie:10378': dict(title='Big Buck Bunny',year=2008,size=300466178,resolution='1080p',duration=635,
        url='https://upload.wikimedia.org/wikipedia/commons/transcoded/c/c0/Big_Buck_Bunny_4K.webm/Big_Buck_Bunny_4K.webm.1080p.vp9.webm',
        credit='Blender Foundation / Peach Open Movie Project · CC BY 3.0',license='https://creativecommons.org/licenses/by/3.0/',source_link='https://commons.wikimedia.org/wiki/File:Big_Buck_Bunny_4K.webm'),
    'movie:133701': dict(title='Tears of Steel',year=2012,size=571346576,resolution='1080p',duration=734,
        url='https://upload.wikimedia.org/wikipedia/commons/c/cb/Tears_of_Steel_1080p.webm',
        credit='Blender Foundation / Mango Open Movie Project · CC BY 3.0',license='https://creativecommons.org/licenses/by/3.0/',source_link='https://commons.wikimedia.org/wiki/File:Tears_of_Steel_1080p.webm'),
    'movie:593048': dict(title='Spring',year=2019,size=81781205,resolution='1080p class',duration=464,
        url='https://upload.wikimedia.org/wikipedia/commons/a/a5/Spring_-_Blender_Open_Movie.webm',
        credit='Blender Foundation · CC BY 4.0',license='https://creativecommons.org/licenses/by/4.0/',source_link='https://commons.wikimedia.org/wiki/File:Spring_-_Blender_Open_Movie.webm'),
    'movie:1062079': dict(title='Charge',year=2022,size=223478979,resolution='4K',duration=263,
        url='https://upload.wikimedia.org/wikipedia/commons/7/7a/Charge_-_Blender_Open_Movie-full_movie.webm',
        credit='Blender Foundation · CC BY 4.0',license='https://creativecommons.org/licenses/by/4.0/',source_link='https://commons.wikimedia.org/wiki/File:Charge_-_Blender_Open_Movie-full_movie.webm'),
    'movie:358332': dict(title='Cosmos Laundromat',year=2015,size=594685641,resolution='1080p class',duration=731,
        url='https://upload.wikimedia.org/wikipedia/commons/3/36/Cosmos_Laundromat_-_First_Cycle_-_Official_Blender_Foundation_release.webm',
        credit='Blender Foundation · CC BY-SA 3.0',license='https://creativecommons.org/licenses/by-sa/3.0/',source_link='https://commons.wikimedia.org/wiki/File:Cosmos_Laundromat_-_First_Cycle_-_Official_Blender_Foundation_release.webm'),
    'movie:1177628': dict(title='Wing It!',year=2023,size=36196718,resolution='1080p',duration=238,
        url='https://upload.wikimedia.org/wikipedia/commons/3/38/WING_IT%21_-_Blender_Open_Movie-full_movie.webm',
        credit='Blender Foundation · CC BY 4.0',license='https://creativecommons.org/licenses/by/4.0/',source_link='https://commons.wikimedia.org/wiki/File:WING_IT!_-_Blender_Open_Movie-full_movie.webm'),
    # Creator's official watch/download page links this exact Internet Archive
    # original; Archive metadata supplies length, resolution and SHA-1.
    'movie:20529': dict(title='Sita Sings the Blues',year=2008,size=4428753160,resolution='1080p',duration=4891,
        url='https://dn800305.us.archive.org/0/items/Sita_Sings_the_Blues/Sita_Sings_the_Blues_1080p.mp4',
        extension='.mp4',codec='H264',sha1='2a620870613efd2cb8a74d00e7814d36f03e215d',
        credit='Nina Paley · creator-published download, CC0',license='https://creativecommons.org/publicdomain/zero/1.0/',
        source_link='https://www.sitasingstheblues.com/watch.html'),
}

def source_info(key):
    source=SOURCES.get(key)
    if not source:return None
    data={k:source[k] for k in ('title','year','size','resolution','duration','credit','license','source_link')}
    data['container']='MP4' if extension(key)=='.mp4' else 'WebM'
    if source.get('codec'):data['codec']=source['codec']
    elif source['url'].endswith('.1080p.vp9.webm'):data['codec']='VP9'
    return data

def extension(key):
    ext=SOURCES[key].get('extension','.webm')
    if ext not in ('.webm','.mp4'):raise ValueError('Unsupported reviewed video container')
    return ext

def canonical(key):
    s=SOURCES[key];title=s['title'].replace('!','');return f"{title} ({s['year']}) [tmdbid-{key.split(':')[1]}]"

def filename(key):return canonical(key)+extension(key)
def relative_path(key):return f'movies/{canonical(key)}/{filename(key)}'

class Refused(Exception):pass

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): raise Refused('The verified source changed its download address.')

def open_source(source):
    req=urllib.request.Request(source['url'],headers={'User-Agent':'Screenroom/1.0 (https://minkerpage.ch)', 'Accept-Encoding':'identity'})
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),NoRedirect()).open(req,timeout=25)

def atomic_json(path,value):
    fd,name=tempfile.mkstemp(dir=path.parent,prefix='.open-')
    try:
        with os.fdopen(fd,'w') as f:json.dump(value,f);f.flush();os.fsync(f.fileno())
        os.replace(name,path)
    finally:Path(name).unlink(missing_ok=True)

class Downloader:
    def __init__(self,media,state,staging,helper_state):
        self.media=media.resolve(strict=True);self.state=state.resolve(strict=True)
        self.staging=staging.resolve(strict=True);self.helper_state=helper_state.resolve(strict=True)
        self.lock=threading.Lock();self.job=None
        try:
            saved=json.loads((self.state/'job.json').read_text())
            if isinstance(saved,dict) and saved.get('key') in SOURCES:
                self.job=saved
                if saved.get('status') in ACTIVE:
                    self.job={**saved,'status':'error','error':'Service restarted. Inspect the library before requesting another download.'}
                    atomic_json(self.state/'job.json',self.job)
        except (OSError,ValueError):pass

    def status(self):
        with self.lock:return dict(self.job) if self.job else None

    def update(self,**fields):
        with self.lock:
            self.job.update(fields);atomic_json(self.state/'job.json',self.job)

    def start(self,key):
        if not isinstance(key,str) or key not in SOURCES:raise Refused('No reviewed download source for this title.')
        s=SOURCES[key];base=canonical(key);target=self.media/'movies'/base/filename(key)
        with self.lock:
            if self.job and self.job['status'] in ACTIVE:raise Refused('A licensed download is already running.')
            if target.is_file():raise Refused('This file is already in your library. Refresh Jellyfin metadata.')
            try:available=helper_request('GET','/status').get('autoImport') is True
            except (HelperUnavailable,HelperRejected):available=False
            if not available:raise Refused('The media importer is unavailable.')
            folder=self.staging/base;marker_dir=self.staging/'.screenroom-completed'
            if folder.is_symlink() or marker_dir.is_symlink() or not marker_dir.is_dir():raise Refused('Import staging is unavailable.')
            folder.mkdir(mode=0o700,exist_ok=True)
            if any(folder.iterdir()):raise Refused('An earlier file remains in staging. Review it before downloading again.')
            if shutil.disk_usage(folder).free<2*s['size']+15*GIB:raise Refused('Not enough free disk space; 15 GiB reserved.')
            self.job={'key':key,'id':'catalog-'+key.replace(':','-'),'title':s['title'],'status':'downloading','received':0,'total':s['size'],'started':int(time.time())}
            atomic_json(self.state/'job.json',self.job)
            threading.Thread(target=self.run,args=(key,folder,marker_dir),daemon=True).start()
            return dict(self.job)

    def run(self,key,folder,marker_dir):
        s=SOURCES[key];base=canonical(key);partial=folder/'.download.part';final=folder/filename(key);received=0
        digest=hashlib.sha1(usedforsecurity=False) if s.get('sha1') else None
        expected_type={'.webm':'video/webm','.mp4':'video/mp4'}[extension(key)]
        try:
            start=time.monotonic();last=start
            with open_source(s) as response:
                if response.status!=200 or int(response.headers.get('Content-Length',0))!=s['size'] or response.headers.get_content_type()!=expected_type:
                    raise Refused('The reviewed source no longer matches its expected size or video type.')
                with partial.open('xb') as out:
                    while chunk:=response.read(256*1024):
                        received+=len(chunk)
                        if received>s['size'] or time.monotonic()-start>3600:raise Refused('Download exceeded its expected size or time limit.')
                        out.write(chunk)
                        if digest is not None:digest.update(chunk)
                        if time.monotonic()-last>=1:self.update(received=received);last=time.monotonic()
                    out.flush();os.fsync(out.fileno())
            if received!=s['size']:raise Refused('Incomplete download; nothing imported.')
            if digest is not None and digest.hexdigest()!=s['sha1']:raise Refused('The downloaded file does not match its reviewed checksum; nothing imported.')
            # Only a complete, fixed-size video is submitted to the existing sandboxed importer.
            os.link(partial,final,follow_symlinks=False);partial.unlink()
            job_id=str(uuid.uuid4())
            if helper_request('POST','/track',{'ids':[job_id],'kind':'movie','confirm':True}).get('tracked') is not True:
                raise Refused('The completed file is held in staging because tracking failed.')
            atomic_json(marker_dir/(job_id+'.json'),{'ok':True,'folder':folder.name,'files':[final.name]})
            self.update(status='importing',received=received)
            tracker=self.helper_state/'tracked'/(job_id+'.json')
            end=time.monotonic()+1800
            while time.monotonic()<end:
                try:
                    data=json.loads(tracker.read_text())
                    if data.get('status')=='imported':
                        target=self.media/'movies'/base/final.name
                        if target.is_file() and not target.is_symlink() and target.stat().st_size==s['size']:
                            self.update(status='complete',message='Imported; waiting for Jellyfin metadata.',finished=int(time.time()))
                            return
                        raise Refused('Importer reported completion, but the library file was not verified.')
                    if data.get('status') in ('held','failed'):raise Refused('The existing media importer held this file; check its status.')
                except (OSError,ValueError):pass
                time.sleep(3)
            raise Refused('Import not yet confirmed. Check the existing importer before retrying.')
        except (Refused,OSError,ValueError,http.client.HTTPException,HelperUnavailable,HelperRejected) as e:
            self.update(status='error',error=str(e) if isinstance(e,Refused) else 'Download or import failed. No unverified file published by this service.')
        finally:
            partial.unlink(missing_ok=True)

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def answer(self,data,status=200):
        body=json.dumps(data).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    def do_GET(self):
        if self.path=='/status':self.answer({'job':self.server.downloader.status(),'sources':list(SOURCES)})
        else:self.answer({'error':'Unknown action'},404)
    def do_POST(self):
        if self.path!='/start':self.answer({'error':'Unknown action'},404);return
        try:
            n=int(self.headers.get('Content-Length',0))
            if not 0<n<=512:raise Refused('Invalid request.')
            data=json.loads(self.rfile.read(n))
            if not isinstance(data,dict) or set(data)!={'key','confirm'} or data['confirm'] is not True:raise Refused('Explicit download selection required.')
            self.answer({'job':self.server.downloader.start(data['key'])},202)
        except Refused as e:self.answer({'error':str(e)},400)
        except (ValueError,TypeError,OSError):self.answer({'error':'Invalid request or staging unavailable.'},400)

class Server(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):daemon_threads=True

def request(method,route,data=None):
    if (method,route) not in {('GET','/status'),('POST','/start')}:raise ValueError('Invalid action')
    path=Path(os.environ.get('SCREENROOM_OPEN_SOCKET',SOCKET))
    if not path.is_absolute() or not path.is_socket() or path.is_symlink():raise HelperUnavailable('Licensed download service is not installed.')
    conn=LocalConnection(str(path))
    try:
        conn.request(method,route,body=json.dumps(data) if data is not None else None,headers={'Content-Type':'application/json'})
        resp=conn.getresponse();body=resp.read(8193)
        if len(body)>8192:raise ValueError()
        value=json.loads(body)
        if resp.status>=400:raise HelperRejected(str(value.get('error','Download rejected.'))[:250])
        if not isinstance(value,dict):raise ValueError()
        return value
    except (OSError,http.client.HTTPException,ValueError):raise HelperUnavailable('Licensed download service is unavailable.') from None
    finally:conn.close()

if __name__=='__main__':
    p=argparse.ArgumentParser()
    for param in ('media','state','staging','helper-state'):p.add_argument('--'+param,required=True,type=Path)
    a=p.parse_args();os.umask(0o077)
    worker=Downloader(a.media,a.state,a.staging,a.helper_state);sock=worker.state/'control.sock'
    if sock.exists() and not sock.is_socket():raise RuntimeError('Refusing to replace non-socket')
    sock.unlink(missing_ok=True)
    with Server(str(sock),Handler) as server:
        os.chmod(sock,0o600);server.downloader=worker;server.serve_forever()
