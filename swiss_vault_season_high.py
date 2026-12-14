"""Swiss Vault's observed ranked peaks. No account or third-party tracker credentials."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import re
import sqlite3
from time import time

import requests
from flask import Blueprint, current_app, jsonify, request

blueprint = Blueprint("swiss_vault_season_high", __name__)
API = "https://api.the-finals-leaderboard.com/v1/leaderboard"
SAMPLE_PERIOD = 300
SEED = json.loads(Path(__file__).with_name("swiss_vault_season_high_seed.json").read_text(encoding="utf8"))
IDS = {
    "MinkerPro99": "MinkerPro99#6620",
    "BenjSolow": "BenjSolow#3952",
    "RageQuittBanana": "RageQuittBanana#4541",
    "Nussknacker07": "Nussknacker07#5099",
}


def roster(season):
    return (*tuple(IDS)[:2], *(("RageQuittBanana",) if season <= 9 else ("Nussknacker07",) if season >= 11 else ()))


def read_snapshot(season, name):
    identifier = IDS[name]
    try:
        response = requests.get(f"{API}/{season}/crossplay", params={"name": identifier}, timeout=(2, 4))
        response.raise_for_status()
        for row in response.json()["data"]:
            if row["name"].casefold() != identifier.casefold():
                continue
            rank, score, league = row["rank"], row["rankScore"], row["league"]
            if (type(rank) is int and 1 <= rank <= 10000 and type(score) is int and score >= 0
                    and isinstance(league, str) and re.fullmatch(r"(Bronze|Silver|Gold|Platinum|Diamond|Ruby)( [1-4])?", league)):
                return {"rank": rank, "bestRank": rank, "rankScore": score, "league": league, "coverage": "observed"}
    except (requests.RequestException, KeyError, ValueError, TypeError, AttributeError):
        pass
    return None


def merge(old, new):
    if not old:
        return new
    if not new:
        return old
    old_key = (old["rankScore"], -old["rank"])
    new_key = (new["rankScore"], -new["rank"])
    return {**(new if new_key > old_key else old),
            "bestRank": min(old["bestRank"], new["bestRank"]),
            "coverage": "observed"}


def open_db():
    path = Path(os.environ.get(
        "SWISS_VAULT_RANK_DB", str(Path.home() / ".local/share/swiss-vault/season-high.sqlite3")
    )).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(path, timeout=2)
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS attempts (season TEXT PRIMARY KEY, sampled INTEGER NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS peaks (season TEXT, player TEXT, payload TEXT NOT NULL, PRIMARY KEY(season, player))")
    return db


def saved_ranks(db, season):
    return {name: json.loads(payload) for name, payload in db.execute(
        "SELECT player, payload FROM peaks WHERE season = ?", (season,))}


def collect(db, season, names, now):
    players = saved_ranks(db, season)
    # Claim the refresh before network I/O so concurrent web/app visits do not fan out.
    with db:
        claim = db.execute("""INSERT INTO attempts(season, sampled) VALUES (?, ?)
            ON CONFLICT(season) DO UPDATE SET sampled=excluded.sampled
            WHERE attempts.sampled <= excluded.sampled - ?""", (season, now, SAMPLE_PERIOD)).rowcount
    if not claim:
        return players
    with ThreadPoolExecutor(max_workers=len(names)) as pool:
        observed = list(pool.map(lambda name: read_snapshot(season, name), names))
    with db:
        for name, snapshot in zip(names, observed):
            if snapshot:
                result = merge(players.get(name), snapshot)
                db.execute("""INSERT INTO peaks(season, player, payload) VALUES (?, ?, ?)
                    ON CONFLICT(season, player) DO UPDATE SET payload=excluded.payload""",
                           (season, name, json.dumps(result)))
                players[name] = result
    return players


@blueprint.get("/api/swiss-vault/season-high")
def season_high():
    season = request.args.get("season", "")
    if not re.fullmatch(r"s[1-9][0-9]?", season) or int(season[1:]) < 6:
        return jsonify(error="Invalid season"), 400
    values = dict(SEED.get(season, {}))
    now = int(time())
    configured_live = os.environ.get("SWISS_VAULT_LIVE_SEASON", "s12")
    db = None
    try:
        db = open_db()
        if season == configured_live and request.method == "GET":
            stored = collect(db, season, roster(int(season[1:])), now)
        else:
            stored = saved_ranks(db, season)
        for name, row in stored.items():
            values[name] = merge(values.get(name), row)
    except (OSError, sqlite3.Error, ValueError):
        # Verified seed records remain available if this deployment cannot write state.
        current_app.logger.warning("Swiss Vault season-high storage unavailable", exc_info=True)
    finally:
        if db is not None:
            db.close()
    response = jsonify(season=season, players=values)
    response.headers["Cache-Control"] = "public, max-age=60"
    return response
