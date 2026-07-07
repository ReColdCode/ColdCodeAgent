from __future__ import annotations

import json
import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.event_publish import PENDING_EVENT_PUBLISH_KEY
from app.agent.state import AgentEventKind
from app.core.compat import utc_now as compat_utc_now
from app.db.tables import AgentEventTable

MAX_EVENT_PAYLOAD_JSON_CHARS = 24_000
MAX_EVENT_STRING_CHARS = 4_000
MAX_EVENT_LIST_ITEMS = 20


def now_utc() -> datetime:
    return compat_utc_now()


def new_agent_id(prefix: str) -> str:
    return f"{prefix}-{uuid.uuid4().hex[:12]}"


def append_event(
    db: Session,
    *,
    run_id: str,
    session_id: str,
    kind: AgentEventKind,
    content: str,
    payload: dict[str, Any] | None = None,
) -> AgentEventTable:
    pending_sequences = [
        event.sequence
        for event in db.new
        if isinstance(event, AgentEventTable) and event.run_id == run_id
    ]
    latest_persisted_sequence = (
        db.scalar(
            select(AgentEventTable.sequence)
            .where(AgentEventTable.run_id == run_id)
            .order_by(AgentEventTable.sequence.desc())
            .limit(1)
        )
        or 0
    )
    sequence = max([latest_persisted_sequence, *pending_sequences]) + 1
    payload_json = _safe_payload_json(payload or {})
    row = AgentEventTable(
        id=new_agent_id("event"),
        run_id=run_id,
        session_id=session_id,
        kind=kind.value,
        sequence=sequence,
        content=content,
        payload_json=payload_json,
        created_at=now_utc(),
    )
    db.add(row)
    queue_pending_event_publish(db, row)
    return row


def _safe_payload_json(payload: dict[str, Any]) -> str:
    original_encoded = json.dumps(payload, ensure_ascii=False)
    sanitized = _sanitize_payload(payload)
    encoded = json.dumps(sanitized, ensure_ascii=False)
    if len(original_encoded) <= MAX_EVENT_PAYLOAD_JSON_CHARS and len(encoded) <= MAX_EVENT_PAYLOAD_JSON_CHARS:
        return encoded
    compact = _sanitize_payload(payload, string_limit=800, list_limit=8)
    compact["_payload_truncated"] = True
    compact["_payload_original_json_chars"] = len(original_encoded)
    if "planner_request" in payload:
        compact["planner_request"] = _compact_planner_request(payload.get("planner_request"))
    _copy_context_window_metrics(payload, compact)
    compact_encoded = json.dumps(compact, ensure_ascii=False)
    if len(compact_encoded) <= MAX_EVENT_PAYLOAD_JSON_CHARS:
        return compact_encoded
    return json.dumps(
        {
            "_payload_truncated": True,
            "_payload_original_json_chars": len(original_encoded),
            "hook": payload.get("hook"),
            "display_title": str(payload.get("display_title") or "事件详情已截断"),
            "display_summary": str(payload.get("display_summary") or "")[:800],
            "status_text": str(payload.get("status_text") or "")[:800],
            "progress_state": payload.get("progress_state"),
            "finish_reason": payload.get("finish_reason"),
            "step": payload.get("step"),
            "planner_request": _compact_planner_request(payload.get("planner_request")),
            **_context_pipeline_payload(payload),
            **_context_window_metrics(payload),
        },
        ensure_ascii=False,
    )


def _copy_context_window_metrics(source: dict[str, Any], target: dict[str, Any]) -> None:
    target.update(_context_window_metrics(source))


def _context_window_metrics(payload: dict[str, Any]) -> dict[str, Any]:
    keys = [
        "total_context_budget",
        "effective_context_window",
        "current_used_tokens",
        "used_before_compaction",
        "used_after_compaction",
        "remaining_tokens",
        "auto_compact_threshold",
        "auto_compact_buffer_tokens",
        "threshold_basis",
        "compact_margin_tokens",
        "threshold_remaining_tokens",
        "context_strategy",
        "snip_result",
        "microcompact_result",
        "post_compact_restore",
        "context_sections",
    ]
    metrics: dict[str, Any] = {}
    for key in keys:
        if key not in payload:
            continue
        value = payload.get(key)
        if isinstance(value, (dict, list, str)):
            metrics[key] = _sanitize_payload(value, string_limit=800, list_limit=8)
        else:
            metrics[key] = value
    return metrics


def _context_pipeline_payload(payload: dict[str, Any]) -> dict[str, Any]:
    preserved: dict[str, Any] = {}
    for key in (
        "context_strategy",
        "snip_result",
        "microcompact_result",
        "post_compact_restore",
        "context_window",
        "context_sections",
        "auto_compact_buffer_tokens",
        "threshold_basis",
    ):
        if key in payload:
            preserved[key] = _sanitize_payload(payload[key], string_limit=800, list_limit=8)
    context_window = payload.get("context_window")
    if isinstance(context_window, dict):
        for key in (
            "context_strategy",
            "snip_result",
            "microcompact_result",
            "post_compact_restore",
            "context_sections",
            "auto_compact_buffer_tokens",
            "threshold_basis",
        ):
            if key in context_window and key not in preserved:
                preserved[key] = _sanitize_payload(
                    context_window[key],
                    string_limit=800,
                    list_limit=8,
                )
    return preserved


def _compact_planner_request(value: Any) -> dict[str, Any] | None:
    request = value if isinstance(value, dict) else None
    if not request:
        return None

    system = request.get("system") if isinstance(request.get("system"), dict) else {}
    context_window = (
        request.get("context_window")
        if isinstance(request.get("context_window"), dict)
        else {}
    )
    sections = context_window.get("sections")
    compact_sections: list[dict[str, Any]] = []
    if isinstance(sections, list):
        for item in sections[:8]:
            if not isinstance(item, dict):
                continue
            content = item.get("content")
            preview = item.get("preview")
            text = content if isinstance(content, str) else preview if isinstance(preview, str) else ""
            original_chars = item.get("original_chars")
            if not isinstance(original_chars, int):
                original_chars = len(text)
            compact_sections.append(
                {
                    "key": item.get("key"),
                    "title": item.get("title"),
                    "source_type": item.get("source_type"),
                    "source_path": item.get("source_path"),
                    "token_estimate": item.get("token_estimate"),
                    "content": _truncate_text(text, 600),
                    "preview": _truncate_text(text, 600),
                    "truncated": bool(item.get("truncated")) or len(text) > 600,
                    "original_chars": original_chars,
                    "summary": _truncate_text(str(item.get("summary") or ""), 600),
                }
            )
        if len(sections) > 8:
            compact_sections.append(
                {
                    "key": "_truncated_sections",
                    "title": "其余上下文块已截断",
                    "source_type": "event_payload_truncation",
                    "content": f"还有 {len(sections) - 8} 个上下文块未写入事件 payload。",
                    "truncated": True,
                    "original_chars": 0,
                }
            )

    system_content = system.get("content")
    if not isinstance(system_content, str):
        system_content = ""
    return {
        "system": {
            "content": _truncate_text(system_content, 6_000),
            "token_estimate": system.get("token_estimate"),
            "truncated": len(system_content) > 6_000,
            "original_chars": len(system_content),
        },
        "tools": _compact_planner_tools(request.get("tools")),
        "context_window": {
            "token_estimate": context_window.get("token_estimate"),
            "message_role": context_window.get("message_role"),
            "sections": compact_sections,
        },
        "memory": _sanitize_payload(
            request.get("memory") if isinstance(request.get("memory"), dict) else {},
            string_limit=800,
            list_limit=8,
        ),
        "skills": _sanitize_payload(
            request.get("skills") if isinstance(request.get("skills"), dict) else {},
            string_limit=800,
            list_limit=8,
        ),
        "total_token_estimate": request.get("total_token_estimate"),
    }


def _compact_planner_tools(value: Any) -> dict[str, Any]:
    tools = value if isinstance(value, dict) else {}
    items = tools.get("items") if isinstance(tools.get("items"), list) else []
    compact_items: list[dict[str, Any]] = []
    for item in items[:30]:
        if not isinstance(item, dict):
            continue
        compact_items.append(
            {
                "name": item.get("name"),
                "description": _truncate_text(str(item.get("description") or ""), 180),
                "permission": item.get("permission"),
                "required_permission": item.get("required_permission"),
                "is_read_only": item.get("is_read_only"),
                "mutates_workspace": item.get("mutates_workspace"),
                "is_destructive": item.get("is_destructive"),
                "source": item.get("source"),
                "aliases": item.get("aliases"),
            }
        )
    if len(items) > 30:
        compact_items.append({"_truncated_items": len(items) - 30})
    return {
        "count": tools.get("count", len(items)),
        "items": compact_items,
        "schema_location": tools.get("schema_location"),
        "system_prompt_embeds_full_schema": tools.get("system_prompt_embeds_full_schema"),
    }


def _truncate_text(value: str, limit: int) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + f"\n...[truncated {len(value) - limit} chars]"


def _sanitize_payload(
    value: Any,
    *,
    string_limit: int = MAX_EVENT_STRING_CHARS,
    list_limit: int = MAX_EVENT_LIST_ITEMS,
) -> Any:
    if isinstance(value, str):
        if len(value) <= string_limit:
            return value
        return (
            value[:string_limit]
            + f"\n...[truncated {len(value) - string_limit} chars]"
        )
    if isinstance(value, dict):
        return {
            str(key): _sanitize_payload(item, string_limit=string_limit, list_limit=list_limit)
            for key, item in value.items()
        }
    if isinstance(value, list):
        items = [
            _sanitize_payload(item, string_limit=string_limit, list_limit=list_limit)
            for item in value[:list_limit]
        ]
        if len(value) > list_limit:
            items.append({"_truncated_items": len(value) - list_limit})
        return items
    return value


def commit_agent_progress(db: Session) -> None:
    db.commit()


def decode_event_payload(row: AgentEventTable) -> dict[str, Any]:
    try:
        value = json.loads(row.payload_json)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


def queue_pending_event_publish(db: Session, row: AgentEventTable) -> None:
    pending = db.info.setdefault(PENDING_EVENT_PUBLISH_KEY, [])
    pending.append(row)
