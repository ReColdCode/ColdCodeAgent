from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.agent.events import decode_event_payload
from app.db.tables import AgentEventTable, AgentRunTable, ChatMessageTable, ChatSessionTable
from app.services.handoff.models import HandoffPackage, HandoffPackageContent
from app.services.handoff.store import HandoffStore


@dataclass(frozen=True)
class HandoffDraftResult:
    package: HandoffPackage
    diagnostics: dict[str, Any]


class HandoffGenerator:
    def __init__(self, store: HandoffStore | None = None) -> None:
        self.store = store or HandoffStore()

    def generate_draft(
        self,
        db: Session,
        *,
        source_session_id: str,
    ) -> HandoffDraftResult:
        session = db.scalar(
            select(ChatSessionTable)
            .where(ChatSessionTable.id == source_session_id)
            .options(selectinload(ChatSessionTable.messages), selectinload(ChatSessionTable.project))
        )
        if session is None:
            raise KeyError(source_session_id)
        events = self._session_events(db, session_id=source_session_id)
        content = self._fallback_content(messages=list(session.messages), events=events)
        title = self._title_from_content(session.title, content)
        package = self.store.create_draft(
            db,
            project_id=session.project_id,
            source_session_id=session.id,
            title=title,
            content=content,
            source_event_ids=[event.id for event in events],
        )
        return HandoffDraftResult(
            package=package,
            diagnostics={
                "strategy": "rule_fallback",
                "message_count": len(session.messages),
                "event_count": len(events),
                "source_event_count": len(package.source_event_ids),
            },
        )

    @staticmethod
    def _session_events(db: Session, *, session_id: str, limit: int = 120) -> list[AgentEventTable]:
        run_ids = list(
            db.scalars(
                select(AgentRunTable.id)
                .where(AgentRunTable.session_id == session_id)
                .order_by(AgentRunTable.created_at.desc())
                .limit(8)
            )
        )
        if not run_ids:
            return []
        rows = list(
            db.scalars(
                select(AgentEventTable)
                .where(AgentEventTable.run_id.in_(run_ids))
                .order_by(AgentEventTable.created_at.desc(), AgentEventTable.sequence.desc())
                .limit(limit)
            )
        )
        return list(reversed(rows))

    def _fallback_content(
        self,
        *,
        messages: list[ChatMessageTable],
        events: list[AgentEventTable],
    ) -> HandoffPackageContent:
        user_messages = [message.content for message in messages if message.role == "user"]
        assistant_messages = [message.content for message in messages if message.role == "assistant"]
        event_lines = [self._event_summary(event) for event in events]
        joined = "\n".join([*user_messages, *assistant_messages, *event_lines])
        tool_results = [event for event in events if event.kind == "tool_result"]
        errors = [event for event in events if event.kind in {"error", "approval_request"}]
        completed = self._completed_items(events, assistant_messages)
        pending = self._pending_items(user_messages, assistant_messages)
        files = self._extract_files(joined)
        commands = self._extract_commands(events)
        risks = self._risk_items(errors, tool_results)
        next_steps = self._next_steps(assistant_messages, pending, risks)
        return HandoffPackageContent(
            goal=self._goal(user_messages),
            current_state=self._current_state(messages, events, completed, pending, risks),
            completed=completed,
            pending=pending,
            decisions=self._decisions(joined),
            files=files,
            commands=commands,
            risks=risks,
            next_steps=next_steps,
        )

    @staticmethod
    def _goal(user_messages: list[str]) -> str:
        if not user_messages:
            return "unknown"
        first = " ".join(user_messages[0].split())
        latest = " ".join(user_messages[-1].split())
        if first == latest:
            return first[:500]
        return f"初始目标：{first[:220]}\n最新要求：{latest[:260]}"

    @staticmethod
    def _current_state(
        messages: list[ChatMessageTable],
        events: list[AgentEventTable],
        completed: list[str],
        pending: list[str],
        risks: list[str],
    ) -> str:
        if not messages and not events:
            return "unknown"
        parts: list[str] = []
        if completed:
            parts.append(f"已完成 {len(completed)} 项")
        if pending:
            parts.append(f"仍有 {len(pending)} 项待处理")
        if risks:
            parts.append(f"存在 {len(risks)} 个风险/阻塞")
        if not parts:
            parts.append("旧线程已有对话记录，新线程应先核对当前项目状态再继续。")
        return "；".join(parts) + "。"

    @staticmethod
    def _completed_items(events: list[AgentEventTable], assistant_messages: list[str]) -> list[str]:
        items: list[str] = []
        for event in events:
            if event.kind == "tool_result":
                payload = decode_event_payload(event)
                success = payload.get("success")
                if success is True:
                    items.append(_short(f"工具执行成功：{event.content}", 180))
            if event.kind == "context_compacted":
                items.append("已发生上下文压缩，后续线程应以交接包和当前代码重新校验。")
        for message in assistant_messages[-4:]:
            if any(word in message for word in ["已完成", "已经", "修复", "通过", "完成"]):
                items.append(_short(message, 180))
        return _dedupe(items, limit=8)

    @staticmethod
    def _pending_items(user_messages: list[str], assistant_messages: list[str]) -> list[str]:
        candidates = [*user_messages[-3:], *assistant_messages[-3:]]
        items: list[str] = []
        patterns = ["下一步", "后续", "还需要", "待", "需要继续", "继续", "TODO"]
        for text in candidates:
            for line in _split_lines(text):
                if any(pattern in line for pattern in patterns):
                    items.append(_short(line, 180))
        if not items and user_messages:
            items.append(_short(f"继续处理最新用户要求：{user_messages[-1]}", 220))
        return _dedupe(items, limit=8)

    @staticmethod
    def _decisions(joined: str) -> list[str]:
        patterns = ["决定", "边界", "约定", "只做", "不要", "必须", "优先", "不做"]
        items = [
            _short(line, 180)
            for line in _split_lines(joined)
            if any(pattern in line for pattern in patterns)
        ]
        return _dedupe(items, limit=8)

    @staticmethod
    def _extract_files(joined: str) -> list[str]:
        matches = re.findall(
            r"[\w:./\\\-\u4e00-\u9fff]+?\.(?:py|ts|tsx|js|jsx|md|json|toml|yml|yaml|txt|css|scss|html)",
            joined,
        )
        cleaned = [match.strip("`'\"，。；:：()[]{}<>") for match in matches]
        return _dedupe(cleaned, limit=20)

    @staticmethod
    def _extract_commands(events: list[AgentEventTable]) -> list[str]:
        commands: list[str] = []
        for event in events:
            payload = decode_event_payload(event)
            for key in ("command", "cmd"):
                value = payload.get(key)
                if isinstance(value, str) and value.strip():
                    commands.append(value.strip())
            if event.kind in {"tool_call", "tool_result"} and "run_shell_command" in event.content:
                commands.append(_short(event.content, 180))
        return _dedupe(commands, limit=12)

    @staticmethod
    def _risk_items(errors: list[AgentEventTable], tool_results: list[AgentEventTable]) -> list[str]:
        items: list[str] = []
        for event in errors:
            items.append(_short(f"{event.kind}: {event.content}", 220))
        for event in tool_results:
            payload = decode_event_payload(event)
            if payload.get("success") is False:
                items.append(_short(f"工具失败：{event.content}", 220))
        return _dedupe(items, limit=8)

    @staticmethod
    def _next_steps(
        assistant_messages: list[str],
        pending: list[str],
        risks: list[str],
    ) -> list[str]:
        steps = list(pending[:4])
        for message in assistant_messages[-3:]:
            for line in _split_lines(message):
                if any(word in line for word in ["建议", "下一步", "可以继续", "需要先"]):
                    steps.append(_short(line, 180))
        if risks:
            steps.append("先复核风险/失败项，再继续执行修改。")
        steps.append("开始执行前重新读取相关文件，确认交接包没有过期。")
        return _dedupe(steps, limit=8)

    @staticmethod
    def _event_summary(event: AgentEventTable) -> str:
        payload = decode_event_payload(event)
        if event.kind == "tool_call":
            tool_name = payload.get("tool_name") or payload.get("canonical_tool_name")
            return _short(f"tool_call {tool_name}: {event.content}", 260)
        if event.kind == "tool_result":
            success = payload.get("success")
            return _short(f"tool_result success={success}: {event.content}", 260)
        return _short(f"{event.kind}: {event.content}", 260)

    @staticmethod
    def _title_from_content(session_title: str, content: HandoffPackageContent) -> str:
        source = content.goal or session_title or "线程交接包"
        source = " ".join(source.split())
        return source[:48] or "线程交接包"


def parse_model_json(value: str) -> HandoffPackageContent:
    payload = json.loads(value)
    if not isinstance(payload, dict):
        raise ValueError("handoff JSON must be an object")
    return HandoffPackageContent.from_dict(payload)


def _split_lines(value: str) -> list[str]:
    lines: list[str] = []
    for raw in str(value).splitlines():
        line = raw.strip(" -\t")
        if line:
            lines.append(line)
    if not lines and value.strip():
        lines.append(value.strip())
    return lines


def _short(value: str, limit: int) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 3] + "..."


def _dedupe(values: list[str], *, limit: int) -> list[str]:
    seen: set[str] = set()
    result: list[str] = []
    for value in values:
        key = value.lower()
        if not value or key in seen:
            continue
        seen.add(key)
        result.append(value)
        if len(result) >= limit:
            break
    return result
