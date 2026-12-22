"""Bounded provider adapters; no dynamic providers or user-supplied URLs.

This adapter serves the fixed reviewed-source worker. Explicit catalog Usenet
selections use movies_usenet_requests and the existing private SABnzbd bridge.
Seerr is metadata only, never evidence of transfer or local playback.
"""
from typing import Protocol

import screenroom_open
from movies_helper_client import HelperRejected, HelperUnavailable


class SourceProvider(Protocol):
    def source(self, key: str, scope: str) -> dict | None: ...
    def start(self, key: str) -> dict: ...


class ProviderBlocked(Exception):
    """A known prerequisite prevents submission; no new job was sent."""


class ReviewedSourceProvider:
    def source(self, key, scope):
        return screenroom_open.source_info(key) if not scope else None

    def start(self, key):
        source = self.source(key, '')
        if not source or source.get('resolution') not in ('1080p', '1080p class', '4K'):
            raise HelperRejected('No eligible reviewed source.')
        result = screenroom_open.request('GET', '/status')
        if not isinstance(result, dict):
            raise HelperUnavailable('Downloader status not confirmed.')
        supported = result.get('sources')
        if isinstance(supported, list) and key not in supported:
            raise ProviderBlocked('The reviewed source is registered, but the downloader service needs its source registry update.')
        job = result.get('job') or {}
        if not isinstance(job, dict):
            raise HelperUnavailable('Downloader status not confirmed.')
        if job and job.get('status') not in ('downloading', 'importing', 'complete', 'error'):
            raise HelperUnavailable('Downloader status not confirmed.')
        if job.get('status') in ('downloading', 'importing'):
            if job.get('key') != key:
                raise ProviderBlocked('Another download is running. Retry when it finishes.')
        else:
            result = screenroom_open.request('POST', '/start', {'key': key, 'confirm': True})
            job = result.get('job') if isinstance(result, dict) else None
        if (not isinstance(job, dict) or job.get('key') != key
                or type(job.get('started')) is not int or job['started'] <= 0
                or job.get('status') not in ('downloading', 'importing', 'complete', 'error')):
            raise HelperUnavailable('Download start not confirmed.')
        return job


REVIEWED: SourceProvider = ReviewedSourceProvider()
MEDIA_STATUS = {1: 'unknown', 2: 'pending', 3: 'processing', 4: 'partial', 5: 'available', 6: 'deleted'}
REQUEST_STATUS = {1: 'pending approval', 2: 'approved', 3: 'declined'}


def seerr_projection(data, kind, identifier):
    """Allowlist metadata fields; reject conflicting identities and malformed data."""
    if not isinstance(data, dict) or type(data.get('id')) is not int or data['id'] != identifier:
        raise ValueError('Identity mismatch')
    info = data.get('mediaInfo')
    if info is None:
        info = {}
    if not isinstance(info, dict):
        raise ValueError('Invalid media metadata')
    if info and (type(info.get('tmdbId')) is not int or info['tmdbId'] != identifier
                 or info.get('mediaType', kind) != kind):
        raise ValueError('Identity mismatch')
    rows = info.get('requests')
    if rows is None:
        rows = []
    if not isinstance(rows, list):
        raise ValueError('Invalid request metadata')
    out = []
    for row in rows[:50]:
        if (not isinstance(row, dict) or type(row.get('id')) is not int or row['id'] <= 0
                or type(row.get('status')) is not int or row['status'] not in REQUEST_STATUS):
            continue
        out.append({'id': row['id'], 'status': REQUEST_STATUS[row['status']]})
    status = info.get('status')
    return {'status': MEDIA_STATUS.get(status, 'unknown') if type(status) is int else 'unknown', 'requests': out}
