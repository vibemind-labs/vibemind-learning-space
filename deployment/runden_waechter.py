"""What a round of the course agent may do in this application.

A request with the header `X-Werkstatt-Runde` speaks for one running round. It reaches only the
routes listed here, only the course of that round and only while the round runs, and it writes as
the person of the round. Everything else is refused, also every route added later.

`runden_pruefung` is a dependency of the whole application. Mounted applications, static files and
plain Starlette routes do not run it, so the runtime has none besides FastAPI's own description.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from fastapi import Request, status
from sqlalchemy.orm import Session, sessionmaker

from spaces.learning.deployment.vibemind_auth import ApiError
from spaces.learning.services.werkstatt.gespraech import GespraechStore, RundeBeendet, RundenBezug
from spaces.learning.services.werkstatt.models import WerkstattAufgabe

RUNDE_HEADER = "X-Werkstatt-Runde"  # "<runde_id>:<marke>"
AUTHOR_HEADER = "X-Werkstatt-Author"
_KOPF = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}):([0-9a-f]{64})")
_AUTHOR = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,127}")
_BILDNAME = re.compile(r"bild-[0-9a-f]{16}\.(?:png|jpg)")

_WERKSTATT = "spaces.learning.deployment.werkstatt_routes"
_GESPRAECH = "spaces.learning.deployment.gespraech_routes"
# Also goes through once the round has ended: the same report a second time changes nothing.
_ENDE = (_GESPRAECH, "ende")
# These also go through once the round was stopped: the worker has to learn it and to end the round.
_AUCH_GESTOPPT = frozenset({(_GESPRAECH, "stand"), _ENDE})
# (module, function) of the route.
_ERLAUBT = _AUCH_GESTOPPT | {
    (_WERKSTATT, "kurs_lesen"), (_WERKSTATT, "kurs_aendern"), (_WERKSTATT, "aufgabe_anlegen"),
    (_WERKSTATT, "ausformulieren"), (_WERKSTATT, "aufgabe_aendern"),
    (_WERKSTATT, "aufgabe_loeschen"), (_WERKSTATT, "fassungen"), (_WERKSTATT, "vorschau"),
    (_WERKSTATT, "zurueckholen"), (_WERKSTATT, "freigabe_vorschau"),
    (_GESPRAECH, "auswahl"),
    ("spaces.learning.deployment.lernsequenz_routes", "upload_media"),
}


@dataclass(frozen=True)
class Schreiber:
    author_ref: str
    runde: RundenBezug | None


def nicht_erlaubt() -> ApiError:
    return ApiError(
        status.HTTP_403_FORBIDDEN, "in_runde_nicht_erlaubt", "In einer Runde nicht erlaubt"
    )


def aufgabe_im_kurs(sessions: sessionmaker[Session], task_id: str, course_id: str) -> None:
    """A task of another course is as unknown as one that does not exist."""
    with sessions() as session:
        aufgabe = session.get(WerkstattAufgabe, task_id)
        if aufgabe is None or aufgabe.course_id != course_id:
            raise ApiError(status.HTTP_404_NOT_FOUND, "aufgabe_unbekannt", "Aufgabe nicht gefunden")


def in_runde(request: Request) -> bool:
    """Whether the request carries the header at all, readable or not."""
    return RUNDE_HEADER in request.headers


def _bezug(request: Request) -> RundenBezug:
    """The round the header names; a broken or repeated header names none."""
    koepfe = request.headers.getlist(RUNDE_HEADER)
    gelesen = _KOPF.fullmatch(koepfe[0]) if len(koepfe) == 1 else None
    if gelesen is None:
        raise RundeBeendet
    return RundenBezug(gelesen[1], gelesen[2])


def runden_pruefung(request: Request) -> None:
    if not in_runde(request):
        return
    endpoint = request.scope.get("endpoint")
    weg = (getattr(endpoint, "__module__", None), getattr(endpoint, "__qualname__", None))
    pfad = request.path_params
    # Every value of the path has to be one that is checked below, and there has to be one.
    if weg not in _ERLAUBT or not pfad or not pfad.keys() <= {"course_id", "task_id", "runde_id", "name"}:
        raise nicht_erlaubt()
    if "name" in pfad and not _BILDNAME.fullmatch(pfad["name"]):
        raise nicht_erlaubt()
    bezug = _bezug(request)
    if "runde_id" in pfad and pfad["runde_id"] != bezug.runde_id:
        raise nicht_erlaubt()

    from spaces.learning.deployment.werkstatt_routes import _runtime  # it imports this module

    sessions = _runtime().session_factory
    stand = GespraechStore(sessions).laufende_runde(
        bezug, auch_gestoppt=weg in _AUCH_GESTOPPT, auch_beendet=weg == _ENDE
    )
    if "course_id" in pfad and pfad["course_id"] != stand.course_id:
        raise ApiError(status.HTTP_404_NOT_FOUND, "kurs_unbekannt", "Kurs nicht gefunden")
    if "task_id" in pfad:
        aufgabe_im_kurs(sessions, pfad["task_id"], stand.course_id)
    request.state.schreiber = Schreiber(stand.person_ref, bezug)


def schreiber(request: Request) -> Schreiber:
    """Who writes: the person of the round, else the name in `X-Werkstatt-Author`."""
    if in_runde(request):
        geprueft = getattr(request.state, "schreiber", None)
        if geprueft is None:  # an application without `runden_pruefung`
            raise nicht_erlaubt()
        return geprueft
    author = request.headers.get(AUTHOR_HEADER, "")
    if not _AUTHOR.fullmatch(author):
        raise ApiError(status.HTTP_400_BAD_REQUEST, "autor_fehlt", f"{AUTHOR_HEADER} is required")
    return Schreiber(author, None)
