import { Bot, Clock3, User } from "lucide-react";

import type { AgentEvent, AgentRun } from "../../types/chat";
import type { SessionEvent } from "../../types/event";
import { formatClockTime } from "../../utils/time";
import { ApprovalCard } from "./ApprovalCard";
import { ApprovalResolvedCard } from "./ApprovalResolvedCard";
import { CoordinatorEventCard } from "./CoordinatorEventCard";
import { ErrorCard } from "./ErrorCard";
import { JsonPayloadViewer } from "./JsonPayloadViewer";
import { PlanCard } from "./PlanCard";
import { SubagentEventCard } from "./SubagentEventCard";
import { ToolCallCard } from "./ToolCallCard";
import { ToolResultCard } from "./ToolResultCard";

interface AgentEventCardProps {
  item: TimelineItem;
  nextAgentEvent?: AgentEvent;
  agentRun?: AgentRun | null;
  isResolvingApproval?: boolean;
  onResolveApproval?: (runId: string, approved: boolean) => Promise<unknown> | void;
}

export type TimelineItem =
  | { source: "message"; id: string; timestamp: string; message: SessionEvent }
  | { source: "event"; id: string; timestamp: string; event: AgentEvent };

function getObjectPayload(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function getStringPayload(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return typeof value === "string" ? value : "";
}

function toolStatus(event: AgentEvent, nextEvent?: AgentEvent) {
  if (event.kind === "tool_result") {
    return event.payload.success === false ? "error" : "success";
  }
  if (nextEvent?.kind === "tool_result") {
    return nextEvent.payload.success === false ? "error" : "success";
  }
  return "running";
}

function MessageCard({ message }: { message: SessionEvent }) {
  const isUser = message.type === "user_message";
  const Icon = isUser ? User : Bot;

  return (
    <article className="rounded-lg border border-[var(--border)] bg-[var(--message-bg)] p-5">
      <div className="mb-3 flex items-center justify-between gap-3 text-sm">
        <div className="flex min-w-0 items-center gap-2">
          <Icon size={17} className={isUser ? "text-[var(--accent)]" : "text-sky-200"} />
          <span className="font-medium">{message.title}</span>
        </div>
        <span className="flex items-center gap-1 rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">
          <Clock3 size={12} />
          {formatClockTime(message.timestamp)}
        </span>
      </div>
      <p className="whitespace-pre-wrap leading-7 text-[var(--text)]">{message.content}</p>
    </article>
  );
}

export function AgentEventCard({
  item,
  nextAgentEvent,
  agentRun,
  isResolvingApproval = false,
  onResolveApproval,
}: AgentEventCardProps) {
  if (item.source === "message") return <MessageCard message={item.message} />;

  const event = item.event;
  if (event.kind === "tool_result") return <ToolResultCard event={event} />;
  if (event.kind === "plan") return <PlanCard event={event} />;
  if (event.kind === "approval_request") {
    return agentRun && onResolveApproval ? (
      <ApprovalCard
        event={event}
        run={agentRun}
        isResolving={isResolvingApproval}
        onResolve={(approved) => onResolveApproval(agentRun.id, approved)}
      />
    ) : null;
  }
  if (event.kind === "approval_resolved") return <ApprovalResolvedCard event={event} />;
  if (event.kind === "error" || event.kind === "run_cancelled") return <ErrorCard event={event} />;
  if (event.kind.startsWith("subagent_") || event.kind.startsWith("worker_")) return <SubagentEventCard event={event} />;
  if (event.kind.startsWith("coordinator_") || event.kind.startsWith("team_")) return <CoordinatorEventCard event={event} />;
  if (event.kind === "tool_call") {
    const toolName =
      getStringPayload(event.payload, "tool_name") ||
      getStringPayload(event.payload, "requested_tool_name") ||
      getStringPayload(event.payload, "canonical_tool_name") ||
      "tool";
    return (
      <ToolCallCard
        toolName={toolName}
        input={getObjectPayload(event.payload, "tool_input")}
        status={toolStatus(event, nextAgentEvent)}
        toolCallId={getStringPayload(event.payload, "tool_call_id")}
        permission={getStringPayload(event.payload, "permission") || getStringPayload(event.payload, "permission_level")}
        readOnly={event.payload.read_only as boolean | undefined}
        modifiesWorkspace={event.payload.modifies_workspace as boolean | undefined}
      />
    );
  }

  const titleMap: Record<string, string> = {
    assistant_message: "Agent 回复",
    user_message: "用户消息",
    context_snipped: "上下文已局部裁剪",
    context_microcompacted: "工具结果已瘦身",
    context_compacted: "上下文已压缩",
    post_compact_cleanup: "压缩缓存已清理",
    context_report_generated: "上下文报告已生成",
    skill_candidate_started: "正在提炼 Skill 候选",
    skill_candidate: "发现可复用 Skill",
    skill_candidate_rejected: "Skill 候选已放弃",
    skill_saved: "Skill 已保存",
    skill_loaded: "Skill 已加载",
    skill_suggested: "建议使用 Skill",
    skill_update_candidate: "建议更新 Skill",
    worker_dispatched: "Worker 已派发",
    worker_waiting: "等待 Worker",
    worker_result_received: "收到 Worker 结果",
    team_plan_started: "正在创建团队计划",
    team_plan_created: "团队计划已创建",
    team_phase_started: "团队阶段开始",
    team_phase_completed: "团队阶段完成",
    team_phase_blocked: "团队阶段受阻",
    team_synthesis_started: "正在综合团队结果",
    team_synthesis_completed: "团队综合完成",
    runtime_hook: "Runtime Hook",
    approval_resolved: "审批结果",
  };

  return (
    <article className="rounded-lg border border-[var(--border)] bg-[var(--message-bg)] p-4">
      <div className="mb-2 flex items-center justify-between gap-3">
        <div className="text-sm font-semibold">{titleMap[event.kind] ?? event.kind}</div>
        <span className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">#{event.sequence}</span>
      </div>
      {event.content ? <p className="whitespace-pre-wrap text-sm leading-6 text-[var(--text)]">{event.content}</p> : null}
      <div className="mt-3">
        <JsonPayloadViewer
          value={event.payload}
          title="事件 Payload"
          defaultOpen={["context_snipped", "context_microcompacted", "context_compacted", "post_compact_cleanup", "context_report_generated"].includes(event.kind)}
        />
      </div>
    </article>
  );
}
