from typing import Literal

from pydantic import BaseModel, Field

HandoffStatus = Literal["draft", "confirmed", "used", "archived"]


class HandoffPackageContentModel(BaseModel):
    goal: str = ""
    current_state: str = ""
    completed: list[str] = Field(default_factory=list)
    pending: list[str] = Field(default_factory=list)
    decisions: list[str] = Field(default_factory=list)
    files: list[str] = Field(default_factory=list)
    commands: list[str] = Field(default_factory=list)
    risks: list[str] = Field(default_factory=list)
    next_steps: list[str] = Field(default_factory=list)


class HandoffPackageModel(BaseModel):
    id: str
    project_id: str
    source_session_id: str
    target_session_id: str | None = None
    title: str
    status: HandoffStatus
    content: HandoffPackageContentModel
    source_event_ids: list[str] = Field(default_factory=list)
    created_at: str
    updated_at: str
    confirmed_at: str | None = None
    used_at: str | None = None


class GenerateHandoffResponse(BaseModel):
    handoff: HandoffPackageModel
    diagnostics: dict = Field(default_factory=dict)


class UpdateHandoffRequest(BaseModel):
    title: str | None = None
    status: HandoffStatus | None = None
    content: HandoffPackageContentModel | None = None


class CreateSessionFromHandoffRequest(BaseModel):
    prompt: str | None = None


class CreateSessionFromHandoffResponse(BaseModel):
    session_id: str
    handoff: HandoffPackageModel
