from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ContextThresholdState:
    token_usage: int
    effective_context_window: int
    reserved_output_tokens: int
    auto_compact_buffer_tokens: int
    auto_compact_threshold: int
    warning_threshold: int
    error_threshold: int
    blocking_threshold: int
    threshold_basis: str
    percent_left: int
    above_warning: bool
    above_error: bool
    above_auto_compact: bool
    at_blocking_limit: bool


class ContextThresholdPolicy:
    """Claude Code-style threshold policy adapted to the MVP token budget.

    Claude Code reserves output room, warns before the limit, triggers auto compact before
    the blocking limit, and keeps manual compact available. This implementation uses the
    configured context budget as the model window and percentage buffers so local tests with
    small budgets behave the same way as production-sized windows.
    """

    def __init__(
        self,
        *,
        output_reserve_ratio: float = 0.10,
        auto_compact_ratio: float = 0.85,
        warning_ratio: float = 0.78,
        error_ratio: float = 0.90,
        blocking_ratio: float = 0.95,
        min_reserved_output_tokens: int = 128,
        reserved_output_tokens: int | None = None,
        auto_compact_buffer_tokens: int | None = None,
    ) -> None:
        self.output_reserve_ratio = output_reserve_ratio
        self.auto_compact_ratio = auto_compact_ratio
        self.warning_ratio = warning_ratio
        self.error_ratio = error_ratio
        self.blocking_ratio = blocking_ratio
        self.min_reserved_output_tokens = min_reserved_output_tokens
        self.fixed_reserved_output_tokens = reserved_output_tokens
        self.fixed_auto_compact_buffer_tokens = auto_compact_buffer_tokens

    def calculate(self, *, token_usage: int, token_budget: int) -> ContextThresholdState:
        effective_window = max(1, token_budget)
        fixed_reserved = self.fixed_reserved_output_tokens
        fixed_buffer = self.fixed_auto_compact_buffer_tokens
        can_use_fixed = (
            fixed_reserved is not None
            and fixed_buffer is not None
            and effective_window > fixed_reserved + fixed_buffer + self.min_reserved_output_tokens
        )
        if can_use_fixed:
            reserved_output = max(1, int(fixed_reserved or 0))
            auto_buffer = max(0, int(fixed_buffer or 0))
            usable_window = max(1, effective_window - reserved_output)
            auto_threshold = max(1, effective_window - reserved_output - auto_buffer)
            threshold_basis = "fixed_buffer"
        else:
            reserved_output = min(
                max(
                    self.min_reserved_output_tokens,
                    int(effective_window * self.output_reserve_ratio),
                ),
                max(1, effective_window // 2),
            )
            usable_window = max(1, effective_window - reserved_output)
            auto_buffer = max(0, usable_window - int(usable_window * self.auto_compact_ratio))
            auto_threshold = max(1, int(usable_window * self.auto_compact_ratio))
            threshold_basis = "scaled_dev_window"
        warning_threshold = max(1, int(usable_window * self.warning_ratio))
        error_threshold = max(1, int(usable_window * self.error_ratio))
        blocking_threshold = max(1, int(usable_window * self.blocking_ratio))
        percent_left = max(0, round(((auto_threshold - token_usage) / auto_threshold) * 100))
        return ContextThresholdState(
            token_usage=token_usage,
            effective_context_window=effective_window,
            reserved_output_tokens=reserved_output,
            auto_compact_buffer_tokens=auto_buffer,
            auto_compact_threshold=auto_threshold,
            warning_threshold=warning_threshold,
            error_threshold=error_threshold,
            blocking_threshold=blocking_threshold,
            threshold_basis=threshold_basis,
            percent_left=percent_left,
            above_warning=token_usage >= warning_threshold,
            above_error=token_usage >= error_threshold,
            above_auto_compact=token_usage >= auto_threshold,
            at_blocking_limit=token_usage >= blocking_threshold,
        )

    def should_auto_compact(self, *, token_usage: int, token_budget: int) -> bool:
        return self.calculate(token_usage=token_usage, token_budget=token_budget).above_auto_compact
