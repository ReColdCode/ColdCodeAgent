from __future__ import annotations

import re
from dataclasses import dataclass

from app.services.context.microcompact import ContextMicroCompactor
from app.services.context.models import AgentContext, CompactResult
from app.services.context.quality import ContextQualityGate
from app.services.context.restore import PostCompactRestoreService
from app.services.context.strategy import (
    COMPACT_BOUNDARY_MARKER,
    COMPACT_CONTINUATION_PREAMBLE,
    MICROCOMPACT_CLEARED_TOOL_RESULT,
    SUMMARY_SECTION_TITLES,
    CompactStrategyConfig,
    build_compact_continuation_message,
    build_key_file_context,
    extract_file_candidates,
    looks_like_pending_work,
    truncate_text,
)
from app.services.context.summarizer import (
    ContextSummarizer,
    ContextSummaryError,
    create_default_summarizer,
)
from app.services.context.thresholds import ContextThresholdState
from app.services.context.tokens import TokenCounter, get_token_counter


@dataclass(frozen=True)
class CompactItem:
    kind: str
    content: str
    index: int

    @property
    def line(self) -> str:
        return f"{self.kind}[{self.index}]: {self.content}"


class ContextCompactor:
    def __init__(
        self,
        strategy: CompactStrategyConfig | None = None,
        summarizer: ContextSummarizer | None = None,
        token_counter: TokenCounter | None = None,
        quality_gate: ContextQualityGate | None = None,
    ) -> None:
        self.strategy = strategy or CompactStrategyConfig()
        self.summarizer = summarizer or create_default_summarizer()
        self.token_counter = token_counter or get_token_counter()
        self.quality_gate = quality_gate or ContextQualityGate()
        self.microcompactor = ContextMicroCompactor(
            strategy=self.strategy,
            token_counter=self.token_counter,
        )
        self.restore_service = PostCompactRestoreService()

    def compact(
        self,
        context: AgentContext,
        *,
        reason: str = "context_budget",
        threshold_state: ContextThresholdState | None = None,
        custom_instructions: str | None = None,
    ) -> AgentContext:
        working = context.working_context
        budget = context.budget

        scoped_messages, skipped_before_boundary = self._messages_after_boundary(
            working.recent_messages
        )
        recent_messages = scoped_messages[-budget.recent_message_count :]
        older_messages = scoped_messages[: -budget.recent_message_count]

        recent_events = working.recent_agent_events[-budget.recent_event_count :]
        older_events = working.recent_agent_events[: -budget.recent_event_count]

        recent_tool_results = working.recent_tool_results[-budget.recent_tool_result_count :]
        older_tool_results = working.recent_tool_results[: -budget.recent_tool_result_count]
        microcompacted_count = context.microcompact_result.compacted_tool_result_count

        removed_items = self._build_removed_items(older_messages, older_events, older_tool_results)
        preserved_items = self._build_preserved_items(
            recent_messages,
            recent_events,
            recent_tool_results,
        )
        removed_items, preserved_items = self._protect_tool_result_boundary(
            removed_items,
            preserved_items,
        )

        removed_items, retry_diagnostics = self._retry_until_under_threshold(
            removed_items,
            preserved_items,
            context=context,
            threshold_state=threshold_state,
        )
        (
            summary_sections,
            summary,
            continuation,
            recent_context,
            summary_diagnostics,
            quality_diagnostics,
            budget_diagnostics,
        ) = self._build_compacted_payload(
            context,
            removed_items,
            preserved_items,
            threshold_state=threshold_state,
            retry_diagnostics=retry_diagnostics,
            custom_instructions=custom_instructions,
        )

        original_messages = [
            *context.environment_context.render(),
            *context.memory_context.render(),
            *context.handoff_context.render(),
            *context.attachment_context.render(),
            *working.render(),
        ]
        compacted_messages = [
            summary,
            *recent_context,
        ]
        compacted_token_estimate = self.token_counter.count_many(compacted_messages)
        restore_result = self.restore_service.restore_sections(context, recent_context)
        context_strategy = context.context_strategy
        context_strategy = type(context_strategy)(
            **{
                **context_strategy.__dict__,
                "mode": "manual_compact" if reason == "manual" else "auto_compact",
                "trigger_reason": reason,
                "after_auto_compact_tokens": compacted_token_estimate,
                "diagnostics": {
                    **context_strategy.diagnostics,
                    "post_compact_restore": restore_result.diagnostics,
                },
            }
        )

        ptl_retry_diagnostics = summary_diagnostics.get("ptl_retry_diagnostics", [])
        if not isinstance(ptl_retry_diagnostics, list):
            ptl_retry_diagnostics = []
        combined_retry_diagnostics = [*retry_diagnostics, *ptl_retry_diagnostics]
        compact_result = CompactResult(
            summary=summary,
            recent_context=recent_context,
            dropped_ranges=self._dropped_ranges(
                skipped_before_boundary,
                removed_items,
            ),
            original_token_estimate=self.token_counter.count_many(original_messages),
            compacted_token_estimate=compacted_token_estimate,
            reason=reason,
            boundary_marker=COMPACT_BOUNDARY_MARKER,
            summary_sections=summary_sections,
            removed_message_count=len(removed_items),
            preserved_message_count=len(preserved_items),
            microcompacted_tool_result_count=microcompacted_count,
            compaction_mode="structured_summary_with_preserved_tail",
            continuation_message=continuation,
            diagnostics={
                "source": "claude_code_aligned_deterministic_mvp",
                "context_strategy": context.context_strategy.__dict__,
                "snip_result": context.snip_result.__dict__,
                "microcompact_result": context.microcompact_result.__dict__,
                "skipped_before_boundary": skipped_before_boundary,
                "api_round_groups": len(self._group_items_by_api_round(removed_items)),
                "recent_message_count": len(recent_messages),
                "recent_event_count": len(recent_events),
                "recent_tool_result_count": len(recent_tool_results),
                "threshold_state": threshold_state.__dict__ if threshold_state else None,
                "retry_diagnostics": combined_retry_diagnostics,
                "compact_retry_count": len(combined_retry_diagnostics),
                "compact_retry_dropped_rounds": sum(
                    int(item.get("dropped_rounds", 0)) for item in combined_retry_diagnostics
                ),
                "compact_fallback_used": summary_diagnostics.get("mode")
                == "fallback_rule_based",
                "summary_diagnostics": summary_diagnostics,
                "quality_diagnostics": quality_diagnostics,
                "budget_diagnostics": budget_diagnostics,
                "post_compact_restore": {
                    "restored_sections": restore_result.restored_sections,
                    "restored_section_count": restore_result.restored_section_count,
                    "restored_files": restore_result.restored_files,
                    "restored_attachments": restore_result.restored_attachments,
                    "restored_tool_outputs": restore_result.restored_tool_outputs,
                    "diagnostics": restore_result.diagnostics,
                },
                "token_counter": self.token_counter.name,
            },
        )
        return AgentContext(
            working_context=context.working_context,
            memory_context=context.memory_context,
            environment_context=context.environment_context,
            attachment_context=context.attachment_context,
            handoff_context=context.handoff_context,
            budget=context.budget,
            compact_result=compact_result,
            snip_result=context.snip_result,
            microcompact_result=context.microcompact_result,
            context_strategy=context_strategy,
        )

    def _messages_after_boundary(self, messages: list[str]) -> tuple[list[str], int]:
        last_boundary_index = -1
        for index, message in enumerate(messages):
            if COMPACT_BOUNDARY_MARKER in message or COMPACT_CONTINUATION_PREAMBLE in message:
                last_boundary_index = index
        if last_boundary_index == -1:
            return messages, 0
        return messages[last_boundary_index + 1 :], last_boundary_index + 1


    @staticmethod
    def _build_removed_items(
        messages: list[str],
        events: list[str],
        tool_results: list[str],
    ) -> list[CompactItem]:
        return [
            *[CompactItem("message", content, index) for index, content in enumerate(messages)],
            *[CompactItem("event", content, index) for index, content in enumerate(events)],
            *[
                CompactItem("tool_result", content, index)
                for index, content in enumerate(tool_results)
            ],
        ]

    @staticmethod
    def _build_preserved_items(
        messages: list[str],
        events: list[str],
        tool_results: list[str],
    ) -> list[CompactItem]:
        return [
            *[
                CompactItem("recent_message", content, index)
                for index, content in enumerate(messages)
            ],
            *[CompactItem("recent_event", content, index) for index, content in enumerate(events)],
            *[
                CompactItem("recent_tool_result", content, index)
                for index, content in enumerate(tool_results)
            ],
        ]

    def _protect_tool_result_boundary(
        self,
        removed_items: list[CompactItem],
        preserved_items: list[CompactItem],
    ) -> tuple[list[CompactItem], list[CompactItem]]:
        if not removed_items or not preserved_items:
            return removed_items, preserved_items
        first = preserved_items[0]
        if not self._looks_like_tool_result(first.content):
            return removed_items, preserved_items
        previous = removed_items[-1]
        if self._looks_like_tool_use(previous.content) or previous.kind in {"event", "message"}:
            return removed_items[:-1], [previous, *preserved_items]
        removed_ids = self._tool_ids(previous.content)
        preserved_ids = self._tool_ids(first.content)
        if removed_ids and preserved_ids and removed_ids & preserved_ids:
            return removed_items[:-1], [previous, *preserved_items]
        return removed_items, preserved_items

    @staticmethod
    def _looks_like_tool_result(content: str) -> bool:
        lowered = content.lower()
        return "tool_result" in lowered or "工具结果" in lowered

    @staticmethod
    def _looks_like_tool_use(content: str) -> bool:
        lowered = content.lower()
        return "tool_use" in lowered or "tool_call" in lowered or "工具调用" in lowered

    @staticmethod
    def _tool_ids(content: str) -> set[str]:
        return set(
            re.findall(
                r"(?:tool_call_id|tool_use_id|tool_result_id|id)\s*[:=]\s*([A-Za-z0-9_.:-]+)",
                content,
            )
        )

    def _build_summary_sections(
        self,
        removed_items: list[CompactItem],
        preserved_items: list[CompactItem],
    ) -> dict[str, str]:
        removed_text = "\n".join(item.line for item in removed_items)
        preserved_text = "\n".join(item.line for item in preserved_items)
        all_text = "\n".join([removed_text, preserved_text])
        user_messages = [
            item.content
            for item in removed_items
            if item.kind == "message" and not self._looks_like_tool_result(item.content)
        ]
        files = extract_file_candidates(all_text, limit=self.strategy.key_file_limit)
        pending = [
            truncate_text(item.content, self.strategy.max_summary_item_chars)
            for item in [*removed_items, *preserved_items]
            if looks_like_pending_work(item.content)
        ][: self.strategy.pending_item_limit]
        timeline = [
            f"- {truncate_text(item.line, self.strategy.max_summary_item_chars)}"
            for item in removed_items[-self.strategy.max_timeline_items :]
        ]
        current_work = (
            truncate_text(preserved_items[-1].content, self.strategy.max_summary_item_chars)
            if preserved_items
            else "No recent preserved work."
        )

        return {
            "Primary Request and Intent": self._bullet_lines(user_messages[-3:])
            or "No explicit user messages were compacted.",
            "Key Technical Concepts": self._infer_concepts(all_text),
            "Files and Code Sections": self._bullet_lines(files) or "No file paths detected.",
            "Errors and Fixes": self._infer_errors(removed_items),
            "Problem Solving": (
                f"Compacted {len(removed_items)} older context items and preserved "
                f"{len(preserved_items)} recent items for continuation."
            ),
            "All User Messages": self._bullet_lines(user_messages)
            or "No user messages were compacted.",
            "Pending Tasks": self._bullet_lines(pending) or "No explicit pending tasks detected.",
            "Current Work": current_work,
            "Optional Next Step": self._infer_next_step(pending, current_work),
            "Skill Evidence": self._infer_skill_evidence(removed_items, preserved_items),
            "Key Timeline": "\n".join(timeline) if timeline else "No compacted timeline items.",
        }

    @staticmethod
    def _bullet_lines(items: list[str]) -> str:
        return "\n".join(f"- {item}" for item in items if item)

    def _infer_concepts(self, text: str) -> str:
        concepts = []
        markers = {
            "context compaction": ("compact", "压缩"),
            "tool execution": ("tool", "工具"),
            "approval policy": ("approval", "审批"),
            "workspace security": ("workspace", "工作区"),
            "memory retrieval": ("memory", "记忆"),
            "model summarization": ("summary", "summarizer", "摘要"),
            "token counting": ("token", "tokenizer", "分词"),
        }
        lowered = text.lower()
        for label, needles in markers.items():
            if any(needle in lowered for needle in needles):
                concepts.append(label)
        return self._bullet_lines(concepts) or "- general conversation state"

    def _infer_errors(self, items: list[CompactItem]) -> str:
        errors = [
            truncate_text(item.content, self.strategy.max_summary_item_chars)
            for item in items
            if any(
                marker in item.content.lower()
                for marker in ("error", "failed", "traceback", "失败", "错误")
            )
        ]
        return self._bullet_lines(errors[:5]) or "No errors detected in compacted context."

    def _infer_skill_evidence(
        self,
        removed_items: list[CompactItem],
        preserved_items: list[CompactItem],
    ) -> str:
        items = [
            item
            for item in [*removed_items, *preserved_items]
            if not self._is_internal_context_artifact(item.content)
        ]
        evidence: list[str] = []
        tool_lines = [
            self._sanitize_evidence_line(item.content)
            for item in items
            if (
                item.kind in {"tool_result", "recent_tool_result"}
                or self._looks_like_tool_use(item.content)
                or self._looks_like_tool_result(item.content)
            )
        ]
        validation_lines = [
            self._sanitize_evidence_line(item.content)
            for item in items
            if any(
                marker in item.content.lower()
                for marker in (
                    "pytest",
                    "npm run build",
                    "ruff",
                    "passed",
                    "tests passed",
                    "验证通过",
                    "构建通过",
                    "测试通过",
                )
            )
            and item.kind in {"tool_result", "recent_tool_result", "message", "recent_message"}
        ]
        correction_lines = [
            self._sanitize_evidence_line(item.content)
            for item in items
            if item.kind in {"message", "recent_message"} and any(
                marker in item.content.lower()
                for marker in (
                    "纠正",
                    "测试人员",
                    "反馈",
                    "不对",
                    "应该",
                    "wrong",
                    "correct",
                    "should",
                )
            )
        ]
        approval_lines = [
            self._approval_summary(item.content)
            for item in items
            if self._looks_like_approval(item.content)
        ]
        if tool_lines:
            evidence.append(
                f"Tool chain: {truncate_text(' -> '.join(tool_lines[-6:]), self.strategy.max_summary_item_chars)}"
            )
        if validation_lines:
            evidence.append(
                f"Validation: {truncate_text(' | '.join(validation_lines[-3:]), self.strategy.max_summary_item_chars)}"
            )
        if correction_lines:
            evidence.append(
                f"Corrections/feedback: {truncate_text(' | '.join(correction_lines[-3:]), self.strategy.max_summary_item_chars)}"
            )
        if approval_lines:
            evidence.append(
                f"Approval records: {truncate_text(' | '.join([line for line in approval_lines[-3:] if line]), self.strategy.max_summary_item_chars)}"
            )
        return self._bullet_lines(evidence) or "No reusable skill evidence detected."

    @staticmethod
    def _is_internal_context_artifact(content: str) -> bool:
        lowered = content.lower()
        return any(
            marker in lowered
            for marker in (
                "context_compacted",
                "context_report_generated",
                "post_compact_cleanup",
                "compact_result",
                "context_strategy",
                "post_compact_restore",
                "<summary>",
                "no explicit user messages were compacted",
            )
        )

    @staticmethod
    def _sanitize_evidence_line(content: str) -> str:
        text = str(content)
        text = re.sub(r"\s*payload=\{.*", "", text)
        text = re.sub(r"\s*\{[^\n]{240,}\}", "", text)
        return text

    @staticmethod
    def _looks_like_approval(content: str) -> bool:
        lowered = content.lower()
        return any(marker in lowered for marker in ("approval_request", "approval_resolved", "审批"))

    @staticmethod
    def _approval_summary(content: str) -> str:
        lowered = content.lower()
        if "approval_resolved" in lowered or "approved" in lowered or "通过" in lowered:
            state = "approval_resolved"
        elif "rejected" in lowered or "拒绝" in lowered:
            state = "approval_rejected"
        else:
            state = "approval_requested"
        tool_match = re.search(r"(?:tool_name|tool)\s*[:=]\s*['\"]?([A-Za-z0-9_.:-]+)", content)
        risk_match = re.search(r"(?:risk_level|required_permission|permission)\s*[:=]\s*['\"]?([A-Za-z0-9_.:-]+)", content)
        parts = [state]
        if tool_match:
            parts.append(f"tool={tool_match.group(1)}")
        if risk_match:
            parts.append(f"risk={risk_match.group(1)}")
        return " ".join(parts)

    @staticmethod
    def _infer_next_step(pending: list[str], current_work: str) -> str:
        if pending:
            return pending[-1]
        return f"Continue from current work: {current_work}"

    @staticmethod
    def _render_summary(sections: dict[str, str]) -> str:
        lines = ["<summary>"]
        for index, title in enumerate(SUMMARY_SECTION_TITLES, start=1):
            lines.append(f"{index}. {title}:")
            lines.append(sections.get(title, ""))
            lines.append("")
        if sections.get("Key Timeline"):
            lines.append("Key Timeline:")
            lines.append(sections["Key Timeline"])
            lines.append("")
        lines.append("</summary>")
        return "\n".join(lines)

    @staticmethod
    def _render_preserved_context(items: list[CompactItem]) -> list[str]:
        if not items:
            return []
        sections: dict[str, list[str]] = {}
        for item in items:
            sections.setdefault(item.kind, []).append(item.content)
        return [f"{kind}:\n" + "\n".join(values) for kind, values in sections.items()]

    @staticmethod
    def _group_items_by_api_round(items: list[CompactItem]) -> list[list[CompactItem]]:
        groups: list[list[CompactItem]] = []
        current: list[CompactItem] = []
        for item in items:
            lowered = item.content.lower()
            starts_assistant_round = (
                ("assistant" in lowered or "tool_call" in lowered or "tool_use" in lowered)
                and current
            )
            if starts_assistant_round:
                groups.append(current)
                current = [item]
            else:
                current.append(item)
        if current:
            groups.append(current)
        return groups

    @staticmethod
    def _dropped_ranges(
        skipped_before_boundary: int,
        removed_items: list[CompactItem],
    ) -> list[str]:
        ranges = []
        if skipped_before_boundary:
            ranges.append(f"messages[0:{skipped_before_boundary}] already before compact boundary")
        by_kind: dict[str, int] = {}
        for item in removed_items:
            by_kind[item.kind] = by_kind.get(item.kind, 0) + 1
        ranges.extend(f"{kind}[0:{count}]" for kind, count in sorted(by_kind.items()))
        return ranges

    def _build_compacted_payload(
        self,
        context: AgentContext,
        removed_items: list[CompactItem],
        preserved_items: list[CompactItem],
        *,
        threshold_state: ContextThresholdState | None = None,
        retry_diagnostics: list[dict[str, object]] | None = None,
        custom_instructions: str | None = None,
    ) -> tuple[
        dict[str, str],
        str,
        str,
        list[str],
        dict[str, str],
        dict[str, object],
        dict[str, object],
    ]:
        summary_sections = self._build_summary_sections(removed_items, preserved_items)
        fallback_summary = self._render_summary(summary_sections)
        transcript = "\n".join([item.line for item in [*removed_items, *preserved_items]])
        diagnostics = {"summarizer": self.summarizer.name, "mode": "model"}
        summary, diagnostics, retry_diagnostics = self._summarize_with_ptl_retry(
            transcript_items=[*removed_items, *preserved_items],
            fallback_summary=fallback_summary,
            retry_diagnostics=retry_diagnostics or [],
            custom_instructions=custom_instructions,
            structured_rounds=self._structured_rounds(context),
        )
        summary = self._attach_protected_tool_summaries(summary, removed_items)
        continuation = build_compact_continuation_message(
            summary,
            suppress_follow_up_questions=True,
            recent_messages_preserved=bool(preserved_items),
        )
        key_file_context = build_key_file_context(
            [item.content for item in [*removed_items, *preserved_items]],
            limit=self.strategy.key_file_limit,
            max_chars=self.strategy.key_file_context_chars,
        )
        protected_items = self.quality_gate.collect_protected_items(
            removed_lines=[item.line for item in removed_items],
            preserved_lines=[item.line for item in preserved_items],
        )
        recent_context = [
            *context.environment_context.render(),
            *context.memory_context.render(),
            *context.handoff_context.render(),
            *context.attachment_context.render(),
            continuation,
            *([key_file_context] if key_file_context else []),
            *self._render_preserved_context(preserved_items),
        ]
        quality_report = self.quality_gate.validate(
            summary=summary,
            recent_context=recent_context,
            protected_items=protected_items,
        )
        protected_context = self.quality_gate.build_protected_context_block(
            protected_items,
            quality_report.missing_required,
        )
        if protected_context:
            insert_index = 3 if len(recent_context) >= 3 else len(recent_context)
            recent_context.insert(insert_index, protected_context)
        quality_diagnostics = {
            "ok": quality_report.ok,
            "protected_count": quality_report.protected_count,
            "coverage_ratio": quality_report.coverage_ratio,
            "missing_required": [
                {"kind": item.kind, "value": item.value, "source": item.source}
                for item in quality_report.missing_required
            ],
            "checks": quality_report.checks,
            "protected_context_attached": protected_context is not None,
        }
        recent_context, budget_report = self.quality_gate.enforce_token_budget(
            recent_context=recent_context,
            token_counter=self.token_counter,
            fixed_context=[summary],
            target_threshold=context.budget.token_budget,
            blocking_threshold=(
                threshold_state.blocking_threshold
                if threshold_state is not None
                else None
            ),
        )
        budget_diagnostics = {
            "ok": budget_report.ok,
            "token_estimate": budget_report.token_estimate,
            "target_threshold": budget_report.target_threshold,
            "blocking_threshold": budget_report.blocking_threshold,
            "trimmed_context_items": budget_report.trimmed_context_items,
            "final_context_items": budget_report.final_context_items,
        }
        if key_file_context:
            diagnostics["key_file_context"] = "attached"
        return (
            summary_sections,
            summary,
            continuation,
            recent_context,
            diagnostics,
            quality_diagnostics,
            budget_diagnostics,
        )

    def _summarize_with_ptl_retry(
        self,
        *,
        transcript_items: list[CompactItem],
        fallback_summary: str,
        retry_diagnostics: list[dict[str, object]],
        custom_instructions: str | None = None,
        structured_rounds: list[dict[str, object]] | None = None,
    ) -> tuple[str, dict[str, object], list[dict[str, object]]]:
        current_items = list(transcript_items)
        for attempt in range(0, self.strategy.max_compaction_retries + 1):
            transcript = "\n".join(item.line for item in current_items)
            try:
                summary = self.summarizer.summarize(
                    transcript=transcript,
                    fallback_summary=fallback_summary,
                    custom_instructions=custom_instructions,
                )
                return (
                    summary,
                    {
                        "summarizer": self.summarizer.name,
                        "mode": "model",
                        "ptl_retry_count": attempt,
                        "ptl_retry_diagnostics": retry_diagnostics,
                    },
                    retry_diagnostics,
                )
            except ContextSummaryError as exc:
                if not self._is_prompt_too_long_error(str(exc)):
                    return (
                        fallback_summary,
                        {
                            "summarizer": self.summarizer.name,
                            "mode": "fallback_rule_based",
                            "error": str(exc),
                            "ptl_retry_count": attempt,
                            "ptl_retry_diagnostics": retry_diagnostics,
                        },
                        retry_diagnostics,
                    )
                groups = self._group_items_for_retry(
                    current_items,
                    structured_rounds=structured_rounds or [],
                )
                if len(groups) < 2 or attempt >= self.strategy.max_compaction_retries:
                    return (
                        fallback_summary,
                        {
                            "summarizer": self.summarizer.name,
                            "mode": "fallback_rule_based",
                            "error": str(exc),
                            "ptl_retry_count": attempt,
                            "fallback_reason": "prompt_too_long_retry_exhausted",
                            "ptl_retry_diagnostics": retry_diagnostics,
                        },
                        retry_diagnostics,
                    )
                drop_count = max(1, int(len(groups) * self.strategy.ptl_retry_drop_fraction))
                drop_count = min(drop_count, len(groups) - 1)
                dropped_items = sum(len(group) for group in groups[:drop_count])
                current_items = [item for group in groups[drop_count:] for item in group]
                retry_diagnostics.append(
                    {
                        "attempt": attempt + 1,
                        "reason": "prompt_too_long",
                        "grouping_basis": "structured_rounds"
                        if structured_rounds
                        else "text_heuristic_rounds",
                        "dropped_rounds": drop_count,
                        "dropped_items": dropped_items,
                        "remaining_items": len(current_items),
                    }
                )
        return (
            fallback_summary,
            {
                "summarizer": self.summarizer.name,
                "mode": "fallback_rule_based",
                "error": "prompt_too_long_retry_exhausted",
            },
            retry_diagnostics,
        )

    @staticmethod
    def _structured_rounds(context: AgentContext) -> list[dict[str, object]]:
        diagnostics = getattr(context.context_strategy, "diagnostics", {}) or {}
        rounds = diagnostics.get("rounds") if isinstance(diagnostics, dict) else None
        if not isinstance(rounds, dict):
            return []
        values = rounds.get("rounds")
        return [item for item in values if isinstance(item, dict)] if isinstance(values, list) else []

    def _group_items_for_retry(
        self,
        items: list[CompactItem],
        *,
        structured_rounds: list[dict[str, object]],
    ) -> list[list[CompactItem]]:
        if not structured_rounds:
            return self._group_items_by_api_round(items)
        groups: list[list[CompactItem]] = []
        remaining = list(items)
        round_count = max(1, len(structured_rounds))
        chunk_size = max(1, len(remaining) // round_count)
        for index in range(round_count):
            if not remaining:
                break
            if index == round_count - 1:
                groups.append(remaining)
                remaining = []
            else:
                groups.append(remaining[:chunk_size])
                remaining = remaining[chunk_size:]
        return [group for group in groups if group]

    @staticmethod
    def _is_prompt_too_long_error(value: str) -> bool:
        lowered = value.lower()
        return any(
            marker in lowered
            for marker in (
                "prompt too long",
                "context length",
                "maximum context",
                "too many tokens",
                "token limit",
                "上下文过长",
                "超出上下文",
            )
        )

    def _attach_protected_tool_summaries(
        self,
        summary: str,
        removed_items: list[CompactItem],
    ) -> str:
        protected = self._protected_tool_summary_lines(removed_items)
        if not protected:
            return summary
        block = "\n".join(["Protected Tool Result Summaries:", *protected, ""])
        if block in summary:
            return summary
        closing = "</summary>"
        if closing in summary:
            return summary.replace(closing, block + closing, 1)
        return summary.rstrip() + "\n\n" + block.rstrip()

    def _protected_tool_summary_lines(self, removed_items: list[CompactItem]) -> list[str]:
        lines: list[str] = []
        for item in removed_items:
            if item.kind != "tool_result":
                continue
            content = item.content.strip()
            if not self._is_protected_tool_summary(content):
                continue
            lines.append(
                f"- tool_result[{item.index}]: "
                f"{truncate_text(content, self.strategy.max_summary_item_chars * 2)}"
            )
        return lines[:8]

    @staticmethod
    def _is_protected_tool_summary(content: str) -> bool:
        lowered = content.lower()
        return (
            MICROCOMPACT_CLEARED_TOOL_RESULT in content
            or "[Persisted tool output from B layer]" in content
            or "shell result" in lowered
            or "grep_project result" in lowered
            or "glob_files result" in lowered
            or "read_file result" in lowered
            or "file edit result" in lowered
        )

    def _retry_until_under_threshold(
        self,
        removed_items: list[CompactItem],
        preserved_items: list[CompactItem],
        *,
        context: AgentContext,
        threshold_state: ContextThresholdState | None,
    ) -> tuple[list[CompactItem], list[dict[str, int]]]:
        if threshold_state is None:
            return removed_items, []
        diagnostics: list[dict[str, int]] = []
        current_removed = removed_items
        for attempt in range(1, self.strategy.max_compaction_retries + 1):
            (
                _sections,
                _summary,
                _continuation,
                recent_context,
                _diagnostics,
                _quality_diagnostics,
                _budget_diagnostics,
            ) = self._build_compacted_payload(
                context,
                current_removed,
                preserved_items,
                threshold_state=threshold_state,
            )
            token_estimate = self.token_counter.count_many(recent_context)
            diagnostics.append(
                {
                    "attempt": attempt,
                    "removed_items": len(current_removed),
                    "post_compact_token_estimate": token_estimate,
                    "blocking_threshold": threshold_state.blocking_threshold,
                }
            )
            if token_estimate < threshold_state.blocking_threshold:
                return current_removed, diagnostics
            groups = self._group_items_by_api_round(current_removed)
            if len(groups) < 2:
                return current_removed, diagnostics
            drop_count = max(1, int(len(groups) * self.strategy.ptl_retry_drop_fraction))
            drop_count = min(drop_count, len(groups) - 1)
            current_removed = [item for group in groups[drop_count:] for item in group]
        return current_removed, diagnostics

