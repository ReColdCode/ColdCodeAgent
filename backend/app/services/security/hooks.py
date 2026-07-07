from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.agent.events import append_event
from app.agent.state import AgentEventKind
from app.core.compat import utc_now

logger = logging.getLogger("app.runtime.hooks")


@dataclass(frozen=True)
class RuntimeEvent:
    kind: str
    payload: dict[str, Any]
    created_at: datetime = field(default_factory=utc_now)


HookEvent = RuntimeEvent


class HookManager:
    def __init__(self) -> None:
        self.events: list[RuntimeEvent] = []

    def before_tool_call(
        self,
        payload: dict[str, Any],
        *,
        db: Session | None = None,
        session_id: str | None = None,
    ) -> RuntimeEvent:
        return self._record("tool_before", payload, db=db, session_id=session_id)

    def after_tool_call(
        self,
        payload: dict[str, Any],
        *,
        db: Session | None = None,
        session_id: str | None = None,
    ) -> RuntimeEvent:
        return self._record("tool_after", payload, db=db, session_id=session_id)

    def before_model_call(
        self,
        payload: dict[str, Any],
        *,
        db: Session | None = None,
        session_id: str | None = None,
    ) -> RuntimeEvent:
        return self._record("model_before", payload, db=db, session_id=session_id)

    def after_model_call(
        self,
        payload: dict[str, Any],
        *,
        db: Session | None = None,
        session_id: str | None = None,
    ) -> RuntimeEvent:
        return self._record("model_after", payload, db=db, session_id=session_id)

    def before_context_compact(
        self,
        payload: dict[str, Any],
        *,
        db: Session | None = None,
        session_id: str | None = None,
    ) -> RuntimeEvent:
        return self._record("context_compact_before", payload, db=db, session_id=session_id)

    def after_context_compact(
        self,
        payload: dict[str, Any],
        *,
        db: Session | None = None,
        session_id: str | None = None,
    ) -> RuntimeEvent:
        return self._record("context_compact_after", payload, db=db, session_id=session_id)

    def _record(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        db: Session | None = None,
        session_id: str | None = None,
    ) -> RuntimeEvent:
        event = RuntimeEvent(kind=kind, payload=payload)
        self.events.append(event)
        logger.info("runtime_hook kind=%s summary=%s", kind, _log_summary(payload))
        run_id = str(payload.get("run_id") or "")
        if db is not None and run_id and session_id:
            append_event(
                db,
                run_id=run_id,
                session_id=session_id,
                kind=AgentEventKind.RUNTIME_HOOK,
                content=kind,
                payload={"hook": kind, **payload},
            )
        return event


def _log_summary(payload: dict[str, Any]) -> dict[str, Any]:
    return {
        key: payload.get(key)
        for key in (
            "run_id",
            "step",
            "tool_name",
            "tool_call_id",
            "action_kind",
            "finish_reason",
            "progress_state",
            "model_elapsed_ms",
            "model_attempt_count",
            "model_retry_count",
            "model_name",
        )
        if key in payload
    }
