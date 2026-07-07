from __future__ import annotations

import difflib
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.db.session import SessionLocal
from app.db.tables import AgentEventTable, AgentRunTable
from app.models.tool import ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, ToolValidationError, json_schema, resolve_workspace_path


class StructuredOutputTool(Tool):
    definition = ToolDefinition(
        name="structured_output",
        description="Return arbitrary structured JSON output unchanged.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema({}, additional_properties=True)
        ),
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="structured json output passthrough",
        aliases=["StructuredOutput"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        content = json.dumps(tool_input, ensure_ascii=False, indent=2)
        return ToolResult(
            success=True,
            content=content,
            payload={"value": tool_input, "tool_name": self.name},
        )


class SleepTool(Tool):
    definition = ToolDefinition(
        name="sleep",
        description="Wait for a specified duration without launching a shell process.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {"duration_ms": {"type": "integer", "minimum": 0, "maximum": 300_000}},
                required=["duration_ms"],
            )
        ),
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="sleep wait delay duration",
        aliases=["Sleep"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        duration_ms = int(tool_input["duration_ms"])
        time.sleep(duration_ms / 1000)
        return ToolResult(
            success=True,
            content=f"Slept for {duration_ms}ms",
            payload={"duration_ms": duration_ms, "tool_name": self.name},
        )


class NotebookEditTool(Tool):
    definition = ToolDefinition(
        name="notebook_edit",
        description="Replace, insert, or delete a cell in a Jupyter notebook.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "notebook_path": {"type": "string"},
                    "cell_id": {"type": "string"},
                    "new_source": {"type": "string"},
                    "cell_type": {"type": "string", "enum": ["code", "markdown"]},
                    "edit_mode": {"type": "string", "enum": ["replace", "insert", "delete"]},
                },
                required=["notebook_path"],
            )
        ),
        permission="workspace_write",
        required_permission="workspace-write",
        mutates_workspace=True,
        is_read_only=False,
        is_concurrency_safe=False,
        search_hint="jupyter notebook edit ipynb cell replace insert delete",
        path_parameters=["notebook_path"],
        risk_hints=["edits_workspace_file", "edits_notebook"],
        aliases=["NotebookEdit"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        path = resolve_workspace_path(context.workspace_root, str(tool_input["notebook_path"]))
        if path.suffix != ".ipynb":
            raise ToolValidationError("notebook_path must point to a .ipynb file")
        if not path.exists():
            return ToolResult(
                success=False,
                content=f"Notebook does not exist: {path}",
                payload={"path": str(path)},
                error="notebook_not_found",
            )
        notebook = json.loads(path.read_text(encoding="utf-8"))
        cells = notebook.get("cells")
        if not isinstance(cells, list):
            return ToolResult(
                success=False,
                content="Notebook cells array not found.",
                payload={"path": str(path)},
                error="invalid_notebook",
            )
        edit_mode = str(tool_input.get("edit_mode") or "replace")
        cell_id = tool_input.get("cell_id")
        target_index = _resolve_cell_index(cells, str(cell_id) if cell_id else None, edit_mode)
        new_source = str(tool_input.get("new_source") or "")
        if edit_mode in {"insert", "replace"} and "new_source" not in tool_input:
            raise ToolValidationError("new_source is required for insert and replace")

        resolved_cell_id: str | None = None
        if edit_mode == "insert":
            cell_type = str(tool_input.get("cell_type") or "code")
            resolved_cell_id = _new_cell_id(cells)
            insert_at = len(cells) if target_index is None else target_index + 1
            cells.insert(insert_at, _build_cell(resolved_cell_id, cell_type, new_source))
        elif edit_mode == "delete":
            if target_index is None:
                raise ToolValidationError("delete requires cell_id or at least one cell")
            removed = cells.pop(target_index)
            resolved_cell_id = (
                str(removed.get("id") or target_index) if isinstance(removed, dict) else None
            )
        else:
            if target_index is None:
                raise ToolValidationError("replace requires cell_id or at least one cell")
            cell = cells[target_index]
            if not isinstance(cell, dict):
                raise ToolValidationError("target cell is not an object")
            cell_type = str(tool_input.get("cell_type") or cell.get("cell_type") or "code")
            cell["cell_type"] = cell_type
            cell["source"] = _source_lines(new_source)
            if cell_type == "code":
                cell.setdefault("outputs", [])
                cell.setdefault("execution_count", None)
            else:
                cell.pop("outputs", None)
                cell.pop("execution_count", None)
            resolved_cell_id = str(cell.get("id") or target_index)

        path.write_text(json.dumps(notebook, ensure_ascii=False, indent=2), encoding="utf-8")
        return ToolResult(
            success=True,
            content=f"Notebook {edit_mode} applied: {path.name}",
            payload={
                "path": str(path),
                "edit_mode": edit_mode,
                "cell_id": resolved_cell_id,
                "cell_count": len(cells),
                "tool_name": self.name,
            },
        )


class ConfigTool(Tool):
    definition = ToolDefinition(
        name="config",
        description="Get or set CodeAgent tool-layer settings.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "setting": {"type": "string"},
                    "value": {"type": ["string", "boolean", "number", "object", "array", "null"]},
                },
                required=["setting"],
            )
        ),
        permission="workspace_write",
        required_permission="workspace-write",
        mutates_workspace=True,
        is_read_only=False,
        is_concurrency_safe=False,
        search_hint="config settings get set tool preferences",
        aliases=["Config"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        path = resolve_workspace_path(context.workspace_root, ".codeagent/tool-config.json")
        data = _read_json_object(path)
        setting = str(tool_input["setting"])
        if "value" in tool_input:
            path.parent.mkdir(parents=True, exist_ok=True)
            data[setting] = tool_input["value"]
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            content = f"Config set: {setting}"
        else:
            content = json.dumps({setting: data.get(setting)}, ensure_ascii=False, indent=2)
        return ToolResult(
            success=True,
            content=content,
            payload={
                "setting": setting,
                "value": data.get(setting),
                "path": str(path),
                "tool_name": self.name,
            },
        )


class SkillTool(Tool):
    definition = ToolDefinition(
        name="skill",
        description="Load a local SKILL.md definition and return instructions for the model.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {"skill": {"type": "string"}, "args": {"type": "string"}},
                required=["skill"],
            )
        ),
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="skill local instructions markdown load",
        aliases=["Skill"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        name = str(tool_input["skill"]).strip().lstrip("$/")
        if not name:
            raise ToolValidationError("skill is required")
        args = str(tool_input.get("args") or "")
        skills = discover_local_skills(context.workspace_root)
        matched = _find_skill(skills, name)
        if matched:
            content = _load_skill_content(matched, args)
            return ToolResult(
                success=True,
                content=content,
                display_content=f"Loaded skill: {matched.name}",
                raw_content=matched.raw_content,
                payload={
                    "skill": matched.name,
                    "skill_name": matched.name,
                    "requested_skill": name,
                    "path": str(matched.path),
                    "skill_path": str(matched.path),
                    "base_dir": str(matched.base_dir),
                    "operation": "load",
                    "source": matched.source,
                    "allowed_tools": matched.metadata.get("allowed_tools") or [],
                    "when_to_use": matched.metadata.get("when_to_use"),
                    "args": args,
                    "metadata": matched.metadata,
                    "tool_name": self.name,
                },
            )
        candidates = _skill_candidates(context.workspace_root, name)
        return ToolResult(
            success=False,
            content=f"Skill not found: {name}",
            payload={"skill": name, "searched": [str(path) for path in candidates]},
            error="skill_not_found",
        )


class DiscoverSkillsTool(Tool):
    definition = ToolDefinition(
        name="discover_skills",
        description="List local skills available to the Skill tool from project skill directories.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "query": {"type": "string"},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 100},
                    "include_hidden": {"type": "boolean"},
                },
            )
        ),
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint="discover list available skills slash commands SKILL.md",
        aliases=["DiscoverSkills", "list_skills"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        query = str(tool_input.get("query") or "").strip()
        max_results = int(tool_input.get("max_results") or 20)
        include_hidden = bool(tool_input.get("include_hidden", False))
        skills = discover_local_skills(context.workspace_root)
        if not include_hidden:
            skills = [skill for skill in skills if not skill.is_hidden]
        matches = _search_skills(skills, query)[:max_results]
        lines = [f"- {skill.name}: {_skill_listing_description(skill)}" for skill in matches]
        content = "\n".join(lines) if lines else "No matching skills found."
        payload_skills = [_skill_payload(skill) for skill in matches]
        return ToolResult(
            success=True,
            content=content,
            display_content=content,
            raw_content=json.dumps(
                {
                    "query": query,
                    "count": len(matches),
                    "total": len(skills),
                    "skills": payload_skills,
                },
                ensure_ascii=False,
                indent=2,
            ),
            payload={
                "query": query,
                "count": len(matches),
                "total": len(skills),
                "operation": "discover",
                "skills": payload_skills,
                "skill_names": [skill.name for skill in matches],
                "tool_name": self.name,
            },
        )


class SkillManageTool(Tool):
    definition = ToolDefinition(
        name="skill_manage",
        description=(
            "Draft, create, update, patch, delete, or manage files for local reusable "
            "SKILL.md skills."
        ),
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "action": {
                        "type": "string",
                        "enum": [
                            "draft",
                            "create",
                            "update",
                            "patch",
                            "delete",
                            "write_file",
                            "remove_file",
                            "record_usage",
                        ],
                    },
                    "name": {"type": "string"},
                    "scope": {"type": "string", "enum": ["project", "user"]},
                    "content": {"type": "string"},
                    "description": {"type": "string"},
                    "when_to_use": {"type": "string"},
                    "argument_hint": {"type": "string"},
                    "arguments": {"type": "array", "items": {"type": "string"}},
                    "allowed_tools": {"type": "array", "items": {"type": "string"}},
                    "steps": {"type": "array"},
                    "success_criteria": {"type": "array", "items": {"type": "string"}},
                    "human_checkpoints": {"type": "array", "items": {"type": "string"}},
                    "reason": {"type": "string"},
                    "source_run_id": {"type": "string"},
                    "run_id": {"type": "string"},
                    "result": {"type": "string", "enum": ["success", "failure", "neutral"]},
                    "matched_reason": {"type": "string"},
                    "old_string": {"type": "string"},
                    "new_string": {"type": "string"},
                    "path": {"type": "string"},
                    "file_path": {"type": "string"},
                },
                required=["action", "name"],
            )
        ),
        permission="workspace_write",
        required_permission="workspace-write",
        mutates_workspace=True,
        is_read_only=False,
        is_concurrency_safe=False,
        search_hint=(
            "skill manage create update delete patch draft hermes procedural memory "
            "SKILL.md reusable workflow"
        ),
        path_parameters=["name", "path", "file_path"],
        risk_hints=["writes_workspace_file", "manages_skill"],
        aliases=["SkillManage", "skill_manage_tool"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        started = time.perf_counter()
        action = str(tool_input["action"]).strip()
        skill_name = _validate_skill_slug(str(tool_input["name"]))
        scope = str(tool_input.get("scope") or "project").strip() or "project"
        if scope not in {"project", "user"}:
            raise ToolValidationError("scope must be project or user")

        skill_dir = _skill_write_root(context.workspace_root, scope) / skill_name
        skill_path = skill_dir / "SKILL.md"
        meta_path = skill_dir / "skill.meta.json"

        if action == "draft":
            content = _skill_markdown_from_input(skill_name, tool_input)
            target_path = skill_path
            summary = f"Drafted skill: {skill_name}"
            payload = _skill_manage_payload(
                action=action,
                skill_name=skill_name,
                scope=scope,
                target_path=target_path,
                summary=summary,
                created=False,
                updated=False,
                deleted=False,
                content=content,
                started=started,
                extra={"safety_review": _skill_content_safety(content)},
            )
            return ToolResult(
                success=True,
                content=summary,
                display_content=summary,
                raw_content=content,
                payload=payload,
            )

        if action in {"create", "update"}:
            content = str(tool_input.get("content") or "") or _skill_markdown_from_input(
                skill_name,
                tool_input,
            )
            safety_review = _skill_content_safety(content)
            if safety_review["blocked"]:
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=skill_path,
                    summary=(
                        "Skill content failed safety review: "
                        + ", ".join(safety_review["findings"])
                    ),
                    error="skill_content_safety_blocked",
                    started=started,
                    extra={"safety_review": safety_review},
                )
            existed = skill_path.exists()
            if action == "create" and existed:
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=skill_path,
                    summary=f"Skill already exists: {skill_name}",
                    error="skill_already_exists",
                    started=started,
                )
            if action == "update" and not existed:
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=skill_path,
                    summary=f"Skill does not exist: {skill_name}",
                    error="skill_not_found",
                    started=started,
                )
            original = skill_path.read_text(encoding="utf-8", errors="replace") if existed else ""
            skill_dir.mkdir(parents=True, exist_ok=True)
            skill_path.write_text(content, encoding="utf-8")
            _write_skill_meta(meta_path, skill_name, tool_input, created=not existed)
            operation = "create" if not existed else "update"
            diff_review = _text_diff_review(
                path=skill_path,
                rel_path=_display_skill_path(context.workspace_root, skill_path),
                original=original,
                updated=content,
                operation=operation,
            )
            summary = f"Skill {operation} applied: {skill_name}"
            payload = _skill_manage_payload(
                action=action,
                skill_name=skill_name,
                scope=scope,
                target_path=skill_path,
                summary=summary,
                created=not existed,
                updated=existed,
                deleted=False,
                diff_review=diff_review,
                content=content,
                meta_path=meta_path,
                started=started,
                extra={"safety_review": safety_review},
            )
            return ToolResult(
                success=True,
                content=summary,
                display_content=summary,
                raw_content=content,
                payload=payload,
            )

        if action == "patch":
            if not skill_path.exists():
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=skill_path,
                    summary=f"Skill does not exist: {skill_name}",
                    error="skill_not_found",
                    started=started,
                )
            old_text = str(tool_input.get("old_string") or "")
            new_text = str(tool_input.get("new_string") or "")
            if not old_text:
                raise ToolValidationError("old_string is required for patch")
            original = skill_path.read_text(encoding="utf-8", errors="replace")
            count = original.count(old_text)
            if count == 0:
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=skill_path,
                    summary="old_string was not found in the skill.",
                    error="old_string_not_found",
                    started=started,
                    extra={"matched_count": 0},
                )
            updated = original.replace(old_text, new_text, 1)
            safety_review = _skill_content_safety(updated)
            if safety_review["blocked"]:
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=skill_path,
                    summary=(
                        "Skill content failed safety review: "
                        + ", ".join(safety_review["findings"])
                    ),
                    error="skill_content_safety_blocked",
                    started=started,
                    extra={"matched_count": count, "safety_review": safety_review},
                )
            skill_path.write_text(updated, encoding="utf-8")
            _write_skill_meta(meta_path, skill_name, tool_input, created=False)
            diff_review = _text_diff_review(
                path=skill_path,
                rel_path=_display_skill_path(context.workspace_root, skill_path),
                original=original,
                updated=updated,
                operation="patch",
            )
            summary = f"Skill patch applied: {skill_name}"
            payload = _skill_manage_payload(
                action=action,
                skill_name=skill_name,
                scope=scope,
                target_path=skill_path,
                summary=summary,
                created=False,
                updated=True,
                deleted=False,
                diff_review=diff_review,
                content=updated,
                meta_path=meta_path,
                started=started,
                extra={"matched_count": count, "safety_review": safety_review},
            )
            return ToolResult(
                success=True,
                content=summary,
                display_content=summary,
                raw_content=updated,
                payload=payload,
            )

        if action == "delete":
            if not skill_path.exists():
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=skill_path,
                    summary=f"Skill does not exist: {skill_name}",
                    error="skill_not_found",
                    started=started,
                )
            original = skill_path.read_text(encoding="utf-8", errors="replace")
            skill_path.unlink()
            if meta_path.exists():
                meta_path.unlink()
            _remove_empty_skill_dir(skill_dir)
            diff_review = _text_diff_review(
                path=skill_path,
                rel_path=_display_skill_path(context.workspace_root, skill_path),
                original=original,
                updated="",
                operation="delete",
            )
            summary = f"Skill deleted: {skill_name}"
            payload = _skill_manage_payload(
                action=action,
                skill_name=skill_name,
                scope=scope,
                target_path=skill_path,
                summary=summary,
                created=False,
                updated=False,
                deleted=True,
                diff_review=diff_review,
                started=started,
            )
            return ToolResult(
                success=True,
                content=summary,
                display_content=summary,
                payload=payload,
            )

        if action in {"write_file", "remove_file"}:
            rel_file = _validate_skill_relative_path(
                str(tool_input.get("path") or tool_input.get("file_path") or "")
            )
            target_path = skill_dir / rel_file
            if target_path.name == "SKILL.md":
                raise ToolValidationError("use create/update/patch/delete for SKILL.md")
            if action == "write_file":
                content = str(tool_input.get("content") or "")
                safety_review = _skill_content_safety(content)
                if safety_review["blocked"]:
                    return _skill_manage_error(
                        action=action,
                        skill_name=skill_name,
                        scope=scope,
                        target_path=target_path,
                        summary=(
                            "Skill file content failed safety review: "
                            + ", ".join(safety_review["findings"])
                        ),
                        error="skill_content_safety_blocked",
                        started=started,
                        extra={"safety_review": safety_review},
                    )
                original = (
                    target_path.read_text(encoding="utf-8", errors="replace")
                    if target_path.exists()
                    else ""
                )
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_text(content, encoding="utf-8")
                operation = "create" if not original else "update"
                summary = f"Skill file {operation} applied: {skill_name}/{rel_file}"
                diff_review = _text_diff_review(
                    path=target_path,
                    rel_path=_display_skill_path(context.workspace_root, target_path),
                    original=original,
                    updated=content,
                    operation=operation,
                )
                payload = _skill_manage_payload(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=target_path,
                    summary=summary,
                    created=operation == "create",
                    updated=operation == "update",
                    deleted=False,
                    diff_review=diff_review,
                    content=content,
                    started=started,
                    extra={"safety_review": safety_review},
                )
                return ToolResult(
                    success=True,
                    content=summary,
                    display_content=summary,
                    raw_content=content,
                    payload=payload,
                )
            if not target_path.exists() or not target_path.is_file():
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=target_path,
                    summary=f"Skill file does not exist: {rel_file}",
                    error="skill_file_not_found",
                    started=started,
                )
            original = target_path.read_text(encoding="utf-8", errors="replace")
            target_path.unlink()
            diff_review = _text_diff_review(
                path=target_path,
                rel_path=_display_skill_path(context.workspace_root, target_path),
                original=original,
                updated="",
                operation="delete",
            )
            summary = f"Skill file removed: {skill_name}/{rel_file}"
            payload = _skill_manage_payload(
                action=action,
                skill_name=skill_name,
                scope=scope,
                target_path=target_path,
                summary=summary,
                created=False,
                updated=False,
                deleted=True,
                diff_review=diff_review,
                started=started,
            )
            return ToolResult(
                success=True,
                content=summary,
                display_content=summary,
                payload=payload,
            )

        if action == "record_usage":
            if not skill_path.exists():
                return _skill_manage_error(
                    action=action,
                    skill_name=skill_name,
                    scope=scope,
                    target_path=skill_path,
                    summary=f"Skill does not exist: {skill_name}",
                    error="skill_not_found",
                    started=started,
                )
            usage = _record_skill_usage(meta_path, skill_name, tool_input)
            result = str(tool_input.get("result") or "neutral")
            summary = f"Recorded {result} usage for skill: {skill_name}"
            payload = _skill_manage_payload(
                action=action,
                skill_name=skill_name,
                scope=scope,
                target_path=skill_path,
                summary=summary,
                created=False,
                updated=True,
                deleted=False,
                meta_path=meta_path,
                started=started,
                extra=usage,
            )
            return ToolResult(
                success=True,
                content=summary,
                display_content=summary,
                raw_content=json.dumps(usage, ensure_ascii=False, indent=2),
                payload=payload,
            )

        raise ToolValidationError(f"unsupported skill_manage action: {action}")


class SkillMatchTool(Tool):
    definition = ToolDefinition(
        name="skill_match",
        description=(
            "Match a user request against local reusable skills and decide whether to load "
            "or suggest them."
        ),
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "query": {"type": "string"},
                    "scope": {"type": "string", "enum": ["all", "project", "user"]},
                    "max_results": {"type": "integer", "minimum": 1, "maximum": 20},
                    "auto_load_threshold": {"type": "number", "minimum": 0, "maximum": 1},
                    "suggest_threshold": {"type": "number", "minimum": 0, "maximum": 1},
                    "include_hidden": {"type": "boolean"},
                },
                required=["query"],
            )
        ),
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint=(
            "skill match auto load suggest reusable procedural memory hermes "
            "similar task workflow"
        ),
        aliases=["SkillMatch", "match_skills"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        started = time.perf_counter()
        query = str(tool_input["query"]).strip()
        if not query:
            raise ToolValidationError("query is required")
        scope = str(tool_input.get("scope") or "all")
        max_results = int(tool_input.get("max_results") or 5)
        auto_load_threshold = float(tool_input.get("auto_load_threshold") or 0.78)
        suggest_threshold = float(tool_input.get("suggest_threshold") or 0.55)
        include_hidden = bool(tool_input.get("include_hidden") or False)

        skills = discover_local_skills(context.workspace_root)
        if not include_hidden:
            skills = [skill for skill in skills if not skill.is_hidden]
        if scope != "all":
            skills = [skill for skill in skills if skill.source == scope]
        matches = _match_skills(
            skills,
            query,
            max_results=max_results,
            auto_load_threshold=auto_load_threshold,
            suggest_threshold=suggest_threshold,
        )
        load_count = sum(1 for match in matches if match["decision"] == "load")
        suggest_count = sum(1 for match in matches if match["decision"] == "suggest")
        summary = (
            f"Matched {len(matches)} skills: {load_count} load, {suggest_count} suggest."
            if matches
            else "No reusable skills matched this request."
        )
        content = "\n".join(
            f"- {match['skill_name']} ({match['decision']}, score={match['score']}): "
            f"{match['matched_reason']}"
            for match in matches
        ) or summary
        payload = {
            "tool_name": self.name,
            "canonical_tool_name": self.name,
            "requested_tool_name": self.name,
            "summary": summary,
            "query": query,
            "scope": scope,
            "operation": "match",
            "event_type": "skill_match",
            "count": len(matches),
            "load_count": load_count,
            "suggest_count": suggest_count,
            "auto_load_threshold": auto_load_threshold,
            "suggest_threshold": suggest_threshold,
            "matches": matches,
            "skill_names": [match["skill_name"] for match in matches],
            "duration_ms": round((time.perf_counter() - started) * 1000, 3),
        }
        return ToolResult(
            success=True,
            content=content,
            display_content=content,
            raw_content=json.dumps(payload, ensure_ascii=False, indent=2),
            payload=payload,
        )


class SkillProposeFromRunTool(Tool):
    definition = ToolDefinition(
        name="skill_propose_from_run",
        description=(
            "Analyze a completed agent run and draft a reusable skill candidate without "
            "writing files."
        ),
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "run_id": {"type": "string"},
                    "session_id": {"type": "string"},
                    "user_description": {"type": "string"},
                    "scope": {"type": "string", "enum": ["project", "user"]},
                    "min_tool_calls": {"type": "integer", "minimum": 1, "maximum": 50},
                    "min_steps": {"type": "integer", "minimum": 1, "maximum": 50},
                    "force": {"type": "boolean"},
                }
            )
        ),
        permission="read",
        required_permission="read-only",
        is_read_only=True,
        is_concurrency_safe=True,
        search_hint=(
            "skill propose from run successful workflow candidate hermes skillify "
            "procedural memory"
        ),
        aliases=["SkillProposeFromRun", "skill_candidate"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        run_id = str(tool_input.get("run_id") or context.run_id or "").strip()
        if not run_id:
            return ToolResult(
                success=False,
                content="skill_propose_from_run 需要 run_id。",
                payload={"tool_name": self.name},
                error="missing_run_context",
            )
        min_tool_calls = int(tool_input.get("min_tool_calls") or 5)
        min_steps = int(tool_input.get("min_steps") or 4)
        force = bool(tool_input.get("force") or False)

        def call(db: Session) -> ToolResult:
            run = db.get(AgentRunTable, run_id)
            if not run:
                return ToolResult(
                    success=False,
                    content=f"找不到 run：{run_id}",
                    payload={"tool_name": self.name, "run_id": run_id},
                    error="run_not_found",
                )
            rows = list(
                db.scalars(
                    select(AgentEventTable)
                    .where(AgentEventTable.run_id == run_id)
                    .order_by(AgentEventTable.sequence)
                )
            )
            candidate = _build_skill_candidate_from_events(
                rows,
                run=run,
                user_description=str(tool_input.get("user_description") or ""),
                scope=str(tool_input.get("scope") or "project"),
                min_tool_calls=min_tool_calls,
                min_steps=min_steps,
                force=force,
            )
            content = (
                candidate["summary"]
                if candidate["should_propose"]
                else f"未生成 skill 候选：{candidate['reason']}"
            )
            return ToolResult(
                success=True,
                content=content,
                display_content=content,
                raw_content=candidate["draft_markdown"],
                payload={
                    "tool_name": self.name,
                    "summary": content,
                    **candidate,
                },
            )

        return _with_read_db(context, call)


def default_extra_tools() -> list[Tool]:
    return [
        StructuredOutputTool(),
        SleepTool(),
        NotebookEditTool(),
        ConfigTool(),
        SkillManageTool(),
        SkillMatchTool(),
        SkillProposeFromRunTool(),
        DiscoverSkillsTool(),
        SkillTool(),
    ]


def _resolve_cell_index(cells: list[Any], cell_id: str | None, edit_mode: str) -> int | None:
    if cell_id:
        for index, cell in enumerate(cells):
            if isinstance(cell, dict) and str(cell.get("id") or index) == cell_id:
                return index
        raise ToolValidationError(f"cell_id not found: {cell_id}")
    if edit_mode in {"replace", "delete"}:
        return 0 if cells else None
    return None


def _new_cell_id(cells: list[Any]) -> str:
    existing = {str(cell.get("id")) for cell in cells if isinstance(cell, dict) and cell.get("id")}
    index = len(cells)
    while f"cell-{index}" in existing:
        index += 1
    return f"cell-{index}"


def _build_cell(cell_id: str, cell_type: str, source: str) -> dict[str, Any]:
    cell: dict[str, Any] = {
        "cell_type": cell_type,
        "id": cell_id,
        "metadata": {},
        "source": _source_lines(source),
    }
    if cell_type == "code":
        cell["outputs"] = []
        cell["execution_count"] = None
    return cell


def _source_lines(source: str) -> list[str]:
    if not source:
        return []
    lines = source.splitlines(keepends=True)
    return lines if lines else [source]


def _read_json_object(path: Path) -> dict[str, Any]:
    if not path.exists():
        return {}
    value = json.loads(path.read_text(encoding="utf-8"))
    return value if isinstance(value, dict) else {}


@dataclass(frozen=True)
class LocalSkill:
    name: str
    path: Path
    base_dir: Path
    body: str
    raw_content: str
    metadata: dict[str, Any]
    source: str

    @property
    def is_hidden(self) -> bool:
        return self.metadata.get("user_invocable") is False


def discover_local_skills(workspace_root: str) -> list[LocalSkill]:
    roots = _skill_roots(workspace_root)
    discovered: dict[str, LocalSkill] = {}
    for root, source in roots:
        if not root.exists() or not root.is_dir():
            continue
        for skill in _load_skills_from_root(root, source):
            discovered.setdefault(skill.name, skill)
    return sorted(discovered.values(), key=lambda skill: skill.name)


def _skill_candidates(workspace_root: str, name: str) -> list[Path]:
    root = resolve_workspace_path(workspace_root)
    normalized = _normalize_skill_name(name)
    return [
        root / ".codeagent" / "skills" / normalized / "SKILL.md",
        root / ".claude" / "skills" / normalized / "SKILL.md",
        root / "skills" / normalized / "SKILL.md",
        root / ".codeagent" / "skills" / f"{normalized}.md",
        root / ".claude" / "skills" / f"{normalized}.md",
        root / "skills" / f"{normalized}.md",
    ]


def _skill_roots(workspace_root: str) -> list[tuple[Path, str]]:
    root = resolve_workspace_path(workspace_root)
    roots: list[tuple[Path, str]] = [
        (root / ".codeagent" / "skills", "project"),
        (root / ".claude" / "skills", "project"),
        (root / "skills", "project"),
        (Path.home().expanduser().resolve() / ".codeagent" / "skills", "user"),
    ]
    for raw in os.environ.get("CODEAGENT_SKILL_PATHS", "").split(os.pathsep):
        if not raw.strip():
            continue
        roots.append((resolve_workspace_path(workspace_root, raw.strip()), "additional"))
    return roots


def _load_skills_from_root(root: Path, source: str) -> list[LocalSkill]:
    skills: list[LocalSkill] = []
    for entry in sorted(root.iterdir(), key=lambda item: item.name):
        if entry.is_dir():
            skill_path = entry / "SKILL.md"
            if skill_path.exists() and skill_path.is_file():
                skill = _read_skill_file(skill_path, entry.name, entry, source)
                if skill:
                    skills.append(skill)
            continue
        if entry.is_file() and entry.suffix.lower() == ".md":
            skill = _read_skill_file(entry, entry.stem, entry.parent, source)
            if skill:
                skills.append(skill)
    return skills


def _read_skill_file(
    path: Path,
    fallback_name: str,
    base_dir: Path,
    source: str,
) -> LocalSkill | None:
    raw = path.read_text(encoding="utf-8", errors="replace")
    frontmatter, body = _parse_frontmatter(raw)
    name = _normalize_skill_name(str(frontmatter.get("name") or fallback_name))
    if not name:
        return None
    metadata = _skill_metadata(frontmatter, body, fallback_name, source)
    return LocalSkill(
        name=name,
        path=path,
        base_dir=base_dir,
        body=body,
        raw_content=raw,
        metadata=metadata,
        source=source,
    )


def _parse_frontmatter(content: str) -> tuple[dict[str, Any], str]:
    if not content.startswith("---"):
        return {}, content
    lines = content.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return {}, content
    end_index: int | None = None
    for index, line in enumerate(lines[1:], start=1):
        if line.strip() == "---":
            end_index = index
            break
    if end_index is None:
        return {}, content
    return _parse_simple_yaml("".join(lines[1:end_index])), "".join(lines[end_index + 1 :])


def _parse_simple_yaml(value: str) -> dict[str, Any]:
    data: dict[str, Any] = {}
    current_key: str | None = None
    for raw_line in value.splitlines():
        if not raw_line.strip() or raw_line.lstrip().startswith("#"):
            continue
        if raw_line.startswith((" ", "\t")) and current_key:
            stripped = raw_line.strip()
            if stripped.startswith("- "):
                existing = data.setdefault(current_key, [])
                if isinstance(existing, list):
                    existing.append(_parse_scalar(stripped[2:]))
            continue
        key, separator, raw = raw_line.partition(":")
        if not separator:
            continue
        current_key = key.strip()
        stripped = raw.strip()
        data[current_key] = [] if stripped == "" else _parse_scalar(stripped)
    return data


def _parse_scalar(value: str) -> Any:
    stripped = value.strip()
    if len(stripped) >= 2 and stripped[0] == stripped[-1] and stripped[0] in {"'", '"'}:
        return stripped[1:-1]
    lowered = stripped.lower()
    if lowered in {"true", "yes", "on"}:
        return True
    if lowered in {"false", "no", "off"}:
        return False
    if stripped.startswith("[") and stripped.endswith("]"):
        try:
            parsed = json.loads(stripped.replace("'", '"'))
        except json.JSONDecodeError:
            return stripped
        return parsed if isinstance(parsed, list) else stripped
    return stripped


def _skill_metadata(
    frontmatter: dict[str, Any],
    body: str,
    fallback_name: str,
    source: str,
) -> dict[str, Any]:
    description = str(
        frontmatter.get("description")
        or _extract_markdown_heading(body)
        or f"Skill {fallback_name}"
    )
    user_invocable = frontmatter.get("user-invocable")
    if user_invocable is None:
        user_invocable = frontmatter.get("user_invocable", True)
    return {
        "display_name": frontmatter.get("name"),
        "description": description,
        "when_to_use": frontmatter.get("when_to_use"),
        "allowed_tools": _string_list(frontmatter.get("allowed-tools")),
        "argument_hint": frontmatter.get("argument-hint"),
        "arguments": _string_list(frontmatter.get("arguments")),
        "context": frontmatter.get("context"),
        "agent": frontmatter.get("agent"),
        "effort": frontmatter.get("effort"),
        "version": frontmatter.get("version"),
        "model": frontmatter.get("model"),
        "disable_model_invocation": _bool_value(
            frontmatter.get("disable-model-invocation"),
            False,
        ),
        "user_invocable": _bool_value(user_invocable, True),
        "source": source,
    }


def _extract_markdown_heading(body: str) -> str | None:
    for line in body.splitlines():
        stripped = line.strip()
        if stripped.startswith("#"):
            return stripped.lstrip("#").strip() or None
        if stripped:
            return stripped[:120]
    return None


def _string_list(value: Any) -> list[str]:
    if value is None:
        return []
    if isinstance(value, list):
        return [str(item) for item in value if str(item).strip()]
    return [item.strip() for item in str(value).split(",") if item.strip()]


def _bool_value(value: Any, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


def _find_skill(skills: list[LocalSkill], name: str) -> LocalSkill | None:
    normalized = _normalize_skill_name(name)
    for skill in skills:
        if skill.name == normalized:
            return skill
    return None


def _search_skills(skills: list[LocalSkill], query: str) -> list[LocalSkill]:
    normalized = query.strip().lower()
    if not normalized:
        return skills
    terms = [term for term in re.split(r"[\s_-]+", normalized) if term]
    scored: list[tuple[int, LocalSkill]] = []
    for skill in skills:
        haystack = " ".join(
            str(value or "")
            for value in [
                skill.name,
                skill.metadata.get("description"),
                skill.metadata.get("when_to_use"),
                " ".join(skill.metadata.get("allowed_tools") or []),
                " ".join(skill.metadata.get("arguments") or []),
                skill.metadata.get("argument_hint"),
                skill.metadata.get("context"),
                skill.metadata.get("agent"),
                skill.metadata.get("effort"),
            ]
        ).lower()
        if not all(term in haystack for term in terms):
            continue
        score = sum(5 if skill.name.lower() == term else haystack.count(term) for term in terms)
        scored.append((score, skill))
    scored.sort(key=lambda item: (-item[0], item[1].name))
    return [skill for _score, skill in scored]


def _load_skill_content(skill: LocalSkill, args: str) -> str:
    skill_dir = str(skill.base_dir).replace("\\", "/")
    body = skill.body.replace("${CLAUDE_SKILL_DIR}", skill_dir)
    body = body.replace("${CODEAGENT_SKILL_DIR}", skill_dir)
    body = body.replace("$ARGUMENTS", args)
    if args:
        body = body.replace("{{args}}", args)
    header = f"<command-name>{skill.name}</command-name>\n"
    header += f"Base directory for this skill: {skill.base_dir}\n\n"
    return header + body


def _skill_payload(skill: LocalSkill) -> dict[str, Any]:
    meta = _read_skill_meta_for_skill(skill)
    return {
        "name": skill.name,
        "skill_name": skill.name,
        "path": str(skill.path),
        "skill_path": str(skill.path),
        "base_dir": str(skill.base_dir),
        "source": skill.source,
        "operation": "discover",
        "allowed_tools": skill.metadata.get("allowed_tools") or [],
        "when_to_use": skill.metadata.get("when_to_use"),
        "metadata": skill.metadata,
        "usage": meta,
        "usage_count": int(meta.get("usage_count") or 0),
        "success_count": int(meta.get("success_count") or 0),
        "failure_count": int(meta.get("failure_count") or 0),
        "last_used_at": meta.get("last_used_at"),
        "content_length": len(skill.body),
    }


def _read_skill_meta_for_skill(skill: LocalSkill) -> dict[str, Any]:
    meta_path = skill.base_dir / "skill.meta.json"
    if not meta_path.exists():
        return {}
    return _read_json_object(meta_path)


def _skill_listing_description(skill: LocalSkill) -> str:
    description = str(skill.metadata.get("description") or "")
    when_to_use = skill.metadata.get("when_to_use")
    if when_to_use:
        description = f"{description} - {when_to_use}"
    return description[:249] + "..." if len(description) > 250 else description


def _normalize_skill_name(value: str) -> str:
    normalized = value.strip().lstrip("$/").replace("\\", "/").strip("/")
    if "/" in normalized or ".." in normalized:
        raise ToolValidationError("invalid skill name")
    return normalized


def _validate_skill_slug(value: str) -> str:
    normalized = _normalize_skill_name(value).lower()
    if not normalized:
        raise ToolValidationError("skill name is required")
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", normalized):
        raise ToolValidationError(
            "skill name must be a slug using lowercase letters, numbers, - or _"
        )
    return normalized


def _skill_write_root(workspace_root: str, scope: str) -> Path:
    if scope == "user":
        return Path.home().expanduser().resolve() / ".codeagent" / "skills"
    return resolve_workspace_path(workspace_root, ".codeagent/skills")


def _validate_skill_relative_path(value: str) -> Path:
    normalized = value.strip().replace("\\", "/").strip("/")
    if not normalized:
        raise ToolValidationError("path or file_path is required")
    path = Path(normalized)
    if path.is_absolute() or ".." in path.parts:
        raise ToolValidationError("skill file path must stay inside the skill directory")
    return path


def _skill_content_safety(content: str) -> dict[str, Any]:
    findings: list[str] = []
    lowered = content.lower()
    patterns = {
        "possible_api_key": (
            r"(?i)\b(api[_-]?key|secret[_-]?key|access[_-]?token)\b\s*[:=]\s*"
            r"['\"]?[A-Za-z0-9_\-]{16,}"
        ),
        "possible_bearer_token": r"(?i)\bbearer\s+[A-Za-z0-9_\-\.]{20,}",
        "possible_password": r"(?i)\b(password|passwd|pwd)\b\s*[:=]\s*['\"]?[^'\"]{8,}",
        "possible_private_key": r"-----BEGIN [A-Z ]*PRIVATE KEY-----",
    }
    for finding, pattern in patterns.items():
        if re.search(pattern, content):
            findings.append(finding)
    if any(marker in lowered for marker in ["不要保存", "do not save", "do-not-save"]):
        findings.append("explicit_do_not_save_marker")
    return {
        "blocked": bool(findings),
        "findings": findings,
        "redacted": False,
        "checked": True,
    }


def _match_skills(
    skills: list[LocalSkill],
    query: str,
    *,
    max_results: int,
    auto_load_threshold: float,
    suggest_threshold: float,
) -> list[dict[str, Any]]:
    negated_terms = _skill_negated_terms(query)
    query_terms = _skill_match_terms(query, negated_terms=negated_terms)
    scored: list[tuple[float, dict[str, Any]]] = []
    for skill in skills:
        score, matched_terms, matched_fields = _skill_match_score(
            skill,
            query_terms,
            query,
            negated_terms,
        )
        if score < suggest_threshold:
            continue
        decision = "load" if score >= auto_load_threshold else "suggest"
        payload = _skill_payload(skill)
        payload.update(
            {
                "score": score,
                "decision": decision,
                "matched_reason": _skill_matched_reason(skill, matched_terms, matched_fields),
                "matched_terms": matched_terms,
                "matched_fields": matched_fields,
                "negated_terms": sorted(negated_terms),
                "event_type": "skill_loaded" if decision == "load" else "skill_suggested",
                "description": skill.metadata.get("description"),
            }
        )
        scored.append((score, payload))
    scored.sort(
        key=lambda item: (
            -item[0],
            -int(item[1].get("success_count") or 0),
            int(item[1].get("failure_count") or 0),
            item[1]["skill_name"],
        )
    )
    return [payload for _score, payload in scored[:max_results]]


def _skill_match_terms(query: str, *, negated_terms: set[str] | None = None) -> list[str]:
    negated_terms = negated_terms or set()
    terms = [
        term
        for term in re.split(r"[^a-z0-9_\-\u4e00-\u9fff]+", query.lower())
        if len(term.strip()) >= 2 and term not in negated_terms
    ]
    expanded: list[str] = []
    for term in terms:
        for part in re.split(r"[-_]+", term):
            if len(part) >= 2 and part not in expanded and part not in negated_terms:
                expanded.append(part)
        if term not in expanded and term not in negated_terms:
            expanded.append(term)
        for synonym in _skill_term_synonyms(term):
            if synonym not in expanded and synonym not in negated_terms:
                expanded.append(synonym)
    return expanded[:40]


def _skill_match_score(
    skill: LocalSkill,
    query_terms: list[str],
    query: str,
    negated_terms: set[str],
) -> tuple[float, list[str], list[str]]:
    fields = {
        "name": skill.name,
        "description": str(skill.metadata.get("description") or ""),
        "when_to_use": str(skill.metadata.get("when_to_use") or ""),
        "arguments": " ".join(skill.metadata.get("arguments") or []),
        "allowed_tools": " ".join(skill.metadata.get("allowed_tools") or []),
        "body": skill.body[:4000],
    }
    weights = {
        "name": 0.32,
        "description": 0.24,
        "when_to_use": 0.24,
        "arguments": 0.08,
        "allowed_tools": 0.06,
        "body": 0.06,
    }
    matched_terms: list[str] = []
    matched_fields: list[str] = []
    total = 0.0
    for term in query_terms:
        term_score = 0.0
        for field, raw in fields.items():
            if term in raw.lower():
                term_score += weights[field]
                if field not in matched_fields:
                    matched_fields.append(field)
        if term_score:
            matched_terms.append(term)
            total += min(term_score, 0.42)
    if not query_terms:
        return 0.0, [], []
    coverage = len(matched_terms) / len(query_terms)
    score = min(0.98, (total / max(len(query_terms), 1)) + coverage * 0.55)
    domain_score, domain_terms = _skill_domain_match_score(skill, query, negated_terms)
    if domain_score:
        score += domain_score
        for term in domain_terms:
            if term not in matched_terms:
                matched_terms.append(term)
        if "domain" not in matched_fields:
            matched_fields.append("domain")
    meta = _read_skill_meta_for_skill(skill)
    score += min(int(meta.get("success_count") or 0), 5) * 0.015
    score -= min(int(meta.get("failure_count") or 0), 5) * 0.02
    return round(max(0.0, min(score, 0.98)), 2), matched_terms, matched_fields


def _skill_term_synonyms(term: str) -> list[str]:
    synonyms = {
        "验证": ["verify", "verification", "validation", "test", "build", "check"],
        "校验": ["verify", "verification", "validation", "test", "check"],
        "检查": ["check", "verify", "validation", "test"],
        "测试": ["test", "pytest", "verification"],
        "构建": ["build", "npm", "validation"],
        "运行": ["run", "execute", "command", "shell"],
        "命令": ["command", "shell", "powershell", "bash"],
        "终端": ["shell", "command", "powershell", "bash"],
        "总结": ["summary", "report", "explain"],
        "变更": ["change", "diff", "patch"],
        "前端": ["frontend", "npm", "build"],
        "工作流": ["workflow", "process", "procedure"],
        "流程": ["workflow", "process", "procedure"],
        "verify": ["验证", "校验", "检查", "validation", "test", "check"],
        "verification": ["验证", "校验", "检查", "verify", "validation", "test"],
        "validation": ["验证", "校验", "检查", "verify", "test", "build"],
        "check": ["检查", "验证", "verify", "validation"],
        "build": ["构建", "npm", "validation"],
        "test": ["测试", "pytest", "verify", "validation"],
        "pytest": ["测试", "test", "python", "validation"],
        "powershell": ["命令", "终端", "shell", "command", "pwsh"],
        "shell": ["命令", "终端", "powershell", "bash", "command"],
        "npm": ["前端", "build", "node", "validation"],
    }
    return synonyms.get(term, [])


def _skill_negated_terms(query: str) -> set[str]:
    query_lower = query.lower()
    negated: set[str] = set()
    trigger_patterns = [
        r"(?:不涉及|不需要|不要|禁止|无需|不用|不调用|别调用|不运行|不执行|不要运行|不要执行)"
        r"([^。；;.!?\n]{0,80})",
        r"(?:no|not|without|do not|don't|doesn't|should not|must not|never)"
        r"([^。；;.!?\n]{0,120})",
    ]
    for pattern in trigger_patterns:
        for match in re.finditer(pattern, query_lower):
            window = match.group(1)
            for term in _skill_positive_marker_terms():
                if term in window:
                    _add_negated_term(negated, term)
    return negated


def _add_negated_term(negated: set[str], term: str) -> None:
    negated.add(term)
    for synonym in _skill_term_synonyms(term):
        negated.add(synonym)
    for source, synonyms in _skill_synonym_items():
        if term in synonyms:
            negated.add(source)
            negated.update(synonyms)


def _skill_positive_marker_terms() -> list[str]:
    terms = {
        "验证",
        "校验",
        "检查",
        "测试",
        "构建",
        "运行",
        "命令",
        "终端",
        "前端",
        "verify",
        "verification",
        "validation",
        "check",
        "build",
        "test",
        "pytest",
        "powershell",
        "shell",
        "npm",
        "workflow",
        "command",
        "run",
    }
    return sorted(terms, key=len, reverse=True)


def _skill_synonym_items() -> list[tuple[str, list[str]]]:
    return [
        (term, _skill_term_synonyms(term))
        for term in _skill_positive_marker_terms()
        if _skill_term_synonyms(term)
    ]


def _skill_domain_match_score(
    skill: LocalSkill,
    query: str,
    negated_terms: set[str],
) -> tuple[float, list[str]]:
    query_lower = query.lower()
    skill_text = " ".join(
        str(value or "")
        for value in [
            skill.name,
            skill.metadata.get("description"),
            skill.metadata.get("when_to_use"),
            " ".join(skill.metadata.get("allowed_tools") or []),
            " ".join(skill.metadata.get("arguments") or []),
            skill.body[:4000],
        ]
    ).lower()
    domains = [
        (
            "verification_workflow",
            ["验证", "校验", "检查", "verify", "verification", "validation", "test", "build"],
            ["verify", "verification", "validation", "test", "build", "pytest", "npm"],
            0.18,
        ),
        (
            "shell_command",
            ["powershell", "shell", "命令", "终端", "运行", "command"],
            ["powershell", "pwsh", "shell", "command", "run_shell_command"],
            0.12,
        ),
        (
            "frontend_build",
            ["前端", "npm", "build", "构建"],
            ["frontend", "npm", "build", "node"],
            0.1,
        ),
        (
            "python_pytest",
            ["pytest", "测试", "python"],
            ["pytest", "python", "test"],
            0.08,
        ),
    ]
    score = 0.0
    matched: list[str] = []
    for name, query_markers, skill_markers, weight in domains:
        positive_query_markers = [marker for marker in query_markers if marker not in negated_terms]
        positive_skill_markers = [marker for marker in skill_markers if marker not in negated_terms]
        if positive_query_markers and any(
            marker in query_lower for marker in positive_query_markers
        ) and any(marker in skill_text for marker in positive_skill_markers):
            score += weight
            matched.append(name)
    return min(score, 0.35), matched


def _skill_matched_reason(
    skill: LocalSkill,
    matched_terms: list[str],
    matched_fields: list[str],
) -> str:
    if not matched_terms:
        return f"{skill.name} matched by fallback ordering."
    return (
        f"{skill.name} matched terms {', '.join(matched_terms[:8])} "
        f"in {', '.join(matched_fields[:5])}."
    )


def _skill_markdown_from_input(skill_name: str, tool_input: dict[str, Any]) -> str:
    description = _one_line(
        str(tool_input.get("description") or f"Reusable workflow captured as {skill_name}.")
    )
    when_to_use = _one_line(
        str(
            tool_input.get("when_to_use")
            or f"Use when the user asks to run the {skill_name.replace('-', ' ')} workflow."
        )
    )
    allowed_tools = _string_list(tool_input.get("allowed_tools")) or ["read_file"]
    arguments = _string_list(tool_input.get("arguments"))
    argument_hint = str(tool_input.get("argument_hint") or "").strip()
    steps = tool_input.get("steps")
    success_criteria = _string_list(tool_input.get("success_criteria"))
    human_checkpoints = _string_list(tool_input.get("human_checkpoints"))
    reason = str(tool_input.get("reason") or "").strip()

    lines: list[str] = [
        "---",
        f"name: {skill_name}",
        f"description: {description}",
        "allowed-tools:",
        *[f"  - {tool}" for tool in allowed_tools],
        f"when_to_use: {when_to_use}",
    ]
    if argument_hint:
        lines.append(f'argument-hint: "{argument_hint}"')
    if arguments:
        lines.append("arguments:")
        lines.extend(f"  - {argument}" for argument in arguments)
    lines.extend(["context: inline", "version: 1", "---", "", f"# {_skill_title(skill_name)}", ""])
    lines.extend(["## Goal", "", description, ""])
    if arguments:
        lines.extend(["## Inputs", ""])
        lines.extend(
            f"- `${argument}`: Provide the {argument.replace('_', ' ')}."
            for argument in arguments
        )
        lines.append("")
    if reason:
        lines.extend(["## Capture Notes", "", reason, ""])
    lines.extend(["## Steps", ""])
    rendered_steps = _render_skill_steps(steps, success_criteria, human_checkpoints)
    lines.extend(rendered_steps)
    return "\n".join(lines).rstrip() + "\n"


def _render_skill_steps(
    steps: Any,
    success_criteria: list[str],
    human_checkpoints: list[str],
) -> list[str]:
    if isinstance(steps, list) and steps:
        rendered: list[str] = []
        for index, raw_step in enumerate(steps, start=1):
            if isinstance(raw_step, dict):
                title = _one_line(
                    str(raw_step.get("title") or raw_step.get("name") or f"Step {index}")
                )
                body = str(
                    raw_step.get("description")
                    or raw_step.get("body")
                    or "Execute this step carefully."
                ).strip()
                criteria = _string_list(raw_step.get("success_criteria")) or success_criteria
                artifacts = _string_list(raw_step.get("artifacts"))
                checkpoint = str(raw_step.get("human_checkpoint") or "").strip()
                rules = _string_list(raw_step.get("rules"))
            else:
                title = f"Step {index}"
                body = str(raw_step).strip() or "Execute this step carefully."
                criteria = success_criteria
                artifacts = []
                checkpoint = ""
                rules = []
            rendered.extend([f"### {index}. {title}", body, "", "**Success criteria**:"])
            rendered.extend(
                f"- {item}"
                for item in (criteria or ["The step is complete and its result is verified."])
            )
            if artifacts:
                rendered.extend(["", "**Artifacts**:", *[f"- {item}" for item in artifacts]])
            if checkpoint:
                rendered.extend(["", "**Human checkpoint**:", f"- {checkpoint}"])
            if rules:
                rendered.extend(["", "**Rules**:", *[f"- {item}" for item in rules]])
            rendered.append("")
        return rendered
    rendered = [
        "### 1. Understand the request",
        "Identify the user goal, required inputs, constraints, and reusable parts of the workflow.",
        "",
        "**Success criteria**:",
        "- The goal and constraints are explicit before making changes.",
        "",
        "### 2. Execute the workflow",
        (
            "Use the minimum necessary tools and preserve any project-specific rules "
            "captured in this skill."
        ),
        "",
        "**Success criteria**:",
    ]
    rendered.extend(
        f"- {item}"
        for item in (success_criteria or ["The requested artifact is produced and verified."])
    )
    if human_checkpoints:
        rendered.extend(["", "**Human checkpoint**:", *[f"- {item}" for item in human_checkpoints]])
    rendered.append("")
    return rendered


def _one_line(value: str) -> str:
    return re.sub(r"\s+", " ", value.strip()).replace('"', "'")[:240]


def _skill_title(skill_name: str) -> str:
    return " ".join(part.capitalize() for part in re.split(r"[-_]+", skill_name) if part)


def _text_diff_review(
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
        "updated": operation in {"update", "edit", "patch"},
        "deleted": operation == "delete",
        "has_changes": original != updated,
        "changed_lines": _changed_line_count(diff),
    }


def _changed_line_count(diff: str) -> int:
    return sum(
        1
        for line in diff.splitlines()
        if line.startswith(("+", "-")) and not line.startswith(("+++", "---"))
    )


def _display_skill_path(workspace_root: str, path: Path) -> str:
    resolved_workspace = Path(workspace_root).expanduser().resolve()
    try:
        return str(path.resolve().relative_to(resolved_workspace))
    except ValueError:
        return str(path)


def _skill_manage_payload(
    *,
    action: str,
    skill_name: str,
    scope: str,
    target_path: Path,
    summary: str,
    created: bool,
    updated: bool,
    deleted: bool,
    started: float,
    diff_review: dict[str, Any] | None = None,
    content: str | None = None,
    meta_path: Path | None = None,
    extra: dict[str, Any] | None = None,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "tool_name": "skill_manage",
        "canonical_tool_name": "skill_manage",
        "requested_tool_name": "skill_manage",
        "summary": summary,
        "action": action,
        "operation": action,
        "skill_name": skill_name,
        "scope": scope,
        "source": scope,
        "path": str(target_path),
        "skill_path": str(target_path),
        "target_path": str(target_path),
        "created": created,
        "updated": updated,
        "deleted": deleted,
        "duration_ms": round((time.perf_counter() - started) * 1000, 3),
    }
    if diff_review is not None:
        payload["diff"] = diff_review["diff"]
        payload["diff_review"] = diff_review
        payload["changed_lines"] = diff_review["changed_lines"]
    if content is not None:
        payload["content"] = content
        payload["content_length"] = len(content)
        frontmatter, _body = _parse_frontmatter(content)
        payload["allowed_tools"] = _string_list(frontmatter.get("allowed-tools"))
        payload["when_to_use"] = frontmatter.get("when_to_use")
        payload["description"] = frontmatter.get("description")
    if meta_path is not None:
        payload["meta_path"] = str(meta_path)
    if extra:
        payload.update(extra)
    return payload


def _skill_manage_error(
    *,
    action: str,
    skill_name: str,
    scope: str,
    target_path: Path,
    summary: str,
    error: str,
    started: float,
    extra: dict[str, Any] | None = None,
) -> ToolResult:
    return ToolResult(
        success=False,
        content=summary,
        display_content=summary,
        payload=_skill_manage_payload(
            action=action,
            skill_name=skill_name,
            scope=scope,
            target_path=target_path,
            summary=summary,
            created=False,
            updated=False,
            deleted=False,
            started=started,
            extra=extra,
        ),
        error=error,
    )


def _record_skill_usage(
    meta_path: Path,
    skill_name: str,
    tool_input: dict[str, Any],
) -> dict[str, Any]:
    now = datetime.now(UTC).isoformat()
    data = _read_json_object(meta_path)
    result = str(tool_input.get("result") or "neutral").strip().lower()
    if result not in {"success", "failure", "neutral"}:
        raise ToolValidationError("result must be success, failure, or neutral")
    run_id = str(tool_input.get("run_id") or tool_input.get("source_run_id") or "").strip()
    source_run_ids = data.get("source_run_ids")
    if not isinstance(source_run_ids, list):
        source_run_ids = []
    if run_id and run_id not in source_run_ids:
        source_run_ids.append(run_id)
    data.update(
        {
            "skill_name": skill_name,
            "created_at": data.get("created_at") or now,
            "updated_at": now,
            "last_used_at": now,
            "source_run_ids": source_run_ids,
            "usage_count": int(data.get("usage_count") or 0) + 1,
            "success_count": int(data.get("success_count") or 0)
            + (1 if result == "success" else 0),
            "failure_count": int(data.get("failure_count") or 0)
            + (1 if result == "failure" else 0),
            "last_usage_result": result,
            "last_usage_run_id": run_id,
            "last_matched_reason": str(
                tool_input.get("matched_reason") or data.get("last_matched_reason") or ""
            ),
            "status": data.get("status") or "active",
            "origin": data.get("origin") or "agent_created",
        }
    )
    if tool_input.get("reason"):
        data["last_update_reason"] = str(tool_input["reason"])
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    return {
        "usage": data,
        "usage_count": data["usage_count"],
        "success_count": data["success_count"],
        "failure_count": data["failure_count"],
        "last_used_at": data["last_used_at"],
        "last_usage_result": result,
    }


def _write_skill_meta(
    meta_path: Path,
    skill_name: str,
    tool_input: dict[str, Any],
    *,
    created: bool,
) -> None:
    now = datetime.now(UTC).isoformat()
    data = _read_json_object(meta_path)
    source_run_id = str(tool_input.get("source_run_id") or "").strip()
    source_run_ids = data.get("source_run_ids")
    if not isinstance(source_run_ids, list):
        source_run_ids = []
    if source_run_id and source_run_id not in source_run_ids:
        source_run_ids.append(source_run_id)
    data.update(
        {
            "skill_name": skill_name,
            "created_at": data.get("created_at") or now,
            "updated_at": now,
            "last_used_at": data.get("last_used_at"),
            "source_run_ids": source_run_ids,
            "usage_count": int(data.get("usage_count") or 0),
            "success_count": int(data.get("success_count") or 0),
            "failure_count": int(data.get("failure_count") or 0),
            "patch_count": int(data.get("patch_count") or 0)
            + (1 if str(tool_input.get("action") or "") == "patch" else 0),
            "status": data.get("status") or "active",
            "origin": data.get("origin") or "agent_created",
            "last_candidate_reason": str(
                tool_input.get("reason") or data.get("last_candidate_reason") or ""
            ),
            "last_update_reason": (
                str(tool_input.get("reason") or "")
                if not created
                else data.get("last_update_reason", "")
            ),
        }
    )
    meta_path.parent.mkdir(parents=True, exist_ok=True)
    meta_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def _remove_empty_skill_dir(skill_dir: Path) -> None:
    try:
        skill_dir.rmdir()
    except OSError:
        pass


def _with_read_db(context: Any, callback: Any) -> ToolResult:
    if getattr(context, "db_session", None) is not None:
        return callback(context.db_session)
    with SessionLocal() as db:
        return callback(db)


def _build_skill_candidate_from_events(
    events: list[AgentEventTable],
    *,
    run: AgentRunTable,
    user_description: str,
    scope: str,
    min_tool_calls: int,
    min_steps: int,
    force: bool,
) -> dict[str, Any]:
    decoded = [(event, _decode_json_object(event.payload_json)) for event in events]
    tool_calls = [(event, payload) for event, payload in decoded if event.kind == "tool_call"]
    tool_results = [(event, payload) for event, payload in decoded if event.kind == "tool_result"]
    approval_rejections = [
        payload
        for event, payload in decoded
        if event.kind == "approval_resolved"
        and str(payload.get("decision") or "").lower() in {"reject", "rejected", "deny", "denied"}
    ]
    errors = [event for event, _payload in decoded if event.kind == "error"]
    successful = str(run.status) == "completed" and not errors and not approval_rejections
    has_executed_workflow = bool(tool_calls)
    has_validation_evidence = _has_validation_evidence(tool_results)
    step_count = len(
        {int(payload.get("step") or 0) for _event, payload in decoded if payload.get("step")}
    )
    if step_count == 0:
        step_count = len(
            [
                event
                for event, _payload in decoded
                if event.kind in {"model_before", "model_after", "runtime_hook"}
            ]
        )
    complex_enough = len(tool_calls) >= min_tool_calls or step_count >= min_steps
    raw_reusable_signal = _has_reusable_signal(events, tool_calls, user_description)
    user_described_signal = raw_reusable_signal and not has_executed_workflow
    reusable_signal = raw_reusable_signal and has_executed_workflow
    should_propose = force or (successful and (complex_enough or raw_reusable_signal))
    candidate_kind = (
        "executed_workflow" if has_executed_workflow else "user_described_draft"
    )

    allowed_tools = _candidate_allowed_tools(tool_calls)
    title_source = user_description or _first_event_content(events, "user_message") or run.id
    name = _candidate_skill_name(title_source)
    description = _candidate_description(title_source, tool_calls)
    when_to_use = _candidate_when_to_use(title_source)
    steps = _candidate_steps(tool_calls, tool_results)
    success_criteria = _candidate_success_criteria(tool_results)
    reason = _candidate_reason(
        successful=successful,
        tool_call_count=len(tool_calls),
        step_count=step_count,
        reusable_signal=reusable_signal,
        forced=force,
    )
    draft_input = {
        "description": description,
        "when_to_use": when_to_use,
        "allowed_tools": allowed_tools,
        "steps": steps,
        "success_criteria": success_criteria,
        "reason": reason,
        "source_run_id": run.id,
    }
    draft_markdown = _skill_markdown_from_input(name, draft_input)
    safety_review = _skill_content_safety(draft_markdown)
    if safety_review["blocked"] and not force:
        should_propose = False
        reason = "skill 候选草稿未通过安全审查：" + "，".join(safety_review["findings"])
    target_path = _skill_write_root(".", scope if scope in {"project", "user"} else "project")
    if scope == "project":
        target_path = Path(".codeagent") / "skills"
    target_path = target_path / name / "SKILL.md"
    confidence = _candidate_confidence(
        successful=successful,
        complex_enough=complex_enough,
        reusable_signal=raw_reusable_signal,
        tool_call_count=len(tool_calls),
    )
    if candidate_kind == "user_described_draft":
        confidence = min(confidence, 0.45)
    return {
        "event_type": "skill_candidate",
        "should_propose": should_propose,
        "summary": (
            f"检测到可复用流程，已生成 skill 候选：{name}"
            if should_propose
            else f"当前 run 不满足自动沉淀条件：{reason}"
        ),
        "skill_name": name,
        "scope": scope if scope in {"project", "user"} else "project",
        "reason": reason,
        "confidence": confidence,
        "source_run_id": run.id,
        "session_id": run.session_id,
        "target_path": str(target_path),
        "draft_markdown": draft_markdown,
        "description": description,
        "when_to_use": when_to_use,
        "argument_hint": "",
        "arguments": [],
        "allowed_tools": allowed_tools,
        "steps": steps,
        "success_criteria": success_criteria,
        "human_checkpoints": [],
        "tool_call_count": len(tool_calls),
        "step_count": step_count,
        "successful": successful,
        "complex_enough": complex_enough,
        "reusable_signal": reusable_signal,
        "user_described_signal": user_described_signal,
        "candidate_kind": candidate_kind,
        "draft_only": candidate_kind == "user_described_draft",
        "needs_human_authoring": candidate_kind == "user_described_draft",
        "has_executed_workflow": has_executed_workflow,
        "has_validation_evidence": has_validation_evidence,
        "run_evidence": {
            "has_executed_workflow": has_executed_workflow,
            "has_validation_evidence": has_validation_evidence,
            "tool_call_count": len(tool_calls),
            "step_count": step_count,
        },
        "safety_review": safety_review,
    }


def _decode_json_object(value: str) -> dict[str, Any]:
    try:
        decoded = json.loads(value or "{}")
    except json.JSONDecodeError:
        return {}
    return decoded if isinstance(decoded, dict) else {}


def _has_reusable_signal(
    events: list[AgentEventTable],
    tool_calls: list[tuple[AgentEventTable, dict[str, Any]]],
    user_description: str,
) -> bool:
    text = "\n".join([user_description, *[event.content for event in events]]).lower()
    trigger_words = [
        "下次",
        "复用",
        "记住",
        "沉淀",
        "skill",
        "技能",
        "workflow",
        "流程",
        "again",
        "reuse",
    ]
    if any(word in text for word in trigger_words):
        return True
    tool_names = {
        str(payload.get("tool_name") or payload.get("name") or "")
        for _event, payload in tool_calls
    }
    has_read = bool(tool_names & {"read_file", "grep_project", "glob_files", "list_project_files"})
    has_write = bool(tool_names & {"write_file", "edit_file", "skill_manage"})
    has_verify = bool(tool_names & {"run_shell_command", "structured_output"})
    return has_read and has_write and has_verify


def _has_validation_evidence(
    tool_results: list[tuple[AgentEventTable, dict[str, Any]]],
) -> bool:
    for event, payload in tool_results:
        text = " ".join(
            str(value or "")
            for value in [
                event.content,
                payload.get("summary"),
                payload.get("stdout"),
                payload.get("stderr"),
                payload.get("exit_code"),
            ]
        ).lower()
        if any(
            marker in text
            for marker in [
                "passed",
                "success",
                "exit_code=0",
                "exit code 0",
                "exit_code 0",
                "pytest",
                "npm build",
                "verified",
                "验证通过",
                "测试通过",
            ]
        ):
            return True
    return False


def _candidate_allowed_tools(
    tool_calls: list[tuple[AgentEventTable, dict[str, Any]]],
) -> list[str]:
    names: list[str] = []
    for event, payload in tool_calls:
        name = str(
            payload.get("canonical_tool_name")
            or payload.get("tool_name")
            or payload.get("name")
            or event.content.split(":", 1)[0]
        ).strip()
        if name and name not in names:
            names.append(name)
    return names or ["read_file"]


def _candidate_skill_name(value: str) -> str:
    ascii_slug = re.sub(r"[^a-zA-Z0-9]+", "-", value.lower()).strip("-")
    if ascii_slug:
        return _validate_skill_slug(ascii_slug[:60].strip("-") or "captured-workflow")
    digest = hashlib.sha1(value.encode("utf-8", errors="ignore")).hexdigest()[:8]
    return f"captured-workflow-{digest}"


def _candidate_description(
    title_source: str,
    tool_calls: list[tuple[AgentEventTable, dict[str, Any]]],
) -> str:
    source = _one_line(title_source) or "Captured reusable workflow"
    if len(tool_calls) > 0:
        return f"Reusable workflow for: {source}"
    return source


def _candidate_when_to_use(title_source: str) -> str:
    source = _one_line(title_source) or "this workflow"
    return f"Use when the user asks to repeat or adapt this workflow: {source}"


def _candidate_steps(
    tool_calls: list[tuple[AgentEventTable, dict[str, Any]]],
    tool_results: list[tuple[AgentEventTable, dict[str, Any]]],
) -> list[dict[str, Any]]:
    result_by_id = {
        str(payload.get("tool_call_id") or payload.get("id") or ""): (event, payload)
        for event, payload in tool_results
    }
    steps: list[dict[str, Any]] = []
    for index, (event, payload) in enumerate(tool_calls[:8], start=1):
        tool_name = str(
            payload.get("canonical_tool_name")
            or payload.get("tool_name")
            or payload.get("name")
            or "tool"
        )
        tool_call_id = str(payload.get("tool_call_id") or payload.get("id") or "")
        result_payload = result_by_id.get(tool_call_id, (None, {}))[1]
        summary = str(payload.get("summary") or event.content or f"Run {tool_name}")
        success = str(result_payload.get("summary") or "The tool result is reviewed and usable.")
        steps.append(
            {
                "title": f"Use {tool_name}",
                "description": summary,
                "success_criteria": [success],
                "artifacts": _candidate_artifacts(result_payload),
            }
        )
        if index >= 8:
            break
    if steps:
        return steps
    return [
        {
            "title": "Run the captured workflow",
            "description": (
                "Turn the user's described process into concrete steps before saving "
                "or reusing this skill."
            ),
            "success_criteria": [
                "A human reviews and completes the draft with executable, verified steps."
            ],
        }
    ]


def _candidate_artifacts(payload: dict[str, Any]) -> list[str]:
    artifacts: list[str] = []
    for key in ["target_path", "path", "output_path"]:
        value = payload.get(key)
        if value:
            artifacts.append(f"{key}: {value}")
    if payload.get("changed_lines") is not None:
        artifacts.append(f"changed_lines: {payload['changed_lines']}")
    return artifacts


def _candidate_success_criteria(
    tool_results: list[tuple[AgentEventTable, dict[str, Any]]],
) -> list[str]:
    criteria: list[str] = []
    for _event, payload in tool_results:
        summary = str(payload.get("summary") or "").strip()
        if summary and summary not in criteria:
            criteria.append(summary)
        if len(criteria) >= 5:
            break
    return criteria or ["The workflow finishes successfully and the result is verified."]


def _candidate_reason(
    *,
    successful: bool,
    tool_call_count: int,
    step_count: int,
    reusable_signal: bool,
    forced: bool,
) -> str:
    if forced:
        return "force=true，按请求生成 skill 候选。"
    if not successful:
        return "run 未成功完成，暂不自动沉淀。"
    parts = [f"tool_call_count={tool_call_count}", f"step_count={step_count}"]
    if reusable_signal:
        parts.append("检测到复用/纠偏/读写验证信号")
    return "成功 run 满足复杂流程沉淀启发式：" + "，".join(parts)


def _candidate_confidence(
    *,
    successful: bool,
    complex_enough: bool,
    reusable_signal: bool,
    tool_call_count: int,
) -> float:
    score = 0.15
    if successful:
        score += 0.35
    if complex_enough:
        score += 0.25
    if reusable_signal:
        score += 0.15
    score += min(tool_call_count, 8) * 0.01
    return round(min(score, 0.95), 2)


def _first_event_content(events: list[AgentEventTable], kind: str) -> str:
    for event in events:
        if event.kind == kind and event.content.strip():
            return event.content.strip()
    return ""
