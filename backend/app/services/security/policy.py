from __future__ import annotations

from typing import Any

from app.agent.state import PolicyDecision
from app.services.security.bash import BashSafetyClassifier
from app.services.security.risk import (
    PolicyDecisionResult,
    PolicyRule,
    RiskLevel,
    ToolAction,
    ToolMetadata,
)
from app.services.security.workspace import WorkspaceBoundaryError, WorkspaceGuard


class PolicyEngine:
    def __init__(
        self,
        *,
        workspace_guard: WorkspaceGuard,
        bash_classifier: BashSafetyClassifier | None = None,
        rules: list[PolicyRule] | None = None,
    ) -> None:
        self.workspace_guard = workspace_guard
        self.bash_classifier = bash_classifier or BashSafetyClassifier()
        self.rules = rules or []

    def evaluate(
        self,
        *,
        tool_input: dict[str, Any],
        tool_metadata: ToolMetadata,
    ) -> PolicyDecisionResult:
        action = tool_metadata.action
        rule_decision = self._evaluate_rules(action, tool_input)
        if rule_decision:
            return rule_decision

        if action in {ToolAction.FILE_READ, ToolAction.FILE_WRITE}:
            path_value = tool_input.get("path")
            try:
                validated_path = self.workspace_guard.validate_path(str(path_value or "."))
            except WorkspaceBoundaryError as exc:
                return PolicyDecisionResult(
                    PolicyDecision.DENY,
                    RiskLevel.DANGER,
                    str(exc),
                    action,
                    metadata={"workspace_path": str(path_value or ".")},
                )
        else:
            validated_path = None

        risk, metadata, risk_reason = self._risk_for(action, tool_input, tool_metadata)
        if validated_path is not None:
            metadata["validated_workspace_path"] = str(validated_path)
        if tool_metadata.permission:
            metadata["permission"] = tool_metadata.permission
        if tool_metadata.required_permission:
            metadata["required_permission"] = tool_metadata.required_permission
        if tool_metadata.risk_hints:
            metadata["risk_hints"] = list(tool_metadata.risk_hints)
        if risk == RiskLevel.DANGER:
            return PolicyDecisionResult(
                PolicyDecision.DENY,
                risk,
                risk_reason or f"Policy denied dangerous action: {action.value}.",
                action,
                metadata=metadata,
            )
        if risk in {RiskLevel.MEDIUM, RiskLevel.HIGH}:
            return PolicyDecisionResult(
                PolicyDecision.ASK,
                risk,
                risk_reason
                or f"Action {action.value} has {risk.value} risk and requires approval.",
                action,
                metadata=metadata,
            )
        return PolicyDecisionResult(
            PolicyDecision.ALLOW,
            risk,
            risk_reason or f"Allowed action: {action.value}.",
            action,
            metadata=metadata,
        )

    def _risk_for(
        self,
        action: ToolAction,
        tool_input: dict[str, Any],
        tool_metadata: ToolMetadata | None = None,
    ) -> tuple[RiskLevel, dict[str, Any], str | None]:
        risk_hints = set(tool_metadata.risk_hints if tool_metadata else ())
        if action == ToolAction.FILE_READ:
            return RiskLevel.LOW, {}, "File read is allowed inside the workspace."
        if action == ToolAction.FILE_WRITE:
            return (
                RiskLevel.MEDIUM,
                {"mutates_workspace": True},
                "File write requires approval inside the workspace.",
            )
        if action == ToolAction.SHELL_EXECUTE:
            assessment = self.bash_classifier.assess(str(tool_input.get("command") or ""))
            return assessment.risk_level, assessment.to_metadata(), assessment.reason
        if action == ToolAction.GIT_OPERATION:
            return RiskLevel.MEDIUM, {}, "Git operations require approval in the MVP runtime."
        if action == ToolAction.AGENT_DELEGATION:
            if "cancels_subagent" in risk_hints:
                return (
                    RiskLevel.MEDIUM,
                    {"task_control": True, "cancels_subagent": True},
                    "Cancelling subagent workers changes task state and requires approval.",
                )
            return (
                RiskLevel.LOW,
                {"task_control": True},
                "Agent task management tool is allowed.",
            )
        if action in {ToolAction.NETWORK_ACCESS, ToolAction.MCP_CALL}:
            return RiskLevel.MEDIUM, {}, f"{action.value} requires approval in the MVP runtime."
        return RiskLevel.MEDIUM, {}, "Unknown tool action requires approval."

    def _evaluate_rules(
        self,
        action: ToolAction,
        tool_input: dict[str, Any],
    ) -> PolicyDecisionResult | None:
        for rule in self.rules:
            if rule.action and rule.action != action:
                continue
            if rule.path_prefix is not None:
                path_value = str(tool_input.get("path") or "")
                if not path_value.startswith(rule.path_prefix):
                    continue
            if rule.command_prefix is not None:
                command = str(tool_input.get("command") or "").strip().lower()
                if not command.startswith(rule.command_prefix.lower()):
                    continue
            return PolicyDecisionResult(
                rule.decision,
                rule.risk_level,
                rule.reason,
                action,
                metadata={"policy_rule": True},
            )
        return None
