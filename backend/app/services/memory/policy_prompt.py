from __future__ import annotations

from pathlib import Path
from typing import Any


class MemoryPolicyPromptService:
    """Render stable memory behavior rules for the planner context."""

    def render(
        self,
        *,
        workspace_root: str | Path | None,
        instruction_memory_result: Any | None = None,
    ) -> str:
        instruction_count = len(getattr(instruction_memory_result, "memories", []) or [])
        root = str(Path(workspace_root).expanduser().resolve()) if workspace_root else ""
        return "\n".join(
            [
                "记忆策略:",
                f"- 自动长期记忆目录位于项目内: {root}/.codeagent/memory/。",
                "- CLAUDE.md 和 .claude/rules 是最高优先级指令记忆；已在这些文件中的行为规则不要重复保存为自动长期记忆。",
                f"- 本轮已加载指令记忆数量: {instruction_count}。",
                "- MEMORY.md 只是短索引，不是事实正文；完整长期记忆正文只存在 user/feedback/project/reference 四类 Markdown 文件中。",
                "- 四类长期记忆: user=用户身份/偏好/背景；feedback=协作方式、工作边界、纠正和确认；project=项目稳定目标、背景、非代码可直接推导事实；reference=外部资料、参考项目、链接和外部系统入口。",
                "- 用户明确说“请记住/长期记住/保存为长期记忆/以后记住”时，应保存到最合适的一类长期记忆文件；写入前先检查 CLAUDE.md 和现有 memory，能更新旧文件就不要重复新建。",
                "- 不保存代码结构快照、文件路径清单、git 历史、调试 recipe、当前会话临时任务、工具调用请求、handoff 交接包正文，以及已写入 CLAUDE.md 的规则。",
                "- 用户说“不要使用记忆/不要基于记忆/忽略记忆/禁用记忆/不要读取长期记忆”时，本轮不要读取、引用、比较或写入 memory。",
                "- 长期记忆是点时间观察；涉及当前代码、文件、函数、配置或工具行为时，必须先读取当前项目状态验证，冲突时以当前观察为准。",
            ]
        )
