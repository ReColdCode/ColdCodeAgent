from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, backref, mapped_column, relationship

from app.core.compat import utc_now as compat_utc_now
from app.db.session import Base


def utc_now() -> datetime:
    return compat_utc_now()


class ProjectTable(Base):
    __tablename__ = "codeagent_projects"
    __table_args__ = (UniqueConstraint("slug", name="uq_codeagent_projects_slug"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    slug: Mapped[str] = mapped_column(String(96), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    root_path: Mapped[str | None] = mapped_column(String(1024))
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    sessions: Mapped[list["ChatSessionTable"]] = relationship(
        back_populates="project",
        cascade="all, delete-orphan",
    )


class ChatSessionTable(Base):
    __tablename__ = "codeagent_chat_sessions"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    project_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_projects.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    title: Mapped[str] = mapped_column(String(256), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    handoff_package_id: Mapped[str | None] = mapped_column(String(64), index=True)
    source_session_id: Mapped[str | None] = mapped_column(
        ForeignKey("codeagent_chat_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    project: Mapped[ProjectTable] = relationship(back_populates="sessions")
    messages: Mapped[list["ChatMessageTable"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
        order_by="ChatMessageTable.created_at",
    )
    attachments: Mapped[list["AttachmentTable"]] = relationship(
        back_populates="session",
        cascade="all, delete-orphan",
    )
    source_session: Mapped["ChatSessionTable | None"] = relationship(
        "ChatSessionTable",
        remote_side=[id],
    )


class ChatMessageTable(Base):
    __tablename__ = "codeagent_chat_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    role: Mapped[str] = mapped_column(String(24), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    token_count: Mapped[int | None] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    session: Mapped[ChatSessionTable] = relationship(back_populates="messages")


class AttachmentTable(Base):
    __tablename__ = "codeagent_attachments"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str | None] = mapped_column(
        ForeignKey("codeagent_chat_sessions.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    content_type: Mapped[str] = mapped_column(String(128), nullable=False)
    size: Mapped[int] = mapped_column(Integer, nullable=False)
    kind: Mapped[str] = mapped_column(String(24), nullable=False)
    storage_path: Mapped[str] = mapped_column(String(1024), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    session: Mapped[ChatSessionTable | None] = relationship(back_populates="attachments")


class UiPreferenceTable(Base):
    __tablename__ = "codeagent_ui_preferences"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    theme_id: Mapped[str] = mapped_column(String(32), nullable=False, default="dark")
    sidebar_width: Mapped[int] = mapped_column(Integer, nullable=False, default=384)
    outputs_open: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class AgentRunTable(Base):
    __tablename__ = "codeagent_agent_runs"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    session_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("codeagent_agent_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    agent_role: Mapped[str] = mapped_column(String(32), nullable=False, default="coordinator")
    agent_name: Mapped[str | None] = mapped_column(String(96))
    agent_type: Mapped[str | None] = mapped_column(String(96))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    pending_tool_json: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    events: Mapped[list["AgentEventTable"]] = relationship(
        back_populates="run",
        cascade="all, delete-orphan",
        order_by="AgentEventTable.sequence",
    )
    parent_run: Mapped["AgentRunTable | None"] = relationship(
        "AgentRunTable",
        backref=backref("child_runs"),
        remote_side=[id],
    )


class SubagentTaskTable(Base):
    __tablename__ = "codeagent_subagent_tasks"
    __table_args__ = (
        UniqueConstraint("parent_run_id", "tool_call_id", name="uq_codeagent_subagent_parent_tool"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    parent_run_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_agent_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    child_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("codeagent_agent_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    session_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    tool_call_id: Mapped[str] = mapped_column(String(96), nullable=False)
    agent_type: Mapped[str] = mapped_column(String(96), nullable=False)
    agent_name: Mapped[str] = mapped_column(String(96), nullable=False)
    description: Mapped[str] = mapped_column(String(256), nullable=False)
    prompt: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    stage: Mapped[str | None] = mapped_column(String(64))
    progress_message: Mapped[str | None] = mapped_column(Text)
    last_heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    result: Mapped[str | None] = mapped_column(Text)
    aggregate_result: Mapped[str | None] = mapped_column(Text)
    error_message: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)


class SubagentMessageTable(Base):
    __tablename__ = "codeagent_subagent_messages"

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    subagent_task_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_subagent_tasks.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    parent_run_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_agent_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    child_run_id: Mapped[str | None] = mapped_column(
        ForeignKey("codeagent_agent_runs.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    )
    sender: Mapped[str] = mapped_column(String(96), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    summary: Mapped[str | None] = mapped_column(String(256))
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)
    drained_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class AgentEventTable(Base):
    __tablename__ = "codeagent_agent_events"
    __table_args__ = (
        UniqueConstraint("run_id", "sequence", name="uq_codeagent_agent_events_run_sequence"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    run_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_agent_runs.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    session_id: Mapped[str] = mapped_column(
        ForeignKey("codeagent_chat_sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    )
    kind: Mapped[str] = mapped_column(String(48), nullable=False)
    sequence: Mapped[int] = mapped_column(Integer, nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    payload_json: Mapped[str] = mapped_column(Text, nullable=False, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utc_now)

    run: Mapped[AgentRunTable] = relationship(back_populates="events")
