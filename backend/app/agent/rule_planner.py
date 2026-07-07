from __future__ import annotations

from app.agent.planner_types import PlannerStep, ToolCallRequest, ToolObservation
from app.agent.state import PlannerActionKind


class RulePlanner:
    """Deterministic fallback planner used only when no model action is available."""

    def plan(
        self,
        prompt: str,
        observations: list[ToolObservation],
        *,
        agent_role: str = "coordinator",
    ) -> PlannerStep:
        normalized = prompt.lower()
        completed_tools = {item.tool_name for item in observations if item.success}

        tree_keywords = ("查看", "结构", "目录", "文件树", "tree")
        delegate_keywords = ("分析", "研究", "梳理", "调研")
        read_keywords = ("读取", "打开", "查看文件", "readme")
        write_keywords = ("修改", "删除", "写入", "创建文件", "改")
        search_keywords = ("搜索", "查找", "grep", "寻找")
        wants_tree = any(keyword in normalized for keyword in tree_keywords)
        wants_delegate = any(keyword in normalized for keyword in delegate_keywords)
        wants_readme = any(keyword in normalized for keyword in read_keywords)
        wants_write = any(keyword in normalized for keyword in write_keywords)
        wants_search = any(keyword in normalized for keyword in search_keywords)
        asks_about_write = any(
            keyword in normalized
            for keyword in (
                "会不会",
                "是否会",
                "举个",
                "例子",
                "示例",
                "不要执行",
                "不要真执行",
                "别执行",
                "无需执行",
                "example",
                "explain",
                "do not execute",
            )
        ) and wants_write

        tool_calls: list[ToolCallRequest] = []
        plan: list[str] = []
        if (
            agent_role == "coordinator"
            and wants_delegate
            and "delegate_agent" not in completed_tools
        ):
            return PlannerStep(
                kind=PlannerActionKind.TOOL,
                content="我会委派 researcher worker 做只读研究，然后综合它的发现。",
                tool_calls=[
                    ToolCallRequest.create(
                        "delegate_agent",
                        {
                            "description": "只读研究任务",
                            "prompt": prompt,
                            "agent_type": "researcher",
                            "run_in_background": False,
                        },
                    )
                ],
                plan=["创建 researcher worker", "等待 worker 返回发现", "综合输出结论"],
            )

        if wants_tree and "list_project_files" not in completed_tools:
            tool_calls.append(
                ToolCallRequest.create("list_project_files", {"depth": 2, "path": "."})
            )
            plan.append("读取项目目录结构")
        if wants_readme and "read_file" not in completed_tools:
            tool_calls.append(ToolCallRequest.create("read_file", {"path": "README.md"}))
            plan.append("读取 README 文件")
        if wants_search and "grep_project" not in completed_tools:
            tool_calls.append(
                ToolCallRequest.create("grep_project", {"pattern": "CodeAgent", "path": "."})
            )
            plan.append("搜索项目关键内容")
        if tool_calls:
            return PlannerStep(
                kind=PlannerActionKind.TOOL,
                content="我会先调用只读工具收集上下文，再根据结果继续编排。",
                tool_calls=tool_calls,
                plan=plan,
            )

        if asks_about_write:
            return PlannerStep(
                kind=PlannerActionKind.REPLY,
                content=(
                    "这只是写入/审批机制说明请求，不会执行写文件工具。"
                    "只有当用户明确要求实际创建、修改或删除文件时，才会进入写入审批链路。"
                ),
            )

        if wants_write and "write_file" not in completed_tools:
            return PlannerStep(
                kind=PlannerActionKind.TOOL,
                content="这个操作会修改工作区文件，需要先获得用户审批。",
                tool_calls=[
                    ToolCallRequest.create(
                        "write_file",
                        {"path": "storage/agent-write-preview.txt", "content": prompt},
                    )
                ],
                plan=["确认修改意图", "等待用户审批", "审批通过后写入文件"],
            )

        if observations:
            rendered = "\n\n".join(
                f"[{item.tool_name}] {'成功' if item.success else '失败'}\n{item.content[:3000]}"
                for item in observations
            )
            return PlannerStep(
                kind=PlannerActionKind.DONE,
                content=f"已完成本轮编排，工具观察结果如下:\n\n{rendered}",
            )

        return PlannerStep(
            kind=PlannerActionKind.REPLY,
            content=(
                "我已收到你的需求。当前编排链路会构建上下文、选择模型或本地规则决策、"
                "评估安全策略、调用真实工具、记录事件并推进 run 状态。"
            ),
        )
