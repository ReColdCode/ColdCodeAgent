from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.events import append_event
from app.agent.state import AgentEventKind
from app.services.context.thresholds import ContextThresholdPolicy
from app.db.tables import AgentEventTable


@dataclass(frozen=True)
class ContextReport:
    session_id: str
    run_id: str | None
    context_window: dict[str, Any]
    context_strategy: dict[str, Any]
    context_sections: list[dict[str, Any]] = field(default_factory=list)
    tool_sections: list[dict[str, Any]] = field(default_factory=list)
    skill_material: dict[str, Any] | None = None
    large_result_storage_savings: int = 0
    compaction_history: list[dict[str, Any]] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        tool_sections = self.tool_sections or self._tool_sections_from_context_sections(
            self.context_sections
        )
        large_result_storage_savings = (
            self.large_result_storage_savings
            if self.large_result_storage_savings > 0
            else self._large_result_storage_savings(self.context_strategy)
        )
        return {
            "session_id": self.session_id,
            "run_id": self.run_id,
            "raw_context_window": self.context_window,
            "api_view_context_window": self.context_window,
            "context_strategy": self.context_strategy,
            "context_sections": self.context_sections,
            "memory_sections": [
                item for item in self.context_sections if item.get("authority") == "memory"
            ],
            "tool_sections": tool_sections,
            "skill_material": self.skill_material,
            "attachment_sections": [
                item for item in self.context_sections if item.get("key") == "attachments"
            ],
            "large_result_storage_savings": large_result_storage_savings,
            "snip_savings": int(self.context_strategy.get("snip_saved_tokens") or 0),
            "microcompact_savings": int(
                self.context_strategy.get("microcompact_saved_tokens") or 0
            ),
            "auto_compact_threshold": self.context_window.get("auto_compact_threshold"),
            "remaining_until_auto_compact": self.context_window.get(
                "remaining_until_auto_compact"
            ),
            "compaction_history": self.compaction_history,
            "last_compact_diagnostics": self.diagnostics.get("last_compact_diagnostics"),
            "diagnostics": self.diagnostics,
        }

    @staticmethod
    def _tool_sections_from_context_sections(
        context_sections: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        return [
            item
            for item in context_sections
            if item.get("source_type") in {"tool_observation", "working_context"}
            or item.get("key") in {"tool_observations", "recent_tool_results"}
        ]

    @staticmethod
    def _large_result_storage_savings(context_strategy: dict[str, Any]) -> int:
        diagnostics = context_strategy.get("diagnostics")
        if not isinstance(diagnostics, dict):
            return 0
        micro = diagnostics.get("microcompact")
        if not isinstance(micro, dict):
            return 0
        if int(micro.get("persisted_tool_output_replaced_count") or 0) <= 0:
            return 0
        before = int(micro.get("before_tokens") or 0)
        after = int(micro.get("after_tokens") or 0)
        return max(0, before - after)


class ContextReportService:
    def __init__(self, *, threshold_policy: ContextThresholdPolicy | None = None) -> None:
        self.threshold_policy = threshold_policy

    def build(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None = None,
        emit_event: bool = False,
    ) -> ContextReport:
        context_window = self._latest_context_window(db, session_id=session_id, run_id=run_id)
        history = self._compaction_history(db, session_id=session_id)
        tool_sections = self._tool_sections_from_events(
            db,
            session_id=session_id,
            run_id=run_id,
        )
        large_result_storage_savings = self._large_result_storage_savings_from_tool_sections(
            tool_sections
        )
        skill_material = self._skill_material(
            db,
            session_id=session_id,
            run_id=run_id,
        )
        report = ContextReport(
            session_id=session_id,
            run_id=run_id,
            context_window=context_window,
            context_strategy=context_window.get("context_strategy") or {},
            context_sections=context_window.get("context_sections") or [],
            tool_sections=tool_sections,
            skill_material=skill_material,
            large_result_storage_savings=large_result_storage_savings,
            compaction_history=history,
            diagnostics={
                "source": "context_report_v1",
                "tool_event_scan_count": len(tool_sections),
                "skill_material_available": skill_material is not None,
                "last_compact_diagnostics": history[0].get("diagnostics") if history else None,
            },
        )
        if emit_event and run_id:
            append_event(
                db,
                run_id=run_id,
                session_id=session_id,
                kind=AgentEventKind.CONTEXT_REPORT_GENERATED,
                content="上下文报告已生成。",
                payload={
                    "display_title": "上下文报告",
                    "display_summary": "已生成当前上下文窗口、压缩策略和上下文分区报告。",
                    **report.as_dict(),
                },
            )
        return report

    @staticmethod
    def _latest_context_window(
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
    ) -> dict[str, Any]:
        stmt = select(AgentEventTable).where(AgentEventTable.session_id == session_id)
        if run_id:
            stmt = stmt.where(AgentEventTable.run_id == run_id)
        rows = list(
            db.scalars(stmt.order_by(AgentEventTable.created_at.desc()).limit(50)).all()
        )
        for row in rows:
            try:
                payload = json.loads(row.payload_json)
            except Exception:
                continue
            if not isinstance(payload, dict):
                continue
            context_window = payload.get("context_window")
            if isinstance(context_window, dict):
                return context_window
            planner = payload.get("planner_request")
            if isinstance(planner, dict) and isinstance(planner.get("context_window"), dict):
                return planner["context_window"]
            keys = {
                "total_context_budget",
                "effective_context_window",
                "current_used_tokens",
                "auto_compact_threshold",
                "context_strategy",
                "context_sections",
            }
            if any(key in payload for key in keys):
                sections = payload.get("context_sections") or []
                return {
                    key: payload.get(key)
                    for key in (
                        "total_context_budget",
                        "effective_context_window",
                        "reserved_output_tokens",
                        "auto_compact_buffer_tokens",
                        "auto_compact_threshold",
                        "current_used_tokens",
                        "current_usage_basis",
                        "used_before_compaction",
                        "used_after_compaction",
                        "remaining_tokens",
                        "remaining_until_auto_compact",
                        "threshold_basis",
                        "context_strategy",
                    )
                    if key in payload
                } | {"context_sections": sections, "sections": sections}
        return {
            "context_sections": [], 
            "sections": [],
            "context_strategy": {"mode": "unknown", "trigger_reason": "no_context_event"},
        }

    @staticmethod
    def _tool_sections_from_events(
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
        limit: int = 100,
    ) -> list[dict[str, Any]]:
        stmt = select(AgentEventTable).where(
            AgentEventTable.session_id == session_id,
            AgentEventTable.kind == AgentEventKind.TOOL_RESULT.value,
        )
        if run_id:
            stmt = stmt.where(AgentEventTable.run_id == run_id)
        rows = list(db.scalars(stmt.order_by(AgentEventTable.sequence.desc()).limit(limit)).all())
        sections: list[dict[str, Any]] = []
        seen: set[tuple[str, str]] = set()
        for row in reversed(rows):
            payload = ContextReportService._decode_payload(row.payload_json)
            if not ContextReportService._is_persisted_tool_result(payload, row.content):
                continue
            section = ContextReportService._tool_section_from_event(row, payload)
            identity = (
                str(section.get("tool_call_id") or ""),
                str(section.get("source_path") or section.get("summary") or ""),
            )
            if identity in seen:
                continue
            seen.add(identity)
            sections.append(section)
        return sections

    @staticmethod
    def _decode_payload(payload_json: str | None) -> dict[str, Any]:
        if not payload_json:
            return {}
        try:
            payload = json.loads(payload_json)
        except Exception:
            return {}
        return payload if isinstance(payload, dict) else {}

    @staticmethod
    def _is_persisted_tool_result(payload: dict[str, Any], content: str | None) -> bool:
        retain_policy = str(payload.get("retain_policy") or "").lower()
        if retain_policy == "reference_only":
            return True
        if payload.get("persisted_output_path") or payload.get("full_content_path"):
            return True
        if "[Persisted tool output from B layer]" in str(content or ""):
            return True
        if "[Persisted tool output from B layer]" in str(payload.get("summary") or ""):
            return True
        return False

    @staticmethod
    def _tool_section_from_event(
        row: AgentEventTable,
        payload: dict[str, Any],
    ) -> dict[str, Any]:
        source_path = (
            payload.get("full_content_path")
            or payload.get("persisted_output_path")
            or payload.get("source_path")
        )
        preview = (
            payload.get("preview")
            or payload.get("content_preview")
            or payload.get("display_content")
            or payload.get("summary")
            or row.content
            or ""
        )
        summary = payload.get("summary") or payload.get("display_summary") or row.content or ""
        original_chars = ContextReportService._safe_int(payload.get("original_chars"))
        if original_chars <= 0:
            original_chars = ContextReportService._safe_int(payload.get("content_original_chars"))
        context_tokens = ContextReportService._safe_int(payload.get("context_token_estimate"))
        return {
            "key": "persisted_tool_output",
            "title": "持久化工具输出",
            "source_type": "persisted_tool_output",
            "source": "tool_observation",
            "tool_call_id": payload.get("tool_call_id"),
            "canonical_tool_name": payload.get("canonical_tool_name") or payload.get("tool_name"),
            "tool_name": payload.get("tool_name") or payload.get("canonical_tool_name"),
            "source_path": source_path,
            "summary": ContextReportService._truncate_text(str(summary), 600),
            "preview": ContextReportService._truncate_text(str(preview), 1_200),
            "original_chars": original_chars,
            "context_token_estimate": context_tokens,
            "retain_policy": payload.get("retain_policy") or "reference_only",
            "full_content_available": bool(source_path or payload.get("full_content_available")),
            "restorable": bool(source_path or payload.get("restorable")),
            "sequence": row.sequence,
        }

    @staticmethod
    def _large_result_storage_savings_from_tool_sections(
        tool_sections: list[dict[str, Any]],
    ) -> int:
        total = 0
        for section in tool_sections:
            original_chars = ContextReportService._safe_int(section.get("original_chars"))
            context_tokens = ContextReportService._safe_int(
                section.get("context_token_estimate")
            )
            if original_chars <= 0:
                continue
            total += max(0, original_chars // 4 - context_tokens)
        return total

    @staticmethod
    def _skill_material(
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
    ) -> dict[str, Any] | None:
        if not run_id:
            return None
        from app.services.runtime_services import runtime_services

        material = runtime_services.skill_material.build_for_run(
            db,
            run_id=run_id,
            session_id=session_id,
        )
        return material.as_dict()

    @staticmethod
    def _safe_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    @staticmethod
    def _truncate_text(value: str, limit: int) -> str:
        if len(value) <= limit:
            return value
        return value[: limit - 3] + "..."

    @staticmethod
    def _compaction_history(db: Session, *, session_id: str) -> list[dict[str, Any]]:
        from app.services.runtime_services import runtime_services

        latest = runtime_services.context_compaction_store.latest_for_session(
            db,
            session_id=session_id,
        )
        if latest is None:
            return []
        return [
            {
                "id": latest.id,
                "run_id": latest.run_id,
                "trigger": latest.trigger,
                "boundary_marker": latest.boundary_marker,
                "removed_message_count": latest.removed_message_count,
                "preserved_message_count": latest.preserved_message_count,
                "microcompacted_tool_result_count": latest.microcompacted_tool_result_count,
                "original_token_estimate": latest.original_token_estimate,
                "compacted_token_estimate": latest.compacted_token_estimate,
                "created_at": latest.created_at.isoformat()
                if hasattr(latest.created_at, "isoformat")
                else str(latest.created_at),
                "diagnostics": latest.metadata.get("diagnostics", {}),
            }
        ]
