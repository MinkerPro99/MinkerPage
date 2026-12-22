"""Private owner-only business ledger. No external connectors or credentials."""
from __future__ import annotations

import datetime
import json
import os
import re
import sqlite3
import stat
import uuid
from contextlib import closing
from pathlib import Path
from urllib.parse import urlsplit

from flask import Blueprint, abort, current_app, jsonify, request
from werkzeug.exceptions import HTTPException

OWNER = "minkerpro99"
STAGES = ("Lead", "Contacted", "Proposal", "Won", "Lost")
CHANNEL_STATES = ("Live", "Pending", "Waiting", "Paused")
MAX_MONEY = 100_000_000  # cents, CHF 1 million per editable field
MAX_ROWS = 500


def _text(value, limit, required=False):
    if not isinstance(value, str):
        raise ValueError("Expected text")
    value = value.strip()
    if len(value) > limit or (required and not value):
        raise ValueError("Invalid text length")
    if any(ord(c) < 32 and c not in "\n\t" for c in value):
        raise ValueError("Invalid control character")
    return value


def _date(value, required=True):
    if not required and value == "":
        return ""
    if not isinstance(value, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        raise ValueError("Invalid date")
    datetime.date.fromisoformat(value)
    return value


def _url(value):
    value = _text(value, 500)
    if value:
        u = urlsplit(value)
        if u.scheme != "https" or not u.hostname or u.username is not None or u.password is not None or any(c.isspace() for c in value):
            raise ValueError("Invalid link")
    return value


def _cents(value):
    if type(value) is not int or not 0 <= value <= MAX_MONEY:
        raise ValueError("Invalid CHF amount")
    return value


def _rows(value):
    if not isinstance(value, list) or len(value) > MAX_ROWS:
        raise ValueError("Too many records")
    return value


def _uuid(value):
    if not isinstance(value, str) or not re.fullmatch(r"[a-f0-9]{32}", value):
        raise ValueError("Invalid record identity")
    return value


def _exact(row, keys):
    if not isinstance(row, dict) or set(row) != set(keys):
        raise ValueError("Invalid record fields")


def normalize(data):
    """Validate, normalize and return only explicitly supported fields."""
    _exact(data, ("goalCents", "deadline", "spendCents", "offers", "channels", "leads"))
    goal = _cents(data["goalCents"])
    if goal < 1:
        raise ValueError("Goal must be positive")
    out = {"goalCents": goal, "deadline": _date(data["deadline"]),
           "spendCents": _cents(data["spendCents"]), "offers": [], "channels": [], "leads": []}
    ids = set()
    for row in _rows(data["offers"]):
        _exact(row, ("id", "name", "priceCents", "description"))
        ident = _uuid(row["id"])
        if ident in ids:
            raise ValueError("Duplicate record")
        ids.add(ident)
        out["offers"].append({"id": ident, "name": _text(row["name"], 100, True),
                             "priceCents": _cents(row["priceCents"]), "description": _text(row["description"], 500)})
    for row in _rows(data["channels"]):
        _exact(row, ("id", "name", "status", "note", "url"))
        ident = _uuid(row["id"])
        if ident in ids or row["status"] not in CHANNEL_STATES:
            raise ValueError("Invalid channel")
        ids.add(ident)
        out["channels"].append({"id": ident, "name": _text(row["name"], 100, True),
                               "status": row["status"], "note": _text(row["note"], 500), "url": _url(row["url"])})
    for row in _rows(data["leads"]):
        _exact(row, ("id", "name", "offer", "stage", "quotedCents", "paidCents", "nextDate", "notes"))
        ident = _uuid(row["id"])
        if ident in ids or row["stage"] not in STAGES:
            raise ValueError("Invalid lead")
        ids.add(ident)
        out["leads"].append({
            "id": ident, "name": _text(row["name"], 120, True),
            "offer": _text(row["offer"], 120), "stage": row["stage"],
            "quotedCents": _cents(row["quotedCents"]), "paidCents": _cents(row["paidCents"]),
            "nextDate": _date(row["nextDate"], False), "notes": _text(row["notes"], 1500),
        })
    return out


def _id():
    return uuid.uuid4().hex


def initial_state():
    # Seed only non-sensitive offer/channel facts. Private identities and lead details
    # belong to the owner's ledger (never in a public HTML asset or source file).
    offers = [
        ("OnePage Werk · Website", 39900, "Fixed-price one-page website"),
        ("MenuWerk · QR menu", 14900, "Mobile-friendly digital menu with QR code"),
        ("Digital Bürotools · Clean-up", 14900, "Organize existing forms or spreadsheets"),
        ("Digital Bürotools · Small tool", 24900, "Calculator, tracker or order form"),
        ("Digital Bürotools · Small app", 39900, "Scoped business application"),
    ]
    channels = [
        ("Anibis", "Paused", "Inactive; CHF14.90 requested, not paid", ""),
        ("11freelancer", "Live", "OnePage Werk profile", "https://www.11freelancer.ch/profil/onepage-werk"),
        ("Digital Bürotools", "Live", "Published on 11freelancer profile", "https://www.11freelancer.ch/profil/onepage-werk"),
    ]
    return {"goalCents": 100000, "deadline": "2027-02-01", "spendCents": 0,
            "offers": [{"id": _id(), "name": n, "priceCents": p, "description": d} for n, p, d in offers],
            "channels": [{"id": _id(), "name": n, "status": s, "note": d, "url": u} for n, s, d, u in channels],
            "leads": [{"id": _id(), "name": "Business association outreach", "offer": "", "stage": "Contacted",
                       "quotedCents": 0, "paidCents": 0, "nextDate": "", "notes": "Contacted 22 Dec 2026; awaiting reply."}]}


def _root():
    path = Path(os.environ.get("MINKER_BUSINESS_DIR", str(Path.home() / ".local/share/minker-business"))).expanduser()
    if path.is_symlink():
        raise RuntimeError("Private ledger unavailable")
    path = path.resolve()
    web = Path(__file__).resolve().parent
    if path == web or web in path.parents or "httpdocs" in path.parts:
        raise RuntimeError("Private ledger unavailable")
    path.mkdir(parents=True, mode=0o700, exist_ok=True)
    info = path.stat()
    if not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
        raise RuntimeError("Private ledger unavailable")
    return path


def _database(path):
    db = path / "business.sqlite3"
    fd = os.open(db, os.O_CREAT | os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid() or info.st_mode & 0o077:
            raise RuntimeError("Private ledger unavailable")
    finally:
        os.close(fd)
    con = sqlite3.connect(db, timeout=4)
    try:
        con.execute("CREATE TABLE IF NOT EXISTS state (id INTEGER PRIMARY KEY CHECK(id=1), revision INTEGER NOT NULL, payload TEXT NOT NULL)")
        con.execute("INSERT OR IGNORE INTO state VALUES (1,0,?)", (json.dumps(initial_state()),))
        con.commit()
    except Exception:
        con.close()
        raise
    return con


def _read(con):
    rev, payload = con.execute("SELECT revision,payload FROM state WHERE id=1").fetchone()
    return {"revision": rev, "state": json.loads(payload)}


def create_business_blueprint():
    bp = Blueprint("private_business", __name__, url_prefix="/api/business")

    def owner():
        auth = request.headers.get("Authorization", "")
        if not auth.startswith("Bearer ") or not auth[7:].strip() or len(auth) > 263:
            abort(401)
        app = current_app._get_current_object()
        identity = app.view_functions.get("who_am_i")
        if identity is None:
            abort(503, description="Sign-in service unavailable")
        # Reuse existing identity route (including its real expiry check); no DB
        # credentials, session or custom login logic introduced.
        with app.test_request_context("/api/auth/me", headers={"Authorization": auth}):
            response = app.make_response(identity())
            if response.status_code in (401, 404):
                abort(401)
            if response.status_code != 200:
                abort(503, description="Sign-in service unavailable")
            row = (response.get_json() or {}).get("user")
        if not isinstance(row, dict) or str(row.get("username", "")).casefold() != OWNER:
            abort(403)

    @bp.errorhandler(HTTPException)
    def errors(exc):
        return jsonify(error={401: "Sign in to continue.", 403: "Private dashboard."}.get(exc.code, exc.description)), exc.code

    @bp.after_request
    def private(response):
        response.headers["Cache-Control"] = "private, no-store, max-age=0"
        response.headers["Pragma"] = "no-cache"
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        return response

    @bp.route("/state", methods=["GET", "PUT"])
    def state():
        owner()
        try:
            if request.method == "GET":
                with closing(_database(_root())) as con:
                    return jsonify(_read(con))
            if not request.is_json:
                abort(415, description="JSON required")
            if request.content_length is None or request.content_length > 512_000:
                abort(413, description="Ledger update too large")
            body = request.get_json(silent=True)
            if not isinstance(body, dict) or set(body) != {"revision", "state"} or type(body["revision"]) is not int or not 0 <= body["revision"] <= 2**53 - 1:
                abort(400, description="Invalid ledger update")
            try:
                data = normalize(body["state"])
            except (TypeError, ValueError):
                abort(400, description="Invalid record, text, date or amount")
            with closing(_database(_root())) as con, con:
                c = con.execute("UPDATE state SET revision=revision+1,payload=? WHERE id=1 AND revision=?",
                                (json.dumps(data, separators=(",", ":")), body["revision"]))
                if c.rowcount != 1:
                    abort(409, description="Ledger changed in another tab. Refresh before saving.")
                return jsonify(_read(con))
        except (OSError, sqlite3.Error, RuntimeError):
            abort(503, description="Private ledger unavailable")

    return bp
