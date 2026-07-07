from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass
from typing import Any

from sqlalchemy.orm import Session

from app.agent.events import append_event, commit_agent_progress
from app.agent.planner_types import ToolCallRequest, ToolObservation
from app.agent.ports import AgentPorts
from app.agent.state import AgentEventKind, PolicyDecision
from app.db.tables import AgentRunTable
from app.models.tool import ToolContext
from app.services.runtime_services import runtime_services

MAX_TOOL_RESULT_MESSAGE_CHARS = 200_000
TOOL_RESULT_EVENT_PREVIEW_CHARS = 4_000


@dataclass(frozen=True)
class ToolRunOutcome:
    status: str
    observations: list[ToolObservation]
    pending_call: ToolCallRequest | None = None
    pending_reason: str | None = None
    pending_policy_payload: dict[str, Any] | None = None


class AgentToolRunner:
    def run_tool_calls(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        ports: AgentPorts,
        tool_calls: list[ToolCallRequest],
        executed_tool_call_ids: set[str],
        approved_tool_call_ids: set[str] | None = None,
        step: int | None = None,
    ) -> ToolRunOutcome:
        approved_tool_call_ids = approved_tool_call_ids or set()
        observations: list[ToolObservation] = []
        for batch in self._partition_tool_calls(ports, tool_calls):
            if self._batch_is_concurrent(ports, batch):
                batch_outcome = self._run_concurrent_batch(
                    db,
                    run=run,
                    ports=ports,
                    batch=batch,
                    executed_tool_call_ids=executed_tool_call_ids,
                    approved_tool_call_ids=approved_tool_call_ids,
                    step=step,
                )
            else:
                batch_outcome = self._run_serial_batch(
                    db,
                    run=run,
                    ports=ports,
                    batch=batch,
                    executed_tool_call_ids=executed_tool_call_ids,
                    approved_tool_call_ids=approved_tool_call_ids,
                    step=step,
                )
            observations.extend(batch_outcome.observations)
            if batch_outcome.status != "completed":
                return ToolRunOutcome(
                    status=batch_outcome.status,
                    observations=observations,
                    pending_call=batch_outcome.pending_call,
                    pending_reason=batch_outcome.pending_reason,
                    pending_policy_payload=batch_outcome.pending_policy_payload,
                )
        return ToolRunOutcome(status="completed", observations=observations)

    def _run_serial_batch(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        ports: AgentPorts,
        batch: list[ToolCallRequest],
        executed_tool_call_ids: set[str],
        approved_tool_call_ids: set[str],
        step: int | None,
    ) -> ToolRunOutcome:
        observations: list[ToolObservation] = []
        for call in batch:
            outcome = self._run_one(
                db,
                run=run,
                ports=ports,
                call=call,
                executed_tool_call_ids=executed_tool_call_ids,
                approved_tool_call_ids=approved_tool_call_ids,
                step=step,
            )
            observations.extend(outcome.observations)
            if outcome.status != "completed":
                return ToolRunOutcome(
                    status=outcome.status,
                    observations=observations,
                    pending_call=outcome.pending_call,
                    pending_reason=outcome.pending_reason,
                    pending_policy_payload=outcome.pending_policy_payload,
                )
        return ToolRunOutcome(status="completed", observations=observations)

    def _run_concurrent_batch(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        ports: AgentPorts,
        batch: list[ToolCallRequest],
        executed_tool_call_ids: set[str],
        approved_tool_call_ids: set[str],
        step: int | None,
    ) -> ToolRunOutcome:
        runnable: list[ToolCallRequest] = []
        observations: list[ToolObservation] = []
        for call in batch:
            policy = ports.policy.evaluate(call.name, call.input)
            if policy.decision == PolicyDecision.DENY:
                append_event(
                    db,
                    run_id=run.id,
                    session_id=run.session_id,
                    kind=AgentEventKind.ERROR,
                    content=f"安全策略拒绝：{policy.reason}",
                    payload={
                        **self._display_payload(
                            "工具被安全策略拒绝",
                            policy.reason,
                            "failed",
                            step=step,
                        ),
                        "tool_call_id": call.id,
                        "tool_name": call.name,
                        "step": step,
                    },
                )
                self._commit_progress(db)
                return ToolRunOutcome(status="failed", observations=observations)
            if policy.decision == PolicyDecision.ASK and call.id not in approved_tool_call_ids:
                return ToolRunOutcome(
                    status="paused",
                    observations=observations,
                    pending_call=call,
                    pending_reason=policy.reason,
                    pending_policy_payload=policy.approval_payload,
                )
            if call.id in executed_tool_call_ids:
                self._append_duplicate_skip(db, run, call, step=step)
                continue
            executed_tool_call_ids.add(call.id)
            self._append_tool_call_event(db, run, call, step=step)
            self._append_before_tool_hook(db, run, call, step=step)
            self._commit_progress(db)
            runnable.append(call)

        with ThreadPoolExecutor(max_workers=max(1, min(8, len(runnable)))) as executor:
            futures = {
                executor.submit(self._execute_tool, ports, run, call, None): call
                for call in runnable
            }
            results = []
            for future in as_completed(futures):
                call = futures[future]
                results.append((call, future.result()))
            results.sort(key=lambda item: batch.index(item[0]))

        budgeted_results = self._apply_message_budget(ports, run, results)
        for call, result in budgeted_results:
            self._append_after_tool_hook(db, run, call, result, step=step)
            observation = ToolObservation(
                tool_call_id=call.id,
                tool_name=call.name,
                tool_input=call.input,
                success=result.success,
                content=result.content,
            )
            observations.append(observation)
            self._append_tool_result_event(db, run, call, result, step=step)
            if not result.success:
                return ToolRunOutcome(status="failed", observations=observations)
        return ToolRunOutcome(status="completed", observations=observations)

    def _run_one(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        ports: AgentPorts,
        call: ToolCallRequest,
        executed_tool_call_ids: set[str],
        approved_tool_call_ids: set[str],
        step: int | None,
    ) -> ToolRunOutcome:
        policy = ports.policy.evaluate(call.name, call.input)
        if policy.decision == PolicyDecision.DENY:
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.ERROR,
                content=f"安全策略拒绝：{policy.reason}",
                payload={
                    **self._display_payload(
                        "工具被安全策略拒绝",
                        policy.reason,
                        "failed",
                        step=step,
                    ),
                    "tool_call_id": call.id,
                    "tool_name": call.name,
                    "step": step,
                },
            )
            self._commit_progress(db)
            return ToolRunOutcome(status="failed", observations=[])
        if policy.decision == PolicyDecision.ASK and call.id not in approved_tool_call_ids:
            return ToolRunOutcome(
                status="paused",
                observations=[],
                pending_call=call,
                pending_reason=policy.reason,
                pending_policy_payload=policy.approval_payload,
            )
        if call.id in executed_tool_call_ids:
            self._append_duplicate_skip(db, run, call, step=step)
            return ToolRunOutcome(status="completed", observations=[])

        executed_tool_call_ids.add(call.id)
        self._append_tool_call_event(db, run, call, step=step)
        self._commit_progress(db)
        self._append_before_tool_hook(db, run, call, step=step)
        self._commit_progress(db)
        result = self._execute_tool(ports, run, call, db)
        result = self._apply_message_budget(ports, run, [(call, result)], db=db)[0][1]
        self._append_after_tool_hook(db, run, call, result, step=step)
        observation = ToolObservation(
            tool_call_id=call.id,
            tool_name=call.name,
            tool_input=call.input,
            success=result.success,
            content=result.content,
        )
        self._append_tool_result_event(db, run, call, result, step=step)
        self._commit_progress(db)
        if not result.success:
            return ToolRunOutcome(status="failed", observations=[observation])
        return ToolRunOutcome(status="completed", observations=[observation])

    @staticmethod
    def _execute_tool(
        ports: AgentPorts,
        run: AgentRunTable,
        call: ToolCallRequest,
        db: Session | None,
    ):
        return ports.tools.execute(
            call.name,
            call.input,
            AgentToolRunner._tool_context(ports, run, call, db),
        )

    @staticmethod
    def _tool_context(
        ports: AgentPorts,
        run: AgentRunTable,
        call: ToolCallRequest,
        db: Session | None,
    ) -> ToolContext:
        return ToolContext(
            workspace_root=str(ports.tools.workspace_root),
            run_id=run.id,
            session_id=run.session_id,
            tool_use_id=call.id,
            db_session=db,
        )

    @staticmethod
    def _apply_message_budget(
        ports: AgentPorts,
        run: AgentRunTable,
        results: list[tuple[ToolCallRequest, Any]],
        *,
        db: Session | None = None,
    ) -> list[tuple[ToolCallRequest, Any]]:
        if not results or not hasattr(ports.tools, "apply_message_budget_report"):
            return results
        report = ports.tools.apply_message_budget_report(
            [
                (
                    call.name,
                    result,
                    AgentToolRunner._tool_context(ports, run, call, db),
                )
                for call, result in results
            ],
            max_chars=MAX_TOOL_RESULT_MESSAGE_CHARS,
        )
        return [
            (call, result)
            for (call, _original_result), result in zip(results, report.results, strict=True)
        ]

    @staticmethod
    def _append_tool_call_event(
        db: Session,
        run: AgentRunTable,
        call: ToolCallRequest,
        *,
        step: int | None,
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.TOOL_CALL,
            content=f"调用工具：{call.name}",
            payload={
                **AgentToolRunner._display_payload(
                    "正在调用工具",
                    f"正在执行 {call.name}",
                    "running",
                    step=step,
                ),
                "tool_call_id": call.id,
                "tool_name": call.name,
                "tool_input": call.input,
                "step": step,
            },
        )

    @staticmethod
    def _append_before_tool_hook(
        db: Session,
        run: AgentRunTable,
        call: ToolCallRequest,
        *,
        step: int | None,
    ) -> None:
        runtime_services.hook_manager.before_tool_call(
            {
                "run_id": run.id,
                "tool_call_id": call.id,
                "tool_name": call.name,
                "tool_input": call.input,
                "step": step,
            },
            db=db,
            session_id=run.session_id,
        )

    @staticmethod
    def _append_after_tool_hook(
        db: Session,
        run: AgentRunTable,
        call: ToolCallRequest,
        result,
        *,
        step: int | None,
    ) -> None:
        runtime_services.hook_manager.after_tool_call(
            {
                "run_id": run.id,
                "tool_call_id": call.id,
                "tool_name": call.name,
                "success": result.success,
                "step": step,
            },
            db=db,
            session_id=run.session_id,
        )

    @staticmethod
    def _append_tool_result_event(
        db: Session,
        run: AgentRunTable,
        call: ToolCallRequest,
        result,
        *,
        step: int | None,
    ) -> None:
        content_preview, content_truncated = AgentToolRunner._preview_text(
            str(result.content),
            TOOL_RESULT_EVENT_PREVIEW_CHARS,
        )
        payload = AgentToolRunner._event_tool_result_payload(result.payload)
        payload.setdefault("content_original_chars", len(str(result.content)))
        payload.setdefault("content_truncated", content_truncated)
        payload.setdefault("content_preview", content_preview)
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.TOOL_RESULT,
            content=content_preview,
            payload={
                **AgentToolRunner._display_payload(
                    "工具执行完成" if result.success else "工具执行失败",
                    str(payload.get("summary") or content_preview[:180]),
                    "completed" if result.success else "failed",
                    step=step,
                ),
                **payload,
                "success": result.success,
                "tool_call_id": call.id,
                "tool_name": call.name,
                "step": step,
            },
        )

    @staticmethod
    def _preview_text(value: str, limit: int) -> tuple[str, bool]:
        if len(value) <= limit:
            return value, False
        return f"{value[:limit]}\n...[truncated {len(value) - limit} chars]", True

    @staticmethod
    def _event_tool_result_payload(payload: dict[str, Any]) -> dict[str, Any]:
        safe = dict(payload)
        reference_only = (
            safe.get("retain_policy") == "reference_only"
            or bool(safe.get("persisted_output_path"))
            or bool(safe.get("full_content_path"))
        )
        if not reference_only:
            return safe
        preview = (
            safe.get("content_preview")
            or safe.get("preview")
            or safe.get("summary")
            or ""
        )
        for key in ("stdout", "stderr", "display_content", "content", "raw_output", "output"):
            value = safe.get(key)
            if isinstance(value, str) and len(value) > TOOL_RESULT_EVENT_PREVIEW_CHARS:
                safe[f"{key}_original_chars"] = len(value)
                safe[f"{key}_truncated"] = True
                safe[key] = str(preview)[:TOOL_RESULT_EVENT_PREVIEW_CHARS]
        safe.setdefault("content_truncated", True)
        return safe

    @staticmethod
    def _append_duplicate_skip(
        db: Session,
        run: AgentRunTable,
        call: ToolCallRequest,
        *,
        step: int | None = None,
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.ERROR,
            content=f"跳过重复工具调用：{call.name}",
            payload={
                **AgentToolRunner._display_payload(
                    "跳过重复工具调用",
                    f"已跳过重复工具调用：{call.name}",
                    "completed",
                    step=step,
                ),
                "tool_call_id": call.id,
                "tool_name": call.name,
                "tool_input": call.input,
                "step": step,
            },
        )
        AgentToolRunner._commit_progress(db)

    @staticmethod
    def _partition_tool_calls(
        ports: AgentPorts,
        calls: list[ToolCallRequest],
    ) -> list[list[ToolCallRequest]]:
        batches: list[list[ToolCallRequest]] = []
        for call in calls:
            if AgentToolRunner._call_is_concurrency_safe(ports, call):
                if batches and AgentToolRunner._batch_is_concurrent(ports, batches[-1]):
                    batches[-1].append(call)
                else:
                    batches.append([call])
            else:
                batches.append([call])
        return batches

    @staticmethod
    def _batch_is_concurrent(ports: AgentPorts, batch: list[ToolCallRequest]) -> bool:
        return len(batch) > 1 and all(
            AgentToolRunner._call_is_concurrency_safe(ports, call) for call in batch
        )

    @staticmethod
    def _call_is_concurrency_safe(ports: AgentPorts, call: ToolCallRequest) -> bool:
        tool = ports.tools.get(call.name)
        if not tool:
            return False
        definition = tool.definition
        return bool(definition.is_read_only and definition.is_concurrency_safe)

    @staticmethod
    def _commit_progress(db: Session) -> None:
        commit_agent_progress(db)

    @staticmethod
    def _display_payload(
        title: str,
        summary: str,
        state: str,
        *,
        step: int | None,
    ) -> dict[str, Any]:
        return {
            "display_title": title,
            "display_summary": summary,
            "display_detail": summary,
            "status_text": summary,
            "progress_state": state,
            **({"step": step} if step is not None else {}),
        }


agent_tool_runner = AgentToolRunner()
