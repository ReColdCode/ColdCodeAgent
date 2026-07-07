from __future__ import annotations

import json
import os
from typing import Any

from app.models.tool import ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, json_schema

DEFAULT_AUTO_TOOL_SEARCH_PERCENTAGE = 10
DEFAULT_CONTEXT_WINDOW_TOKENS = 200_000
CHARS_PER_TOKEN = 2.5


class ToolSearchTool(Tool):
    definition = ToolDefinition(
        name="tool_search",
        description="Search registered tools by name, alias, source, permission, or description.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 50},
                    "source": {"type": "string", "enum": ["builtin", "mcp", "runtime", "web"]},
                    "permission": {
                        "type": "string",
                        "enum": ["read", "workspace_write", "shell", "task", "network", "danger"],
                    },
                    "is_mcp": {"type": "boolean"},
                    "should_defer": {"type": "boolean"},
                    "include_loaded": {"type": "boolean"},
                },
                required=["query"],
            )
        ),
        source="builtin",
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        should_defer=False,
        max_result_size_chars=20_000,
        search_hint="find search discover select registered tools",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        from app.tools.mcp_tools import mcp_discovery_diagnostics
        from app.tools.registry import ToolRegistry

        registry = ToolRegistry()
        query = str(tool_input["query"])
        max_results = int(tool_input.get("max_results") or 5)
        include_loaded = bool(tool_input.get("include_loaded", False))
        should_defer_filter = (
            tool_input.get("should_defer") if "should_defer" in tool_input else None
        )
        is_mcp_filter = tool_input.get("is_mcp") if "is_mcp" in tool_input else None
        if not include_loaded and should_defer_filter is None and is_mcp_filter is None:
            should_defer_filter = True
        matches = registry.search(
            query,
            max_results=max_results,
            source=tool_input.get("source"),
            permission=tool_input.get("permission"),
            is_mcp=is_mcp_filter,
            should_defer=should_defer_filter,
        )
        all_definitions = registry.definitions()
        deferred_definitions = [
            definition
            for definition in all_definitions
            if definition.should_defer or definition.is_mcp
        ]
        aggregate_budget = deferred_tool_schema_budget(deferred_definitions)
        diagnostics = mcp_discovery_diagnostics()
        degraded = _mcp_degraded(diagnostics)
        tool_references = [_tool_reference(definition) for definition in matches]
        display = "\n".join(
            (
                f"- {definition.name} [{definition.source}/{definition.permission}"
                f"{', deferred' if definition.should_defer else ''}]: {definition.description}"
            )
            for definition in matches
        )
        if not display and degraded["failed_servers"]:
            failed = ", ".join(_mcp_failure_label(item) for item in degraded["failed_servers"])
            display = f"(no matching tools; MCP degraded: {failed})"
        model_content = _tool_definitions_content(matches, degraded)
        raw_content = json.dumps(
            {
                "query": query,
                "matches": [_tool_summary(definition) for definition in matches],
                "tool_references": tool_references,
                "mcp_degraded": degraded,
            },
            ensure_ascii=False,
            sort_keys=True,
        )
        return ToolResult(
            success=True,
            content=model_content,
            display_content=display if display else "(no matching tools)",
            raw_content=raw_content,
            payload={
                "query": query,
                "normalized_query": _normalize_query(query),
                "filters": {
                    "source": tool_input.get("source"),
                    "permission": tool_input.get("permission"),
                    "is_mcp": is_mcp_filter,
                    "should_defer": should_defer_filter,
                    "include_loaded": include_loaded,
                },
                "matches": [_tool_summary(definition) for definition in matches],
                "match_names": [definition.name for definition in matches],
                "tool_references": tool_references,
                "total_deferred_tools": len(deferred_definitions),
                "total_tools": len(registry.list_tools()),
                "deferred_tool_names": [definition.name for definition in deferred_definitions],
                "mcp_diagnostics": diagnostics,
                "mcp_degraded": degraded,
                "tool_schema_budget": _tool_schema_budget(matches),
                "deferred_tool_schema_budget": aggregate_budget,
                "tool_name": self.name,
                "model_content_format": "functions",
            },
        )


class ToolSearchBudgetTool(Tool):
    definition = ToolDefinition(
        name="tool_search_budget",
        description=(
            "Estimate deferred tool schema size and whether Claude Code-style "
            "tool search deferral should be enabled."
        ),
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "mode": {"type": "string", "enum": ["tst", "tst-auto", "standard"]},
                    "context_window_tokens": {"type": "integer", "minimum": 1},
                    "auto_percentage": {"type": "integer", "minimum": 0, "maximum": 100},
                }
            )
        ),
        source="builtin",
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        should_defer=False,
        max_result_size_chars=20_000,
        search_hint="tool search budget deferred schema auto threshold context window",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        from app.tools.registry import ToolRegistry

        registry = ToolRegistry()
        deferred_definitions = [
            definition
            for definition in registry.definitions()
            if definition.should_defer or definition.is_mcp
        ]
        mode = str(tool_input.get("mode") or _tool_search_mode_from_env())
        context_window_tokens = int(
            tool_input.get("context_window_tokens") or DEFAULT_CONTEXT_WINDOW_TOKENS
        )
        auto_percentage = int(tool_input.get("auto_percentage") or _auto_percentage_from_env())
        budget = deferred_tool_schema_budget(
            deferred_definitions,
            mode=mode,
            context_window_tokens=context_window_tokens,
            auto_percentage=auto_percentage,
        )
        content = json.dumps(budget, ensure_ascii=False, indent=2, sort_keys=True)
        return ToolResult(
            success=True,
            content=content,
            raw_content=content,
            payload={
                "budget": budget,
                "tool_name": self.name,
            },
        )


class ToolSearchDiscoveredTool(Tool):
    definition = ToolDefinition(
        name="tool_search_discovered",
        description=(
            "Extract discovered tool names from prior tool_search tool_reference results "
            "or compacted transcript metadata."
        ),
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "messages": {"type": "array", "items": {"type": "object"}},
                    "include_definitions": {"type": "boolean"},
                    "include_full_definitions": {"type": "boolean"},
                    "include_tool_references": {"type": "boolean"},
                },
                required=["messages"],
                additional_properties=True,
            )
        ),
        source="builtin",
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        should_defer=False,
        max_result_size_chars=50_000,
        search_hint="tool search discovered tool_reference transcript compact metadata",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        from app.tools.registry import ToolRegistry

        messages = tool_input.get("messages")
        if not isinstance(messages, list):
            messages = []
        include_definitions = bool(tool_input.get("include_definitions", False))
        include_full_definitions = bool(tool_input.get("include_full_definitions", False))
        include_tool_references = bool(tool_input.get("include_tool_references", False))
        extracted = extract_discovered_tool_names(messages)
        registry = ToolRegistry()
        known_names = [name for name in extracted["tool_names"] if registry.has_tool(name)]
        unknown_names = [name for name in extracted["tool_names"] if not registry.has_tool(name)]
        definitions = []
        if include_definitions:
            for name in known_names:
                tool = registry.get(name)
                if tool:
                    definitions.append(_tool_summary(tool.definition))
        full_definitions = []
        if include_full_definitions:
            for name in known_names:
                tool = registry.get(name)
                if tool:
                    full_definitions.append(tool.definition.model_dump())
        tool_references = []
        if include_tool_references:
            for name in known_names:
                tool = registry.get(name)
                if tool:
                    tool_references.append(_tool_reference(tool.definition))
        payload = {
            **extracted,
            "known_tool_names": known_names,
            "unknown_tool_names": unknown_names,
            "definitions": definitions,
            "full_definitions": full_definitions,
            "tool_references": tool_references,
            "tool_name": self.name,
        }
        content = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        return ToolResult(
            success=True,
            content=content,
            raw_content=content,
            payload=payload,
        )


class ToolSearchDeltaTool(Tool):
    definition = ToolDefinition(
        name="tool_search_delta",
        description=(
            "Compute Claude Code-style deferred tool pool changes from prior "
            "deferred_tools_delta transcript attachments."
        ),
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "messages": {"type": "array", "items": {"type": "object"}},
                    "include_lines": {"type": "boolean"},
                },
                required=["messages"],
                additional_properties=True,
            )
        ),
        source="builtin",
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        should_defer=False,
        max_result_size_chars=50_000,
        search_hint="tool search deferred tools delta attachments added removed",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        from app.tools.registry import ToolRegistry

        registry = ToolRegistry()
        messages = tool_input.get("messages")
        if not isinstance(messages, list):
            messages = []
        delta = deferred_tools_delta(registry.definitions(), messages)
        include_lines = bool(tool_input.get("include_lines", True))
        payload = {
            **delta,
            "tool_name": self.name,
        }
        if not include_lines:
            payload["added_lines"] = []
        content = json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True)
        return ToolResult(
            success=True,
            content=content,
            raw_content=content,
            payload=payload,
        )


def deferred_tools_delta(
    definitions: list[ToolDefinition],
    messages: list[Any],
) -> dict[str, Any]:
    announced: set[str] = set()
    attachment_count = 0
    delta_attachment_count = 0
    attachment_types_seen: set[str] = set()

    for message in messages:
        attachment = _message_attachment(message)
        if not attachment:
            continue
        attachment_count += 1
        attachment_type = str(attachment.get("type") or "")
        if attachment_type:
            attachment_types_seen.add(attachment_type)
        if attachment_type != "deferred_tools_delta":
            continue
        delta_attachment_count += 1
        for name in _string_list(attachment.get("addedNames") or attachment.get("added_names")):
            announced.add(name)
        for name in _string_list(attachment.get("removedNames") or attachment.get("removed_names")):
            announced.discard(name)

    deferred = [
        definition
        for definition in definitions
        if definition.should_defer or definition.is_mcp
    ]
    deferred_names = {definition.name for definition in deferred}
    pool_names = {definition.name for definition in definitions}
    added = sorted(definition.name for definition in deferred if definition.name not in announced)
    removed = sorted(
        name
        for name in announced
        if name not in deferred_names and name not in pool_names
    )
    return {
        "has_changes": bool(added or removed),
        "added_names": added,
        "added_lines": added,
        "removed_names": removed,
        "prior_announced_count": len(announced),
        "attachment_count": attachment_count,
        "delta_attachment_count": delta_attachment_count,
        "attachment_types_seen": sorted(attachment_types_seen),
        "current_deferred_count": len(deferred),
    }


def _message_attachment(message: Any) -> dict[str, Any] | None:
    if not isinstance(message, dict):
        return None
    if message.get("type") == "attachment" and isinstance(message.get("attachment"), dict):
        return dict(message["attachment"])
    if message.get("attachment_type") == "deferred_tools_delta":
        return {
            "type": "deferred_tools_delta",
            "added_names": message.get("added_names"),
            "removed_names": message.get("removed_names"),
        }
    return None


def _string_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if str(item).strip()]


def extract_discovered_tool_names(messages: list[Any]) -> dict[str, Any]:
    discovered: list[str] = []
    carried_from_boundary = 0
    tool_reference_count = 0

    def add_name(name: str) -> None:
        nonlocal tool_reference_count
        normalized = name.strip()
        if not normalized or normalized in discovered:
            return
        discovered.append(normalized)
        tool_reference_count += 1

    for message in messages:
        if not isinstance(message, dict):
            continue
        if message.get("type") == "system" and message.get("subtype") == "compact_boundary":
            carried = _compact_boundary_discovered_tools(message)
            for name in carried:
                if name not in discovered:
                    discovered.append(name)
            carried_from_boundary += len(carried)
            continue
        for block in _message_content_blocks(message):
            if _is_tool_reference(block):
                add_name(str(block["tool_name"]))
                continue
            if _is_tool_result_block(block):
                for item in _tool_result_content_items(block.get("content")):
                    if _is_tool_reference(item):
                        add_name(str(item["tool_name"]))

    return {
        "tool_names": discovered,
        "count": len(discovered),
        "tool_reference_count": tool_reference_count,
        "carried_from_boundary": carried_from_boundary,
    }


def resolve_discovered_tool_definitions(
    messages: list[Any],
    definitions: list[ToolDefinition],
) -> dict[str, Any]:
    extracted = extract_discovered_tool_names(messages)
    by_name = {definition.name: definition for definition in definitions}
    known = [
        by_name[name]
        for name in extracted["tool_names"]
        if name in by_name
    ]
    unknown = [
        name
        for name in extracted["tool_names"]
        if name not in by_name
    ]
    return {
        **extracted,
        "known_tool_names": [definition.name for definition in known],
        "unknown_tool_names": unknown,
        "definitions": known,
        "tool_references": [_tool_reference(definition) for definition in known],
    }


def strip_unavailable_tool_references_from_messages(
    messages: list[dict[str, Any]],
    available_tool_names: set[str],
    *,
    remove_all: bool = False,
    placeholder: str | None = None,
) -> dict[str, Any]:
    normalized_available = {_normalize_tool_reference_name(name) for name in available_tool_names}
    replacement_text = placeholder or (
        "[Tool references removed - tool search not enabled]"
        if remove_all
        else "[Unavailable tool references removed]"
    )
    stripped_count = 0
    output: list[dict[str, Any]] = []
    for message in messages:
        stripped_message, count = _strip_message_tool_references(
            message,
            normalized_available,
            remove_all=remove_all,
            placeholder=replacement_text,
        )
        output.append(stripped_message)
        stripped_count += count
    return {
        "messages": output,
        "stripped_count": stripped_count,
        "changed": stripped_count > 0,
    }


def _compact_boundary_discovered_tools(message: dict[str, Any]) -> list[str]:
    metadata = (
        message.get("compactMetadata")
        or message.get("compact_metadata")
        or message.get("metadata")
        or message.get("_meta")
    )
    if not isinstance(metadata, dict):
        return []
    carried = (
        metadata.get("preCompactDiscoveredTools")
        or metadata.get("pre_compact_discovered_tools")
        or metadata.get("discoveredTools")
        or metadata.get("discovered_tools")
        or []
    )
    return [str(item).strip() for item in carried if str(item).strip()]


def _message_content_blocks(message: dict[str, Any]) -> list[Any]:
    content = message.get("content")
    nested_message = message.get("message")
    if isinstance(nested_message, dict) and "content" in nested_message:
        content = nested_message.get("content")
    if isinstance(content, list):
        return content
    return []


def _is_tool_reference(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("type") == "tool_reference"
        and isinstance(value.get("tool_name"), str)
    )


def _is_tool_result_block(value: Any) -> bool:
    return (
        isinstance(value, dict)
        and value.get("type") == "tool_result"
        and "content" in value
    )


def _tool_result_content_items(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        return [value]
    if not isinstance(value, str):
        return []
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return []
    if isinstance(parsed, list):
        return parsed
    if isinstance(parsed, dict):
        return [parsed]
    return []


def _strip_message_tool_references(
    message: dict[str, Any],
    available_tool_names: set[str],
    *,
    remove_all: bool,
    placeholder: str,
) -> tuple[dict[str, Any], int]:
    content = _message_content_blocks(message)
    if not content:
        return message, 0
    stripped_count = 0
    changed = False
    output_blocks: list[Any] = []
    for block in content:
        if not _is_tool_result_block(block):
            output_blocks.append(block)
            continue
        stripped_content, count, block_changed = _strip_tool_result_content_references(
            block.get("content"),
            available_tool_names,
            remove_all=remove_all,
            placeholder=placeholder,
        )
        stripped_count += count
        changed = changed or block_changed
        output_blocks.append({**block, "content": stripped_content} if block_changed else block)
    if not changed:
        return message, 0
    return _replace_message_content(message, output_blocks), stripped_count


def _strip_tool_result_content_references(
    content: Any,
    available_tool_names: set[str],
    *,
    remove_all: bool,
    placeholder: str,
) -> tuple[Any, int, bool]:
    if isinstance(content, list):
        filtered, count = _filter_tool_reference_items(
            content,
            available_tool_names,
            remove_all=remove_all,
        )
        if count == 0:
            return content, 0, False
        return filtered or [{"type": "text", "text": placeholder}], count, True
    if isinstance(content, dict):
        filtered, count = _filter_tool_reference_items(
            [content],
            available_tool_names,
            remove_all=remove_all,
        )
        if count == 0:
            return content, 0, False
        replacement = filtered[0] if filtered else {"type": "text", "text": placeholder}
        return replacement, count, True
    if not isinstance(content, str):
        return content, 0, False
    try:
        parsed = json.loads(content)
    except json.JSONDecodeError:
        return content, 0, False
    if not isinstance(parsed, list):
        return content, 0, False
    filtered, count = _filter_tool_reference_items(
        parsed,
        available_tool_names,
        remove_all=remove_all,
    )
    if count == 0:
        return content, 0, False
    replacement = filtered or [{"type": "text", "text": placeholder}]
    return json.dumps(replacement, ensure_ascii=False), count, True


def _filter_tool_reference_items(
    items: list[Any],
    available_tool_names: set[str],
    *,
    remove_all: bool,
) -> tuple[list[Any], int]:
    output: list[Any] = []
    stripped_count = 0
    for item in items:
        if not _is_tool_reference(item):
            output.append(item)
            continue
        tool_name = _normalize_tool_reference_name(str(item["tool_name"]))
        if remove_all or tool_name not in available_tool_names:
            stripped_count += 1
            continue
        output.append(item)
    return output, stripped_count


def _replace_message_content(message: dict[str, Any], content: list[Any]) -> dict[str, Any]:
    nested = message.get("message")
    if isinstance(nested, dict) and isinstance(nested.get("content"), list):
        return {**message, "message": {**nested, "content": content}}
    return {**message, "content": content}


def _normalize_tool_reference_name(value: str) -> str:
    return value.strip()


def _tool_summary(definition: ToolDefinition) -> dict[str, Any]:
    return {
        "name": definition.name,
        "description": definition.description,
        "source": definition.source,
        "permission": definition.permission,
        "required_permission": definition.required_permission,
        "is_mcp": definition.is_mcp,
        "should_defer": definition.should_defer,
        "aliases": definition.aliases,
        "input_schema": definition.input_schema.model_dump(),
        "search_hint": definition.search_hint,
    }


def _tool_reference(definition: ToolDefinition) -> dict[str, Any]:
    return {
        "type": "tool_reference",
        "tool_name": definition.name,
        "definition": _tool_summary(definition),
    }


def _tool_definitions_content(
    definitions: list[ToolDefinition],
    degraded: dict[str, Any],
) -> str:
    if not definitions:
        if degraded["failed_servers"]:
            failed = ", ".join(item["server"] for item in degraded["failed_servers"])
            return f"No matching deferred tools found. MCP degraded: {failed}."
        return "No matching deferred tools found."
    lines = ["<functions>"]
    for definition in definitions:
        function_definition = {
            "description": definition.description,
            "name": definition.name,
            "parameters": definition.input_schema.model_dump(),
        }
        serialized = json.dumps(
            function_definition,
            ensure_ascii=False,
            sort_keys=True,
        )
        lines.append(f"<function>{serialized}</function>")
    lines.append("</functions>")
    return "\n".join(lines)


def _tool_schema_budget(definitions: list[ToolDefinition]) -> dict[str, Any]:
    serialized = _serialized_tool_summaries(definitions)
    chars = sum(len(value) for value in serialized)
    return {
        "matched_schema_chars": chars,
        "matched_schema_count": len(definitions),
        "estimated_tokens": max(1, round(chars / 4)) if definitions else 0,
    }


def deferred_tool_schema_budget(
    definitions: list[ToolDefinition],
    *,
    mode: str | None = None,
    context_window_tokens: int | None = None,
    auto_percentage: int | None = None,
) -> dict[str, Any]:
    resolved_mode = mode or _tool_search_mode_from_env()
    resolved_context_window = context_window_tokens or DEFAULT_CONTEXT_WINDOW_TOKENS
    resolved_auto_percentage = (
        auto_percentage if auto_percentage is not None else _auto_percentage_from_env()
    )
    serialized = _serialized_tool_summaries(definitions)
    schema_chars = sum(len(value) for value in serialized)
    estimated_tokens = max(1, round(schema_chars / CHARS_PER_TOKEN)) if definitions else 0
    threshold_tokens = int(resolved_context_window * (resolved_auto_percentage / 100))
    threshold_chars = int(threshold_tokens * CHARS_PER_TOKEN)
    auto_above_threshold = schema_chars >= threshold_chars if threshold_chars > 0 else True
    if resolved_mode == "standard":
        enabled = False
        reason = "standard_mode"
    elif resolved_mode == "tst-auto":
        enabled = auto_above_threshold
        reason = "auto_above_threshold" if enabled else "auto_below_threshold"
    else:
        enabled = True
        reason = "tst_enabled"
    return {
        "mode": resolved_mode,
        "enabled": enabled,
        "reason": reason,
        "deferred_schema_chars": schema_chars,
        "deferred_schema_count": len(definitions),
        "estimated_tokens": estimated_tokens,
        "context_window_tokens": resolved_context_window,
        "auto_percentage": resolved_auto_percentage,
        "auto_threshold_tokens": threshold_tokens,
        "auto_threshold_chars": threshold_chars,
        "auto_above_threshold": auto_above_threshold,
        "deferred_tool_names": [definition.name for definition in definitions],
    }


def _serialized_tool_summaries(definitions: list[ToolDefinition]) -> list[str]:
    return [
        json.dumps(_tool_summary(definition), ensure_ascii=False, sort_keys=True)
        for definition in definitions
    ]


def _tool_search_mode_from_env() -> str:
    value = os.environ.get("ENABLE_TOOL_SEARCH")
    if _env_truthy(os.environ.get("CLAUDE_CODE_DISABLE_EXPERIMENTAL_BETAS")):
        return "standard"
    if value:
        auto_percent = _parse_auto_percentage(value)
        if auto_percent == 0:
            return "tst"
        if auto_percent == 100:
            return "standard"
        if value == "auto" or value.startswith("auto:"):
            return "tst-auto"
        if _env_truthy(value):
            return "tst"
    if value is not None and _env_falsy(value):
        return "standard"
    return "tst"


def _auto_percentage_from_env() -> int:
    value = os.environ.get("ENABLE_TOOL_SEARCH")
    if value == "auto":
        return DEFAULT_AUTO_TOOL_SEARCH_PERCENTAGE
    parsed = _parse_auto_percentage(value or "")
    return parsed if parsed is not None else DEFAULT_AUTO_TOOL_SEARCH_PERCENTAGE


def _parse_auto_percentage(value: str) -> int | None:
    if not value.startswith("auto:"):
        return None
    try:
        percent = int(value[5:])
    except ValueError:
        return None
    return max(0, min(100, percent))


def _env_truthy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"1", "true", "yes", "on"}


def _env_falsy(value: str | None) -> bool:
    return str(value or "").strip().lower() in {"0", "false", "no", "off"}


def _mcp_degraded(diagnostics: list[dict[str, Any]]) -> dict[str, Any]:
    failed = [
        diagnostic
        for diagnostic in diagnostics
        if diagnostic.get("status") == "error"
    ]
    duplicates = [
        diagnostic
        for diagnostic in diagnostics
        if diagnostic.get("status") in {"duplicate_tool", "renamed_duplicate_tool"}
    ]
    connected = [
        diagnostic
        for diagnostic in diagnostics
        if diagnostic.get("status") == "connected"
    ]
    return {
        "is_degraded": bool(failed or duplicates),
        "connected_servers": connected,
        "failed_servers": failed,
        "duplicate_tools": duplicates,
    }


def _mcp_failure_label(diagnostic: dict[str, Any]) -> str:
    server = diagnostic.get("server")
    if isinstance(server, str) and server:
        return server
    path = diagnostic.get("path")
    if isinstance(path, str) and path:
        return path
    source = diagnostic.get("source")
    if isinstance(source, str) and source:
        return source
    return "mcp"


def _normalize_query(query: str) -> str:
    return " ".join(query.strip().lower().replace("_", " ").split())
