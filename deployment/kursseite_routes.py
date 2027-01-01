"""Routes behind the course page in LearnHouse: look at a Werkstatt course, bring versions back,
choose its fach, take an older course over.

LearnHouse decides who may do what and passes on the shared service key and the person it has
checked. The person becomes the `author_ref` of what is written and is in no answer. Nothing here
waits for a model or changes a published course.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Annotated, Any

from fastapi import APIRouter, Depends, status
from fastapi.responses import JSONResponse
from pydantic import ConfigDict, Field, ValidationError
from sqlalchemy.exc import IntegrityError

from spaces.learning.contracts.course_factory_api import ApiErrorV1
from spaces.learning.deployment.lernende_auth import lernende_person
from spaces.learning.deployment.vibemind_auth import ApiError
from spaces.learning.deployment.werkstatt_routes import _artifact_store, _runtime, _snapshots
from spaces.learning.deployment.werkstatt_routes import _Body as _WerkstattBody
from spaces.learning.services.werkstatt.ansicht_link import ansicht_url
from spaces.learning.services.werkstatt.befunde import aktuelle_befunde, blockierende, quellen_lesen
from spaces.learning.services.werkstatt.inhalt import Fach, fach_aus
from spaces.learning.services.werkstatt.kursstand import aufgaben_in_arbeit, kursstand
from spaces.learning.services.werkstatt.store import EGAL, WerkstattKonflikt
from spaces.learning.services.werkstatt.titel import aufgaben_art, aufgaben_titel
from spaces.learning.services.werkstatt.uebernahme import (
    EntwurfNichtLesbar,
    NichtVeroeffentlicht,
    SchonUebernommen,
    kurs_uebernehmen,
    uebernahme_vorschau,
    uebernehmbare_kurse,
)
from spaces.learning.services.werkstatt.vorschau import lektion_text, loesung_text

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/kursseite", dependencies=[Depends(lernende_person)])
Person = Annotated[str, Depends(lernende_person)]


class _Body(_WerkstattBody):
    model_config = ConfigDict(strict=True)


class Bestand(_Body):
    course_ids: list[Annotated[str, Field(min_length=1, max_length=128)]] = Field(max_length=500)


class Zurueckholen(_Body):
    number: int | None = Field(ge=1)  # None: a mere idea, which has no version
    based_on: int | None = Field(ge=1)
    geloescht: bool | None = None  # whether the page showed the task as deleted; None: not said


class FachWahl(_Body):
    fach: Fach


def _konflikt(neueste: int | None) -> JSONResponse:
    fehler = ApiErrorV1(
        code="konflikt", message="Die Aufgabe wurde inzwischen geändert", retryable=False
    )
    return JSONResponse(
        {**fehler.model_dump(mode="json"), "neueste": neueste}, status_code=status.HTTP_409_CONFLICT
    )


def _kurs_unbekannt() -> ApiError:
    return ApiError(status.HTTP_404_NOT_FOUND, "kurs_unbekannt", "Kurs nicht gefunden")


def _fassung_unbekannt() -> ApiError:
    return ApiError(status.HTTP_404_NOT_FOUND, "fassung_unbekannt", "Fassung nicht gefunden")


def _wird_gebaut() -> ApiError:
    return ApiError(status.HTTP_409_CONFLICT, "wird_gebaut", "Die Aufgabe wird gerade gebaut")


def _inhalt(course_id: str) -> dict[str, Any]:
    try:
        return _runtime().store.kursinhalt(course_id)
    except LookupError as error:
        raise _kurs_unbekannt() from error


def _aufgabe(inhalt: dict[str, Any], task_id: str) -> dict[str, Any]:
    """The task, deleted or not; one of another course is as unknown as one that does not exist."""
    aufgabe = next((a for a in inhalt["aufgaben"] if a["task_id"] == task_id), None)
    if aufgabe is None:
        raise ApiError(status.HTTP_404_NOT_FOUND, "aufgabe_unbekannt", "Aufgabe nicht gefunden")
    return aufgabe


def _stand(course_id: str) -> dict[str, Any]:
    inhalt = _inhalt(course_id)
    return kursstand(inhalt, quellen=quellen_lesen(_runtime().session_factory, inhalt))


def _ansicht(task_id: str, nummer: int) -> str:
    try:
        return ansicht_url(task_id, nummer)
    except RuntimeError as error:  # names the missing setting, never its value
        logger.warning("kursseite_vorschau_nicht_eingerichtet: %s", error)
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "dependency_unavailable",
            "The task preview is not configured",
        ) from error


# courses


@router.post("/bestand")
def bestand(body: Bestand) -> dict[str, list[str]]:
    """Which of these courses are in the Werkstatt and which could be taken over."""
    runtime = _runtime()
    werkstatt = runtime.store.vorhandene_kurse(body.course_ids)
    uebernehmbar = uebernehmbare_kurse(runtime.session_factory, body.course_ids) - werkstatt
    return {"werkstatt": sorted(werkstatt), "uebernehmbar": sorted(uebernehmbar)}


@router.get("/{course_id}")
def kurs_lesen(course_id: str) -> dict[str, Any]:
    return _stand(course_id)


@router.put("/{course_id}/fach")
def fach_setzen(course_id: str, body: FachWahl) -> dict[str, Any]:
    try:
        _runtime().store.kurs_aendern(course_id, fach=body.fach)
    except LookupError as error:
        raise _kurs_unbekannt() from error
    return _stand(course_id)


# tasks


@router.get("/{course_id}/aufgaben/{task_id}")
def aufgabe_lesen(course_id: str, task_id: str, fassung: int | None = None) -> dict[str, Any]:
    """One version of a task, the newest by default, with its solution and its findings."""
    inhalt = _inhalt(course_id)
    aufgabe = _aufgabe(inhalt, task_id)
    alle = aufgabe["fassungen"]
    if fassung is None:
        gewaehlt = alle[-1] if alle else None
    else:
        gewaehlt = next((f for f in alle if f["number"] == fassung), None)
        if gewaehlt is None:
            raise _fassung_unbekannt()
    sichtbar = [a["task_id"] for a in inhalt["aufgaben"] if not a["deleted"]]
    antwort: dict[str, Any] = {
        "task_id": task_id, "titel": aufgaben_titel(aufgabe),
        "nummer": None if aufgabe["deleted"] else sichtbar.index(task_id) + 1,
        "geloescht": aufgabe["deleted"], "neueste": aufgabe["neueste_fassung"],
        "fassung": None, "art": None, "ansicht_url": None, "loesung": None, "lektion": None, "befunde": [],
        "fassungen": [
            {k: f[k] for k in ("number", "art", "reason", "created_at")} for f in reversed(alle)
        ],
    }
    if gewaehlt is None:
        return antwort
    content = gewaehlt["content"]
    befunde = aktuelle_befunde(
        gewaehlt, [f for f in alle if f["number"] < gewaehlt["number"]], fach=fach_aus(inhalt),
        quellen=quellen_lesen(_runtime().session_factory, inhalt),
    )
    antwort.update(
        fassung=gewaehlt["number"], art=aufgaben_art(content),
        befunde=[{"text": b["text"], "blockiert": bool(blockierende([b]))} for b in befunde],
    )
    try:
        antwort.update(loesung=loesung_text(content), lektion=lektion_text(content))
    except ValidationError:  # unreadable content: the findings say so
        return antwort
    if not aufgabe["deleted"]:  # the embedded view refuses deleted tasks
        antwort["ansicht_url"] = _ansicht(task_id, gewaehlt["number"])
    return antwort


@router.post("/{course_id}/aufgaben/{task_id}/zurueckholen", response_model=None)
def zurueckholen(
    course_id: str, task_id: str, body: Zurueckholen, person: Person
) -> dict[str, int | None] | JSONResponse:
    """An earlier version becomes the newest one again; a deleted task or idea comes back."""
    runtime = _runtime()
    inhalt = _inhalt(course_id)
    aufgabe = _aufgabe(inhalt, task_id)
    if task_id in aufgaben_in_arbeit(inhalt):
        # The job builds on the version of now; a new one in between would end it in a conflict.
        raise _wird_gebaut()
    if aufgabe["neueste_fassung"] != body.based_on:
        return _konflikt(aufgabe["neueste_fassung"])
    alle = aufgabe["fassungen"]
    alt = next((f for f in alle if f["number"] == body.number), None)
    if alt is None and (alle or body.number is not None):
        raise _fassung_unbekannt()
    # Checked as the version it is about to become: the same content, brought back.
    findings = [] if alt is None else aktuelle_befunde(
        {**alt, "art": "zurueckgeholt"}, alle, fach=fach_aus(inhalt),
        quellen=quellen_lesen(runtime.session_factory, inhalt),
    )
    try:
        neu = runtime.store.zurueckholen(
            task_id, body.number, author_ref=person, findings=findings, based_on=body.based_on,
            erwartet_geloescht=EGAL if body.geloescht is None else body.geloescht,
        )
    except WerkstattKonflikt as konflikt:
        return _konflikt(konflikt.neueste.get("number"))
    except (IntegrityError, ValueError) as error:
        if str(error) == "wird_gebaut":  # the job was queued during the check
            raise _wird_gebaut() from error
        # Two writers drew the same number, or the idea got its first version meanwhile.
        neueste = runtime.store.neueste(task_id)
        if neueste is None or neueste["number"] == body.based_on:
            raise
        return _konflikt(neueste["number"])
    return {"fassung": neu["number"] if neu else None}


# taking over


@contextmanager
def _uebernahme_fehler() -> Iterator[None]:
    try:
        yield
    except NichtVeroeffentlicht as error:
        raise ApiError(
            status.HTTP_404_NOT_FOUND, "nicht_veroeffentlicht", "Der Kurs ist nicht veröffentlicht"
        ) from error
    except SchonUebernommen as error:
        raise ApiError(
            status.HTTP_409_CONFLICT, "schon_uebernommen", "Der Kurs ist schon übernommen"
        ) from error
    except EntwurfNichtLesbar as error:
        raise ApiError(
            status.HTTP_502_BAD_GATEWAY, "entwurf_nicht_lesbar",
            "Der gespeicherte Entwurf ist nicht lesbar",
        ) from error


@router.get("/{course_id}/uebernahme")
def uebernahme_ansehen(course_id: str) -> dict[str, Any]:
    runtime = _runtime()
    with _uebernahme_fehler():
        return uebernahme_vorschau(
            runtime.store, _artifact_store(runtime.session_factory), runtime.session_factory, course_id
        )


@router.post("/{course_id}/uebernahme", status_code=status.HTTP_201_CREATED)
def uebernehmen(course_id: str, body: FachWahl, person: Person) -> dict[str, Any]:
    runtime = _runtime()
    with _uebernahme_fehler():
        try:
            return kurs_uebernehmen(
                runtime.store, _artifact_store(runtime.session_factory), runtime.session_factory,
                course_id, author_ref=person, fach=body.fach,
                quellen_laden=lambda cid, ids: _snapshots(runtime, cid, ids),
            )
        except IntegrityError as error:  # two takeovers at the same moment: the other one won
            if not runtime.store.vorhandene_kurse([course_id]):
                raise
            raise SchonUebernommen("schon_uebernommen") from error
