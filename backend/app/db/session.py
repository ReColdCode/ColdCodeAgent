from collections.abc import Generator

from sqlalchemy import create_engine, event
from sqlalchemy.orm import DeclarativeBase, Session, sessionmaker

from app.agent.event_bus import agent_event_bus
from app.agent.event_publish import PENDING_EVENT_PUBLISH_KEY
from app.core.config import settings
from app.db.bootstrap import ensure_mysql_database_exists


class Base(DeclarativeBase):
    pass


engine = create_engine(
    settings.sqlalchemy_database_url,
    connect_args={"check_same_thread": False}
    if settings.sqlalchemy_database_url.startswith("sqlite")
    else {},
    pool_pre_ping=True,
)

SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False, expire_on_commit=False)


@event.listens_for(Session, "after_commit")
def publish_agent_events_after_commit(session: Session) -> None:
    rows = list(session.info.pop(PENDING_EVENT_PUBLISH_KEY, []))
    for row in rows:
        agent_event_bus.publish(row)


@event.listens_for(Session, "after_rollback")
def clear_agent_events_after_rollback(session: Session) -> None:
    session.info.pop(PENDING_EVENT_PUBLISH_KEY, None)


def get_db() -> Generator[Session, None, None]:
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()


def init_db() -> None:
    ensure_mysql_database_exists()

    from app.agent.schema import ensure_agent_schema
    from app.db import tables  # noqa: F401
    from app.services.chat_store import chat_store
    from app.services.runtime_services import runtime_services

    Base.metadata.create_all(bind=engine)
    ensure_agent_schema()
    runtime_services.approval_service.ensure_schema()
    runtime_services.session_memory.ensure_schema()
    runtime_services.handoff_store.ensure_schema()
    with SessionLocal() as db:
        chat_store.ensure_seed_data(db)
