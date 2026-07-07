from __future__ import annotations

import re
import shutil
import hashlib
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Literal

from app.core.compat import utc_now

MemoryFileType = Literal["user", "feedback", "project", "reference"]

ENTRYPOINT_NAME = "MEMORY.md"
VALID_MEMORY_TYPES: set[str] = {"user", "feedback", "project", "reference"}
MAX_ENTRYPOINT_LINES = 200
MAX_ENTRYPOINT_CHARS = 24_000
MAX_MEMORY_FILE_CHARS = 40_000
MAX_INDEX_TITLE_CHARS = 72
MAX_INDEX_HOOK_CHARS = 80


@dataclass(frozen=True)
class MemoryDirectoryEntry:
    title: str
    filename: str
    hook: str

    def render(self) -> str:
        return f"- [{self.title}]({self.filename}) - {self.hook}"


@dataclass(frozen=True)
class MemoryDirectoryEntryResult:
    path: str
    content: str
    entries: list[MemoryDirectoryEntry]
    truncated: bool
    diagnostics: dict[str, object]


@dataclass(frozen=True)
class MemoryFileHeader:
    path: str
    filename: str
    name: str
    description: str
    type: MemoryFileType
    mtime: float
    title: str = ""
    keywords: list[str] | None = None
    confidence: float | None = None
    status: str = "active"
    memory_id: str | None = None
    content_hash: str | None = None
    token_estimate: int | None = None


@dataclass(frozen=True)
class MemoryForgetResult:
    deleted_files: list[str]
    removed_entries: list[MemoryDirectoryEntry]
    diagnostics: dict[str, object]


@dataclass(frozen=True)
class MemoryAuditFinding:
    path: str
    filename: str
    reasons: list[str]
    severity: str
    title: str
    preview: str


@dataclass(frozen=True)
class MemoryAuditResult:
    findings: list[MemoryAuditFinding]
    diagnostics: dict[str, object]


@dataclass(frozen=True)
class MemoryQuarantineResult:
    quarantined_files: list[str]
    removed_entries: list[MemoryDirectoryEntry]
    diagnostics: dict[str, object]


@dataclass(frozen=True)
class MemoryMaintenanceResult:
    moved_files: list[str]
    repaired_files: list[str]
    duplicate_files: list[str]
    indexed_files: list[str]
    diagnostics: dict[str, object]


class MemoryDirectoryService:
    def __init__(self, *, memory_dir: str | Path | None = None) -> None:
        self.memory_dir_override = Path(memory_dir).expanduser() if memory_dir else None

    def memory_dir(self, workspace_root: str | Path | None) -> Path:
        if self.memory_dir_override:
            return self.memory_dir_override.resolve()
        if workspace_root is None:
            root = Path(__file__).resolve().parents[3]
        else:
            root = Path(workspace_root).expanduser().resolve()
        return root / ".codeagent" / "memory"

    def ensure_memory_dir(self, workspace_root: str | Path | None) -> Path:
        directory = self.memory_dir(workspace_root)
        directory.mkdir(parents=True, exist_ok=True)
        entrypoint = directory / ENTRYPOINT_NAME
        if not entrypoint.exists():
            entrypoint.write_text("", encoding="utf-8")
        return directory

    def load_entrypoint(self, workspace_root: str | Path | None) -> MemoryDirectoryEntryResult:
        directory = self.ensure_memory_dir(workspace_root)
        entrypoint = directory / ENTRYPOINT_NAME
        raw = entrypoint.read_text(encoding="utf-8")
        if self._entrypoint_needs_rebuild(raw):
            self._write_rebuilt_memory_index(directory=directory, workspace_root=workspace_root)
            raw = entrypoint.read_text(encoding="utf-8")
        content, truncated = self._truncate_entrypoint(raw)
        return MemoryDirectoryEntryResult(
            path=str(entrypoint),
            content=content,
            entries=self._parse_entries(content),
            truncated=truncated,
            diagnostics={
                "memory_dir": str(directory),
                "entrypoint": str(entrypoint),
                "entry_count": len(self._parse_entries(content)),
                "truncated": truncated,
            },
        )

    def scan_memory_files(self, workspace_root: str | Path | None) -> list[MemoryFileHeader]:
        directory = self.ensure_memory_dir(workspace_root)
        headers: list[MemoryFileHeader] = []
        for path in sorted(directory.rglob("*.md")):
            if path.name == ENTRYPOINT_NAME or self._is_hidden_memory_path(path, directory):
                continue
            parsed = self._read_header(path)
            if parsed:
                headers.append(parsed)
        return headers

    def write_memory_file(
        self,
        *,
        workspace_root: str | Path | None,
        memory_type: MemoryFileType,
        name: str,
        description: str,
        content: str,
        hook: str | None = None,
        keywords: list[str] | None = None,
        confidence: float = 0.82,
        source_session_id: str | None = None,
        source_run_id: str | None = None,
        status: str = "active",
    ) -> MemoryFileHeader:
        if memory_type not in VALID_MEMORY_TYPES:
            raise ValueError(f"invalid memory type: {memory_type}")
        directory = self.ensure_memory_dir(workspace_root)
        type_directory = self._type_directory(directory, memory_type)
        type_directory.mkdir(parents=True, exist_ok=True)
        slug = self._slugify(name or description or memory_type)
        filename = self._safe_filename(f"{memory_type}_{slug}.md")
        path = self._safe_child_path(type_directory, filename)
        body = content.strip()
        if len(body) > MAX_MEMORY_FILE_CHARS:
            body = body[:MAX_MEMORY_FILE_CHARS] + "\n\n[... memory file truncated ...]"
        now = utc_now().isoformat()
        memory_id = self._memory_id(filename)
        resolved_keywords = keywords or self._keywords(" ".join([name, description]))
        rendered = (
            "---\n"
            f"id: {memory_id}\n"
            f"name: {self._frontmatter_value(name or slug)}\n"
            f"title: {self._frontmatter_value(name or slug)}\n"
            f"description: {self._frontmatter_value(description or body[:120])}\n"
            f"type: {memory_type}\n"
            f"keywords: {self._frontmatter_list(resolved_keywords)}\n"
            f"confidence: {confidence:.2f}\n"
            f"status: {self._frontmatter_value(status)}\n"
            f"created_at: {now}\n"
            f"updated_at: {now}\n"
            f"source_session_id: {self._frontmatter_value(source_session_id or '')}\n"
            f"source_run_id: {self._frontmatter_value(source_run_id or '')}\n"
            "---\n\n"
            f"{body}\n"
        )
        path.write_text(rendered, encoding="utf-8")
        header = self._read_header(path)
        if header is None:
            raise ValueError(f"failed to write memory file: {path}")
        self.update_memory_index(
            workspace_root=workspace_root,
            entry=MemoryDirectoryEntry(
                title=self._index_title(name or slug, memory_type, resolved_keywords),
                filename=self._relative_memory_path(directory, path),
                hook=self._index_hook(
                    memory_type=memory_type,
                    description=description,
                    keywords=resolved_keywords,
                ),
            ),
        )
        return header

    def update_memory_index(
        self,
        *,
        workspace_root: str | Path | None,
        entry: MemoryDirectoryEntry,
    ) -> MemoryDirectoryEntryResult:
        directory = self.ensure_memory_dir(workspace_root)
        entrypoint = directory / ENTRYPOINT_NAME
        current = self.load_entrypoint(workspace_root)
        entries = [item for item in current.entries if item.filename != entry.filename]
        entries.append(
            MemoryDirectoryEntry(
                title=self._short_text(entry.title, MAX_INDEX_TITLE_CHARS),
                filename=self._safe_entry_filename(entry.filename),
                hook=self._short_text(entry.hook, MAX_INDEX_HOOK_CHARS),
            )
        )
        content = "\n".join(item.render() for item in entries) + ("\n" if entries else "")
        content, _truncated = self._truncate_entrypoint(content)
        entrypoint.write_text(content, encoding="utf-8")
        return self.load_entrypoint(workspace_root)

    def rebuild_memory_index(
        self,
        *,
        workspace_root: str | Path | None,
    ) -> MemoryDirectoryEntryResult:
        directory = self.ensure_memory_dir(workspace_root)
        self._write_rebuilt_memory_index(directory=directory, workspace_root=workspace_root)
        return self.load_entrypoint(workspace_root)

    def _write_rebuilt_memory_index(
        self,
        *,
        directory: Path,
        workspace_root: str | Path | None,
    ) -> None:
        headers = sorted(
            [header for header in self.scan_memory_files(workspace_root) if header.status == "active"],
            key=lambda item: (item.type, item.title or item.name, item.filename),
        )
        entries = [
            MemoryDirectoryEntry(
                title=self._short_text(
                    self._index_title(
                        header.title or header.name or Path(header.path).stem,
                        header.type,
                        header.keywords or [],
                    ),
                    MAX_INDEX_TITLE_CHARS,
                ),
                filename=self._relative_memory_path(directory, Path(header.path)),
                hook=self._index_hook(
                    memory_type=header.type,
                    description=header.description,
                    keywords=header.keywords or [],
                ),
            )
            for header in headers
        ]
        content = "\n".join(entry.render() for entry in entries) + ("\n" if entries else "")
        content, _truncated = self._truncate_entrypoint(content)
        (directory / ENTRYPOINT_NAME).write_text(content, encoding="utf-8")

    def organize_memory_directory(
        self,
        *,
        workspace_root: str | Path | None,
    ) -> MemoryMaintenanceResult:
        directory = self.ensure_memory_dir(workspace_root)
        moved_files: list[str] = []
        repaired_files: list[str] = []
        duplicate_files: list[str] = []

        for memory_type in sorted(VALID_MEMORY_TYPES):
            self._type_directory(directory, memory_type).mkdir(parents=True, exist_ok=True)

        for header in list(self.scan_memory_files(workspace_root)):
            source = Path(header.path)
            target_directory = self._type_directory(directory, header.type)
            target_directory.mkdir(parents=True, exist_ok=True)
            target = target_directory / source.name
            if source.parent != target_directory:
                target = self._unique_path(target)
                shutil.move(str(source), str(target))
                moved_files.append(str(target.resolve()))
                source = target
            if self._repair_memory_frontmatter(source, memory_type=header.type):
                repaired_files.append(str(source.resolve()))

        duplicate_root = directory / ".duplicates"
        by_key: dict[tuple[str, str], list[MemoryFileHeader]] = {}
        for header in self.scan_memory_files(workspace_root):
            path = Path(header.path)
            try:
                _frontmatter, body = self._split_frontmatter(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError):
                continue
            key = (header.type, self._normalized_body(body))
            if key[1]:
                by_key.setdefault(key, []).append(header)

        for (_memory_type, _body_key), headers in by_key.items():
            if len(headers) <= 1:
                continue
            keep = max(headers, key=lambda item: item.mtime)
            for header in headers:
                if header.path == keep.path:
                    continue
                source = Path(header.path)
                target_dir = duplicate_root / header.type
                target_dir.mkdir(parents=True, exist_ok=True)
                target = self._unique_path(target_dir / source.name)
                shutil.move(str(source), str(target))
                duplicate_files.append(str(target.resolve()))

        entrypoint = self.rebuild_memory_index(workspace_root=workspace_root)
        return MemoryMaintenanceResult(
            moved_files=moved_files,
            repaired_files=repaired_files,
            duplicate_files=duplicate_files,
            indexed_files=[entry.filename for entry in entrypoint.entries],
            diagnostics={
                "memory_dir": str(directory),
                "moved_count": len(moved_files),
                "repaired_count": len(repaired_files),
                "duplicate_count": len(duplicate_files),
                "index_entry_count": len(entrypoint.entries),
                "layout": "typed_directories_v1",
            },
        )

    def forget_memory(
        self,
        *,
        workspace_root: str | Path | None,
        query: str,
    ) -> MemoryForgetResult:
        directory = self.ensure_memory_dir(workspace_root)
        deleted_dir = directory / ".deleted"
        deleted_dir.mkdir(exist_ok=True)
        query_words = set(self._keywords(query))
        removed: list[MemoryDirectoryEntry] = []
        deleted_files: list[str] = []
        keep_entries: list[MemoryDirectoryEntry] = []
        entrypoint = self.load_entrypoint(workspace_root)
        headers = {header.filename: header for header in self.scan_memory_files(workspace_root)}
        for entry in entrypoint.entries:
            header = headers.get(entry.filename)
            haystack = " ".join(
                [
                    entry.title,
                    entry.filename,
                    entry.hook,
                    header.name if header else "",
                    header.description if header else "",
                ]
            )
            source = self._entry_path(directory, entry.filename)
            if source.exists() and self._is_relative_to(source.resolve(), directory):
                try:
                    haystack += " " + source.read_text(encoding="utf-8")[:4_000]
                except (OSError, UnicodeDecodeError):
                    pass
            matched = bool(
                query_words and query_words.intersection(self._keywords(haystack))
            ) or bool(query.strip() and query.strip() in haystack)
            if matched:
                removed.append(entry)
                if source.exists() and self._is_relative_to(source.resolve(), directory):
                    target = deleted_dir / source.name
                    if target.exists():
                        target = deleted_dir / f"{source.stem}_{int(source.stat().st_mtime)}.md"
                    shutil.move(str(source), str(target))
                    deleted_files.append(str(target))
            else:
                keep_entries.append(entry)
        (directory / ENTRYPOINT_NAME).write_text(
            "\n".join(entry.render() for entry in keep_entries)
            + ("\n" if keep_entries else ""),
            encoding="utf-8",
        )
        return MemoryForgetResult(
            deleted_files=deleted_files,
            removed_entries=removed,
            diagnostics={"query": query, "removed_count": len(removed)},
        )

    def audit_memory(
        self,
        *,
        workspace_root: str | Path | None,
    ) -> MemoryAuditResult:
        directory = self.ensure_memory_dir(workspace_root)
        findings: list[MemoryAuditFinding] = []
        for header in self.scan_memory_files(workspace_root):
            path = Path(header.path)
            try:
                raw = path.read_text(encoding="utf-8")
            except (OSError, UnicodeDecodeError):
                continue
            reasons = self._pollution_reasons(
                " ".join([header.name, header.description, raw])
            )
            if not reasons:
                continue
            findings.append(
                MemoryAuditFinding(
                    path=str(path.resolve()),
                    filename=header.filename,
                    reasons=reasons,
                    severity="high" if self._high_severity_reasons(reasons) else "medium",
                    title=header.name or header.filename,
                    preview=self._short_text(raw.replace("\n", " "), 220),
                )
            )
        return MemoryAuditResult(
            findings=findings,
            diagnostics={
                "memory_dir": str(directory),
                "finding_count": len(findings),
                "reason_counts": self._reason_counts(findings),
            },
        )

    def quarantine_memories(
        self,
        *,
        workspace_root: str | Path | None,
        reasons: list[str] | None = None,
    ) -> MemoryQuarantineResult:
        directory = self.ensure_memory_dir(workspace_root)
        quarantine_dir = directory / ".quarantine"
        quarantine_dir.mkdir(exist_ok=True)
        wanted = set(reasons or [])
        audit = self.audit_memory(workspace_root=workspace_root)
        entrypoint = self.load_entrypoint(workspace_root)
        finding_by_filename = {
            finding.filename: finding
            for finding in audit.findings
            if not wanted or wanted.intersection(finding.reasons)
        }
        keep_entries: list[MemoryDirectoryEntry] = []
        removed_entries: list[MemoryDirectoryEntry] = []
        quarantined_files: list[str] = []
        for entry in entrypoint.entries:
            finding = finding_by_filename.get(entry.filename)
            if not finding:
                keep_entries.append(entry)
                continue
            removed_entries.append(entry)
            source = self._entry_path(directory, entry.filename)
            if source.exists() and self._is_relative_to(source.resolve(), directory):
                target = quarantine_dir / source.name
                if target.exists():
                    target = quarantine_dir / f"{source.stem}_{int(source.stat().st_mtime)}.md"
                shutil.move(str(source), str(target))
                quarantined_files.append(str(target.resolve()))
        for filename, finding in finding_by_filename.items():
            source = self._entry_path(directory, filename)
            if not source.exists():
                continue
            target = quarantine_dir / source.name
            if target.exists():
                target = quarantine_dir / f"{source.stem}_{int(source.stat().st_mtime)}.md"
            shutil.move(str(source), str(target))
            quarantined_files.append(str(target.resolve()))
        (directory / ENTRYPOINT_NAME).write_text(
            "\n".join(entry.render() for entry in keep_entries)
            + ("\n" if keep_entries else ""),
            encoding="utf-8",
        )
        return MemoryQuarantineResult(
            quarantined_files=sorted(set(quarantined_files)),
            removed_entries=removed_entries,
            diagnostics={
                "memory_dir": str(directory),
                "quarantine_dir": str(quarantine_dir),
                "quarantined_count": len(set(quarantined_files)),
                "removed_entry_count": len(removed_entries),
                "requested_reasons": sorted(wanted),
            },
        )

    def read_memory_file(self, path: str | Path) -> str:
        memory_path = Path(path).resolve()
        content = memory_path.read_text(encoding="utf-8")
        if len(content) > MAX_MEMORY_FILE_CHARS:
            return content[:MAX_MEMORY_FILE_CHARS] + "\n\n[... memory file truncated ...]"
        return content

    def _read_header(self, path: Path) -> MemoryFileHeader | None:
        try:
            raw = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            return None
        frontmatter, _body = self._split_frontmatter(raw)
        memory_type = frontmatter.get("type", "project")
        if memory_type not in VALID_MEMORY_TYPES:
            return None
        keywords = self._frontmatter_keywords(frontmatter.get("keywords") or "")
        content_hash = hashlib.sha256(raw.encode("utf-8")).hexdigest()
        return MemoryFileHeader(
            path=str(path.resolve()),
            filename=self._relative_memory_path(self._memory_root_for_path(path), path),
            name=frontmatter.get("name") or path.stem,
            description=frontmatter.get("description") or "",
            type=memory_type,  # type: ignore[arg-type]
            mtime=path.stat().st_mtime,
            title=frontmatter.get("title") or frontmatter.get("name") or path.stem,
            keywords=keywords,
            confidence=_float_or_none(frontmatter.get("confidence")),
            status=frontmatter.get("status") or "active",
            memory_id=frontmatter.get("id"),
            content_hash=content_hash,
            token_estimate=max(1, len(raw) // 4),
        )

    @staticmethod
    def _split_frontmatter(raw: str) -> tuple[dict[str, str], str]:
        if not raw.startswith("---"):
            return {}, raw
        match = re.match(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)(.*)\Z", raw, flags=re.S)
        if not match:
            return {}, raw
        frontmatter: dict[str, str] = {}
        for line in match.group(1).splitlines():
            if ":" not in line:
                continue
            key, value = line.split(":", 1)
            frontmatter[key.strip()] = value.strip().strip("'\"")
        return frontmatter, match.group(2)

    @staticmethod
    def _parse_entries(content: str) -> list[MemoryDirectoryEntry]:
        entries: list[MemoryDirectoryEntry] = []
        pattern = re.compile(
            r"^\s*-\s*\[(?P<title>[^\]]+)\]\((?P<file>[^)]+)\)\s*"
            r"[-—]\s*(?P<hook>.+)$"
        )
        for line in content.splitlines():
            match = pattern.match(line)
            if not match:
                continue
            entries.append(
                MemoryDirectoryEntry(
                    title=match.group("title").strip(),
                    filename=match.group("file").strip(),
                    hook=match.group("hook").strip(),
                )
            )
        return entries

    @staticmethod
    def _truncate_entrypoint(raw: str) -> tuple[str, bool]:
        lines = raw.splitlines()[:MAX_ENTRYPOINT_LINES]
        content = "\n".join(lines)
        truncated = len(raw.splitlines()) > MAX_ENTRYPOINT_LINES
        if len(content) > MAX_ENTRYPOINT_CHARS:
            content = content[:MAX_ENTRYPOINT_CHARS]
            truncated = True
        if truncated:
            content += (
                "\n\n> WARNING: MEMORY.md was truncated. Keep index entries concise "
                "and move details into topic files. Do not put full memory facts here."
            )
        return content, truncated

    @staticmethod
    def _entrypoint_needs_rebuild(raw: str) -> bool:
        if not raw.strip():
            return False
        if any(marker in raw for marker in ("请记住", "记住：", "记住:", "用户:", "assistant:")):
            return True
        for line in raw.splitlines():
            if len(line) > 180:
                return True
            if " - " in line and any(marker in line for marker in (" 是 ", " 是", "为 ", "负责")):
                return True
        return False

    @staticmethod
    def _slugify(value: str) -> str:
        words = re.findall(r"[a-zA-Z0-9\u4e00-\u9fff]+", value.lower())
        slug = "_".join(words[:8]) or "memory"
        return slug[:80]

    @staticmethod
    def _safe_filename(filename: str) -> str:
        cleaned = re.sub(r"[^a-zA-Z0-9_.\-\u4e00-\u9fff]", "_", filename)
        cleaned = cleaned.replace("..", "_").strip("._")
        if not cleaned.endswith(".md"):
            cleaned += ".md"
        return cleaned or "memory.md"

    @staticmethod
    def _safe_entry_filename(filename: str) -> str:
        parts = [part for part in str(filename).replace("\\", "/").split("/") if part]
        if not parts:
            return "memory.md"
        if any(part in {".", ".."} for part in parts):
            raise ValueError("memory index entry path escapes memory directory")
        safe_dirs = [
            re.sub(r"[^a-zA-Z0-9_.\-\u4e00-\u9fff]", "_", part).replace("..", "_").strip("._")
            for part in parts[:-1]
        ]
        safe_file = MemoryDirectoryService._safe_filename(parts[-1])
        return "/".join([part for part in [*safe_dirs, safe_file] if part])

    @staticmethod
    def _index_title(value: str, memory_type: str, keywords: list[str] | None = None) -> str:
        cleaned = MemoryDirectoryService._strip_memory_instruction_prefix(value)
        cleaned = cleaned.replace("请记住", "").replace("记住", "")
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" ：:，,。.;；")
        looks_like_fact = any(marker in cleaned for marker in (" 是", "是 ", "负责", "不要", "以后"))
        if not cleaned or looks_like_fact or len(cleaned) > MAX_INDEX_TITLE_CHARS:
            safe_keywords = [
                MemoryDirectoryService._safe_index_keyword(keyword)
                for keyword in (keywords or [])
            ]
            safe_keywords = [keyword for keyword in safe_keywords if keyword][:3]
            cleaned = "_".join([memory_type, *safe_keywords]) if safe_keywords else memory_type
        return MemoryDirectoryService._short_text(cleaned, MAX_INDEX_TITLE_CHARS)

    @staticmethod
    def _index_hook(
        *,
        memory_type: str,
        description: str,
        keywords: list[str],
    ) -> str:
        keyword_part = ", ".join(
            MemoryDirectoryService._safe_index_keyword(keyword)
            for keyword in keywords[:5]
            if MemoryDirectoryService._safe_index_keyword(keyword)
        )
        description_part = MemoryDirectoryService._description_topic(description)
        parts = [f"type={memory_type}"]
        if keyword_part:
            parts.append(f"keywords={keyword_part}")
        if description_part:
            parts.append(f"desc={description_part}")
        return MemoryDirectoryService._short_text("; ".join(parts), MAX_INDEX_HOOK_CHARS)

    @staticmethod
    def _description_topic(value: str) -> str:
        text = MemoryDirectoryService._strip_memory_instruction_prefix(value)
        text = re.sub(r"\s+", " ", text).strip(" ：:，,。.;；")
        if not text:
            return ""
        if any(marker in text for marker in ("是", "为", "=", "：", ":", "不要", "请", "用户")):
            tokens = MemoryDirectoryService._keywords(text)
            return ", ".join(tokens[:3])
        return MemoryDirectoryService._short_text(text, 36)

    @staticmethod
    def _strip_memory_instruction_prefix(value: str) -> str:
        text = str(value or "")
        text = re.sub(r"^(用户偏好|协作反馈|项目事实|外部参考)\s*[:：]\s*", "", text)
        text = re.sub(r"^(用户|assistant|system)\s*[:：]\s*", "", text, flags=re.I)
        text = re.sub(r"^(请)?记住\s*[:：]?\s*", "", text)
        return text

    @staticmethod
    def _safe_index_keyword(value: str) -> str:
        keyword = re.sub(r"\s+", "_", str(value or "").strip())
        if len(keyword) > 24:
            keyword = keyword[:24]
        if keyword in {"请记住", "记住", "用户", "assistant", "system"}:
            return ""
        return keyword

    @staticmethod
    def _safe_child_path(directory: Path, filename: str) -> Path:
        path = (directory / filename).resolve()
        if not MemoryDirectoryService._is_relative_to(path, directory.resolve()):
            raise ValueError("memory file path escapes memory directory")
        return path

    @staticmethod
    def _entry_path(directory: Path, filename: str) -> Path:
        path = (directory / str(filename).replace("\\", "/")).resolve()
        if not MemoryDirectoryService._is_relative_to(path, directory.resolve()):
            raise ValueError("memory index entry path escapes memory directory")
        return path

    @staticmethod
    def _type_directory(directory: Path, memory_type: str) -> Path:
        if memory_type not in VALID_MEMORY_TYPES:
            raise ValueError(f"invalid memory type: {memory_type}")
        return directory / memory_type

    @staticmethod
    def _relative_memory_path(directory: Path, path: Path) -> str:
        return path.resolve().relative_to(directory.resolve()).as_posix()

    @staticmethod
    def _memory_root_for_path(path: Path) -> Path:
        if path.parent.name in VALID_MEMORY_TYPES:
            return path.parent.parent
        return path.parent

    @staticmethod
    def _is_hidden_memory_path(path: Path, directory: Path) -> bool:
        try:
            relative = path.resolve().relative_to(directory.resolve())
        except ValueError:
            return True
        return any(part.startswith(".") for part in relative.parts[:-1])

    @staticmethod
    def _unique_path(path: Path) -> Path:
        if not path.exists():
            return path
        for index in range(1, 10_000):
            candidate = path.with_name(f"{path.stem}_{index}{path.suffix}")
            if not candidate.exists():
                return candidate
        raise ValueError(f"unable to allocate unique memory path: {path}")

    def _repair_memory_frontmatter(self, path: Path, *, memory_type: str) -> bool:
        raw = path.read_text(encoding="utf-8")
        frontmatter, body = self._split_frontmatter(raw)
        changed = False
        name = frontmatter.get("name") or path.stem
        title = frontmatter.get("title") or name
        description = frontmatter.get("description") or self._short_text(body, 120)
        keywords = self._frontmatter_keywords(frontmatter.get("keywords") or "")
        if not keywords:
            keywords = self._keywords(" ".join([title, description]))
        repaired = {
            "id": frontmatter.get("id") or self._memory_id(path.name),
            "name": name,
            "title": title,
            "description": description,
            "type": frontmatter.get("type") or memory_type,
            "keywords": self._frontmatter_list(keywords),
            "confidence": frontmatter.get("confidence") or "0.82",
            "status": frontmatter.get("status") or "active",
            "created_at": frontmatter.get("created_at") or utc_now().isoformat(),
            "updated_at": utc_now().isoformat(),
            "source_session_id": frontmatter.get("source_session_id") or "",
            "source_run_id": frontmatter.get("source_run_id") or "",
        }
        ordered_keys = [
            "id",
            "name",
            "title",
            "description",
            "type",
            "keywords",
            "confidence",
            "status",
            "created_at",
            "updated_at",
            "source_session_id",
            "source_run_id",
        ]
        lines = []
        for key in ordered_keys:
            if key == "keywords":
                lines.append(f"keywords: {repaired[key]}")
            elif key == "type":
                lines.append(f"type: {memory_type}")
            else:
                lines.append(f"{key}: {self._frontmatter_value(str(repaired[key]))}")
        rendered = "---\n" + "\n".join(lines) + "\n---\n\n" + body.strip() + "\n"
        if rendered != raw:
            path.write_text(rendered, encoding="utf-8")
            changed = True
        return changed

    @staticmethod
    def _normalized_body(body: str) -> str:
        text = re.sub(r"\s+", " ", body.strip().lower())
        text = re.sub(r"source_(?:session|run)_id:\s*\S+", "", text)
        return text

    @staticmethod
    def _frontmatter_value(value: str) -> str:
        return str(value).replace("\n", " ").replace("\r", " ").strip()[:240]

    @staticmethod
    def _frontmatter_list(values: list[str]) -> str:
        cleaned = [MemoryDirectoryService._frontmatter_value(value) for value in values[:24] if value]
        return "[" + ", ".join(cleaned) + "]"

    @staticmethod
    def _frontmatter_keywords(value: str) -> list[str]:
        cleaned = value.strip()
        if cleaned.startswith("[") and cleaned.endswith("]"):
            cleaned = cleaned[1:-1]
        return [
            item.strip().strip("'\"")
            for item in cleaned.split(",")
            if item.strip().strip("'\"")
        ][:24]

    @staticmethod
    def _short_text(value: str, limit: int) -> str:
        text = " ".join(str(value).split())
        return text if len(text) <= limit else text[:limit]

    @staticmethod
    def _content_preview(value: str, limit: int = 320) -> str:
        text = " ".join(str(value).split())
        return text if len(text) <= limit else text[:limit] + "..."

    @staticmethod
    def _memory_id(filename: str) -> str:
        digest = hashlib.sha1(filename.encode("utf-8")).hexdigest()[:12]
        return f"mem_{digest}"

    @staticmethod
    def _keywords(text: str) -> list[str]:
        return [word for word in re.findall(r"[\w\u4e00-\u9fff]+", text.lower()) if len(word) >= 2]

    @staticmethod
    def _pollution_reasons(text: str) -> list[str]:
        lowered = text.lower()
        checks = [
            (("assistant_message", "user_message"), "transcript_role_leak"),
            (("记忆测试", "memdeep", "memverify"), "test_memory_artifact"),
            (("基于你记住的", "根据你记忆里的", "回忆一下之前记住的", "分别说出你记住的", "请说出你记住的"), "memory_recall_question"),
            (("write_file", "edit_file", "run_shell_command", "tool_call", "工具创建文件", "调用工具", "请修改文件", "必须走审批"), "tool_task_description"),
            (("handoff", "交接包", "接力包", "handoff_context", "交接目标"), "handoff_context"),
            (("不要记忆", "不要保存", "不要写入长期记忆", "不要使用记忆", "不要基于记忆", "只在当前会话"), "negative_or_session_only"),
            (("临时代号", "本轮测试", "deep-", "goal-0630", "deep2-", "这个任务里"), "temporary_context"),
            (("approval_request", "diff_review", "waiting_approval"), "runtime_event_leak"),
        ]
        reasons: list[str] = []
        for markers, reason in checks:
            if any(marker in lowered or marker in text for marker in markers):
                reasons.append(reason)
        return reasons

    @staticmethod
    def _high_severity_reasons(reasons: list[str]) -> bool:
        return bool({"tool_task_description", "handoff_context", "negative_or_session_only"}.intersection(reasons))

    @staticmethod
    def _reason_counts(findings: list[MemoryAuditFinding]) -> dict[str, int]:
        counts: dict[str, int] = {}
        for finding in findings:
            for reason in finding.reasons:
                counts[reason] = counts.get(reason, 0) + 1
        return counts

    @staticmethod
    def _is_relative_to(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False


def _float_or_none(value: str | None) -> float | None:
    if value is None or value == "":
        return None
    try:
        return float(value)
    except ValueError:
        return None
