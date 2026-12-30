"""Storage for the conversation with the course agent: messages, rounds and their changes.

A message of a person queues a round; a worker elsewhere fetches it (`holen`), reports while it
runs and ends it. `marke` is the secret of one run: whoever does not hold the current one can no
longer write in the name of the round.

Locks are always taken in the order round, task, course. Every new message is written while the
course row is locked, which also numbers it (`lfd`).
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any
from uuid import uuid4

from sqlalchemy import Row, case, delete, func, or_, select, true, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, aliased, sessionmaker

from spaces.learning.services.db.models import utc_now
from spaces.learning.services.werkstatt.gespraech_models import (
    GespraechAenderung,
    GespraechArbeiter,
    GespraechNachricht,
    GespraechRunde,
)
from spaces.learning.services.werkstatt.models import WerkstattKurs

STUMM_MAX = timedelta(seconds=120)
WARTEN_MAX = timedelta(hours=12)
PC_AUS_NACH = timedelta(seconds=45)
WARTENDE_MAX = 5

_ARBEITER = "pc"
_OFFEN = ("wartet", "laeuft")
_WIEDERHOLBAR = ("abgebrochen", "fehler", "gestoppt")
_BEENDET = ("fertig", *_WIEDERHOLBAR)
_TREFFER_FELDER = ("nummer", "titel", "urheber", "lizenz", "seite", "vorschau_url")


class RundeBeendet(Exception):
    """The round no longer runs or `marke` is not its current one; for a write also: it was stopped."""

    def __init__(self) -> None:
        super().__init__("runde_beendet")


@dataclass(frozen=True)
class RundenBezug:
    runde_id: str
    # None: background work of a round that has already ended; it is not checked.
    marke: str | None


@dataclass(frozen=True)
class RundenStand:
    course_id: str
    person_ref: str


def _utc(moment: datetime) -> datetime:
    # SQLite drops the zone: store UTC only, and read naive values back as UTC.
    return moment.astimezone(timezone.utc) if moment.tzinfo else moment.replace(tzinfo=timezone.utc)


def _iso(moment: datetime | None) -> str | None:
    return _utc(moment).isoformat() if moment else None


def _kurs_sperren(session: Session, course_id: str) -> None:
    gefunden = session.scalar(
        select(WerkstattKurs.course_id).where(WerkstattKurs.course_id == course_id).with_for_update()
    )
    if gefunden is None:
        raise LookupError("kurs_unbekannt")


def _nachricht_schreiben(session: Session, course_id: str, **werte: Any) -> GespraechNachricht:
    """The caller holds the lock of the course row."""
    hoechste = session.scalar(
        select(func.max(GespraechNachricht.lfd)).where(GespraechNachricht.course_id == course_id)
    )
    nachricht = GespraechNachricht(
        **{"id": str(uuid4()), **werte}, course_id=course_id, lfd=(hoechste or 0) + 1
    )
    session.add(nachricht)
    session.flush()
    return nachricht


def _runde_gesperrt(session: Session, runde_id: str) -> GespraechRunde | None:
    # populate_existing: a round this session has read before must show its state of now.
    return session.get(GespraechRunde, runde_id, with_for_update=True, populate_existing=True)


def _mit_marke(runde: GespraechRunde | None, bezug: RundenBezug) -> GespraechRunde:
    if runde is None or bezug.marke is None or runde.marke != bezug.marke:
        raise RundeBeendet
    return runde


def _nur_laufend(runde: GespraechRunde | None, bezug: RundenBezug) -> GespraechRunde:
    if _mit_marke(runde, bezug).state != "laeuft":
        raise RundeBeendet
    return runde


def _laufende(session: Session, bezug: RundenBezug) -> GespraechRunde:
    """The running round of `bezug`, its row locked."""
    return _nur_laufend(_runde_gesperrt(session, bezug.runde_id), bezug)


def runde_sperren(session: Session, bezug: RundenBezug) -> RundenStand:
    """First step of every write in the name of a running round, before any other lock."""
    runde = _laufende(session, bezug)
    if runde.stopp:
        raise RundeBeendet
    return RundenStand(course_id=runde.course_id, person_ref=runde.person_ref)


def aenderung_merken(
    session: Session, bezug: RundenBezug, *, course_id: str, art: str,
    task_id: str | None = None, fassung: int | None = None,
) -> None:
    """Record a change in the transaction that makes it; nothing if the round was emptied away.

    With `marke` the caller has locked the round (`runde_sperren`), which keeps `leeren` out.
    The caller may also hold tasks and the course.

    Without `marke` this locks the course itself for the same purpose. The caller may hold tasks and
    the course, but not the round: `leeren` deletes ended rounds while it holds the course. After
    the call it must not lock a task it does not hold yet, because the course comes last."""
    if bezug.marke is None:
        _kurs_sperren(session, course_id)
    runde = session.scalar(select(GespraechRunde.id).where(GespraechRunde.id == bezug.runde_id))
    if runde is None:
        return
    session.add(GespraechAenderung(
        course_id=course_id, runde_id=bezug.runde_id, art=art, task_id=task_id, fassung=fassung,
    ))
    session.flush()


def ausformuliert_schreiben(
    session: Session, *, course_id: str, task_id: str, fassung: int | None, fehler: str | None
) -> None:
    _kurs_sperren(session, course_id)
    _nachricht_schreiben(
        session, course_id, art="ausformuliert", task_id=task_id,
        daten={"fassung": fassung, "fehler": fehler},
    )


def _ablauf(runde: GespraechRunde, jetzt: datetime) -> tuple[str, str | None] | None:
    """(state, fehler) an open round ends with because of its silence or age, else None."""
    if runde.state == "laeuft":
        if jetzt - _utc(runde.gemeldet_at or runde.created_at) >= STUMM_MAX:
            return "abgebrochen", None
    elif runde.state == "wartet" and jetzt - _utc(runde.created_at) >= WARTEN_MAX:
        return "fehler", "zu_alt"
    return None


def _wahl_setzen(auswahl: GespraechNachricht, nummer: int) -> None:
    """The caller holds the lock of the course row."""
    if auswahl.daten["gewaehlt"] is not None:
        raise ValueError("schon_gewaehlt")
    auswahl.daten = {**auswahl.daten, "gewaehlt": nummer}


def _wahl_freigeben(session: Session, runde: GespraechRunde) -> None:
    """The caller ends this locked round without success: unless its picture was set all the same,
    the person may choose again. Rounds from before `auswahl_id` keep their choice."""
    auswahl_id = runde.auftrag.get("auswahl_id")
    if auswahl_id is None:
        return
    gesetzt = session.scalar(
        select(GespraechAenderung.id).where(GespraechAenderung.runde_id == runde.id).limit(1)
    )
    if gesetzt is not None:
        return
    _kurs_sperren(session, runde.course_id)
    auswahl = session.get_one(GespraechNachricht, auswahl_id)
    auswahl.daten = {**auswahl.daten, "gewaehlt": None}


def _beenden(
    session: Session, runde: GespraechRunde, *, state: str, fehler: str | None,
    weiter_ab: datetime | None, text: str, jetzt: datetime,
) -> None:
    """End a locked round; its last text that is not blank becomes a message of the agent."""
    runde.state = state
    runde.fehler = fehler
    runde.weiter_ab = _utc(weiter_ab) if weiter_ab else None
    runde.finished_at = jetzt
    if state != "fertig":
        _wahl_freigeben(session, runde)
    letzter = text if text.strip() else runde.zwischentext
    if letzter.strip():
        _kurs_sperren(session, runde.course_id)
        _nachricht_schreiben(
            session, runde.course_id, art="agent", text=letzter, runde_id=runde.id, created_at=jetzt,
        )


def _runde_kurz(runde: GespraechRunde) -> dict[str, Any]:
    return {
        "id": runde.id, "nachricht_id": runde.nachricht_id, "art": runde.art, "state": runde.state,
    }


def _nachricht_dict(
    n: GespraechNachricht, runde: GespraechRunde | None, aenderungen: list[dict[str, Any]]
) -> dict[str, Any]:
    kopf = {"id": n.id, "art": n.art, "created_at": _iso(n.created_at)}
    if n.art == "agent":
        return {**kopf, "text": n.text}
    if n.art == "ausformuliert":
        return {
            **kopf, "task_id": n.task_id, "fassung": n.daten["fassung"], "fehler": n.daten["fehler"],
        }
    if n.art == "bildauswahl":
        return {
            **kopf, "task_id": n.task_id, "gewaehlt": n.daten["gewaehlt"],
            "treffer": [{feld: t.get(feld) for feld in _TREFFER_FELDER} for t in n.daten["treffer"]],
        }
    return {
        **kopf, "text": n.text, "task_id": n.task_id,
        "bilder": [{"image": b["image"], "titel": b["titel"]} for b in n.daten["bilder"]],
        "runde": runde and {
            "id": runde.id, "state": runde.state, "fehler": runde.fehler,
            "weiter_ab": _iso(runde.weiter_ab), "aenderungen": aenderungen,
        },
    }


class GespraechStore:
    def __init__(
        self, session_factory: sessionmaker[Session], *, uhr: Callable[[], datetime] = utc_now
    ) -> None:
        self._sessions = session_factory
        self._uhr = uhr

    def _jetzt(self) -> datetime:
        return _utc(self._uhr())

    # the page

    def nachricht_senden(
        self, course_id: str, *, nachricht_id: str, person_ref: str, text: str,
        task_id: str | None, bilder: list[dict[str, Any]],
    ) -> dict[str, Any]:
        """Queue a message; one that is already there keeps its round (`id`, `state`, ...)."""
        with self._sessions.begin() as session:
            _kurs_sperren(session, course_id)
            schon = self._schon_gesendet(session, course_id, nachricht_id)
            if schon is not None:
                return schon
            jetzt = self._jetzt()
            nachricht = _nachricht_schreiben(
                session, course_id, id=nachricht_id, art="mensch", text=text, task_id=task_id,
                author_ref=person_ref, daten={"bilder": list(bilder)}, created_at=jetzt,
            )
            return self._runde_anlegen(
                session, nachricht, art="gespraech", auftrag={"task_id": task_id},
                person_ref=person_ref, jetzt=jetzt,
            )

    def schon_gesendet(self, course_id: str, nachricht_id: str) -> dict[str, Any] | None:
        """The round of a message that is already there."""
        with self._sessions() as session:
            return self._schon_gesendet(session, course_id, nachricht_id)

    def bild_waehlen(
        self, course_id: str, *, nachricht_id: str, auswahl_id: str, nummer: int, person_ref: str
    ) -> dict[str, Any]:
        with self._sessions.begin() as session:
            _kurs_sperren(session, course_id)
            schon = self._schon_gesendet(session, course_id, nachricht_id)
            if schon is not None:
                return schon
            auswahl = session.get(GespraechNachricht, auswahl_id)
            if auswahl is None or auswahl.course_id != course_id or auswahl.art != "bildauswahl":
                raise LookupError("auswahl_unbekannt")
            treffer = next((t for t in auswahl.daten["treffer"] if t["nummer"] == nummer), None)
            if treffer is None:
                raise LookupError("auswahl_unbekannt")
            _wahl_setzen(auswahl, nummer)
            jetzt = self._jetzt()
            nachricht = _nachricht_schreiben(
                session, course_id, id=nachricht_id, art="mensch",
                text=f"Bild {nummer}: {treffer['titel']}", task_id=auswahl.task_id,
                author_ref=person_ref, daten={"bilder": []}, created_at=jetzt,
            )
            return self._runde_anlegen(
                session, nachricht, art="bild_setzen",
                auftrag={
                    "task_id": auswahl.task_id, "datei": treffer["datei"], "auswahl_id": auswahl_id,
                    "nummer": nummer,
                },
                person_ref=person_ref, jetzt=jetzt,
            )

    def nochmal(self, course_id: str, runde_id: str, *, person_ref: str) -> dict[str, Any]:
        """A new round for the message of `runde_id`. What counts is the latest round of that
        message: an open one is returned as it is, a finished one cannot be repeated, nor can the
        choice of a picture once another one was chosen or it was set after all."""
        with self._sessions.begin() as session:
            _kurs_sperren(session, course_id)
            runde = session.get(GespraechRunde, runde_id)
            if runde is None or runde.course_id != course_id:
                raise LookupError("runde_unbekannt")
            nachricht = session.get_one(GespraechNachricht, runde.nachricht_id)
            letzte = session.get_one(GespraechRunde, nachricht.runde_id)
            if letzte.state in _OFFEN:
                return _runde_kurz(letzte)
            if letzte.state not in _WIEDERHOLBAR:
                raise ValueError("runde_nicht_wiederholbar")
            if (auswahl_id := letzte.auftrag.get("auswahl_id")) is not None:
                _wahl_setzen(
                    session.get_one(GespraechNachricht, auswahl_id), letzte.auftrag["nummer"]
                )
            return self._runde_anlegen(
                session, nachricht, art=letzte.art, auftrag=dict(letzte.auftrag),
                person_ref=person_ref, jetzt=self._jetzt(),
            )

    def _schon_gesendet(
        self, session: Session, course_id: str, nachricht_id: str
    ) -> dict[str, Any] | None:
        nachricht = session.get(GespraechNachricht, nachricht_id)
        if nachricht is None:
            return None
        if nachricht.course_id != course_id or nachricht.art != "mensch":
            raise LookupError("runde_unbekannt")
        return _runde_kurz(session.get_one(GespraechRunde, nachricht.runde_id))

    def _runde_anlegen(
        self, session: Session, nachricht: GespraechNachricht, *, art: str,
        auftrag: dict[str, Any], person_ref: str, jetzt: datetime,
    ) -> dict[str, Any]:
        wartende = session.scalar(
            select(func.count()).select_from(GespraechRunde)
            .where(GespraechRunde.course_id == nachricht.course_id, GespraechRunde.state == "wartet")
        )
        if (wartende or 0) >= WARTENDE_MAX:
            raise ValueError("zu_viele_wartend")
        runde = GespraechRunde(
            id=str(uuid4()), course_id=nachricht.course_id, nachricht_id=nachricht.id, art=art,
            auftrag=auftrag, person_ref=person_ref, state="wartet", created_at=jetzt,
        )
        session.add(runde)
        nachricht.runde_id = runde.id
        session.flush()
        return _runde_kurz(runde)

    def stoppen(self, course_id: str, runde_id: str) -> None:
        """A waiting round ends at once, a running one at its next report; an ended one stays."""
        with self._sessions.begin() as session:
            runde = _runde_gesperrt(session, runde_id)
            if runde is None or runde.course_id != course_id:
                raise LookupError("runde_unbekannt")
            if runde.state == "wartet":
                _beenden(
                    session, runde, state="gestoppt", fehler=None, weiter_ab=None, text="",
                    jetzt=self._jetzt(),
                )
            elif runde.state == "laeuft":
                runde.stopp = True

    def leeren(self, course_id: str) -> None:
        with self._sessions.begin() as session:
            _kurs_sperren(session, course_id)
            offen = session.scalar(
                select(GespraechRunde.id)
                .where(GespraechRunde.course_id == course_id, GespraechRunde.state.in_(_OFFEN))
                .limit(1)
            )
            if offen is not None:
                raise ValueError("runde_offen")
            for modell in (GespraechAenderung, GespraechNachricht, GespraechRunde):
                session.execute(delete(modell).where(modell.course_id == course_id))

    def bild_angehaengt(self, course_id: str, *, image: str, width: int, height: int) -> bool:
        """Whether exactly this picture is attached to a message of a person in this course."""
        gesucht = (image, width, height)
        with self._sessions() as session:
            return any(
                (b["image"], b["width"], b["height"]) == gesucht
                for daten in session.scalars(
                    select(GespraechNachricht.daten)
                    .where(GespraechNachricht.course_id == course_id, GespraechNachricht.art == "mensch")
                )
                for b in daten.get("bilder", ())
            )

    def lauf(self, course_id: str) -> dict[str, Any]:
        offen = self._offene_runden(course_id)
        with self._sessions() as session:
            return self._kopf(session, course_id, offen)

    def verlauf(self, course_id: str, *, anzahl: int = 100) -> dict[str, Any]:
        """The newest `anzahl` messages, oldest first; `aeltere`: there are more before them."""
        offen = self._offene_runden(course_id)
        with self._sessions() as session:
            # Before the messages: a `version` older than them only costs one more reload, a newer
            # one would hide a message from the page.
            kopf = self._kopf(session, course_id, offen)
            zeilen = session.execute(
                select(GespraechNachricht, GespraechRunde)
                .outerjoin(GespraechRunde, GespraechRunde.id == GespraechNachricht.runde_id)
                .where(GespraechNachricht.course_id == course_id)
                .order_by(GespraechNachricht.lfd.desc())
                .limit(anzahl + 1)
            ).all()
            gezeigt = zeilen[:anzahl][::-1]
            return {
                **kopf, "aeltere": len(zeilen) > anzahl,
                "nachrichten": self._nachrichten(session, course_id, gezeigt),
            }

    def _nachrichten(
        self, session: Session, course_id: str,
        zeilen: Sequence[Row[tuple[GespraechNachricht, GespraechRunde]]],
    ) -> list[dict[str, Any]]:
        # Of all rounds of a message: what an aborted one changed stays visible after a repeat.
        aenderungen: dict[str, list[dict[str, Any]]] = {
            n.id: [] for n, _ in zeilen if n.art == "mensch"
        }
        for nachricht_id, a in session.execute(
            select(GespraechRunde.nachricht_id, GespraechAenderung)
            .join(GespraechRunde, GespraechRunde.id == GespraechAenderung.runde_id)
            .where(GespraechAenderung.course_id == course_id,
                   GespraechRunde.nachricht_id.in_(list(aenderungen)))
            .order_by(GespraechAenderung.id)
        ):
            aenderungen[nachricht_id].append(
                {"art": a.art, "task_id": a.task_id, "fassung": a.fassung}
            )
        return [_nachricht_dict(n, r, aenderungen.get(n.id, [])) for n, r in zeilen]

    def _kopf(
        self, session: Session, course_id: str, offen: list[GespraechRunde]
    ) -> dict[str, Any]:
        """`agent`, `runde` and `version` in one query."""
        neueste = (
            select(GespraechNachricht.id)
            .where(GespraechNachricht.course_id == course_id)
            .order_by(GespraechNachricht.lfd.desc())
            .limit(1)
            .scalar_subquery()
        )
        aenderungen = (
            select(func.count()).select_from(GespraechAenderung)
            .where(GespraechAenderung.course_id == course_id)
            .scalar_subquery()
        )
        # A round only ever moves wartet -> laeuft -> ended, so every new round and every change of
        # state raises one of these two sums and none ever falls while messages exist.
        runden = (
            select(
                func.count().label("zahl"),
                func.coalesce(func.sum(case(
                    (GespraechRunde.state == "wartet", 0), (GespraechRunde.state == "laeuft", 1),
                    else_=2,
                )), 0).label("schritte"),
            )
            .where(GespraechRunde.course_id == course_id)
            .subquery()
        )
        zeile = session.execute(
            select(
                neueste.label("neueste"), aenderungen.label("aenderungen"), runden.c.zahl,
                runden.c.schritte, GespraechArbeiter.zustand, GespraechArbeiter.weiter_ab,
                GespraechArbeiter.gesehen_at,
            )
            .select_from(WerkstattKurs)
            .join(runden, true())
            .outerjoin(GespraechArbeiter, GespraechArbeiter.name == _ARBEITER)
            .where(WerkstattKurs.course_id == course_id)
        ).first()
        if zeile is None:
            raise LookupError("kurs_unbekannt")
        if zeile.gesehen_at is None or self._jetzt() - _utc(zeile.gesehen_at) >= PC_AUS_NACH:
            agent = {"zustand": "pc_aus", "weiter_ab": None}
        else:
            agent = {"zustand": zeile.zustand, "weiter_ab": _iso(zeile.weiter_ab)}
        stand = f"{zeile.neueste}|{zeile.aenderungen}|{zeile.zahl}|{zeile.schritte}"
        oben = next((r for r in offen if r.state == "laeuft"), offen[0] if offen else None)
        return {
            "agent": agent,
            "runde": oben and {
                "id": oben.id, "state": oben.state, "text": oben.zwischentext,
                "schritt": oben.schritt, "stopp": oben.stopp,
                "wartende": sum(r.state == "wartet" for r in offen),
            },
            "version": hashlib.sha256(stand.encode()).hexdigest()[:32],
        }

    # the worker

    def arbeiter_melden(self, zustand: str, weiter_ab: datetime | None) -> None:
        werte = {
            "zustand": zustand, "weiter_ab": _utc(weiter_ab) if weiter_ab else None,
            "gesehen_at": self._jetzt(),
        }
        with self._sessions.begin() as session:
            bekannt = session.execute(
                update(GespraechArbeiter).where(GespraechArbeiter.name == _ARBEITER).values(**werte)
            ).rowcount
            if not bekannt:
                session.add(GespraechArbeiter(name=_ARBEITER, **werte))

    def holen(self, *, nur_ohne_modell: bool = False) -> dict[str, Any] | None:
        """Claim the oldest waiting round of a course without a running one, with a new `marke`.

        The guarded UPDATE lets only one caller win a round, the partial unique index only one round
        per course; whoever loses either tries the next one in a new transaction."""
        self._offene_runden(None)
        laufend = aliased(GespraechRunde)
        wartend = (
            select(GespraechRunde.id)
            .join(GespraechNachricht, GespraechNachricht.id == GespraechRunde.nachricht_id)
            .where(
                GespraechRunde.state == "wartet",
                ~select(laufend.id)
                .where(laufend.course_id == GespraechRunde.course_id, laufend.state == "laeuft")
                .exists(),
            )
            .order_by(GespraechRunde.created_at, GespraechNachricht.lfd, GespraechRunde.id)
            .limit(1)
        )
        if nur_ohne_modell:
            wartend = wartend.where(GespraechRunde.art == "bild_setzen")
        while True:
            try:
                with self._sessions.begin() as session:
                    kandidat = session.scalar(wartend)
                    if kandidat is None:
                        return None
                    jetzt = self._jetzt()
                    geholt = session.execute(
                        update(GespraechRunde)
                        .where(GespraechRunde.id == kandidat, GespraechRunde.state == "wartet")
                        .values(state="laeuft", marke=secrets.token_hex(32), started_at=jetzt,
                                gemeldet_at=jetzt)
                    ).rowcount
                    if geholt == 1:
                        runde = session.get_one(GespraechRunde, kandidat)
                        return {
                            "id": runde.id, "marke": runde.marke, "art": runde.art,
                            "course_id": runde.course_id, "nachricht_id": runde.nachricht_id,
                            "auftrag": dict(runde.auftrag),
                        }
            except IntegrityError:
                continue

    def eingabe_lesen(self, runde_id: str, *, anzahl: int) -> dict[str, Any]:
        """What a round is about: its message (`text`, `task_id`, `bilder` as they were sent) and
        `davor`, the newest `anzahl` other messages, oldest first. Messages that still wait for
        their round are left out; an answer given since the message was sent is not. `bildwahl`: the
        message was written here, from the title of the chosen picture."""
        with self._sessions() as session:
            runde = session.get_one(GespraechRunde, runde_id)
            nachricht = session.get_one(GespraechNachricht, runde.nachricht_id)
            zeilen = session.execute(
                select(GespraechNachricht, GespraechRunde)
                .outerjoin(GespraechRunde, GespraechRunde.id == GespraechNachricht.runde_id)
                .where(
                    GespraechNachricht.course_id == runde.course_id,
                    GespraechNachricht.id != nachricht.id,
                    or_(GespraechNachricht.art != "mensch", GespraechRunde.state != "wartet"),
                )
                .order_by(GespraechNachricht.lfd.desc())
                .limit(anzahl)
            ).all()[::-1]
            davor = self._nachrichten(session, runde.course_id, zeilen)
            return {
                "text": nachricht.text, "task_id": nachricht.task_id,
                "bilder": list(nachricht.daten["bilder"]),
                "davor": [
                    {**kurz, "bildwahl": n.art == "mensch" and r is not None and r.art == "bild_setzen"}
                    for kurz, (n, r) in zip(davor, zeilen)
                ],
            }

    def laufende_runde(
        self, bezug: RundenBezug, *, auch_gestoppt: bool = False, auch_beendet: bool = False
    ) -> RundenStand:
        """Course and person of a running round, read without a lock: a check before a request goes
        on. Every write checks again under the lock (`runde_sperren`). `auch_beendet`: the round may
        have ended, but `marke` has to be its own."""
        with self._sessions() as session:
            gelesen = session.get(GespraechRunde, bezug.runde_id)
            runde = _mit_marke(gelesen, bezug) if auch_beendet else _nur_laufend(gelesen, bezug)
            if runde.stopp and not auch_gestoppt:
                raise RundeBeendet
            return RundenStand(course_id=runde.course_id, person_ref=runde.person_ref)

    def stand_melden(self, bezug: RundenBezug, *, text: str, schritt: str | None) -> bool:
        """Report progress; True: the round was stopped, the worker should end it."""
        with self._sessions.begin() as session:
            runde = _laufende(session, bezug)
            jetzt = self._jetzt()
            if text.strip():
                runde.zwischentext = text
            runde.schritt = schritt
            runde.gemeldet_at = jetzt
            session.execute(
                update(GespraechArbeiter)
                .where(GespraechArbeiter.name == _ARBEITER)
                .values(gesehen_at=jetzt)
            )
            return runde.stopp

    def abschliessen(
        self, bezug: RundenBezug, *, state: str, text: str, fehler: str | None = None,
        weiter_ab: datetime | None = None,
    ) -> None:
        """End the round; the same report a second time changes nothing. A stopped round is stored
        as `gestoppt`, whatever is reported."""
        if state not in _BEENDET:
            raise ValueError("state_ungueltig")
        with self._sessions.begin() as session:
            runde = _mit_marke(_runde_gesperrt(session, bezug.runde_id), bezug)
            if runde.state != "laeuft":
                return
            if runde.stopp:
                state, fehler, weiter_ab = "gestoppt", None, None
            _beenden(
                session, runde, state=state, fehler=fehler, weiter_ab=weiter_ab, text=text,
                jetzt=self._jetzt(),
            )

    def auswahl_setzen(
        self, bezug: RundenBezug, *, task_id: str, treffer: list[dict[str, Any]]
    ) -> None:
        with self._sessions.begin() as session:
            course_id = runde_sperren(session, bezug).course_id
            _kurs_sperren(session, course_id)
            _nachricht_schreiben(
                session, course_id, art="bildauswahl", task_id=task_id, runde_id=bezug.runde_id,
                daten={"treffer": list(treffer), "gewaehlt": None}, created_at=self._jetzt(),
            )

    # rounds nobody ends any more

    def _offene_runden(self, course_id: str | None) -> list[GespraechRunde]:
        """Open rounds (of all courses with None), next to run first. Silent and overaged ones are
        ended before."""
        offen = self._offene_lesen(course_id)
        jetzt = self._jetzt()
        abgelaufen = [r.id for r in offen if _ablauf(r, jetzt)]
        if not abgelaufen:
            return offen
        for runde_id in abgelaufen:
            self._abgelaufene_beenden(runde_id, jetzt)
        return self._offene_lesen(course_id)

    def _offene_lesen(self, course_id: str | None) -> list[GespraechRunde]:
        abfrage = (
            select(GespraechRunde)
            .join(GespraechNachricht, GespraechNachricht.id == GespraechRunde.nachricht_id)
            .where(GespraechRunde.state.in_(_OFFEN))
            .order_by(GespraechRunde.created_at, GespraechNachricht.lfd)
        )
        if course_id is not None:
            abfrage = abfrage.where(GespraechRunde.course_id == course_id)
        with self._sessions() as session:
            return list(session.scalars(abfrage))

    def _abgelaufene_beenden(self, runde_id: str, jetzt: datetime) -> None:
        with self._sessions.begin() as session:
            # Read again under the lock: it may have reported or ended in the meantime.
            runde = _runde_gesperrt(session, runde_id)
            ablauf = _ablauf(runde, jetzt) if runde else None
            if runde is None or ablauf is None:
                return
            state, fehler = ablauf
            runde.marke = None
            _beenden(session, runde, state=state, fehler=fehler, weiter_ab=None, text="", jetzt=jetzt)
