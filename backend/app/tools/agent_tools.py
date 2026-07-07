from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, is_dataclass
from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.agent.subagents.coordinator_runtime import coordinator_runtime
from app.agent.subagents.models import (
    MultiSubagentRequest,
    SubagentMessageRequest,
    SubagentRequest,
)
from app.agent.subagents.runtime import subagent_runtime
from app.db.session import SessionLocal
from app.db.tables import AgentRunTable
from app.models.tool import ToolContext, ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, json_schema

SUBAGENT_RESULT_PREVIEW_CHARS = 2000


class DelegateAgentTool(Tool):
    definition = ToolDefinition(
        name="delegate_agent",
        description="Create a subagent worker to perform a self-contained task.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "description": {"type": "string"},
                    "prompt": {"type": "string"},
                    "agent_type": {"type": "string"},
                    "subagent_type": {"type": "string"},
                    "run_in_background": {"type": "boolean"},
                },
                required=["description", "prompt"],
            )
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=False,
        search_hint="delegate spawn worker subagent background researcher agent",
        risk_hints=["starts_subagent"],
        aliases=["agent"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        run_error = _require_run_context(context, self.name)
        if run_error:
            return run_error
        tool_use_error = _require_tool_use_id(context, self.name)
        if tool_use_error:
            return tool_use_error
        request = _subagent_request(tool_input)

        def call(db: Session) -> ToolResult:
            parent_run, error = _load_parent_run(db, context.run_id or "", self.name)
            if error:
                return error
            result = subagent_runtime.start_subagent(
                db,
                parent_run=parent_run,
                tool_call_id=context.tool_use_id or "",
                request=request,
            )
            payload = {
                "tool_name": self.name,
                "agent_type": request.agent_type,
                "description": request.description,
                **_dataclass_payload(result),
            }
            _apply_subagent_result_contract(
                payload,
                tool_name=self.name,
                summary_prefix="子 Agent 任务",
                description=request.description,
                parent_run_id=context.run_id,
                agent_type=request.agent_type,
            )
            return _tool_result(
                success=result.error is None,
                content=_render_subagent_result("子 Agent 任务", request.description, payload),
                payload=payload,
                error="subagent_failed" if result.error else None,
            )

        return _with_db(context, call)


class DelegateManyAgentsTool(Tool):
    definition = ToolDefinition(
        name="delegate_many_agents",
        description="Create multiple subagent workers through the A-layer runtime.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "tasks": {
                        "type": "array",
                        "items": {
                            "type": "object",
                            "properties": {
                                "description": {"type": "string"},
                                "prompt": {"type": "string"},
                                "agent_type": {"type": "string"},
                                "subagent_type": {"type": "string"},
                                "run_in_background": {"type": "boolean"},
                            },
                            "required": ["description", "prompt"],
                            "additionalProperties": False,
                        },
                    },
                    "run_in_background": {"type": "boolean"},
                },
                required=["tasks"],
            )
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=False,
        search_hint="delegate many parallel workers subagents background batch",
        risk_hints=["starts_subagent"],
        aliases=["agents"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        run_error = _require_run_context(context, self.name)
        if run_error:
            return run_error
        tool_use_error = _require_tool_use_id(context, self.name)
        if tool_use_error:
            return tool_use_error
        request = MultiSubagentRequest(
            tasks=[_subagent_request(item) for item in tool_input.get("tasks", [])],
            run_in_background=bool(tool_input.get("run_in_background") or False),
        )

        def call(db: Session) -> ToolResult:
            parent_run, error = _load_parent_run(db, context.run_id or "", self.name)
            if error:
                return error
            result = subagent_runtime.start_many_subagents(
                db,
                parent_run=parent_run,
                tool_call_id=context.tool_use_id or "",
                request=request,
            )
            payload = {"tool_name": self.name, **_dataclass_payload(result)}
            _apply_multi_subagent_result_contract(
                payload,
                tool_name=self.name,
                parent_run_id=context.run_id,
            )
            failed = [item for item in payload["results"] if item.get("error")]
            return _tool_result(
                success=not failed,
                content=_render_many_result(payload),
                payload=payload,
                error="subagent_failed" if failed else None,
            )

        return _with_db(context, call)


class SendSubagentMessageTool(Tool):
    definition = ToolDefinition(
        name="send_subagent_message",
        description="Queue a message for an existing subagent worker.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "subagent_task_id": {"type": "string"},
                    "content": {"type": "string"},
                    "summary": {"type": "string"},
                    "sender": {"type": "string"},
                },
                required=["subagent_task_id", "content"],
            )
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=False,
        search_hint="send message continue worker subagent queue followup",
        aliases=["SendMessage"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        request = SubagentMessageRequest(
            subagent_task_id=str(tool_input["subagent_task_id"]),
            content=str(tool_input["content"]),
            summary=str(tool_input["summary"]) if tool_input.get("summary") is not None else None,
            sender=str(tool_input.get("sender") or "Coordinator"),
        )

        def call(db: Session) -> ToolResult:
            result = subagent_runtime.send_message(db, request=request)
            payload = {"tool_name": self.name, **_dataclass_payload(result)}
            _apply_subagent_result_contract(
                payload,
                tool_name=self.name,
                summary_prefix="已向 worker 排队消息",
                description=request.summary or request.content,
            )
            return _tool_result(
                success=result.error is None,
                content=(
                    f"已向 worker 排队消息：{request.subagent_task_id}，"
                    f"当前状态：{result.status}"
                ),
                payload=payload,
                error="subagent_message_failed" if result.error else None,
            )

        return _with_db(context, call)


class ContinueSubagentTool(Tool):
    definition = ToolDefinition(
        name="continue_subagent",
        description="Ask the A-layer runtime to continue a queued or terminal subagent worker.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"subagent_task_id": {"type": "string"}}, required=["subagent_task_id"])
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=False,
        search_hint="continue worker subagent drain queued messages",
        aliases=["ContinueSubagent"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        task_id = str(tool_input["subagent_task_id"])

        def call(db: Session) -> ToolResult:
            result = subagent_runtime.continue_subagent(db, subagent_task_id=task_id)
            payload = {"tool_name": self.name, **_dataclass_payload(result)}
            _apply_subagent_result_contract(
                payload,
                tool_name=self.name,
                summary_prefix="已请求继续 worker",
                description=task_id,
            )
            return _tool_result(
                success=result.error is None,
                content=f"已请求继续 worker：{task_id}，当前状态：{result.status}",
                payload=payload,
                error="subagent_continue_failed" if result.error else None,
            )

        return _with_db(context, call)


class CancelSubagentTool(Tool):
    definition = ToolDefinition(
        name="cancel_subagent",
        description="Cancel one subagent worker through the A-layer runtime.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"subagent_task_id": {"type": "string"}}, required=["subagent_task_id"])
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=False,
        search_hint="cancel stop worker subagent task",
        risk_hints=["cancels_subagent"],
        aliases=["TaskStop"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        task_id = str(tool_input["subagent_task_id"])

        def call(db: Session) -> ToolResult:
            result = subagent_runtime.cancel_subagent(db, subagent_task_id=task_id)
            payload = {"tool_name": self.name, **_dataclass_payload(result)}
            _apply_subagent_result_contract(
                payload,
                tool_name=self.name,
                summary_prefix="worker 已请求取消",
                description=task_id,
            )
            return _tool_result(
                success=result.error is None,
                content=f"worker 已请求取消：{task_id}，当前状态：{result.status}",
                payload=payload,
                error="subagent_cancel_failed" if result.error else None,
            )

        return _with_db(context, call)


class CancelParentSubagentsTool(Tool):
    definition = ToolDefinition(
        name="cancel_parent_subagents",
        description="Cancel all subagents for a parent run through the A-layer runtime.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"parent_run_id": {"type": "string"}})
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=False,
        search_hint="cancel stop all parent workers subagents",
        risk_hints=["cancels_subagent"],
        aliases=["TaskStopAll"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        parent_run_id = str(tool_input.get("parent_run_id") or context.run_id or "")
        if not parent_run_id:
            return _missing_run_context(self.name)

        def call(db: Session) -> ToolResult:
            results = subagent_runtime.cancel_parent_subagents(db, parent_run_id=parent_run_id)
            payload = {
                "tool_name": self.name,
                "parent_run_id": parent_run_id,
                "results": [_dataclass_payload(result) for result in results],
            }
            for item in payload["results"]:
                _apply_subagent_result_contract(
                    item,
                    tool_name=self.name,
                    summary_prefix="worker 已请求取消",
                    parent_run_id=parent_run_id,
                )
            errored_results = [item for item in payload["results"] if item.get("error")]
            payload["error_count"] = len(errored_results)
            payload["summary"] = f"已请求取消 parent run 的 worker：{len(results)} 个。"
            return _tool_result(
                success=True,
                content=f"已请求取消 parent run 的 worker：{len(results)} 个。",
                payload=payload,
            )

        return _with_db(context, call)


class ListSubagentTasksTool(Tool):
    definition = ToolDefinition(
        name="list_subagent_tasks",
        description="List subagent workers for a parent run.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"parent_run_id": {"type": "string"}})
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="list workers subagents tasks status background",
        aliases=["ListSubagents"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        parent_run_id = str(tool_input.get("parent_run_id") or context.run_id or "")
        if not parent_run_id:
            return _missing_run_context(self.name)

        def call(db: Session) -> ToolResult:
            tasks = subagent_runtime.list_subagent_tasks(db, parent_run_id=parent_run_id)
            payload_tasks = [_dataclass_payload(task) for task in tasks]
            for task in payload_tasks:
                _apply_subagent_task_contract(task, tool_name=self.name)
            lines = [
                f"- {task['subagent_task_id']} [{task['status']}]: {task['description']}"
                for task in payload_tasks
            ]
            payload = {
                "tool_name": self.name,
                "parent_run_id": parent_run_id,
                "count": len(payload_tasks),
                "tasks": payload_tasks,
                "summary": f"列出 parent run 的 worker：{len(payload_tasks)} 个。",
            }
            return _tool_result(
                success=True,
                content="\n".join(lines) if lines else "当前父 run 还没有 worker。",
                payload=payload,
            )

        return _with_db(context, call, commit=False)


class GetSubagentOutputTool(Tool):
    definition = ToolDefinition(
        name="get_subagent_output",
        description="Read the output artifact or result for one subagent worker.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"subagent_task_id": {"type": "string"}}, required=["subagent_task_id"])
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="read output result artifact worker subagent",
        aliases=["SubagentOutput"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        task_id = str(tool_input["subagent_task_id"])

        def call(db: Session) -> ToolResult:
            output = subagent_runtime.get_subagent_output(db, subagent_task_id=task_id)
            payload = {"tool_name": self.name, **_dataclass_payload(output)}
            _apply_subagent_output_contract(payload, tool_name=self.name)
            return _tool_result(
                success=output.error is None,
                content=output.output or output.error or "",
                payload=payload,
                error="subagent_output_failed" if output.error else None,
            )

        return _with_db(context, call, commit=False)


class SnapshotSubagentRuntimeTool(Tool):
    definition = ToolDefinition(
        name="snapshot_subagent_runtime",
        description="Show background subagent runtime capacity and worker status.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"stale_after_seconds": {"type": "integer", "minimum": 1}})
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="background tasks worker capacity snapshot runtime subagents",
        aliases=["background_tasks"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        stale_after_seconds = int(tool_input.get("stale_after_seconds") or 120)

        def call(db: Session) -> ToolResult:
            snapshot = subagent_runtime.snapshot_runtime(
                db,
                stale_after_seconds=stale_after_seconds,
            )
            payload = {"tool_name": self.name, **_dataclass_payload(snapshot)}
            payload["summary"] = (
                "后台 worker 容量："
                f"{payload['available_background_slots']}/"
                f"{payload['max_background_workers']} 可用；"
                f"running={payload['running_count']}，scheduled={payload['scheduled_count']}，"
                f"stale={payload['stale_running_count']}。"
            )
            content = (
                payload["summary"]
            )
            return _tool_result(success=True, content=content, payload=payload)

        return _with_db(context, call, commit=False)


class AggregateSubagentResultsTool(Tool):
    definition = ToolDefinition(
        name="aggregate_subagent_results",
        description="Aggregate worker results for a parent run into structured synthesis input.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"parent_run_id": {"type": "string"}})
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="aggregate synthesize worker results subagent coordinator",
        aliases=["AggregateSubagents"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        parent_run_id = str(tool_input.get("parent_run_id") or context.run_id or "")
        if not parent_run_id:
            return _missing_run_context(self.name)

        def call(db: Session) -> ToolResult:
            parent_run, error = _load_parent_run(db, parent_run_id, self.name)
            if error:
                return error
            aggregate = subagent_runtime.aggregate_results_structured(db, parent_run=parent_run)
            payload = {"tool_name": self.name, **_dataclass_payload(aggregate)}
            for item in payload.get("items", []):
                if isinstance(item, dict):
                    _apply_subagent_task_contract(item, tool_name=self.name)
            payload["summary"] = (
                f"聚合 worker 结果：completed={payload.get('completed_count', 0)}，"
                f"failed={payload.get('failed_count', 0)}，"
                f"running={payload.get('running_count', 0)}。"
            )
            return _tool_result(success=True, content=aggregate.rendered, payload=payload)

        return _with_db(context, call, commit=False)


class GetCoordinatorPhaseStatusTool(Tool):
    definition = ToolDefinition(
        name="get_coordinator_phase_status",
        description="Show coordinator phase status for a parent run.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"parent_run_id": {"type": "string"}})
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="coordinator phase status workers research implementation verification",
        aliases=["CoordinatorPhaseStatus"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        parent_run_id = str(tool_input.get("parent_run_id") or context.run_id or "")
        if not parent_run_id:
            return _missing_run_context(self.name)

        def call(db: Session) -> ToolResult:
            statuses = coordinator_runtime.get_phase_status(db, parent_run_id=parent_run_id)
            payload_statuses = {
                phase: _dataclass_payload(status) for phase, status in statuses.items()
            }
            lines = [
                (
                    f"- {phase}: total={status['total_count']}, "
                    f"completed={status['completed_count']}, running={status['running_count']}, "
                    f"failed={status['failed_count']}, cancelled={status['cancelled_count']}"
                )
                for phase, status in payload_statuses.items()
            ]
            payload = {
                "tool_name": self.name,
                "parent_run_id": parent_run_id,
                "phase_status": payload_statuses,
                "summary": f"查询 coordinator phase 状态：{len(payload_statuses)} 个 phase。",
            }
            return _tool_result(
                success=True,
                content="\n".join(lines) if lines else "当前没有 coordinator phase 状态。",
                payload=payload,
            )

        return _with_db(context, call, commit=False)


class RecommendWorkerContinuationsTool(Tool):
    definition = ToolDefinition(
        name="recommend_worker_continuations",
        description="Recommend continuation actions for failed or cancelled workers.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({"parent_run_id": {"type": "string"}})
        ),
        permission="task",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="coordinator recommend continue failed cancelled workers subagents",
        aliases=["WorkerContinuationRecommendations"],
    )

    def _execute(self, tool_input: dict[str, Any], context: ToolContext) -> ToolResult:
        parent_run_id = str(tool_input.get("parent_run_id") or context.run_id or "")
        if not parent_run_id:
            return _missing_run_context(self.name)

        def call(db: Session) -> ToolResult:
            recommendations = coordinator_runtime.recommend_worker_continuations(
                db,
                parent_run_id=parent_run_id,
            )
            payload_items = [_dataclass_payload(item) for item in recommendations]
            for item in payload_items:
                _apply_subagent_task_contract(item, tool_name=self.name)
            lines = [
                (
                    f"- {item['subagent_task_id']} [{item['status']}]: "
                    f"{item['recommended_action']} - {item['recommended_message']}"
                )
                for item in payload_items
            ]
            payload = {
                "tool_name": self.name,
                "parent_run_id": parent_run_id,
                "count": len(payload_items),
                "recommendations": payload_items,
                "summary": f"生成 worker 恢复建议：{len(payload_items)} 条。",
            }
            return _tool_result(
                success=True,
                content="\n".join(lines) if lines else "当前没有需要恢复建议的 worker。",
                payload=payload,
            )

        return _with_db(context, call, commit=False)


def default_agent_tools() -> list[Tool]:
    return [
        DelegateAgentTool(),
        DelegateManyAgentsTool(),
        SendSubagentMessageTool(),
        ContinueSubagentTool(),
        CancelSubagentTool(),
        CancelParentSubagentsTool(),
        ListSubagentTasksTool(),
        GetSubagentOutputTool(),
        SnapshotSubagentRuntimeTool(),
        AggregateSubagentResultsTool(),
        GetCoordinatorPhaseStatusTool(),
        RecommendWorkerContinuationsTool(),
    ]


def _require_run_context(context: ToolContext, tool_name: str) -> ToolResult | None:
    if context.run_id:
        return None
    return _missing_run_context(tool_name)


def _missing_run_context(tool_name: str) -> ToolResult:
    return ToolResult(
        success=False,
        content=f"{tool_name} 需要在 agent run 上下文中执行。",
        payload={"tool_name": tool_name},
        error="missing_run_context",
    )


def _require_tool_use_id(context: ToolContext, tool_name: str) -> ToolResult | None:
    if context.tool_use_id:
        return None
    return ToolResult(
        success=False,
        content=f"{tool_name} 需要 tool_use_id 以保证幂等。",
        payload={"tool_name": tool_name, "run_id": context.run_id},
        error="missing_tool_use_id",
    )


def _with_db(
    context: ToolContext,
    callback: Callable[[Session], ToolResult],
    *,
    commit: bool = True,
) -> ToolResult:
    if context.db_session is not None:
        return callback(context.db_session)
    with SessionLocal() as db:
        result = callback(db)
        if commit:
            db.commit()
        return result


def _load_parent_run(
    db: Session,
    parent_run_id: str,
    tool_name: str,
) -> tuple[AgentRunTable, None] | tuple[None, ToolResult]:
    parent_run = db.get(AgentRunTable, parent_run_id)
    if parent_run:
        return parent_run, None
    return None, ToolResult(
        success=False,
        content=f"找不到父 run：{parent_run_id}",
        payload={"tool_name": tool_name, "run_id": parent_run_id},
        error="parent_run_not_found",
    )


def _subagent_request(value: dict[str, Any]) -> SubagentRequest:
    agent_type = (
        str(value.get("agent_type") or value.get("subagent_type") or "researcher").strip()
        or "researcher"
    )
    return SubagentRequest(
        description=str(value.get("description") or "").strip(),
        prompt=str(value.get("prompt") or "").strip(),
        agent_type=agent_type,
        run_in_background=bool(value.get("run_in_background") or False),
    )


def _dataclass_payload(value: Any) -> dict[str, Any]:
    raw = asdict(value) if is_dataclass(value) else value
    return _jsonable(raw)


def _jsonable(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, list):
        return [_jsonable(item) for item in value]
    return value


def _apply_multi_subagent_result_contract(
    payload: dict[str, Any],
    *,
    tool_name: str,
    parent_run_id: str | None,
) -> None:
    payload.setdefault("summary", f"批量 worker 状态：{payload.get('status') or 'unknown'}")
    payload.setdefault("parent_run_id", parent_run_id)
    payload.setdefault("result_preview", _preview_text(payload.get("aggregate_result")))
    payload.setdefault("original_chars", len(str(payload.get("aggregate_result") or "")))
    payload.setdefault("content_truncated", False)
    for item in payload.get("results", []):
        if isinstance(item, dict):
            _apply_subagent_result_contract(
                item,
                tool_name=tool_name,
                summary_prefix="worker 结果",
                parent_run_id=parent_run_id,
            )


def _apply_subagent_result_contract(
    payload: dict[str, Any],
    *,
    tool_name: str,
    summary_prefix: str,
    description: str | None = None,
    parent_run_id: str | None = None,
    agent_type: str | None = None,
) -> None:
    status = str(payload.get("status") or "unknown")
    task_id = str(payload.get("subagent_task_id") or "")
    text = str(payload.get("result") or payload.get("aggregate_result") or "")
    output_path = payload.get("output_path")
    summary_target = description or payload.get("description") or task_id or status
    payload.setdefault("summary", f"{summary_prefix}：{summary_target}，状态：{status}")
    payload.setdefault("parent_run_id", parent_run_id)
    payload.setdefault("child_run_id", payload.get("child_run_id"))
    payload.setdefault("subagent_task_id", task_id)
    payload.setdefault("agent_type", agent_type or payload.get("agent_type"))
    payload.setdefault("agent_name", payload.get("agent_name"))
    payload.setdefault("status", status)
    payload.setdefault("stage", payload.get("stage"))
    payload.setdefault("progress_message", payload.get("progress_message"))
    payload.setdefault("output_path", output_path)
    payload.setdefault("result_preview", _preview_text(text))
    payload.setdefault("original_chars", len(text))
    payload.setdefault("content_truncated", len(text) > SUBAGENT_RESULT_PREVIEW_CHARS)
    payload.setdefault("error", payload.get("error"))
    payload.setdefault("tool_name", tool_name)


def _apply_subagent_task_contract(payload: dict[str, Any], *, tool_name: str) -> None:
    text = str(payload.get("result") or payload.get("error") or "")
    status = str(payload.get("status") or "unknown")
    payload.setdefault(
        "summary",
        f"worker {payload.get('subagent_task_id') or ''} 状态：{status}",
    )
    payload.setdefault("child_run_id", payload.get("child_run_id"))
    payload.setdefault("parent_run_id", payload.get("parent_run_id"))
    payload.setdefault("agent_type", payload.get("agent_type"))
    payload.setdefault("agent_name", payload.get("agent_name"))
    payload.setdefault("stage", payload.get("stage"))
    payload.setdefault("progress_message", payload.get("progress_message"))
    payload.setdefault("output_path", payload.get("output_path"))
    payload.setdefault("result_preview", _preview_text(text))
    payload.setdefault("original_chars", len(text))
    payload.setdefault("content_truncated", len(text) > SUBAGENT_RESULT_PREVIEW_CHARS)
    payload.setdefault("error", payload.get("error"))
    payload.setdefault("tool_name", tool_name)


def _apply_subagent_output_contract(payload: dict[str, Any], *, tool_name: str) -> None:
    output = str(payload.get("output") or "")
    payload.setdefault("summary", f"读取 worker 输出：{payload.get('subagent_task_id')}")
    payload.setdefault("result_preview", _preview_text(output))
    payload.setdefault("output_original_chars", len(output))
    payload.setdefault("original_chars", len(output))
    payload.setdefault("content_truncated", len(output) > SUBAGENT_RESULT_PREVIEW_CHARS)
    payload.setdefault("output_path", payload.get("output_path"))
    payload.setdefault("child_run_id", payload.get("child_run_id"))
    payload.setdefault("status", payload.get("status"))
    payload.setdefault("stage", payload.get("stage"))
    payload.setdefault("progress_message", payload.get("progress_message"))
    payload.setdefault("error", payload.get("error"))
    payload.setdefault("tool_name", tool_name)


def _preview_text(value: Any, max_chars: int = SUBAGENT_RESULT_PREVIEW_CHARS) -> str:
    text = str(value or "")
    if len(text) <= max_chars:
        return text
    truncated = text[:max_chars]
    newline = truncated.rfind("\n")
    if newline > max_chars * 0.5:
        return truncated[:newline]
    return truncated


def _tool_result(
    *,
    success: bool,
    content: str,
    payload: dict[str, Any],
    error: str | None = None,
) -> ToolResult:
    return ToolResult(
        success=success,
        content=content,
        raw_content=json.dumps(payload, ensure_ascii=False, indent=2),
        payload=payload,
        error=error,
    )


def _render_subagent_result(prefix: str, description: str, payload: dict[str, Any]) -> str:
    if payload.get("error"):
        return f"{prefix}失败：{description}\n{payload['error']}"
    if payload.get("status") == "running":
        return f"{prefix}已在后台运行：{description}"
    return f"{prefix}已完成：{description}\n\n{payload.get('result') or ''}".strip()


def _render_many_result(payload: dict[str, Any]) -> str:
    lines = [f"批量 worker 状态：{payload['status']}"]
    for item in payload["results"]:
        lines.append(
            f"- {item['subagent_task_id']} [{item['status']}]: "
            f"{item.get('result') or item.get('error') or item.get('progress_message') or ''}"
        )
    if payload.get("aggregate_result"):
        lines.append("")
        lines.append(str(payload["aggregate_result"]))
    return "\n".join(lines).strip()
