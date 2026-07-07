from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.state import SubagentTaskStatus
from app.agent.subagents.models import (
    CoordinatorPhase,
    CoordinatorPhaseStatus,
    CoordinatorPhaseTask,
)
from app.agent.subagents.worker_types import worker_type_router
from app.db.tables import AgentRunTable, SubagentTaskTable

PHASE_ORDER: tuple[CoordinatorPhase, ...] = (
    "research",
    "implementation",
    "verification",
)


@dataclass(frozen=True)
class CoordinatorDispatchPlan:
    ready: list[CoordinatorPhaseTask]
    deferred: dict[str, str]
    blocked: dict[str, str]
    active_phase: CoordinatorPhase | None


class CoordinatorWorkerScheduler:
    """A-layer scheduling policy for coordinator worker tasks.

    This class owns orchestration rules only. It does not know how a worker profile
    is built, which tools are allowed, or how any tool executes.
    """

    def build_dispatch_plan(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        tasks: list[CoordinatorPhaseTask],
    ) -> CoordinatorDispatchPlan:
        phase_statuses = self.phase_statuses(db, parent_run_id=parent_run.id)
        active_phase = self._active_phase(tasks, phase_statuses=phase_statuses)
        active_tasks = self._active_parent_tasks(db, parent_run_id=parent_run.id)
        workspace_claimed = self._workspace_claimed(active_tasks)
        active_serial_types = self._active_serial_types(active_tasks)
        selected_workspace_mutator = False
        selected_serial_types: set[str] = set()
        ready: list[CoordinatorPhaseTask] = []
        deferred: dict[str, str] = {}
        blocked: dict[str, str] = {}

        for task in tasks:
            task_key = self._task_key(task)
            if task.mode == "blocked":
                blocked[task_key] = task.blocked_reason or f"{task.agent_type} worker 暂不可用。"
                continue
            if task.mode not in {"spawn", "continue"}:
                continue
            capability = worker_type_router.capability(task.agent_type)
            if not capability.available:
                blocked[task_key] = (
                    capability.blocked_reason or f"{task.agent_type} worker 暂不可用。"
                )
                continue
            if active_phase and task.phase != active_phase:
                deferred[task_key] = (
                    f"等待 {active_phase} 阶段完成后，再调度 {task.phase} 阶段 worker。"
                )
                continue

            spec = capability.spec
            if spec.concurrency == "exclusive" or spec.mutates_workspace:
                if workspace_claimed or selected_workspace_mutator:
                    deferred[task_key] = "已有独占/写入型 worker 运行，本任务等待 workspace 空闲。"
                    continue
                selected_workspace_mutator = True
                ready.append(task)
                continue

            if spec.concurrency == "serial":
                serial_already_selected = spec.agent_type in selected_serial_types
                if spec.agent_type in active_serial_types or serial_already_selected:
                    deferred[task_key] = f"{spec.agent_type} worker 按串行策略等待上一项完成。"
                    continue
                selected_serial_types.add(spec.agent_type)
                ready.append(task)
                continue

            ready.append(task)

        return CoordinatorDispatchPlan(
            ready=ready,
            deferred=deferred,
            blocked=blocked,
            active_phase=active_phase,
        )

    @staticmethod
    def _active_phase(
        tasks: list[CoordinatorPhaseTask],
        *,
        phase_statuses: dict[CoordinatorPhase, CoordinatorPhaseStatus],
    ) -> CoordinatorPhase | None:
        runnable_phases = {
            task.phase
            for task in tasks
            if task.mode in {"spawn", "continue"}
            and worker_type_router.capability(task.agent_type).available
        }
        for phase in PHASE_ORDER:
            status = phase_statuses[phase]
            if status.is_successful:
                continue
            if status.is_started:
                return phase
            if phase in runnable_phases:
                return phase
        return None

    @staticmethod
    def _completed_phases(
        db: Session,
        *,
        parent_run_id: str,
    ) -> set[CoordinatorPhase]:
        phase_statuses = CoordinatorWorkerScheduler.phase_statuses(
            db,
            parent_run_id=parent_run_id,
        )
        return {
            phase
            for phase, status in phase_statuses.items()
            if status.is_successful
        }

    @staticmethod
    def phase_statuses(
        db: Session,
        *,
        parent_run_id: str,
    ) -> dict[CoordinatorPhase, CoordinatorPhaseStatus]:
        tasks = CoordinatorWorkerScheduler._list_parent_tasks(
            db,
            parent_run_id=parent_run_id,
        )
        by_phase: dict[CoordinatorPhase, list[SubagentTaskTable]] = {
            phase: [] for phase in PHASE_ORDER
        }
        for task in tasks:
            spec = worker_type_router.spec(task.agent_type)
            if spec:
                by_phase[spec.phase].append(task)

        statuses: dict[CoordinatorPhase, CoordinatorPhaseStatus] = {}
        for phase in PHASE_ORDER:
            phase_tasks = by_phase[phase]
            completed_count = sum(
                1
                for task in phase_tasks
                if task.status == SubagentTaskStatus.COMPLETED.value
            )
            failed_count = sum(
                1 for task in phase_tasks if task.status == SubagentTaskStatus.FAILED.value
            )
            cancelled_count = sum(
                1
                for task in phase_tasks
                if task.status == SubagentTaskStatus.CANCELLED.value
            )
            terminal_count = completed_count + failed_count + cancelled_count
            total_count = len(phase_tasks)
            running_count = total_count - terminal_count
            is_started = total_count > 0
            is_terminal = is_started and terminal_count == total_count
            is_successful = is_terminal and completed_count == total_count
            statuses[phase] = CoordinatorPhaseStatus(
                phase=phase,
                total_count=total_count,
                completed_count=completed_count,
                running_count=running_count,
                failed_count=failed_count,
                cancelled_count=cancelled_count,
                is_started=is_started,
                is_terminal=is_terminal,
                is_successful=is_successful,
                task_ids=sorted(task.id for task in phase_tasks),
            )
        return statuses

    @staticmethod
    def _active_parent_tasks(
        db: Session,
        *,
        parent_run_id: str,
    ) -> list[SubagentTaskTable]:
        return list(
            db.scalars(
                select(SubagentTaskTable).where(
                    SubagentTaskTable.parent_run_id == parent_run_id,
                    SubagentTaskTable.status.in_(
                        [
                            SubagentTaskStatus.CREATED.value,
                            SubagentTaskStatus.RUNNING.value,
                        ]
                    ),
                )
            )
        )

    @staticmethod
    def _list_parent_tasks(
        db: Session,
        *,
        parent_run_id: str,
    ) -> list[SubagentTaskTable]:
        return list(
            db.scalars(
                select(SubagentTaskTable)
                .where(SubagentTaskTable.parent_run_id == parent_run_id)
                .order_by(SubagentTaskTable.created_at)
            )
        )

    @staticmethod
    def _workspace_claimed(tasks: list[SubagentTaskTable]) -> bool:
        for task in tasks:
            spec = worker_type_router.spec(task.agent_type)
            if spec and (spec.concurrency == "exclusive" or spec.mutates_workspace):
                return True
        return False

    @staticmethod
    def _active_serial_types(tasks: list[SubagentTaskTable]) -> set[str]:
        active: set[str] = set()
        for task in tasks:
            spec = worker_type_router.spec(task.agent_type)
            if spec and spec.concurrency == "serial":
                active.add(spec.agent_type)
        return active

    @staticmethod
    def _task_key(task: CoordinatorPhaseTask) -> str:
        return f"{task.phase}:{task.agent_type}:{task.description}"


coordinator_worker_scheduler = CoordinatorWorkerScheduler()
