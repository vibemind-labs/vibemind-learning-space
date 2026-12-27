"""One learning logic: several ways into the same course, one state of the learner."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import sessionmaker

from spaces.learning.services.adaptive_engine.models import (
    AdaptiveConcept,
    AdaptiveItem,
    ConceptMastery,
    ItemConcept,
    LearningEvaluation,
    LearningResponse,
    LearningSession,
    MasteryEvidence,
    Misconception,
    ReviewSchedule,
)
from spaces.learning.services.adaptive_engine.session_service import (
    AdaptiveSessionService,
    AnswerCommand,
    SessionStartCommand,
    VorbewertungCommand,
)
from spaces.learning.services.db.models import Base
from spaces.learning.services.db.repository import PersistenceConflict
from spaces.learning.tests.e2e.test_adaptive_session import _open_item_store, _RubricStub

P = "lh-1-lernende"


@dataclass
class Uhr:
    """The service's clock; a test moves it by setting `t`."""

    t: datetime = datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)

    def __call__(self) -> datetime:
        return self.t


def _store(tmp_path: Path):
    """Course revision 1 with the choice tasks a1 to a3 (right: y), each on its own concept k1 to k3."""
    engine = create_engine(f"sqlite:///{tmp_path / 'eine-lernlogik.db'}")

    @event.listens_for(engine, "connect")
    def foreign_keys(connection, record) -> None:
        del record
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    kurs = str(uuid4())
    with factory() as db, db.begin():
        for platz in (1, 2, 3):
            concept, item = str(uuid4()), str(uuid4())
            db.add(AdaptiveConcept(
                id=concept, course_id=kurs, course_revision=1, concept_key=f"k{platz}", title=f"Begriff {platz}",
            ))
            db.add(AdaptiveItem(
                id=item, course_id=kurs, course_revision=1, activity_id=f"a{platz}", item_type="single_choice",
                difficulty=0.5, quality_status="approved", listen_platz=platz, expected_answer={"choice_id": "y"},
                scoring_config={"prompt": f"Frage {platz}?", "options": [{"id": "x", "label": "Nein"},
                                {"id": "y", "label": "Ja"}], "source_refs": ["source://s/1"], "hints": [],
                                "remediation_tags": ["verwechslung"]},
                rubric=[],
            ))
            db.add(ItemConcept(item_id=item, concept_id=concept, course_id=kurs, course_revision=1))
    return engine, factory, kurs


def _befehl(kurs: str, *, ablauf: str = "anpassend", herkunft: str | None = None) -> SessionStartCommand:
    return SessionStartCommand(
        course_id=kurs, actor_id=P, mode="training", blueprint={}, ablauf=ablauf, herkunft=herkunft
    )


def test_player_antwort_blockiert_die_flaeche_nicht(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())

    service.record_sequence_answer(actor_id=P, course_id=kurs, activity_id="a1", selected=["y"])
    assert service.ueberblick(course_id=kurs, actor_id=P)["session"] is None
    assert service.resume(course_id=kurs, actor_id=P) is None

    liste = service.start(_befehl(kurs, ablauf="liste", herkunft="flaeche"))
    service.record_sequence_answer(actor_id=P, course_id=kurs, activity_id="a2", selected=["y"])
    assert service.ueberblick(course_id=kurs, actor_id=P)["session"]["session_id"] == liste.session_id
    engine.dispose()


# --- one answer counts once ---------------------------------------------------------


def _player(service, kurs: str, aufgabe: str = "a1", wahl: str = "y", person: str = P) -> dict[str, object]:
    return service.record_sequence_answer(actor_id=person, course_id=kurs, activity_id=aufgabe, selected=[wahl])


def _antworten(service, turn, wahl: str = "y", *, attempt_id: str | None = None):
    return service.answer(AnswerCommand(
        session_id=turn.session_id, actor_id=P, expected_session_revision=turn.session_revision,
        answer={"choice_id": wahl}, attempt_id=attempt_id,
    ))


def _vorschau(service, turn, attempt_id: str | None = None, wahl: str = "y"):
    return service.vorbewerten(VorbewertungCommand(
        session_id=turn.session_id, actor_id=P, expected_session_revision=turn.session_revision,
        answer={"choice_id": wahl}, attempt_id=attempt_id,
    ))


def _versuch(service, turn, nummer: int) -> str:
    return service.aufgabenliste(turn.session_id, actor_id=P)[nummer - 1].attempt_id


def _aufgabe(factory, turn) -> str:
    with factory() as db:
        return db.get(AdaptiveItem, turn.task.id).activity_id


def _anzahl(factory, model) -> int:
    with factory() as db:
        return db.scalar(select(func.count()).select_from(model))


def _beherrschung(factory, person: str = P) -> dict[str, tuple[float, float, int]]:
    with factory() as db:
        return {m.concept_id: (m.alpha, m.beta, m.revision)
                for m in db.scalars(select(ConceptMastery).where(ConceptMastery.actor_id == person))}


def _wiedervorlage(factory) -> dict[str, tuple[datetime, int]]:
    with factory() as db:
        return {r.concept_id: (r.due_at, r.revision) for r in db.scalars(select(ReviewSchedule))}


def _fehlvorstellungen(factory) -> list[tuple[str, str, str]]:
    with factory() as db:
        return sorted((m.concept_id, m.status, m.latest_evaluation_id) for m in db.scalars(select(Misconception)))


def _bewertung(factory, evaluation_id: str) -> LearningEvaluation:
    with factory() as db:
        return db.get(LearningEvaluation, evaluation_id)


def _begriff(service, kurs: str, key: str) -> dict[str, object]:
    return next(b for b in service.ueberblick(course_id=kurs, actor_id=P)["begriffe"] if b["concept_key"] == key)


def _fassung_2(factory, kurs: str, *, loesung: str = "y") -> None:
    """Course revision 2: the same tasks and concepts; `loesung` is the solution of a1 there."""
    with factory() as db, db.begin():
        for platz in (1, 2, 3):
            alt = db.scalars(select(AdaptiveItem).where(
                AdaptiveItem.course_id == kurs, AdaptiveItem.activity_id == f"a{platz}")).one()
            concept, item = str(uuid4()), str(uuid4())
            db.add(AdaptiveConcept(
                id=concept, course_id=kurs, course_revision=2, concept_key=f"k{platz}", title=f"Begriff {platz}",
            ))
            db.add(AdaptiveItem(
                id=item, course_id=kurs, course_revision=2, activity_id=f"a{platz}", item_type="single_choice",
                difficulty=0.5, quality_status="approved", listen_platz=platz,
                expected_answer={"choice_id": loesung if platz == 1 else "y"},
                scoring_config=dict(alt.scoring_config), rubric=[],
            ))
            db.add(ItemConcept(item_id=item, concept_id=concept, course_id=kurs, course_revision=2))


def test_dieselbe_aufgabe_ueber_zwei_wege_zaehlt_einmal(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())  # the clock stands still: same time, still once
    browser = service.start(_befehl(kurs))
    aufgabe = _aufgabe(factory, browser)

    erste = _antworten(service, browser)
    nach_der_ersten = _beherrschung(factory), _wiedervorlage(factory)
    zweite = _player(service, kurs, aufgabe, "x")

    assert erste.audit.mastery_applied is True and erste.audit.already_counted is False
    assert "mastery" not in _bewertung(factory, erste.audit.evaluation_id).evaluator_versions
    assert zweite["score"] == 0.0
    assert zweite["mastery_applied"] is False and zweite["already_counted"] is True
    assert (_beherrschung(factory), _wiedervorlage(factory)) == nach_der_ersten
    assert _anzahl(factory, MasteryEvidence) == 1 and _anzahl(factory, LearningResponse) == 2
    assert _bewertung(factory, zweite["evaluation_id"]).evaluator_versions["mastery"] == "already_counted"
    engine.dispose()


def test_ab_der_faelligkeit_zaehlt_es_wieder(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    uhr = Uhr()
    service = AdaptiveSessionService(factory, clock=uhr)
    assert _player(service, kurs)["mastery_applied"] is True
    faellig = uhr.t + timedelta(days=1)

    uhr.t = faellig - timedelta(seconds=1)
    assert _player(service, kurs)["mastery_applied"] is False
    uhr.t = faellig
    wieder = _player(service, kurs)

    assert wieder["mastery_applied"] is True and wieder["already_counted"] is False
    assert _anzahl(factory, MasteryEvidence) == 2
    engine.dispose()


def test_mehrere_konzepte_frueheste_faelligkeit(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    uhr = Uhr()
    service = AdaptiveSessionService(factory, clock=uhr)
    with factory() as db, db.begin():  # a1 belongs to k1 and k2
        item = db.scalars(select(AdaptiveItem).where(AdaptiveItem.activity_id == "a1")).one()
        k2 = db.scalars(select(AdaptiveConcept).where(AdaptiveConcept.concept_key == "k2")).one().id
        db.add(ItemConcept(item_id=item.id, concept_id=k2, course_id=kurs, course_revision=1))
    assert _player(service, kurs)["mastery_applied"] is True
    assert _anzahl(factory, MasteryEvidence) == 2  # one answer, one evidence per concept
    with factory() as db, db.begin():  # k1 is due in 1 day, k2 in 7
        db.get(ReviewSchedule, (P, k2)).due_at = uhr.t + timedelta(days=7)

    uhr.t += timedelta(hours=23)
    assert _player(service, kurs)["already_counted"] is True
    uhr.t += timedelta(hours=25)
    assert _player(service, kurs)["mastery_applied"] is True
    engine.dispose()


def test_nach_fassungswechsel_mit_gleicher_loesung_zaehlt_es_nicht_erneut(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())
    liste = service.start(_befehl(kurs, ablauf="liste"))
    _fassung_2(factory, kurs)
    # Booked on revision 2, and wrong: a right answer would have done the task in the list.
    assert _player(service, kurs, wahl="x")["mastery_applied"] is True
    vorher = _beherrschung(factory)

    turn = _antworten(service, liste, attempt_id=_versuch(service, liste, 1))

    assert turn.audit.already_counted is True and turn.audit.readback_verified is True
    assert turn.audit.mastery_applied is False and turn.feedback.state == "correct"
    assert _beherrschung(factory) == vorher and _anzahl(factory, MasteryEvidence) == 1

    # The other way round: booked on revision 1, then the player on revision 2.
    assert _antworten(service, liste, attempt_id=_versuch(service, liste, 2)).audit.mastery_applied is True
    assert _player(service, kurs, "a2")["already_counted"] is True
    # A right answer on revision 2 does the task in the list of revision 1.
    _player(service, kurs, "a3")
    assert _status(service, liste) == ["bestaetigt", "bestaetigt", "anderswo_erledigt"]
    engine.dispose()


def test_geaenderte_loesung_zaehlt_neu(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())
    assert _player(service, kurs)["mastery_applied"] is True
    _fassung_2(factory, kurs, loesung="x")

    assert _player(service, kurs, wahl="x")["mastery_applied"] is True
    assert _player(service, kurs, wahl="x")["already_counted"] is True
    engine.dispose()


def test_nicht_zaehlende_antwort_aendert_keine_fehlvorstellung(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())
    _player(service, kurs, "a1", "x")  # counted and wrong: opens one
    _player(service, kurs, "a2", "y")  # counted and right: none
    vorher = _fehlvorstellungen(factory)
    assert [status for _, status, _ in vorher] == ["unresolved"]

    assert _player(service, kurs, "a1", "y")["already_counted"] is True  # does not resolve it
    assert _player(service, kurs, "a2", "x")["already_counted"] is True  # does not open one

    assert _fehlvorstellungen(factory) == vorher
    engine.dispose()


def test_andere_person_und_andere_aufgabe_zaehlen_fuer_sich(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())
    for aufgabe, person in (("a1", P), ("a1", "lh-2-lernende"), ("a2", P)):
        assert _player(service, kurs, aufgabe, person=person)["mastery_applied"] is True
    engine.dispose()


def test_pruefung_behaelt_ihre_punkte(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())
    for aufgabe in ("a1", "a2", "a3"):
        _player(service, kurs, aufgabe, "x")
    turn = service.start(SessionStartCommand(
        course_id=kurs, actor_id=P, mode="exam", blueprint={"item_count": 2}))
    vorher = _beherrschung(factory)

    turn = _antworten(service, _antworten(service, turn))

    assert turn.audit.already_counted is True and turn.audit.readback_verified is True
    assert (turn.summary.attempted, turn.summary.correct, turn.summary.score) == (2, 2, 1.0)
    assert _beherrschung(factory) == vorher
    engine.dispose()


def test_nach_der_pruefung_zaehlt_die_uebung_erst_ab_der_faelligkeit(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    uhr = Uhr()
    service = AdaptiveSessionService(factory, clock=uhr)
    turn = service.start(SessionStartCommand(
        course_id=kurs, actor_id=P, mode="exam", blueprint={"item_count": 1}))
    aufgabe = _aufgabe(factory, turn)
    pruefung = _antworten(service, turn)
    assert pruefung.audit.mastery_applied is True
    vorher = _beherrschung(factory)

    assert _player(service, kurs, aufgabe, "x")["already_counted"] is True
    assert _beherrschung(factory) == vorher
    assert service.current(turn.session_id, actor_id=P).summary.score == 1.0  # the exam keeps its points
    uhr.t += timedelta(days=1)
    assert _player(service, kurs, aufgabe)["mastery_applied"] is True
    engine.dispose()


def test_vorschau_verspricht_keinen_lernstand_der_nicht_kommt(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    uhr = Uhr()
    service = AdaptiveSessionService(factory, clock=uhr)
    _player(service, kurs)
    uhr.t += timedelta(seconds=1)  # the list begins later, so a1 is open in it
    liste = service.start(_befehl(kurs, ablauf="liste"))
    for nummer in (1, 2):
        _vorschau(service, liste, _versuch(service, liste, nummer))

    assert _begriff(service, kurs, "k1")["vorlaeufig"] is None
    assert _begriff(service, kurs, "k2")["vorlaeufig"] > 0.5  # not counted yet: still announced
    uhr.t += timedelta(days=1)
    assert _begriff(service, kurs, "k1")["vorlaeufig"] > 0.5  # due again
    engine.dispose()


def test_vorschau_zaehlt_dieselbe_aufgabe_in_zwei_sitzungen_einmal(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())
    browser = service.start(_befehl(kurs))
    platz = int(_aufgabe(factory, browser)[1:])
    _vorschau(service, browser)
    eine = _begriff(service, kurs, f"k{platz}")["vorlaeufig"]
    liste = service.start(_befehl(kurs, ablauf="liste"))
    vor = _vorschau(service, liste, _versuch(service, liste, platz))

    assert _begriff(service, kurs, f"k{platz}")["vorlaeufig"] == eine

    service.bestaetigen(session_id=liste.session_id, actor_id=P, vorbewertung_id=vor.id,
                        expected_session_revision=liste.session_revision, attempt_id=vor.attempt_id)
    begriff = _begriff(service, kurs, f"k{platz}")
    assert begriff["beherrschung"] == eine and begriff["vorlaeufig"] is None
    engine.dispose()


def test_sperre_liegt_vor_dem_ersten_lesen_des_lernstands(tmp_path: Path, monkeypatch) -> None:
    """SQLite has no such locks, so the order is checked on the statements PostgreSQL would get."""
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=Uhr())
    browser = service.start(_befehl(kurs))
    liste = service.start(_befehl(kurs, ablauf="liste"))
    # A task the browser does not have: its right answer would end that one in the list.
    vor = _vorschau(service, liste, _versuch(service, liste, 2 if _aufgabe(factory, browser) == "a1" else 1))
    folge: list[str] = []

    @event.listens_for(factory, "do_orm_execute")
    def mitschreiben(state) -> None:
        folge.append(str(state.statement.compile(dialect=postgresql.dialect())))

    monkeypatch.setattr(service, "_lernstand_sperren", lambda db, **_: folge.append("SPERRE"))
    lernstand = ("learning_adaptive_mastery", "learning_adaptive_review_schedules")

    def bis_zur_sperre() -> list[str]:
        davor = folge[:folge.index("SPERRE")]
        assert not [sql for sql in davor if any(tabelle in sql for tabelle in lernstand)]
        assert [sql for sql in folge if "learning_adaptive_mastery_evidence" in sql]
        return davor

    _antworten(service, browser)
    assert len([sql for sql in bis_zur_sperre() if "FOR UPDATE" in sql]) == 1  # its own session row
    folge.clear()
    service.bestaetigen(session_id=liste.session_id, actor_id=P, vorbewertung_id=vor.id,
                        expected_session_revision=liste.session_revision, attempt_id=vor.attempt_id)
    assert len([sql for sql in bis_zur_sperre() if "FOR UPDATE" in sql]) == 1
    _player(service, kurs)  # its session exists from here on
    folge.clear()
    _player(service, kurs)
    assert not [sql for sql in bis_zur_sperre() if "learning_adaptive_sessions" in sql]
    gesperrt = [sql for sql in folge if "FOR UPDATE" in sql and "learning_adaptive_sessions" in sql]
    assert len(gesperrt) == 1 and "WHERE learning_adaptive_sessions.id = " in gesperrt[0]  # only the player row
    engine.dispose()


def test_sperre_je_person_und_kurs_nur_auf_postgres() -> None:
    gesendet: list[object] = []

    def db(name: str) -> SimpleNamespace:
        return SimpleNamespace(
            get_bind=lambda: SimpleNamespace(dialect=SimpleNamespace(name=name)), execute=gesendet.append)

    service = AdaptiveSessionService(lambda: None)
    service._lernstand_sperren(db("sqlite"), actor_id=P, course_id="kurs-1")
    assert gesendet == []
    service._lernstand_sperren(db("postgresql"), actor_id=P, course_id="kurs-1")
    fertig = gesendet[0].compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True})
    assert "pg_advisory_xact_lock(hashtextextended('lh-1-lernende|kurs-1', 0))" in str(fertig)


# --- done elsewhere: open lists ----------------------------------------------------------


@dataclass
class LaufendeUhr(Uhr):
    """Moves on by a second with every reading, so an answer is never as old as its attempt."""

    def __call__(self) -> datetime:
        self.t += timedelta(seconds=1)
        return self.t


def _liste(service, kurs: str):
    return service.start(_befehl(kurs, ablauf="liste"))


def _abgeben(service, liste, nummer: int, wahl: str = "y"):
    return _antworten(service, liste, wahl, attempt_id=_versuch(service, liste, nummer))


def _status(service, liste, person: str = P) -> list[str]:
    return [e.status for e in service.aufgabenliste(liste.session_id, actor_id=person)]


def _zeile(factory, turn) -> LearningSession:
    with factory() as db:
        return db.get(LearningSession, turn.session_id)


def test_offene_liste_zeigt_anderswo_erledigt(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    _vorschau(service, liste, _versuch(service, liste, 1))  # an own preview is not shown as a result
    _player(service, kurs, "a1")

    a1, a2, a3 = service.aufgabenliste(liste.session_id, actor_id=P)
    assert (a1.status, a1.antwort, a1.vorbewertung) == ("anderswo_erledigt", None, None)
    assert a2.status == a3.status == "offen"
    turn = service.current(liste.session_id, actor_id=P)
    assert turn.state == "active" and turn.task.id == a2.task.id
    assert (turn.progress.completed, turn.progress.total) == (1, 3)
    assert service.progress(liste.session_id, actor_id=P) == turn.progress
    engine.dispose()


def test_liste_endet_wenn_die_letzte_aufgabe_anderswo_erledigt_wird(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    _abgeben(service, liste, 1)
    _abgeben(service, liste, 2, "x")
    vorher = _zeile(factory, liste)
    _player(service, kurs, "a3")

    turn = service.current(liste.session_id, actor_id=P)
    assert turn.state == "completed" and turn.task is None
    assert (turn.progress.completed, turn.progress.total) == (3, 3)
    assert (turn.summary.attempted, turn.summary.correct) == (2, 1)
    assert [r.ordinal for r in turn.summary.results] == [1, 2]  # a3 has no result here
    assert service.ueberblick(course_id=kurs, actor_id=P)["session"] is None
    assert service.resume(course_id=kurs, actor_id=P, herkunft="flaeche") is None
    nachher = _zeile(factory, liste)  # reading writes nothing
    assert nachher.state == "active" and nachher.completed_at is None
    assert (nachher.revision, nachher.updated_at) == (vorher.revision, vorher.updated_at)
    engine.dispose()


def test_eigene_letzte_buchung_beendet_die_liste(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    _player(service, kurs, "a3")
    assert _abgeben(service, liste, 1).state == "active"

    turn = _abgeben(service, liste, 2)

    assert turn.state == "completed" and turn.summary.attempted == 2
    assert _zeile(factory, liste).state == "completed"
    assert _status(service, liste) == ["bestaetigt", "bestaetigt", "anderswo_erledigt"]
    engine.dispose()


@pytest.mark.parametrize("weg", ["answer", "vorbewerten", "bestaetigen", "bewertungsdaten"])
def test_anderswo_erledigte_aufgabe_nimmt_nichts_mehr_an(tmp_path: Path, weg: str) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    versuch = _versuch(service, liste, 1)
    vor = _vorschau(service, liste, versuch)
    _player(service, kurs, "a1")
    antworten = _anzahl(factory, LearningResponse)

    with pytest.raises(PersistenceConflict, match="already done in another session"):
        if weg == "answer":
            _antworten(service, liste, attempt_id=versuch)
        elif weg == "vorbewerten":
            _vorschau(service, liste, versuch)
        elif weg == "bestaetigen":
            service.bestaetigen(session_id=liste.session_id, actor_id=P, vorbewertung_id=vor.id,
                                expected_session_revision=liste.session_revision, attempt_id=versuch)
        else:
            service.bewertungsdaten(liste.session_id, P, liste.session_revision, versuch)
    assert _anzahl(factory, LearningResponse) == antworten
    engine.dispose()


@pytest.mark.parametrize(("entscheidung", "punkte", "status"), [
    ("confirm", None, "anderswo_erledigt"),  # the held 0.8 of the AI, confirmed by a person
    ("override", 0.2, "offen"),
    ("override", 0.64, "offen"),
    ("override", 0.65, "anderswo_erledigt"),  # the threshold a booking uses
])
def test_wartende_pruefung_erledigt_nichts_bis_ein_mensch_entscheidet(
    tmp_path: Path, entscheidung: str, punkte: float | None, status: str
) -> None:
    engine, factory, kurs = _open_item_store(tmp_path)
    service = AdaptiveSessionService(
        factory, clock=LaufendeUhr(), rubric_evaluator=_RubricStub(accepted=False))
    liste = _liste(service, kurs)
    browser = service.start(_befehl(kurs))
    service.answer(AnswerCommand(
        session_id=browser.session_id, actor_id=P, expected_session_revision=browser.session_revision,
        answer={"text": "Ueber den autorisierten Pfad."},
    ))
    assert _status(service, liste) == ["offen"]

    service.resolve_review(service.pending_reviews()[0]["review_id"], reviewer_id="reviewer-1",
                           decision=entscheidung, score=punkte)

    assert _status(service, liste) == [status]
    engine.dispose()


def test_misslungene_antwort_anderswo_laesst_die_aufgabe_offen(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    _player(service, kurs, "a1", "x")
    assert _status(service, liste) == ["offen"] * 3

    turn = _abgeben(service, liste, 1)

    assert turn.feedback.state == "correct" and turn.audit.already_counted is True
    assert _status(service, liste) == ["bestaetigt", "offen", "offen"]
    engine.dispose()


def test_spaeter_begonnene_liste_hat_die_aufgabe_offen(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    uhr = LaufendeUhr()
    service = AdaptiveSessionService(factory, clock=uhr)
    alte = _liste(service, kurs)
    _player(service, kurs, "a1")
    neue = _liste(service, kurs)

    assert _status(service, neue) == ["offen"] * 3
    uhr.t += timedelta(days=30)  # long due again: the state of the old list stays
    assert _status(service, alte) == ["anderswo_erledigt", "offen", "offen"]
    engine.dispose()


def test_gruppensitzung_bleibt_getrennt(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    gruppe = "gruppe-1"  # a group learns under its own id
    liste = service.start(SessionStartCommand(
        course_id=kurs, actor_id=gruppe, mode="training", blueprint={}, ablauf="liste"))
    _player(service, kurs, "a1")

    assert _status(service, liste, gruppe) == ["offen"] * 3
    assert _player(service, kurs, "a1", person=gruppe)["mastery_applied"] is True  # counts for itself
    engine.dispose()


def test_gleicher_aufgabenschluessel_in_einem_anderen_kurs_erledigt_nichts(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    zweite_engine, _, anderer_kurs = _store(tmp_path)  # the same database, another course with a1 to a3
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    assert _player(service, anderer_kurs, "a1")["score"] == 1.0

    assert _status(service, liste) == ["offen"] * 3
    zweite_engine.dispose()
    engine.dispose()


def test_pruefung_und_uebung_erledigen_einander_nicht(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    pruefung = service.start(SessionStartCommand(
        course_id=kurs, actor_id=P, mode="exam", blueprint={"item_count": 3}))
    pruefung = _antworten(service, pruefung)
    assert _status(service, liste) == ["offen"] * 3

    for aufgabe in ("a1", "a2", "a3"):
        _player(service, kurs, aufgabe)
    stand = service.current(pruefung.session_id, actor_id=P)
    assert (stand.state, stand.task, stand.progress) == ("active", pruefung.task, pruefung.progress)
    with pytest.raises(PermissionError):
        service.bewertungsdaten(stand.session_id, P, stand.session_revision)
    ende = _antworten(service, _antworten(service, stand))
    assert ende.state == "completed" and ende.summary.attempted == 3
    engine.dispose()


def test_anpassende_sitzung_behaelt_ihre_aufgabe(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    browser = service.start(_befehl(kurs))
    _player(service, kurs, _aufgabe(factory, browser))

    stand = service.current(browser.session_id, actor_id=P)
    assert stand.task == browser.task and stand.progress.completed == 0
    assert _antworten(service, stand).audit.already_counted is True
    engine.dispose()


def test_fortsetzen_liefert_die_aeltere_noch_offene_liste(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    aeltere, neuere = _liste(service, kurs), _liste(service, kurs)
    for nummer in (1, 2):  # wrong, so both stay open in the older list
        _abgeben(service, neuere, nummer, "x")
    assert service.resume(course_id=kurs, actor_id=P, herkunft="flaeche").session_id == neuere.session_id
    _player(service, kurs, "a3")

    turn = service.resume(course_id=kurs, actor_id=P, herkunft="flaeche")

    assert turn.session_id == aeltere.session_id and turn.state == "active"
    assert turn.progress.completed == 1
    assert service.ueberblick(course_id=kurs, actor_id=P)["session"]["session_id"] == aeltere.session_id
    assert _zeile(factory, neuere).state == "active"
    engine.dispose()


def _waehrend_der_buchung(service, monkeypatch, tun) -> None:
    """Run `tun` when the next booking waits for the lock: what another session committed meanwhile."""
    sperren, offen = service._lernstand_sperren, [tun]

    def gesperrt(db, **werte) -> None:
        if offen:
            offen.pop()()
        sperren(db, **werte)

    monkeypatch.setattr(service, "_lernstand_sperren", gesperrt)


def test_letzte_eigene_buchung_waehrend_die_vorletzte_anderswo_erledigt_wird(
    tmp_path: Path, monkeypatch
) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    _abgeben(service, liste, 1)
    vor = _vorschau(service, liste, _versuch(service, liste, 3))
    _waehrend_der_buchung(service, monkeypatch, lambda: _player(service, kurs, "a2"))

    turn = service.bestaetigen(session_id=liste.session_id, actor_id=P, vorbewertung_id=vor.id,
                               expected_session_revision=liste.session_revision, attempt_id=vor.attempt_id)

    assert turn.state == "completed" and turn.summary.attempted == 2
    assert _zeile(factory, liste).state == "completed"
    engine.dispose()


def test_waehrend_der_eigenen_bewertung_anderswo_erledigt_wird_noch_gebucht(
    tmp_path: Path, monkeypatch
) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    versuch = _versuch(service, liste, 1)
    _waehrend_der_buchung(service, monkeypatch, lambda: _player(service, kurs, "a1"))

    turn = _antworten(service, liste, attempt_id=versuch)

    assert turn.audit.already_counted is True and turn.progress.completed == 1
    assert _status(service, liste) == ["bestaetigt", "offen", "offen"]
    engine.dispose()


def test_vorschau_einer_anderswo_erledigten_aufgabe_verspricht_nichts(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    uhr = LaufendeUhr()
    service = AdaptiveSessionService(factory, clock=uhr)
    liste = _liste(service, kurs)
    _vorschau(service, liste, _versuch(service, liste, 1))
    assert _begriff(service, kurs, "k1")["vorlaeufig"] > 0.5
    _player(service, kurs, "a1")

    uhr.t += timedelta(days=2)  # due again, but this preview can no longer be booked
    assert _begriff(service, kurs, "k1")["vorlaeufig"] is None
    engine.dispose()


def test_eigene_antwort_in_pruefung_bleibt_bestaetigt_wenn_es_anderswo_geloest_wird(tmp_path: Path) -> None:
    engine, factory, kurs = _open_item_store(tmp_path)
    stub = _RubricStub(accepted=False)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr(), rubric_evaluator=stub)
    liste = _liste(service, kurs)
    browser = service.start(_befehl(kurs))
    antwort = {"text": "Ueber den autorisierten Pfad."}
    service.answer(AnswerCommand(
        session_id=liste.session_id, actor_id=P, expected_session_revision=liste.session_revision,
        answer=antwort, attempt_id=_versuch(service, liste, 1),
    ))
    stub.accepted = True
    anderswo = service.answer(AnswerCommand(
        session_id=browser.session_id, actor_id=P, expected_session_revision=browser.session_revision,
        answer=antwort,
    ))
    assert anderswo.audit.mastery_applied is True and len(service.pending_reviews()) == 1

    eintrag, = service.aufgabenliste(liste.session_id, actor_id=P)

    assert (eintrag.status, eintrag.antwort) == ("bestaetigt", antwort)
    stand = service.current(liste.session_id, actor_id=P)
    assert (stand.progress.completed, stand.progress.total, stand.summary.attempted) == (1, 1, 1)
    engine.dispose()


def test_fortsetzen_baut_nur_den_treffer_auf(tmp_path: Path) -> None:
    """Lists that ended elsewhere stay active for good, so each one skipped must stay cheap."""
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    aelteste = _liste(service, kurs)
    abfragen: list[str] = []

    @event.listens_for(engine, "before_cursor_execute")
    def mitschreiben(connection, cursor, statement, *rest) -> None:
        abfragen.append(statement)

    def beendete_listen(anzahl: int) -> int:
        """Add lists whose rest was done elsewhere; returns the queries one resume takes then."""
        for _ in range(anzahl):
            neuere = _liste(service, kurs)
            for nummer in (1, 2):  # wrong, so both stay open in the oldest list
                _abgeben(service, neuere, nummer, "x")
        _player(service, kurs, "a3")
        abfragen.clear()
        turn = service.resume(course_id=kurs, actor_id=P, herkunft="flaeche")
        assert turn.session_id == aelteste.session_id and turn.task.prompt == "Frage 1?"
        return len(abfragen)

    zwei = beendete_listen(2)
    assert beendete_listen(6) - zwei <= 2 * 6
    engine.dispose()


def test_fortschritt_zaehlt_eine_gleichzeitige_buchung_nicht_doppelt(tmp_path: Path, monkeypatch) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    letzter = _versuch(service, liste, 3)
    for nummer in (1, 2):
        _abgeben(service, liste, nummer)
    _player(service, kurs, "a3")
    ableiten = service._anderswo_erledigt

    def ableiten_dann_bucht_jemand(db, row) -> frozenset[str]:
        ergebnis = ableiten(db, row)
        with factory() as andere, andere.begin():  # its own answer, graded since before the player's
            andere.add(LearningResponse(id=str(uuid4()), attempt_id=letzter, response_revision=1,
                                        answer={"choice_id": "y"}, answer_hash="0" * 64, created_at=Uhr.t))
        return ergebnis

    monkeypatch.setattr(service, "_anderswo_erledigt", ableiten_dann_bucht_jemand)

    stand = service.progress(liste.session_id, actor_id=P)

    assert _anzahl(factory, LearningResponse) == 4
    assert (stand.completed, stand.total) == (3, 3)
    engine.dispose()


def test_in_einer_pruefung_ist_nichts_anderswo_erledigt(tmp_path: Path) -> None:
    engine, factory, kurs = _store(tmp_path)
    service = AdaptiveSessionService(factory, clock=LaufendeUhr())
    liste = _liste(service, kurs)
    _player(service, kurs, "a1")
    with factory() as db, db.no_autoflush:
        row = db.get(LearningSession, liste.session_id)
        assert len(service._anderswo_erledigt(db, row)) == 1
        row.mode = "exam"  # `start` refuses such a list; the derivation must not rely on that
        assert service._anderswo_erledigt(db, row) == frozenset()
    engine.dispose()
