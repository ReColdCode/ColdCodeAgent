from __future__ import annotations

from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.adapters import AgentContext
from app.agent.events import append_event, commit_agent_progress
from app.agent.state import AgentEventKind
from app.db.tables import AgentEventTable, AgentRunTable
from app.services.context.diagnostics import build_context_window_snapshot
from app.services.runtime_services import runtime_services


def record_context_compacted_event(
    db: Session,
    *,
    run: AgentRunTable,
    context: AgentContext,
    step: int | None = None,
    commit: bool = True,
) -> None:
    if not context.compacted:
        return
    context_window = _context_window_for_event(context)
    compact_result = getattr(context, "compact_result", None)
    summary_text = context.summary or "上下文已压缩。"
    if compact_result:
        status_text = (
            f"压缩完成：从 {context.original_token_estimate} tokens "
            f"降到 {context.token_estimate} tokens。"
        )
    else:
        status_text = "上下文已压缩。"
    restore = _post_compact_restore_payload(context_window, compact_result)
    diagnostics = {}
    if compact_result and isinstance(getattr(compact_result, "diagnostics", None), dict):
        diagnostics = dict(compact_result.diagnostics)
    if restore:
        diagnostics.setdefault("post_compact_restore", restore)
    append_event(
        db,
        run_id=run.id,
        session_id=run.session_id,
        kind=AgentEventKind.CONTEXT_COMPACTED,
        content=summary_text,
        payload={
            "display_title": "上下文压缩",
            "display_summary": "已整理历史上下文，保留当前任务、关键记忆和最近工具结果。",
            "display_detail": compact_result.summary if compact_result else summary_text,
            "status_text": status_text,
            "progress_state": "completed",
            "finish_reason": "context_compacted",
            "trigger_reason": compact_result.reason if compact_result else "context_budget",
            "original_token_estimate": context.original_token_estimate,
            "token_estimate": context.token_estimate,
            "message_count": _context_message_count(context),
            "step": step,
            "context_window": compact_context_window_for_event(context_window),
            "diagnostics": diagnostics,
            **({"post_compact_restore": restore} if restore else {}),
            **context_window_event_payload(context_window),
        },
    )
    if commit:
        commit_agent_progress(db)


def record_context_pipeline_events(
    db: Session,
    *,
    run: AgentRunTable,
    context: AgentContext,
    step: int | None = None,
    commit: bool = True,
) -> None:
    context_window = _context_window_for_event(context)
    emitted = False
    snip_result = context_window.get("snip_result")
    if _context_result_applied(snip_result) and not has_run_event(
        db,
        run.id,
        AgentEventKind.CONTEXT_SNIPPED,
    ):
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.CONTEXT_SNIPPED,
            content="已裁剪早期低相关上下文。",
            payload={
                "display_title": "上下文局部裁剪",
                "display_summary": "已裁剪早期低相关上下文，保留当前任务和关键边界。",
                "status_text": "上下文局部裁剪完成。",
                "progress_state": "completed",
                "step": step,
                "snip_result": snip_result,
                "context_strategy": context_window.get("context_strategy"),
                "context_window": compact_context_window_for_event(context_window),
                **context_window_event_payload(context_window),
            },
        )
        emitted = True

    microcompact_result = context_window.get("microcompact_result")
    if _context_result_applied(microcompact_result) and not has_run_event(
        db,
        run.id,
        AgentEventKind.CONTEXT_MICROCOMPACTED,
    ):
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.CONTEXT_MICROCOMPACTED,
            content="已清理旧工具结果正文。",
            payload={
                "display_title": "工具结果瘦身",
                "display_summary": "已将旧的大工具结果正文压成摘要、预览或引用。",
                "status_text": "工具结果瘦身完成。",
                "progress_state": "completed",
                "step": step,
                "microcompact_result": microcompact_result,
                "context_strategy": context_window.get("context_strategy"),
                "context_window": compact_context_window_for_event(context_window),
                **context_window_event_payload(context_window),
            },
        )
        emitted = True

    if emitted and commit:
        commit_agent_progress(db)


def context_window_event_payload(context_window: dict[str, Any]) -> dict[str, Any]:
    metrics = {
        key: context_window.get(key)
        for key in (
            "total_context_budget",
            "effective_context_window",
            "reserved_output_tokens",
            "auto_compact_threshold",
            "current_used_tokens",
            "used_before_compaction",
            "used_after_compaction",
            "remaining_tokens",
            "remaining_until_auto_compact",
            "current_usage_basis",
            "auto_compact_buffer_tokens",
            "threshold_basis",
            "context_strategy",
            "snip_result",
            "microcompact_result",
            "post_compact_restore",
        )
        if key in context_window
    }
    sections = context_window.get("sections") or context_window.get("context_sections")
    if isinstance(sections, list):
        metrics["context_sections"] = [
            compact_context_section(item) for item in sections[:12] if isinstance(item, dict)
        ]
        if len(sections) > 12:
            metrics["context_sections"].append(
                {
                    "key": "_truncated_sections",
                    "title": "其余上下文块已截断",
                    "source_type": "event_preview",
                    "summary": f"还有 {len(sections) - 12} 个上下文块未写入事件 payload。",
                    "truncated": True,
                }
            )
    return metrics


def compact_context_window_for_event(context_window: dict[str, Any]) -> dict[str, Any]:
    return context_window_event_payload(context_window)


def compact_context_section(section: dict[str, Any]) -> dict[str, Any]:
    content = section.get("content")
    preview = section.get("preview")
    summary = section.get("summary")
    text = (
        summary
        if isinstance(summary, str) and summary
        else preview
        if isinstance(preview, str) and preview
        else content
        if isinstance(content, str)
        else ""
    )
    return {
        "key": section.get("key"),
        "title": section.get("title"),
        "source_type": section.get("source_type"),
        "source_path": section.get("source_path"),
        "token_estimate": section.get("token_estimate"),
        "summary": truncate_event_text(str(text), 600),
        "preview": truncate_event_text(str(text), 600),
        "truncated": bool(section.get("truncated")) or len(str(text)) > 600,
        "original_chars": section.get("original_chars") or len(str(content or text)),
    }


def truncate_event_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n...[truncated {len(value) - limit} chars]"


def has_run_event(db: Session, run_id: str, kind: AgentEventKind) -> bool:
    pending = any(
        isinstance(event, AgentEventTable)
        and event.run_id == run_id
        and event.kind == kind.value
        for event in db.new
    )
    if pending:
        return True
    return bool(
        db.scalar(
            select(AgentEventTable.id)
            .where(AgentEventTable.run_id == run_id, AgentEventTable.kind == kind.value)
            .limit(1)
        )
    )


def _context_result_applied(value: Any) -> bool:
    if not isinstance(value, dict):
        return False
    if value.get("applied") is True:
        return True
    numeric_markers = (
        "saved_tokens",
        "snip_range_count",
        "compacted_tool_result_count",
        "persisted_tool_output_replaced_count",
    )
    for key in numeric_markers:
        try:
            if int(value.get(key) or 0) > 0:
                return True
        except (TypeError, ValueError):
            continue
    diagnostics = value.get("diagnostics")
    if isinstance(diagnostics, dict):
        for key in numeric_markers:
            try:
                if int(diagnostics.get(key) or 0) > 0:
                    return True
            except (TypeError, ValueError):
                continue
    return False


def _post_compact_restore_payload(
    context_window: dict[str, Any],
    compact_result: Any,
) -> dict[str, Any] | None:
    direct = context_window.get("post_compact_restore")
    if isinstance(direct, dict):
        return direct
    strategy = context_window.get("context_strategy")
    if isinstance(strategy, dict):
        diagnostics = strategy.get("diagnostics")
        if isinstance(diagnostics, dict) and isinstance(diagnostics.get("post_compact_restore"), dict):
            return diagnostics["post_compact_restore"]
    diagnostics = getattr(compact_result, "diagnostics", None)
    if isinstance(diagnostics, dict) and isinstance(diagnostics.get("post_compact_restore"), dict):
        return diagnostics["post_compact_restore"]
    return None


def _context_window_for_event(context: Any) -> dict[str, Any]:
    value = getattr(context, "context_window", None)
    if isinstance(value, dict):
        return value
    try:
        return build_context_window_snapshot(
            context,
            threshold_policy=runtime_services.context_builder.threshold_policy,
        )
    except Exception:
        return {}


def _context_message_count(context: Any) -> int:
    messages = getattr(context, "messages", None)
    if isinstance(messages, list):
        return len(messages)
    render_messages = getattr(context, "render_messages", None)
    if callable(render_messages):
        try:
            return len(render_messages())
        except Exception:
            return 0
    return 0
