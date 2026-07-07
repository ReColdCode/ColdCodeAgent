from __future__ import annotations

import difflib
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from app.agent.messages import AgentMessage, render_messages_for_prompt
from app.agent.state import PolicyDecision
from app.core.config import settings
from app.models.tool import ToolContext
from app.models.tool import ToolResult as RegistryToolResult
from app.services.context.diagnostics import (
    build_context_window_snapshot,
    build_context_window_snapshot_from_rendered_messages,
)
from app.services.runtime_services import runtime_services
from app.services.security.risk import ToolAction, ToolMetadata
from app.tools.base import resolve_workspace_path
from app.tools.registry import ToolRegistry, default_tool_registry


def estimate_tokens(text: str) -> int:
    return max(1, len(text) // 4)


@dataclass(frozen=True)
class AgentContext:
    messages: list[AgentMessage]
    compacted: bool = False
    summary: str | None = None
    token_estimate: int = 0
    original_token_estimate: int = 0
    context_window: dict[str, Any] = field(default_factory=dict)

    @property
    def prompt_lines(self) -> list[str]:
        return render_messages_for_prompt(self.messages)


@dataclass(frozen=True)
class PolicyResult:
    decision: PolicyDecision
    reason: str
    required_permission: str | None = None
    risk_level: str = "low"
    approval_payload: dict[str, Any] | None = None
    tool_action: str | None = None


@dataclass(frozen=True)
class ToolResult:
    success: bool
    content: str
    payload: dict[str, Any]


@dataclass(frozen=True)
class ToolResultBudgetReport:
    results: list[ToolResult]
    newly_replaced: list[dict[str, Any]]
    total_raw_chars_before: int
    total_model_chars_after: int
    replaced_count: int
    replacement_reason: str | None


class Tool(Protocol):
    name: str
    description: str
    mutates_workspace: bool

    def execute(self, tool_input: dict[str, Any], context: ToolExecutionContext) -> ToolResult:
        raise NotImplementedError


@dataclass(frozen=True)
class ToolExecutionContext:
    workspace_root: Path

    def resolve_workspace_path(self, value: str | None) -> Path:
        return resolve_workspace_path(str(self.workspace_root), value)


def _service_context_to_agent_context(value) -> AgentContext:
    messages = [
        AgentMessage(role="system", content=message)
        for message in value.render_messages()
    ]
    return AgentContext(
        messages=messages,
        compacted=value.compacted,
        summary=value.summary,
        token_estimate=value.token_estimate,
        original_token_estimate=value.original_token_estimate,
        context_window=build_context_window_snapshot(
            value,
            threshold_policy=runtime_services.context_builder.threshold_policy,
        ),
    )


class ContextAdapter:
    def build(self, messages: list[AgentMessage]) -> AgentContext:
        if self._is_service_rendered_context(messages):
            return self._rebuild_service_rendered_context(messages)
        rendered_messages = render_messages_for_prompt(messages)
        asks_compaction = any("压缩" in message.content for message in messages)
        context = runtime_services.context_builder.build(
            rendered_messages,
            force_compaction=asks_compaction,
        )
        return _service_context_to_agent_context(context)

    @staticmethod
    def _is_service_rendered_context(messages: list[AgentMessage]) -> bool:
        if not messages:
            return False
        if not all(message.role == "system" for message in messages):
            return False
        first = messages[0].content.lstrip()
        return first.startswith("运行环境:")

    @staticmethod
    def _rebuild_service_rendered_context(messages: list[AgentMessage]) -> AgentContext:
        rendered = [message.content for message in messages]
        token_estimate = sum(estimate_tokens(item) for item in rendered)
        return AgentContext(
            messages=list(messages),
            compacted=False,
            summary=None,
            token_estimate=token_estimate,
            original_token_estimate=token_estimate,
            context_window=build_context_window_snapshot_from_rendered_messages(
                rendered,
                token_budget=settings.agent_context_token_budget,
                threshold_policy=runtime_services.context_builder.threshold_policy,
            ),
        )

    def build_for_run(
        self,
        db,
        *,
        session_id: str,
        run_id: str | None = None,
        prompt: str = "",
    ) -> AgentContext:
        context = runtime_services.context_builder.build_for_run(
            db,
            session_id=session_id,
            run_id=run_id,
            prompt=prompt,
        )
        return _service_context_to_agent_context(context)

    def compact(
        self,
        messages: list[AgentMessage],
        *,
        original_token_estimate: int | None = None,
    ) -> AgentContext:
        context = runtime_services.context_builder.build(
            render_messages_for_prompt(messages),
            force_compaction=True,
        )
        agent_context = _service_context_to_agent_context(context)
        if original_token_estimate is None:
            return agent_context
        return AgentContext(
            messages=agent_context.messages,
            compacted=agent_context.compacted,
            summary=agent_context.summary,
            token_estimate=agent_context.token_estimate,
            original_token_estimate=original_token_estimate,
            context_window={
                **agent_context.context_window,
                "used_before_compaction": original_token_estimate,
            },
        )

    @staticmethod
    def _count_messages(messages: list[AgentMessage]) -> int:
        return sum(estimate_tokens(message.content) for message in messages)


class ToolAdapter:
    def __init__(self, registry: ToolRegistry | None = None) -> None:
        self.registry = registry or default_tool_registry

    def list_tools(self) -> list[dict[str, Any]]:
        return self.registry.list_tools()

    def get(self, tool_name: str):
        return self.registry.get(tool_name)

    def has_tool(self, tool_name: str) -> bool:
        return self.registry.has_tool(tool_name)

    def execute(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
        context: ToolContext,
    ) -> ToolResult:
        result = self.registry.execute(tool_name, tool_input, context)
        payload = {**result.payload}
        if result.error:
            payload["error"] = result.error
        return ToolResult(result.success, result.content, payload)

    def apply_message_budget_report(
        self,
        results: list[tuple[str, ToolResult, ToolContext]],
        *,
        max_chars: int = 200_000,
    ) -> ToolResultBudgetReport:
        registry_results = [
            (
                tool_name,
                RegistryToolResult(
                    success=result.success,
                    content=result.content,
                    payload=result.payload,
                    display_content=_string_payload(result.payload, "display_content"),
                    raw_content=_string_payload(result.payload, "raw_content"),
                    error=_string_payload(result.payload, "error") or None,
                ),
                context,
            )
            for tool_name, result, context in results
        ]
        report = self.registry.apply_message_budget_report(
            registry_results,
            max_chars=max_chars,
        )
        return ToolResultBudgetReport(
            results=[
                ToolResult(
                    success=result.success,
                    content=result.content,
                    payload={
                        **result.payload,
                        **({"error": result.error} if result.error else {}),
                    },
                )
                for result in report.results
            ],
            newly_replaced=report.newly_replaced,
            total_raw_chars_before=report.total_raw_chars_before,
            total_model_chars_after=report.total_model_chars_after,
            replaced_count=report.replaced_count,
            replacement_reason=report.replacement_reason,
        )

    @property
    def workspace_root(self) -> Path:
        return self.registry.workspace_root


class SecurityAdapter:
    def evaluate(self, tool_name: str, tool_input: dict[str, Any]) -> PolicyResult:
        tool = tool_adapter.get(tool_name)
        if not tool:
            return PolicyResult(PolicyDecision.DENY, f"未注册工具：{tool_name}", risk_level="high")

        definition = tool.definition
        metadata = self._metadata_for_definition(definition)
        decision = runtime_services.policy_engine.evaluate(
            tool_input=tool_input,
            tool_metadata=metadata,
        )
        approval_payload = {
            "required_permission": definition.required_permission,
            "permission": definition.permission,
            "is_destructive": definition.is_destructive,
            "risk_hints": definition.risk_hints,
            "tool_action": decision.tool_action.value,
            "risk_level": decision.risk_level.value,
        }
        diff_review = self._build_diff_review(tool_name, tool_input)
        if diff_review:
            approval_payload["diff_review"] = diff_review

        if (
            definition.required_permission == "danger-full-access"
            and decision.decision == PolicyDecision.ALLOW
        ):
            return PolicyResult(
                PolicyDecision.ASK,
                (
                    f"工具 {tool_name} 需要 {definition.required_permission} 权限，"
                    "执行前需要用户审批。"
                ),
                required_permission=definition.required_permission,
                risk_level="high",
                approval_payload={
                    "required_permission": definition.required_permission,
                    "permission": definition.permission,
                    "is_destructive": definition.is_destructive,
                    "risk_hints": definition.risk_hints,
                    "tool_action": metadata.action.value,
                    "risk_level": "high",
                },
                tool_action=metadata.action.value,
            )
        return PolicyResult(
            decision.decision,
            decision.reason,
            required_permission=definition.required_permission,
            risk_level=decision.risk_level.value,
            approval_payload=approval_payload,
            tool_action=decision.tool_action.value,
        )

    @staticmethod
    def _metadata_for_definition(definition) -> ToolMetadata:
        action = ToolAction.UNKNOWN
        if definition.permission == "task":
            action = ToolAction.AGENT_DELEGATION
        elif definition.is_read_only:
            action = ToolAction.FILE_READ
        elif definition.required_permission == "workspace-write":
            action = ToolAction.FILE_WRITE
        elif definition.required_permission == "danger-full-access":
            action = ToolAction.SHELL_EXECUTE
        elif definition.required_permission == "network":
            action = ToolAction.NETWORK_ACCESS
        if definition.name.startswith("mcp") or "mcp" in definition.name:
            action = ToolAction.MCP_CALL
        return ToolMetadata(
            action=action,
            mutates_workspace=definition.mutates_workspace,
            description=definition.description,
            permission=definition.permission,
            required_permission=definition.required_permission,
            risk_hints=tuple(definition.risk_hints),
        )

    def _build_diff_review(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
    ) -> dict[str, Any] | None:
        if tool_name not in {"write_file", "edit_file", "propose_file_edit"}:
            return None
        try:
            path = resolve_workspace_path(
                str(tool_adapter.workspace_root),
                str(tool_input.get("path") or ""),
            )
        except Exception as exc:
            return {
                "available": False,
                "error": "invalid_path",
                "reason": str(exc),
            }
        if path.exists() and path.is_dir():
            return {
                "available": False,
                "error": "path_is_directory",
                "path": str(path),
            }
        try:
            original = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
            updated = self._preview_updated_content(tool_name, tool_input, original)
        except Exception as exc:
            return {
                "available": False,
                "error": "preview_failed",
                "path": str(path),
                "reason": str(exc),
            }
        rel_path = self._relative_workspace_path(path)
        operation = (
            "create"
            if not path.exists()
            else ("edit" if tool_name != "write_file" else "update")
        )
        diff = "\n".join(
            difflib.unified_diff(
                original.splitlines(),
                updated.splitlines(),
                fromfile=f"a/{rel_path}",
                tofile=f"b/{rel_path}",
                lineterm="",
            )
        )
        return {
            "available": True,
            "path": str(path),
            "relative_path": rel_path,
            "operation": operation,
            "diff": diff,
            "old_size": len(original.encode("utf-8")),
            "new_size": len(updated.encode("utf-8")),
            "created": not path.exists(),
            "has_changes": original != updated,
        }

    @staticmethod
    def _preview_updated_content(tool_name: str, tool_input: dict[str, Any], original: str) -> str:
        if tool_name == "write_file":
            return str(tool_input.get("content") or tool_input.get("intent") or "")
        old_text = str(tool_input.get("old_string") or "")
        new_text = str(tool_input.get("new_string") or "")
        replace_all = bool(tool_input.get("replace_all") or False)
        if not old_text:
            raise ValueError("old_string is required for targeted edit.")
        if old_text == new_text:
            raise ValueError("old_string and new_string must differ.")
        count = original.count(old_text)
        if count == 0:
            raise ValueError("old_string was not found in the file.")
        if count > 1 and not replace_all:
            raise ValueError("old_string occurs multiple times; set replace_all=true or narrow it.")
        return (
            original.replace(old_text, new_text)
            if replace_all
            else original.replace(old_text, new_text, 1)
        )

    @staticmethod
    def _relative_workspace_path(path: Path) -> str:
        try:
            return str(path.relative_to(tool_adapter.workspace_root))
        except ValueError:
            return path.name


context_adapter = ContextAdapter()
tool_adapter = ToolAdapter()
security_adapter = SecurityAdapter()


def _string_payload(payload: dict[str, Any], key: str) -> str | None:
    value = payload.get(key)
    return value if isinstance(value, str) else None
