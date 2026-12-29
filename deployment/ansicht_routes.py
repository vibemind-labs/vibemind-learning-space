"""Embedded preview of a Werkstatt task: ``/lernsequenz-ansicht/<token>`` in learning-api.

The course page frames it (sandboxed, so with an opaque origin). The page shows one version the way
learners would see it, without solutions, and saves nothing. The signed link is the only
permission; the scripts, styles and fonts next to it are public and come from a fixed list. The
paths start with ``/lernsequenz`` because the public entry only lets those through.
"""

from __future__ import annotations

import html
import json
import logging
import os
from typing import Annotated, Any

from fastapi import APIRouter, Header
from fastapi.responses import FileResponse, HTMLResponse, PlainTextResponse, Response
from pydantic import ValidationError

from spaces.learning.deployment.werkstatt_routes import _runtime
from spaces.learning.huelle.seite_app import DATEIEN as SEITEN_DATEIEN
from spaces.learning.huelle.seite_app import SEITE
from spaces.learning.services.werkstatt.ansicht_link import PATH, ansicht_lesen
from spaces.learning.services.werkstatt.lernansicht import AnsichtBildFehlt, lernansicht
from spaces.learning.services.werkstatt.models import WerkstattAufgabe

DATEIEN_PATH = "/lernsequenz-ansicht-dateien/"
_ANSICHT = SEITE.parent / "ansicht"
# Name -> (file, content type). Only these are served; KaTeX and the shared modules belong to the
# learner's page.
_DATEIEN = {
    "ansicht.js": (_ANSICHT / "ansicht.js", "text/javascript; charset=utf-8"),
    "ansicht.css": (_ANSICHT / "ansicht.css", "text/css; charset=utf-8"),
    **{
        name: (SEITE / datei, art) for name, (datei, art) in SEITEN_DATEIEN.items()
        if name in ("karte.js", "aufgabe.js") or name.startswith("katex/")
    },
}

ABGELAUFEN = "Diese Vorschau ist abgelaufen. Bitte laden Sie die Seite neu."
OHNE_BILD = "Ein Bild dieser Aufgabe ließ sich nicht zeichnen."
NICHT_LESBAR = "Der Inhalt dieser Aufgabe ist nicht lesbar."

logger = logging.getLogger(__name__)
router = APIRouter()
# Draws the task if the page has one, and reports the height of the page to the framing window.
_SKRIPT = f'<script type="module" src="{DATEIEN_PATH}ansicht.js"></script>'


def _headers() -> dict[str, str]:
    ancestors = os.environ.get("LEARNING_EMBED_ANCESTORS", "http://127.0.0.1:13000 http://localhost:13000").strip()
    return {
        "Cache-Control": "no-store",
        "Referrer-Policy": "no-referrer",  # the address is the permission
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": (
            "default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; font-src 'self'; "
            f"img-src 'self'; form-action 'none'; base-uri 'none'; frame-ancestors 'self' {ancestors}"
        ),
    }


def _seite(status: int, inhalt: str, *, kopf: str = "") -> HTMLResponse:
    return HTMLResponse(
        '<!doctype html><html lang="de"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1"><title>Vorschau der Aufgabe</title>'
        f'<link rel="stylesheet" href="{DATEIEN_PATH}ansicht.css">{kopf}</head>'
        f"<body>{inhalt}</body></html>",
        status_code=status, headers=_headers(),
    )


def _satz(status: int, text: str) -> HTMLResponse:
    return _seite(status, f'<main class="karte"><p>{html.escape(text)}</p></main>', kopf=_SKRIPT)


def _fassung(token: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
    """The version of the link and its course; None if the link or the version is not valid (any more)."""
    try:
        task_id, nummer = ansicht_lesen(token)
    except LookupError:
        return None
    except RuntimeError:  # the readers can do nothing about it; the link is a permission and stays out
        logger.error("werkstatt_ansicht_dienstschluessel_fehlt")
        return None
    runtime = _runtime()
    with runtime.session_factory() as session:
        aufgabe = session.get(WerkstattAufgabe, task_id)
        if aufgabe is None or aufgabe.deleted:
            return None
        course_id = aufgabe.course_id
    fassung = next((f for f in runtime.store.fassungen(task_id) if f["number"] == nummer), None)
    return None if fassung is None else (fassung, runtime.store.kurs(course_id))


@router.get(PATH + "{token}", response_class=HTMLResponse)
def ansicht(token: str) -> HTMLResponse:
    gefunden = _fassung(token)
    if gefunden is None:
        return _satz(404, ABGELAUFEN)
    fassung, kurs = gefunden
    try:
        aufgabe = lernansicht(fassung, fach=kurs["fach"], code_regeln=kurs["code_regeln"])
    except AnsichtBildFehlt:
        return _satz(200, OHNE_BILD)
    except ValidationError:
        return _satz(200, NICHT_LESBAR)
    # No "<" at all in the block: the task's text can neither end it nor open a comment.
    daten = json.dumps(aufgabe, ensure_ascii=False).replace("<", "\\u003c")
    return _seite(
        200, f'<main id="karte" class="karte"></main><script type="application/json" id="aufgabe">{daten}</script>',
        kopf=f'<link rel="stylesheet" href="{DATEIEN_PATH}katex/katex.min.css">'
        f'<script defer src="{DATEIEN_PATH}katex/katex.min.js"></script>{_SKRIPT}',
    )


def _schon_da(marke: str, if_none_match: str | None) -> bool:
    """Whether the browser's copy is current; a proxy may have turned the etag into a weak one."""
    bekannt = [t.strip().removeprefix("W/") for t in (if_none_match or "").split(",")]
    return marke in bekannt or "*" in bekannt


@router.get(DATEIEN_PATH + "{name:path}")
def datei(name: str, if_none_match: Annotated[str | None, Header()] = None) -> Response:
    gefunden = _DATEIEN.get(name)
    if gefunden is None:
        return PlainTextResponse("Nicht gefunden", status_code=404, headers={"X-Content-Type-Options": "nosniff"})
    pfad, art = gefunden
    # The sandboxed frame has an opaque origin: modules and fonts only load with this permission.
    koepfe = {
        "Access-Control-Allow-Origin": "*", "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
    }
    antwort = FileResponse(pfad, media_type=art, headers=koepfe, stat_result=pfad.stat())
    marke = antwort.headers["etag"]
    if _schon_da(marke, if_none_match):
        return Response(status_code=304, headers={**koepfe, "ETag": marke})
    return antwort
