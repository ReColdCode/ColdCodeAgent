from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal

from sqlalchemy.orm import Session

from app.services.memory.memdir import MemoryDirectoryService


@dataclass(frozen=True)
class MemoryExtractionChange:
    action: str
    memory_id: str | None
    kind: str
    content: str
    scope: str = "project"
    promotion_reason: str = ""
    confidence: float = 0.0
    requires_user_confirmation: bool = False


@dataclass(frozen=True)
class MemoryCandidate:
    kind: str
    content: str
    keywords: list[str]
    scope: Literal["session", "candidate", "long_term", "project"]
    promotion_reason: str
    confidence: float
    requires_user_confirmation: bool = False


@dataclass(frozen=True)
class MemoryExtractionResult:
    triggered: bool
    changes: list[MemoryExtractionChange]
    diagnostics: dict[str, object]


class MemoryExtractor:
    db_kind_to_file_type = {
        "user_preference": "user",
        "feedback": "feedback",
        "project_fact": "project",
        "architecture_fact": "project",
        "reference": "reference",
    }

    def __init__(
        self,
        memory_directory: MemoryDirectoryService | None = None,
    ) -> None:
        self.memory_directory = memory_directory or MemoryDirectoryService()

    def extract_from_turn(
        self,
        db: Session,
        *,
        session_id: str,
        project_id: str,
        messages: list[str],
        events: list[str] | None = None,
        source_ref: str | None = None,
        workspace_root: str | None = None,
        force: bool = False,
    ) -> MemoryExtractionResult:
        if workspace_root is None:
            from app.services.runtime_services import resolve_agent_workspace_root

            workspace_root = str(resolve_agent_workspace_root())
        recent = [message for message in messages[-8:] if message.strip()]
        if not recent:
            return MemoryExtractionResult(False, [], {"reason": "no_recent_messages"})
        joined = "\n".join(recent)
        skip_reasons = self._skip_reasons(joined)
        recall_only_reasons = self._recall_only_reasons(joined)
        should_trigger = force or self._has_memory_signal(joined)
        if not should_trigger:
            return MemoryExtractionResult(False, [], {"reason": "no_memory_signal"})
        if skip_reasons or recall_only_reasons:
            combined_reasons = skip_reasons + recall_only_reasons
            memory_scope = "long_term" if "memory_recall_question" in combined_reasons else "session"
            if "memory_recall_question" in combined_reasons and any(
                reason in combined_reasons
                for reason in ("explicit_do_not_remember", "session_only")
            ):
                memory_scope = "session"
            return MemoryExtractionResult(
                True,
                [],
                {
                    "reason": "blocked_by_non_persistable_signal",
                    "candidate_count": 0,
                    "accepted_count": 0,
                    "file_write_count": 0,
                    "skipped_count": 1,
                    "skip_reasons": combined_reasons,
                    "memory_scope": memory_scope,
                    "memory_type": None,
                    "target_scope": memory_scope,
                    "target_memory_type": None,
                    "promotion_reason": "用户明确要求不要写入长期记忆或内容属于临时上下文",
                    "requires_user_confirmation": False,
                    "event_count": len(events or []),
                },
            )

        changes: list[MemoryExtractionChange] = []
        file_write_count = 0
        forget_queries = self._forget_queries(joined)
        for query in forget_queries:
            forget_result = self.memory_directory.forget_memory(
                workspace_root=workspace_root,
                query=query,
            )
            for path in forget_result.deleted_files:
                changes.append(MemoryExtractionChange("deleted_file", None, "memdir", path))

        candidates = self._candidates(joined)
        accepted = [
            candidate for candidate in candidates if candidate.scope in {"long_term", "project"}
        ]
        skipped = [
            candidate for candidate in candidates if candidate.scope not in {"long_term", "project"}
        ]
        instruction_duplicates = [
            candidate
            for candidate in accepted
            if self._duplicates_instruction_memory(candidate.content, workspace_root=workspace_root)
        ]
        if instruction_duplicates:
            skipped.extend(
                MemoryCandidate(
                    kind=candidate.kind,
                    content=candidate.content,
                    keywords=candidate.keywords,
                    scope="session",
                    promotion_reason="skipped_by_instruction_memory_duplicate",
                    confidence=0.0,
                    requires_user_confirmation=False,
                )
                for candidate in instruction_duplicates
            )
            duplicate_keys = {(candidate.kind, candidate.content) for candidate in instruction_duplicates}
            accepted = [
                candidate
                for candidate in accepted
                if (candidate.kind, candidate.content) not in duplicate_keys
            ]
        for candidate in accepted:
            file_type = self.db_kind_to_file_type.get(candidate.kind, "project")
            header = self.memory_directory.write_memory_file(
                workspace_root=workspace_root,
                memory_type=file_type,  # type: ignore[arg-type]
                name=self._memory_name(file_type, candidate.content),
                description=self._description(candidate.content),
                content=candidate.content,
                hook=self._description(candidate.content, limit=150),
                keywords=candidate.keywords,
                confidence=candidate.confidence,
                source_session_id=session_id,
                source_run_id=source_ref,
            )
            file_write_count += 1
            changes.append(
                MemoryExtractionChange(
                    "written_file",
                    None,
                    header.type,
                    header.path,
                    scope="long_term",
                    promotion_reason=candidate.promotion_reason,
                    confidence=candidate.confidence,
                    requires_user_confirmation=candidate.requires_user_confirmation,
                )
            )

        return MemoryExtractionResult(
            triggered=True,
            changes=changes,
            diagnostics={
                "candidate_count": len(candidates),
                "accepted_count": len(accepted),
                "file_write_count": file_write_count,
                "skipped_count": len(skipped),
                "skip_reasons": [
                    {
                        "content": candidate.content,
                        "reason": candidate.promotion_reason,
                        "memory_scope": "long_term",
                        "memory_type": candidate.kind,
                        "target_scope": "long_term",
                        "target_memory_type": candidate.kind,
                    }
                    for candidate in skipped
                ],
                "skipped_by_instruction_memory_duplicate": bool(instruction_duplicates),
                "forget_count": len(forget_queries),
                "event_count": len(events or []),
                "memory_scope": "long_term" if accepted else "session",
                "memory_type": accepted[0].kind if accepted else None,
                "target_scope": "long_term" if accepted else "session",
                "target_memory_type": accepted[0].kind if accepted else None,
                "promotion_reason": self._promotion_summary(accepted, skipped),
                "requires_user_confirmation": any(
                    candidate.requires_user_confirmation for candidate in candidates
                ),
            },
        )

    @staticmethod
    def _has_memory_signal(text: str) -> bool:
        if MemoryExtractor._skip_reasons(text):
            return True
        return any(
            marker in text
            for marker in (
                "记住",
                "忘记",
                "以后",
                "别再",
                "偏好",
                "边界",
                "只完成",
                "参考项目",
                "Claude code",
                "Claude Code",
            )
        )

    @staticmethod
    def _forget_queries(text: str) -> list[str]:
        queries: list[str] = []
        for match in re.finditer(r"(?:忘记|不要再记|删除记忆)([^。\n]+)", text):
            value = match.group(1).strip(" ：:，,")
            if value:
                queries.append(value)
        return queries

    def _candidates(self, text: str) -> list[MemoryCandidate]:
        candidates: list[MemoryCandidate] = []
        for line in self._split_memory_statements(text):
            if "忘记" in line:
                continue
            line_skip_reasons = self._skip_reasons(line)
            if line_skip_reasons:
                candidates.append(
                    MemoryCandidate(
                        kind="skipped",
                        content=line,
                        keywords=self._keywords(line, ["skip", "session"]),
                        scope="session",
                        promotion_reason="; ".join(line_skip_reasons),
                        confidence=0.0,
                    )
                )
                continue
            persistable, scope, reason, confidence = self._persistence_decision(line)
            if not persistable:
                if self._has_memory_signal(line):
                    candidates.append(
                        MemoryCandidate(
                            kind="skipped",
                            content=line,
                            keywords=self._keywords(line, ["candidate"]),
                            scope=scope,
                            promotion_reason=reason,
                            confidence=confidence,
                            requires_user_confirmation=scope == "candidate",
                        )
                    )
                continue
            kind = self._classify_line(line)
            if kind == "user_preference":
                candidates.append(
                    MemoryCandidate(
                        "user_preference",
                        self._normalize("用户偏好", line),
                        self._keywords(line, ["user", "preference", "偏好"]),
                        scope,
                        reason,
                        confidence,
                    )
                )
            elif kind == "feedback":
                candidates.append(
                    MemoryCandidate(
                        "feedback",
                        self._normalize("协作反馈", line),
                        self._keywords(line, ["feedback", "boundary", "边界"]),
                        scope,
                        reason,
                        confidence,
                    )
                )
            elif kind == "reference":
                candidates.append(
                    MemoryCandidate(
                        "reference",
                        self._normalize("外部参考", line),
                        self._keywords(line, ["reference", "claude", "参考项目"]),
                        scope,
                        reason,
                        confidence,
                    )
                )
            elif kind == "project_fact":
                candidates.append(
                    MemoryCandidate(
                        "project_fact",
                        self._normalize("项目事实", line),
                        self._keywords(line, ["project", "context", "memory"]),
                        scope,
                        reason,
                        confidence,
                    )
                )
            elif self._is_project_handoff_fact(line):
                candidates.append(
                    MemoryCandidate(
                        "project_fact",
                        self._normalize("项目事实", line),
                        self._keywords(line, ["project", "handoff", "交接包"]),
                        scope,
                        reason,
                        confidence,
                    )
                )
        return self._dedupe_candidates(candidates)

    @staticmethod
    def _split_memory_statements(text: str) -> list[str]:
        chunks = re.split(r"[。\n；;!?！？]+", text)
        result: list[str] = []
        for chunk in chunks:
            line = chunk.strip()
            if line:
                result.append(line)
        return result

    @staticmethod
    def _classify_line(line: str) -> str:
        lowered = line.lower()
        reference_markers = (
            "类别应该是 reference",
            "类型应该是 reference",
            "kind 应该是 reference",
            "reference",
            "参考信息",
            "参考资料",
            "参考项目",
            "外部资料",
            "来源",
            "借鉴",
            "基于",
            "Claude code",
            "Claude Code",
            "学习项目",
        )
        user_markers = (
            "类别应该是 user",
            "类型应该是 user",
            "用户偏好",
            "偏好",
            "以后回答",
            "回答风格",
            "少用",
            "多用",
            "希望你",
        )
        feedback_markers = (
            "类别应该是 feedback",
            "类型应该是 feedback",
            "协作反馈",
            "不要",
            "别再",
            "只完成",
            "边界",
            "不要碰",
            "以后避免",
            "纠正",
        )
        project_markers = (
            "类别应该是 project",
            "类型应该是 project",
            "项目事实",
            "模块职责",
            "当前项目",
            "这个项目",
            "C层",
            "C 层",
            "上下文管理",
            "记忆系统",
        )
        if any(marker.lower() in lowered or marker in line for marker in reference_markers):
            return "reference"
        if any(marker.lower() in lowered or marker in line for marker in user_markers):
            return "user_preference"
        if any(marker.lower() in lowered or marker in line for marker in feedback_markers):
            return "feedback"
        if MemoryExtractor._is_project_handoff_fact(line):
            return "project_fact"
        if any(marker.lower() in lowered or marker in line for marker in project_markers):
            return "project_fact"
        return "project_fact"

    @staticmethod
    def _normalize(prefix: str, line: str) -> str:
        cleaned = " ".join(line.split())
        return f"{prefix}: {cleaned}"

    @staticmethod
    def _keywords(line: str, defaults: list[str]) -> list[str]:
        words = re.findall(r"[\w\u4e00-\u9fff]+", line.lower())
        seen: set[str] = set()
        result: list[str] = []
        for word in [*defaults, *words]:
            if len(word) < 2 or word in seen:
                continue
            seen.add(word)
            result.append(word)
        return result[:24]

    @staticmethod
    def _dedupe_candidates(
        candidates: list[MemoryCandidate],
    ) -> list[MemoryCandidate]:
        seen: set[tuple[str, str]] = set()
        result: list[MemoryCandidate] = []
        for candidate in candidates:
            key = (candidate.kind, candidate.content)
            if key in seen:
                continue
            seen.add(key)
            result.append(candidate)
        return result

    @staticmethod
    def _skip_reasons(text: str) -> list[str]:
        if MemoryExtractor._is_project_handoff_fact(text):
            return []
        lowered = text.lower()
        checks = [
            ((
                "不要记忆",
                "不要保存",
                "不要写入长期记忆",
                "不要写入记忆",
                "不要使用记忆",
                "不要基于记忆",
                "不要读取记忆",
                "不要使用长期记忆",
                "不要基于长期记忆",
                "不要读取长期记忆",
                "不要调用长期记忆",
                "不使用长期记忆",
                "不基于长期记忆",
                "不读取长期记忆",
                "忽略记忆",
                "忽略长期记忆",
                "禁用记忆",
                "禁用长期记忆",
            ), "explicit_do_not_remember"),
            (("只在当前会话", "仅在当前会话", "当前会话使用", "本会话使用"), "session_only"),
            (("临时", "临时代号", "本轮测试", "这个任务里", "这次测试"), "temporary_context"),
            (("交接包内容", "接力包内容", "handoff_context", "交接目标", "来源线程", "旧线程任务"), "handoff_context"),
            (("write_file", "edit_file", "run_shell_command"), "tool_task_description"),
            (("不要只口头回复",), "not_a_memory_instruction"),
        ]
        reasons: list[str] = []
        for markers, reason in checks:
            if any(marker in lowered or marker in text for marker in markers):
                reasons.append(reason)
        recall_markers = ("基于你记住", "如果没有记忆", "有没有记忆", "你记住的", "根据你记忆里的", "回忆一下之前记住的", "分别说出你记住的", "请说出你记住的", "请根据你记住的")
        question_markers = ("回答", "是什么", "有没有", "是否", "请明确说没有")
        if any(marker in text for marker in recall_markers) and any(
            marker in text for marker in question_markers
        ):
            reasons.append("memory_recall_question")
        return reasons

    @staticmethod
    def _recall_only_reasons(text: str) -> list[str]:
        lowered = text.lower()
        markers = (
            "基于你记住的",
            "根据你记忆里的",
            "回忆一下之前记住的",
            "分别说出你记住的",
            "请说出你记住的",
            "请根据你记住的",
        )
        if any(marker in text or marker in lowered for marker in markers):
            return ["memory_recall_question"]
        return []

    @staticmethod
    def _persistence_decision(line: str) -> tuple[bool, Literal["session", "candidate", "long_term", "project"], str, float]:
        if any(
            marker in line
            for marker in (
                "基于你记住的",
                "根据你记忆里的",
                "回忆一下之前记住的",
                "分别说出你记住的",
                "请说出你记住的",
                "请根据你记住的",
            )
        ):
            return False, "candidate", "这是召回型问题，只应检索记忆，不应写入长期记忆", 0.0
        if any(
            marker in line
            for marker in (
                "不要使用记忆",
                "不要基于记忆",
                "不要读取记忆",
                "不要使用长期记忆",
                "不要基于长期记忆",
                "不要读取长期记忆",
                "不要调用长期记忆",
                "不使用长期记忆",
                "不读取长期记忆",
                "不基于长期记忆",
                "忽略记忆",
                "忽略长期记忆",
                "禁用记忆",
                "禁用长期记忆",
                "不要调用工具",
                "只在当前会话",
            )
        ):
            return False, "session", "用户明确禁用记忆或限定当前会话，不应升级长期记忆", 0.0
        if any(marker in line for marker in ("请记住", "记住：", "记住:")):
            return True, "project", "用户显式要求记住，且未包含临时/禁止持久化信号", 0.84
        if any(marker in line for marker in ("以后", "偏好")):
            return True, "long_term", "用户表达了长期偏好", 0.82
        if any(marker in line for marker in ("边界", "只完成", "不要碰", "别再")):
            return True, "project", "用户表达了长期协作边界或反馈", 0.82
        if "不要" in line:
            return False, "candidate", "包含不要但不是明确长期协作边界，等待用户确认", 0.45
        if any(
            marker in line for marker in ("参考项目", "Claude code", "Claude Code", "学习项目")
        ) and any(intent_marker in line for intent_marker in ("记住", "项目是", "路径", "地址")):
            return True, "project", "用户提供了项目外部参考信息", 0.82
        if MemoryExtractor._is_project_handoff_fact(line):
            return True, "project", "用户提供了项目能力/特色事实", 0.78
        if any(marker in line for marker in ("C层", "C 层", "上下文管理", "记忆系统")) and any(
            intent_marker in line for intent_marker in ("记住", "负责", "当前项目", "这个项目")
        ):
            return True, "project", "用户提供了项目事实", 0.78
        return False, "session", "普通对话先保留在会话上下文，不升级长期记忆", 0.0

    @staticmethod
    def _is_persistable_statement(line: str) -> bool:
        if MemoryExtractor._skip_reasons(line):
            return False
        persistable, _scope, _reason, _confidence = MemoryExtractor._persistence_decision(line)
        return persistable

    @staticmethod
    def _promotion_summary(accepted: list[MemoryCandidate], skipped: list[MemoryCandidate]) -> str:
        if accepted:
            return "；".join(candidate.promotion_reason for candidate in accepted[:3])
        if skipped:
            return "；".join(candidate.promotion_reason for candidate in skipped[:3])
        return "没有可升级为长期/项目记忆的内容"

    @staticmethod
    def _legacy_is_persistable_statement(line: str) -> bool:
        if any(marker in line for marker in ("请记住", "记住：", "记住:", "以后", "偏好")):
            return True
        if any(marker in line for marker in ("不要", "别再", "只完成", "边界", "不要碰")):
            return not any(
                question_marker in line
                for question_marker in ("基于你记住", "回答", "是什么", "有没有", "是否")
            )
        return any(marker in line for marker in ("参考项目", "Claude code", "Claude Code", "学习项目")) and any(
            intent_marker in line for intent_marker in ("记住", "项目是", "路径", "地址")
        )

    @staticmethod
    def _memory_name(file_type: str, content: str) -> str:
        words = re.findall(r"[\w\u4e00-\u9fff]+", content.lower())
        title = "_".join(words[:6]) or file_type
        return f"{file_type}_{title}"

    @staticmethod
    def _description(content: str, *, limit: int = 120) -> str:
        text = " ".join(content.split())
        return text if len(text) <= limit else text[:limit]

    @staticmethod
    def _duplicates_instruction_memory(content: str, *, workspace_root: str | None) -> bool:
        try:
            from app.services.runtime_services import runtime_services

            result = runtime_services.instruction_memory_loader.load(
                workspace_root=workspace_root,
                current_dir=workspace_root,
                include_local=True,
            )
        except Exception:
            return False
        normalized_content = MemoryExtractor._normalize_for_duplicate_check(content)
        if len(normalized_content) < 12:
            return False
        for memory in result.memories:
            normalized_instruction = MemoryExtractor._normalize_for_duplicate_check(memory.content)
            if not normalized_instruction:
                continue
            if normalized_content in normalized_instruction:
                return True
            content_words = set(re.findall(r"[\w\u4e00-\u9fff]+", normalized_content.lower()))
            instruction_words = set(re.findall(r"[\w\u4e00-\u9fff]+", normalized_instruction.lower()))
            if len(content_words) >= 4 and len(content_words.intersection(instruction_words)) >= max(
                4,
                int(len(content_words) * 0.85),
            ):
                return True
        return False

    @staticmethod
    def _normalize_for_duplicate_check(value: str) -> str:
        text = re.sub(r"^(用户偏好|协作反馈|项目事实|外部参考)\s*[:：]\s*", "", value.strip())
        text = re.sub(r"^(用户|assistant|system)\s*[:：]\s*", "", text, flags=re.I)
        text = re.sub(r"^(请)?记住\s*[:：]?\s*", "", text)
        text = re.sub(r"\s+", "", text.lower())
        return text

    @staticmethod
    def _preview(content: str, *, limit: int = 320) -> str:
        text = " ".join(content.split())
        return text if len(text) <= limit else text[:limit] + "..."

    @staticmethod
    def _is_project_handoff_fact(text: str) -> bool:
        return any(
            marker in text
            for marker in ("handoff 是", "handoff功能", "handoff 功能", "线程交接包功能", "交接包功能")
        ) and any(
            intent_marker in text for intent_marker in ("项目", "特色", "能力", "自定义", "记住")
        )
