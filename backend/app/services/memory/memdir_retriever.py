from __future__ import annotations

import re
import time
from dataclasses import dataclass
from pathlib import Path

from app.services.memory.model_selector import MemoryManifestItem, MemoryModelSelector
from app.services.memory.memdir import (
    ENTRYPOINT_NAME,
    MemoryDirectoryEntryResult,
    MemoryDirectoryService,
    MemoryFileHeader,
    VALID_MEMORY_TYPES,
)


@dataclass(frozen=True)
class RelevantMemoryFile:
    path: str
    content: str
    type: str
    score: float
    hit_reason: str
    mtime: float


@dataclass(frozen=True)
class CandidateMemoryFile:
    path: str
    filename: str
    title: str
    description: str
    type: str
    score: float
    hit_reason: str
    mtime: float
    status: str = "active"
    keywords: list[str] | None = None


@dataclass(frozen=True)
class MemoryDirectoryRecallResult:
    entrypoint: MemoryDirectoryEntryResult
    candidate_memories: list[CandidateMemoryFile]
    relevant_memories: list[RelevantMemoryFile]
    diagnostics: dict[str, object]


class MemoryDirectoryRetriever:
    def __init__(
        self,
        memory_directory: MemoryDirectoryService | None = None,
        model_selector: MemoryModelSelector | None = None,
    ) -> None:
        self.memory_directory = memory_directory or MemoryDirectoryService()
        self.model_selector = model_selector or MemoryModelSelector()

    def recall(
        self,
        *,
        query: str,
        workspace_root: str | Path | None,
        limit: int = 5,
        recent_tools: list[str] | None = None,
        already_surfaced: set[str] | list[str] | None = None,
    ) -> MemoryDirectoryRecallResult:
        if self.query_disables_memory(query):
            entrypoint = MemoryDirectoryEntryResult(
                path="",
                content="",
                entries=[],
                truncated=False,
                diagnostics={"memory_disabled_by_user": True},
            )
            return MemoryDirectoryRecallResult(
                entrypoint=entrypoint,
                candidate_memories=[],
                relevant_memories=[],
                diagnostics={
                    "entrypoint_loaded": False,
                    "entrypoint_path": "",
                    "entry_count": 0,
                    "candidate_count": 0,
                    "candidate_files": [],
                    "selected_count": 0,
                    "selected_files": [],
                    "rejected_files": [],
                    "selection_reasons": {},
                    "injected_memory_files": [],
                    "selector_mode": "deterministic_v1",
                    "selector_model_name": "",
                    "already_surfaced_count": 0,
                    "stale_reminder_count": 0,
                    "memory_body_loaded": 0,
                    "memory_disabled_by_user": True,
                },
            )
        entrypoint = self.memory_directory.load_entrypoint(workspace_root)
        candidate_limit = max(limit, 5)
        preferred_types = self._preferred_types(query)
        write_intent = self.query_is_memory_write(query)
        candidates = self.find_candidates(
            query=query,
            workspace_root=workspace_root,
            limit=candidate_limit,
            preferred_types=preferred_types,
        )
        selection_reasons: dict[str, str] = {}
        rejected_files: list[str] = []
        selector_mode = "write_intent_suppressed"
        selector_model_name = ""
        selector_diagnostics: dict[str, object] = {}
        if write_intent:
            relevant = []
            rejected_files = [candidate.filename for candidate in candidates]
        else:
            relevant, selector_mode, selector_model_name, selection_reasons, rejected_files, selector_diagnostics = (
                self._select_relevant_with_model(
                    query=query,
                    workspace_root=workspace_root,
                    candidates=candidates,
                    limit=min(max(1, limit), 5),
                    preferred_types=preferred_types,
                    recent_tools=recent_tools,
                    already_surfaced=already_surfaced,
                )
            )
        selected_files = [self._display_path(item.path) for item in relevant]
        candidate_files = [item.filename for item in candidates]
        if not selection_reasons:
            selection_reasons = {
                self._display_path(item.path): item.hit_reason for item in relevant
            }
        stale_reminder_count = sum(1 for item in relevant if self._is_stale(item.mtime))
        return MemoryDirectoryRecallResult(
            entrypoint=entrypoint,
            candidate_memories=candidates,
            relevant_memories=relevant,
            diagnostics={
                "entrypoint_loaded": True,
                "entrypoint_path": entrypoint.path,
                "entry_count": len(entrypoint.entries),
                "candidate_count": len(candidates),
                "candidate_files": candidate_files,
                "selected_count": len(relevant),
                "selected_files": selected_files,
                "rejected_files": rejected_files
                or [candidate.filename for candidate in candidates if candidate.filename not in selected_files],
                "selection_reasons": selection_reasons,
                "injected_memory_files": selected_files,
                "selector_mode": selector_mode,
                "selector_model_name": selector_model_name,
                "selector_diagnostics": selector_diagnostics,
                "already_surfaced_count": len(already_surfaced or []),
                "stale_reminder_count": stale_reminder_count,
                "memory_body_loaded": len(relevant),
                "write_intent_detected": write_intent,
                "body_injection_suppressed": write_intent,
            },
        )

    def find_candidates(
        self,
        *,
        query: str,
        workspace_root: str | Path | None,
        limit: int = 10,
        preferred_types: set[str] | None = None,
    ) -> list[CandidateMemoryFile]:
        if self.query_disables_memory(query):
            return []
        headers = self.memory_directory.scan_memory_files(workspace_root)
        query_words = set(self._keywords(query))
        if not query_words:
            return []
        preferred_types = preferred_types or set()
        candidates: list[CandidateMemoryFile] = []
        for header in headers:
            if header.status != "active":
                continue
            score, reasons = self._score_header(query_words, header)
            if preferred_types and header.type in preferred_types:
                score += 2
                reasons.append(f"preferred_type={header.type}")
            if score <= 0:
                continue
            candidates.append(
                CandidateMemoryFile(
                    path=header.path,
                    filename=header.filename,
                    title=header.title or header.name,
                    description=header.description,
                    type=header.type,
                    score=score,
                    hit_reason=", ".join(reasons),
                    mtime=header.mtime,
                    status=header.status,
                    keywords=header.keywords or [],
                )
            )
        candidates.sort(key=lambda item: (item.score, item.mtime), reverse=True)
        return candidates[:limit]

    def find_relevant(
        self,
        *,
        query: str,
        workspace_root: str | Path | None,
        limit: int = 5,
        candidates: list[CandidateMemoryFile] | None = None,
        preferred_types: set[str] | None = None,
    ) -> list[RelevantMemoryFile]:
        if self.query_disables_memory(query):
            return []
        preferred_types = preferred_types or set()
        selected_candidates = [
            candidate
            for candidate in (candidates if candidates is not None else self.find_candidates(
                query=query,
                workspace_root=workspace_root,
                limit=max(limit, 5),
                preferred_types=preferred_types,
            ))
            if self._is_confident_selection(candidate, preferred_types=preferred_types)
        ][: min(max(1, limit), 5)]
        scored: list[RelevantMemoryFile] = []
        for candidate in selected_candidates:
            content = self.memory_directory.read_memory_file(candidate.path)
            scored.append(
                RelevantMemoryFile(
                    path=candidate.path,
                    content=content,
                    type=candidate.type,
                    score=candidate.score,
                    hit_reason=candidate.hit_reason,
                    mtime=candidate.mtime,
                )
            )
        return scored

    def _select_relevant_with_model(
        self,
        *,
        query: str,
        workspace_root: str | Path | None,
        candidates: list[CandidateMemoryFile],
        limit: int,
        preferred_types: set[str],
        recent_tools: list[str] | None,
        already_surfaced: set[str] | list[str] | None,
    ) -> tuple[list[RelevantMemoryFile], str, str, dict[str, str], list[str], dict[str, object]]:
        manifest = [
            MemoryManifestItem(
                filename=candidate.filename,
                type=candidate.type,
                title=candidate.title,
                description=candidate.description,
                keywords=candidate.keywords or [],
                updated_at=candidate.mtime,
            )
            for candidate in candidates
        ]
        selection = self.model_selector.select_relevant(
            query=query,
            manifest=manifest,
            recent_tools=recent_tools,
            already_surfaced=already_surfaced,
            limit=limit,
        )
        if selection.selector_mode == "model_v1":
            selected_names = set(selection.selected_files[:limit])
            model_selected_candidates = [
                candidate for candidate in candidates if candidate.filename in selected_names
            ]
            selected_candidates, post_filter_rejections = self._post_filter_model_selection(
                query=query,
                candidates=model_selected_candidates,
                preferred_types=preferred_types,
            )
            reasons = {
                filename: reason
                for filename, reason in selection.selection_reasons.items()
                if filename in {candidate.filename for candidate in selected_candidates}
            }
            rejected_files = sorted(
                set(selection.rejected_files)
                .union(post_filter_rejections)
                .union(
                    candidate.filename
                    for candidate in candidates
                    if candidate.filename not in {item.filename for item in selected_candidates}
                    and candidate.filename in selected_names
                )
            )
            diagnostics = {
                **selection.diagnostics,
                "post_filter_rejected_files": post_filter_rejections,
                "post_filter_mode": "specificity_guard_v1",
                "generic_memory_concept_query": self._is_generic_memory_concept_query(query),
            }
            return (
                self._load_relevant_candidates(selected_candidates, limit=limit),
                selection.selector_mode,
                selection.model_name,
                reasons,
                rejected_files,
                diagnostics,
            )

        fallback = self.find_relevant(
            query=query,
            workspace_root=workspace_root,
            limit=limit,
            candidates=candidates,
            preferred_types=preferred_types,
        )
        mode = "deterministic_fallback"
        if selection.selector_mode == "model_disabled":
            mode = "deterministic_fallback_disabled"
        elif selection.selector_mode == "model_unavailable":
            mode = "deterministic_fallback_unconfigured"
        elif selection.selector_mode == "model_error":
            mode = "deterministic_fallback_model_error"
        return (
            fallback,
            mode,
            selection.model_name,
            {self._display_path(item.path): item.hit_reason for item in fallback},
            [
                candidate.filename
                for candidate in candidates
                if candidate.filename not in {self._display_path(item.path) for item in fallback}
            ],
            selection.diagnostics,
        )

    def _post_filter_model_selection(
        self,
        *,
        query: str,
        candidates: list[CandidateMemoryFile],
        preferred_types: set[str],
    ) -> tuple[list[CandidateMemoryFile], list[str]]:
        selected: list[CandidateMemoryFile] = []
        rejected: list[str] = []
        generic_concept_query = self._is_generic_memory_concept_query(query)
        for candidate in candidates:
            if self._allows_body_injection(
                query=query,
                candidate=candidate,
                preferred_types=preferred_types,
                generic_concept_query=generic_concept_query,
            ):
                selected.append(candidate)
            else:
                rejected.append(candidate.filename)
        return selected, rejected

    @classmethod
    def _allows_body_injection(
        cls,
        *,
        query: str,
        candidate: CandidateMemoryFile,
        preferred_types: set[str],
        generic_concept_query: bool,
    ) -> bool:
        if cls.query_disables_memory(query) or cls.query_is_memory_write(query):
            return False
        anchors = cls._specific_query_anchors(query)
        haystack = cls._candidate_header_text(candidate)
        has_anchor = any(anchor in haystack for anchor in anchors)
        if generic_concept_query and not has_anchor:
            return False
        if has_anchor:
            return True
        if cls._is_explicit_memory_recall_query(query) and cls._is_confident_selection(
            candidate,
            preferred_types=preferred_types,
        ):
            return True
        if not generic_concept_query and cls._is_confident_selection(
            candidate,
            preferred_types=preferred_types,
        ):
            return True
        return False

    @staticmethod
    def _candidate_header_text(candidate: CandidateMemoryFile) -> str:
        return " ".join(
            [
                candidate.filename,
                candidate.title,
                candidate.description,
                " ".join(candidate.keywords or []),
            ]
        ).lower()

    @staticmethod
    def _specific_query_anchors(query: str) -> list[str]:
        lowered = query.lower()
        generic_terms = {
            "project",
            "reference",
            "claude",
            "code",
            "memory",
            "memories",
            "user",
            "feedback",
        }
        anchors: list[str] = []
        for token in re.findall(r"[a-zA-Z]+[a-zA-Z0-9_-]{3,}|[a-zA-Z0-9_-]{4,}", lowered):
            cleaned = token.strip("_-")
            if cleaned in generic_terms:
                continue
            anchors.append(cleaned)
            normalized = cleaned.replace("-", "_")
            if normalized != cleaned:
                anchors.append(normalized)
            normalized = cleaned.replace("_", "-")
            if normalized != cleaned:
                anchors.append(normalized)
        for token in re.findall(r"mem[\w-]{4,}", lowered):
            if token not in anchors:
                anchors.append(token)
            normalized = token.replace("-", "_")
            if normalized not in anchors:
                anchors.append(normalized)
        return anchors[:12]

    @staticmethod
    def _is_generic_memory_concept_query(query: str) -> bool:
        lowered = query.lower()
        has_memory_category = any(
            marker in query or marker in lowered
            for marker in (
                "项目记忆",
                "用户偏好",
                "协作反馈",
                "参考资料",
                "长期记忆",
                "记忆",
                "memory",
                "reference",
                "Claude Code",
                "claude code",
            )
        )
        asks_concept = any(
            marker in query or marker in lowered
            for marker in (
                "这些词是什么意思",
                "这些词",
                "是什么意思",
                "什么意思",
                "概念",
                "泛词",
                "说明项目记忆",
                "说明",
            )
        )
        return has_memory_category and asks_concept and not MemoryDirectoryRetriever._specific_query_anchors(query)

    @staticmethod
    def _is_explicit_memory_recall_query(query: str) -> bool:
        return any(
            marker in query
            for marker in (
                "基于你记住",
                "基于你记忆",
                "根据你记忆",
                "根据你记住",
                "回忆一下",
                "分别说出你记住",
                "请说出你记住",
            )
        )

    def _load_relevant_candidates(
        self,
        candidates: list[CandidateMemoryFile],
        *,
        limit: int,
    ) -> list[RelevantMemoryFile]:
        scored: list[RelevantMemoryFile] = []
        for candidate in candidates[: min(max(1, limit), 5)]:
            content = self.memory_directory.read_memory_file(candidate.path)
            scored.append(
                RelevantMemoryFile(
                    path=candidate.path,
                    content=content,
                    type=candidate.type,
                    score=candidate.score,
                    hit_reason=candidate.hit_reason,
                    mtime=candidate.mtime,
                )
            )
        return scored

    @staticmethod
    def render_entrypoint(entrypoint: MemoryDirectoryEntryResult) -> str | None:
        if not entrypoint.content.strip():
            return (
                f"{ENTRYPOINT_NAME} 自动记忆索引:\n"
                "当前自动记忆索引为空。后续保存长期记忆时，只在这里写短索引，不要把完整正文写进索引。"
            )
        return (
            f"{ENTRYPOINT_NAME} 自动记忆索引:\n"
            "这是长期自动记忆的短索引，不是完整正文。需要时再参考下方按需加载的记忆文件。\n"
            f"{entrypoint.content.strip()}"
        )

    @staticmethod
    def render_relevant(memory: RelevantMemoryFile) -> str:
        stale = MemoryDirectoryRetriever._stale_reminder(memory)
        body = memory.content.strip()
        if stale:
            body = stale + "\n\n" + body
        return (
            f"Contents of {memory.path} "
            f"(auto memory type={memory.type}, score={memory.score}, "
            f"reason={memory.hit_reason}):\n\n{body}"
        )

    @staticmethod
    def _score_header(
        query_words: set[str],
        header: MemoryFileHeader,
    ) -> tuple[float, list[str]]:
        reasons: list[str] = []
        score = 0.0
        filename_words = set(MemoryDirectoryRetriever._keywords(header.filename))
        name_words = set(MemoryDirectoryRetriever._keywords(" ".join([header.name, header.title])))
        desc_words = set(MemoryDirectoryRetriever._keywords(header.description))
        keyword_words = set(header.keywords or [])

        filename_hits = len(query_words.intersection(filename_words | name_words))
        if filename_hits:
            score += filename_hits * 4
            reasons.append(f"filename={filename_hits}")
        description_hits = len(query_words.intersection(desc_words))
        if description_hits:
            score += description_hits * 3
            reasons.append(f"description={description_hits}")
        keyword_hits = len(query_words.intersection(keyword_words))
        if keyword_hits:
            score += keyword_hits * 3
            reasons.append(f"keywords={keyword_hits}")
        if header.type in {"feedback", "user"} and score > 0:
            score += 1
            reasons.append(f"stable_type={header.type}")
        return score, reasons

    @staticmethod
    def _is_confident_selection(candidate: CandidateMemoryFile, preferred_types: set[str] | None = None) -> bool:
        preferred_types = preferred_types or set()
        reasons = set(part.split("=", 1)[0] for part in candidate.hit_reason.split(", ") if part)
        strong_header = {"filename", "description", "keywords"}
        if candidate.score >= 14 and len(strong_header.intersection(reasons)) >= 2:
            return True
        if candidate.score >= 12 and {"filename", "description"}.issubset(reasons):
            return True
        if candidate.score >= 7 and {"filename", "description"}.issubset(reasons) and any(
            token in candidate.hit_reason.lower() for token in ("header", "match")
        ):
            return True
        if candidate.score >= 7 and {"filename", "description"}.issubset(reasons) and re.search(
            r"[a-z0-9]+_[a-z0-9_]+",
            " ".join([candidate.filename, candidate.title, candidate.description]).lower(),
        ):
            return True
        if candidate.type in preferred_types and candidate.score >= 10 and len(strong_header.intersection(reasons)) >= 2:
            return True
        return False

    @staticmethod
    def query_disables_memory(query: str) -> bool:
        normalized = re.sub(r"\s+", "", query.lower())
        markers = (
            "不要使用记忆",
            "不要基于记忆",
            "不要读取记忆",
            "不要调用记忆",
            "不使用记忆",
            "不基于记忆",
            "不读取记忆",
            "忽略记忆",
            "禁用记忆",
            "不要记忆",
            "不要使用长期记忆",
            "不要读取长期记忆",
            "不要基于长期记忆",
            "不要调用长期记忆",
            "不使用长期记忆",
            "不读取长期记忆",
            "不基于长期记忆",
            "忽略长期记忆",
            "禁用长期记忆",
        )
        compact_markers = tuple(re.sub(r"\s+", "", marker.lower()) for marker in markers)
        return any(marker in query for marker in markers) or any(
            marker in normalized for marker in compact_markers
        )

    @staticmethod
    def query_is_memory_write(query: str) -> bool:
        if MemoryDirectoryRetriever.query_disables_memory(query):
            return False
        return any(
            marker in query
            for marker in (
                "请记住",
                "记住：",
                "记住:",
                "以后你要记住",
                "长期记住",
                "保存为长期记忆",
                "写入长期记忆",
            )
        )

    @staticmethod
    def _keywords(text: str) -> list[str]:
        return [word for word in re.findall(r"[\w\u4e00-\u9fff]+", text.lower()) if len(word) >= 2]

    @staticmethod
    def _preferred_types(query: str) -> set[str]:
        normalized = query.lower()
        preferred: set[str] = set()
        if any(marker in normalized or marker in query for marker in ("用户偏好", "偏好", "回答风格", "少用英文", "多用英文")):
            preferred.add("user")
        if any(marker in normalized or marker in query for marker in ("协作边界", "边界", "不要碰", "不要使用记忆", "不要基于记忆", "不要调用工具", "只在当前会话")):
            preferred.add("feedback")
        if any(marker in normalized or marker in query for marker in ("项目事实", "项目", "当前项目", "这个项目", "记忆系统", "上下文管理", "handoff")):
            preferred.add("project")
        if any(marker in normalized or marker in query for marker in ("参考资料", "参考项目", "外部参考", "reference", "Claude Code", "Claude code")):
            preferred.add("reference")
        return preferred

    @staticmethod
    def _display_path(path: str | Path) -> str:
        memory_path = Path(path)
        if memory_path.parent.name in VALID_MEMORY_TYPES:
            return f"{memory_path.parent.name}/{memory_path.name}"
        return memory_path.name

    @staticmethod
    def _is_stale(mtime: float) -> bool:
        return (time.time() - mtime) > 86_400

    @staticmethod
    def _stale_reminder(memory: RelevantMemoryFile) -> str:
        age_days = int(max(0, time.time() - memory.mtime) // 86_400)
        if age_days <= 1:
            return ""
        return (
            "<system-reminder>\n"
            f"这条长期记忆是 {age_days} 天前的点时间观察。"
            "如果它涉及当前代码、文件、函数、配置或工具行为，必须先读取当前项目状态验证；"
            "若当前观察冲突，以当前状态为准，并考虑更新或隔离旧记忆。\n"
            "</system-reminder>"
        )
