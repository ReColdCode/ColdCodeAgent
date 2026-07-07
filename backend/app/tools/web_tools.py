from __future__ import annotations

import html.parser
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any

from app.core.config import settings
from app.models.tool import ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, json_schema


class WebFetchTool(Tool):
    definition = ToolDefinition(
        name="web_fetch",
        description="Fetch a URL and return readable text content.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "url": {"type": "string", "format": "uri"},
                    "prompt": {"type": "string"},
                    "timeout_seconds": {"type": "integer", "minimum": 1},
                },
                required=["url"],
            )
        ),
        source="web",
        permission="network",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        should_defer=True,
        max_result_size_chars=100_000,
        search_hint="fetch url web page http html markdown",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        url = str(tool_input["url"])
        parsed = urllib.parse.urlparse(url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            return ToolResult(
                success=False,
                content=f"Invalid URL: {url}",
                payload={"url": url},
                error="invalid_url",
            )
        started = time.perf_counter()
        timeout_seconds = int(tool_input.get("timeout_seconds") or 20)
        request = urllib.request.Request(
            url,
            headers={"User-Agent": "CodeAgent-WebFetch/0.1"},
            method="GET",
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout_seconds) as response:
                raw = response.read(1_000_000)
                code = response.status
                code_text = response.reason
                content_type = response.headers.get("content-type", "")
                final_url = response.geturl()
        except urllib.error.HTTPError as exc:
            return ToolResult(
                success=False,
                content=f"HTTP {exc.code}: {exc.reason}",
                payload={"url": url, "code": exc.code, "code_text": exc.reason},
                error="http_error",
            )
        except urllib.error.URLError as exc:
            return ToolResult(
                success=False,
                content=f"URL fetch failed: {exc.reason}",
                payload={"url": url},
                error="network_error",
            )

        text = raw.decode(_charset_from_content_type(content_type), errors="replace")
        readable = _html_to_text(text) if "html" in content_type.lower() else text
        readable = readable[:100_000]
        return ToolResult(
            success=True,
            content=readable,
            payload={
                "url": url,
                "final_url": final_url,
                "bytes": len(raw),
                "code": code,
                "code_text": code_text,
                "content_type": content_type,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "prompt": tool_input.get("prompt"),
                "tool_name": self.name,
            },
        )


class WebSearchTool(Tool):
    definition = ToolDefinition(
        name="web_search",
        description="Search the web through a configured search endpoint.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "query": {"type": "string"},
                    "allowed_domains": {"type": "array", "items": {"type": "string"}},
                    "blocked_domains": {"type": "array", "items": {"type": "string"}},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 20},
                    "search_depth": {"type": "string", "enum": ["basic", "advanced"]},
                },
                required=["query"],
            )
        ),
        source="web",
        permission="network",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        should_defer=True,
        max_result_size_chars=100_000,
        search_hint="search web current information urls",
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        query = str(tool_input["query"]).strip()
        if len(query) < 2:
            return ToolResult(
                success=False,
                content="query must contain at least 2 characters",
                payload={"query": query},
                error="invalid_query",
            )
        provider = _search_provider()
        if provider == "tavily":
            return _execute_tavily_search(query, tool_input, self.name)
        if provider != "endpoint":
            summary = f"Unsupported web_search provider: {provider}"
            return ToolResult(
                success=False,
                content=summary,
                payload={
                    "query": query,
                    "provider": provider,
                    "summary": summary,
                    "error_code": "unsupported_search_provider",
                    "tool_name": self.name,
                },
                error="unsupported_search_provider",
            )
        endpoint = _search_endpoint()
        if not endpoint:
            summary = "web_search endpoint is not configured"
            return ToolResult(
                success=False,
                content=summary,
                payload={
                    "query": query,
                    "summary": summary,
                    "error_code": "search_endpoint_not_configured",
                    "missing_env": "CODEAGENT_WEB_SEARCH_ENDPOINT",
                    "provider": "endpoint",
                    "configured": False,
                    "tool_name": self.name,
                },
                error="search_endpoint_not_configured",
            )
        url = endpoint + ("&" if "?" in endpoint else "?") + urllib.parse.urlencode({"q": query})
        result = WebFetchTool().execute({"url": url, "timeout_seconds": 20}, context)
        if not result.success:
            return result
        try:
            data = json.loads(result.content)
        except json.JSONDecodeError:
            summary = "Search endpoint did not return JSON."
            return ToolResult(
                success=False,
                content=summary,
                payload={
                    "query": query,
                    "url": url,
                    "summary": summary,
                    "error_code": "invalid_search_response",
                    "tool_name": self.name,
                },
                error="invalid_search_response",
            )
        results = data.get("results") if isinstance(data, dict) else data
        if not isinstance(results, list):
            results = []
        filtered = _filter_results(results, tool_input)
        return _web_search_success_result(
            query=query,
            results=filtered,
            provider="endpoint",
            endpoint=endpoint,
            tool_name=self.name,
        )


class _TextExtractor(html.parser.HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.parts: list[str] = []

    def handle_data(self, data: str) -> None:
        text = data.strip()
        if text:
            self.parts.append(text)


def _html_to_text(value: str) -> str:
    parser = _TextExtractor()
    parser.feed(value)
    return "\n".join(parser.parts)


def _charset_from_content_type(value: str) -> str:
    for part in value.split(";"):
        part = part.strip()
        if part.lower().startswith("charset="):
            return part.split("=", 1)[1] or "utf-8"
    return "utf-8"


def _search_endpoint() -> str | None:
    import os

    return (os.environ.get("CODEAGENT_WEB_SEARCH_ENDPOINT") or settings.web_search_endpoint).strip()


def _search_provider() -> str:
    import os

    return (
        os.environ.get("CODEAGENT_WEB_SEARCH_PROVIDER")
        or settings.web_search_provider
        or "endpoint"
    ).strip().lower()


def _tavily_api_key() -> str:
    import os

    return (os.environ.get("CODEAGENT_TAVILY_API_KEY") or settings.tavily_api_key).strip()


def _tavily_search_endpoint() -> str:
    import os

    return (
        os.environ.get("CODEAGENT_TAVILY_SEARCH_ENDPOINT")
        or settings.tavily_search_endpoint
    ).strip()


def _tavily_search_depth(tool_input: dict[str, Any]) -> str:
    import os

    value = (
        str(tool_input.get("search_depth") or "")
        or os.environ.get("CODEAGENT_TAVILY_SEARCH_DEPTH")
        or settings.tavily_search_depth
        or "basic"
    ).strip()
    return value if value in {"basic", "advanced"} else "basic"


def _tavily_max_results(tool_input: dict[str, Any]) -> int:
    import os

    raw = tool_input.get("max_results") or os.environ.get("CODEAGENT_TAVILY_MAX_RESULTS")
    value = int(raw or settings.tavily_max_results or 5)
    return max(1, min(value, 20))


def _execute_tavily_search(
    query: str,
    tool_input: dict[str, Any],
    tool_name: str,
) -> ToolResult:
    api_key = _tavily_api_key()
    if not api_key:
        summary = "Tavily API key is not configured"
        return ToolResult(
            success=False,
            content=summary,
            payload={
                "query": query,
                "provider": "tavily",
                "summary": summary,
                "error_code": "tavily_api_key_not_configured",
                "missing_env": "CODEAGENT_TAVILY_API_KEY",
                "configured": False,
                "tool_name": tool_name,
            },
            error="tavily_api_key_not_configured",
        )
    endpoint = _tavily_search_endpoint()
    body = {
        "query": query,
        "search_depth": _tavily_search_depth(tool_input),
        "max_results": _tavily_max_results(tool_input),
    }
    allowed_domains = [str(item) for item in tool_input.get("allowed_domains") or []]
    blocked_domains = [str(item) for item in tool_input.get("blocked_domains") or []]
    if allowed_domains:
        body["include_domains"] = allowed_domains
    if blocked_domains:
        body["exclude_domains"] = blocked_domains
    request = urllib.request.Request(
        endpoint,
        data=json.dumps(body).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "User-Agent": "CodeAgent-WebSearch/0.1",
        },
        method="POST",
    )
    started = time.perf_counter()
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            raw = response.read(2_000_000)
            status_code = response.status
    except urllib.error.HTTPError as exc:
        detail = exc.read(50_000).decode("utf-8", errors="replace")
        summary = f"Tavily search failed with HTTP {exc.code}"
        return ToolResult(
            success=False,
            content=summary,
            raw_content=detail,
            payload={
                "query": query,
                "provider": "tavily",
                "endpoint": endpoint,
                "summary": summary,
                "error_code": "tavily_http_error",
                "status_code": exc.code,
                "configured": True,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "tool_name": tool_name,
            },
            error="tavily_http_error",
        )
    except urllib.error.URLError as exc:
        summary = f"Tavily search request failed: {exc.reason}"
        return ToolResult(
            success=False,
            content=summary,
            payload={
                "query": query,
                "provider": "tavily",
                "endpoint": endpoint,
                "summary": summary,
                "error_code": "tavily_network_error",
                "configured": True,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "tool_name": tool_name,
            },
            error="tavily_network_error",
        )
    try:
        data = json.loads(raw.decode("utf-8", errors="replace"))
    except json.JSONDecodeError:
        summary = "Tavily search did not return JSON."
        return ToolResult(
            success=False,
            content=summary,
            raw_content=raw.decode("utf-8", errors="replace"),
            payload={
                "query": query,
                "provider": "tavily",
                "endpoint": endpoint,
                "summary": summary,
                "error_code": "invalid_tavily_response",
                "status_code": status_code,
                "configured": True,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "tool_name": tool_name,
            },
            error="invalid_tavily_response",
        )
    results = _normalize_tavily_results(data)
    filtered = _filter_results(results, tool_input)
    result = _web_search_success_result(
        query=query,
        results=filtered,
        provider="tavily",
        endpoint=endpoint,
        tool_name=tool_name,
        extra={
            "answer": data.get("answer") if isinstance(data, dict) else None,
            "response_time": data.get("response_time") if isinstance(data, dict) else None,
            "status_code": status_code,
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
            "search_depth": body["search_depth"],
            "max_results": body["max_results"],
        },
    )
    result.raw_content = json.dumps(data, ensure_ascii=False, indent=2)
    return result


def _normalize_tavily_results(data: Any) -> list[dict[str, Any]]:
    raw_results = data.get("results") if isinstance(data, dict) else []
    if not isinstance(raw_results, list):
        return []
    normalized: list[dict[str, Any]] = []
    for item in raw_results:
        if not isinstance(item, dict):
            continue
        normalized.append(
            {
                "title": item.get("title") or item.get("url") or "result",
                "url": item.get("url") or "",
                "snippet": item.get("content") or item.get("snippet") or "",
                "content": item.get("content") or item.get("snippet") or "",
                "score": item.get("score"),
                "raw_content": item.get("raw_content"),
            }
        )
    return normalized


def _web_search_success_result(
    *,
    query: str,
    results: list[dict[str, Any]],
    provider: str,
    endpoint: str,
    tool_name: str,
    extra: dict[str, Any] | None = None,
) -> ToolResult:
    content = "\n".join(
        f"- {item.get('title', item.get('url', 'result'))}: {item.get('url', '')}"
        for item in results
        if isinstance(item, dict)
    )
    payload = {
        "query": query,
        "results": results,
        "count": len(results),
        "provider": provider,
        "endpoint": endpoint,
        "configured": True,
        "summary": f"web_search returned {len(results)} result(s) for: {query}",
        "tool_name": tool_name,
    }
    if extra:
        payload.update({key: value for key, value in extra.items() if value is not None})
    return ToolResult(
        success=True,
        content=content if content else "(no results)",
        payload=payload,
    )


def _filter_results(results: list[Any], tool_input: dict[str, Any]) -> list[dict[str, Any]]:
    allowed = {str(item).lower() for item in tool_input.get("allowed_domains") or []}
    blocked = {str(item).lower() for item in tool_input.get("blocked_domains") or []}
    filtered: list[dict[str, Any]] = []
    for item in results:
        if not isinstance(item, dict):
            continue
        url = str(item.get("url") or "")
        hostname = urllib.parse.urlparse(url).hostname or ""
        lowered = hostname.lower()
        if allowed and lowered not in allowed:
            continue
        if blocked and lowered in blocked:
            continue
        filtered.append(item)
    return filtered
