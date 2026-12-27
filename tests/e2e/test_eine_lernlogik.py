"""One learning logic: several ways into the same course, one state of the learner."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

from spaces.learning.services.adaptive_engine.models import (
    AdaptiveConcept,
    AdaptiveItem,
    ItemConcept,
)
from spaces.learning.services.adaptive_engine.session_service import (
    AdaptiveSessionService,
    SessionStartCommand,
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
                                {"id": "y", "label": "Ja"}], "source_refs": ["source://s/1"], "hints": []},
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
