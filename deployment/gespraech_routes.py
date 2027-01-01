"""Ways of the conversation with the course agent.

`seiten_router` belongs to the course page: LearnHouse asks it for a person it has checked, as in
`kursseite_routes`. `arbeiter_router` belongs to the worker that runs the agent elsewhere: it
fetches a round, reports while it runs and ends it.

No answer to the page names a person or the secret of a round. The worker gets that secret and what
the model is told (`eingabe`), which names no person either.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import threading
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, suppress
from typing import Annotated, Any, Literal, Self
from urllib.parse import urlsplit
from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from pydantic import AfterValidator, AwareDatetime, Field, model_validator
from sqlalchemy.exc import IntegrityError
from starlette.requests import ClientDisconnect

from spaces.learning.claw.commons import _BILD_HOSTS
from spaces.learning.deployment.kursseite_routes import Person, _Body, _inhalt, _kurs_unbekannt
from spaces.learning.deployment.lernende_auth import lernende_person
from spaces.learning.deployment.lernsequenz_routes import _media_root, _neu_ablegen
from spaces.learning.deployment.runden_waechter import aufgabe_im_kurs
from spaces.learning.deployment.vibemind_auth import ROLE_AUTHOR, ApiError
from spaces.learning.deployment.werkstatt_routes import Context, _runtime
from spaces.learning.services.werkstatt.befunde import quellen_lesen
from spaces.learning.services.werkstatt.bildaufnahme import (
    MAX_ROH_BYTES,
    BildAbgelehnt,
    aufnehmen,
    beleg_ausstellen,
    beleg_lesen,
)
from spaces.learning.services.werkstatt.gespraech import (
    GespraechStore,
    RundeBeendet,
    RundenBezug,
)
from spaces.learning.services.werkstatt.kursstand import kursstand
from spaces.learning.services.werkstatt.titel import aufgaben_titel, kurze_zeile

logger = logging.getLogger(__name__)

VERLAUF_NACHRICHTEN = 24
VERLAUF_ZEICHEN = 24_000
_UNPROCESSABLE = 422  # the Starlette constant was renamed between releases
# Unpacking a large picture takes a lot of memory and time: one at once, and only a few may wait.
_BILDRECHNER = ThreadPoolExecutor(max_workers=1, thread_name_prefix="bildaufnahme")
_BILDER_WARTEND = 3
_BILDPLAETZE = threading.BoundedSemaphore(1 + _BILDER_WARTEND)


def _arbeiter(context: Context) -> None:
    context.require(ROLE_AUTHOR)


seiten_router = APIRouter(
    prefix="/api/v1/kursseite/{course_id}/gespraech", dependencies=[Depends(lernende_person)]
)
arbeiter_router = APIRouter(prefix="/api/v1/gespraech", dependencies=[Depends(_arbeiter)])

# The bodies are strict; JSON has neither ids nor times, so those are read from text.
Kennung = Annotated[UUID, Field(strict=False)]
Zeitpunkt = Annotated[AwareDatetime, Field(strict=False)]


def _adresse(rechner: frozenset[str]) -> Any:
    """An https address on one of these hosts, without user or port."""

    def pruefen(wert: str) -> str:
        # Before urlsplit, which drops some of these characters silently.
        if not wert.startswith("https://") or any(z in " \\" or not z.isprintable() for z in wert):
            raise ValueError("not a plain https address")
        # The whole netloc: a user or a port would be part of it.
        if urlsplit(wert).netloc not in rechner:
            raise ValueError("host is not allowed")
        return wert

    return Annotated[str, Field(max_length=2_000), AfterValidator(pruefen)]


CommonsSeite = _adresse(frozenset({"commons.wikimedia.org"}))
CommonsBild = _adresse(_BILD_HOSTS)


class BildAnhang(_Body):
    beleg: str = Field(max_length=1_000)  # from the upload
    titel: str = Field(max_length=300)


class NachrichtSenden(_Body):
    id: Kennung  # made by the page, so that sending twice is one message
    text: str = Field(max_length=4_000)
    task_id: Kennung | None
    bilder: list[BildAnhang] = Field(max_length=3)
    rechte: bool  # the person may use the pictures


class BildWaehlen(_Body):
    id: Kennung
    auswahl_id: Kennung
    nummer: int = Field(ge=1)


class Leer(_Body):
    pass


class Holen(_Body):
    zustand: Literal["bereit", "tagesmenge", "angehalten"]
    weiter_ab: Zeitpunkt | None
    nur_ohne_modell: bool


class _Meldung(_Body):
    marke: str = Field(max_length=128)


class _Bericht(_Meldung):
    @model_validator(mode="before")
    @classmethod
    def _nullzeichen(cls, wert: Any) -> Any:
        """Instead of the refusal in `_Body`: what the agent has said must not get lost."""
        if not isinstance(wert, dict):
            return wert
        return {
            k: v.replace("\x00", "") if k in ("text", "schritt") and isinstance(v, str) else v
            for k, v in wert.items()
        }


class Stand(_Bericht):
    text: str = Field(max_length=8_000)
    schritt: str | None = Field(max_length=300)


class Ende(_Bericht):
    state: Literal["fertig", "gestoppt", "abgebrochen", "fehler"]
    text: str = Field(max_length=8_000)
    fehler: Literal[
        "anmeldung_fehlt", "abo_grenze", "werkzeuge_fehlen", "zeit_ueberschritten",
        "zu_viele_schritte", "modell_fehler", "tagesmenge", "angehalten", "zu_alt",
        "bild_nicht_gesetzt",
    ] | None
    weiter_ab: Zeitpunkt | None


class Treffer(_Body):
    nummer: int = Field(ge=1)
    datei: str = Field(min_length=1, max_length=500)  # stays here, the page never gets it
    titel: str = Field(min_length=1, max_length=300)
    urheber: str = Field(max_length=300)  # empty if the source names none
    lizenz: str = Field(max_length=300)
    seite: CommonsSeite
    vorschau_url: CommonsBild


class Auswahl(_Meldung):
    task_id: str = Field(max_length=128)
    treffer: list[Treffer] = Field(min_length=1, max_length=10)

    @model_validator(mode="after")
    def _nummern_eindeutig(self) -> Self:
        if len({t.nummer for t in self.treffer}) != len(self.treffer):
            raise ValueError("nummer is not unique")
        return self


# Codes of the store -> HTTP status and message.
_FEHLER = {
    "kurs_unbekannt": (404, "Kurs nicht gefunden"),
    "runde_unbekannt": (404, "Runde nicht gefunden"),
    "auswahl_unbekannt": (404, "Auswahl nicht gefunden"),
    "zu_viele_wartend": (409, "Es warten schon zu viele Nachrichten"),
    "runde_offen": (409, "Eine Nachricht ist noch in Arbeit"),
    "runde_nicht_wiederholbar": (409, "Diese Nachricht ist schon erledigt"),
    "schon_gewaehlt": (409, "Es ist schon ein Bild gewählt"),
}
# Codes of a refused picture, likewise.
_BILD_FEHLER = {
    "zu_gross": (413, "Das Bild ist zu groß"),
    "kein_bild": (_UNPROCESSABLE, "Das ist kein lesbares PNG, JPEG oder WebP"),
    "zu_viele_punkte": (_UNPROCESSABLE, "Das Bild hat zu viele Bildpunkte"),
}


@contextmanager
def _fehler() -> Iterator[None]:
    try:
        yield
    except (LookupError, ValueError) as error:
        bekannt = _FEHLER.get(str(error))
        if bekannt is None:
            raise
        raise ApiError(bekannt[0], str(error), bekannt[1]) from error


def _gespraech() -> GespraechStore:
    return GespraechStore(_runtime().session_factory)


def _kurs_pruefen(course_id: str) -> None:
    if not _runtime().store.vorhandene_kurse([course_id]):
        raise _kurs_unbekannt()


def bilder_annehmen(course_id: str, bilder: list[BildAnhang]) -> list[dict[str, Any]]:
    """The pictures of a message as they are stored: `{image, width, height, titel}`, `image` being
    a path below `/lernsequenz-medien/`."""
    angenommen = []
    for bild in bilder:
        titel = " ".join(bild.titel.split()) or "Bild"
        try:
            angenommen.append({**beleg_lesen(course_id, bild.beleg), "titel": titel})
        except LookupError as error:
            raise ApiError(
                _UNPROCESSABLE, "bild_unbekannt", "Das Bild wurde hier nicht hochgeladen oder ist abgelaufen"
            ) from error
        except RuntimeError as error:
            raise _nicht_eingerichtet(error) from error
    return angenommen


def _bild_abgelehnt(code: str) -> ApiError:
    return ApiError(_BILD_FEHLER[code][0], code, _BILD_FEHLER[code][1])


def _nicht_eingerichtet(error: RuntimeError) -> ApiError:
    return ApiError(status.HTTP_503_SERVICE_UNAVAILABLE, "dependency_unavailable", str(error))


# the page


def _bildadresse(image: str) -> str:
    base = os.environ.get("LEARNING_PUBLIC_API_URL", "").rstrip("/")
    if not base:
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "dependency_unavailable",
            "Learning public API URL is not configured",
        )
    return base + image


@seiten_router.get("")
def verlauf(course_id: str) -> dict[str, Any]:
    with _fehler():
        antwort = _gespraech().verlauf(course_id)
    for nachricht in antwort["nachrichten"]:
        if nachricht["art"] == "mensch":
            nachricht["bilder"] = [
                {"url": _bildadresse(b["image"]), "titel": b["titel"]} for b in nachricht["bilder"]
            ]
    return antwort


@seiten_router.get("/lauf")
def lauf(course_id: str) -> dict[str, Any]:
    with _fehler():
        return _gespraech().lauf(course_id)


@seiten_router.post(
    "/bilder", status_code=status.HTTP_201_CREATED, dependencies=[Depends(_kurs_pruefen)]
)
async def bild_hochladen(course_id: str, request: Request) -> dict[str, Any]:
    """The body is the picture itself. Its type is read from its content, not from the header."""
    roh = await _bild_empfangen(request)
    if not _BILDPLAETZE.acquire(blocking=False):
        raise ApiError(
            status.HTTP_503_SERVICE_UNAVAILABLE, "dependency_unavailable",
            "Es warten gerade zu viele Bilder", retryable=True,
        )
    auftrag = _BILDRECHNER.submit(_bild_aufnehmen, course_id, roh)
    auftrag.add_done_callback(lambda _: _BILDPLAETZE.release())  # also if it was cancelled
    return await asyncio.wrap_future(auftrag)


async def _bild_empfangen(request: Request) -> bytes:
    roh = bytearray()
    try:
        async for stueck in request.stream():
            roh += stueck
            if len(roh) > MAX_ROH_BYTES:
                raise _bild_abgelehnt("zu_gross")
    except ClientDisconnect as error:  # nobody reads this answer, but it is no failure of ours
        raise ApiError(
            status.HTTP_400_BAD_REQUEST, "invalid_request", "Das Hochladen wurde abgebrochen"
        ) from error
    return bytes(roh)


def _bild_aufnehmen(course_id: str, roh: bytes) -> dict[str, Any]:
    try:
        bild = aufnehmen(roh)
    except BildAbgelehnt as error:
        raise _bild_abgelehnt(error.code) from error
    try:
        beleg = beleg_ausstellen(course_id, bild)
    except RuntimeError as error:
        raise _nicht_eingerichtet(error) from error
    antwort = {
        "url": _bildadresse(f"/lernsequenz-medien/{bild.name}"), "width": bild.breite, "height": bild.hoehe,
        "beleg": beleg,
    }
    ordner = _media_root()
    ordner.mkdir(parents=True, exist_ok=True)
    _neu_ablegen(bild.daten, ordner / bild.name)
    return antwort


@seiten_router.post("/nachrichten", status_code=status.HTTP_201_CREATED)
def nachricht_senden(course_id: str, body: NachrichtSenden, person: Person) -> dict[str, str]:
    if not body.text.strip() and not body.bilder:
        raise ApiError(_UNPROCESSABLE, "invalid_request", "Eine Nachricht braucht Text oder ein Bild")
    _kurs_pruefen(course_id)
    task_id = str(body.task_id) if body.task_id else None
    if task_id is not None:
        aufgabe_im_kurs(_runtime().session_factory, task_id, course_id)
    if body.bilder and not body.rechte:
        raise ApiError(_UNPROCESSABLE, "rechte_fehlen", "Die Rechte an den Bildern sind nicht bestätigt")
    store = _gespraech()
    with _fehler():
        # Before the receipts: they expire, a message that arrived does not.
        runde = store.schon_gesendet(course_id, str(body.id))
    if runde is None:
        bilder = bilder_annehmen(course_id, body.bilder)
        with _fehler():
            runde = store.nachricht_senden(
                course_id, nachricht_id=str(body.id), person_ref=person, text=body.text,
                task_id=task_id, bilder=bilder,
            )
    return {"runde_id": runde["id"]}


@seiten_router.post("/bildwahl", status_code=status.HTTP_201_CREATED)
def bild_waehlen(course_id: str, body: BildWaehlen, person: Person) -> dict[str, str]:
    with _fehler():
        runde = _gespraech().bild_waehlen(
            course_id, nachricht_id=str(body.id), auswahl_id=str(body.auswahl_id),
            nummer=body.nummer, person_ref=person,
        )
    return {"runde_id": runde["id"]}


@seiten_router.post("/runden/{runde_id}/nochmal", status_code=status.HTTP_201_CREATED)
def nochmal(
    course_id: str, runde_id: str, person: Person, body: Leer | None = None
) -> dict[str, str]:
    with _fehler():
        runde = _gespraech().nochmal(course_id, runde_id, person_ref=person)
    return {"runde_id": runde["id"]}


@seiten_router.post("/runden/{runde_id}/stopp")
def stoppen(course_id: str, runde_id: str, body: Leer | None = None) -> dict[str, Any]:
    _kurs_pruefen(course_id)
    with _fehler():
        _gespraech().stoppen(course_id, runde_id)
    return {}


@seiten_router.delete("")
def leeren(course_id: str) -> dict[str, Any]:
    with _fehler():
        _gespraech().leeren(course_id)
    return {}


# the worker


@arbeiter_router.post("/holen")
def holen(body: Holen) -> dict[str, Any]:
    """Report the state of the worker and fetch the next round, if there is one."""
    store = _gespraech()
    try:
        store.arbeiter_melden(body.zustand, body.weiter_ab)
    except IntegrityError:  # the very first report, and another one was faster
        store.arbeiter_melden(body.zustand, body.weiter_ab)
    runde = store.holen(nur_ohne_modell=body.nur_ohne_modell)
    if runde is None:
        return {"runde": None}
    try:
        eingabe = _eingabe(store, runde["course_id"], runde["id"])
    except Exception as error:  # whatever it was: the round must not hang until it counts as silent
        # Only the kind of error: its text may quote the conversation.
        logger.error("Eingabe der Runde %s nicht lesbar: %s", runde["id"], type(error).__name__)
        with suppress(RundeBeendet):  # ended meanwhile
            store.abschliessen(
                RundenBezug(runde["id"], runde["marke"]), state="fehler", fehler="modell_fehler", text=""
            )
        return {"runde": None}  # the worker asks again soon and then gets the next one
    return {"runde": {
        **{k: runde[k] for k in ("id", "marke", "art", "course_id", "auftrag")}, "eingabe": eingabe,
    }}


def _eingabe(store: GespraechStore, course_id: str, runde_id: str) -> dict[str, Any]:
    """All the agent is told at the start of a round."""
    gelesen = store.eingabe_lesen(runde_id, anzahl=VERLAUF_NACHRICHTEN)
    inhalt = _inhalt(course_id)
    return {
        "kurs": kursstand(inhalt, quellen=quellen_lesen(_runtime().session_factory, inhalt)),
        "aufgabe": _gewaehlte_aufgabe(inhalt, gelesen["task_id"]),
        "nachricht": gelesen["text"],
        "bilder": [
            {"nummer": n, **{k: b[k] for k in ("image", "width", "height", "titel")}}
            for n, b in enumerate(gelesen["bilder"], start=1)
        ],
        "verlauf": _gekuerzt([_fuer_den_agenten(n) for n in gelesen["davor"]]),
    }


def _gewaehlte_aufgabe(inhalt: dict[str, Any], task_id: str | None) -> dict[str, Any] | None:
    """`fassung` is the number of the newest version."""
    aufgabe = next((a for a in inhalt["aufgaben"] if a["task_id"] == task_id), None)
    if aufgabe is None:
        return None
    sichtbar = [a["task_id"] for a in inhalt["aufgaben"] if not a["deleted"]]
    return {
        "task_id": task_id, "nummer": None if aufgabe["deleted"] else sichtbar.index(task_id) + 1,
        "titel": aufgaben_titel(aufgabe), "geloescht": aufgabe["deleted"],
        "fassung": aufgabe["neueste_fassung"],
    }


def _fuer_den_agenten(nachricht: dict[str, Any]) -> dict[str, Any]:
    """Titles of offered pictures are text of strangers: one short line, unlike on the page."""
    kurz = {k: v for k, v in nachricht.items() if k not in ("id", "created_at", "runde", "bildwahl")}
    if kurz["art"] == "mensch":
        if nachricht["bildwahl"]:
            kurz["text"] = kurze_zeile(kurz["text"])
        kurz["bilder"] = [b["titel"] for b in kurz["bilder"]]
        kurz["zustand"] = nachricht["runde"]["state"]
        kurz["aenderungen"] = nachricht["runde"]["aenderungen"]
    elif kurz["art"] == "bildauswahl":
        kurz["treffer"] = [{"nummer": t["nummer"], "titel": kurze_zeile(t["titel"])} for t in kurz["treffer"]]
    return kurz


def _gekuerzt(nachrichten: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The newest messages that together stay within VERLAUF_ZEICHEN, counted as JSON."""
    rest = VERLAUF_ZEICHEN
    ab = len(nachrichten)
    for nachricht in reversed(nachrichten):
        rest -= len(json.dumps(nachricht, ensure_ascii=False))
        if rest < 0:
            break
        ab -= 1
    return nachrichten[ab:]


@arbeiter_router.post("/runden/{runde_id}/stand")
def stand(runde_id: str, body: Stand) -> dict[str, bool]:
    bezug = RundenBezug(runde_id, body.marke)
    return {"stopp": _gespraech().stand_melden(bezug, text=body.text, schritt=body.schritt)}


@arbeiter_router.post("/runden/{runde_id}/ende")
def ende(runde_id: str, body: Ende) -> dict[str, Any]:
    _gespraech().abschliessen(
        RundenBezug(runde_id, body.marke), state=body.state, text=body.text, fehler=body.fehler,
        weiter_ab=body.weiter_ab,
    )
    return {}


@arbeiter_router.post("/runden/{runde_id}/auswahl")
def auswahl(runde_id: str, body: Auswahl) -> dict[str, Any]:
    """Offer pictures for a task; the person chooses one on the page."""
    store = _gespraech()
    bezug = RundenBezug(runde_id, body.marke)
    kurs = store.laufende_runde(bezug).course_id
    aufgabe_im_kurs(_runtime().session_factory, body.task_id, kurs)
    store.auswahl_setzen(
        bezug, task_id=body.task_id, treffer=[t.model_dump() for t in body.treffer]
    )
    return {}
