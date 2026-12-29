"""Which Werkstatt tasks their own findings would hold back at the next release, read only.

    python -m spaces.learning.scripts.werkstatt_befunde --database-url-env LEARNING_DATABASE_URL

Takes the NAME of the environment variable with the database address, never the address itself.
Per course: the number of the task in course order, its newest version, how that version came
about (`art`) and the codes that block; no titles, no task or finding texts. What a release checks
beyond the tasks themselves (course rules, form of address across tasks, origin in the published
course) is not listed; it appears when a release is prepared. Checking a number or a graph starts
a child process, so a large stock takes minutes.
"""

from __future__ import annotations

import argparse
import os
from collections.abc import Iterator, Sequence

from sqlalchemy import Engine, event, select

from spaces.learning.services.db.session import build_session_factory, create_learning_engine
from spaces.learning.services.werkstatt.befunde import befunde_je_aufgabe, blockierende, quellen_lesen
from spaces.learning.services.werkstatt.inhalt import fach_aus
from spaces.learning.services.werkstatt.models import WerkstattKurs
from spaces.learning.services.werkstatt.store import WerkstattStore


def nur_lesende_engine(url: str) -> Engine:
    """Every transaction is read only, enforced by the database."""
    engine = create_learning_engine(url)

    @event.listens_for(engine, "begin")
    def _nur_lesen(db) -> None:
        if db.dialect.name == "postgresql":
            db.exec_driver_sql("SET TRANSACTION READ ONLY")
        elif db.dialect.name == "sqlite":
            db.exec_driver_sql("PRAGMA query_only = ON")

    return engine


def zeilen(engine: Engine) -> Iterator[str]:
    factory = build_session_factory(engine)
    store = WerkstattStore(factory)
    with factory() as session:
        kurse = list(session.scalars(select(WerkstattKurs.course_id).order_by(WerkstattKurs.course_id)))
    for course_id in kurse:
        yield f"Kurs {course_id}"
        kurs = store.kurs(course_id)
        fassungen = {a["task_id"]: store.fassungen(a["task_id"]) for a in kurs["aufgaben"]}
        befunde = befunde_je_aufgabe(
            {t: (alle[-1], alle[:-1]) for t, alle in fassungen.items() if alle},
            fach=fach_aus(kurs), quellen=quellen_lesen(factory, kurs),
        )
        gesperrt = False
        for nummer, (task_id, alle) in enumerate(fassungen.items(), start=1):
            if not alle:
                gesperrt = True
                yield f"  Aufgabe {nummer}, ohne Fassung: aufgabe_ohne_fassung"
            elif codes := [b["code"] for b in blockierende(befunde[task_id])]:
                gesperrt = True
                yield f"  Aufgabe {nummer}, Fassung {alle[-1]['number']}, {alle[-1]['art']}: {', '.join(codes)}"
        if not gesperrt:
            yield "  nichts gesperrt"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Aufgaben, die eine Freigabe jetzt sperren wuerden (nur lesend)")
    parser.add_argument("--database-url-env", required=True, metavar="NAME",
                        help="Name der Umgebungsvariable mit der Datenbankadresse")
    name = parser.parse_args(argv).database_url_env
    url = os.environ.get(name, "").strip()
    if not url:
        raise SystemExit(f"{name} fehlt oder ist leer")
    engine = nur_lesende_engine(url)
    try:
        for zeile in zeilen(engine):
            print(zeile)
    finally:
        engine.dispose()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
