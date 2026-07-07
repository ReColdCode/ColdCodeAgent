from __future__ import annotations

from dataclasses import replace

from app.agent.intent.schema import (
    IntentActionMode,
    IntentCandidate,
    IntentPhase,
    IntentSource,
)

PROTECTIVE_PHASES = {
    IntentPhase.FUTURE_GOAL,
    IntentPhase.NEGATIVE_INSTRUCTION,
    IntentPhase.META_DISCUSSION,
    IntentPhase.MEMORY_INSTRUCTION,
}


class IntentResolver:
    def resolve(
        self,
        rule_candidate: IntentCandidate,
        model_candidate: IntentCandidate | None,
        *,
        model_error: str | None = None,
    ) -> tuple[IntentCandidate, bool, str | None]:
        if model_candidate is None:
            return rule_candidate, False, model_error
        if rule_candidate.phase == model_candidate.phase:
            return (
                replace(
                    model_candidate,
                    source=IntentSource.RULE_MODEL_CONSENSUS,
                    confidence=max(rule_candidate.confidence, model_candidate.confidence),
                    evidence=[*rule_candidate.evidence, *model_candidate.evidence],
                    negative_constraints=[
                        *rule_candidate.negative_constraints,
                        *model_candidate.negative_constraints,
                    ],
                ),
                True,
                None,
            )
        if (
            rule_candidate.phase == IntentPhase.WRITE_OPERATION
            and rule_candidate.confidence >= 0.85
            and model_candidate.phase == IntentPhase.META_DISCUSSION
        ):
            return (
                replace(
                    rule_candidate,
                    source=IntentSource.RULE_MODEL_CONFLICT,
                    conflict_reasons=[
                        f"rule={rule_candidate.phase.value}",
                        f"model={model_candidate.phase.value}",
                        "concrete_write_precedence_over_approval_meta",
                    ],
                ),
                True,
                None,
            )
        if (
            rule_candidate.phase == IntentPhase.SHELL_OPERATION
            and rule_candidate.confidence >= 0.85
            and model_candidate.phase == IntentPhase.NEGATIVE_INSTRUCTION
            and any(
                marker in rule_candidate.negative_constraints
                for marker in ("不要写", "不要创建", "do not write")
            )
        ):
            return (
                replace(
                    rule_candidate,
                    source=IntentSource.RULE_MODEL_CONFLICT,
                    conflict_reasons=[
                        f"rule={rule_candidate.phase.value}",
                        f"model={model_candidate.phase.value}",
                        "write_scoped_negative_does_not_block_shell",
                    ],
                ),
                True,
                None,
            )
        if rule_candidate.phase in PROTECTIVE_PHASES:
            return (
                replace(
                    rule_candidate,
                    source=IntentSource.RULE_MODEL_CONFLICT,
                    conflict_reasons=[
                        f"rule={rule_candidate.phase.value}",
                        f"model={model_candidate.phase.value}",
                        "protective_rule_precedence",
                    ],
                ),
                True,
                None,
            )
        if model_candidate.phase in PROTECTIVE_PHASES and model_candidate.confidence >= 0.7:
            return (
                replace(
                    model_candidate,
                    source=IntentSource.RULE_MODEL_CONFLICT,
                    conflict_reasons=[
                        f"rule={rule_candidate.phase.value}",
                        f"model={model_candidate.phase.value}",
                        "protective_model_precedence",
                    ],
                ),
                True,
                None,
            )
        if rule_candidate.confidence >= 0.85:
            return rule_candidate, True, None
        if model_candidate.confidence >= 0.7:
            return model_candidate, True, None
        return (
            IntentCandidate(
                phase=IntentPhase.CLARIFICATION_NEEDED,
                action_mode=IntentActionMode.ASK_USER,
                primary_goal="澄清当前任务意图。",
                confidence=max(rule_candidate.confidence, model_candidate.confidence),
                source=IntentSource.RULE_MODEL_CONFLICT,
                reason="low_confidence_conflict",
                evidence=[*rule_candidate.evidence, *model_candidate.evidence],
                requires_clarification=True,
                clarification_question="请确认你希望我现在执行工具，还是只讨论/记录这个目标？",
                can_drive_action=False,
                conflict_reasons=[
                    f"rule={rule_candidate.phase.value}",
                    f"model={model_candidate.phase.value}",
                ],
            ),
            True,
            None,
        )
