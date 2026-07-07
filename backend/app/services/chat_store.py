from __future__ import annotations

import json
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

from fastapi import HTTPException, UploadFile
from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from app.agent.context_events import record_context_compacted_event
from app.agent.runtime import agent_runtime
from app.core.compat import utc_now as compat_utc_now
from app.db.tables import (
    AgentEventTable,
    AgentRunTable,
    AttachmentTable,
    ChatMessageTable,
    ChatSessionTable,
    ProjectTable,
    UiPreferenceTable,
)
from app.models.chat import (
    AgentEvent,
    AgentRun,
    ChatAttachment,
    ChatMessage,
    ChatSession,
    Project,
    UiPreferences,
    UpdatePreferencesRequest,
)
from app.services.context.skill_evidence import with_skill_evidence_from_material
from app.services.runtime_services import runtime_services


class ChatStore:
    def __init__(self) -> None:
        self._upload_dir = Path("storage/uploads")
        self._upload_dir.mkdir(parents=True, exist_ok=True)

    def ensure_seed_data(self, db: Session) -> None:
        project_count = db.scalar(select(func.count()).select_from(ProjectTable)) or 0
        if project_count == 0:
            db.add(ProjectTable(id="test", slug="test", name="测试", active=True))
        if not db.get(UiPreferenceTable, "default"):
            db.add(UiPreferenceTable(id="default"))
        db.commit()

    def list_projects(self, db: Session) -> list[Project]:
        self.ensure_seed_data(db)
        rows = db.scalars(select(ProjectTable).order_by(ProjectTable.created_at)).all()
        return [self._project_model(row) for row in rows]

    def create_project(self, db: Session, name: str, root_path: str | None) -> Project:
        self.ensure_seed_data(db)
        project_name = name.strip() or "新项目"
        project_id = self._new_id("project")
        slug = self._unique_slug(db, project_name)
        row = ProjectTable(
            id=project_id,
            slug=slug,
            name=project_name,
            root_path=root_path,
            active=False,
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return self._project_model(row)

    def select_project(self, db: Session, project_id: str) -> Project:
        self.ensure_seed_data(db)
        row = db.get(ProjectTable, project_id)
        if not row:
            raise HTTPException(status_code=404, detail="Project not found")

        for project in db.scalars(select(ProjectTable)).all():
            project.active = project.id == project_id
            project.updated_at = self._now_dt()
        db.commit()
        db.refresh(row)
        return self._project_model(row)

    def delete_project(self, db: Session, project_id: str) -> None:
        self.ensure_seed_data(db)
        row = db.get(ProjectTable, project_id)
        if not row:
            raise HTTPException(status_code=404, detail="Project not found")
        project_count = db.scalar(select(func.count()).select_from(ProjectTable)) or 0
        if project_count <= 1:
            raise HTTPException(status_code=400, detail="At least one project must remain")

        was_active = row.active
        db.delete(row)
        db.flush()

        if was_active:
            next_project = db.scalar(select(ProjectTable).order_by(ProjectTable.created_at))
            if next_project:
                next_project.active = True
                next_project.updated_at = self._now_dt()
        db.commit()

    def list_sessions(self, db: Session, project_id: str | None = None) -> list[ChatSession]:
        self.ensure_seed_data(db)
        stmt = (
            select(ChatSessionTable)
            .options(
                selectinload(ChatSessionTable.messages),
                selectinload(ChatSessionTable.attachments),
            )
            .order_by(ChatSessionTable.updated_at.desc())
        )
        if project_id:
            stmt = stmt.where(ChatSessionTable.project_id == project_id)
        return [self._session_model(row) for row in db.scalars(stmt).all()]

    def get_session(self, db: Session, session_id: str) -> ChatSession:
        row = self._require_session(db, session_id)
        return self._session_model(row)

    def create_session(
        self,
        db: Session,
        project_id: str,
        prompt: str,
        attachment_ids: list[str],
    ) -> ChatSession:
        self.select_project(db, project_id)
        session_id = self._new_id("session")
        now = self._now_dt()
        row = ChatSessionTable(
            id=session_id,
            project_id=project_id,
            title=prompt.strip()[:28] or "新的线程对话",
            updated_at=now,
            created_at=now,
        )
        row.messages.append(
            ChatMessageTable(
                id=self._new_id("msg"),
                role="user",
                content=prompt,
                created_at=now,
            )
        )
        db.add(row)
        db.flush()
        self._claim_attachments(db, session_id, attachment_ids)
        run = agent_runtime.create_turn(db, session_id=session_id)
        db.commit()
        agent_runtime.enqueue_turn(run_id=run.id, prompt=prompt)
        return self.get_session(db, session_id)

    def create_session_from_handoff(
        self,
        db: Session,
        *,
        handoff_id: str,
        source_session_id: str,
        title: str | None = None,
        prompt: str | None = None,
        handoff_context: str | None = None,
    ) -> ChatSession:
        source = self._require_session(db, source_session_id)
        self.select_project(db, source.project_id)
        now = self._now_dt()
        session_id = self._new_id("session")
        handoff_title = title.strip() if title else ""
        run_prompt = (prompt or self._handoff_start_prompt(handoff_context)).strip()
        row = ChatSessionTable(
            id=session_id,
            project_id=source.project_id,
            title=handoff_title or f"接力：{source.title[:40]}",
            handoff_package_id=handoff_id,
            source_session_id=source.id,
            updated_at=now,
            created_at=now,
        )
        if handoff_context:
            row.messages.append(
                ChatMessageTable(
                    id=self._new_id("msg"),
                    role="system",
                    content=self._render_handoff_context_message(
                        source_session_id=source.id,
                        handoff_id=handoff_id,
                        handoff_context=handoff_context,
                    ),
                    created_at=now,
                )
            )
        row.messages.append(
            ChatMessageTable(
                id=self._new_id("msg"),
                role="user",
                content=run_prompt,
                created_at=now,
            )
        )
        db.add(row)
        db.flush()
        run = agent_runtime.create_turn(db, session_id=session_id)
        db.commit()
        agent_runtime.enqueue_turn(run_id=run.id, prompt=run_prompt)
        return self.get_session(db, session_id)

    def append_message(
        self,
        db: Session,
        session_id: str,
        prompt: str,
        attachment_ids: list[str],
    ) -> ChatSession:
        row = self._require_session(db, session_id)
        now = self._now_dt()
        row.messages.append(
            ChatMessageTable(
                id=self._new_id("msg"),
                role="user",
                content=prompt,
                created_at=now,
            )
        )
        row.updated_at = now
        self._claim_attachments(db, session_id, attachment_ids)
        db.flush()
        run = agent_runtime.create_turn(db, session_id=session_id)
        db.commit()
        agent_runtime.enqueue_turn(run_id=run.id, prompt=prompt)
        return self.get_session(db, session_id)

    def rename_session(self, db: Session, session_id: str, title: str) -> ChatSession:
        row = self._require_session(db, session_id)
        row.title = title.strip() or row.title
        row.updated_at = self._now_dt()
        db.commit()
        return self.get_session(db, session_id)

    def delete_session(self, db: Session, session_id: str) -> None:
        row = self._require_session(db, session_id)
        db.delete(row)
        db.commit()

    def list_agent_runs(self, db: Session, session_id: str) -> list[AgentRun]:
        self._require_session(db, session_id)
        rows = agent_runtime.list_session_runs(db, session_id=session_id)
        return [self._run_model(row) for row in rows]

    def list_agent_events(self, db: Session, run_id: str) -> list[AgentEvent]:
        run = db.get(AgentRunTable, run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent run not found")
        rows = agent_runtime.list_run_events(db, run_id=run_id)
        return [self._event_model(row) for row in rows]

    def resolve_approval(self, db: Session, run_id: str, approved: bool) -> AgentRun:
        run = agent_runtime.resolve_approval(db, run_id=run_id, approved=approved)
        db.commit()
        return self._run_model(run)

    def cancel_run(self, db: Session, run_id: str) -> AgentRun:
        run = agent_runtime.cancel_run(db, run_id=run_id)
        db.commit()
        return self._run_model(run)

    def context_report(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None = None,
    ) -> dict:
        self._require_session(db, session_id)
        report = runtime_services.context_report.build(
            db,
            session_id=session_id,
            run_id=run_id,
            emit_event=False,
        )
        return report.as_dict()

    def compact_session(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None = None,
        custom_instructions: str | None = None,
    ) -> dict:
        self._require_session(db, session_id)
        prompt = "请压缩上下文"
        if custom_instructions:
            prompt += f"\n\n用户压缩指令:\n{custom_instructions}"
        context = runtime_services.context_builder.build_for_run(
            db,
            session_id=session_id,
            run_id=run_id,
            prompt=prompt,
            force_compaction=True,
        )
        skill_material = None
        if run_id:
            skill_material = runtime_services.skill_material.build_for_run(
                db,
                run_id=run_id,
                session_id=session_id,
            ).as_dict()
            context = with_skill_evidence_from_material(context, skill_material)
        if run_id:
            run = db.get(AgentRunTable, run_id)
            if run:
                record_context_compacted_event(db, run=run, context=context, commit=False)
        db.commit()
        report = runtime_services.context_report.build(
            db,
            session_id=session_id,
            run_id=run_id,
            emit_event=bool(run_id),
        )
        if run_id:
            db.commit()
        return {
            "session_id": session_id,
            "run_id": run_id,
            "compacted": context.compacted,
            "summary": context.summary,
            "context_window": report.context_window,
            "context_strategy": report.context_strategy,
            "compaction_history": report.compaction_history,
            "diagnostics": {
                "custom_instructions_present": bool(custom_instructions),
                "compact_result": self._compact_result_payload(context.compact_result),
                "skill_material": skill_material,
            },
        }

    def compact_run(
        self,
        db: Session,
        *,
        run_id: str,
        custom_instructions: str | None = None,
    ) -> dict:
        run = db.get(AgentRunTable, run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent run not found")
        return self.compact_session(
            db,
            session_id=run.session_id,
            run_id=run.id,
            custom_instructions=custom_instructions,
        )

    @staticmethod
    def _compact_result_payload(compact_result) -> dict | None:
        if not compact_result:
            return None
        return {
            "summary_sections": compact_result.summary_sections,
            "summary_section_keys": list(compact_result.summary_sections.keys()),
            "diagnostics": compact_result.diagnostics,
        }

    def get_preferences(self, db: Session) -> UiPreferences:
        self.ensure_seed_data(db)
        row = db.get(UiPreferenceTable, "default")
        if not row:
            raise HTTPException(status_code=500, detail="Preferences not initialized")
        return self._preference_model(row)

    def update_preferences(
        self,
        db: Session,
        request: UpdatePreferencesRequest,
    ) -> UiPreferences:
        self.ensure_seed_data(db)
        row = db.get(UiPreferenceTable, "default")
        if not row:
            raise HTTPException(status_code=500, detail="Preferences not initialized")
        if request.theme_id is not None:
            row.theme_id = request.theme_id
        if request.sidebar_width is not None:
            row.sidebar_width = min(640, max(260, request.sidebar_width))
        if request.outputs_open is not None:
            row.outputs_open = request.outputs_open
        row.updated_at = self._now_dt()
        db.commit()
        db.refresh(row)
        return self._preference_model(row)

    def save_upload(self, db: Session, file: UploadFile) -> ChatAttachment:
        attachment_id = self._new_id("att")
        safe_name = Path(file.filename or "upload.bin").name
        stored_name = f"{attachment_id}-{safe_name}"
        stored_path = self._upload_dir / stored_name

        with stored_path.open("wb") as output:
            shutil.copyfileobj(file.file, output)

        content_type = file.content_type or "application/octet-stream"
        row = AttachmentTable(
            id=attachment_id,
            filename=safe_name,
            content_type=content_type,
            size=stored_path.stat().st_size,
            kind="image" if content_type.startswith("image/") else "file",
            storage_path=str(stored_path),
            created_at=self._now_dt(),
        )
        db.add(row)
        db.commit()
        db.refresh(row)
        return self._attachment_model(row)

    def _claim_attachments(self, db: Session, session_id: str, attachment_ids: list[str]) -> None:
        if not attachment_ids:
            return
        rows = db.scalars(
            select(AttachmentTable).where(AttachmentTable.id.in_(attachment_ids))
        ).all()
        for row in rows:
            row.session_id = session_id

    def _require_session(self, db: Session, session_id: str) -> ChatSessionTable:
        row = db.scalar(
            select(ChatSessionTable)
            .where(ChatSessionTable.id == session_id)
            .options(
                selectinload(ChatSessionTable.messages),
                selectinload(ChatSessionTable.attachments),
            )
        )
        if not row:
            raise HTTPException(status_code=404, detail="Session not found")
        return row

    def _unique_slug(self, db: Session, name: str) -> str:
        base = re.sub(r"[^a-zA-Z0-9]+", "-", name.strip().lower()).strip("-") or "project"
        slug = base
        index = 2
        while db.scalar(select(ProjectTable).where(ProjectTable.slug == slug)):
            slug = f"{base}-{index}"
            index += 1
        return slug

    @staticmethod
    def _project_model(row: ProjectTable) -> Project:
        return Project(
            id=row.id,
            slug=row.slug,
            name=row.name,
            root_path=row.root_path,
            active=row.active,
        )

    @staticmethod
    def _message_model(row: ChatMessageTable) -> ChatMessage:
        return ChatMessage(
            id=row.id,
            role=row.role,  # type: ignore[arg-type]
            content=row.content,
            created_at=row.created_at.isoformat(),
        )

    @staticmethod
    def _attachment_model(row: AttachmentTable) -> ChatAttachment:
        return ChatAttachment(
            id=row.id,
            session_id=row.session_id,
            filename=row.filename,
            content_type=row.content_type,
            size=row.size,
            kind=row.kind,  # type: ignore[arg-type]
            stored_path=row.storage_path,
            created_at=row.created_at.isoformat(),
        )

    def _session_model(self, row: ChatSessionTable) -> ChatSession:
        return ChatSession(
            id=row.id,
            project_id=row.project_id,
            title=row.title,
            handoff_package_id=row.handoff_package_id,
            source_session_id=row.source_session_id,
            updated_at=row.updated_at.isoformat(),
            messages=[self._message_model(message) for message in row.messages],
            attachments=[self._attachment_model(attachment) for attachment in row.attachments],
        )

    @staticmethod
    def _run_model(row: AgentRunTable) -> AgentRun:
        return AgentRun(
            id=row.id,
            session_id=row.session_id,
            parent_run_id=row.parent_run_id,
            agent_role=row.agent_role,
            agent_name=row.agent_name,
            agent_type=row.agent_type,
            status=row.status,
            created_at=row.created_at.isoformat(),
            updated_at=row.updated_at.isoformat(),
            error_message=row.error_message,
        )

    @staticmethod
    def _event_model(row: AgentEventTable) -> AgentEvent:
        try:
            payload = json.loads(row.payload_json)
        except json.JSONDecodeError:
            payload = {}
        return AgentEvent(
            id=row.id,
            run_id=row.run_id,
            session_id=row.session_id,
            kind=row.kind,
            sequence=row.sequence,
            content=row.content,
            payload=payload if isinstance(payload, dict) else {},
            created_at=row.created_at.isoformat(),
        )

    @staticmethod
    def _preference_model(row: UiPreferenceTable) -> UiPreferences:
        return UiPreferences(
            theme_id=row.theme_id,
            sidebar_width=row.sidebar_width,
            outputs_open=row.outputs_open,
        )

    @staticmethod
    def _now_dt() -> datetime:
        return compat_utc_now()

    @staticmethod
    def _new_id(prefix: str) -> str:
        return f"{prefix}-{uuid.uuid4().hex[:12]}"

    @staticmethod
    def _handoff_start_prompt(handoff_context: str | None) -> str:
        if handoff_context:
            return "请接手这个交接包，先说明你理解的当前任务，并先验证当前项目状态。"
        return "请接手旧线程任务，先说明你理解的当前任务，并先验证当前项目状态。"

    @staticmethod
    def _render_handoff_context_message(
        *,
        source_session_id: str,
        handoff_id: str,
        handoff_context: str,
    ) -> str:
        return (
            "你正在接手另一个线程的任务。\n"
            f"来源线程: {source_session_id}\n"
            f"交接包: {handoff_id}\n\n"
            "注意:\n"
            "1. 交接包可能过期，不要无条件相信。\n"
            "2. 开始修改前，先检查当前项目状态。\n"
            "3. 如果交接包和当前代码冲突，以当前代码为准。\n\n"
            "交接包内容:\n"
            f"{handoff_context}"
        )


chat_store = ChatStore()
