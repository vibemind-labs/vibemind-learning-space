"""Gespräch: messages per course, rounds of the agent, their changes and the worker's last sign.

New tables only. The two partial unique indexes keep a course at one running round and a message
at one open round, even when two workers fetch at once.
"""

from __future__ import annotations

from alembic import op
import sqlalchemy as sa


revision = "0024_gespraech"
down_revision = "0023_sitzung_herkunft"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "learning_gespraech_nachrichten",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("lfd", sa.Integer(), nullable=False),
        sa.Column("course_id", sa.String(128), nullable=False),
        sa.Column("art", sa.String(16), nullable=False),
        sa.Column("text", sa.Text(), nullable=False),
        sa.Column("task_id", sa.String(36)),
        sa.Column("runde_id", sa.String(36)),
        sa.Column("author_ref", sa.String(128)),
        sa.Column("daten", sa.JSON(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("course_id", "lfd", name="learning_gespraech_nachrichten_course_lfd_key"),
        sa.CheckConstraint("art IN ('mensch','agent','ausformuliert','bildauswahl')"),
    )
    op.create_table(
        "learning_gespraech_runden",
        sa.Column("id", sa.String(36), primary_key=True),
        sa.Column("course_id", sa.String(128), nullable=False),
        sa.Column("nachricht_id", sa.String(36), nullable=False),
        sa.Column("art", sa.String(16), nullable=False),
        sa.Column("auftrag", sa.JSON(), nullable=False),
        sa.Column("person_ref", sa.String(128), nullable=False),
        sa.Column("state", sa.String(12), nullable=False),
        sa.Column("marke", sa.String(64)),
        sa.Column("stopp", sa.Boolean(), nullable=False),
        sa.Column("zwischentext", sa.Text(), nullable=False),
        sa.Column("schritt", sa.Text()),
        sa.Column("fehler", sa.String(40)),
        sa.Column("weiter_ab", sa.DateTime(timezone=True)),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True)),
        sa.Column("gemeldet_at", sa.DateTime(timezone=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.CheckConstraint("art IN ('gespraech','bild_setzen')"),
        sa.CheckConstraint(
            "state IN ('wartet','laeuft','fertig','gestoppt','abgebrochen','fehler')"
        ),
    )
    op.create_index(
        "ix_learning_gespraech_runden_course_id", "learning_gespraech_runden", ["course_id"]
    )
    op.create_index(
        "uq_learning_gespraech_runden_laeuft", "learning_gespraech_runden", ["course_id"],
        unique=True,
        postgresql_where=sa.text("state = 'laeuft'"), sqlite_where=sa.text("state = 'laeuft'"),
    )
    op.create_index(
        "uq_learning_gespraech_runden_offen", "learning_gespraech_runden", ["nachricht_id"],
        unique=True,
        postgresql_where=sa.text("state IN ('wartet','laeuft')"),
        sqlite_where=sa.text("state IN ('wartet','laeuft')"),
    )
    op.create_table(
        "learning_gespraech_aenderungen",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("course_id", sa.String(128), nullable=False),
        sa.Column("runde_id", sa.String(36), nullable=False),
        sa.Column("art", sa.String(16), nullable=False),
        sa.Column("task_id", sa.String(36)),
        sa.Column("fassung", sa.Integer()),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "art IN ('fassung','angelegt','geloescht','zurueckgeholt','reihenfolge','titel')"
        ),
    )
    op.create_index(
        "ix_learning_gespraech_aenderungen_course_id", "learning_gespraech_aenderungen", ["course_id"]
    )
    op.create_index(
        "ix_learning_gespraech_aenderungen_runde_id", "learning_gespraech_aenderungen", ["runde_id"]
    )
    op.create_table(
        "learning_gespraech_arbeiter",
        sa.Column("name", sa.String(16), primary_key=True),
        sa.Column("zustand", sa.String(16), nullable=False),
        sa.Column("weiter_ab", sa.DateTime(timezone=True)),
        sa.Column("gesehen_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("zustand IN ('bereit','tagesmenge','angehalten')"),
    )


def downgrade() -> None:
    for tabelle in ("arbeiter", "aenderungen", "runden", "nachrichten"):
        op.drop_table(f"learning_gespraech_{tabelle}")
