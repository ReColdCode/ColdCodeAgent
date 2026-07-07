from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

MAX_MEMORY_CHARACTER_COUNT = 40_000
MAX_INCLUDE_DEPTH = 5

InstructionMemoryType = Literal["user", "project", "local", "include"]

TEXT_FILE_EXTENSIONS = {
    "",
    ".adoc",
    ".astro",
    ".bash",
    ".bat",
    ".c",
    ".cfg",
    ".cmd",
    ".conf",
    ".cpp",
    ".cs",
    ".css",
    ".csv",
    ".diff",
    ".env",
    ".go",
    ".graphql",
    ".h",
    ".html",
    ".ini",
    ".java",
    ".js",
    ".json",
    ".jsx",
    ".kt",
    ".lock",
    ".log",
    ".lua",
    ".md",
    ".mjs",
    ".patch",
    ".php",
    ".properties",
    ".proto",
    ".ps1",
    ".py",
    ".rb",
    ".rs",
    ".rst",
    ".scss",
    ".sh",
    ".sql",
    ".swift",
    ".toml",
    ".ts",
    ".tsx",
    ".txt",
    ".vue",
    ".xml",
    ".yaml",
    ".yml",
}


@dataclass(frozen=True)
class InstructionMemory:
    path: str
    type: InstructionMemoryType
    content: str
    parent: str | None = None
    paths: list[str] = field(default_factory=list)
    truncated: bool = False
    reason: str = ""

    def render(self) -> str:
        description = {
            "user": "用户全局指令",
            "project": "项目指令",
            "local": "本地私有指令",
            "include": "被包含的指令",
        }.get(self.type, self.type)
        parent = f" included_by={self.parent}" if self.parent else ""
        truncated = " truncated=true" if self.truncated else ""
        paths = f" paths={','.join(self.paths)}" if self.paths else ""
        return (
            f"Contents of {self.path} ({description}{parent}{paths}{truncated}):\n\n"
            f"{self.content.strip()}"
        )


@dataclass(frozen=True)
class InstructionMemoryLoadResult:
    memories: list[InstructionMemory]
    diagnostics: dict[str, object]


class InstructionMemoryLoader:
    def __init__(self, *, max_chars: int = MAX_MEMORY_CHARACTER_COUNT) -> None:
        self.max_chars = max_chars

    def load(
        self,
        *,
        workspace_root: str | Path | None,
        current_dir: str | Path | None = None,
        target_paths: list[str] | None = None,
        include_local: bool = True,
        user_memory_path: str | Path | None = None,
    ) -> InstructionMemoryLoadResult:
        root = Path(workspace_root or ".").expanduser().resolve()
        current = Path(current_dir or root).expanduser().resolve()
        if not self._is_relative_to(current, root):
            current = root
        targets = target_paths or []
        processed: set[Path] = set()
        diagnostics: dict[str, object] = {
            "loaded_files": [],
            "skipped_files": [],
            "truncated_files": [],
            "matched_rule_files": [],
        }
        memories: list[InstructionMemory] = []

        if user_memory_path:
            memories.extend(
                self._process_file(
                    Path(user_memory_path).expanduser(),
                    "user",
                    processed,
                    diagnostics,
                    targets=targets,
                )
            )

        for directory in self._directories_root_to_current(root, current):
            for candidate in (
                directory / "CLAUDE.md",
                directory / ".claude" / "CLAUDE.md",
            ):
                memories.extend(
                    self._process_file(
                        candidate,
                        "project",
                        processed,
                        diagnostics,
                        targets=targets,
                    )
                )

            rules_dir = directory / ".claude" / "rules"
            if rules_dir.is_dir():
                for rule_file in sorted(rules_dir.rglob("*.md")):
                    parsed = self._read_and_parse(rule_file, diagnostics)
                    if parsed is None:
                        continue
                    _content, paths = parsed
                    if paths and not self._matches_paths(paths, targets, directory):
                        diagnostics["skipped_files"].append(
                            {"path": str(rule_file), "reason": "paths_not_matched"}
                        )
                        continue
                    diagnostics["matched_rule_files"].append(str(rule_file))
                    memories.extend(
                        self._process_file(
                            rule_file,
                            "project",
                            processed,
                            diagnostics,
                            targets=targets,
                            pre_parsed=parsed,
                        )
                    )

            if include_local:
                memories.extend(
                    self._process_file(
                        directory / "CLAUDE.local.md",
                        "local",
                        processed,
                        diagnostics,
                        targets=targets,
                    )
                )

        return InstructionMemoryLoadResult(memories=memories, diagnostics=diagnostics)

    def _process_file(
        self,
        path: Path,
        memory_type: InstructionMemoryType,
        processed: set[Path],
        diagnostics: dict[str, object],
        *,
        targets: list[str],
        depth: int = 0,
        parent: str | None = None,
        pre_parsed: tuple[str, list[str]] | None = None,
    ) -> list[InstructionMemory]:
        if depth >= MAX_INCLUDE_DEPTH:
            diagnostics["skipped_files"].append({"path": str(path), "reason": "max_depth"})
            return []
        try:
            resolved = path.expanduser().resolve()
        except OSError:
            return []
        if resolved in processed:
            return []
        if not resolved.exists() or resolved.is_dir():
            return []
        if resolved.suffix.lower() not in TEXT_FILE_EXTENSIONS:
            diagnostics["skipped_files"].append({"path": str(resolved), "reason": "non_text"})
            return []

        parsed = pre_parsed or self._read_and_parse(resolved, diagnostics)
        if parsed is None:
            return []
        content, paths = parsed
        if paths and not self._matches_paths(paths, targets, resolved.parent):
            diagnostics["skipped_files"].append(
                {"path": str(resolved), "reason": "paths_not_matched"}
            )
            return []

        processed.add(resolved)
        include_paths = self._extract_include_paths(content, resolved.parent)
        memories: list[InstructionMemory] = []
        for include_path in include_paths:
            memories.extend(
                self._process_file(
                    include_path,
                    "include",
                    processed,
                    diagnostics,
                    targets=targets,
                    depth=depth + 1,
                    parent=str(resolved),
                )
            )

        truncated = len(content) > self.max_chars
        if truncated:
            content = content[: self.max_chars] + "\n\n[... memory file truncated ...]"
            diagnostics["truncated_files"].append(str(resolved))
        diagnostics["loaded_files"].append(str(resolved))
        reason = "included_file" if parent else f"{memory_type}_memory"
        memories.append(
            InstructionMemory(
                path=str(resolved),
                type=memory_type,
                content=content,
                parent=parent,
                paths=paths,
                truncated=truncated,
                reason=reason,
            )
        )
        return memories

    def _read_and_parse(
        self,
        path: Path,
        diagnostics: dict[str, object],
    ) -> tuple[str, list[str]] | None:
        try:
            raw = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            diagnostics["skipped_files"].append({"path": str(path), "reason": "decode_error"})
            return None
        except OSError:
            return None
        content, frontmatter = self._strip_frontmatter(raw)
        content = self._strip_block_html_comments(content)
        paths = self._parse_paths(frontmatter)
        return content, paths

    @staticmethod
    def _strip_frontmatter(raw: str) -> tuple[str, str]:
        if not raw.startswith("---"):
            return raw, ""
        match = re.match(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)(.*)\Z", raw, flags=re.S)
        if not match:
            return raw, ""
        return match.group(2), match.group(1)

    @staticmethod
    def _strip_block_html_comments(content: str) -> str:
        lines = content.splitlines()
        output: list[str] = []
        in_comment = False
        for line in lines:
            stripped = line.strip()
            if in_comment:
                if "-->" in stripped:
                    in_comment = False
                continue
            if stripped.startswith("<!--"):
                if "-->" not in stripped:
                    in_comment = True
                continue
            output.append(line)
        return "\n".join(output)

    @staticmethod
    def _parse_paths(frontmatter: str) -> list[str]:
        if not frontmatter:
            return []
        match = re.search(r"^paths\s*:\s*(.+)$", frontmatter, flags=re.M)
        if not match:
            return []
        raw = match.group(1).strip()
        if raw.startswith("[") and raw.endswith("]"):
            raw = raw[1:-1]
        return [item.strip().strip("'\"") for item in re.split(r"[, ]+", raw) if item.strip()]

    @staticmethod
    def _extract_include_paths(content: str, base_dir: Path) -> list[Path]:
        paths: list[Path] = []
        in_fence = False
        for line in content.splitlines():
            if line.strip().startswith("```"):
                in_fence = not in_fence
                continue
            if in_fence:
                continue
            for match in re.finditer(r"(?:^|\s)@((?:[^\s\\]|\\ )+)", line):
                raw = match.group(1).split("#", 1)[0].replace("\\ ", " ").strip()
                if not raw or raw.startswith("@") or raw.startswith(("#", "%", "^", "&", "*")):
                    continue
                if raw.startswith("~/"):
                    include_path = Path(raw).expanduser()
                elif raw.startswith("/"):
                    include_path = Path(raw)
                else:
                    include_path = base_dir / raw
                paths.append(include_path)
        return paths

    @staticmethod
    def _matches_paths(patterns: list[str], targets: list[str], base_dir: Path) -> bool:
        if not patterns or patterns == ["**"]:
            return True
        if not targets:
            return False
        for target in targets:
            target_path = Path(target)
            try:
                relative = (
                    target_path.resolve().relative_to(base_dir.resolve()).as_posix()
                    if target_path.is_absolute()
                    else target_path.as_posix()
                )
            except (OSError, ValueError):
                relative = target_path.as_posix()
            if any(
                Path(relative).match(pattern) or Path(relative).match(f"**/{pattern}")
                for pattern in patterns
            ):
                return True
        return False

    @staticmethod
    def _directories_root_to_current(root: Path, current: Path) -> list[Path]:
        directories = [root]
        try:
            relative = current.relative_to(root)
        except ValueError:
            return directories
        cursor = root
        for part in relative.parts:
            cursor = cursor / part
            directories.append(cursor)
        return directories

    @staticmethod
    def _is_relative_to(path: Path, root: Path) -> bool:
        try:
            path.relative_to(root)
            return True
        except ValueError:
            return False
