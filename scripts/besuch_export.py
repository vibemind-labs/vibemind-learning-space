"""Who practised which course since when, for the one-time visit backfill in LearnHouse.

    python -m spaces.learning.scripts.besuch_export > besuche.jsonl

Runs inside the learning-api container (LEARNING_DATABASE_URL from its environment) and only
reads. One JSON line per person and course: {"actor_id", "course_id", "begonnen_am"}; the counts
go to stderr. LearnHouse's scripts/learning_besuch_nachtrag.py takes the file. The lines are
personal data: delete the file afterwards.

The earliest practice is the start of the person's first session, whatever its kind: from now on
LearnHouse records a visit at the same moment, when "Üben" is pressed, answered or not. Attempts
would add nothing, since a session starts with one, and imported ones carry the import's time.
Reviews of other people's answers are no sessions and do not count.
"""

from __future__ import annotations

import json
import os
import re
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone

from sqlalchemy import Connection, Engine, func, select, text

from spaces.learning.services.adaptive_engine.models import LearningSession
from spaces.learning.services.db.session import create_learning_engine

# Group practice runs under its own learner id (huelle/bruecke.py: gruppen_lern_kennung).
_GRUPPE = re.compile(r":g\d+\Z")


@contextmanager
def nur_lesend(engine: Engine) -> Iterator[Connection]:
    with engine.connect() as db:
        if db.dialect.name == "postgresql":
            db.execute(text("SET TRANSACTION READ ONLY"))
        yield db


def _iso(moment: datetime) -> str:
    # SQLite hands timestamps back naive; they were written in UTC.
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment.astimezone(timezone.utc).isoformat()


def besuche_lesen(engine: Engine) -> tuple[list[dict[str, str]], int]:
    """The lines and how many (group id, course) pairs were left out."""
    with nur_lesend(engine) as db:
        gefunden = db.execute(
            select(
                LearningSession.actor_id,
                LearningSession.course_id,
                func.min(LearningSession.created_at),
            ).group_by(LearningSession.actor_id, LearningSession.course_id)
        ).all()
    zeilen = [
        {"actor_id": actor, "course_id": kurs, "begonnen_am": _iso(beginn)}
        for actor, kurs, beginn in gefunden
        if not _GRUPPE.search(actor)
    ]
    zeilen.sort(key=lambda z: (z["actor_id"], z["course_id"]))
    return zeilen, len(gefunden) - len(zeilen)


def main() -> int:
    url = os.environ.get("LEARNING_DATABASE_URL", "").strip()
    if not url:
        raise SystemExit("LEARNING_DATABASE_URL fehlt (im learning-api-Container ausfuehren)")
    engine = create_learning_engine(url)
    try:
        zeilen, ausgelassen = besuche_lesen(engine)
    finally:
        engine.dispose()
    for zeile in zeilen:
        print(json.dumps(zeile, ensure_ascii=False))
    print(
        f"{len(zeilen)} Zeilen, {ausgelassen} Gruppen-Durchlaeufe ausgelassen", file=sys.stderr
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
