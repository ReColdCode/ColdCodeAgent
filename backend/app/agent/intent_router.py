from __future__ import annotations

import re
import shlex
from dataclasses import dataclass
from pathlib import PurePath, PureWindowsPath

from app.agent.intent.schema import IntentActionMode, IntentFrame
from app.agent.planner_types import PlannerStep, ToolCallRequest, ToolObservation
from app.agent.state import PlannerActionKind
from app.agent.task_frame import TaskFrame, TaskFrameClassifier

WRITE_TOOLS = {"write_file", "edit_file", "propose_file_edit"}
SHELL_TOOL = "run_shell_command"
WEB_SEARCH_TOOL = "web_search"


@dataclass(frozen=True)
class WriteIntent:
    operation: str
    path: str | None
    content: str | None
    old_string: str | None = None
    new_string: str | None = None
    confidence: str = "low"
    needs_clarification: bool = False
    clarification: str | None = None


@dataclass(frozen=True)
class IntentRoute:
    kind: str
    write: WriteIntent | None = None
    confidence: str = "medium"


class IntentRouter:
    """A-layer intent router for safety-sensitive planner decisions.

    Claude Code keeps the model in charge of producing tool_use, but tool use is
    not blindly executed: every tool has schema/permission metadata and is routed
    through canUseTool. This router gives CodeAgent the same shape for the MVP:
    model action remains primary, while safety-sensitive write intents are made
    explicit before A hands control to the tool/security pipeline.
    """

    def route(self, prompt: str) -> IntentRoute:
        normalized = prompt.lower()
        if self._is_meta_or_hypothetical_write_prompt(normalized) and not (
            self._has_write_intent(normalized) and self._has_concrete_write_target(normalized)
        ):
            return IntentRoute("chat", confidence="high")
        if self._has_write_intent(normalized):
            return IntentRoute("write", self.parse_write_intent(prompt), confidence="high")
        if any(keyword in normalized for keyword in ("搜索", "查找", "grep", "寻找", "search")):
            return IntentRoute("search", confidence="medium")
        read_keywords = ("读取", "打开", "查看文件", "readme", "read file")
        if any(keyword in normalized for keyword in read_keywords):
            return IntentRoute("read", confidence="medium")
        shell_keywords = ("终端", "命令", "运行", "shell", "bash", "powershell")
        if any(keyword in normalized for keyword in shell_keywords):
            return IntentRoute("shell", confidence="medium")
        if any(keyword in normalized for keyword in ("多 agent", "多agent", "worker", "子 agent")):
            return IntentRoute("multi_agent", confidence="medium")
        return IntentRoute("chat", confidence="low")

    def reconcile_action(
        self,
        prompt: str,
        *,
        action: PlannerStep,
        observations: list[ToolObservation],
        agent_role: str,
        task_frame: TaskFrame | None = None,
        intent_frame: IntentFrame | None = None,
    ) -> PlannerStep:
        successful_write_action = self._reconcile_successful_write(prompt, action, observations)
        if successful_write_action is not None:
            return successful_write_action

        if intent_frame is not None:
            intent_action = self._reconcile_intent_frame(intent_frame, action, observations)
            if intent_action is not None:
                return intent_action
        task_frame = task_frame or TaskFrameClassifier().classify(prompt)
        framed_action = self._reconcile_task_frame(task_frame, action, observations)
        if framed_action is not None:
            return framed_action

        route = self.route(prompt)
        search_failure = self._web_search_endpoint_failure(observations)
        if search_failure is not None:
            return search_failure

        if route.kind != "write" or route.write is None:
            return action
        if action.kind == PlannerActionKind.TOOL:
            rewritten_shell_action = self._rewrite_shell_file_write_action(action, route.write)
            if rewritten_shell_action is not None:
                return rewritten_shell_action
            if not task_frame.allows_write_tools and self.action_has_write_tool(action):
                return PlannerStep(
                    kind=PlannerActionKind.DONE,
                    content=task_frame.summary,
                )
            return action
        if route.write.needs_clarification:
            return PlannerStep(
                kind=PlannerActionKind.REPLY,
                content=route.write.clarification or "请补充要写入的文件路径和内容。",
            )
        tool_call = self._write_tool_call(route.write)
        if tool_call is None:
            return action
        return PlannerStep(
            kind=PlannerActionKind.TOOL,
            content="检测到这是写入类任务，我会先生成写入工具调用并进入审批。",
            tool_calls=[tool_call],
            plan=["识别写入意图", "生成写入工具调用", "等待用户审批", "审批通过后应用修改"],
        )

    def _reconcile_successful_write(
        self,
        prompt: str,
        action: PlannerStep,
        observations: list[ToolObservation],
    ) -> PlannerStep | None:
        successful_write = self._successful_write_observation(observations)
        if successful_write is None:
            return None
        needs_verification = self._needs_verification_after_write(prompt, action)
        if needs_verification and not self._has_shell_observation(observations):
            verification_call = self._verification_tool_call(successful_write)
            if verification_call is not None:
                return PlannerStep(
                    kind=PlannerActionKind.TOOL,
                    content="写入已经完成，我会继续运行只读验证命令确认结果。",
                    tool_calls=[verification_call],
                    plan=["确认写入结果", "运行验证命令", "根据输出给出最终结论"],
                )
        if shell_observation := self._latest_shell_observation(observations):
            return PlannerStep(
                kind=PlannerActionKind.DONE,
                content=self._render_write_verified_summary(shell_observation, successful_write),
            )
        return PlannerStep(
            kind=PlannerActionKind.DONE,
            content=self._render_write_success_summary(successful_write),
        )

    @staticmethod
    def action_policy_block(action: PlannerStep) -> dict[str, object] | None:
        value = getattr(action, "intent_policy_block", None)
        return value if isinstance(value, dict) else None

    def parse_write_intent(self, prompt: str) -> WriteIntent:
        path = self._extract_path(prompt)
        content = self._extract_content(prompt)
        operation = self._operation(prompt)
        if operation in {"create", "write"}:
            if not content:
                content = prompt
            if not path:
                path = "storage/agent-write-preview.txt"
            return WriteIntent(
                operation=operation,
                path=path,
                content=content,
                confidence="high" if path and content else "medium",
            )
        if operation == "edit":
            if not path:
                return WriteIntent(
                    operation=operation,
                    path=None,
                    content=None,
                    confidence="low",
                    needs_clarification=True,
                    clarification="请明确要修改哪个文件，以及希望改成什么内容。",
                )
            if content:
                return WriteIntent(
                    operation="write",
                    path=path,
                    content=content,
                    confidence="medium",
                )
            return WriteIntent(
                operation=operation,
                path=path,
                content=None,
                confidence="low",
                needs_clarification=True,
                clarification=f"请补充要对 {path} 做的具体修改内容。",
            )
        return WriteIntent(
            operation=operation,
            path=path,
            content=content,
            confidence="low",
            needs_clarification=True,
            clarification="当前暂不直接执行删除类操作。请明确目标和期望结果后再继续。",
        )

    @staticmethod
    def action_has_write_tool(action: PlannerStep) -> bool:
        return any(call.name in WRITE_TOOLS for call in action.tool_calls)

    @staticmethod
    def _reconcile_intent_frame(
        intent_frame: IntentFrame,
        action: PlannerStep,
        observations: list[ToolObservation],
    ) -> PlannerStep | None:
        if intent_frame.requires_clarification:
            return PlannerStep(
                kind=PlannerActionKind.REPLY,
                content=intent_frame.clarification_question or "请补充当前任务的具体目标。",
            )
        if observations and intent_frame.action_mode == IntentActionMode.READ_ONLY:
            return PlannerStep(
                kind=PlannerActionKind.DONE,
                content=TaskFrameClassifier.summarize_observations(observations),
            )
        no_tool_modes = {
            IntentActionMode.NO_TOOL,
            IntentActionMode.MEMORY_ONLY,
            IntentActionMode.ASK_USER,
        }
        if intent_frame.action_mode in no_tool_modes:
            if action.kind in {PlannerActionKind.REPLY, PlannerActionKind.DONE}:
                return action
            return IntentRouter._blocked_action(
                intent_frame,
                action,
                "当前意图阶段不允许工具调用。",
            )
        if (
            intent_frame.action_mode == IntentActionMode.SHELL_WITH_APPROVAL
            and observations
        ):
            shell_observation = IntentRouter._latest_shell_observation(observations)
            if shell_observation is not None and (
                action.kind != PlannerActionKind.TOOL
                or not action.tool_calls
                or IntentRouter.action_has_write_tool(action)
            ):
                return PlannerStep(
                    kind=PlannerActionKind.DONE,
                    content=IntentRouter._render_shell_result_summary(shell_observation),
                )
        if action.kind != PlannerActionKind.TOOL:
            return None
        blocked_tools = [
            call.name for call in action.tool_calls if not intent_frame.allows_tool(call.name)
        ]
        if blocked_tools:
            return IntentRouter._blocked_action(
                intent_frame,
                action,
                f"工具不在当前意图允许范围内：{', '.join(blocked_tools)}。",
                blocked_tools=blocked_tools,
            )
        if (
            intent_frame.action_mode != IntentActionMode.WRITE_WITH_APPROVAL
            and IntentRouter.action_has_write_tool(action)
        ):
            return IntentRouter._blocked_action(
                intent_frame,
                action,
                "当前意图阶段不允许写入工具调用。",
            )
        return None

    @staticmethod
    def _blocked_action(
        intent_frame: IntentFrame,
        action: PlannerStep,
        reason: str,
        *,
        blocked_tools: list[str] | None = None,
    ) -> PlannerStep:
        blocked = PlannerStep(
            kind=PlannerActionKind.DONE,
            content=f"{intent_frame.primary_goal or intent_frame.reason}\n\n已阻止：{reason}",
        )
        object.__setattr__(
            blocked,
            "intent_policy_block",
            {
                "intent_id": intent_frame.intent_id,
                "phase": intent_frame.phase.value,
                "action_mode": intent_frame.action_mode.value,
                "reason": reason,
                "blocked_tools": blocked_tools or [call.name for call in action.tool_calls],
                "allowed_tools": intent_frame.allowed_tools,
            },
        )
        return blocked

    @staticmethod
    def _reconcile_task_frame(
        task_frame: TaskFrame,
        action: PlannerStep,
        observations: list[ToolObservation],
    ) -> PlannerStep | None:
        if observations and task_frame.phase == "skill_operation":
            return PlannerStep(
                kind=PlannerActionKind.DONE,
                content=TaskFrameClassifier.summarize_observations(observations),
            )
        if task_frame.phase in {"future_goal", "negative_instruction", "meta_discussion"}:
            if action.kind in {PlannerActionKind.REPLY, PlannerActionKind.DONE}:
                return action
            if not observations:
                return PlannerStep(kind=PlannerActionKind.DONE, content=task_frame.summary)
            return PlannerStep(
                kind=PlannerActionKind.DONE,
                content=TaskFrameClassifier.summarize_observations(observations),
            )
        if action.kind == PlannerActionKind.TOOL:
            blocked_tools = [
                call.name for call in action.tool_calls if not task_frame.allows_tool(call.name)
            ]
            if blocked_tools:
                return PlannerStep(
                    kind=PlannerActionKind.DONE,
                    content=(
                        f"{task_frame.summary}\n\n已阻止不符合当前任务阶段的工具调用："
                        f"{', '.join(blocked_tools)}。"
                    ),
                )
            if not task_frame.allows_write_tools and IntentRouter.action_has_write_tool(action):
                return PlannerStep(
                    kind=PlannerActionKind.DONE,
                    content=f"{task_frame.summary}\n\n当前任务阶段不允许写入工具调用。",
                )
        return None

    @staticmethod
    def _has_successful_write_observation(observations: list[ToolObservation]) -> bool:
        return any(item.success and item.tool_name in WRITE_TOOLS for item in observations)

    @staticmethod
    def _successful_write_observation(
        observations: list[ToolObservation],
    ) -> ToolObservation | None:
        for item in reversed(observations):
            if item.success and item.tool_name in WRITE_TOOLS:
                return item
        return None

    @staticmethod
    def _has_shell_observation(observations: list[ToolObservation]) -> bool:
        return any(item.tool_name == SHELL_TOOL for item in observations)

    @staticmethod
    def _latest_shell_observation(
        observations: list[ToolObservation],
    ) -> ToolObservation | None:
        for item in reversed(observations):
            if item.tool_name == SHELL_TOOL:
                return item
        return None

    @staticmethod
    def _needs_verification_after_write(prompt: str, action: PlannerStep) -> bool:
        combined = " ".join(
            [
                prompt,
                action.content,
                " ".join(action.plan),
            ]
        ).lower()
        return any(
            keyword in combined
            for keyword in (
                "运行",
                "执行",
                "验证",
                "测试",
                "检查输出",
                "stdout",
                "stderr",
                "exit_code",
                "run",
                "execute",
                "verify",
                "test",
            )
        )

    @staticmethod
    def _verification_tool_call(write_observation: ToolObservation) -> ToolCallRequest | None:
        path = str(write_observation.tool_input.get("path") or "").strip()
        if not path:
            return None
        normalized_path = path.replace("\\", "/")
        quoted_path = IntentRouter._quote_shell_path(path)
        if normalized_path.endswith(".py"):
            command = f"python {quoted_path}"
        elif normalized_path.endswith((".js", ".mjs", ".cjs")):
            command = f"node {quoted_path}"
        else:
            return None
        return ToolCallRequest.create(SHELL_TOOL, {"command": command, "shell": "cmd"})

    @staticmethod
    def _quote_shell_path(path: str) -> str:
        escaped = path.replace('"', '\\"')
        if any(char.isspace() for char in escaped):
            return f'"{escaped}"'
        return escaped

    @staticmethod
    def _render_write_verified_summary(
        shell_observation: ToolObservation,
        write_observation: ToolObservation | None = None,
    ) -> str:
        status = "通过" if shell_observation.success else "失败"
        content = shell_observation.content.strip()
        if len(content) > 1200:
            content = f"{content[:1200]}\n..."
        write_summary = "写入工具已经成功执行"
        if write_observation is not None:
            write_summary = IntentRouter._render_write_success_summary(write_observation).rstrip("。")
        if content:
            return f"{write_summary}，随后运行验证命令{status}。\n\n验证输出：\n{content}"
        return f"{write_summary}，随后运行验证命令{status}。"

    @staticmethod
    def _render_shell_result_summary(shell_observation: ToolObservation) -> str:
        status = "成功" if shell_observation.success else "失败"
        content = shell_observation.content.strip()
        if len(content) > 1200:
            content = f"{content[:1200]}\n..."
        if content:
            return f"命令已执行{status}，未检测到用户要求保存文件，因此不再额外写入文件。\n\n命令输出：\n{content}"
        return f"命令已执行{status}，未检测到用户要求保存文件，因此不再额外写入文件。"

    @staticmethod
    def _render_write_success_summary(write_observation: ToolObservation) -> str:
        path = IntentRouter._write_observation_path(write_observation)
        if path:
            return f"文件已成功写入：{path}。本轮写入任务已完成。"
        return "写入工具已经成功执行，本轮文件修改任务已完成。"

    @staticmethod
    def _write_observation_path(write_observation: ToolObservation) -> str:
        for key in ("path", "file_path", "target_path", "relative_path"):
            value = str(write_observation.tool_input.get(key) or "").strip()
            if value:
                return value
        content = write_observation.content.strip()
        match = re.search(
            r"(?i)(?:file\s+(?:create|write|edit|update)\s+applied|target_path|path)"
            r"\s*[:=]\s*(?P<path>[^\r\n]+)",
            content,
        )
        if match:
            return match.group("path").strip().strip("`'\"")
        return ""

    @staticmethod
    def _web_search_endpoint_failure(
        observations: list[ToolObservation],
    ) -> PlannerStep | None:
        for item in reversed(observations):
            if (
                item.tool_name == WEB_SEARCH_TOOL
                and not item.success
                and any(
                    marker in item.content
                    for marker in (
                        "search_endpoint_not_configured",
                        "tavily_api_key_not_configured",
                        "missing_env",
                        "configured': False",
                        '"configured": false',
                    )
                )
            ):
                if "tavily_api_key_not_configured" in item.content:
                    env_name = "CODEAGENT_TAVILY_API_KEY"
                    detail = "Tavily API key 未配置"
                else:
                    env_name = "CODEAGENT_WEB_SEARCH_ENDPOINT"
                    detail = "搜索端点未配置"
                return PlannerStep(
                    kind=PlannerActionKind.DONE,
                    content=(
                        f"已尝试调用联网搜索工具，但当前后端{detail}，"
                        f"所以无法完成实时搜索。请配置 {env_name} 后重试；"
                        "我也可以基于当前项目上下文继续分析。"
                    ),
                )
        return None

    @staticmethod
    def _write_tool_call(intent: WriteIntent) -> ToolCallRequest | None:
        if not intent.path:
            return None
        if intent.old_string is not None and intent.new_string is not None:
            return ToolCallRequest.create(
                "edit_file",
                {
                    "path": intent.path,
                    "old_string": intent.old_string,
                    "new_string": intent.new_string,
                },
            )
        if intent.content is None:
            return None
        return ToolCallRequest.create(
            "write_file",
            {
                "path": intent.path,
                "content": intent.content,
                "intent": intent.operation,
            },
        )

    @staticmethod
    def _rewrite_shell_file_write_action(
        action: PlannerStep,
        write_intent: WriteIntent,
    ) -> PlannerStep | None:
        if len(action.tool_calls) != 1:
            return None
        call = action.tool_calls[0]
        if call.name != SHELL_TOOL:
            return None
        parsed = IntentRouter._parse_shell_text_write(call.input)
        if parsed is None:
            return None
        path, content = parsed
        if not IntentRouter._is_workspace_relative_file_path(path):
            return None
        content = content if content is not None else write_intent.content
        if content is None:
            return None
        return PlannerStep(
            kind=PlannerActionKind.TOOL,
            content="检测到这是普通文本写入任务，已改用 write_file 以便生成标准 diff 审批。",
            tool_calls=[
                ToolCallRequest.create(
                    "write_file",
                    {
                        "path": path,
                        "content": content,
                        "intent": write_intent.operation,
                    },
                )
            ],
            plan=["识别 shell 写文件意图", "改用 write_file", "等待用户审批", "写入文件"],
        )

    @staticmethod
    def _parse_shell_text_write(tool_input: dict[str, object]) -> tuple[str, str | None] | None:
        command = str(tool_input.get("command") or "").strip()
        if not command:
            return None
        powershell = IntentRouter._parse_powershell_text_write(command)
        if powershell is not None:
            return powershell
        redirection = IntentRouter._parse_echo_redirection(command)
        if redirection is not None:
            return redirection
        return None

    @staticmethod
    def _parse_powershell_text_write(command: str) -> tuple[str, str | None] | None:
        pattern = re.compile(
            r"(?is)(?:set-content|out-file)"
            r"(?:\s+-path)?\s+(?P<path>'[^']+'|\"[^\"]+\"|[^\s|;]+)"
            r".*?(?:\s+-value|\s+-inputobject)\s+"
            r"(?P<content>'[^']*'|\"[^\"]*\"|[^\r\n;|]+)"
        )
        match = pattern.search(command)
        if match:
            return (
                IntentRouter._strip_shell_quotes(match.group("path")),
                IntentRouter._strip_shell_quotes(match.group("content")),
            )
        new_item = re.compile(
            r"(?is)new-item.*?(?:\s+-path)\s+(?P<path>'[^']+'|\"[^\"]+\"|[^\s|;]+)"
            r".*?(?:\s+-value)\s+(?P<content>'[^']*'|\"[^\"]*\"|[^\r\n;|]+)"
        ).search(command)
        if new_item:
            return (
                IntentRouter._strip_shell_quotes(new_item.group("path")),
                IntentRouter._strip_shell_quotes(new_item.group("content")),
            )
        return None

    @staticmethod
    def _parse_echo_redirection(command: str) -> tuple[str, str | None] | None:
        match = re.search(r"(?is)^\s*echo\s+(.+?)\s*(?:>|>>)\s*(.+?)\s*$", command)
        if not match:
            return None
        content = match.group(1).strip()
        path = match.group(2).strip()
        return IntentRouter._strip_shell_quotes(path), IntentRouter._strip_shell_quotes(content)

    @staticmethod
    def _strip_shell_quotes(value: str) -> str:
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            return value[1:-1]
        try:
            parts = shlex.split(value, posix=False)
        except ValueError:
            return value
        if len(parts) == 1:
            return parts[0].strip("'\"")
        return value

    @staticmethod
    def _is_workspace_relative_file_path(path: str) -> bool:
        normalized = path.strip().replace("\\", "/")
        if not normalized or normalized.startswith(("~", "/", "$")):
            return False
        if PureWindowsPath(path).is_absolute() or PurePath(normalized).is_absolute():
            return False
        lowered = normalized.lower()
        if lowered.startswith(("desktop/", "桌面/")) or "/desktop/" in lowered or "/桌面/" in lowered:
            return False
        return bool(re.search(r"\.[a-z0-9]{1,12}$", normalized, re.IGNORECASE))

    @staticmethod
    def _has_write_intent(normalized: str) -> bool:
        return any(
            keyword in normalized
            for keyword in (
                "写入",
                "写文件",
                "创建文件",
                "新建文件",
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
        )

    @staticmethod
    def _has_concrete_write_target(normalized: str) -> bool:
        return any(
            marker in normalized
            for marker in (
                "文件名",
                "路径",
                "内容是",
                "内容为",
                ".py",
                ".txt",
                ".md",
                "桌面",
                "desktop",
            )
        )

    @staticmethod
    def _is_meta_or_hypothetical_write_prompt(normalized: str) -> bool:
        negative_markers = (
            "不要真执行",
            "不要执行",
            "别执行",
            "无需执行",
            "不要真的",
            "不要实际",
            "不需要真的",
            "do not execute",
            "don't execute",
            "without executing",
            "no actual",
        )
        meta_markers = (
            "会不会",
            "是否会",
            "什么情况下",
            "举个",
            "例子",
            "示例",
            "说明",
            "解释",
            "讲一下",
            "如何触发",
            "会触发",
            "审批",
            "example",
            "explain",
            "would",
        )
        return any(marker in normalized for marker in negative_markers) or (
            any(marker in normalized for marker in meta_markers)
            and any(
                marker in normalized
                for marker in (
                    "写",
                    "写入",
                    "创建文件",
                    "修改",
                    "edit",
                    "write",
                    "create file",
                )
            )
        )

    @staticmethod
    def _extract_path(prompt: str) -> str | None:
        patterns = [
            r"([A-Za-z0-9_.\-/\\]+(?:\.md|\.txt|\.py|\.ts|\.tsx|\.js|\.json|\.yml|\.yaml|\.toml))",
            r"文件\s*([^\s，,。]+)",
        ]
        for pattern in patterns:
            match = re.search(pattern, prompt)
            if match:
                return match.group(1).strip("'\"`，,。")
        return None

    @staticmethod
    def _extract_content(prompt: str) -> str | None:
        patterns = [
            r"内容(?:是|为|:|：)\s*(.+)$",
            r"写入\s*(.+)$",
            r"改成\s*(.+)$",
            r"增加(?:一行|内容)?\s*(.+)$",
        ]
        for pattern in patterns:
            match = re.search(pattern, prompt, re.IGNORECASE)
            if match:
                value = match.group(1).strip()
                return value.strip("'\"`") if value else None
        return None

    @staticmethod
    def _operation(prompt: str) -> str:
        normalized = prompt.lower()
        if any(keyword in normalized for keyword in ("删除", "delete", "remove")):
            return "delete"
        edit_keywords = ("修改", "编辑", "改", "modify", "edit", "update")
        if any(keyword in normalized for keyword in edit_keywords):
            return "edit"
        if any(keyword in normalized for keyword in ("创建", "新建", "create")):
            return "create"
        return "write"


intent_router = IntentRouter()
