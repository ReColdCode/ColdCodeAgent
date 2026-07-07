from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text, delete, select
from sqlalchemy.orm import Session

from app.agent.events import new_agent_id
from app.core.compat import utc_now
from app.db.session import engine
from app.services.context.models import CompactResult

metadata = MetaData()
context_compaction_table = Table(
    "codeagent_context_compactions",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("session_id", String(64), nullable=False, index=True),
    Column("run_id", String(64), nullable=True, index=True),
    Column("trigger", String(48), nullable=False),
    Column("boundary_marker", String(64), nullable=False),
    Column("summary", Text, nullable=False),
    Column("continuation_message", Text, nullable=False),
    Column("removed_message_count", Integer, nullable=False),
    Column("preserved_message_count", Integer, nullable=False),
    Column("microcompacted_tool_result_count", Integer, nullable=False),
    Column("original_token_estimate", Integer, nullable=False),
    Column("compacted_token_estimate", Integer, nullable=False),
    Column("metadata_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

context_compaction_failure_table = Table(
    "codeagent_context_compaction_failures",
    metadata,
    Column("session_id", String(64), primary_key=True),
    Column("consecutive_failures", Integer, nullable=False),
    Column("last_run_id", String(64), nullable=True),
    Column("last_reason", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)


@dataclass(frozen=True)
class ContextCompactionRecord:
    id: str
    session_id: str
    run_id: str | None
    trigger: str
    boundary_marker: str
    summary: str
    continuation_message: str
    removed_message_count: int
    preserved_message_count: int
    microcompacted_tool_result_count: int
    original_token_estimate: int
    compacted_token_estimate: int
    metadata: dict[str, Any]
    created_at: datetime


class ContextCompactionStore:
    max_consecutive_auto_failures = 3

    def ensure_schema(self) -> None:
        metadata.create_all(
            bind=engine,
            tables=[context_compaction_table, context_compaction_failure_table],
        )

    def save_compaction(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
        trigger: str,
        result: CompactResult,
        metadata_extra: dict[str, Any] | None = None,
    ) -> ContextCompactionRecord:
        self.ensure_schema()
        now = utc_now()
        record_id = new_agent_id("ctxcmp")
        metadata_payload = {
            "reason": result.reason,
            "summary_sections": result.summary_sections,
            "dropped_ranges": result.dropped_ranges,
            "compaction_mode": result.compaction_mode,
            "diagnostics": result.diagnostics,
        }
        if metadata_extra:
            metadata_payload.update(metadata_extra)
        db.execute(
            context_compaction_table.insert().values(
                id=record_id,
                session_id=session_id,
                run_id=run_id,
                trigger=trigger,
                boundary_marker=result.boundary_marker,
                summary=result.summary,
                continuation_message=result.continuation_message or "",
                removed_message_count=result.removed_message_count,
                preserved_message_count=result.preserved_message_count,
                microcompacted_tool_result_count=result.microcompacted_tool_result_count,
                original_token_estimate=result.original_token_estimate,
                compacted_token_estimate=result.compacted_token_estimate,
                metadata_json=json.dumps(metadata_payload, ensure_ascii=False),
                created_at=now,
            )
        )
        return ContextCompactionRecord(
            id=record_id,
            session_id=session_id,
            run_id=run_id,
            trigger=trigger,
            boundary_marker=result.boundary_marker,
            summary=result.summary,
            continuation_message=result.continuation_message or "",
            removed_message_count=result.removed_message_count,
            preserved_message_count=result.preserved_message_count,
            microcompacted_tool_result_count=result.microcompacted_tool_result_count,
            original_token_estimate=result.original_token_estimate,
            compacted_token_estimate=result.compacted_token_estimate,
            metadata=metadata_payload,
            created_at=now,
        )

    def latest_for_session(
        self,
        db: Session,
        *,
        session_id: str,
    ) -> ContextCompactionRecord | None:
        self.ensure_schema()
        row = (
            db.execute(
                select(context_compaction_table)
                .where(context_compaction_table.c.session_id == session_id)
                .order_by(context_compaction_table.c.created_at.desc())
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        return self._row_to_record(row) if row is not None else None

    def should_skip_auto_compaction(self, db: Session, *, session_id: str) -> bool:
        self.ensure_schema()
        row = (
            db.execute(
                select(context_compaction_failure_table.c.consecutive_failures)
                .where(context_compaction_failure_table.c.session_id == session_id)
                .limit(1)
            )
            .scalars()
            .one_or_none()
        )
        return bool(row is not None and row >= self.max_consecutive_auto_failures)

    def record_compaction_success(self, db: Session, *, session_id: str) -> None:
        self.ensure_schema()
        db.execute(
            delete(context_compaction_failure_table).where(
                context_compaction_failure_table.c.session_id == session_id
            )
        )

    def record_compaction_failure(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
        reason: str,
    ) -> int:
        self.ensure_schema()
        row = (
            db.execute(
                select(context_compaction_failure_table)
                .where(context_compaction_failure_table.c.session_id == session_id)
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        now = utc_now()
        next_count = int(row["consecutive_failures"]) + 1 if row is not None else 1
        if row is None:
            db.execute(
                context_compaction_failure_table.insert().values(
                    session_id=session_id,
                    consecutive_failures=next_count,
                    last_run_id=run_id,
                    last_reason=reason,
                    updated_at=now,
                )
            )
        else:
            db.execute(
                context_compaction_failure_table.update()
                .where(context_compaction_failure_table.c.session_id == session_id)
                .values(
                    consecutive_failures=next_count,
                    last_run_id=run_id,
                    last_reason=reason,
                    updated_at=now,
                )
            )
        return next_count

    @staticmethod
    def _row_to_record(row) -> ContextCompactionRecord:
        try:
            metadata_payload = json.loads(row["metadata_json"])
        except json.JSONDecodeError:
            metadata_payload = {}
        return ContextCompactionRecord(
            id=row["id"],
            session_id=row["session_id"],
            run_id=row["run_id"],
            trigger=row["trigger"],
            boundary_marker=row["boundary_marker"],
            summary=row["summary"],
            continuation_message=row["continuation_message"],
            removed_message_count=row["removed_message_count"],
            preserved_message_count=row["preserved_message_count"],
            microcompacted_tool_result_count=row["microcompacted_tool_result_count"],
            original_token_estimate=row["original_token_estimate"],
            compacted_token_estimate=row["compacted_token_estimate"],
            metadata=metadata_payload if isinstance(metadata_payload, dict) else {},
            created_at=row["created_at"],
        )
