import type { AgentEvent, AgentRun } from "../../types/chat";
import { RunStatusBadge } from "./RunStatusBadge";

interface RunDetailsPanelProps {
  run?: AgentRun | null;
  events?: AgentEvent[];
}

function Row({ label, value }: { label: string; value?: string | null }) {
  return (
    <div className="grid grid-cols-[96px_minmax(0,1fr)] gap-3 border-b border-[var(--border-soft)] py-2 text-sm last:border-b-0">
      <span className="text-[var(--muted)]">{label}</span>
      <span className="min-w-0 break-all text-[var(--text)]">{value || "-"}</span>
    </div>
  );
}

export function RunDetailsPanel({ run, events = [] }: RunDetailsPanelProps) {
  if (!run) {
    return <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4 text-sm text-[var(--muted)]">当前会话还没有 run。</div>;
  }

  const contextKinds = new Set(["context_snipped", "context_microcompacted", "context_compacted", "post_compact_cleanup", "context_report_generated"]);
  const summary = {
    toolCalls: events.filter((event) => event.kind === "tool_call").length,
    toolResults: events.filter((event) => event.kind === "tool_result").length,
    approvals: events.filter((event) => event.kind === "approval_request").length,
    approvalsResolved: events.filter((event) => event.kind === "approval_resolved").length,
    workers: events.filter((event) => event.kind.startsWith("subagent_")).length,
    coordinator: events.filter((event) => event.kind.startsWith("coordinator_") || event.kind === "subagent_aggregate").length,
    context: events.filter((event) => contextKinds.has(event.kind)).length,
    hooks: events.filter((event) => event.kind === "runtime_hook").length,
    errors: events.filter((event) => event.kind === "error" || event.kind === "run_cancelled").length,
  };

  return (
    <section className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4">
      <div className="mb-3 flex items-center justify-between gap-3">
        <h3 className="text-sm font-semibold">当前 Run</h3>
        <RunStatusBadge status={run.status} />
      </div>
      <Row label="run id" value={run.id} />
      <Row label="session id" value={run.session_id} />
      <Row label="parent run" value={run.parent_run_id} />
      <Row label="role" value={run.agent_role} />
      <Row label="agent name" value={run.agent_name} />
      <Row label="agent type" value={run.agent_type} />
      <div className="grid grid-cols-2 gap-2 border-b border-[var(--border-soft)] py-3 text-xs text-[var(--muted)]">
        <div>工具调用：{summary.toolCalls}</div>
        <div>工具结果：{summary.toolResults}</div>
        <div>审批请求：{summary.approvals}</div>
        <div>审批结果：{summary.approvalsResolved}</div>
        <div>Worker 事件：{summary.workers}</div>
        <div>Coordinator 事件：{summary.coordinator}</div>
        <div>上下文事件：{summary.context}</div>
        <div>Runtime hooks：{summary.hooks}</div>
        <div>错误事件：{summary.errors}</div>
      </div>
      <Row label="created" value={run.created_at} />
      <Row label="updated" value={run.updated_at} />
      <Row label="error" value={run.error_message} />
    </section>
  );
}
