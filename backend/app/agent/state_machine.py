from __future__ import annotations

from app.agent.events import now_utc
from app.agent.state import AgentRunStatus
from app.db.tables import AgentRunTable

TERMINAL_STATUSES = frozenset(
    {
        AgentRunStatus.COMPLETED,
        AgentRunStatus.FAILED,
        AgentRunStatus.CANCELLED,
    }
)

ALLOWED_TRANSITIONS: dict[AgentRunStatus, frozenset[AgentRunStatus]] = {
    AgentRunStatus.CREATED: frozenset({AgentRunStatus.RUNNING, AgentRunStatus.FAILED}),
    AgentRunStatus.RUNNING: frozenset(
        {
            AgentRunStatus.WAITING_APPROVAL,
            AgentRunStatus.COMPLETED,
            AgentRunStatus.FAILED,
            AgentRunStatus.CANCELLED,
        }
    ),
    AgentRunStatus.WAITING_APPROVAL: frozenset(
        {
            AgentRunStatus.RUNNING,
            AgentRunStatus.COMPLETED,
            AgentRunStatus.FAILED,
            AgentRunStatus.CANCELLED,
        }
    ),
    AgentRunStatus.COMPLETED: frozenset(),
    AgentRunStatus.FAILED: frozenset(),
    AgentRunStatus.CANCELLED: frozenset(),
}


class AgentStateTransitionError(ValueError):
    pass


def parse_run_status(value: str | AgentRunStatus) -> AgentRunStatus:
    if isinstance(value, AgentRunStatus):
        return value
    try:
        return AgentRunStatus(value)
    except ValueError as exc:
        raise AgentStateTransitionError(f"unknown agent run status: {value}") from exc


def terminal_status_values() -> set[str]:
    return {status.value for status in TERMINAL_STATUSES}


def is_terminal_status(value: str | AgentRunStatus) -> bool:
    return parse_run_status(value) in TERMINAL_STATUSES


def can_transition(
    current: str | AgentRunStatus,
    target: str | AgentRunStatus,
) -> bool:
    current_status = parse_run_status(current)
    target_status = parse_run_status(target)
    return target_status in ALLOWED_TRANSITIONS[current_status]


def require_transition(
    current: str | AgentRunStatus,
    target: str | AgentRunStatus,
) -> None:
    if can_transition(current, target):
        return
    raise AgentStateTransitionError(
        f"invalid agent run transition: {parse_run_status(current).value} -> "
        f"{parse_run_status(target).value}"
    )


def set_run_status(
    run: AgentRunTable,
    target: AgentRunStatus,
    *,
    error_message: str | None = None,
) -> None:
    require_transition(run.status, target)
    run.status = target.value
    run.updated_at = now_utc()
    if error_message is not None:
        run.error_message = error_message
