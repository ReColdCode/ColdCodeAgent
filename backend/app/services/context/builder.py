from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from app.agent.events import append_event, decode_event_payload
from app.agent.state import AgentEventKind
from app.core.config import settings
from app.core.workspace import resolve_workspace_root
from app.db.tables import AgentEventTable, ChatMessageTable, ChatSessionTable
from app.services.context.compactions import ContextCompactionStore
from app.services.context.compactor import ContextCompactor
from app.services.context.microcompact import ContextMicroCompactor
from app.services.context.models import (
    AgentContext,
    AttachmentContext,
    ContextBudget,
    ContextRound,
    ContextStrategyState,
    EnvironmentContext,
    HandoffContext,
    MemoryContext,
    WorkingContext,
)
from app.services.context.snip import ContextSnipService
from app.services.context.strategy import COMPACT_CONTINUATION_PREAMBLE
from app.services.context.thresholds import ContextThresholdPolicy


class ContextBuilder:
    def __init__(
        self,
        compactor: ContextCompactor | None = None,
        compaction_store: ContextCompactionStore | None = None,
        threshold_policy: ContextThresholdPolicy | None = None,
        snip_service: ContextSnipService | None = None,
        microcompactor: ContextMicroCompactor | None = None,
    ) -> None:
        self.compactor = compactor or ContextCompactor()
        self.compaction_store = compaction_store or ContextCompactionStore()
        self.threshold_policy = threshold_policy or self._default_threshold_policy()
        self.snip_service = snip_service or ContextSnipService(
            min_rounds=settings.context_snip_min_rounds,
            preserve_recent_rounds=settings.context_snip_preserve_recent_rounds,
            max_rounds=settings.context_snip_max_rounds,
        )
        self.microcompactor = microcompactor or ContextMicroCompactor(
            preserve_recent_tool_results=settings.context_microcompact_preserve_recent_tool_results,
        )

    def build(
        self,
        messages: Sequence[str],
        *,
        agent_events: Sequence[str] | None = None,
        tool_results: Sequence[str] | None = None,
        memory_context: MemoryContext | None = None,
        environment_context: EnvironmentContext | None = None,
        handoff_context: HandoffContext | None = None,
        force_compaction: bool = False,
        auto_compaction: bool = True,
    ) -> AgentContext:
        context = self._create_context(
            messages,
            agent_events=agent_events,
            tool_results=tool_results,
            memory_context=memory_context,
            environment_context=environment_context,
            handoff_context=handoff_context,
        )
        asks_compaction = self._asks_compaction(context)
        context, threshold_state = self._prepare_strategy_context(
            context,
            allow_snip=settings.context_snip_enable,
            allow_microcompact=settings.context_microcompact_enable,
            force_pre_auto_compact=False,
        )
        should_auto_compact = auto_compaction and threshold_state.above_auto_compact
        if force_compaction or asks_compaction or should_auto_compact:
            trigger = "manual" if force_compaction or asks_compaction else "auto"
            return self.compactor.compact(
                context,
                reason=trigger,
                threshold_state=threshold_state,
                custom_instructions=self._compact_custom_instructions(context),
            )
        return context

    @staticmethod
    def _default_threshold_policy() -> ContextThresholdPolicy:
        return ContextThresholdPolicy(
            warning_ratio=settings.autocompact_warning_ratio,
            blocking_ratio=settings.autocompact_blocking_ratio,
            reserved_output_tokens=settings.context_reserved_output_tokens,
            auto_compact_buffer_tokens=settings.autocompact_buffer_tokens,
        )

    def build_for_run(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None = None,
        prompt: str = "",
        force_compaction: bool = False,
    ) -> AgentContext:
        session = db.scalar(
            select(ChatSessionTable)
            .where(ChatSessionTable.id == session_id)
            .options(
                selectinload(ChatSessionTable.messages),
                selectinload(ChatSessionTable.project),
                selectinload(ChatSessionTable.attachments),
            )
        )
        if not session:
            return self.build([prompt] if prompt else [])

        events = self._recent_events(db, run_id=run_id) if run_id else []
        latest_compaction = self.compaction_store.latest_for_session(db, session_id=session.id)
        if latest_compaction:
            session_messages = self._messages_after_compaction(db, latest_compaction)
        else:
            session_messages = list(session.messages)
        rendered_messages = [message.content for message in session_messages]
        if latest_compaction and latest_compaction.continuation_message:
            rendered_messages.insert(0, latest_compaction.continuation_message)
        query = prompt or (session.messages[-1].content if session.messages else "")
        workspace_root = self._workspace_root(
            session.project.root_path if session.project else None
        )
        self._extract_turn_memory(
            db,
            project_id=session.project_id,
            session_id=session.id,
            messages=[message.content for message in session.messages[-8:]],
            run_id=run_id,
            workspace_root=workspace_root,
        )
        base_context = self._create_context(
            rendered_messages,
            agent_events=[
                self._event_line(event) for event in events if event.kind != "tool_result"
            ],
            tool_results=[event.content for event in events if event.kind == "tool_result"],
            memory_context=self._memory_context(
                db,
                project_id=session.project_id,
                session_id=session.id,
                query=query,
                messages=[message.content for message in session_messages],
                run_id=run_id,
                workspace_root=workspace_root,
                update_session_memory=(
                    self._should_update_session_memory(session_messages)
                    or self._has_runtime_progress_events(events)
                ),
            ),
            environment_context=EnvironmentContext(
                project_id=session.project_id,
                project_name=session.project.name if session.project else None,
                workspace_root=workspace_root,
                git_status="unknown",
                runtime_config={
                    "agent_max_steps": settings.agent_max_steps,
                    "context_token_budget": settings.agent_context_token_budget,
                    "latest_compaction_id": latest_compaction.id if latest_compaction else None,
                },
            ),
            attachment_context=self._attachment_context(session.attachments),
            handoff_context=self._handoff_context(db, session_id=session.id),
        )
        compaction_boundary = self._message_boundary(session_messages)
        round_result = self._round_result(db, session_id=session.id, run_id=run_id)
        message_rounds = self._message_rounds([message.content for message in session_messages])
        context = self._maybe_compact_for_run(
            db,
            session_id=session.id,
            run_id=run_id,
            context=base_context,
            force_compaction=force_compaction,
            rounds=message_rounds,
            round_diagnostics=self._round_diagnostics_from_result(round_result),
        )
        if context.compact_result:
            self._persist_compaction(
                db,
                session_id=session.id,
                run_id=run_id,
                context=context,
                metadata_extra={
                    "last_compacted_message_id": compaction_boundary["last_message_id"],
                    "last_compacted_message_created_at": compaction_boundary[
                        "last_message_created_at"
                    ],
                    "compacted_message_ids": compaction_boundary["message_ids"],
                    "compacted_message_count": compaction_boundary["message_count"],
                },
            )
        return context

    @staticmethod
    def _default_environment() -> EnvironmentContext:
        return EnvironmentContext(
            workspace_root=ContextBuilder._workspace_root(settings.agent_workspace_root),
            runtime_config={
                "agent_max_steps": settings.agent_max_steps,
                "context_token_budget": settings.agent_context_token_budget,
            },
        )

    def _create_context(
        self,
        messages: Sequence[str],
        *,
        agent_events: Sequence[str] | None = None,
        tool_results: Sequence[str] | None = None,
        memory_context: MemoryContext | None = None,
        environment_context: EnvironmentContext | None = None,
        attachment_context: AttachmentContext | None = None,
        handoff_context: HandoffContext | None = None,
    ) -> AgentContext:
        budget = ContextBudget(
            token_budget=settings.agent_context_token_budget,
            recent_message_count=max(1, settings.agent_context_recent_messages),
        )
        return AgentContext(
            working_context=WorkingContext(
                recent_messages=[str(item) for item in messages],
                recent_agent_events=[str(item) for item in (agent_events or [])],
                recent_tool_results=[str(item) for item in (tool_results or [])],
            ),
            memory_context=memory_context or MemoryContext(),
            environment_context=environment_context or self._default_environment(),
            attachment_context=attachment_context or AttachmentContext(),
            handoff_context=handoff_context or HandoffContext(),
            budget=budget,
        )

    @staticmethod
    def _workspace_root(project_root: str | None = None) -> str:
        if project_root:
            return str(Path(project_root).expanduser().resolve())
        return str(resolve_workspace_root())

    def _maybe_compact_for_run(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
        context: AgentContext,
        force_compaction: bool = False,
        rounds: list[ContextRound] | None = None,
        round_diagnostics: dict[str, Any] | None = None,
    ) -> AgentContext:
        asks_compaction = self._asks_compaction(context)
        context, threshold_state = self._prepare_strategy_context(
            context,
            allow_snip=settings.context_snip_enable,
            allow_microcompact=settings.context_microcompact_enable,
            force_pre_auto_compact=False,
            rounds=rounds or [],
            extra_diagnostics={"rounds": round_diagnostics or {}},
        )
        if not force_compaction and not asks_compaction and not threshold_state.above_auto_compact:
            self._append_strategy_events(
                db,
                session_id=session_id,
                run_id=run_id,
                context=context,
            )
            return context
        if not self._has_compactable_history(context):
            self._append_strategy_events(
                db,
                session_id=session_id,
                run_id=run_id,
                context=context,
            )
            return context
        trigger = "manual" if force_compaction or asks_compaction else "auto"
        if trigger == "auto" and self.compaction_store.should_skip_auto_compaction(
            db,
            session_id=session_id,
        ):
            context = self._replace_strategy(
                context,
                snip_result=context.snip_result,
                microcompact_result=context.microcompact_result,
                context_strategy=ContextStrategyState(
                    **{
                        **context.context_strategy.__dict__,
                        "compact_disabled_reason": "auto_compaction_circuit_open",
                    }
                ),
            )
            self._append_strategy_events(
                db,
                session_id=session_id,
                run_id=run_id,
                context=context,
            )
            return context

        self._append_strategy_events(
            db,
            session_id=session_id,
            run_id=run_id,
            context=context,
        )

        hook_manager = self._hook_manager()
        hook_manager.before_context_compact(
            {
                "run_id": run_id,
                "trigger": trigger,
                "token_usage": threshold_state.token_usage,
                "auto_compact_threshold": threshold_state.auto_compact_threshold,
            },
            db=db,
            session_id=session_id,
        )
        try:
            compacted = self.compactor.compact(
                context,
                reason=trigger,
                threshold_state=threshold_state,
                custom_instructions=self._compact_custom_instructions(context),
            )
        except Exception as exc:
            failures = (
                self.compaction_store.record_compaction_failure(
                    db,
                    session_id=session_id,
                    run_id=run_id,
                    reason=str(exc),
                )
                if trigger == "auto"
                else 0
            )
            hook_manager.after_context_compact(
                {
                    "run_id": run_id,
                    "trigger": trigger,
                    "success": False,
                    "error": str(exc),
                    "consecutive_failures": failures,
                },
                db=db,
                session_id=session_id,
            )
            raise

        if trigger == "auto":
            self.compaction_store.record_compaction_success(db, session_id=session_id)
        self._prompt_cache().notify_compaction(db, session_id=session_id, run_id=run_id)
        cleanup_result = self._post_compact_cleanup().run(
            db,
            session_id=session_id,
            run_id=run_id,
            main_thread=True,
        )
        if run_id:
            append_event(
                db,
                run_id=run_id,
                session_id=session_id,
                kind=AgentEventKind.POST_COMPACT_CLEANUP,
                content="压缩后上下文缓存清理已完成。",
                payload={
                    "display_title": "压缩后清理",
                    "display_summary": "已清理压缩相关缓存状态，下一轮将重新构建上下文。",
                    "cleaned_items": cleanup_result.cleaned_items,
                    "diagnostics": cleanup_result.diagnostics,
                },
            )
        hook_manager.after_context_compact(
            {
                "run_id": run_id,
                "trigger": trigger,
                "success": True,
                "original_token_estimate": compacted.original_token_estimate,
                "token_estimate": compacted.token_estimate,
                "removed_message_count": compacted.compact_result.removed_message_count
                if compacted.compact_result
                else 0,
            },
            db=db,
            session_id=session_id,
        )
        return compacted

    def _append_strategy_events(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
        context: AgentContext,
    ) -> None:
        if not run_id:
            return
        if context.snip_result.applied:
            append_event(
                db,
                run_id=run_id,
                session_id=session_id,
                kind=AgentEventKind.CONTEXT_SNIPPED,
                content="\n".join(context.snip_result.boundary_messages)
                or "上下文已执行 Snip 裁剪。",
                payload={
                    "display_title": "Snip 局部历史裁剪",
                    "display_summary": "已裁剪早期低相关上下文，保留当前任务和关键约束。",
                    "snip_range_count": len(context.snip_result.snipped_rounds),
                    "snipped_round_count": len(context.snip_result.snipped_rounds),
                    "saved_tokens": context.snip_result.saved_tokens,
                    "snip_reasons": context.snip_result.reasons,
                    "preserved_recent_round_count": len(context.snip_result.preserved_rounds),
                    "boundary_marker": context.snip_result.boundary_messages[0]
                    if context.snip_result.boundary_messages
                    else "",
                    "diagnostics": context.snip_result.diagnostics,
                    "context_strategy": context.context_strategy.__dict__,
                },
            )
        if context.microcompact_result.applied:
            append_event(
                db,
                run_id=run_id,
                session_id=session_id,
                kind=AgentEventKind.CONTEXT_MICROCOMPACTED,
                content="旧工具结果已执行 Micro-Compact。",
                payload={
                    "display_title": "Micro-Compact 工具结果瘦身",
                    "display_summary": "已清理旧工具结果正文，保留最近观察和可恢复引用。",
                    "compacted_tool_result_count": context.microcompact_result.compacted_tool_result_count,
                    "saved_tokens": context.microcompact_result.saved_tokens,
                    "diagnostics": context.microcompact_result.diagnostics,
                    "context_strategy": context.context_strategy.__dict__,
                },
            )

    def _prepare_strategy_context(
        self,
        context: AgentContext,
        *,
        allow_snip: bool,
        allow_microcompact: bool,
        force_pre_auto_compact: bool = False,
        rounds: list[ContextRound] | None = None,
        extra_diagnostics: dict[str, Any] | None = None,
    ) -> tuple[AgentContext, Any]:
        raw_tokens = context.token_estimate
        raw_threshold_state = self.threshold_policy.calculate(
            token_usage=raw_tokens,
            token_budget=context.budget.token_budget,
        )
        threshold_state = raw_threshold_state
        after_large_result_tokens = raw_tokens
        snip_result = context.snip_result
        if allow_snip:
            snipped = self.snip_service.apply(
                list(context.working_context.recent_messages),
                threshold_state=raw_threshold_state,
                rounds=rounds or None,
                force_pre_auto_compact=force_pre_auto_compact
                or raw_threshold_state.above_auto_compact,
            )
            snip_result = snipped.result
            if snip_result.applied:
                context = self._replace_working_context(
                    context,
                    recent_messages=snipped.messages,
                )
        after_snip_tokens = context.token_estimate
        micro_result = context.microcompact_result
        if allow_microcompact:
            micro = self.microcompactor.compact_tool_observations(
                list(context.working_context.recent_tool_results)
            )
            micro_result = micro.result
            if micro.tool_results != list(context.working_context.recent_tool_results):
                context = self._replace_working_context(
                    context,
                    recent_tool_results=micro.tool_results,
                )
        after_micro_tokens = context.token_estimate
        threshold_state = self.threshold_policy.calculate(
            token_usage=after_micro_tokens,
            token_budget=context.budget.token_budget,
        )
        if raw_threshold_state.above_auto_compact:
            threshold_state = raw_threshold_state
        mode = "normal"
        if raw_threshold_state.above_auto_compact or threshold_state.above_auto_compact:
            mode = "auto_compact"
        elif micro_result.applied:
            mode = "microcompact"
        elif snip_result.applied:
            mode = "snip"
        strategy = ContextStrategyState(
            mode=mode,
            trigger_reason=mode,
            raw_token_estimate=raw_tokens,
            after_large_result_storage_tokens=after_large_result_tokens,
            after_snip_tokens=after_snip_tokens,
            after_microcompact_tokens=after_micro_tokens,
            before_auto_compact_tokens=after_micro_tokens,
            after_auto_compact_tokens=None,
            snip_applied=snip_result.applied,
            snip_saved_tokens=snip_result.saved_tokens,
            snip_range_count=len(snip_result.snipped_rounds),
            microcompact_saved_tokens=micro_result.saved_tokens,
            reserved_output_tokens=threshold_state.reserved_output_tokens,
            auto_compact_buffer_tokens=threshold_state.auto_compact_buffer_tokens,
            auto_compact_threshold=threshold_state.auto_compact_threshold,
            threshold_basis=threshold_state.threshold_basis,
            diagnostics={
                "snip": snip_result.diagnostics,
                "microcompact": micro_result.diagnostics,
                "raw_threshold_state": raw_threshold_state.__dict__,
                **(extra_diagnostics or {}),
            },
        )
        return (
            self._replace_strategy(
                context,
                snip_result=snip_result,
                microcompact_result=micro_result,
                context_strategy=strategy,
            ),
            threshold_state,
        )

    @staticmethod
    def _replace_working_context(
        context: AgentContext,
        *,
        recent_messages: list[str] | None = None,
        recent_agent_events: list[str] | None = None,
        recent_tool_results: list[str] | None = None,
    ) -> AgentContext:
        return AgentContext(
            working_context=WorkingContext(
                recent_messages=recent_messages
                if recent_messages is not None
                else context.working_context.recent_messages,
                recent_agent_events=recent_agent_events
                if recent_agent_events is not None
                else context.working_context.recent_agent_events,
                recent_tool_results=recent_tool_results
                if recent_tool_results is not None
                else context.working_context.recent_tool_results,
            ),
            memory_context=context.memory_context,
            environment_context=context.environment_context,
            attachment_context=context.attachment_context,
            handoff_context=context.handoff_context,
            budget=context.budget,
            compact_result=context.compact_result,
            snip_result=context.snip_result,
            microcompact_result=context.microcompact_result,
            context_strategy=context.context_strategy,
        )

    @staticmethod
    def _replace_strategy(
        context: AgentContext,
        *,
        snip_result,
        microcompact_result,
        context_strategy: ContextStrategyState,
    ) -> AgentContext:
        return AgentContext(
            working_context=context.working_context,
            memory_context=context.memory_context,
            environment_context=context.environment_context,
            attachment_context=context.attachment_context,
            handoff_context=context.handoff_context,
            budget=context.budget,
            compact_result=context.compact_result,
            snip_result=snip_result,
            microcompact_result=microcompact_result,
            context_strategy=context_strategy,
        )

    @staticmethod
    def _hook_manager():
        from app.services.runtime_services import runtime_services

        return runtime_services.hook_manager

    @staticmethod
    def _prompt_cache():
        from app.services.runtime_services import runtime_services

        return runtime_services.prompt_cache

    @staticmethod
    def _round_result(
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
    ):
        from app.services.runtime_services import runtime_services

        return runtime_services.context_round_builder.build_from_events(
            db,
            session_id=session_id,
            run_id=run_id,
        )

    @staticmethod
    def _message_rounds(messages: list[str]) -> list[ContextRound]:
        from app.services.runtime_services import runtime_services

        return runtime_services.context_round_builder.build_from_messages(messages)

    @staticmethod
    def _round_diagnostics_from_result(result) -> dict[str, Any]:
        paired = 0
        unpaired_calls = 0
        unpaired_results = 0
        for round_item in result.rounds:
            calls = set(round_item.tool_call_ids)
            results = set(round_item.tool_result_ids)
            paired += len(calls & results)
            unpaired_calls += len(calls - results)
            unpaired_results += len(results - calls)
        return {
            **result.diagnostics,
            "paired_tool_count": paired,
            "unpaired_tool_call_count": unpaired_calls,
            "unpaired_tool_result_count": unpaired_results,
            "rounds": [
                {
                    "round_id": item.round_id,
                    "sequence_start": item.sequence_start,
                    "sequence_end": item.sequence_end,
                    "tool_call_ids": item.tool_call_ids,
                    "tool_result_ids": item.tool_result_ids,
                    "token_estimate": item.token_estimate,
                }
                for item in result.rounds[:20]
            ],
        }

    @staticmethod
    def _post_compact_cleanup():
        from app.services.runtime_services import runtime_services

        return runtime_services.post_compact_cleanup

    @staticmethod
    def _asks_compaction(context: AgentContext) -> bool:
        return any(
            "压缩" in message and COMPACT_CONTINUATION_PREAMBLE not in message
            for message in context.working_context.recent_messages
        )

    @staticmethod
    def _compact_custom_instructions(context: AgentContext) -> str | None:
        marker = "用户压缩指令:"
        for message in reversed(context.working_context.recent_messages):
            if marker in message:
                value = message.split(marker, 1)[1].strip()
                return value or None
        return None

    def _messages_after_compaction(
        self,
        db: Session,
        latest_compaction,
    ) -> list[ChatMessageTable]:
        last_message_id = latest_compaction.metadata.get("last_compacted_message_id")
        compacted_ids = latest_compaction.metadata.get("compacted_message_ids")
        compacted_id_set = set(compacted_ids) if isinstance(compacted_ids, list) else set()
        if isinstance(last_message_id, str) and last_message_id:
            boundary = db.scalar(
                select(ChatMessageTable)
                .where(ChatMessageTable.id == last_message_id)
                .where(ChatMessageTable.session_id == latest_compaction.session_id)
                .limit(1)
            )
            if boundary is not None and boundary.created_at is not None:
                messages = list(
                    db.scalars(
                        select(ChatMessageTable)
                        .where(ChatMessageTable.session_id == latest_compaction.session_id)
                        .order_by(ChatMessageTable.created_at)
                    )
                )
                if compacted_id_set:
                    return [
                        message
                        for message in messages
                        if message.id not in compacted_id_set
                        and message.created_at
                        and message.created_at >= boundary.created_at
                    ]
                for index, message in enumerate(messages):
                    if message.id == boundary.id:
                        return messages[index + 1 :]
                return [
                    message
                    for message in messages
                    if message.created_at and message.created_at > boundary.created_at
                ]

        compacted_at = latest_compaction.created_at.replace(tzinfo=None)
        return list(
            db.scalars(
                select(ChatMessageTable)
                .where(ChatMessageTable.session_id == latest_compaction.session_id)
                .where(ChatMessageTable.created_at > compacted_at)
                .order_by(ChatMessageTable.created_at)
            )
        )

    @staticmethod
    def _message_boundary(messages: list[ChatMessageTable]) -> dict[str, Any]:
        if not messages:
            return {
                "last_message_id": None,
                "last_message_created_at": None,
                "message_ids": [],
                "message_count": 0,
            }
        last = messages[-1]
        created_at = last.created_at.isoformat() if last.created_at else None
        return {
            "last_message_id": last.id,
            "last_message_created_at": created_at,
            "message_ids": [message.id for message in messages],
            "message_count": len(messages),
        }

    def build_from_runtime_payload(self, payload: dict[str, Any]) -> AgentContext:
        return self.build(
            payload.get("messages") or [],
            agent_events=payload.get("agent_events") or [],
            tool_results=payload.get("tool_results") or [],
        )

    @staticmethod
    def _recent_events(db: Session, *, run_id: str, limit: int = 20) -> list[AgentEventTable]:
        rows = list(
            db.scalars(
                select(AgentEventTable)
                .where(AgentEventTable.run_id == run_id)
                .order_by(AgentEventTable.sequence.desc())
                .limit(limit)
            )
        )
        return list(reversed(rows))

    def _memory_context(
        self,
        db: Session,
        *,
        project_id: str,
        session_id: str,
        query: str,
        messages: list[str] | None = None,
        run_id: str | None = None,
        workspace_root: str | None = None,
        update_session_memory: bool = True,
    ) -> MemoryContext:
        from app.services.runtime_services import runtime_services

        resolved_workspace_root = workspace_root or str(resolve_workspace_root())
        memory_root = str(runtime_services.memory_directory.memory_dir(resolved_workspace_root))
        memory_index_path = str(runtime_services.memory_directory.memory_dir(resolved_workspace_root) / "MEMORY.md")
        memory_disabled_by_user = runtime_services.memdir_retriever.query_disables_memory(query)
        instruction_result = runtime_services.instruction_memory_loader.load(
            workspace_root=resolved_workspace_root,
            current_dir=resolved_workspace_root,
            target_paths=self._target_paths_from_query(query),
            include_local=True,
        )
        memory_policy = runtime_services.memory_policy_prompt.render(
            workspace_root=resolved_workspace_root,
            instruction_memory_result=instruction_result,
        )
        auto_memory_result = runtime_services.memdir_retriever.recall(
            query=query,
            workspace_root=resolved_workspace_root,
            limit=5,
        )
        session_memory_update = None
        if messages and run_id and not memory_disabled_by_user and update_session_memory:
            session_memory_update = runtime_services.session_memory.update(
                db,
                session_id=session_id,
                project_id=project_id,
                messages=messages,
                last_summarized_message_id=None,
            )
        session_memory_item = (
            session_memory_update.item
            if session_memory_update is not None
            else None
            if memory_disabled_by_user
            else runtime_services.session_memory.get(db, session_id=session_id)
        )
        session_memory_content = None
        session_memory_truncated = False
        if session_memory_item:
            session_memory_content, session_memory_truncated = (
                runtime_services.session_memory.truncate_for_context(session_memory_item.content)
            )
        memory_context = MemoryContext(
            instruction_memories=[item.render() for item in instruction_result.memories],
            memory_policy=memory_policy,
            auto_memory_index=None
            if memory_disabled_by_user
            else runtime_services.memdir_retriever.render_entrypoint(auto_memory_result.entrypoint),
            auto_memory_files=[
                runtime_services.memdir_retriever.render_relevant(item)
                for item in auto_memory_result.relevant_memories
            ],
            candidate_memory_files=[
                item.filename for item in auto_memory_result.candidate_memories
            ],
            injected_memory_files=[
                item.path for item in auto_memory_result.relevant_memories
            ],
            project_facts=[],
            architecture_facts=[],
            user_preferences=[],
            feedback_memories=[],
            reference_memories=[],
            session_summaries=[],
            session_memory=session_memory_content,
            auto_memory_diagnostics=auto_memory_result.diagnostics,
            diagnostics={
                "instruction_memory": instruction_result.diagnostics,
                "memory_policy_loaded": bool(memory_policy.strip()),
                "auto_memory": auto_memory_result.diagnostics,
                "memory_disabled_by_user": memory_disabled_by_user,
                "memory_root": memory_root,
                "memory_index_path": memory_index_path,
                "session_memory": {
                    "present": session_memory_item is not None,
                    "truncated": session_memory_truncated,
                    "disabled_by_user": memory_disabled_by_user,
                    "used_for_current_session_only": session_memory_item is not None,
                    "update_skipped": not update_session_memory,
                    "update_skip_reason": (
                        "first_turn_before_model_call"
                        if not update_session_memory
                        else ""
                    ),
                    "created": session_memory_update.created
                    if session_memory_update is not None
                    else False,
                },
            },
        )
        if run_id:
            self._append_memory_context_event(
                db,
                run_id=run_id,
                session_id=session_id,
                memory_context=memory_context,
                diagnostics=memory_context.diagnostics,
            )
        return memory_context

    @staticmethod
    def _attachment_context(attachments) -> AttachmentContext:
        entries: list[str] = []
        for attachment in attachments or []:
            entries.append(
                "\n".join(
                    [
                        f"- id: {attachment.id}",
                        f"filename: {attachment.filename}",
                        f"kind: {attachment.kind}",
                        f"content_type: {attachment.content_type}",
                        f"size: {attachment.size}",
                        f"stored_path: {attachment.storage_path}",
                    ]
                )
            )
        return AttachmentContext(attachments=entries)

    @staticmethod
    def _handoff_context(db: Session, *, session_id: str) -> HandoffContext:
        from app.services.runtime_services import runtime_services

        content = runtime_services.handoff_injector.build_handoff_context(
            db,
            session_id=session_id,
        )
        return HandoffContext(content=content)

    @staticmethod
    def _target_paths_from_query(query: str) -> list[str]:
        import re

        return re.findall(r"[\w./\\-]+\.(?:py|ts|tsx|js|md|json|toml|yml|yaml)", query)

    @staticmethod
    def _extract_turn_memory(
        db: Session,
        *,
        project_id: str,
        session_id: str,
        messages: list[str],
        run_id: str | None,
        workspace_root: str | None = None,
    ) -> None:
        if not messages:
            return
        from app.services.runtime_services import runtime_services

        result = runtime_services.memory_extractor.extract_from_turn(
            db,
            project_id=project_id,
            session_id=session_id,
            messages=messages,
            source_ref=run_id,
            workspace_root=workspace_root,
        )
        if run_id and result.triggered:
            summaries = ContextBuilder._memory_change_summaries(result.changes)
            append_event(
                db,
                run_id=run_id,
                session_id=session_id,
                kind=AgentEventKind.MEMORY_EXTRACTED,
                content=ContextBuilder._render_memory_extraction_content(result),
                payload={
                    "triggered": result.triggered,
                    "change_count": len(result.changes),
                    "memory_write_count": sum(
                        1
                        for change in result.changes
                        if change.action in {"created", "updated", "written_file"}
                    ),
                    "memory_hit_count": 0,
                    "memory_sources": sorted(
                        {
                            "memdir"
                            for change in result.changes
                        }
                    ),
                    "memory_categories": sorted(
                        {
                            change.kind
                            for change in result.changes
                            if change.kind not in {"memdir"}
                        }
                    ),
                    "memory_titles": [item["title"] for item in summaries],
                    "memory_summaries": summaries,
                    "target_memory_files": [
                        change.content
                        for change in result.changes
                        if change.action == "written_file"
                    ],
                    "memory_scope": result.diagnostics.get("memory_scope", "session"),
                    "promotion_reason": result.diagnostics.get("promotion_reason", ""),
                    "requires_user_confirmation": result.diagnostics.get(
                        "requires_user_confirmation",
                        False,
                    ),
                    "candidate_count": result.diagnostics.get("candidate_count", 0),
                    "accepted_count": result.diagnostics.get("accepted_count", 0),
                    "file_write_count": result.diagnostics.get("file_write_count", 0),
                    "skipped_count": result.diagnostics.get("skipped_count", 0),
                    "skip_reasons": result.diagnostics.get("skip_reasons", []),
                    "changes": [
                        {
                            "action": change.action,
                            "memory_id": change.memory_id,
                            "kind": change.kind,
                            "content": change.content,
                            "memory_scope": change.scope,
                            "promotion_reason": change.promotion_reason,
                            "confidence": change.confidence,
                            "requires_user_confirmation": change.requires_user_confirmation,
                        }
                        for change in result.changes
                    ],
                    "diagnostics": result.diagnostics,
                },
            )

    @staticmethod
    def _render_memory_extraction_content(result) -> str:
        if not result.changes:
            return "记忆抽取已触发，但没有产生新的长期记忆。"
        actions: dict[str, int] = {}
        for change in result.changes:
            actions[change.action] = actions.get(change.action, 0) + 1
        summary = "，".join(f"{action}={count}" for action, count in sorted(actions.items()))
        return f"记忆抽取已完成：{summary}。"

    @staticmethod
    def _append_memory_context_event(
        db: Session,
        *,
        run_id: str,
        session_id: str,
        memory_context: MemoryContext,
        diagnostics: dict[str, Any],
    ) -> None:
        auto_memory = diagnostics.get("auto_memory")
        memory_disabled_by_user = bool(diagnostics.get("memory_disabled_by_user"))
        selected_auto_files = 0
        candidate_auto_files = 0
        if isinstance(auto_memory, dict):
            selected_auto_files = int(auto_memory.get("selected_count") or 0)
            candidate_auto_files = int(auto_memory.get("candidate_count") or 0)
        auto_memory_index_loaded = (
            bool((memory_context.auto_memory_index or "").strip())
            and not memory_disabled_by_user
        )
        memory_summaries = ContextBuilder._memory_hit_summaries(
            memory_context=memory_context,
            diagnostics=diagnostics,
        )
        payload = {
            "instruction_memory_count": len(memory_context.instruction_memories),
            "memory_policy_loaded": bool((memory_context.memory_policy or "").strip()),
            "memory_disabled_by_user": memory_disabled_by_user,
            "memory_root": diagnostics.get("memory_root", ""),
            "memory_index_path": diagnostics.get("memory_index_path", ""),
            "auto_memory_index_loaded": auto_memory_index_loaded,
            "memory_index_loaded": auto_memory_index_loaded,
            "auto_memory_file_count": len(memory_context.auto_memory_files),
            "auto_memory_selected_count": selected_auto_files,
            "candidate_hit_count": candidate_auto_files,
            "injected_file_count": len(memory_context.auto_memory_files),
            "session_summary_count": len(memory_context.session_summaries),
            "has_session_memory": bool(memory_context.session_memory),
            "session_memory_loaded": bool(memory_context.session_memory),
            "session_memory_used_for_current_session_only": bool(memory_context.session_memory),
            "session_memory_update_skipped": bool(
                (diagnostics.get("session_memory") or {}).get("update_skipped")
            )
            if isinstance(diagnostics.get("session_memory"), dict)
            else False,
            "session_memory_update_skip_reason": (
                (diagnostics.get("session_memory") or {}).get("update_skip_reason", "")
                if isinstance(diagnostics.get("session_memory"), dict)
                else ""
            ),
            "memory_hit_count": (
                selected_auto_files
                + (1 if auto_memory_index_loaded else 0)
            ),
            "memory_write_count": 0,
            "display_title": "记忆上下文",
            "display_summary": (
                "用户本轮已禁用记忆，未加载自动记忆索引、记忆正文或会话记忆。"
                if memory_disabled_by_user
                else (
                    f"已加载指令记忆 {len(memory_context.instruction_memories)} 条，"
                    f"自动记忆 {selected_auto_files} 条，"
                    f"会话记忆 {'1' if memory_context.session_memory else '0'} 条。"
                )
            ),
            "display_detail": (
                "用户明确要求不要使用记忆，本轮只保留当前对话和非记忆类上下文。"
                if memory_disabled_by_user
                else "指令记忆、自动记忆索引、按需召回记忆、会话记忆已合并进本轮上下文。"
            ),
            "status_text": "记忆上下文已加载",
            "progress_state": "completed",
            "finish_reason": "memory_context_loaded",
            "memory_sources": ContextBuilder._memory_sources(
                memory_context=memory_context,
                diagnostics=diagnostics,
            ),
            "memory_categories": ContextBuilder._memory_categories(memory_context),
            "memory_titles": [item["title"] for item in memory_summaries],
            "memory_summaries": memory_summaries,
            "candidate_memory_files": (
                auto_memory.get("candidate_files", []) if isinstance(auto_memory, dict) else []
            ),
            "injected_memory_files": (
                auto_memory.get("injected_memory_files", []) if isinstance(auto_memory, dict) else []
            ),
            "selection_reasons": (
                auto_memory.get("selection_reasons", {}) if isinstance(auto_memory, dict) else {}
            ),
            "selector_mode": (
                auto_memory.get("selector_mode", "") if isinstance(auto_memory, dict) else ""
            ),
            "selector_model_name": (
                auto_memory.get("selector_model_name", "") if isinstance(auto_memory, dict) else ""
            ),
            "already_surfaced_count": (
                auto_memory.get("already_surfaced_count", 0) if isinstance(auto_memory, dict) else 0
            ),
            "stale_reminder_count": (
                auto_memory.get("stale_reminder_count", 0) if isinstance(auto_memory, dict) else 0
            ),
            "diagnostics": diagnostics,
        }
        append_event(
            db,
            run_id=run_id,
            session_id=session_id,
            kind=AgentEventKind.MEMORY_CONTEXT_LOADED,
            content=(
                "用户本轮禁用记忆：未加载自动记忆索引、独立记忆正文或会话记忆。"
                if memory_disabled_by_user
                else (
                    "记忆上下文已加载："
                    f"索引={'是' if payload['auto_memory_index_loaded'] else '否'}，"
                    f"自动记忆文件={payload['auto_memory_file_count']}，"
                    f"会话记忆={'是' if payload['session_memory_loaded'] else '否'}。"
                )
            ),
            payload=payload,
        )

    @staticmethod
    def _memory_sources(
        *,
        memory_context: MemoryContext,
        diagnostics: dict[str, Any],
    ) -> list[str]:
        sources: set[str] = set()
        if memory_context.instruction_memories:
            sources.add("instruction_file")
        if memory_context.memory_policy:
            sources.add("memory_policy")
        if memory_context.auto_memory_index or memory_context.auto_memory_files:
            sources.add("memdir")
        if memory_context.session_memory or memory_context.session_summaries:
            sources.add("session_memory")
        return sorted(sources)

    @staticmethod
    def _should_update_session_memory(messages: list[ChatMessageTable]) -> bool:
        user_count = sum(1 for message in messages if message.role == "user")
        non_user_count = sum(1 for message in messages if message.role != "user")
        return user_count > 1 or non_user_count > 0

    @staticmethod
    def _has_runtime_progress_events(events: list[AgentEventTable]) -> bool:
        ignored = {
            AgentEventKind.USER_MESSAGE.value,
            AgentEventKind.MEMORY_CONTEXT_LOADED.value,
        }
        return any(event.kind not in ignored for event in events)

    @staticmethod
    def _has_compactable_history(context: AgentContext) -> bool:
        working = context.working_context
        budget = context.budget
        original_message_count = 0
        snip_diagnostics = getattr(context.snip_result, "diagnostics", {}) or {}
        if isinstance(snip_diagnostics, dict):
            original_message_count = int(snip_diagnostics.get("original_message_count") or 0)
        return (
            len(working.recent_messages) > budget.recent_message_count
            or original_message_count > budget.recent_message_count
            or len(working.recent_agent_events) > budget.recent_event_count
            or len(working.recent_tool_results) > budget.recent_tool_result_count
        )

    @staticmethod
    def _memory_categories(memory_context: MemoryContext) -> list[str]:
        categories: list[tuple[str, bool]] = [
            ("instruction", bool(memory_context.instruction_memories)),
            ("memory_policy", bool(memory_context.memory_policy)),
            ("user_preference", bool(memory_context.user_preferences)),
            ("feedback", bool(memory_context.feedback_memories)),
            ("project_fact", bool(memory_context.project_facts)),
            ("architecture_fact", bool(memory_context.architecture_facts)),
            ("reference", bool(memory_context.reference_memories)),
            ("session_summary", bool(memory_context.session_summaries)),
            ("session_memory", bool(memory_context.session_memory)),
            ("memory_index", bool(memory_context.auto_memory_index)),
            ("auto_memory_file", bool(memory_context.auto_memory_files)),
        ]
        return [key for key, present in categories if present]

    @staticmethod
    def _memory_change_summaries(changes: list[Any]) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        for change in changes:
            summaries.append(
                {
                    "title": ContextBuilder._short_memory_title(change.content),
                    "summary": ContextBuilder._short_memory_summary(change.content),
                    "kind": change.kind,
                    "action": change.action,
                    "memory_id": change.memory_id,
                }
            )
        return summaries[:12]

    @staticmethod
    def _memory_hit_summaries(
        *,
        memory_context: MemoryContext,
        diagnostics: dict[str, Any],
    ) -> list[dict[str, Any]]:
        summaries: list[dict[str, Any]] = []
        if memory_context.auto_memory_index:
            summaries.append(
                {
                    "title": "MEMORY.md 索引",
                    "summary": "长期记忆索引已加载",
                    "kind": "memory_index",
                    "source": "memdir",
                }
            )
        for content in memory_context.auto_memory_files[:5]:
            summaries.append(
                {
                    "title": ContextBuilder._short_memory_title(content),
                    "summary": ContextBuilder._short_memory_summary(content),
                    "kind": "auto_memory_file",
                    "source": "memdir",
                }
            )
        return summaries[:12]

    @staticmethod
    def _short_memory_title(value: str, limit: int = 48) -> str:
        text = " ".join(str(value).split())
        return text if len(text) <= limit else text[:limit] + "..."

    @staticmethod
    def _short_memory_summary(value: str, limit: int = 120) -> str:
        text = " ".join(str(value).split())
        return text if len(text) <= limit else text[:limit] + "..."

    @staticmethod
    def _event_line(event: AgentEventTable) -> str:
        payload = decode_event_payload(event)
        detail = f" payload={payload}" if payload else ""
        return f"{event.sequence}. {event.kind}: {event.content}{detail}"

    def _persist_compaction(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str | None,
        context: AgentContext,
        metadata_extra: dict[str, Any] | None = None,
    ) -> None:
        if not context.compact_result:
            return
        from app.services.runtime_services import runtime_services

        self.compaction_store.save_compaction(
            db,
            session_id=session_id,
            run_id=run_id,
            trigger=context.compact_result.reason,
            result=context.compact_result,
            metadata_extra=metadata_extra,
        )
        runtime_services.session_memory.update(
            db,
            session_id=session_id,
            messages=context.working_context.recent_messages,
            last_summarized_message_id=(metadata_extra or {}).get("last_compacted_message_id"),
        )
