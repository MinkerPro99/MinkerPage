"""Same-origin, best-effort avatar sync for Big Vault's BenjSolow card."""
import re
from threading import Lock
from time import monotonic

import requests
from flask import Blueprint, Response
from swiss_vault_season_high import blueprint as season_high_blueprint
from private_movies import create_movies_blueprint
from private_business import create_business_blueprint

blueprint = Blueprint("big_vault_avatar", __name__)
blueprint.register_blueprint(season_high_blueprint)
# Mount the private media API alongside existing same-origin APIs.
blueprint.register_blueprint(create_movies_blueprint())
blueprint.register_blueprint(create_business_blueprint())
_PROFILE = "https://steamcommunity.com/profiles/76561199823369451/?xml=1"
_ID = b"<steamID64>76561199823369451</steamID64>"
_AVATAR = re.compile(
    rb"<avatarMedium><!\[CDATA\[(https://avatars\.fastly\.steamstatic\.com/"
    rb"[a-f0-9]{40}_medium\.jpg)\]\]></avatarMedium>"
)
_lock = Lock()
_avatar = None
_retry_at = 0.0


def _get(url, content_type, limit):
    deadline = monotonic() + 8
    with requests.get(url, timeout=(4, 4), allow_redirects=False, stream=True) as response:
        if response.status_code != 200:
            raise ValueError("Unexpected Steam response")
        if response.headers.get("Content-Type", "").split(";")[0].lower() != content_type:
            raise ValueError("Unexpected Steam content type")
        body = bytearray()
        for chunk in response.iter_content(4096):
            body.extend(chunk)
            if len(body) > limit or monotonic() > deadline:
                raise ValueError("Steam response exceeded limits")
    return bytes(body)


def _refresh_avatar():
    profile = _get(_PROFILE, "text/xml", 128 * 1024)
    avatar = _AVATAR.search(profile)
    if _ID not in profile or avatar is None:
        raise ValueError("Missing verified Steam avatar")
    jpeg = _get(avatar[1].decode("ascii"), "image/jpeg", 128 * 1024)
    if not (jpeg.startswith(b"\xff\xd8\xff") and jpeg.endswith(b"\xff\xd9")):
        raise ValueError("Invalid Steam avatar")
    return jpeg


@blueprint.get("/api/big-vault/benjsolow-avatar")
def benjsolow_avatar():
    global _avatar, _retry_at
    if monotonic() >= _retry_at and _lock.acquire(blocking=False):
        try:
            if monotonic() >= _retry_at:
                try:
                    _avatar = _refresh_avatar()
                except (requests.RequestException, ValueError):
                    _retry_at = monotonic() + 60
                else:
                    _retry_at = monotonic() + 900
        finally:
            _lock.release()
    if _avatar is None:
        return Response(status=503, headers={"Cache-Control": "no-store"})
    return Response(
        _avatar,
        mimetype="image/jpeg",
        headers={"Cache-Control": "public, max-age=300", "X-Content-Type-Options": "nosniff"},
    )
