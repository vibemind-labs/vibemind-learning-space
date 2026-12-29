"""Export for the one-time visit backfill: earliest practice per person and course, read only."""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import pytest
from sqlalchemy import create_engine, event
from sqlalchemy.orm import Session

from spaces.learning.huelle.bruecke import gruppen_lern_kennung
from spaces.learning.scripts import besuch_export
from spaces.learning.services.adaptive_engine.models import (
    AdaptiveItem,
    LearningAttempt,
    LearningEvaluation,
    LearningResponse,
    LearningReviewDecision,
    LearningReviewItem,
    LearningSession,
)
from spaces.learning.services.db.models import Base

T0 = datetime(2026, 11, 3, 8, 0, tzinfo=timezone.utc)
KURS_A, KURS_B = sorted(str(uuid4()) for _ in range(2))
ANNA, BEN = "lh-1-user_a", "lh-1-user_b"


def _sitzung(actor: str, kurs: str, tage: int, **felder: object) -> LearningSession:
    wann = T0 + timedelta(days=tage)
    werte: dict[str, object] = {
        "id": str(uuid4()), "course_id": kurs, "course_revision": 1, "actor_id": actor,
        "mode": "training", "state": "active", "revision": 1, "blueprint": {},
        "created_at": wann, "updated_at": wann, **felder,
    }
    return LearningSession(**werte)


@pytest.fixture
def datenbank(tmp_path: Path):
    url = f"sqlite:///{tmp_path / 'export.db'}"
    engine = create_engine(url)
    Base.metadata.create_all(engine)
    yield url, engine
    engine.dispose()


def _fuellen(engine, *zeilen: object) -> None:
    with Session(engine) as db, db.begin():
        db.add_all(zeilen)


def test_eine_zeile_je_person_und_kurs_mit_der_fruehesten_uebung(datenbank) -> None:
    _, engine = datenbank
    _fuellen(
        engine,
        _sitzung(ANNA, KURS_A, 5),
        _sitzung(ANNA, KURS_A, 2, state="completed", course_revision=2, mode="exam"),
        _sitzung(ANNA, KURS_A, 9, herkunft="player"),
        _sitzung(ANNA, KURS_B, 7),
        _sitzung(BEN, KURS_A, 1),
    )
    zeilen, ausgelassen = besuch_export.besuche_lesen(engine)
    assert zeilen == [
        {"actor_id": ANNA, "course_id": KURS_A, "begonnen_am": "2026-11-05T08:00:00+00:00"},
        {"actor_id": ANNA, "course_id": KURS_B, "begonnen_am": "2026-11-10T08:00:00+00:00"},
        {"actor_id": BEN, "course_id": KURS_A, "begonnen_am": "2026-11-04T08:00:00+00:00"},
    ]
    assert ausgelassen == 0


@pytest.mark.parametrize("actor", [ANNA, "lh-1-" + "x" * 123])
def test_gruppenkennungen_fehlen(datenbank, actor: str) -> None:
    _, engine = datenbank
    # Group practice came first, and still does not move the person's own date.
    _fuellen(
        engine,
        _sitzung(gruppen_lern_kennung(actor, 7), KURS_A, 0),
        _sitzung(gruppen_lern_kennung(actor, 7), KURS_B, 0),
        _sitzung(actor, KURS_A, 4),
    )
    zeilen, ausgelassen = besuch_export.besuche_lesen(engine)
    assert [(z["actor_id"], z["course_id"], z["begonnen_am"][:10]) for z in zeilen] == [
        (actor, KURS_A, "2026-11-07")
    ]
    assert ausgelassen == 2


def test_wer_antworten_anderer_prueft_besucht_den_kurs_nicht(datenbank) -> None:
    _, engine = datenbank
    sitzung = _sitzung(ANNA, KURS_A, 3)
    ids = {n: str(uuid4()) for n in ("item", "versuch", "antwort", "ki", "mensch", "offen")}
    bewertung = {
        "response_id": ids["antwort"], "score": 1.0, "confidence": 1.0, "accepted": True,
        "rationale_codes": [], "evaluator_versions": {}, "source_refs": [],
    }
    _fuellen(
        engine,
        sitzung,
        AdaptiveItem(
            id=ids["item"], course_id=KURS_A, course_revision=1, activity_id="a1", item_type="open",
            difficulty=0.5, quality_status="approved", expected_answer={}, scoring_config={}, rubric=[],
        ),
        LearningAttempt(
            id=ids["versuch"], session_id=sitzung.id, item_id=ids["item"], course_id=KURS_A,
            course_revision=1, ordinal=1, selection_reason={},
        ),
        LearningResponse(
            id=ids["antwort"], attempt_id=ids["versuch"], response_revision=1, answer={},
            answer_hash="0" * 64,
        ),
        LearningEvaluation(id=ids["ki"], evaluator_type="rubric", **bewertung),
        LearningEvaluation(id=ids["mensch"], evaluator_type="manual", **bewertung),
        LearningReviewItem(
            id=ids["offen"], request_ref="r1", evaluation_id=ids["ki"], reason_code="x",
            status="resolved", details={},
        ),
        LearningReviewDecision(
            id=str(uuid4()), review_item_id=ids["offen"], ai_evaluation_id=ids["ki"],
            human_evaluation_id=ids["mensch"], decision="confirm", reviewer_id=BEN,
        ),
    )
    zeilen, _ = besuch_export.besuche_lesen(engine)
    assert [z["actor_id"] for z in zeilen] == [ANNA]


def test_export_liest_nur_und_braucht_die_spalte_herkunft_nicht(datenbank) -> None:
    _, engine = datenbank
    _fuellen(engine, _sitzung(ANNA, KURS_A, 1))
    befehle: list[str] = []
    event.listen(
        engine, "before_cursor_execute",
        lambda conn, cursor, statement, *rest: befehle.append(statement),
    )
    besuch_export.besuche_lesen(engine)
    assert befehle and all(b.lstrip().upper().startswith("SELECT") for b in befehle)
    # Also runs on a database before 0023.
    assert not any("herkunft" in b for b in befehle)


def test_main_schreibt_json_zeilen_und_zaehlt_daneben(datenbank, monkeypatch, capsys) -> None:
    url, engine = datenbank
    _fuellen(engine, _sitzung(ANNA, KURS_A, 1), _sitzung(gruppen_lern_kennung(ANNA, 7), KURS_A, 1))
    monkeypatch.setenv("LEARNING_DATABASE_URL", url)
    assert besuch_export.main() == 0
    out, err = capsys.readouterr()
    assert [json.loads(z) for z in out.splitlines()] == [
        {"actor_id": ANNA, "course_id": KURS_A, "begonnen_am": "2026-11-04T08:00:00+00:00"}
    ]
    assert "1 Zeilen" in err and "1 Gruppen" in err and ANNA not in err


def test_main_ohne_adresse_bricht_ab(monkeypatch) -> None:
    monkeypatch.delenv("LEARNING_DATABASE_URL", raising=False)
    with pytest.raises(SystemExit, match="LEARNING_DATABASE_URL"):
        besuch_export.main()


def test_postgres_verbindung_ist_schreibgeschuetzt() -> None:
    """Needs a disposable PostgreSQL; a skip is no evidence."""
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError

    from spaces.learning.deployment.migrate import migrate

    url = os.environ.get("TEST_LEARNING_DATABASE_URL", "").strip()
    if not url:
        pytest.skip("TEST_LEARNING_DATABASE_URL is required for PostgreSQL evidence")
    if not url.startswith("postgresql+psycopg://") or "_test" not in url:
        raise RuntimeError("PostgreSQL evidence requires a dedicated _test database")
    migrate(url)
    engine = create_engine(url)
    try:
        actor = f"lh-1-{uuid4()}"
        _fuellen(engine, _sitzung(actor, KURS_A, 1))
        zeilen, _ = besuch_export.besuche_lesen(engine)
        assert {"actor_id": actor, "course_id": KURS_A,
                "begonnen_am": "2026-11-04T08:00:00+00:00"} in zeilen
        with besuch_export.nur_lesend(engine) as db, pytest.raises(DBAPIError, match="read-only"):
            db.execute(text("DELETE FROM learning_adaptive_sessions"))
    finally:
        engine.dispose()
