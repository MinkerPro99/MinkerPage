"""Metadata-only discovery. Commercial titles never expose media transfer URLs."""
from __future__ import annotations

import concurrent.futures
import hashlib
import html
import json
import re
import threading
import time
from collections import OrderedDict
from urllib.parse import quote, urlencode, urlsplit

import requests

PAGE_SIZE=24
UA="MinkerPage-Media/1.2 (https://minkerpage.ch)"
CACHE=OrderedDict()
LOCK=threading.Lock()


def clean(value, limit=180):
    return re.sub(r"\s+"," ",html.unescape(re.sub(r"<[^>]*>"," ",str(value or "")))).strip()[:limit]


def https(url, hosts):
    try:
        p=urlsplit(url or "")
        return url if p.scheme=="https" and p.hostname in hosts and not p.username and not p.password and p.port in (None,443) else None
    except (ValueError,TypeError):
        return None


def apple_image(url):
    try:
        p=urlsplit(url or "")
        return url if p.scheme=="https" and p.hostname and re.fullmatch(r"is\d+-ssl\.mzstatic\.com",p.hostname) and not p.username and not p.password and p.port in (None,443) else None
    except (ValueError,TypeError):
        return None


def _get(url,params=None,ttl=600):
    # Call sites use only hard-coded metadata endpoints and encoded search terms.
    key=(url,str(params));now=time.monotonic()
    with LOCK:
        old=CACHE.get(key)
        if old and now-old[0]<ttl:
            CACHE.move_to_end(key)
            return old[1]
    with requests.get(url,params=params,headers={"User-Agent":UA,"Accept":"application/json"},stream=True,allow_redirects=False,timeout=(8,15)) as r:
        if r.status_code!=200:
            raise RuntimeError("Metadata source unavailable")
        data=bytearray();deadline=time.monotonic()+20
        for block in r.iter_content(65536):
            data.extend(block)
            if len(data)>5*1024*1024 or time.monotonic()>deadline:
                raise RuntimeError("Metadata exceeded limits")
        result=json.loads(data)
    with LOCK:
        CACHE[key]=(now,result);CACHE.move_to_end(key)
        while len(CACHE)>40:CACHE.popitem(last=False)
    return result


def card(id,title,kind,**values):
    return dict(id="discover-"+str(id),title=title,type=kind,commercial=True,stored=False,downloadable=False,managed=False,**values)


PINNED=[
    card("kingsman","Kingsman: The Secret Service","movie",year="2015",duration=7680,resolution="Up to 4K (provider)",
         description="Spy action and comedy.",
         thumbnail="https://is1-ssl.mzstatic.com/image/thumb/Video3/v4/f7/5b/b2/f75bb2dd-f38b-edf6-c726-6c5d31b6a29f/pr_source.lsr/100x100bb.jpg",
         source="Apple TV / JustWatch CH",source_link="https://www.justwatch.com/ch/Film/Kingsman-The-Secret-Service",
         viewing_url="https://tv.apple.com/ch/movie/kingsman-the-secret-service/umc.cmc.3ctvl20191yla31fml4q8zkvp?l=en",viewing_label="View on Apple TV",
         availability="Commercial film · check Swiss streaming or rental options"),
    card("minecraft","A Minecraft Movie","movie",year="2025",duration=6060,resolution="Up to 4K (provider)",
         description="Adventure based on the Minecraft universe.",
         thumbnail="https://is1-ssl.mzstatic.com/image/thumb/Video211/v4/26/22/54/26225448-3468-16a5-0b41-709d99f144f7/MinecraftMovie_STD_APO_H_DD_KA_TT_3840x2160_300dpi_EN.jpg/1200x675.jpg",
         source="Apple TV / JustWatch CH",source_link="https://www.justwatch.com/ch/Film/minecraft",
         viewing_url="https://tv.apple.com/ch/movie/a-minecraft-movie/umc.cmc.1od4a1ayyjqn43uz8fel7ei5e?l=en",viewing_label="View on Apple TV",
         availability="Commercial film · check Swiss streaming or rental options"),
    card("avengers-doomsday","Avengers: Doomsday","movie",year="2026",duration=None,resolution=None,
         description="Marvel Studios theatrical release.",
         thumbnail="https://lumiere-a.akamaihd.net/v1/images/p_disneymovies_avengers_doomsday_final_poster_6418ce17.jpeg?region=0%2C0%2C540%2C810",
         source="Disney Movies",source_link="https://movies.disney.com/avengers-doomsday",
         viewing_url="https://movies.disney.com/avengers-doomsday",viewing_label="Official movie page",
         availability="Theatrical release December 2026 · check current release status"),
]


def _chart():
    data=_get("https://itunes.apple.com/ch/rss/topmovies/limit=100/json",ttl=3600)
    rows=[]
    for e in data.get("feed",{}).get("entry",[]):
        id=e.get("id",{}).get("attributes",{}).get("im:id")
        title=clean(e.get("im:name",{}).get("label"))
        link=https(e.get("id",{}).get("label"),{"itunes.apple.com","tv.apple.com"})
        if not link:
            links=e.get("link",[])
            if isinstance(links,dict):links=[links]
            link=next((v for l in links if (v:=https(l.get("attributes",{}).get("href"),{"itunes.apple.com","tv.apple.com"}))),None)
        if not title or not id or not link:
            continue
        pics=[v for item in e.get("im:image",[]) if (v:=apple_image(item.get("label")))]
        yr=clean(e.get("im:releaseDate",{}).get("label"),4)
        rows.append(card("apple-"+str(id),title,"movie",year=yr,duration=None,resolution=None,
                         thumbnail=pics[-1] if pics else None,source="Apple TV Swiss chart",source_link=link,
                         viewing_url=link,viewing_label="View on Apple TV",availability="Commercial title · provider may charge",
                         description=clean(e.get("category",{}).get("attributes",{}).get("label"),60)))
    return rows


def _tv(query):
    if query:
        data=_get("https://api.tvmaze.com/search/shows",{"q":query},ttl=900)
        rows=[e.get("show",{}) for e in data]
    else:
        rows=_get("https://api.tvmaze.com/shows",{"page":0},ttl=3600)
        rows=sorted(rows,key=lambda r: float(r.get("rating",{}).get("average") or 0),reverse=True)[:48]
    out=[]
    for r in rows:
        title=clean(r.get("name"))
        id=r.get("id");link=https(r.get("url"),{"www.tvmaze.com","tvmaze.com"})
        if not id or not title or not link:continue
        image=https((r.get("image") or {}).get("medium"),{"static.tvmaze.com"})
        runtime=r.get("averageRuntime") or r.get("runtime")
        official=r.get("officialSite")
        # Link to a provider search, not a guessed subscription/availability claim.
        viewing="https://www.justwatch.com/ch/Suche?"+urlencode({"q":title})
        out.append(card("tv-"+str(id),title,"series",year=clean(r.get("premiered"),4),
                  duration=int(runtime)*60 if isinstance(runtime,(int,float)) and runtime>0 else None,
                  resolution=None,thumbnail=image,source="TVmaze (CC BY-SA)",source_link=link,
                  viewing_url=viewing,viewing_label="Check Swiss viewing options",availability="Episode runtime · availability varies by provider",
                  description=" · ".join(clean(g,30) for g in r.get("genres",[])[:4])))
    return out


def _claim(entity,p):
    for claim in entity.get("claims",{}).get(p,[]):
        if claim.get("rank")=="deprecated":continue
        value=claim.get("mainsnak",{}).get("datavalue",{}).get("value")
        if value is not None:return value
    return None


def _wiki(query):
    params={"action":"wbsearchentities","search":query,"language":"en","limit":25,"format":"json"}
    rows=_get("https://www.wikidata.org/w/api.php",params,ttl=1800).get("search",[])
    candidates=[]
    for r in rows:
        id=r.get("id","");description=clean(r.get("description"))
        if re.fullmatch(r"Q\d+",id) and re.search(r"\b(?:film|movie)\b",description,re.I) and not re.search(r"\b(?:franchise|series|actor|director|company|producer|soundtrack|book|novel|festival|character|award)\b",description,re.I):
            candidates.append(r)
        elif re.fullmatch(r"Q\d+",id) and re.search(r"\b(?:film|movie) directed by\b",description,re.I):
            candidates.append(r)
    if not candidates:return []
    entities=_get("https://www.wikidata.org/w/api.php",{"action":"wbgetentities","ids":"|".join(r["id"] for r in candidates),"props":"claims|labels","languages":"en","format":"json"},ttl=1800).get("entities",{})
    result=[]
    for r in candidates:
        id=r["id"];entity=entities.get(id,{})
        types=[c.get("mainsnak",{}).get("datavalue",{}).get("value",{}).get("id") for c in entity.get("claims",{}).get("P31",[])]
        if not set(types).intersection({"Q11424","Q24869","Q202866","Q506240","Q1261214"}):
            continue
        title=clean(r.get("label"))
        if not title:continue
        year=(_claim(entity,"P577") or {}).get("time","")[1:5]
        dur=_claim(entity,"P2047") or {};seconds=None
        try:
            v=float(dur.get("amount"));unit=dur.get("unit","").split("/")[-1]
            seconds=round(v*60 if unit=="Q7727" else v if unit=="Q11574" else 0) or None
        except (ValueError,TypeError):pass
        image=_claim(entity,"P18")
        thumb=None
        if isinstance(image,str) and image.lower().endswith((".jpg",".jpeg",".png",".webp")) and "/" not in image and "\\" not in image:
            name=image.replace(" ","_");digest=hashlib.md5(name.encode()).hexdigest()
            thumb="https://upload.wikimedia.org/wikipedia/commons/"+digest[0]+"/"+digest[:2]+"/"+quote(name)
        result.append(card("wiki-"+id,title,"movie",year=year,duration=seconds,resolution=None,
             thumbnail=thumb,description=clean(r.get("description"),110),source="Wikidata",source_link="https://www.wikidata.org/wiki/"+id,
             viewing_url="https://www.justwatch.com/ch/Suche?"+urlencode({"q":title}),
             viewing_label="Check Swiss viewing options",availability="Metadata listing · check provider availability"))
    return result


def search(query,kind,page,metadata_key=""):
    query=clean(query,100)
    items=[]
    if kind!="series":
        items.extend(i for i in PINNED if not query or query.casefold() in (i["title"]+" "+i["description"]).casefold() or (query.casefold()=="ein minecraft film" and i["id"]=="discover-minecraft"))
    tasks=[]
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
        if kind!="series":
            if query:
                def chart_matches():
                    return [i for i in _chart() if query.casefold() in i["title"].casefold()]
                tasks.append(pool.submit(chart_matches))
                tasks.append(pool.submit(_wiki,query))
            else:
                tasks.append(pool.submit(_chart))
        if kind!="movie":tasks.append(pool.submit(_tv,query))
        if query and metadata_key:
            # Metadata only; no source matching or download actions.
            def tmdb_catalog():
                import movies_posters
                out=[]
                for row in movies_posters.tmdb(query,metadata_key,kind):
                    title=row['title'];kind_=row['type'];year=row.get('year')
                    out.append(card("tmdb-"+hashlib.sha256((kind_+title+str(year)).encode()).hexdigest()[:20],title,kind_,year=year,
                        thumbnail=row['thumbnail'],source='TMDB',source_link='https://www.themoviedb.org',
                        viewing_url="https://www.justwatch.com/ch/Suche?"+urlencode({"q":title}),viewing_label='Check Swiss viewing options',
                        availability='Catalog metadata; provider availability varies'))
                return out
            tasks.append(pool.submit(tmdb_catalog))
        failures=0
        for task in tasks:
            try:items.extend(task.result())
            except (requests.RequestException,RuntimeError,ValueError,TypeError,KeyError,AttributeError):
                failures+=1
    if failures==len(tasks) and not items:
        raise RuntimeError("Discovery providers temporarily unavailable")
    # Deduplicate records by normalized title/year, preferring the verified provider cards.
    unique=[];seen={}
    for item in items:
        key=(item["type"],re.sub(r"[^\w]+","",item["title"].casefold()),str(item.get("year") or ""))
        if key in seen:
            index=seen[key]
            if not unique[index].get("thumbnail") and item.get("thumbnail"):unique[index]=item
            continue
        seen[key]=len(unique);unique.append(item)
    total=len(unique);start=(page-1)*PAGE_SIZE
    return {"items":unique[start:start+PAGE_SIZE],"total":total,"page":page,"pageSize":PAGE_SIZE,"hasMore":start+PAGE_SIZE<total}
