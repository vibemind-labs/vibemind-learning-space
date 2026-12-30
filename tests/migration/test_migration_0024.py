"""Migration 0024: the conversation tables come and go without touching anything else."""

from __future__ import annotations

from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import text
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateIndex

from spaces.learning.deployment import migrate as migrate_modul
from spaces.learning.deployment.migrate import _config
from spaces.learning.services.db.models import Base
from spaces.learning.services.db.session import create_learning_engine
from spaces.learning.services.werkstatt.gespraech_models import GespraechRunde

VORHER = "0023_sitzung_herkunft"
NACHHER = "0024_gespraech"
TABELLEN = {
    "learning_gespraech_nachrichten", "learning_gespraech_runden",
    "learning_gespraech_aenderungen", "learning_gespraech_arbeiter",
}


def _schema(url: str) -> dict[str, str]:
    """{name: normalised DDL} of every table and index, automatic ones left out."""
    engine = create_learning_engine(url)
    try:
        with engine.connect() as conn:
            return {
                zeile.name: " ".join(zeile.sql.split())
                for zeile in conn.execute(
                    text("SELECT name, sql FROM sqlite_master WHERE sql IS NOT NULL")
                )
            }
    finally:
        engine.dispose()


def _stand(url: str) -> str:
    engine = create_learning_engine(url)
    try:
        with engine.connect() as conn:
            return conn.execute(text("SELECT version_num FROM learning_alembic_version")).scalar_one()
    finally:
        engine.dispose()


def test_0024_hoch_runter_hoch(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    config = _config(url)
    command.upgrade(config, VORHER)
    vorher = _schema(url)

    command.upgrade(config, NACHHER)
    nachher = _schema(url)
    assert {n for n in nachher.keys() - vorher.keys() if not n.startswith(("ix_", "uq_"))} == TABELLEN
    assert {n: nachher[n] for n in vorher} == vorher

    command.downgrade(config, VORHER)
    assert _schema(url) == vorher

    command.upgrade(config, NACHHER)
    assert _schema(url) == nachher


def test_0024_und_modelle_ergeben_dasselbe(tmp_path: Path) -> None:
    migriert, modelle = (f"sqlite:///{tmp_path / name}" for name in ("m.db", "modelle.db"))
    command.upgrade(_config(migriert), NACHHER)
    engine = create_learning_engine(modelle)
    try:
        Base.metadata.create_all(engine, tables=[Base.metadata.tables[t] for t in TABELLEN])
    finally:
        engine.dispose()

    aus_modellen = _schema(modelle)
    assert TABELLEN < aus_modellen.keys()
    assert {n: ddl for n, ddl in _schema(migriert).items() if "gespraech" in n} == aus_modellen


def test_teilweise_eindeutig_auch_auf_postgresql() -> None:
    ddl = {
        index.name: str(CreateIndex(index).compile(dialect=postgresql.dialect()))
        for index in GespraechRunde.__table__.indexes
        if index.unique
    }
    assert ddl == {
        "uq_learning_gespraech_runden_laeuft": (
            "CREATE UNIQUE INDEX uq_learning_gespraech_runden_laeuft "
            "ON learning_gespraech_runden (course_id) WHERE state = 'laeuft'"
        ),
        "uq_learning_gespraech_runden_offen": (
            "CREATE UNIQUE INDEX uq_learning_gespraech_runden_offen "
            "ON learning_gespraech_runden (nachricht_id) WHERE state IN ('wartet','laeuft')"
        ),
    }


def test_zurueck_nimmt_nur_die_eine_angabe(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    monkeypatch.setenv("LEARNING_DATABASE_URL", url)
    assert migrate_modul.main([]) == 0
    assert _stand(url) == NACHHER

    for falsch in (["--zurueck"], ["--zurueck", "0022_werkstatt_code_regeln"], ["--zurueck", "base"], ["x"]):
        with pytest.raises(SystemExit):
            migrate_modul.main(falsch)
    assert _stand(url) == NACHHER

    assert migrate_modul.main(["--zurueck", VORHER]) == 0
    assert _stand(url) == VORHER
    assert not TABELLEN & _schema(url).keys()

    assert migrate_modul.main([]) == 0
    assert _stand(url) == NACHHER
