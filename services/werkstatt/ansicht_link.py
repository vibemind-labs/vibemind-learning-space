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
from uuid import UUID

PATH = "/lernsequenz-ansicht/"
_STUNDE = 3600


def _signatur(payload: str) -> str:
    key = os.environ.get("LEARNING_VIBEMIND_SERVICE_KEY", "")
    if len(key) < 32:
        raise RuntimeError("Learning service key is not configured")
    schluessel = hashlib.sha256(b"werkstatt-ansicht:" + key.encode()).digest()
    return hmac.new(schluessel, payload.encode(), hashlib.sha256).hexdigest()[:48]


def ansicht_url(task_id: str, fassung: int, *, now: float | None = None) -> str:
    base = os.environ.get("LEARNING_PUBLIC_API_URL", "").rstrip("/")
    if not base:
        raise RuntimeError("Learning public API URL is not configured")
    # Expires at the full hour after next: within an hour the address stays the same, so a page
    # that asks again does not reload its frame.
    ablauf = (int(now if now is not None else time.time()) // _STUNDE + 2) * _STUNDE
    body = {"t": str(UUID(task_id)), "f": fassung, "e": ablauf}
    roh = json.dumps(body, separators=(",", ":"), sort_keys=True).encode()
    payload = base64.urlsafe_b64encode(roh).decode().rstrip("=")
    return f"{base}{PATH}{payload}.{_signatur(payload)}"


def ansicht_lesen(token: str, *, now: float | None = None) -> tuple[str, int]:
    """Task id and version number of a valid token; LookupError for a forged, broken or expired one."""
    payload, _, signature = token.partition(".")
    if not payload or not hmac.compare_digest(_signatur(payload).encode(), signature.encode()):
        raise LookupError("preview link is not valid")
    try:
        body = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        task_id, fassung, ablauf = str(UUID(body["t"])), int(body["f"]), int(body["e"])
    except (KeyError, TypeError, ValueError) as error:
        raise LookupError("preview link is not valid") from error
    if ablauf < (now if now is not None else time.time()):
        raise LookupError("preview link has expired")
    return task_id, fassung
