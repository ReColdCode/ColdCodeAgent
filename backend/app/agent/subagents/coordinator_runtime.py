from __future__ import annotations

import json
from dataclasses import dataclass
from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.events import append_event
from app.agent.state import AgentEventKind, AgentRunStatus, SubagentTaskStatus
from app.agent.state_machine import is_terminal_status, set_run_status
from app.agent.subagents.coordinator import coordinator_planner
from app.agent.subagents.models import (
    CoordinatorPhaseStatus,
    CoordinatorRecoveryRecommendation,
)
from app.agent.subagents.scheduler import coordinator_worker_scheduler
from app.db.tables import AgentEventTable, AgentRunTable, SubagentTaskTable

TERMINAL_SUBAGENT_STATUSES = {
    SubagentTaskStatus.COMPLETED.value,
    SubagentTaskStatus.FAILED.value,
    SubagentTaskStatus.CANCELLED.value,
}


@dataclass(frozen=True)
class CoordinatorAdvanceResult:
    advanced: bool
    reason: str
    active_phase: str | None = None
    dispatched_count: int = 0


@dataclass(frozen=True)
class CoordinatorRecoveryResult:
    inspected_count: int
    advanced_count: int
    skipped_count: int


class CoordinatorRuntime:
    """A-layer coordinator continuation after background workers finish."""

    def __init__(self) -> None:
        self._advance_lock = Lock()

    def get_phase_status(
        self,
        db: Session,
        *,
        parent_run_id: str,
    ) -> dict[str, CoordinatorPhaseStatus]:
        statuses = coordinator_worker_scheduler.phase_statuses(
            db,
            parent_run_id=parent_run_id,
        )
        return {phase: status for phase, status in statuses.items()}

    def get_failed_or_cancelled_subagents(
        self,
        db: Session,
        *,
        parent_run_id: str,
    ) -> list[SubagentTaskTable]:
        return list(
            db.scalars(
                select(SubagentTaskTable)
                .where(
                    SubagentTaskTable.parent_run_id == parent_run_id,
                    SubagentTaskTable.status.in_(
                        [
                            SubagentTaskStatus.FAILED.value,
                            SubagentTaskStatus.CANCELLED.value,
                        ]
                    ),
                )
                .order_by(SubagentTaskTable.created_at)
            )
        )

    def recommend_worker_continuations(
        self,
        db: Session,
        *,
        parent_run_id: str,
    ) -> list[CoordinatorRecoveryRecommendation]:
        recommendations: list[CoordinatorRecoveryRecommendation] = []
        for task in self.get_failed_or_cancelled_subagents(db, parent_run_id=parent_run_id):
            if task.status == SubagentTaskStatus.FAILED.value:
                action = "continue"
                message = (
                    "请基于你已有的上下文继续处理失败原因。"
                    f"失败信息：{task.error_message or '未知错误'}。"
                    "先总结失败点，再给出修正后的结果；不要重复已完成的读取工作。"
                )
            else:
                action = "ask_user"
                message = (
                    "该 worker 已被取消。请用户确认是继续原 worker、重新创建 worker，"
                    "还是跳过这个子任务。"
                )
            recommendations.append(
                CoordinatorRecoveryRecommendation(
                    subagent_task_id=task.id,
                    parent_run_id=task.parent_run_id,
                    child_run_id=task.child_run_id,
                    agent_type=task.agent_type,
                    description=task.description,
                    status=task.status,
                    error=task.error_message,
                    recommended_action=action,
                    recommended_message=message,
                )
            )
        return recommendations

    def advance_ready_parent_runs(
        self,
        db: Session,
        *,
        parent_run_ids: list[str] | None = None,
    ) -> CoordinatorRecoveryResult:
        if parent_run_ids is None:
            parent_run_ids = list(
                db.scalars(
                    select(SubagentTaskTable.parent_run_id)
                    .distinct()
                    .order_by(SubagentTaskTable.parent_run_id)
                )
            )
        advanced_count = 0
        skipped_count = 0
        for parent_run_id in parent_run_ids:
            parent_run = db.get(AgentRunTable, parent_run_id)
            if not parent_run:
                skipped_count += 1
                continue
            result = self.advance_after_worker_update(db, parent_run=parent_run)
            if result.reason in {
                "workers_still_running",
                "no_workers",
                "missing_objective",
                "already_dispatched_for_snapshot",
            }:
                skipped_count += 1
                continue
            advanced_count += 1
        return CoordinatorRecoveryResult(
            inspected_count=len(parent_run_ids),
            advanced_count=advanced_count,
            skipped_count=skipped_count,
        )

    def advance_after_worker_update(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        objective: str | None = None,
    ) -> CoordinatorAdvanceResult:
        with self._advance_lock:
            return self._advance_after_worker_update_locked(
                db,
                parent_run=parent_run,
                objective=objective,
            )

    def _advance_after_worker_update_locked(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        objective: str | None = None,
    ) -> CoordinatorAdvanceResult:
        objective = objective or self._objective_from_events(db, parent_run.id)
        if not objective:
            return CoordinatorAdvanceResult(False, "missing_objective")

        tasks = self._list_parent_tasks(db, parent_run.id)
        if not tasks:
            return CoordinatorAdvanceResult(False, "no_workers")
        if any(task.status not in TERMINAL_SUBAGENT_STATUSES for task in tasks):
            return CoordinatorAdvanceResult(False, "workers_still_running")
        terminal_task_ids = sorted(task.id for task in tasks)

        if not self._has_event_for_task_snapshot(
            db,
            parent_run.id,
            AgentEventKind.TEAM_SYNTHESIS_STARTED,
            terminal_task_ids,
        ):
            append_event(
                db,
                run_id=parent_run.id,
                session_id=parent_run.session_id,
                kind=AgentEventKind.TEAM_SYNTHESIS_STARTED,
                content="Coordinator 正在综合 worker 结果。",
                payload={
                    "objective": objective,
                    "completed_task_ids": terminal_task_ids,
                    "progress_state": "running",
                },
            )

        synthesis = coordinator_planner.synthesize(
            db,
            parent_run=parent_run,
            objective=objective,
        )
        if not self._has_event_for_task_snapshot(
            db,
            parent_run.id,
            AgentEventKind.COORDINATOR_SYNTHESIS,
            terminal_task_ids,
        ):
            append_event(
                db,
                run_id=parent_run.id,
                session_id=parent_run.session_id,
                kind=AgentEventKind.COORDINATOR_SYNTHESIS,
                content=synthesis.rendered,
                payload={
                    "objective": objective,
                    "status": synthesis.status,
                    "completed_workers": synthesis.completed_workers,
                    "running_workers": synthesis.running_workers,
                    "failed_workers": synthesis.failed_workers,
                    "cancelled_workers": synthesis.cancelled_workers,
                    "next_actions": synthesis.next_actions,
                    "blocked_capabilities": synthesis.blocked_capabilities,
                    "worker_routing": synthesis.worker_routing,
                    "completed_task_ids": terminal_task_ids,
                },
            )
            append_event(
                db,
                run_id=parent_run.id,
                session_id=parent_run.session_id,
                kind=AgentEventKind.TEAM_SYNTHESIS_COMPLETED,
                content=synthesis.summary,
                payload={
                    "objective": objective,
                    "status": synthesis.status,
                    "completed_workers": synthesis.completed_workers,
                    "running_workers": synthesis.running_workers,
                    "failed_workers": synthesis.failed_workers,
                    "cancelled_workers": synthesis.cancelled_workers,
                    "next_actions": synthesis.next_actions,
                    "completed_task_ids": terminal_task_ids,
                    "progress_state": "completed",
                },
            )

        if self._has_event_for_task_snapshot(
            db,
            parent_run.id,
            AgentEventKind.COORDINATOR_DISPATCH,
            terminal_task_ids,
        ):
            return CoordinatorAdvanceResult(False, "already_dispatched_for_snapshot")

        if synthesis.failed_workers or synthesis.cancelled_workers:
            failed_task_ids = [
                task.id for task in tasks if task.status == SubagentTaskStatus.FAILED.value
            ]
            cancelled_task_ids = [
                task.id for task in tasks if task.status == SubagentTaskStatus.CANCELLED.value
            ]
            recovery_recommendations = [
                {
                    "subagent_task_id": item.subagent_task_id,
                    "agent_type": item.agent_type,
                    "status": item.status,
                    "recommended_action": item.recommended_action,
                    "recommended_message": item.recommended_message,
                }
                for item in self.recommend_worker_continuations(
                    db,
                    parent_run_id=parent_run.id,
                )
            ]
            append_event(
                db,
                run_id=parent_run.id,
                session_id=parent_run.session_id,
                kind=AgentEventKind.TEAM_PHASE_BLOCKED,
                content="当前阶段存在失败或取消的 worker，Coordinator 暂停后续调度。",
                payload={
                    "objective": objective,
                    "failed_task_ids": failed_task_ids,
                    "cancelled_task_ids": cancelled_task_ids,
                    "recovery_recommendations": recovery_recommendations,
                    "progress_state": "failed",
                },
            )
            append_event(
                db,
                run_id=parent_run.id,
                session_id=parent_run.session_id,
                kind=AgentEventKind.COORDINATOR_DISPATCH,
                content="Coordinator 已暂停后续阶段调度，等待处理失败或取消的 worker。",
                payload={
                    "objective": objective,
                    "active_phase": None,
                    "new_task_ids": [],
                    "deferred_tasks": {},
                    "blocked_tasks": {
                        "worker_failures": (
                            "存在失败或取消的 worker。请先通过 SendMessage/Continue "
                            "修正，或由用户确认后重新调度。"
                        )
                    },
                    "status": "blocked_by_worker_failure",
                    "completed_task_ids": terminal_task_ids,
                    "failed_task_ids": failed_task_ids,
                    "cancelled_task_ids": cancelled_task_ids,
                    "recovery_recommendations": recovery_recommendations,
                },
            )
            db.flush()
            return CoordinatorAdvanceResult(
                advanced=False,
                reason="blocked_by_worker_failure",
            )

        before_task_ids = {task.id for task in tasks}
        result = coordinator_planner.schedule_objective(
            db,
            parent_run=parent_run,
            tool_call_id=f"coordinate-next-{parent_run.id}",
            objective=objective,
            run_in_background=True,
        )
        after_task_ids = {task.id for task in self._list_parent_tasks(db, parent_run.id)}
        new_task_ids = sorted(after_task_ids - before_task_ids)
        if terminal_task_ids:
            append_event(
                db,
                run_id=parent_run.id,
                session_id=parent_run.session_id,
                kind=AgentEventKind.TEAM_PHASE_COMPLETED,
                content="当前 team phase 已完成，Coordinator 已完成结果综合。",
                payload={
                    "objective": objective,
                    "completed_task_ids": terminal_task_ids,
                    "next_active_phase": result.active_phase,
                    "progress_state": "completed",
                },
            )
        append_event(
            db,
            run_id=parent_run.id,
            session_id=parent_run.session_id,
            kind=AgentEventKind.COORDINATOR_DISPATCH,
            content=self._render_dispatch(result.active_phase, new_task_ids),
            payload={
                "objective": objective,
                "active_phase": result.active_phase,
                "new_task_ids": new_task_ids,
                "deferred_tasks": result.deferred_tasks or {},
                "blocked_tasks": result.blocked_tasks or {},
                "status": result.status,
                "completed_task_ids": terminal_task_ids,
            },
        )
        for task_id in new_task_ids:
            task = db.get(SubagentTaskTable, task_id)
            if not task:
                continue
            append_event(
                db,
                run_id=parent_run.id,
                session_id=parent_run.session_id,
                kind=AgentEventKind.WORKER_DISPATCHED,
                content=f"Coordinator 已调度 {task.agent_name} worker：{task.description}",
                payload={
                    "subagent_task_id": task.id,
                    "child_run_id": task.child_run_id,
                    "agent_type": task.agent_type,
                    "agent_name": task.agent_name,
                    "description": task.description,
                    "phase": result.active_phase,
                    "status": task.status,
                    "stage": task.stage,
                    "progress_state": "running",
                },
            )
        if new_task_ids:
            if parent_run.status != AgentRunStatus.RUNNING.value and not is_terminal_status(
                parent_run.status
            ):
                set_run_status(parent_run, AgentRunStatus.RUNNING)
        elif not is_terminal_status(parent_run.status):
            set_run_status(parent_run, AgentRunStatus.COMPLETED)
        db.flush()
        return CoordinatorAdvanceResult(
            advanced=bool(new_task_ids),
            reason="dispatched" if new_task_ids else "synthesized_no_new_workers",
            active_phase=result.active_phase,
            dispatched_count=len(new_task_ids),
        )

    @staticmethod
    def _render_dispatch(active_phase: str | None, new_task_ids: list[str]) -> str:
        if new_task_ids:
            return (
                f"Coordinator 已推进到 {active_phase or 'unknown'} 阶段，"
                f"新调度 {len(new_task_ids)} 个 worker。"
            )
        return "Coordinator 已完成本轮综合，没有调度新的 worker。"

    @staticmethod
    def _list_parent_tasks(db: Session, parent_run_id: str) -> list[SubagentTaskTable]:
        return list(
            db.scalars(
                select(SubagentTaskTable)
                .where(SubagentTaskTable.parent_run_id == parent_run_id)
                .order_by(SubagentTaskTable.created_at)
            )
        )

    @staticmethod
    def _has_event_for_task_snapshot(
        db: Session,
        run_id: str,
        kind: AgentEventKind,
        task_ids: list[str],
    ) -> bool:
        events = db.scalars(
            select(AgentEventTable).where(
                AgentEventTable.run_id == run_id,
                AgentEventTable.kind == kind.value,
            )
        )
        for event in events:
            if not event.payload_json:
                continue
            try:
                payload = json.loads(event.payload_json)
            except json.JSONDecodeError:
                continue
            if payload.get("completed_task_ids") == task_ids:
                return True
        return False

    @staticmethod
    def _objective_from_events(db: Session, run_id: str) -> str | None:
        phase_event = db.scalar(
            select(AgentEventTable)
            .where(
                AgentEventTable.run_id == run_id,
                AgentEventTable.kind == AgentEventKind.COORDINATOR_PHASE_PLAN.value,
            )
            .order_by(AgentEventTable.sequence.desc())
            .limit(1)
        )
        if phase_event and phase_event.payload_json:
            try:
                payload = json.loads(phase_event.payload_json)
            except json.JSONDecodeError:
                payload = {}
            objective = payload.get("objective")
            if isinstance(objective, str) and objective.strip():
                return objective

        user_event = db.scalar(
            select(AgentEventTable)
            .where(
                AgentEventTable.run_id == run_id,
                AgentEventTable.kind == AgentEventKind.USER_MESSAGE.value,
            )
            .order_by(AgentEventTable.sequence.asc())
            .limit(1)
        )
        return user_event.content if user_event else None


coordinator_runtime = CoordinatorRuntime()
