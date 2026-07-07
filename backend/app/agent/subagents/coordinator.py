from __future__ import annotations

import re
from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.events import append_event
from app.agent.state import AgentEventKind, SubagentTaskStatus
from app.agent.subagents.models import (
    CoordinatorPhasePlan,
    CoordinatorPhaseTask,
    CoordinatorSynthesis,
    MultiSubagentRequest,
    MultiSubagentResult,
    SubagentAggregate,
    SubagentMessageRequest,
    SubagentRequest,
    TeamPlan,
)
from app.agent.subagents.runtime import subagent_runtime
from app.agent.subagents.scheduler import coordinator_worker_scheduler
from app.agent.subagents.worker_types import worker_type_router
from app.db.tables import AgentRunTable, SubagentTaskTable


@dataclass(frozen=True)
class CoordinatorTaskSpec:
    description: str
    prompt: str
    agent_type: str = "researcher"
    mode: str = "spawn"
    target_task_id: str | None = None


@dataclass(frozen=True)
class CoordinatorSchedulePlan:
    objective: str
    tasks: list[CoordinatorTaskSpec]
    synthesis_prompt: str


class CoordinatorPlanner:
    """A-layer coordinator task splitter inspired by Claude Code coordinator mode."""

    def build_phase_plan(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        objective: str,
    ) -> CoordinatorPhasePlan:
        research_plan = self.build_research_plan(db, parent_run=parent_run, objective=objective)
        tasks = [
            CoordinatorPhaseTask(
                phase="research",
                description=task.description,
                prompt=task.prompt,
                agent_type=task.agent_type,
                mode=task.mode,
                target_task_id=task.target_task_id,
            )
            for task in research_plan.tasks
        ]
        phases = ["research", "synthesis"]
        unsupported = self._unsupported_agent_types(["researcher"])

        if self._needs_implementation(objective):
            phases.append("implementation")
            self._append_capability_gated_task(
                tasks,
                unsupported,
                phase="implementation",
                agent_type="coder",
                description="实现：按 Coordinator 规格修改代码",
                prompt=self._implementation_prompt(objective),
            )
        if self._needs_verification(objective):
            phases.append("verification")
            self._append_capability_gated_task(
                tasks,
                unsupported,
                phase="verification",
                agent_type="tester",
                description="验证：运行测试并总结结果",
                prompt=self._verification_prompt(objective),
            )
            self._append_capability_gated_task(
                tasks,
                unsupported,
                phase="verification",
                agent_type="reviewer",
                description="审查：只读检查改动风险和遗漏",
                prompt=self._review_prompt(objective),
            )
        return CoordinatorPhasePlan(
            objective=objective,
            phases=list(dict.fromkeys(phases)),
            tasks=tasks,
            unsupported_agent_types=unsupported,
            synthesis_prompt=research_plan.synthesis_prompt,
        )

    def build_team_plan(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        objective: str,
    ) -> TeamPlan:
        phase_plan = self.build_phase_plan(db, parent_run=parent_run, objective=objective)
        implementation_tasks = [
            task for task in phase_plan.tasks if task.phase == "implementation"
        ]
        verification_tasks = [task for task in phase_plan.tasks if task.phase == "verification"]
        mode = "team" if len(phase_plan.tasks) > 1 else "single_worker"
        risk_level = "medium" if implementation_tasks else "low"
        constraints = [
            "Worker prompt 必须自包含，不能假设能看到父会话完整上下文。",
            "Worker 不允许递归调用 delegate_agent。",
            "写入型 coder 必须独占 workspace 并走审批链路。",
            "tester 按串行策略运行验证任务。",
        ]
        if not implementation_tasks:
            constraints.append("本次 team plan 不包含写入型 worker。")
        success_criteria = [
            "research 阶段给出证据路径和结论。",
            "Coordinator 在进入下一阶段前必须综合已完成 worker 结果。",
        ]
        if implementation_tasks:
            success_criteria.append("coder 仅按 Coordinator 规格做最小必要变更。")
        if verification_tasks:
            success_criteria.append("tester/reviewer 输出验证证据、风险和剩余问题。")
        return TeamPlan(
            objective=objective,
            mode=mode,
            reason=self._team_plan_reason(phase_plan),
            phases=phase_plan.phases,
            tasks=phase_plan.tasks,
            constraints=constraints,
            success_criteria=success_criteria,
            risk_level=risk_level,
            unsupported_agent_types=phase_plan.unsupported_agent_types,
        )

    def build_research_plan(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        objective: str,
    ) -> CoordinatorSchedulePlan:
        existing_tasks = self._list_existing_tasks(db, parent_run.id)
        topics = self._derive_research_topics(objective)
        specs: list[CoordinatorTaskSpec] = []
        for topic in topics:
            if self._find_terminal_worker(existing_tasks, topic):
                continue
            reusable = self._find_reusable_worker(existing_tasks, topic)
            if reusable:
                specs.append(
                    CoordinatorTaskSpec(
                        description=f"继续研究：{topic}",
                        prompt=self._continue_prompt(objective, topic),
                        mode="continue",
                        target_task_id=reusable.id,
                    )
                )
                continue
            specs.append(
                CoordinatorTaskSpec(
                    description=f"研究：{topic}",
                    prompt=self._spawn_prompt(objective, topic),
                    mode="spawn",
                )
            )
        return CoordinatorSchedulePlan(
            objective=objective,
            tasks=specs,
            synthesis_prompt=(
                "综合所有 worker 的发现，输出明确结论、证据路径和下一步建议。"
                f"用户目标：{objective}"
            ),
        )

    def schedule_research(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        tool_call_id: str,
        objective: str,
        run_in_background: bool = True,
    ) -> MultiSubagentResult:
        plan = self.build_research_plan(db, parent_run=parent_run, objective=objective)
        spawned_requests: list[SubagentRequest] = []
        for spec in plan.tasks:
            if spec.mode == "continue" and spec.target_task_id:
                subagent_runtime.send_message(
                    db,
                    request=SubagentMessageRequest(
                        subagent_task_id=spec.target_task_id,
                        content=spec.prompt,
                        summary=spec.description,
                    ),
                )
                subagent_runtime.continue_subagent(db, subagent_task_id=spec.target_task_id)
            else:
                spawned_requests.append(
                    SubagentRequest(
                        description=spec.description,
                        prompt=spec.prompt,
                        agent_type=spec.agent_type,
                        run_in_background=run_in_background,
                    )
                )
        result = subagent_runtime.start_many_subagents(
            db,
            parent_run=parent_run,
            tool_call_id=tool_call_id,
            request=MultiSubagentRequest(
                tasks=spawned_requests,
                run_in_background=run_in_background,
            ),
        )
        if not spawned_requests:
            aggregate = subagent_runtime.aggregate_results(db, parent_run=parent_run)
            return MultiSubagentResult(
                status="running",
                results=[],
                aggregate_result=aggregate,
                active_phase="research",
            )
        return result

    def schedule_objective(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        tool_call_id: str,
        objective: str,
        run_in_background: bool = True,
    ) -> MultiSubagentResult:
        plan = self.build_phase_plan(db, parent_run=parent_run, objective=objective)
        dispatch = coordinator_worker_scheduler.build_dispatch_plan(
            db,
            parent_run=parent_run,
            tasks=plan.tasks,
        )
        spawned_requests: list[SubagentRequest] = []
        for spec in dispatch.ready:
            if spec.mode == "continue" and spec.target_task_id:
                subagent_runtime.send_message(
                    db,
                    request=SubagentMessageRequest(
                        subagent_task_id=spec.target_task_id,
                        content=spec.prompt,
                        summary=spec.description,
                    ),
                )
                subagent_runtime.continue_subagent(db, subagent_task_id=spec.target_task_id)
                continue
            spawned_requests.append(
                SubagentRequest(
                    description=spec.description,
                    prompt=spec.prompt,
                    agent_type=spec.agent_type,
                    run_in_background=run_in_background,
                )
            )
        result = subagent_runtime.start_many_subagents(
            db,
            parent_run=parent_run,
            tool_call_id=tool_call_id,
            request=MultiSubagentRequest(
                tasks=spawned_requests,
                run_in_background=run_in_background,
            ),
        )
        self._append_worker_dispatched_events(
            db,
            parent_run=parent_run,
            result=result,
            active_phase=dispatch.active_phase,
        )
        blocked = {**dispatch.blocked, **plan.unsupported_agent_types}
        result = MultiSubagentResult(
            status=result.status,
            results=result.results,
            aggregate_result=result.aggregate_result,
            deferred_tasks=dispatch.deferred,
            blocked_tasks=blocked,
            active_phase=dispatch.active_phase,
        )
        if blocked or dispatch.deferred:
            unsupported_lines = [
                f"{agent_type}: {reason}"
                for agent_type, reason in sorted(blocked.items())
            ]
            deferred_lines = [
                f"{task_key}: {reason}"
                for task_key, reason in sorted(dispatch.deferred.items())
            ]
            schedule_lines = []
            if unsupported_lines:
                schedule_lines.extend(
                    [
                        "以下阶段已由 A 层规划，但等待 B/C 能力接入：",
                        *[f"- {line}" for line in unsupported_lines],
                    ]
                )
            if deferred_lines:
                schedule_lines.extend(
                    [
                        "以下 worker 已由 A 层延后调度：",
                        *[f"- {line}" for line in deferred_lines],
                    ]
                )
            result = MultiSubagentResult(
                status=result.status,
                results=result.results,
                aggregate_result=(
                    f"{result.aggregate_result}\n\n" + "\n".join(schedule_lines)
                ),
                deferred_tasks=dispatch.deferred,
                blocked_tasks=blocked,
                active_phase=dispatch.active_phase,
            )
        return result

    @staticmethod
    def _append_worker_dispatched_events(
        db: Session,
        *,
        parent_run: AgentRunTable,
        result: MultiSubagentResult,
        active_phase: str | None,
    ) -> None:
        for item in result.results:
            task = db.get(SubagentTaskTable, item.subagent_task_id)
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
                    "phase": active_phase,
                    "status": task.status,
                    "stage": task.stage,
                    "progress_state": "running",
                },
            )

    def aggregate_for_synthesis(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
    ) -> SubagentAggregate:
        return subagent_runtime.aggregate_results_structured(db, parent_run=parent_run)

    def synthesize(
        self,
        db: Session,
        *,
        parent_run: AgentRunTable,
        objective: str,
        blocked_capabilities: dict[str, str] | None = None,
    ) -> CoordinatorSynthesis:
        aggregate = self.aggregate_for_synthesis(db, parent_run=parent_run)
        blocked_capabilities = blocked_capabilities or {}
        if aggregate.failed_count:
            status = "needs_attention"
        elif not aggregate.is_terminal:
            status = "running"
        elif blocked_capabilities:
            status = "blocked_capability"
        elif not aggregate.has_completed_results:
            status = "empty"
        else:
            status = "ready"

        next_actions = self._next_actions_for_synthesis(
            aggregate,
            blocked_capabilities=blocked_capabilities,
        )
        summary = (
            f"已收集 {aggregate.completed_count}/{aggregate.total_count} 个 worker 结果。"
            f"运行中 {aggregate.running_count} 个，失败 {aggregate.failed_count} 个。"
        )
        if blocked_capabilities:
            summary += " 部分后续阶段等待 worker profile 或工具入口接入。"
        worker_routing = self._worker_routing_snapshot(blocked_capabilities)
        rendered = self._render_synthesis(
            objective=objective,
            status=status,
            summary=summary,
            aggregate=aggregate.rendered,
            next_actions=next_actions,
            blocked_capabilities=blocked_capabilities,
            worker_routing=worker_routing,
        )
        return CoordinatorSynthesis(
            objective=objective,
            status=status,
            summary=summary,
            completed_workers=aggregate.completed_count,
            running_workers=aggregate.running_count,
            failed_workers=aggregate.failed_count,
            cancelled_workers=aggregate.cancelled_count,
            next_actions=next_actions,
            blocked_capabilities=blocked_capabilities,
            worker_routing=worker_routing,
            rendered=rendered,
        )

    @staticmethod
    def _list_existing_tasks(db: Session, parent_run_id: str) -> list[SubagentTaskTable]:
        return list(
            db.scalars(
                select(SubagentTaskTable)
                .where(SubagentTaskTable.parent_run_id == parent_run_id)
                .order_by(SubagentTaskTable.created_at)
            )
        )

    @staticmethod
    def _find_reusable_worker(
        tasks: list[SubagentTaskTable],
        topic: str,
    ) -> SubagentTaskTable | None:
        normalized_topic = topic.lower()
        for task in reversed(tasks):
            if task.status in {
                SubagentTaskStatus.COMPLETED.value,
                SubagentTaskStatus.FAILED.value,
                SubagentTaskStatus.CANCELLED.value,
            }:
                continue
            haystack = f"{task.description}\n{task.prompt}".lower()
            if normalized_topic in haystack:
                return task
        return None

    @staticmethod
    def _find_terminal_worker(
        tasks: list[SubagentTaskTable],
        topic: str,
    ) -> SubagentTaskTable | None:
        normalized_topic = topic.lower()
        for task in reversed(tasks):
            if task.status not in {
                SubagentTaskStatus.COMPLETED.value,
                SubagentTaskStatus.FAILED.value,
                SubagentTaskStatus.CANCELLED.value,
            }:
                continue
            haystack = f"{task.description}\n{task.prompt}".lower()
            if normalized_topic in haystack:
                return task
        return None

    @staticmethod
    def _derive_research_topics(objective: str) -> list[str]:
        objective_lower = objective.lower()
        candidates: list[str] = []
        if any(word in objective_lower for word in ("工具", "tool", "tools")):
            candidates.append("工具层结构")
        if any(word in objective_lower for word in ("编排", "agent loop", "loop", "调度")):
            candidates.append("编排层链路")
        if any(word in objective_lower for word in ("上下文", "记忆", "prompt", "提示词")):
            candidates.append("上下文与提示词策略")
        if any(word in objective_lower for word in ("安全", "审批", "权限")):
            candidates.append("安全审批策略")
        if any(word in objective_lower for word in ("测试", "验证", "pytest")):
            candidates.append("测试验证入口")

        explicit_paths = re.findall(
            r"(backend/[A-Za-z0-9_./-]+|frontend/[A-Za-z0-9_./-]+)",
            objective,
        )
        candidates.extend(f"路径 {path}" for path in explicit_paths[:3])
        if not candidates:
            candidates = ["项目结构", "关键实现路径", "风险与下一步"]
        return list(dict.fromkeys(candidates))[:4]

    @staticmethod
    def _needs_implementation(objective: str) -> bool:
        normalized = objective.lower()
        return any(
            word in normalized
            for word in ("实现", "修改", "新增", "接入", "开发", "修复", "implement", "fix")
        )

    @staticmethod
    def _needs_verification(objective: str) -> bool:
        normalized = objective.lower()
        return any(
            word in normalized
            for word in ("测试", "验证", "回归", "pytest", "build", "verification", "test")
        )

    @staticmethod
    def _unsupported_agent_types(agent_types: list[str]) -> dict[str, str]:
        unsupported: dict[str, str] = {}
        for agent_type, capability in worker_type_router.capabilities(agent_types).items():
            if not capability.available:
                unsupported[agent_type] = (
                    capability.blocked_reason or "worker capability unavailable"
                )
        return unsupported

    def _append_capability_gated_task(
        self,
        tasks: list[CoordinatorPhaseTask],
        unsupported: dict[str, str],
        *,
        phase: str,
        agent_type: str,
        description: str,
        prompt: str,
    ) -> None:
        capability = worker_type_router.capability(agent_type)
        if capability.available:
            tasks.append(
                CoordinatorPhaseTask(
                    phase=phase,  # type: ignore[arg-type]
                    description=description,
                    prompt=prompt,
                    agent_type=agent_type,
                )
            )
            return
        reason = capability.blocked_reason or f"{agent_type} worker 暂不可用。"
        unsupported[agent_type] = reason
        tasks.append(
            CoordinatorPhaseTask(
                phase=phase,  # type: ignore[arg-type]
                description=description,
                prompt=prompt,
                agent_type=agent_type,
                mode="blocked",
                blocked_reason=reason,
            )
        )

    @staticmethod
    def _spawn_prompt(objective: str, topic: str) -> str:
        return (
            f"用户目标：{objective}\n"
            f"你的研究主题：{topic}\n"
            "请只读分析相关代码。输出必须包含：发现、证据路径、结论。"
        )

    @staticmethod
    def _continue_prompt(objective: str, topic: str) -> str:
        return (
            f"继续围绕用户目标补充研究：{objective}\n"
            f"继续主题：{topic}\n"
            "请基于已有研究补充遗漏点，输出新增发现和证据路径。"
        )

    @staticmethod
    def _implementation_prompt(objective: str) -> str:
        return (
            f"用户目标：{objective}\n"
            "你是 coder worker。必须只根据 Coordinator 给出的实施规格改动代码，"
            "说明修改文件、关键逻辑和风险。"
        )

    @staticmethod
    def _verification_prompt(objective: str) -> str:
        return (
            f"用户目标：{objective}\n"
            "你是 tester worker。请运行或设计验证路径，输出通过项、失败项、"
            "证据命令和后续风险。"
        )

    @staticmethod
    def _review_prompt(objective: str) -> str:
        return (
            f"用户目标：{objective}\n"
            "你是 reviewer worker。请只读审查实现方案、diff 风险、测试遗漏，"
            "输出风险列表、证据路径和是否建议继续。"
        )

    @staticmethod
    def _next_actions_for_synthesis(
        aggregate: SubagentAggregate,
        *,
        blocked_capabilities: dict[str, str],
    ) -> list[str]:
        actions: list[str] = []
        if aggregate.running_count:
            actions.append("等待运行中的 worker 完成，或通过 task output 查询当前进度。")
        if aggregate.failed_count:
            actions.append("检查失败 worker 的错误输出，决定继续、重试或停止该 worker。")
        if blocked_capabilities:
            actions.append("让 C 层补齐缺失 worker profile，让 B 层补齐对应工具入口。")
        if aggregate.completed_count:
            actions.append("Coordinator 基于已完成 worker 的证据路径整理实施规格。")
        if not actions:
            actions.append("创建 researcher worker 收集证据，再进入综合阶段。")
        return actions

    @staticmethod
    def _render_synthesis(
        *,
        objective: str,
        status: str,
        summary: str,
        aggregate: str,
        next_actions: list[str],
        blocked_capabilities: dict[str, str],
        worker_routing: dict[str, dict[str, str]],
    ) -> str:
        lines = [
            "Coordinator 综合结果",
            f"目标：{objective}",
            f"状态：{status}",
            f"摘要：{summary}",
            "",
            aggregate,
            "",
            "下一步：",
        ]
        lines.extend(f"{index}. {item}" for index, item in enumerate(next_actions, 1))
        if blocked_capabilities:
            lines.extend(["", "等待接入能力："])
            lines.extend(
                f"- {agent_type}: {reason}"
                for agent_type, reason in sorted(blocked_capabilities.items())
            )
        if worker_routing:
            lines.extend(["", "Worker 路由："])
            lines.extend(
                (
                    f"- {agent_type}: phase={item['phase']}, "
                    f"concurrency={item['concurrency']}, purpose={item['purpose']}"
                )
                for agent_type, item in sorted(worker_routing.items())
            )
        return "\n".join(lines)

    @staticmethod
    def _worker_routing_snapshot(agent_types: dict[str, str]) -> dict[str, dict[str, str]]:
        snapshot: dict[str, dict[str, str]] = {}
        for agent_type in agent_types:
            spec = worker_type_router.spec(agent_type)
            if not spec:
                continue
            snapshot[agent_type] = {
                "phase": spec.phase,
                "concurrency": spec.concurrency,
                "purpose": spec.purpose,
                "mutates_workspace": str(spec.mutates_workspace),
            }
        return snapshot

    @staticmethod
    def _team_plan_reason(plan: CoordinatorPhasePlan) -> str:
        if any(task.phase == "implementation" for task in plan.tasks):
            return "任务包含实现或修复意图，需要研究、实施和验证分阶段协作。"
        if len(plan.tasks) > 1:
            return "任务涉及多个研究主题，适合由多个 researcher 并发收集证据。"
        return "任务可以由单个 worker 执行，但仍按 Coordinator/Worker 协议记录。"


coordinator_planner = CoordinatorPlanner()
