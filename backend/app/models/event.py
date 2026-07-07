from typing import Literal

from pydantic import BaseModel

EventType = Literal[
    "user_message",
    "agent_message",
    "tool_call",
    "terminal_output",
    "file_change",
    "approval_required",
    "system_log",
]


class SessionEvent(BaseModel):
    id: str
    type: EventType
    title: str
    content: str
    timestamp: str
    status: str | None = None
    metadata: dict[str, str] = {}
