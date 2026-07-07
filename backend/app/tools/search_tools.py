from __future__ import annotations

import fnmatch
import re
import time
from typing import Any

from app.models.tool import ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, json_schema, resolve_workspace_path
from app.tools.file_tools import IGNORED_NAMES


class GlobFilesTool(Tool):
    definition = ToolDefinition(
        name="glob_files",
        description="Find workspace files by glob pattern.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 200},
                },
                required=["pattern"],
            )
        ),
        permission="read",
        aliases=["glob_search"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        started = time.perf_counter()
        root = resolve_workspace_path(context.workspace_root, str(tool_input.get("path") or "."))
        pattern = str(tool_input["pattern"])
        limit = int(tool_input.get("limit") or 100)
        matches: list[str] = []
        if root.exists():
            for child in root.rglob("*"):
                if len(matches) >= limit:
                    break
                if any(part in IGNORED_NAMES for part in child.parts):
                    continue
                if child.is_file():
                    relative = child.relative_to(resolve_workspace_path(context.workspace_root))
                    if fnmatch.fnmatch(str(relative).replace("\\", "/"), pattern):
                        matches.append(str(relative).replace("\\", "/"))
        return ToolResult(
            success=True,
            content="\n".join(matches) if matches else "(no matches)",
            payload={
                "pattern": pattern,
                "target_path": str(root),
                "matches": matches,
                "count": len(matches),
                "matched_count": len(matches),
                "truncated": len(matches) >= limit,
                "duration_ms": round((time.perf_counter() - started) * 1000, 3),
                "summary": f"Found {len(matches)} file(s) matching {pattern}",
                "tool_name": self.name,
            },
        )


class GrepProjectTool(Tool):
    definition = ToolDefinition(
        name="grep_project",
        description="Search workspace text files with a regex pattern.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "pattern": {"type": "string"},
                    "path": {"type": "string"},
                    "glob": {"type": "string"},
                    "case_insensitive": {"type": "boolean"},
                    "context": {"type": "integer", "minimum": 0},
                    "output_mode": {"type": "string"},
                    "head_limit": {"type": "integer", "minimum": 1, "maximum": 1000},
                    "limit": {"type": "integer", "minimum": 1, "maximum": 100},
                },
                required=["pattern"],
            )
        ),
        permission="read",
        aliases=["grep_search"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        root = resolve_workspace_path(context.workspace_root, str(tool_input.get("path") or "."))
        pattern = str(tool_input["pattern"])
        glob_pattern = str(tool_input.get("glob") or "*")
        limit = int(tool_input.get("head_limit") or tool_input.get("limit") or 50)
        context_lines = int(tool_input.get("context") or 0)
        output_mode = str(tool_input.get("output_mode") or "content")
        flags = re.IGNORECASE if bool(tool_input.get("case_insensitive") or False) else 0
        try:
            regex = re.compile(pattern, flags)
        except re.error as exc:
            return ToolResult(
                success=False,
                content=f"Invalid regex pattern: {exc}",
                payload={"pattern": pattern},
                error="invalid_pattern",
            )
        matches: list[dict[str, Any]] = []
        matched_files: list[str] = []
        if root.exists():
            for child in root.rglob("*"):
                if len(matches) >= limit:
                    break
                if any(part in IGNORED_NAMES for part in child.parts) or not child.is_file():
                    continue
                relative = child.relative_to(resolve_workspace_path(context.workspace_root))
                normalized = str(relative).replace("\\", "/")
                if not fnmatch.fnmatch(normalized, glob_pattern):
                    continue
                try:
                    lines = child.read_text(encoding="utf-8", errors="replace").splitlines()
                except OSError:
                    continue
                file_matched = False
                for line_number, line in enumerate(lines, 1):
                    if regex.search(line):
                        file_matched = True
                        before_start = max(0, line_number - context_lines - 1)
                        after_end = min(len(lines), line_number + context_lines)
                        matches.append(
                            {
                                "path": normalized,
                                "line": line_number,
                                "preview": line[:240],
                                "context": lines[before_start:after_end],
                            }
                        )
                        if len(matches) >= limit:
                            break
                if file_matched:
                    matched_files.append(normalized)
        if output_mode == "files_with_matches":
            content = "\n".join(matched_files)
        elif output_mode == "count":
            content = str(len(matches))
        else:
            content = "\n".join(
                f"{item['path']}:{item['line']}: {item['preview']}" for item in matches
            )
        return ToolResult(
            success=True,
            content=content if content else "(no matches)",
            payload={
                "mode": output_mode,
                "pattern": pattern,
                "target_path": str(root),
                "matches": matches,
                "count": len(matches),
                "matched_count": len(matches),
                "files": matched_files,
                "num_files": len(matched_files),
                "truncated": len(matches) >= limit,
                "summary": (
                    f"Found {len(matches)} match(es) in {len(matched_files)} file(s)"
                ),
                "tool_name": self.name,
            },
        )
