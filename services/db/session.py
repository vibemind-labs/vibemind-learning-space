from __future__ import annotations

from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker


def create_learning_engine(database_url: str) -> Engine:
    if not database_url.strip():
        raise ValueError("Learning database URL is required")
    # Statement values are what people wrote and who they are: errors must not carry them into a log.
    return create_engine(database_url, pool_pre_ping=True, hide_parameters=True)


def build_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(bind=engine, expire_on_commit=False)
