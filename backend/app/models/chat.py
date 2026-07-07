from typing import Literal

from pydantic import BaseModel, Field

MessageRole = Literal["user", "assistant", "system"]
AttachmentKind = Literal["file", "image", "folder"]


class Project(BaseModel):
    id: str
    slug: str
    name: str
    root_path: str | None = None
    active: bool = False


class CreateProjectRequest(BaseModel):
    name: str
    root_path: str | None = None


class ProjectSelectRequest(BaseModel):
    project_id: str


class ChatMessage(BaseModel):
    id: str
    role: MessageRole
    content: str
    created_at: str


class ChatAttachment(BaseModel):
    id: str
    session_id: str | None = None
    filename: str
    content_type: str
    size: int
    kind: AttachmentKind
    stored_path: str
    created_at: str


class ChatSession(BaseModel):
    id: str
    project_id: str
    title: str
    handoff_package_id: str | None = None
    source_session_id: str | None = None
    updated_at: str
    messages: list[ChatMessage] = Field(default_factory=list)
    attachments: list[ChatAttachment] = Field(default_factory=list)


class AgentRun(BaseModel):
    id: str
    session_id: str
    parent_run_id: str | None = None
    agent_role: str = "coordinator"
    agent_name: str | None = None
    agent_type: str | None = None
    status: str
    created_at: str
    updated_at: str
    error_message: str | None = None


class AgentEvent(BaseModel):
    id: str
    run_id: str
    session_id: str
    kind: str
    sequence: int
    content: str
    payload: dict = Field(default_factory=dict)
    created_at: str


class ApprovalResolveRequest(BaseModel):
    approved: bool


class ManualCompactRequest(BaseModel):
    custom_instructions: str | None = None
    preserve_files: list[str] = Field(default_factory=list)
    preserve_attachments: list[str] = Field(default_factory=list)
    preserve_memory_files: list[str] = Field(default_factory=list)
    preserve_skills: list[str] = Field(default_factory=list)


class CreateSessionRequest(BaseModel):
    project_id: str = "test"
    prompt: str
    attachment_ids: list[str] = Field(default_factory=list)


class CreateHandoffSessionRequest(BaseModel):
    handoff_id: str
    source_session_id: str
    title: str | None = None
    prompt: str | None = None
    handoff_context: str | None = None


class AppendMessageRequest(BaseModel):
    prompt: str
    attachment_ids: list[str] = Field(default_factory=list)


class RenameSessionRequest(BaseModel):
    title: str


class UiPreferences(BaseModel):
    theme_id: str = "dark"
    sidebar_width: int = 384
    outputs_open: bool = True


class UpdatePreferencesRequest(BaseModel):
    theme_id: str | None = None
    sidebar_width: int | None = None
    outputs_open: bool | None = None
