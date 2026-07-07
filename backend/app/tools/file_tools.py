from __future__ import annotations

import difflib
from pathlib import Path
from typing import Any

from app.models.tool import ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, json_schema, resolve_workspace_path

IGNORED_NAMES = {
    ".git",
    ".venv",
    "node_modules",
    "dist",
    "build",
    "__pycache__",
    ".pytest_cache",
}


class ListProjectFilesTool(Tool):
    definition = ToolDefinition(
        name="list_project_files",
        description="List the current project file tree within the workspace.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "path": {"type": "string", "description": "Workspace-relative path."},
                    "depth": {"type": "integer", "minimum": 0, "maximum": 5},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                }
            )
        ),
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="list files tree directory project workspace",
        path_parameters=["path"],
        mutates_workspace=False,
        aliases=["project_tree"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        depth = int(tool_input.get("depth") or 2)
        limit = int(tool_input.get("limit") or 80)
        target = resolve_workspace_path(context.workspace_root, str(tool_input.get("path") or "."))
        if not target.exists():
            return ToolResult(
                success=False,
                content=f"Path does not exist: {target}",
                payload={
                    "path": str(target),
                    "target_path": str(target),
                    "summary": f"Path does not exist: {target}",
                },
                error="path_not_found",
            )
        if target.is_file():
            return ToolResult(
                success=True,
                content=target.name,
                payload={
                    "path": str(target),
                    "target_path": str(target),
                    "type": "file",
                    "matched_count": 1,
                    "summary": f"Listed file: {target.name}",
                    "tool_name": self.name,
                },
            )

        lines: list[str] = []
        self._walk(target, target, depth, limit, lines)
        content = "\n".join(lines) if lines else "(empty directory)"
        return ToolResult(
            success=True,
            content=content,
            payload={
                "path": str(target),
                "target_path": str(target),
                "depth": depth,
                "limit": limit,
                "lines": lines,
                "matched_count": len(lines),
                "summary": f"Listed {len(lines)} item(s) under {target.name or target}",
                "tool_name": self.name,
            },
        )

    def _walk(self, root: Path, current: Path, depth: int, limit: int, lines: list[str]) -> None:
        if depth < 0 or len(lines) >= limit:
            return
        children = sorted(
            [child for child in current.iterdir() if child.name not in IGNORED_NAMES],
            key=lambda path: (path.is_file(), path.name.lower()),
        )
        for child in children:
            if len(lines) >= limit:
                return
            relative = child.relative_to(root)
            prefix = "  " * (len(relative.parts) - 1)
            marker = "/" if child.is_dir() else ""
            lines.append(f"{prefix}{child.name}{marker}")
            if child.is_dir():
                self._walk(root, child, depth - 1, limit, lines)


class ReadFileTool(Tool):
    definition = ToolDefinition(
        name="read_file",
        description="Read a text file from the workspace.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "path": {"type": "string"},
                    "offset": {"type": "integer", "minimum": 0},
                    "limit": {"type": "integer", "minimum": 1},
                },
                required=["path"],
            )
        ),
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="read file text workspace",
        path_parameters=["path"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        path = resolve_workspace_path(context.workspace_root, str(tool_input.get("path") or ""))
        if not path.exists() or not path.is_file():
            return ToolResult(
                success=False,
                content=f"File does not exist: {path}",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "summary": f"File does not exist: {path}",
                },
                error="file_not_found",
            )
        if _is_binary_file(path):
            return ToolResult(
                success=False,
                content="File appears to be binary.",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "size": path.stat().st_size,
                    "summary": f"Skipped binary file: {path.name}",
                },
                error="binary_file",
            )
        if path.stat().st_size > 10 * 1024 * 1024:
            return ToolResult(
                success=False,
                content="File is larger than the 10MB read limit.",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "size": path.stat().st_size,
                    "summary": f"File is larger than read limit: {path.name}",
                },
                error="file_too_large",
            )
        offset = int(tool_input.get("offset") or 0)
        limit = int(tool_input.get("limit") or 12_000)
        content = path.read_text(encoding="utf-8", errors="replace")
        sliced = content[offset : offset + limit]
        return ToolResult(
            success=True,
            content=sliced,
            payload={
                "path": str(path),
                "target_path": str(path),
                "size": path.stat().st_size,
                "offset": offset,
                "limit": limit,
                "truncated": offset + limit < len(content),
                "matched_count": 1,
                "summary": f"Read {len(sliced)} character(s) from {path.name}",
                "tool_name": self.name,
            },
        )


class WriteFileTool(Tool):
    definition = ToolDefinition(
        name="write_file",
        description="Write a text file in the workspace.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "path": {"type": "string"},
                    "file_path": {"type": "string"},
                    "content": {"type": "string"},
                    "intent": {"type": "string"},
                },
            )
        ),
        permission="workspace_write",
        required_permission="workspace-write",
        mutates_workspace=True,
        is_read_only=False,
        is_destructive=False,
        is_concurrency_safe=False,
        search_hint="write create overwrite file workspace",
        path_parameters=["path"],
        risk_hints=["writes_workspace_file"],
        aliases=["Write"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        path_value = _path_input(tool_input)
        if not path_value:
            return ToolResult(
                success=False,
                content="path or file_path is required.",
                payload={"tool_name": self.name},
                error="missing_path",
            )
        path = resolve_workspace_path(context.workspace_root, path_value)
        if path.exists() and path.is_dir():
            return ToolResult(
                success=False,
                content=f"Path is a directory: {path}",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "summary": f"Cannot write file because target is a directory: {path}",
                },
                error="path_is_directory",
            )

        original = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
        updated = str(tool_input.get("content") or tool_input.get("intent") or "")
        operation = "create" if not path.exists() else "update"

        if len(updated.encode("utf-8")) > 10 * 1024 * 1024:
            return ToolResult(
                success=False,
                content="Content is larger than the 10MB write limit.",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "size": len(updated.encode("utf-8")),
                    "summary": f"Content is larger than write limit: {path.name}",
                },
                error="content_too_large",
            )

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(updated, encoding="utf-8")
        rel_path = path.relative_to(Path(context.workspace_root).expanduser().resolve())
        diff_review = _diff_review(
            path=path,
            rel_path=str(rel_path),
            original=original,
            updated=updated,
            operation=operation,
        )
        return ToolResult(
            success=True,
            content=f"File {operation} applied: {rel_path}",
            payload={
                "path": str(path),
                "target_path": str(path),
                "operation": operation,
                "diff": diff_review["diff"],
                "diff_review": diff_review,
                "writes_file": True,
                "created": operation == "create",
                "updated": operation == "update",
                "deleted": False,
                "changed_lines": diff_review["changed_lines"],
                "old_size": len(original.encode("utf-8")),
                "new_size": len(updated.encode("utf-8")),
                "summary": f"File {operation} applied: {rel_path}",
                "tool_name": self.name,
            },
        )


class EditFileTool(Tool):
    definition = ToolDefinition(
        name="edit_file",
        description="Replace text in a workspace file.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "path": {"type": "string"},
                    "file_path": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                    "replace_all": {"type": "boolean"},
                },
                required=["old_string", "new_string"],
            )
        ),
        permission="workspace_write",
        required_permission="workspace-write",
        mutates_workspace=True,
        is_read_only=False,
        is_destructive=False,
        is_concurrency_safe=False,
        search_hint="edit replace string file workspace",
        path_parameters=["path"],
        risk_hints=["edits_workspace_file"],
        aliases=["propose_file_edit", "Edit"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        path_value = _path_input(tool_input)
        if not path_value:
            return ToolResult(
                success=False,
                content="path or file_path is required.",
                payload={"tool_name": self.name},
                error="missing_path",
            )
        path = resolve_workspace_path(context.workspace_root, path_value)
        if not path.exists() or not path.is_file():
            return ToolResult(
                success=False,
                content=f"File does not exist for targeted edit: {path}",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "summary": f"File does not exist for targeted edit: {path}",
                },
                error="file_not_found",
            )
        original = path.read_text(encoding="utf-8", errors="replace")
        old_text = str(tool_input.get("old_string") or "")
        new_text = str(tool_input.get("new_string") or "")
        replace_all = bool(tool_input.get("replace_all") or False)
        if not old_text:
            return ToolResult(
                success=False,
                content="old_string is required for targeted edit.",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "summary": "old_string is required for targeted edit.",
                },
                error="missing_old_string",
            )
        if old_text == new_text:
            return ToolResult(
                success=False,
                content="old_string and new_string must differ.",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "summary": "old_string and new_string must differ.",
                },
                error="no_change",
            )
        count = original.count(old_text)
        if count == 0:
            return ToolResult(
                success=False,
                content="old_string was not found in the file.",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "old_string": old_text,
                    "matched_count": 0,
                    "summary": "old_string was not found in the file.",
                },
                error="old_string_not_found",
            )
        if count > 1 and not replace_all:
            return ToolResult(
                success=False,
                content="old_string occurs multiple times; set replace_all=true or narrow it.",
                payload={
                    "path": str(path),
                    "target_path": str(path),
                    "occurrences": count,
                    "matched_count": count,
                    "summary": (
                        "old_string occurs multiple times; set replace_all=true or narrow it."
                    ),
                },
                error="ambiguous_edit",
            )
        updated = (
            original.replace(old_text, new_text)
            if replace_all
            else original.replace(old_text, new_text, 1)
        )
        path.write_text(updated, encoding="utf-8")
        rel_path = path.relative_to(Path(context.workspace_root).expanduser().resolve())
        diff_review = _diff_review(
            path=path,
            rel_path=str(rel_path),
            original=original,
            updated=updated,
            operation="edit",
        )
        return ToolResult(
            success=True,
            content=f"File edit applied: {rel_path}",
            payload={
                "path": str(path),
                "target_path": str(path),
                "operation": "edit",
                "diff": diff_review["diff"],
                "diff_review": diff_review,
                "writes_file": True,
                "created": False,
                "updated": True,
                "deleted": False,
                "changed_lines": diff_review["changed_lines"],
                "matched_count": count,
                "occurrences": count if replace_all else 1,
                "summary": f"File edit applied: {rel_path}",
                "tool_name": self.name,
            },
        )


def _is_binary_file(path: Path) -> bool:
    with path.open("rb") as handle:
        return b"\0" in handle.read(8192)


def _path_input(tool_input: dict[str, Any]) -> str:
    return str(tool_input.get("path") or tool_input.get("file_path") or "").strip()


def _diff_review(
    *,
    path: Path,
    rel_path: str,
    original: str,
    updated: str,
    operation: str,
) -> dict[str, Any]:
    diff = "\n".join(
        difflib.unified_diff(
            original.splitlines(),
            updated.splitlines(),
            fromfile=f"a/{rel_path}",
            tofile=f"b/{rel_path}",
            lineterm="",
        )
    )
    return {
        "available": True,
        "path": str(path),
        "target_path": str(path),
        "relative_path": rel_path,
        "operation": operation,
        "diff": diff,
        "old_size": len(original.encode("utf-8")),
        "new_size": len(updated.encode("utf-8")),
        "created": operation == "create",
        "updated": operation in {"update", "edit"},
        "deleted": False,
        "has_changes": original != updated,
        "changed_lines": _changed_line_count(diff),
    }


def _changed_line_count(diff: str) -> int:
    return sum(
        1
        for line in diff.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )
