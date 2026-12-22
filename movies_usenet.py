"""Owner-authorized, manual SABnzbd bridge. No automatic searches or downloads.

Only operator-approved HTTPS indexer hosts may supply an NZB. Credentials and
opaque one-use result IDs remain outside the public site. No uploads/posting,
RSS, automatic requesting, or automatic importing of downloaded media.
"""
from __future__ import annotations

from contextlib import closing
import fcntl
import ipaddress
import json
import math
import os
import re
import secrets
import shutil
import socket
import sqlite3
import stat
import time
from urllib.parse import urlsplit
from xml.etree import ElementTree

import requests
import movies_helper_client
import movies_posters

SAB = 'http://127.0.0.1:18080/api'
GIB = 1024 ** 3
MAX_QUEUE_SIZE = 8 * GIB
MAX_RESPONSE = 2 * 1024 * 1024
MAX_NZB = 8 * 1024 * 1024
TOKEN = re.compile(r'^[0-9a-f]{40}$')
SIZE = re.compile(r'^([0-9]+(?:\.[0-9]+)?)\s*(B|KB|MB|GB|TB|KiB|MiB|GiB|TiB)$', re.I)
HOST = re.compile(r'^[a-z0-9](?:[a-z0-9.-]{0,251}[a-z0-9])?$', re.I)


class BridgeError(Exception):
    """Only fixed, public-safe error strings are used."""


class SubmissionUnconfirmed(BridgeError):
    """A submission may have reached SABnzbd; never retry automatically."""


def config(root):
    path = root / 'usenet-settings.json'
    try:
        # A root-owned 0600 config must not be a link or an open directory.
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'r', encoding='utf-8') as file:
            info = os.fstat(file.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077 or info.st_size > 8192:
                raise BridgeError('Usenet settings must be private and owned by the API user.')
            data = json.load(file)
    except FileNotFoundError:
        raise BridgeError('Usenet search is not configured on this server yet.') from None
    except (OSError, ValueError):
        raise BridgeError('Usenet settings are unavailable or invalid.') from None
    key = data.get('api_key') if isinstance(data, dict) else None
    hosts = data.get('indexer_hosts') if isinstance(data, dict) else None
    if not isinstance(key, str) or not re.fullmatch(r'[a-zA-Z0-9]{20,128}', key) or not isinstance(hosts, list) or not hosts or len(hosts) > 10 or any(not isinstance(h, str) or not HOST.fullmatch(h) or '.' not in h for h in hosts):
        raise BridgeError('Usenet settings are incomplete.')
    return key, {h.lower() for h in hosts}


def bounded(response, limit, budget=30):
    response.raise_for_status()
    if response.status_code != 200:
        raise BridgeError('The download service returned an unexpected response.')
    content = bytearray()
    end = time.monotonic() + budget
    for chunk in response.iter_content(32768):
        content.extend(chunk)
        if len(content) > limit or time.monotonic() > end:
            raise BridgeError('The service response exceeded its size or time limit.')
    return bytes(content)


def sab(key, mode, fields=None, nzb=None, timeout=(3,22), budget=30):
    params = {'mode': mode, 'output': 'json', 'apikey': key, **(fields or {})}
    try:
        with requests.Session() as session:
            session.trust_env = False
            if nzb is None:
                response = session.get(SAB, params=params, timeout=timeout, stream=True, allow_redirects=False)
            else:
                response = session.post(SAB, data=params, files={'nzbfile': ('selected.nzb', nzb, 'application/x-nzb')}, timeout=(3, 22), stream=True, allow_redirects=False)
            with response:
                raw = bounded(response, MAX_RESPONSE, budget)
        data = json.loads(raw)
    except (requests.RequestException, ValueError, OSError):
        raise BridgeError('SABnzbd could not be reached or returned an invalid response.') from None
    if not isinstance(data, dict) or data.get('status') is False or data.get('error'):
        raise BridgeError('SABnzbd rejected the request. Check its configuration and queue.')
    return data


def safe_url(value, hosts):
    if not isinstance(value, str) or len(value) > 4096 or any(c in value for c in ('\r', '\n', '\\')):
        return False
    try:
        parts = urlsplit(value)
        return (parts.scheme == 'https' and parts.hostname in hosts and parts.port in (None, 443)
                and not parts.username and not parts.password and bool(parts.path) and not parts.fragment)
    except ValueError:
        return False


def parsed_size(value):
    match = SIZE.fullmatch(str(value).strip())
    if not match:
        return 0
    factor = {'b': 1, 'kb': 1000, 'mb': 1000 ** 2, 'gb': 1000 ** 3, 'tb': 1000 ** 4,
              'kib': 1024, 'mib': 1024 ** 2, 'gib': GIB, 'tib': GIB * 1024}[match[2].lower()]
    try:
        return int(float(match[1]) * factor)
    except (OverflowError, ValueError):
        return 0


def db(root):
    path = root / 'usenet-results.sqlite3'
    fd = os.open(path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise BridgeError('Private search cache is unavailable.')
    finally:
        os.close(fd)
    conn = sqlite3.connect(path, timeout=5)
    conn.execute('CREATE TABLE IF NOT EXISTS results (id TEXT PRIMARY KEY, url TEXT NOT NULL, title TEXT NOT NULL, size INTEGER NOT NULL, expires INTEGER NOT NULL, kind TEXT NOT NULL DEFAULT \"movie\")')
    if 'kind' not in [col[1] for col in conn.execute('PRAGMA table_info(results)')]:
        try:conn.execute('ALTER TABLE results ADD COLUMN kind TEXT NOT NULL DEFAULT \"movie\"')
        except sqlite3.OperationalError:
            if 'kind' not in [col[1] for col in conn.execute('PRAGMA table_info(results)')]:raise
    return conn


def search(root, query, kind):
    key, hosts = config(root)
    query = str(query).strip()
    if not 2 <= len(query) <= 100 or any(ord(c) < 32 for c in query):
        raise BridgeError('Enter a search term between 2 and 100 characters.')
    cat = {'all': '2000,5000', 'movie': '2000', 'series': '5000'}.get(kind)
    if not cat:
        raise BridgeError('Choose Movies, Series or All titles.')
    result = sab(key, 'nzbsearch', {'search': query, 'cat': cat}).get('nzbsearch')
    if not isinstance(result, dict) or not isinstance(result.get('results'), list):
        raise BridgeError('No indexer results are available. Check the configured indexer in SABnzbd.')
    items = []
    now = int(time.time())
    with closing(db(root)) as conn, conn:
        conn.execute('DELETE FROM results WHERE expires < ?', (now,))
        for item in result['results'][:100]:
            if not isinstance(item, dict) or not safe_url(item.get('url'), hosts) or item.get('password') not in (False, None, 0):
                continue
            title = str(item.get('title') or '').strip()[:250]
            size = parsed_size(item.get('size_str'))
            if not title or not 0 < size <= MAX_QUEUE_SIZE:
                continue
            token = secrets.token_hex(20)
            item_kind='series' if kind=='series' or str(item.get('category','')).lower().startswith(('tv','series')) else 'movie'
            conn.execute('INSERT INTO results (id,url,title,size,expires,kind) VALUES (?,?,?,?,?,?)', (token, item['url'], title, size, now + 600,item_kind))
            items.append({'id': token, 'title': title, 'size': size, 'age': str(item.get('age') or '')[:25], 'category': str(item.get('category') or '')[:100], 'type':item_kind})
        conn.execute('DELETE FROM results WHERE id IN (SELECT id FROM results ORDER BY expires DESC LIMIT -1 OFFSET 500)')
    return {'items': items, 'limited': len(items) < len(result['results']), 'maxSize': MAX_QUEUE_SIZE}


def artwork(root, query, kind, ids):
    if not isinstance(query,str) or not 2<=len(query.strip())<=100 or kind not in ('all','movie','series') or not isinstance(ids,list) or len(ids)>100:
        raise BridgeError('Invalid poster request.')
    ids=list(dict.fromkeys(i for i in ids if isinstance(i,str) and TOKEN.fullmatch(i)))
    if not ids:return {'artwork':{},'tmdb':False}
    placeholder=','.join('?' for _ in ids)
    with closing(db(root)) as conn:
        rows=conn.execute(f'SELECT id,title,kind FROM results WHERE id IN ({placeholder}) AND expires>=?',(*ids,int(time.time()))).fetchall()
    if not rows:return {'artwork':{},'tmdb':False}
    key=movies_posters.token(root)
    candidates=movies_posters.public_candidates(query,kind,key)
    artwork={}
    for id,title,item_kind in rows:
        found=movies_posters.choose(candidates,title,item_kind)
        if found:artwork[id]=found
    return {'artwork':artwork,'tmdb':any(v['source']=='TMDB' for v in artwork.values())}


def fetch_nzb(url, hosts):
    if not safe_url(url, hosts):
        raise BridgeError('The selected source is not approved.')
    try:
        # Exact operator-approved origin only, HTTPS, no redirect, no proxy or local IP destinations.
        ips = socket.getaddrinfo(urlsplit(url).hostname, 443, type=socket.SOCK_STREAM)
        if not ips or any(not ipaddress.ip_address(info[4][0]).is_global for info in ips):
            raise BridgeError('The selected source does not resolve publicly.')
        with requests.Session() as sess:
            sess.trust_env = False
            with sess.get(url, timeout=(4, 12), stream=True, allow_redirects=False) as response:
                raw = bounded(response, MAX_NZB)
    except (OSError, requests.RequestException, ValueError):
        raise BridgeError('The selected NZB could not be retrieved securely.') from None
    if re.search(br'<!ENTITY|<!DOCTYPE[^>]*\[', raw, re.I) or b'\x00' in raw:
        raise BridgeError('The NZB contains unsupported XML.')
    try:
        document = ElementTree.fromstring(raw)
        if document.tag.rsplit('}', 1)[-1] != 'nzb' or not any(n.tag.rsplit('}', 1)[-1] == 'file' for n in document):
            raise ValueError()
        total = 0
        for node in document.iter():
            if node.tag.rsplit('}', 1)[-1] == 'segment':
                count = int(node.get('bytes', '0'))
                if count <= 0:
                    raise ValueError()
                total += count
                if total > MAX_QUEUE_SIZE:
                    raise BridgeError('The NZB exceeds the maximum allowed download size.')
        if not total:
            raise ValueError()
    except (ValueError, ElementTree.ParseError):
        raise BridgeError('The selected source did not return a valid NZB.') from None
    return raw, total


def enqueue(root, token, require_import=False):
    key, hosts = config(root)
    if not isinstance(token, str) or not TOKEN.fullmatch(token):
        raise BridgeError('Search again and select a valid result.')
    with (root / '.usenet-queue.lock').open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise BridgeError('A download selection is already being processed.') from None
        with closing(db(root)) as conn, conn:
            row = conn.execute('SELECT url,title,size,kind FROM results WHERE id=? AND expires>=?', (token, int(time.time()))).fetchone()
            if not row:
                raise BridgeError('This search result expired or was already submitted. Search again.')
            url, title, size, kind = row
            if not 0 < size <= MAX_QUEUE_SIZE or shutil.disk_usage(root).free < 2 * size + 15 * GIB:
                raise BridgeError('Not enough free server space for download and unpacking.')
            queue = sab(key, 'queue').get('queue')
            if not isinstance(queue, dict) or not isinstance(queue.get('slots'), list) or queue['slots']:
                raise BridgeError('Finish the existing SABnzbd queue first.')
            auto=False
            try:
                helper=movies_helper_client.request('GET','/status')
                auto=helper.get('autoImport') is True
            except (movies_helper_client.HelperUnavailable,movies_helper_client.HelperRejected):pass
            if require_import and (not auto or helper.get('importTracking') is not True):
                raise BridgeError('Update the Screenroom helper before catalog downloads; tracked auto-import is required.')
            script='None'
            if auto:
                scripts=sab(key,'get_scripts').get('scripts',[])
                if 'screenroom-complete.py' not in scripts:raise BridgeError('Auto-import is not ready. Set the SABnzbd Scripts Folder to /config/scripts.')
                script='screenroom-complete.py'
            # Consume before transfer. An uncertain upstream response must never auto-retry.
            conn.execute('DELETE FROM results WHERE id=?', (token,))
        data, actual = fetch_nzb(url, hosts)
        if shutil.disk_usage(root).free < 2 * actual + 15 * GIB:
            raise BridgeError('Not enough free server space for the selected NZB.')
        job_name = re.sub(r'[^A-Za-z0-9 ._()-]', '_', title).strip(' .')[:150] or 'Screenroom download'
        try:
            result = sab(key, 'addfile', {'cat': '*', 'script': script, 'priority': 0, 'pp': 2, 'nzbname': job_name}, nzb=data)
        except BridgeError:
            raise SubmissionUnconfirmed('Submission outcome is unknown. Check SABnzbd before submitting again.') from None
        ids=result.get('nzo_ids')
        if result.get('status') is not True or not isinstance(ids,list) or len(ids)!=1 or not public_job_id(ids[0]):
            raise SubmissionUnconfirmed('The download was not confirmed. Check SABnzbd before submitting again.')
        if auto:
            try:
                movies_helper_client.request('POST','/track',{'ids':result['nzo_ids'],'kind':kind,'confirm':True})
            except (movies_helper_client.HelperUnavailable,movies_helper_client.HelperRejected):auto=False
    return {'ok': True, 'title': title,'autoImport':auto,'jobIds':[i for i in result['nzo_ids'] if isinstance(i,str) and re.fullmatch(r'(?:SABnzbd_nzo_[A-Za-z0-9_-]{1,100}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})',i)]}


def number(value, maximum):
    try:
        n=float(str(value).strip().rstrip('%'))
        return min(maximum,max(0,n)) if math.isfinite(n) else None
    except (ValueError,TypeError,OverflowError):return None


def public_job_id(value):
    return value if isinstance(value,str) and re.fullmatch(r'(?:SABnzbd_nzo_[A-Za-z0-9_-]{1,100}|[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})',value) else None


def queue_status(root):
    key, _ = config(root)
    data = sab(key, 'queue').get('queue')
    if not isinstance(data, dict) or not isinstance(data.get('slots'), list):
        raise BridgeError('The SABnzbd queue is unavailable.')
    items=[]
    for slot in data['slots'][:20]:
        if not isinstance(slot,dict):continue
        mb=number(slot.get('mb'),10**8);left=number(slot.get('mbleft'),10**8)
        progress=number(slot.get('percentage'),100)
        if progress is None and mb and left is not None:progress=100*max(0,mb-left)/mb
        eta=slot.get('timeleft');eta=eta if isinstance(eta,str) and re.fullmatch(r'\d{1,4}:\d{2}:\d{2}',eta) and eta!='0:00:00' else None
        items.append({'id':public_job_id(slot.get('nzo_id')),'title':str(slot.get('filename') or 'Download')[:250],'status':str(slot.get('status') or '')[:40],'progress':round(progress,1) if progress is not None else None,'total':round(mb*1024**2) if mb is not None else None,'received':round(max(0,mb-left)*1024**2) if mb is not None and left is not None else None,'eta':eta})
    speed=number(data.get('kbpersec'),10**9)
    recent=[]
    # Only local read-only history is checked. Never infer success from a disappearing queue entry.
    try:
        history={} if items else sab(key,'history',{'limit':8}).get('history',{})
        for row in history.get('slots',[])[:8]:
            if isinstance(row,dict) and public_job_id(row.get('nzo_id')):
                status=str(row.get('status') or '')[:40]
                failure=str(row.get('fail_message') or '').lower()
                reason='Incomplete data: SABnzbd could not reconstruct the file.' if 'sabnzbd.org/not-complete' in failure else 'SABnzbd did not complete the transfer.' if status.lower() in ('failed','aborted','deleted') else ''
                recent.append({'id':public_job_id(row['nzo_id']),'status':status,'reason':reason})
    except (BridgeError,ValueError,AttributeError,TypeError):pass
    return {'items':items,'speedBytes':round(speed*1024) if speed is not None else None,'recent':recent}
