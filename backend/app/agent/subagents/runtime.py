from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from threading import Lock

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.events import append_event, new_agent_id, now_utc
from app.agent.messages import AgentMessage
from app.agent.state import (
    AgentEventKind,
    AgentRole,
    AgentRunStatus,
    PolicyDecision,
    SubagentMessageStatus,
    SubagentTaskStatus,
)
from app.agent.state_machine import set_run_status, terminal_status_values
from app.agent.subagents.events import append_subagent_event
from app.agent.subagents.models import (
    MultiSubagentRequest,
    MultiSubagentResult,
    SubagentAggregate,
    SubagentAggregateItem,
    SubagentMessageRequest,
    SubagentOutput,
    SubagentRequest,
    SubagentResult,
    SubagentRuntimeSnapshot,
    SubagentRuntimeSnapshotItem,
    SubagentTaskView,
    WorkerResult,
)
from app.db.session import SessionLocal
from app.db.tables import (
    AgentEventTable,
    AgentRunTable,
    SubagentMessageTable,
    SubagentTaskTable,
)
from app.services.runtime_services import runtime_services

logger = logging.getLogger("app.agent.subagents.runtime")

MAX_BACKGROUND_WORKERS = 4
SUBAGENT_TASK_TIMEOUT_SECONDS = 120
SUBAGENT_OUTPUT_SUBDIR = "subagents"


class SubagentRuntime:
    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(max_workers=MAX_BACKGROUND_WORKERS)
        self._scheduled_task_ids: set[str] = set()
        self._schedule_lock = Lock()
        self._event_write_lock = Lock()

    def start_subagent(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        tool_call_id: str,
        request: SubagentRequest,
    ) -> SubagentResult:
        existing = self._get_existing_task(
            db,
            parent_run_id=parent_run.id,
            tool_call_id=tool_call_id,
        )
        if existing:
            return self.get_subagent_result(db, subagent_task_id=existing.id)

        decision = runtime_services.subagent_profiles.evaluate_agent_delegation(
            agent_type=request.agent_type,
            prompt=request.prompt,
        )
        if decision.decision != PolicyDecision.ALLOW:
            task = self._create_task(
                db,
                parent_run=parent_run,
                tool_call_id=tool_call_id,
                request=request,
                status=SubagentTaskStatus.FAILED,
                error_message=decision.reason,
            )
            append_subagent_event(
                db,
                parent_run=parent_run,
                task=task,
                kind=AgentEventKind.SUBAGENT_FAILED,
                content=decision.reason,
                payload={"risk_level": decision.risk_level.value},
            )
            return SubagentResult(
                status=task.status,
                subagent_task_id=task.id,
                child_run_id=None,
                error=decision.reason,
                stage=task.stage,
                progress_message=task.progress_message,
                last_heartbeat_at=task.last_heartbeat_at,
            )

        task = self._create_task(
            db,
            parent_run=parent_run,
            tool_call_id=tool_call_id,
            request=request,
            status=SubagentTaskStatus.CREATED,
        )
        append_subagent_event(
            db,
            parent_run=parent_run,
            task=task,
            kind=AgentEventKind.SUBAGENT_STARTED,
            content=f"已创建 {task.agent_name} worker：{task.description}",
        )
        logger.info(
            "agent_delegate_started parent_run_id=%s task_id=%s agent_type=%s",
            parent_run.id,
            task.id,
            task.agent_type,
        )

        if request.run_in_background:
            self._prepare_worker_run(db, parent_run=parent_run, task=task)
            self._set_task_progress(task, stage="queued", message="worker 已加入后台队列。")
            self._append_progress_event(
                db,
                parent_run=parent_run,
                task=task,
                stage="queued",
                content=f"{task.agent_name} worker 已加入后台队列。",
            )
            self._schedule_background_task_if_capacity(task.id)
            return SubagentResult(
                status=task.status,
                subagent_task_id=task.id,
                child_run_id=task.child_run_id,
                output_path=str(self._output_artifact_path(task)),
                stage=task.stage,
                progress_message=task.progress_message,
                last_heartbeat_at=task.last_heartbeat_at,
            )

        return self._run_worker_sync(db, parent_run=parent_run, task=task)

    def start_many_subagents(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        tool_call_id: str,
        request: MultiSubagentRequest,
    ) -> MultiSubagentResult:
        results: list[SubagentResult] = []
        for index, item in enumerate(request.tasks, 1):
            child_request = SubagentRequest(
                description=item.description,
                prompt=item.prompt,
                agent_type=item.agent_type,
                run_in_background=request.run_in_background or item.run_in_background,
            )
            results.append(
                self.start_subagent(
                    db,
                    parent_run=parent_run,
                    tool_call_id=f"{tool_call_id}:{index}",
                    request=child_request,
                )
            )
        aggregate = self.aggregate_results(db, parent_run=parent_run)
        return MultiSubagentResult(
            status=self._aggregate_status(results),
            results=results,
            aggregate_result=aggregate,
        )

    def send_message(
        self,
        db: Session,
        *,
        request: SubagentMessageRequest,
    ) -> SubagentResult:
        task = db.get(SubagentTaskTable, request.subagent_task_id)
        if not task:
            return SubagentResult(
                status=SubagentTaskStatus.FAILED.value,
                subagent_task_id=request.subagent_task_id,
                child_run_id=None,
                error="Subagent task not found",
            )
        message = SubagentMessageTable(
            id=new_agent_id("submsg"),
            subagent_task_id=task.id,
            parent_run_id=task.parent_run_id,
            child_run_id=task.child_run_id,
            sender=request.sender,
            content=request.content,
            summary=request.summary,
            status=SubagentMessageStatus.QUEUED.value,
            created_at=now_utc(),
        )
        db.add(message)
        parent_run = db.get(AgentRunTable, task.parent_run_id)
        if parent_run:
            append_subagent_event(
                db,
                parent_run=parent_run,
                task=task,
                kind=AgentEventKind.SUBAGENT_MESSAGE,
                content=request.summary or request.content,
                payload={"message_id": message.id, "status": message.status},
            )
        if task.status == SubagentTaskStatus.RUNNING.value:
            self._schedule_background_task_if_capacity(task.id)
        return self.get_subagent_result(db, subagent_task_id=task.id)

    def continue_subagent(
        self,
        db: Session,
        *,
        subagent_task_id: str,
    ) -> SubagentResult:
        task = db.get(SubagentTaskTable, subagent_task_id)
        if not task:
            return SubagentResult(
                status=SubagentTaskStatus.FAILED.value,
                subagent_task_id=subagent_task_id,
                child_run_id=None,
                error="Subagent task not found",
            )
        if task.status in {
            SubagentTaskStatus.COMPLETED.value,
            SubagentTaskStatus.FAILED.value,
            SubagentTaskStatus.CANCELLED.value,
        }:
            self._prepare_task_for_continuation(task)
            parent_run = db.get(AgentRunTable, task.parent_run_id)
            if parent_run:
                append_subagent_event(
                    db,
                    parent_run=parent_run,
                    task=task,
                    kind=AgentEventKind.SUBAGENT_PROGRESS,
                    content=f"{task.agent_name} worker 已请求继续执行：{task.description}",
                    payload={"stage": task.stage, "status": task.status},
                )
        self._schedule_background_task_if_capacity(task.id)
        return self.get_subagent_result(db, subagent_task_id=task.id)

    def run_background_ready_tasks(self, db: Session) -> int:
        self.mark_timed_out_tasks(db)
        if self._available_background_slots() <= 0:
            from app.agent.subagents.coordinator_runtime import coordinator_runtime

            coordinator_runtime.advance_ready_parent_runs(db)
            return 0
        task_ids = list(
            db.scalars(
                select(SubagentTaskTable.id)
                .join(AgentRunTable, AgentRunTable.id == SubagentTaskTable.parent_run_id)
                .where(
                    SubagentTaskTable.status == SubagentTaskStatus.RUNNING.value,
                    AgentRunTable.status.notin_(terminal_status_values()),
                )
            )
        )
        scheduled_count = 0
        for task_id in task_ids:
            if self._schedule_background_task_if_capacity(task_id):
                scheduled_count += 1
                continue
            if self._available_background_slots() <= 0:
                break
        from app.agent.subagents.coordinator_runtime import coordinator_runtime

        coordinator_runtime.advance_ready_parent_runs(db)
        return scheduled_count

    def mark_timed_out_tasks(self, db: Session) -> int:
        with self._event_write_lock:
            now = self._as_utc_naive(now_utc())
            tasks = list(
                db.scalars(
                    select(SubagentTaskTable).where(
                        SubagentTaskTable.status == SubagentTaskStatus.RUNNING.value
                    )
                )
            )
            timed_out = 0
            for task in tasks:
                db.refresh(task)
                if task.status != SubagentTaskStatus.RUNNING.value:
                    continue
                elapsed = (now - self._as_utc_naive(task.updated_at)).total_seconds()
                if elapsed <= SUBAGENT_TASK_TIMEOUT_SECONDS:
                    continue
                parent_run = db.get(AgentRunTable, task.parent_run_id)
                task.status = SubagentTaskStatus.FAILED.value
                task.error_message = (
                    f"Subagent task timed out after {SUBAGENT_TASK_TIMEOUT_SECONDS} seconds"
                )
                self._set_task_progress(task, stage="timeout", message=task.error_message)
                if task.child_run_id:
                    child_run = db.get(AgentRunTable, task.child_run_id)
                    if child_run and child_run.status not in {
                        AgentRunStatus.COMPLETED.value,
                        AgentRunStatus.FAILED.value,
                        AgentRunStatus.CANCELLED.value,
                    }:
                        set_run_status(
                            child_run,
                            AgentRunStatus.FAILED,
                            error_message=task.error_message,
                        )
                if parent_run:
                    append_subagent_event(
                        db,
                        parent_run=parent_run,
                        task=task,
                        kind=AgentEventKind.SUBAGENT_TIMEOUT,
                        content=f"{task.agent_name} worker 超时：{task.description}",
                        payload={"timeout_seconds": SUBAGENT_TASK_TIMEOUT_SECONDS},
                    )
                    self.aggregate_results(db, parent_run=parent_run)
                timed_out += 1
            db.flush()
            return timed_out

    def cancel_subagent(self, db: Session, *, subagent_task_id: str) -> SubagentResult:
        task = db.get(SubagentTaskTable, subagent_task_id)
        if not task:
            return SubagentResult(
                status=SubagentTaskStatus.FAILED.value,
                subagent_task_id=subagent_task_id,
                child_run_id=None,
                error="Subagent task not found",
            )
        if task.status in {SubagentTaskStatus.COMPLETED.value, SubagentTaskStatus.FAILED.value}:
            return self.get_subagent_result(db, subagent_task_id=subagent_task_id)
        task.status = SubagentTaskStatus.CANCELLED.value
        self._set_task_progress(task, stage="cancelled", message="worker 已取消。")
        if task.child_run_id:
            child_run = db.get(AgentRunTable, task.child_run_id)
            if child_run and child_run.status not in {
                AgentRunStatus.COMPLETED.value,
                AgentRunStatus.FAILED.value,
                AgentRunStatus.CANCELLED.value,
            }:
                if child_run.status == AgentRunStatus.CREATED.value:
                    child_run.status = AgentRunStatus.CANCELLED.value
                    child_run.updated_at = now_utc()
                else:
                    set_run_status(child_run, AgentRunStatus.CANCELLED)
        parent_run = db.get(AgentRunTable, task.parent_run_id)
        if parent_run:
            append_subagent_event(
                db,
                parent_run=parent_run,
                task=task,
                kind=AgentEventKind.SUBAGENT_CANCELLED,
                content=f"{task.agent_name} worker 已取消：{task.description}",
            )
        return self.get_subagent_result(db, subagent_task_id=subagent_task_id)

    def cancel_parent_subagents(self, db: Session, *, parent_run_id: str) -> list[SubagentResult]:
        tasks = self._list_parent_tasks(db, parent_run_id=parent_run_id)
        results: list[SubagentResult] = []
        for task in tasks:
            if task.status in {
                SubagentTaskStatus.COMPLETED.value,
                SubagentTaskStatus.FAILED.value,
                SubagentTaskStatus.CANCELLED.value,
            }:
                results.append(self.get_subagent_result(db, subagent_task_id=task.id))
                continue
            results.append(self.cancel_subagent(db, subagent_task_id=task.id))
        return results

    def get_subagent_result(self, db: Session, *, subagent_task_id: str) -> SubagentResult:
        task = db.get(SubagentTaskTable, subagent_task_id)
        if not task:
            return SubagentResult(
                status=SubagentTaskStatus.FAILED.value,
                subagent_task_id=subagent_task_id,
                child_run_id=None,
                error="Subagent task not found",
            )
        return SubagentResult(
            status=task.status,
            subagent_task_id=task.id,
            child_run_id=task.child_run_id,
            result=task.result,
            aggregate_result=task.aggregate_result,
            output_path=str(self._output_artifact_path(task)),
            stage=task.stage,
            progress_message=task.progress_message,
            last_heartbeat_at=task.last_heartbeat_at,
            error=task.error_message,
        )

    def list_subagent_tasks(
        self,
        db: Session,
        *,
        parent_run_id: str,
    ) -> list[SubagentTaskView]:
        tasks = self._list_parent_tasks(db, parent_run_id=parent_run_id)
        return [
            SubagentTaskView(
                subagent_task_id=task.id,
                parent_run_id=task.parent_run_id,
                child_run_id=task.child_run_id,
                agent_type=task.agent_type,
                agent_name=task.agent_name,
                description=task.description,
                status=task.status,
                stage=task.stage,
                progress_message=task.progress_message,
                last_heartbeat_at=task.last_heartbeat_at,
                result=task.result,
                error=task.error_message,
            )
            for task in tasks
        ]

    def get_subagent_output(
        self,
        db: Session,
        *,
        subagent_task_id: str,
    ) -> SubagentOutput:
        task = db.get(SubagentTaskTable, subagent_task_id)
        if not task:
            return SubagentOutput(
                subagent_task_id=subagent_task_id,
                child_run_id=None,
                status=SubagentTaskStatus.FAILED.value,
                description="未知 worker",
                output="",
                output_path=None,
                error="Subagent task not found",
            )
        artifact_path = self._output_artifact_path(task)
        output = (
            artifact_path.read_text(encoding="utf-8", errors="replace")
            if artifact_path.exists()
            else task.result or ""
        )
        if not output and task.child_run_id:
            child_events = self._list_child_events(db, task.child_run_id)
            if child_events:
                output = "\n\n".join(
                    f"[{event.kind}] {event.content}" for event in child_events
                )
        return SubagentOutput(
            subagent_task_id=task.id,
            child_run_id=task.child_run_id,
            status=task.status,
            description=task.description,
            output=output,
            output_path=str(artifact_path),
            error=task.error_message,
        )

    def snapshot_runtime(
        self,
        db: Session,
        *,
        stale_after_seconds: int = SUBAGENT_TASK_TIMEOUT_SECONDS,
    ) -> SubagentRuntimeSnapshot:
        now = self._as_utc_naive(now_utc())
        tasks = list(
            db.scalars(
                select(SubagentTaskTable).order_by(SubagentTaskTable.created_at)
            )
        )
        with self._schedule_lock:
            scheduled_task_ids = sorted(self._scheduled_task_ids)

        counts_by_stage: dict[str, int] = {}
        items: list[SubagentRuntimeSnapshotItem] = []
        running_count = 0
        completed_count = 0
        failed_count = 0
        cancelled_count = 0
        stale_task_ids: list[str] = []

        for task in tasks:
            stage = task.stage or "unknown"
            counts_by_stage[stage] = counts_by_stage.get(stage, 0) + 1
            if task.status == SubagentTaskStatus.RUNNING.value:
                running_count += 1
            elif task.status == SubagentTaskStatus.COMPLETED.value:
                completed_count += 1
            elif task.status == SubagentTaskStatus.FAILED.value:
                failed_count += 1
            elif task.status == SubagentTaskStatus.CANCELLED.value:
                cancelled_count += 1

            last_seen = task.last_heartbeat_at or task.updated_at
            is_stale = (
                task.status == SubagentTaskStatus.RUNNING.value
                and last_seen is not None
                and (now - self._as_utc_naive(last_seen)).total_seconds()
                > stale_after_seconds
            )
            if is_stale:
                stale_task_ids.append(task.id)
            items.append(
                SubagentRuntimeSnapshotItem(
                    subagent_task_id=task.id,
                    parent_run_id=task.parent_run_id,
                    agent_type=task.agent_type,
                    status=task.status,
                    stage=task.stage,
                    progress_message=task.progress_message,
                    last_heartbeat_at=task.last_heartbeat_at,
                    is_scheduled=task.id in scheduled_task_ids,
                    is_stale=is_stale,
                )
            )

        return SubagentRuntimeSnapshot(
            total_count=len(tasks),
            running_count=running_count,
            completed_count=completed_count,
            failed_count=failed_count,
            cancelled_count=cancelled_count,
            scheduled_count=len(scheduled_task_ids),
            max_background_workers=MAX_BACKGROUND_WORKERS,
            available_background_slots=max(
                0,
                MAX_BACKGROUND_WORKERS - len(scheduled_task_ids),
            ),
            stale_running_count=len(stale_task_ids),
            counts_by_stage=counts_by_stage,
            scheduled_task_ids=scheduled_task_ids,
            stale_task_ids=stale_task_ids,
            items=items,
        )

    def aggregate_results(self, db: Session, *, parent_run: AgentRunTable) -> str:
        aggregate = self.aggregate_results_structured(db, parent_run=parent_run)
        return aggregate.rendered

    def aggregate_results_structured(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
    ) -> SubagentAggregate:
        tasks = list(
            db.scalars(
                select(SubagentTaskTable)
                .where(SubagentTaskTable.parent_run_id == parent_run.id)
                .order_by(SubagentTaskTable.created_at)
            )
        )
        if not tasks:
            rendered = "当前父 run 还没有 worker 结果。"
            return SubagentAggregate(
                parent_run_id=parent_run.id,
                total_count=0,
                completed_count=0,
                failed_count=0,
                running_count=0,
                cancelled_count=0,
                terminal_count=0,
                is_terminal=True,
                has_completed_results=False,
                counts_by_agent_type={},
                counts_by_status={},
                completed_task_ids=[],
                running_task_ids=[],
                failed_task_ids=[],
                cancelled_task_ids=[],
                items=[],
                synthesis_prompt="暂无 worker 结果，Coordinator 需要先创建或继续 worker。",
                rendered=rendered,
            )
        lines = []
        items: list[SubagentAggregateItem] = []
        completed_count = 0
        failed_count = 0
        running_count = 0
        cancelled_count = 0
        counts_by_agent_type: dict[str, int] = {}
        counts_by_status: dict[str, int] = {}
        completed_task_ids: list[str] = []
        running_task_ids: list[str] = []
        failed_task_ids: list[str] = []
        cancelled_task_ids: list[str] = []
        for index, task in enumerate(tasks, 1):
            counts_by_agent_type[task.agent_type] = counts_by_agent_type.get(task.agent_type, 0) + 1
            counts_by_status[task.status] = counts_by_status.get(task.status, 0) + 1
            if task.status == SubagentTaskStatus.COMPLETED.value:
                body = task.result or "无结果。"
                completed_count += 1
                completed_task_ids.append(task.id)
            elif task.status == SubagentTaskStatus.FAILED.value:
                body = f"失败：{task.error_message or '未知错误'}"
                failed_count += 1
                failed_task_ids.append(task.id)
            elif task.status == SubagentTaskStatus.CANCELLED.value:
                body = "已取消。"
                cancelled_count += 1
                cancelled_task_ids.append(task.id)
            else:
                body = f"状态：{task.status}"
                running_count += 1
                running_task_ids.append(task.id)
            items.append(
                SubagentAggregateItem(
                    subagent_task_id=task.id,
                    child_run_id=task.child_run_id,
                    agent_type=task.agent_type,
                    description=task.description,
                    status=task.status,
                    result=task.result,
                    error=task.error_message,
                    output_path=str(self._output_artifact_path(task)),
                )
            )
            structured = self._extract_worker_result(task)
            structured_lines = [
                f"摘要：{structured.summary}",
                f"发现：{'; '.join(structured.findings[:3]) or '无'}",
                f"验证：{'; '.join(structured.validation_results[:3]) or '无'}",
                f"风险：{'; '.join(structured.risks[:3]) or '无'}",
            ]
            lines.append(
                f"{index}. [{task.agent_type}] {task.description}\n"
                f"{body}\n\n结构化结果：\n" + "\n".join(structured_lines)
            )
        status_line = (
            f"Worker 汇总：共 {len(tasks)} 个，完成 {completed_count} 个，"
            f"运行中 {running_count} 个，失败 {failed_count} 个，取消 {cancelled_count} 个。"
        )
        terminal_count = completed_count + failed_count + cancelled_count
        is_terminal = terminal_count == len(tasks)
        has_completed_results = completed_count > 0
        synthesis_prompt = (
            "请作为 Coordinator 综合所有 worker 结果。必须输出："
            "关键发现、证据路径、风险、下一步动作。不要把综合责任推给 worker。"
        )
        aggregate = f"{status_line}\n\n" + "\n\n".join(lines)
        for task in tasks:
            task.aggregate_result = aggregate
            self._heartbeat_task(task)
        append_event(
            db,
            run_id=parent_run.id,
            session_id=parent_run.session_id,
            kind=AgentEventKind.SUBAGENT_AGGREGATE,
            content=aggregate,
            payload={
                "subagent_task_count": len(tasks),
                "completed_count": completed_count,
                "failed_count": failed_count,
                "running_count": running_count,
                "cancelled_count": cancelled_count,
                "terminal_count": terminal_count,
                "is_terminal": is_terminal,
                "has_completed_results": has_completed_results,
                "counts_by_agent_type": counts_by_agent_type,
                "counts_by_status": counts_by_status,
                "completed_task_ids": completed_task_ids,
                "running_task_ids": running_task_ids,
                "failed_task_ids": failed_task_ids,
                "cancelled_task_ids": cancelled_task_ids,
                "worker_results": {
                    task.id: self._worker_result_payload(self._extract_worker_result(task))
                    for task in tasks
                },
                "synthesis_prompt": synthesis_prompt,
            },
        )
        return SubagentAggregate(
            parent_run_id=parent_run.id,
            total_count=len(tasks),
            completed_count=completed_count,
            failed_count=failed_count,
            running_count=running_count,
            cancelled_count=cancelled_count,
            terminal_count=terminal_count,
            is_terminal=is_terminal,
            has_completed_results=has_completed_results,
            counts_by_agent_type=counts_by_agent_type,
            counts_by_status=counts_by_status,
            completed_task_ids=completed_task_ids,
            running_task_ids=running_task_ids,
            failed_task_ids=failed_task_ids,
            cancelled_task_ids=cancelled_task_ids,
            items=items,
            synthesis_prompt=synthesis_prompt,
            rendered=aggregate,
        )

    def _run_worker_sync(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        task: SubagentTaskTable,
    ) -> SubagentResult:
        child_run = self._prepare_worker_run(db, parent_run=parent_run, task=task)
        return self._execute_worker_run(db, parent_run=parent_run, task=task, child_run=child_run)

    def _prepare_worker_run(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        task: SubagentTaskTable,
        force_new: bool = False,
    ) -> AgentRunTable:
        if task.child_run_id and not force_new:
            existing = db.get(AgentRunTable, task.child_run_id)
            if existing:
                return existing
        child_run = AgentRunTable(
            id=new_agent_id("run"),
            session_id=parent_run.session_id,
            parent_run_id=parent_run.id,
            agent_role=AgentRole.WORKER.value,
            agent_name=task.agent_name,
            agent_type=task.agent_type,
            status=AgentRunStatus.CREATED.value,
            created_at=now_utc(),
            updated_at=now_utc(),
        )
        db.add(child_run)
        db.flush()
        task.child_run_id = child_run.id
        task.status = SubagentTaskStatus.RUNNING.value
        self._set_task_progress(
            task,
            stage="running",
            message=f"{task.agent_name} worker 开始执行。",
        )
        append_subagent_event(
            db,
            parent_run=parent_run,
            task=task,
            kind=AgentEventKind.SUBAGENT_RUNNING,
            content=f"{task.agent_name} worker 开始执行：{task.description}",
        )
        return child_run

    @staticmethod
    def _append_progress_event(
        db: Session,
        *,
        parent_run: AgentRunTable,
        task: SubagentTaskTable,
        stage: str,
        content: str,
    ) -> None:
        SubagentRuntime._set_task_progress(task, stage=stage, message=content)
        append_subagent_event(
            db,
            parent_run=parent_run,
            task=task,
            kind=AgentEventKind.SUBAGENT_PROGRESS,
            content=content,
            payload={"stage": stage, "status": task.status},
        )

    @staticmethod
    def _set_task_progress(task: SubagentTaskTable, *, stage: str, message: str) -> None:
        now = now_utc()
        task.stage = stage
        task.progress_message = message
        task.last_heartbeat_at = now
        task.updated_at = now

    def _prepare_task_for_continuation(self, task: SubagentTaskTable) -> None:
        task.status = SubagentTaskStatus.RUNNING.value
        task.result = None
        task.error_message = None
        task.aggregate_result = None
        self._set_task_progress(task, stage="queued", message="worker 已请求继续执行。")

    @staticmethod
    def _heartbeat_task(task: SubagentTaskTable) -> None:
        now = now_utc()
        task.last_heartbeat_at = now
        task.updated_at = now

    @staticmethod
    def _child_run_is_terminal(db: Session, child_run_id: str | None) -> bool:
        if not child_run_id:
            return False
        child_run = db.get(AgentRunTable, child_run_id)
        if not child_run:
            return False
        return child_run.status in {
            AgentRunStatus.COMPLETED.value,
            AgentRunStatus.FAILED.value,
            AgentRunStatus.CANCELLED.value,
        }

    def _execute_worker_run(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        task: SubagentTaskTable,
        child_run: AgentRunTable,
        emit_parent_events: bool = True,
    ) -> SubagentResult:
        try:
            if task.status == SubagentTaskStatus.CANCELLED.value:
                return self.get_subagent_result(db, subagent_task_id=task.id)
            config = runtime_services.subagent_profiles.build_worker_context(
                agent_type=task.agent_type,
                prompt=task.prompt,
                parent_summary=task.description,
            )
            from app.agent.adapters import ContextAdapter, SecurityAdapter, ToolAdapter
            from app.agent.loop import AgentLoop
            from app.agent.ports import AgentPorts
            from app.tools.registry import ToolRegistry, default_tools

            all_tools = default_tools()
            worker_tools = [
                tool
                for tool in all_tools
                if self._worker_tool_allowed(tool, config)
            ]
            worker_loop = AgentLoop(
                ports=AgentPorts(
                    context=ContextAdapter(),
                    policy=SecurityAdapter(),
                    tools=ToolAdapter(ToolRegistry(worker_tools)),
                )
            )
            worker_prompt, consumed_message_ids = self._prompt_with_pending_messages(db, task)
            worker_loop.run_worker(
                db,
                run=child_run,
                prompt=worker_prompt,
                context_messages=[
                    AgentMessage(role="system", content=message)
                    for message in config.messages
                ],
            )
            current_status = db.scalar(
                select(SubagentTaskTable.status).where(SubagentTaskTable.id == task.id)
            )
            if current_status == SubagentTaskStatus.CANCELLED.value:
                db.refresh(task)
                return self.get_subagent_result(db, subagent_task_id=task.id)
            self._mark_messages_drained(db, task, message_ids=consumed_message_ids)
            result = (
                self._latest_assistant_event(db, child_run.id)
                or "Worker 已完成，但没有生成文本结果。"
            )
            task.status = SubagentTaskStatus.COMPLETED.value
            task.result = result
            task.updated_at = now_utc()
            output_path = self._write_output_artifact(
                db,
                parent_run=parent_run,
                task=task,
                result=result,
            )
            self._set_task_progress(
                task,
                stage="completed",
                message=f"{task.agent_name} worker 已完成。",
            )
            if emit_parent_events:
                self._append_worker_terminal_events(db, parent_run=parent_run, task=task)
            logger.info(
                "agent_delegate_completed parent_run_id=%s task_id=%s child_run_id=%s",
                parent_run.id,
                task.id,
                child_run.id,
            )
            return SubagentResult(
                status=task.status,
                subagent_task_id=task.id,
                child_run_id=child_run.id,
                result=result,
                output_path=str(output_path),
                stage=task.stage,
                progress_message=task.progress_message,
                last_heartbeat_at=task.last_heartbeat_at,
            )
        except Exception as exc:
            task.status = SubagentTaskStatus.FAILED.value
            task.error_message = str(exc)
            self._set_task_progress(task, stage="failed", message=str(exc))
            output_path = self._write_output_artifact(
                db,
                parent_run=parent_run,
                task=task,
                result="",
            )
            if child_run.status not in {
                AgentRunStatus.COMPLETED.value,
                AgentRunStatus.CANCELLED.value,
                AgentRunStatus.FAILED.value,
            }:
                set_run_status(child_run, AgentRunStatus.FAILED, error_message=str(exc))
            if emit_parent_events:
                self._append_worker_terminal_events(db, parent_run=parent_run, task=task)
            logger.exception(
                "agent_delegate_failed parent_run_id=%s task_id=%s child_run_id=%s",
                parent_run.id,
                task.id,
                child_run.id,
            )
            return SubagentResult(
                status=task.status,
                subagent_task_id=task.id,
                child_run_id=child_run.id,
                output_path=str(output_path),
                stage=task.stage,
                progress_message=task.progress_message,
                last_heartbeat_at=task.last_heartbeat_at,
                error=str(exc),
            )

    def _write_output_artifact(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        task: SubagentTaskTable,
        result: str,
    ) -> Path:
        path = self._output_artifact_path(task)
        path.parent.mkdir(parents=True, exist_ok=True)
        child_events = self._list_child_events(db, task.child_run_id) if task.child_run_id else []
        lines = [
            f"# Subagent Output: {task.description}",
            "",
            f"- task_id: `{task.id}`",
            f"- parent_run_id: `{parent_run.id}`",
            f"- child_run_id: `{task.child_run_id or ''}`",
            f"- agent_type: `{task.agent_type}`",
            f"- status: `{task.status}`",
            "",
            "## Result",
            "",
            result or task.error_message or "(empty)",
            "",
            "## Transcript",
            "",
        ]
        lines.extend(
            f"### {event.sequence}. {event.kind}\n\n{event.content}\n"
            for event in child_events
        )
        path.write_text("\n".join(lines), encoding="utf-8", errors="replace")
        return path

    @staticmethod
    def _append_worker_terminal_events(
        db: Session,
        *,
        parent_run: AgentRunTable,
        task: SubagentTaskTable,
    ) -> None:
        if task.status == SubagentTaskStatus.COMPLETED.value:
            structured_result = SubagentRuntime._extract_worker_result(task)
            append_subagent_event(
                db,
                parent_run=parent_run,
                task=task,
                kind=AgentEventKind.SUBAGENT_COMPLETED,
                content=f"{task.agent_name} worker 已完成。",
                payload={
                    "stage": task.stage,
                    "progress_message": task.progress_message,
                    "worker_result": SubagentRuntime._worker_result_payload(structured_result),
                },
            )
            append_subagent_event(
                db,
                parent_run=parent_run,
                task=task,
                kind=AgentEventKind.SUBAGENT_RESULT,
                content=task.result or "Worker 已完成，但没有生成文本结果。",
                payload={
                    "worker_result": SubagentRuntime._worker_result_payload(structured_result),
                },
            )
            append_subagent_event(
                db,
                parent_run=parent_run,
                task=task,
                kind=AgentEventKind.WORKER_RESULT_RECEIVED,
                content=structured_result.summary,
                payload={
                    "worker_result": SubagentRuntime._worker_result_payload(structured_result),
                },
            )
            return
        if task.status == SubagentTaskStatus.FAILED.value:
            append_subagent_event(
                db,
                parent_run=parent_run,
                task=task,
                kind=AgentEventKind.SUBAGENT_FAILED,
                content=f"{task.agent_name} worker 执行失败：{task.error_message or '未知错误'}",
                payload={
                    "worker_result": SubagentRuntime._worker_result_payload(
                        SubagentRuntime._extract_worker_result(task)
                    ),
                },
            )

    @staticmethod
    def _extract_worker_result(task: SubagentTaskTable) -> WorkerResult:
        text = task.result or task.error_message or ""
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        summary = lines[0][:240] if lines else (
            task.error_message or f"{task.agent_name} worker 当前状态：{task.status}"
        )
        lower_lines = [(line, line.lower()) for line in lines]
        changed_files = sorted(
            {
                token.strip("`'\"，,。;；")
                for line in lines
                for token in line.split()
                if any(token.endswith(ext) for ext in (".py", ".ts", ".tsx", ".js", ".md", ".json"))
                and ("/" in token or "\\" in token)
            }
        )
        commands_run = [
            line[:300]
            for line, lower in lower_lines
            if any(
                marker in lower
                for marker in ("pytest", "npm ", "ruff", "uv ", "python ", "powershell", "git ")
            )
        ][:8]
        validation_results = [
            line[:300]
            for line, lower in lower_lines
            if any(
                marker in lower
                for marker in ("passed", "failed", "exit_code", "通过", "失败", "验证", "测试")
            )
        ][:8]
        risks = [
            line[:300]
            for line, lower in lower_lines
            if any(marker in lower for marker in ("risk", "风险", "注意", "问题", "block", "阻塞"))
        ][:8]
        findings = [
            line[:300]
            for line in lines
            if line not in commands_run and line not in validation_results and line not in risks
        ][:8]
        blocked_by = task.error_message if task.status == SubagentTaskStatus.FAILED.value else None
        next_steps = [
            line[:300]
            for line, lower in lower_lines
            if any(marker in lower for marker in ("next", "下一步", "建议", "recommend"))
        ][:5]
        evidence = []
        for path in changed_files[:8]:
            evidence.append({"type": "file", "path": path, "summary": "worker 输出提到的文件"})
        for command in commands_run[:5]:
            evidence.append({"type": "command", "path": "", "summary": command})
        return WorkerResult(
            summary=summary,
            findings=findings,
            changed_files=changed_files,
            commands_run=commands_run,
            validation_results=validation_results,
            risks=risks,
            blocked_by=blocked_by,
            next_steps=next_steps,
            evidence=evidence,
        )

    @staticmethod
    def _worker_result_payload(result: WorkerResult) -> dict[str, object]:
        return {
            "summary": result.summary,
            "findings": result.findings,
            "changed_files": result.changed_files,
            "commands_run": result.commands_run,
            "validation_results": result.validation_results,
            "risks": result.risks,
            "blocked_by": result.blocked_by,
            "next_steps": result.next_steps,
            "evidence": result.evidence,
        }

    @staticmethod
    def _create_task(
        db: Session,
        *,
        parent_run: AgentRunTable,
        tool_call_id: str,
        request: SubagentRequest,
        status: SubagentTaskStatus,
        error_message: str | None = None,
    ) -> SubagentTaskTable:
        profile = runtime_services.subagent_profiles.get_worker_profile(request.agent_type)
        agent_type = profile.agent_type if profile else request.agent_type
        agent_name = profile.name if profile else request.agent_type
        task = SubagentTaskTable(
            id=new_agent_id("subagent"),
            parent_run_id=parent_run.id,
            session_id=parent_run.session_id,
            tool_call_id=tool_call_id,
            agent_type=agent_type,
            agent_name=agent_name,
            description=request.description[:256] or "子 Agent 任务",
            prompt=request.prompt,
            status=status.value,
            error_message=error_message,
            stage=status.value,
            progress_message=error_message,
            last_heartbeat_at=now_utc(),
            created_at=now_utc(),
            updated_at=now_utc(),
        )
        db.add(task)
        db.flush()
        return task

    def _schedule_background_task_if_capacity(self, task_id: str) -> bool:
        with self._schedule_lock:
            if task_id in self._scheduled_task_ids:
                return False
            if len(self._scheduled_task_ids) >= MAX_BACKGROUND_WORKERS:
                return False
            self._scheduled_task_ids.add(task_id)
        try:
            self._executor.submit(self._background_worker_entry, task_id)
        except RuntimeError as exc:
            with self._schedule_lock:
                self._scheduled_task_ids.discard(task_id)
            logger.info(
                "agent_background_schedule_skipped task_id=%s reason=%s",
                task_id,
                exc,
            )
            return False
        return True

    def _available_background_slots(self) -> int:
        with self._schedule_lock:
            scheduled_count = len(self._scheduled_task_ids)
        return max(0, MAX_BACKGROUND_WORKERS - scheduled_count)

    def wait_for_idle(
        self,
        *,
        timeout_seconds: float = 5.0,
        interval_seconds: float = 0.05,
    ) -> bool:
        deadline = time.monotonic() + timeout_seconds
        while time.monotonic() < deadline:
            with self._schedule_lock:
                if not self._scheduled_task_ids:
                    return True
            time.sleep(interval_seconds)
        with self._schedule_lock:
            return not self._scheduled_task_ids

    def _background_worker_entry(self, task_id: str) -> None:
        try:
            parent_run_id = self._run_background_worker_with_retry(task_id)
        finally:
            with self._schedule_lock:
                self._scheduled_task_ids.discard(task_id)
            self._schedule_next_ready_task(parent_run_id if "parent_run_id" in locals() else None)

    def _run_background_worker_with_retry(self, task_id: str) -> str | None:
        last_error: Exception | None = None
        latest_parent_run_id: str | None = None
        for attempt in range(1, 4):
            try:
                with SessionLocal() as db:
                    task = self._load_running_task_with_retry(db, task_id)
                    if not task:
                        return latest_parent_run_id
                    latest_parent_run_id = task.parent_run_id
                    parent_run = db.get(AgentRunTable, task.parent_run_id)
                    if not parent_run:
                        task.status = SubagentTaskStatus.FAILED.value
                        task.error_message = "Parent run not found"
                        db.commit()
                        return latest_parent_run_id
                    with self._event_write_lock:
                        child_run = self._prepare_worker_run(
                            db,
                            parent_run=parent_run,
                            task=task,
                            force_new=self._child_run_is_terminal(db, task.child_run_id),
                        )
                        self._append_progress_event(
                            db,
                            parent_run=parent_run,
                            task=task,
                            stage="executing",
                            content=f"{task.agent_name} worker 正在执行：{task.description}",
                        )
                        db.flush()
                        db.commit()
                    self._execute_worker_run(
                        db,
                        parent_run=parent_run,
                        task=task,
                        child_run=child_run,
                        emit_parent_events=False,
                    )
                    with self._event_write_lock:
                        db.flush()
                        self._append_worker_terminal_events(db, parent_run=parent_run, task=task)
                        self.aggregate_results(db, parent_run=parent_run)
                        from app.agent.subagents.coordinator_runtime import coordinator_runtime

                        coordinator_runtime.advance_after_worker_update(
                            db,
                            parent_run=parent_run,
                        )
                        db.commit()
                    return latest_parent_run_id
            except Exception as exc:
                last_error = exc
                logger.warning(
                    "agent_background_worker_attempt_failed task_id=%s attempt=%s reason=%s",
                    task_id,
                    attempt,
                    exc,
                    exc_info=True,
                )
                time.sleep(0.1 * attempt)
        if last_error:
            with SessionLocal() as db:
                task = db.get(SubagentTaskTable, task_id)
                if task:
                    latest_parent_run_id = task.parent_run_id
                    task.status = SubagentTaskStatus.FAILED.value
                    task.error_message = str(last_error)
                    task.updated_at = now_utc()
                    db.commit()
        return latest_parent_run_id

    def _schedule_next_ready_task(self, parent_run_id: str | None = None) -> None:
        try:
            with SessionLocal() as db:
                if parent_run_id:
                    self.run_background_ready_tasks_for_parent(db, parent_run_id=parent_run_id)
                else:
                    self.run_background_ready_tasks(db)
                db.commit()
        except Exception:
            logger.warning("agent_background_schedule_next_failed", exc_info=True)

    def run_background_ready_tasks_for_parent(self, db: Session, *, parent_run_id: str) -> int:
        self.mark_timed_out_tasks(db)
        if self._available_background_slots() <= 0:
            from app.agent.subagents.coordinator_runtime import coordinator_runtime

            parent_run = db.get(AgentRunTable, parent_run_id)
            if parent_run:
                coordinator_runtime.advance_after_worker_update(db, parent_run=parent_run)
            return 0
        task_ids = list(
            db.scalars(
                select(SubagentTaskTable.id)
                .join(AgentRunTable, AgentRunTable.id == SubagentTaskTable.parent_run_id)
                .where(
                    SubagentTaskTable.parent_run_id == parent_run_id,
                    SubagentTaskTable.status == SubagentTaskStatus.RUNNING.value,
                    AgentRunTable.status.notin_(terminal_status_values()),
                )
            )
        )
        scheduled_count = 0
        for task_id in task_ids:
            if self._schedule_background_task_if_capacity(task_id):
                scheduled_count += 1
                continue
            if self._available_background_slots() <= 0:
                break
        from app.agent.subagents.coordinator_runtime import coordinator_runtime

        parent_run = db.get(AgentRunTable, parent_run_id)
        if parent_run:
            coordinator_runtime.advance_after_worker_update(db, parent_run=parent_run)
        return scheduled_count

    @staticmethod
    def _load_running_task_with_retry(
        db: Session,
        task_id: str,
        *,
        attempts: int = 10,
        interval_seconds: float = 0.05,
    ) -> SubagentTaskTable | None:
        for attempt in range(attempts):
            task = db.get(SubagentTaskTable, task_id)
            if task and task.status == SubagentTaskStatus.RUNNING.value:
                return task
            if attempt < attempts - 1:
                db.rollback()
                time.sleep(interval_seconds)
        return None

    @staticmethod
    def _prompt_with_pending_messages(
        db: Session,
        task: SubagentTaskTable,
    ) -> tuple[str, list[str]]:
        messages = list(
            db.scalars(
                select(SubagentMessageTable)
                .where(
                    SubagentMessageTable.subagent_task_id == task.id,
                    SubagentMessageTable.status == SubagentMessageStatus.QUEUED.value,
                )
                .order_by(SubagentMessageTable.created_at)
            )
        )
        if not messages:
            return task.prompt, []
        additions = "\n\n".join(
            f"来自 {message.sender} 的继续指令：{message.content}" for message in messages
        )
        return f"{task.prompt}\n\n{additions}", [message.id for message in messages]

    @staticmethod
    def _mark_messages_drained(
        db: Session,
        task: SubagentTaskTable,
        *,
        message_ids: list[str],
    ) -> None:
        if not message_ids:
            return
        for message in db.scalars(
            select(SubagentMessageTable).where(
                SubagentMessageTable.subagent_task_id == task.id,
                SubagentMessageTable.id.in_(message_ids),
                SubagentMessageTable.status == SubagentMessageStatus.QUEUED.value,
            )
        ):
            message.status = SubagentMessageStatus.DRAINED.value
            message.drained_at = now_utc()

    @staticmethod
    def _get_existing_task(
        db: Session,
        *,
        parent_run_id: str,
        tool_call_id: str,
    ) -> SubagentTaskTable | None:
        return db.scalar(
            select(SubagentTaskTable).where(
                SubagentTaskTable.parent_run_id == parent_run_id,
                SubagentTaskTable.tool_call_id == tool_call_id,
            )
        )

    @staticmethod
    def _worker_tool_allowed(tool, config) -> bool:
        if tool.name not in config.allowed_tools:
            return False
        if tool.name == "delegate_agent":
            return False
        if tool.definition.permission in {"network"} or tool.definition.is_mcp:
            return False
        if config.can_mutate_workspace:
            return tool.definition.required_permission in {
                "read-only",
                "workspace-write",
                "danger-full-access",
            }
        return (
            tool.definition.is_read_only
            and not tool.definition.mutates_workspace
        ) or tool.name == "run_shell_command"

    @staticmethod
    def _list_parent_tasks(db: Session, *, parent_run_id: str) -> list[SubagentTaskTable]:
        return list(
            db.scalars(
                select(SubagentTaskTable)
                .where(SubagentTaskTable.parent_run_id == parent_run_id)
                .order_by(SubagentTaskTable.created_at)
            )
        )

    @staticmethod
    def _list_child_events(db: Session, child_run_id: str) -> list[AgentEventTable]:
        return list(
            db.scalars(
                select(AgentEventTable)
                .where(AgentEventTable.run_id == child_run_id)
                .order_by(AgentEventTable.sequence)
            )
        )

    @staticmethod
    def _output_artifact_path(task: SubagentTaskTable) -> Path:
        return (
            Path(".codeagent")
            / SUBAGENT_OUTPUT_SUBDIR
            / task.id
            / "output.md"
        )

    @staticmethod
    def _latest_assistant_event(db: Session, run_id: str) -> str | None:
        event = db.scalar(
            select(AgentEventTable)
            .where(
                AgentEventTable.run_id == run_id,
                AgentEventTable.kind == AgentEventKind.ASSISTANT_MESSAGE.value,
            )
            .order_by(AgentEventTable.sequence.desc())
            .limit(1)
        )
        return event.content if event else None

    @staticmethod
    def _aggregate_status(results: list[SubagentResult]) -> str:
        if any(result.status == SubagentTaskStatus.FAILED.value for result in results):
            return SubagentTaskStatus.FAILED.value
        if any(result.status == SubagentTaskStatus.RUNNING.value for result in results):
            return SubagentTaskStatus.RUNNING.value
        return SubagentTaskStatus.COMPLETED.value

    @staticmethod
    def _as_utc_naive(value: datetime) -> datetime:
        if value.tzinfo is None:
            return value
        return value.replace(tzinfo=None)


subagent_runtime = SubagentRuntime()
