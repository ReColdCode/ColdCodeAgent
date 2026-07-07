from __future__ import annotations

from app.agent.intent.schema import IntentActionMode, IntentCandidate, IntentPhase

WRITE_TOOLS = {"write_file", "edit_file", "propose_file_edit", "skill_manage"}
SHELL_TOOLS = {"run_shell_command"}
READ_TOOLS = {
    "list_project_files",
    "read_file",
    "grep_project",
    "glob_files",
    "discover_skills",
    "web_search",
    "tool_search",
}
AGENT_TOOLS = {"delegate_agent", "delegate_many_agents"}


class IntentPolicy:
    def apply(self, candidate: IntentCandidate) -> tuple[list[str], list[str], bool]:
        if candidate.action_mode in {IntentActionMode.NO_TOOL, IntentActionMode.MEMORY_ONLY}:
            return [], sorted(WRITE_TOOLS | SHELL_TOOLS | AGENT_TOOLS), False
        if candidate.action_mode == IntentActionMode.ASK_USER:
            return [], sorted(WRITE_TOOLS | SHELL_TOOLS | AGENT_TOOLS), False
        if candidate.phase == IntentPhase.SKILL_OPERATION:
            if candidate.action_mode == IntentActionMode.READ_ONLY:
                return ["discover_skills"], sorted(WRITE_TOOLS | SHELL_TOOLS), False
            return ["discover_skills", "skill_manage"], sorted(SHELL_TOOLS), True
        if candidate.action_mode == IntentActionMode.READ_ONLY:
            return sorted(READ_TOOLS), sorted(WRITE_TOOLS | SHELL_TOOLS), False
        if candidate.action_mode == IntentActionMode.WRITE_WITH_APPROVAL:
            return [], [], True
        if candidate.action_mode == IntentActionMode.SHELL_WITH_APPROVAL:
            return ["run_shell_command"], [], True
        if candidate.action_mode == IntentActionMode.DELEGATE_WORKER:
            return sorted(AGENT_TOOLS | READ_TOOLS), sorted(WRITE_TOOLS), False
        return [], [], False


intent_policy = IntentPolicy()
