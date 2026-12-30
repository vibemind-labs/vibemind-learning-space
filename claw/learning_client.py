"""HTTP/MCP client the claw sidecar uses to reach the Learning service.

Only the Learning API (``/api/v1``) and the Learning MCP endpoint are reachable
from here; the client never talks to LearnHouse or Penecho directly. The
service key is sent as a bearer token and is scrubbed from every message the
client raises or logs.

`kopf` are headers of a round of the course agent (`runde/`), sent with every request that carries the
service key. Without them a request is an ordinary one of this service, not one of the round, so a
process that serves a round calls `nur_in_runde` before anything else.
"""

from __future__ import annotations

import hashlib
import json
import logging
import re
from collections.abc import Mapping
from typing import Any
from uuid import uuid4

import httpx


logger = logging.getLogger(__name__)

ACTOR_ID = "learning-claw"
SPACE_ID = "learning"
_TIMEOUT_SECONDS = 30.0
_MESSAGE_LIMIT = 500
PRUEFUNG_NICHT_MOEGLICH = "pruefung_nicht_moeglich"
API_PREFIX = "/api/v1"
RUNDE_HEADER = "X-Werkstatt-Runde"  # as in deployment/runden_waechter.py
RUNDEN_KOPF_MUSTER = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}:[0-9a-f]{64}")
_MEDIUM = re.compile(r"/lernsequenz-medien/[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class LearningUnavailable(Exception):
    """The Learning service could not be reached or answered with a 5xx (`status`)."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class LearningRejected(Exception):
    """The Learning service answered with a typed refusal."""

    def __init__(
        self, code: str, message: str, status: int, details: dict[str, Any] | None = None
    ) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code
        self.message = message
        self.status = status
        # Extra fields of the refusal body worth showing the model (e.g. ``neueste``).
        self.details = details or {}


class RundenKopfFehlt(LearningRejected):
    """Stopped here, before anything was sent."""

    def __init__(self) -> None:
        super().__init__("runde_ungueltig", "Die Angaben zur Runde fehlen", 0)


_nur_in_runde = False


def nur_in_runde() -> None:
    """From now on this process sends nothing to Learning without a complete header of a round. There
    is no way back."""
    global _nur_in_runde
    _nur_in_runde = True


def _wache(request: httpx.Request) -> None:
    """Runs before every request of every client, however it was made."""
    if _nur_in_runde and not RUNDEN_KOPF_MUSTER.fullmatch(request.headers.get(RUNDE_HEADER, "")):
        raise RundenKopfFehlt


def idempotency_key(tool: str, args: dict[str, Any]) -> str:
    """Stable key: identical tool and arguments always yield the same key."""
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    digest = hashlib.sha256((tool + canonical).encode("utf-8")).hexdigest()
    return "claw-" + digest[:40]


class LearningClient:
    def __init__(
        self,
        api_url: str,
        mcp_url: str,
        service_key: str,
        *,
        kopf: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        leise: bool = False,
    ) -> None:
        """`leise`: the caller logs an outage itself, for one that asks again every few seconds."""
        self._warnung = logging.DEBUG if leise else logging.WARNING
        self.api_url = api_url.rstrip("/")
        self.mcp_url = mcp_url
        self._key = service_key
        self._kopf = dict(kopf or {})
        # The secret of a round is the last part of its header.
        marken = [teil for wert in self._kopf.values() for teil in (wert, wert.rpartition(":")[2])]
        self._geheim = [wert for wert in (service_key, *marken) if wert]
        self._http = httpx.Client(
            transport=transport, timeout=_TIMEOUT_SECONDS, event_hooks={"request": [_wache]}
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> LearningClient:
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()

    def post(
        self,
        path: str,
        body: dict[str, Any],
        *,
        roles: str,
        idempotency_key_value: str | None = None,
        extra: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        key = idempotency_key_value or idempotency_key(path, body)
        return self._request(
            "POST", self.api_url + path, roles, json_body=body,
            extra={"Idempotency-Key": key, **(extra or {})}, timeout=timeout,
        )

    def get(
        self, path: str, *, roles: str, extra: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return self._request("GET", self.api_url + path, roles, extra=extra, timeout=timeout)

    def patch(
        self, path: str, body: dict[str, Any], *, roles: str, extra: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        return self._request(
            "PATCH", self.api_url + path, roles, json_body=body, extra=extra, timeout=timeout)

    def put_bytes(
        self, path: str, daten: bytes, *, roles: str, content_type: str = "application/octet-stream"
    ) -> dict[str, Any]:
        """Upload one file as the request body (media of a task)."""
        return self._request(
            "PUT", self.api_url + path, roles, content=daten, extra={"Content-Type": content_type})

    def get_bytes(self, pfad: str, *, hoechstens: int) -> bytes:
        """A stored picture, from the address the course page shows it from: outside the API, so neither
        the service key nor the header of a round goes along."""
        if not _MEDIUM.fullmatch(pfad):
            raise ValueError("Kein Pfad eines abgelegten Bildes")
        gelesen = bytearray()
        try:
            with self._http.stream("GET", self.api_url.removesuffix(API_PREFIX) + pfad) as response:
                if response.status_code >= 500:
                    raise LearningUnavailable("Learning ist nicht erreichbar", response.status_code)
                if response.status_code != 200:
                    raise LearningRejected(
                        f"http_{response.status_code}", "Das Bild ist nicht abrufbar", response.status_code
                    )
                for stueck in response.iter_bytes():
                    gelesen += stueck
                    if len(gelesen) > hoechstens:
                        raise LearningRejected("bild_zu_gross", "Das Bild ist zu groß", 413)
        except httpx.HTTPError as error:
            logger.log(self._warnung, "Learning request failed: %s", type(error).__name__)
            raise LearningUnavailable("Learning ist nicht erreichbar") from error
        return bytes(gelesen)

    def delete(
        self, path: str, *, roles: str, extra: dict[str, str] | None = None
    ) -> dict[str, Any]:
        return self._request("DELETE", self.api_url + path, roles, extra=extra)

    def mcp_call(
        self, tool: str, event: dict[str, Any], *, timeout: float | None = None
    ) -> dict[str, Any]:
        if _nur_in_runde:  # that service does not know rounds
            raise RundenKopfFehlt
        envelope = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": tool, "arguments": event},
        }
        message = self._request(
            "POST", self.mcp_url, None, json_body=envelope, timeout=timeout
        )
        result = message.get("result")
        if not isinstance(result, dict):
            raise LearningUnavailable("Learning MCP lieferte keine Antwort")
        try:
            payload = json.loads(result["content"][0]["text"])
        except (KeyError, IndexError, TypeError, ValueError) as error:
            raise LearningUnavailable("Learning MCP-Antwort nicht lesbar") from error
        if not isinstance(payload, dict):
            raise LearningUnavailable("Learning MCP-Antwort nicht lesbar")
        if result.get("isError"):
            code, text = _mcp_error(payload)
            raise LearningRejected(code, self._scrub(text), 200)
        return payload

    def _request(
        self,
        method: str,
        url: str,
        roles: str | None,
        *,
        json_body: dict[str, Any] | None = None,
        content: bytes | None = None,
        extra: dict[str, str] | None = None,
        timeout: float | None = None,
    ) -> dict[str, Any]:
        headers = {
            "Authorization": f"Bearer {self._key}",
            "X-VibeMind-Actor-ID": ACTOR_ID,
            "X-VibeMind-Space-ID": SPACE_ID,
            "X-VibeMind-Correlation-ID": str(uuid4()),
        }
        if roles is not None:
            headers["X-VibeMind-Roles"] = roles
        headers.update(extra or {})
        headers.update(self._kopf)
        try:
            response = self._http.request(
                method,
                url,
                json=json_body,
                content=content,
                headers=headers,
                timeout=timeout if timeout is not None else _TIMEOUT_SECONDS,
            )
        except httpx.HTTPError as error:
            logger.log(self._warnung, "Learning request failed: %s", type(error).__name__)
            raise LearningUnavailable("Learning ist nicht erreichbar") from error
        data = _json_object(response)
        # A 503 that Learning itself gives before it wrote anything is an answer, not an outage.
        if response.status_code >= 500 and not (
            response.status_code == 503 and data.get("code") == PRUEFUNG_NICHT_MOEGLICH
        ):
            logger.log(self._warnung, "Learning answered %s", response.status_code)
            raise LearningUnavailable("Learning ist nicht erreichbar", response.status_code)
        if response.status_code >= 400:
            code = data.get("code")
            message = data.get("message")
            raise LearningRejected(
                code if isinstance(code, str) else f"http_{response.status_code}",
                self._scrub(message if isinstance(message, str) else ""),
                response.status_code,
                _details(data),
            )
        return data

    def _scrub(self, text: str) -> str:
        for geheim in self._geheim:
            text = text.replace(geheim, "[redacted]")
        return text[:_MESSAGE_LIMIT]


def _details(data: dict[str, Any]) -> dict[str, Any]:
    arten = {"neueste": dict, "aktuelle": list}
    return {feld: data[feld] for feld, art in arten.items() if isinstance(data.get(feld), art)}


def _json_object(response: httpx.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _mcp_error(payload: dict[str, Any]) -> tuple[str, str]:
    error = payload.get("error")
    if isinstance(error, str):
        return error, error
    if isinstance(error, dict):
        code = error.get("code")
        message = error.get("message")
        return (
            code if isinstance(code, str) else "mcp_error",
            message if isinstance(message, str) else "",
        )
    return "mcp_error", ""
