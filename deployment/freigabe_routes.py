"""Releasing a course from its page in LearnHouse: compare, release what was shown, catch up on
the practice catalog.

Who may do so is decided there, as for `kursseite_routes`. The person is stored with the release
and is in no answer. No model is involved, and no round of the course agent gets here
(`runden_waechter`): it only has `werkstatt_routes.freigabe_vorschau`.
"""

from __future__ import annotations

import logging
from contextlib import suppress
from typing import Any
from uuid import uuid4

from fastapi import APIRouter, Depends, status

from spaces.learning.deployment.gespraech_routes import Leer
from spaces.learning.deployment.kursseite_routes import Person, _kurs_unbekannt
from spaces.learning.deployment.lernende_auth import lernende_person
from spaces.learning.deployment.vibemind_auth import ApiError
from spaces.learning.deployment.werkstatt_routes import (
    _FREIGABE_FEHLER,
    _runtime,
    freigabe_gleichzeitig_melden,
    freigabe_grundlage,
    freigabe_schreiben,
    freigabe_zeigen,
)
from spaces.learning.services.werkstatt.freigabe import (
    GUELTIG_S,
    freigabe_berechnen,
    freigabe_speichern,
    katalog_nachholen,
)
from spaces.learning.services.werkstatt.freigabe_ansicht import uebungen_bereit
from spaces.learning.services.werkstatt.katalog import WerkstattKatalog

logger = logging.getLogger(__name__)

router = APIRouter(
    prefix="/api/v1/kursseite/{course_id}/freigabe", dependencies=[Depends(lernende_person)]
)

# For the page all of these mean the same: compare anew.
_UEBERHOLT = _FREIGABE_FEHLER.keys() - {
    "freigabe_abgelaufen", "pruefung_nicht_moeglich", "learnhouse_abgelehnt",
}


@router.post("", status_code=status.HTTP_201_CREATED)
def vergleichen(course_id: str, body: Leer, person: Person) -> dict[str, Any]:
    """What a release would change; stored, so that exactly this can be released. An older
    comparison of the course is discarded."""
    _kurs, online, angaben = freigabe_grundlage(course_id, str(uuid4()), nachtragen=True)
    store = _runtime().store
    berechnung = freigabe_berechnen(store, course_id, **angaben)
    with freigabe_gleichzeitig_melden():
        angelegt = freigabe_speichern(
            store, course_id, berechnung, autor=person, learnhouse_revision=online.revision
        )
    return {
        "freigabe_id": angelegt["id"], "nummer": angelegt["nummer"], "gueltig_s": GUELTIG_S,
        **freigabe_zeigen(course_id, berechnung),
    }


@router.post("/{freigabe_id}/freigeben")
def freigeben(course_id: str, freigabe_id: str, body: Leer, person: Person) -> dict[str, Any]:
    """Release exactly what this comparison showed. The same one again succeeds and writes nothing."""
    runtime = _runtime()
    freigabe = _freigabe(course_id, freigabe_id)
    if freigabe["zustand"] != "freigegeben":
        try:
            freigabe_schreiben(freigabe, approval_ref=person, correlation_id=str(uuid4()))
        except Exception as error:
            # Whatever went wrong here: another click or comparison may have recorded this very
            # release meanwhile, and then it is online.
            if _freigabe(course_id, freigabe_id)["zustand"] != "freigegeben":
                if isinstance(error, ApiError) and error.code in _UEBERHOLT:
                    raise ApiError(
                        status.HTTP_409_CONFLICT, "freigabe_ueberholt",
                        "Der Vergleich ist überholt, bitte neu vergleichen",
                    ) from error
                raise
            logger.info("kursseite_schon_freigegeben", extra={"freigabe_id": freigabe_id})
        freigabe = _freigabe(course_id, freigabe_id)
    katalog = WerkstattKatalog(runtime.session_factory)
    return {
        "nummer": freigabe["nummer"],
        "uebungen_bereit": katalog.hat_revision(course_id, freigabe["learnhouse_revision"]),
    }


@router.post("/uebungen")
def uebungen_nachziehen(course_id: str, body: Leer) -> dict[str, bool]:
    """Write the practice catalog of the released course that could not be written with it, and say
    whether it is there now."""
    runtime = _runtime()
    if not runtime.store.vorhandene_kurse([course_id]):
        raise _kurs_unbekannt()
    katalog = WerkstattKatalog(runtime.session_factory)
    with suppress(Exception):  # logged there; the answer tells
        katalog_nachholen(runtime.store, katalog, course_id)
    return {"uebungen_bereit": uebungen_bereit(runtime.store, katalog, course_id)}


def _freigabe(course_id: str, freigabe_id: str) -> dict[str, Any]:
    """A release of another course is as unknown as one that does not exist."""
    try:
        freigabe = _runtime().store.freigabe(freigabe_id)
        if freigabe["course_id"] != course_id:
            raise LookupError("freigabe_unbekannt")
    except LookupError as error:
        raise ApiError(
            status.HTTP_404_NOT_FOUND, "freigabe_unbekannt", "Freigabe nicht gefunden"
        ) from error
    return freigabe
