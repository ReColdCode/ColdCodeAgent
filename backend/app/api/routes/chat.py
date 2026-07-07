from typing import Annotated

from fastapi import APIRouter, Depends, File, UploadFile
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.chat import (
    AgentEvent,
    AgentRun,
    AppendMessageRequest,
    ApprovalResolveRequest,
    ChatAttachment,
    ChatSession,
    CreateHandoffSessionRequest,
    CreateProjectRequest,
    CreateSessionRequest,
    ManualCompactRequest,
    Project,
    ProjectSelectRequest,
    RenameSessionRequest,
    UiPreferences,
    UpdatePreferencesRequest,
)
from app.services.chat_store import chat_store

router = APIRouter()
DbSession = Annotated[Session, Depends(get_db)]


@router.get("/projects", response_model=list[Project])
def list_projects(db: DbSession) -> list[Project]:
    return chat_store.list_projects(db)


@router.post("/projects", response_model=Project)
def create_project(
    request: CreateProjectRequest,
    db: DbSession,
) -> Project:
    return chat_store.create_project(db, request.name, request.root_path)


@router.post("/projects/select", response_model=Project)
def select_project(
    request: ProjectSelectRequest,
    db: DbSession,
) -> Project:
    return chat_store.select_project(db, request.project_id)


@router.delete("/projects/{project_id}", status_code=204)
def delete_project(project_id: str, db: DbSession) -> None:
    chat_store.delete_project(db, project_id)


@router.get("/chat/sessions", response_model=list[ChatSession])
def list_sessions(
    db: DbSession,
    project_id: str | None = None,
) -> list[ChatSession]:
    return chat_store.list_sessions(db, project_id)


@router.post("/chat/sessions", response_model=ChatSession)
def create_session(
    request: CreateSessionRequest,
    db: DbSession,
) -> ChatSession:
    return chat_store.create_session(db, request.project_id, request.prompt, request.attachment_ids)


@router.post("/chat/sessions/from-handoff", response_model=ChatSession)
def create_session_from_handoff(
    request: CreateHandoffSessionRequest,
    db: DbSession,
) -> ChatSession:
    return chat_store.create_session_from_handoff(
        db,
        handoff_id=request.handoff_id,
        source_session_id=request.source_session_id,
        title=request.title,
        prompt=request.prompt,
        handoff_context=request.handoff_context,
    )


@router.get("/chat/sessions/{session_id}", response_model=ChatSession)
def get_session(session_id: str, db: DbSession) -> ChatSession:
    return chat_store.get_session(db, session_id)


@router.post("/chat/sessions/{session_id}/messages", response_model=ChatSession)
def append_message(
    session_id: str,
    request: AppendMessageRequest,
    db: DbSession,
) -> ChatSession:
    return chat_store.append_message(db, session_id, request.prompt, request.attachment_ids)


@router.patch("/chat/sessions/{session_id}", response_model=ChatSession)
def rename_session(
    session_id: str,
    request: RenameSessionRequest,
    db: DbSession,
) -> ChatSession:
    return chat_store.rename_session(db, session_id, request.title)


@router.delete("/chat/sessions/{session_id}", status_code=204)
def delete_session(session_id: str, db: DbSession) -> None:
    chat_store.delete_session(db, session_id)


@router.get("/chat/sessions/{session_id}/runs", response_model=list[AgentRun])
def list_agent_runs(session_id: str, db: DbSession) -> list[AgentRun]:
    return chat_store.list_agent_runs(db, session_id)


@router.get("/chat/sessions/{session_id}/context-report", response_model=dict)
def get_context_report(session_id: str, db: DbSession, run_id: str | None = None) -> dict:
    return chat_store.context_report(db, session_id=session_id, run_id=run_id)


@router.post("/chat/sessions/{session_id}/compact", response_model=dict)
def compact_session_context(
    session_id: str,
    request: ManualCompactRequest,
    db: DbSession,
    run_id: str | None = None,
) -> dict:
    return chat_store.compact_session(
        db,
        session_id=session_id,
        run_id=run_id,
        custom_instructions=request.custom_instructions,
    )


@router.get("/chat/runs/{run_id}/events", response_model=list[AgentEvent])
def list_agent_events(run_id: str, db: DbSession) -> list[AgentEvent]:
    return chat_store.list_agent_events(db, run_id)


@router.post("/chat/runs/{run_id}/compact", response_model=dict)
def compact_run_context(
    run_id: str,
    request: ManualCompactRequest,
    db: DbSession,
) -> dict:
    return chat_store.compact_run(
        db,
        run_id=run_id,
        custom_instructions=request.custom_instructions,
    )


@router.post("/chat/runs/{run_id}/approval", response_model=AgentRun)
def resolve_agent_approval(
    run_id: str,
    request: ApprovalResolveRequest,
    db: DbSession,
) -> AgentRun:
    return chat_store.resolve_approval(db, run_id, request.approved)


@router.post("/chat/runs/{run_id}/cancel", response_model=AgentRun)
def cancel_agent_run(run_id: str, db: DbSession) -> AgentRun:
    return chat_store.cancel_run(db, run_id)


@router.post("/attachments", response_model=ChatAttachment)
def upload_attachment(
    file: Annotated[UploadFile, File(...)],
    db: DbSession,
) -> ChatAttachment:
    return chat_store.save_upload(db, file)


@router.get("/preferences", response_model=UiPreferences)
def get_preferences(db: DbSession) -> UiPreferences:
    return chat_store.get_preferences(db)


@router.patch("/preferences", response_model=UiPreferences)
def update_preferences(
    request: UpdatePreferencesRequest,
    db: DbSession,
) -> UiPreferences:
    return chat_store.update_preferences(db, request)
