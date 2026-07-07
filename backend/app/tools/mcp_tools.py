from __future__ import annotations

import base64
import binascii
import hashlib
import json
import os
import queue
import re
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.models.tool import ToolContext, ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, json_schema, resolve_workspace_path


@dataclass(frozen=True)
class McpServerConfig:
    name: str
    command: str
    args: list[str]
    env: dict[str, str]


@dataclass(frozen=True)
class McpDiscoveryResult:
    tools: list[Tool]
    diagnostics: list[dict[str, Any]]


@dataclass(frozen=True)
class McpConfigLoadResult:
    configs: list[McpServerConfig]
    diagnostics: list[dict[str, Any]]


@dataclass(frozen=True)
class McpRequestResult:
    result: dict[str, Any]
    capabilities: dict[str, Any]


@dataclass(frozen=True)
class McpParsedToolResult:
    success: bool
    content: str
    display_content: str
    raw_content: str
    structured_content: Any
    meta: dict[str, Any]
    content_items: list[dict[str, Any]]
    is_error: bool


_MCP_DISCOVERY_CACHE_KEY: str | None = None
_MCP_DISCOVERY_CACHE: McpDiscoveryResult | None = None
_MCP_DISCOVERY_LOCK = threading.Lock()
_MCP_MAX_LIST_TOOLS_PAGES = 100
_MCP_MAX_LIST_RESOURCES_PAGES = 100
_MCP_INITIALIZE_TIMEOUT_SECONDS = 10.0
_MCP_REQUEST_TIMEOUT_SECONDS = 30.0
_ENV_EXPANSION_PATTERN = re.compile(r"\$\{([^}]+)\}")


class McpClient:
    def __init__(self, config: McpServerConfig) -> None:
        self.config = config
        self._next_id = 1
        self._lock = threading.Lock()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        return self._request_with_capabilities(method, params).result

    def _request_with_capabilities(
        self,
        method: str,
        params: dict[str, Any] | None = None,
        *,
        required_capability: str | None = None,
    ) -> McpRequestResult:
        with self._lock:
            request_id = self._next_id
            self._next_id += 1
        env = os.environ.copy()
        env.update(self.config.env)
        process: subprocess.Popen[str] | None = None
        try:
            process = subprocess.Popen(
                [self.config.command, *self.config.args],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=env,
            )
            assert process.stdin is not None
            assert process.stdout is not None
            initialize = {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": "initialize",
                "params": {
                    "protocolVersion": "2024-11-05",
                    "capabilities": {},
                    "clientInfo": {"name": "CodeAgent", "version": "0.1.0"},
                },
            }
            process.stdin.write(json.dumps(initialize) + "\n")
            process.stdin.flush()
            init_response = _read_json_line(
                process,
                timeout_seconds=_mcp_initialize_timeout_seconds(),
                method="initialize",
            )
            if "error" in init_response:
                raise RuntimeError(str(init_response["error"]))
            init_result = init_response.get("result")
            init_capabilities = (
                init_result.get("capabilities")
                if isinstance(init_result, dict)
                else {}
            )
            capabilities = (
                init_capabilities
                if isinstance(init_capabilities, dict)
                else {}
            )
            initialized = {"jsonrpc": "2.0", "method": "notifications/initialized"}
            process.stdin.write(json.dumps(initialized) + "\n")
            process.stdin.flush()
            if required_capability and not _mcp_capability_supported(
                capabilities,
                required_capability,
            ):
                return McpRequestResult(result={}, capabilities=capabilities)
            request_id += 1
            payload = {"jsonrpc": "2.0", "id": request_id, "method": method}
            if params is not None:
                payload["params"] = params
            process.stdin.write(json.dumps(payload) + "\n")
            process.stdin.flush()
            response = _read_json_line(
                process,
                timeout_seconds=_mcp_request_timeout_seconds(),
                method=method,
            )
        finally:
            if process is not None:
                _terminate_process(process)
        if "error" in response:
            raise RuntimeError(str(response["error"]))
        result = response.get("result")
        return McpRequestResult(
            result=result if isinstance(result, dict) else {"result": result},
            capabilities=capabilities,
        )

    def list_tools(self) -> tuple[list[dict[str, Any]], int, dict[str, Any], bool]:
        return self._list_paginated(
            method="tools/list",
            result_key="tools",
            max_pages=_MCP_MAX_LIST_TOOLS_PAGES,
            capability="tools",
        )

    def list_resources(self) -> tuple[list[dict[str, Any]], int, dict[str, Any], bool]:
        return self._list_paginated(
            method="resources/list",
            result_key="resources",
            max_pages=_MCP_MAX_LIST_RESOURCES_PAGES,
            capability="resources",
        )

    def _list_paginated(
        self,
        *,
        method: str,
        result_key: str,
        max_pages: int,
        capability: str,
    ) -> tuple[list[dict[str, Any]], int, dict[str, Any], bool]:
        items: list[dict[str, Any]] = []
        cursor: str | None = None
        seen_cursors: set[str] = set()
        pages = 0
        capabilities: dict[str, Any] = {}
        capability_supported = True
        while True:
            params = {"cursor": cursor} if cursor else None
            response = self._request_with_capabilities(
                method,
                params,
                required_capability=capability,
            )
            result = response.result
            capabilities = response.capabilities
            capability_supported = _mcp_capability_supported(capabilities, capability)
            if not capability_supported:
                return [], pages, capabilities, False
            pages += 1
            for item in result.get(result_key, []):
                if isinstance(item, dict):
                    items.append(item)
            next_cursor = result.get("nextCursor")
            if not isinstance(next_cursor, str) or not next_cursor:
                break
            if next_cursor in seen_cursors:
                raise RuntimeError(f"MCP {method} cursor loop detected: {next_cursor}")
            if pages >= max_pages:
                raise RuntimeError(f"MCP {method} exceeded {max_pages} pages")
            seen_cursors.add(next_cursor)
            cursor = next_cursor
        return items, pages, capabilities, capability_supported


class ListMcpToolsTool(Tool):
    definition = ToolDefinition(
        name="list_mcp_tools",
        description="List tools exposed by configured MCP servers.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"server": {"type": "string"}, "refresh": {"type": "boolean"}})
        ),
        source="mcp",
        permission="read",
        required_permission="passthrough",
        is_read_only=True,
        is_mcp=True,
        should_defer=True,
        search_hint="mcp list tools servers",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        selected = str(tool_input.get("server") or "")
        refresh = bool(tool_input.get("refresh", False))
        tools: list[dict[str, Any]] = []
        discovery = discover_mcp_dynamic_tool_state(refresh=refresh)
        for tool in discovery.tools:
            if not isinstance(tool, McpDynamicTool):
                continue
            if selected and tool.config.name != selected:
                continue
            tools.append(
                {
                    "server": tool.config.name,
                    "name": tool.mcp_tool_name,
                    "registry_name": tool.name,
                    "description": tool.description,
                    "inputSchema": tool.definition.input_schema.model_dump(),
                    "aliases": tool.definition.aliases,
                    "permission": tool.definition.permission,
                    "required_permission": tool.definition.required_permission,
                    "is_read_only": tool.definition.is_read_only,
                    "is_destructive": tool.definition.is_destructive,
                    "is_concurrency_safe": tool.definition.is_concurrency_safe,
                    "should_defer": tool.definition.should_defer,
                    "risk_hints": tool.definition.risk_hints,
                }
            )
        diagnostics = _filter_mcp_diagnostics(discovery.diagnostics, selected)
        return ToolResult(
            success=True,
            content=_render_mcp_tool_list(tools, diagnostics),
            payload={
                "tools": tools,
                "count": len(tools),
                "diagnostics": diagnostics,
                "refreshed": refresh,
                "tool_name": self.name,
            },
        )


class CallMcpTool(Tool):
    definition = ToolDefinition(
        name="call_mcp_tool",
        description="Call a tool on a configured MCP server.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "server": {"type": "string"},
                    "tool": {"type": "string"},
                    "arguments": {"type": "object"},
                },
                required=["server", "tool"],
                additional_properties=True,
            )
        ),
        source="mcp",
        permission="task",
        required_permission="passthrough",
        is_read_only=False,
        is_mcp=True,
        should_defer=True,
        max_result_size_chars=100_000,
        search_hint="mcp call tool external server",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        config = _require_mcp_config(str(tool_input["server"]))
        arguments = tool_input.get("arguments")
        result = McpClient(config).request(
            "tools/call",
            {
                "name": str(tool_input["tool"]),
                "arguments": arguments if isinstance(arguments, dict) else {},
            },
        )
        parsed = _mcp_tool_result(result, context=context)
        return ToolResult(
            success=parsed.success,
            content=parsed.content,
            display_content=parsed.display_content,
            raw_content=parsed.raw_content,
            payload={
                "server": config.name,
                "result": result,
                "structured_content": parsed.structured_content,
                "mcp_meta": parsed.meta,
                "content_items": parsed.content_items,
                "is_error": parsed.is_error,
                "tool_name": self.name,
            },
            error="mcp_tool_error" if parsed.is_error else None,
        )


class ListMcpResourcesTool(Tool):
    definition = ToolDefinition(
        name="list_mcp_resources",
        description="List resources exposed by configured MCP servers.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"server": {"type": "string"}})
        ),
        source="mcp",
        permission="read",
        required_permission="passthrough",
        is_read_only=True,
        is_mcp=True,
        should_defer=True,
        search_hint="mcp list resources",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        load_result = _load_mcp_config_state()
        configs = load_result.configs
        selected = str(tool_input.get("server") or "")
        resources: list[dict[str, Any]] = []
        diagnostics: list[dict[str, Any]] = _filter_mcp_diagnostics(
            list(load_result.diagnostics),
            selected,
        )
        for config in configs:
            if selected and config.name != selected:
                continue
            try:
                (
                    listed_resources,
                    page_count,
                    capabilities,
                    supported,
                ) = McpClient(config).list_resources()
            except (OSError, RuntimeError, json.JSONDecodeError) as exc:
                diagnostics.append(
                    _mcp_diagnostic(
                        config,
                        status="error",
                        phase="resources/list",
                        error=str(exc),
                    )
                )
                continue
            if not supported:
                diagnostics.append(
                    _mcp_diagnostic(
                        config,
                        status="unsupported",
                        phase="resources/list",
                        error="MCP server does not advertise resources capability",
                        capabilities=capabilities,
                    )
                )
                continue
            for resource in listed_resources:
                if isinstance(resource, dict):
                    resources.append({"server": config.name, **resource})
            diagnostics.append(
                _mcp_diagnostic(
                    config,
                    status="connected",
                    phase="resources/list",
                    resource_count=len(listed_resources),
                    page_count=page_count,
                    capabilities=capabilities,
                )
            )
        return ToolResult(
            success=True,
            content=_render_mcp_resource_list(resources, diagnostics),
            payload={
                "resources": resources,
                "count": len(resources),
                "diagnostics": diagnostics,
                "tool_name": self.name,
            },
        )


class ReadMcpResourceTool(Tool):
    definition = ToolDefinition(
        name="read_mcp_resource",
        description="Read a resource from a configured MCP server.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {"server": {"type": "string"}, "uri": {"type": "string"}},
                required=["server", "uri"],
            )
        ),
        source="mcp",
        permission="read",
        required_permission="passthrough",
        is_read_only=True,
        is_mcp=True,
        should_defer=True,
        search_hint="mcp read resource uri",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        config = _require_mcp_config(str(tool_input["server"]))
        result = McpClient(config).request("resources/read", {"uri": str(tool_input["uri"])})
        parsed = _mcp_resource_result(result, server=config.name, context=context)
        return ToolResult(
            success=True,
            content=parsed["content"],
            display_content=parsed["display_content"],
            raw_content=parsed["raw_content"],
            payload={
                "server": config.name,
                "resource": result,
                "contents": parsed["contents"],
                "content_count": len(parsed["contents"]),
                "tool_name": self.name,
            },
        )


class McpDynamicTool(Tool):
    def __init__(
        self,
        config: McpServerConfig,
        tool_spec: dict[str, Any],
        *,
        registry_name: str | None = None,
        aliases: list[str] | None = None,
    ) -> None:
        self.config = config
        self.mcp_tool_name = str(tool_spec.get("name") or "")
        schema = tool_spec.get("inputSchema")
        annotations = _mcp_tool_annotations(tool_spec)
        meta = _mcp_tool_meta(tool_spec)
        permission = _mcp_tool_permission(annotations)
        required_permission = _mcp_tool_required_permission(annotations)
        read_only = _mcp_annotation_bool(annotations, "readOnlyHint")
        destructive = _mcp_annotation_bool(annotations, "destructiveHint")
        open_world = _mcp_annotation_bool(annotations, "openWorldHint")
        always_load = _mcp_meta_bool(meta, "anthropic/alwaysLoad")
        search_hint = _mcp_meta_string(meta, "anthropic/searchHint")
        self.definition = ToolDefinition(
            name=registry_name or mcp_tool_registry_name(config.name, self.mcp_tool_name),
            description=str(tool_spec.get("description") or f"MCP tool {self.mcp_tool_name}"),
            input_schema=ToolParameterSchema.model_validate(_normalize_mcp_input_schema(schema)),
            source="mcp",
            permission=permission,
            required_permission=required_permission,
            is_read_only=read_only,
            is_destructive=destructive,
            is_concurrency_safe=read_only,
            is_mcp=True,
            should_defer=not always_load,
            max_result_size_chars=100_000,
            search_hint=search_hint or f"mcp server {config.name} tool {self.mcp_tool_name}",
            risk_hints=_mcp_risk_hints(
                read_only=read_only,
                destructive=destructive,
                open_world=open_world,
                always_load=always_load,
            ),
            aliases=(
                aliases
                if aliases is not None
                else [mcp_tool_alias(config.name, self.mcp_tool_name)]
            ),
        )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        result = McpClient(self.config).request(
            "tools/call",
            {"name": self.mcp_tool_name, "arguments": tool_input},
        )
        parsed = _mcp_tool_result(result, context=context)
        return ToolResult(
            success=parsed.success,
            content=parsed.content,
            display_content=parsed.display_content,
            raw_content=parsed.raw_content,
            payload={
                "server": self.config.name,
                "mcp_tool_name": self.mcp_tool_name,
                "result": result,
                "structured_content": parsed.structured_content,
                "mcp_meta": parsed.meta,
                "content_items": parsed.content_items,
                "is_error": parsed.is_error,
                "tool_name": self.name,
            },
            error="mcp_tool_error" if parsed.is_error else None,
        )


def default_mcp_tools() -> list[Tool]:
    return [
        ListMcpToolsTool(),
        CallMcpTool(),
        ListMcpResourcesTool(),
        ReadMcpResourceTool(),
        *discover_mcp_dynamic_tools(),
    ]


def discover_mcp_dynamic_tools() -> list[Tool]:
    return discover_mcp_dynamic_tool_state().tools


def discover_mcp_dynamic_tool_state(*, refresh: bool = False) -> McpDiscoveryResult:
    raw_config = _mcp_discovery_cache_key()
    with _MCP_DISCOVERY_LOCK:
        global _MCP_DISCOVERY_CACHE
        global _MCP_DISCOVERY_CACHE_KEY
        if not refresh and _MCP_DISCOVERY_CACHE_KEY == raw_config and _MCP_DISCOVERY_CACHE:
            return _MCP_DISCOVERY_CACHE
        result = _discover_mcp_dynamic_tool_state()
        _MCP_DISCOVERY_CACHE_KEY = raw_config
        _MCP_DISCOVERY_CACHE = result
        return result


def mcp_discovery_diagnostics(*, refresh: bool = False) -> list[dict[str, Any]]:
    return list(discover_mcp_dynamic_tool_state(refresh=refresh).diagnostics)


def clear_mcp_discovery_cache() -> None:
    with _MCP_DISCOVERY_LOCK:
        global _MCP_DISCOVERY_CACHE
        global _MCP_DISCOVERY_CACHE_KEY
        _MCP_DISCOVERY_CACHE_KEY = None
        _MCP_DISCOVERY_CACHE = None


def _discover_mcp_dynamic_tool_state() -> McpDiscoveryResult:
    tools: list[Tool] = []
    seen_names: set[str] = set()
    seen_aliases: set[str] = set()
    load_result = _load_mcp_config_state()
    diagnostics: list[dict[str, Any]] = list(load_result.diagnostics)
    for config in load_result.configs:
        try:
            tool_specs, page_count, capabilities, supported = McpClient(config).list_tools()
        except (OSError, RuntimeError, json.JSONDecodeError) as exc:
            diagnostics.append(
                _mcp_diagnostic(
                    config,
                    status="error",
                    phase="dynamic-tools/list",
                    error=str(exc),
                )
            )
            continue
        if not supported:
            diagnostics.append(
                _mcp_diagnostic(
                    config,
                    status="unsupported",
                    phase="dynamic-tools/list",
                    error="MCP server does not advertise tools capability",
                    capabilities=capabilities,
                )
            )
            continue
        registered_count = 0
        duplicate_count = 0
        for tool_spec in tool_specs:
            if not isinstance(tool_spec, dict) or not tool_spec.get("name"):
                diagnostics.append(
                    _mcp_diagnostic(
                        config,
                        status="skipped",
                        phase="dynamic-tools/list",
                        error="tool spec is missing a name",
                    )
                )
                continue
            base_name = mcp_tool_registry_name(config.name, str(tool_spec.get("name")))
            registry_name = base_name
            if registry_name in seen_names:
                duplicate_count += 1
                registry_name = _deduplicated_mcp_tool_name(
                    config.name,
                    str(tool_spec.get("name")),
                    seen_names,
                )
                diagnostics.append(
                    _mcp_diagnostic(
                        config,
                        status="renamed_duplicate_tool",
                        phase="dynamic-tools/register",
                        tool_name=str(tool_spec.get("name")),
                        registered_name=registry_name,
                        original_registered_name=base_name,
                    )
                )
            aliases = _deduplicated_mcp_tool_aliases(
                config.name,
                str(tool_spec.get("name")),
                seen_aliases,
            )
            base_alias = mcp_tool_alias(config.name, str(tool_spec.get("name")))
            if aliases and aliases[0] != base_alias:
                diagnostics.append(
                    _mcp_diagnostic(
                        config,
                        status="renamed_duplicate_alias",
                        phase="dynamic-tools/register",
                        tool_name=str(tool_spec.get("name")),
                        registered_name=registry_name,
                        original_alias=base_alias,
                        registered_alias=aliases[0],
                    )
                )
            tool = McpDynamicTool(
                config,
                tool_spec,
                registry_name=registry_name,
                aliases=aliases,
            )
            seen_names.add(tool.name)
            seen_aliases.update(tool.definition.aliases)
            tools.append(tool)
            registered_count += 1
        diagnostics.append(
            _mcp_diagnostic(
                config,
                status="connected",
                phase="dynamic-tools/list",
                tool_count=registered_count,
                duplicate_count=duplicate_count,
                page_count=page_count,
                capabilities=capabilities,
            )
        )
    return McpDiscoveryResult(tools=tools, diagnostics=diagnostics)


def mcp_tool_registry_name(server: str, tool: str) -> str:
    return f"mcp__{_normalize_mcp_name(server)}__{_normalize_mcp_name(tool)}"


def mcp_tool_alias(server: str, tool: str) -> str:
    return f"mcp:{server}:{tool}"


def _deduplicated_mcp_tool_name(
    server: str,
    tool: str,
    seen_names: set[str],
) -> str:
    base = mcp_tool_registry_name(server, tool)
    digest = hashlib.sha256(f"{server}\0{tool}".encode("utf-8", errors="replace")).hexdigest()
    for size in range(8, len(digest) + 1, 4):
        candidate = f"{base}_{digest[:size]}"
        if candidate not in seen_names:
            return candidate
    index = 2
    while f"{base}_{index}" in seen_names:
        index += 1
    return f"{base}_{index}"


def _deduplicated_mcp_tool_aliases(
    server: str,
    tool: str,
    seen_aliases: set[str],
) -> list[str]:
    base = mcp_tool_alias(server, tool)
    if base not in seen_aliases:
        return [base]
    digest = hashlib.sha256(f"{server}\0{tool}".encode("utf-8", errors="replace")).hexdigest()
    for size in range(8, len(digest) + 1, 4):
        candidate = f"{base}#{digest[:size]}"
        if candidate not in seen_aliases:
            return [candidate]
    index = 2
    while f"{base}#{index}" in seen_aliases:
        index += 1
    return [f"{base}#{index}"]


def _load_mcp_configs() -> list[McpServerConfig]:
    return _load_mcp_config_state().configs


def _load_mcp_config_state() -> McpConfigLoadResult:
    configs_by_name: dict[str, McpServerConfig] = {}
    diagnostics: list[dict[str, Any]] = []
    for path in _mcp_config_file_candidates():
        if not path.exists():
            continue
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            diagnostics.append(
                _mcp_config_diagnostic(
                    status="error",
                    phase="config/load",
                    source="file",
                    error=str(exc),
                    path=path,
                )
            )
            continue
        parsed = _mcp_configs_from_value(value, source="file", path=path)
        diagnostics.extend(parsed.diagnostics)
        for config in parsed.configs:
            configs_by_name[config.name] = config
    raw = os.environ.get("CODEAGENT_MCP_SERVERS_JSON")
    if raw:
        try:
            value = json.loads(raw)
        except json.JSONDecodeError as exc:
            diagnostics.append(
                _mcp_config_diagnostic(
                    status="error",
                    phase="config/load",
                    source="env",
                    error=str(exc),
                )
            )
        else:
            parsed = _mcp_configs_from_value(value, source="env")
            diagnostics.extend(parsed.diagnostics)
            for config in parsed.configs:
                configs_by_name[config.name] = config
    return McpConfigLoadResult(configs=list(configs_by_name.values()), diagnostics=diagnostics)


def _mcp_configs_from_value(
    value: Any,
    *,
    source: str,
    path: Path | None = None,
) -> McpConfigLoadResult:
    servers = value.get("mcpServers", value) if isinstance(value, dict) else value
    configs: list[McpServerConfig] = []
    diagnostics: list[dict[str, Any]] = []
    if isinstance(servers, dict):
        iterator = servers.items()
    elif isinstance(servers, list):
        iterator = ((item.get("name"), item) for item in servers if isinstance(item, dict))
    else:
        diagnostics.append(
            _mcp_config_diagnostic(
                status="error",
                phase="config/parse",
                source=source,
                error=(
                    "MCP config must be an object, an array, "
                    "or contain an object mcpServers field"
                ),
                path=path,
            )
        )
        return McpConfigLoadResult(configs=configs, diagnostics=diagnostics)
    for name, config in iterator:
        if not isinstance(config, dict) or not name:
            diagnostics.append(
                _mcp_config_diagnostic(
                    status="skipped",
                    phase="config/parse",
                    source=source,
                    server=str(name or ""),
                    error="MCP server entry must be an object with a name",
                    path=path,
                )
            )
            continue
        command = str(config.get("command") or "")
        if not command:
            diagnostics.append(
                _mcp_config_diagnostic(
                    status="skipped",
                    phase="config/parse",
                    source=source,
                    server=str(name),
                    error="MCP stdio server entry is missing command",
                    path=path,
                )
            )
            continue
        command, missing_vars = _expand_mcp_config_string(command)
        args_value = config.get("args", [])
        if args_value is None:
            args: list[str] = []
        elif isinstance(args_value, list):
            args = []
            for item in args_value:
                if item is None:
                    continue
                expanded, item_missing_vars = _expand_mcp_config_string(str(item))
                missing_vars.extend(item_missing_vars)
                args.append(expanded)
        else:
            diagnostics.append(
                _mcp_config_diagnostic(
                    status="skipped",
                    phase="config/parse",
                    source=source,
                    server=str(name),
                    error="MCP server args must be an array",
                    path=path,
                )
            )
            continue
        env_value = config.get("env") or {}
        if not isinstance(env_value, dict):
            diagnostics.append(
                _mcp_config_diagnostic(
                    status="skipped",
                    phase="config/parse",
                    source=source,
                    server=str(name),
                    error="MCP server env must be an object",
                    path=path,
                )
            )
            continue
        env: dict[str, str] = {}
        for key, value in env_value.items():
            expanded, value_missing_vars = _expand_mcp_config_string(str(value))
            missing_vars.extend(value_missing_vars)
            env[str(key)] = expanded
        unique_missing_vars = sorted(set(missing_vars))
        if unique_missing_vars:
            diagnostics.append(
                _mcp_config_diagnostic(
                    status="skipped",
                    phase="config/expand",
                    source=source,
                    server=str(name),
                    error=f"Missing environment variables: {', '.join(unique_missing_vars)}",
                    path=path,
                )
            )
            continue
        configs.append(McpServerConfig(str(name), command, args, env))
    return McpConfigLoadResult(configs=configs, diagnostics=diagnostics)


def _expand_mcp_config_string(value: str) -> tuple[str, list[str]]:
    missing_vars: list[str] = []

    def replace(match: re.Match[str]) -> str:
        content = match.group(1)
        name, separator, default = content.partition(":-")
        env_value = os.environ.get(name)
        if env_value is not None:
            return env_value
        if separator:
            return default
        missing_vars.append(name)
        return match.group(0)

    return _ENV_EXPANSION_PATTERN.sub(replace, value), missing_vars


def _mcp_config_file_candidates() -> list[Path]:
    configured = os.environ.get("CODEAGENT_MCP_CONFIG_PATH")
    if configured:
        return [Path(configured).expanduser()]
    candidates: list[Path] = []
    for parent in [Path.cwd(), *Path.cwd().parents]:
        candidate = parent / ".mcp.json"
        candidates.append(candidate)
        if (parent / "backend").exists() or (parent / "pyproject.toml").exists():
            break
    return candidates


def _mcp_discovery_cache_key() -> str:
    parts = [os.environ.get("CODEAGENT_MCP_SERVERS_JSON") or ""]
    for path in _mcp_config_file_candidates():
        if path.exists():
            try:
                stat = path.stat()
            except OSError:
                continue
            parts.append(f"{path}:{stat.st_mtime_ns}:{stat.st_size}")
    return "|".join(parts)


def _require_mcp_config(server: str) -> McpServerConfig:
    for config in _load_mcp_configs():
        if config.name == server:
            return config
    raise RuntimeError(f"MCP server not configured: {server}")


def _read_json_line(
    process: subprocess.Popen[str],
    *,
    timeout_seconds: float,
    method: str,
) -> dict[str, Any]:
    assert process.stdout is not None
    line = _readline_with_timeout(process, timeout_seconds=timeout_seconds, method=method)
    if not line:
        stderr = process.stderr.read() if process.stderr else ""
        raise RuntimeError(f"MCP server closed stdout: {stderr}")
    value = json.loads(line)
    return value if isinstance(value, dict) else {"result": value}


def _readline_with_timeout(
    process: subprocess.Popen[str],
    *,
    timeout_seconds: float,
    method: str,
) -> str:
    assert process.stdout is not None
    output: queue.Queue[str] = queue.Queue(maxsize=1)

    def read_line() -> None:
        output.put(process.stdout.readline())

    thread = threading.Thread(target=read_line, daemon=True)
    thread.start()
    try:
        return output.get(timeout=timeout_seconds)
    except queue.Empty:
        _terminate_process(process)
        raise RuntimeError(
            f"MCP {method} timed out after {_format_timeout_seconds(timeout_seconds)}"
        ) from None


def _terminate_process(process: subprocess.Popen[str]) -> None:
    if process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=2)


def _mcp_initialize_timeout_seconds() -> float:
    return _env_float("CODEAGENT_MCP_INITIALIZE_TIMEOUT_SECONDS", _MCP_INITIALIZE_TIMEOUT_SECONDS)


def _mcp_request_timeout_seconds() -> float:
    return _env_float("CODEAGENT_MCP_REQUEST_TIMEOUT_SECONDS", _MCP_REQUEST_TIMEOUT_SECONDS)


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name)
    if raw is None:
        return default
    try:
        value = float(raw)
    except ValueError:
        return default
    return value if value > 0 else default


def _format_timeout_seconds(value: float) -> str:
    if value.is_integer():
        return f"{int(value)}s"
    return f"{value:.3f}s".rstrip("0").rstrip(".")


def _normalize_mcp_name(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_]+", "_", value.strip())
    normalized = re.sub(r"_+", "_", normalized).strip("_")
    return normalized or "unnamed"


def _normalize_mcp_input_schema(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return json_schema({}, additional_properties=True)
    schema = dict(value)
    schema.setdefault("type", "object")
    schema.setdefault("properties", {})
    schema.setdefault("required", [])
    schema.setdefault("additionalProperties", True)
    return schema


def _mcp_tool_annotations(tool_spec: dict[str, Any]) -> dict[str, Any]:
    annotations = tool_spec.get("annotations")
    return dict(annotations) if isinstance(annotations, dict) else {}


def _mcp_tool_meta(tool_spec: dict[str, Any]) -> dict[str, Any]:
    meta = tool_spec.get("_meta")
    return dict(meta) if isinstance(meta, dict) else {}


def _mcp_annotation_bool(annotations: dict[str, Any], key: str) -> bool:
    return annotations.get(key) is True


def _mcp_meta_bool(meta: dict[str, Any], key: str) -> bool:
    return meta.get(key) is True


def _mcp_meta_string(meta: dict[str, Any], key: str) -> str | None:
    value = meta.get(key)
    if not isinstance(value, str):
        return None
    normalized = " ".join(value.split())
    return normalized or None


def _mcp_tool_permission(annotations: dict[str, Any]) -> str:
    read_only = _mcp_annotation_bool(annotations, "readOnlyHint")
    destructive = _mcp_annotation_bool(annotations, "destructiveHint")
    open_world = _mcp_annotation_bool(annotations, "openWorldHint")
    if read_only and not destructive and not open_world:
        return "read"
    if destructive or open_world:
        return "danger"
    return "task"


def _mcp_tool_required_permission(annotations: dict[str, Any]) -> str:
    read_only = _mcp_annotation_bool(annotations, "readOnlyHint")
    destructive = _mcp_annotation_bool(annotations, "destructiveHint")
    open_world = _mcp_annotation_bool(annotations, "openWorldHint")
    if read_only and not destructive and not open_world:
        return "read-only"
    if destructive or open_world:
        return "danger-full-access"
    return "passthrough"


def _mcp_capability_supported(capabilities: dict[str, Any], capability: str) -> bool:
    return isinstance(capabilities.get(capability), dict)


def _mcp_risk_hints(
    *,
    read_only: bool,
    destructive: bool,
    open_world: bool,
    always_load: bool,
) -> list[str]:
    hints: list[str] = []
    if read_only:
        hints.append("mcp_read_only")
    if destructive:
        hints.append("mcp_destructive")
    if open_world:
        hints.append("mcp_open_world")
    if always_load:
        hints.append("mcp_always_load")
    return hints


def _mcp_diagnostic(
    config: McpServerConfig,
    *,
    status: str,
    phase: str,
    tool_count: int | None = None,
    resource_count: int | None = None,
    duplicate_count: int | None = None,
    page_count: int | None = None,
    error: str | None = None,
    tool_name: str | None = None,
    registered_name: str | None = None,
    original_registered_name: str | None = None,
    original_alias: str | None = None,
    registered_alias: str | None = None,
    capabilities: dict[str, Any] | None = None,
) -> dict[str, Any]:
    diagnostic: dict[str, Any] = {
        "server": config.name,
        "status": status,
        "phase": phase,
        "command": config.command,
    }
    if tool_count is not None:
        diagnostic["tool_count"] = tool_count
    if resource_count is not None:
        diagnostic["resource_count"] = resource_count
    if duplicate_count is not None:
        diagnostic["duplicate_count"] = duplicate_count
    if page_count is not None:
        diagnostic["page_count"] = page_count
    if error:
        diagnostic["error"] = error
    if tool_name:
        diagnostic["tool_name"] = tool_name
    if registered_name:
        diagnostic["registered_name"] = registered_name
    if original_registered_name:
        diagnostic["original_registered_name"] = original_registered_name
    if original_alias:
        diagnostic["original_alias"] = original_alias
    if registered_alias:
        diagnostic["registered_alias"] = registered_alias
    if capabilities is not None:
        diagnostic["capabilities"] = capabilities
    return diagnostic


def _mcp_config_diagnostic(
    *,
    status: str,
    phase: str,
    source: str,
    error: str,
    path: Path | None = None,
    server: str = "",
) -> dict[str, Any]:
    diagnostic: dict[str, Any] = {
        "server": server,
        "status": status,
        "phase": phase,
        "source": source,
        "error": error,
    }
    if path is not None:
        diagnostic["path"] = str(path)
    return diagnostic


def _filter_mcp_diagnostics(
    diagnostics: list[dict[str, Any]],
    selected: str,
) -> list[dict[str, Any]]:
    if not selected:
        return diagnostics
    return [
        diagnostic
        for diagnostic in diagnostics
        if diagnostic.get("server") in {selected, ""}
    ]


def _render_mcp_tool_list(
    tools: list[dict[str, Any]],
    diagnostics: list[dict[str, Any]],
) -> str:
    lines = [f"- {item.get('registry_name')}" for item in tools if item.get("registry_name")]
    for diagnostic in diagnostics:
        if diagnostic.get("status") in {"error", "unsupported"}:
            subject = diagnostic.get("server") or diagnostic.get("source") or "mcp"
            lines.append(
                f"! {subject} {diagnostic['phase']} failed: {diagnostic.get('error')}"
            )
    return "\n".join(lines) if lines else "(no MCP tools)"


def _render_mcp_resource_list(
    resources: list[dict[str, Any]],
    diagnostics: list[dict[str, Any]],
) -> str:
    lines = [f"- {item['server']}: {item.get('uri')}" for item in resources]
    for diagnostic in diagnostics:
        if diagnostic.get("status") in {"error", "unsupported"}:
            subject = diagnostic.get("server") or diagnostic.get("source") or "mcp"
            lines.append(
                f"! {subject} {diagnostic['phase']} failed: {diagnostic.get('error')}"
            )
    return "\n".join(lines) if lines else "(no MCP resources)"


def _mcp_tool_result(result: dict[str, Any], *, context: ToolContext) -> McpParsedToolResult:
    parsed_content = _mcp_result_content(result, context=context)
    raw_content = json.dumps(result, ensure_ascii=False, indent=2)
    structured_content = result.get("structuredContent")
    meta = result.get("_meta")
    is_error = result.get("isError") is True
    return McpParsedToolResult(
        success=not is_error,
        content=parsed_content["text"],
        display_content=parsed_content["text"],
        raw_content=raw_content,
        structured_content=structured_content,
        meta=meta if isinstance(meta, dict) else {},
        content_items=parsed_content["items"],
        is_error=is_error,
    )


def _mcp_result_content(result: dict[str, Any], *, context: ToolContext) -> dict[str, Any]:
    content = result.get("content")
    if isinstance(content, list):
        parts: list[str] = []
        items: list[dict[str, Any]] = []
        for item in content:
            if not isinstance(item, dict):
                continue
            if item.get("type") == "text" and isinstance(item.get("text"), str):
                parts.append(item["text"])
                items.append({"type": "text", "text": item["text"]})
            elif item.get("type") == "resource" and isinstance(item.get("resource"), dict):
                parts.append(json.dumps(item["resource"], ensure_ascii=False))
                items.append({"type": "resource", "resource": item["resource"]})
            elif item.get("type") == "image":
                mime_type = item.get("mimeType") or item.get("mime_type") or "image"
                data = item.get("data")
                normalized_item: dict[str, Any] = {
                    "type": "image",
                    "mimeType": mime_type,
                }
                if isinstance(data, str):
                    persisted = _persist_mcp_binary_blob(
                        data,
                        mime_type=str(mime_type),
                        context=context,
                        index=len(parts),
                        prefix="mcp-image",
                    )
                    normalized_item["image_base64_size"] = len(data)
                    if persisted.get("error"):
                        normalized_item["image_error"] = persisted["error"]
                        parts.append(
                            f"[MCP image content: {mime_type}; could not save: "
                            f"{persisted['error']}]"
                        )
                    else:
                        normalized_item["image_saved_to"] = persisted["filepath"]
                        normalized_item["image_size"] = persisted["size"]
                        normalized_item["image_extension"] = persisted["extension"]
                        parts.append(
                            f"[MCP image content: {mime_type}, "
                            f"{_format_bytes(int(persisted['size']))} saved to "
                            f"{persisted['filepath']}]"
                        )
                else:
                    parts.append(f"[MCP image content: {mime_type}]")
                items.append(normalized_item)
            else:
                parts.append(json.dumps(item, ensure_ascii=False))
                items.append({"type": str(item.get("type") or "unknown"), "value": item})
        if parts:
            return {"text": "\n".join(parts), "items": items}
    structured_content = result.get("structuredContent")
    if structured_content is not None:
        return {
            "text": json.dumps(structured_content, ensure_ascii=False, indent=2),
            "items": [{"type": "structuredContent", "value": structured_content}],
        }
    return {
        "text": json.dumps(result, ensure_ascii=False, indent=2),
        "items": [],
    }


def _mcp_resource_result(
    result: dict[str, Any],
    *,
    server: str,
    context: ToolContext,
) -> dict[str, Any]:
    raw_content = json.dumps(result, ensure_ascii=False, indent=2)
    contents = result.get("contents")
    if not isinstance(contents, list):
        return {
            "content": raw_content,
            "display_content": raw_content,
            "raw_content": raw_content,
            "contents": [],
        }
    normalized: list[dict[str, Any]] = []
    lines: list[str] = []
    for index, item in enumerate(contents):
        if not isinstance(item, dict):
            normalized.append({"index": index, "value": item})
            lines.append(json.dumps(item, ensure_ascii=False))
            continue
        uri = str(item.get("uri") or "")
        mime_type = item.get("mimeType") or item.get("mime_type")
        text = item.get("text")
        blob = item.get("blob")
        meta = item.get("_meta")
        normalized_item: dict[str, Any] = {
            "uri": uri,
            "mimeType": mime_type,
        }
        if isinstance(text, str):
            normalized_item["text"] = text
            header = f"[Resource {index + 1}: {uri or 'unknown'}"
            if mime_type:
                header += f" ({mime_type})"
            header += "]"
            lines.append(f"{header}\n{text}")
        elif isinstance(blob, str):
            header = f"[Resource {index + 1}: {uri or 'unknown'}"
            if mime_type:
                header += f" ({mime_type})"
            header += "]"
            persisted = _persist_mcp_binary_blob(
                blob,
                mime_type=str(mime_type) if mime_type else None,
                context=context,
                index=index,
                prefix="resource",
            )
            normalized_item["has_blob"] = True
            normalized_item["blob_size"] = persisted["size"]
            normalized_item["blob_base64_size"] = len(blob)
            if persisted.get("error"):
                normalized_item["blob_error"] = persisted["error"]
                lines.append(
                    f"{header}\nBinary content could not be saved to disk: {persisted['error']}"
                )
            else:
                normalized_item["blob_saved_to"] = persisted["filepath"]
                normalized_item["blob_extension"] = persisted["extension"]
                lines.append(
                    f"{header}\n"
                    f"[Resource from {server} at {uri or 'unknown'}] "
                    f"Binary content ({mime_type or 'unknown type'}, "
                    f"{_format_bytes(int(persisted['size']))}) saved to {persisted['filepath']}"
                )
        else:
            lines.append(json.dumps(item, ensure_ascii=False))
        if isinstance(meta, dict):
            normalized_item["mcp_meta"] = meta
        normalized.append(normalized_item)
    content = "\n\n".join(lines) if lines else raw_content
    return {
        "content": content,
        "display_content": content,
        "raw_content": raw_content,
        "contents": normalized,
    }


def _persist_mcp_binary_blob(
    blob: str,
    *,
    mime_type: str | None,
    context: ToolContext,
    index: int,
    prefix: str,
) -> dict[str, Any]:
    try:
        data = base64.b64decode(blob, validate=True)
    except (ValueError, binascii.Error) as exc:
        return {"error": str(exc), "size": 0}
    session_key = context.run_id or context.session_id or "local"
    output_dir = resolve_workspace_path(
        context.workspace_root,
        str(Path(".codeagent") / "tool-results" / _safe_name(session_key)),
    )
    output_dir.mkdir(parents=True, exist_ok=True)
    stem = _safe_name(context.tool_use_id or f"mcp-{prefix}-{index + 1}")
    extension = _extension_for_mime_type(mime_type)
    path = _write_unique_binary_result(
        output_dir / f"{stem}-{_safe_name(prefix)}-{index + 1}.{extension}",
        data,
        prefix=prefix,
    )
    return {
        "filepath": str(path),
        "size": len(data),
        "extension": extension,
    }


def _write_unique_binary_result(base_path: Path, data: bytes, *, prefix: str) -> Path:
    for path in _candidate_binary_result_paths(base_path, data, prefix=prefix):
        try:
            with path.open("xb") as file:
                file.write(data)
            return path
        except FileExistsError:
            if path.read_bytes() == data:
                return path
            continue
    raise RuntimeError(f"Could not allocate persisted MCP binary path: {base_path}")


def _candidate_binary_result_paths(base_path: Path, data: bytes, *, prefix: str) -> list[Path]:
    digest = hashlib.sha256(prefix.encode("utf-8", errors="replace") + b"\0" + data).hexdigest()
    candidates = [base_path]
    for size in range(8, 33, 8):
        candidates.append(base_path.with_name(f"{base_path.stem}-{digest[:size]}{base_path.suffix}"))
    return candidates


def _extension_for_mime_type(mime_type: str | None) -> str:
    if not mime_type:
        return "bin"
    normalized = mime_type.split(";")[0].strip().lower()
    return {
        "application/pdf": "pdf",
        "application/json": "json",
        "text/csv": "csv",
        "text/plain": "txt",
        "text/html": "html",
        "text/markdown": "md",
        "application/zip": "zip",
        "application/vnd.openxmlformats-officedocument.wordprocessingml.document": "docx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": "xlsx",
        "application/vnd.openxmlformats-officedocument.presentationml.presentation": "pptx",
        "application/msword": "doc",
        "application/vnd.ms-excel": "xls",
        "audio/mpeg": "mp3",
        "audio/wav": "wav",
        "audio/ogg": "ogg",
        "video/mp4": "mp4",
        "video/webm": "webm",
        "image/png": "png",
        "image/jpeg": "jpg",
        "image/gif": "gif",
        "image/webp": "webp",
        "image/svg+xml": "svg",
    }.get(normalized, "bin")


def _format_bytes(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"


def _safe_name(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip())
    return normalized.strip(".-") or "unknown"
