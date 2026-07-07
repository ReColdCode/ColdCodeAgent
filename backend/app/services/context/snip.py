from __future__ import annotations

from dataclasses import dataclass

from app.services.context.models import ContextRound, ContextSnipResult
from app.services.context.thresholds import ContextThresholdState
from app.services.context.tokens import TokenCounter, get_token_counter

SNIP_BOUNDARY_PREFIX = "[Snipped earlier conversation:"


@dataclass(frozen=True)
class SnippedMessages:
    messages: list[str]
    result: ContextSnipResult


class ContextSnipService:
    def __init__(
        self,
        *,
        token_counter: TokenCounter | None = None,
        min_rounds: int = 8,
        preserve_recent_rounds: int = 4,
        max_rounds: int = 6,
    ) -> None:
        self.token_counter = token_counter or get_token_counter()
        self.min_rounds = max(2, min_rounds)
        self.preserve_recent_rounds = max(1, preserve_recent_rounds)
        self.max_rounds = max(1, max_rounds)

    def apply(
        self,
        messages: list[str],
        *,
        threshold_state: ContextThresholdState,
        rounds: list[ContextRound] | None = None,
        force_pre_auto_compact: bool = False,
        handoff_first_turn: bool = False,
        preserve_full_history: bool = False,
    ) -> SnippedMessages:
        if preserve_full_history:
            return self._unchanged(messages, "preserve_full_history")
        if handoff_first_turn:
            return self._unchanged(messages, "handoff_first_turn")
        if len(messages) < self.min_rounds and not rounds:
            return self._unchanged(messages, "not_enough_rounds")
        if not force_pre_auto_compact and (
            not threshold_state.above_warning or threshold_state.above_auto_compact
        ):
            return self._unchanged(messages, "outside_snip_threshold")
        if rounds:
            return self._apply_round_snip(messages, rounds=rounds, threshold_state=threshold_state)
        return self._apply_message_snip(messages)

    def _apply_message_snip(self, messages: list[str]) -> SnippedMessages:
        cutoff = max(0, len(messages) - self.preserve_recent_rounds)
        candidates = messages[:cutoff]
        if not candidates:
            return self._unchanged(messages, "no_candidate_rounds")

        snip_count = min(self.max_rounds, len(candidates))
        snipped = candidates[:snip_count]
        retained_old = candidates[snip_count:]
        recent = messages[cutoff:]
        saved_tokens = self.token_counter.count_many(snipped)
        boundary = self._boundary(snip_count, saved_tokens)
        next_messages = [boundary, *retained_old, *recent]
        return SnippedMessages(
            messages=next_messages,
            result=ContextSnipResult(
                applied=True,
                snipped_rounds=[f"message[{index}]" for index in range(snip_count)],
                preserved_rounds=[f"message[{index}]" for index in range(snip_count, len(messages))],
                saved_tokens=saved_tokens,
                boundary_messages=[boundary],
                reasons={
                    f"message[{index}]": "obsolete_or_low_relevance"
                    for index in range(snip_count)
                },
                diagnostics={
                    "source": "deterministic_message_snip_v1",
                    "model_used": False,
                    "min_rounds": self.min_rounds,
                    "preserve_recent_rounds": self.preserve_recent_rounds,
                    "max_rounds": self.max_rounds,
                    "original_message_count": len(messages),
                    "result_message_count": len(next_messages),
                },
            ),
        )

    def _apply_round_snip(
        self,
        messages: list[str],
        *,
        rounds: list[ContextRound],
        threshold_state: ContextThresholdState,
    ) -> SnippedMessages:
        if len(rounds) < self.min_rounds:
            return self._unchanged(messages, "not_enough_structured_rounds")
        cutoff = max(0, len(rounds) - self.preserve_recent_rounds)
        candidates = rounds[:cutoff]
        safe_candidates = [item for item in candidates if self._round_is_safe_to_snip(item)]
        if not safe_candidates:
            return self._unchanged(messages, "no_safe_structured_rounds")
        selected = safe_candidates[: self.max_rounds]
        selected_ids = {item.round_id for item in selected}
        saved_tokens = sum(item.token_estimate for item in selected)
        boundary = self._boundary(len(selected), saved_tokens)

        retained_messages = [
            message
            for index, message in enumerate(messages)
            if f"message[{index}]" not in selected_ids
        ]
        text_removed = len(retained_messages) != len(messages)
        next_messages = [boundary, *retained_messages]
        return SnippedMessages(
            messages=next_messages,
            result=ContextSnipResult(
                applied=True,
                snipped_rounds=[item.round_id for item in selected],
                preserved_rounds=[item.round_id for item in rounds if item.round_id not in selected_ids],
                saved_tokens=saved_tokens,
                boundary_messages=[boundary],
                reasons={item.round_id: "obsolete_or_low_relevance" for item in selected},
                diagnostics={
                    "source": "structured_round_snip_v1",
                    "model_used": False,
                    "round_count": len(rounds),
                    "safe_candidate_count": len(safe_candidates),
                    "selected_round_count": len(selected),
                    "original_message_count": len(messages),
                    "result_message_count": len(next_messages),
                    "warning_threshold": threshold_state.warning_threshold,
                    "auto_compact_threshold": threshold_state.auto_compact_threshold,
                    "text_removed": text_removed,
                    "text_removed_reason": ""
                    if text_removed
                    else "structured_rounds_are_not_chat_message_based",
                },
            ),
        )

    @staticmethod
    def _round_is_safe_to_snip(round_item: ContextRound) -> bool:
        calls = set(round_item.tool_call_ids)
        results = set(round_item.tool_result_ids)
        if calls or results:
            return calls == results
        return True

    @staticmethod
    def _boundary(count: int, saved_tokens: int) -> str:
        return (
            f"{SNIP_BOUNDARY_PREFIX} {count} rounds removed, "
            f"reason=obsolete_or_low_relevance, saved≈{saved_tokens} tokens]"
        )

    @staticmethod
    def _unchanged(messages: list[str], reason: str) -> SnippedMessages:
        return SnippedMessages(
            messages=messages,
            result=ContextSnipResult(
                applied=False,
                diagnostics={
                    "source": "deterministic_snip_v1",
                    "skip_reason": reason,
                    "model_used": False,
                },
            ),
        )
