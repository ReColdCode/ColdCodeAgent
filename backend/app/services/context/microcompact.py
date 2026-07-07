from __future__ import annotations

from dataclasses import dataclass

from app.services.context.models import MicroCompactResult
from app.services.context.strategy import (
    MEDIA_PLACEHOLDER,
    MICROCOMPACT_CLEARED_TOOL_RESULT,
    CompactStrategyConfig,
    is_persisted_tool_output,
    summarize_persisted_tool_output,
    summarize_tool_result_by_type,
    truncate_text,
)
from app.services.context.tokens import TokenCounter, get_token_counter


@dataclass(frozen=True)
class MicroCompactedToolResults:
    tool_results: list[str]
    result: MicroCompactResult


class ContextMicroCompactor:
    def __init__(
        self,
        *,
        strategy: CompactStrategyConfig | None = None,
        token_counter: TokenCounter | None = None,
        preserve_recent_tool_results: int = 4,
    ) -> None:
        self.strategy = strategy or CompactStrategyConfig()
        self.token_counter = token_counter or get_token_counter()
        self.preserve_recent_tool_results = max(0, preserve_recent_tool_results)

    def compact_tool_observations(
        self,
        tool_results: list[str],
        *,
        preserve_recent: int | None = None,
    ) -> MicroCompactedToolResults:
        preserve = self.preserve_recent_tool_results if preserve_recent is None else max(0, preserve_recent)
        if not tool_results:
            return MicroCompactedToolResults(
                tool_results=[],
                result=MicroCompactResult(
                    applied=False,
                    diagnostics={
                        "source": "context_microcompact_v1",
                        "skip_reason": "no_tool_results",
                        "preserved_recent_tool_result_count": 0,
                        "older_tool_result_count": 0,
                        "persisted_tool_output_replaced_count": 0,
                        "before_tokens": 0,
                        "after_tokens": 0,
                        "marker": MICROCOMPACT_CLEARED_TOOL_RESULT,
                    },
                ),
            )

        older = tool_results[:-preserve] if preserve else list(tool_results)
        recent = tool_results[-preserve:] if preserve else []
        compacted_older: list[str] = []
        compacted_count = 0
        persisted_replaced_count = 0
        before_tokens = self.token_counter.count_many(tool_results)
        for result in older:
            compacted, changed = self._compact_one(result)
            compacted_older.append(compacted)
            if changed and MICROCOMPACT_CLEARED_TOOL_RESULT in compacted:
                compacted_count += 1
            elif changed and "[Persisted tool output from B layer]" in compacted:
                persisted_replaced_count += 1

        next_tool_results = [*compacted_older, *recent]
        after_tokens = self.token_counter.count_many(next_tool_results)
        skip_reason = None
        if not older:
            skip_reason = "no_old_tool_results"
        elif compacted_count <= 0 and persisted_replaced_count <= 0:
            skip_reason = "no_compactable_old_tool_results"
        return MicroCompactedToolResults(
            tool_results=next_tool_results,
            result=MicroCompactResult(
                applied=compacted_count > 0 or persisted_replaced_count > 0,
                compacted_tool_result_count=compacted_count,
                saved_tokens=max(0, before_tokens - after_tokens),
                diagnostics={
                    "source": "context_microcompact_v1",
                    **({"skip_reason": skip_reason} if skip_reason else {}),
                    "preserved_recent_tool_result_count": len(recent),
                    "older_tool_result_count": len(older),
                    "persisted_tool_output_replaced_count": persisted_replaced_count,
                    "before_tokens": before_tokens,
                    "after_tokens": after_tokens,
                    "marker": MICROCOMPACT_CLEARED_TOOL_RESULT,
                },
            ),
        )

    def _compact_one(self, content: str) -> tuple[str, bool]:
        if is_persisted_tool_output(content):
            summarized = summarize_persisted_tool_output(content)
            return summarized, summarized != content
        cleaned = self._strip_media(content)
        if len(cleaned) <= self.strategy.max_tool_result_chars:
            return cleaned, cleaned != content
        typed_summary = summarize_tool_result_by_type(
            cleaned,
            max_chars=self.strategy.max_summary_item_chars,
        )
        return (
            f"{MICROCOMPACT_CLEARED_TOOL_RESULT} "
            f"original_chars={len(cleaned)} "
            f"summary={typed_summary}",
            True,
        )

    @staticmethod
    def _strip_media(content: str) -> str:
        lowered = content.lower()
        if any(marker in lowered for marker in ("data:image", "<image", "[image]", "<document")):
            return MEDIA_PLACEHOLDER + " " + truncate_text(content, 300)
        return content
