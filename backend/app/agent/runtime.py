from __future__ import annotations

import logging
from concurrent.futures import Future, ThreadPoolExecutor

from fastapi import HTTPException
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from app.agent.events import append_event, new_agent_id, now_utc
from app.agent.loop import agent_loop
from app.agent.run_locks import agent_run_locks
from app.agent.state import AgentEventKind, AgentRole, AgentRunStatus
from app.agent.state_machine import set_run_status, terminal_status_values
from app.db.session import SessionLocal
from app.db.tables import AgentEventTable, AgentRunTable, ChatSessionTable, SubagentTaskTable
from app.services.runtime_services import runtime_services

logger = logging.getLogger("app.agent.runtime")
TERMINAL_STATUSES = terminal_status_values()
RUN_EXECUTOR = ThreadPoolExecutor(max_workers=4, thread_name_prefix="agent-run")


class AgentRuntime:
    def __init__(self) -> None:
        self._futures: dict[str, Future] = {}

    def create_turn(self, db: Session, *, session_id: str) -> AgentRunTable:
        session = db.scalar(select(ChatSessionTable.id).where(ChatSessionTable.id == session_id))
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")
        run = self._new_run(session_id)
        db.add(run)
        db.flush()
        logger.info("agent_run_created run_id=%s session_id=%s", run.id, session_id)
        return run

    def enqueue_turn(self, *, run_id: str, prompt: str) -> None:
        future = RUN_EXECUTOR.submit(self._run_turn_in_background, run_id, prompt)
        self._futures[run_id] = future
        future.add_done_callback(lambda _future: self._futures.pop(run_id, None))

    def start_turn(self, db: Session, *, session_id: str, prompt: str) -> AgentRunTable:
        run = self.create_turn(db, session_id=session_id)
        self.run_turn(db, run=run, prompt=prompt)
        return run

    def run_turn(self, db: Session, *, run: AgentRunTable, prompt: str) -> AgentRunTable:
        session = db.scalar(
            select(ChatSessionTable)
            .where(ChatSessionTable.id == run.session_id)
            .options(selectinload(ChatSessionTable.messages))
        )
        if not session:
            raise HTTPException(status_code=404, detail="Session not found")

        db.refresh(run)
        if run.status == AgentRunStatus.CANCELLED.value:
            logger.info("agent_run_start_skipped_cancelled run_id=%s", run.id)
            return run

        logger.info("agent_run_started run_id=%s session_id=%s", run.id, run.session_id)
        try:
            agent_loop.run(db, run=run, prompt=prompt, messages=session.messages)
            self._run_turn_end_memory_extractor(db, run=run)
            self._append_terminal_event_if_needed(db, run=run)
        except Exception as exc:
            if run.status not in TERMINAL_STATUSES:
                set_run_status(run, AgentRunStatus.FAILED, error_message=str(exc))
            logger.exception("agent_run_failed run_id=%s", run.id)
            raise
        logger.info("agent_run_finished run_id=%s status=%s", run.id, run.status)
        return run

    def _run_turn_in_background(self, run_id: str, prompt: str) -> None:
        with SessionLocal() as db:
            run = db.get(AgentRunTable, run_id)
            if not run:
                logger.warning("agent_run_background_missing run_id=%s", run_id)
                return
            try:
                self.run_turn(db, run=run, prompt=prompt)
                db.commit()
            except Exception as exc:
                db.rollback()
                logger.exception("agent_run_background_failed run_id=%s", run_id)
                failed_run = db.get(AgentRunTable, run_id)
                if failed_run and failed_run.status not in TERMINAL_STATUSES:
                    set_run_status(failed_run, AgentRunStatus.FAILED, error_message=str(exc))
                    append_event(
                        db,
                        run_id=failed_run.id,
                        session_id=failed_run.session_id,
                        kind=AgentEventKind.ERROR,
                        content=f"后台执行异常：{exc}",
                        payload={
                            "display_title": "后台执行异常",
                            "display_summary": str(exc)[:180],
                            "display_detail": str(exc),
                            "status_text": str(exc)[:180],
                            "progress_state": "failed",
                            "finish_reason": "failed",
                        },
                    )
                    db.commit()

    def resolve_approval(self, db: Session, *, run_id: str, approved: bool) -> AgentRunTable:
        run = db.get(AgentRunTable, run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent run not found")
        if approved:
            return self._approve_and_enqueue_resume(db, run=run)
        with agent_run_locks.acquire(run_id):
            db.refresh(run)
            if run.status in TERMINAL_STATUSES:
                logger.info("agent_run_approval_ignored run_id=%s status=%s", run.id, run.status)
                return run
            if approved and not self._claim_waiting_run(db, run_id):
                db.refresh(run)
                logger.info(
                    "agent_run_approval_claim_failed run_id=%s status=%s",
                    run.id,
                    run.status,
                )
                return run
            if approved:
                db.refresh(run)
            agent_loop.resume_after_approval(db, run=run, approved=approved)
        logger.info("agent_run_approval_resolved run_id=%s approved=%s", run.id, approved)
        return run

    def _approve_and_enqueue_resume(self, db: Session, *, run: AgentRunTable) -> AgentRunTable:
        run_id = run.id
        with agent_run_locks.acquire(run_id):
            db.refresh(run)
            if run.status in TERMINAL_STATUSES:
                logger.info("agent_run_approval_ignored run_id=%s status=%s", run.id, run.status)
                return run
            checkpoint = runtime_services.approval_service.latest_for_run(
                db,
                run_id=run.id,
                status=runtime_services.approval_service.pending_status,
            )
            if checkpoint:
                checkpoint = runtime_services.approval_service.approve(
                    db,
                    approval_id=checkpoint.id,
                )
            if not self._claim_waiting_run(db, run_id):
                db.refresh(run)
                logger.info(
                    "agent_run_approval_claim_failed run_id=%s status=%s",
                    run.id,
                    run.status,
                )
                return run
            db.refresh(run)
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.APPROVAL_RESOLVED,
                content="用户已同意审批。",
                payload={
                    "approved": True,
                    "approval_id": checkpoint.id if checkpoint else None,
                    "display_title": "审批已处理",
                    "display_summary": "用户已同意审批，后台继续执行。",
                    "status_text": "用户已同意审批，后台继续执行。",
                    "progress_state": "running",
                },
            )
            db.flush()
        db.commit()
        self.enqueue_resume_after_approval(run_id)
        db.refresh(run)
        logger.info("agent_run_approval_enqueued run_id=%s", run.id)
        return run

    def enqueue_resume_after_approval(self, run_id: str) -> None:
        future = RUN_EXECUTOR.submit(self._resume_approval_in_background, run_id)
        self._futures[run_id] = future
        future.add_done_callback(lambda _future: self._futures.pop(run_id, None))

    def _resume_approval_in_background(self, run_id: str) -> None:
        with SessionLocal() as db:
            run = db.get(AgentRunTable, run_id)
            if not run:
                logger.warning("agent_run_approval_resume_missing run_id=%s", run_id)
                return
            try:
                with agent_run_locks.acquire(run_id):
                    db.refresh(run)
                    if run.status not in {AgentRunStatus.RUNNING.value}:
                        logger.info(
                            "agent_run_approval_resume_ignored run_id=%s status=%s",
                            run.id,
                            run.status,
                        )
                        return
                    agent_loop.resume_after_approval(
                        db,
                        run=run,
                        approved=True,
                        resolution_already_recorded=True,
                    )
                    self._run_turn_end_memory_extractor(db, run=run)
                    self._append_terminal_event_if_needed(db, run=run)
                db.commit()
            except Exception as exc:
                db.rollback()
                logger.exception("agent_run_approval_resume_failed run_id=%s", run_id)
                failed_run = db.get(AgentRunTable, run_id)
                if failed_run and failed_run.status not in TERMINAL_STATUSES:
                    set_run_status(failed_run, AgentRunStatus.FAILED, error_message=str(exc))
                    append_event(
                        db,
                        run_id=failed_run.id,
                        session_id=failed_run.session_id,
                        kind=AgentEventKind.ERROR,
                        content=f"审批后继续执行异常：{exc}",
                        payload={
                            "display_title": "审批后继续执行异常",
                            "display_summary": str(exc)[:180],
                            "display_detail": str(exc),
                            "status_text": str(exc)[:180],
                            "progress_state": "failed",
                            "finish_reason": "failed",
                        },
                    )
                    db.commit()

    def cancel_run(self, db: Session, *, run_id: str) -> AgentRunTable:
        run = db.get(AgentRunTable, run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent run not found")
        with agent_run_locks.acquire(run_id):
            db.refresh(run)
            if run.status in TERMINAL_STATUSES:
                logger.info("agent_run_cancel_ignored run_id=%s status=%s", run.id, run.status)
                return run
            if not self._claim_cancel_run(db, run_id):
                db.refresh(run)
                logger.info("agent_run_cancel_claim_failed run_id=%s status=%s", run.id, run.status)
                return run
            db.refresh(run)
            agent_loop.cancel(db, run=run)
        logger.info("agent_run_cancelled run_id=%s status=%s", run.id, run.status)
        return run

    def resume_run(self, db: Session, *, run_id: str) -> AgentRunTable:
        run = db.get(AgentRunTable, run_id)
        if not run:
            raise HTTPException(status_code=404, detail="Agent run not found")
        with agent_run_locks.acquire(run_id):
            db.refresh(run)
            if run.status != AgentRunStatus.RUNNING.value:
                logger.info("agent_run_resume_ignored run_id=%s status=%s", run.id, run.status)
                return run
            if not self._claim_running_run(db, run_id):
                db.refresh(run)
                logger.info("agent_run_resume_claim_failed run_id=%s status=%s", run.id, run.status)
                return run
            db.refresh(run)
            agent_loop.resume_run(db, run=run)
        logger.info("agent_run_resumed run_id=%s status=%s", run.id, run.status)
        return run

    def recover_interrupted_runs(self, db: Session) -> int:
        run_ids = list(
            db.scalars(
                select(AgentRunTable.id)
                .where(
                    AgentRunTable.status == AgentRunStatus.RUNNING.value,
                    AgentRunTable.id.in_(
                        select(AgentEventTable.run_id).where(
                            AgentEventTable.kind == "user_message"
                        )
                    ),
                    AgentRunTable.id.notin_(select(SubagentTaskTable.parent_run_id)),
                )
                .order_by(AgentRunTable.updated_at)
            )
        )
        recovered_count = 0
        for run_id in run_ids:
            self.resume_run(db, run_id=run_id)
            recovered_count += 1
        if recovered_count:
            logger.info("agent_interrupted_runs_recovered count=%s", recovered_count)
        return recovered_count

    def recover_orphaned_session_runs(self, db: Session, *, session_id: str) -> int:
        run_ids = list(
            db.scalars(
                select(AgentRunTable.id)
                .where(
                    AgentRunTable.session_id == session_id,
                    AgentRunTable.status == AgentRunStatus.RUNNING.value,
                    AgentRunTable.id.in_(
                        select(AgentEventTable.run_id).where(
                            AgentEventTable.kind == "user_message"
                        )
                    ),
                    AgentRunTable.id.notin_(select(SubagentTaskTable.parent_run_id)),
                )
                .order_by(AgentRunTable.updated_at)
            )
        )
        recovered_count = 0
        for run_id in run_ids:
            future = self._futures.get(run_id)
            if future and not future.done():
                continue
            self.resume_run(db, run_id=run_id)
            recovered_count += 1
        if recovered_count:
            logger.info(
                "agent_orphaned_session_runs_recovered session_id=%s count=%s",
                session_id,
                recovered_count,
            )
        return recovered_count

    def list_session_runs(self, db: Session, *, session_id: str) -> list[AgentRunTable]:
        self.recover_orphaned_session_runs(db, session_id=session_id)
        return list(
            db.scalars(
                select(AgentRunTable)
                .where(AgentRunTable.session_id == session_id)
                .order_by(AgentRunTable.created_at.desc())
            )
        )

    @staticmethod
    def _claim_waiting_run(db: Session, run_id: str) -> bool:
        result = db.execute(
            update(AgentRunTable)
            .where(
                AgentRunTable.id == run_id,
                AgentRunTable.status == AgentRunStatus.WAITING_APPROVAL.value,
            )
            .values(status=AgentRunStatus.RUNNING.value, updated_at=now_utc())
        )
        db.flush()
        return result.rowcount == 1

    @staticmethod
    def _claim_cancel_run(db: Session, run_id: str) -> bool:
        result = db.execute(
            update(AgentRunTable)
            .where(
                AgentRunTable.id == run_id,
                AgentRunTable.status.notin_(TERMINAL_STATUSES),
            )
            .values(status=AgentRunStatus.CANCELLED.value, updated_at=now_utc())
        )
        db.flush()
        return result.rowcount == 1

    @staticmethod
    def _claim_running_run(db: Session, run_id: str) -> bool:
        result = db.execute(
            update(AgentRunTable)
            .where(
                AgentRunTable.id == run_id,
                AgentRunTable.status == AgentRunStatus.RUNNING.value,
            )
            .values(updated_at=now_utc())
        )
        db.flush()
        return result.rowcount == 1

    def list_run_events(self, db: Session, *, run_id: str) -> list[AgentEventTable]:
        return list(
            db.scalars(
                select(AgentEventTable)
                .where(AgentEventTable.run_id == run_id)
                .order_by(AgentEventTable.sequence)
            )
        )

    def list_run_events_after(
        self,
        db: Session,
        *,
        run_id: str,
        after_sequence: int,
    ) -> list[AgentEventTable]:
        return list(
            db.scalars(
                select(AgentEventTable)
                .where(
                    AgentEventTable.run_id == run_id,
                    AgentEventTable.sequence > after_sequence,
                )
                .order_by(AgentEventTable.sequence)
            )
        )

    @staticmethod
    def _run_turn_end_memory_extractor(db: Session, *, run: AgentRunTable) -> None:
        try:
            session = db.scalar(
                select(ChatSessionTable)
                .where(ChatSessionTable.id == run.session_id)
                .options(selectinload(ChatSessionTable.project))
            )
            workspace_root = session.project.root_path if session and session.project else None
            runtime_services.turn_end_memory_extractor.run_after_turn(
                db,
                session_id=run.session_id,
                run_id=run.id,
                workspace_root=workspace_root,
            )
        except Exception:
            logger.exception("turn_end_memory_extractor_failed run_id=%s", run.id)

    @staticmethod
    def _append_terminal_event_if_needed(db: Session, *, run: AgentRunTable) -> None:
        db.flush()
        db.refresh(run)
        if run.status != AgentRunStatus.COMPLETED.value:
            return
        exists = db.scalar(
            select(AgentEventTable.id)
            .where(
                AgentEventTable.run_id == run.id,
                AgentEventTable.kind == AgentEventKind.RUN_COMPLETED.value,
            )
            .limit(1)
        )
        if exists:
            return
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.RUN_COMPLETED,
            content="Run 已完成。",
            payload={
                "display_title": "运行完成",
                "display_summary": "本次 run 已完成。",
                "display_detail": "本次 run 已完成。",
                "status_text": "运行完成。",
                "progress_state": "completed",
                "finish_reason": "completed",
                "run_status": run.status,
            },
        )

    @staticmethod
    def _new_run(session_id: str) -> AgentRunTable:
        return AgentRunTable(
            id=new_agent_id("run"),
            session_id=session_id,
            agent_role=AgentRole.COORDINATOR.value,
            agent_name="Coordinator",
            agent_type="coordinator",
            status=AgentRunStatus.CREATED.value,
            created_at=now_utc(),
            updated_at=now_utc(),
        )


agent_runtime = AgentRuntime()
