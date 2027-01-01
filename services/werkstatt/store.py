"""Storage for the Werkstatt: courses, tasks and their numbered versions (Fassungen).

A task keeps its id for good; every change is a new Fassung. Writing a Fassung checks the
base against the newest number inside the same transaction, so two authors cannot both
silently win.

Writes to tasks and courses lock the rows before they compare anything, always in the order round,
task, course; several tasks in the order of `task_id`. A write that moves tasks (`position`) locks
all tasks of the course. The end of a job locks the job before the course. With `runde` the write is
refused once the round has ended or was stopped, and what it changed is recorded in the same
transaction.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from sqlalchemy import func, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from spaces.learning.services.db.models import utc_now
from spaces.learning.services.evaluation.code_tests import regeln_lesen
from spaces.learning.services.werkstatt.gespraech import (
    RundenBezug,
    aenderung_merken,
    ausformuliert_schreiben,
    runde_sperren,
)
from spaces.learning.services.werkstatt.models import (
    WerkstattAuftrag,
    WerkstattAufgabe,
    WerkstattFassung,
    WerkstattFreigabe,
    WerkstattKurs,
)

if TYPE_CHECKING:
    from spaces.learning.services.werkstatt.inhalt import Fach
    from spaces.learning.services.werkstatt.pruefung import Befund

logger = logging.getLogger(__name__)

# Default of what a caller may say it has seen (`based_on`, `erwartet`, ...): it did not look.
EGAL: Any = object()

_OFFEN = ("queued", "running")
# In the `input` of a job, but only for the worker (`naechster_auftrag`).
_NUR_FUER_DEN_ARBEITER = ("runde_id", "person_ref")


class WerkstattKonflikt(Exception):
    """The base of a write is stale; `neueste` is the newest Fassung."""

    def __init__(self, neueste: dict[str, Any]) -> None:
        super().__init__("fassung_veraltet")
        self.neueste = neueste


class ReihenfolgeKonflikt(Exception):
    """The order a write builds on is stale; `aktuelle` is the stored one."""

    def __init__(self, aktuelle: list[str]) -> None:
        super().__init__("reihenfolge_veraltet")
        self.aktuelle = aktuelle


def _iso(moment: datetime) -> str:
    # SQLite hands timestamps back naive; they were written in UTC.
    return (moment if moment.tzinfo else moment.replace(tzinfo=timezone.utc)).isoformat()


def _fassung_dict(f: WerkstattFassung) -> dict[str, Any]:
    return {
        "id": f.id, "task_id": f.task_id, "number": f.number, "based_on": f.based_on,
        "author_ref": f.author_ref, "reason": f.reason, "art": f.art,
        "content": dict(f.content), "findings": list(f.findings), "created_at": _iso(f.created_at),
    }


def _aufgabe_dict(a: WerkstattAufgabe, neueste: int | None = None) -> dict[str, Any]:
    return {
        "task_id": a.task_id, "course_id": a.course_id, "chapter_title": a.chapter_title,
        "position": a.position, "summary": a.summary, "deleted": a.deleted,
        "herkunft_key": a.herkunft_key, "lektion_herkunft_key": a.lektion_herkunft_key,
        "neueste_fassung": neueste, "created_at": _iso(a.created_at),
    }


def _kurs_dict(k: WerkstattKurs) -> dict[str, Any]:
    return {
        "course_id": k.course_id, "title": k.title, "audience": k.audience,
        "default_kind": k.default_kind, "outcomes": list(k.outcomes),
        "source_provenance": list(k.source_provenance), "owner_ref": k.owner_ref,
        "fach": k.fach, "code_regeln": regeln_lesen(k.code_regeln),
        "created_at": _iso(k.created_at), "updated_at": _iso(k.updated_at),
    }


def _freigabe_dict(f: WerkstattFreigabe) -> dict[str, Any]:
    return {
        "id": f.id, "course_id": f.course_id, "nummer": f.nummer, "zustand": f.zustand,
        "manifest": list(f.manifest), "vergleich": dict(f.vergleich), "befunde": list(f.befunde),
        "learnhouse_revision_vorher": f.learnhouse_revision_vorher,
        "learnhouse_revision": f.learnhouse_revision, "approval_ref": f.approval_ref,
        "angefordert_von": f.angefordert_von, "created_at": _iso(f.created_at),
        "freigegeben_at": _iso(f.freigegeben_at) if f.freigegeben_at else None,
    }


def _newest(session: Session, task_id: str) -> WerkstattFassung | None:
    return session.scalars(
        select(WerkstattFassung)
        .where(WerkstattFassung.task_id == task_id)
        .order_by(WerkstattFassung.number.desc())
        .limit(1)
    ).first()


def _runde_pruefen(session: Session, runde: RundenBezug | None) -> None:
    """First step of a write. Background work (no `marke`) goes on after its round has ended."""
    if runde is not None and runde.marke is not None:
        runde_sperren(session, runde)


def _aufgabe_gesperrt(session: Session, task_id: str) -> WerkstattAufgabe:
    aufgabe = session.get(WerkstattAufgabe, task_id, with_for_update=True, populate_existing=True)
    if aufgabe is None:
        raise LookupError("aufgabe_unbekannt")
    return aufgabe


def _kurs_gesperrt(session: Session, course_id: str) -> WerkstattKurs:
    kurs = session.get(WerkstattKurs, course_id, with_for_update=True, populate_existing=True)
    if kurs is None:
        raise LookupError("kurs_unbekannt")
    return kurs


def _frei_vom_bau(session: Session, task_id: str) -> None:
    """Raises while the task, locked by the caller, waits to be written out or is being written."""
    offen = session.scalars(
        select(WerkstattAuftrag.id)
        .where(WerkstattAuftrag.task_id == task_id, WerkstattAuftrag.kind == "ausformulieren",
               WerkstattAuftrag.state.in_(_OFFEN))
        .limit(1)
    ).first()
    if offen is not None:
        raise ValueError("wird_gebaut")


def _basis_pruefen(newest: WerkstattFassung | None, based_on: int | None) -> None:
    if (newest.number if newest else None) != based_on:
        # Without a version there is nothing newer to show: an empty dict says so.
        raise WerkstattKonflikt(_fassung_dict(newest) if newest else {})


class WerkstattStore:
    def __init__(self, session_factory: sessionmaker[Session]) -> None:
        self._sessions = session_factory

    @contextmanager
    def _aufgaben_verschieben(
        self, course_id: str, runde: RundenBezug | None = None
    ) -> Iterator[tuple[Session, WerkstattKurs]]:
        """A transaction that may move tasks: the round, all tasks of the course and the course are
        locked. Background work holds its task when it asks for the course, so locking a task only
        after the course could deadlock."""
        while True:
            with self._sessions.begin() as session:
                _runde_pruefen(session, runde)
                aufgaben = select(WerkstattAufgabe.task_id).where(
                    WerkstattAufgabe.course_id == course_id
                )
                gesperrt = set(session.scalars(
                    aufgaben.order_by(WerkstattAufgabe.task_id).with_for_update()
                ))
                kurs = _kurs_gesperrt(session, course_id)
                # No task can be added from here on. One added between the two locks is not locked:
                # let go of everything and start again.
                if gesperrt.issuperset(session.scalars(aufgaben)):
                    yield session, kurs
                    return

    # courses

    def kurs_anlegen(
        self, course_id: str, *, title: str, audience: str, default_kind: str,
        outcomes: list[str], source_provenance: list[dict[str, Any]], owner_ref: str,
        fach: str = "terminal",
    ) -> dict[str, Any]:
        with self._sessions.begin() as session:
            if session.get(WerkstattKurs, course_id) is not None:
                raise ValueError("kurs_existiert")
            kurs = WerkstattKurs(
                course_id=course_id, title=title, audience=audience, default_kind=default_kind,
                outcomes=list(outcomes), source_provenance=list(source_provenance),
                owner_ref=owner_ref, fach=fach,
            )
            session.add(kurs)
            session.flush()
            return _kurs_dict(kurs)

    def kurs(self, course_id: str) -> dict[str, Any]:
        with self._sessions() as session:
            kurs = session.get(WerkstattKurs, course_id)
            if kurs is None:
                raise LookupError("kurs_unbekannt")
            newest = dict(
                session.execute(
                    select(WerkstattFassung.task_id, func.max(WerkstattFassung.number))
                    .join(WerkstattAufgabe, WerkstattAufgabe.task_id == WerkstattFassung.task_id)
                    .where(WerkstattAufgabe.course_id == course_id)
                    .group_by(WerkstattFassung.task_id)
                ).all()
            )
            aufgaben = session.scalars(
                select(WerkstattAufgabe)
                .where(WerkstattAufgabe.course_id == course_id, WerkstattAufgabe.deleted.is_(False))
                .order_by(WerkstattAufgabe.position, WerkstattAufgabe.created_at)
            ).all()
            result = _kurs_dict(kurs)
            result["aufgaben"] = [_aufgabe_dict(a, newest.get(a.task_id)) for a in aufgaben]
            return result

    def kursinhalt(self, course_id: str) -> dict[str, Any]:
        """The whole course in a fixed number of queries: `aufgaben` in course order, deleted ones
        included, each with all its `fassungen` (oldest first), and `auftraege` (oldest first;
        `kind`, `task_id`, `state`): every open job plus the latest one per kind and task."""
        with self._sessions() as session:
            kurs = session.get(WerkstattKurs, course_id)
            if kurs is None:
                raise LookupError("kurs_unbekannt")
            # Jobs first: a job stores its result before it ends, so one that ends between these
            # queries still shows as open, never as ended without its result.
            # Not whole rows: a finished job's result repeats a whole version.
            alle_auftraege = (
                select(
                    WerkstattAuftrag.id, WerkstattAuftrag.kind, WerkstattAuftrag.task_id,
                    WerkstattAuftrag.state, WerkstattAuftrag.created_at,
                    func.row_number().over(
                        partition_by=(WerkstattAuftrag.kind, WerkstattAuftrag.task_id),
                        order_by=(WerkstattAuftrag.created_at.desc(), WerkstattAuftrag.id.desc()),
                    ).label("rang"),
                )
                .where(WerkstattAuftrag.course_id == course_id)
                .subquery()
            )
            auftraege = session.execute(
                select(alle_auftraege.c.kind, alle_auftraege.c.task_id, alle_auftraege.c.state)
                .where(or_(alle_auftraege.c.rang == 1,
                           alle_auftraege.c.state.in_(("queued", "running"))))
                .order_by(alle_auftraege.c.created_at, alle_auftraege.c.id)
            ).mappings().all()
            aufgaben = session.scalars(
                select(WerkstattAufgabe)
                .where(WerkstattAufgabe.course_id == course_id)
                .order_by(WerkstattAufgabe.position, WerkstattAufgabe.created_at)
            ).all()
            fassungen: dict[str, list[dict[str, Any]]] = {a.task_id: [] for a in aufgaben}
            for f in session.scalars(
                select(WerkstattFassung)
                .join(WerkstattAufgabe, WerkstattAufgabe.task_id == WerkstattFassung.task_id)
                .where(WerkstattAufgabe.course_id == course_id)
                .order_by(WerkstattFassung.task_id, WerkstattFassung.number)
            ):
                if f.task_id in fassungen:  # else: a task created since the query above
                    fassungen[f.task_id].append(_fassung_dict(f))
            result = _kurs_dict(kurs)
            result["aufgaben"] = []
            for a in aufgaben:
                alle = fassungen[a.task_id]
                neueste = alle[-1]["number"] if alle else None
                result["aufgaben"].append({**_aufgabe_dict(a, neueste), "fassungen": alle})
            result["auftraege"] = [dict(a) for a in auftraege]
            return result

    def vorhandene_kurse(self, course_ids: Sequence[str]) -> set[str]:
        with self._sessions() as session:
            return set(session.scalars(
                select(WerkstattKurs.course_id).where(WerkstattKurs.course_id.in_(course_ids))
            ))

    def kurs_aendern(
        self, course_id: str, *, title: str | None = None, default_kind: str | None = None,
        code_regeln: dict[str, Any] | None = None, fach: Fach | None = None,
        runde: RundenBezug | None = None,
    ) -> dict[str, Any]:
        """`code_regeln` replaces the whole rule list (only what differs from "mit_frage" is kept); it
        reaches learners with the next release, not before."""
        with self._sessions.begin() as session:
            _runde_pruefen(session, runde)
            kurs = _kurs_gesperrt(session, course_id)
            if runde is not None and title is not None and title != kurs.title:
                aenderung_merken(session, runde, course_id=course_id, art="titel")
            if code_regeln is not None:
                kurs.code_regeln = regeln_lesen(code_regeln)
            if title is not None:
                kurs.title = title
            if default_kind is not None:
                kurs.default_kind = default_kind
            if fach is not None:
                kurs.fach = fach
            kurs.updated_at = utc_now()
            session.flush()
            return _kurs_dict(kurs)

    def kurs_quellen_setzen(self, course_id: str, source_provenance: list[dict[str, Any]]) -> None:
        """Replace the pinned source revisions (the course follows the current source state)."""
        with self._sessions.begin() as session:
            kurs = session.get(WerkstattKurs, course_id)
            if kurs is None:
                raise LookupError("kurs_unbekannt")
            kurs.source_provenance = list(source_provenance)
            kurs.updated_at = utc_now()

    # tasks

    def aufgabe_anlegen(
        self, course_id: str, *, chapter_title: str, summary: str, position: int | None = None,
        runde: RundenBezug | None = None,
    ) -> dict[str, Any]:
        with self._aufgaben_verschieben(course_id, runde) as (session, _):
            aufgabe = self._aufgabe_einfuegen(session, course_id, chapter_title, summary, position)
            if runde is not None:
                aenderung_merken(
                    session, runde, course_id=course_id, art="angelegt", task_id=aufgabe["task_id"]
                )
            return aufgabe

    def grobentwurf_anwenden(
        self, course_id: str, *, title: str, default_kind: str, kapitel: list[dict[str, Any]]
    ) -> list[str]:
        """Apply a rough plan in ONE transaction: course title/kind plus all tasks, or nothing.

        kapitel is [{"title": str, "tasks": [{"summary": str}, ...]}, ...].
        """
        with self._aufgaben_verschieben(course_id) as (session, kurs):
            kurs.title = title
            kurs.default_kind = default_kind
            kurs.updated_at = utc_now()
            return [
                self._aufgabe_einfuegen(session, course_id, k["title"], t["summary"], None)["task_id"]
                for k in kapitel
                for t in k["tasks"]
            ]

    def uebernahme_anwenden(
        self, course_id: str, *, title: str, audience: str, default_kind: str,
        outcomes: list[str], source_provenance: list[dict[str, Any]], owner_ref: str,
        aufgaben: list[dict[str, Any]], author_ref: str, fach: Fach = "terminal",
    ) -> int:
        """Take over a published course in ONE transaction: course, tasks and Fassung 1, or nothing.

        aufgaben is [{"chapter_title": str, "summary": str, "content": dict, "findings": list}, ...] in order.
        """
        with self._sessions.begin() as session:
            if session.get(WerkstattKurs, course_id) is not None:
                raise ValueError("schon_uebernommen")
            session.add(WerkstattKurs(
                course_id=course_id, title=title, audience=audience, default_kind=default_kind,
                outcomes=list(outcomes), source_provenance=list(source_provenance),
                owner_ref=owner_ref, fach=fach,
            ))
            session.flush()
            for eintrag in aufgaben:
                aufgabe = self._aufgabe_einfuegen(
                    session, course_id, eintrag["chapter_title"], eintrag["summary"], None,
                    herkunft_key=eintrag.get("herkunft_key"),
                    lektion_herkunft_key=eintrag.get("lektion_herkunft_key"),
                )
                self._schreiben(
                    session, aufgabe["task_id"], content=eintrag["content"], based_on=None,
                    author_ref=author_ref, reason="Aus veröffentlichtem Kurs übernommen",
                    art="uebernommen", findings=list(eintrag.get("findings", [])),
                )
            return len(aufgaben)

    def _aufgabe_einfuegen(
        self, session: Session, course_id: str, chapter_title: str, summary: str,
        position: int | None, *, herkunft_key: str | None = None,
        lektion_herkunft_key: str | None = None,
    ) -> dict[str, Any]:
        if session.get(WerkstattKurs, course_id) is None:
            raise LookupError("kurs_unbekannt")
        alle = list(session.scalars(
            select(WerkstattAufgabe)
            .where(WerkstattAufgabe.course_id == course_id)
            .order_by(WerkstattAufgabe.position, WerkstattAufgabe.created_at)
        ))
        if position is None:
            # End of the chapter: after its last task, or at the end if the chapter is new.
            im_kapitel = [a.position for a in alle if a.chapter_title == chapter_title]
            position = max(im_kapitel) + 1 if im_kapitel else len(alle)
        position = max(0, min(position, len(alle)))
        for a in alle:
            if a.position >= position:
                a.position += 1
        aufgabe = WerkstattAufgabe(
            task_id=str(uuid4()), course_id=course_id, chapter_title=chapter_title,
            position=position, summary=summary, deleted=False,
            herkunft_key=herkunft_key, lektion_herkunft_key=lektion_herkunft_key,
        )
        session.add(aufgabe)
        session.flush()
        return _aufgabe_dict(aufgabe)

    def herkunft_setzen(
        self, zuordnung: dict[str, tuple[str | None, str | None]]
    ) -> int:
        """Fill EMPTY origin keys only: `{task_id: (herkunft_key, lektion_herkunft_key)}`.
        Returns the number of tasks that changed."""
        geaendert = 0
        with self._sessions.begin() as session:
            for task_id, (herkunft, lektion) in sorted(zuordnung.items()):
                aufgabe = session.get(
                    WerkstattAufgabe, task_id, with_for_update=True, populate_existing=True
                )
                if aufgabe is None:
                    continue
                neu = False
                if herkunft and not aufgabe.herkunft_key:
                    aufgabe.herkunft_key, neu = herkunft, True
                if lektion and not aufgabe.lektion_herkunft_key:
                    aufgabe.lektion_herkunft_key, neu = lektion, True
                geaendert += neu
        return geaendert

    def reihenfolge_setzen(
        self, course_id: str, task_ids: list[str], *, erwartet: list[str] = EGAL,
        runde: RundenBezug | None = None,
    ) -> None:
        """`erwartet` is the order the caller has seen; if another one is stored, that is a
        ReihenfolgeKonflikt."""
        with self._aufgaben_verschieben(course_id, runde) as (session, _):
            aufgaben = {
                a.task_id: a
                for a in session.scalars(
                    select(WerkstattAufgabe)
                    .where(WerkstattAufgabe.course_id == course_id, WerkstattAufgabe.deleted.is_(False))
                    .order_by(WerkstattAufgabe.position, WerkstattAufgabe.created_at)
                )
            }
            aktuelle = list(aufgaben)
            if erwartet is not EGAL and erwartet != aktuelle:
                raise ReihenfolgeKonflikt(aktuelle)
            if len(task_ids) != len(set(task_ids)) or set(task_ids) != set(aufgaben):
                raise ValueError("reihenfolge_unvollstaendig")
            for index, task_id in enumerate(task_ids):
                aufgaben[task_id].position = index
            if runde is not None and task_ids != aktuelle:
                aenderung_merken(session, runde, course_id=course_id, art="reihenfolge")

    # versions

    def fassung_anlegen(
        self, task_id: str, *, content: dict[str, Any], based_on: int | None, author_ref: str,
        reason: str, art: str, findings: list[dict[str, Any]], runde: RundenBezug | None = None,
    ) -> dict[str, Any]:
        """A running round must wait for an open job of the task: ValueError("wird_gebaut")."""
        with self._sessions.begin() as session:
            _runde_pruefen(session, runde)
            aufgabe = _aufgabe_gesperrt(session, task_id)
            if aufgabe.deleted:
                raise ValueError("aufgabe_geloescht")
            if runde is not None and runde.marke is not None:
                _frei_vom_bau(session, task_id)
            fassung = self._schreiben(
                session, task_id, content=content, based_on=based_on, author_ref=author_ref,
                reason=reason, art=art, findings=findings,
            )
            if runde is not None:
                aenderung_merken(
                    session, runde, course_id=aufgabe.course_id, art="fassung", task_id=task_id,
                    fassung=fassung["number"],
                )
            return fassung

    def _schreiben(
        self, session: Session, task_id: str, *, content: dict[str, Any], based_on: int | None,
        author_ref: str, reason: str, art: str, findings: list[dict[str, Any]],
    ) -> dict[str, Any]:
        newest = _newest(session, task_id)
        _basis_pruefen(newest, based_on)
        fassung = WerkstattFassung(
            id=str(uuid4()), task_id=task_id, number=(newest.number + 1) if newest else 1,
            based_on=based_on, author_ref=author_ref, reason=reason, art=art,
            content=dict(content), findings=list(findings),
        )
        session.add(fassung)
        session.flush()
        return _fassung_dict(fassung)

    def fassungen(self, task_id: str) -> list[dict[str, Any]]:
        with self._sessions() as session:
            return [
                _fassung_dict(f)
                for f in session.scalars(
                    select(WerkstattFassung)
                    .where(WerkstattFassung.task_id == task_id)
                    .order_by(WerkstattFassung.number)
                )
            ]

    def neueste(self, task_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            newest = _newest(session, task_id)
            return _fassung_dict(newest) if newest else None

    def zurueckholen(
        self, task_id: str, number: int | None, *, author_ref: str,
        findings: list[Befund], based_on: int | None = EGAL, erwartet_geloescht: bool = EGAL,
        runde: RundenBezug | None = None,
    ) -> dict[str, Any] | None:
        """Version `number` becomes the newest one again; a deleted task comes back with it.

        A mere idea has no version: `number=None` only undoes its deletion and returns None.
        With `based_on`, a newer version than that one is a conflict; with `erwartet_geloescht`,
        that the task was deleted or brought back meanwhile. While the task is waiting to be written
        out or being written: ValueError("wird_gebaut"), as that job builds on the version of now."""
        with self._sessions.begin() as session:
            _runde_pruefen(session, runde)
            aufgabe = _aufgabe_gesperrt(session, task_id)
            _frei_vom_bau(session, task_id)
            newest = _newest(session, task_id)
            if erwartet_geloescht is not EGAL and aufgabe.deleted != erwartet_geloescht:
                raise WerkstattKonflikt(_fassung_dict(newest) if newest else {})
            if number is None:
                if newest is not None:
                    raise ValueError("nummer_fehlt")
                if based_on is not EGAL and based_on is not None:
                    raise WerkstattKonflikt({})
                if runde is not None and aufgabe.deleted:
                    aenderung_merken(
                        session, runde, course_id=aufgabe.course_id, art="zurueckgeholt",
                        task_id=task_id,
                    )
                aufgabe.deleted = False
                return None
            alt = session.scalars(
                select(WerkstattFassung).where(
                    WerkstattFassung.task_id == task_id, WerkstattFassung.number == number
                )
            ).first()
            if alt is None:
                raise LookupError("fassung_unbekannt")
            assert newest is not None  # `alt` exists, so there is at least one version
            aufgabe.deleted = False
            fassung = self._schreiben(
                session, task_id, content=alt.content,
                based_on=newest.number if based_on is EGAL else based_on,
                author_ref=author_ref, reason=f"Fassung {number} zurückgeholt",
                art="zurueckgeholt", findings=findings,
            )
            if runde is not None:
                aenderung_merken(
                    session, runde, course_id=aufgabe.course_id, art="fassung", task_id=task_id,
                    fassung=fassung["number"],
                )
            return fassung

    def aufgabe_loeschen(
        self, task_id: str, *, author_ref: str, based_on: int | None = EGAL,
        runde: RundenBezug | None = None,
    ) -> None:
        # Deleting only hides the task; its Fassungen stay and it can be brought back.
        with self._sessions.begin() as session:
            _runde_pruefen(session, runde)
            aufgabe = _aufgabe_gesperrt(session, task_id)
            if based_on is not EGAL:
                _basis_pruefen(_newest(session, task_id), based_on)
            if runde is not None and not aufgabe.deleted:
                aenderung_merken(
                    session, runde, course_id=aufgabe.course_id, art="geloescht", task_id=task_id
                )
            aufgabe.deleted = True

    def aufgaben_alle(self, course_id: str) -> list[dict[str, Any]]:
        """All tasks of a course, deleted ones included, in course order."""
        with self._sessions() as session:
            return [
                _aufgabe_dict(a)
                for a in session.scalars(
                    select(WerkstattAufgabe)
                    .where(WerkstattAufgabe.course_id == course_id)
                    .order_by(WerkstattAufgabe.position, WerkstattAufgabe.created_at)
                )
            ]

    # releases (Freigaben)

    def freigabe_anlegen(
        self, course_id: str, *, manifest: list[dict[str, Any]], vergleich: dict[str, Any],
        befunde: list[dict[str, Any]], learnhouse_revision_vorher: int | None, autor: str,
    ) -> dict[str, Any]:
        """New request; an older open one of the course is discarded in the same transaction.

        Two requests at once can draw the same `nummer`; the unique key rejects the second,
        which is retried once with a fresh maximum."""
        for versuch in (1, 2):
            try:
                return self._freigabe_einfuegen(
                    course_id, manifest, vergleich, befunde, learnhouse_revision_vorher, autor
                )
            except IntegrityError:
                if versuch == 2:
                    raise ValueError("freigabe_gleichzeitig") from None
        raise AssertionError("unreachable")

    def _naechste_nummer(self, session: Session, course_id: str) -> int:
        hoechste = session.scalar(
            select(func.max(WerkstattFreigabe.nummer))
            .where(WerkstattFreigabe.course_id == course_id)
        )
        return (hoechste or 0) + 1

    def _freigabe_einfuegen(
        self, course_id: str, manifest: list[dict[str, Any]], vergleich: dict[str, Any],
        befunde: list[dict[str, Any]], learnhouse_revision_vorher: int | None, autor: str,
    ) -> dict[str, Any]:
        with self._sessions.begin() as session:
            if session.get(WerkstattKurs, course_id) is None:
                raise LookupError("kurs_unbekannt")
            session.execute(
                update(WerkstattFreigabe)
                .where(WerkstattFreigabe.course_id == course_id,
                       WerkstattFreigabe.zustand == "angefordert")
                .values(zustand="verworfen")
            )
            freigabe = WerkstattFreigabe(
                id=str(uuid4()), course_id=course_id,
                nummer=self._naechste_nummer(session, course_id), zustand="angefordert",
                manifest=list(manifest),  # type: ignore[arg-type]  # the column holds a JSON list
                vergleich=dict(vergleich), befunde=list(befunde),
                learnhouse_revision_vorher=learnhouse_revision_vorher, angefordert_von=autor,
            )
            session.add(freigabe)
            session.flush()
            return _freigabe_dict(freigabe)

    def freigabe(self, freigabe_id: str) -> dict[str, Any]:
        with self._sessions() as session:
            freigabe = session.get(WerkstattFreigabe, freigabe_id)
            if freigabe is None:
                raise LookupError("freigabe_unbekannt")
            return _freigabe_dict(freigabe)

    def freigabe_letzte_freigegebene(self, course_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            freigabe = session.scalars(
                select(WerkstattFreigabe)
                .where(WerkstattFreigabe.course_id == course_id,
                       WerkstattFreigabe.zustand == "freigegeben")
                .order_by(WerkstattFreigabe.nummer.desc())
                .limit(1)
            ).first()
            return _freigabe_dict(freigabe) if freigabe else None

    def freigaben_freigegeben(self, course_id: str) -> list[dict[str, Any]]:
        """All released ones of the course, newest first."""
        with self._sessions() as session:
            return [
                _freigabe_dict(f)
                for f in session.scalars(
                    select(WerkstattFreigabe)
                    .where(WerkstattFreigabe.course_id == course_id,
                           WerkstattFreigabe.zustand == "freigegeben")
                    .order_by(WerkstattFreigabe.nummer.desc())
                )
            ]

    def freigaben(self, course_id: str) -> list[dict[str, Any]]:
        """All requests of the course in any state, newest first."""
        with self._sessions() as session:
            return [
                _freigabe_dict(f)
                for f in session.scalars(
                    select(WerkstattFreigabe)
                    .where(WerkstattFreigabe.course_id == course_id)
                    .order_by(WerkstattFreigabe.nummer.desc())
                )
            ]

    def freigabe_offene(self, course_id: str) -> dict[str, Any] | None:
        with self._sessions() as session:
            freigabe = session.scalars(
                select(WerkstattFreigabe)
                .where(WerkstattFreigabe.course_id == course_id,
                       WerkstattFreigabe.zustand == "angefordert")
                .order_by(WerkstattFreigabe.nummer.desc())
                .limit(1)
            ).first()
            return _freigabe_dict(freigabe) if freigabe else None

    def freigabe_verwerfen(self, freigabe_id: str) -> None:
        with self._sessions.begin() as session:
            freigabe = session.get(WerkstattFreigabe, freigabe_id)
            if freigabe is None:
                raise LookupError("freigabe_unbekannt")
            if freigabe.zustand != "angefordert":
                raise ValueError("freigabe_nicht_offen")
            freigabe.zustand = "verworfen"

    def freigabe_begonnen(self, freigabe_id: str, approval_ref: str) -> None:
        """Note who releases, right before the first write: from here on LearnHouse may have it.
        The release stays `angefordert`; one that no longer is raises `freigabe_nicht_offen`."""
        with self._sessions.begin() as session:
            begonnen = session.execute(
                update(WerkstattFreigabe)
                .where(WerkstattFreigabe.id == freigabe_id,
                       WerkstattFreigabe.zustand == "angefordert")
                .values(approval_ref=approval_ref)
            ).rowcount
            if begonnen != 1:
                raise ValueError("freigabe_nicht_offen")

    def freigabe_markieren_freigegeben(
        self, freigabe_id: str, *, learnhouse_revision: int, approval_ref: str
    ) -> dict[str, Any]:
        """-> `freigegeben`, once: the guarded UPDATE lets only one caller win. Also from
        `verworfen`: a new comparison may discard a release LearnHouse is just taking."""
        with self._sessions.begin() as session:
            if session.get(WerkstattFreigabe, freigabe_id) is None:
                raise LookupError("freigabe_unbekannt")
            gewonnen = session.execute(
                update(WerkstattFreigabe)
                .where(WerkstattFreigabe.id == freigabe_id,
                       WerkstattFreigabe.zustand != "freigegeben")
                .values(zustand="freigegeben", learnhouse_revision=learnhouse_revision,
                        approval_ref=approval_ref, freigegeben_at=utc_now())
            ).rowcount
            if gewonnen != 1:
                raise ValueError("freigabe_nicht_offen")
        return self.freigabe(freigabe_id)

    # jobs (model work that outlives one HTTP request)

    def auftrag_anlegen(
        self, course_id: str, *, kind: str, input: dict[str, Any], task_id: str | None = None,
        runde: RundenBezug | None = None, person_ref: str | None = None,
    ) -> dict[str, Any]:
        """With `runde`, the end of the job becomes a message of the conversation; `person_ref` is
        the author of what the job writes. A running round cannot queue a second job for a task:
        ValueError("wird_gebaut")."""
        eingabe = dict(input)
        if runde is not None:
            eingabe["runde_id"] = runde.runde_id
        if person_ref is not None:
            eingabe["person_ref"] = person_ref
        with self._sessions.begin() as session:
            _runde_pruefen(session, runde)
            if kind == "ausformulieren" and task_id is not None:
                # Whoever writes to the task looks for open jobs under the same lock.
                _aufgabe_gesperrt(session, task_id)
                if runde is not None and runde.marke is not None:
                    _frei_vom_bau(session, task_id)
            auftrag = WerkstattAuftrag(
                id=str(uuid4()), course_id=course_id, task_id=task_id, kind=kind,
                input=eingabe, state="queued",
            )
            session.add(auftrag)
            session.flush()
            return _auftrag_dict(auftrag)

    def grobentwurf_neu(self, course_id: str, *, hinweise: list[str]) -> dict[str, Any]:
        """Queue a fresh rough draft, e.g. after a failed one.

        Allowed only while the course has no (non-deleted) task and no rough draft is queued or
        running; otherwise ValueError("grobentwurf_nicht_moeglich"). Check and insert share one
        transaction; the course row is locked so two requests cannot both queue one."""
        with self._sessions.begin() as session:
            _kurs_gesperrt(session, course_id)
            aufgabe = session.scalars(
                select(WerkstattAufgabe.task_id)
                .where(WerkstattAufgabe.course_id == course_id, WerkstattAufgabe.deleted.is_(False))
                .limit(1)
            ).first()
            offen = session.scalars(
                select(WerkstattAuftrag.id)
                .where(
                    WerkstattAuftrag.course_id == course_id,
                    WerkstattAuftrag.kind == "grobentwurf",
                    WerkstattAuftrag.state.in_(_OFFEN),
                )
                .limit(1)
            ).first()
            if aufgabe is not None or offen is not None:
                raise ValueError("grobentwurf_nicht_moeglich")
            auftrag = WerkstattAuftrag(
                id=str(uuid4()), course_id=course_id, task_id=None, kind="grobentwurf",
                input={"hinweise": list(hinweise)}, state="queued",
            )
            session.add(auftrag)
            session.flush()
            return _auftrag_dict(auftrag)

    def auftrag(self, auftrag_id: str) -> dict[str, Any]:
        with self._sessions() as session:
            auftrag = session.get(WerkstattAuftrag, auftrag_id)
            if auftrag is None:
                raise LookupError("auftrag_unbekannt")
            return _auftrag_dict(auftrag)

    def naechster_auftrag(self) -> dict[str, Any] | None:
        """Claim the oldest queued job by flipping queued -> running.

        The flip is a guarded UPDATE (`WHERE state = 'queued'`); only the caller whose UPDATE
        changed a row owns the job, so two threads or processes can never take the same one.
        Works the same on Postgres and SQLite; a lost race just tries the next candidate.
        Only here a job carries `runde_id` and `person_ref` (None without a round or a person).
        """
        while True:
            with self._sessions.begin() as session:
                kandidat = session.scalars(
                    select(WerkstattAuftrag.id)
                    .where(WerkstattAuftrag.state == "queued")
                    .order_by(WerkstattAuftrag.created_at, WerkstattAuftrag.id)
                    .limit(1)
                ).first()
                if kandidat is None:
                    return None
                geflippt = session.execute(
                    update(WerkstattAuftrag)
                    .where(WerkstattAuftrag.id == kandidat, WerkstattAuftrag.state == "queued")
                    .values(state="running")
                ).rowcount
                if geflippt == 1:
                    session.expire_all()
                    auftrag = session.get_one(WerkstattAuftrag, kandidat)
                    return {
                        **_auftrag_dict(auftrag),
                        **{k: auftrag.input.get(k) for k in _NUR_FUER_DEN_ARBEITER},
                    }

    def auftrag_fertig(self, auftrag_id: str, result: dict[str, Any]) -> None:
        self._abschliessen(auftrag_id, "fertig", result=result, error=None)

    def auftrag_fehler(
        self, auftrag_id: str, error: str, result: dict[str, Any] | None = None
    ) -> None:
        self._abschliessen(auftrag_id, "fehler", result=result, error=error)

    def haengende_auftraege_abbrechen(self) -> int:
        """Jobs still `running` belong to a dead process: end them as `abgebrochen`.

        One transaction per course, as a message locks the course. A course that fails keeps its
        jobs `running` until the next call; the others go on."""
        with self._sessions() as session:
            kurse = session.scalars(
                select(WerkstattAuftrag.course_id)
                .where(WerkstattAuftrag.state == "running").distinct()
            ).all()
        abgebrochen = 0
        for course_id in kurse:
            try:
                abgebrochen += self._haengende_eines_kurses(course_id)
            except Exception as error:  # only its type: the text can quote what was written
                logger.error(
                    "werkstatt_haengende_eines_kurses_fehlgeschlagen",
                    extra={"kurs": course_id, "fehler": type(error).__name__},
                )
        return abgebrochen

    def _haengende_eines_kurses(self, course_id: str) -> int:
        with self._sessions.begin() as session:
            auftraege = session.scalars(
                select(WerkstattAuftrag)
                .where(WerkstattAuftrag.course_id == course_id, WerkstattAuftrag.state == "running")
                .order_by(WerkstattAuftrag.created_at, WerkstattAuftrag.id)
                .with_for_update()
            ).all()
            for auftrag in auftraege:
                self._beenden(session, auftrag, "fehler", result=None, error="abgebrochen")
            return len(auftraege)

    def _abschliessen(
        self, auftrag_id: str, state: str, *, result: dict[str, Any] | None, error: str | None
    ) -> None:
        """A job ends once: one that was aborted meanwhile stays as it is."""
        with self._sessions.begin() as session:
            auftrag = session.get(
                WerkstattAuftrag, auftrag_id, with_for_update=True, populate_existing=True
            )
            if auftrag is None:
                raise LookupError("auftrag_unbekannt")
            if auftrag.state not in _OFFEN:
                return
            self._beenden(session, auftrag, state, result=result, error=error)

    def _beenden(
        self, session: Session, auftrag: WerkstattAuftrag, state: str, *,
        result: dict[str, Any] | None, error: str | None,
    ) -> None:
        """End a job; one of a round says so in the conversation, in the same transaction."""
        auftrag.state = state
        auftrag.result = result
        auftrag.error = error
        auftrag.finished_at = utc_now()
        if auftrag.input.get("runde_id") and auftrag.task_id is not None:
            fassung = (result or {}).get("fassung")
            ausformuliert_schreiben(
                session, course_id=auftrag.course_id, task_id=auftrag.task_id,
                fassung=fassung["number"] if fassung else None, fehler=error,
            )


def _auftrag_dict(a: WerkstattAuftrag) -> dict[str, Any]:
    return {
        "id": a.id, "course_id": a.course_id, "task_id": a.task_id, "kind": a.kind,
        "input": {k: v for k, v in a.input.items() if k not in _NUR_FUER_DEN_ARBEITER},
        "state": a.state,
        "result": dict(a.result) if a.result is not None else None, "error": a.error,
        "created_at": _iso(a.created_at),
        "finished_at": _iso(a.finished_at) if a.finished_at else None,
    }
