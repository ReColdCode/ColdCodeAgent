from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.state import AgentEventKind
from app.db.tables import AgentEventTable
from app.services.context.models import ContextRound
from app.services.context.tokens import estimate_tokens


@dataclass(frozen=True)
class ContextRoundBuildResult:
    rounds: list[ContextRound] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)


class ContextRoundBuilder:
    def build_from_messages(self, messages: list[str]) -> list[ContextRound]:
        return [
            ContextRound(
                round_id=f"message[{index}]",
                sequence_start=index,
                sequence_end=index,
                user_message_ids=[f"message[{index}]"]
                if self._looks_like_user_message(message)
                else [],
                assistant_message_ids=[f"message[{index}]"]
                if self._looks_like_assistant_message(message)
                else [],
                tool_call_ids=self._tool_ids_from_text(message, kind="call"),
                tool_result_ids=self._tool_ids_from_text(message, kind="result"),
                token_estimate=estimate_tokens(message),
            )
            for index, message in enumerate(messages)
        ]

    def build_from_events(
        self,
        db: Session,
        *,
        run_id: str | None = None,
        session_id: str | None = None,
        limit: int = 200,
    ) -> ContextRoundBuildResult:
        stmt = select(AgentEventTable)
        if run_id:
            stmt = stmt.where(AgentEventTable.run_id == run_id)
        elif session_id:
            stmt = stmt.where(AgentEventTable.session_id == session_id)
        else:
            return ContextRoundBuildResult(diagnostics={"skip_reason": "no_scope"})
        events = list(db.scalars(stmt.order_by(AgentEventTable.sequence.asc()).limit(limit)).all())
        rounds = self.build_from_event_rows(events)
        return ContextRoundBuildResult(
            rounds=rounds,
            diagnostics={
                "source": "context_round_builder_v1",
                "event_count": len(events),
                "round_count": len(rounds),
                "scope": "run" if run_id else "session",
                "run_id": run_id,
                "session_id": session_id,
            },
        )

    def build_from_event_rows(self, events: list[AgentEventTable]) -> list[ContextRound]:
        rounds: list[ContextRound] = []
        current: dict[str, Any] | None = None
        for event in events:
            payload = self._payload(event)
            step = payload.get("step")
            round_key = f"step-{step}" if step is not None else f"seq-{event.sequence}"
            if current is None or (
                step is not None
                and current.get("step") is not None
                and current.get("step") != step
            ):
                if current is not None:
                    rounds.append(self._round_from_state(current))
                current = {
                    "round_id": round_key,
                    "step": step,
                    "sequence_start": event.sequence,
                    "sequence_end": event.sequence,
                    "user_message_ids": [],
                    "assistant_message_ids": [],
                    "tool_call_ids": [],
                    "tool_result_ids": [],
                    "texts": [],
                }
            current["sequence_end"] = event.sequence
            current["texts"].append(event.content)
            tool_call_id = str(payload.get("tool_call_id") or payload.get("id") or "")
            if event.kind == AgentEventKind.TOOL_CALL.value and tool_call_id:
                current["tool_call_ids"].append(tool_call_id)
            elif event.kind == AgentEventKind.TOOL_RESULT.value and tool_call_id:
                current["tool_result_ids"].append(tool_call_id)
            elif event.kind in {
                AgentEventKind.ASSISTANT_MESSAGE.value,
                AgentEventKind.ASSISTANT_DELTA.value,
            }:
                current["assistant_message_ids"].append(event.id)
            elif event.kind == AgentEventKind.USER_MESSAGE.value:
                current["user_message_ids"].append(event.id)
        if current is not None:
            rounds.append(self._round_from_state(current))
        return rounds

    @staticmethod
    def _round_from_state(state: dict[str, Any]) -> ContextRound:
        texts = [str(item) for item in state.get("texts") or []]
        return ContextRound(
            round_id=str(state["round_id"]),
            sequence_start=int(state["sequence_start"]),
            sequence_end=int(state["sequence_end"]),
            user_message_ids=list(state.get("user_message_ids") or []),
            assistant_message_ids=list(state.get("assistant_message_ids") or []),
            tool_call_ids=list(state.get("tool_call_ids") or []),
            tool_result_ids=list(state.get("tool_result_ids") or []),
            token_estimate=sum(estimate_tokens(item) for item in texts),
        )

    @staticmethod
    def _payload(event: AgentEventTable) -> dict[str, Any]:
        try:
            value = json.loads(event.payload_json)
        except Exception:
            return {}
        return value if isinstance(value, dict) else {}

    @staticmethod
    def _looks_like_user_message(value: str) -> bool:
        return value.lstrip().lower().startswith(("用户:", "user:"))

    @staticmethod
    def _looks_like_assistant_message(value: str) -> bool:
        return value.lstrip().lower().startswith(("assistant:", "助手:"))

    @staticmethod
    def _tool_ids_from_text(value: str, *, kind: str) -> list[str]:
        lowered = value.lower()
        if kind == "call" and not any(marker in lowered for marker in ("tool_call", "tool_use")):
            return []
        if kind == "result" and "tool_result" not in lowered:
            return []
        import re

        ids = re.findall(r"(?:tool_call_id|tool_use_id|id)\s*[:=]\s*([A-Za-z0-9_.:-]+)", value)
        return ids or [f"text-{kind}"]
