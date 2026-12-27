"""One learning logic: several ways into the same course, one state of the learner."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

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
    assert _player(service, kurs)["mastery_applied"] is True  # booked on revision 2
    vorher = _beherrschung(factory)

    turn = _antworten(service, liste, attempt_id=_versuch(service, liste, 1))

    assert turn.audit.already_counted is True and turn.audit.readback_verified is True
    assert turn.audit.mastery_applied is False and turn.feedback.state == "correct"
    assert _beherrschung(factory) == vorher and _anzahl(factory, MasteryEvidence) == 1

    # The other way round: booked on revision 1, then the player on revision 2.
    assert _antworten(service, liste, attempt_id=_versuch(service, liste, 2)).audit.mastery_applied is True
    assert _player(service, kurs, "a2")["already_counted"] is True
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
    vor = _vorschau(service, liste, _versuch(service, liste, 1))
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
