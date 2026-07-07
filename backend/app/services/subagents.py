from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Literal

from app.agent.state import PolicyDecision
from app.services.security.risk import RiskLevel

WorkerPhase = Literal["research", "implementation", "verification"]
WorkerConcurrency = Literal["free", "exclusive", "serial"]


@dataclass(frozen=True)
class WorkerContextPolicy:
    include_parent_summary: bool = True
    include_recent_summary: bool = False
    include_relevant_memory: bool = True
    include_changed_files: bool = False
    include_full_transcript: bool = False
    max_context_chars: int = 16_000
    memory_types: tuple[str, ...] = ()
    memory_purpose: str = "relevant_only"


@dataclass(frozen=True)
class WorkerDelegationPolicy:
    allow_recursive_delegation: bool = False
    allowed_child_agent_types: tuple[str, ...] = ()


@dataclass(frozen=True)
class WorkerContextSection:
    key: str
    title: str
    source_type: str
    content: str
    priority: Literal["required", "supporting", "diagnostic"] = "supporting"

    def as_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(frozen=True)
class WorkerProfile:
    agent_type: str
    name: str
    description: str
    phase: WorkerPhase
    concurrency: WorkerConcurrency
    system_prompt: str
    allowed_tools: tuple[str, ...]
    can_mutate_workspace: bool
    context_policy: WorkerContextPolicy
    delegation_policy: WorkerDelegationPolicy
    safety_constraints: tuple[str, ...] = ()

    def as_dict(self) -> dict[str, object]:
        return {
            "agent_type": self.agent_type,
            "name": self.name,
            "description": self.description,
            "phase": self.phase,
            "concurrency": self.concurrency,
            "system_prompt": self.system_prompt,
            "allowed_tools": list(self.allowed_tools),
            "can_mutate_workspace": self.can_mutate_workspace,
            "context_policy": asdict(self.context_policy),
            "delegation_policy": asdict(self.delegation_policy),
            "max_context_chars": self.context_policy.max_context_chars,
            "safety_constraints": list(self.safety_constraints),
        }


@dataclass(frozen=True)
class DelegationDecision:
    decision: PolicyDecision
    reason: str
    risk_level: RiskLevel = RiskLevel.LOW


@dataclass(frozen=True)
class WorkerRunConfig:
    profile: WorkerProfile
    prompt: str
    messages: list[str]
    allowed_tools: set[str]
    can_mutate_workspace: bool
    context_policy: WorkerContextPolicy
    delegation_policy: WorkerDelegationPolicy
    context_sections: list[WorkerContextSection]
    memory_sections: list[WorkerContextSection]
    constraints: list[str]
    relevant_files: list[str]
    recent_observations: list[str]
    token_budget: int

    def as_dict(self) -> dict[str, object]:
        return {
            "profile": self.profile.as_dict(),
            "prompt": self.prompt,
            "messages": list(self.messages),
            "allowed_tools": sorted(self.allowed_tools),
            "can_mutate_workspace": self.can_mutate_workspace,
            "context_policy": asdict(self.context_policy),
            "delegation_policy": asdict(self.delegation_policy),
            "context_sections": [section.as_dict() for section in self.context_sections],
            "memory_sections": [section.as_dict() for section in self.memory_sections],
            "constraints": list(self.constraints),
            "relevant_files": list(self.relevant_files),
            "recent_observations": list(self.recent_observations),
            "token_budget": self.token_budget,
        }


class SubagentProfileService:
    def __init__(self) -> None:
        readonly_context = WorkerContextPolicy(
            include_parent_summary=True,
            include_relevant_memory=True,
            include_changed_files=False,
            include_full_transcript=False,
            max_context_chars=14_000,
            memory_types=("project", "reference"),
            memory_purpose="只注入与只读研究目标直接相关的项目事实和外部参考。",
        )
        implementation_context = WorkerContextPolicy(
            include_parent_summary=True,
            include_relevant_memory=True,
            include_changed_files=True,
            include_full_transcript=False,
            max_context_chars=18_000,
            memory_types=("feedback", "project"),
            memory_purpose="只注入实现约束、协作偏好和与当前改动范围直接相关的项目事实。",
        )
        verification_context = WorkerContextPolicy(
            include_parent_summary=True,
            include_recent_summary=True,
            include_relevant_memory=True,
            include_changed_files=True,
            include_full_transcript=False,
            max_context_chars=16_000,
            memory_types=("feedback", "project", "reference"),
            memory_purpose="只注入验证偏好、项目测试命令、风险偏好和必要参考。",
        )
        no_recursive_delegation = WorkerDelegationPolicy()
        self._profiles = {
            "researcher": WorkerProfile(
                agent_type="researcher",
                name="研究员",
                description="只读研究代码、定位证据、总结发现。",
                phase="research",
                concurrency="free",
                system_prompt=self._worker_prompt(
                    "researcher",
                    "你只负责只读研究、搜索、阅读和总结。不要修改文件，不要执行写入命令，不要做 Git 修改。你的回答必须包含：发现、证据路径、结论。",
                ),
                allowed_tools=(
                    "list_project_files",
                    "read_file",
                    "grep_project",
                    "glob_files",
                    "tool_search",
                    "tool_search_budget",
                    "tool_search_discovered",
                    "tool_search_delta",
                ),
                can_mutate_workspace=False,
                context_policy=readonly_context,
                delegation_policy=no_recursive_delegation,
                safety_constraints=(
                    "只读研究：禁止修改文件、写入文件、移动文件或执行会改变 workspace 的命令。",
                    "不得运行安装、删除、格式化、迁移、git commit/push/reset/checkout 等写入类命令。",
                    "输出必须给出证据路径和结论，不替 Coordinator 做全局规划。",
                ),
            ),
            "coder": WorkerProfile(
                agent_type="coder",
                name="编码员",
                description="根据 Coordinator 规格执行精准代码修改。",
                phase="implementation",
                concurrency="exclusive",
                system_prompt=self._worker_prompt(
                    "coder",
                    "你只根据 Coordinator 给出的实施规格修改代码。保持最小必要变更，不做大范围重构。完成后说明修改文件、关键逻辑、风险和建议验证方式。",
                ),
                allowed_tools=(
                    "list_project_files",
                    "read_file",
                    "grep_project",
                    "glob_files",
                    "edit_file",
                    "write_file",
                    "run_shell_command",
                ),
                can_mutate_workspace=True,
                context_policy=implementation_context,
                delegation_policy=no_recursive_delegation,
                safety_constraints=(
                    "只做 Coordinator 指定范围内的最小必要修改。",
                    "写文件、编辑文件和可能改变 workspace 的 shell 命令必须走现有审批策略。",
                    "不要启动新的子 Agent，不要扩大重构范围；不确定时报告缺口。",
                ),
            ),
            "tester": WorkerProfile(
                agent_type="tester",
                name="测试员",
                description="运行测试、构建或验证路径并报告证据。",
                phase="verification",
                concurrency="serial",
                system_prompt=self._worker_prompt(
                    "tester",
                    "你负责运行测试、构建、静态检查或设计验证路径。不要修改源码。输出必须包含执行命令、通过项、失败项、关键日志和剩余风险。",
                ),
                allowed_tools=(
                    "list_project_files",
                    "read_file",
                    "grep_project",
                    "glob_files",
                    "run_shell_command",
                ),
                can_mutate_workspace=False,
                context_policy=verification_context,
                delegation_policy=no_recursive_delegation,
                safety_constraints=(
                    "验证 worker 不修改源码，只运行测试、构建、静态检查或读取必要文件。",
                    "测试命令允许；危险 shell、删除、安装、迁移、git 写入类命令必须被拒绝或走审批。",
                    "输出必须包含命令、结果、关键日志和剩余风险。",
                ),
            ),
            "reviewer": WorkerProfile(
                agent_type="reviewer",
                name="审查员",
                description="只读审查实现、diff 风险、测试遗漏和回归风险。",
                phase="verification",
                concurrency="free",
                system_prompt=self._worker_prompt(
                    "reviewer",
                    "你负责只读审查实现方案、diff 风险、测试遗漏和回归风险。优先列问题，按严重程度排序；每个问题必须包含文件路径、证据和影响。",
                ),
                allowed_tools=(
                    "list_project_files",
                    "read_file",
                    "grep_project",
                    "glob_files",
                    "run_shell_command",
                ),
                can_mutate_workspace=False,
                context_policy=verification_context,
                delegation_policy=no_recursive_delegation,
                safety_constraints=(
                    "只读审查：禁止修改文件或执行会改变 workspace 的命令。",
                    "shell 仅用于 git diff/status、只读检查或测试类命令；危险命令必须拒绝或走审批。",
                    "输出 Findings first，按严重程度排序，并给出文件路径和影响。",
                ),
            ),
        }

    def get_worker_profile(self, agent_type: str | None) -> WorkerProfile | None:
        return self._profiles.get((agent_type or "researcher").strip().lower())

    def evaluate_agent_delegation(
        self,
        *,
        agent_type: str | None,
        prompt: str,
    ) -> DelegationDecision:
        profile = self.get_worker_profile(agent_type)
        if not profile:
            return DelegationDecision(
                PolicyDecision.DENY,
                f"未知子 Agent 类型：{agent_type or ''}",
                RiskLevel.MEDIUM,
            )
        if not prompt.strip():
            return DelegationDecision(
                PolicyDecision.DENY,
                "子 Agent 任务 prompt 不能为空。",
                RiskLevel.MEDIUM,
            )
        if not profile.allowed_tools:
            return DelegationDecision(
                PolicyDecision.DENY,
                f"{profile.agent_type} worker 没有配置工具白名单。",
                RiskLevel.MEDIUM,
            )
        blocked_recursive_tools = {"delegate_agent", "write_plan", "update_todo"}
        invalid_tools = sorted(blocked_recursive_tools.intersection(profile.allowed_tools))
        if invalid_tools:
            return DelegationDecision(
                PolicyDecision.DENY,
                (
                    f"{profile.agent_type} worker 工具白名单包含不允许的工具："
                    f"{', '.join(invalid_tools)}。"
                ),
                RiskLevel.HIGH,
            )
        if profile.delegation_policy.allow_recursive_delegation:
            return DelegationDecision(
                PolicyDecision.DENY,
                f"{profile.agent_type} worker 不允许递归委派子 Agent。",
                RiskLevel.HIGH,
            )
        if profile.can_mutate_workspace:
            return DelegationDecision(
                PolicyDecision.ALLOW,
                f"允许创建可修改工作区的 {profile.agent_type} worker。",
                RiskLevel.MEDIUM,
            )
        return DelegationDecision(
            PolicyDecision.ALLOW,
            self._allow_reason(profile),
            RiskLevel.LOW,
        )

    def build_worker_context(
        self,
        *,
        agent_type: str | None,
        prompt: str,
        parent_summary: str = "",
        constraints: list[str] | tuple[str, ...] | None = None,
        relevant_files: list[str] | tuple[str, ...] | None = None,
        recent_observations: list[str] | tuple[str, ...] | None = None,
        memory_sections: list[str | WorkerContextSection | dict[str, object]] | tuple[str | WorkerContextSection | dict[str, object], ...] | None = None,
    ) -> WorkerRunConfig:
        profile = self.get_worker_profile(agent_type)
        if not profile:
            raise ValueError(f"unknown worker profile: {agent_type}")
        merged_constraints = [*profile.safety_constraints, *(constraints or [])]
        relevant_files_list = [item for item in (relevant_files or []) if str(item).strip()]
        recent_observations_list = [
            item for item in (recent_observations or []) if str(item).strip()
        ]
        normalized_memory_sections = self._normalize_memory_sections(
            profile,
            memory_sections or (),
        )
        context_sections = self._build_context_sections(
            profile=profile,
            prompt=prompt,
            parent_summary=parent_summary,
            constraints=merged_constraints,
            relevant_files=relevant_files_list,
            recent_observations=recent_observations_list,
            memory_sections=normalized_memory_sections,
        )
        messages = [
            profile.system_prompt,
            (
                "父 Coordinator 委派给你的任务如下。该任务必须自包含执行，"
                "不要假设你能看到父会话的完整上下文。"
            ),
            self._render_sections(context_sections),
        ]
        if parent_summary and profile.context_policy.include_parent_summary:
            messages.append(f"父 run 摘要：{parent_summary}")
        return WorkerRunConfig(
            profile=profile,
            prompt=prompt,
            messages=messages,
            allowed_tools=set(profile.allowed_tools),
            can_mutate_workspace=profile.can_mutate_workspace,
            context_policy=profile.context_policy,
            delegation_policy=profile.delegation_policy,
            context_sections=context_sections,
            memory_sections=normalized_memory_sections,
            constraints=merged_constraints,
            relevant_files=relevant_files_list,
            recent_observations=recent_observations_list,
            token_budget=profile.context_policy.max_context_chars,
        )

    def list_worker_profiles(self) -> list[dict[str, object]]:
        return [profile.as_dict() for profile in self._profiles.values()]

    @staticmethod
    def _build_context_sections(
        *,
        profile: WorkerProfile,
        prompt: str,
        parent_summary: str,
        constraints: list[str],
        relevant_files: list[str],
        recent_observations: list[str],
        memory_sections: list[WorkerContextSection],
    ) -> list[WorkerContextSection]:
        sections = [
            WorkerContextSection(
                key="worker_task",
                title="Worker 任务",
                source_type="task_spec",
                content=prompt.strip(),
                priority="required",
            ),
            WorkerContextSection(
                key="worker_contract",
                title="Worker 执行契约",
                source_type="worker_profile",
                content=(
                    f"worker_type={profile.agent_type}\n"
                    f"phase={profile.phase}\n"
                    f"concurrency={profile.concurrency}\n"
                    f"can_mutate_workspace={str(profile.can_mutate_workspace).lower()}\n"
                    f"allowed_tools={', '.join(profile.allowed_tools)}\n"
                    "recursive_delegation=false\n"
                    "full_parent_transcript=false"
                ),
                priority="required",
            ),
            WorkerContextSection(
                key="worker_constraints",
                title="Worker 安全约束",
                source_type="safety_policy",
                content="\n".join(f"- {item}" for item in constraints),
                priority="required",
            ),
        ]
        if parent_summary and profile.context_policy.include_parent_summary:
            sections.append(
                WorkerContextSection(
                    key="parent_summary",
                    title="父任务摘要",
                    source_type="parent_summary",
                    content=parent_summary,
                    priority="supporting",
                )
            )
        if relevant_files and profile.context_policy.include_changed_files:
            sections.append(
                WorkerContextSection(
                    key="relevant_files",
                    title="相关文件",
                    source_type="task_files",
                    content="\n".join(f"- {item}" for item in relevant_files),
                    priority="supporting",
                )
            )
        if recent_observations and profile.context_policy.include_recent_summary:
            sections.append(
                WorkerContextSection(
                    key="recent_observations",
                    title="最近观察结果",
                    source_type="recent_observations",
                    content="\n".join(f"- {item}" for item in recent_observations),
                    priority="supporting",
                )
            )
        sections.extend(memory_sections)
        return sections

    @classmethod
    def _normalize_memory_sections(
        cls,
        profile: WorkerProfile,
        memory_sections: list[str | WorkerContextSection | dict[str, object]] | tuple[str | WorkerContextSection | dict[str, object], ...],
    ) -> list[WorkerContextSection]:
        if not profile.context_policy.include_relevant_memory:
            return []
        normalized: list[WorkerContextSection] = []
        for index, item in enumerate(memory_sections):
            if isinstance(item, WorkerContextSection):
                normalized.append(item)
                continue
            if isinstance(item, dict):
                content = str(item.get("content") or item.get("summary") or "").strip()
                if not content:
                    continue
                memory_type = str(item.get("type") or item.get("memory_type") or "").strip()
                if (
                    memory_type
                    and profile.context_policy.memory_types
                    and memory_type not in profile.context_policy.memory_types
                ):
                    continue
                normalized.append(
                    WorkerContextSection(
                        key=str(item.get("key") or f"worker_memory_{index + 1}"),
                        title=str(item.get("title") or "Worker 相关记忆"),
                        source_type=str(item.get("source_type") or "worker_memory"),
                        content=content,
                        priority="supporting",
                    )
                )
                continue
            content = str(item).strip()
            if not content:
                continue
            normalized.append(
                WorkerContextSection(
                    key=f"worker_memory_{index + 1}",
                    title="Worker 相关记忆",
                    source_type="worker_memory",
                    content=content,
                    priority="supporting",
                )
            )
        return normalized

    @staticmethod
    def _render_sections(sections: list[WorkerContextSection]) -> str:
        rendered: list[str] = []
        for section in sections:
            if not section.content.strip():
                continue
            rendered.append(f"## {section.title}\n{section.content.strip()}")
        return "\n\n".join(rendered)

    @staticmethod
    def _worker_prompt(agent_type: str, role_instruction: str) -> str:
        return (
            f"你是 CodeAgent 的 {agent_type} worker，不是 Coordinator。"
            "你只完成父 Coordinator 委派给你的自包含任务，不重新规划全局目标。"
            "不要创建新的子 Agent，不要调用 delegate_agent，不要假设你能看到父会话的完整上下文。"
            "工具使用必须遵守当前 worker profile 的工具白名单。"
            "输出要给 Coordinator 可直接使用的结果，不写空泛过程。"
            "如果任务信息不足，明确说明缺口和需要 Coordinator 补充的内容。"
            f"{role_instruction}"
        )

    @staticmethod
    def _allow_reason(profile: WorkerProfile) -> str:
        if profile.agent_type == "researcher":
            return "允许创建只读研究 worker。"
        if profile.agent_type == "tester":
            return "允许创建验证 worker。"
        if profile.agent_type == "reviewer":
            return "允许创建只读审查 worker。"
        return f"允许创建 {profile.agent_type} worker。"
