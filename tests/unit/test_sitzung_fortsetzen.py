from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from pydantic import ValidationError
from sqlalchemy import create_engine, event, select
from sqlalchemy.orm import sessionmaker
from sqlalchemy.orm.attributes import set_committed_value

from spaces.learning.bridge.dispatcher import InMemoryReceiptStore, LearningDispatcher
from spaces.learning.contracts.events import LearningToolName
from spaces.learning.contracts.mcp_models import ToolRequestV1
from spaces.learning.mcp.tools.sessions import (
    AdaptiveSessionGateway,
    build_session_gateways,
)
from spaces.learning.services.adaptive_engine.models import (
    AdaptiveConcept,
    AdaptiveItem,
    ConceptMastery,
    ItemConcept,
    LearningSession,
)
from spaces.learning.services.adaptive_engine.session_service import (
    AdaptiveSessionService,
    AnswerCommand,
    SessionStartCommand,
    herkunft_von,
)
from spaces.learning.services.db.models import Base

ACTOR = "lh-1-test"


# Aufgaben je Kursfassung: 2 ist die hoechste freigegebene, 3 ist nur im Review.
_KATALOG = {
    1: (("alt", "Alt", "approved"),),
    2: (("beta", "Beta", "approved"), ("alpha", "Alpha", "approved")),
    3: (("entwurf", "Entwurf", "review"),),
}


def _build(tmp_path: Path, revisionen: tuple[int, ...] = (1, 2, 3)):
    engine = create_engine(f"sqlite:///{tmp_path / 'resume.db'}")

    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, connection_record) -> None:
        del connection_record
        connection.execute("PRAGMA foreign_keys=ON")

    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    course_id = str(uuid4())
    concepts: dict[str, str] = {}
    for revision in revisionen:
        concepts.update(_revision_nachlegen(factory, course_id, revision))
    return engine, factory, course_id, concepts


def _revision_nachlegen(factory, course_id: str, revision: int) -> dict[str, str]:
    """Legt den Katalog einer Fassung an, auch nachtraeglich neben laufenden Sitzungen."""
    concepts: dict[str, str] = {}
    with factory() as db, db.begin():
        for key, title, status in _KATALOG[revision]:
            concept_id = str(uuid4())
            item_id = str(uuid4())
            concepts[f"{revision}:{key}"] = concept_id
            db.add(
                AdaptiveConcept(
                    id=concept_id,
                    course_id=course_id,
                    course_revision=revision,
                    concept_key=key,
                    title=title,
                )
            )
            db.add(
                AdaptiveItem(
                    id=item_id,
                    course_id=course_id,
                    course_revision=revision,
                    activity_id=f"activity-{revision}-{key}",
                    item_type="single_choice",
                    difficulty=0.3,
                    quality_status=status,
                    expected_answer={"choice_id": "a"},
                    scoring_config={
                        "prompt": "Frage?",
                        "options": [
                            {"id": "a", "label": "Ja"},
                            {"id": "b", "label": "Nein"},
                        ],
                        "source_refs": ["source://course/1"],
                        "hints": ["Hinweis."],
                        "representation": "quiz",
                        "remediation_tags": [],
                    },
                    rubric=[],
                )
            )
            db.add(
                ItemConcept(
                    item_id=item_id,
                    concept_id=concept_id,
                    course_id=course_id,
                    course_revision=revision,
                )
            )
    return concepts


def _start(
    service: AdaptiveSessionService,
    course_id: str,
    revision: int | None,
    herkunft: str | None = None,
    ablauf: str = "anpassend",
):
    return service.start(
        SessionStartCommand(
            course_id=course_id,
            course_revision=revision,
            actor_id=ACTOR,
            mode="training",
            blueprint={"max_attempts": 5},
            ablauf=ablauf,
            herkunft=herkunft,
        )
    )


def _request(
    tool: LearningToolName,
    event_type: str,
    course_id: str,
    payload: dict[str, object],
) -> ToolRequestV1:
    return ToolRequestV1.model_validate(
        {
            "tool": tool.value,
            "event": {
                "event_type": event_type,
                "invocation_id": str(uuid4()),
                "correlation_id": str(uuid4()),
                "actor": {"actor_id": ACTOR, "actor_type": "local_user"},
                "course_id": course_id,
                "payload": payload,
            },
        }
    )


def _resume_request(course_id: str, revision: int) -> ToolRequestV1:
    return _request(
        LearningToolName.SESSION_RESUME,
        "learning.session.resume",
        course_id,
        {"course_revision": revision},
    )


@pytest.mark.parametrize("mitgeschickt", [1, 3, 99, 0, -1, None])
def test_start_nimmt_neuesten_freigegebenen_katalog(
    tmp_path: Path, mitgeschickt: int | None
) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    turn = _start(AdaptiveSessionService(factory), course_id, mitgeschickt)
    with factory() as db:
        assert db.get(LearningSession, turn.session_id).course_revision == 2
        assert db.get(AdaptiveItem, turn.task.id).course_revision == 2
    engine.dispose()


def test_start_ohne_freigegebene_fassung_wird_abgelehnt(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path, revisionen=(3,))
    service = AdaptiveSessionService(factory)
    assert service.neueste_revision(course_id) is None
    with pytest.raises(LookupError, match="adaptive course revision has no approved items"):
        _start(service, course_id, 3)
    engine.dispose()


@pytest.mark.parametrize("ablauf", ["anpassend", "liste"])
def test_start_faellt_nicht_still_auf_eine_alte_fassung_zurueck(tmp_path: Path, ablauf: str) -> None:
    # The newest revision has only tasks this service cannot grade: no session, not one on revision 1.
    engine, factory, course_id, _ = _build(tmp_path, revisionen=(1, 2))
    with factory() as db, db.begin():
        for item in db.scalars(select(AdaptiveItem).where(AdaptiveItem.course_revision == 2)):
            item.item_type = "open"
    service = AdaptiveSessionService(factory)  # without a rubric evaluator
    assert service.neueste_revision(course_id) == 2
    with pytest.raises(LookupError, match="adaptive course revision has no approved items"):
        _start(service, course_id, 1, ablauf=ablauf)
    with factory() as db:
        assert db.scalars(select(LearningSession)).all() == []
    engine.dispose()


def test_ueberblick_nimmt_hoechste_freigegebene_revision(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    result = AdaptiveSessionService(factory).ueberblick(
        course_id=course_id, actor_id=ACTOR
    )
    assert result["course_revision"] == 2
    assert [b["titel"] for b in result["begriffe"]] == ["Alpha", "Beta"]
    engine.dispose()


def test_ueberblick_ohne_items_hat_keine_revision(tmp_path: Path) -> None:
    engine, factory, _, _ = _build(tmp_path)
    result = AdaptiveSessionService(factory).ueberblick(
        course_id=str(uuid4()), actor_id=ACTOR
    )
    assert result["course_revision"] is None
    assert result["begriffe"] == []
    assert result["session"] is None
    engine.dispose()


def test_ueberblick_beherrschung_je_begriff(tmp_path: Path) -> None:
    engine, factory, course_id, concepts = _build(tmp_path)
    with factory() as db, db.begin():
        db.add(
            ConceptMastery(
                actor_id=ACTOR,
                concept_id=concepts["2:alpha"],
                alpha=3.0,
                beta=1.0,
                revision=1,
            )
        )
        db.add(
            ConceptMastery(
                actor_id="lh-2-test",
                concept_id=concepts["2:beta"],
                alpha=1.0,
                beta=1.0,
                revision=1,
            )
        )
    result = AdaptiveSessionService(factory).ueberblick(
        course_id=course_id, actor_id=ACTOR
    )
    by_key = {b["concept_key"]: b["beherrschung"] for b in result["begriffe"]}
    assert by_key == {"alpha": 0.75, "beta": None}
    engine.dispose()


def test_ueberblick_liefert_aktive_sitzung_der_person(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    started = _start(service, course_id, 2, herkunft="flaeche")
    mine = service.ueberblick(course_id=course_id, actor_id=ACTOR)
    assert mine["session"]["session_id"] == started.session_id
    other = service.ueberblick(course_id=course_id, actor_id="lh-2-test")
    assert other["session"] is None
    engine.dispose()


def test_gateway_resume_liefert_none_ohne_aktive_sitzung(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    gateway = AdaptiveSessionGateway(AdaptiveSessionService(factory))
    outcome = gateway.execute(_resume_request(course_id, 2))
    assert outcome.state == "completed"
    assert outcome.result == {"session": None}
    engine.dispose()


def test_gateway_resume_setzt_fort_statt_neu_zu_starten(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    started = _start(service, course_id, 2)
    outcome = AdaptiveSessionGateway(service).execute(_resume_request(course_id, 2))
    session = outcome.result["session"]
    assert session["session_id"] == started.session_id
    assert session["session_revision"] == started.session_revision
    engine.dispose()


def test_resume_ist_lesend_ohne_idempotenzschluessel(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    dispatcher = LearningDispatcher(
        gateways=build_session_gateways(service), receipts=InMemoryReceiptStore()
    )
    result = dispatcher.dispatch(_resume_request(course_id, 2))
    assert result.state == "completed"
    assert result.result == {"session": None}

    started = _start(service, course_id, 2)
    result = dispatcher.dispatch(_resume_request(course_id, 2))
    assert result.state == "completed"
    assert result.result["session"]["session_id"] == started.session_id

    overview = dispatcher.dispatch(
        _request(
            LearningToolName.COURSE_OVERVIEW,
            "learning.course.overview",
            course_id,
            {},
        )
    )
    assert overview.state == "completed"
    assert overview.result["course_revision"] == 2


def test_resume_und_ueberblick_tragen_keinen_ui_intent(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    _start(service, course_id, 2)
    gateway = AdaptiveSessionGateway(service)
    resumed = gateway.execute(_resume_request(course_id, 2))
    assert resumed.result["session"] is not None
    assert resumed.ui_intent is None
    overview = gateway.execute(
        _request(
            LearningToolName.COURSE_OVERVIEW,
            "learning.course.overview",
            course_id,
            {},
        )
    )
    assert overview.ui_intent is None
    engine.dispose()


def _start_mode(
    service: AdaptiveSessionService,
    course_id: str,
    revision: int,
    mode: str,
    herkunft: str | None = None,
):
    return service.start(
        SessionStartCommand(
            course_id=course_id,
            course_revision=revision,
            actor_id=ACTOR,
            mode=mode,
            blueprint={"max_attempts": 5} if mode == "training" else {"item_count": 1},
            herkunft=herkunft,
        )
    )


def test_resume_setzt_sitzung_einer_aelteren_revision_fort(tmp_path: Path) -> None:
    # Ruling K: eine neue Kursrevision darf eine laufende Uebung nicht verwaisen lassen.
    engine, factory, course_id, _ = _build(tmp_path, revisionen=(1,))
    service = AdaptiveSessionService(factory)
    alt = _start(service, course_id, 1)
    liste = _start(service, course_id, 1, herkunft="flaeche")
    _revision_nachlegen(factory, course_id, 2)
    _revision_nachlegen(factory, course_id, 3)
    resumed = service.resume(course_id=course_id, course_revision=2, actor_id=ACTOR)
    assert resumed is not None and resumed.session_id == alt.session_id
    overview = service.ueberblick(course_id=course_id, actor_id=ACTOR)
    assert overview["course_revision"] == 2
    assert overview["session"]["session_id"] == liste.session_id
    outcome = AdaptiveSessionGateway(service).execute(_resume_request(course_id, 2))
    assert outcome.result["session"]["session_id"] == alt.session_id
    engine.dispose()


def _aelter_machen(factory, session_id: str) -> None:
    from datetime import timedelta

    with factory() as db, db.begin():
        row = db.get(LearningSession, session_id)
        row.created_at = row.created_at - timedelta(hours=1)


def test_resume_nimmt_neueste_aktive_uebung(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path, revisionen=(1,))
    service = AdaptiveSessionService(factory)
    alt = _start(service, course_id, 1)
    _aelter_machen(factory, alt.session_id)
    _revision_nachlegen(factory, course_id, 2)
    _revision_nachlegen(factory, course_id, 3)
    neu = _start(service, course_id, 2)
    resumed = service.resume(course_id=course_id, course_revision=1, actor_id=ACTOR)
    assert resumed is not None and resumed.session_id == neu.session_id
    engine.dispose()


@pytest.mark.parametrize("herkunft", ["flaeche", "browser", "agent"])
def test_pruefung_wird_nie_fortgesetzt(tmp_path: Path, herkunft: str) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    wer = {"course_id": course_id, "actor_id": ACTOR, "herkunft": herkunft}
    _start_mode(service, course_id, 2, "exam", herkunft)
    assert service.resume(**wer) is None
    assert service.ueberblick(**wer)["session"] is None
    # Eine Uebung daneben wird gefunden, auch wenn die Pruefung juenger ist.
    uebung = _start(service, course_id, 2, herkunft)
    _aelter_machen(factory, uebung.session_id)
    _start_mode(service, course_id, 2, "exam", herkunft)
    resumed = service.resume(**wer)
    assert resumed is not None and resumed.session_id == uebung.session_id
    assert resumed.mode == "training"
    engine.dispose()


# ---- Offene Pruefungen im Ueberblick (KI-Sperre der Huelle) ----------------------------


def test_ueberblick_nennt_offene_pruefungen_jeder_herkunft(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    wer = {"course_id": course_id, "actor_id": ACTOR}
    assert service.ueberblick(**wer)["offene_pruefungen"] == []
    _start(service, course_id, 2, "browser")  # eine Uebung ist keine Pruefung
    assert service.ueberblick(**wer)["offene_pruefungen"] == []
    pruefungen = [_start_mode(service, course_id, 2, "exam", h) for h in ("browser", "agent", "flaeche")]
    for herkunft in ("flaeche", "browser"):
        offen = service.ueberblick(**wer, herkunft=herkunft)["offene_pruefungen"]
        assert sorted(offen, key=lambda e: e["session_id"]) == sorted(
            ({"session_id": t.session_id, "task_id": t.task.id} for t in pruefungen), key=lambda e: e["session_id"])
    # Nur die eigenen, nur dieser Kurs.
    assert service.ueberblick(course_id=course_id, actor_id="lh-1-andere")["offene_pruefungen"] == []
    assert service.ueberblick(course_id=str(uuid4()), actor_id=ACTOR)["offene_pruefungen"] == []
    engine.dispose()


@pytest.mark.parametrize("state", ["completed", "cancelled"])
def test_ueberblick_nennt_beendete_pruefung_nicht(tmp_path: Path, state: str) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    pruefung = _start_mode(service, course_id, 2, "exam", "browser")
    with factory() as db, db.begin():
        db.get(LearningSession, pruefung.session_id).state = state
    assert service.ueberblick(course_id=course_id, actor_id=ACTOR)["offene_pruefungen"] == []
    engine.dispose()


def test_ueberblick_nennt_offene_pruefung_ohne_freigegebene_fassung(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path, revisionen=(1,))
    service = AdaptiveSessionService(factory)
    pruefung = _start_mode(service, course_id, 1, "exam", "browser")
    with factory() as db, db.begin():
        for item in db.scalars(select(AdaptiveItem)):
            item.quality_status = "review"
    ueberblick = service.ueberblick(course_id=course_id, actor_id=ACTOR)
    assert ueberblick["course_revision"] is None
    assert [e["session_id"] for e in ueberblick["offene_pruefungen"]] == [pruefung.session_id]
    engine.dispose()


def test_pruefung_ohne_aktivitaet_seit_24_stunden_gilt_nicht_als_offen(tmp_path: Path) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    jetzt = [datetime(2026, 12, 1, 8, 0, tzinfo=timezone.utc)]
    service = AdaptiveSessionService(factory, clock=lambda: jetzt[0])
    turn = service.start(SessionStartCommand(
        course_id=course_id, actor_id=ACTOR, mode="exam", blueprint={"item_count": 2}))

    def offen() -> list[str]:
        ueberblick = service.ueberblick(course_id=course_id, actor_id=ACTOR)
        return [e["session_id"] for e in ueberblick["offene_pruefungen"]]

    jetzt[0] += timedelta(hours=24) - timedelta(seconds=1)
    assert offen() == [turn.session_id]
    # Eine Antwort ist Aktivitaet: die Frist beginnt neu. Lesen zaehlt nicht.
    service.answer(AnswerCommand(session_id=turn.session_id, actor_id=ACTOR,
                                 expected_session_revision=turn.session_revision, answer={"choice_id": "a"}))
    jetzt[0] += timedelta(hours=24) - timedelta(seconds=1)
    service.current(turn.session_id, actor_id=ACTOR)
    assert offen() == [turn.session_id]
    jetzt[0] += timedelta(seconds=1)
    assert offen() == []
    # Die Pruefung selbst bleibt, wie sie ist; wer weitermacht, sperrt wieder.
    assert service.current(turn.session_id, actor_id=ACTOR).state == "active"
    engine.dispose()


@pytest.mark.parametrize("wert", [None, "unlesbar"])
def test_pruefung_ohne_lesbaren_zeitpunkt_gilt_als_offen(tmp_path: Path, wert: object) -> None:
    engine, factory, course_id, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    pruefung = _start_mode(service, course_id, 2, "exam", "browser")

    def ohne_zeitpunkt(row: LearningSession, context: object) -> None:
        del context
        set_committed_value(row, "updated_at", wert)

    event.listen(LearningSession, "load", ohne_zeitpunkt)
    try:
        offen = service.ueberblick(course_id=course_id, actor_id=ACTOR)["offene_pruefungen"]
    finally:
        event.remove(LearningSession, "load", ohne_zeitpunkt)
    assert [e["session_id"] for e in offen] == [pruefung.session_id]
    engine.dispose()


# ---- Herkunft: jeder Weg setzt nur eigene Sitzungen fort -------------------------------


def test_browser_und_flaeche_setzen_nur_eigene_fort(tmp_path: Path) -> None:
    engine, factory, c, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    browser = _start(service, c, 2, "browser")
    _aelter_machen(factory, browser.session_id)
    flaeche = _start(service, c, 2, "flaeche", "liste")
    fortgesetzt = service.resume(course_id=c, actor_id=ACTOR, herkunft="browser")
    assert fortgesetzt.session_id == browser.session_id
    ueberblick = service.ueberblick(course_id=c, actor_id=ACTOR)
    assert ueberblick["session"]["session_id"] == flaeche.session_id
    assert service.resume(course_id=c, actor_id=ACTOR, herkunft="agent") is None
    agent = _start(service, c, 2, "agent")
    fortgesetzt = service.resume(course_id=c, actor_id=ACTOR, herkunft="agent")
    assert fortgesetzt.session_id == agent.session_id
    engine.dispose()


def test_leere_herkunft_wird_abgeleitet(tmp_path: Path) -> None:
    engine, factory, c, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    liste = _start(service, c, 2, ablauf="liste")
    anpassend = _start(service, c, 2)
    with factory() as db, db.begin():
        for sitzung in (liste, anpassend):
            db.get(LearningSession, sitzung.session_id).herkunft = None
    ueberblick = service.ueberblick(course_id=c, actor_id=ACTOR)
    assert ueberblick["session"]["session_id"] == liste.session_id
    assert service.resume(course_id=c, actor_id=ACTOR).session_id == anpassend.session_id
    engine.dispose()


@pytest.mark.parametrize(
    ("herkunft", "ablauf", "blueprint", "erwartet"),
    [
        (None, "anpassend", {"source": "lernsequenz"}, "player"),
        (None, "liste", {"source": "lernsequenz"}, "player"),
        (None, "liste", {}, "flaeche"),
        (None, "anpassend", {}, "browser"),
        (None, "anpassend", None, "browser"),
        ("agent", "liste", {}, "agent"),
    ],
)
def test_herkunft_von(herkunft, ablauf, blueprint, erwartet) -> None:
    row = LearningSession(herkunft=herkunft, ablauf=ablauf, blueprint=blueprint)
    assert herkunft_von(row) == erwartet


def test_start_nimmt_player_weder_als_herkunft_noch_als_merkmal(tmp_path: Path) -> None:
    engine, factory, c, _ = _build(tmp_path)
    service = AdaptiveSessionService(factory)
    with pytest.raises(ValidationError):
        _start(service, c, 2, "player")
    turn = service.start(
        SessionStartCommand(
            course_id=c, actor_id=ACTOR, mode="training", blueprint={"source": "lernsequenz"}
        )
    )
    with factory() as db:
        assert db.get(LearningSession, turn.session_id).herkunft == "browser"
    engine.dispose()
