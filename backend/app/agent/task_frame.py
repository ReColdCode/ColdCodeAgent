from __future__ import annotations

from dataclasses import dataclass, field

from app.agent.intent.schema import IntentActionMode, IntentFrame
from app.agent.planner_types import ToolObservation


@dataclass(frozen=True)
class TaskFrame:
    phase: str
    summary: str
    allows_tools: bool = True
    allows_write_tools: bool = True
    allowed_tools: set[str] = field(default_factory=set)
    priority: str = "normal"
    reason: str = ""

    def to_payload(self) -> dict[str, object]:
        return {
            "phase": self.phase,
            "summary": self.summary,
            "allows_tools": self.allows_tools,
            "allows_write_tools": self.allows_write_tools,
            "allowed_tools": sorted(self.allowed_tools),
            "priority": self.priority,
            "reason": self.reason,
        }

    def allows_tool(self, tool_name: str) -> bool:
        if not self.allows_tools:
            return False
        if self.allowed_tools and tool_name not in self.allowed_tools:
            return False
        return True

    @classmethod
    def from_intent_frame(cls, intent: IntentFrame) -> TaskFrame:
        no_tool_modes = {
            IntentActionMode.NO_TOOL,
            IntentActionMode.MEMORY_ONLY,
            IntentActionMode.ASK_USER,
        }
        return cls(
            phase=intent.phase.value,
            summary=intent.primary_goal or intent.reason,
            allows_tools=intent.action_mode not in no_tool_modes,
            allows_write_tools=intent.action_mode == IntentActionMode.WRITE_WITH_APPROVAL,
            allowed_tools=set(intent.allowed_tools),
            priority=intent.priority,
            reason=intent.reason,
        )


class TaskFrameClassifier:
    """Classify the user's current turn before A asks planner to execute tools."""

    def classify(self, prompt: str, *, is_handoff_session: bool = False) -> TaskFrame:
        normalized = prompt.lower()
        if is_handoff_session:
            return TaskFrame(
                phase="handoff_takeover",
                summary="交接接手任务，当前交接包优先于历史长期记忆。",
                allows_tools=True,
                allows_write_tools=True,
                priority="current_task",
                reason="session_has_handoff_package",
            )
        if self._is_skill_operation(normalized):
            readonly = self._is_skill_readonly(normalized)
            allowed_tools = (
                {"discover_skills"} if readonly else {"discover_skills", "skill_manage"}
            )
            return TaskFrame(
                phase="skill_operation",
                summary="用户请求 Skill 能力查询或管理。",
                allows_tools=True,
                allows_write_tools=not readonly,
                allowed_tools=allowed_tools,
                priority="current_task",
                reason="skill_operation",
            )
        if self._has_negative_execution(normalized):
            if self._has_future_goal(normalized):
                return TaskFrame(
                    phase="future_goal",
                    summary="用户描述的是未来目标，当前只记录为会话背景，不执行工具。",
                    allows_tools=False,
                    allows_write_tools=False,
                    priority="current_instruction",
                    reason="future_goal_with_negative_execution",
                )
            return TaskFrame(
                phase="negative_instruction",
                summary="用户明确要求当前不要执行工具。",
                allows_tools=False,
                allows_write_tools=False,
                priority="current_instruction",
                reason="explicit_negative_execution",
            )
        if self._is_memory_instruction(normalized):
            return TaskFrame(
                phase="memory_instruction",
                summary="用户在描述记忆范围或记忆偏好，默认不触发工具执行。",
                allows_tools=False,
                allows_write_tools=False,
                priority="current_instruction",
                reason="memory_scope_instruction",
            )
        if self._is_meta_discussion(normalized) and not self._has_concrete_write_task(normalized):
            return TaskFrame(
                phase="meta_discussion",
                summary="用户在讨论工具、审批或流程本身，不应把工具名当成执行请求。",
                allows_tools=False,
                allows_write_tools=False,
                priority="current_instruction",
                reason="tool_or_approval_meta_discussion",
            )
        return TaskFrame(
            phase="immediate_action" if self._looks_actionable(normalized) else "normal_chat",
            summary="当前输入可交给 planner 正常决策。",
            allows_tools=True,
            allows_write_tools=True,
            priority="current_task",
            reason="default",
        )

    @staticmethod
    def summarize_observations(observations: list[ToolObservation]) -> str:
        if not observations:
            return "当前任务已完成。"
        latest = observations[-1]
        content = latest.content.strip() or "工具已返回结果。"
        if len(content) > 1200:
            content = f"{content[:1200]}\n..."
        if latest.success:
            return f"{latest.tool_name} 已完成。\n\n结果摘要：\n{content}"
        return f"{latest.tool_name} 执行失败。\n\n错误摘要：\n{content}"

    @staticmethod
    def _has_negative_execution(normalized: str) -> bool:
        return any(
            marker in normalized
            for marker in (
                "现在不要",
                "不要现在",
                "不要写",
                "不要创建",
                "不要调用",
                "不要执行",
                "别执行",
                "无需执行",
                "不要进入审批",
                "do not execute",
                "don't execute",
                "do not call",
                "do not write",
            )
        )

    @staticmethod
    def _has_future_goal(normalized: str) -> bool:
        return any(
            marker in normalized
            for marker in ("后续", "未来", "以后", "下一阶段", "later", "future")
        )

    @staticmethod
    def _is_memory_instruction(normalized: str) -> bool:
        return any(marker in normalized for marker in ("记住", "记忆", "不要记忆", "只在当前会话"))

    @staticmethod
    def _is_meta_discussion(normalized: str) -> bool:
        meta_markers = (
            "会不会",
            "是否会",
            "什么情况下",
            "举个",
            "例子",
            "示例",
            "解释",
            "说明",
            "审批",
            "工具名",
            "流程",
            "example",
            "explain",
        )
        tool_markers = ("write_file", "edit_file", "run_shell_command", "工具", "审批")
        return any(item in normalized for item in meta_markers) and any(
            item in normalized for item in tool_markers
        )

    @staticmethod
    def _is_skill_operation(normalized: str) -> bool:
        return any(
            item in normalized
            for item in ("skill", "技能", "discover_skills", "skill_manage")
        )

    @staticmethod
    def _is_skill_readonly(normalized: str) -> bool:
        readonly_markers = ("查询", "发现", "列出", "查看", "discover", "list", "find")
        manage_markers = (
            "skill_manage",
            "创建 skill",
            "新建 skill",
            "更新 skill",
            "删除 skill",
            "create skill",
            "update skill",
            "delete skill",
        )
        if any(item in normalized for item in manage_markers):
            return False
        return any(item in normalized for item in readonly_markers)

    @staticmethod
    def _looks_actionable(normalized: str) -> bool:
        return any(
            item in normalized
            for item in (
                "创建",
                "修改",
                "编辑",
                "读取",
                "搜索",
                "运行",
                "验证",
                "实现",
                "create",
                "edit",
                "read",
                "search",
                "run",
            )
        )

    @staticmethod
    def _has_concrete_write_task(normalized: str) -> bool:
        write_markers = (
            "写入",
            "写文件",
            "创建文件",
            "新建文件",
            "修改",
            "编辑",
            "write",
            "create file",
            "edit",
        )
        concrete_targets = ("文件名", "路径", "内容是", "内容为", ".py", ".txt", ".md", "桌面", "desktop")
        return any(item in normalized for item in write_markers) and any(
            item in normalized for item in concrete_targets
        )


task_frame_classifier = TaskFrameClassifier()
