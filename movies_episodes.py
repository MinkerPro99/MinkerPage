"""TMDB series/episode metadata only; no source lookup, requests or downloads.

Endpoints documented at https://developer.themoviedb.org/reference/tv-series-details
and https://developer.themoviedb.org/reference/tv-season-details.
"""
from __future__ import annotations

import datetime
import json
import re

import requests
import movies_posters
from movies_tmdb_catalog import BASE, cached, clean, image_url

KEY = re.compile(r'tv:([1-9][0-9]{0,11})')
ROUTE = re.compile(r'/tv/[1-9][0-9]{0,11}(?:/season/(?:0|[1-9][0-9]{0,2}))?')
MAX_RECORDS = 500
TTL = 900
MAX_RESPONSE = 2 * 1024 * 1024


def _integer(value, low=1, high=10**12 - 1):
    return type(value) is int and low <= value <= high


def _series_id(key):
    match = KEY.fullmatch(key) if isinstance(key, str) else None
    if not match:
        raise ValueError('Invalid TV catalogue identity')
    return int(match[1])


def _date(value):
    if not isinstance(value, str) or not re.fullmatch(r'\d{4}-\d{2}-\d{2}', value):
        return None
    try:
        return datetime.date.fromisoformat(value).isoformat()
    except ValueError:
        return None


def _fetch(token, path):
    # Separate fixed metadata-only whitelist because the existing movie catalogue
    # client intentionally does not accept series-detail endpoints.
    if not isinstance(path, str) or not ROUTE.fullmatch(path):
        raise ValueError('Unsupported series metadata request')
    with requests.Session() as session:
        session.trust_env = False
        with session.get(BASE + path, params={'language': 'en-US'},
                         headers={'Authorization': 'Bearer ' + token, 'Accept': 'application/json'},
                         timeout=(3, 7), allow_redirects=False, stream=True) as response:
            if response.status_code != 200:
                raise RuntimeError('TMDB series metadata unavailable')
            raw = bytearray()
            for chunk in response.iter_content(32768):
                raw.extend(chunk)
                if len(raw) > MAX_RESPONSE:
                    raise RuntimeError('TMDB series metadata response too large')
            data = json.loads(raw)
            if not isinstance(data, dict):
                raise ValueError('Invalid series metadata')
            return data


def _dedupe(rows, number):
    """Reject conflicting provider IDs for the same season/episode number."""
    by_number, conflicts = {}, set()
    for row in rows:
        n = row[number]
        if n in by_number and by_number[n]['tmdb_id'] != row['tmdb_id']:
            conflicts.add(n)
        else:
            by_number[n] = row
    return [by_number[n] for n in sorted(set(by_number) - conflicts)]


def seasons(root, key):
    identifier = _series_id(key)
    token = movies_posters.token(root)
    if not token:
        return {'key': key, 'seasons': [], 'configured': False, 'partial': False}

    def load():
        data = _fetch(token, '/tv/' + str(identifier))
        if data.get('adult') is True or type(data.get('id')) is not int or data['id'] != identifier:
            raise ValueError('Series identity mismatch')
        rows = data.get('seasons')
        if not isinstance(rows, list):
            raise ValueError('Invalid season list')
        found = []
        for row in rows[:MAX_RECORDS]:
            if not isinstance(row, dict):
                continue
            number, tid = row.get('season_number'), row.get('id')
            if not _integer(number, 0, 999) or not _integer(tid):
                continue
            count = row.get('episode_count')
            found.append({'season': number, 'tmdb_id': tid,
                          'name': clean(row.get('name')) or ('Specials' if number == 0 else f'Season {number}'),
                          'episode_count': count if _integer(count, 0, 9999) else None,
                          'overview': clean(row.get('overview'), 1200),
                          'air_date': _date(row.get('air_date')),
                          'thumbnail': image_url(row.get('poster_path'), 'w500')})
        normalized = _dedupe(found, 'season')
        return {'key': key, 'seasons': normalized, 'configured': True,
                'partial': len(rows) > MAX_RECORDS or len(normalized) < len(rows)}

    return cached(root, 'series-seasons-v1:' + key, load, TTL)


def episodes(root, key, season):
    identifier = _series_id(key)
    if not _integer(season, 0, 999):
        raise ValueError('Invalid season number')
    token = movies_posters.token(root)
    if not token:
        return {'key': key, 'season': season, 'episodes': [], 'configured': False, 'partial': False}
    season_rows = seasons(root, key)
    match = next((row for row in season_rows['seasons'] if row['season'] == season), None)
    if match is None:
        raise ValueError('Season is not listed for this series')
    season_id = match['tmdb_id']

    def load():
        data = _fetch(token, '/tv/' + str(identifier) + '/season/' + str(season))
        if (type(data.get('id')) is not int or data['id'] != season_id or
                type(data.get('season_number')) is not int or data['season_number'] != season):
            raise ValueError('Season identity mismatch')
        rows = data.get('episodes')
        if not isinstance(rows, list):
            raise ValueError('Invalid episode list')
        found = []
        for row in rows[:MAX_RECORDS]:
            if not isinstance(row, dict):
                continue
            number, tid = row.get('episode_number'), row.get('id')
            if not _integer(number, 0, 9999) or not _integer(tid):
                continue
            if (type(row.get('show_id')) is not int or row['show_id'] != identifier or
                    type(row.get('season_number')) is not int or row['season_number'] != season):
                continue
            runtime = row.get('runtime')
            found.append({'episode': number, 'season': season, 'tmdb_id': tid,
                          'title': clean(row.get('name')) or f'Episode {number}',
                          'description': clean(row.get('overview'), 1200),
                          'air_date': _date(row.get('air_date')),
                          'duration': runtime * 60 if _integer(runtime, 1, 1440) else None,
                          'thumbnail': image_url(row.get('still_path'), 'w500')})
        normalized = _dedupe(found, 'episode')
        return {'key': key, 'season': season, 'episodes': normalized, 'configured': True,
                'partial': len(rows) > MAX_RECORDS or len(normalized) < len(rows)}

    return cached(root, f'series-episodes-v1:{key}:{season}:{season_id}', load, TTL)
