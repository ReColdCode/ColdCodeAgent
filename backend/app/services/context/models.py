from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.services.context.tokens import estimate_tokens


@dataclass(frozen=True)
class ContextRound:
    round_id: str
    sequence_start: int
    sequence_end: int
    user_message_ids: list[str] = field(default_factory=list)
    assistant_message_ids: list[str] = field(default_factory=list)
    tool_call_ids: list[str] = field(default_factory=list)
    tool_result_ids: list[str] = field(default_factory=list)
    token_estimate: int = 0


@dataclass(frozen=True)
class ContextSnipResult:
    applied: bool = False
    snipped_rounds: list[str] = field(default_factory=list)
    preserved_rounds: list[str] = field(default_factory=list)
    saved_tokens: int = 0
    boundary_messages: list[str] = field(default_factory=list)
    reasons: dict[str, str] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class MicroCompactResult:
    applied: bool = False
    compacted_tool_result_count: int = 0
    saved_tokens: int = 0
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ContextStrategyState:
    mode: str = "normal"
    trigger_reason: str = "normal"
    raw_token_estimate: int = 0
    after_large_result_storage_tokens: int = 0
    after_snip_tokens: int = 0
    after_microcompact_tokens: int = 0
    before_auto_compact_tokens: int = 0
    after_auto_compact_tokens: int | None = None
    snip_applied: bool = False
    snip_saved_tokens: int = 0
    snip_range_count: int = 0
    microcompact_saved_tokens: int = 0
    reserved_output_tokens: int = 0
    auto_compact_buffer_tokens: int = 0
    auto_compact_threshold: int = 0
    threshold_basis: str = "scaled_dev_window"
    compact_disabled_reason: str | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class WorkingContext:
    recent_messages: list[str] = field(default_factory=list)
    recent_agent_events: list[str] = field(default_factory=list)
    recent_tool_results: list[str] = field(default_factory=list)

    def render(self) -> list[str]:
        sections: list[str] = []
        if self.recent_messages:
            sections.append("最近消息:\n" + "\n".join(self.recent_messages))
        if self.recent_agent_events:
            sections.append("最近 Agent 事件:\n" + "\n".join(self.recent_agent_events))
        if self.recent_tool_results:
            sections.append("最近工具结果:\n" + "\n".join(self.recent_tool_results))
        return sections


@dataclass(frozen=True)
class MemoryContext:
    instruction_memories: list[str] = field(default_factory=list)
    memory_policy: str | None = None
    auto_memory_index: str | None = None
    auto_memory_files: list[str] = field(default_factory=list)
    candidate_memory_files: list[str] = field(default_factory=list)
    injected_memory_files: list[str] = field(default_factory=list)
    project_facts: list[str] = field(default_factory=list)
    architecture_facts: list[str] = field(default_factory=list)
    user_preferences: list[str] = field(default_factory=list)
    feedback_memories: list[str] = field(default_factory=list)
    reference_memories: list[str] = field(default_factory=list)
    session_summaries: list[str] = field(default_factory=list)
    session_memory: str | None = None
    auto_memory_diagnostics: dict[str, Any] = field(default_factory=dict)
    diagnostics: dict[str, Any] = field(default_factory=dict)

    def render(self) -> list[str]:
        sections: list[str] = []
        if self.instruction_memories:
            sections.append(
                "项目/用户指令记忆:\n"
                "以下内容来自长期指令文件，优先级高于普通历史事实，请严格遵守。\n"
                + "\n\n".join(self.instruction_memories)
            )
        if self.memory_policy:
            sections.append(self.memory_policy)
        if self.auto_memory_index:
            sections.append(self.auto_memory_index)
        if self.auto_memory_files:
            sections.append("按需加载的自动记忆文件:\n" + "\n\n".join(self.auto_memory_files))
        if self.user_preferences:
            sections.append("用户偏好:\n" + "\n".join(self.user_preferences))
        if self.feedback_memories:
            sections.append("协作反馈记忆:\n" + "\n".join(self.feedback_memories))
        if self.project_facts:
            sections.append("项目事实:\n" + "\n".join(self.project_facts))
        if self.architecture_facts:
            sections.append("架构知识:\n" + "\n".join(self.architecture_facts))
        if self.reference_memories:
            sections.append("外部资料记忆:\n" + "\n".join(self.reference_memories))
        if self.session_memory:
            sections.append("结构化会话记忆:\n" + self.session_memory)
        if self.session_summaries:
            sections.append("会话摘要:\n" + "\n".join(self.session_summaries))
        return sections


@dataclass(frozen=True)
class AttachmentContext:
    attachments: list[str] = field(default_factory=list)

    def render(self) -> list[str]:
        if not self.attachments:
            return []
        return ["附件:\n" + "\n\n".join(self.attachments)]


@dataclass(frozen=True)
class HandoffContext:
    content: str | None = None

    def render(self) -> list[str]:
        if not self.content:
            return []
        return ["线程交接上下文:\n" + self.content]


@dataclass(frozen=True)
class EnvironmentContext:
    project_id: str | None = None
    project_name: str | None = None
    workspace_root: str | None = None
    git_status: str | None = None
    runtime_config: dict[str, Any] = field(default_factory=dict)

    def render(self) -> list[str]:
        values = {
            "project_id": self.project_id,
            "project_name": self.project_name,
            "workspace_root": self.workspace_root,
            "git_status": self.git_status,
            **{f"config.{key}": value for key, value in self.runtime_config.items()},
        }
        lines = [f"{key}: {value}" for key, value in values.items() if value not in {None, ""}]
        return ["运行环境:\n" + "\n".join(lines)] if lines else []


@dataclass(frozen=True)
class ContextBudget:
    token_budget: int
    recent_message_count: int
    recent_event_count: int = 8
    recent_tool_result_count: int = 4


@dataclass(frozen=True)
class CompactResult:
    summary: str
    recent_context: list[str]
    dropped_ranges: list[str]
    original_token_estimate: int
    compacted_token_estimate: int
    reason: str
    stable_context: list[str] = field(default_factory=list)
    boundary_marker: str = "compact_boundary"
    summary_sections: dict[str, str] = field(default_factory=dict)
    removed_message_count: int = 0
    preserved_message_count: int = 0
    microcompacted_tool_result_count: int = 0
    compaction_mode: str = "legacy"
    continuation_message: str | None = None
    diagnostics: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class AgentContext:
    working_context: WorkingContext
    memory_context: MemoryContext
    environment_context: EnvironmentContext
    attachment_context: AttachmentContext = field(default_factory=AttachmentContext)
    handoff_context: HandoffContext = field(default_factory=HandoffContext)
    budget: ContextBudget = field(default_factory=lambda: ContextBudget(token_budget=0, recent_message_count=1))
    compact_result: CompactResult | None = None
    snip_result: ContextSnipResult = field(default_factory=ContextSnipResult)
    microcompact_result: MicroCompactResult = field(default_factory=MicroCompactResult)
    context_strategy: ContextStrategyState = field(default_factory=ContextStrategyState)

    @property
    def compacted(self) -> bool:
        return self.compact_result is not None

    @property
    def summary(self) -> str | None:
        return self.compact_result.summary if self.compact_result else None

    @property
    def original_token_estimate(self) -> int:
        if self.compact_result:
            return self.compact_result.original_token_estimate
        return self.token_estimate

    @property
    def token_estimate(self) -> int:
        return sum(estimate_tokens(part) for part in self.render_messages())

    def render_messages(self) -> list[str]:
        if self.compact_result:
            return [
                *self.compact_result.stable_context,
                self.compact_result.summary,
                *self.compact_result.recent_context,
            ]
        return [
            *self.environment_context.render(),
            *self.memory_context.render(),
            *self.handoff_context.render(),
            *self.attachment_context.render(),
            *self.working_context.render(),
        ]
