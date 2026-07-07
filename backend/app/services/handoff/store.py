from __future__ import annotations

import json
from datetime import datetime
from typing import Any

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, select
from sqlalchemy.orm import Session

from app.agent.events import new_agent_id
from app.core.compat import utc_now
from app.db.session import engine
from app.services.handoff.models import (
    HandoffPackage,
    HandoffPackageContent,
    HandoffPackageStatus,
)

metadata = MetaData()
handoff_package_table = Table(
    "codeagent_handoff_packages",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("project_id", String(64), nullable=False, index=True),
    Column("source_session_id", String(64), nullable=False, index=True),
    Column("target_session_id", String(64), nullable=True, index=True),
    Column("title", String(256), nullable=False),
    Column("status", String(32), nullable=False),
    Column("content_json", Text, nullable=False),
    Column("source_event_ids_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
    Column("confirmed_at", DateTime(timezone=True), nullable=True),
    Column("used_at", DateTime(timezone=True), nullable=True),
)


class HandoffStore:
    def ensure_schema(self) -> None:
        metadata.create_all(bind=engine, tables=[handoff_package_table])

    def create_draft(
        self,
        db: Session,
        *,
        project_id: str,
        source_session_id: str,
        title: str,
        content: HandoffPackageContent,
        source_event_ids: list[str] | None = None,
    ) -> HandoffPackage:
        self.ensure_schema()
        now = utc_now()
        handoff_id = new_agent_id("handoff")
        db.execute(
            handoff_package_table.insert().values(
                id=handoff_id,
                project_id=project_id,
                source_session_id=source_session_id,
                target_session_id=None,
                title=(title.strip() or "线程交接包")[:256],
                status="draft",
                content_json=json.dumps(content.to_dict(), ensure_ascii=False),
                source_event_ids_json=json.dumps(source_event_ids or [], ensure_ascii=False),
                created_at=now,
                updated_at=now,
                confirmed_at=None,
                used_at=None,
            )
        )
        return self.get_handoff(db, handoff_id)

    def get_handoff(self, db: Session, handoff_id: str) -> HandoffPackage:
        self.ensure_schema()
        row = (
            db.execute(
                select(handoff_package_table)
                .where(handoff_package_table.c.id == handoff_id)
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise KeyError(handoff_id)
        return self._row_to_package(row)

    def latest_for_target_session(
        self,
        db: Session,
        *,
        target_session_id: str,
    ) -> HandoffPackage | None:
        self.ensure_schema()
        row = (
            db.execute(
                select(handoff_package_table)
                .where(handoff_package_table.c.target_session_id == target_session_id)
                .where(handoff_package_table.c.status.in_(["confirmed", "used"]))
                .order_by(handoff_package_table.c.used_at.desc(), handoff_package_table.c.updated_at.desc())
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        return self._row_to_package(row) if row is not None else None

    def update_handoff(
        self,
        db: Session,
        *,
        handoff_id: str,
        title: str | None = None,
        content: HandoffPackageContent | None = None,
        status: HandoffPackageStatus | None = None,
    ) -> HandoffPackage:
        current = self.get_handoff(db, handoff_id)
        next_status = status or current.status
        now = utc_now()
        values: dict[str, Any] = {"updated_at": now}
        if title is not None:
            values["title"] = (title.strip() or current.title)[:256]
        if content is not None:
            values["content_json"] = json.dumps(content.to_dict(), ensure_ascii=False)
        if status is not None:
            values["status"] = next_status
            if next_status == "confirmed" and current.confirmed_at is None:
                values["confirmed_at"] = now
        db.execute(
            handoff_package_table.update()
            .where(handoff_package_table.c.id == handoff_id)
            .values(**values)
        )
        return self.get_handoff(db, handoff_id)

    def mark_used(
        self,
        db: Session,
        *,
        handoff_id: str,
        target_session_id: str,
    ) -> HandoffPackage:
        self.ensure_schema()
        now = utc_now()
        db.execute(
            handoff_package_table.update()
            .where(handoff_package_table.c.id == handoff_id)
            .values(
                target_session_id=target_session_id,
                status="used",
                used_at=now,
                confirmed_at=now,
                updated_at=now,
            )
        )
        return self.get_handoff(db, handoff_id)

    @staticmethod
    def _row_to_package(row) -> HandoffPackage:
        content_json = _json_dict(row["content_json"])
        source_event_ids = _json_list(row["source_event_ids_json"])
        return HandoffPackage(
            id=row["id"],
            project_id=row["project_id"],
            source_session_id=row["source_session_id"],
            target_session_id=row["target_session_id"],
            title=row["title"],
            status=row["status"],
            content=HandoffPackageContent.from_dict(content_json),
            source_event_ids=[str(item) for item in source_event_ids],
            created_at=_dt(row["created_at"]),
            updated_at=_dt(row["updated_at"]),
            confirmed_at=_dt(row["confirmed_at"]) if row["confirmed_at"] else None,
            used_at=_dt(row["used_at"]) if row["used_at"] else None,
        )


def _json_dict(value: str) -> dict[str, Any]:
    try:
        payload = json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
    return payload if isinstance(payload, dict) else {}


def _json_list(value: str) -> list[Any]:
    try:
        payload = json.loads(value or "[]")
    except json.JSONDecodeError:
        return []
    return payload if isinstance(payload, list) else []


def _dt(value: object) -> datetime:
    if isinstance(value, datetime):
        return value
    raise TypeError(f"Expected datetime, got {type(value)!r}")
