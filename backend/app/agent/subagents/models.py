from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal


@dataclass(frozen=True)
class SubagentRequest:
    description: str
    prompt: str
    agent_type: str = "researcher"
    run_in_background: bool = False


@dataclass(frozen=True)
class MultiSubagentRequest:
    tasks: list[SubagentRequest]
    run_in_background: bool = False


@dataclass(frozen=True)
class SubagentMessageRequest:
    subagent_task_id: str
    content: str
    summary: str | None = None
    sender: str = "Coordinator"


@dataclass(frozen=True)
class SubagentResult:
    status: str
    subagent_task_id: str
    child_run_id: str | None
    result: str | None = None
    aggregate_result: str | None = None
    output_path: str | None = None
    stage: str | None = None
    progress_message: str | None = None
    last_heartbeat_at: datetime | None = None
    error: str | None = None


@dataclass(frozen=True)
class MultiSubagentResult:
    status: str
    results: list[SubagentResult]
    aggregate_result: str
    deferred_tasks: dict[str, str] | None = None
    blocked_tasks: dict[str, str] | None = None
    active_phase: CoordinatorPhase | None = None


@dataclass(frozen=True)
class CoordinatorScheduleRequest:
    objective: str
    run_in_background: bool = True


CoordinatorPhase = Literal["research", "synthesis", "implementation", "verification"]
CoordinatorTaskMode = Literal["spawn", "continue", "blocked"]


@dataclass(frozen=True)
class SubagentTaskView:
    subagent_task_id: str
    parent_run_id: str
    child_run_id: str | None
    agent_type: str
    agent_name: str
    description: str
    status: str
    stage: str | None = None
    progress_message: str | None = None
    last_heartbeat_at: datetime | None = None
    result: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class SubagentRuntimeSnapshotItem:
    subagent_task_id: str
    parent_run_id: str
    agent_type: str
    status: str
    stage: str | None
    progress_message: str | None
    last_heartbeat_at: datetime | None
    is_scheduled: bool
    is_stale: bool


@dataclass(frozen=True)
class SubagentRuntimeSnapshot:
    total_count: int
    running_count: int
    completed_count: int
    failed_count: int
    cancelled_count: int
    scheduled_count: int
    max_background_workers: int
    available_background_slots: int
    stale_running_count: int
    counts_by_stage: dict[str, int]
    scheduled_task_ids: list[str]
    stale_task_ids: list[str]
    items: list[SubagentRuntimeSnapshotItem]


@dataclass(frozen=True)
class SubagentOutput:
    subagent_task_id: str
    child_run_id: str | None
    status: str
    description: str
    output: str
    output_path: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class SubagentAggregateItem:
    subagent_task_id: str
    child_run_id: str | None
    agent_type: str
    description: str
    status: str
    result: str | None
    error: str | None
    output_path: str | None = None


@dataclass(frozen=True)
class SubagentAggregate:
    parent_run_id: str
    total_count: int
    completed_count: int
    failed_count: int
    running_count: int
    cancelled_count: int
    terminal_count: int
    is_terminal: bool
    has_completed_results: bool
    counts_by_agent_type: dict[str, int]
    counts_by_status: dict[str, int]
    completed_task_ids: list[str]
    running_task_ids: list[str]
    failed_task_ids: list[str]
    cancelled_task_ids: list[str]
    items: list[SubagentAggregateItem]
    synthesis_prompt: str
    rendered: str


@dataclass(frozen=True)
class CoordinatorPhaseStatus:
    phase: CoordinatorPhase
    total_count: int
    completed_count: int
    running_count: int
    failed_count: int
    cancelled_count: int
    is_started: bool
    is_terminal: bool
    is_successful: bool
    task_ids: list[str]


@dataclass(frozen=True)
class CoordinatorRecoveryRecommendation:
    subagent_task_id: str
    parent_run_id: str
    child_run_id: str | None
    agent_type: str
    description: str
    status: str
    error: str | None
    recommended_action: str
    recommended_message: str


@dataclass(frozen=True)
class CoordinatorPhaseTask:
    phase: CoordinatorPhase
    description: str
    prompt: str
    agent_type: str
    mode: CoordinatorTaskMode = "spawn"
    target_task_id: str | None = None
    blocked_reason: str | None = None


@dataclass(frozen=True)
class CoordinatorPhasePlan:
    objective: str
    phases: list[CoordinatorPhase]
    tasks: list[CoordinatorPhaseTask]
    unsupported_agent_types: dict[str, str]
    synthesis_prompt: str


@dataclass(frozen=True)
class TeamPlan:
    objective: str
    mode: str
    reason: str
    phases: list[CoordinatorPhase]
    tasks: list[CoordinatorPhaseTask]
    constraints: list[str]
    success_criteria: list[str]
    risk_level: str
    unsupported_agent_types: dict[str, str]


@dataclass(frozen=True)
class WorkerResult:
    summary: str
    findings: list[str]
    changed_files: list[str]
    commands_run: list[str]
    validation_results: list[str]
    risks: list[str]
    blocked_by: str | None
    next_steps: list[str]
    evidence: list[dict[str, str]]


@dataclass(frozen=True)
class CoordinatorSynthesis:
    objective: str
    status: str
    summary: str
    completed_workers: int
    running_workers: int
    failed_workers: int
    cancelled_workers: int
    next_actions: list[str]
    blocked_capabilities: dict[str, str]
    worker_routing: dict[str, dict[str, str]]
    rendered: str
