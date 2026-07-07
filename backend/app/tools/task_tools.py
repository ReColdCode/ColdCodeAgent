from __future__ import annotations

import json
from typing import Any

from app.models.tool import ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, json_schema, resolve_workspace_path


class WritePlanTool(Tool):
    definition = ToolDefinition(
        name="write_plan",
        description="Write a structured plan artifact under .codeagent/plan.json.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "items": {"type": "array", "items": {"type": "string"}},
                    "summary": {"type": "string"},
                }
            )
        ),
        permission="task",
        required_permission="workspace-write",
        mutates_workspace=True,
        is_read_only=False,
        is_concurrency_safe=False,
        search_hint="write plan task artifact",
        path_parameters=[".codeagent/plan.json"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        raw_items = tool_input.get("items")
        items = [str(item) for item in raw_items] if isinstance(raw_items, list) else []
        if not items:
            summary = str(tool_input.get("summary") or "Analyze, call tools, summarize result.")
            items = [part.strip() for part in summary.split(",") if part.strip()]
        content = "\n".join(f"{index}. {item}" for index, item in enumerate(items, 1))
        state_dir = resolve_workspace_path(context.workspace_root, ".codeagent")
        state_dir.mkdir(parents=True, exist_ok=True)
        plan_path = state_dir / "plan.json"
        plan_path.write_text(
            json.dumps(
                {"items": items, "summary": tool_input.get("summary")},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return ToolResult(
            success=True,
            content=content,
            payload={
                "items": items,
                "count": len(items),
                "path": str(plan_path),
                "tool_name": self.name,
            },
        )


class UpdateTodoTool(Tool):
    definition = ToolDefinition(
        name="update_todo",
        description="Update todo state under .codeagent/todos.json.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "items": {"type": "array", "items": {"type": "object"}},
                    "status": {"type": "string"},
                    "text": {"type": "string"},
                }
            )
        ),
        permission="task",
        required_permission="workspace-write",
        mutates_workspace=True,
        is_read_only=False,
        is_concurrency_safe=False,
        search_hint="todo task state update",
        path_parameters=[".codeagent/todos.json"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        raw_items = tool_input.get("items")
        if isinstance(raw_items, list) and raw_items:
            items = raw_items
        else:
            items = [
                {
                    "text": str(tool_input.get("text") or "Task item"),
                    "status": str(tool_input.get("status") or "pending"),
                }
            ]
        lines = [
            f"- [{item.get('status', 'pending')}] {item.get('text', '')}"
            for item in items
            if isinstance(item, dict)
        ]
        state_dir = resolve_workspace_path(context.workspace_root, ".codeagent")
        state_dir.mkdir(parents=True, exist_ok=True)
        todo_path = state_dir / "todos.json"
        todo_path.write_text(
            json.dumps({"items": items}, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )
        return ToolResult(
            success=True,
            content="\n".join(lines),
            payload={
                "items": items,
                "count": len(items),
                "path": str(todo_path),
                "tool_name": self.name,
            },
        )
