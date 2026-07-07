from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from app.models.tool import ToolContext, ToolDefinition, ToolResult
from app.tools.base import resolve_workspace_path

TOOL_RESULTS_SUBDIR = "tool-results"
PERSISTED_OUTPUT_TAG = "<persisted-output>"
PERSISTED_OUTPUT_CLOSING_TAG = "</persisted-output>"
PREVIEW_SIZE_CHARS = 2000
MAX_TOOL_RESULTS_PER_MESSAGE_CHARS = 200_000


@dataclass(frozen=True)
class PersistedToolResult:
    filepath: Path
    original_size: int
    preview: str
    has_more: bool


@dataclass(frozen=True)
class ContentReplacementState:
    seen_ids: set[str]
    replacements: dict[str, str]


@dataclass(frozen=True)
class ToolResultBudgetReport:
    results: list[ToolResult]
    newly_replaced: list[dict[str, Any]]
    total_raw_chars_before: int
    total_model_chars_after: int
    replaced_count: int
    replacement_reason: str | None


@dataclass(frozen=True)
class MessageToolResultBudgetReport:
    messages: list[dict[str, Any]]
    newly_replaced: list[dict[str, Any]]
    total_raw_chars_before: int
    total_model_chars_after: int
    replaced_count: int
    replacement_reason: str | None


@dataclass(frozen=True)
class _MessageToolResultCandidate:
    group_index: int
    message_index: int
    block_index: int
    tool_use_id: str
    content: str
    size: int


def create_content_replacement_state() -> ContentReplacementState:
    return ContentReplacementState(seen_ids=set(), replacements={})


def clone_content_replacement_state(state: ContentReplacementState) -> ContentReplacementState:
    return ContentReplacementState(
        seen_ids=set(state.seen_ids),
        replacements=dict(state.replacements),
    )


def process_tool_result(
    definition: ToolDefinition,
    result: ToolResult,
    context: ToolContext,
) -> ToolResult:
    max_size = definition.max_result_size_chars
    result = _normalize_result_content(result)
    if max_size is None or max_size < 1:
        return result
    raw_content = result.raw_content or result.content
    if len(raw_content) <= max_size:
        return result
    persisted = persist_tool_result(raw_content, definition.name, context)
    return _replace_with_persisted_output(
        result,
        persisted,
        context=context,
        reason="per_tool_limit",
        threshold=max_size,
    )


def persist_tool_result(content: str, tool_name: str, context: ToolContext) -> PersistedToolResult:
    output_dir = _tool_results_dir(context)
    output_dir.mkdir(parents=True, exist_ok=True)
    filepath = _write_unique_text_result(
        output_dir / _tool_result_filename(content, tool_name, context),
        content,
        tool_name,
    )
    preview, has_more = generate_preview(content, PREVIEW_SIZE_CHARS)
    return PersistedToolResult(
        filepath=filepath,
        original_size=len(content),
        preview=preview,
        has_more=has_more,
    )


def generate_preview(content: str, max_chars: int = PREVIEW_SIZE_CHARS) -> tuple[str, bool]:
    if len(content) <= max_chars:
        return content, False
    truncated = content[:max_chars]
    last_newline = truncated.rfind("\n")
    cut_point = last_newline if last_newline > max_chars * 0.5 else max_chars
    return content[:cut_point], True


def build_large_tool_result_message(result: PersistedToolResult) -> str:
    message = f"{PERSISTED_OUTPUT_TAG}\n"
    message += (
        f"Output too large ({_format_size(result.original_size)}). "
        f"Full output saved to: {result.filepath}\n\n"
    )
    message += f"Preview (first {_format_size(PREVIEW_SIZE_CHARS)}):\n"
    message += result.preview
    message += "\n...\n" if result.has_more else "\n"
    message += PERSISTED_OUTPUT_CLOSING_TAG
    return message


def load_replacement_records(context: ToolContext) -> list[dict[str, Any]]:
    records_path = _replacement_records_path(context)
    if not records_path.exists():
        return []
    records: list[dict[str, Any]] = []
    for line in records_path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and isinstance(value.get("tool_use_id"), str):
            records.append(value)
    return records


def reconstruct_content_replacement_state(
    context: ToolContext,
    candidate_tool_use_ids: list[str] | set[str],
) -> ContentReplacementState:
    candidate_ids = set(candidate_tool_use_ids)
    replacements: dict[str, str] = {}
    for record in load_replacement_records(context):
        tool_use_id = str(record.get("tool_use_id") or "")
        replacement = record.get("replacement")
        if (
            record.get("kind") == "tool-result"
            and tool_use_id in candidate_ids
            and isinstance(replacement, str)
        ):
            replacements[tool_use_id] = replacement
    return ContentReplacementState(seen_ids=candidate_ids, replacements=replacements)


def reconstruct_content_replacement_state_from_messages(
    messages: list[dict[str, Any]],
    *,
    context: ToolContext,
    records: list[dict[str, Any]] | None = None,
    inherited_replacements: dict[str, str] | None = None,
) -> ContentReplacementState:
    candidate_ids = {
        candidate.tool_use_id
        for group in _collect_message_tool_result_groups(messages)
        for candidate in group
    }
    replacement_records = records if records is not None else load_replacement_records(context)
    replacements: dict[str, str] = {}
    for record in replacement_records:
        tool_use_id = str(record.get("tool_use_id") or "")
        replacement = record.get("replacement")
        if (
            record.get("kind") == "tool-result"
            and tool_use_id in candidate_ids
            and isinstance(replacement, str)
        ):
            replacements[tool_use_id] = replacement
    for tool_use_id, replacement in (inherited_replacements or {}).items():
        if tool_use_id in candidate_ids and tool_use_id not in replacements:
            replacements[tool_use_id] = replacement
    return ContentReplacementState(seen_ids=candidate_ids, replacements=replacements)


def process_tool_result_message_budget(
    items: list[tuple[ToolDefinition, ToolResult, ToolContext]],
    *,
    max_chars: int = MAX_TOOL_RESULTS_PER_MESSAGE_CHARS,
    state: ContentReplacementState | None = None,
) -> list[ToolResult]:
    """Apply Claude Code-style aggregate budget across one message of tool results.

    Results already persisted by per-tool limits are treated as frozen. When state is supplied,
    prior replacement decisions are replayed byte-for-byte and prior unreplaced results are frozen
    so later budget changes do not alter content the model has already seen.
    """

    normalized = [
        (definition, _normalize_result_content(result), context)
        for definition, result, context in items
    ]
    if state is None:
        return _process_tool_result_message_budget_stateless(
            normalized,
            max_chars=max_chars,
        )
    return _process_tool_result_message_budget_stateful(
        normalized,
        max_chars=max_chars,
        state=state,
    )


def _process_tool_result_message_budget_stateless(
    normalized: list[tuple[ToolDefinition, ToolResult, ToolContext]],
    *,
    max_chars: int,
) -> list[ToolResult]:
    total_size = _total_raw_size(normalized)
    if total_size <= max_chars:
        return [result for _, result, _ in normalized]
    fresh = [
        (index, len(result.raw_content or result.content))
        for index, (_definition, result, _context) in enumerate(normalized)
        if not _is_persisted_output(result.content)
    ]
    selected_indexes = _select_largest_indexes_to_replace(
        fresh,
        initial_size=total_size,
        max_chars=max_chars,
    )

    output: list[ToolResult] = []
    for index, (definition, result, context) in enumerate(normalized):
        if index not in selected_indexes:
            output.append(result)
            continue
        raw_content = result.raw_content or result.content
        persisted = persist_tool_result(raw_content, definition.name, context)
        output.append(
            _replace_with_persisted_output(
                result,
                persisted,
                context=context,
                reason="message_budget",
                threshold=max_chars,
            )
        )
    return output


def _process_tool_result_message_budget_stateful(
    normalized: list[tuple[ToolDefinition, ToolResult, ToolContext]],
    *,
    max_chars: int,
    state: ContentReplacementState,
) -> list[ToolResult]:
    output: list[ToolResult | None] = [None] * len(normalized)
    fresh: list[tuple[int, int]] = []
    visible_size = 0

    for index, (_definition, result, context) in enumerate(normalized):
        tool_use_id = _tool_use_id_for_result(result, context)
        replacement = state.replacements.get(tool_use_id)
        if replacement is not None:
            output[index] = _reapply_persisted_output(result, replacement)
            visible_size += len(replacement)
            continue
        if tool_use_id in state.seen_ids or _is_persisted_output(result.content):
            output[index] = result
            visible_size += len(result.raw_content or result.content)
            state.seen_ids.add(tool_use_id)
            continue
        size = len(result.raw_content or result.content)
        fresh.append((index, size))
        visible_size += size

    selected_indexes = _select_largest_indexes_to_replace(
        fresh,
        initial_size=visible_size,
        max_chars=max_chars,
    )

    for index, (definition, result, context) in enumerate(normalized):
        if output[index] is not None:
            continue
        tool_use_id = _tool_use_id_for_result(result, context)
        state.seen_ids.add(tool_use_id)
        if index not in selected_indexes:
            output[index] = result
            continue
        raw_content = result.raw_content or result.content
        persisted = persist_tool_result(raw_content, definition.name, context)
        replaced = _replace_with_persisted_output(
            result,
            persisted,
            context=context,
            reason="message_budget",
            threshold=max_chars,
        )
        replacement = replaced.payload.get("content_replacement")
        if isinstance(replacement, dict) and isinstance(replacement.get("replacement"), str):
            state.replacements[tool_use_id] = replacement["replacement"]
        output[index] = replaced

    return [result for result in output if result is not None]


def _select_largest_indexes_to_replace(
    candidates: list[tuple[int, int]],
    *,
    initial_size: int,
    max_chars: int,
) -> set[int]:
    selected_indexes: set[int] = set()
    remaining_size = initial_size
    for index, size in sorted(candidates, key=lambda item: item[1], reverse=True):
        if remaining_size <= max_chars:
            break
        selected_indexes.add(index)
        remaining_size -= size
    return selected_indexes


def enforce_tool_result_message_budget(
    items: list[tuple[ToolDefinition, ToolResult, ToolContext]],
    *,
    max_chars: int = MAX_TOOL_RESULTS_PER_MESSAGE_CHARS,
    state: ContentReplacementState | None = None,
) -> ToolResultBudgetReport:
    """Apply message-level result budget and return transcript-ready replacement metadata."""

    before = [_normalize_result_content(result) for _definition, result, _context in items]
    total_raw_chars_before = sum(len(result.raw_content or result.content) for result in before)
    processed = process_tool_result_message_budget(items, max_chars=max_chars, state=state)
    newly_replaced = [
        result.payload["content_replacement"]
        for result in processed
        if result.payload.get("truncation_reason") == "message_budget"
        and isinstance(result.payload.get("content_replacement"), dict)
    ]
    total_model_chars_after = sum(len(result.content) for result in processed)
    return ToolResultBudgetReport(
        results=processed,
        newly_replaced=newly_replaced,
        total_raw_chars_before=total_raw_chars_before,
        total_model_chars_after=total_model_chars_after,
        replaced_count=len(newly_replaced),
        replacement_reason="message_budget" if newly_replaced else None,
    )


def apply_tool_result_message_budget_to_messages(
    messages: list[dict[str, Any]],
    *,
    context: ToolContext,
    max_chars: int = MAX_TOOL_RESULTS_PER_MESSAGE_CHARS,
    state: ContentReplacementState | None = None,
    skip_tool_names: set[str] | None = None,
) -> MessageToolResultBudgetReport:
    """Apply aggregate budget directly to transcript-style tool_result blocks.

    This mirrors Claude Code's query-loop integration point: the caller can pass the
    message list just before API serialization, then persist ``newly_replaced`` into
    its transcript writer. Only text-like tool_result content is eligible; image/list
    content stays untouched so provider-native blocks are preserved.
    """

    resolved_state = state or create_content_replacement_state()
    groups = _collect_message_tool_result_groups(messages)
    tool_name_by_id = _message_tool_use_name_map(messages) if skip_tool_names else {}
    normalized_skip_tool_names = {name.lower() for name in skip_tool_names or set()}
    replacement_by_id: dict[str, str] = {}
    newly_replaced: list[dict[str, Any]] = []
    total_raw_chars_before = sum(candidate.size for group in groups for candidate in group)

    for group in groups:
        fresh: list[_MessageToolResultCandidate] = []
        visible_size = 0
        for candidate in group:
            replacement = resolved_state.replacements.get(candidate.tool_use_id)
            if replacement is not None:
                replacement_by_id[candidate.tool_use_id] = replacement
                visible_size += len(replacement)
                continue
            if candidate.tool_use_id in resolved_state.seen_ids:
                visible_size += candidate.size
                continue
            fresh.append(candidate)
            visible_size += candidate.size

        skipped = [
            candidate
            for candidate in fresh
            if tool_name_by_id.get(candidate.tool_use_id, "").lower()
            in normalized_skip_tool_names
        ]
        for candidate in skipped:
            resolved_state.seen_ids.add(candidate.tool_use_id)
        skipped_ids = {candidate.tool_use_id for candidate in skipped}
        eligible_fresh = [
            candidate
            for candidate in fresh
            if candidate.tool_use_id not in skipped_ids
        ]

        selected = _select_message_candidates_to_replace(
            eligible_fresh,
            initial_size=visible_size,
            max_chars=max_chars,
        )
        selected_ids = {candidate.tool_use_id for candidate in selected}

        for candidate in group:
            resolved_state.seen_ids.add(candidate.tool_use_id)
            if candidate.tool_use_id not in selected_ids:
                continue
            candidate_context = ToolContext(
                workspace_root=context.workspace_root,
                run_id=context.run_id,
                session_id=context.session_id,
                tool_use_id=candidate.tool_use_id,
            )
            persisted = persist_tool_result(candidate.content, "tool_result", candidate_context)
            replacement = build_large_tool_result_message(persisted)
            replacement_by_id[candidate.tool_use_id] = replacement
            resolved_state.replacements[candidate.tool_use_id] = replacement
            record = _replacement_record(
                context=candidate_context,
                replacement=replacement,
                reason="message_budget",
                persisted=persisted,
            )
            _append_replacement_record(context, record)
            newly_replaced.append(record)

    output_messages = (
        _replace_message_tool_result_contents(messages, replacement_by_id)
        if replacement_by_id
        else messages
    )
    total_model_chars_after = _message_tool_result_model_size(output_messages)
    return MessageToolResultBudgetReport(
        messages=output_messages,
        newly_replaced=newly_replaced,
        total_raw_chars_before=total_raw_chars_before,
        total_model_chars_after=total_model_chars_after,
        replaced_count=len(newly_replaced),
        replacement_reason="message_budget" if newly_replaced else None,
    )


def _collect_message_tool_result_groups(
    messages: list[dict[str, Any]],
) -> list[list[_MessageToolResultCandidate]]:
    groups: list[list[_MessageToolResultCandidate]] = []
    current: list[_MessageToolResultCandidate] = []
    seen_assistant_ids: set[str] = set()

    def flush() -> None:
        nonlocal current
        if current:
            groups.append(current)
        current = []

    for message_index, message in enumerate(messages):
        if _message_type(message) == "user":
            for block_index, block in enumerate(_message_content_blocks(message)):
                candidate = _message_tool_result_candidate(
                    block,
                    group_index=len(groups),
                    message_index=message_index,
                    block_index=block_index,
                )
                if candidate is not None:
                    current.append(candidate)
        elif _message_type(message) == "assistant":
            assistant_id = _assistant_message_id(message)
            if assistant_id not in seen_assistant_ids:
                flush()
                seen_assistant_ids.add(assistant_id)
    flush()
    return groups


def _message_tool_use_name_map(messages: list[dict[str, Any]]) -> dict[str, str]:
    tool_names: dict[str, str] = {}
    for message in messages:
        if _message_type(message) != "assistant":
            continue
        for block in _message_content_blocks(message):
            if not isinstance(block, dict) or block.get("type") != "tool_use":
                continue
            tool_use_id = block.get("id")
            tool_name = block.get("name")
            if isinstance(tool_use_id, str) and isinstance(tool_name, str):
                tool_names[_safe_name(tool_use_id)] = tool_name
    return tool_names


def _message_tool_result_candidate(
    block: Any,
    *,
    group_index: int,
    message_index: int,
    block_index: int,
) -> _MessageToolResultCandidate | None:
    if not isinstance(block, dict) or block.get("type") != "tool_result":
        return None
    content = block.get("content")
    if not isinstance(content, str):
        return None
    if _is_empty_result_content(content) or _is_persisted_output(content):
        return None
    tool_use_id = block.get("tool_use_id")
    if not isinstance(tool_use_id, str) or not tool_use_id:
        return None
    return _MessageToolResultCandidate(
        group_index=group_index,
        message_index=message_index,
        block_index=block_index,
        tool_use_id=_safe_name(tool_use_id),
        content=content,
        size=len(content),
    )


def _select_message_candidates_to_replace(
    candidates: list[_MessageToolResultCandidate],
    *,
    initial_size: int,
    max_chars: int,
) -> list[_MessageToolResultCandidate]:
    selected: list[_MessageToolResultCandidate] = []
    remaining_size = initial_size
    for candidate in sorted(candidates, key=lambda item: item.size, reverse=True):
        if remaining_size <= max_chars:
            break
        selected.append(candidate)
        remaining_size -= candidate.size
    return selected


def _replace_message_tool_result_contents(
    messages: list[dict[str, Any]],
    replacement_by_id: dict[str, str],
) -> list[dict[str, Any]]:
    output: list[dict[str, Any]] = []
    for message in messages:
        if _message_type(message) != "user":
            output.append(message)
            continue
        content = _message_content_blocks(message)
        if not content:
            output.append(message)
            continue
        changed = False
        replaced_content: list[Any] = []
        for block in content:
            if isinstance(block, dict) and block.get("type") == "tool_result":
                tool_use_id = block.get("tool_use_id")
                replacement = (
                    replacement_by_id.get(_safe_name(tool_use_id))
                    if isinstance(tool_use_id, str)
                    else None
                )
                if replacement is not None:
                    replaced_content.append({**block, "content": replacement})
                    changed = True
                    continue
            replaced_content.append(block)
        if not changed:
            output.append(message)
            continue
        output.append(_replace_message_content(message, replaced_content))
    return output


def _message_tool_result_model_size(messages: list[dict[str, Any]]) -> int:
    total = 0
    for message in messages:
        if _message_type(message) != "user":
            continue
        for block in _message_content_blocks(message):
            if isinstance(block, dict) and block.get("type") == "tool_result":
                content = block.get("content")
                if isinstance(content, str):
                    total += len(content)
    return total


def _message_type(message: dict[str, Any]) -> str:
    value = message.get("type") or message.get("role")
    return str(value or "")


def _message_content_blocks(message: dict[str, Any]) -> list[Any]:
    nested = message.get("message")
    if isinstance(nested, dict) and isinstance(nested.get("content"), list):
        return nested["content"]
    content = message.get("content")
    return content if isinstance(content, list) else []


def _replace_message_content(message: dict[str, Any], content: list[Any]) -> dict[str, Any]:
    nested = message.get("message")
    if isinstance(nested, dict) and isinstance(nested.get("content"), list):
        return {**message, "message": {**nested, "content": content}}
    return {**message, "content": content}


def _assistant_message_id(message: dict[str, Any]) -> str:
    nested = message.get("message")
    if isinstance(nested, dict) and isinstance(nested.get("id"), str):
        return nested["id"]
    value = message.get("id")
    return value if isinstance(value, str) else ""


def _total_raw_size(items: list[tuple[ToolDefinition, ToolResult, ToolContext]]) -> int:
    return sum(len(result.raw_content or result.content) for _, result, _ in items)


def _tool_results_dir(context: ToolContext) -> Path:
    session_key = context.run_id or context.session_id or "local"
    return resolve_workspace_path(
        context.workspace_root,
        str(Path(".codeagent") / TOOL_RESULTS_SUBDIR / _safe_name(session_key)),
    )


def _tool_result_filename(content: str, tool_name: str, context: ToolContext) -> str:
    if context.tool_use_id:
        return f"{_safe_name(context.tool_use_id)}.txt"
    return f"{_stable_tool_result_id(content, tool_name)}.txt"


def _write_unique_text_result(base_path: Path, content: str, tool_name: str) -> Path:
    for path in _candidate_text_result_paths(base_path, content, tool_name):
        try:
            with path.open("x", encoding="utf-8", errors="replace") as file:
                file.write(content)
            return path
        except FileExistsError:
            if path.read_text(encoding="utf-8", errors="replace") == content:
                return path
            continue
    raise RuntimeError(f"Could not allocate persisted tool result path: {base_path}")


def _candidate_text_result_paths(base_path: Path, content: str, tool_name: str) -> list[Path]:
    digest = hashlib.sha256(
        f"{tool_name}\0{content}".encode("utf-8", errors="replace")
    ).hexdigest()
    candidates = [base_path]
    for size in range(8, 33, 8):
        candidates.append(base_path.with_name(f"{base_path.stem}-{digest[:size]}{base_path.suffix}"))
    return candidates


def _stable_tool_result_id(content: str, tool_name: str) -> str:
    digest = hashlib.sha256(content.encode("utf-8", errors="replace")).hexdigest()[:12]
    return f"{_safe_name(tool_name)}-{digest}"


def _replace_with_persisted_output(
    result: ToolResult,
    persisted: PersistedToolResult,
    *,
    context: ToolContext,
    reason: str,
    threshold: int,
) -> ToolResult:
    model_content = build_large_tool_result_message(persisted)
    display_content = result.display_content or generate_preview(
        result.raw_content or result.content,
        PREVIEW_SIZE_CHARS,
    )[0]
    replacement_record = _replacement_record(
        context=context,
        replacement=model_content,
        reason=reason,
        persisted=persisted,
    )
    _append_replacement_record(context, replacement_record)
    payload = {
        **result.payload,
        "truncated": True,
        "truncation_reason": reason,
        "truncation_threshold": threshold,
        "persisted_output_path": str(persisted.filepath),
        "full_content_path": str(persisted.filepath),
        "persisted_output_size": persisted.original_size,
        "raw_output_path": str(persisted.filepath),
        "preview": persisted.preview,
        "content_preview": persisted.preview,
        "preview_size": len(persisted.preview),
        "original_chars": persisted.original_size,
        "context_token_estimate": max(1, (len(model_content) + 3) // 4),
        "retain_policy": "reference_only",
        "original_content_size": persisted.original_size,
        "model_content": model_content,
        "display_content": display_content,
        "content_replacement": replacement_record,
    }
    return ToolResult(
        success=result.success,
        content=model_content,
        display_content=display_content,
        raw_content=result.raw_content or result.content,
        payload=payload,
        error=result.error,
    )


def _normalize_result_content(result: ToolResult) -> ToolResult:
    raw_content = result.raw_content if result.raw_content is not None else result.content
    content = result.content
    payload = dict(result.payload)
    if _is_empty_result_content(content):
        tool_name = str(payload.get("tool_name") or "tool")
        content = f"({tool_name} completed with no output)"
        payload["empty_result_replaced"] = True
    display_content = result.display_content if result.display_content is not None else content
    if result.display_content is not None and result.raw_content is not None:
        payload = {
            "model_content": content,
            "display_content": display_content,
            **payload,
        }
        return ToolResult(
            success=result.success,
            content=content,
            display_content=display_content,
            raw_content=raw_content,
            payload=payload,
            error=result.error,
        )
    payload = {
        "model_content": content,
        "display_content": display_content,
        **payload,
    }
    return ToolResult(
        success=result.success,
        content=content,
        display_content=display_content,
        raw_content=raw_content,
        payload=payload,
        error=result.error,
    )


def _reapply_persisted_output(result: ToolResult, replacement: str) -> ToolResult:
    normalized = _normalize_result_content(result)
    payload = {
        **normalized.payload,
        "truncated": True,
        "truncation_reason": "message_budget_reapplied",
        "model_content": replacement,
        "content_replacement_reapplied": True,
    }
    return ToolResult(
        success=normalized.success,
        content=replacement,
        display_content=normalized.display_content,
        raw_content=normalized.raw_content,
        payload=payload,
        error=normalized.error,
    )


def _is_persisted_output(value: str) -> bool:
    return value.startswith(PERSISTED_OUTPUT_TAG)


def _is_empty_result_content(value: str) -> bool:
    return value.strip() == ""


def _tool_use_id_for_result(result: ToolResult, context: ToolContext) -> str:
    if context.tool_use_id:
        return _safe_name(context.tool_use_id)
    payload_id = result.payload.get("tool_use_id")
    if isinstance(payload_id, str) and payload_id:
        return _safe_name(payload_id)
    raw_content = result.raw_content or result.content
    tool_name = str(result.payload.get("tool_name") or "tool")
    return _stable_tool_result_id(raw_content, tool_name)


def _replacement_record(
    *,
    context: ToolContext,
    replacement: str,
    reason: str,
    persisted: PersistedToolResult,
) -> dict[str, Any]:
    tool_use_id = context.tool_use_id or persisted.filepath.stem
    return {
        "kind": "tool-result",
        "tool_use_id": tool_use_id,
        "replacement": replacement,
        "reason": reason,
        "persisted_output_path": str(persisted.filepath),
        "full_content_path": str(persisted.filepath),
        "preview": persisted.preview,
        "original_content_size": persisted.original_size,
        "original_chars": persisted.original_size,
        "retain_policy": "reference_only",
    }


def _append_replacement_record(context: ToolContext, record: dict[str, Any]) -> None:
    records_path = _replacement_records_path(context)
    records_path.parent.mkdir(parents=True, exist_ok=True)
    existing = _read_replacement_records(records_path)
    key = (record["kind"], record["tool_use_id"])
    if key in existing:
        return
    with records_path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _read_replacement_records(path: Path) -> set[tuple[str, str]]:
    if not path.exists():
        return set()
    records: set[tuple[str, str]] = set()
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        try:
            value = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict) and isinstance(value.get("tool_use_id"), str):
            records.add((str(value.get("kind") or "tool-result"), value["tool_use_id"]))
    return records


def _replacement_records_path(context: ToolContext) -> Path:
    return _tool_results_dir(context) / "content-replacements.jsonl"


def _safe_name(value: str) -> str:
    normalized = re.sub(r"[^A-Za-z0-9_.-]+", "-", value.strip())
    return normalized.strip(".-") or "unknown"


def _format_size(size: int) -> str:
    if size < 1024:
        return f"{size} B"
    if size < 1024 * 1024:
        return f"{size / 1024:.1f} KB"
    return f"{size / (1024 * 1024):.1f} MB"
