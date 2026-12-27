"""Migration 0023: existing sessions get their origin, later rows may leave it empty."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from alembic import command
from sqlalchemy import CheckConstraint, inspect, text
from sqlalchemy.exc import IntegrityError

from spaces.learning.deployment.migrate import _config
from spaces.learning.services.adaptive_engine.models import LearningSession
from spaces.learning.services.db.session import create_learning_engine

TABELLE = "learning_adaptive_sessions"
VORHER = "0022_werkstatt_code_regeln"
NACHHER = "0023_sitzung_herkunft"


def _einfuegen(url: str, zeilen: dict[str, tuple[str, object]]) -> None:
    """Insert {id: (ablauf, blueprint)} the way a service without `herkunft` does."""
    engine = create_learning_engine(url)
    try:
        with engine.begin() as conn:
            for kennung, (ablauf, blueprint) in zeilen.items():
                conn.execute(
                    text(
                        f"INSERT INTO {TABELLE} (id, course_id, course_revision, actor_id, mode, "
                        "state, revision, blueprint, ablauf, created_at, updated_at) VALUES "
                        "(:id, 'c1', 1, 'a1', 'training', 'active', 1, :blueprint, :ablauf, "
                        "'2026-12-01 00:00:00', '2026-12-01 00:00:00')"
                    ),
                    {"id": kennung, "blueprint": json.dumps(blueprint), "ablauf": ablauf},
                )
    finally:
        engine.dispose()


def _herkunft(url: str) -> dict[str, str | None]:
    engine = create_learning_engine(url)
    try:
        with engine.connect() as conn:
            return {
                zeile.id: zeile.herkunft
                for zeile in conn.execute(text(f"SELECT id, herkunft FROM {TABELLE}"))
            }
    finally:
        engine.dispose()


def _checks(url: str) -> set[str]:
    engine = create_learning_engine(url)
    try:
        return {
            " ".join(str(c["sqltext"]).split())
            for c in inspect(engine).get_check_constraints(TABELLE)
        }
    finally:
        engine.dispose()


def _spalten(url: str) -> set[str]:
    engine = create_learning_engine(url)
    try:
        return {c["name"] for c in inspect(engine).get_columns(TABELLE)}
    finally:
        engine.dispose()


def test_0023_ordnet_den_bestand_zu(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    config = _config(url)
    command.upgrade(config, VORHER)
    player = {"source": "lernsequenz", "max_attempts": 10_000}
    _einfuegen(
        url,
        {
            "liste": ("liste", {"max_attempts": 3}),
            "anpassend": ("anpassend", {"max_attempts": 3}),
            "player": ("anpassend", player),
            "player-liste": ("liste", player),
        },
    )

    command.upgrade(config, NACHHER)

    assert _herkunft(url) == {
        "liste": "flaeche",
        "anpassend": "browser",
        "player": "player",
        "player-liste": "player",
    }


@pytest.mark.parametrize("blueprint", [None, [], ["source"], "lernsequenz", 7, {}])
def test_0023_vertraegt_blueprint_ohne_objekt(tmp_path: Path, blueprint: object) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    config = _config(url)
    command.upgrade(config, VORHER)
    _einfuegen(url, {"liste": ("liste", blueprint), "anpassend": ("anpassend", blueprint)})

    command.upgrade(config, NACHHER)

    assert _herkunft(url) == {"liste": "flaeche", "anpassend": "browser"}


def test_0023_laesst_leere_herkunft_zu(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    command.upgrade(_config(url), NACHHER)

    _einfuegen(url, {"spaet": ("liste", {})})

    assert _herkunft(url)["spaet"] is None


def test_0023_behaelt_checks_und_geht_zurueck(tmp_path: Path) -> None:
    url = f"sqlite:///{tmp_path / 'm.db'}"
    config = _config(url)
    command.upgrade(config, VORHER)
    vorher = _checks(url)
    assert len(vorher) >= 4
    _einfuegen(url, {"liste": ("liste", {})})

    command.upgrade(config, NACHHER)
    assert "herkunft" in _spalten(url)
    assert vorher <= _checks(url)

    command.downgrade(config, VORHER)
    assert "herkunft" not in _spalten(url)
    assert _checks(url) == vorher


def test_modell_begrenzt_die_herkunft(tmp_path: Path) -> None:
    namen = {c.name for c in LearningSession.__table__.constraints if isinstance(c, CheckConstraint)}
    assert "ck_learning_adaptive_sessions_herkunft" in namen

    engine = create_learning_engine(f"sqlite:///{tmp_path / 'm.db'}")
    try:
        LearningSession.__table__.create(engine)
        werte = {
            "course_id": "c1", "course_revision": 1, "actor_id": "a1", "mode": "training",
            "state": "active", "revision": 1, "blueprint": {},
        }
        with engine.begin() as conn:
            for herkunft in (None, "flaeche", "browser", "player", "agent"):
                conn.execute(
                    LearningSession.__table__.insert().values(
                        id=str(herkunft), herkunft=herkunft, **werte
                    )
                )
        with pytest.raises(IntegrityError, match="ck_learning_adaptive_sessions_herkunft"):
            with engine.begin() as conn:
                conn.execute(
                    LearningSession.__table__.insert().values(id="x", herkunft="mcp", **werte)
                )
    finally:
        engine.dispose()
