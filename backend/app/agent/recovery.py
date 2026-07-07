from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.agent.events import decode_event_payload
from app.agent.messages import AgentMessage
from app.agent.planner_types import ToolObservation
from app.agent.state import AgentEventKind
from app.db.tables import AgentEventTable


@dataclass
class RecoveredToolCall:
    tool_name: str
    tool_input: dict[str, Any]
    tool_call_id: str


@dataclass
class RecoveredRunState:
    prompt: str | None = None
    assistant_messages: list[str] = field(default_factory=list)
    messages: list[AgentMessage] = field(default_factory=list)
    compact_summaries: list[str] = field(default_factory=list)
    observations: list[ToolObservation] = field(default_factory=list)
    executed_calls: set[str] = field(default_factory=set)
    pending_approval: dict[str, Any] | None = None
    cancelled: bool = False
    failed: bool = False
    completed: bool = False
    incomplete_tool_calls: list[RecoveredToolCall] = field(default_factory=list)

    @property
    def context_messages(self) -> list[AgentMessage]:
        messages: list[AgentMessage] = []
        if self.compact_summaries:
            messages.append(AgentMessage(role="system", content=self.compact_summaries[-1]))
        if self.prompt:
            messages.append(AgentMessage(role="user", content=self.prompt))
        messages.extend(self.messages[-8:])
        return messages


def recover_run_state(events: list[AgentEventTable]) -> RecoveredRunState:
    state = RecoveredRunState()
    pending_calls: dict[str, tuple[str, dict[str, Any]]] = {}
    for event in sorted(events, key=lambda item: item.sequence):
        payload = decode_event_payload(event)
        tool_call_id = str(payload.get("tool_call_id") or "")

        if event.kind == AgentEventKind.USER_MESSAGE.value:
            state.prompt = event.content
            state.messages.append(AgentMessage(role="user", content=event.content))
            continue

        if event.kind == AgentEventKind.CONTEXT_COMPACTED.value:
            state.compact_summaries.append(event.content)
            state.messages.append(AgentMessage(role="system", content=event.content))
            continue

        if event.kind == AgentEventKind.ASSISTANT_MESSAGE.value:
            state.assistant_messages.append(event.content)
            state.messages.append(AgentMessage(role="assistant", content=event.content))
            state.completed = True
            continue

        if event.kind == AgentEventKind.APPROVAL_REQUEST.value:
            state.pending_approval = payload
            continue

        if event.kind == AgentEventKind.APPROVAL_RESOLVED.value:
            state.pending_approval = None
            continue

        if event.kind == AgentEventKind.RUN_CANCELLED.value:
            state.cancelled = True
            continue

        if event.kind == AgentEventKind.ERROR.value:
            state.failed = True

        if event.kind == AgentEventKind.TOOL_CALL.value and tool_call_id:
            tool_input = payload.get("tool_input")
            pending_calls[tool_call_id] = (
                str(payload.get("tool_name") or ""),
                tool_input if isinstance(tool_input, dict) else {},
            )
            state.executed_calls.add(tool_call_id)
            state.messages.append(
                AgentMessage(
                    role="assistant",
                    content=event.content,
                    tool_call_id=tool_call_id,
                    tool_name=str(payload.get("tool_name") or ""),
                    payload=payload,
                )
            )
            continue

        if event.kind != AgentEventKind.TOOL_RESULT.value or not tool_call_id:
            continue

        tool_name, tool_input = pending_calls.pop(tool_call_id, ("", {}))
        state.executed_calls.add(tool_call_id)
        state.observations.append(
            ToolObservation(
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                tool_input=tool_input,
                success=bool(payload.get("success")),
                content=event.content,
            )
        )
        state.messages.append(
            AgentMessage(
                role="tool",
                content=event.content,
                tool_call_id=tool_call_id,
                tool_name=tool_name,
                payload=payload,
            )
        )
    state.incomplete_tool_calls = [
        RecoveredToolCall(
            tool_name=tool_name,
            tool_input=tool_input,
            tool_call_id=tool_call_id,
        )
        for tool_call_id, (tool_name, tool_input) in pending_calls.items()
    ]
    return state
