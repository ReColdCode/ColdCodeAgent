from __future__ import annotations

import re
from dataclasses import dataclass, field

from app.core.config import settings
from app.services.context.models import AgentContext


@dataclass(frozen=True)
class PostCompactRestoreResult:
    restored_sections: list[str] = field(default_factory=list)
    restored_section_count: int = 0
    restored_files: list[dict[str, object]] = field(default_factory=list)
    restored_attachments: list[dict[str, object]] = field(default_factory=list)
    restored_tool_outputs: list[dict[str, object]] = field(default_factory=list)
    diagnostics: dict[str, object] = field(default_factory=dict)


class PostCompactRestoreService:
    def restore_sections(self, context: AgentContext, recent_context: list[str]) -> PostCompactRestoreResult:
        restored: list[str] = []
        rendered = "\n".join(recent_context)
        section_markers = {
            "restored_runtime_env": "运行环境:",
            "restored_instruction_memory": "项目/用户指令记忆:",
            "restored_memory_policy": "记忆策略:",
            "restored_memory_index": "MEMORY.md",
            "restored_selected_memory_files": "按需加载的自动记忆文件:",
            "restored_handoff": "线程交接上下文:",
            "restored_attachments": "附件:",
            "restored_task_frame": "关键保护上下文:",
            "restored_recent_tool_observations": "recent_tool_result:",
            "restored_key_file_context": "关键文件上下文:",
        }
        for key, marker in section_markers.items():
            if marker in rendered:
                restored.append(key)
        attachment_count = len(getattr(context.attachment_context, "attachments", []) or [])
        restored_files = self._restore_file_references(rendered)
        restored_tool_outputs = self._restore_tool_outputs(rendered)
        restored_attachments = self._restore_attachment_references(context)
        if attachment_count and "restored_attachments" not in restored:
            restored.append("restored_attachments_reference_only")
        return PostCompactRestoreResult(
            restored_sections=restored,
            restored_section_count=len(restored),
            restored_files=restored_files,
            restored_attachments=restored_attachments,
            restored_tool_outputs=restored_tool_outputs,
            diagnostics={
                "source": "post_compact_restore_v1",
                "post_compact_max_files_to_restore": settings.post_compact_max_files_to_restore,
                "post_compact_max_tokens_per_file": settings.post_compact_max_tokens_per_file,
                "post_compact_token_budget": settings.post_compact_token_budget,
                "post_compact_max_skills_to_restore": settings.post_compact_max_skills_to_restore,
                "post_compact_max_tokens_per_skill": settings.post_compact_max_tokens_per_skill,
                "post_compact_skills_token_budget": settings.post_compact_skills_token_budget,
                "post_compact_max_attachments_to_restore": settings.post_compact_max_attachments_to_restore,
                "attachment_count": attachment_count,
                "restored_file_count": len(restored_files),
                "restored_attachment_count": len(restored_attachments),
                "restored_tool_output_count": len(restored_tool_outputs),
            },
        )

    @staticmethod
    def _restore_file_references(content: str) -> list[dict[str, object]]:
        pattern = (
            r"(?P<path>(?:[A-Za-z]:)?(?:[\\/]|\.{1,2}[\\/])?"
            r"[\w .@-]+(?:[\\/][\w .@-]+)+\.[A-Za-z0-9_+-]+)"
        )
        seen: set[str] = set()
        files: list[dict[str, object]] = []
        for match in re.finditer(pattern, content):
            path = match.group("path").strip(".,:;()[]{}\"'`<>")
            if path in seen:
                continue
            seen.add(path)
            files.append(
                {
                    "path": path,
                    "restored_as": "reference",
                    "max_tokens": settings.post_compact_max_tokens_per_file,
                }
            )
            if len(files) >= settings.post_compact_max_files_to_restore:
                break
        return files

    @staticmethod
    def _restore_tool_outputs(content: str) -> list[dict[str, object]]:
        outputs: list[dict[str, object]] = []
        for line in content.splitlines():
            if "Full output saved to:" not in line:
                continue
            path = line.split("Full output saved to:", 1)[1].strip()
            if path:
                outputs.append({"path": path, "restored_as": "persisted_tool_output_reference"})
        return outputs

    @staticmethod
    def _restore_attachment_references(context: AgentContext) -> list[dict[str, object]]:
        attachments = getattr(context.attachment_context, "attachments", []) or []
        restored: list[dict[str, object]] = []
        for index, item in enumerate(attachments[: settings.post_compact_max_attachments_to_restore]):
            restored.append(
                {
                    "index": index,
                    "summary": str(item)[:240],
                    "restored_as": "attachment_context",
                }
            )
        return restored
