from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
import threading
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event, func, select
from sqlalchemy.orm import sessionmaker

from spaces.learning.services.adaptive_engine.models import (
    AdaptiveConcept,
    AdaptiveItem,
    ConceptMastery,
    ItemConcept,
    LearningAttempt,
    LearningEvaluation,
    LearningResponse,
    LearningReviewItem,
    LearningSession,
    MasteryEvidence,
    ReviewSchedule,
)
from spaces.learning.services.adaptive_engine.session_service import (
    AdaptiveSessionService,
    AnswerCommand,
    SessionStartCommand,
)
from spaces.learning.services.db.models import Base
from spaces.learning.deployment.migrate import migrate
from spaces.learning.services.evaluation.schemas import (
    CriterionEvaluation,
    RubricDecision,
)


NOW = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)


def _richtig(turn) -> str:
    """The correct option by its id: the shown order is shuffled when served."""
    return next(o.id for o in turn.task.options if o.id.startswith("correct-"))


def _falsch(turn) -> str:
    return next(o.id for o in turn.task.options if not o.id.startswith("correct-"))


@pytest.fixture()
def adaptive_session_store(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'session.db'}")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, connection_record) -> None:
        del connection_record
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    course_id, concept_id = _seed_catalog(factory)
    try:
        yield factory, course_id, concept_id
    finally:
        engine.dispose()


@pytest.fixture()
def postgres_adaptive_session_store():
    database_url = os.environ.get("TEST_LEARNING_DATABASE_URL", "").strip()
    if not database_url:
        pytest.skip("TEST_LEARNING_DATABASE_URL is required for PostgreSQL evidence")
    if not database_url.startswith("postgresql+psycopg://") or "_test" not in database_url:
        raise RuntimeError("PostgreSQL e2e requires a dedicated _test database")
    migrate(database_url)
    engine = create_engine(database_url, pool_pre_ping=True)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    course_id, concept_id = _seed_catalog(factory)
    try:
        yield factory, course_id, concept_id
    finally:
        engine.dispose()


def _seed_catalog(factory):
    course_id = str(uuid4())
    concept_id = str(uuid4())
    with factory() as session, session.begin():
        session.add(
            AdaptiveConcept(
                id=concept_id,
                course_id=course_id,
                course_revision=1,
                concept_key="rag.authority",
                title="Quellenautoritaet",
            )
        )
        for index in range(1, 20):
            item_id = str(uuid4())
            choice_id = f"correct-{index}"
            session.add(
                AdaptiveItem(
                    id=item_id,
                    course_id=course_id,
                    course_revision=1,
                    activity_id=f"activity-{index}",
                    item_type="single_choice",
                    difficulty=index / 20,
                    quality_status="approved",
                    expected_answer={"choice_id": choice_id},
                    scoring_config={
                        "prompt": f"Welche Aussage gilt auf Stufe {index}?",
                        "options": [
                            {"id": choice_id, "label": "Quellen zuerst pruefen"},
                            {"id": f"wrong-{index}", "label": "Antwort frei erfinden"},
                        ],
                        "source_refs": [f"source://rag/{index}"],
                        "hints": ["Pruefe zuerst die freigegebene Quelle."],
                        "representation": "quiz" if index % 2 else "worked_example",
                        "remediation_tags": ["authority_bypass"] if index % 2 == 0 else [],
                    },
                    rubric=[],
                )
            )
            session.add(
                ItemConcept(
                    item_id=item_id,
                    concept_id=concept_id,
                    course_id=course_id,
                    course_revision=1,
                )
            )
    return course_id, concept_id


def _service(store) -> AdaptiveSessionService:
    factory, _, _ = store
    return AdaptiveSessionService(factory, clock=lambda: NOW)


class _RubricStub:
    def __init__(self, *, accepted: bool) -> None:
        self.accepted = accepted

    def evaluate(self, request) -> RubricDecision:
        return RubricDecision(
            evaluation_id=request.evaluation_id,
            response_id=request.response_id,
            score=0.8,
            confidence=0.9 if self.accepted else 0.4,
            accepted=self.accepted,
            rationale_codes=["rubric_accepted" if self.accepted else "low_confidence"],
            criterion_results=[
                CriterionEvaluation(
                    criterion_id="authority",
                    awarded_points=0.8,
                    feedback="Die Antwort nutzt den autorisierten Pfad.",
                    source_refs=["source://authority/1"],
                )
            ],
            misconception_tags=[],
            evaluator_versions={
                "model": "stub-v1",
                "prompt": "rubric-prompt-v1",
                "sources": "course-1",
            },
            source_refs=["source://authority/1"],
            evidence_ref="openfang://completion/stub-1",
        )


def _open_item_store(tmp_path: Path):
    engine = create_engine(f"sqlite:///{tmp_path / 'open-session.db'}")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, connection_record) -> None:
        del connection_record
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    course_id = str(uuid4())
    concept_id = str(uuid4())
    item_id = str(uuid4())
    with factory() as db, db.begin():
        db.add(
            AdaptiveConcept(
                id=concept_id,
                course_id=course_id,
                course_revision=1,
                concept_key="authority.case",
                title="Authority case",
            )
        )
        db.add(
            AdaptiveItem(
                id=item_id,
                course_id=course_id,
                course_revision=1,
                activity_id="authority-case",
                item_type="case",
                difficulty=0.5,
                quality_status="approved",
                expected_answer={"text": "Use the authorized path."},
                scoring_config={
                    "prompt": "Begruende den autorisierten Ausfuehrungspfad.",
                    "options": [],
                    "source_refs": ["source://authority/1"],
                    "hints": ["Pruefe die Autoritaetskette."],
                    "representation": "case",
                    "remediation_tags": [],
                    "model_version": "stub-v1",
                    "source_version": "course-1",
                },
                rubric=[
                    {
                        "criterion_id": "authority",
                        "description": "Uses the authorized execution path.",
                        "points": 1,
                    }
                ],
            )
        )
        db.add(
            ItemConcept(
                item_id=item_id,
                concept_id=concept_id,
                course_id=course_id,
                course_revision=1,
            )
        )
    return engine, factory, course_id


def test_training_session_resumes_and_persists_audited_feedback(
    adaptive_session_store,
) -> None:
    _, course_id, concept_id = adaptive_session_store
    service = _service(adaptive_session_store)
    turn = service.start(
        SessionStartCommand(
            course_id=course_id,
            course_revision=1,
            actor_id="student-1",
            mode="training",
            blueprint={"max_attempts": 4},
        )
    )

    assert turn.task is not None
    assert turn.progress.completed == 0
    assert turn.progress.total == 4
    assert turn.task.expected_answer is None
    assert service.hint(turn.session_id, actor_id="student-1") == (
        "Pruefe zuerst die freigegebene Quelle."
    )

    answered = service.answer(
        AnswerCommand(
            session_id=turn.session_id,
            actor_id="student-1",
            expected_session_revision=turn.session_revision,
            answer={"choice_id": _richtig(turn)},
        )
    )

    assert answered.feedback is not None
    assert answered.feedback.score == 1
    assert answered.feedback.state == "correct"
    assert answered.task is not None
    assert answered.task.id != turn.task.id
    assert answered.progress.completed == 1
    assert answered.audit.evaluation_id is not None
    assert answered.audit.mastery_applied is True
    assert answered.audit.readback_verified is True

    resumed = service.resume(
        course_id=course_id, course_revision=1, actor_id="student-1"
    )
    assert resumed is not None
    assert resumed.session_id == turn.session_id
    assert resumed.task == answered.task
    assert resumed.session_revision == answered.session_revision

    factory, _, _ = adaptive_session_store
    with factory() as session:
        assert session.scalar(select(func.count(LearningResponse.id))) == 1
        assert session.scalar(select(func.count(LearningEvaluation.id))) == 1
        assert session.scalar(select(func.count(MasteryEvidence.id))) == 1
        mastery = session.get(
            ConceptMastery,
            {"actor_id": "student-1", "concept_id": concept_id},
        )
        review = session.get(
            ReviewSchedule,
            {"actor_id": "student-1", "concept_id": concept_id},
        )
    assert mastery is not None and mastery.alpha > 2
    assert review is not None and review.last_evaluation_id == answered.audit.evaluation_id


def test_exam_uses_frozen_blueprint_and_withholds_feedback_until_summary(
    adaptive_session_store,
) -> None:
    _, course_id, _ = adaptive_session_store
    service = _service(adaptive_session_store)
    turn = service.start(
        SessionStartCommand(
            course_id=course_id,
            course_revision=1,
            actor_id="student-exam",
            mode="exam",
            blueprint={
                "item_count": 3,
                "item_types": ["single_choice"],
                "difficulty_bands": [[0.0, 0.4], [0.4, 0.7], [0.7, 1.0]],
            },
        )
    )
    selected = []
    for index in range(3):
        assert turn.task is not None
        selected.append(turn.task.id)
        with pytest.raises(PermissionError, match="exam"):
            service.hint(turn.session_id, actor_id="student-exam")
        turn = service.answer(
            AnswerCommand(
                session_id=turn.session_id,
                actor_id="student-exam",
                expected_session_revision=turn.session_revision,
                answer={"choice_id": _richtig(turn)},
            )
        )
        if index < 2:
            assert turn.feedback is None
            assert turn.summary is None

    assert len(set(selected)) == 3
    assert turn.task is None
    assert turn.state == "completed"
    assert turn.summary is not None
    assert turn.summary.correct == 3
    assert turn.summary.partial == 0
    assert turn.summary.score == 1
    assert len(turn.summary.results) == 3
    # Das Urteil je Aufgabe kommt mit: wer zaehlt, rechnet die Grenzen nicht nach.
    assert [r.state for r in turn.summary.results] == ["correct"] * 3


def test_synthetic_learner_progresses_and_failure_schedules_remediation(
    adaptive_session_store,
) -> None:
    factory, course_id, concept_id = adaptive_session_store
    service = _service(adaptive_session_store)
    turn = service.start(
        SessionStartCommand(
            course_id=course_id,
            course_revision=1,
            actor_id="student-trajectory",
            mode="training",
            blueprint={"max_attempts": 30},
        )
    )
    difficulties = []
    remediation_seen = False
    for index in range(30):
        assert turn.task is not None
        difficulties.append(turn.task.difficulty)
        correct = index != 8
        answer_id = _richtig(turn) if correct else _falsch(turn)
        turn = service.answer(
            AnswerCommand(
                session_id=turn.session_id,
                actor_id="student-trajectory",
                expected_session_revision=turn.session_revision,
                answer={"choice_id": answer_id},
            )
        )
        if index == 8:
            with factory() as session:
                review = session.get(
                    ReviewSchedule,
                    {"actor_id": "student-trajectory", "concept_id": concept_id},
                )
            assert review is not None
            assert review.alternate_representation_required is True
        if turn.task is not None and turn.task.representation == "worked_example":
            remediation_seen = True

    assert turn.state == "completed"
    assert difficulties[-1] > difficulties[0]
    assert remediation_seen is True
    with factory() as session:
        assert session.scalar(select(func.count(LearningAttempt.id))) == 30
        assert session.scalar(select(func.count(LearningEvaluation.id))) == 30


def test_postgres_session_transaction_has_terminal_readback_and_audit(
    postgres_adaptive_session_store,
) -> None:
    factory, course_id, _ = postgres_adaptive_session_store
    service = AdaptiveSessionService(factory, clock=lambda: NOW)
    turn = service.start(
        SessionStartCommand(
            course_id=course_id,
            course_revision=1,
            actor_id="postgres-student",
            mode="training",
            blueprint={"max_attempts": 1},
        )
    )
    assert turn.task is not None
    completed = service.answer(
        AnswerCommand(
            session_id=turn.session_id,
            actor_id="postgres-student",
            expected_session_revision=turn.session_revision,
            answer={"choice_id": _richtig(turn)},
        )
    )
    assert completed.state == "completed"
    assert completed.audit.readback_verified is True
    with factory() as db:
        response = db.scalar(select(LearningResponse))
        evaluation = db.scalar(select(LearningEvaluation))
        evidence = db.scalar(select(MasteryEvidence))
    assert response is not None
    assert evaluation is not None and evaluation.response_id == response.id
    assert evidence is not None and evidence.evaluation_id == evaluation.id


def _gleichzeitig(*wege) -> list[BaseException]:
    """Run the calls in threads that start together; returns what they raised."""
    start, fehler = threading.Barrier(len(wege)), []

    def lauf(weg) -> None:
        try:
            start.wait(timeout=10)
            weg()
        except BaseException as error:  # noqa: BLE001 - the test reports it
            fehler.append(error)

    faeden = [threading.Thread(target=lauf, args=(weg,), daemon=True) for weg in wege]
    for faden in faeden:
        faden.start()
    for faden in faeden:
        faden.join(timeout=30)
    assert not any(faden.is_alive() for faden in faeden), "a call is still waiting for a lock"
    return fehler


def _anzahl_evidenz(factory, course_id: str) -> int:
    with factory() as db:
        return db.scalar(
            select(func.count(MasteryEvidence.id))
            .join(AdaptiveConcept, AdaptiveConcept.id == MasteryEvidence.concept_id)
            .where(AdaptiveConcept.course_id == course_id)
        )


def _browser_antwort(service, course_id: str, actor_id: str) -> tuple[str, AnswerCommand]:
    """A running browser session: the activity of its task and the right answer to it."""
    turn = service.start(SessionStartCommand(
        course_id=course_id, actor_id=actor_id, mode="training", blueprint={"max_attempts": 2}))
    return _richtig(turn).replace("correct-", "activity-"), AnswerCommand(
        session_id=turn.session_id, actor_id=actor_id,
        expected_session_revision=turn.session_revision, answer={"choice_id": _richtig(turn)},
    )


def test_gleichzeitige_antworten_ueber_zwei_wege_zaehlen_einmal(
    postgres_adaptive_session_store, monkeypatch
) -> None:
    """Without the lock both ways pass the gate before either has booked, and both count.

    With it the second way cannot reach the gate, so the first one's wait runs out.
    """
    factory, course_id, _ = postgres_adaptive_session_store
    service = _service(postgres_adaptive_session_store)
    aufgabe, antwort = _browser_antwort(service, course_id, "zwei-wege")
    # Another task of the same concept first: the mastery row exists, so a missing lock shows as
    # a second evidence and not as a primary key conflict on that row.
    andere = 1 if aufgabe != "activity-1" else 2
    service.record_sequence_answer(
        actor_id="zwei-wege", course_id=course_id, activity_id=f"activity-{andere}",
        selected=[f"correct-{andere}"])
    assert _anzahl_evidenz(factory, course_id) == 1
    am_tor, zaehlt = threading.Barrier(2), service._zaehlt

    def zaehlt_und_wartet(*args, **kwargs) -> bool:
        ergebnis = zaehlt(*args, **kwargs)
        try:
            am_tor.wait(timeout=3)
        except threading.BrokenBarrierError:
            pass
        return ergebnis

    monkeypatch.setattr(service, "_zaehlt", zaehlt_und_wartet)

    fehler = _gleichzeitig(
        lambda: service.answer(antwort),
        lambda: service.record_sequence_answer(
            actor_id="zwei-wege", course_id=course_id, activity_id=aufgabe,
            selected=[antwort.answer["choice_id"]]),
    )

    assert fehler == [] and _anzahl_evidenz(factory, course_id) == 2  # the other task and this one


def test_gleichzeitige_erste_player_antworten_teilen_eine_sitzung(postgres_adaptive_session_store) -> None:
    factory, course_id, _ = postgres_adaptive_session_store
    service = _service(postgres_adaptive_session_store)

    fehler = _gleichzeitig(*(
        lambda nummer=nummer: service.record_sequence_answer(
            actor_id="player", course_id=course_id, activity_id=f"activity-{nummer}",
            selected=[f"correct-{nummer}"])
        for nummer in (1, 2)
    ))

    assert fehler == [] and _anzahl_evidenz(factory, course_id) == 2
    with factory() as db:
        assert db.scalar(select(func.count(LearningSession.id)).where(
            LearningSession.course_id == course_id)) == 1


def test_player_wartet_nicht_auf_die_bewertung_einer_anderen_sitzung(
    postgres_adaptive_session_store, monkeypatch
) -> None:
    factory, course_id, _ = postgres_adaptive_session_store
    langsam, player = _service(postgres_adaptive_session_store), _service(postgres_adaptive_session_store)
    aufgabe, antwort = _browser_antwort(langsam, course_id, "waehrend-der-bewertung")
    bewertet, weiter, bewerten = threading.Event(), threading.Event(), langsam._bewerten

    def warten(*args, **kwargs):
        bewertet.set()  # `answer` holds its session row here
        assert weiter.wait(timeout=20)
        return bewerten(*args, **kwargs)

    monkeypatch.setattr(langsam, "_bewerten", warten)
    ergebnis: list[dict[str, object]] = []

    def erst_der_player() -> None:
        assert bewertet.wait(timeout=10)
        faden = threading.Thread(target=lambda: ergebnis.append(player.record_sequence_answer(
            actor_id="waehrend-der-bewertung", course_id=course_id, activity_id=aufgabe,
            selected=[antwort.answer["choice_id"]])), daemon=True)
        faden.start()
        faden.join(timeout=5)
        try:
            assert not faden.is_alive(), "the player waits for the other session's grading"
        finally:
            weiter.set()

    assert _gleichzeitig(lambda: langsam.answer(antwort), erst_der_player) == []
    assert ergebnis[0]["mastery_applied"] is True and _anzahl_evidenz(factory, course_id) == 1


@pytest.mark.parametrize("accepted", [True, False])
def test_open_response_uses_rubric_boundary_for_mastery_or_review(
    tmp_path: Path, accepted: bool
) -> None:
    engine, factory, course_id = _open_item_store(tmp_path)
    service = AdaptiveSessionService(
        factory,
        clock=lambda: NOW,
        rubric_evaluator=_RubricStub(accepted=accepted),
    )
    turn = service.start(
        SessionStartCommand(
            course_id=course_id,
            course_revision=1,
            actor_id=f"rubric-{accepted}",
            mode="training",
            blueprint={"max_attempts": 1},
        )
    )
    assert turn.task is not None and turn.task.type == "case"
    completed = service.answer(
        AnswerCommand(
            session_id=turn.session_id,
            actor_id=f"rubric-{accepted}",
            expected_session_revision=turn.session_revision,
            answer={"text": "Use the authorized path because it is auditable."},
        )
    )
    assert completed.state == "completed"
    assert completed.audit.mastery_applied is accepted
    with factory() as db:
        reviews = db.scalar(select(func.count(LearningReviewItem.id)))
        evidence = db.scalar(select(func.count(MasteryEvidence.id)))
    assert reviews == (0 if accepted else 1)
    assert evidence == (1 if accepted else 0)
    engine.dispose()


def test_partial_rubric_answer_returns_feedback_per_criterion(tmp_path: Path) -> None:
    engine, factory, course_id = _open_item_store(tmp_path)
    service = AdaptiveSessionService(
        factory, clock=lambda: NOW, rubric_evaluator=_RubricStub(accepted=True)
    )
    turn = service.start(
        SessionStartCommand(
            course_id=course_id, course_revision=1, actor_id="crit-1",
            mode="training", blueprint={"max_attempts": 2},
        )
    )
    answered = service.answer(
        AnswerCommand(
            session_id=turn.session_id, actor_id="crit-1",
            expected_session_revision=turn.session_revision,
            answer={"text": "Teilweise richtig."},
        )
    )
    assert answered.feedback is not None
    assert len(answered.feedback.criteria) == 1
    crit = answered.feedback.criteria[0]
    assert crit.criterion_id == "authority"
    assert crit.description == "Uses the authorized execution path."
    assert crit.score == pytest.approx(0.8)
    assert crit.feedback == "Die Antwort nutzt den autorisierten Pfad."
    assert answered.feedback.model_dump(mode="json")["criteria"][0]["criterion_id"] == "authority"
    # The feedback is not persisted: a resumed session shows the next task, no feedback.
    resumed = service.resume(course_id=course_id, course_revision=1, actor_id="crit-1")
    assert resumed is not None and resumed.feedback is None
    engine.dispose()


def test_deterministic_answer_has_no_criteria(adaptive_session_store) -> None:
    _, course_id, _ = adaptive_session_store
    service = _service(adaptive_session_store)
    turn = service.start(
        SessionStartCommand(
            course_id=course_id, course_revision=1, actor_id="crit-2",
            mode="training", blueprint={"max_attempts": 2},
        )
    )
    answered = service.answer(
        AnswerCommand(
            session_id=turn.session_id, actor_id="crit-2",
            expected_session_revision=turn.session_revision,
            answer={"choice_id": _richtig(turn)},
        )
    )
    assert answered.feedback is not None
    assert answered.feedback.criteria == ()


def test_unaccepted_rubric_answer_hides_criteria(tmp_path: Path) -> None:
    engine, factory, course_id = _open_item_store(tmp_path)
    service = AdaptiveSessionService(
        factory, clock=lambda: NOW, rubric_evaluator=_RubricStub(accepted=False)
    )
    turn = service.start(
        SessionStartCommand(
            course_id=course_id, course_revision=1, actor_id="crit-3",
            mode="training", blueprint={"max_attempts": 2},
        )
    )
    answered = service.answer(
        AnswerCommand(
            session_id=turn.session_id, actor_id="crit-3",
            expected_session_revision=turn.session_revision,
            answer={"text": "Unsicher."},
        )
    )
    assert answered.feedback is not None
    assert answered.feedback.state == "needs_review"
    assert answered.feedback.criteria == ()
    engine.dispose()
