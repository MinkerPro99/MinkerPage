"""Owner-scoped playback history for already-present local media.

The calling API must authenticate the owner and resolve the item against the
private library before recording or returning progress. No remote requests
are performed and no filesystem paths or media credentials are persisted.
"""
from __future__ import annotations

import math
import os
import re
import sqlite3
import stat
import time
from contextlib import closing

LOCAL_ID = re.compile(r"local-[a-f0-9]{32}")
MAX_DURATION = 7 * 24 * 60 * 60
MAX_HISTORY = 2000
MAX_RECENT = 100


def _item_id(value):
    if not isinstance(value, str) or not LOCAL_ID.fullmatch(value):
        raise ValueError("Invalid local media identity")
    return value


def _seconds(value):
    # Reject booleans, strings, infinities and NaN instead of coercing them.
    if type(value) not in (int, float):
        raise ValueError("Invalid playback time")
    if not 0 <= value <= MAX_DURATION or not math.isfinite(value):
        raise ValueError("Invalid playback time")
    return float(value)


def _database(root):
    path = root / "playback-history.sqlite3"
    # Create before sqlite opens it so even a freshly initialized file is private.
    fd = os.open(path, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeError("Playback history storage unavailable")
    finally:
        os.close(fd)
    connection = sqlite3.connect(path, timeout=3)
    try:
        connection.execute(
            "CREATE TABLE IF NOT EXISTS history ("
            "item_id TEXT PRIMARY KEY, position REAL NOT NULL, "
            "duration REAL NOT NULL, updated REAL NOT NULL)"
        )
    except Exception:
        connection.close()
        raise
    return connection


def _row(row):
    if row is None:
        return None
    item_id, position, duration, updated = row
    completed = position >= duration * 0.95 and duration - position <= 30
    return {
        "id": item_id,
        "position": position,
        "duration": duration,
        "updated": updated,
        "completed": completed,
        "resumePosition": 0 if completed else position,
    }


def record(root, item_id, position, duration):
    """Save progress in seconds, returning the updated history record."""
    item_id = _item_id(item_id)
    position, duration = _seconds(position), _seconds(duration)
    if duration <= 0 or position > duration:
        raise ValueError("Invalid playback time")
    updated = time.time()
    with closing(_database(root)) as conn, conn:
        conn.execute(
            "INSERT INTO history VALUES (?,?,?,?) "
            "ON CONFLICT(item_id) DO UPDATE SET position=excluded.position, "
            "duration=excluded.duration, updated=excluded.updated",
            (item_id, position, duration, updated),
        )
        # A bounded private history cannot grow forever as media is replaced.
        conn.execute(
            "DELETE FROM history WHERE item_id IN (SELECT item_id FROM history "
            "ORDER BY updated DESC,item_id LIMIT -1 OFFSET ?)",
            (MAX_HISTORY,),
        )
    return _row((item_id, position, duration, updated))


def get(root, item_id):
    item_id = _item_id(item_id)
    with closing(_database(root)) as conn:
        return _row(conn.execute(
            "SELECT item_id,position,duration,updated FROM history WHERE item_id=?",
            (item_id,),
        ).fetchone())


def recent(root, limit=50):
    """Most recent progress first, up to a bounded caller-selected count."""
    if type(limit) is not int or not 1 <= limit <= MAX_RECENT:
        raise ValueError("Invalid history limit")
    with closing(_database(root)) as conn:
        return [_row(row) for row in conn.execute(
            "SELECT item_id,position,duration,updated FROM history "
            "ORDER BY updated DESC,item_id LIMIT ?", (limit,),
        )]
