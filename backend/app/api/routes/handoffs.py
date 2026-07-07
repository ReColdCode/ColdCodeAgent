from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.models.handoff import (
    CreateSessionFromHandoffRequest,
    CreateSessionFromHandoffResponse,
    GenerateHandoffResponse,
    HandoffPackageContentModel,
    HandoffPackageModel,
    UpdateHandoffRequest,
)
from app.services.chat_store import chat_store
from app.services.handoff.models import HandoffPackage, HandoffPackageContent
from app.services.runtime_services import runtime_services

router = APIRouter()
DbSession = Annotated[Session, Depends(get_db)]


@router.post("/chat/sessions/{session_id}/handoffs", response_model=GenerateHandoffResponse)
def generate_handoff(session_id: str, db: DbSession) -> GenerateHandoffResponse:
    try:
        result = runtime_services.handoff_generator.generate_draft(
            db,
            source_session_id=session_id,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Session not found") from None
    db.commit()
    return GenerateHandoffResponse(
        handoff=_handoff_model(result.package),
        diagnostics=result.diagnostics,
    )


@router.get("/handoffs/{handoff_id}", response_model=HandoffPackageModel)
def get_handoff(handoff_id: str, db: DbSession) -> HandoffPackageModel:
    try:
        package = runtime_services.handoff_store.get_handoff(db, handoff_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Handoff package not found") from None
    return _handoff_model(package)


@router.patch("/handoffs/{handoff_id}", response_model=HandoffPackageModel)
def update_handoff(
    handoff_id: str,
    request: UpdateHandoffRequest,
    db: DbSession,
) -> HandoffPackageModel:
    try:
        package = runtime_services.handoff_store.update_handoff(
            db,
            handoff_id=handoff_id,
            title=request.title,
            content=_content_service_model(request.content) if request.content else None,
            status=request.status,
        )
    except KeyError:
        raise HTTPException(status_code=404, detail="Handoff package not found") from None
    db.commit()
    return _handoff_model(package)


@router.post(
    "/handoffs/{handoff_id}/create-session",
    response_model=CreateSessionFromHandoffResponse,
)
def create_session_from_handoff(
    handoff_id: str,
    request: CreateSessionFromHandoffRequest,
    db: DbSession,
) -> CreateSessionFromHandoffResponse:
    try:
        package = runtime_services.handoff_store.get_handoff(db, handoff_id)
    except KeyError:
        raise HTTPException(status_code=404, detail="Handoff package not found") from None
    prompt = request.prompt or _default_handoff_prompt(package)
    handoff_context = runtime_services.handoff_injector.render_package(package)
    session = chat_store.create_session_from_handoff(
        db,
        handoff_id=handoff_id,
        source_session_id=package.source_session_id,
        title=f"接力：{package.title}",
        prompt=prompt,
        handoff_context=handoff_context,
    )
    used = runtime_services.handoff_store.mark_used(
        db,
        handoff_id=handoff_id,
        target_session_id=session.id,
    )
    db.commit()
    return CreateSessionFromHandoffResponse(session_id=session.id, handoff=_handoff_model(used))


def _default_handoff_prompt(package: HandoffPackage) -> str:
    goal = package.content.goal.strip() or package.title
    return (
        "我正在接手旧线程任务。请先根据交接包确认当前目标，"
        "然后重新检查当前项目状态再继续。"
        f"\n\n交接目标：{goal}"
    )


def _content_service_model(value: HandoffPackageContentModel) -> HandoffPackageContent:
    return HandoffPackageContent.from_dict(value.model_dump())


def _handoff_model(package: HandoffPackage) -> HandoffPackageModel:
    data = package.to_dict()
    return HandoffPackageModel(**data)
