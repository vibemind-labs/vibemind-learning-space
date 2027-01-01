"""Werkstatt HTTP API: courses, tasks and numbered versions (Fassungen).

Every route needs the author role. Writes also need `X-Werkstatt-Author`, the name that ends
up as `author_ref` on a version; in a round of the course agent it is the person of the round
(`runden_waechter`). No answer names a person: it says "mensch" instead. No route waits for a
model: `grobentwurf` and `ausformulieren` only create a job that the Werkstatt worker picks up;
the caller polls `/auftraege/{id}`.

Release (Freigabe): an author prepares it (`POST /kurse/{id}/freigabe`, compared with the last
release, at the LearnHouse revision read right then); only the publisher role releases it
(`POST /freigaben/{id}/freigeben`). The claw calls that only after the owner's click on its
approval page. The course page has its own routes (`freigabe_routes`) on the same functions.
`GET /kurse/{id}/freigabe-vorschau` only shows what would change. No model is involved.
"""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from dataclasses import dataclass
from functools import lru_cache
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, Query, Request, status
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator
from sqlalchemy.orm import Session, sessionmaker

from spaces.learning.deployment.runden_waechter import (
    Schreiber,
    in_runde,
    nicht_erlaubt,
    schreiber,
)
from spaces.learning.deployment.vibemind_auth import (
    ROLE_AUTHOR,
    ROLE_PUBLISHER,
    ApiError,
    VibeMindRequestContext,
    vibemind_context,
)
from spaces.learning.services.course_factory.application import (
    SourceNotReady,
    current_provenance,
)
from spaces.learning.services.course_factory.artifact_store import CourseFactoryArtifactStore
from spaces.learning.services.course_factory.catalog import SourceCatalog, SourceCatalogLoader
from spaces.learning.services.course_factory.learnhouse_gateway import (
    LearnHouseGatewayError,
    build_learnhouse_http_gateway,
)
from spaces.learning.services.course_factory.publisher import LearnHouseCourseReadback
from spaces.learning.services.course_factory.repository import SourceProvenance
from spaces.learning.services.werkstatt.befunde import aktuelle_befunde, quellen_lesen
from spaces.learning.services.werkstatt.freigabe import (
    Berechnung,
    freigabe_ausfuehren,
    freigabe_berechnen,
    freigabe_nachtragen,
    freigabe_vorbereiten,
    katalog_nachholen,
    vergleich_sicht,
)
from spaces.learning.services.werkstatt.freigabe_ansicht import freigabe_ansicht, uebungen_bereit
from spaces.learning.services.evaluation.code_tests import Erlaubnis, Regel
from spaces.learning.services.werkstatt.gespraech import GespraechStore
from spaces.learning.services.werkstatt.inhalt import (
    AufgabeInhalt,
    Fach,
    fach_aus,
    fassungs_art,
    inhalt_lesen,
)
from spaces.learning.services.werkstatt.katalog import WerkstattKatalog
from spaces.learning.services.werkstatt.models import WerkstattAufgabe
from spaces.learning.services.werkstatt.pruefung import (
    Befund,
    aufgabe_pruefen,
    mit_grund,
    pruefer_befunde_behalten,
    quellen_aufloesen,
)
from spaces.learning.services.werkstatt.store import (
    EGAL,
    ReihenfolgeKonflikt,
    WerkstattKonflikt,
    WerkstattStore,
)
from spaces.learning.services.werkstatt.uebernahme import (
    EntwurfNichtLesbar,
    NichtVeroeffentlicht,
    SchonUebernommen,
    _entwurf_laden,
    herkunft_nachtragen,
    kurs_uebernehmen,
)
from spaces.learning.services.werkstatt.vorschau import vorschau as vorschau_bauen

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/werkstatt")
Context = Annotated[VibeMindRequestContext, Depends(vibemind_context)]

Schreibend = Annotated[Schreiber, Depends(schreiber)]
_UNPROCESSABLE = 422  # the Starlette constant was renamed between releases

_PERSONENFELDER = frozenset({"author_ref", "owner_ref", "angefordert_von", "approval_ref"})
_MASCHINEN = frozenset({"claw", "werkstatt-modell"})

Kind = Literal["quiz", "open", "case", "cloze", "ordering", "matching", "number", "sketch", "code"]


@dataclass(frozen=True)
class _Runtime:
    store: WerkstattStore
    session_factory: sessionmaker[Session]


@lru_cache(maxsize=1)
def _runtime() -> _Runtime:
    from spaces.learning.services.db.session import build_session_factory, create_learning_engine

    url = os.environ.get("LEARNING_DATABASE_URL", "").strip()
    if not url:
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "dependency_unavailable",
            "Learning database is not configured",
        )
    factory = build_session_factory(create_learning_engine(url))
    return _Runtime(WerkstattStore(factory), factory)


def _artifact_store(factory: sessionmaker[Session]) -> CourseFactoryArtifactStore:
    root = os.environ.get("LEARNING_ARTIFACT_ROOT", "").strip()
    if not root:
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "dependency_unavailable",
            "Learning artifact root is not configured",
        )
    return CourseFactoryArtifactStore(factory, artifact_root=Path(root))


def _maschine_oder_mensch(wert: Any) -> str | None:
    if wert is None:  # nobody yet, as for a release that was never begun
        return None
    return wert if isinstance(wert, str) and wert in _MASCHINEN else "mensch"


def _ohne_personen(wert: Any) -> Any:
    """For an answer: at any depth, who wrote something is only named if it was a machine."""
    if isinstance(wert, dict):
        return {
            k: _maschine_oder_mensch(v) if k in _PERSONENFELDER else _ohne_personen(v)
            for k, v in wert.items()
        }
    if isinstance(wert, list):
        return [_ohne_personen(v) for v in wert]
    return wert


def _hat_nullzeichen(wert: Any) -> bool:
    offen = [wert]
    while offen:
        teil = offen.pop()
        if isinstance(teil, str):
            if "\x00" in teil:
                return True
        elif isinstance(teil, dict):
            offen.extend(teil.keys())
            offen.extend(teil.values())
        elif isinstance(teil, list):
            offen.extend(teil)
    return False


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")

    @model_validator(mode="before")
    @classmethod
    def _nullzeichen(cls, wert: Any) -> Any:
        """PostgreSQL stores no NUL, neither in text nor in JSON."""
        if _hat_nullzeichen(wert):
            raise ValueError("NUL is not allowed")
        return wert


class KursAnlegen(_Body):
    course_id: str = Field(min_length=1, max_length=128)
    title: str = Field(min_length=1, max_length=300)
    audience: str = Field(min_length=1, max_length=500)
    outcomes: list[str] = Field(min_length=1, max_length=50)
    source_ids: list[str] = Field(default_factory=list, max_length=100)
    default_kind: Kind = "quiz"
    fach: Fach = "terminal"
    hinweise: list[str] = Field(default_factory=list, max_length=50)


class GrobentwurfNeu(_Body):
    hinweise: list[str] = Field(default_factory=list, max_length=50)


class KursAendern(_Body):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    default_kind: Kind | None = None
    reihenfolge: list[str] | None = Field(default=None, max_length=2_000)
    # The order the caller has seen; required in a round.
    reihenfolge_erwartet: list[str] | None = Field(default=None, max_length=2_000)
    # Replaces the whole rule list for programming tasks; effective with the next release.
    code_regeln: dict[Erlaubnis, Regel] | None = None


class AufgabeAnlegen(_Body):
    chapter_title: str = Field(min_length=1, max_length=300)
    summary: str = Field(min_length=1, max_length=2_000)
    position: int | None = Field(default=None, ge=0)


class Ausformulieren(_Body):
    based_on: int | None = Field(ge=1)
    wunsch: str | None = Field(default=None, max_length=2_000)
    kind: Kind | None = None


class AufgabeAendern(_Body):
    based_on: int | None = Field(ge=1)
    felder: dict[str, Any]
    reason: str = Field(min_length=1, max_length=2_000)


class Zurueckholen(_Body):
    number: int | None = Field(ge=1)  # None: a mere idea, which has no version
    # The newest version the caller has seen, None for an idea; has to be there in a round.
    based_on: int | None = Field(default=None, ge=1)


class FreigabeAnfordern(_Body):
    neu_ausliefern: bool = False


class Freigeben(_Body):
    approval_ref: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")


def _fehler(status_code: int, code: str, message: str) -> ApiError:
    return ApiError(status_code, code, message)


def _konflikt(context: VibeMindRequestContext, neueste: dict[str, Any]) -> JSONResponse:
    return JSONResponse(
        {
            "code": "konflikt",
            "message": "Die Aufgabe wurde inzwischen geaendert",
            "retryable": False,
            "correlation_id": str(context.correlation_id),
            "neueste": _ohne_personen(neueste),
        },
        status_code=status.HTTP_409_CONFLICT,
    )


def _wird_gebaut() -> ApiError:
    return _fehler(
        status.HTTP_409_CONFLICT, "wird_gebaut",
        "Die Aufgabe wird gerade gebaut, bitte warten, bis der Auftrag fertig ist",
    )


def _basis_fehlt(feld: str) -> ApiError:
    return _fehler(_UNPROCESSABLE, "basis_fehlt", f"In einer Runde ist {feld} noetig")


def _aufgabe(task_id: str, *, schreibend: bool = False) -> WerkstattAufgabe:
    with _runtime().session_factory() as session:
        aufgabe = session.get(WerkstattAufgabe, task_id)
        if aufgabe is None:
            raise _fehler(status.HTTP_404_NOT_FOUND, "aufgabe_unbekannt", "Aufgabe nicht gefunden")
        if schreibend and aufgabe.deleted:
            raise _fehler(status.HTTP_409_CONFLICT, "aufgabe_geloescht", "Die Aufgabe ist geloescht")
        session.expunge(aufgabe)
        return aufgabe


def _kurs(course_id: str) -> dict[str, Any]:
    store = _runtime().store
    try:
        kurs = store.kurs(course_id)
    except LookupError as error:
        raise _fehler(status.HTTP_404_NOT_FOUND, "kurs_unbekannt", "Kurs nicht gefunden") from error
    for eintrag in kurs["aufgaben"]:
        neueste = store.neueste(eintrag["task_id"])
        eintrag["befunde"] = len(neueste["findings"]) if neueste else 0
    return kurs


def _kurs_sicht(course_id: str, *, runde: bool) -> dict[str, Any]:
    kurs = _ohne_personen(_kurs(course_id))
    if runde:
        del kurs["owner_ref"], kurs["source_provenance"]
    return kurs


def _provenance(kurs: dict[str, Any]) -> tuple[SourceProvenance, ...]:
    return tuple(
        SourceProvenance(source_id=str(p["source_id"]), revision=int(p["revision"]),
                         content_hash=str(p["content_hash"]))
        for p in kurs["source_provenance"]
    )


# courses


@router.post("/kurse", status_code=status.HTTP_202_ACCEPTED)
def kurs_anlegen(body: KursAnlegen, context: Context, wer: Schreibend) -> dict[str, str]:
    context.require(ROLE_AUTHOR)
    runtime = _runtime()
    try:
        provenance = current_provenance(
            runtime.session_factory, body.course_id, tuple(body.source_ids)
        )
    except SourceNotReady as error:
        raise _fehler(
            status.HTTP_409_CONFLICT, "quellen_nicht_bereit", "Quellen sind nicht bereit"
        ) from error
    try:
        runtime.store.kurs_anlegen(
            body.course_id, title=body.title, audience=body.audience,
            default_kind=body.default_kind, outcomes=body.outcomes,
            source_provenance=[
                {"source_id": p.source_id, "revision": p.revision, "content_hash": p.content_hash}
                for p in provenance
            ],
            owner_ref=wer.author_ref, fach=body.fach,
        )
    except ValueError as error:
        raise _fehler(status.HTTP_409_CONFLICT, "kurs_existiert", "Der Kurs existiert schon") from error
    auftrag = runtime.store.auftrag_anlegen(
        body.course_id, kind="grobentwurf", input={"hinweise": list(body.hinweise)}
    )
    return {"auftrag_id": auftrag["id"]}


@router.post("/kurse/{course_id}/grobentwurf", status_code=status.HTTP_202_ACCEPTED)
def grobentwurf_neu(
    course_id: str, context: Context, wer: Schreibend, body: GrobentwurfNeu | None = None
) -> dict[str, str]:
    """Queue the rough draft again, e.g. after a failed job; only while the course has no
    tasks and no rough draft is waiting or running."""
    context.require(ROLE_AUTHOR)
    try:
        auftrag = _runtime().store.grobentwurf_neu(
            course_id, hinweise=list(body.hinweise) if body else []
        )
    except LookupError as error:
        raise _fehler(status.HTTP_404_NOT_FOUND, "kurs_unbekannt", "Kurs nicht gefunden") from error
    except ValueError as error:
        raise _fehler(
            status.HTTP_409_CONFLICT, "grobentwurf_nicht_moeglich",
            "Ein Grobentwurf geht nur ohne Aufgaben und ohne laufenden Grobentwurf",
        ) from error
    return {"auftrag_id": auftrag["id"]}


def _snapshots(runtime: Any, course_id: str, source_ids: tuple[str, ...]) -> Any:
    """Current source snapshots for the takeover checks (no re-pinning: the takeover stores
    the draft's own provenance). Raises ValueError if the sources are stale or not ready."""
    provenance = current_provenance(runtime.session_factory, course_id, source_ids)
    return SourceCatalogLoader(runtime.session_factory).load(
        course_id=course_id, provenance=provenance
    ).snapshots


@router.post("/kurse/{course_id}/uebernehmen", status_code=status.HTTP_201_CREATED)
def kurs_uebernehmen_route(course_id: str, context: Context, wer: Schreibend) -> dict[str, Any]:
    context.require(ROLE_AUTHOR)
    runtime = _runtime()
    try:
        return kurs_uebernehmen(
            runtime.store, _artifact_store(runtime.session_factory), runtime.session_factory,
            course_id, author_ref=wer.author_ref,
            quellen_laden=lambda cid, ids: _snapshots(runtime, cid, ids),
        )
    except NichtVeroeffentlicht as error:
        raise _fehler(
            status.HTTP_404_NOT_FOUND, "nicht_veroeffentlicht",
            "Der Kurs ist nicht veroeffentlicht",
        ) from error
    except SchonUebernommen as error:
        raise _fehler(
            status.HTTP_409_CONFLICT, "schon_uebernommen", "Der Kurs ist schon uebernommen"
        ) from error
    except EntwurfNichtLesbar as error:
        raise _fehler(
            status.HTTP_502_BAD_GATEWAY, "entwurf_nicht_lesbar",
            "Der gespeicherte Entwurf ist nicht lesbar",
        ) from error


@router.post("/kurse/{course_id}/herkunft-nachtragen")
def herkunft_nachtragen_route(course_id: str, context: Context, wer: Schreibend) -> dict[str, Any]:
    """Fill the LearnHouse origin keys of a course taken over before they were remembered."""
    context.require(ROLE_AUTHOR)
    runtime = _runtime()
    try:
        return herkunft_nachtragen(
            runtime.store, _artifact_store(runtime.session_factory), runtime.session_factory,
            course_id,
        )
    except NichtVeroeffentlicht as error:
        raise _fehler(
            status.HTTP_404_NOT_FOUND, "nicht_veroeffentlicht",
            "Der Kurs ist nicht veroeffentlicht",
        ) from error
    except LookupError as error:
        raise _fehler(status.HTTP_404_NOT_FOUND, "kurs_unbekannt", "Kurs nicht gefunden") from error
    except EntwurfNichtLesbar as error:
        raise _fehler(
            status.HTTP_502_BAD_GATEWAY, "entwurf_nicht_lesbar",
            "Der gespeicherte Entwurf ist nicht lesbar",
        ) from error


@router.get("/kurse/{course_id}")
def kurs_lesen(course_id: str, context: Context, request: Request) -> dict[str, Any]:
    context.require(ROLE_AUTHOR)
    return _kurs_sicht(course_id, runde=in_runde(request))


_IN_RUNDE_AENDERBAR = {"title", "reihenfolge", "reihenfolge_erwartet"}


@router.patch("/kurse/{course_id}", response_model=None)
def kurs_aendern(
    course_id: str, body: KursAendern, context: Context, wer: Schreibend
) -> dict[str, Any] | JSONResponse:
    context.require(ROLE_AUTHOR)
    if wer.runde is not None:
        if not body.model_dump(exclude_none=True).keys() <= _IN_RUNDE_AENDERBAR:
            raise nicht_erlaubt()
        if body.reihenfolge is not None and body.reihenfolge_erwartet is None:
            raise _basis_fehlt("reihenfolge_erwartet")
        if body.title is not None and body.reihenfolge is not None:
            # Two transactions: the round could end between them.
            raise _fehler(
                _UNPROCESSABLE, "invalid_request",
                "In einer Runde geht nur eines auf einmal: Titel oder Reihenfolge",
            )
    _kurs(course_id)
    store = _runtime().store
    if body.reihenfolge is not None:
        # First: it can fail, and a refused request must change nothing.
        try:
            store.reihenfolge_setzen(
                course_id, body.reihenfolge, runde=wer.runde,
                erwartet=EGAL if body.reihenfolge_erwartet is None else body.reihenfolge_erwartet,
            )
        except ReihenfolgeKonflikt as konflikt:
            return JSONResponse(
                {
                    "code": "reihenfolge_konflikt",
                    "message": "Die Reihenfolge wurde inzwischen geaendert",
                    "retryable": False,
                    "correlation_id": str(context.correlation_id),
                    "aktuelle": konflikt.aktuelle,
                },
                status_code=status.HTTP_409_CONFLICT,
            )
        except ValueError as error:
            raise _fehler(
                _UNPROCESSABLE, "reihenfolge_unvollstaendig",
                "Die Reihenfolge muss alle Aufgaben des Kurses genau einmal nennen",
            ) from error
    if any(v is not None for v in (body.title, body.default_kind, body.code_regeln)):
        store.kurs_aendern(
            course_id, title=body.title, default_kind=body.default_kind,
            code_regeln=body.code_regeln, runde=wer.runde,
        )
    return _kurs_sicht(course_id, runde=wer.runde is not None)


# tasks


@router.post("/kurse/{course_id}/aufgaben", status_code=status.HTTP_201_CREATED)
def aufgabe_anlegen(
    course_id: str, body: AufgabeAnlegen, context: Context, wer: Schreibend
) -> dict[str, Any]:
    context.require(ROLE_AUTHOR)
    try:
        return _runtime().store.aufgabe_anlegen(
            course_id, chapter_title=body.chapter_title, summary=body.summary,
            position=body.position, runde=wer.runde,
        )
    except LookupError as error:
        raise _fehler(status.HTTP_404_NOT_FOUND, "kurs_unbekannt", "Kurs nicht gefunden") from error


@router.post("/aufgaben/{task_id}/ausformulieren", status_code=status.HTTP_202_ACCEPTED, response_model=None)
def ausformulieren(
    task_id: str, body: Ausformulieren, context: Context, wer: Schreibend
) -> dict[str, str] | JSONResponse:
    context.require(ROLE_AUTHOR)
    aufgabe = _aufgabe(task_id, schreibend=True)
    store = _runtime().store
    neueste = store.neueste(task_id)
    if (neueste["number"] if neueste else None) != body.based_on:
        return _konflikt(context, neueste or {})
    try:
        auftrag = store.auftrag_anlegen(
            aufgabe.course_id, kind="ausformulieren", task_id=task_id,
            input={"based_on": body.based_on, "wunsch": body.wunsch, "kind": body.kind},
            runde=wer.runde, person_ref=wer.author_ref if wer.runde else None,
        )
    except ValueError as error:
        if str(error) != "wird_gebaut":
            raise
        raise _wird_gebaut() from error
    return {"auftrag_id": auftrag["id"]}


def _fach(kurs: dict[str, Any] | None) -> Fach:
    return fach_aus(kurs)


def _katalog(kurs: dict[str, Any]) -> tuple[SourceCatalog, list[dict[str, Any]]]:
    """The catalog of the current source state, and that state for `kurs_quellen_setzen`."""
    runtime = _runtime()
    try:
        provenance = current_provenance(
            runtime.session_factory, kurs["course_id"],
            tuple(p.source_id for p in _provenance(kurs)),
        )
        katalog = SourceCatalogLoader(runtime.session_factory).load(
            course_id=kurs["course_id"], provenance=provenance
        )
    except ValueError as error:  # SourceNotReady, no chunks or too large
        raise _fehler(
            status.HTTP_409_CONFLICT, "quellen_nicht_bereit",
            "Die Quellen des Kurses sind derzeit nicht bereit",
        ) from error
    return katalog, [
        {"source_id": p.source_id, "revision": p.revision, "content_hash": p.content_hash}
        for p in provenance
    ]


def _bild_der_runde_pruefen(
    course_id: str, inhalt: AufgabeInhalt, alt: dict[str, Any] | None
) -> None:
    """In a round, an uploaded picture has to come from a message of this course or be on the task
    already. The agent may be talked into naming any other one."""
    bild = getattr(inhalt, "bild", None)
    if bild is None or bild.herkunft != "hochgeladen":
        return
    vorhanden = (alt or {}).get("bild") or {}
    if bild.model_dump(mode="json", exclude_none=True) == {
        k: v for k, v in vorhanden.items() if v is not None
    }:
        return
    if not GespraechStore(_runtime().session_factory).bild_angehaengt(
        course_id, image=bild.image, width=bild.width, height=bild.height
    ):
        raise _fehler(
            _UNPROCESSABLE, "bild_unbekannt", "Dieses Bild haengt an keiner Nachricht dieses Kurses"
        )


@router.patch("/aufgaben/{task_id}", response_model=None)
def aufgabe_aendern(
    task_id: str, body: AufgabeAendern, context: Context, wer: Schreibend
) -> dict[str, Any] | JSONResponse:
    context.require(ROLE_AUTHOR)
    aufgabe = _aufgabe(task_id, schreibend=True)
    store = _runtime().store
    alle = store.fassungen(task_id)
    neueste = alle[-1] if alle else None
    if (neueste["number"] if neueste else None) != body.based_on:
        return _konflikt(context, neueste or {})
    alt = neueste["content"] if neueste else None
    try:
        inhalt = inhalt_lesen({**(alt or {}), **body.felder})
    except ValidationError as error:
        raise _fehler(
            _UNPROCESSABLE, "inhalt_ungueltig", mit_grund("Der Inhalt der Aufgabe ist ungueltig.", error)
        ) from error
    if wer.runde is not None:
        _bild_der_runde_pruefen(aufgabe.course_id, inhalt, alt)
    kurs = store.kurs(aufgabe.course_id)
    katalog, quellenstand = _katalog(kurs)
    # Raw S1 keys must not count as cited: resolve them against the catalog first.
    inhalt, _ = quellen_aufloesen(inhalt, katalog.model_refs, course_id=aufgabe.course_id)
    neu = inhalt.model_dump(mode="json")
    vorherige: list[Befund] = []
    if neueste is not None and "testlauf" in body.felder:
        # Only the models' findings can stay, and they do not depend on the sources.
        vorherige = aktuelle_befunde(neueste, alle[:-1], fach=_fach(kurs), quellen=None)
    try:
        fassung = store.fassung_anlegen(
            task_id, content=neu, based_on=body.based_on, author_ref=wer.author_ref,
            reason=body.reason, art=fassungs_art(alt, neu), runde=wer.runde,
            findings=pruefer_befunde_behalten(
                body.felder, vorherige,
                list(aufgabe_pruefen(inhalt, sources=katalog.snapshots, fach=_fach(kurs))),
            ),
        )
    except WerkstattKonflikt as konflikt:
        return _konflikt(context, konflikt.neueste)
    except ValueError as error:
        if str(error) == "wird_gebaut":
            raise _wird_gebaut() from error
        if str(error) != "aufgabe_geloescht":  # deleted between the check above and the write
            raise
        raise _fehler(status.HTTP_409_CONFLICT, "aufgabe_geloescht", "Die Aufgabe ist geloescht") from error
    # The course follows the sources its newest version was checked against; a refused change does not move it.
    store.kurs_quellen_setzen(aufgabe.course_id, quellenstand)
    return _ohne_personen(fassung)


@router.delete("/aufgaben/{task_id}", response_model=None)
def aufgabe_loeschen(
    task_id: str, context: Context, wer: Schreibend,
    based_on: Annotated[int | None, Query(ge=0)] = None,
) -> dict[str, Any] | JSONResponse:
    """`based_on` is the newest version the caller has seen, 0 for a mere idea; required in a round."""
    context.require(ROLE_AUTHOR)
    _aufgabe(task_id)
    if based_on is None and wer.runde is not None:
        raise _basis_fehlt("based_on")
    try:
        _runtime().store.aufgabe_loeschen(
            task_id, author_ref=wer.author_ref, runde=wer.runde,
            based_on=EGAL if based_on is None else based_on or None,
        )
    except WerkstattKonflikt as konflikt:
        return _konflikt(context, konflikt.neueste)
    return {"task_id": task_id, "deleted": True}


@router.get("/aufgaben/{task_id}/fassungen")
def fassungen(task_id: str, context: Context) -> dict[str, Any]:
    context.require(ROLE_AUTHOR)
    _aufgabe(task_id)
    return {"fassungen": _ohne_personen(_runtime().store.fassungen(task_id))}


@router.get("/aufgaben/{task_id}/vorschau")
def vorschau(task_id: str, context: Context, fassung: int | None = None) -> dict[str, Any]:
    context.require(ROLE_AUTHOR)
    _aufgabe(task_id)
    alle = _runtime().store.fassungen(task_id)
    if fassung is None:
        gewaehlt = alle[-1] if alle else None
    else:
        gewaehlt = next((f for f in alle if f["number"] == fassung), None)
    if gewaehlt is None:
        raise _fehler(status.HTTP_404_NOT_FOUND, "fassung_unbekannt", "Fassung nicht gefunden")
    try:
        return {"number": gewaehlt["number"], **vorschau_bauen(gewaehlt["content"])}
    except ValidationError as error:
        raise _fehler(_UNPROCESSABLE, "inhalt_ungueltig", "Der Inhalt der Aufgabe ist ungueltig") from error


@router.post("/aufgaben/{task_id}/zurueckholen", response_model=None)
def zurueckholen(
    task_id: str, body: Zurueckholen, context: Context, wer: Schreibend
) -> dict[str, Any] | JSONResponse:
    """An earlier version becomes the newest one again; with it, a deleted task or idea comes back."""
    context.require(ROLE_AUTHOR)
    aufgabe = _aufgabe(task_id)
    basis = body.based_on if "based_on" in body.model_fields_set else EGAL
    if basis is EGAL and wer.runde is not None:
        raise _basis_fehlt("based_on")
    runtime = _runtime()
    alle = runtime.store.fassungen(task_id)
    neueste = alle[-1] if alle else None
    if basis is not EGAL and basis != (neueste["number"] if neueste else None):
        return _konflikt(context, neueste or {})
    alt = next((f for f in alle if f["number"] == body.number), None)
    if alt is None and (alle or body.number is not None):
        raise _fehler(status.HTTP_404_NOT_FOUND, "fassung_unbekannt", "Fassung nicht gefunden")
    kurs = runtime.store.kurs(aufgabe.course_id)
    # Checked as the version it is about to become: the same content, brought back.
    findings = [] if alt is None else aktuelle_befunde(
        {**alt, "art": "zurueckgeholt"}, alle, fach=_fach(kurs),
        quellen=quellen_lesen(runtime.session_factory, kurs),
    )
    try:
        neu = runtime.store.zurueckholen(
            task_id, body.number, author_ref=wer.author_ref, findings=findings, based_on=basis,
            runde=wer.runde,
        )
    except LookupError as error:
        raise _fehler(status.HTTP_404_NOT_FOUND, "fassung_unbekannt", "Fassung nicht gefunden") from error
    except WerkstattKonflikt as konflikt:
        return _konflikt(context, konflikt.neueste)
    except ValueError as error:
        if str(error) == "nummer_fehlt":  # the idea got its first version meanwhile
            return _konflikt(context, runtime.store.neueste(task_id) or {})
        if str(error) != "wird_gebaut":
            raise
        raise _wird_gebaut() from error
    if neu is None:
        return {"task_id": task_id, "number": None, "deleted": False}
    return _ohne_personen(neu)


# jobs


@router.get("/auftraege/{auftrag_id}")
def auftrag_lesen(auftrag_id: str, context: Context) -> dict[str, Any]:
    context.require(ROLE_AUTHOR)
    try:
        auftrag = _runtime().store.auftrag(auftrag_id)
    except LookupError as error:
        raise _fehler(status.HTTP_404_NOT_FOUND, "auftrag_unbekannt", "Auftrag nicht gefunden") from error
    return {
        "id": auftrag["id"], "kind": auftrag["kind"], "state": auftrag["state"],
        "result": _ohne_personen(auftrag["result"]), "error": auftrag["error"],
    }


# release (Freigabe)

# ValueError codes of `freigabe_ausfuehren` -> HTTP status.
_FREIGABE_FEHLER = {
    "freigabe_nicht_offen": (status.HTTP_409_CONFLICT, "Die Freigabe ist nicht mehr offen"),
    "learnhouse_stand_veraltet": (
        status.HTTP_409_CONFLICT, "Der Kurs wurde in LearnHouse seit dem Vorbereiten geaendert",
    ),
    "stand_veraltet": (
        status.HTTP_409_CONFLICT,
        "Der Kurs wurde seit dem Vorbereiten geaendert, bitte neu vorbereiten",
    ),
    "freigabe_abgelaufen": (
        status.HTTP_409_CONFLICT,
        "Der Vergleich ist aelter als zehn Minuten, bitte neu vorbereiten",
    ),
    "fach_geaendert": (
        status.HTTP_409_CONFLICT,
        "Das Fach des Kurses wurde seit dem Vorbereiten geaendert, bitte neu vorbereiten",
    ),
    "nichts_zu_veroeffentlichen": (
        status.HTTP_409_CONFLICT, "Seit der letzten Freigabe hat sich nichts geaendert",
    ),
    "freigabe_id_reused": (status.HTTP_409_CONFLICT, "Die Freigabe wurde schon verwendet"),
    "manifest_fassung_fehlt": (
        status.HTTP_409_CONFLICT, "Eine freigegebene Fassung fehlt, bitte neu vorbereiten",
    ),
    "freigabe_blockiert": (_UNPROCESSABLE, "Die Freigabe ist durch Befunde blockiert"),
    "learnhouse_abgelehnt": (
        _UNPROCESSABLE, "LearnHouse hat die Freigabe abgelehnt, es wurde nichts veröffentlicht",
    ),
    "pruefung_nicht_moeglich": (
        status.HTTP_503_SERVICE_UNAVAILABLE,
        "Mindestens eine Aufgabe liess sich gerade nicht nachrechnen, bitte gleich erneut versuchen",
    ),
}


def _learnhouse() -> Any:
    """The LearnHouse gateway (a seam for tests); unconfigured means 503."""
    try:
        return build_learnhouse_http_gateway()
    except ValueError as error:
        raise _fehler(
            status.HTTP_503_SERVICE_UNAVAILABLE, "dependency_unavailable",
            "LearnHouse is not configured",
        ) from error


def _gateway_fehler(error: LearnHouseGatewayError) -> ApiError:
    if error.status == status.HTTP_404_NOT_FOUND:
        return _fehler(status.HTTP_404_NOT_FOUND, "learnhouse_kurs_unbekannt",
                       "Der Kurs ist in LearnHouse nicht vorhanden")
    return _fehler(status.HTTP_502_BAD_GATEWAY, "learnhouse_fehler", "LearnHouse hat abgelehnt "
                   "oder ist nicht erreichbar")


def _learnhouse_kurs(
    gateway: Any, course_id: str, correlation_id: str
) -> LearnHouseCourseReadback:
    """The course as it is in LearnHouse right now: its revision and its title."""
    # Sync routes run in a worker thread; the gateway opens a client per request, so
    # asyncio.run() per call is safe (as in the factory publisher).
    try:
        return asyncio.run(
            gateway.read_course(course_id=course_id, correlation_id=correlation_id)
        )
    except LearnHouseGatewayError as error:
        raise _gateway_fehler(error) from error


def _freigabe_sicht(freigabe: dict[str, Any]) -> dict[str, Any]:
    sicht = {k: v for k, v in freigabe.items() if k != "manifest"}
    sicht["vergleich"] = vergleich_sicht(freigabe["vergleich"])
    sicht["blockiert"] = any(b.get("blockierend") for b in freigabe["befunde"])
    return _ohne_personen(sicht)


def freigabe_grundlage(
    course_id: str, correlation_id: str, *, nachtragen: bool
) -> tuple[dict[str, Any], LearnHouseCourseReadback, dict[str, Any]]:
    """The course, how it is in LearnHouse right now, and what `freigabe_berechnen` needs of both.

    `nachtragen` goes with every comparison that will be stored: a release LearnHouse took without
    us learning of it is recorded first, the new comparison would discard it."""
    kurs = _kurs(course_id)
    gateway = _learnhouse()
    online = _learnhouse_kurs(gateway, course_id, correlation_id)
    runtime = _runtime()
    if nachtragen:
        try:
            asyncio.run(freigabe_nachtragen(
                runtime.store, gateway, course_id, learnhouse_revision=online.revision,
                katalog=WerkstattKatalog(runtime.session_factory),
            ))
        except LearnHouseGatewayError as error:
            raise _gateway_fehler(error) from error

    def entwurf() -> Any:
        # Only read for the first release of a taken-over course; failures are a hint there.
        return _entwurf_laden(
            _artifact_store(runtime.session_factory), runtime.session_factory, course_id
        )

    return kurs, online, {
        "learnhouse_titel": online.title, "entwurf": entwurf,
        "quellen": quellen_lesen(runtime.session_factory, kurs),
    }


@contextmanager
def freigabe_gleichzeitig_melden() -> Iterator[None]:
    try:
        yield
    except ValueError as error:
        if str(error) != "freigabe_gleichzeitig":
            raise
        raise _fehler(
            status.HTTP_409_CONFLICT, "freigabe_gleichzeitig",
            "Gleichzeitig wurde eine andere Freigabe vorbereitet, bitte erneut versuchen",
        ) from error


def freigabe_zeigen(course_id: str, berechnung: Berechnung) -> dict[str, Any]:
    """The comparison as the course page and its agent see it."""
    runtime = _runtime()
    katalog = WerkstattKatalog(runtime.session_factory)
    return freigabe_ansicht(
        berechnung, uebungen_fehlen=not uebungen_bereit(runtime.store, katalog, course_id)
    )


@router.get("/kurse/{course_id}/freigabe-vorschau")
def freigabe_vorschau(course_id: str, context: Context) -> dict[str, Any]:
    """What a release would change right now. Stores nothing, so it discards no open comparison
    and gives nothing that could be released."""
    context.require(ROLE_AUTHOR)
    angaben = freigabe_grundlage(course_id, str(context.correlation_id), nachtragen=False)[2]
    return freigabe_zeigen(course_id, freigabe_berechnen(_runtime().store, course_id, **angaben))


@router.post("/kurse/{course_id}/freigabe", status_code=status.HTTP_201_CREATED)
def freigabe_anfordern(
    course_id: str, context: Context, wer: Schreibend, body: FreigabeAnfordern | None = None,
) -> dict[str, Any]:
    """Prepare a release: comparison with the last release, findings, and whether it blocks.
    `neu_ausliefern` releases an unchanged course again (only the presentation changed)."""
    context.require(ROLE_AUTHOR)
    kurs, online, angaben = freigabe_grundlage(
        course_id, str(context.correlation_id), nachtragen=True
    )
    with freigabe_gleichzeitig_melden():
        vorbereitet = freigabe_vorbereiten(
            _runtime().store, course_id, autor=wer.author_ref, learnhouse_revision=online.revision,
            neu_ausliefern=bool(body and body.neu_ausliefern), **angaben,
        )
    return {**vorbereitet, "titel": kurs["title"], "learnhouse_revision": online.revision}


@router.get("/kurse/{course_id}/freigaben")
def freigaben(course_id: str, context: Context) -> dict[str, Any]:
    context.require(ROLE_AUTHOR)
    _kurs(course_id)
    return {"freigaben": [_freigabe_sicht(f) for f in _runtime().store.freigaben(course_id)]}


def freigabe_schreiben(
    freigabe: dict[str, Any], *, approval_ref: str, correlation_id: str
) -> dict[str, Any]:
    """Write a prepared release into LearnHouse, then the practice catalog of its revision."""
    runtime = _runtime()
    gateway = _learnhouse()
    try:
        # The same checks run again inside; checked here first so a refused release never
        # waits for LearnHouse.
        if freigabe["zustand"] != "angefordert":
            raise ValueError("freigabe_nicht_offen")
        if any(b.get("blockierend") for b in freigabe["befunde"]):
            raise ValueError("freigabe_blockiert")
        online = _learnhouse_kurs(gateway, freigabe["course_id"], correlation_id)
        ergebnis = asyncio.run(freigabe_ausfuehren(
            runtime.store, gateway, freigabe["id"], approval_ref=approval_ref,
            learnhouse_revision=online.revision, learnhouse_titel=online.title,
            nachlesen=lambda: gateway.read_course(
                course_id=freigabe["course_id"], correlation_id=correlation_id
            ),
            katalog=WerkstattKatalog(runtime.session_factory),
            quellen=quellen_lesen(
                runtime.session_factory, runtime.store.kurs(freigabe["course_id"])
            ),
        ))
    except LearnHouseGatewayError as error:
        raise _gateway_fehler(error) from error
    except ValueError as error:
        bekannt = _FREIGABE_FEHLER.get(str(error))
        if bekannt is None:
            raise
        raise _fehler(bekannt[0], str(error), bekannt[1]) from error
    logger.info(
        "werkstatt_freigegeben",
        extra={"freigabe_id": freigabe["id"], "course_id": freigabe["course_id"],
               "learnhouse_revision": ergebnis["learnhouse_revision"]},
    )
    return ergebnis


@router.post("/freigaben/{freigabe_id}/freigeben")
def freigeben(freigabe_id: str, body: Freigeben, context: Context) -> dict[str, Any]:
    context.require(ROLE_PUBLISHER)
    try:
        freigabe = _runtime().store.freigabe(freigabe_id)
    except LookupError as error:
        raise _fehler(
            status.HTTP_404_NOT_FOUND, "freigabe_unbekannt", "Freigabe nicht gefunden"
        ) from error
    ergebnis = freigabe_schreiben(
        freigabe, approval_ref=body.approval_ref, correlation_id=str(context.correlation_id)
    )
    return {"freigabe_id": freigabe_id, **ergebnis}


@router.post("/kurse/{course_id}/katalog-nachholen")
def katalog_nachholen_route(course_id: str, context: Context) -> dict[str, Any]:
    """Project the practice catalog of a released revision whose projection failed."""
    context.require(ROLE_PUBLISHER)
    _kurs(course_id)
    runtime = _runtime()
    return katalog_nachholen(runtime.store, WerkstattKatalog(runtime.session_factory), course_id)
