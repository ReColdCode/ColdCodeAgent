from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import dataclass
from pathlib import Path
from time import time
from typing import Protocol

from sqlalchemy.orm import Session

from app.core.compat import utc_now
from app.core.config import settings
from app.services.memory.memdir import (
    VALID_MEMORY_TYPES,
    MemoryDirectoryService,
    MemoryFileHeader,
)

PROMPT_VERSION = "memory_consolidation_v1"
LOCK_FILENAME = ".consolidate-lock"
LOCK_TIMEOUT_SECONDS = 3600


class MemoryConsolidationModel(Protocol):
    name: str

    @property
    def available(self) -> bool:
        raise NotImplementedError

    def consolidate(self, *, memory_type: str, memories: list[dict[str, object]]) -> str:
        raise NotImplementedError


@dataclass(frozen=True)
class MemoryConsolidationResult:
    dry_run: bool
    model_used: bool
    scanned_count: int
    merged_count: int
    unchanged_count: int
    duplicate_count: int
    quarantined_count: int
    written_files: list[str]
    duplicate_files: list[str]
    quarantined_files: list[str]
    unchanged_files: list[str]
    index_entry_count: int
    diagnostics: dict[str, object]


@dataclass(frozen=True)
class _PlannedTypeChanges:
    merged_memories: list[dict[str, object]]
    obsolete_files: list[str]
    quarantine_files: list[str]
    unchanged_files: list[str]
    invalid_items: list[dict[str, object]]


class OpenAICompatibleMemoryConsolidationModel:
    name = "summary_model_openai_compatible"

    def __init__(self) -> None:
        self.base_url = settings.summary_model_base
        self.api_key = settings.summary_model_key
        self.model = settings.summary_model_name
        self.timeout_seconds = settings.summary_model_timeout
        self.max_retries = settings.summary_model_retries

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def consolidate(self, *, memory_type: str, memories: list[dict[str, object]]) -> str:
        if not self.available:
            raise RuntimeError("summary_model_not_configured")
        try:
            from openai import OpenAI
        except Exception as exc:
            raise RuntimeError("openai package is not installed") from exc

        client = OpenAI(
            api_key=self.api_key,
            base_url=self.base_url,
            timeout=self.timeout_seconds,
            max_retries=self.max_retries,
        )
        response = client.chat.completions.create(
            model=self.model,
            messages=[
                {
                    "role": "system",
                    "content": (
                        "You consolidate long-term memory markdown files. Return JSON only. "
                        "Do not invent facts. Do not preserve tests, tool tasks, handoff package "
                        "bodies, runtime event leaks, or do-not-remember content."
                    ),
                },
                {"role": "user", "content": self._prompt(memory_type, memories)},
            ],
            temperature=0,
        )
        return response.choices[0].message.content if response.choices else ""

    @staticmethod
    def _prompt(memory_type: str, memories: list[dict[str, object]]) -> str:
        return json.dumps(
            {
                "prompt_version": PROMPT_VERSION,
                "task": "Consolidate same-type memory files into fewer clean topic files.",
                "memory_type": memory_type,
                "rules": [
                    "Return JSON only.",
                    "Output keys: merged_memories, obsolete_files, quarantine_files, unchanged_files.",
                    "Each merged memory must include type, title, description, keywords, content, source_files, confidence, reason.",
                    "Use only facts present in source files.",
                    "Split mixed memories into atomic long-term memories only when they belong to this same type.",
                    "Convert relative dates to absolute dates when possible; otherwise omit date claims.",
                    "Do not keep temporary tests, tool tasks, handoff package bodies, runtime events, or do-not-remember content.",
                    "Do not reference files under .quarantine, .duplicates, or .deleted.",
                ],
                "memories": memories,
            },
            ensure_ascii=False,
        )


class MemoryConsolidationService:
    def __init__(
        self,
        *,
        memory_directory: MemoryDirectoryService | None = None,
        model: MemoryConsolidationModel | None = None,
        lock_timeout_seconds: int = LOCK_TIMEOUT_SECONDS,
    ) -> None:
        self.memory_directory = memory_directory or MemoryDirectoryService(
            memory_dir=settings.memory_dir
        )
        self.model = model or OpenAICompatibleMemoryConsolidationModel()
        self.lock_timeout_seconds = lock_timeout_seconds

    def consolidate_memory_directory(
        self,
        *,
        workspace_root: str | Path | None,
        memory_types: list[str] | None = None,
        dry_run: bool = False,
        max_files_per_type: int = 80,
        db: Session | None = None,
        project_id: str | None = None,
    ) -> MemoryConsolidationResult:
        directory = self.memory_directory.ensure_memory_dir(workspace_root)
        selected_types = self._selected_types(memory_types)
        lock_result = self._acquire_lock(directory)
        if lock_result is not None:
            return lock_result
        try:
            if dry_run:
                maintenance = self.memory_directory.audit_memory(workspace_root=workspace_root)
            else:
                maintenance = self.memory_directory.organize_memory_directory(
                    workspace_root=workspace_root
                )
            headers = [
                header
                for header in self.memory_directory.scan_memory_files(workspace_root)
                if header.type in selected_types and header.status == "active"
            ]
            audit = self.memory_directory.audit_memory(workspace_root=workspace_root)
            pollution_by_file = {finding.filename: finding for finding in audit.findings}
            by_type = self._group_headers(headers, max_files_per_type=max_files_per_type)
            deterministic = self._plan_deterministic_changes(
                by_type=by_type,
                pollution_by_file=pollution_by_file,
            )
            model_used = bool(self.model.available)
            model_reason = "" if model_used else "summary_model_not_configured"
            type_reports: dict[str, dict[str, object]] = {}
            planned_by_type: dict[str, _PlannedTypeChanges] = {}
            for memory_type in selected_types:
                clean_headers = [
                    item
                    for item in by_type.get(memory_type, [])
                    if item.filename not in deterministic.quarantine_files
                    and item.filename not in deterministic.obsolete_files
                ]
                planned = self._model_plan(
                    memory_type=memory_type,
                    headers=clean_headers,
                    model_used=model_used,
                )
                planned_by_type[memory_type] = planned
                type_reports[memory_type] = {
                    "input_count": len(by_type.get(memory_type, [])),
                    "merged_count": len(planned.merged_memories),
                    "duplicate_count": len(
                        [
                            filename
                            for filename in deterministic.obsolete_files
                            if filename.startswith(f"{memory_type}/")
                        ]
                    )
                    + len(planned.obsolete_files),
                    "quarantined_count": len(
                        [
                            filename
                            for filename in deterministic.quarantine_files
                            if filename.startswith(f"{memory_type}/")
                        ]
                    )
                    + len(planned.quarantine_files),
                    "unchanged_count": len(planned.unchanged_files),
                    "invalid_count": len(planned.invalid_items),
                }

            duplicate_files = list(deterministic.obsolete_files)
            quarantined_files = list(deterministic.quarantine_files)
            unchanged_files: list[str] = []
            written_files: list[str] = []
            merged_count = 0
            planned_merged_count = 0
            planned_duplicate_count = len(duplicate_files)
            planned_quarantine_count = len(quarantined_files)
            if not dry_run:
                for filename in deterministic.quarantine_files:
                    moved = self._move_relative_file(
                        directory,
                        filename,
                        target_root=directory / ".quarantine",
                    )
                    if moved:
                        quarantined_files[quarantined_files.index(filename)] = moved
                for filename in deterministic.obsolete_files:
                    moved = self._move_relative_file(
                        directory,
                        filename,
                        target_root=directory / ".duplicates",
                    )
                    if moved:
                        duplicate_files[duplicate_files.index(filename)] = moved

            for memory_type, planned in planned_by_type.items():
                unchanged_files.extend(planned.unchanged_files)
                planned_merged_count += len(planned.merged_memories)
                planned_duplicate_count += len(planned.obsolete_files)
                planned_quarantine_count += len(planned.quarantine_files)
                if dry_run:
                    continue
                for item in planned.merged_memories:
                    path = self._write_consolidated_memory(
                        directory=directory,
                        memory_type=memory_type,
                        item=item,
                    )
                    written_files.append(str(path.resolve()))
                    merged_count += 1
                for filename in planned.obsolete_files:
                    moved = self._move_relative_file(
                        directory,
                        filename,
                        target_root=directory / ".duplicates",
                    )
                    if moved:
                        duplicate_files.append(moved)
                for filename in planned.quarantine_files:
                    moved = self._move_relative_file(
                        directory,
                        filename,
                        target_root=directory / ".quarantine",
                    )
                    if moved:
                        quarantined_files.append(moved)

            index_entry_count = len(self.memory_directory.load_entrypoint(workspace_root).entries)
            if not dry_run:
                entrypoint = self.memory_directory.rebuild_memory_index(workspace_root=workspace_root)
                index_entry_count = len(entrypoint.entries)

            return MemoryConsolidationResult(
                dry_run=dry_run,
                model_used=model_used,
                scanned_count=len(headers),
                merged_count=planned_merged_count,
                unchanged_count=len(unchanged_files),
                duplicate_count=planned_duplicate_count,
                quarantined_count=planned_quarantine_count,
                written_files=written_files,
                duplicate_files=duplicate_files,
                quarantined_files=quarantined_files,
                unchanged_files=unchanged_files,
                index_entry_count=index_entry_count,
                diagnostics={
                    "phase": "completed",
                    "memory_dir": str(directory),
                    "types": selected_types,
                    "model_name": self.model.name,
                    "model_used": model_used,
                    "reason": model_reason,
                    "dry_run": dry_run,
                    "prompt_version": PROMPT_VERSION,
                    "selection_summary": {
                        "maintenance": maintenance.diagnostics,
                        "deterministic_duplicates": deterministic.obsolete_files,
                        "deterministic_quarantine": deterministic.quarantine_files,
                    },
                    "type_reports": type_reports,
                },
            )
        finally:
            self._release_lock(directory)

    def _model_plan(
        self,
        *,
        memory_type: str,
        headers: list[MemoryFileHeader],
        model_used: bool,
    ) -> _PlannedTypeChanges:
        if not headers:
            return _PlannedTypeChanges([], [], [], [], [])
        if not model_used:
            return _PlannedTypeChanges(
                merged_memories=[],
                obsolete_files=[],
                quarantine_files=[],
                unchanged_files=[header.filename for header in headers],
                invalid_items=[],
            )
        payload = self.model.consolidate(
            memory_type=memory_type,
            memories=[self._memory_payload(header) for header in headers],
        )
        try:
            parsed = json.loads(payload)
        except json.JSONDecodeError:
            return _PlannedTypeChanges(
                merged_memories=[],
                obsolete_files=[],
                quarantine_files=[],
                unchanged_files=[header.filename for header in headers],
                invalid_items=[{"reason": "invalid_json", "payload": payload[:500]}],
            )
        allowed_files = {header.filename for header in headers}
        merged: list[dict[str, object]] = []
        invalid: list[dict[str, object]] = []
        for item in parsed.get("merged_memories") or []:
            normalized = self._valid_merged_memory(item, memory_type, allowed_files)
            if normalized is None:
                invalid.append({"reason": "invalid_merged_memory", "item": item})
                continue
            merged.append(normalized)
        obsolete = self._valid_file_list(parsed.get("obsolete_files"), allowed_files)
        quarantine = self._valid_file_list(parsed.get("quarantine_files"), allowed_files)
        unchanged = self._valid_file_list(parsed.get("unchanged_files"), allowed_files)
        referenced = set(obsolete) | set(quarantine) | set(unchanged)
        for item in merged:
            referenced.update(str(value) for value in item.get("source_files", []))
        for header in headers:
            if header.filename not in referenced:
                unchanged.append(header.filename)
        return _PlannedTypeChanges(
            merged_memories=merged,
            obsolete_files=obsolete,
            quarantine_files=quarantine,
            unchanged_files=sorted(set(unchanged)),
            invalid_items=invalid,
        )

    def _memory_payload(self, header: MemoryFileHeader) -> dict[str, object]:
        raw = self.memory_directory.read_memory_file(header.path)
        _frontmatter, body = MemoryDirectoryService._split_frontmatter(raw)
        return {
            "filename": header.filename,
            "title": header.title,
            "description": header.description,
            "type": header.type,
            "keywords": header.keywords or [],
            "status": header.status,
            "hash": header.content_hash,
            "mtime": header.mtime,
            "body": body.strip(),
        }

    @staticmethod
    def _selected_types(memory_types: list[str] | None) -> list[str]:
        selected = memory_types or sorted(VALID_MEMORY_TYPES)
        invalid = [item for item in selected if item not in VALID_MEMORY_TYPES]
        if invalid:
            raise ValueError(f"invalid memory types: {invalid}")
        return list(dict.fromkeys(selected))

    @staticmethod
    def _group_headers(
        headers: list[MemoryFileHeader],
        *,
        max_files_per_type: int,
    ) -> dict[str, list[MemoryFileHeader]]:
        grouped: dict[str, list[MemoryFileHeader]] = {}
        for header in headers:
            grouped.setdefault(header.type, []).append(header)
        for memory_type, items in grouped.items():
            grouped[memory_type] = sorted(items, key=lambda item: item.mtime, reverse=True)[
                :max_files_per_type
            ]
        return grouped

    @staticmethod
    def _plan_deterministic_changes(
        *,
        by_type: dict[str, list[MemoryFileHeader]],
        pollution_by_file: dict[str, object],
    ) -> _PlannedTypeChanges:
        obsolete: list[str] = []
        quarantine = sorted(pollution_by_file.keys())
        for headers in by_type.values():
            by_hash: dict[str, list[MemoryFileHeader]] = {}
            for header in headers:
                if header.filename in quarantine:
                    continue
                by_hash.setdefault(header.content_hash or "", []).append(header)
            for same_hash in by_hash.values():
                if len(same_hash) <= 1:
                    continue
                keep = max(same_hash, key=lambda item: item.mtime)
                obsolete.extend(header.filename for header in same_hash if header.path != keep.path)
        return _PlannedTypeChanges([], sorted(set(obsolete)), quarantine, [], [])

    @staticmethod
    def _valid_file_list(value: object, allowed_files: set[str]) -> list[str]:
        if not isinstance(value, list):
            return []
        result: list[str] = []
        for item in value:
            if not isinstance(item, str):
                continue
            normalized = item.replace("\\", "/")
            if normalized in allowed_files and not any(
                part in {".quarantine", ".duplicates", ".deleted", ".."}
                for part in normalized.split("/")
            ):
                result.append(normalized)
        return sorted(set(result))

    @staticmethod
    def _valid_merged_memory(
        item: object,
        memory_type: str,
        allowed_files: set[str],
    ) -> dict[str, object] | None:
        if not isinstance(item, dict):
            return None
        if item.get("type") != memory_type:
            return None
        title = str(item.get("title") or "").strip()
        description = str(item.get("description") or "").strip()
        content = str(item.get("content") or "").strip()
        if not title or not description or not content:
            return None
        source_files = MemoryConsolidationService._valid_file_list(
            item.get("source_files"), allowed_files
        )
        if not source_files:
            return None
        keywords_raw = item.get("keywords")
        keywords = [
            str(value).strip()
            for value in keywords_raw
            if str(value).strip()
        ][:24] if isinstance(keywords_raw, list) else []
        try:
            confidence = float(item.get("confidence") or 0.82)
        except (TypeError, ValueError):
            confidence = 0.82
        return {
            "type": memory_type,
            "title": title[:160],
            "description": description[:240],
            "keywords": keywords,
            "content": content,
            "source_files": source_files,
            "confidence": min(max(confidence, 0.0), 1.0),
            "reason": str(item.get("reason") or "")[:240],
        }

    def _write_consolidated_memory(
        self,
        *,
        directory: Path,
        memory_type: str,
        item: dict[str, object],
    ) -> Path:
        type_dir = directory / memory_type
        type_dir.mkdir(parents=True, exist_ok=True)
        slug = self._slugify(str(item["title"]))
        path = self._unique_path(type_dir / f"{memory_type}_{slug}.md")
        now = utc_now().isoformat()
        source_files = [str(value) for value in item.get("source_files", [])]
        keywords = [str(value) for value in item.get("keywords", [])]
        content = str(item["content"]).strip()
        rendered = (
            "---\n"
            f"id: mem_{abs(hash(path.name)) % 10**12:012d}\n"
            f"name: {self._frontmatter_value(str(item['title']))}\n"
            f"title: {self._frontmatter_value(str(item['title']))}\n"
            f"description: {self._frontmatter_value(str(item['description']))}\n"
            f"type: {memory_type}\n"
            f"keywords: {self._frontmatter_list(keywords)}\n"
            f"confidence: {float(item.get('confidence') or 0.82):.2f}\n"
            "status: active\n"
            f"created_at: {now}\n"
            f"updated_at: {now}\n"
            f"source_files: {self._frontmatter_list(source_files)}\n"
            f"consolidated_from: {self._frontmatter_list(source_files)}\n"
            "---\n\n"
            f"{content}\n"
        )
        path.write_text(rendered, encoding="utf-8")
        return path

    @staticmethod
    def _move_relative_file(directory: Path, filename: str, *, target_root: Path) -> str:
        source = (directory / filename).resolve()
        if not source.exists() or not MemoryConsolidationService._is_relative_to(source, directory.resolve()):
            return ""
        memory_type = filename.split("/", 1)[0] if "/" in filename else "unknown"
        target_dir = target_root / memory_type
        target_dir.mkdir(parents=True, exist_ok=True)
        target = MemoryConsolidationService._unique_path(target_dir / source.name)
        shutil.move(str(source), str(target))
        return str(target.resolve())

    def _acquire_lock(self, directory: Path) -> MemoryConsolidationResult | None:
        lock_path = directory / LOCK_FILENAME
        now = time()
        if lock_path.exists():
            try:
                payload = json.loads(lock_path.read_text(encoding="utf-8"))
                started_at = float(payload.get("started_at") or 0)
            except (OSError, ValueError, json.JSONDecodeError):
                started_at = 0
            if started_at and now - started_at < self.lock_timeout_seconds:
                return MemoryConsolidationResult(
                    dry_run=False,
                    model_used=False,
                    scanned_count=0,
                    merged_count=0,
                    unchanged_count=0,
                    duplicate_count=0,
                    quarantined_count=0,
                    written_files=[],
                    duplicate_files=[],
                    quarantined_files=[],
                    unchanged_files=[],
                    index_entry_count=0,
                    diagnostics={
                        "phase": "locked",
                        "memory_dir": str(directory),
                        "lock_path": str(lock_path),
                    },
                )
        payload = {"pid": os.getpid(), "started_at": now}
        lock_path.write_text(json.dumps(payload), encoding="utf-8")
        observed = json.loads(lock_path.read_text(encoding="utf-8"))
        if observed.get("pid") != os.getpid():
            return MemoryConsolidationResult(
                dry_run=False,
                model_used=False,
                scanned_count=0,
                merged_count=0,
                unchanged_count=0,
                duplicate_count=0,
                quarantined_count=0,
                written_files=[],
                duplicate_files=[],
                quarantined_files=[],
                unchanged_files=[],
                index_entry_count=0,
                diagnostics={"phase": "locked", "memory_dir": str(directory)},
            )
        return None

    def _release_lock(self, directory: Path) -> None:
        lock_path = directory / LOCK_FILENAME
        if not lock_path.exists():
            return
        try:
            payload = json.loads(lock_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return
        if payload.get("pid") == os.getpid():
            lock_path.unlink(missing_ok=True)

    @staticmethod
    def _slugify(value: str) -> str:
        words = re.findall(r"[a-zA-Z0-9\u4e00-\u9fff]+", value.lower())
        return ("_".join(words[:8]) or "memory")[:80]

    @staticmethod
    def _frontmatter_value(value: str) -> str:
        return value.replace("\n", " ").replace("\r", " ").strip()[:240]

    @staticmethod
    def _frontmatter_list(values: list[str]) -> str:
        cleaned = [MemoryConsolidationService._frontmatter_value(value) for value in values[:24]]
        return "[" + ", ".join(value for value in cleaned if value) + "]"

    @staticmethod
    def _unique_path(path: Path) -> Path:
        if not path.exists():
            return path
        for index in range(1, 10_000):
            candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
            if not candidate.exists():
                return candidate
        raise ValueError(f"unable to allocate unique path: {path}")

    @staticmethod
    def _is_relative_to(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False
