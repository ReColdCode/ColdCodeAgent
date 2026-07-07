from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

from app.core.compat import StrEnum


class IntentPhase(StrEnum):
    NORMAL_CHAT = "normal_chat"
    IMMEDIATE_ACTION = "immediate_action"
    FUTURE_GOAL = "future_goal"
    NEGATIVE_INSTRUCTION = "negative_instruction"
    META_DISCUSSION = "meta_discussion"
    MEMORY_INSTRUCTION = "memory_instruction"
    HANDOFF_TAKEOVER = "handoff_takeover"
    SKILL_OPERATION = "skill_operation"
    READ_ONLY_ANALYSIS = "read_only_analysis"
    WRITE_OPERATION = "write_operation"
    SHELL_OPERATION = "shell_operation"
    SEARCH_OPERATION = "search_operation"
    MULTI_AGENT_DELEGATION = "multi_agent_delegation"
    CLARIFICATION_NEEDED = "clarification_needed"


class IntentActionMode(StrEnum):
    NO_TOOL = "no_tool"
    READ_ONLY = "read_only"
    WRITE_WITH_APPROVAL = "write_with_approval"
    SHELL_WITH_APPROVAL = "shell_with_approval"
    DELEGATE_WORKER = "delegate_worker"
    MEMORY_ONLY = "memory_only"
    ASK_USER = "ask_user"


class IntentSource(StrEnum):
    RULE = "rule"
    MODEL = "model"
    RULE_MODEL_CONSENSUS = "rule_model_consensus"
    RULE_MODEL_CONFLICT = "rule_model_conflict"
    FALLBACK = "fallback"


@dataclass(frozen=True)
class IntentCandidate:
    phase: IntentPhase
    action_mode: IntentActionMode
    primary_goal: str
    confidence: float
    source: IntentSource
    reason: str
    evidence: list[str] = field(default_factory=list)
    user_constraints: list[str] = field(default_factory=list)
    negative_constraints: list[str] = field(default_factory=list)
    future_goals: list[str] = field(default_factory=list)
    entities: dict[str, Any] = field(default_factory=dict)
    target_files: list[str] = field(default_factory=list)
    requested_tools: list[str] = field(default_factory=list)
    requires_clarification: bool = False
    clarification_question: str | None = None
    priority: str = "normal"
    can_drive_action: bool = True
    conflict_reasons: list[str] = field(default_factory=list)
    should_call_model: bool = False


@dataclass(frozen=True)
class IntentFrame:
    intent_id: str
    run_id: str | None
    session_id: str | None
    phase: IntentPhase
    action_mode: IntentActionMode
    primary_goal: str
    user_constraints: list[str]
    negative_constraints: list[str]
    future_goals: list[str]
    entities: dict[str, Any]
    target_files: list[str]
    requested_tools: list[str]
    allowed_tools: list[str]
    blocked_tools: list[str]
    requires_approval: bool
    requires_clarification: bool
    clarification_question: str | None
    confidence: float
    source: IntentSource
    reason: str
    evidence: list[str]
    priority: str
    can_drive_action: bool
    created_at: datetime
    conflict_reasons: list[str] = field(default_factory=list)
    model_used: bool = False
    model_error: str | None = None

    @classmethod
    def from_candidate(
        cls,
        candidate: IntentCandidate,
        *,
        run_id: str | None,
        session_id: str | None,
        allowed_tools: list[str],
        blocked_tools: list[str],
        requires_approval: bool,
        model_used: bool = False,
        model_error: str | None = None,
    ) -> IntentFrame:
        return cls(
            intent_id=f"intent-{uuid.uuid4().hex[:12]}",
            run_id=run_id,
            session_id=session_id,
            phase=candidate.phase,
            action_mode=candidate.action_mode,
            primary_goal=candidate.primary_goal,
            user_constraints=candidate.user_constraints,
            negative_constraints=candidate.negative_constraints,
            future_goals=candidate.future_goals,
            entities=candidate.entities,
            target_files=candidate.target_files,
            requested_tools=candidate.requested_tools,
            allowed_tools=allowed_tools,
            blocked_tools=blocked_tools,
            requires_approval=requires_approval,
            requires_clarification=candidate.requires_clarification,
            clarification_question=candidate.clarification_question,
            confidence=max(0.0, min(1.0, candidate.confidence)),
            source=candidate.source,
            reason=candidate.reason,
            evidence=candidate.evidence,
            priority=candidate.priority,
            can_drive_action=candidate.can_drive_action,
            created_at=datetime.now(UTC),
            conflict_reasons=candidate.conflict_reasons,
            model_used=model_used,
            model_error=model_error,
        )

    def to_payload(self) -> dict[str, Any]:
        return {
            "intent_id": self.intent_id,
            "run_id": self.run_id,
            "session_id": self.session_id,
            "phase": self.phase.value,
            "action_mode": self.action_mode.value,
            "primary_goal": self.primary_goal,
            "user_constraints": self.user_constraints,
            "negative_constraints": self.negative_constraints,
            "future_goals": self.future_goals,
            "entities": self.entities,
            "target_files": self.target_files,
            "requested_tools": self.requested_tools,
            "allowed_tools": self.allowed_tools,
            "blocked_tools": self.blocked_tools,
            "requires_approval": self.requires_approval,
            "requires_clarification": self.requires_clarification,
            "clarification_question": self.clarification_question,
            "confidence": self.confidence,
            "source": self.source.value,
            "reason": self.reason,
            "evidence": self.evidence,
            "priority": self.priority,
            "can_drive_action": self.can_drive_action,
            "created_at": self.created_at.isoformat(),
            "conflict_reasons": self.conflict_reasons,
            "model_used": self.model_used,
            "model_error": self.model_error,
        }

    def allows_tool(self, tool_name: str) -> bool:
        if not self.can_drive_action:
            return False
        if self.allowed_tools and tool_name not in self.allowed_tools:
            return False
        return tool_name not in self.blocked_tools
