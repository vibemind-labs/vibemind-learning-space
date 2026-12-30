from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text as sql,
)
from sqlalchemy.orm import Mapped, mapped_column

from spaces.learning.services.db.models import Base, utc_now


class GespraechNachricht(Base):
    __tablename__ = "learning_gespraech_nachrichten"
    __table_args__ = (
        UniqueConstraint("course_id", "lfd", name="learning_gespraech_nachrichten_course_lfd_key"),
        CheckConstraint("art IN ('mensch','agent','ausformuliert','bildauswahl')"),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    lfd: Mapped[int] = mapped_column(Integer, nullable=False)
    course_id: Mapped[str] = mapped_column(String(128), nullable=False)
    art: Mapped[str] = mapped_column(String(16), nullable=False)
    text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    task_id: Mapped[str | None] = mapped_column(String(36))
    # "mensch": its latest round; "agent" and "bildauswahl": the round that wrote it.
    runde_id: Mapped[str | None] = mapped_column(String(36))
    author_ref: Mapped[str | None] = mapped_column(String(128))
    daten: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class GespraechRunde(Base):
    __tablename__ = "learning_gespraech_runden"
    __table_args__ = (
        CheckConstraint("art IN ('gespraech','bild_setzen')"),
        CheckConstraint("state IN ('wartet','laeuft','fertig','gestoppt','abgebrochen','fehler')"),
        Index(
            "uq_learning_gespraech_runden_laeuft", "course_id", unique=True,
            postgresql_where=sql("state = 'laeuft'"), sqlite_where=sql("state = 'laeuft'"),
        ),
        Index(
            "uq_learning_gespraech_runden_offen", "nachricht_id", unique=True,
            postgresql_where=sql("state IN ('wartet','laeuft')"),
            sqlite_where=sql("state IN ('wartet','laeuft')"),
        ),
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    course_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    nachricht_id: Mapped[str] = mapped_column(String(36), nullable=False)
    art: Mapped[str] = mapped_column(String(16), nullable=False)
    auftrag: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    person_ref: Mapped[str] = mapped_column(String(128), nullable=False)
    state: Mapped[str] = mapped_column(String(12), nullable=False)
    marke: Mapped[str | None] = mapped_column(String(64))
    stopp: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    zwischentext: Mapped[str] = mapped_column(Text, nullable=False, default="")
    schritt: Mapped[str | None] = mapped_column(Text)
    fehler: Mapped[str | None] = mapped_column(String(40))
    weiter_ab: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gemeldet_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class GespraechAenderung(Base):
    __tablename__ = "learning_gespraech_aenderungen"
    __table_args__ = (
        CheckConstraint(
            "art IN ('fassung','angelegt','geloescht','zurueckgeholt','reihenfolge','titel')"
        ),
    )

    # Counted by the database: several changes of one transaction keep their order.
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    course_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    runde_id: Mapped[str] = mapped_column(String(36), nullable=False, index=True)
    art: Mapped[str] = mapped_column(String(16), nullable=False)
    task_id: Mapped[str | None] = mapped_column(String(36))
    fassung: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=utc_now, nullable=False
    )


class GespraechArbeiter(Base):
    __tablename__ = "learning_gespraech_arbeiter"
    __table_args__ = (CheckConstraint("zustand IN ('bereit','tagesmenge','angehalten')"),)

    name: Mapped[str] = mapped_column(String(16), primary_key=True)
    zustand: Mapped[str] = mapped_column(String(16), nullable=False)
    weiter_ab: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    gesehen_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
