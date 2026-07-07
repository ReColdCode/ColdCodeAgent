from __future__ import annotations

from dataclasses import dataclass, field

from app.services.context.strategy import (
    extract_file_candidates,
    looks_like_pending_work,
    truncate_text,
)
from app.services.context.tokens import TokenCounter


@dataclass(frozen=True)
class ProtectedContextItem:
    kind: str
    value: str
    source: str
    required: bool = True


@dataclass(frozen=True)
class SummaryQualityReport:
    ok: bool
    missing_required: list[ProtectedContextItem] = field(default_factory=list)
    protected_count: int = 0
    coverage_ratio: float = 1.0
    checks: dict[str, bool] = field(default_factory=dict)


@dataclass(frozen=True)
class TokenBudgetReport:
    ok: bool
    token_estimate: int
    target_threshold: int | None
    blocking_threshold: int | None
    trimmed_context_items: int = 0
    final_context_items: int = 0


class ContextQualityGate:
    """Quality gate for compacted context.

    Claude Code's compact prompt explicitly protects user intent, files/code, errors,
    current work, and next steps. This deterministic gate enforces the same invariants
    after summary generation so a weak model summary cannot silently drop critical state.
    """

    def __init__(self, *, max_protected_items: int = 16, max_item_chars: int = 220) -> None:
        self.max_protected_items = max_protected_items
        self.max_item_chars = max_item_chars

    def collect_protected_items(
        self,
        *,
        removed_lines: list[str],
        preserved_lines: list[str],
    ) -> list[ProtectedContextItem]:
        all_lines = [*removed_lines, *preserved_lines]
        items: list[ProtectedContextItem] = []
        items.extend(self._latest_user_requests(all_lines))
        items.extend(self._file_items(all_lines))
        items.extend(self._error_items(all_lines))
        items.extend(self._pending_items(all_lines))
        items.extend(self._boundary_items(all_lines))
        return self._dedupe(items)[: self.max_protected_items]

    def validate(
        self,
        *,
        summary: str,
        recent_context: list[str],
        protected_items: list[ProtectedContextItem],
    ) -> SummaryQualityReport:
        haystack = "\n".join([summary, *recent_context]).lower()
        missing = [
            item
            for item in protected_items
            if item.required and not self._covered(item.value, haystack)
        ]
        required_count = len([item for item in protected_items if item.required])
        covered_count = max(0, required_count - len(missing))
        coverage_ratio = (
            round(covered_count / required_count, 4) if required_count > 0 else 1.0
        )
        checks = {
            "has_summary_tag": "<summary>" in summary and "</summary>" in summary,
            "has_current_work": "Current Work" in summary or "当前" in summary,
            "has_next_step": "Optional Next Step" in summary or "下一步" in summary,
            "required_items_covered": not missing,
        }
        return SummaryQualityReport(
            ok=all(checks.values()),
            missing_required=missing,
            protected_count=len(protected_items),
            coverage_ratio=coverage_ratio,
            checks=checks,
        )

    def build_protected_context_block(
        self,
        protected_items: list[ProtectedContextItem],
        missing_items: list[ProtectedContextItem],
    ) -> str | None:
        if not protected_items and not missing_items:
            return None
        selected = self._dedupe([*missing_items, *protected_items])[: self.max_protected_items]
        lines = ["关键保护上下文:"]
        for item in selected:
            lines.append(
                f"- {item.kind}: {truncate_text(item.value, self.max_item_chars)}"
                f" (source={item.source})"
            )
        return "\n".join(lines)

    def enforce_token_budget(
        self,
        *,
        recent_context: list[str],
        token_counter: TokenCounter,
        fixed_context: list[str] | None = None,
        target_threshold: int | None,
        blocking_threshold: int | None,
    ) -> tuple[list[str], TokenBudgetReport]:
        threshold = blocking_threshold or target_threshold
        fixed = fixed_context or []
        if threshold is None:
            estimate = token_counter.count_many([*fixed, *recent_context])
            return recent_context, TokenBudgetReport(
                ok=True,
                token_estimate=estimate,
                target_threshold=None,
                blocking_threshold=None,
                final_context_items=len(recent_context),
            )
        current = list(recent_context)
        trimmed = 0
        estimate = token_counter.count_many([*fixed, *current])
        while estimate >= threshold and len(current) > 1:
            drop_index = self._least_critical_context_index(current)
            if drop_index is None:
                break
            current.pop(drop_index)
            trimmed += 1
            estimate = token_counter.count_many([*fixed, *current])
        return current, TokenBudgetReport(
            ok=estimate < threshold,
            token_estimate=estimate,
            target_threshold=target_threshold,
            blocking_threshold=blocking_threshold,
            trimmed_context_items=trimmed,
            final_context_items=len(current),
        )

    def _latest_user_requests(self, lines: list[str]) -> list[ProtectedContextItem]:
        user_lines = [
            line
            for line in lines
            if any(marker in line.lower() for marker in ("user", "用户", "human"))
            and "tool_result" not in line.lower()
        ]
        return [
            ProtectedContextItem(
                kind="user_request",
                value=truncate_text(line, self.max_item_chars),
                source="latest_user_messages",
            )
            for line in user_lines[-3:]
        ]

    def _file_items(self, lines: list[str]) -> list[ProtectedContextItem]:
        files = extract_file_candidates("\n".join(lines), limit=10)
        return [
            ProtectedContextItem(kind="file", value=file, source="file_mentions")
            for file in files
        ]

    def _error_items(self, lines: list[str]) -> list[ProtectedContextItem]:
        errors = [
            line
            for line in lines
            if any(
                marker in line.lower()
                for marker in (
                    "error",
                    "failed",
                    "failure",
                    "traceback",
                    "exit_code=1",
                    "exit code 1",
                    "失败",
                    "错误",
                )
            )
        ]
        return [
            ProtectedContextItem(
                kind="error",
                value=truncate_text(line, self.max_item_chars),
                source="error_or_failed_tool_result",
            )
            for line in errors[-5:]
        ]

    def _pending_items(self, lines: list[str]) -> list[ProtectedContextItem]:
        pending = [line for line in lines if looks_like_pending_work(line)]
        return [
            ProtectedContextItem(
                kind="pending_task",
                value=truncate_text(line, self.max_item_chars),
                source="pending_markers",
            )
            for line in pending[-5:]
        ]

    def _boundary_items(self, lines: list[str]) -> list[ProtectedContextItem]:
        boundary_markers = (
            "不要动",
            "只处理",
            "边界",
            "do not touch",
            "only",
            "boundary",
        )
        items = [
            line
            for line in lines
            if any(marker in line.lower() for marker in boundary_markers)
        ]
        return [
            ProtectedContextItem(
                kind="boundary",
                value=truncate_text(line, self.max_item_chars),
                source="explicit_boundary",
            )
            for line in items[-4:]
        ]

    @staticmethod
    def _covered(value: str, haystack: str) -> bool:
        normalized = value.strip().lower()
        if not normalized:
            return True
        if normalized in haystack:
            return True
        if len(normalized) > 80 and normalized[:80] in haystack:
            return True
        file_tail = normalized.replace("\\", "/").rsplit("/", 1)[-1]
        if "." in file_tail and file_tail in haystack:
            return True
        return False

    @staticmethod
    def _dedupe(items: list[ProtectedContextItem]) -> list[ProtectedContextItem]:
        seen: set[tuple[str, str]] = set()
        deduped: list[ProtectedContextItem] = []
        for item in items:
            key = (item.kind, item.value.lower())
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
        return deduped

    @staticmethod
    def _least_critical_context_index(context: list[str]) -> int | None:
        for index in range(len(context) - 1, -1, -1):
            lowered = context[index].lower()
            if any(
                marker in lowered
                for marker in (
                    "关键保护上下文",
                    "this session is being continued",
                    "summary",
                    "运行环境",
                    "项目事实",
                    "架构知识",
                    "用户偏好",
                    "会话摘要",
                )
            ):
                continue
            return index
        return None
