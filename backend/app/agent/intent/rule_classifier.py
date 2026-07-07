from __future__ import annotations

import re

from app.agent.intent.schema import IntentActionMode, IntentCandidate, IntentPhase, IntentSource

SKILL_MARKERS = ("skill", "技能", "discover_skills", "skill_manage")
FUTURE_MARKERS = ("后续", "未来", "以后", "下一阶段", "future")
META_MARKERS = (
    "会不会",
    "是否会",
    "什么情况下",
    "举个",
    "例子",
    "示例",
    "解释",
    "说明",
    "审批",
    "example",
    "explain",
)
TOOL_META_MARKERS = ("write_file", "edit_file", "run_shell_command", "工具", "审批")
MULTI_AGENT_MARKERS = ("多 agent", "多agent", "worker", "子 agent", "子agent", "并发")
WRITE_MARKERS = (
    "写入",
    "写文件",
    "创建文件",
    "创建",
    "新建文件",
    "新建",
    "修改",
    "编辑",
    "改一下",
    "改成",
    "更新文件",
    "删除",
    "write",
    "create file",
    "modify",
    "edit",
    "update file",
    "delete",
)
READ_MARKERS = ("读取", "打开", "查看文件", "readme", "read file", "总结")
SEARCH_MARKERS = ("搜索", "查找", "grep", "寻找", "search", "联网")
SHELL_MARKERS = (
    "终端",
    "命令",
    "运行",
    "shell",
    "bash",
    "powershell",
    "stdout",
    "exit_code",
)
ACTION_MARKERS = (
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
SKILL_MANAGE_MARKERS = (
    "skill_manage",
    "创建 skill",
    "新建 skill",
    "更新 skill",
    "删除 skill",
    "create skill",
    "update skill",
)


class RuleIntentClassifier:
    def classify(self, prompt: str, *, is_handoff_session: bool = False) -> IntentCandidate:
        normalized = prompt.lower()
        target_files = self._extract_paths(prompt)
        requested_tools = self._requested_tools(normalized)

        if is_handoff_session:
            return IntentCandidate(
                phase=IntentPhase.HANDOFF_TAKEOVER,
                action_mode=IntentActionMode.READ_ONLY,
                primary_goal="接手线程交接包，并先验证当前项目状态。",
                confidence=0.9,
                source=IntentSource.RULE,
                reason="session_has_handoff_package",
                evidence=["handoff_session"],
                target_files=target_files,
                requested_tools=requested_tools,
                priority="current_task",
            )

        if self._is_skill_operation(normalized) and not self._has_non_skill_task_action(normalized):
            readonly = self._is_skill_readonly(normalized)
            return IntentCandidate(
                phase=IntentPhase.SKILL_OPERATION,
                action_mode=IntentActionMode.READ_ONLY
                if readonly
                else IntentActionMode.WRITE_WITH_APPROVAL,
                primary_goal="处理 Skill 查询或管理请求。",
                confidence=0.88 if readonly else 0.8,
                source=IntentSource.RULE,
                reason="skill_operation",
                evidence=self._evidence(normalized, SKILL_MARKERS),
                target_files=target_files,
                requested_tools=["discover_skills"]
                if readonly
                else ["discover_skills", "skill_manage"],
                should_call_model=not readonly,
            )

        negative = self._negative_constraints(normalized)
        if negative:
            if self._has_shell_intent(normalized) and self._only_blocks_file_write(negative):
                return IntentCandidate(
                    phase=IntentPhase.SHELL_OPERATION,
                    action_mode=IntentActionMode.SHELL_WITH_APPROVAL,
                    primary_goal="执行终端命令或运行验证，并遵守不创建文件的约束。",
                    confidence=0.88,
                    source=IntentSource.RULE,
                    reason="shell_operation_with_write_scoped_negative",
                    evidence=[
                        *self._evidence(normalized, ("运行", "终端", "命令", "shell", "powershell")),
                        *negative,
                    ],
                    negative_constraints=negative,
                    target_files=target_files,
                    requested_tools=requested_tools or ["run_shell_command"],
                    user_constraints=["不要创建或写入文件"],
                )
            if self._has_future_goal(normalized):
                return IntentCandidate(
                    phase=IntentPhase.FUTURE_GOAL,
                    action_mode=IntentActionMode.NO_TOOL,
                    primary_goal="记录未来目标，当前不执行。",
                    confidence=0.92,
                    source=IntentSource.RULE,
                    reason="future_goal_with_negative_execution",
                    evidence=[*negative, *self._evidence(normalized, FUTURE_MARKERS)],
                    negative_constraints=negative,
                    future_goals=[prompt],
                    target_files=target_files,
                    requested_tools=requested_tools,
                    can_drive_action=False,
                    priority="current_instruction",
                )
            return IntentCandidate(
                phase=IntentPhase.NEGATIVE_INSTRUCTION,
                action_mode=IntentActionMode.NO_TOOL,
                primary_goal="遵守用户当前不要执行工具的约束。",
                confidence=0.9,
                source=IntentSource.RULE,
                reason="explicit_negative_execution",
                evidence=negative,
                negative_constraints=negative,
                target_files=target_files,
                requested_tools=requested_tools,
                can_drive_action=False,
                priority="current_instruction",
                should_call_model=bool(requested_tools),
            )

        if self._is_memory_instruction(normalized) and not self._has_non_skill_task_action(normalized):
            return IntentCandidate(
                phase=IntentPhase.MEMORY_INSTRUCTION,
                action_mode=IntentActionMode.MEMORY_ONLY,
                primary_goal="处理用户记忆范围或记忆偏好。",
                confidence=0.84,
                source=IntentSource.RULE,
                reason="memory_scope_instruction",
                evidence=self._evidence(normalized, ("记住", "记忆", "不要记忆", "只在当前会话")),
                requested_tools=requested_tools,
                should_call_model=True,
                priority="current_instruction",
            )

        if self._is_meta_discussion(normalized) and not self._has_concrete_write_task(
            normalized,
            target_files,
        ):
            return IntentCandidate(
                phase=IntentPhase.META_DISCUSSION,
                action_mode=IntentActionMode.NO_TOOL,
                primary_goal="回答工具、审批或流程相关的元讨论。",
                confidence=0.88,
                source=IntentSource.RULE,
                reason="tool_or_approval_meta_discussion",
                evidence=self._evidence(
                    normalized,
                    ("会不会", "什么情况下", "举个", "审批", "example"),
                ),
                requested_tools=requested_tools,
                can_drive_action=False,
                priority="current_instruction",
            )

        if self._has_multi_agent_intent(normalized):
            return IntentCandidate(
                phase=IntentPhase.MULTI_AGENT_DELEGATION,
                action_mode=IntentActionMode.DELEGATE_WORKER,
                primary_goal="调度子 Agent 或多 Agent 执行任务。",
                confidence=0.78,
                source=IntentSource.RULE,
                reason="multi_agent_delegation",
                evidence=self._evidence(normalized, MULTI_AGENT_MARKERS),
                requested_tools=requested_tools or ["delegate_agent"],
                should_call_model=True,
            )

        if self._has_write_intent(normalized):
            missing_details = not target_files and self._is_vague_edit(normalized)
            return IntentCandidate(
                phase=IntentPhase.CLARIFICATION_NEEDED
                if missing_details
                else IntentPhase.WRITE_OPERATION,
                action_mode=IntentActionMode.ASK_USER
                if missing_details
                else IntentActionMode.WRITE_WITH_APPROVAL,
                primary_goal="执行写入或编辑任务。" if not missing_details else "澄清写入目标。",
                confidence=0.86 if not missing_details else 0.78,
                source=IntentSource.RULE,
                reason="write_operation",
                evidence=self._evidence(
                    normalized,
                    ("写入", "创建", "修改", "编辑", "write", "edit"),
                ),
                target_files=target_files,
                requested_tools=requested_tools or ["write_file"],
                requires_clarification=missing_details,
                clarification_question="请明确要修改哪个文件，以及希望改成什么内容。"
                if missing_details
                else None,
                should_call_model=missing_details,
            )

        if self._has_shell_intent(normalized):
            return IntentCandidate(
                phase=IntentPhase.SHELL_OPERATION,
                action_mode=IntentActionMode.SHELL_WITH_APPROVAL,
                primary_goal="执行终端命令或运行验证。",
                confidence=0.8,
                source=IntentSource.RULE,
                reason="shell_operation",
                evidence=self._evidence(normalized, ("运行", "终端", "命令", "shell")),
                requested_tools=requested_tools or ["run_shell_command"],
                should_call_model=True,
            )

        if self._has_search_intent(normalized):
            return IntentCandidate(
                phase=IntentPhase.SEARCH_OPERATION,
                action_mode=IntentActionMode.READ_ONLY,
                primary_goal="搜索或查找信息。",
                confidence=0.78,
                source=IntentSource.RULE,
                reason="search_operation",
                evidence=self._evidence(normalized, ("搜索", "查找", "grep", "search")),
                target_files=target_files,
                requested_tools=requested_tools or ["web_search"],
                should_call_model=True,
            )

        if self._has_read_intent(normalized) or target_files:
            return IntentCandidate(
                phase=IntentPhase.READ_ONLY_ANALYSIS,
                action_mode=IntentActionMode.READ_ONLY,
                primary_goal="读取项目文件或进行只读分析。",
                confidence=0.82,
                source=IntentSource.RULE,
                reason="read_only_analysis",
                evidence=self._evidence(normalized, ("读取", "查看", "总结", "read")),
                target_files=target_files,
                requested_tools=requested_tools or ["read_file"],
            )

        if self._looks_actionable(normalized):
            return IntentCandidate(
                phase=IntentPhase.IMMEDIATE_ACTION,
                action_mode=IntentActionMode.READ_ONLY,
                primary_goal="执行当前用户请求。",
                confidence=0.62,
                source=IntentSource.RULE,
                reason="actionable_low_confidence",
                evidence=[],
                target_files=target_files,
                requested_tools=requested_tools,
                should_call_model=True,
            )

        return IntentCandidate(
            phase=IntentPhase.NORMAL_CHAT,
            action_mode=IntentActionMode.NO_TOOL,
            primary_goal="普通对话。",
            confidence=0.72,
            source=IntentSource.RULE,
            reason="default_normal_chat",
            evidence=[],
            requested_tools=requested_tools,
            can_drive_action=False,
        )

    @staticmethod
    def _negative_constraints(normalized: str) -> list[str]:
        markers = (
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
        return [marker for marker in markers if marker in normalized]

    @staticmethod
    def _only_blocks_file_write(negative: list[str]) -> bool:
        if not negative:
            return False
        broad_execution_markers = {
            "不要调用",
            "不要执行",
            "别执行",
            "无需执行",
            "do not execute",
            "don't execute",
            "do not call",
        }
        if any(marker in broad_execution_markers for marker in negative):
            return False
        write_scoped_markers = {
            "不要写",
            "不要创建",
            "do not write",
        }
        return all(marker in write_scoped_markers for marker in negative)

    @staticmethod
    def _has_future_goal(normalized: str) -> bool:
        return any(marker in normalized for marker in FUTURE_MARKERS)

    @staticmethod
    def _is_memory_instruction(normalized: str) -> bool:
        return any(marker in normalized for marker in ("记住", "记忆", "不要记忆", "只在当前会话"))

    @staticmethod
    def _is_meta_discussion(normalized: str) -> bool:
        if RuleIntentClassifier._has_concrete_write_task(normalized, []):
            return False
        return any(item in normalized for item in META_MARKERS) and any(
            item in normalized for item in TOOL_META_MARKERS
        )

    @staticmethod
    def _is_skill_operation(normalized: str) -> bool:
        return any(item in normalized for item in SKILL_MARKERS)

    @staticmethod
    def _has_non_skill_task_action(normalized: str) -> bool:
        action_markers = (
            "查看",
            "读取",
            "搜索",
            "查找",
            "运行",
            "验证",
            "测试",
            "构建",
            "npm run",
            "build",
            "read",
            "search",
            "grep",
            "test",
            "list",
        )
        return any(item in normalized for item in action_markers)

    @staticmethod
    def _is_skill_readonly(normalized: str) -> bool:
        readonly = ("查询", "发现", "列出", "查看", "discover", "list", "find")
        if any(item in normalized for item in SKILL_MANAGE_MARKERS):
            return False
        return any(item in normalized for item in readonly)

    @staticmethod
    def _has_write_intent(normalized: str) -> bool:
        return any(item in normalized for item in WRITE_MARKERS)

    @staticmethod
    def _has_concrete_write_task(normalized: str, target_files: list[str]) -> bool:
        if not any(item in normalized for item in WRITE_MARKERS):
            return False
        if target_files:
            return True
        concrete_targets = (
            "文件名",
            "路径",
            "内容是",
            "内容为",
            "内容只包含",
            "内容包含",
            "创建后",
            "写入",
            "桌面",
            "desktop",
            "storage/",
            ".html",
            ".py",
            ".txt",
            ".md",
        )
        return any(item in normalized for item in concrete_targets)

    @staticmethod
    def _has_read_intent(normalized: str) -> bool:
        return any(item in normalized for item in READ_MARKERS)

    @staticmethod
    def _has_search_intent(normalized: str) -> bool:
        return any(item in normalized for item in SEARCH_MARKERS)

    @staticmethod
    def _has_shell_intent(normalized: str) -> bool:
        return any(item in normalized for item in SHELL_MARKERS)

    @staticmethod
    def _has_multi_agent_intent(normalized: str) -> bool:
        return any(item in normalized for item in MULTI_AGENT_MARKERS)

    @staticmethod
    def _is_vague_edit(normalized: str) -> bool:
        edit_markers = ("修改", "编辑", "改", "edit", "modify")
        return any(item in normalized for item in edit_markers) and "." not in normalized

    @staticmethod
    def _looks_actionable(normalized: str) -> bool:
        return any(item in normalized for item in ACTION_MARKERS)

    @staticmethod
    def _requested_tools(normalized: str) -> list[str]:
        tools = (
            "write_file",
            "edit_file",
            "run_shell_command",
            "discover_skills",
            "skill_manage",
            "delegate_agent",
            "web_search",
            "read_file",
            "list_project_files",
        )
        return [tool for tool in tools if tool in normalized]

    @staticmethod
    def _extract_paths(prompt: str) -> list[str]:
        pattern = (
            r"([A-Za-z0-9_.\-/\\]+"
            r"(?:\.md|\.txt|\.py|\.ts|\.tsx|\.js|\.json|\.yml|\.yaml|\.toml|\.html|\.css))"
        )
        return [match.strip("'\"`，,。") for match in re.findall(pattern, prompt)]

    @staticmethod
    def _evidence(normalized: str, markers: tuple[str, ...]) -> list[str]:
        return [marker for marker in markers if marker in normalized]
