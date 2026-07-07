from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Any

from app.agent.adapters import AgentContext, tool_adapter
from app.agent.planner_prompt import apply_planner_tool_use_policy
from app.agent.planner_types import PlannerStep, ToolCallRequest, ToolObservation
from app.agent.ports import ToolPort
from app.agent.rule_planner import RulePlanner
from app.agent.state import PlannerActionKind
from app.core.compat import StrEnum
from app.core.config import settings
from app.services.context.prompt_cache import PromptCachePlan
from app.services.context.tokens import estimate_tokens
from app.services.runtime_services import runtime_services

logger = logging.getLogger("app.agent.planner")


class PlannerModelErrorKind(StrEnum):
    NETWORK = "network"
    TIMEOUT = "timeout"
    HTTP = "http"
    JSON = "json"
    SCHEMA = "schema"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class PlannerModelError:
    kind: PlannerModelErrorKind
    message: str
    retryable: bool


class PlannerValidationError(ValueError):
    pass


class StreamingPlannerContentExtractor:
    def __init__(self, on_delta: Callable[[str], None] | None = None) -> None:
        self.on_delta = on_delta
        self._buffer = ""
        self._started = False
        self._index = 0
        self._escaped = False
        self._unicode_escape_remaining = 0

    def feed(self, chunk: str) -> None:
        if not chunk:
            return
        self._buffer += chunk
        if not self._started:
            marker = '"content"'
            marker_index = self._buffer.find(marker)
            if marker_index < 0:
                self._buffer = self._buffer[-len(marker) :]
                return
            colon_index = self._buffer.find(":", marker_index + len(marker))
            if colon_index < 0:
                self._buffer = self._buffer[marker_index:]
                return
            quote_index = self._buffer.find('"', colon_index + 1)
            if quote_index < 0:
                self._buffer = self._buffer[marker_index:]
                return
            self._started = True
            self._index = quote_index + 1

        output: list[str] = []
        while self._index < len(self._buffer):
            char = self._buffer[self._index]
            self._index += 1

            if self._unicode_escape_remaining:
                output.append(char)
                self._unicode_escape_remaining -= 1
                continue

            if self._escaped:
                output.append("\\" + char)
                self._escaped = False
                if char == "u":
                    self._unicode_escape_remaining = 4
                continue

            if char == "\\":
                self._escaped = True
                continue

            if char == '"':
                self._emit("".join(output))
                self._buffer = ""
                self._started = False
                self._index = 0
                return

            output.append(char)

        self._emit("".join(output))
        self._buffer = ""
        self._index = 0

    def _emit(self, raw: str) -> None:
        if not raw or not self.on_delta:
            return
        try:
            value = json.loads(f'"{raw}"')
        except json.JSONDecodeError:
            value = raw
        if value:
            self.on_delta(str(value))


class AgentPlanner:
    """OpenAI-compatible model planner with a separate deterministic fallback."""

    def __init__(
        self,
        tools: ToolPort | None = None,
        fallback: RulePlanner | None = None,
    ) -> None:
        self.tools = tools or tool_adapter
        self.fallback = fallback or RulePlanner()
        self._last_attempt_count = 0

    def plan(
        self,
        prompt: str,
        *,
        context: AgentContext,
        observations: list[ToolObservation] | None = None,
        db=None,
        session_id: str | None = None,
        run_id: str | None = None,
        agent_role: str = "coordinator",
    ) -> PlannerStep:
        observations = observations or []
        if settings.agent_model_key:
            model_action = self._plan_with_model(
                prompt,
                context,
                observations,
                db=db,
                session_id=session_id,
                run_id=run_id,
            )
            if model_action:
                return model_action
        return self.fallback.plan(prompt, observations, agent_role=agent_role)

    def plan_stream(
        self,
        prompt: str,
        *,
        context: AgentContext,
        observations: list[ToolObservation] | None = None,
        db=None,
        session_id: str | None = None,
        run_id: str | None = None,
        agent_role: str = "coordinator",
        on_delta: Callable[[str], None] | None = None,
    ) -> PlannerStep:
        observations = observations or []
        if settings.agent_model_key:
            model_action = self._plan_with_model(
                prompt,
                context,
                observations,
                db=db,
                session_id=session_id,
                run_id=run_id,
                stream=True,
                on_delta=on_delta,
            )
            if model_action:
                return model_action
        return self.fallback.plan(prompt, observations, agent_role=agent_role)

    def _plan_with_model(
        self,
        prompt: str,
        context: AgentContext,
        observations: list[ToolObservation],
        *,
        db=None,
        session_id: str | None = None,
        run_id: str | None = None,
        stream: bool = False,
        on_delta: Callable[[str], None] | None = None,
    ) -> PlannerStep | None:
        request = self._build_model_request(
            prompt,
            context,
            observations,
            db=db,
            session_id=session_id,
            run_id=run_id,
            stream=stream,
        )
        max_attempts = max(1, settings.agent_model_retries + 1)
        last_error: PlannerModelError | None = None
        self._last_attempt_count = 0
        for attempt in range(1, max_attempts + 1):
            self._last_attempt_count = attempt
            try:
                body = (
                    self._send_model_request_stream(request, on_delta=on_delta)
                    if stream
                    else self._send_model_request(request)
                )
                self._record_prompt_cache_response(
                    db,
                    request=request,
                    body=body,
                    session_id=session_id,
                    run_id=run_id,
                )
                value = self._extract_action_payload(body)
                return self.validate_action_payload(value)
            except PlannerValidationError as exc:
                last_error = PlannerModelError(
                    PlannerModelErrorKind.SCHEMA,
                    str(exc),
                    retryable=False,
                )
            except json.JSONDecodeError as exc:
                last_error = PlannerModelError(
                    PlannerModelErrorKind.JSON,
                    str(exc),
                    retryable=False,
                )
            except TimeoutError as exc:
                last_error = PlannerModelError(
                    PlannerModelErrorKind.TIMEOUT,
                    str(exc),
                    retryable=True,
                )
            except urllib.error.HTTPError as exc:
                last_error = PlannerModelError(
                    PlannerModelErrorKind.HTTP,
                    f"HTTP {exc.code}",
                    retryable=exc.code in {429, 500, 502, 503, 504},
                )
            except urllib.error.URLError as exc:
                last_error = PlannerModelError(
                    PlannerModelErrorKind.NETWORK,
                    str(exc.reason),
                    retryable=True,
                )
            except (KeyError, TypeError) as exc:
                last_error = PlannerModelError(
                    PlannerModelErrorKind.UNKNOWN,
                    str(exc),
                    retryable=False,
                )

            logger.warning(
                "planner_model_attempt_failed attempt=%s/%s kind=%s retryable=%s reason=%s",
                attempt,
                max_attempts,
                last_error.kind if last_error else "unknown",
                last_error.retryable if last_error else False,
                last_error.message if last_error else "",
            )
            if not last_error or not last_error.retryable or attempt >= max_attempts:
                break
            time.sleep(min(0.2 * attempt, 1.0))

        return None

    def _build_model_request(
        self,
        prompt: str,
        context: AgentContext,
        observations: list[ToolObservation],
        *,
        db=None,
        session_id: str | None = None,
        run_id: str | None = None,
        stream: bool = False,
    ) -> urllib.request.Request:
        endpoint = settings.agent_model_base.rstrip("/") + "/chat/completions"
        tool_catalog = self.tools.list_tools()
        tool_descriptions = json.dumps(tool_catalog, ensure_ascii=False)
        openai_tools = self._openai_tools(tool_catalog)
        observation_text = self._observation_text(observations)
        cache_plan = runtime_services.prompt_cache.build_planner_prompt(
            model=settings.agent_model_name,
            tool_descriptions=tool_descriptions,
            context_lines=context.prompt_lines,
            observation_text=observation_text,
            prompt=prompt,
            session_id=session_id,
            run_id=run_id,
        )
        cache_plan = replace(
            cache_plan,
            system_prompt=apply_planner_tool_use_policy(cache_plan.system_prompt),
        )
        cache_plan = runtime_services.prompt_cache.record_request(
            db,
            plan=cache_plan,
            session_id=session_id,
            run_id=run_id,
            model=settings.agent_model_name,
            tool_descriptions=tool_descriptions,
        )
        payload = {
            "model": settings.agent_model_name,
            "messages": [
                {"role": "system", "content": cache_plan.system_prompt},
                {"role": "user", "content": cache_plan.user_prompt},
            ],
            "temperature": 0.2,
            "response_format": {"type": "json_object"},
        }
        if openai_tools:
            payload["tools"] = openai_tools
            payload["tool_choice"] = "auto"
        if stream:
            payload["stream"] = True
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {settings.agent_model_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        request.add_header("X-CodeAgent-Prompt-Cache-Key", cache_plan.cache_key)
        request.add_header("X-CodeAgent-Prompt-Prefix-Hash", cache_plan.prefix_hash)
        request.add_header("X-CodeAgent-Prompt-Dynamic-Hash", cache_plan.dynamic_hash)
        request.add_header("X-CodeAgent-Prompt-Expected-Hit", str(cache_plan.expected_hit))
        request.codeagent_prompt_cache_plan = cache_plan  # type: ignore[attr-defined]
        return request

    def build_model_request_preview(
        self,
        prompt: str,
        *,
        context: AgentContext,
        observations: list[ToolObservation] | None = None,
        session_id: str | None = None,
        run_id: str | None = None,
    ) -> dict[str, Any]:
        """Build the planner request content for model_before observability.

        The real model request is still created by ``_build_model_request``.
        This preview uses the same prompt construction but intentionally avoids
        recording prompt-cache state so observability has no side effects.
        """
        observations = observations or []
        tool_catalog = self.tools.list_tools()
        tool_descriptions = json.dumps(tool_catalog, ensure_ascii=False)
        observation_text = self._observation_text(observations)
        context_lines = context.prompt_lines
        dynamic_context = "\n".join(context_lines[-12:])
        cache_plan = runtime_services.prompt_cache.build_planner_prompt(
            model=settings.agent_model_name,
            tool_descriptions=tool_descriptions,
            context_lines=context_lines,
            observation_text=observation_text,
            prompt=prompt,
            session_id=session_id,
            run_id=run_id,
        )
        system_prompt = apply_planner_tool_use_policy(cache_plan.system_prompt)
        context_token_estimate = estimate_tokens(cache_plan.user_prompt)
        system_token_estimate = estimate_tokens(system_prompt)
        tools_preview = self._tools_preview(tool_catalog)
        context_sections = self._context_window_sections(
            context=context,
            fallback_content=dynamic_context,
        )
        if observation_text:
            context_sections.append(
                self._planner_section(
                    key="tool_observations",
                    title="已有工具观察",
                    source_type="tool_observation",
                    content=observation_text,
                )
            )
        context_sections.append(
            self._planner_section(
                key="latest_user_request",
                title="用户最新需求",
                source_type="user_input",
                content=prompt,
            )
        )
        return {
            "system": {
                "content": system_prompt,
                "token_estimate": system_token_estimate,
            },
            "tools": tools_preview,
            "context_window": {
                "token_estimate": context_token_estimate,
                "message_role": "user",
                "sections": context_sections,
            },
            "memory": self._memory_preview(context_sections, context=context),
            "skills": self._skills_preview(tool_catalog, observations=observations),
            "total_token_estimate": system_token_estimate + context_token_estimate,
        }

    def _context_window_sections(
        self,
        *,
        context: AgentContext,
        fallback_content: str,
    ) -> list[dict[str, Any]]:
        context_window = getattr(context, "context_window", {}) or {}
        raw_sections = context_window.get("sections") or context_window.get("context_sections")
        if isinstance(raw_sections, list) and raw_sections:
            return [
                self._normalize_planner_section(section)
                for section in raw_sections
                if isinstance(section, dict)
            ]
        return [
            self._planner_section(
                key="rendered_context",
                title="后端构建的上下文",
                source_type="context_builder",
                content=fallback_content,
            )
        ]

    @staticmethod
    def _normalize_planner_section(section: dict[str, Any]) -> dict[str, Any]:
        content = str(section.get("content") or section.get("preview") or "")
        visible_content = AgentPlanner._short_preview(content, 600)
        truncated = bool(section.get("truncated", False)) or len(content) > 600
        token_estimate = section.get("token_estimate")
        try:
            token_value = int(token_estimate)
        except (TypeError, ValueError):
            token_value = estimate_tokens(content)
        preview = AgentPlanner._short_preview(section.get("preview") or visible_content, 600)
        summary = AgentPlanner._short_preview(
            section.get("summary") or section.get("preview") or visible_content,
            600,
        )
        return {
            "key": str(section.get("key") or "context_section"),
            "title": str(section.get("title") or section.get("key") or "上下文片段"),
            "source_type": str(section.get("source_type") or section.get("source") or "context_builder"),
            **({"source_path": section["source_path"]} if section.get("source_path") else {}),
            "token_estimate": token_value,
            "content": visible_content,
            "preview": preview,
            "summary": summary,
            "truncated": truncated,
            "original_chars": int(section.get("original_chars") or len(content)),
        }

    @staticmethod
    def _observation_text(observations: list[ToolObservation]) -> str:
        return json.dumps(
            [
                {
                    "tool_call_id": item.tool_call_id,
                    "tool_name": item.tool_name,
                    "tool_input": item.tool_input,
                    "success": item.success,
                    "content": item.content[:4000],
                }
                for item in observations
            ],
            ensure_ascii=False,
        )

    @staticmethod
    def _planner_section(
        *,
        key: str,
        title: str,
        source_type: str,
        content: str,
        max_content_chars: int = 600,
    ) -> dict[str, Any]:
        original_chars = len(content)
        truncated = original_chars > max_content_chars
        visible_content = AgentPlanner._short_preview(content, max_content_chars)
        return {
            "key": key,
            "title": title,
            "source_type": source_type,
            "token_estimate": estimate_tokens(content),
            "content": visible_content,
            "preview": visible_content,
            "summary": visible_content,
            "truncated": truncated,
            "original_chars": original_chars,
        }

    def _send_model_request(self, request: urllib.request.Request) -> dict[str, Any]:
        with urllib.request.urlopen(
            request,
            timeout=settings.agent_model_timeout,
        ) as response:
            body = json.loads(response.read().decode("utf-8"))
        if not isinstance(body, dict):
            raise PlannerValidationError("model response must be a JSON object")
        return body

    def _send_model_request_stream(
        self,
        request: urllib.request.Request,
        *,
        on_delta: Callable[[str], None] | None = None,
    ) -> dict[str, Any]:
        content_parts: list[str] = []
        extractor = StreamingPlannerContentExtractor(on_delta)
        streamed_tool_calls: dict[int, dict[str, Any]] = {}
        finish_reason = None
        usage = None
        with urllib.request.urlopen(
            request,
            timeout=settings.agent_model_timeout,
        ) as response:
            for raw_line in response:
                line = raw_line.decode("utf-8", errors="replace").strip()
                if not line or line.startswith(":"):
                    continue
                if not line.startswith("data:"):
                    continue
                data = line.removeprefix("data:").strip()
                if data == "[DONE]":
                    break
                chunk = json.loads(data)
                if not isinstance(chunk, dict):
                    continue
                usage = chunk.get("usage") or usage
                choices = chunk.get("choices")
                if not isinstance(choices, list) or not choices:
                    continue
                choice = choices[0]
                if not isinstance(choice, dict):
                    continue
                finish_reason = choice.get("finish_reason") or finish_reason
                delta = choice.get("delta")
                if not isinstance(delta, dict):
                    continue
                content_delta = delta.get("content")
                if isinstance(content_delta, str) and content_delta:
                    content_parts.append(content_delta)
                    extractor.feed(content_delta)
                raw_tool_calls = delta.get("tool_calls")
                if isinstance(raw_tool_calls, list):
                    self._merge_stream_tool_call_deltas(streamed_tool_calls, raw_tool_calls)

        content = "".join(content_parts)
        tool_calls = self._streamed_tool_calls(streamed_tool_calls)
        if not content and not tool_calls:
            raise PlannerValidationError("streaming model response did not include content")
        message: dict[str, Any] = {"content": content}
        if tool_calls:
            message["tool_calls"] = tool_calls
        body: dict[str, Any] = {
            "choices": [
                {
                    "message": message,
                    "finish_reason": finish_reason,
                }
            ]
        }
        if usage:
            body["usage"] = usage
        return body

    @staticmethod
    def _merge_stream_tool_call_deltas(
        calls: dict[int, dict[str, Any]],
        raw_tool_calls: list[Any],
    ) -> None:
        for item in raw_tool_calls:
            if not isinstance(item, dict):
                continue
            index_value = item.get("index")
            try:
                index = int(index_value)
            except (TypeError, ValueError):
                index = len(calls)
            current = calls.setdefault(
                index,
                {
                    "id": "",
                    "type": item.get("type") or "function",
                    "function": {"name": "", "arguments": ""},
                },
            )
            if item.get("id"):
                current["id"] = str(item["id"])
            if item.get("type"):
                current["type"] = item.get("type")
            function = item.get("function")
            if isinstance(function, dict):
                current_function = current.setdefault("function", {"name": "", "arguments": ""})
                if function.get("name"):
                    current_function["name"] = str(current_function.get("name") or "") + str(
                        function["name"]
                    )
                if function.get("arguments"):
                    current_function["arguments"] = str(
                        current_function.get("arguments") or ""
                    ) + str(function["arguments"])

    @staticmethod
    def _streamed_tool_calls(calls: dict[int, dict[str, Any]]) -> list[dict[str, Any]]:
        output: list[dict[str, Any]] = []
        for index in sorted(calls):
            item = calls[index]
            function = item.get("function")
            if not isinstance(function, dict) or not function.get("name"):
                continue
            output.append(
                {
                    "id": item.get("id") or f"call_{index}",
                    "type": item.get("type") or "function",
                    "function": {
                        "name": function.get("name"),
                        "arguments": function.get("arguments") or "{}",
                    },
                }
            )
        return output

    @staticmethod
    def _record_prompt_cache_response(
        db,
        *,
        request: urllib.request.Request,
        body: dict[str, Any],
        session_id: str | None,
        run_id: str | None,
    ) -> None:
        plan = getattr(request, "codeagent_prompt_cache_plan", None)
        if not isinstance(plan, PromptCachePlan):
            plan = PromptCachePlan(
                system_prompt="",
                user_prompt="",
                prefix_hash=request.get_header("X-CodeAgent-Prompt-Prefix-Hash") or "",
                dynamic_hash=request.get_header("X-CodeAgent-Prompt-Dynamic-Hash") or "",
                cache_key=request.get_header("X-CodeAgent-Prompt-Cache-Key") or "",
                expected_hit=(request.get_header("X-CodeAgent-Prompt-Expected-Hit") == "True"),
                break_reasons=[],
            )
        runtime_services.prompt_cache.record_response(
            db,
            plan=plan,
            session_id=session_id,
            run_id=run_id,
            model=settings.agent_model_name,
            response_body=body,
        )

    def _extract_action_payload(self, body: dict[str, Any]) -> dict[str, Any]:
        message = body["choices"][0]["message"]
        native_tool_calls = self._extract_native_tool_calls(message)
        if native_tool_calls:
            return {
                "kind": "tool",
                "content": str(message.get("content") or "调用工具。").strip() or "调用工具。",
                "tool_calls": native_tool_calls,
            }
        content = message["content"]
        value = json.loads(content)
        if not isinstance(value, dict):
            raise PlannerValidationError("planner content must be a JSON object")
        return value

    def _extract_native_tool_calls(self, message: dict[str, Any]) -> list[dict[str, Any]]:
        raw_calls = message.get("tool_calls")
        if not isinstance(raw_calls, list):
            return []
        parsed: list[dict[str, Any]] = []
        for item in raw_calls:
            if not isinstance(item, dict):
                continue
            function = item.get("function")
            if not isinstance(function, dict):
                continue
            name = str(function.get("name") or "").strip()
            if not name:
                continue
            arguments = function.get("arguments")
            tool_input: dict[str, Any] = {}
            if isinstance(arguments, str) and arguments.strip():
                try:
                    decoded = json.loads(arguments)
                except json.JSONDecodeError as exc:
                    raise PlannerValidationError(
                        f"tool call arguments must be valid JSON: {name}"
                    ) from exc
                if not isinstance(decoded, dict):
                    raise PlannerValidationError(
                        f"tool call arguments must be a JSON object: {name}"
                    )
                tool_input = decoded
            elif isinstance(arguments, dict):
                tool_input = arguments
            parsed.append(
                {
                    "id": str(item.get("id") or "").strip(),
                    "name": name,
                    "input": tool_input,
                }
            )
        return parsed

    def validate_action_payload(self, value: Any) -> PlannerStep:
        if not isinstance(value, dict):
            raise PlannerValidationError("planner payload must be a JSON object")

        kind = self._parse_kind(value.get("kind"))
        content = str(value.get("content") or "").strip() or "已完成分析。"
        plan_value = value.get("plan")
        plan = [str(item) for item in plan_value] if isinstance(plan_value, list) else []

        tool_calls = self._parse_tool_calls(value)
        if kind == PlannerActionKind.TOOL and not tool_calls:
            raise PlannerValidationError("tool action requires tool_calls")
        if kind != PlannerActionKind.TOOL:
            tool_calls = []

        return PlannerStep(
            kind=kind,
            content=content,
            tool_calls=tool_calls,
            plan=plan,
        )

    def _parse_tool_calls(self, value: dict[str, Any]) -> list[ToolCallRequest]:
        raw_calls = value.get("tool_calls")
        calls = raw_calls if isinstance(raw_calls, list) else []

        parsed: list[ToolCallRequest] = []
        for item in calls:
            if not isinstance(item, dict):
                raise PlannerValidationError("tool call must be a JSON object")
            tool_name = str(item.get("name") or "").strip()
            if not tool_name:
                raise PlannerValidationError("tool call requires name")
            if not self.tools.has_tool(tool_name):
                raise PlannerValidationError(f"unknown tool: {tool_name}")
            tool_input_value = item.get("input")
            tool_input = tool_input_value if isinstance(tool_input_value, dict) else {}
            tool_call_id = str(item.get("id") or "").strip()
            parsed.append(
                ToolCallRequest(
                    id=tool_call_id or ToolCallRequest.create(tool_name, tool_input).id,
                    name=tool_name,
                    input=tool_input,
                )
            )
        return parsed

    @staticmethod
    def _parse_kind(value: Any) -> PlannerActionKind:
        if value == "tool":
            return PlannerActionKind.TOOL
        if value == "done":
            return PlannerActionKind.DONE
        if value in {"reply", None}:
            return PlannerActionKind.REPLY
        raise PlannerValidationError(f"invalid planner kind: {value}")

    @staticmethod
    def _openai_tools(tool_catalog: list[dict[str, Any]]) -> list[dict[str, Any]]:
        openai_tools: list[dict[str, Any]] = []
        for item in tool_catalog:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            schema = item.get("input_schema")
            parameters = schema if isinstance(schema, dict) else {"type": "object"}
            openai_tools.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": str(item.get("description") or ""),
                        "parameters": parameters,
                    },
                }
            )
        return openai_tools

    @staticmethod
    def _tools_preview(tool_catalog: list[dict[str, Any]]) -> dict[str, Any]:
        items: list[dict[str, Any]] = []
        for item in tool_catalog:
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or "").strip()
            if not name:
                continue
            items.append(
                {
                    "name": name,
                    "description": AgentPlanner._short_preview(item.get("description"), 180),
                    "permission": item.get("permission"),
                    "required_permission": item.get("required_permission"),
                    "is_read_only": bool(item.get("is_read_only")),
                    "mutates_workspace": bool(item.get("mutates_workspace")),
                    "is_destructive": bool(item.get("is_destructive")),
                    "source": item.get("source"),
                    "aliases": item.get("aliases") if isinstance(item.get("aliases"), list) else [],
                }
            )
        visible_items = items[:30]
        if len(items) > len(visible_items):
            visible_items.append({"_truncated_items": len(items) - len(visible_items)})
        return {
            "count": len(items),
            "items": visible_items,
            "schema_location": "model_request.tools",
            "system_prompt_embeds_full_schema": False,
        }

    @staticmethod
    def _memory_preview(
        context_sections: list[dict[str, Any]],
        *,
        context: AgentContext,
    ) -> dict[str, Any]:
        instruction_sections: list[dict[str, Any]] = []
        auto_memory_index: dict[str, Any] | None = None
        injected_auto_memory_files: list[dict[str, Any]] = []
        memory_policy: dict[str, Any] | None = None
        session_memory: dict[str, Any] | None = None
        candidate_files: list[str] = []
        injected_file_paths: list[str] = []
        context_window = getattr(context, "context_window", {}) or {}
        raw_candidates = context_window.get("candidate_memory_files")
        if isinstance(raw_candidates, list):
            candidate_files = [str(item) for item in raw_candidates]
        raw_injected = context_window.get("injected_memory_files")
        if isinstance(raw_injected, list):
            injected_file_paths = [str(item) for item in raw_injected if str(item).strip()]

        for section in context_sections:
            source_type = str(section.get("source_type") or "")
            key = str(section.get("key") or "")
            source_path = str(section.get("source_path") or "")
            item = {
                "key": key,
                "title": section.get("title"),
                "source_type": source_type,
                "source_path": section.get("source_path"),
                "token_estimate": section.get("token_estimate"),
                "summary": AgentPlanner._short_preview(
                    section.get("summary") or section.get("preview") or section.get("content")
                ),
            }
            if source_type in {"instruction_memory", "project_instruction", "claude_md"} or (
                source_path.endswith("CLAUDE.md") or "/.claude/rules/" in source_path.replace("\\", "/")
            ):
                instruction_sections.append(item)
            elif source_type == "memory_policy" or key == "memory_policy":
                memory_policy = item
            elif source_type in {"memory_index", "auto_memory_index"} or key == "memory_index":
                auto_memory_index = {
                    **item,
                    "is_index": True,
                    "body_policy": "short_index_only",
                    "description": "MEMORY.md 是自动长期记忆短索引，不是完整正文。",
                }
            elif source_type in {"injected_memory_file", "auto_memory_file"} or key.startswith(
                "injected_memory"
            ):
                injected_auto_memory_files.append(item)
            elif source_type == "session_memory" or key == "session_memory":
                session_memory = item

        selected_memory_files = AgentPlanner._selected_memory_file_previews(
            injected_file_paths,
            injected_auto_memory_files,
        )
        return {
            "instruction_memory": {
                "count": len(instruction_sections),
                "sections": instruction_sections,
            },
            "memory_policy": memory_policy,
            "auto_memory_index": auto_memory_index,
            "candidate_memory_files": candidate_files,
            "selected_memory_files": selected_memory_files,
            "injected_auto_memory_files": {
                "count": len(selected_memory_files),
                "section_count": len(injected_auto_memory_files),
                "file_count": len(selected_memory_files),
                "files": selected_memory_files,
                "sections": injected_auto_memory_files,
            },
            "session_memory": session_memory,
        }

    @staticmethod
    def _selected_memory_file_previews(
        injected_file_paths: list[str],
        injected_sections: list[dict[str, Any]],
    ) -> list[dict[str, Any]]:
        if injected_file_paths:
            return [
                AgentPlanner._memory_file_preview_from_path(path)
                for path in injected_file_paths
            ]
        return [
            AgentPlanner._memory_file_preview_from_path(
                str(section.get("source_path") or ""),
                section=section,
            )
            for section in injected_sections
        ]

    @staticmethod
    def _memory_file_preview_from_path(
        source_path: str,
        *,
        section: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        section = section or {}
        source_path = str(source_path or "").strip()
        memory_type = AgentPlanner._memory_type_from_path(source_path)
        return {
            "key": section.get("key") or "injected_memory_file",
            "title": section.get("title") or AgentPlanner._memory_title_from_path(source_path),
            "type": memory_type,
            "source_type": section.get("source_type") or "injected_memory_file",
            "source_path": source_path or None,
            "relative_path": AgentPlanner._relative_memory_path(source_path),
            "token_estimate": section.get("token_estimate"),
            "summary": AgentPlanner._single_line_preview(
                section.get("summary") or AgentPlanner._relative_memory_path(source_path) or source_path
            ),
        }

    @staticmethod
    def _memory_title_from_path(path: str) -> str:
        relative = AgentPlanner._relative_memory_path(path) or path
        filename = relative.replace("\\", "/").rsplit("/", 1)[-1]
        return filename or "命中的长期记忆正文"

    @staticmethod
    def _memory_type_from_path(path: str) -> str | None:
        normalized = str(path or "").replace("\\", "/")
        for memory_type in ("user", "feedback", "project", "reference"):
            if f"/{memory_type}/" in normalized or normalized.startswith(f"{memory_type}/"):
                return memory_type
        return None

    @staticmethod
    def _relative_memory_path(path: str) -> str | None:
        normalized = str(path or "").replace("\\", "/")
        marker = "/.codeagent/memory/"
        if marker in normalized:
            return normalized.split(marker, 1)[1]
        for memory_type in ("user", "feedback", "project", "reference"):
            marker = f"{memory_type}/"
            index = normalized.find(marker)
            if index >= 0:
                return normalized[index:]
        return normalized or None

    @staticmethod
    def _skills_preview(
        tool_catalog: list[dict[str, Any]],
        *,
        observations: list[ToolObservation],
    ) -> dict[str, Any]:
        skill_tools = [
            {
                "name": str(item.get("name") or ""),
                "description": str(item.get("description") or ""),
            }
            for item in tool_catalog
            if isinstance(item, dict)
            and str(item.get("name") or "") in {"skill", "discover_skills"}
        ]
        loaded_skills: list[dict[str, Any]] = []
        for observation in observations:
            if observation.tool_name != "skill" or not observation.success:
                continue
            loaded_skills.append(
                {
                    "tool_call_id": observation.tool_call_id,
                    "skill": observation.tool_input.get("skill"),
                    "summary": observation.content[:500],
                    "full_content_location": "tool_observation",
                }
            )
        return {
            "discovery_policy": "lightweight_list_only",
            "content_policy": "SKILL.md full content appears only after skill tool invocation",
            "discovered_skill_tools": skill_tools,
            "loaded_skills": loaded_skills,
        }

    @staticmethod
    def _short_preview(value: Any, limit: int = 700) -> str:
        text = str(value or "")
        if len(text) <= limit:
            return text
        return text[:limit] + f"\n...[truncated {len(text) - limit} chars]"

    @staticmethod
    def _single_line_preview(value: Any, limit: int = 700) -> str:
        text = " ".join(str(value or "").split())
        if len(text) <= limit:
            return text
        return text[:limit] + f"...[truncated {len(text) - limit} chars]"


agent_planner = AgentPlanner()

