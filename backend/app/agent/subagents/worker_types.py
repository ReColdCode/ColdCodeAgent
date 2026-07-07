from __future__ import annotations

from dataclasses import dataclass
from typing import Literal

from app.agent.subagents.models import CoordinatorPhase
from app.services.runtime_services import runtime_services

WorkerType = Literal["researcher", "coder", "tester", "reviewer"]
WorkerConcurrency = Literal["free", "exclusive", "serial"]


@dataclass(frozen=True)
class WorkerTypeSpec:
    agent_type: WorkerType
    phase: CoordinatorPhase
    purpose: str
    concurrency: WorkerConcurrency
    requires_profile: bool = True
    mutates_workspace: bool = False


@dataclass(frozen=True)
class WorkerCapability:
    spec: WorkerTypeSpec
    available: bool
    blocked_reason: str | None = None


class WorkerTypeRouter:
    """A-layer worker routing matrix; C-layer still owns profiles and tool policy."""

    def __init__(self) -> None:
        self._specs: dict[WorkerType, WorkerTypeSpec] = {
            "researcher": WorkerTypeSpec(
                agent_type="researcher",
                phase="research",
                purpose="只读研究代码、定位证据、总结发现。",
                concurrency="free",
                mutates_workspace=False,
            ),
            "coder": WorkerTypeSpec(
                agent_type="coder",
                phase="implementation",
                purpose="根据 Coordinator 规格执行精准代码修改。",
                concurrency="exclusive",
                mutates_workspace=True,
            ),
            "tester": WorkerTypeSpec(
                agent_type="tester",
                phase="verification",
                purpose="运行测试、构建或验证路径并报告证据。",
                concurrency="serial",
                mutates_workspace=False,
            ),
            "reviewer": WorkerTypeSpec(
                agent_type="reviewer",
                phase="verification",
                purpose="只读审查 diff、风险和遗漏。",
                concurrency="free",
                mutates_workspace=False,
            ),
        }

    def spec(self, agent_type: str) -> WorkerTypeSpec | None:
        return self._specs.get(agent_type)  # type: ignore[arg-type]

    def capability(self, agent_type: str) -> WorkerCapability:
        spec = self.spec(agent_type)
        if not spec:
            fallback = WorkerTypeSpec(
                agent_type="researcher",
                phase="research",
                purpose=f"未知 worker 类型：{agent_type}",
                concurrency="serial",
            )
            return WorkerCapability(
                spec=fallback,
                available=False,
                blocked_reason=f"A 层尚未声明 worker 类型：{agent_type}。",
            )
        if not spec.requires_profile:
            return WorkerCapability(spec=spec, available=True)
        if runtime_services.subagent_profiles.get_worker_profile(spec.agent_type):
            return WorkerCapability(spec=spec, available=True)
        return WorkerCapability(
            spec=spec,
            available=False,
            blocked_reason=f"C 层尚未提供 {spec.agent_type} worker profile 和工具白名单。",
        )

    def capabilities(self, agent_types: list[str]) -> dict[str, WorkerCapability]:
        return {agent_type: self.capability(agent_type) for agent_type in agent_types}

    def phase_worker_types(self, phase: CoordinatorPhase) -> list[WorkerType]:
        return [
            spec.agent_type
            for spec in self._specs.values()
            if spec.phase == phase
        ]


worker_type_router = WorkerTypeRouter()
