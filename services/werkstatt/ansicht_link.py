"""Signed link to the embedded preview of exactly one task version.

learning-api hands it out with a task on the course page and serves ``/lernsequenz-ansicht/<token>``
for it. The token names the task and the version, nothing else, and grants nothing else; it is
signed with a key derived from the Learning service key.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import time
from typing import Any
from uuid import UUID

PATH = "/lernsequenz-ansicht/"
_STUNDE = 3600
_ANSICHT = b"werkstatt-ansicht:"


def _signatur(vorsatz: bytes, payload: str) -> str:
    key = os.environ.get("LEARNING_VIBEMIND_SERVICE_KEY", "")
    if len(key) < 32:
        raise RuntimeError("Learning service key is not configured")
    schluessel = hashlib.sha256(vorsatz + key.encode()).digest()
    return hmac.new(schluessel, payload.encode(), hashlib.sha256).hexdigest()[:48]


def signieren(vorsatz: bytes, body: dict[str, Any]) -> str:
    """`body` as signed text; `e` is when it expires. Each purpose has its own `vorsatz`, and with it
    its own key: a token of one is not valid for another."""
    roh = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
    payload = base64.urlsafe_b64encode(roh).decode().rstrip("=")
    return f"{payload}.{_signatur(vorsatz, payload)}"


def signiert_lesen(vorsatz: bytes, token: str, *, now: float | None = None) -> dict[str, Any]:
    """The body of a valid token; LookupError for a forged, broken or expired one."""
    payload, _, signature = token.partition(".")
    if not payload or not hmac.compare_digest(_signatur(vorsatz, payload).encode(), signature.encode()):
        raise LookupError("token is not valid")
    body = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
    if body["e"] < (now if now is not None else time.time()):
        raise LookupError("token has expired")
    return body


def ansicht_url(task_id: str, fassung: int, *, now: float | None = None) -> str:
    base = os.environ.get("LEARNING_PUBLIC_API_URL", "").rstrip("/")
    if not base:
        raise RuntimeError("Learning public API URL is not configured")
    # Expires at the full hour after next: within an hour the address stays the same, so a page
    # that asks again does not reload its frame.
    ablauf = (int(now if now is not None else time.time()) // _STUNDE + 2) * _STUNDE
    return f"{base}{PATH}{signieren(_ANSICHT, {'t': str(UUID(task_id)), 'f': fassung, 'e': ablauf})}"


def ansicht_lesen(token: str, *, now: float | None = None) -> tuple[str, int]:
    """Task id and version number of a valid token; LookupError for a forged, broken or expired one."""
    body = signiert_lesen(_ANSICHT, token, now=now)
    return body["t"], body["f"]
