from __future__ import annotations

import re
from dataclasses import dataclass

COMPACT_CONTINUATION_PREAMBLE = (
    "This session is being continued from a previous conversation that ran out of context. "
    "The summary below covers the earlier portion of the conversation."
)
COMPACT_RECENT_MESSAGES_NOTE = "Recent messages are preserved verbatim."
COMPACT_DIRECT_RESUME_INSTRUCTION = (
    "Continue the conversation from where it left off without asking the user any further "
    "questions. Resume directly - do not acknowledge the summary, do not recap what was "
    "happening, and do not preface with continuation text."
)
COMPACT_BOUNDARY_MARKER = "compact_boundary"
MICROCOMPACT_CLEARED_TOOL_RESULT = "[Old tool result content cleared]"
MEDIA_PLACEHOLDER = "[media removed before compaction]"
PERSISTED_OUTPUT_TAG = "<persisted-output>"
PERSISTED_OUTPUT_CLOSING_TAG = "</persisted-output>"

SUMMARY_SECTION_TITLES = (
    "Primary Request and Intent",
    "Key Technical Concepts",
    "Files and Code Sections",
    "Errors and Fixes",
    "Problem Solving",
    "All User Messages",
    "Pending Tasks",
    "Current Work",
    "Optional Next Step",
    "Skill Evidence",
)


@dataclass(frozen=True)
class CompactStrategyConfig:
    max_tool_result_chars: int = 1_200
    max_summary_item_chars: int = 260
    max_timeline_items: int = 12
    key_file_limit: int = 8
    pending_item_limit: int = 5
    ptl_retry_drop_fraction: float = 0.2
    max_compaction_retries: int = 3
    key_file_context_chars: int = 900


@dataclass(frozen=True)
class PersistedOutputReference:
    path: str | None
    preview: str
    original_size: str | None


def format_compact_summary(summary: str) -> str:
    formatted = re.sub(r"<analysis>[\s\S]*?</analysis>", "", summary)
    match = re.search(r"<summary>([\s\S]*?)</summary>", formatted)
    if match:
        formatted = formatted.replace(match.group(0), "Summary:\n" + match.group(1).strip())
    return collapse_blank_lines(formatted).strip()


def build_compact_continuation_message(
    summary: str,
    *,
    suppress_follow_up_questions: bool = True,
    recent_messages_preserved: bool = True,
    transcript_path: str | None = None,
) -> str:
    message = f"{COMPACT_CONTINUATION_PREAMBLE}\n\n{format_compact_summary(summary)}"
    if transcript_path:
        message += (
            "\n\nIf you need specific details from before compaction, read the full "
            f"transcript at: {transcript_path}"
        )
    if recent_messages_preserved:
        message += f"\n\n{COMPACT_RECENT_MESSAGES_NOTE}"
    if suppress_follow_up_questions:
        message += f"\n{COMPACT_DIRECT_RESUME_INSTRUCTION}"
    return message


def collapse_blank_lines(content: str) -> str:
    lines: list[str] = []
    previous_blank = False
    for line in content.splitlines():
        blank = not line.strip()
        if blank and previous_blank:
            continue
        lines.append(line.rstrip())
        previous_blank = blank
    return "\n".join(lines)


def truncate_text(content: str, max_chars: int) -> str:
    if len(content) <= max_chars:
        return content
    return content[: max(0, max_chars - 1)].rstrip() + "..."


def extract_file_candidates(content: str, *, limit: int = 8) -> list[str]:
    candidates: set[str] = set()
    pattern = (
        r"(?P<path>(?:[A-Za-z]:)?(?:[\\/]|\.{1,2}[\\/])?"
        r"[\w .@-]+(?:[\\/][\w .@-]+)+\.[A-Za-z0-9_+-]+)"
    )
    for match in re.finditer(pattern, content):
        value = match.group("path").strip(".,:;()[]{}\"'`<>")
        suffix = value.rsplit(".", 1)[-1].lower() if "." in value else ""
        if suffix in {"py", "ts", "tsx", "js", "jsx", "json", "md", "toml", "yaml", "yml", "rs"}:
            candidates.add(value)
    return sorted(candidates)[:limit]


def looks_like_pending_work(content: str) -> bool:
    lowered = content.lower()
    return any(
        marker in lowered
        for marker in (
            "todo",
            "pending",
            "next",
            "remaining",
            "follow up",
            "继续",
            "下一步",
            "待办",
            "未完成",
            "还需要",
        )
    )


def is_persisted_tool_output(content: str) -> bool:
    return content.lstrip().startswith(PERSISTED_OUTPUT_TAG)


def parse_persisted_tool_output(
    content: str,
    *,
    max_preview_lines: int = 8,
) -> PersistedOutputReference:
    lines = [line.rstrip() for line in content.splitlines()]
    path: str | None = None
    size: str | None = None
    preview: list[str] = []
    in_preview = False
    for line in lines:
        stripped = line.strip()
        if not stripped or stripped in {PERSISTED_OUTPUT_TAG, PERSISTED_OUTPUT_CLOSING_TAG}:
            continue
        size_match = re.search(r"Output too large \((.*?)\)", stripped)
        if size_match:
            size = size_match.group(1)
        path_match = re.search(r"Full output saved to:\s*(.*)$", stripped)
        if path_match:
            path = path_match.group(1).strip()
            continue
        if stripped.startswith("Preview "):
            in_preview = True
            continue
        if in_preview and len(preview) < max_preview_lines:
            preview.append(stripped)
    return PersistedOutputReference(path=path, preview="\n".join(preview), original_size=size)


def summarize_persisted_tool_output(content: str, *, max_preview_lines: int = 8) -> str:
    reference = parse_persisted_tool_output(content, max_preview_lines=max_preview_lines)
    summary = ["[Persisted tool output from B layer]"]
    if reference.original_size:
        summary.append(f"Original size: {reference.original_size}")
    if reference.path:
        summary.append(f"Full output saved to: {reference.path}")
    if reference.preview:
        summary.append("Preview excerpt:")
        summary.append(reference.preview)
    return "\n".join(summary)


def summarize_tool_result_by_type(content: str, *, max_chars: int = 260) -> str:
    lowered = content.lower()
    if is_persisted_tool_output(content):
        return summarize_persisted_tool_output(content)
    if _looks_like_search(lowered, "grep"):
        return _summarize_search_result(content, "grep_project", max_chars=max_chars)
    if _looks_like_search(lowered, "glob"):
        return _summarize_search_result(content, "glob_files", max_chars=max_chars)
    if "read_file" in lowered or "file content" in lowered or "文件内容" in content:
        return _summarize_read_file_result(content, max_chars=max_chars)
    if (
        "run_shell_command" in lowered
        or "exit_code" in lowered
        or "exit code" in lowered
        or content.lstrip().startswith("$ ")
    ):
        return _summarize_shell_result(content, max_chars=max_chars)
    if any(marker in lowered for marker in ("web_fetch", "web_search", "url:", "http://", "https://")):
        return _summarize_web_result(content, max_chars=max_chars)
    if any(marker in lowered for marker in ("mcp", "server=", "resource=")):
        return _summarize_mcp_result(content, max_chars=max_chars)
    if any(
        marker in lowered
        for marker in ("propose_file_edit", "write_file", "edit_file", "diff --git")
    ):
        files = extract_file_candidates(content, limit=5)
        changed_lines = len([line for line in content.splitlines() if line.startswith(("+", "-"))])
        return (
            f"file edit result; files={', '.join(files) or 'unknown'}; "
            f"changed_lines={changed_lines}; {truncate_text(content, max_chars)}"
        )
    return truncate_text(content, max_chars)


def build_key_file_context(
    items: list[str],
    *,
    limit: int = 8,
    max_chars: int = 900,
) -> str | None:
    joined = "\n".join(items)
    files = extract_file_candidates(joined, limit=limit)
    if not files:
        return None
    lines = ["关键文件上下文:"]
    for path in files:
        file_budget = max_chars // max(1, min(limit, len(files)))
        snippet = _nearest_file_snippet(joined, path, max_chars=file_budget)
        lines.append(f"- {path}: {snippet}")
    return truncate_text("\n".join(lines), max_chars)


def _looks_like_search(lowered: str, name: str) -> bool:
    return name in lowered or f"{name}_project" in lowered or f"{name}_files" in lowered


def _summarize_search_result(content: str, tool_name: str, *, max_chars: int) -> str:
    files = extract_file_candidates(content, limit=5)
    nonempty = [line for line in content.splitlines() if line.strip()]
    match_lines = [line for line in nonempty if ":" in line and any(file in line for file in files)]
    return (
        f"{tool_name} result; lines={len(nonempty)}; matches={len(match_lines)}; "
        f"files={', '.join(files) or 'not detected'}; "
        f"sample={truncate_text(' | '.join(match_lines[:3]) or content, max_chars)}"
    )


def _summarize_read_file_result(content: str, *, max_chars: int) -> str:
    files = extract_file_candidates(content, limit=3)
    nonempty = [line.strip() for line in content.splitlines() if line.strip()]
    important = [
        line
        for line in nonempty
        if any(
            marker in line
            for marker in ("class ", "def ", "async def ", "function ", "const ", "export ")
        )
    ][:5]
    sample = " | ".join(important or nonempty[:4])
    return (
        f"read_file result; files={', '.join(files) or 'unknown'}; "
        f"important_lines={truncate_text(sample, max_chars)}"
    )


def _summarize_shell_result(content: str, *, max_chars: int) -> str:
    lines = [line for line in content.splitlines() if line.strip()]
    command = next((line for line in lines if line.startswith("$ ")), "")
    exit_line = next(
        (
            line
            for line in reversed(lines)
            if "exit_code" in line.lower() or "exit code" in line.lower()
        ),
        "",
    )
    error_lines = [
        line
        for line in lines
        if any(
            marker in line.lower()
            for marker in ("error", "failed", "traceback", "失败", "错误")
        )
    ][:3]
    parts = ["shell result"]
    if command:
        parts.append(f"command={truncate_text(command, 80)}")
    if exit_line:
        parts.append(exit_line)
    if error_lines:
        parts.append("errors=" + " | ".join(truncate_text(line, 80) for line in error_lines))
    parts.append(truncate_text(content, max_chars))
    return "; ".join(parts)


def _summarize_web_result(content: str, *, max_chars: int) -> str:
    url = next(
        (line.strip() for line in content.splitlines() if "http://" in line or "https://" in line),
        "",
    )
    title = next(
        (line.strip() for line in content.splitlines() if line.lower().startswith("title")),
        "",
    )
    return f"web result; {title}; {url}; {truncate_text(content, max_chars)}"


def _summarize_mcp_result(content: str, *, max_chars: int) -> str:
    first_line = next((line.strip() for line in content.splitlines() if line.strip()), "")
    return f"mcp result; {truncate_text(first_line, 120)}; {truncate_text(content, max_chars)}"


def _nearest_file_snippet(content: str, path: str, *, max_chars: int) -> str:
    index = content.find(path)
    if index == -1:
        return "mentioned in compacted history"
    start = max(0, index - max_chars // 3)
    end = min(len(content), index + max_chars)
    return truncate_text(collapse_blank_lines(content[start:end]), max_chars)
