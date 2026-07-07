from __future__ import annotations

import json
import logging
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.events import append_event, decode_event_payload
from app.agent.state import AgentEventKind, AgentRunStatus
from app.core.config import settings
from app.db.tables import AgentEventTable, AgentRunTable, ChatMessageTable
from app.services.memory.extractor import MemoryExtractionChange, MemoryExtractionResult
from app.services.memory.memdir import VALID_MEMORY_TYPES, MemoryDirectoryService
from app.services.memory.memdir_retriever import MemoryDirectoryRetriever

logger = logging.getLogger("app.services.memory.turn_end_extractor")


@dataclass(frozen=True)
class TurnEndMemoryExtractionResult:
    triggered: bool
    changes: list[MemoryExtractionChange] = field(default_factory=list)
    diagnostics: dict[str, Any] = field(default_factory=dict)


class TurnEndMemoryExtractor:
    def __init__(
        self,
        *,
        memory_directory: MemoryDirectoryService | None = None,
    ) -> None:
        self.memory_directory = memory_directory or MemoryDirectoryService()

    def run_after_turn(
        self,
        db: Session,
        *,
        session_id: str,
        run_id: str,
        workspace_root: str | Path | None,
    ) -> TurnEndMemoryExtractionResult:
        run = db.get(AgentRunTable, run_id)
        if not run or run.status != AgentRunStatus.COMPLETED.value:
            return self._result(False, "run_not_completed")
        if not settings.memory_extractor_enable:
            result = self._result(True, "memory_extractor_disabled")
            self._append_event(db, session_id=session_id, run_id=run_id, result=result)
            return result

        current_messages = self._run_messages(db, session_id=session_id, run_id=run_id)
        user_text = current_messages.get("user", "")
        assistant_text = current_messages.get("assistant", "")
        if not user_text or not assistant_text:
            result = self._result(False, "no_visible_turn_messages")
            return result
        if MemoryDirectoryRetriever.query_disables_memory(user_text):
            result = self._result(True, "memory_disabled_by_user", skip_reasons=["memory_disabled_by_user"])
            self._append_event(db, session_id=session_id, run_id=run_id, result=result)
            return result
        if self._run_already_wrote_memory(db, run_id=run_id):
            result = self._result(True, "main_path_already_wrote_memory", skip_reasons=["main_path_already_wrote_memory"])
            self._append_event(db, session_id=session_id, run_id=run_id, result=result)
            return result
        if not settings.memory_extractor_model_key:
            result = self._result(True, "model_config_missing", skip_reasons=["model_config_missing"])
            self._append_event(db, session_id=session_id, run_id=run_id, result=result)
            return result

        try:
            payload = self._call_model(
                user_text=user_text,
                assistant_text=assistant_text,
                tool_summaries=self._tool_summaries(db, run_id=run_id),
                workspace_root=workspace_root,
            )
            result = self._apply_payload(
                payload,
                workspace_root=workspace_root,
                session_id=session_id,
                run_id=run_id,
            )
        except Exception as exc:
            logger.warning("turn_end_memory_extractor_failed run_id=%s reason=%s", run_id, exc)
            result = self._result(True, "model_or_validation_failed", skip_reasons=[str(exc)])
        self._append_event(db, session_id=session_id, run_id=run_id, result=result)
        return result

    def _call_model(
        self,
        *,
        user_text: str,
        assistant_text: str,
        tool_summaries: list[str],
        workspace_root: str | Path | None,
    ) -> dict[str, Any]:
        from app.services.runtime_services import runtime_services

        entrypoint = self.memory_directory.load_entrypoint(workspace_root)
        manifest = [
            {
                "filename": header.filename,
                "type": header.type,
                "title": header.title,
                "description": header.description,
                "keywords": header.keywords or [],
                "updated_at": header.mtime,
            }
            for header in self.memory_directory.scan_memory_files(workspace_root)
            if header.status == "active"
        ]
        instruction_result = runtime_services.instruction_memory_loader.load(
            workspace_root=workspace_root,
            current_dir=workspace_root,
            include_local=True,
        )
        policy = runtime_services.memory_policy_prompt.render(
            workspace_root=workspace_root,
            instruction_memory_result=instruction_result,
        )
        body = {
            "model": settings.memory_extractor_model_name,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You extract durable long-term memories after an agent turn. "
                        "Return JSON only. Do not invent facts. Do not save temporary tasks, "
                        "tool requests, handoff package bodies, code snapshots, or anything already "
                        "covered by CLAUDE.md. Prefer skip when uncertain."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "memory_policy": policy,
                            "user_message": user_text,
                            "assistant_message": assistant_text,
                            "tool_summaries": tool_summaries,
                            "memory_index": entrypoint.content,
                            "memory_manifest": manifest,
                            "output_schema": {
                                "candidates": [
                                    {
                                        "action": "create|update|forget|skip",
                                        "memory_type": "user|feedback|project|reference",
                                        "target_file": "optional existing filename",
                                        "title": "short title",
                                        "description": "short description",
                                        "keywords": ["keyword"],
                                        "content": "markdown body",
                                        "reason": "why",
                                        "skip_reason": "when skipped",
                                    }
                                ]
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        endpoint = settings.memory_extractor_model_base.rstrip("/") + "/chat/completions"
        max_attempts = max(1, settings.memory_extractor_model_retries + 1)
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            request = urllib.request.Request(
                endpoint,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {settings.memory_extractor_model_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=settings.memory_extractor_model_timeout,
                ) as response:
                    raw = response.read().decode("utf-8")
                data = json.loads(raw)
                content = data["choices"][0]["message"]["content"]
                return json.loads(content)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError) as exc:
                last_error = exc
                if attempt >= max_attempts:
                    break
                time.sleep(min(0.2 * attempt, 1.0))
        raise RuntimeError(last_error or "turn-end memory extractor failed")

    def _apply_payload(
        self,
        payload: dict[str, Any],
        *,
        workspace_root: str | Path | None,
        session_id: str,
        run_id: str,
    ) -> TurnEndMemoryExtractionResult:
        candidates = payload.get("candidates") or []
        if not isinstance(candidates, list):
            return self._result(True, "invalid_candidates", skip_reasons=["invalid_candidates"])
        changes: list[MemoryExtractionChange] = []
        skipped: list[str] = []
        updated_count = 0
        for item in candidates:
            if not isinstance(item, dict):
                skipped.append("candidate_not_object")
                continue
            action = str(item.get("action") or "skip")
            if action == "skip":
                skipped.append(str(item.get("skip_reason") or item.get("reason") or "model_skipped"))
                continue
            memory_type = str(item.get("memory_type") or "")
            if memory_type not in VALID_MEMORY_TYPES:
                skipped.append("invalid_memory_type")
                continue
            content = str(item.get("content") or "").strip()
            if action in {"create", "update"} and not content:
                skipped.append("empty_content")
                continue
            if action == "forget":
                result = self.memory_directory.forget_memory(
                    workspace_root=workspace_root,
                    query=str(item.get("target_file") or item.get("title") or item.get("description") or ""),
                )
                for path in result.deleted_files:
                    changes.append(MemoryExtractionChange("deleted_file", None, "memdir", path))
                continue
            header = self.memory_directory.write_memory_file(
                workspace_root=workspace_root,
                memory_type=memory_type,  # type: ignore[arg-type]
                name=str(item.get("title") or item.get("description") or memory_type),
                description=str(item.get("description") or item.get("title") or content[:120]),
                content=content,
                hook=str(item.get("description") or item.get("title") or ""),
                keywords=self._keywords(item.get("keywords")),
                confidence=self._confidence(item.get("confidence")),
                source_session_id=session_id,
                source_run_id=run_id,
            )
            updated_count += 1 if action == "update" else 0
            changes.append(
                MemoryExtractionChange(
                    "written_file" if action == "create" else "updated",
                    None,
                    header.type,
                    header.path,
                    scope="long_term",
                    promotion_reason=str(item.get("reason") or "turn_end_model_extractor"),
                    confidence=header.confidence or 0.82,
                )
            )
        return TurnEndMemoryExtractionResult(
            triggered=True,
            changes=changes,
            diagnostics={
                "extractor_mode": "turn_end_model_v1",
                "model_name": settings.memory_extractor_model_name,
                "candidate_count": len(candidates),
                "accepted_count": len(changes),
                "file_write_count": sum(1 for change in changes if change.action == "written_file"),
                "updated_file_count": updated_count,
                "skipped_count": len(skipped),
                "skip_reasons": skipped,
                "target_memory_files": [change.content for change in changes],
            },
        )

    @staticmethod
    def _run_messages(db: Session, *, session_id: str, run_id: str) -> dict[str, str]:
        db.flush()
        user_event = db.scalar(
            select(AgentEventTable)
            .where(AgentEventTable.run_id == run_id)
            .where(AgentEventTable.kind == "user_message")
            .order_by(AgentEventTable.sequence.desc())
            .limit(1)
        )
        assistant_event = db.scalar(
            select(AgentEventTable)
            .where(AgentEventTable.run_id == run_id)
            .where(AgentEventTable.kind == "assistant_message")
            .order_by(AgentEventTable.sequence.desc())
            .limit(1)
        )
        user_text = user_event.content if user_event else ""
        assistant_text = assistant_event.content if assistant_event else ""
        if not user_text:
            latest_user = db.scalar(
                select(ChatMessageTable)
                .where(ChatMessageTable.session_id == session_id)
                .where(ChatMessageTable.role == "user")
                .order_by(ChatMessageTable.created_at.desc())
                .limit(1)
            )
            user_text = latest_user.content if latest_user else ""
        if not assistant_text:
            latest_assistant = db.scalar(
                select(ChatMessageTable)
                .where(ChatMessageTable.session_id == session_id)
                .where(ChatMessageTable.role == "assistant")
                .order_by(ChatMessageTable.created_at.desc())
                .limit(1)
            )
            assistant_text = latest_assistant.content if latest_assistant else ""
        return {"user": user_text or "", "assistant": assistant_text or ""}

    @staticmethod
    def _tool_summaries(db: Session, *, run_id: str) -> list[str]:
        events = list(
            db.scalars(
                select(AgentEventTable)
                .where(AgentEventTable.run_id == run_id)
                .where(AgentEventTable.kind.in_(["tool_call", "tool_result"]))
                .order_by(AgentEventTable.sequence)
                .limit(12)
            )
        )
        summaries: list[str] = []
        for event in events:
            payload = decode_event_payload(event)
            summary = payload.get("summary") if isinstance(payload, dict) else None
            summaries.append(f"{event.kind}: {summary or event.content[:240]}")
        return summaries

    @staticmethod
    def _run_already_wrote_memory(db: Session, *, run_id: str) -> bool:
        events = list(
            db.scalars(
                select(AgentEventTable)
                .where(AgentEventTable.run_id == run_id)
                .where(AgentEventTable.kind == AgentEventKind.MEMORY_EXTRACTED.value)
            )
        )
        for event in events:
            payload = decode_event_payload(event)
            if isinstance(payload, dict) and int(payload.get("memory_write_count") or 0) > 0:
                return True
        return False

    @staticmethod
    def _keywords(value: Any) -> list[str]:
        if isinstance(value, list):
            return [str(item) for item in value if str(item).strip()][:24]
        text = str(value or "")
        return [word for word in re.findall(r"[\w\u4e00-\u9fff]+", text.lower()) if len(word) >= 2][:24]

    @staticmethod
    def _confidence(value: Any) -> float:
        try:
            result = float(value)
        except (TypeError, ValueError):
            return 0.82
        return max(0.0, min(1.0, result))

    @staticmethod
    def _result(
        triggered: bool,
        reason: str,
        *,
        skip_reasons: list[str] | None = None,
    ) -> TurnEndMemoryExtractionResult:
        return TurnEndMemoryExtractionResult(
            triggered=triggered,
            diagnostics={
                "extractor_mode": "turn_end_model_v1",
                "model_name": settings.memory_extractor_model_name,
                "reason": reason,
                "candidate_count": 0,
                "accepted_count": 0,
                "file_write_count": 0,
                "updated_file_count": 0,
                "skipped_count": 1 if skip_reasons else 0,
                "skip_reasons": skip_reasons or [],
                "target_memory_files": [],
            },
        )

    @staticmethod
    def _append_event(
        db: Session,
        *,
        session_id: str,
        run_id: str,
        result: TurnEndMemoryExtractionResult,
    ) -> None:
        diagnostics = result.diagnostics
        append_event(
            db,
            run_id=run_id,
            session_id=session_id,
            kind=AgentEventKind.MEMORY_EXTRACTED,
            content="Turn-end 记忆抽取已完成。" if result.changes else "Turn-end 记忆抽取已跳过或无写入。",
            payload={
                "triggered": result.triggered,
                "extractor_mode": diagnostics.get("extractor_mode", "turn_end_model_v1"),
                "model_name": diagnostics.get("model_name", ""),
                "change_count": len(result.changes),
                "memory_write_count": diagnostics.get("file_write_count", 0),
                "memory_update_count": diagnostics.get("updated_file_count", 0),
                "candidate_count": diagnostics.get("candidate_count", 0),
                "accepted_count": diagnostics.get("accepted_count", 0),
                "file_write_count": diagnostics.get("file_write_count", 0),
                "updated_file_count": diagnostics.get("updated_file_count", 0),
                "skipped_count": diagnostics.get("skipped_count", 0),
                "skip_reasons": diagnostics.get("skip_reasons", []),
                "target_memory_files": diagnostics.get("target_memory_files", []),
                "diagnostics": diagnostics,
            },
        )
        db.flush()
