"""Paginated discovery of rights-labelled films on the Internet Archive.

Search and item resolution retrieve JSON metadata only. Actual media bytes are
fetched solely by existing explicit download/save actions.
"""
from __future__ import annotations

import html
import re
import threading
import time
from collections import OrderedDict
from pathlib import Path
from urllib.parse import quote, urljoin, urlsplit

import requests

ARCHIVE = "https://archive.org"
USER_AGENT = "MinkerPage-Media/1.1 (https://minkerpage.ch)"
FILMS = {"feature_films", "silent_films", "animationandcartoons"}
SERIES = {"classic_tv"}
COLLECTIONS = FILMS | SERIES
ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,159}$")
PAGE_SIZE = 24
MAX_FILE = 8 * 1024**3
# Explicit public-domain declarations and dedications only; not arbitrary uploads.
LICENSE_PATHS = ("/licenses/publicdomain/", "/publicdomain/mark/1.0/", "/publicdomain/zero/1.0/")
LICENSES = [f"{scheme}://creativecommons.org{path}" for scheme in ("http", "https") for path in LICENSE_PATHS]
_CACHE = OrderedDict()
_LOCK = threading.Lock()


def _first(value):
    return value[0] if isinstance(value, list) and value else value


def _text(value, maxlen):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]*>", " ", str(_first(value) or "")))).strip()[:maxlen]


def _true(v):
    return str(_first(v)).casefold() in ("true", "1", "yes")


def _collections(row):
    v = row.get("collection", [])
    return set(v if isinstance(v, list) else [v])


def _licence(row):
    values = row.get("licenseurl", [])
    if not isinstance(values, list):
        values = [values]
    # Reject conflicting rights rather than relying on a guessed copyright status.
    if not values or any(not isinstance(v, str) or v not in LICENSES for v in values):
        return None
    if re.search(r"all rights reserved|no (?:download|distribution)|not (?:in the )?public domain", _text(row.get("rights"), 1000), re.I):
        return None
    return "Public domain (Archive declaration)"


def _json(path, params=None, max_bytes=4*1024*1024):
    key = (path, tuple(sorted((str(k), str(v)) for k, v in (params or {}).items())))
    now = time.monotonic()
    with _LOCK:
        cached = _CACHE.get(key)
        if cached and now-cached[0]<300:
            _CACHE.move_to_end(key)
            return cached[1]
    with requests.get(ARCHIVE+path, params=params, stream=True, allow_redirects=False,
                      headers={"User-Agent": USER_AGENT, "Accept":"application/json"}, timeout=(8, 15)) as r:
        if r.status_code != 200:
            raise RuntimeError("Archive metadata is unavailable")
        body = bytearray()
        deadline = time.monotonic()+18
        for block in r.iter_content(65536):
            body.extend(block)
            if len(body)>max_bytes or time.monotonic()>deadline:
                raise RuntimeError("Archive metadata exceeded limits")
        import json
        data=json.loads(body)
    with _LOCK:
        _CACHE[key]=(now,data)
        _CACHE.move_to_end(key)
        while len(_CACHE)>40:
            _CACHE.popitem(last=False)
    return data


def duration_seconds(value):
    value=_first(value)
    try:
        if isinstance(value,str) and ":" in value:
            segments=value.split(":")
            if len(segments) not in (2,3):
                return None
            total=0
            for segment in segments:
                total=total*60+float(segment)
        else:
            total=float(value)
        return round(total) if 0<total<=7*24*3600 else None
    except (ValueError,TypeError,OverflowError):
        return None


def resolution(width,height):
    try:
        w,h=int(width),int(height)
        return f"{w}×{h}" if 0<w<=16384 and 0<h<=16384 else None
    except (ValueError,TypeError,OverflowError):
        return None


def _card(row):
    identifier = row.get("identifier")
    cols = _collections(row)
    rights = _licence(row)
    if not isinstance(identifier, str) or not ID.fullmatch(identifier) or not cols.intersection(COLLECTIONS) or not rights:
        return None
    if _true(row.get("access-restricted-item")) or _true(row.get("is_dark")):
        return None
    title = _text(row.get("title"), 180)
    if not title:
        return None
    item = {
        "id": "ia-" + identifier, "archive_identifier":identifier, "title":title,
        "type":"series" if cols.intersection(SERIES) else "movie",
        "description":_text(row.get("description"), 185),
        "source":"Internet Archive",
        "rights":rights,
        "source_link":ARCHIVE+"/details/"+quote(identifier,safe=""),
        "thumbnail":"/api/movies/thumbnail/ia-"+quote(identifier,safe=""),
        "year":_text(row.get("year") or row.get("date"), 4),
        "duration":duration_seconds(row.get("runtime")),
        "resolution":resolution(row.get("width"),row.get("height")),
    }
    return item


def search(query, kind, page):
    collection = SERIES if kind=="series" else FILMS if kind=="movie" else COLLECTIONS
    license_query = " OR ".join('licenseurl:"'+v+'"' for v in LICENSES)
    terms = re.findall(r"[\w'-]+", query[:100], flags=re.UNICODE)[:10]
    q = ("mediatype:movies AND ("+" OR ".join("collection:"+c for c in sorted(collection))+
        ") AND ("+license_query+") AND -access-restricted-item:true")
    if kind=="movie":
        q+=" AND -collection:classic_tv"
    if terms:
        # Do not allow Lucene operators/fields from user input.
        q+=" AND title:("+" AND ".join('"'+term+'"' for term in terms)+")"
    data = _json("/advancedsearch.php", {
        "q":q, "fl[]":["identifier","title","collection","licenseurl","description","year","date","rights","access-restricted-item","runtime","width","height"],
        "rows":PAGE_SIZE,"page":page,"output":"json","sort[]":["downloads desc","identifier asc"]
    })
    # requests encodes repeated fl[] / sort[] parameters automatically.
    response = data.get("response")
    if not isinstance(response,dict):
        raise RuntimeError("Archive search unavailable")
    items=[]
    for row in response.get("docs", [])[:PAGE_SIZE]:
        item = _card(row)
        if item:
            item.pop("archive_identifier",None)
            item.update(stored=False,downloadable=True,managed=True,size=None)
            items.append(item)
    total = max(0,int(response.get("numFound",0)))
    return {"items":items,"total":total,"page":page,"pageSize":PAGE_SIZE,"hasMore":page*PAGE_SIZE<total and page<500}


def resolve(identifier):
    if not ID.fullmatch(identifier):
        return None
    data = _json("/metadata/"+quote(identifier,safe=""), max_bytes=8*1024*1024)
    row = data.get("metadata",{})
    if not isinstance(row,dict) or row.get("identifier")!=identifier or row.get("mediatype")!="movies" or _true(data.get("is_dark")):
        return None
    card = _card(row)
    if not card:
        return None
    options=[]
    for f in data.get("files",[]):
        name=f.get("name","")
        if not isinstance(name,str) or "/" in name or "\\" in name or name.startswith(".") or _true(f.get("private")):
            continue
        ext=Path(name).suffix.lower()
        if ext not in (".mp4",".webm") or len(name)>255 or re.search(r"(?:preview|sample|trailer|_edit\.|_thumb)",name,re.I):
            continue
        try:
            size=int(f.get("size",0))
        except (ValueError,TypeError):
            continue
        if not 0<size<=MAX_FILE:
            continue
        fmt=str(f.get("format","")).lower()
        # Prefer browser-friendly H.264 MP4. Avoid files that are only low-res
        # previews when a full derivative is present.
        rank=(0 if ext==".mp4" and "h.264" in fmt else 1 if ext==".mp4" else 2, -size)
        options.append((rank,name,size,resolution(f.get("width"),f.get("height")),duration_seconds(f.get("length"))))
    if not options:
        return None
    _,name,size,res,seconds=min(options,key=lambda option:option[0])
    card.update(url=ARCHIVE+"/download/"+quote(identifier,safe="")+"/"+quote(name,safe=""),source_size=size,
                resolution=res or card["resolution"],duration=seconds or card["duration"])
    return card


def valid_media_url(url):
    try:
        p=urlsplit(url)
        return (p.scheme=="https" and p.hostname=="archive.org" and p.port in (None,443)
            and p.username is None and p.password is None and not p.query and not p.fragment
            and re.fullmatch(r"/download/[^/]+/[^/]+",p.path) and Path(p.path).suffix.lower() in (".mp4",".webm"))
    except ValueError:
        return False


def media_response(item):
    """Follow only trusted Archive media-CDN redirects, never arbitrary hosts."""
    url=item["url"]
    if not valid_media_url(url):
        raise RuntimeError("Invalid Archive media source")
    for _ in range(4):
        r=requests.get(url,stream=True,allow_redirects=False,timeout=(8,25),headers={"Accept-Encoding":"identity","User-Agent":USER_AGENT})
        if r.status_code not in (301,302,303,307,308):
            return r
        location=r.headers.get("Location","")
        r.close()
        target=urljoin(url,location)
        p=urlsplit(target)
        host=p.hostname or ""
        if (p.scheme!="https" or p.username or p.password or p.port not in (None,443)
            or not re.fullmatch(r"(?:archive\.org|ia\d+(?:\.(?:us|ca|eu))?\.archive\.org|dn\d+(?:\.(?:us|ca|eu))?\.archive\.org)",host)
            or not re.match(r"^/(?:\d+/)?(?:items|download)/",p.path)
            or Path(p.path).suffix.lower() not in (".mp4",".webm")):
            raise RuntimeError("Archive redirected outside its approved media hosts")
        url=target
    raise RuntimeError("Too many Archive redirects")

_IMAGE_CACHE=OrderedDict()
_IMAGE_LOCK=threading.Lock()


def thumbnail(identifier):
    if not ID.fullmatch(identifier):
        raise ValueError("Invalid Archive identifier")
    now=time.monotonic()
    with _IMAGE_LOCK:
        cached=_IMAGE_CACHE.get(identifier)
        if cached and now-cached[0]<3600:
            _IMAGE_CACHE.move_to_end(identifier)
            return cached[1],cached[2]
    # The public thumbnail service occasionally has transient failures.
    # The standard archived thumbnail file provides a second official origin path.
    encoded=quote(identifier,safe="")
    last_error=None
    for url in (ARCHIVE+"/services/img/"+encoded,ARCHIVE+"/download/"+encoded+"/__ia_thumb.jpg"):
        try:
            payload,typ=_fetch_thumbnail(url)
            with _IMAGE_LOCK:
                _IMAGE_CACHE[identifier]=(now,payload,typ);_IMAGE_CACHE.move_to_end(identifier)
                while len(_IMAGE_CACHE)>30:_IMAGE_CACHE.popitem(last=False)
            return payload,typ
        except (requests.RequestException,RuntimeError,ValueError) as exc:
            last_error=exc
    raise RuntimeError("Archive artwork unavailable") from last_error


def _fetch_thumbnail(url):
    for _ in range(3):
        with requests.get(url,stream=True,allow_redirects=False,timeout=(8,12),
                          headers={"User-Agent":USER_AGENT,"Accept":"image/jpeg,image/png,image/webp,image/gif"}) as r:
            if r.status_code in (301,302,303,307,308):
                target=urljoin(url,r.headers.get("Location",""));p=urlsplit(target);host=p.hostname or ""
                if (p.scheme!="https" or p.username or p.password or p.port not in (None,443)
                    or not re.fullmatch(r"(?:archive\.org|ia\d+(?:\.(?:us|ca|eu))?\.archive\.org|dn\d+(?:\.(?:us|ca|eu))?\.archive\.org)",host)
                    or not re.match(r"^/(?:\d+/)?(?:items/|download/|services/img/)",p.path)):
                    raise RuntimeError("Unapproved artwork redirect")
                url=target;continue
            typ=r.headers.get("Content-Type","").split(";")[0].lower()
            if r.status_code!=200 or typ not in ("image/jpeg","image/png","image/webp","image/gif"):
                raise RuntimeError("Archive artwork unavailable")
            data=bytearray();deadline=time.monotonic()+15
            for block in r.iter_content(32768):
                data.extend(block)
                if len(data)>1024*1024 or time.monotonic()>deadline:
                    raise RuntimeError("Archive artwork exceeded limits")
            payload=bytes(data)
            valid=(typ=="image/jpeg" and payload.startswith(b"\xff\xd8\xff")
                or typ=="image/png" and payload.startswith(b"\x89PNG\r\n\x1a\n")
                or typ=="image/gif" and payload.startswith((b"GIF87a",b"GIF89a"))
                or typ=="image/webp" and payload.startswith(b"RIFF") and payload[8:12]==b"WEBP")
            if not valid:raise RuntimeError("Archive artwork is not a supported image")
            return payload,typ
    raise RuntimeError("Too many Archive artwork redirects")
