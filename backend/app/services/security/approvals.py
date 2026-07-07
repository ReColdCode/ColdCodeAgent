from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, select
from sqlalchemy.orm import Session

from app.agent.events import new_agent_id
from app.core.compat import utc_now
from app.db.session import engine
from app.services.security.risk import RiskLevel, ToolAction

MAX_APPROVAL_JSON_CHARS = 24_000
MAX_APPROVAL_STRING_CHARS = 2_000
MAX_APPROVAL_LIST_ITEMS = 12

metadata = MetaData()
approval_table = Table(
    "codeagent_approval_checkpoints",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("run_id", String(64), nullable=False, index=True),
    Column("step_id", String(64), nullable=False),
    Column("tool_name", String(128), nullable=False),
    Column("tool_action", String(64), nullable=False),
    Column("tool_args_json", Text, nullable=False),
    Column("risk_level", String(32), nullable=False),
    Column("decision_reason", Text, nullable=False),
    Column("status", String(32), nullable=False),
    Column("resume_payload_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("resolved_at", DateTime(timezone=True)),
)


@dataclass(frozen=True)
class ApprovalCheckpoint:
    id: str
    run_id: str
    step_id: str
    tool_name: str
    tool_action: ToolAction
    tool_args: dict[str, Any]
    risk_level: RiskLevel
    decision_reason: str
    status: str
    resume_payload: dict[str, Any]
    created_at: datetime
    resolved_at: datetime | None = None


class ApprovalService:
    pending_status = "pending"
    approved_status = "approved"
    rejected_status = "rejected"
    resumed_status = "resumed"

    def ensure_schema(self) -> None:
        metadata.create_all(bind=engine, tables=[approval_table])

    def create_checkpoint(
        self,
        db: Session,
        *,
        run_id: str,
        step_id: str,
        tool_name: str,
        tool_action: ToolAction,
        tool_args: dict[str, Any],
        risk_level: RiskLevel,
        decision_reason: str,
        resume_payload: dict[str, Any],
    ) -> ApprovalCheckpoint:
        self.ensure_schema()
        existing = (
            db.execute(
                select(approval_table).where(
                    approval_table.c.run_id == run_id,
                    approval_table.c.step_id == step_id,
                    approval_table.c.status == self.pending_status,
                ).limit(1)
            )
            .mappings()
            .one_or_none()
        )
        if existing is not None:
            raise ValueError("同一 run/step 已有待处理审批点，不能重复创建")
        now = utc_now()
        checkpoint_id = new_agent_id("approval")
        safe_tool_args = _compact_json_payload(tool_args)
        safe_resume_payload = _compact_json_payload(resume_payload)
        db.execute(
            approval_table.insert().values(
                id=checkpoint_id,
                run_id=run_id,
                step_id=step_id,
                tool_name=tool_name,
                tool_action=tool_action.value,
                tool_args_json=json.dumps(safe_tool_args, ensure_ascii=False),
                risk_level=risk_level.value,
                decision_reason=decision_reason,
                status=self.pending_status,
                resume_payload_json=json.dumps(safe_resume_payload, ensure_ascii=False),
                created_at=now,
                resolved_at=None,
            )
        )
        return ApprovalCheckpoint(
            id=checkpoint_id,
            run_id=run_id,
            step_id=step_id,
            tool_name=tool_name,
            tool_action=tool_action,
            tool_args=safe_tool_args,
            risk_level=risk_level,
            decision_reason=decision_reason,
            status=self.pending_status,
            resume_payload=safe_resume_payload,
            created_at=now,
        )

    def approve(self, db: Session, *, approval_id: str) -> ApprovalCheckpoint:
        return self._resolve(db, approval_id=approval_id, status=self.approved_status)

    def reject(self, db: Session, *, approval_id: str) -> ApprovalCheckpoint:
        return self._resolve(db, approval_id=approval_id, status=self.rejected_status)

    def resume(self, db: Session, *, approval_id: str) -> ApprovalCheckpoint:
        checkpoint = self.get(db, approval_id=approval_id)
        if checkpoint.status != self.approved_status:
            raise ValueError("只有 approved 审批点可以 resume")
        return self._set_status(db, approval_id=approval_id, status=self.resumed_status)

    def latest_for_run(
        self,
        db: Session,
        *,
        run_id: str,
        status: str | None = None,
    ) -> ApprovalCheckpoint | None:
        self.ensure_schema()
        stmt = select(approval_table).where(approval_table.c.run_id == run_id)
        if status:
            stmt = stmt.where(approval_table.c.status == status)
        row = (
            db.execute(stmt.order_by(approval_table.c.created_at.desc()).limit(1))
            .mappings()
            .one_or_none()
        )
        return self._row_to_checkpoint(row) if row is not None else None

    def get(self, db: Session, *, approval_id: str) -> ApprovalCheckpoint:
        self.ensure_schema()
        row = (
            db.execute(select(approval_table).where(approval_table.c.id == approval_id))
            .mappings()
            .one_or_none()
        )
        if row is None:
            raise ValueError("审批点不存在")
        return self._row_to_checkpoint(row)

    def _resolve(self, db: Session, *, approval_id: str, status: str) -> ApprovalCheckpoint:
        checkpoint = self.get(db, approval_id=approval_id)
        if checkpoint.status != self.pending_status:
            raise ValueError("审批点已处理，不能重复审批")
        return self._set_status(db, approval_id=approval_id, status=status)

    def _set_status(self, db: Session, *, approval_id: str, status: str) -> ApprovalCheckpoint:
        now = utc_now()
        db.execute(
            approval_table.update()
            .where(approval_table.c.id == approval_id)
            .values(status=status, resolved_at=now)
        )
        return self.get(db, approval_id=approval_id)

    @staticmethod
    def _row_to_checkpoint(row) -> ApprovalCheckpoint:
        return ApprovalCheckpoint(
            id=row["id"],
            run_id=row["run_id"],
            step_id=row["step_id"],
            tool_name=row["tool_name"],
            tool_action=ToolAction(row["tool_action"]),
            tool_args=_decode_json(row["tool_args_json"]),
            risk_level=RiskLevel(row["risk_level"]),
            decision_reason=row["decision_reason"],
            status=row["status"],
            resume_payload=_decode_json(row["resume_payload_json"]),
            created_at=row["created_at"],
            resolved_at=row["resolved_at"],
        )


def _decode_json(value: str) -> dict[str, Any]:
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _compact_json_payload(value: dict[str, Any]) -> dict[str, Any]:
    original_chars = len(json.dumps(value, ensure_ascii=False))
    sanitized = _sanitize_for_checkpoint(value)
    encoded = json.dumps(sanitized, ensure_ascii=False)
    if original_chars <= MAX_APPROVAL_JSON_CHARS and len(encoded) <= MAX_APPROVAL_JSON_CHARS:
        return sanitized

    compact = _sanitize_for_checkpoint(value, string_limit=700, list_limit=6)
    compact["_payload_truncated"] = True
    compact["_payload_original_json_chars"] = original_chars
    encoded = json.dumps(compact, ensure_ascii=False)
    if len(encoded) <= MAX_APPROVAL_JSON_CHARS:
        return compact

    essential = {
        "_payload_truncated": True,
        "_payload_original_json_chars": original_chars,
        "tool_call": _sanitize_for_checkpoint(value.get("tool_call"), string_limit=700, list_limit=6),
        "prompt": _sanitize_for_checkpoint(value.get("prompt"), string_limit=1_200, list_limit=6),
        "executed_calls": _sanitize_for_checkpoint(value.get("executed_calls"), string_limit=300, list_limit=20),
        "remaining_tool_calls": _sanitize_for_checkpoint(value.get("remaining_tool_calls"), string_limit=700, list_limit=8),
        "approval_payload": _sanitize_for_checkpoint(value.get("approval_payload"), string_limit=700, list_limit=6),
        "step": value.get("step"),
    }
    context_messages = value.get("context_messages")
    if isinstance(context_messages, list):
        essential["context_messages"] = [
            _compact_message_for_resume(item)
            for item in context_messages[-4:]
            if isinstance(item, dict)
        ]
    observations = value.get("observations")
    if isinstance(observations, list):
        essential["observations"] = [
            _sanitize_for_checkpoint(item, string_limit=700, list_limit=6)
            for item in observations[-4:]
        ]
    return essential


def _compact_message_for_resume(item: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": item.get("role"),
        "content": _truncate_text(str(item.get("content") or ""), 1_000),
        "tool_call_id": item.get("tool_call_id"),
        "tool_name": item.get("tool_name"),
        "payload": _sanitize_for_checkpoint(item.get("payload"), string_limit=300, list_limit=4),
    }


def _sanitize_for_checkpoint(
    value: Any,
    *,
    string_limit: int = MAX_APPROVAL_STRING_CHARS,
    list_limit: int = MAX_APPROVAL_LIST_ITEMS,
) -> Any:
    if isinstance(value, str):
        return _truncate_text(value, string_limit)
    if isinstance(value, dict):
        return {
            str(key): _sanitize_for_checkpoint(item, string_limit=string_limit, list_limit=list_limit)
            for key, item in value.items()
        }
    if isinstance(value, list):
        items = [
            _sanitize_for_checkpoint(item, string_limit=string_limit, list_limit=list_limit)
            for item in value[:list_limit]
        ]
        if len(value) > list_limit:
            items.append({"_truncated_items": len(value) - list_limit})
        return items
    return value


def _truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n...[truncated {len(value) - limit} chars]"
