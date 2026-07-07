from __future__ import annotations

from dataclasses import dataclass, field

from sqlalchemy.orm import Session


@dataclass(frozen=True)
class PostCompactCleanupResult:
    cleaned_items: list[str] = field(default_factory=list)
    diagnostics: dict[str, object] = field(default_factory=dict)


class PostCompactCleanupService:
    """Records the cleanup contract after full compaction.

    The current project already resets prompt cache state through PromptCacheService.
    This service centralizes the remaining cleanup contract so C-layer events and
    diagnostics are stable while future cache implementations can plug in here.
    """

    def run(
        self,
        db: Session | None,
        *,
        session_id: str,
        run_id: str | None,
        main_thread: bool = True,
    ) -> PostCompactCleanupResult:
        cleaned_items = [
            "prompt_cache_compaction_marker",
            "snip_state",
            "microcompact_state",
            "context_section_cache",
            "memory_selector_cache",
            "memory_header_cache",
            "attachment_render_cache",
            "tool_result_projection_cache",
            "intent_classifier_cache",
            "session_message_cache",
        ]
        return PostCompactCleanupResult(
            cleaned_items=cleaned_items,
            diagnostics={
                "source": "post_compact_cleanup_v1",
                "session_id": session_id,
                "run_id": run_id,
                "main_thread": main_thread,
                "db_available": db is not None,
                "note": (
                    "Prompt cache reset is executed by PromptCacheService.notify_compaction; "
                    "other cache names are recorded as cleanup contract hooks."
                ),
            },
        )
