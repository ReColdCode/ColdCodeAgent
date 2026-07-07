from __future__ import annotations

import shlex
from dataclasses import dataclass, field

from app.services.security.risk import RiskLevel


@dataclass(frozen=True)
class ShellCommandSegment:
    command: str
    tokens: list[str]
    risk_level: RiskLevel
    reason: str


@dataclass(frozen=True)
class ShellCommandAssessment:
    command: str
    risk_level: RiskLevel
    reason: str
    segments: list[ShellCommandSegment] = field(default_factory=list)
    flags: list[str] = field(default_factory=list)

    def to_metadata(self) -> dict[str, object]:
        return {
            "bash_risk_reason": self.reason,
            "bash_flags": self.flags,
            "bash_segments": [
                {
                    "command": segment.command,
                    "risk_level": segment.risk_level.value,
                    "reason": segment.reason,
                }
                for segment in self.segments
            ],
        }


class BashSafetyClassifier:
    danger_commands = {"format", "diskpart"}
    danger_pairs = {("git", "reset", "--hard")}
    high_commands = {"rm", "del", "rmdir"}
    high_commands_with_any_args = {"sudo"}
    code_exec_commands = {
        "bash",
        "sh",
        "zsh",
        "fish",
        "python",
        "python2",
        "python3",
        "node",
        "deno",
        "ruby",
        "perl",
        "php",
        "lua",
        "npx",
        "bunx",
    }
    medium_pairs = {
        ("pnpm", "install"),
        ("npm", "install"),
        ("uv", "sync"),
        ("git", "commit"),
    }
    low_commands = {"dir", "ls", "pwd", "echo", "type", "cat"}
    control_operators = {";", "&&", "||", "|"}

    def classify(self, command: str) -> RiskLevel:
        return self.assess(command).risk_level

    def assess(self, command: str) -> ShellCommandAssessment:
        normalized = command.strip()
        if not normalized:
            return ShellCommandAssessment(
                command=command,
                risk_level=RiskLevel.LOW,
                reason="empty shell command",
            )

        flags: list[str] = []
        command_substitutions = self._extract_command_substitutions(normalized)
        if command_substitutions:
            flags.append("command_substitution")

        segments = [
            self._classify_segment(segment)
            for segment in self._split_operations(normalized)
            if segment.strip()
        ]
        for substitution in command_substitutions:
            segments.append(self._classify_segment(substitution, reason_prefix="substitution"))

        if self._has_output_redirection(normalized):
            flags.append("output_redirection")
            segments.append(
                ShellCommandSegment(
                    command="[output redirection]",
                    tokens=[],
                    risk_level=RiskLevel.MEDIUM,
                    reason="shell output redirection can mutate workspace files",
                )
            )

        if len(segments) > 1:
            flags.append("multiple_operations")
        if self._looks_like_network_to_shell(segments):
            flags.append("network_to_shell")
            segments.append(
                ShellCommandSegment(
                    command="[network pipe to shell]",
                    tokens=[],
                    risk_level=RiskLevel.DANGER,
                    reason="network output is piped into a shell interpreter",
                )
            )

        risk = max(
            (segment.risk_level for segment in segments),
            default=RiskLevel.LOW,
            key=self._rank,
        )
        risky_segments = [segment for segment in segments if segment.risk_level == risk]
        reason = risky_segments[0].reason if risky_segments else "empty shell command"
        if flags:
            reason = f"{reason}; flags={','.join(flags)}"
        return ShellCommandAssessment(
            command=command,
            risk_level=risk,
            reason=reason,
            segments=segments,
            flags=flags,
        )

    def _classify_segment(
        self,
        command: str,
        *,
        reason_prefix: str | None = None,
    ) -> ShellCommandSegment:
        parts = self._split(command)
        if not parts:
            return ShellCommandSegment(command, [], RiskLevel.LOW, "empty shell command")
        lowered = [part.lower() for part in parts]
        risk_level, reason = self._segment_reason(lowered)
        if reason_prefix:
            reason = f"{reason_prefix}: {reason}"
        return ShellCommandSegment(command.strip(), parts, risk_level, reason)

    def _segment_reason(self, lowered: list[str]) -> tuple[RiskLevel, str]:
        if lowered[0] in self.danger_commands:
            return RiskLevel.DANGER, f"{lowered[0]} is a dangerous system command"
        if tuple(lowered[:3]) in self.danger_pairs:
            return RiskLevel.DANGER, "git reset --hard can destroy workspace state"
        if lowered[0] in self.high_commands:
            return RiskLevel.HIGH, f"{lowered[0]} can delete files or directories"
        if lowered[0] in self.high_commands_with_any_args:
            return RiskLevel.HIGH, f"{lowered[0]} can elevate privileges"
        if lowered[0] in self.code_exec_commands:
            if lowered[0] in {"bash", "sh", "zsh", "fish"}:
                return RiskLevel.HIGH, f"{lowered[0]} starts a shell interpreter"
            if "-c" in lowered or "-e" in lowered:
                return RiskLevel.HIGH, f"{lowered[0]} executes inline code"
            return RiskLevel.MEDIUM, f"{lowered[0]} can execute project code"
        if tuple(lowered[:2]) in self.medium_pairs:
            return RiskLevel.MEDIUM, f"{' '.join(lowered[:2])} can change project state"
        if lowered[0] in self.low_commands:
            return RiskLevel.LOW, f"{lowered[0]} is treated as read-only"
        return RiskLevel.MEDIUM, f"{lowered[0]} is not on the read-only allowlist"

    @staticmethod
    def _split(command: str) -> list[str]:
        try:
            return shlex.split(command, posix=False)
        except ValueError:
            return command.split()

    @classmethod
    def _rank(cls, risk: RiskLevel) -> int:
        return {
            RiskLevel.LOW: 0,
            RiskLevel.MEDIUM: 1,
            RiskLevel.HIGH: 2,
            RiskLevel.DANGER: 3,
        }[risk]

    @classmethod
    def _split_operations(cls, command: str) -> list[str]:
        segments: list[str] = []
        current: list[str] = []
        quote: str | None = None
        index = 0
        while index < len(command):
            char = command[index]
            if char in {"'", '"'}:
                quote = None if quote == char else char if quote is None else quote
                current.append(char)
                index += 1
                continue
            if quote is None:
                two = command[index : index + 2]
                if two in {"&&", "||"}:
                    cls._append_segment(segments, current)
                    current = []
                    index += 2
                    continue
                if char in {";", "|", "\n"}:
                    cls._append_segment(segments, current)
                    current = []
                    index += 1
                    continue
            current.append(char)
            index += 1
        cls._append_segment(segments, current)
        return segments

    @staticmethod
    def _append_segment(segments: list[str], current: list[str]) -> None:
        segment = "".join(current).strip()
        if segment:
            segments.append(segment)

    @staticmethod
    def _has_output_redirection(command: str) -> bool:
        quote: str | None = None
        for index, char in enumerate(command):
            if char in {"'", '"'}:
                quote = None if quote == char else char if quote is None else quote
            if quote is None and char == ">" and not (
                index + 1 < len(command) and command[index + 1] == "&"
            ):
                return True
        return False

    @staticmethod
    def _extract_command_substitutions(command: str) -> list[str]:
        substitutions: list[str] = []
        index = 0
        quote: str | None = None
        while index < len(command):
            char = command[index]
            if char in {"'", '"'}:
                quote = None if quote == char else char if quote is None else quote
            if quote != "'" and command.startswith("$(", index):
                end = command.find(")", index + 2)
                if end != -1:
                    substitutions.append(command[index + 2 : end])
                    index = end + 1
                    continue
            if quote != "'" and char == "`":
                end = command.find("`", index + 1)
                if end != -1:
                    substitutions.append(command[index + 1 : end])
                    index = end + 1
                    continue
            index += 1
        return substitutions

    @staticmethod
    def _looks_like_network_to_shell(segments: list[ShellCommandSegment]) -> bool:
        for index, segment in enumerate(segments[:-1]):
            executable = segment.tokens[0].lower() if segment.tokens else ""
            next_executable = (
                segments[index + 1].tokens[0].lower() if segments[index + 1].tokens else ""
            )
            if executable in {"curl", "wget"} and next_executable in {"sh", "bash", "zsh", "fish"}:
                return True
        return False
