from __future__ import annotations

import logging
import time
import uuid
from collections.abc import Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.adapters import AgentContext, context_adapter, security_adapter, tool_adapter
from app.agent.checkpoints import (
    clear_pending_tool,
    deserialize_messages,
    deserialize_tool_call,
    deserialize_tool_calls,
    load_pending_tool,
    store_pending_tool,
)
from app.agent.context_events import (
    compact_context_section,
    compact_context_window_for_event,
    context_window_event_payload,
    record_context_compacted_event,
    record_context_pipeline_events,
    truncate_event_text,
)
from app.agent.events import append_event, commit_agent_progress, now_utc
from app.agent.intent import IntentFrame, intent_engine
from app.agent.intent_router import intent_router
from app.agent.messages import AgentMessage
from app.agent.planner import AgentPlanner, agent_planner
from app.agent.planner_types import PlannerStep, ToolCallRequest, ToolObservation
from app.agent.ports import AgentPorts
from app.agent.recovery import recover_run_state
from app.agent.skill_events import skill_lifecycle
from app.agent.state import AgentEventKind, AgentRole, AgentRunStatus, PlannerActionKind
from app.agent.state_machine import set_run_status
from app.agent.subagents.coordinator import coordinator_planner
from app.agent.subagents.scheduler import coordinator_worker_scheduler
from app.agent.subagents.worker_types import worker_type_router
from app.agent.task_frame import TaskFrame
from app.agent.tool_runner import agent_tool_runner
from app.core.config import settings
from app.db.tables import AgentEventTable, AgentRunTable, ChatMessageTable, ChatSessionTable
from app.services.runtime_services import runtime_services
from app.services.security.risk import RiskLevel, ToolAction

logger = logging.getLogger("app.agent.loop")


class AssistantDeltaBatcher:
    """Batch small streaming fragments before persisting UI events."""

    def __init__(
        self,
        emit,
        *,
        min_chars: int = 500,
        max_interval_seconds: float = 0.20,
    ) -> None:
        self._emit = emit
        self._min_chars = min_chars
        self._max_interval_seconds = max_interval_seconds
        self._buffer: list[str] = []
        self._size = 0
        self._last_flush = time.monotonic()

    def add(self, delta: str) -> None:
        if not delta:
            return
        text = str(delta)
        self._buffer.append(text)
        self._size += len(text)
        now = time.monotonic()
        if self._size >= self._min_chars or now - self._last_flush >= self._max_interval_seconds:
            self.flush()

    def flush(self) -> None:
        if not self._buffer:
            return
        self._emit("".join(self._buffer))
        self._buffer.clear()
        self._size = 0
        self._last_flush = time.monotonic()


class AgentLoop:
    def __init__(
        self,
        ports: AgentPorts | None = None,
        planner: AgentPlanner | None = None,
    ) -> None:
        self.ports = ports or AgentPorts(
            context=context_adapter,
            policy=security_adapter,
            tools=tool_adapter,
        )
        self.planner = planner or (
            agent_planner if ports is None else AgentPlanner(tools=self.ports.tools)
        )

    def run(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        prompt: str,
        messages: Sequence[ChatMessageTable],
    ) -> None:
        if not run.agent_role:
            run.agent_role = AgentRole.COORDINATOR.value
        if run.status != AgentRunStatus.RUNNING.value:
            set_run_status(run, AgentRunStatus.RUNNING)
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.USER_MESSAGE,
            content=prompt,
            payload=self._display_payload("收到用户消息", prompt[:160], "running", step=0),
        )
        self._commit_progress(db)
        self._record_handoff_received_if_needed(db, run)
        skill_lifecycle.maybe_suggest_skills_for_prompt(
            db,
            run=run,
            tools=self.ports.tools,
            prompt=prompt,
        )

        if hasattr(self.ports.context, "build_for_run"):
            context = self.ports.context.build_for_run(
                db,
                session_id=run.session_id,
                run_id=run.id,
                prompt=prompt,
            )
        else:
            context = self.ports.context.build(messages=[AgentMessage(role="user", content=prompt)])
        record_context_pipeline_events(db, run=run, context=context)
        self._record_compaction_if_needed(db, run, context)
        if self._try_coordinate_objective(db, run=run, prompt=prompt):
            return
        intent_frame = self._classify_intent(db, run=run, prompt=prompt)
        task_frame = TaskFrame.from_intent_frame(intent_frame)
        self._record_task_frame(db, run=run, task_frame=task_frame, intent_frame=intent_frame)
        if intent_frame.requires_clarification:
            self._request_clarification(db, run=run, intent_frame=intent_frame)
            return
        self._drive_loop(
            db,
            run=run,
            prompt=prompt,
            context_messages=context.messages,
            task_frame=task_frame,
            intent_frame=intent_frame,
        )

    def run_worker(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        prompt: str,
        context_messages: list[AgentMessage],
    ) -> None:
        run.agent_role = AgentRole.WORKER.value
        if run.status != AgentRunStatus.RUNNING.value:
            set_run_status(run, AgentRunStatus.RUNNING)
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.USER_MESSAGE,
            content=prompt,
            payload={
                "agent_role": AgentRole.WORKER.value,
                "agent_type": run.agent_type,
                **self._display_payload("Worker 已启动", prompt[:160], "running", step=0),
            },
        )
        self._commit_progress(db)
        context = self.ports.context.build(context_messages)
        record_context_pipeline_events(db, run=run, context=context)
        self._record_compaction_if_needed(db, run, context)
        intent_frame = self._classify_intent(db, run=run, prompt=prompt)
        task_frame = TaskFrame.from_intent_frame(intent_frame)
        self._record_task_frame(db, run=run, task_frame=task_frame, intent_frame=intent_frame)
        self._drive_loop(
            db,
            run=run,
            prompt=prompt,
            context_messages=context.messages,
            task_frame=task_frame,
            intent_frame=intent_frame,
        )

    def resume_after_approval(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        approved: bool,
        resolution_already_recorded: bool = False,
    ) -> None:
        resumable_statuses = {AgentRunStatus.WAITING_APPROVAL.value, AgentRunStatus.RUNNING.value}
        if run.status not in resumable_statuses:
            logger.info("agent_run_resume_ignored run_id=%s status=%s", run.id, run.status)
            return

        checkpoint = None
        if not resolution_already_recorded:
            checkpoint = runtime_services.approval_service.latest_for_run(
                db,
                run_id=run.id,
                status=runtime_services.approval_service.pending_status,
            )
            if checkpoint:
                checkpoint = (
                    runtime_services.approval_service.approve(db, approval_id=checkpoint.id)
                    if approved
                    else runtime_services.approval_service.reject(db, approval_id=checkpoint.id)
                )
        else:
            checkpoint = runtime_services.approval_service.latest_for_run(
                db,
                run_id=run.id,
            )

        if not resolution_already_recorded:
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.APPROVAL_RESOLVED,
                content="用户已同意审批。" if approved else "用户已拒绝审批。",
                payload={
                    "approved": approved,
                    "approval_id": checkpoint.id if checkpoint else None,
                    **self._display_payload(
                        "审批已处理",
                        "用户已同意审批。" if approved else "用户已拒绝审批。",
                        "running" if approved else "completed",
                        step=self._pending_step(load_pending_tool(run)),
                    ),
                },
            )
            self._commit_progress(db)

        if not approved:
            clear_pending_tool(run)
            self._finish_with_message(
                db,
                run=run,
                content="已取消本次需要审批的操作，没有执行任何工具。",
            )
            return

        pending_tool = load_pending_tool(run)
        pending_step = self._pending_step(pending_tool)
        pending_call = deserialize_tool_call(pending_tool.get("tool_call"))
        prompt = str(pending_tool.get("prompt") or "")
        context_messages = deserialize_messages(pending_tool.get("context_messages"))
        executed_calls = pending_tool.get("executed_calls")
        observations_payload = pending_tool.get("observations")
        remaining_tool_calls = deserialize_tool_calls(pending_tool.get("remaining_tool_calls"))
        if (
            not pending_call
            or not isinstance(executed_calls, list)
            or not isinstance(observations_payload, list)
        ):
            self._fail_run(db, run=run, content="审批恢复失败：没有找到完整的待执行状态。")
            return

        recovered = recover_run_state(self._list_events(db, run.id))
        if run.status != AgentRunStatus.RUNNING.value:
            set_run_status(run, AgentRunStatus.RUNNING)
        observations = [
            ToolObservation(
                tool_call_id=str(item.get("tool_call_id") or ""),
                tool_name=str(item.get("tool_name") or ""),
                tool_input=self._safe_tool_input(item),
                success=bool(item.get("success")),
                content=str(item.get("content") or ""),
            )
            for item in observations_payload
            if isinstance(item, dict)
        ]
        observations = [*recovered.observations, *observations]
        executed_call_set = {*recovered.executed_calls, *[str(item) for item in executed_calls]}
        outcome = agent_tool_runner.run_tool_calls(
            db,
            run=run,
            ports=self.ports,
            tool_calls=[pending_call, *remaining_tool_calls],
            executed_tool_call_ids=executed_call_set,
            approved_tool_call_ids={pending_call.id},
            step=self._pending_step(pending_tool),
        )
        observations.extend(outcome.observations)
        clear_pending_tool(run)
        if checkpoint:
            runtime_services.approval_service.resume(db, approval_id=checkpoint.id)
        if outcome.status == "failed":
            self._fail_run(
                db,
                run=run,
                content="工具执行失败，当前 run 已停止。",
                finish_reason="failed",
                step=self._pending_step(pending_tool),
            )
            return
        if outcome.status == "paused" and outcome.pending_call:
            self._pause_for_approval(
                db,
                run=run,
                prompt=prompt or recovered.prompt or "",
                context_messages=context_messages or recovered.context_messages,
                observations=observations,
                executed_calls=executed_call_set,
                pending_call=outcome.pending_call,
                remaining_tool_calls=[],
                reason=outcome.pending_reason or "需要用户审批。",
                approval_payload=outcome.pending_policy_payload,
            )
            return
        self._drive_loop(
            db,
            run=run,
            prompt=prompt or recovered.prompt or "",
            context_messages=context_messages or recovered.context_messages,
            observations=observations,
            executed_calls=executed_call_set,
            intent_frame=self._classify_intent(
                db,
                run=run,
                prompt=prompt or recovered.prompt or "",
                record_events=False,
            ),
            start_step=(pending_step or 0) + 1,
        )

    def resume_run(self, db: Session, *, run: AgentRunTable) -> None:
        if run.status != AgentRunStatus.RUNNING.value:
            logger.info("agent_run_resume_ignored run_id=%s status=%s", run.id, run.status)
            return

        recovered = recover_run_state(self._list_events(db, run.id))
        if recovered.cancelled or recovered.failed or recovered.completed:
            logger.info("agent_run_resume_ignored_terminal_events run_id=%s", run.id)
            return

        if recovered.incomplete_tool_calls:
            pending = recovered.incomplete_tool_calls[0]
            self._fail_run(
                db,
                run=run,
                content=(
                    "恢复运行失败：检测到上次运行中断在工具调用之后、工具结果写入之前。"
                    "为了避免重复执行工具，本次运行已停止。"
                ),
                payload={
                    "tool_name": pending.tool_name,
                    "tool_input": pending.tool_input,
                    "tool_call_id": pending.tool_call_id,
                },
            )
            return

        if not recovered.prompt:
            self._fail_run(db, run=run, content="恢复运行失败：没有找到用户输入事件。")
            return

        self._drive_loop(
            db,
            run=run,
            prompt=recovered.prompt,
            context_messages=recovered.context_messages,
            observations=recovered.observations,
            executed_calls=recovered.executed_calls,
            intent_frame=self._classify_intent(
                db,
                run=run,
                prompt=recovered.prompt,
                record_events=False,
            ),
        )

    def cancel(self, db: Session, *, run: AgentRunTable) -> None:
        if run.status == AgentRunStatus.COMPLETED.value:
            return
        from app.agent.subagents.runtime import subagent_runtime

        subagent_runtime.cancel_parent_subagents(db, parent_run_id=run.id)
        clear_pending_tool(run)
        if run.status != AgentRunStatus.CANCELLED.value:
            set_run_status(run, AgentRunStatus.CANCELLED)
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.RUN_CANCELLED,
            content="用户已取消本次运行。",
            payload=self._display_payload("运行已取消", "用户已取消本次运行。", "failed"),
        )
        self._commit_progress(db)

    def _drive_loop(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        prompt: str,
        context_messages: list[AgentMessage],
        observations: list[ToolObservation] | None = None,
        executed_calls: set[str] | None = None,
        task_frame: TaskFrame | None = None,
        intent_frame: IntentFrame | None = None,
        start_step: int = 1,
    ) -> None:
        observations = observations or []
        executed_calls = executed_calls or set()
        intent_frame = intent_frame or self._classify_intent(
            db,
            run=run,
            prompt=prompt,
            record_events=False,
        )
        task_frame = task_frame or TaskFrame.from_intent_frame(intent_frame)
        started_at = time.monotonic()

        first_step = max(1, start_step)
        last_step = first_step + max(1, settings.agent_max_steps) - 1
        for step in range(first_step, last_step + 1):
            if self._timed_out(started_at):
                self._fail_run(
                    db,
                    run=run,
                    content=f"运行超时：超过 {settings.agent_run_timeout_seconds} 秒。",
                    payload={"timeout_seconds": settings.agent_run_timeout_seconds},
                    finish_reason="timeout",
                    step=step,
                )
                return

            observation_messages = [
                AgentMessage(
                    role="tool",
                    content=item.content,
                    tool_call_id=item.tool_call_id,
                    tool_name=item.tool_name,
                    payload={"success": item.success, "tool_input": item.tool_input},
                )
                for item in observations
            ]
            context = self.ports.context.build([*context_messages, *observation_messages])
            record_context_pipeline_events(db, run=run, context=context, step=step)
            self._record_compaction_if_needed(db, run, context, step=step)
            planner_request = self._planner_request_preview(
                prompt=prompt,
                context=context,
                observations=observations,
                run=run,
            )
            runtime_services.hook_manager.before_model_call(
                {
                    "run_id": run.id,
                    "prompt_size": len(prompt),
                    "context_token_estimate": context.token_estimate,
                    "observation_count": len(observations),
                    "step": step,
                    **({"planner_request": planner_request} if planner_request else {}),
                    **self._display_payload(
                        "正在理解问题",
                        "正在整理上下文并准备模型决策。",
                        "running",
                        step=step,
                    ),
                    **self._context_window_event_payload(context.context_window),
                },
                db=db,
                session_id=run.session_id,
            )
            self._commit_progress(db)
            self._append_model_waiting_event(db, run, step=step)
            self._commit_progress(db)
            model_started_at = time.monotonic()
            model_attempt_count_before = self._model_attempt_count()
            action = self._plan_next_action(
                db,
                run=run,
                prompt=prompt,
                context=context,
                observations=observations,
                step=step,
            )
            model_elapsed_ms = int((time.monotonic() - model_started_at) * 1000)
            model_attempt_count_after = self._model_attempt_count()
            model_attempt_count = max(1, model_attempt_count_after - model_attempt_count_before)
            model_retry_count = max(0, model_attempt_count - 1)
            action = self._guard_handoff_first_action(
                db,
                run=run,
                action=action,
                observations=observations,
                step=step,
            )
            action = intent_router.reconcile_action(
                prompt,
                action=action,
                observations=observations,
                agent_role=run.agent_role or AgentRole.COORDINATOR.value,
                task_frame=task_frame,
                intent_frame=intent_frame,
            )
            self._record_intent_policy_block_if_needed(db, run=run, action=action, step=step)
            runtime_services.hook_manager.after_model_call(
                {
                    "run_id": run.id,
                    "action_kind": action.kind.value,
                    "tool_names": [call.name for call in action.tool_calls],
                    "step": step,
                    "model_elapsed_ms": model_elapsed_ms,
                    "first_delta_elapsed_ms": None,
                    "model_attempt_count": model_attempt_count,
                    "model_retry_count": model_retry_count,
                    "model_name": settings.agent_model_name,
                    "finish_reason": self._action_finish_reason(action),
                    **self._display_payload(
                        "模型决策完成",
                        self._action_status_text(action),
                        "running" if action.kind == PlannerActionKind.TOOL else "completed",
                        step=step,
                    ),
                },
                db=db,
                session_id=run.session_id,
            )
            self._commit_progress(db)
            outcome = self._apply_action(
                db,
                run=run,
                prompt=prompt,
                action=action,
                context_messages=context.messages,
                observations=observations,
                executed_calls=executed_calls,
                step=step,
            )
            if outcome in {"finished", "paused", "failed"}:
                return

        self._fail_run(
            db,
            run=run,
            content=f"已达到单次运行最大步数 {settings.agent_max_steps}，本轮停止。",
            payload={"max_steps": settings.agent_max_steps},
            finish_reason="max_steps",
            step=settings.agent_max_steps,
        )

    def _try_coordinate_objective(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        prompt: str,
    ) -> bool:
        if run.agent_role != AgentRole.COORDINATOR.value:
            return False
        if not self._should_use_coordinator_schedule(prompt):
            return False
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.TEAM_PLAN_STARTED,
            content="Coordinator 正在生成多 Agent team plan。",
            payload={
                "objective": prompt,
                "display_title": "生成团队计划",
                "display_summary": "Coordinator 正在判断是否需要拆分 worker。",
                "progress_state": "running",
            },
        )
        team_plan = coordinator_planner.build_team_plan(db, parent_run=run, objective=prompt)
        plan = coordinator_planner.build_phase_plan(db, parent_run=run, objective=prompt)
        dispatch = coordinator_worker_scheduler.build_dispatch_plan(
            db,
            parent_run=run,
            tasks=plan.tasks,
        )
        team_payload = self._team_plan_payload(team_plan, dispatch)
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.TEAM_PLAN_CREATED,
            content=self._render_team_plan(team_payload),
            payload=team_payload,
        )
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.COORDINATOR_PHASE_PLAN,
            content=self._render_phase_plan(plan),
            payload={
                "objective": plan.objective,
                "phases": plan.phases,
                "tasks": [
                    {
                        "phase": task.phase,
                        "description": task.description,
                        "agent_type": task.agent_type,
                        "mode": task.mode,
                        "target_task_id": task.target_task_id,
                        "blocked_reason": task.blocked_reason,
                        "worker_routing": self._worker_routing_payload(task.agent_type),
                    }
                    for task in plan.tasks
                ],
                "unsupported_agent_types": plan.unsupported_agent_types,
                "active_phase": dispatch.active_phase,
                "deferred_tasks": dispatch.deferred,
                "blocked_tasks": dispatch.blocked,
            },
        )
        for agent_type, reason in sorted(plan.unsupported_agent_types.items()):
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.COORDINATOR_PHASE_BLOCKED,
                content=f"{agent_type} worker 暂不可用：{reason}",
                payload={"agent_type": agent_type, "reason": reason},
            )
        if dispatch.blocked or plan.unsupported_agent_types:
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.TEAM_PHASE_BLOCKED,
                content="部分 worker 暂不可调度，Coordinator 已记录阻塞原因。",
                payload={
                    "objective": prompt,
                    "phase": dispatch.active_phase,
                    "blocked_tasks": dispatch.blocked,
                    "unsupported_agent_types": plan.unsupported_agent_types,
                    "progress_state": "waiting_approval",
                },
            )
        if dispatch.active_phase:
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.TEAM_PHASE_STARTED,
                content=f"Coordinator 已进入 {dispatch.active_phase} 阶段。",
                payload={
                    "objective": prompt,
                    "phase": dispatch.active_phase,
                    "ready_count": len(dispatch.ready),
                    "deferred_tasks": dispatch.deferred,
                    "blocked_tasks": dispatch.blocked,
                    "progress_state": "running",
                },
            )
        result = coordinator_planner.schedule_objective(
            db,
            parent_run=run,
            tool_call_id=f"coordinate-{run.id}",
            objective=prompt,
            run_in_background=True,
        )
        if result.status == "running":
            synthesis = coordinator_planner.synthesize(
                db,
                parent_run=run,
                objective=prompt,
                blocked_capabilities=plan.unsupported_agent_types,
            )
            content = (
                "已进入 Coordinator 多任务调度模式。"
                "我已经把可并发的研究任务交给 researcher worker 后台执行。\n\n"
                f"{synthesis.rendered}"
            )
            self._append_assistant_event(db, run=run, content=content)
            return True
        else:
            synthesis = coordinator_planner.synthesize(
                db,
                parent_run=run,
                objective=prompt,
                blocked_capabilities=plan.unsupported_agent_types,
            )
            content = synthesis.rendered
        self._finish_with_message(db, run=run, content=content)
        return True

    def _record_handoff_received_if_needed(self, db: Session, run: AgentRunTable) -> None:
        session = db.get(ChatSessionTable, run.session_id)
        if not session or not session.handoff_package_id:
            return
        existing = db.scalar(
            select(AgentEventTable.id)
            .where(
                AgentEventTable.run_id == run.id,
                AgentEventTable.kind == AgentEventKind.HANDOFF_RECEIVED.value,
            )
            .limit(1)
        )
        if existing:
            return
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.HANDOFF_RECEIVED,
            content="已接收线程交接包。",
            payload={
                "handoff_id": session.handoff_package_id,
                "source_session_id": session.source_session_id,
                **self._display_payload(
                    "已接收线程交接",
                    "当前线程将基于旧线程交接包继续任务，并先验证当前项目状态。",
                    "completed",
                    step=0,
                ),
            },
        )
        self._commit_progress(db)

    def _classify_intent(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        prompt: str,
        record_events: bool = True,
    ) -> IntentFrame:
        session = db.get(ChatSessionTable, run.session_id)
        if record_events:
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.INTENT_CLASSIFYING,
                content="正在识别当前任务意图。",
                payload=self._display_payload(
                    "识别任务意图",
                    "正在判断当前输入属于对话、只读、写入、交接、记忆或工具任务。",
                    "running",
                    step=0,
                ),
            )
            self._commit_progress(db)
        intent_frame = intent_engine.classify_turn(
            prompt=prompt,
            run_id=run.id,
            session_id=run.session_id,
            is_handoff_session=bool(session and session.handoff_package_id),
            available_tool_names=self._available_tool_names(),
            recent_user_messages=[],
        )
        if record_events:
            self._record_intent_classified(db, run=run, intent_frame=intent_frame)
        return intent_frame

    def _record_intent_classified(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        intent_frame: IntentFrame,
    ) -> None:
        payload = {
            **intent_frame.to_payload(),
            **self._display_payload(
                "任务意图已识别",
                self._intent_status_text(intent_frame),
                "completed",
                step=0,
            ),
        }
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.INTENT_CLASSIFIED,
            content=self._intent_status_text(intent_frame),
            payload=payload,
        )
        if intent_frame.conflict_reasons:
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.INTENT_CONFLICT,
                content="意图识别存在规则/模型冲突，已采用保守策略。",
                payload={
                    **intent_frame.to_payload(),
                    **self._display_payload(
                        "意图冲突",
                        "规则和模型判断不一致，已采用保守策略。",
                        "completed",
                        step=0,
                    ),
                },
            )
        self._commit_progress(db)

    def _record_task_frame(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        task_frame: TaskFrame,
        intent_frame: IntentFrame | None = None,
    ) -> None:
        existing = db.scalar(
            select(AgentEventTable.id)
            .where(
                AgentEventTable.run_id == run.id,
                AgentEventTable.kind == AgentEventKind.TASK_FRAME.value,
            )
            .limit(1)
        )
        if existing:
            return
        payload = {
            **task_frame.to_payload(),
            **({"latest_intent_frame": intent_frame.to_payload()} if intent_frame else {}),
            **self._display_payload(
                "当前任务框架",
                task_frame.summary,
                "completed",
                step=0,
            ),
        }
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.TASK_FRAME,
            content=task_frame.summary,
            payload=payload,
        )
        self._commit_progress(db)

    def _record_intent_policy_block_if_needed(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        action: PlannerStep,
        step: int,
    ) -> None:
        block = intent_router.action_policy_block(action)
        if not block:
            return
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.INTENT_POLICY_BLOCKED,
            content=str(block.get("reason") or "工具调用被当前意图策略阻止。"),
            payload={
                **block,
                **self._display_payload(
                    "工具调用已被阻止",
                    str(block.get("reason") or "工具调用被当前意图策略阻止。"),
                    "completed",
                    step=step,
                ),
                "step": step,
            },
        )
        self._commit_progress(db)

    def _request_clarification(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        intent_frame: IntentFrame,
    ) -> None:
        question = intent_frame.clarification_question or "请补充当前任务的具体目标。"
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.CLARIFICATION_REQUESTED,
            content=question,
            payload={
                **intent_frame.to_payload(),
                **self._display_payload("需要澄清", question, "completed", step=0),
            },
        )
        self._finish_with_message(
            db,
            run=run,
            content=question,
            finish_reason="clarification_needed",
            step=0,
        )

    def _available_tool_names(self) -> list[str]:
        try:
            return [str(item.get("name")) for item in self.ports.tools.list_tools()]
        except Exception:
            logger.exception("intent_available_tools_failed")
            return []

    @staticmethod
    def _intent_status_text(intent_frame: IntentFrame) -> str:
        return (
            f"{intent_frame.phase.value} / {intent_frame.action_mode.value}，"
            f"置信度 {intent_frame.confidence:.2f}。"
        )

    def _plan_next_action(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        prompt: str,
        context: AgentContext,
        observations: list[ToolObservation],
        step: int,
    ) -> PlannerStep:
        if hasattr(self.planner, "plan_stream"):
            batcher = AssistantDeltaBatcher(
                lambda delta: self._append_assistant_delta(
                    db,
                    run,
                    delta=delta,
                    step=step,
                ),
            )
            try:
                return self.planner.plan_stream(
                    prompt,
                    context=context,
                    observations=observations,
                    db=db,
                    session_id=run.session_id,
                    run_id=run.id,
                    agent_role=run.agent_role or AgentRole.COORDINATOR.value,
                    on_delta=batcher.add,
                )
            finally:
                batcher.flush()
        return self.planner.plan(
            prompt,
            context=context,
            observations=observations,
            db=db,
            session_id=run.session_id,
            run_id=run.id,
            agent_role=run.agent_role or AgentRole.COORDINATOR.value,
        )

    def _planner_request_preview(
        self,
        *,
        prompt: str,
        context: AgentContext,
        observations: list[ToolObservation],
        run: AgentRunTable,
    ) -> dict[str, Any] | None:
        builder = getattr(self.planner, "build_model_request_preview", None)
        if not callable(builder):
            return None
        try:
            return builder(
                prompt,
                context=context,
                observations=observations,
                session_id=run.session_id,
                run_id=run.id,
            )
        except Exception:
            logger.exception("planner_request_preview_failed run_id=%s", run.id)
            return None

    @staticmethod
    def _context_window_event_payload(context_window: dict[str, Any]) -> dict[str, Any]:
        return context_window_event_payload(context_window)

    @staticmethod
    def _compact_context_window_for_event(context_window: dict[str, Any]) -> dict[str, Any]:
        return compact_context_window_for_event(context_window)

    @staticmethod
    def _compact_context_section(section: dict[str, Any]) -> dict[str, Any]:
        return compact_context_section(section)

    @staticmethod
    def _truncate_event_text(value: str, limit: int) -> str:
        return truncate_event_text(value, limit)

    @staticmethod
    def _model_attempt_count() -> int:
        try:
            return int(getattr(agent_planner, "_last_attempt_count", 0))
        except (TypeError, ValueError):
            return 0


    def _guard_handoff_first_action(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        action: PlannerStep,
        observations: list[ToolObservation],
        step: int,
    ) -> PlannerStep:
        if step != 1 or observations:
            return action
        if action.kind != PlannerActionKind.TOOL or not intent_router.action_has_write_tool(action):
            return action
        session = db.get(ChatSessionTable, run.session_id)
        if not session or not session.handoff_package_id:
            return action
        return PlannerStep(
            kind=PlannerActionKind.TOOL,
            content=(
                "当前线程由交接包创建。按照接力策略，我会先只读验证当前项目状态，"
                "暂不直接执行写入操作。"
            ),
            tool_calls=[
                ToolCallRequest.create(
                    "list_project_files",
                    {"path": ".", "depth": 2, "limit": 120},
                )
            ],
            plan=["接收交接包", "只读检查项目结构", "确认当前状态后再决定是否需要修改"],
        )

    def _apply_action(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        prompt: str,
        action: PlannerStep,
        context_messages: list[AgentMessage],
        observations: list[ToolObservation],
        executed_calls: set[str],
        step: int,
    ) -> str:
        if action.plan:
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.PLAN,
                content="\n".join(f"{index}. {item}" for index, item in enumerate(action.plan, 1)),
                payload={
                    "items": action.plan,
                    **self._display_payload(
                        "计划已生成",
                        " / ".join(action.plan[:3]),
                        "running",
                        step=step,
                    ),
                },
            )
            self._commit_progress(db)

        if action.kind in {PlannerActionKind.REPLY, PlannerActionKind.DONE}:
            self._finish_with_message(
                db,
                run=run,
                content=action.content,
                finish_reason="completed",
                step=step,
            )
            return "finished"

        if action.kind != PlannerActionKind.TOOL or not action.tool_calls:
            self._finish_with_message(
                db,
                run=run,
                content="没有可执行的下一步，当前任务已结束。",
                finish_reason="completed",
                step=step,
            )
            return "finished"

        outcome = agent_tool_runner.run_tool_calls(
            db,
            run=run,
            ports=self.ports,
            tool_calls=action.tool_calls,
            executed_tool_call_ids=executed_calls,
            step=step,
        )
        observations.extend(outcome.observations)
        if outcome.status == "failed":
            self._fail_run(
                db,
                run=run,
                content="工具执行失败，当前 run 已停止。",
                finish_reason="failed",
                step=step,
            )
            return "failed"
        if outcome.status == "paused" and outcome.pending_call:
            pending_index = action.tool_calls.index(outcome.pending_call)
            self._pause_for_approval(
                db,
                run=run,
                prompt=prompt,
                context_messages=context_messages,
                observations=observations,
                executed_calls=executed_calls,
                pending_call=outcome.pending_call,
                remaining_tool_calls=action.tool_calls[pending_index + 1 :],
                reason=outcome.pending_reason or "需要用户审批。",
                approval_payload=outcome.pending_policy_payload,
                step=step,
            )
            return "paused"

        return "continue"
    @staticmethod
    def _should_use_coordinator_schedule(prompt: str) -> bool:
        normalized = prompt.lower()
        explicit_keywords = (
            "多 agent",
            "多agent",
            "multi agent",
            "multi-agent",
            "worker",
            "并发",
            "调度",
            "coordinator",
            "子 agent",
            "子agent",
        )
        if any(keyword in normalized for keyword in explicit_keywords):
            return True

        phase_keywords = (
            "编排",
            "工具层",
            "安全",
            "上下文",
            "agent loop",
        )
        action_keywords = ("实现", "修改", "测试", "验证", "接入", "开发")
        return (
            sum(1 for keyword in phase_keywords if keyword in normalized) >= 2
            and any(keyword in normalized for keyword in action_keywords)
        )

    @staticmethod
    def _render_phase_plan(plan) -> str:
        lines = [
            f"Coordinator 阶段计划：{plan.objective}",
            f"阶段：{' -> '.join(plan.phases)}",
        ]
        for index, task in enumerate(plan.tasks, 1):
            suffix = f"（{task.blocked_reason}）" if task.blocked_reason else ""
            lines.append(
                f"{index}. [{task.phase}/{task.agent_type}/{task.mode}] "
                f"{task.description}{suffix}"
            )
        return "\n".join(lines)

    @staticmethod
    def _team_plan_payload(team_plan, dispatch) -> dict[str, Any]:
        return {
            "objective": team_plan.objective,
            "mode": team_plan.mode,
            "reason": team_plan.reason,
            "phases": team_plan.phases,
            "constraints": team_plan.constraints,
            "success_criteria": team_plan.success_criteria,
            "risk_level": team_plan.risk_level,
            "unsupported_agent_types": team_plan.unsupported_agent_types,
            "active_phase": dispatch.active_phase,
            "deferred_tasks": dispatch.deferred,
            "blocked_tasks": dispatch.blocked,
            "tasks": [
                {
                    "phase": task.phase,
                    "description": task.description,
                    "agent_type": task.agent_type,
                    "mode": task.mode,
                    "target_task_id": task.target_task_id,
                    "blocked_reason": task.blocked_reason,
                    "expected_output": AgentLoop._worker_expected_output(task.agent_type),
                    "success_criteria": AgentLoop._worker_success_criteria(task.agent_type),
                    "worker_routing": AgentLoop._worker_routing_payload(task.agent_type),
                }
                for task in team_plan.tasks
            ],
            "display_title": "团队计划已生成",
            "display_summary": (
                f"{team_plan.mode}，阶段：{' -> '.join(team_plan.phases)}，"
                f"worker 数：{len(team_plan.tasks)}。"
            ),
            "progress_state": "completed",
        }

    @staticmethod
    def _render_team_plan(payload: dict[str, Any]) -> str:
        lines = [
            f"团队计划：{payload['objective']}",
            f"模式：{payload['mode']}",
            f"原因：{payload['reason']}",
            f"阶段：{' -> '.join(payload['phases'])}",
            "",
            "Worker：",
        ]
        for index, task in enumerate(payload["tasks"], 1):
            suffix = f"（阻塞：{task['blocked_reason']}）" if task.get("blocked_reason") else ""
            lines.append(
                f"{index}. [{task['phase']}/{task['agent_type']}/{task['mode']}] "
                f"{task['description']}{suffix}"
            )
        return "\n".join(lines)

    @staticmethod
    def _worker_expected_output(agent_type: str) -> str:
        if agent_type == "researcher":
            return "发现、证据路径、结论、风险和建议下一步。"
        if agent_type == "coder":
            return "修改文件、关键逻辑、diff 摘要、风险和建议验证方式。"
        if agent_type == "tester":
            return "执行命令、通过项、失败项、关键日志和剩余风险。"
        if agent_type == "reviewer":
            return "按严重程度排序的问题、证据路径、影响和建议。"
        return "结构化摘要、证据和下一步。"

    @staticmethod
    def _worker_success_criteria(agent_type: str) -> list[str]:
        if agent_type == "researcher":
            return ["只读完成研究", "输出证据路径", "不修改工作区"]
        if agent_type == "coder":
            return ["按 Coordinator 规格最小改动", "写入走审批链路", "输出风险和验证建议"]
        if agent_type == "tester":
            return ["运行或设计验证路径", "输出命令和结果", "不修改源码"]
        if agent_type == "reviewer":
            return ["只读审查", "问题按严重程度排序", "给出文件路径和影响"]
        return ["完成自包含任务", "输出可供 Coordinator 综合的结果"]

    @staticmethod
    def _worker_routing_payload(agent_type: str) -> dict[str, str] | None:
        spec = worker_type_router.spec(agent_type)
        if not spec:
            return None
        return {
            "phase": spec.phase,
            "concurrency": spec.concurrency,
            "purpose": spec.purpose,
            "mutates_workspace": str(spec.mutates_workspace),
        }

    def _pause_for_approval(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        prompt: str,
        context_messages: list[AgentMessage],
        observations: list[ToolObservation],
        executed_calls: set[str],
        pending_call: ToolCallRequest,
        remaining_tool_calls: list[ToolCallRequest],
        reason: str,
        approval_payload: dict[str, Any] | None,
        step: int | None = None,
    ) -> None:
        store_pending_tool(
            run,
            pending_call,
            prompt=prompt,
            context_messages=context_messages,
            observations=observations,
            executed_calls=executed_calls,
            remaining_tool_calls=remaining_tool_calls,
            approval_payload=approval_payload,
            step=step,
        )
        approval = runtime_services.approval_service.create_checkpoint(
            db,
            run_id=run.id,
            step_id=pending_call.id,
            tool_name=pending_call.name,
            tool_action=self._approval_tool_action(approval_payload),
            tool_args=pending_call.input,
            risk_level=self._approval_risk_level(approval_payload),
            decision_reason=reason,
            resume_payload=load_pending_tool(run),
        )
        set_run_status(run, AgentRunStatus.WAITING_APPROVAL)
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.APPROVAL_REQUEST,
            content=reason,
            payload={
                **self._display_payload("等待审批", reason, "waiting_approval", step=step),
                "approval_id": approval.id,
                "tool_call_id": pending_call.id,
                "tool_name": pending_call.name,
                "tool_input": pending_call.input,
                "tool_action": approval.tool_action.value,
                "risk_level": approval.risk_level.value,
                "step": step,
                "finish_reason": "waiting_approval",
                **(approval_payload or {}),
            },
        )
        self._commit_progress(db)
        self._append_assistant_message(
            db,
            run.session_id,
            f"需要审批：{reason}。同意后我会继续执行。",
        )

    def _finish_with_message(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        content: str,
        finish_reason: str = "completed",
        step: int | None = None,
    ) -> None:
        set_run_status(run, AgentRunStatus.COMPLETED)
        if run.agent_role != AgentRole.WORKER.value:
            self._append_assistant_message(db, run.session_id, content)
        self._append_assistant_event(
            db,
            run=run,
            content=content,
            payload={"finish_reason": finish_reason, "step": step},
        )
        if finish_reason == "completed":
            skill_lifecycle.maybe_propose_skill_from_run(
                db,
                run=run,
                tools=self.ports.tools,
                finish_reason=finish_reason,
            )

    def _append_assistant_event(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        content: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.ASSISTANT_MESSAGE,
            content=content,
            payload={
                **self._display_payload(
                    "最终回复",
                    content[:180],
                    "completed",
                    step=(payload or {}).get("step") if isinstance(payload, dict) else None,
                ),
                **(payload or {}),
            },
        )
        self._commit_progress(db)

    def _fail_run(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        content: str,
        payload: dict[str, Any] | None = None,
        finish_reason: str = "failed",
        step: int | None = None,
    ) -> None:
        set_run_status(run, AgentRunStatus.FAILED, error_message=content)
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.ERROR,
            content=content,
            payload={
                **self._display_payload("运行失败", content[:180], "failed", step=step),
                "finish_reason": finish_reason,
                "step": step,
                **(payload or {}),
            },
        )
        self._commit_progress(db)

    def _record_compaction_if_needed(
        self,
        db: Session,
        run: AgentRunTable,
        context: AgentContext,
        step: int | None = None,
    ) -> None:
        record_context_compacted_event(db, run=run, context=context, step=step)

    def _append_model_waiting_event(
        self,
        db: Session,
        run: AgentRunTable,
        *,
        step: int,
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.MODEL_WAITING,
            content="模型正在生成下一步决策。",
            payload={
                **self._display_payload(
                    "等待模型返回",
                    "模型正在生成下一步决策。",
                    "running",
                    step=step,
                ),
                "step": step,
                "progress_reason": "model_call_in_progress",
            },
        )

    def _append_assistant_delta(
        self,
        db: Session,
        run: AgentRunTable,
        *,
        delta: str,
        step: int,
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.ASSISTANT_DELTA,
            content=delta,
            payload={
                **self._display_payload(
                    "正在生成回复",
                    "模型正在生成回复内容。",
                    "running",
                    step=step,
                ),
                "delta": delta,
                "step": step,
                "progress_reason": "assistant_message_streaming",
            },
        )
        self._commit_progress(db)

    @staticmethod
    def _append_assistant_message(db: Session, session_id: str, content: str) -> None:
        db.add(
            ChatMessageTable(
                id=f"msg-agent-{uuid.uuid4().hex[:12]}",
                session_id=session_id,
                role="assistant",
                content=content,
                created_at=now_utc(),
            )
        )

    @staticmethod
    def _safe_tool_input(item: dict[str, Any]) -> dict[str, Any]:
        tool_input = item.get("tool_input")
        return tool_input if isinstance(tool_input, dict) else {}

    @staticmethod
    def _pending_step(pending_tool: dict[str, Any]) -> int | None:
        value = pending_tool.get("step")
        return value if isinstance(value, int) else None

    @staticmethod
    def _approval_tool_action(payload: dict[str, Any] | None) -> ToolAction:
        value = str((payload or {}).get("tool_action") or "")
        try:
            return ToolAction(value)
        except ValueError:
            return ToolAction.UNKNOWN

    @staticmethod
    def _approval_risk_level(payload: dict[str, Any] | None) -> RiskLevel:
        value = str((payload or {}).get("risk_level") or "")
        try:
            return RiskLevel(value)
        except ValueError:
            return RiskLevel.MEDIUM

    @staticmethod
    def _list_events(db: Session, run_id: str) -> list[AgentEventTable]:
        return list(
            db.scalars(
                select(AgentEventTable)
                .where(AgentEventTable.run_id == run_id)
                .order_by(AgentEventTable.sequence)
            )
        )

    @staticmethod
    def _timed_out(started_at: float) -> bool:
        return (time.monotonic() - started_at) > settings.agent_run_timeout_seconds

    @staticmethod
    def _commit_progress(db: Session) -> None:
        commit_agent_progress(db)

    @staticmethod
    def _display_payload(
        title: str,
        summary: str,
        state: str,
        *,
        step: int | None = None,
    ) -> dict[str, Any]:
        return {
            "display_title": title,
            "display_summary": summary,
            "display_detail": summary,
            "status_text": summary,
            "progress_state": state,
            **({"step": step} if step is not None else {}),
        }

    @staticmethod
    def _action_finish_reason(action: PlannerStep) -> str | None:
        if action.kind == PlannerActionKind.TOOL:
            return None
        return "completed"

    @staticmethod
    def _action_status_text(action: PlannerStep) -> str:
        if action.kind == PlannerActionKind.TOOL:
            names = ", ".join(call.name for call in action.tool_calls)
            return f"准备调用工具：{names}" if names else "准备调用工具。"
        return action.content[:180] or "模型已完成本轮决策。"


agent_loop = AgentLoop()
