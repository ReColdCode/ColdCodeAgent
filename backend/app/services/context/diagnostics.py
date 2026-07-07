from __future__ import annotations

from typing import Any

from app.services.context.thresholds import ContextThresholdPolicy
from app.services.context.tokens import estimate_tokens

MAX_SECTION_CONTENT_CHARS = 2_000
MAX_SECTION_PREVIEW_CHARS = 2_000


def build_context_window_snapshot(
    context: Any,
    *,
    threshold_policy: ContextThresholdPolicy,
) -> dict[str, Any]:
    token_budget = int(getattr(getattr(context, "budget", None), "token_budget", 0) or 0)
    current_used = int(getattr(context, "token_estimate", 0) or 0)
    original_used = int(getattr(context, "original_token_estimate", current_used) or current_used)
    compacted = bool(getattr(context, "compacted", False))
    threshold_state = threshold_policy.calculate(
        token_usage=current_used,
        token_budget=token_budget or max(1, current_used),
    )
    remaining_tokens = max(
        0,
        threshold_state.effective_context_window
        - threshold_state.reserved_output_tokens
        - current_used,
    )
    sections = build_context_sections(context)
    light_sections = _lightweight_sections(sections)
    memory = getattr(context, "memory_context", None)
    return {
        "total_context_budget": token_budget,
        "effective_context_window": threshold_state.effective_context_window,
        "reserved_output_tokens": threshold_state.reserved_output_tokens,
        "auto_compact_buffer_tokens": threshold_state.auto_compact_buffer_tokens,
        "auto_compact_threshold": threshold_state.auto_compact_threshold,
        "threshold_basis": threshold_state.threshold_basis,
        "current_used_tokens": current_used,
        "current_usage_basis": _current_usage_basis(context, compacted),
        "used_before_compaction": original_used if compacted else None,
        "used_after_compaction": current_used if compacted else None,
        "remaining_tokens": remaining_tokens,
        "remaining_until_auto_compact": max(
            0,
            threshold_state.auto_compact_threshold - current_used,
        ),
        "context_rendered_messages": light_sections,
        "context_sections": light_sections,
        "sections": sections,
        "candidate_memory_files": list(getattr(memory, "candidate_memory_files", []) or []),
        "injected_memory_files": list(getattr(memory, "injected_memory_files", []) or []),
        "injected_file_count": len(getattr(memory, "injected_memory_files", []) or []),
        "context_strategy": _context_strategy_payload(context, threshold_state),
        "snip_result": _snip_result_payload(context),
        "microcompact_result": _microcompact_result_payload(context),
        **_post_compact_restore_payload(context),
    }


def build_context_window_snapshot_from_rendered_messages(
    messages: list[str],
    *,
    token_budget: int,
    threshold_policy: ContextThresholdPolicy,
    compacted: bool = False,
) -> dict[str, Any]:
    sections = [
        _rendered_message_payload(index=index, content=content)
        for index, content in enumerate(messages, start=1)
        if str(content).strip()
    ]
    current_used = sum(int(section.get("token_estimate") or 0) for section in sections)
    threshold_state = threshold_policy.calculate(
        token_usage=current_used,
        token_budget=token_budget or max(1, current_used),
    )
    remaining_tokens = max(
        0,
        threshold_state.effective_context_window
        - threshold_state.reserved_output_tokens
        - current_used,
    )
    light_sections = _lightweight_sections(sections)
    return {
        "total_context_budget": token_budget,
        "effective_context_window": threshold_state.effective_context_window,
        "reserved_output_tokens": threshold_state.reserved_output_tokens,
        "auto_compact_buffer_tokens": threshold_state.auto_compact_buffer_tokens,
        "auto_compact_threshold": threshold_state.auto_compact_threshold,
        "threshold_basis": threshold_state.threshold_basis,
        "current_used_tokens": current_used,
        "current_usage_basis": "compacted_context" if compacted else "full_context",
        "used_before_compaction": None,
        "used_after_compaction": current_used if compacted else None,
        "remaining_tokens": remaining_tokens,
        "remaining_until_auto_compact": max(
            0,
            threshold_state.auto_compact_threshold - current_used,
        ),
        "context_rendered_messages": light_sections,
        "context_sections": light_sections,
        "sections": sections,
    }


def _current_usage_basis(context: Any, compacted: bool) -> str:
    strategy = getattr(context, "context_strategy", None)
    mode = getattr(strategy, "mode", None)
    if compacted:
        return "auto_compacted_api_view"
    if mode == "microcompact":
        return "microcompacted_api_view"
    if mode == "snip":
        return "snipped_api_view"
    return "full_context"


def _context_strategy_payload(context: Any, threshold_state: Any) -> dict[str, Any]:
    strategy = getattr(context, "context_strategy", None)
    if strategy is None:
        return {
            "mode": "normal",
            "trigger_reason": "normal",
            "reserved_output_tokens": threshold_state.reserved_output_tokens,
            "auto_compact_buffer_tokens": threshold_state.auto_compact_buffer_tokens,
            "auto_compact_threshold": threshold_state.auto_compact_threshold,
            "threshold_basis": threshold_state.threshold_basis,
        }
    payload = dict(getattr(strategy, "__dict__", {}) or {})
    payload.setdefault("reserved_output_tokens", threshold_state.reserved_output_tokens)
    payload.setdefault("auto_compact_buffer_tokens", threshold_state.auto_compact_buffer_tokens)
    payload.setdefault("auto_compact_threshold", threshold_state.auto_compact_threshold)
    payload.setdefault("threshold_basis", threshold_state.threshold_basis)
    return payload


def _snip_result_payload(context: Any) -> dict[str, Any]:
    result = getattr(context, "snip_result", None)
    return dict(getattr(result, "__dict__", {}) or {"applied": False})


def _microcompact_result_payload(context: Any) -> dict[str, Any]:
    result = getattr(context, "microcompact_result", None)
    return dict(getattr(result, "__dict__", {}) or {"applied": False})


def _post_compact_restore_payload(context: Any) -> dict[str, Any]:
    compact_result = getattr(context, "compact_result", None)
    diagnostics = getattr(compact_result, "diagnostics", None)
    if isinstance(diagnostics, dict) and isinstance(
        diagnostics.get("post_compact_restore"),
        dict,
    ):
        return {"post_compact_restore": diagnostics["post_compact_restore"]}
    strategy = getattr(context, "context_strategy", None)
    strategy_diagnostics = getattr(strategy, "diagnostics", None)
    if isinstance(strategy_diagnostics, dict) and isinstance(
        strategy_diagnostics.get("post_compact_restore"),
        dict,
    ):
        return {"post_compact_restore": strategy_diagnostics["post_compact_restore"]}
    return {}


def build_rendered_message_sections(context: Any) -> list[dict[str, Any]]:
    render_messages = getattr(context, "render_messages", None)
    if not callable(render_messages):
        return []
    messages = [str(item) for item in render_messages() if str(item).strip()]
    return [
        _rendered_message_payload(index=index, content=content)
        for index, content in enumerate(messages, start=1)
    ]


def _rendered_message_payload(*, index: int, content: str) -> dict[str, Any]:
    key, title, source_type = _classify_rendered_message(content, index)
    return {
        "index": index,
        "key": key,
        "title": title,
        "present": True,
        "item_count": 1,
        "token_estimate": estimate_tokens(content),
        "summary": _section_summary(content, limit=220),
        "source": source_type,
        "source_type": source_type,
        **_section_content_payload(content),
        **_section_policy(key, source_type),
    }


def _classify_rendered_message(content: str, index: int) -> tuple[str, str, str]:
    normalized = content.lstrip()
    if normalized.startswith("运行环境:"):
        return "runtime_env", "运行环境", "runtime_env"
    if normalized.startswith("项目/用户指令记忆:"):
        return "instruction_rules", "系统提示与项目规则", "instruction_memory"
    if normalized.startswith("记忆策略:"):
        return "memory_policy", "记忆策略", "memory_policy"
    if normalized.startswith("MEMORY.md"):
        return "memory_index", "MEMORY.md 记忆索引", "memory_index"
    if normalized.startswith("按需加载的自动记忆文件:"):
        return "injected_memory_file", "命中的长期记忆正文", "injected_memory_file"
    if normalized.startswith("用户偏好:"):
        return "user_memory", "用户偏好记忆", "memory"
    if normalized.startswith("协作反馈记忆:"):
        return "feedback_memory", "协作反馈记忆", "memory"
    if normalized.startswith("项目事实:"):
        return "project_memory", "项目事实记忆", "memory"
    if normalized.startswith("架构知识:"):
        return "architecture_memory", "架构知识记忆", "memory"
    if normalized.startswith("外部资料记忆:"):
        return "reference_memory", "外部资料记忆", "memory"
    if normalized.startswith("结构化会话记忆:"):
        return "session_memory", "当前会话记忆", "session_memory"
    if normalized.startswith("会话摘要:"):
        return "session_summary", "会话摘要", "session_summary"
    if normalized.startswith("线程交接上下文:"):
        return "handoff_context", "线程交接上下文", "handoff_context"
    if normalized.startswith("附件:"):
        return "attachments", "附件", "attachment_context"
    if normalized.startswith("最近消息:"):
        return "recent_messages", "最近消息", "recent_messages"
    if normalized.startswith(("用户:", "assistant:", "助手:", "system:", "tool_result:")):
        return "recent_messages", "最近消息", "recent_messages"
    if normalized.startswith("最近工具结果:"):
        return "tool_observations", "已有工具观察", "tool_observation"
    if normalized.startswith("最近 Agent 事件:"):
        return "timeline_summary", "最近 Agent 事件", "timeline_summary"
    if normalized.startswith("用户最新需求:"):
        return "latest_user_request", "用户最新需求", "latest_user_request"
    if normalized.startswith("This session is being continued from a previous conversation"):
        return "compaction_continuation", "压缩接续说明", "compaction_continuation"
    if normalized.startswith("关键文件上下文:"):
        return "key_file_context", "关键文件上下文", "key_file_context"
    if normalized.startswith("关键保护上下文:"):
        return "protected_context", "关键保护上下文", "protected_context"
    if normalized.startswith(("recent_message:", "message:")):
        return "recent_messages", "最近消息", "recent_messages"
    if normalized.startswith(("recent_event:", "event:")):
        return "timeline_summary", "最近 Agent 事件", "timeline_summary"
    if normalized.startswith(("recent_tool_result:", "tool_result:")):
        return "tool_observations", "已有工具观察", "tool_observation"
    if normalized.startswith(("<summary>", "Summary:")):
        return "compaction_summary", "压缩摘要", "compaction_summary"
    return f"rendered_message_{index}", f"上下文消息 {index}", "rendered_context"


def build_context_sections(context: Any) -> list[dict[str, Any]]:
    """Return sections that correspond to the actual rendered planner user context.

    This is intentionally grounded in ``context.render_messages()`` instead of
    diagnostics fields. If a memory file/body/attachment/tool result is not
    rendered into the planner user message, it will not appear here.
    """
    return build_rendered_message_sections(context)


def _lightweight_sections(sections: list[dict[str, Any]]) -> list[dict[str, Any]]:
    items: list[dict[str, Any]] = []
    for section in sections:
        item = {
            key: section[key]
            for key in (
                "index",
                "key",
                "title",
                "present",
                "item_count",
                "token_estimate",
                "summary",
                "source",
                "source_type",
                "source_path",
                "truncated",
                "original_chars",
                "priority",
                "authority",
                "freshness",
                "can_drive_action",
            )
            if key in section
        }
        preview = str(section.get("preview") or section.get("content") or "")
        if preview:
            item["preview"] = preview[:400]
        items.append(item)
    return items


def _compacted_context_sections(context: Any) -> list[dict[str, Any]]:
    compact_result = getattr(context, "compact_result", None)
    summary_sections = getattr(compact_result, "summary_sections", {}) or {}
    sections: list[dict[str, Any]] = []
    sections.extend(_stable_context_sections(context))
    sections.extend([
        _section_payload(
            key=str(key),
            content=str(content),
            item_count=1 if content else 0,
            source_type="compaction_summary",
        )
        for key, content in summary_sections.items()
    ])
    recent_context = getattr(compact_result, "recent_context", []) or []
    if recent_context:
        sections.append(
            _section_payload(
                key="timeline_summary",
                content="\n".join(str(item) for item in recent_context),
                item_count=len(recent_context),
                source_type="compacted_recent_context",
            )
        )
    attachment_context = getattr(context, "attachment_context", None)
    attachment_items = getattr(attachment_context, "attachments", []) or []
    if attachment_items:
        sections.append(
            _section_payload(
                key="attachments",
                content="\n".join(str(item) for item in attachment_items),
                item_count=len(attachment_items),
                source_type="attachment_context",
            )
        )
    handoff_context = getattr(context, "handoff_context", None)
    handoff_items = getattr(handoff_context, "render", lambda: [])()
    if handoff_items:
        sections.append(
            _section_payload(
                key="handoff_context",
                content="\n".join(str(item) for item in handoff_items),
                item_count=len(handoff_items),
                source_type="handoff_context",
            )
        )
    return sections


def _stable_context_sections(context: Any) -> list[dict[str, Any]]:
    environment = getattr(context, "environment_context", None)
    memory = getattr(context, "memory_context", None)
    stable_specs = (
        ("runtime_env", getattr(environment, "render", lambda: [])(), "environment"),
        ("system_prompt", getattr(memory, "instruction_memories", []), "instruction_memory"),
        (
            "memory_policy",
            [getattr(memory, "memory_policy", None)]
            if getattr(memory, "memory_policy", None)
            else [],
            "memory_policy",
        ),
        (
            "memory_index",
            [str(memory.auto_memory_index)] if getattr(memory, "auto_memory_index", None) else [],
            "memory_index",
        ),
        ("auto_memory_files", getattr(memory, "auto_memory_files", []), "auto_memory_file"),
        (
            "session_memory",
            [getattr(memory, "session_memory", None)]
            if getattr(memory, "session_memory", None)
            else [],
            "session_memory",
        ),
    )
    sections: list[dict[str, Any]] = []
    for key, items, source_type in stable_specs:
        normalized = [str(item) for item in (items or []) if item not in {None, ""}]
        sections.append(
            _section_payload(
                key=key,
                content="\n".join(normalized),
                item_count=len(normalized),
                source_type=source_type,
            )
        )
    return sections


def _full_context_sections(context: Any) -> list[dict[str, Any]]:
    environment = getattr(context, "environment_context", None)
    memory = getattr(context, "memory_context", None)
    working = getattr(context, "working_context", None)
    attachment = getattr(context, "attachment_context", None)
    handoff = getattr(context, "handoff_context", None)
    memory_index_items = []
    if getattr(memory, "auto_memory_index", None):
        memory_index_items.append(str(memory.auto_memory_index))

    section_specs = (
        ("runtime_env", getattr(environment, "render", lambda: [])(), "environment"),
        ("system_prompt", getattr(memory, "instruction_memories", []), "instruction_memory"),
        (
            "memory_policy",
            [getattr(memory, "memory_policy", None)]
            if getattr(memory, "memory_policy", None)
            else [],
            "memory_policy",
        ),
        ("memory_index", memory_index_items, "memory_index"),
        ("auto_memory_files", getattr(memory, "auto_memory_files", []), "auto_memory_file"),
        (
            "session_memory",
            [getattr(memory, "session_memory", None)]
            if getattr(memory, "session_memory", None)
            else [],
            "session_memory",
        ),
        ("handoff_context", getattr(handoff, "render", lambda: [])(), "handoff_context"),
        ("attachments", getattr(attachment, "attachments", []), "attachment_context"),
        ("recent_messages", getattr(working, "recent_messages", []), "working_context"),
        ("recent_tool_results", getattr(working, "recent_tool_results", []), "working_context"),
        ("timeline_summary", getattr(working, "recent_agent_events", []), "working_context"),
    )
    sections: list[dict[str, Any]] = []
    for key, items, source_type in section_specs:
        normalized = [str(item) for item in (items or []) if item not in {None, ""}]
        sections.append(
            _section_payload(
                key=key,
                content="\n".join(normalized),
                item_count=len(normalized),
                source_type=source_type,
            )
        )
    return sections


def _section_payload(
    *,
    key: str,
    content: str,
    item_count: int,
    source_type: str,
) -> dict[str, Any]:
    present = bool(content.strip())
    return {
        "key": key,
        "title": _section_title(key),
        "present": present,
        "item_count": item_count,
        "token_estimate": estimate_tokens(content) if present else 0,
        "summary": _section_summary(content) if present else "",
        "source": source_type,
        "source_type": source_type,
        **(_section_content_payload(content) if present else {}),
        **_section_policy(key, source_type),
    }


def _section_content_payload(content: str) -> dict[str, Any]:
    text = str(content)
    truncated = len(text) > MAX_SECTION_CONTENT_CHARS
    rendered = _truncate_with_ellipsis(text, MAX_SECTION_CONTENT_CHARS)
    payload: dict[str, Any] = {
        "truncated": truncated,
        "original_chars": len(text),
        "preview": _truncate_with_ellipsis(text, MAX_SECTION_PREVIEW_CHARS),
    }
    source_path = _section_source_path(text)
    if source_path:
        payload["source_path"] = source_path
    payload["content"] = rendered
    return payload


def _truncate_with_ellipsis(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    if limit <= 1:
        return "..."
    return text[: limit - 3] + "..."


def _section_source_path(content: str) -> str | None:
    lines = [line.strip() for line in str(content).splitlines() if line.strip()]
    first_line = lines[0] if lines else ""
    if first_line.startswith("MEMORY.md"):
        return ".codeagent/memory/MEMORY.md"
    marker = "Contents of "
    for line in lines[:8]:
        if marker in line:
            value = line.split(marker, 1)[1].split(" ", 1)[0].strip()
            return value or None
    return None


def _section_title(key: str) -> str:
    titles = {
        "runtime_env": "运行环境",
        "system_prompt": "系统提示与规则",
        "instruction_rules": "系统提示与项目规则",
        "memory_policy": "记忆策略",
        "memory_index": "长期记忆索引",
        "auto_memory_files": "按需加载的长期记忆正文",
        "injected_memory_file": "命中的长期记忆正文",
        "user_memory": "用户偏好记忆",
        "feedback_memory": "协作反馈记忆",
        "project_memory": "项目事实记忆",
        "architecture_memory": "架构知识记忆",
        "reference_memory": "外部资料记忆",
        "session_memory": "会话记忆",
        "session_summary": "会话摘要",
        "handoff_context": "线程交接上下文",
        "attachments": "附件",
        "recent_messages": "最近消息",
        "recent_tool_results": "最近工具结果",
        "tool_observations": "已有工具观察",
        "timeline_summary": "时间线摘要",
        "latest_user_request": "用户最新需求",
        "summary": "压缩摘要",
        "compaction_summary": "压缩摘要",
        "compaction_continuation": "压缩接续说明",
        "key_file_context": "关键文件上下文",
        "protected_context": "关键保护上下文",
        "constraints": "约束与边界",
        "decisions": "关键决策",
        "artifacts": "关键产物",
        "pending": "待处理事项",
        "Primary Request and Intent": "主要请求与意图",
        "Key Technical Concepts": "关键技术概念",
        "Files and Code Sections": "相关文件和代码片段",
        "Errors and Fixes": "错误与修复",
        "Problem Solving": "问题处理过程",
        "All User Messages": "用户消息摘要",
        "Pending Tasks": "待处理任务",
        "Current Work": "当前工作",
        "Optional Next Step": "建议下一步",
        "Skill Evidence": "Skill 提炼证据",
        "Key Timeline": "关键时间线",
    }
    return titles.get(key, key)


def _section_policy(key: str, source_type: str) -> dict[str, Any]:
    priority_by_key = {
        "handoff_context": "primary",
        "system_prompt": "primary",
        "instruction_rules": "primary",
        "memory_policy": "primary",
        "runtime_env": "supporting",
        "recent_messages": "primary",
        "recent_tool_results": "primary",
        "timeline_summary": "supporting",
        "attachments": "supporting",
        "session_memory": "supporting",
        "memory_index": "background",
        "auto_memory_files": "background",
        "injected_memory_file": "background",
        "user_memory": "background",
        "feedback_memory": "background",
        "project_memory": "background",
        "architecture_memory": "background",
        "reference_memory": "background",
        "tool_observations": "primary",
        "session_summary": "supporting",
        "compaction_continuation": "supporting",
        "key_file_context": "supporting",
        "protected_context": "primary",
    }
    authority_by_key = {
        "handoff_context": "current_task",
        "system_prompt": "user_instruction",
        "instruction_rules": "user_instruction",
        "memory_policy": "user_instruction",
        "runtime_env": "runtime_environment",
        "recent_messages": "current_task",
        "recent_tool_results": "tool_observation",
        "timeline_summary": "summary",
        "attachments": "user_input",
        "session_memory": "summary",
        "memory_index": "memory",
        "auto_memory_files": "memory",
        "injected_memory_file": "memory",
        "user_memory": "memory",
        "feedback_memory": "memory",
        "project_memory": "memory",
        "architecture_memory": "memory",
        "reference_memory": "memory",
        "tool_observations": "tool_observation",
        "session_summary": "summary",
        "compaction_continuation": "summary",
        "key_file_context": "summary",
        "protected_context": "current_task",
    }
    freshness_by_key = {
        "handoff_context": "current_session",
        "system_prompt": "historical",
        "instruction_rules": "historical",
        "memory_policy": "current_run",
        "runtime_env": "current_run",
        "recent_messages": "current_session",
        "recent_tool_results": "current_run",
        "timeline_summary": "current_run",
        "attachments": "current_session",
        "session_memory": "current_session",
        "memory_index": "historical",
        "auto_memory_files": "historical",
        "injected_memory_file": "historical",
        "user_memory": "historical",
        "feedback_memory": "historical",
        "project_memory": "historical",
        "architecture_memory": "historical",
        "reference_memory": "historical",
        "tool_observations": "current_run",
        "session_summary": "current_session",
        "compaction_continuation": "historical",
        "key_file_context": "historical",
        "protected_context": "current_session",
    }
    if source_type == "compaction_summary":
        return {
            "priority": "supporting",
            "authority": "summary",
            "freshness": "historical",
            "can_drive_action": False,
        }
    if source_type == "compacted_recent_context":
        return {
            "priority": "supporting",
            "authority": "summary",
            "freshness": "current_session",
            "can_drive_action": False,
        }
    priority = priority_by_key.get(key, "supporting")
    authority = authority_by_key.get(key, source_type)
    freshness = freshness_by_key.get(key, "historical")
    can_drive_action = key in {
        "handoff_context",
        "system_prompt",
        "memory_policy",
        "recent_messages",
        "recent_tool_results",
        "tool_observations",
        "protected_context",
    }
    if authority in {"memory", "summary"}:
        can_drive_action = False
    return {
        "priority": priority,
        "authority": authority,
        "freshness": freshness,
        "can_drive_action": can_drive_action,
    }


def _section_summary(value: str, limit: int = 120) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit] + "..."
