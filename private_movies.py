"""Owner-only media library. No background fetching until a user requests a save."""
from __future__ import annotations

import base64
import fcntl
import hashlib
import json
import os
import re
import shutil
import stat
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests
import movies_archive
import movies_discovery
import movies_usenet
import movies_usenet_requests
import movies_helper_client
import movies_jellyfin
import movies_tmdb_catalog
import movies_requests
import movies_episodes
import movies_playback
import movies_subtitles
import sqlite3
import screenroom_open
import movies_posters
from flask import Blueprint, Response, abort, current_app, jsonify, request, send_file, stream_with_context
from werkzeug.utils import secure_filename
from werkzeug.exceptions import HTTPException

COOKIE = "minker_movies_auth"
PREFIX = "/api/movies"
VIDEO_TYPES = {".mp4": "video/mp4", ".webm": "video/webm", ".m4v": "video/mp4",
               ".mkv": "video/x-matroska", ".mov": "video/quicktime"}
GIB = 1024**3
MAX_FILE = 8 * GIB
DEFAULT_CATALOG = [
    {"id": "big-buck-bunny", "resolution": "1280×720", "duration": 597, "thumbnail": "https://upload.wikimedia.org/wikipedia/commons/c/c5/Big_buck_bunny_poster_big.jpg", "source_link": "https://commons.wikimedia.org/wiki/File:Big_Buck_Bunny_alt.webm", "title": "Big Buck Bunny", "type": "movie",
     "description": "An animated short from Blender Foundation (2008). CC BY 3.0.",
     "source": "Blender Foundation · CC BY 3.0", "source_size": 93192761,
     "url": "https://upload.wikimedia.org/wikipedia/commons/8/88/Big_Buck_Bunny_alt.webm"},
    {"id": "sintel", "resolution": "4096×1744", "duration": 888, "thumbnail": "https://upload.wikimedia.org/wikipedia/commons/f/f3/Sintel_Poster_Paintover_clean.jpg", "source_link": "https://commons.wikimedia.org/wiki/File:Sintel_movie_4K.webm", "title": "Sintel", "type": "movie",
     "description": "A fantasy adventure from Blender Foundation (2010), 4K. CC BY 3.0.",
     "source": "Blender Foundation · CC BY 3.0", "source_size": 3498222237,
     "url": "https://upload.wikimedia.org/wikipedia/commons/f/f1/Sintel_movie_4K.webm"},
    {"id": "caminandes-2", "resolution": "1920×1080", "duration": 146, "thumbnail": "https://upload.wikimedia.org/wikipedia/commons/1/14/Caminandes_gran_dillama.png", "source_link": "https://commons.wikimedia.org/wiki/File:Caminandes%2C_Gran_Dillama_-_Blender_Foundation.webm", "title": "Gran Dillama", "type": "series", "series": "Caminandes", "season": 1, "episode": 2,
     "description": "An animated adventure with Koro the llama (2013). CC BY-SA 3.0.",
     "source": "Blender Foundation · CC BY-SA 3.0", "source_size": 68626328,
     "url": "https://upload.wikimedia.org/wikipedia/commons/8/8b/Caminandes%2C_Gran_Dillama_-_Blender_Foundation.webm"},
    {"id": "caminandes-3", "resolution": "1920×1080", "duration": 150, "thumbnail": "https://upload.wikimedia.org/wikipedia/commons/a/aa/Blender_Foundation_-_Caminandes_-_Episode_3_-_Llamigos_-_Cover_thumbnail.png", "source_link": "https://commons.wikimedia.org/wiki/File:Caminandes_3_-_Llamigos_-_Blender_Animated_Short.webm", "title": "Llamigos", "type": "series", "series": "Caminandes", "season": 1, "episode": 3,
     "description": "Koro encounters Oti the penguin (2016). CC BY 3.0.",
     "source": "Blender Foundation · CC BY 3.0", "source_size": 59968030,
     "url": "https://upload.wikimedia.org/wikipedia/commons/a/ab/Caminandes_3_-_Llamigos_-_Blender_Animated_Short.webm"},
]
DEFAULT_HOSTS = {"upload.wikimedia.org", "download.blender.org"}
ID_PATTERN = re.compile(r"^[a-z0-9][a-z0-9-]{0,79}$")
EPISODE = re.compile(r"(?i)S(\d{1,2})[ ._-]*E(\d{1,3})")


def _root():
    root = Path(os.environ.get("MINKER_MOVIES_DIR", str(Path.home() / ".local/share/minker-movies"))).expanduser().resolve()
    web = Path(__file__).resolve().parent
    if root == web or web in root.parents or "httpdocs" in root.parts:
        raise RuntimeError("Media directory must be outside the public web root")
    root.mkdir(parents=True, mode=0o700, exist_ok=True)
    if not root.is_dir():
        raise RuntimeError("Media directory unavailable")
    return root


def _limit():
    try:
        quota = int(os.environ.get("MINKER_MOVIES_QUOTA_GIB", "20"))
    except ValueError:
        quota = 20
    return max(1, min(500, quota)) * GIB


def _target(root, item_id, url):
    return root / "saved" / (item_id + Path(urlsplit(url).path).suffix.lower())


def _allowed_url(url):
    parts = urlsplit(url)
    hosts = DEFAULT_HOSTS | {h.strip().lower() for h in os.environ.get("MINKER_MOVIES_SOURCE_HOSTS", "").split(",") if h.strip()}
    return (parts.scheme == "https" and parts.hostname in hosts and not parts.username
            and not parts.password and parts.port in (None, 443) and not parts.fragment
            and Path(parts.path).suffix.lower() in VIDEO_TYPES)


def _catalog(root):
    # Optional operator-managed catalog, not an HTTP endpoint. No user-provided URLs are fetched.
    source_file = root / "catalog.json"
    values = list(DEFAULT_CATALOG)
    if source_file.is_file() and not source_file.is_symlink():
        try:
            extra = json.loads(source_file.read_text(encoding="utf-8"))
            if isinstance(extra, list):
                values += extra[:500]
        except (OSError, ValueError):
            pass
    items = {}
    for row in values:
        try:
            if not isinstance(row, dict) or not ID_PATTERN.fullmatch(row.get("id", "")) or row["id"] in items:
                continue
            if not _allowed_url(row.get("url", "")) or not isinstance(row.get("title"), str):
                continue
            item = {k: row[k] for k in ("id", "title", "type", "series", "season", "episode",
                    "description", "source", "source_size", "url", "thumbnail", "source_link", "rights", "year", "resolution", "duration") if k in row}
            item["type"] = "series" if item.get("type") == "series" else "movie"
            item["path"] = _target(root, item["id"], item["url"])
            items[item["id"]] = item
        except (ValueError, TypeError, KeyError):
            continue
    return items


def _safe_file(root, path):
    try:
        rel = path.relative_to(root)
        if any(part.startswith(".") for part in rel.parts):
            return False
        if any((root.joinpath(*rel.parts[:i])).is_symlink() for i in range(1, len(rel.parts)+1)):
            return False
        return path.resolve().is_relative_to(root) and stat.S_ISREG(path.stat().st_mode)
    except (OSError, ValueError):
        return False


def _archive_target(root, item):
    digest = hashlib.sha256(item["id"].encode()).hexdigest()
    return root / "saved" / ("archive-" + digest + Path(urlsplit(item["url"]).path).suffix.lower())


def _archive_meta(root, item):
    return root / "archive-meta" / (hashlib.sha256(item["id"].encode()).hexdigest()+".json")


def _record_archive(root, item):
    path = _archive_meta(root,item)
    path.parent.mkdir(mode=0o700, exist_ok=True)
    if path.parent.is_symlink() or path.is_symlink():
        raise RuntimeError("Unsafe media metadata directory")
    tmp=path.with_suffix(".tmp")
    if tmp.is_symlink():
        raise RuntimeError("Unsafe media metadata path")
    tmp.write_text(json.dumps({k:v for k,v in item.items() if k!="path"}),encoding="utf-8")
    os.replace(tmp,path)


def _saved_archive(root):
    folder=root/"archive-meta"
    if not folder.is_dir() or folder.is_symlink():
        return {}
    items={}
    for f in folder.glob("*.json"):
        if not _safe_file(root,f) or f.stat().st_size>64*1024:
            continue
        try:
            item=json.loads(f.read_text(encoding="utf-8"))
            identifier=item["archive_identifier"]
            if not movies_archive.ID.fullmatch(identifier) or item["id"]!="ia-"+identifier or not movies_archive.valid_media_url(item["url"]):
                continue
            item["path"]=_archive_target(root,item)
            if _stored(root,item):
                items[item["id"]]=item
        except (ValueError,KeyError,TypeError,OSError):
            continue
    return items


def _local_title(stem):
    """Display-only metadata for files already in the private library."""
    label=re.sub(r"[._]+"," ",stem).strip()
    match=re.match(r"^(.+?)[ (]+((?:19|20)\d{2})(?:[ )\-]|$)",label)
    if match:return match[1].strip(" ._-"),match[2],label
    clean=re.split(r"\s+(?:[0-9]{3,4}[pi]|4K|UHD|WEB[- ]?(?:DL|Rip)|BluRay|HEVC|x26[45])\b",label,maxsplit=1,flags=re.I)[0].strip(" ._-")
    return clean or label,None,label


def _library(root):
    items = _catalog(root)
    items.update(_saved_archive(root))
    media_root = root / "library"
    media_root.mkdir(mode=0o700, exist_ok=True)
    if media_root.is_symlink():
        raise RuntimeError("Unsafe library directory")
    for path in media_root.rglob("*"):
        if len(items) >= 3000:
            break
        if path.suffix.lower() not in VIDEO_TYPES or not _safe_file(root, path):
            continue
        relative = path.relative_to(media_root)
        identifier = "local-" + hashlib.sha256(str(relative).encode()).hexdigest()[:32]
        match = EPISODE.search(path.stem)
        title, year, file_title = _local_title(path.stem)
        item = {"id": identifier, "title": title, "year": year, "file_title": file_title, "type": "series" if match else "movie", "path": path,
                "source": "Your server library", "thumbnail":"/api/movies/thumbnail/"+identifier,"artwork_kind":"frame"}
        if match:
            series=relative.parts[1] if len(relative.parts)>2 and relative.parts[0]=='series' else path.stem[:match.start()].replace('.',' ').replace('_',' ').strip(' -')
            item.update(title=series or title,series=series,
                        season=int(match.group(1)), episode=int(match.group(2)))
        # Optional user-provided artwork is served only to the authenticated owner.
        for poster in (path.with_suffix('.jpg'),path.with_suffix('.png'),*((path.parent/'poster.jpg',path.parent/'poster.png') if len(relative.parts)>2 else ())):
            if _safe_file(root,poster) and 0<poster.stat().st_size<=5*1024**2:
                item["poster_path"]=poster;item["artwork_kind"]="poster"
                break
        items[identifier] = item
    return items


def _stored(root, item):
    return _safe_file(root, item["path"])


def _used(root):
    total = 0
    for folder in ("library", "saved"):
        path = root / folder
        if path.is_dir() and not path.is_symlink():
            for f in path.rglob("*"):
                if _safe_file(root, f):
                    total += f.stat().st_size
    return total


def _public(root, item):
    stored = _stored(root, item)
    result = {k: v for k, v in item.items() if k not in {"path", "url", "archive_identifier", "poster_path"}}
    if item.get("archive_identifier"):
        result["thumbnail"]="/api/movies/thumbnail/"+item["id"]
    result.update(stored=stored, downloadable=stored or bool(item.get("url")),
                  size=item["path"].stat().st_size if stored else item.get("source_size"),
                  managed=bool(item.get("url")))
    return result


def _remote(item):
    # Only the Archive resolver may use the fixed Archive CDN redirect policy.
    if item.get("archive_identifier"):
        r = movies_archive.media_response(item)
    else:
        if not _allowed_url(item["url"]):
            raise RuntimeError("Source is not permitted")
        r = requests.get(item["url"], stream=True, allow_redirects=False, timeout=(8, 25),
                         headers={"Accept-Encoding": "identity", "User-Agent": "MinkerPage-Media/1.0 (https://minkerpage.ch)"})
    try:
        if r.status_code != 200:
            raise RuntimeError("Source is temporarily unavailable")
        length = int(r.headers.get("Content-Length", "0"))
        content_type = r.headers.get("Content-Type", "").split(";")[0].lower()
        if not 0 < length <= MAX_FILE or not (content_type.startswith("video/") or content_type == "application/octet-stream"):
            raise RuntimeError("Source is not a supported video or exceeds the file limit")
        return r, length
    except Exception:
        r.close()
        raise


def _status(root, job):
    tmp = root / ".job.tmp"
    tmp.write_text(json.dumps(job), encoding="utf-8")
    os.replace(tmp, root / "job.json")


def _read_job(root):
    try:
        job = json.loads((root / "job.json").read_text(encoding="utf-8"))
        if job.get("status") == "downloading":
            with (root / ".download.lock").open("a") as lock:
                try:
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError:
                    return [job]
                # A server restart may terminate a worker. Never resume automatically.
                job.update(status="error", error="Download interrupted; select Save again.")
                _status(root, job)
        return [job]
    except (OSError, ValueError, AttributeError):
        return []


def _save(root, item, lock):
    job = {"id": item["id"], "status": "downloading", "received": 0, "total": None}
    target = item["path"]
    partial = target.with_suffix(target.suffix + ".part")
    try:
        target.parent.mkdir(mode=0o700, exist_ok=True)
        if target.parent.is_symlink() or target.is_symlink() or partial.is_symlink():
            raise RuntimeError("Unsafe media storage")
        if _stored(root, item):
            job.update(status="complete")
            return
        # Old partial bytes from an interrupted manual request may be removed only on retry.
        partial.unlink(missing_ok=True)
        with _remote(item)[0] as remote:
            length = int(remote.headers["Content-Length"])
            job["total"] = length
            if _used(root) + length > _limit() or shutil.disk_usage(root).free - length < 5 * GIB:
                raise RuntimeError("Not enough storage (5 GB reserved for the server).")
            _status(root, job)
            last = time.monotonic()
            started = last
            with partial.open("xb") as out:
                for chunk in remote.iter_content(256 * 1024):
                    if not chunk:
                        continue
                    job["received"] += len(chunk)
                    if job["received"] > length or time.monotonic() - started > 3600:
                        raise RuntimeError("Download exceeded expected size or time limit")
                    out.write(chunk)
                    if time.monotonic() - last >= 1:
                        _status(root, job)
                        last = time.monotonic()
            if job["received"] != length:
                raise RuntimeError("Incomplete download")
        os.replace(partial, target)
        if item.get("archive_identifier"):
            try:
                _record_archive(root,item)
            except Exception:
                target.unlink(missing_ok=True)
                raise
        job.update(status="complete")
    except (OSError, requests.RequestException, RuntimeError, ValueError) as exc:
        if not partial.is_symlink():
            partial.unlink(missing_ok=True)
        job.update(status="error", error=str(exc) if isinstance(exc, RuntimeError) else "Download failed; please retry.")
    finally:
        try:
            _status(root, job)
        finally:
            lock.close()


def create_movies_blueprint(get_db_connection=None):
    bp = Blueprint("private_movies", __name__, url_prefix=PREFIX)

    def owner(token):
        if not token or len(token) > 256:
            abort(401)
        if get_db_connection is None:
            # Reuse the registered calendar identity handler in-process. This checks
            # the real token and its expiry without any credentials in this module.
            app = current_app._get_current_object()
            identity_handler = app.view_functions.get("who_am_i")
            if identity_handler is None:
                abort(503, description="Authentication service unavailable")
            with app.test_request_context("/api/auth/me", headers={"Authorization": "Bearer " + token}):
                identity = app.make_response(identity_handler())
                if identity.status_code == 401:
                    abort(401)
                if identity.status_code != 200:
                    abort(503, description="Authentication service unavailable")
                row = (identity.get_json() or {}).get("user")
        else:
            # Injectable connection for isolated unit tests.
            conn = cursor = None
            try:
                conn = get_db_connection()
                cursor = conn.cursor(dictionary=True)
                cursor.execute("""SELECT u.user_id, u.username FROM auth_tokens t JOIN users u ON u.user_id=t.user_id
                                  WHERE t.token=%s AND t.expires_at > UTC_TIMESTAMP() LIMIT 1""", (token,))
                row = cursor.fetchone()
            except Exception:
                abort(503, description="Authentication service unavailable")
            finally:
                if cursor:
                    cursor.close()
                if conn:
                    conn.close()
        if not row:
            abort(401)
        if str(row["username"]).casefold() != "minkerpro99":
            abort(403)
        return row

    def bearer():
        header = request.headers.get("Authorization", "")
        return header[7:].strip() if header.startswith("Bearer ") else None

    def cookie_owner():
        return owner(request.cookies.get(COOKIE))

    def write_owner():
        # Cookie-auth alone cannot trigger server-side downloads.
        if not request.is_json:
            abort(415)
        return owner(bearer())

    def find(root, item_id, resolve_remote=False):
        item = _library(root).get(item_id)
        if not item and resolve_remote and item_id.startswith("ia-"):
            try:
                item=movies_archive.resolve(item_id[3:])
            except (requests.RequestException,RuntimeError,ValueError,TypeError):
                abort(502,description="Archive metadata is temporarily unavailable")
            if item:
                item["path"]=_archive_target(root,item)
            else:
                abort(404,description="No authorized downloadable video file is listed for this title")
        if not item:
            abort(404)
        return item

    @bp.errorhandler(HTTPException)
    def api_error(error):
        message = {401: "Sign in to continue.", 403: "This library is restricted to MinkerPro99."}.get(error.code, error.description)
        response = jsonify(error=message)
        response.status_code = error.code
        if request.path == PREFIX + "/session" and error.code in (401, 403):
            response.delete_cookie(COOKIE, path=PREFIX, secure=True, httponly=True, samesite="Strict")
        return response

    @bp.after_request
    def private(response):
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @bp.route("/session", methods=["POST"])
    def session():
        token = bearer()
        row = owner(token)
        response = jsonify(ok=True, user={"username": row["username"]})
        response.set_cookie(COOKIE, token, httponly=True, secure=True, samesite="Strict", path=PREFIX)
        return response

    @bp.route("/session", methods=["DELETE"])
    def logout():
        response = jsonify(ok=True)
        response.delete_cookie(COOKIE, path=PREFIX, secure=True, httponly=True, samesite="Strict")
        return response

    @bp.route("/library")
    def library():
        cookie_owner()
        try:
            root = _root()
            local = _library(root)
            mapping,jellyfin_status=movies_jellyfin.snapshot(root)
            matched=sum(id in mapping for id in local)
            movies_jellyfin.enrich(local,mapping,root)
            open_ready=False; open_jobs=[]; open_sources=[]
            try:
                result=screenroom_open.request('GET','/status')
                open_ready=True
                keys=result.get('sources',['movie:45745','movie:9761'])
                if isinstance(keys,list):open_sources=[k for k in keys if isinstance(k,str) and k in screenroom_open.SOURCES]
                if isinstance(result.get('job'),dict):open_jobs=[result['job']]
            except (movies_helper_client.HelperUnavailable,movies_helper_client.HelperRejected):pass
            # A just-imported reviewed film has an exact, fixed TMDB identity even
            # while Jellyfin's normal metadata monitor is catching up. Require the
            # reported complete job, expected path and size, and real HD metadata.
            for job in open_jobs:
                key=job.get('key');source=screenroom_open.source_info(key)
                if not source or job.get('status')!='complete':continue
                relative=screenroom_open.relative_path(key)
                local_id='local-'+hashlib.sha256(relative.encode()).hexdigest()[:32]
                item=local.get(local_id)
                if not item or item.get('catalog_key') or not _stored(root,item) or item['path'].stat().st_size!=source['size']:continue
                try:
                    info=movies_helper_client.request('GET','/inspect/'+local_id)
                    w,h,d=info.get('width'),info.get('height'),info.get('duration')
                    if type(w) is int and type(h) is int and (w>=1920 or h>=1080) and 0<w<=4096 and 0<h<=2160 and isinstance(d,(float,int)) and abs(d-source['duration'])<10:
                        item.update(catalog_key=key,title=source['title'],year=str(source['year']),resolution=f'{w}×{h}',duration=d,source=source['credit'],source_link=source['source_link'])
                except (movies_helper_client.HelperUnavailable,movies_helper_client.HelperRejected):pass
            items = [_public(root, item) for item in local.values()]
            # Record only exact, verified media availability. Never issue a
            # transfer from a browse/refresh request.
            available=set()
            for item in items:
                res=re.fullmatch(r"(\d+)[×x](\d+)",str(item.get("resolution","")))
                key=item.get("catalog_key")
                if not item.get("stored") or not movies_requests.valid_key(key) or not res or (int(res[1])<1920 and int(res[2])<1080):continue
                if key.startswith("movie:"):available.add((key,""))
                elif type(item.get("season")) is int and 0<=item["season"]<=1000 and type(item.get("episode")) is int and 1<=item["episode"]<=2000:
                    available.add((key,movies_requests.scope(key,item["season"],item["episode"])))
            try:
                latest=open_jobs[0] if open_jobs else None
                movies_requests.reconcile(root,latest,available,worker_ready=open_ready)
                movies_usenet_requests.reconcile(root)
                if latest and latest.get("status")=="complete" and screenroom_open.source_info(latest.get("key")):
                    key=latest["key"];source=screenroom_open.source_info(key)
                    relative=screenroom_open.relative_path(key);local_id="local-"+hashlib.sha256(relative.encode()).hexdigest()[:32]
                    actual=local.get(local_id)
                    verified=bool((key,"") in available and actual and actual.get("catalog_key")==key and _stored(root,actual) and actual["path"].stat().st_size==source["size"])
                    movies_requests.notify_index(root,latest,verified,local_id in mapping and actual is not None and actual.get("catalog_key")==key)
            except (sqlite3.Error,OSError,RuntimeError,ValueError):pass
            return jsonify(items=items, storage={"used": _used(root), "limit": _limit()}, jobs=_read_job(root)+open_jobs,
                           openDownloads=open_ready, openSources=open_sources, jellyfin={"status":jellyfin_status,"matched":matched})
        except (OSError, RuntimeError):
            abort(503, description="Private media storage is unavailable")

    @bp.route("/thumbnail/<item_id>")
    def thumbnail(item_id):
        cookie_owner()
        if re.fullmatch(r"local-[0-9a-f]{32}",item_id):
            root=_root()
            item=_library(root).get(item_id)
            poster=item.get("poster_path") if item else None
            if not item:abort(404)
            mapping,_=movies_jellyfin.snapshot(root)
            art=mapping.get(item_id,{}).get("poster_ref")
            if art:
                try:
                    data,typ=movies_jellyfin.image(root,art)
                    return Response(data,mimetype=typ)
                except (requests.RequestException,RuntimeError,ValueError):pass
            if not poster:
                try:
                    data=base64.b64decode(movies_helper_client.request("GET","/preview/"+item_id).get("jpeg",""),validate=True)
                    if not (3<len(data)<=80*1024 and data.startswith(b"\xff\xd8\xff")):abort(404)
                    return Response(data,mimetype="image/jpeg")
                except (ValueError,movies_helper_client.HelperUnavailable,movies_helper_client.HelperRejected):abort(404)
            if not _safe_file(root,poster) or poster.stat().st_size>5*1024**2:abort(404)
            try:
                fd=os.open(poster,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
                with os.fdopen(fd,"rb") as f:
                    if not stat.S_ISREG(os.fstat(f.fileno()).st_mode):abort(404)
                    data=f.read(5*1024**2+1)
                if not 0<len(data)<=5*1024**2:abort(404)
                if data.startswith(b"\xff\xd8\xff"):typ="image/jpeg"
                elif data.startswith(b"\x89PNG\r\n\x1a\n"):typ="image/png"
                else:abort(404)
                return Response(data,mimetype=typ)
            except OSError:abort(404)
        if not item_id.startswith("ia-") or not movies_archive.ID.fullmatch(item_id[3:]):
            abort(404)
        try:
            data,typ=movies_archive.thumbnail(item_id[3:])
            return Response(data,mimetype=typ)
        except (requests.RequestException,RuntimeError,ValueError):
            abort(404,description="Artwork unavailable")

    @bp.route("/backdrop/<item_id>")
    def backdrop(item_id):
        cookie_owner()
        if not re.fullmatch(r"local-[0-9a-f]{32}",item_id):abort(404)
        root=_root()
        if item_id not in _library(root):abort(404)
        mapping,_=movies_jellyfin.snapshot(root)
        ref=mapping.get(item_id,{}).get("backdrop_ref")
        if not ref:abort(404)
        try:
            data,typ=movies_jellyfin.image(root,ref,backdrop=True)
            return Response(data,mimetype=typ)
        except (requests.RequestException,RuntimeError,ValueError):
            abort(404)

    @bp.route("/catalog")
    def catalog():
        cookie_owner()
        page=max(1,min(500,request.args.get("page",1,type=int)))
        kind=request.args.get("type","all")
        if kind not in ("all","movie","series","open"):abort(400)
        try:
            data=movies_tmdb_catalog.reviewed(_root(),request.args.get("q",""),page,screenroom_open.SOURCES) if kind=="open" else movies_tmdb_catalog.search(_root(),request.args.get("q",""),kind,page)
            for item in data['items']:
                source=screenroom_open.source_info(item.get('catalog_key'))
                if source:item['open_source']=source
            return jsonify(data)
        except (requests.RequestException,RuntimeError,ValueError,TypeError):
            abort(503,description="TMDB catalogue temporarily unavailable")

    @bp.route("/items/<item_id>/subtitles")
    def subtitle_tracks(item_id):
        cookie_owner()
        if not movies_playback.LOCAL_ID.fullmatch(item_id):abort(404)
        root=_root();item=find(root,item_id)
        if not _stored(root,item):abort(404)
        return jsonify(tracks=movies_subtitles.tracks(root,item["path"]))

    @bp.route("/items/<item_id>/subtitles/<track_id>")
    def subtitle_file(item_id,track_id):
        cookie_owner()
        if not movies_playback.LOCAL_ID.fullmatch(item_id) or not re.fullmatch(r"sub-[a-f0-9]{32}",track_id):abort(404)
        root=_root();item=find(root,item_id)
        if not _stored(root,item):abort(404)
        content=movies_subtitles.vtt(root,item["path"],track_id)
        if content is None:abort(404)
        return Response(content,content_type="text/vtt; charset=utf-8")

    @bp.route("/playback", methods=["GET","POST"])
    def playback_history():
        if request.method=="GET":
            cookie_owner()
            try:
                root=_root(); local=_library(root)
                history=[r for r in movies_playback.recent(root,100) if r["id"] in local and _stored(root,local[r["id"]])]
                return jsonify(history=history)
            except (OSError,sqlite3.Error,RuntimeError):
                abort(503,description="Playback history unavailable")
        write_owner()
        body=request.get_json(silent=True)
        if not isinstance(body,dict) or set(body)!={"id","position","duration"}:abort(400)
        identifier=body.get("id")
        if not isinstance(identifier,str) or not movies_playback.LOCAL_ID.fullmatch(identifier):abort(400)
        try:
            root=_root();item=_library(root).get(identifier)
            if item is None or not _stored(root,item):abort(404)
            return jsonify(history=movies_playback.record(root,identifier,body.get("position"),body.get("duration")))
        except ValueError:abort(400,description="Invalid playback position")
        except (OSError,sqlite3.Error,RuntimeError):abort(503,description="Playback history unavailable")

    @bp.route("/series")
    def series_metadata():
        cookie_owner()
        if set(request.args) not in ({"key"},{"key","season"}) or any(len(request.args.getlist(k))!=1 for k in request.args):abort(400)
        key=request.args.get("key","")
        if not re.fullmatch(r"tv:[1-9][0-9]{0,11}",key):abort(400)
        try:
            if "season" in request.args:
                season=request.args.get("season","")
                if not re.fullmatch(r"0|[1-9][0-9]{0,2}",season):abort(400)
                return jsonify(movies_episodes.episodes(_root(),key,int(season)))
            return jsonify(movies_episodes.seasons(_root(),key))
        except (requests.RequestException,RuntimeError,ValueError,TypeError):
            abort(503,description="Series metadata temporarily unavailable")

    @bp.route("/requests", methods=["GET", "POST", "DELETE"])
    def movie_requests():
        if request.method == "GET":
            cookie_owner()
            try:
                return jsonify(requests=movies_requests.rows(_root()))
            except (OSError, sqlite3.Error, RuntimeError):
                abort(503,description="Private request list unavailable")
        write_owner()
        body=request.get_json(silent=True)
        if not isinstance(body,dict) or set(body)-{"key","season","episode","confirm","acquire","quality","retry"} or body.get("confirm") is not True:
            abort(400)
        key=body.get("key")
        try:
            wanted=movies_requests.scope(key,body.get("season"),body.get("episode"))
            if any(k in body and type(body[k]) is not bool for k in ("acquire","retry")):abort(400)
            if body.get("retry") and not body.get("acquire"):abort(400)
            if request.method=="DELETE" and set(body)&{"acquire","quality","retry"}:abort(400)
            prefs=movies_requests.quality(body.get("quality"))
            root=_root()
            if request.method == "POST":
                if not movies_requests.add(root,key,body.get("season"),body.get("episode")):
                    abort(404,description="Open the catalog title before requesting it.")
                if body.get("acquire") is True:
                    movies_requests.start_reviewed(root,key,wanted,prefs,retry=body.get("retry") is True)
            else:
                existing=movies_requests.flow(root,key,wanted)
                if existing and existing[0] in movies_requests.ACTIVE and time.time()-existing[4]<120:
                    abort(409,description="A transfer is in progress. Removing a request does not cancel the download.")
                movies_requests.remove(root,key,body.get("season"),body.get("episode"))
            return jsonify(requests=movies_requests.rows(root))
        except ValueError:
            abort(400,description="Invalid request or request list full")
        except (OSError,sqlite3.Error,RuntimeError):
            abort(503,description="Private request list unavailable")

    @bp.route("/seerr/status")
    def seerr_title_status():
        cookie_owner()
        if set(request.args)!={"key"} or len(request.args.getlist("key"))!=1:abort(400)
        key=request.args.get("key")
        if not movies_requests.valid_key(key):abort(400)
        return jsonify(movies_requests.seerr_status(_root(),key))

    @bp.route("/open/options")
    def open_options():
        cookie_owner()
        if set(request.args)!={'key'} or len(request.args.getlist('key'))!=1:abort(400)
        key=request.args.get('key','')
        if not re.fullmatch(r'(?:movie|tv):[1-9][0-9]{0,11}',key):abort(400)
        source=screenroom_open.source_info(key)
        options=[]
        if source and source.get('resolution') in ('1080p','1080p class','4K'):
            # Only fixed, individually reviewed licensed sources are eligible.
            # The source registry currently lists a single approved encode per identity.
            option={**source,'key':key}
            options.append(option)
        return jsonify(key=key,options=options[:5])

    @bp.route("/open/download",methods=["POST"])
    def open_download():
        write_owner()
        payload=request.get_json(silent=True)
        if not isinstance(payload,dict) or set(payload)!={'key','confirm'} or payload.get('confirm') is not True:
            abort(400,description="Select and confirm a licensed download.")
        key=payload.get('key')
        if not isinstance(key,str) or screenroom_open.source_info(key) is None:abort(404,description="No reviewed downloadable source for this title.")
        try:
            return jsonify(screenroom_open.request('POST','/start',payload)),202
        except movies_helper_client.HelperUnavailable as exc:abort(503,description=str(exc))
        except movies_helper_client.HelperRejected as exc:abort(409,description=str(exc))

    @bp.route("/discover")
    def discover():
        cookie_owner()
        page=max(1,min(500,request.args.get("page",1,type=int)))
        kind=request.args.get("type","all")
        if kind not in ("all","movie","series"):
            abort(400)
        try:
            return jsonify(movies_discovery.search(request.args.get("q",""),kind,page,metadata_key=movies_posters.token(_root())))
        except (requests.RequestException,RuntimeError,ValueError,TypeError):
            abort(503,description="Discovery catalog temporarily unavailable")

    @bp.route("/helper/status")
    def helper_status():
        cookie_owner()
        try:
            return jsonify(available=True, **movies_helper_client.request("GET", "/status"))
        except (movies_helper_client.HelperUnavailable, movies_helper_client.HelperRejected):
            return jsonify(available=False, job=None)

    @bp.route("/helper/compress", methods=["POST"])
    def helper_compress():
        write_owner()
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.get("confirm") is not True:
            abort(400, description="Explicit compression confirmation is required")
        item_id=payload.get("id")
        if not isinstance(item_id,str) or not re.fullmatch(r"local-[0-9a-f]{32}",item_id):
            abort(400, description="Choose a video from the shared server library")
        item=find(_root(),item_id)
        if not _stored(_root(),item):abort(404)
        try:
            return jsonify(movies_helper_client.request("POST", "/compress", {"id":item_id,"confirm":True})),202
        except (movies_helper_client.HelperUnavailable, movies_helper_client.HelperRejected) as exc:
            abort(503, description=str(exc))

    @bp.route("/helper/delete", methods=["POST"])
    def helper_delete():
        write_owner()
        payload=request.get_json(silent=True)
        if not isinstance(payload,dict) or payload.get("confirm") is not True:
            abort(400,description="Explicit deletion confirmation is required")
        item_id=payload.get("id")
        if not isinstance(item_id,str) or not re.fullmatch(r"local-[0-9a-f]{32}",item_id):
            abort(400,description="Choose a video from the shared server library")
        root=_root();item=find(root,item_id)
        if not _stored(root,item):abort(404)
        try:
            return jsonify(movies_helper_client.request("POST","/delete",{"id":item_id,"confirm":True}))
        except (movies_helper_client.HelperUnavailable,movies_helper_client.HelperRejected) as exc:
            abort(503,description=str(exc))

    @bp.route("/requests/usenet/search", methods=["POST"])
    def catalog_usenet_search():
        write_owner()
        payload=request.get_json(silent=True)
        if not isinstance(payload,dict) or set(payload)!={'key','quality'}:abort(400)
        try:
            return jsonify(movies_usenet_requests.search(_root(),payload['key'],payload['quality']))
        except ValueError as exc:abort(400,description=str(exc))
        except movies_usenet.BridgeError as exc:abort(503,description=str(exc))
        except (OSError,RuntimeError,sqlite3.Error,TypeError):abort(503,description='Catalog release search unavailable.')

    @bp.route("/requests/usenet/download", methods=["POST"])
    def catalog_usenet_download():
        write_owner()
        payload=request.get_json(silent=True)
        if not isinstance(payload,dict) or set(payload)!={'key','id','confirm'} or payload['confirm'] is not True:abort(400)
        try:
            root=_root()
            movies_usenet_requests.submit(root,payload['key'],payload['id'])
            return jsonify(requests=movies_requests.rows(root))
        except ValueError as exc:abort(400,description=str(exc))
        except movies_usenet.BridgeError as exc:abort(503,description=str(exc))
        except (OSError,RuntimeError,sqlite3.Error,TypeError):abort(503,description='Submission outcome unavailable. Check SABnzbd before retrying.')

    @bp.route("/usenet/search", methods=["POST"])
    def usenet_search():
        write_owner()
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict):
            abort(400)
        try:
            return jsonify(movies_usenet.search(_root(), payload.get("q", ""), payload.get("type", "all")))
        except movies_usenet.BridgeError as exc:
            abort(503, description=str(exc))
        except (OSError, RuntimeError, ValueError, TypeError):
            abort(503, description="Usenet search unavailable")

    @bp.route("/usenet/artwork", methods=["POST"])
    def usenet_artwork():
        write_owner()
        payload=request.get_json(silent=True)
        if not isinstance(payload,dict):abort(400)
        try:
            return jsonify(movies_usenet.artwork(_root(),payload.get("q"),payload.get("type"),payload.get("ids")))
        except (movies_usenet.BridgeError,OSError,RuntimeError,ValueError,TypeError):
            return jsonify(artwork={},tmdb=False)

    @bp.route("/usenet/queue")
    def usenet_queue():
        cookie_owner()
        try:
            return jsonify(movies_usenet.queue_status(_root()))
        except movies_usenet.BridgeError as exc:
            abort(503, description=str(exc))
        except (OSError, RuntimeError, ValueError, TypeError):
            abort(503, description="Usenet queue unavailable")

    @bp.route("/usenet/download", methods=["POST"])
    def usenet_download():
        write_owner()
        payload = request.get_json(silent=True)
        if not isinstance(payload, dict) or payload.get("confirm") is not True:
            abort(400, description="Explicit confirmation is required")
        try:
            return jsonify(movies_usenet.enqueue(_root(), payload.get("id")))
        except movies_usenet.BridgeError as exc:
            abort(503, description=str(exc))
        except (OSError, RuntimeError, ValueError, TypeError):
            abort(503, description="Usenet download not confirmed; check SABnzbd before retrying")

    @bp.route("/archive")
    def archive():
        cookie_owner()
        page=max(1,min(500,request.args.get("page",1,type=int)))
        kind=request.args.get("type","all")
        if kind not in ("all","movie","series"):
            abort(400)
        try:
            data=movies_archive.search(request.args.get("q",""),kind,page)
            root=_root()
            saved=_saved_archive(root)
            data["items"]=[_public(root,saved[i["id"]]) if i["id"] in saved else i for i in data["items"]]
            return jsonify(data)
        except (requests.RequestException,RuntimeError,ValueError,OSError,TypeError):
            abort(503,description="Archive catalog is temporarily unavailable")

    @bp.route("/items/<item_id>/details")
    def details(item_id):
        cookie_owner()
        root=_root()
        try:
            item=find(root,item_id,resolve_remote=True)
        except HTTPException as exc:
            if exc.code==404:
                return jsonify(resolution=None,duration=None,downloadable=False)
            raise
        # Metadata only; no video source is opened by this endpoint.
        result=_public(root,item)
        extra={}
        if re.fullmatch(r"local-[0-9a-f]{32}",item_id) and result.get("stored"):
            try:
                info=movies_helper_client.request("GET","/inspect/"+item_id)
                w,h,d=info.get("width"),info.get("height"),info.get("duration")
                if isinstance(w,int) and isinstance(h,int) and 0<w<=4096 and 0<h<=2160 and isinstance(d,(int,float)) and 0<d<=28800:
                    extra.update(resolution=f"{w}×{h}",duration=d,width=w,height=h)
            except (movies_helper_client.HelperUnavailable,movies_helper_client.HelperRejected):pass
        return jsonify(resolution=extra.get("resolution",result.get("resolution")),duration=extra.get("duration",result.get("duration")),
                       width=extra.get("width"),height=extra.get("height"),size=result.get("size"),downloadable=result["downloadable"])

    @bp.route("/items/<item_id>/save", methods=["POST"])
    def save(item_id):
        write_owner()
        root = _root()
        item = find(root, item_id, resolve_remote=True)
        if _stored(root, item):
            return jsonify(ok=True, status="complete")
        if not item.get("url"):
            abort(404)
        lock = (root / ".download.lock").open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            return jsonify(error="Another download is already running"), 409
        try:
            _status(root, {"id": item_id, "status": "downloading", "received": 0, "total": None})
            threading.Thread(target=_save, args=(root, item, lock), daemon=True).start()
        except Exception:
            lock.close()
            raise
        return jsonify(ok=True, status="downloading"), 202

    @bp.route("/items/<item_id>/saved", methods=["DELETE"])
    def remove_saved(item_id):
        write_owner()
        root = _root()
        item = find(root, item_id)
        if not item.get("url") or not _stored(root, item):
            abort(404)
        with (root / ".download.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return jsonify(error="Wait for the active download to finish"), 409
            item["path"].unlink()
            if item.get("archive_identifier"):
                _archive_meta(root,item).unlink(missing_ok=True)
            try:
                job = json.loads((root / "job.json").read_text(encoding="utf-8"))
                if job.get("id") == item_id:
                    (root / "job.json").unlink(missing_ok=True)
            except (OSError, ValueError, AttributeError):
                pass
        return jsonify(ok=True)

    @bp.route("/items/<item_id>/stream")
    def stream(item_id):
        cookie_owner()
        root = _root()
        item = find(root, item_id)
        if not _stored(root, item):
            abort(404)
        path = item["path"]
        return send_file(path, mimetype=VIDEO_TYPES[path.suffix.lower()], conditional=True, max_age=0)

    @bp.route("/items/<item_id>/download")
    def download(item_id):
        cookie_owner()
        root = _root()
        item = find(root, item_id, resolve_remote=request.method=="GET")
        filename = (secure_filename(item["title"]) or item_id) + item["path"].suffix.lower()
        if _stored(root, item):
            return send_file(item["path"], as_attachment=True, download_name=filename, conditional=True, max_age=0)
        if not item.get("url"):
            abort(404)
        # No file is saved to server disk for a direct-to-PC request.
        # HEAD must not open the remote media or start a download.
        if request.method == "HEAD":
            return Response(status=204)
        try:
            remote, length = _remote(item)
        except (requests.RequestException, RuntimeError, ValueError):
            abort(502, description="Media source unavailable")
        def chunks():
            received = 0
            try:
                for chunk in remote.iter_content(256 * 1024):
                    received += len(chunk)
                    if received > length:
                        raise RuntimeError("Source changed size")
                    yield chunk
            finally:
                remote.close()
        response = Response(stream_with_context(chunks()), mimetype="application/octet-stream",
                            headers={"Content-Length": str(length), "Content-Disposition": f'attachment; filename="{filename}"'})
        response.call_on_close(remote.close)
        return response

    return bp
