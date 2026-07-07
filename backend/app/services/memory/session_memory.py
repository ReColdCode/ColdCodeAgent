from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import Column, DateTime, MetaData, String, Table, Text, delete, select
from sqlalchemy.orm import Session

from app.agent.events import new_agent_id
from app.core.compat import utc_now
from app.db.session import engine
from app.services.context.tokens import estimate_tokens

SESSION_MEMORY_KIND = "session_memory"
MAX_SECTION_TOKENS = 2_000
MAX_TOTAL_TOKENS = 12_000

metadata = MetaData()
session_memory_table = Table(
    "codeagent_session_memories",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("session_id", String(64), nullable=False, index=True),
    Column("project_id", String(64), nullable=True, index=True),
    Column("content", Text, nullable=False),
    Column("metadata_json", Text, nullable=False, default="{}"),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

SESSION_MEMORY_SECTIONS = [
    ("会话标题", "用 5-10 个字概括当前会话主题。"),
    ("当前状态", "当前正在做什么、还差什么、下一步是什么。"),
    ("任务要求", "用户明确要求、边界、验收重点。"),
    ("关键文件和模块", "重要文件、函数、模块，以及为什么相关。"),
    ("工作流程", "常用命令、执行顺序、输出怎么看。"),
    ("错误与修正", "遇到的问题、失败尝试、用户纠正和修复方式。"),
    ("项目知识", "对理解系统有帮助的项目级知识。"),
    ("经验教训", "以后应该继续或避免的做法。"),
    ("关键结果", "用户要求的明确输出或结论。"),
    ("工作记录", "按时间简要记录做过什么。"),
]


@dataclass(frozen=True)
class SessionMemoryItem:
    id: str
    session_id: str
    project_id: str | None
    content: str
    metadata: dict[str, Any]
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class SessionMemoryUpdate:
    item: SessionMemoryItem
    created: bool
    truncated: bool
    last_summarized_message_id: str | None


class SessionMemoryService:
    def ensure_schema(self) -> None:
        metadata.create_all(bind=engine, tables=[session_memory_table])

    def default_template(self) -> str:
        parts: list[str] = []
        for title, description in SESSION_MEMORY_SECTIONS:
            parts.append(f"# {title}\n_{description}_\n")
        return "\n".join(parts).strip()

    def get(self, db: Session, *, session_id: str) -> SessionMemoryItem | None:
        self.ensure_schema()
        row = (
            db.execute(
                select(session_memory_table)
                .where(session_memory_table.c.session_id == session_id)
                .order_by(session_memory_table.c.updated_at.desc())
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        return self._row_to_item(row) if row is not None else None

    def clear(
        self,
        db: Session,
        *,
        session_id: str | None = None,
        project_id: str | None = None,
    ) -> int:
        self.ensure_schema()
        stmt = delete(session_memory_table)
        if session_id is not None:
            stmt = stmt.where(session_memory_table.c.session_id == session_id)
        if project_id is not None:
            stmt = stmt.where(session_memory_table.c.project_id == project_id)
        result = db.execute(stmt)
        return int(result.rowcount or 0)

    def update(
        self,
        db: Session,
        *,
        session_id: str,
        messages: list[str],
        project_id: str | None = None,
        last_summarized_message_id: str | None = None,
    ) -> SessionMemoryUpdate:
        existing = self.get(db, session_id=session_id)
        sections = self._parse_sections(existing.content if existing else self.default_template())
        digest = self._digest_messages(messages)
        if digest["latest"]:
            sections["当前状态"] = digest["latest"]
        if digest["requests"]:
            sections["任务要求"] = self._merge_lines(
                sections.get("任务要求", ""), digest["requests"]
            )
        if digest["files"]:
            sections["关键文件和模块"] = self._merge_lines(
                sections.get("关键文件和模块", ""), digest["files"]
            )
        if digest["workflow"]:
            sections["工作流程"] = self._merge_lines(
                sections.get("工作流程", ""), digest["workflow"]
            )
        if digest["errors"]:
            sections["错误与修正"] = self._merge_lines(
                sections.get("错误与修正", ""), digest["errors"]
            )
        if digest["learnings"]:
            sections["经验教训"] = self._merge_lines(
                sections.get("经验教训", ""), digest["learnings"]
            )
        if digest["latest"]:
            sections["工作记录"] = self._merge_lines(
                sections.get("工作记录", ""), [digest["latest"]], max_lines=20
            )
        if not sections.get("会话标题", "").strip() and digest["title"]:
            sections["会话标题"] = digest["title"]

        content, truncated = self._render_sections(sections)
        metadata = {
            **((existing.metadata or {}) if existing else {}),
            "project_id": project_id,
            "last_summarized_message_id": last_summarized_message_id,
            "section_count": len(SESSION_MEMORY_SECTIONS),
            "truncated": truncated,
        }
        self.ensure_schema()
        now = utc_now()
        if existing:
            db.execute(
                session_memory_table.update()
                .where(session_memory_table.c.id == existing.id)
                .values(
                    project_id=project_id or existing.project_id,
                    content=content,
                    metadata_json=json.dumps(metadata, ensure_ascii=False),
                    updated_at=now,
                )
            )
            item = self.get(db, session_id=session_id)
            if item is None:
                raise RuntimeError("failed to update session memory")
            return SessionMemoryUpdate(
                item=item,
                created=False,
                truncated=truncated,
                last_summarized_message_id=last_summarized_message_id,
            )
        memory_id = new_agent_id("sessmem")
        db.execute(
            session_memory_table.insert().values(
                id=memory_id,
                session_id=session_id,
                project_id=project_id,
                content=content,
                metadata_json=json.dumps(metadata, ensure_ascii=False),
                created_at=now,
                updated_at=now,
            )
        )
        item = self.get(db, session_id=session_id)
        if item is None:
            raise RuntimeError("failed to create session memory")
        return SessionMemoryUpdate(
            item=item,
            created=True,
            truncated=truncated,
            last_summarized_message_id=last_summarized_message_id,
        )

    def truncate_for_context(self, content: str) -> tuple[str, bool]:
        sections = self._parse_sections(content)
        return self._render_sections(sections)

    def _render_sections(self, sections: dict[str, str]) -> tuple[str, bool]:
        truncated = False
        parts: list[str] = []
        for title, description in SESSION_MEMORY_SECTIONS:
            body = sections.get(title, "").strip()
            body, section_truncated = self._truncate_section(title, body)
            truncated = truncated or section_truncated
            parts.append(f"# {title}\n_{description}_\n{body}".rstrip())
        content = "\n\n".join(parts)
        if estimate_tokens(content) <= MAX_TOTAL_TOKENS:
            return content, truncated
        truncated = True
        parsed = self._parse_sections(content)
        worklog = parsed.get("工作记录", "").splitlines()
        parsed["工作记录"] = "\n".join(worklog[-8:])
        content = "\n\n".join(
            f"# {title}\n_{description}_\n{parsed.get(title, '').strip()}".rstrip()
            for title, description in SESSION_MEMORY_SECTIONS
        )
        return content, truncated

    @staticmethod
    def _parse_sections(content: str) -> dict[str, str]:
        sections: dict[str, str] = {title: "" for title, _description in SESSION_MEMORY_SECTIONS}
        current: str | None = None
        lines: list[str] = []
        for line in content.splitlines():
            if line.startswith("# "):
                if current:
                    sections[current] = SessionMemoryService._clean_section_body(lines)
                current = line[2:].strip()
                lines = []
            else:
                lines.append(line)
        if current:
            sections[current] = SessionMemoryService._clean_section_body(lines)
        return sections

    @staticmethod
    def _clean_section_body(lines: list[str]) -> str:
        cleaned = [line for line in lines if not (line.startswith("_") and line.endswith("_"))]
        return "\n".join(cleaned).strip()

    @staticmethod
    def _digest_messages(messages: list[str]) -> dict[str, list[str] | str]:
        latest = messages[-1].strip() if messages else ""
        files = []
        workflow = []
        errors = []
        learnings = []
        requests = []
        for message in messages[-12:]:
            text = message.strip()
            lowered = text.lower()
            if not text:
                continue
            if any(marker in text for marker in ("用户:", "请", "需要", "不要", "只")):
                requests.append(SessionMemoryService._shorten(text))
            files.extend(re.findall(r"[\w./\\-]+\.(?:py|ts|tsx|js|md|json|toml|yml|yaml)", text))
            if any(marker in lowered for marker in ("pytest", "ruff", "npm", "uv ", "python ")):
                workflow.append(SessionMemoryService._shorten(text))
            if any(
                marker in lowered
                for marker in ("error", "failed", "traceback", "错误", "失败")
            ):
                errors.append(SessionMemoryService._shorten(text))
            if any(marker in text for marker in ("不要", "避免", "以后", "偏好", "记住")):
                learnings.append(SessionMemoryService._shorten(text))
        title = SessionMemoryService._shorten(latest, limit=40)
        return {
            "latest": SessionMemoryService._shorten(latest, limit=240),
            "title": title,
            "requests": requests[-6:],
            "files": sorted(set(files))[:12],
            "workflow": workflow[-6:],
            "errors": errors[-6:],
            "learnings": learnings[-6:],
        }

    @staticmethod
    def _merge_lines(existing: str, additions: list[str], *, max_lines: int = 12) -> str:
        lines = [line.strip("- ").strip() for line in existing.splitlines() if line.strip()]
        for item in additions:
            cleaned = str(item).strip()
            if cleaned and cleaned not in lines:
                lines.append(cleaned)
        return "\n".join(f"- {line}" for line in lines[-max_lines:])

    @staticmethod
    def _truncate_section(title: str, body: str) -> tuple[str, bool]:
        if estimate_tokens(body) <= MAX_SECTION_TOKENS:
            return body, False
        lines = [line for line in body.splitlines() if line.strip()]
        if title in {"当前状态", "任务要求", "错误与修正", "关键结果"}:
            kept = lines[:20]
        else:
            kept = lines[-20:]
        return "\n".join(kept) + "\n[... 本章节因长度被截断 ...]", True

    @staticmethod
    def _shorten(text: str, *, limit: int = 180) -> str:
        text = " ".join(text.split())
        return text if len(text) <= limit else text[:limit] + "..."

    @staticmethod
    def _row_to_item(row) -> SessionMemoryItem:
        try:
            metadata_payload = json.loads(row["metadata_json"] or "{}")
        except json.JSONDecodeError:
            metadata_payload = {}
        return SessionMemoryItem(
            id=row["id"],
            session_id=row["session_id"],
            project_id=row["project_id"],
            content=row["content"],
            metadata=metadata_payload if isinstance(metadata_payload, dict) else {},
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
