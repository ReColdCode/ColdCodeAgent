from __future__ import annotations

import json
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.messages import AgentMessage
from app.agent.planner_types import ToolCallRequest, ToolObservation
from app.db.tables import AgentRunTable


def load_pending_tool(run: AgentRunTable) -> dict[str, Any]:
    if not run.pending_tool_json:
        return {}
    value = json.loads(run.pending_tool_json)
    return value if isinstance(value, dict) else {}


def store_pending_tool(
    run: AgentRunTable,
    tool_call: ToolCallRequest,
    *,
    prompt: str,
    context_messages: list[AgentMessage],
    observations: list[ToolObservation],
    executed_calls: set[str],
    remaining_tool_calls: list[ToolCallRequest] | None = None,
    approval_payload: dict[str, Any] | None = None,
    step: int | None = None,
) -> None:
    run.pending_tool_json = json.dumps(
        {
            "tool_call": {
                "id": tool_call.id,
                "name": tool_call.name,
                "input": tool_call.input,
            },
            "prompt": prompt,
            "context_messages": [_serialize_message(message) for message in context_messages],
            "observations": [_serialize_observation(item) for item in observations],
            "executed_calls": sorted(executed_calls),
            "remaining_tool_calls": [
                {"id": item.id, "name": item.name, "input": item.input}
                for item in remaining_tool_calls or []
            ],
            "approval_payload": approval_payload or {},
            "step": step,
        },
        ensure_ascii=False,
    )


def clear_pending_tool(run: AgentRunTable) -> None:
    run.pending_tool_json = None


def latest_waiting_run(db: Session, session_id: str) -> AgentRunTable | None:
    return db.scalar(
        select(AgentRunTable)
        .where(
            AgentRunTable.session_id == session_id,
            AgentRunTable.status == "waiting_approval",
        )
        .order_by(AgentRunTable.updated_at.desc())
        .limit(1)
    )


def _serialize_message(message: AgentMessage) -> dict[str, Any]:
    return {
        "role": message.role,
        "content": message.content,
        "tool_call_id": message.tool_call_id,
        "tool_name": message.tool_name,
        "payload": message.payload,
    }


def deserialize_messages(value: Any) -> list[AgentMessage]:
    if not isinstance(value, list):
        return []
    messages: list[AgentMessage] = []
    for item in value:
        if isinstance(item, dict):
            messages.append(
                AgentMessage(
                    role=str(item.get("role") or "user"),
                    content=str(item.get("content") or ""),
                    tool_call_id=str(item.get("tool_call_id") or "") or None,
                    tool_name=str(item.get("tool_name") or "") or None,
                    payload=item.get("payload") if isinstance(item.get("payload"), dict) else {},
                )
            )
    return messages


def _serialize_observation(item: ToolObservation) -> dict[str, Any]:
    return {
        "tool_call_id": item.tool_call_id,
        "tool_name": item.tool_name,
        "tool_input": item.tool_input,
        "success": item.success,
        "content": item.content,
    }


def deserialize_tool_call(value: Any) -> ToolCallRequest | None:
    if not isinstance(value, dict):
        return None
    name = str(value.get("name") or "")
    if not name:
        return None
    tool_input = value.get("input")
    tool_call_id = str(value.get("id") or "") or ToolCallRequest.create(name).id
    return ToolCallRequest(
        id=tool_call_id,
        name=name,
        input=tool_input if isinstance(tool_input, dict) else {},
    )


def deserialize_tool_calls(value: Any) -> list[ToolCallRequest]:
    if not isinstance(value, list):
        return []
    calls = [deserialize_tool_call(item) for item in value]
    return [item for item in calls if item is not None]
