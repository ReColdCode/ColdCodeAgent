from __future__ import annotations

import re
import time
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from app.core.workspace import resolve_workspace_root
from app.models.tool import ToolContext, ToolDefinition, ToolResult
from app.tools.agent_tools import default_agent_tools
from app.tools.base import Tool, ToolValidationError
from app.tools.extra_tools import default_extra_tools
from app.tools.file_tools import EditFileTool, ListProjectFilesTool, ReadFileTool, WriteFileTool
from app.tools.mcp_tools import default_mcp_tools
from app.tools.result_storage import (
    ContentReplacementState,
    MessageToolResultBudgetReport,
    ToolResultBudgetReport,
    apply_tool_result_message_budget_to_messages,
    clone_content_replacement_state,
    create_content_replacement_state,
    enforce_tool_result_message_budget,
    load_replacement_records,
    process_tool_result,
    process_tool_result_message_budget,
    reconstruct_content_replacement_state,
    reconstruct_content_replacement_state_from_messages,
)
from app.tools.search_tools import GlobFilesTool, GrepProjectTool
from app.tools.shell_tools import RunShellCommandTool
from app.tools.task_tools import UpdateTodoTool, WritePlanTool
from app.tools.tool_search import (
    ToolSearchBudgetTool,
    ToolSearchDeltaTool,
    ToolSearchDiscoveredTool,
    ToolSearchTool,
    resolve_discovered_tool_definitions,
    strip_unavailable_tool_references_from_messages,
)
from app.tools.web_tools import WebFetchTool, WebSearchTool


class ToolRegistry:
    def __init__(self, tools: list[Tool] | None = None) -> None:
        self._tools: dict[str, Tool] = {}
        self._aliases: dict[str, str] = {}
        for tool in tools or default_tools():
            self.register(tool)

    def register(self, tool: Tool) -> None:
        if tool.name in self._tools:
            raise ValueError(f"duplicate tool name: {tool.name}")
        self._tools[tool.name] = tool
        for alias in tool.definition.aliases:
            if alias in self._tools or alias in self._aliases:
                raise ValueError(f"duplicate tool alias: {alias}")
            self._aliases[alias] = tool.name

    def list_tools(self) -> list[dict[str, Any]]:
        return [definition.model_dump() for definition in self.definitions()]

    def definitions(self) -> list[ToolDefinition]:
        return [tool.definition for tool in self._tools.values()]

    def search(
        self,
        query: str,
        max_results: int = 5,
        *,
        source: str | None = None,
        permission: str | None = None,
        is_mcp: bool | None = None,
        should_defer: bool | None = None,
    ) -> list[ToolDefinition]:
        normalized = _normalize_search_text(query)
        definitions = self._filter_definitions(
            source=source,
            permission=permission,
            is_mcp=is_mcp,
            should_defer=should_defer,
        )
        if not normalized:
            return definitions[:max_results]
        if normalized.startswith("select:"):
            selected: list[ToolDefinition] = []
            allowed = {definition.name for definition in definitions}
            for item in normalized.removeprefix("select:").split(","):
                tool = self.get(item.strip())
                if tool and tool.name in allowed:
                    selected.append(tool.definition)
            return selected[:max_results]
        exact_match = next(
            (
                definition
                for definition in definitions
                if definition.name.lower() == normalized
                or normalized in {alias.lower() for alias in definition.aliases}
            ),
            None,
        )
        if exact_match:
            return [exact_match]
        if normalized.startswith("mcp__"):
            prefix_matches = [
                definition
                for definition in definitions
                if definition.name.lower().startswith(normalized)
            ]
            if prefix_matches:
                return prefix_matches[:max_results]
        required_terms: list[str] = []
        optional_terms: list[str] = []
        for term in normalized.split():
            if term.startswith("+") and len(term) > 1:
                required_terms.append(_stem_search_term(term[1:]))
            else:
                optional_terms.append(_stem_search_term(term))
        terms = [*required_terms, *optional_terms] if required_terms else optional_terms
        scored: list[tuple[int, ToolDefinition]] = []
        for definition in definitions:
            document = _tool_search_document(definition)
            if required_terms and any(
                not _search_document_matches(term, document) for term in required_terms
            ):
                continue
            score = sum(
                _score_search_term(term, definition, document)
                for term in terms
            )
            if score:
                if all(_search_document_matches(term, document) for term in terms):
                    score += 2
                scored.append((score, definition))
        scored.sort(key=lambda item: (-item[0], item[1].name))
        return [definition for _score, definition in scored[:max_results]]

    def resolve_discovered_tools(self, messages: list[Any]) -> dict[str, Any]:
        return resolve_discovered_tool_definitions(messages, self.definitions())

    def strip_unavailable_tool_references(
        self,
        messages: list[dict[str, Any]],
        *,
        available_tool_names: set[str] | None = None,
        remove_all: bool = False,
    ) -> dict[str, Any]:
        available = available_tool_names or {definition.name for definition in self.definitions()}
        return strip_unavailable_tool_references_from_messages(
            messages,
            available,
            remove_all=remove_all,
        )

    def has_tool(self, tool_name: str) -> bool:
        return self._canonical_name(tool_name) in self._tools

    def get(self, tool_name: str) -> Tool | None:
        return self._tools.get(self._canonical_name(tool_name))

    def execute(
        self,
        tool_name: str,
        tool_input: dict[str, Any],
        context: ToolContext | None = None,
    ) -> ToolResult:
        tool = self.get(tool_name)
        if not tool:
            now = _now_iso()
            return ToolResult(
                success=False,
                content=f"Unknown tool: {tool_name}",
                payload={
                    "tool_name": tool_name,
                    "requested_tool_name": tool_name,
                    "summary": f"Unknown tool: {tool_name}",
                    "started_at": now,
                    "finished_at": now,
                    "duration_ms": 0.0,
                },
                error="unknown_tool",
            )
        started_at = _now_iso()
        started = time.perf_counter()
        try:
            resolved_context = context or self.default_context()
            result = tool.execute(tool_input, resolved_context)
            result = process_tool_result(tool.definition, result, resolved_context)
            payload = _result_payload(
                tool_name=tool_name,
                canonical_tool_name=tool.name,
                result=result,
                started_at=started_at,
                duration_ms=_elapsed_ms(started),
                context=resolved_context,
            )
            return ToolResult(
                success=result.success,
                content=result.content,
                display_content=result.display_content,
                raw_content=result.raw_content,
                payload=payload,
                error=result.error,
            )
        except ToolValidationError as exc:
            duration_ms = _elapsed_ms(started)
            return ToolResult(
                success=False,
                content=f"Tool parameter error: {exc}",
                payload=_error_payload(
                    tool_name=tool_name,
                    canonical_tool_name=tool.name,
                    summary=f"Tool parameter error: {exc}",
                    started_at=started_at,
                    duration_ms=duration_ms,
                ),
                error="validation_error",
            )
        except OSError as exc:
            duration_ms = _elapsed_ms(started)
            return ToolResult(
                success=False,
                content=f"Tool execution failed: {exc}",
                payload=_error_payload(
                    tool_name=tool_name,
                    canonical_tool_name=tool.name,
                    summary=f"Tool execution failed: {exc}",
                    started_at=started_at,
                    duration_ms=duration_ms,
                ),
                error="execution_error",
            )
        except RuntimeError as exc:
            duration_ms = _elapsed_ms(started)
            return ToolResult(
                success=False,
                content=f"Tool runtime error: {exc}",
                payload=_error_payload(
                    tool_name=tool_name,
                    canonical_tool_name=tool.name,
                    summary=f"Tool runtime error: {exc}",
                    started_at=started_at,
                    duration_ms=duration_ms,
                ),
                error="runtime_error",
            )

    def execute_many(
        self,
        calls: list[tuple[str, dict[str, Any], ToolContext | None]],
        *,
        max_message_chars: int = 200_000,
        replacement_state: ContentReplacementState | None = None,
    ) -> list[ToolResult]:
        executed: list[tuple[str, ToolResult, ToolContext]] = []
        for tool_name, tool_input, context in calls:
            resolved_context = context or self.default_context()
            result = self.execute(tool_name, tool_input, resolved_context)
            executed.append((tool_name, result, resolved_context))
        return self.apply_message_budget(
            executed,
            max_chars=max_message_chars,
            replacement_state=replacement_state,
        )

    def execute_many_with_budget_report(
        self,
        calls: list[tuple[str, dict[str, Any], ToolContext | None]],
        *,
        max_message_chars: int = 200_000,
        replacement_state: ContentReplacementState | None = None,
    ) -> ToolResultBudgetReport:
        executed: list[tuple[str, ToolResult, ToolContext]] = []
        for tool_name, tool_input, context in calls:
            resolved_context = context or self.default_context()
            result = self.execute(tool_name, tool_input, resolved_context)
            executed.append((tool_name, result, resolved_context))
        return self.apply_message_budget_report(
            executed,
            max_chars=max_message_chars,
            replacement_state=replacement_state,
        )

    def apply_message_budget(
        self,
        results: list[tuple[str, ToolResult, ToolContext]],
        *,
        max_chars: int = 200_000,
        replacement_state: ContentReplacementState | None = None,
    ) -> list[ToolResult]:
        items: list[tuple[ToolDefinition, ToolResult, ToolContext]] = []
        for tool_name, result, context in results:
            tool = self.get(tool_name)
            if not tool:
                items.append(
                    (
                        ToolDefinition(name=tool_name, description="Unknown tool result"),
                        result,
                        context,
                    )
                )
                continue
            items.append((tool.definition, result, context))
        return process_tool_result_message_budget(
            items,
            max_chars=max_chars,
            state=replacement_state,
        )

    def apply_message_budget_report(
        self,
        results: list[tuple[str, ToolResult, ToolContext]],
        *,
        max_chars: int = 200_000,
        replacement_state: ContentReplacementState | None = None,
    ) -> ToolResultBudgetReport:
        items: list[tuple[ToolDefinition, ToolResult, ToolContext]] = []
        for tool_name, result, context in results:
            tool = self.get(tool_name)
            if not tool:
                items.append(
                    (
                        ToolDefinition(name=tool_name, description="Unknown tool result"),
                        result,
                        context,
                    )
                )
                continue
            items.append((tool.definition, result, context))
        return enforce_tool_result_message_budget(
            items,
            max_chars=max_chars,
            state=replacement_state,
        )

    def load_replacement_records(self, context: ToolContext) -> list[dict[str, Any]]:
        return load_replacement_records(context)

    def create_replacement_state(self) -> ContentReplacementState:
        return create_content_replacement_state()

    def clone_replacement_state(
        self,
        state: ContentReplacementState,
    ) -> ContentReplacementState:
        return clone_content_replacement_state(state)

    def reconstruct_replacement_state(
        self,
        context: ToolContext,
        candidate_tool_use_ids: list[str] | set[str],
    ) -> ContentReplacementState:
        return reconstruct_content_replacement_state(context, candidate_tool_use_ids)

    def reconstruct_message_replacement_state(
        self,
        messages: list[dict[str, Any]],
        context: ToolContext,
        *,
        records: list[dict[str, Any]] | None = None,
        inherited_replacements: dict[str, str] | None = None,
    ) -> ContentReplacementState:
        return reconstruct_content_replacement_state_from_messages(
            messages,
            context=context,
            records=records,
            inherited_replacements=inherited_replacements,
        )

    def apply_message_tool_result_budget(
        self,
        messages: list[dict[str, Any]],
        context: ToolContext,
        *,
        max_chars: int = 200_000,
        replacement_state: ContentReplacementState | None = None,
        skip_tool_names: set[str] | None = None,
    ) -> MessageToolResultBudgetReport:
        return apply_tool_result_message_budget_to_messages(
            messages,
            context=context,
            max_chars=max_chars,
            state=replacement_state,
            skip_tool_names=skip_tool_names,
        )

    def default_context(self) -> ToolContext:
        return ToolContext(workspace_root=str(self.workspace_root))

    @property
    def workspace_root(self) -> Path:
        return resolve_workspace_root()

    def _canonical_name(self, tool_name: str) -> str:
        if tool_name in self._tools or tool_name in self._aliases:
            return self._aliases.get(tool_name, tool_name)
        normalized = tool_name.lower()
        for name in self._tools:
            if name.lower() == normalized:
                return name
        for alias, name in self._aliases.items():
            if alias.lower() == normalized:
                return name
        return tool_name

    def _filter_definitions(
        self,
        *,
        source: str | None,
        permission: str | None,
        is_mcp: bool | None,
        should_defer: bool | None,
    ) -> list[ToolDefinition]:
        definitions = self.definitions()
        if source:
            definitions = [definition for definition in definitions if definition.source == source]
        if permission:
            definitions = [
                definition for definition in definitions if definition.permission == permission
            ]
        if is_mcp is not None:
            definitions = [definition for definition in definitions if definition.is_mcp is is_mcp]
        if should_defer is not None:
            definitions = [
                definition for definition in definitions if definition.should_defer is should_defer
            ]
        return definitions


def _score_search_term(
    term: str,
    definition: ToolDefinition,
    document: dict[str, Any],
) -> int:
    name_text = document["name_text"]
    alias_text = document["alias_text"]
    search_hint_text = document["search_hint_text"]
    all_tokens = document["all_tokens"]
    name_tokens = document["name_tokens"]
    alias_tokens = document["alias_tokens"]
    if term == document["name_compact"] or term in document["alias_compacts"]:
        return 12
    if term in name_tokens:
        return 10 if definition.is_mcp else 9
    if term in alias_tokens:
        return 8
    if any(token.startswith(term) for token in name_tokens):
        return 7
    if term in name_text:
        return 6 if definition.is_mcp else 5
    if term in alias_text:
        return 4
    if term in search_hint_text:
        return 4
    if term in all_tokens:
        return 3
    if any(token.startswith(term) for token in all_tokens):
        return 2
    if term in document["haystack"]:
        return 2
    return 0


def _result_payload(
    *,
    tool_name: str,
    canonical_tool_name: str,
    result: ToolResult,
    started_at: str,
    duration_ms: float,
    context: ToolContext,
) -> dict[str, Any]:
    finished_at = _now_iso()
    payload = {
        "requested_tool_name": tool_name,
        "canonical_tool_name": canonical_tool_name,
        **result.payload,
    }
    payload.setdefault("tool_name", canonical_tool_name)
    payload.setdefault("summary", _result_summary(result, canonical_tool_name))
    payload.setdefault("started_at", started_at)
    payload.setdefault("finished_at", finished_at)
    payload.setdefault("duration_ms", duration_ms)
    raw_content = result.raw_content if result.raw_content is not None else result.content
    preview = _content_preview(result.display_content or result.content)
    tool_call_id = result.payload.get("tool_call_id") or context.tool_use_id
    if tool_call_id:
        payload.setdefault("tool_call_id", tool_call_id)
    payload.setdefault("original_chars", len(raw_content))
    payload.setdefault("context_token_estimate", _estimate_tokens(result.content))
    payload.setdefault("content_preview", preview)
    payload.setdefault("preview", preview)
    if result.payload.get("persisted_output_path"):
        payload.setdefault("full_content_path", result.payload["persisted_output_path"])
        payload.setdefault("retain_policy", "reference_only")
    elif len(raw_content) > len(result.content) or result.payload.get("truncated"):
        payload.setdefault("retain_policy", "reference_only")
    else:
        payload.setdefault("retain_policy", "full")
    return payload


def _error_payload(
    *,
    tool_name: str,
    canonical_tool_name: str,
    summary: str,
    started_at: str,
    duration_ms: float,
) -> dict[str, Any]:
    return {
        "tool_name": canonical_tool_name,
        "requested_tool_name": tool_name,
        "canonical_tool_name": canonical_tool_name,
        "summary": summary,
        "started_at": started_at,
        "finished_at": _now_iso(),
        "duration_ms": duration_ms,
    }


def _result_summary(result: ToolResult, tool_name: str) -> str:
    content = result.display_content or result.content
    first_line = next((line.strip() for line in content.splitlines() if line.strip()), "")
    if first_line:
        return first_line[:240]
    status = "completed" if result.success else "failed"
    return f"{tool_name} {status}"


def _content_preview(value: str, limit: int = 2000) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + "\n..."


def _estimate_tokens(value: str) -> int:
    return max(1, (len(value) + 3) // 4) if value else 0


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _elapsed_ms(started: float) -> float:
    return round((time.perf_counter() - started) * 1000, 3)


def _tool_search_document(definition: ToolDefinition) -> dict[str, Any]:
    name_tokens = _search_tokens(definition.name)
    alias_tokens = {
        token
        for alias in definition.aliases
        for token in _search_tokens(alias)
    }
    search_hint_tokens = _search_tokens(definition.search_hint or "")
    description_tokens = _search_tokens(definition.description)
    metadata_tokens = _search_tokens(f"{definition.source} {definition.permission}")
    all_tokens = (
        name_tokens
        | alias_tokens
        | search_hint_tokens
        | description_tokens
        | metadata_tokens
    )
    return {
        "name_text": " ".join(sorted(name_tokens)),
        "alias_text": " ".join(sorted(alias_tokens)),
        "search_hint_text": " ".join(sorted(search_hint_tokens)),
        "haystack": " ".join(sorted(all_tokens)),
        "name_tokens": name_tokens,
        "alias_tokens": alias_tokens,
        "all_tokens": all_tokens,
        "name_compact": _compact_search_text(definition.name),
        "alias_compacts": {_compact_search_text(alias) for alias in definition.aliases},
    }


def _search_document_matches(term: str, document: dict[str, Any]) -> bool:
    return (
        term in document["all_tokens"]
        or term in document["haystack"]
        or any(token.startswith(term) for token in document["all_tokens"])
    )


def _normalize_search_text(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip().lower().replace("_", " ").replace("-", " "))


def _compact_search_text(value: str) -> str:
    return "".join(_search_tokens(value))


def _search_tokens(value: str) -> set[str]:
    return {
        _stem_search_term(token)
        for token in re.split(r"[^A-Za-z0-9]+", value.lower())
        if token
    }


def _stem_search_term(term: str) -> str:
    if len(term) > 4 and term.endswith("ies"):
        return f"{term[:-3]}y"
    if len(term) > 3 and term.endswith("s"):
        return term[:-1]
    return term


def default_tools() -> list[Tool]:
    return [
        ListProjectFilesTool(),
        ReadFileTool(),
        WriteFileTool(),
        EditFileTool(),
        GrepProjectTool(),
        GlobFilesTool(),
        RunShellCommandTool(),
        *default_agent_tools(),
        WritePlanTool(),
        UpdateTodoTool(),
        ToolSearchTool(),
        ToolSearchBudgetTool(),
        ToolSearchDiscoveredTool(),
        ToolSearchDeltaTool(),
        *default_extra_tools(),
        WebFetchTool(),
        WebSearchTool(),
        *default_mcp_tools(),
    ]


default_tool_registry = ToolRegistry()
