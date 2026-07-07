from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.state import AgentEventKind
from app.db.tables import AgentEventTable, AgentRunTable
from app.services.context.strategy import truncate_text


SENSITIVE_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("api_key", re.compile(r"(?i)\b(?:api[_-]?key|secret[_-]?key)\b\s*[:=]\s*['\"]?[\w.-]{12,}")),
    ("token", re.compile(r"(?i)\btoken\b\s*[:=]\s*['\"]?bearer\s+[A-Za-z0-9._~+/=-]{6,}")),
    ("token", re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]{6,}")),
    ("token", re.compile(r"(?i)\btoken\b\s*[:=]\s*['\"]?[A-Za-z0-9._~+/=-]{12,}")),
    ("token", re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b")),
    ("password", re.compile(r"(?i)\bpassword\b\s*[:=]\s*['\"]?[^'\"\s]{6,}")),
)


@dataclass(frozen=True)
class SkillMaterial:
    run_id: str
    session_id: str
    run_goal: str = ""
    user_constraints: list[str] = field(default_factory=list)
    user_corrections: list[str] = field(default_factory=list)
    important_decisions: list[str] = field(default_factory=list)
    successful_workflow: list[str] = field(default_factory=list)
    validation_results: list[str] = field(default_factory=list)
    failure_recoveries: list[str] = field(default_factory=list)
    approval_records: list[str] = field(default_factory=list)
    tool_sequence: list[dict[str, Any]] = field(default_factory=list)
    do_not_store: list[str] = field(default_factory=list)
    sensitive_items_redacted: bool = False
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def as_dict(self) -> dict[str, Any]:
        return {
            "run_id": self.run_id,
            "session_id": self.session_id,
            "run_goal": self.run_goal,
            "user_constraints": self.user_constraints,
            "user_corrections": self.user_corrections,
            "important_decisions": self.important_decisions,
            "successful_workflow": self.successful_workflow,
            "validation_results": self.validation_results,
            "failure_recoveries": self.failure_recoveries,
            "approval_records": self.approval_records,
            "tool_sequence": self.tool_sequence,
            "do_not_store": self.do_not_store,
            "sensitive_items_redacted": self.sensitive_items_redacted,
            "diagnostics": self.diagnostics,
        }


class SkillMaterialService:
    """Builds deterministic run material for procedural skill proposals.

    This service does not create or update skills. It gives A/B layers a compact,
    redacted evidence package so skill proposal tools do not have to infer a
    reusable workflow from raw event text alone.
    """

    def build_for_run(
        self,
        db: Session,
        *,
        run_id: str,
        session_id: str | None = None,
        max_items: int = 12,
    ) -> SkillMaterial:
        run = db.get(AgentRunTable, run_id)
        resolved_session_id = session_id or (run.session_id if run else "")
        rows = self._events(db, run_id=run_id, session_id=resolved_session_id)
        decoded = [(row, self._decode_payload(row.payload_json)) for row in rows]

        user_texts = [
            self._redact(row.content)
            for row, _payload in decoded
            if row.kind == AgentEventKind.USER_MESSAGE.value
        ]
        run_goal = user_texts[0] if user_texts else ""
        user_constraints = self._dedupe(
            self._extract_user_constraints(user_texts)
            + self._extract_task_frame_constraints(decoded),
            limit=max_items,
        )
        user_corrections = self._dedupe(
            self._extract_user_corrections(user_texts),
            limit=max_items,
        )
        tool_sequence = self._tool_sequence(decoded, max_items=max_items)
        successful_workflow = self._workflow_steps(tool_sequence)
        has_executed_workflow = bool(successful_workflow)
        validation_results = self._dedupe(
            self._validation_results(decoded),
            limit=max_items,
        )
        has_validation_evidence = bool(validation_results)
        failure_recoveries = self._dedupe(
            self._failure_recoveries(decoded),
            limit=max_items,
        )
        approvals = self._dedupe(
            self._approval_records(decoded),
            limit=max_items,
        )
        decisions = self._dedupe(
            self._important_decisions(decoded),
            limit=max_items,
        )
        do_not_store = self._dedupe(
            self._do_not_store_items([row.content for row, _payload in decoded]),
            limit=max_items,
        )
        sensitive_redacted = any(
            self._contains_sensitive(row.content)
            or any(self._contains_sensitive(str(value)) for value in payload.values())
            for row, payload in decoded
        )
        if sensitive_redacted and "Detected sensitive credential-like text; redact before saving skill." not in do_not_store:
            do_not_store.append("Detected sensitive credential-like text; redact before saving skill.")

        return SkillMaterial(
            run_id=run_id,
            session_id=resolved_session_id,
            run_goal=truncate_text(run_goal, 500),
            user_constraints=user_constraints,
            user_corrections=user_corrections,
            important_decisions=decisions,
            successful_workflow=successful_workflow,
            validation_results=validation_results,
            failure_recoveries=failure_recoveries,
            approval_records=approvals,
            tool_sequence=tool_sequence,
            do_not_store=do_not_store,
            sensitive_items_redacted=sensitive_redacted,
            diagnostics={
                "source": "skill_material_v1",
                "event_count": len(rows),
                "tool_call_count": len([item for item in tool_sequence if item.get("event") == "tool_call"]),
                "tool_result_count": len([item for item in tool_sequence if item.get("event") == "tool_result"]),
                "has_executed_workflow": has_executed_workflow,
                "has_validation_evidence": has_validation_evidence,
                "material_quality": "executed_workflow"
                if has_executed_workflow
                else "no_executed_workflow",
                "run_status": run.status if run else None,
            },
        )

    @staticmethod
    def _events(
        db: Session,
        *,
        run_id: str,
        session_id: str | None,
    ) -> list[AgentEventTable]:
        stmt = select(AgentEventTable).where(AgentEventTable.run_id == run_id)
        if session_id:
            stmt = stmt.where(AgentEventTable.session_id == session_id)
        return list(db.scalars(stmt.order_by(AgentEventTable.sequence)).all())

    @staticmethod
    def _decode_payload(payload_json: str | None) -> dict[str, Any]:
        try:
            payload = json.loads(payload_json or "{}")
        except Exception:
            return {}
        return payload if isinstance(payload, dict) else {}

    def _tool_sequence(
        self,
        events: list[tuple[AgentEventTable, dict[str, Any]]],
        *,
        max_items: int,
    ) -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        for row, payload in events:
            if row.kind not in {AgentEventKind.TOOL_CALL.value, AgentEventKind.TOOL_RESULT.value}:
                continue
            tool_name = (
                payload.get("canonical_tool_name")
                or payload.get("tool_name")
                or payload.get("name")
                or self._tool_name_from_content(row.content)
            )
            item = {
                "event": row.kind,
                "sequence": row.sequence,
                "tool_call_id": payload.get("tool_call_id") or payload.get("id"),
                "tool_name": tool_name,
                "summary": self._redact(
                    str(payload.get("summary") or payload.get("display_summary") or row.content)
                ),
                "target_path": self._redact(
                    str(payload.get("target_path") or payload.get("path") or "")
                ),
                "success": payload.get("success"),
            }
            items.append({key: value for key, value in item.items() if value not in {None, ""}})
        return items[:max_items]

    @staticmethod
    def _tool_name_from_content(content: str) -> str:
        value = str(content).strip()
        if not value:
            return "tool"
        return value.split(":", 1)[0].split()[0]

    def _workflow_steps(self, tool_sequence: list[dict[str, Any]]) -> list[str]:
        steps: list[str] = []
        for item in tool_sequence:
            if item.get("event") != AgentEventKind.TOOL_CALL.value:
                continue
            tool_name = str(item.get("tool_name") or "tool")
            summary = str(item.get("summary") or "").strip()
            target = str(item.get("target_path") or "").strip()
            text = f"{tool_name}: {summary}" if summary else tool_name
            if target:
                text += f" ({target})"
            steps.append(truncate_text(text, 220))
        return self._dedupe(steps, limit=12)

    def _validation_results(
        self,
        events: list[tuple[AgentEventTable, dict[str, Any]]],
    ) -> list[str]:
        results: list[str] = []
        for row, payload in events:
            if row.kind not in {
                AgentEventKind.TOOL_RESULT.value,
                AgentEventKind.ASSISTANT_MESSAGE.value,
            }:
                continue
            haystack = "\n".join(
                [
                    row.content,
                    str(payload.get("summary") or ""),
                    str(payload.get("display_summary") or ""),
                ]
            )
            lowered = haystack.lower()
            if row.kind == AgentEventKind.ASSISTANT_MESSAGE.value and not any(
                marker in lowered
                for marker in (
                    "已运行",
                    "已执行",
                    "验证通过",
                    "构建通过",
                    "测试通过",
                    "passed",
                    "completed",
                )
            ):
                continue
            if any(
                marker in lowered
                for marker in (
                    "pytest",
                    "npm run build",
                    "ruff",
                    "passed",
                    "tests passed",
                    "验证通过",
                    "构建通过",
                    "测试通过",
                )
            ):
                results.append(self._redact(truncate_text(self._strip_payload_noise(haystack), 260)))
        return results

    def _failure_recoveries(
        self,
        events: list[tuple[AgentEventTable, dict[str, Any]]],
    ) -> list[str]:
        values: list[str] = []
        for row, payload in events:
            text = "\n".join([row.content, str(payload.get("summary") or "")])
            lowered = text.lower()
            if any(
                marker in lowered
                for marker in (
                    "failed",
                    "failure",
                    "traceback",
                    "exit_code=1",
                    "修复",
                    "失败",
                    "错误",
                    "回滚",
                )
            ):
                values.append(self._redact(truncate_text(self._strip_payload_noise(text), 260)))
        return values

    def _approval_records(
        self,
        events: list[tuple[AgentEventTable, dict[str, Any]]],
    ) -> list[str]:
        values: list[str] = []
        for row, payload in events:
            if row.kind not in {
                AgentEventKind.APPROVAL_REQUEST.value,
                AgentEventKind.APPROVAL_RESOLVED.value,
            }:
                continue
            text = str(payload.get("summary") or payload.get("display_summary") or row.content)
            values.append(self._redact(truncate_text(f"{row.kind}: {self._strip_payload_noise(text)}", 260)))
        return values

    def _important_decisions(
        self,
        events: list[tuple[AgentEventTable, dict[str, Any]]],
    ) -> list[str]:
        values: list[str] = []
        for row, payload in events:
            text = "\n".join([row.content, str(payload.get("summary") or "")])
            lowered = text.lower()
            if any(
                marker in lowered
                for marker in (
                    "采用",
                    "决定",
                    "选择",
                    "结论",
                    "decision",
                    "choose",
                    "selected",
                )
            ):
                values.append(self._redact(truncate_text(self._strip_payload_noise(text), 240)))
        return values

    @staticmethod
    def _extract_user_constraints(user_texts: list[str]) -> list[str]:
        markers = (
            "不要",
            "不能",
            "只",
            "必须",
            "不要碰",
            "不要改",
            "do not",
            "don't",
            "only",
            "must",
        )
        return [
            truncate_text(text, 240)
            for text in user_texts
            if any(marker in text.lower() for marker in markers)
        ]

    @staticmethod
    def _extract_user_corrections(user_texts: list[str]) -> list[str]:
        markers = (
            "不对",
            "错",
            "纠正",
            "应该",
            "以后",
            "测试人员",
            "反馈",
            "wrong",
            "correct",
            "should",
        )
        return [
            truncate_text(text, 240)
            for text in user_texts
            if any(marker in text.lower() for marker in markers)
        ]

    @staticmethod
    def _extract_task_frame_constraints(
        events: list[tuple[AgentEventTable, dict[str, Any]]],
    ) -> list[str]:
        constraints: list[str] = []
        for row, payload in events:
            if row.kind != AgentEventKind.TASK_FRAME.value:
                continue
            for key in ("phase", "action_mode", "reason"):
                if payload.get(key):
                    constraints.append(f"task_frame.{key}={payload[key]}")
            if payload.get("allowed_tools"):
                constraints.append(f"allowed_tools={payload['allowed_tools']}")
            if payload.get("blocked_tools"):
                constraints.append(f"blocked_tools={payload['blocked_tools']}")
        return constraints

    def _do_not_store_items(self, texts: list[str]) -> list[str]:
        items: list[str] = []
        markers = (
            "不要保存",
            "不要记忆",
            "临时",
            "本次专用",
            "api key",
            "token",
            "password",
            "secret",
        )
        for text in texts:
            lowered = text.lower()
            if self._is_internal_context_artifact(lowered):
                continue
            if self._contains_sensitive(text):
                items.append("Sensitive credential-like text was redacted from run material.")
            elif any(marker in lowered for marker in markers):
                items.append(self._redact(truncate_text(text, 240)))
        return items

    @staticmethod
    def _is_internal_context_artifact(lowered_text: str) -> bool:
        return any(
            marker in lowered_text
            for marker in (
                "context_compacted",
                "context_report_generated",
                "post_compact_cleanup",
                "上下文压缩",
                "<summary>",
                "no explicit user messages were compacted",
                "skill evidence:",
            )
        )

    def _redact(self, value: str) -> str:
        result = str(value)
        for label, pattern in SENSITIVE_PATTERNS:
            result = pattern.sub(f"[REDACTED_{label.upper()}]", result)
        return result

    @staticmethod
    def _strip_payload_noise(value: str) -> str:
        text = str(value)
        text = re.sub(r"\s*payload=\{.*", "", text)
        text = re.sub(r"\s*\{[^\n]{240,}\}", "", text)
        return text

    @staticmethod
    def _contains_sensitive(value: str) -> bool:
        return any(pattern.search(str(value)) for _label, pattern in SENSITIVE_PATTERNS)

    @staticmethod
    def _dedupe(items: list[str], *, limit: int) -> list[str]:
        seen: set[str] = set()
        result: list[str] = []
        for item in items:
            normalized = " ".join(str(item).split())
            if not normalized:
                continue
            key = normalized.lower()
            if key in seen:
                continue
            seen.add(key)
            result.append(normalized)
            if len(result) >= limit:
                break
        return result
