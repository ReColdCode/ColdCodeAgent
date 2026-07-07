from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session

from app.agent.events import append_event
from app.agent.state import AgentEventKind
from app.db.tables import AgentRunTable, SubagentTaskTable


def append_subagent_event(
    db: Session,
    *,
    parent_run: AgentRunTable,
    task: SubagentTaskTable,
    kind: AgentEventKind,
    content: str,
    payload: dict[str, Any] | None = None,
) -> None:
    append_event(
        db,
        run_id=parent_run.id,
        session_id=parent_run.session_id,
        kind=kind,
        content=content,
        payload={
            "subagent_task_id": task.id,
            "child_run_id": task.child_run_id,
            "agent_type": task.agent_type,
            "agent_name": task.agent_name,
            "description": task.description,
            "output_path": str(Path(".codeagent") / "subagents" / task.id / "output.md"),
            **(payload or {}),
        },
    )
