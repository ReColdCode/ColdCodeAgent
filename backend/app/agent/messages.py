from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.db.tables import ChatMessageTable


@dataclass(frozen=True)
class AgentMessage:
    role: str
    content: str
    tool_call_id: str | None = None
    tool_name: str | None = None
    payload: dict[str, Any] = field(default_factory=dict)


def chat_messages_to_agent_messages(messages: list[ChatMessageTable]) -> list[AgentMessage]:
    return [
        AgentMessage(
            role=message.role,
            content=message.content,
            payload={"message_id": message.id},
        )
        for message in messages
    ]


def render_messages_for_prompt(messages: list[AgentMessage]) -> list[str]:
    rendered: list[str] = []
    for message in messages:
        prefix = message.role
        if message.tool_name:
            prefix += f":{message.tool_name}"
        if message.tool_call_id:
            prefix += f"[{message.tool_call_id}]"
        rendered.append(f"{prefix}: {message.content}")
    return rendered
