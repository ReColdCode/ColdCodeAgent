from __future__ import annotations

import os
import platform
import shutil
import subprocess
import time
from typing import Any

from app.models.tool import ToolDefinition, ToolParameterSchema, ToolResult
from app.tools.base import Tool, json_schema, resolve_workspace_path


class RunShellCommandTool(Tool):
    definition = ToolDefinition(
        name="run_shell_command",
        description="Run a shell command in the current workspace and return stdout/stderr.",
        input_schema=ToolParameterSchema.model_validate(
            json_schema(
                {
                    "command": {"type": "string"},
                    "timeout_seconds": {"type": "integer", "minimum": 1},
                    "cwd": {"type": "string"},
                    "description": {"type": "string"},
                    "shell": {"type": "string", "enum": ["auto", "powershell", "cmd", "bash"]},
                },
                required=["command"],
            )
        ),
        permission="shell",
        required_permission="danger-full-access",
        mutates_workspace=True,
        is_read_only=False,
        is_destructive=True,
        is_concurrency_safe=False,
        max_result_size_chars=30_000,
        search_hint="execute shell command bash powershell terminal",
        risk_hints=["executes_shell_command"],
        aliases=["bash", "PowerShell"],
    )

    def _execute(self, tool_input: dict[str, Any], context) -> ToolResult:
        command = str(tool_input["command"]).strip()
        cwd = resolve_workspace_path(context.workspace_root, str(tool_input.get("cwd") or "."))
        requested_shell = str(tool_input.get("shell") or "auto")
        shell_name, shell_executable = _resolve_shell(requested_shell)
        if not shell_executable:
            return ToolResult(
                success=False,
                content=f"Unsupported shell or executable not found: {requested_shell}",
                payload={
                    "shell": shell_name,
                    "requested_shell": requested_shell,
                    "platform": _platform_name(),
                    "command": command,
                    "cwd": str(cwd),
                    "target_path": str(cwd),
                    "summary": f"Unsupported shell or executable not found: {requested_shell}",
                    "executed": False,
                },
                error="unsupported_shell",
            )
        if not cwd.exists() or not cwd.is_dir():
            return ToolResult(
                success=False,
                content=f"Working directory does not exist: {cwd}",
                payload={
                    "shell": shell_name,
                    "requested_shell": requested_shell,
                    "platform": _platform_name(),
                    "command": command,
                    "cwd": str(cwd),
                    "target_path": str(cwd),
                    "summary": f"Working directory does not exist: {cwd}",
                    "executed": False,
                },
                error="cwd_not_found",
            )
        timeout_seconds = int(tool_input.get("timeout_seconds") or 30)
        timeout_seconds = max(1, min(timeout_seconds, 300))
        started = time.perf_counter()
        try:
            completed = subprocess.run(
                [shell_executable, *_shell_command_args(shell_name, command)],
                cwd=str(cwd),
                shell=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout_seconds,
                env=_subprocess_env(),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            duration_ms = round((time.perf_counter() - started) * 1000, 3)
            raw_stdout = exc.stdout or ""
            raw_stderr = exc.stderr or ""
            stdout = _preview(raw_stdout)
            stderr = _preview(raw_stderr)
            stdout_chars = len(raw_stdout)
            stderr_chars = len(raw_stderr)
            summary = f"Command timed out after {timeout_seconds}s: {command}"
            return ToolResult(
                success=False,
                content=(
                    f"$ {command}\n"
                    f"{raw_stdout.rstrip()}\n"
                    f"{raw_stderr.rstrip()}\n"
                    f"Command timed out after {timeout_seconds}s"
                ),
                payload={
                    "shell": shell_name,
                    "requested_shell": requested_shell,
                    "platform": _platform_name(),
                    "command": command,
                    "cwd": str(cwd),
                    "target_path": str(cwd),
                    "stdout": stdout,
                    "stderr": stderr,
                    "stdout_chars": stdout_chars,
                    "stderr_chars": stderr_chars,
                    "stdout_truncated": len(raw_stdout) > 30_000,
                    "stderr_truncated": len(raw_stderr) > 30_000,
                    "exit_code": None,
                    "duration_ms": duration_ms,
                    "interrupted": True,
                    "timed_out": True,
                    "executed": True,
                    "timeout_seconds": timeout_seconds,
                    "summary": summary,
                    "tool_name": self.name,
                },
                error="timeout",
            )

        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        raw_stdout = completed.stdout
        raw_stderr = completed.stderr
        stdout = _preview(raw_stdout)
        stderr = _preview(raw_stderr)
        stdout_chars = len(raw_stdout)
        stderr_chars = len(raw_stderr)
        output_parts = [f"$ {command}"]
        if raw_stdout:
            output_parts.append(raw_stdout.rstrip())
        if raw_stderr:
            output_parts.append(raw_stderr.rstrip())
        output_parts.append(f"[exit_code={completed.returncode}]")
        summary = _shell_summary(command, completed.returncode)
        return ToolResult(
            success=completed.returncode == 0,
            content="\n".join(output_parts),
            payload={
                "shell": shell_name,
                "requested_shell": requested_shell,
                "platform": _platform_name(),
                "command": command,
                "cwd": str(cwd),
                "target_path": str(cwd),
                "stdout": stdout,
                "stderr": stderr,
                "stdout_chars": stdout_chars,
                "stderr_chars": stderr_chars,
                "stdout_truncated": len(raw_stdout) > 30_000,
                "stderr_truncated": len(raw_stderr) > 30_000,
                "exit_code": completed.returncode,
                "duration_ms": duration_ms,
                "interrupted": False,
                "timed_out": False,
                "executed": True,
                "timeout_seconds": timeout_seconds,
                "summary": summary,
                "tool_name": self.name,
            },
            error=None if completed.returncode == 0 else "non_zero_exit",
        )


def _preview(value: str, limit: int = 30_000) -> str:
    if len(value) <= limit:
        return value
    return value[:limit] + "\n[truncated]"


def _resolve_shell(requested: str) -> tuple[str, str | None]:
    normalized = requested.strip().lower() or "auto"
    if normalized == "auto":
        normalized = "powershell" if os.name == "nt" else "bash"
    if normalized == "powershell":
        executable = shutil.which("pwsh") or shutil.which("powershell")
        return "powershell", executable
    if normalized == "cmd":
        return "cmd", shutil.which("cmd")
    if normalized == "bash":
        return "bash", shutil.which("bash")
    return normalized, None


def _shell_command_args(shell_name: str, command: str) -> list[str]:
    if shell_name == "powershell":
        return [
            "-NoLogo",
            "-NoProfile",
            "-NonInteractive",
            "-ExecutionPolicy",
            "Bypass",
            "-Command",
            command,
        ]
    if shell_name == "cmd":
        return ["/d", "/c", command]
    if shell_name == "bash":
        return ["-lc", command]
    return [command]


def _platform_name() -> str:
    if os.name == "nt":
        return "windows"
    return platform.system().lower() or "unknown"


def _subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    env.setdefault("PYTHONIOENCODING", "utf-8")
    return env


def _shell_summary(command: str, exit_code: int) -> str:
    if exit_code == 0:
        return f"Command succeeded: {command}"
    return f"Command failed with exit code {exit_code}: {command}"
