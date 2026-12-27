"""Herkunft: a session records which way in it was started from.

`learning_adaptive_sessions.herkunft` is "flaeche", "browser", "player" or "agent". The column
stays nullable without a default: a service that does not know it yet keeps inserting, and an
empty value is derived on reading by the same rule this backfill applies. The player's marker in
the blueprint wins over `ablauf`; a blueprint that is no object carries no marker.

Plain ALTERs only, as in 0021: on SQLite a batch rebuild would drop the unnamed CHECKs, so the
new CHECK is created on PostgreSQL only (the model carries it for create_all).
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0023_sitzung_herkunft"
down_revision = "0022_werkstatt_code_regeln"
branch_labels = None
depends_on = None

_SITZUNGEN = sa.table(
    "learning_adaptive_sessions",
    sa.column("id", sa.String),
    sa.column("ablauf", sa.String),
    sa.column("blueprint", sa.JSON),
    sa.column("herkunft", sa.String),
)


def _postgres() -> bool:
    return op.get_bind().dialect.name == "postgresql"


def _herkunft(ablauf: str, blueprint: object) -> str:
    if isinstance(blueprint, dict) and blueprint.get("source") == "lernsequenz":
        return "player"
    return "flaeche" if ablauf == "liste" else "browser"


def upgrade() -> None:
    op.add_column(
        "learning_adaptive_sessions", sa.Column("herkunft", sa.String(16), nullable=True)
    )
    if _postgres():
        op.create_check_constraint(
            "ck_learning_adaptive_sessions_herkunft",
            "learning_adaptive_sessions",
            "herkunft IS NULL OR herkunft IN ('flaeche','browser','player','agent')",
        )
    bind = op.get_bind()
    zeilen = bind.execute(
        sa.select(_SITZUNGEN.c.id, _SITZUNGEN.c.ablauf, _SITZUNGEN.c.blueprint)
    ).all()
    for zeile in zeilen:
        bind.execute(
            sa.update(_SITZUNGEN)
            .where(_SITZUNGEN.c.id == zeile.id)
            .values(herkunft=_herkunft(zeile.ablauf, zeile.blueprint))
        )


def downgrade() -> None:
    if _postgres():
        op.drop_constraint(
            "ck_learning_adaptive_sessions_herkunft", "learning_adaptive_sessions", type_="check"
        )
    op.drop_column("learning_adaptive_sessions", "herkunft")
