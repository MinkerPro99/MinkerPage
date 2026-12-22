"""Explicit catalog release selection through the existing private SAB bridge.

No RSS, background searches, automatic retry, posting, or Seerr acquisition.
Search labels are candidates; actual library metadata alone establishes playback.
"""
from contextlib import closing
import re
import time
import uuid

import movies_requests as state
import movies_usenet as bridge
import movies_helper_client as helper
import movies_posters
import screenroom_open


def movie_key(key):
    if not state.valid_key(key) or not key.startswith('movie:'):
        raise ValueError('Catalog Usenet selection currently supports movies only.')


def search(root, key, prefs=None):
    movie_key(key)
    pref = state.quality(prefs)
    card = state.title_card(root, key)
    if not card or not isinstance(card.get('title'), str):
        raise ValueError('Open the catalog movie before searching.')
    year = str(card.get('year') or '')
    if not re.fullmatch(r'(19|20)\d{2}', year):
        raise ValueError('A catalog release year is required to search.')
    query = (card['title'][:90] + ' ' + year).strip()
    results = bridge.search(root, query, 'movie')
    out = []
    now = int(time.time())
    with closing(state.database(root)) as db, db:
        db.execute('DELETE FROM usenet_selection WHERE expires<?', (now,))
        for row in results['items']:
            # Labels narrow candidates; owner selection is still required, and
            # neither labels nor this association grant a local catalog identity.
            title = row['title']
            resolution = re.search(r'(?i)(?<!\w)(1080p|2160p)(?!\w)', title)
            if (not resolution or not re.search(r'(?<!\d)' + year + r'(?!\d)', title)
                    or not movies_posters.matching(card, title, 'movie')
                    or pref['min'] == '2160' and resolution[1].lower() != '2160p'
                    or pref['max'] and row['size'] > pref['max'] * 1024**3):
                continue
            db.execute('INSERT OR REPLACE INTO usenet_selection VALUES (?,?,?)', (row['id'], key, now + 600))
            out.append({**row, 'resolution': resolution[1].lower()})
        db.execute('DELETE FROM usenet_selection WHERE id IN (SELECT id FROM usenet_selection ORDER BY expires DESC LIMIT -1 OFFSET 500)')
    return {'key': key, 'items': out, 'maxSize': results['maxSize'],
            'message': 'Choose a release only after checking its title, year and language. Labels are not verified media.' if out else 'No matching HD release was returned by the configured indexers. No download was submitted.'}


def submit(root, key, selection):
    movie_key(key)
    if not isinstance(selection, str) or not bridge.TOKEN.fullmatch(selection):
        raise ValueError('Search again and select a release.')
    if not state.add(root, key):
        raise ValueError('Catalog movie unavailable.')
    now = int(time.time())
    attempt = uuid.uuid4().hex
    with closing(state.database(root)) as db, db:
        db.execute('BEGIN IMMEDIATE')
        chosen = db.execute('SELECT 1 FROM usenet_selection WHERE id=? AND key=? AND expires>=?', (selection, key, now)).fetchone()
        if not chosen:
            raise ValueError('Selection expired or does not belong to this movie.')
        old = db.execute('SELECT state FROM request_flow WHERE key=? AND scope=?', (key, '')).fetchone()
        if old and old[0] in state.ACTIVE | {'unconfirmed', 'available', 'held'}:
            raise ValueError('A request is active, available or unconfirmed. Check its outcome before submitting again.')
        other = db.execute("SELECT 1 FROM usenet_transfer t JOIN request_flow f ON f.key=t.key AND f.scope='' WHERE f.state IN ('starting','queued','downloading','processing','importing','unconfirmed') LIMIT 1").fetchone()
        if other:
            raise ValueError('Another catalog transfer is active or unconfirmed. Check it before submitting again.')
        db.execute('DELETE FROM usenet_selection WHERE id=?', (selection,))
        db.execute('INSERT OR REPLACE INTO usenet_transfer VALUES (?,?,NULL,?)', (key, attempt, now))
        db.execute('INSERT INTO request_flow VALUES (?,?,?,?,?,?,?) ON CONFLICT(key,scope) DO UPDATE SET state=excluded.state,message=excluded.message,attempt=excluded.attempt,job_started=NULL,updated=excluded.updated',
                   (key, '', 'starting', 'Submitting selected release.', attempt, None, now))
    try:
        observed = screenroom_open.request('GET', '/status')
        if not isinstance(observed, dict):
            raise bridge.BridgeError('Reviewed-source worker status unavailable; check it before starting another download.')
        job = observed.get('job')
        if job is not None and (not isinstance(job, dict) or job.get('status') not in ('complete', 'error')):
            raise bridge.BridgeError('Another reviewed-source transfer is active or unconfirmed.')
        result = bridge.enqueue(root, selection, require_import=True)
        ids = result.get('jobIds')
        if not isinstance(ids, list) or len(ids) != 1 or not bridge.public_job_id(ids[0]):
            raise bridge.SubmissionUnconfirmed('Submission outcome unconfirmed. Inspect SABnzbd before another request.')
        with closing(state.database(root)) as db, db:
            db.execute('UPDATE usenet_transfer SET job_id=?,updated=? WHERE key=? AND attempt=?', (ids[0], now, key, attempt))
        state._set(root, key, '', 'queued', 'Selected release queued. Download completion and import are tracked separately.', attempt, expected=attempt)
    except bridge.SubmissionUnconfirmed:
        state._set(root, key, '', 'unconfirmed', 'Submission may have reached SABnzbd. Inspect its queue/history before removing or resubmitting this request.', attempt, expected=attempt)
    except bridge.BridgeError as exc:
        state._set(root, key, '', 'blocked', str(exc), attempt, expected=attempt)
    except (helper.HelperUnavailable, helper.HelperRejected):
        state._set(root, key, '', 'blocked', 'Reviewed-source worker unavailable. Check it before starting another download.', attempt, expected=attempt)


def observed_state(queue, history, imported):
    """Successful transfer is not successful import, and neither grants Play."""
    if imported == 'imported':
        return 'indexing', 'Helper imported the video; waiting for verified local catalog metadata.'
    if imported in ('held', 'failed'):
        return 'held', 'Helper held the file. Inspect the private helper status; no new download was started.'
    if imported == 'importing':
        return 'importing', 'Helper is validating and importing the completed file.'
    if queue:
        status = str(queue.get('status', '')).lower()
        if status in ('downloading', 'fetching'):
            return 'downloading', 'SABnzbd is downloading the selected release.'
        if status in ('queued', 'paused', 'grabbing'):
            return 'queued', 'Release queued or paused in SABnzbd.'
        if status in ('checking','quickcheck','verifying','repairing','extracting','moving','running'):
            return 'processing', 'SABnzbd is processing the selected release.'
        return 'unconfirmed', 'SABnzbd returned an unrecognized transfer state. Check its queue.'
    if history:
        status = str(history.get('status', '')).lower()
        if status in ('failed', 'aborted', 'deleted'):
            return 'failed', 'SABnzbd did not complete the selected transfer.'
        if status == 'completed':
            if imported not in ('waiting','untracked'):
                return 'unconfirmed', 'SABnzbd completed the transfer, but helper import status is unavailable. No new transfer was started.'
            if imported == 'untracked':
                return 'held', 'Transfer complete, but helper tracking is missing. The file remains staged; inspect the helper.'
            return 'importing', 'Transfer complete; awaiting helper validation. The movie is not yet verified locally.'
        if status in ('queued','quickcheck','verifying','repairing','fetching','extracting','moving','running'):
            return 'processing', 'SABnzbd is verifying or unpacking the release.'
        return 'unconfirmed', 'SABnzbd returned an unrecognized history state. Check its history.'
    return 'unconfirmed', 'No exact transfer outcome is available. Check SABnzbd and the helper before another request.'


def exact_slot(data, container, job_id):
    block = data.get(container)
    if not isinstance(block, dict) or not isinstance(block.get('slots'), list):
        raise bridge.BridgeError('Transfer status unavailable.')
    return next((row for row in block['slots'] if isinstance(row, dict) and row.get('nzo_id') == job_id), None)


def reconcile(root):
    # At most one transfer is submitted at a time; cap metadata work regardless
    # of old request history. Exact job filtering avoids the recent-history window.
    with closing(state.database(root)) as db:
        rows = db.execute("SELECT t.key,t.attempt,t.job_id,f.state,t.updated FROM usenet_transfer t JOIN request_flow f ON f.key=t.key AND f.scope='' AND f.attempt=t.attempt WHERE f.state NOT IN ('available','blocked','failed','held') ORDER BY t.updated LIMIT 1").fetchall()
    now = int(time.time())
    for key, attempt, job_id, old, updated in rows:
        if now - updated < 5:
            continue
        if not job_id and old == 'starting' and now - updated < 120:
            continue
        with closing(state.database(root)) as db, db:
            claimed = db.execute('UPDATE usenet_transfer SET updated=? WHERE key=? AND attempt=? AND updated=?', (now,key,attempt,updated)).rowcount
        if claimed != 1:
            continue
        if not job_id:
            state._set(root, key, '', 'unconfirmed', 'Submission outcome is unconfirmed. Check SABnzbd before another request.', attempt, expected=attempt)
            continue
        try:
            token, _ = bridge.config(root)
            q = exact_slot(bridge.sab(token, 'queue', {'nzo_ids': job_id}, timeout=(1,2), budget=3), 'queue', job_id)
            h = None if q else exact_slot(bridge.sab(token, 'history', {'nzo_ids': job_id, 'limit': 1}, timeout=(1,2), budget=3), 'history', job_id)
            imported_status = None
            try:
                imported = helper.request('GET', '/imports/' + job_id)
                if isinstance(imported, dict) and imported.get('id') == job_id:
                    imported_status = imported.get('status')
            except (helper.HelperUnavailable, helper.HelperRejected):
                pass
            new, message = observed_state(q, h, imported_status)
        except (bridge.BridgeError, helper.HelperUnavailable, helper.HelperRejected):
            new, message = 'unconfirmed', 'Transfer or helper status unavailable. No automatic retry was made.'
        state._set(root, key, '', new, message, attempt, expected=attempt)
        with closing(state.database(root)) as db, db:
            db.execute('UPDATE usenet_transfer SET updated=? WHERE key=? AND attempt=?', (now, key, attempt))
