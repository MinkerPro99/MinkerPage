#!/usr/bin/env python3
"""Private unprivileged media helper. Only a same-host Unix socket, no HTTP port.
One explicit CPU-limited HEVC job at a time. Never overwrites or deletes a source.
"""
from __future__ import annotations
import argparse
import base64
import errno
import hashlib
import http.server
import json
import math
import os
import re
import shutil
import socketserver
import stat
import subprocess
import tempfile
import threading
import time
from pathlib import Path
from itertools import islice

VIDEO={'.mp4','.m4v','.mkv','.mov','.webm'}
GIB=1024**3
ID=re.compile(r'^local-[0-9a-f]{32}$')
NZO=re.compile(r'^(?:SABnzbd_nzo_[A-Za-z0-9_-]{1,100}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})$')
EPISODE=re.compile(r'(?i)S(\d{1,2})[ ._-]*E(\d{1,3})')

class Refused(Exception): pass

class Helper:
    def __init__(self, media: Path, state: Path, staging: Path | None=None, ffmpeg='/usr/bin/ffmpeg', ffprobe='/usr/bin/ffprobe'):
        self.media=media.resolve(strict=True); self.state=state.resolve(strict=True)
        if not self.media.is_dir() or not self.state.is_dir(): raise RuntimeError('Invalid directories')
        self.ffmpeg=ffmpeg;self.ffprobe=ffprobe
        self.lock=threading.Lock(); self.job=None
        self.staging=staging.resolve(strict=True) if staging else None
        self.tracked=self.state/'tracked';self.tracked.mkdir(mode=0o700,exist_ok=True)
        self.import_lock=threading.Lock()
        self.inspect_lock=threading.BoundedSemaphore(2);self.metadata_cache={};self.preview_cache={}
        if self.staging:threading.Thread(target=self.watch,daemon=True).start()

    def record(self,key,data):
        fd,name=tempfile.mkstemp(dir=self.tracked,prefix='.tracking-')
        with os.fdopen(fd,'w') as f:json.dump(data,f)
        os.replace(name,self.tracked/(key+'.json'))

    def track(self,ids,kind):
        if self.staging is None or self.staging.is_symlink():raise Refused('Auto-import staging is not configured.')
        if not isinstance(ids,list) or not 1<=len(ids)<=10 or any(not isinstance(x,str) or not NZO.fullmatch(x) for x in ids) or kind not in ('movie','series'):
            raise Refused('Invalid download selection.')
        with self.import_lock:
            for key in ids:
                p=self.tracked/(key+'.json')
                if not p.exists():self.record(key,{'kind':kind,'status':'waiting','created':int(time.time())})
        return {'tracked':True}

    def import_status(self):
        out=[]
        with self.import_lock:
            for path in sorted(self.tracked.glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:15]:
                try:
                    if path.is_symlink() or path.stat().st_size>8192:continue
                    data=json.loads(path.read_text());out.append({k:data[k] for k in ('status','message','output','created','libraryIds') if k in data})
                except (OSError,ValueError,TypeError):continue
        return out

    def tracked_import(self,key):
        """Read one exact job's sanitized status; never initiate an import."""
        if not isinstance(key,str) or not NZO.fullmatch(key):raise Refused('Invalid download selection.')
        with self.import_lock:
            path=self.tracked/(key+'.json')
            try:
                fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,'r',encoding='utf8') as source:
                    info=os.fstat(source.fileno())
                    if not stat.S_ISREG(info.st_mode) or info.st_size>8192:raise Refused('Import status unavailable.')
                    data=json.load(source)
                if not isinstance(data,dict):raise ValueError()
                status=data.get('status')
                if status not in ('waiting','importing','imported','held','failed'):raise ValueError()
                ids=data.get('libraryIds',[])
                if not isinstance(ids,list):raise ValueError()
                return {'id':key,'status':status,'libraryIds':[i for i in ids[:30] if isinstance(i,str) and ID.fullmatch(i)]}
            except FileNotFoundError:return {'id':key,'status':'untracked','libraryIds':[]}
            except (OSError,ValueError,TypeError):raise Refused('Import status unavailable.') from None

    def watch(self):
        while True:
            try:self.check_imports()
            except Exception:pass
            time.sleep(3)

    def check_imports(self):
        markers=self.staging/'.screenroom-completed'
        if not markers.is_dir() or markers.is_symlink():return
        for tracker in sorted(self.tracked.glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:100]:
            key=tracker.stem
            if not NZO.fullmatch(key) or tracker.is_symlink():continue
            try:
                with self.import_lock:
                    if tracker.stat().st_size>8192:continue
                    data=json.loads(tracker.read_text())
                    if data.get('status') not in ('waiting','importing'):continue
                    if int(time.time())-int(data.get('created',0))>7*86400:
                        self.record(key,{**data,'status':'failed','message':'Completion was not confirmed within seven days.'});continue
                    marker=markers/(key+'.json')
                    if not marker.is_file() or marker.is_symlink() or marker.stat().st_size>128*1024 or time.time()-marker.stat().st_mtime<5:continue
                    job=json.loads(marker.read_text())
                    self.record(key,{**data,'status':'importing'})
                try:
                    files=self.import_job(job,data['kind'])
                    result={**data,'status':'imported','output':', '.join(i['title'] for i in files)[:680],'libraryIds':[i['id'] for i in files],'message':'Video structure checked; '+('ClamAV scan passed.' if shutil.which('clamscan') else 'Antivirus not installed; no malware guarantee.')}
                except Refused as e:result={**data,'status':'held','message':str(e)}
                except (OSError,ValueError,TypeError):result={**data,'status':'held','message':'Import could not be verified. Files remain in staging.'}
                with self.import_lock:self.record(key,result)
            except (OSError,ValueError,TypeError):continue

    @staticmethod
    def component(value):
        name=re.sub(r'[^\w .()\[\]-]','_',value).strip(' .')[:150]
        return name or 'Unidentified'

    @staticmethod
    def identity(info):
        return (info.st_dev,info.st_ino,info.st_size,info.st_mtime_ns)

    def publish_import(self,src,target,before):
        """Publish a verified local video without overwriting; retain staging on failure."""
        expected=self.identity(before)
        if self.identity(src.stat(follow_symlinks=False))!=expected:
            raise Refused('The staging video changed during import.')
        try:
            os.link(src,target,follow_symlinks=False)
        except OSError as exc:
            if exc.errno!=errno.EXDEV:raise
            # systemd ReadWritePaths can create separate mounts even on one disk.
            # Stage privately on the destination mount, then link atomically there.
            if shutil.disk_usage(target.parent).free<before.st_size+15*GIB:
                raise Refused('Not enough space for the verified import copy; file remains in staging.')
            with tempfile.NamedTemporaryFile(dir=target.parent,prefix='.screenroom-copy-') as tmp:
                digest=hashlib.sha256()
                fd=os.open(src,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,'rb') as source:
                    opened=os.fstat(source.fileno())
                    if not stat.S_ISREG(opened.st_mode) or self.identity(opened)!=expected:
                        raise Refused('The staging video changed during import.')
                    while chunk:=source.read(1024*1024):
                        digest.update(chunk);tmp.write(chunk)
                    if self.identity(os.fstat(source.fileno()))!=expected:
                        raise Refused('The staging video changed during import.')
                tmp.flush();os.fsync(tmp.fileno())
                if os.fstat(tmp.fileno()).st_size!=before.st_size:
                    raise Refused('The import copy size did not match; file remains in staging.')
                tmp.seek(0);verified=hashlib.sha256()
                while chunk:=tmp.read(1024*1024):verified.update(chunk)
                if verified.digest()!=digest.digest() or self.identity(src.stat(follow_symlinks=False))!=expected:
                    raise Refused('The import copy could not be verified; file remains in staging.')
                os.link(tmp.name,target,follow_symlinks=False)
        if self.identity(src.stat(follow_symlinks=False))!=expected:
            target.unlink(missing_ok=True);raise Refused('The staging video changed during import.')
        # Make the directory entry durable before removing the staging copy.
        directory=os.open(target.parent,os.O_RDONLY|os.O_DIRECTORY)
        try:os.fsync(directory)
        finally:os.close(directory)

    def import_job(self,job,kind):
        if not isinstance(job,dict) or job.get('ok') is not True:raise Refused('SABnzbd did not report successful post-processing; download held.')
        relative=Path(str(job.get('folder','')))
        if relative.is_absolute() or not relative.parts or any(p in ('.','..') or p.startswith('.') for p in relative.parts):raise Refused('Unsafe completed-download folder.')
        folder=self.staging/relative
        if not folder.is_dir() or any(self.staging.joinpath(*relative.parts[:i]).is_symlink() for i in range(1,len(relative.parts)+1)) or not folder.resolve().is_relative_to(self.staging):raise Refused('Unsafe completed-download folder.')
        declared=job.get('files')
        if isinstance(declared,list) and declared:
            paths=[]
            for r in declared[:100]:
                if not isinstance(r,str):continue
                rel=Path(r)
                if rel.is_absolute() or '..' in rel.parts:continue
                paths.append(folder/rel)
        else:paths=list(islice(folder.rglob('*'),500))
        videos=sorted({p for p in paths if self.eligible(folder,p) and 'sample' not in p.stem.lower()},key=lambda p:p.stat().st_size,reverse=True)
        if not videos:videos=sorted({p for p in islice(folder.rglob('*'),500) if self.eligible(folder,p) and 'sample' not in p.stem.lower()},key=lambda p:p.stat().st_size,reverse=True)
        if kind=='movie':videos=videos[:1]
        else:videos=[p for p in videos if EPISODE.search(p.stem)][:30]
        if not videos:raise Refused('No suitable video files found; download remains in staging.')
        output=[]
        scanner=shutil.which('clamscan')
        for src in videos:
            if not self.eligible(folder,src):raise Refused('Staging file changed; import stopped.')
            before=src.stat()
            if scanner:
                if before.st_size>2000*1024*1024:raise Refused('Antivirus scan limit exceeded; file held in staging for review.')
                try:
                    checked=subprocess.run([scanner,'--quiet','--max-filesize=2000M','--max-scansize=2000M','--alert-exceeds-max=yes',str(src)],stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=900)
                except (OSError,subprocess.SubprocessError):raise Refused('Antivirus scan could not complete; file held in staging.') from None
                if checked.returncode:raise Refused('Antivirus did not clear this file; download held in staging.')
            info=self.probe(src)
            if info['codec'] not in ('h264','hevc','mpeg2video','mpeg4','vp8','vp9','av1'):raise Refused('Unrecognized video codec; download held.')
            if kind=='series':
                ep=EPISODE.search(src.stem);show=self.component(src.stem[:ep.start()].replace('.',' '));parts=('series',show,'Season '+str(int(ep[1])).zfill(2))
            else:parts=('movies',self.component(folder.name.replace('.',' ')))
            parent=self.media
            for part in parts:
                parent=parent/part;parent.mkdir(mode=0o700,exist_ok=True)
                if parent.is_symlink() or not parent.resolve().is_relative_to(self.media):raise Refused('Unsafe library folder.')
            target=parent/src.name
            if target.exists() or target.is_symlink():raise Refused('A matching library filename already exists. No file overwritten.')
            # Publish only validated video; never import archives, scripts or executables.
            self.publish_import(src,target,before)
            src.unlink();output.append({'title':target.name,'id':'local-'+hashlib.sha256(str(target.relative_to(self.media)).encode()).hexdigest()[:32]})
        return output

    @staticmethod
    def eligible(root, path):
        try:
            relative=path.relative_to(root)
            if any(x.startswith('.') for x in relative.parts) or path.suffix.lower() not in VIDEO:
                return False
            if any(root.joinpath(*relative.parts[:i]).is_symlink() for i in range(1,len(relative.parts)+1)):
                return False
            return path.resolve(strict=True).is_relative_to(root) and stat.S_ISREG(path.stat().st_mode)
        except (OSError,ValueError): return False

    def find(self,id):
        if not isinstance(id,str) or not ID.fullmatch(id):raise Refused('Invalid media selection.')
        for p in self.media.rglob('*'):
            if not self.eligible(self.media,p):continue
            if 'local-'+hashlib.sha256(str(p.relative_to(self.media)).encode()).hexdigest()[:32]==id:return p
        raise Refused('This file is not in the private shared media library.')

    def delete(self,id):
        path=self.find(id)
        with self.lock:
            if self.job and self.job.get('id')==id and self.job.get('status') in ('checking','encoding'):
                raise Refused('Wait until compression of this video is finished.')
            if not self.eligible(self.media,path):raise Refused('This video is no longer available.')
            original=path.stat()
            try:
                fd=os.open(path.parent,os.O_RDONLY|os.O_DIRECTORY|os.O_NOFOLLOW)
                try:
                    current=os.stat(path.name,dir_fd=fd,follow_symlinks=False)
                    if not stat.S_ISREG(current.st_mode) or (current.st_dev,current.st_ino,current.st_size,current.st_mtime_ns)!=(original.st_dev,original.st_ino,original.st_size,original.st_mtime_ns):
                        raise Refused('The video changed; deletion stopped.')
                    os.unlink(path.name,dir_fd=fd)
                finally:os.close(fd)
            except OSError:raise Refused('The selected video could not be deleted.') from None
            return {'deleted':True,'id':id,'title':path.name}

    def probe(self,path,timeout=30):
        try:
            p=subprocess.run([self.ffprobe,'-v','error','-protocol_whitelist','file,pipe','-format_whitelist','mov,mp4,m4a,3gp,3g2,mj2,matroska,webm','-show_format','-show_streams','-of','json',str(path)],stdin=subprocess.DEVNULL,capture_output=True,timeout=timeout,check=True)
            if len(p.stdout)>1024*1024:raise ValueError()
            info=json.loads(p.stdout);tracks=info['streams'];v=next(t for t in tracks if t.get('codec_type')=='video' and not t.get('disposition',{}).get('attached_pic'))
            duration=float(info['format']['duration']); width=int(v['width']);height=int(v['height'])
            if not math.isfinite(duration) or duration<=0 or duration>8*3600 or width<=0 or height<=0 or width*height>4096*2160:raise ValueError()
            return {'codec':v.get('codec_name'),'index':int(v['index']),'duration':duration,'width':width,'height':height,'audio':sum(t.get('codec_type')=='audio' for t in tracks),'subtitles':sum(t.get('codec_type')=='subtitle' for t in tracks),'pixel':v.get('pix_fmt',''),'transfer':v.get('color_transfer','')}
        except (OSError,subprocess.SubprocessError,KeyError,StopIteration,ValueError,TypeError):
            raise Refused('Video metadata could not be validated.') from None

    def inspect(self,id):
        """Read local video metadata in the isolated, unprivileged service."""
        if not self.inspect_lock.acquire(blocking=False):
            raise Refused('Metadata reader is busy.')
        try:
            path=self.find(id);key=(id,self.identity(path.stat()))
            result=self.metadata_cache.get(key)
            if result is None:
                info=self.probe(path,timeout=2.5)
                result={k:info[k] for k in ('width','height','duration','codec')}
                if len(self.metadata_cache)>=512:self.metadata_cache.clear()
                self.metadata_cache[key]=result
            return result
        finally:self.inspect_lock.release()

    def preview(self,id):
        """Generate a small frame from an existing authorized local video."""
        if not self.inspect_lock.acquire(blocking=False):
            raise Refused('Metadata reader is busy.')
        try:
            path=self.find(id);key=(id,self.identity(path.stat()))
            if key in self.preview_cache:return self.preview_cache[key]
            p=subprocess.run([self.ffmpeg,'-v','error','-protocol_whitelist','file,pipe','-format_whitelist','mov,mp4,m4a,3gp,3g2,mj2,matroska,webm',
                              '-threads','1','-ss','1','-i',str(path),'-an','-sn','-dn','-frames:v','1','-vf','scale=360:-2',
                              '-c:v','mjpeg','-q:v','6','-threads','1','-f','image2pipe','pipe:1'],
                             stdin=subprocess.DEVNULL,capture_output=True,timeout=2.8,check=True)
            data=p.stdout
            if not (3<len(data)<=80*1024 and data.startswith(b'\xff\xd8\xff')):raise Refused('Frame preview unavailable.')
            if len(self.preview_cache)>=48:self.preview_cache.clear()
            result={'jpeg':base64.b64encode(data).decode('ascii')}
            self.preview_cache[key]=result
            return result
        except (OSError,subprocess.SubprocessError):raise Refused('Frame preview unavailable.') from None
        finally:self.inspect_lock.release()

    def status(self):
        with self.lock: return dict(self.job) if self.job else None

    def start(self,id):
        path=self.find(id)
        with self.lock:
            if self.job and self.job['status'] in ('checking','encoding'): raise Refused('A compression job is already running.')
            if not all(os.access(p,os.X_OK) for p in (self.ffmpeg,self.ffprobe)):
                raise Refused('FFmpeg and ffprobe must be installed on the server.')
            self.job={'id':id,'title':path.name,'status':'checking','progress':0}
            threading.Thread(target=self.compress,args=(path,),daemon=True).start()
            return dict(self.job)

    def update(self,**fields):
        with self.lock:
            if self.job:self.job.update(fields)

    def compress(self,source):
        try:
            if not self.eligible(self.media,source):raise Refused('The selected file is no longer available.')
            original=source.stat();info=self.probe(source)
            if info['codec'] in ('hevc','h265'):raise Refused('This video is already H.265. No second encode is needed.')
            if info['transfer'] in ('smpte2084','arib-std-b67') or info['pixel'] not in ('yuv420p','yuvj420p','nv12'):
                raise Refused('This file has HDR or a non-standard pixel format; automatic conversion is disabled to preserve quality.')
            if info['width']*info['height']>1920*1080:raise Refused('On this server, compression is limited to 1080p or smaller.')
            if shutil.disk_usage(self.state).free<original.st_size*1.25+15*GIB:raise Refused('Not enough free disk space for a safe second copy.')
            output=source.with_name(source.stem+' [HEVC].mkv')
            if output.exists() or output.is_symlink():raise Refused('An H.265 output with this name already exists.')
            with tempfile.TemporaryDirectory(prefix='encode-',dir=self.state) as tmp:
                target=Path(tmp)/'encoded.mkv'; progress=Path(tmp)/'progress.txt'
                args=[self.ffmpeg,'-v','error','-nostdin','-n','-protocol_whitelist','file,pipe','-format_whitelist','mov,mp4,m4a,3gp,3g2,mj2,matroska,webm','-threads','2','-i',str(source),'-map',f"0:{info['index']}",'-map','0:a?','-map','0:s?','-map_metadata','0','-map_chapters','0','-c:v','libx265','-preset','fast','-crf','24','-pix_fmt','yuv420p','-threads','2','-x265-params','pools=1:frame-threads=1','-c:a','copy','-c:s','copy','-progress',str(progress),'-f','matroska',str(target)]
                self.update(status='encoding')
                with subprocess.Popen(args,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL) as p:
                    start=time.monotonic()
                    try:
                        while p.poll() is None:
                            if time.monotonic()-start>8*3600 or shutil.disk_usage(self.state).free<15*GIB:
                                raise Refused('Encoding stopped at the time or disk-space safety limit. Original retained.')
                            if progress.exists():
                                with progress.open('rb') as f:
                                    f.seek(max(0,progress.stat().st_size-4096));tail=f.read().decode('utf-8','ignore')
                                values=re.findall(r'out_time_us=(\d+)',tail)
                                if values:self.update(progress=min(99,round(int(values[-1])/1e6/info['duration']*100)))
                            time.sleep(2)
                        if p.returncode:raise Refused('FFmpeg could not encode this file. Original retained.')
                    finally:
                        if p.poll() is None:
                            p.terminate()
                            try:p.wait(timeout=10)
                            except subprocess.TimeoutExpired:p.kill();p.wait()
                check=self.probe(target);now=source.stat()
                if (now.st_ino,now.st_size,now.st_mtime_ns)!=(original.st_ino,original.st_size,original.st_mtime_ns):
                    raise Refused('The source changed while encoding. Original retained.')
                if check['codec']!='hevc' or check['audio']!=info['audio'] or check['subtitles']!=info['subtitles'] or abs(check['duration']-info['duration'])>max(2,info['duration']*0.005):
                    raise Refused('The output did not preserve video duration or track counts. Original retained.')
                out_size=target.stat().st_size
                if out_size>=original.st_size:raise Refused('The new file was not smaller. Original retained.')
                if not self.eligible(self.media,source):raise Refused('The source location changed. Original retained.')
                # Atomic publication, without overwriting, on the same filesystem.
                os.link(target,output,follow_symlinks=False)
                self.update(status='complete',progress=100,output=output.name,before=original.st_size,after=out_size)
        except Refused as e:self.update(status='failed',message=str(e))
        except (OSError,RuntimeError,ValueError):self.update(status='failed',message='Compression could not be completed. The original remains untouched.')

class Handler(http.server.BaseHTTPRequestHandler):
    def log_message(self,*args):pass
    def answer(self,value,code=200):
        body=json.dumps(value).encode();self.send_response(code);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(body)));self.end_headers();self.wfile.write(body)
    def do_GET(self):
        if self.path=='/status':self.answer({'job':self.server.helper.status(),'autoImport':self.server.helper.staging is not None,'importTracking':True,'canDelete':True,'imports':self.server.helper.import_status()})
        elif self.path.startswith('/imports/') and NZO.fullmatch(self.path[9:]):
            try:self.answer(self.server.helper.tracked_import(self.path[9:]))
            except (Refused,OSError):self.answer({'error':'Import status unavailable.'},503)
        elif self.path.startswith('/preview/') and ID.fullmatch(self.path[9:]):
            try:self.answer(self.server.helper.preview(self.path[9:]))
            except (Refused,OSError):self.answer({'error':'Frame unavailable.'},404)
        elif self.path.startswith('/inspect/') and ID.fullmatch(self.path[9:]):
            try:self.answer(self.server.helper.inspect(self.path[9:]))
            except (Refused,OSError):self.answer({'error':'Local metadata unavailable.'},503)
        else:self.answer({'error':'Not found'},404)
    def do_POST(self):
        if self.path not in ('/compress','/track','/delete'):self.answer({'error':'Not found'},404);return
        try:
            length=int(self.headers.get('Content-Length',0))
            if not 0<length<2048:raise Refused('Invalid selection.')
            data=json.loads(self.rfile.read(length))
            if not isinstance(data,dict) or data.get('confirm') is not True:raise Refused('Explicit approval is required.')
            if self.path=='/track':self.answer(self.server.helper.track(data.get('ids'),data.get('kind')));return
            if self.path=='/delete':self.answer(self.server.helper.delete(data.get('id')));return
            self.answer({'job':self.server.helper.start(data.get('id'))},202)
        except Refused as e:self.answer({'error':str(e)},400)
        except (ValueError,TypeError,OSError):self.answer({'error':'Invalid request'},400)

class Server(socketserver.ThreadingMixIn,socketserver.UnixStreamServer):
    daemon_threads=True

if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--media',type=Path,required=True);parser.add_argument('--state',type=Path,required=True);parser.add_argument('--staging',type=Path);args=parser.parse_args()
    os.umask(0o077)
    helper=Helper(args.media,args.state,args.staging);sock=helper.state/'control.sock'
    if sock.exists() and not sock.is_socket():raise RuntimeError('Refusing to replace non-socket')
    if sock.is_socket():sock.unlink()
    with Server(str(sock),Handler) as server:
        server.helper=helper;os.chmod(sock,0o600);server.serve_forever()
