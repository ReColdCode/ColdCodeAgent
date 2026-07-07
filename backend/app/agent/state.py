from app.core.compat import StrEnum


class AgentRunStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    WAITING_APPROVAL = "waiting_approval"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class AgentEventKind(StrEnum):
    USER_MESSAGE = "user_message"
    ASSISTANT_DELTA = "assistant_delta"
    ASSISTANT_MESSAGE = "assistant_message"
    PLAN = "plan"
    TOOL_CALL = "tool_call"
    TOOL_RESULT = "tool_result"
    APPROVAL_REQUEST = "approval_request"
    APPROVAL_RESOLVED = "approval_resolved"
    CONTEXT_SNIPPED = "context_snipped"
    CONTEXT_MICROCOMPACTED = "context_microcompacted"
    CONTEXT_COMPACTED = "context_compacted"
    POST_COMPACT_CLEANUP = "post_compact_cleanup"
    CONTEXT_REPORT_GENERATED = "context_report_generated"
    HANDOFF_RECEIVED = "handoff_received"
    MEMORY_EXTRACTED = "memory_extracted"
    MEMORY_CONTEXT_LOADED = "memory_context_loaded"
    SKILL_CANDIDATE_STARTED = "skill_candidate_started"
    SKILL_CANDIDATE = "skill_candidate"
    SKILL_CANDIDATE_REJECTED = "skill_candidate_rejected"
    SKILL_SAVED = "skill_saved"
    SKILL_LOADED = "skill_loaded"
    SKILL_SUGGESTED = "skill_suggested"
    SKILL_MATCH_STARTED = "skill_match_started"
    SKILL_MATCH_NO_MATCH = "skill_match_no_match"
    SKILL_MATCH_FAILED = "skill_match_failed"
    SKILL_UPDATE_CANDIDATE = "skill_update_candidate"
    MODEL_WAITING = "model_waiting"
    TASK_FRAME = "task_frame"
    INTENT_CLASSIFYING = "intent_classifying"
    INTENT_CLASSIFIED = "intent_classified"
    INTENT_POLICY_BLOCKED = "intent_policy_blocked"
    INTENT_CONFLICT = "intent_conflict"
    CLARIFICATION_REQUESTED = "clarification_requested"
    RUNTIME_HOOK = "runtime_hook"
    SUBAGENT_STARTED = "subagent_started"
    SUBAGENT_RUNNING = "subagent_running"
    SUBAGENT_COMPLETED = "subagent_completed"
    SUBAGENT_FAILED = "subagent_failed"
    SUBAGENT_CANCELLED = "subagent_cancelled"
    SUBAGENT_PROGRESS = "subagent_progress"
    SUBAGENT_TIMEOUT = "subagent_timeout"
    SUBAGENT_RESULT = "subagent_result"
    SUBAGENT_MESSAGE = "subagent_message"
    SUBAGENT_AGGREGATE = "subagent_aggregate"
    TEAM_PLAN_STARTED = "team_plan_started"
    TEAM_PLAN_CREATED = "team_plan_created"
    TEAM_PHASE_STARTED = "team_phase_started"
    TEAM_PHASE_COMPLETED = "team_phase_completed"
    TEAM_PHASE_BLOCKED = "team_phase_blocked"
    WORKER_DISPATCHED = "worker_dispatched"
    WORKER_RESULT_RECEIVED = "worker_result_received"
    TEAM_SYNTHESIS_STARTED = "team_synthesis_started"
    TEAM_SYNTHESIS_COMPLETED = "team_synthesis_completed"
    COORDINATOR_PHASE_PLAN = "coordinator_phase_plan"
    COORDINATOR_PHASE_BLOCKED = "coordinator_phase_blocked"
    COORDINATOR_SYNTHESIS = "coordinator_synthesis"
    COORDINATOR_DISPATCH = "coordinator_dispatch"
    RUN_COMPLETED = "run_completed"
    RUN_CANCELLED = "run_cancelled"
    ERROR = "error"


class AgentRole(StrEnum):
    COORDINATOR = "coordinator"
    WORKER = "worker"


class SubagentTaskStatus(StrEnum):
    CREATED = "created"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class SubagentMessageStatus(StrEnum):
    QUEUED = "queued"
    DRAINED = "drained"


class ApprovalDecision(StrEnum):
    APPROVE = "approve"
    REJECT = "reject"


class PolicyDecision(StrEnum):
    ALLOW = "allow"
    ASK = "ask"
    DENY = "deny"


class PlannerActionKind(StrEnum):
    REPLY = "reply"
    TOOL = "tool"
    DONE = "done"
