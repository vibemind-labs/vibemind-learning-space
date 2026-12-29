"""Take over a published course as Fassung 1 of every task (one-time, all or nothing)."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from spaces.learning.services.course_factory.artifact_store import CourseFactoryArtifactStore
from spaces.learning.services.course_factory.models import CourseFactoryPublication
from spaces.learning.services.course_factory.schemas import (
    ActivityDraft,
    CourseDraft,
    LessonDraft,
)
from spaces.learning.services.course_factory.state_machine import FactoryState
from spaces.learning.services.course_factory.verification import SourceSnapshot
from spaces.learning.services.werkstatt.inhalt import AufgabeInhalt, Fach, inhalt_lesen
from spaces.learning.services.werkstatt.pruefung import aufgabe_pruefen
from spaces.learning.services.werkstatt.store import WerkstattStore

_UEBERNEHMBAR = {"quiz", "open", "case"}
_ZEICHEN = 120  # of the task text, as its summary


class SchonUebernommen(ValueError):
    """The course already exists in the Werkstatt."""


class NichtVeroeffentlicht(LookupError):
    """No publication (or no draft belonging to it) exists for the course."""


class EntwurfNichtLesbar(Exception):
    """The stored draft exists but cannot be read or validated (hash, JSON, path, schema)."""


@dataclass(frozen=True)
class Kapitelinhalt:
    title: str
    lesson_ids: list[str]
    activity_ids: list[str]


def kapitel_zuordnen(draft: CourseDraft) -> list[Kapitelinhalt]:
    """What belongs to each chapter: what it lists, then, in the order of the draft, what only
    names it as its `chapter_id` (LearnHouse goes by that alone, so it is online there). An id
    counts once, in the first chapter that lists it."""

    def verteilen(gelistet: list[list[str]], eigene: list[tuple[str, str]]) -> list[list[str]]:
        irgendwo = {i for ids in gelistet for i in ids}
        gesehen: set[str] = set()
        ergebnis = []
        for ch, ids in zip(draft.chapters, gelistet, strict=True):
            weitere = [i for i, kap in eigene if kap == ch.chapter_id and i not in irgendwo]
            hier = [i for i in dict.fromkeys([*ids, *weitere]) if i not in gesehen]
            gesehen.update(hier)
            ergebnis.append(hier)
        return ergebnis

    lektionen = verteilen(
        [ch.lesson_ids for ch in draft.chapters], [(e.lesson_id, e.chapter_id) for e in draft.lessons]
    )
    aktivitaeten = verteilen(
        [ch.activity_ids for ch in draft.chapters],
        [(a.activity_id, a.chapter_id) for a in draft.activities],
    )
    return [
        Kapitelinhalt(ch.title, l, a)
        for ch, l, a in zip(draft.chapters, lektionen, aktivitaeten, strict=True)
    ]


def lektionsabschnitt(lektion: LessonDraft) -> str:
    """The part a lesson has in the body of several joined ones."""
    return f"## {lektion.title}\n\n{lektion.body}"


def _lektion(lektionen: list[LessonDraft]) -> dict[str, Any]:
    """One section per chapter. Several lessons are joined: titles with ' / ', each body under
    its own '## title' heading, claims appended, concept ids de-duplicated in order."""
    if len(lektionen) == 1:
        e = lektionen[0]
        title, body = e.title, e.body
    else:
        title = " / ".join(e.title for e in lektionen)[:300]
        body = "\n\n".join(lektionsabschnitt(e) for e in lektionen)
    return {
        "title": title,
        "body": body,
        "claims": [c.model_dump(mode="json") for e in lektionen for c in e.claims],
        "concept_ids": list(dict.fromkeys(i for e in lektionen for i in e.concept_ids)),
    }


def _inhalt(
    a: ActivityDraft, draft: CourseDraft, lektion: dict[str, Any] | None = None
) -> dict[str, Any]:
    """The task content; `zitate` holds every citation the activity OR the attached lesson's
    claims refer to, so the first edit does not strip the lesson's sources."""
    zitiert = set(a.citation_ids)
    if lektion is not None:
        zitiert |= {i for c in lektion["claims"] for i in c["citation_ids"]}
    zitate = [c.model_dump(mode="json") for c in draft.citations if c.citation_id in zitiert]
    inhalt: dict[str, Any] = {
        "kind": a.type, "prompt": a.prompt, "concept_ids": list(a.concept_ids),
        "citation_ids": list(a.citation_ids), "zitate": zitate,
    }
    if lektion is not None:
        inhalt["lektion"] = lektion
    if a.type == "quiz":
        inhalt["options"] = [o.model_dump(mode="json") for o in a.options]
        inhalt["correct_option_ids"] = list(a.correct_option_ids)
    else:
        inhalt["expected_answer"] = a.expected_answer
        inhalt["rubric"] = [r.model_dump(mode="json") for r in a.rubric]
    return inhalt


def _kurzer_fehler(error: ValidationError) -> str:
    erster = error.errors()[0]
    ort = ".".join(str(t) for t in erster["loc"])
    return f"{ort}: {erster['msg']}"[:200]


def _entwurf_laden(
    artifact_store: CourseFactoryArtifactStore,
    session_factory: sessionmaker[Session],
    course_id: str,
) -> CourseDraft:
    """The verified draft of the newest publication of the course."""
    with session_factory() as session:
        veroeffentlichung = session.scalars(
            select(CourseFactoryPublication)
            .where(CourseFactoryPublication.course_id == course_id)
            .order_by(CourseFactoryPublication.created_at.desc())
            .limit(1)
        ).first()
        if veroeffentlichung is None:
            raise NichtVeroeffentlicht("nicht_veroeffentlicht")
        job_id, versuch = veroeffentlichung.job_id, veroeffentlichung.attempt_number
    try:
        ausgabe = artifact_store.read_stage_output(
            job_id, attempt_number=versuch, stage=FactoryState.VERIFYING
        )
        return CourseDraft.model_validate(dict(ausgabe["source_verifier"])["draft"])  # type: ignore[call-overload]
    except (LookupError, ValueError, OSError, KeyError, TypeError) as error:
        # ValidationError is a ValueError; read/parse/integrity failures all land here.
        raise EntwurfNichtLesbar("entwurf_nicht_lesbar") from error


@dataclass(frozen=True)
class _Mit:
    activity: ActivityDraft
    kapitel: str
    inhalt: AufgabeInhalt
    lektion_id: str | None  # the first lesson of the chapter, on the task that carries it


@dataclass(frozen=True)
class _Ohne:
    activity_id: str
    activity: ActivityDraft | None
    kapitel: str | None
    grund: str
    einzelheit: str = ""


@dataclass(frozen=True)
class _Auswahl:
    mit: list[_Mit]
    ohne: list[_Ohne]
    lektionen_ohne: list[tuple[LessonDraft, str]]  # with the reason
    kapitel: int


def _aussortieren(draft: CourseDraft) -> _Auswahl:
    """What a takeover brings along and what it leaves out, in course order; last, what belongs
    to no chapter."""
    aktivitaeten = {a.activity_id: a for a in draft.activities}
    lektionen = {e.lesson_id: e for e in draft.lessons}
    mit: list[_Mit] = []
    ohne: list[_Ohne] = []
    verloren: list[tuple[LessonDraft, str]] = []
    kapitel = 0
    zuordnung = kapitel_zuordnen(draft)
    for ch in zuordnung:
        gehoerig = [lektionen[i] for i in ch.lesson_ids if i in lektionen]
        angelegt = 0
        for aid in ch.activity_ids:
            a = aktivitaeten.get(aid)
            if a is None:
                ohne.append(_Ohne(aid, None, ch.title, "aktivitaet_fehlt"))
                continue
            if a.type not in _UEBERNEHMBAR:
                ohne.append(_Ohne(aid, a, ch.title, "typ_nicht_uebernehmbar"))
                continue
            traegt_lektion = not angelegt and bool(gehoerig)
            try:
                inhalt = inhalt_lesen(
                    _inhalt(a, draft, _lektion(gehoerig) if traegt_lektion else None)
                )
            except ValidationError as error:
                ohne.append(_Ohne(aid, a, ch.title, "inhalt_ungueltig", _kurzer_fehler(error)))
                continue
            angelegt += 1
            mit.append(_Mit(a, ch.title, inhalt, gehoerig[0].lesson_id if traegt_lektion else None))
        if angelegt:
            kapitel += 1
        else:
            verloren.extend((e, "lektion_ohne_aufgabe") for e in gehoerig)
    zugeordnet = {i for ch in zuordnung for i in ch.activity_ids}
    ohne.extend(
        _Ohne(aid, a, None, "ohne_kapitel")
        for aid, a in aktivitaeten.items() if aid not in zugeordnet
    )
    zugeordnet = {i for ch in zuordnung for i in ch.lesson_ids}
    verloren.extend((e, "ohne_kapitel") for i, e in lektionen.items() if i not in zugeordnet)
    return _Auswahl(mit, ohne, verloren, kapitel)


def _uebernehmbarer_entwurf(
    store: WerkstattStore,
    artifact_store: CourseFactoryArtifactStore,
    session_factory: sessionmaker[Session],
    course_id: str,
) -> CourseDraft:
    if store.vorhandene_kurse([course_id]):
        raise SchonUebernommen("schon_uebernommen")
    return _entwurf_laden(artifact_store, session_factory, course_id)


def uebernehmbare_kurse(
    session_factory: sessionmaker[Session], course_ids: Sequence[str]
) -> set[str]:
    """Those with a published draft of the course factory, already taken over or not."""
    with session_factory() as session:
        return set(session.scalars(
            select(CourseFactoryPublication.course_id)
            .where(CourseFactoryPublication.course_id.in_(course_ids))
        ))


def uebernahme_vorschau(
    store: WerkstattStore,
    artifact_store: CourseFactoryArtifactStore,
    session_factory: sessionmaker[Session],
    course_id: str,
) -> dict[str, Any]:
    """What `kurs_uebernehmen` would bring along, with the same errors; writes nothing."""
    draft = _uebernehmbarer_entwurf(store, artifact_store, session_factory, course_id)
    auswahl = _aussortieren(draft)

    def zeile(activity_id: str, a: ActivityDraft | None, kapitel: str | None) -> dict[str, Any]:
        return {
            "activity_id": activity_id, "kapitel": kapitel,
            # The Werkstatt calls the factory's drawing task a sketch.
            "art": None if a is None else "sketch" if a.type == "penecho_canvas" else a.type,
            "text": None if a is None else a.prompt[:_ZEICHEN],
        }

    return {
        "titel": draft.title,
        "mit": [zeile(m.activity.activity_id, m.activity, m.kapitel) for m in auswahl.mit],
        "ohne": [
            {**zeile(o.activity_id, o.activity, o.kapitel), "grund": o.grund} for o in auswahl.ohne
        ],
        "lektionen_ohne": [
            {"lesson_id": e.lesson_id, "titel": e.title} for e, _ in auswahl.lektionen_ohne
        ],
    }


def kurs_uebernehmen(
    store: WerkstattStore,
    artifact_store: CourseFactoryArtifactStore,
    session_factory: sessionmaker[Session],
    course_id: str,
    *,
    author_ref: str,
    quellen_laden: Callable[[str, tuple[str, ...]], tuple[SourceSnapshot, ...]] | None = None,
    fach: Fach = "terminal",
) -> dict[str, Any]:
    """`quellen_laden(course_id, source_ids)` returns the current source snapshots for the
    checks of Fassung 1. Without it, or if it raises (stale or missing sources), the takeover
    still succeeds with the checks skipped and `pruefung_uebersprungen: True` in the result."""
    draft = _uebernehmbarer_entwurf(store, artifact_store, session_factory, course_id)

    snapshots: tuple[SourceSnapshot, ...] | None = None
    if quellen_laden is not None:
        try:
            snapshots = quellen_laden(
                course_id, tuple(p.source_id for p in draft.source_provenance)
            )
        except (ValueError, LookupError, OSError):
            snapshots = None

    auswahl = _aussortieren(draft)
    aufgaben = [
        {
            "chapter_title": m.kapitel, "summary": m.activity.prompt[:_ZEICHEN],
            "content": m.inhalt.model_dump(mode="json"),
            "findings": (
                list(aufgabe_pruefen(m.inhalt, sources=snapshots, fach=fach))
                if snapshots is not None else []
            ),
            "herkunft_key": m.activity.activity_id,
            "lektion_herkunft_key": m.lektion_id,
        }
        for m in auswahl.mit
    ]

    try:
        store.uebernahme_anwenden(
            course_id, title=draft.title, audience="", default_kind="quiz",
            outcomes=list(draft.outcomes),
            source_provenance=[p.model_dump(mode="json") for p in draft.source_provenance],
            owner_ref=author_ref, aufgaben=aufgaben, author_ref=author_ref, fach=fach,
        )
    except ValueError as error:
        if str(error) == "schon_uebernommen":  # lost a race with a second takeover
            raise SchonUebernommen("schon_uebernommen") from error
        raise
    ergebnis: dict[str, Any] = {
        "aufgaben": len(aufgaben), "kapitel": auswahl.kapitel, "uebersprungen": len(auswahl.ohne),
        "uebersprungen_details": [
            {
                "activity_id": o.activity_id,
                "grund": f"{o.grund}: {o.einzelheit}" if o.einzelheit else o.grund,
            }
            for o in auswahl.ohne
        ],
        "lektionen_verloren": [
            {"lesson_id": e.lesson_id, "grund": grund} for e, grund in auswahl.lektionen_ohne
        ],
    }
    if snapshots is None:
        ergebnis["pruefung_uebersprungen"] = True
    return ergebnis


def herkunft_nachtragen(
    store: WerkstattStore,
    artifact_store: CourseFactoryArtifactStore,
    session_factory: sessionmaker[Session],
    course_id: str,
) -> dict[str, Any]:
    """Fill the origin keys of an already taken-over course. Each task is matched by the exact
    prompt of its Fassung 1 against the activities of the newest published draft; the task that
    carries the chapter lesson (`lektion` in Fassung 1) gets the chapter's first lesson id, also
    when only that lesson id is missing. Only empty columns are filled, so a second run changes
    nothing. Deleted tasks are included: their factory activities must still go offline."""
    store.kurs(course_id)  # LookupError("kurs_unbekannt") for an unknown course
    alle = store.aufgaben_alle(course_id)
    draft = _entwurf_laden(artifact_store, session_factory, course_id)
    aus_entwurf: dict[str, list[Any]] = {}
    for a in draft.activities:
        aus_entwurf.setdefault(a.prompt, []).append(a)
    lektionen = {e.lesson_id for e in draft.lessons}
    kapitel_von: dict[str, Any] = {}
    for ch in draft.chapters:
        for aid in ch.activity_ids:
            kapitel_von.setdefault(aid, ch)
    inhalte: dict[str, dict[str, Any]] = {}
    kandidaten: set[str] = set()  # only taken-over tasks can claim a factory activity
    for aufgabe in alle:
        erste = next((f for f in store.fassungen(aufgabe["task_id"]) if f["number"] == 1), None)
        inhalte[aufgabe["task_id"]] = erste["content"] if erste else {}
        if erste and erste["art"] == "uebernommen":
            kandidaten.add(aufgabe["task_id"])
    # A prompt shared by several tasks cannot be told apart: none of them is assigned.
    prompts_der_aufgaben = [
        inhalte[t].get("prompt") for t in kandidaten if isinstance(inhalte[t].get("prompt"), str)
    ]
    vergeben = {a["herkunft_key"] for a in alle if a["herkunft_key"]}
    zuordnung: dict[str, tuple[str | None, str | None]] = {}
    ohne: list[str] = []
    schon = 0

    def erste_lektion(activity_id: str) -> str | None:
        kap = kapitel_von.get(activity_id)
        return next((i for i in (kap.lesson_ids if kap else []) if i in lektionen), None)

    for aufgabe in alle:
        inhalt = inhalte[aufgabe["task_id"]]
        if aufgabe["herkunft_key"]:
            schon += 1
            # The task is known, its lesson key may still be empty: take it from its chapter.
            if not aufgabe["lektion_herkunft_key"] and inhalt.get("lektion") is not None:
                lektion_key = erste_lektion(aufgabe["herkunft_key"])
                if lektion_key:
                    zuordnung[aufgabe["task_id"]] = (None, lektion_key)
            continue
        if aufgabe["task_id"] not in kandidaten:
            ohne.append(aufgabe["task_id"])
            continue
        prompt = inhalt.get("prompt")
        treffer = aus_entwurf.get(prompt, []) if isinstance(prompt, str) else []
        if len(treffer) != 1 or prompts_der_aufgaben.count(prompt) != 1:
            ohne.append(aufgabe["task_id"])
            continue
        aktivitaet = treffer[0]
        if aktivitaet.activity_id in vergeben:
            ohne.append(aufgabe["task_id"])
            continue
        vergeben.add(aktivitaet.activity_id)
        lektion_key: str | None = None
        if inhalt.get("lektion") is not None:
            lektion_key = erste_lektion(aktivitaet.activity_id)
        zuordnung[aufgabe["task_id"]] = (aktivitaet.activity_id, lektion_key)
    geschrieben = store.herkunft_setzen(zuordnung)
    return {"zugeordnet": geschrieben, "schon_zugeordnet": schon, "ohne_zuordnung": ohne}
