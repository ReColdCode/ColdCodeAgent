import { GitMerge, ListTree, PauseCircle, SendHorizonal } from "lucide-react";

import type { AgentEvent } from "../../types/chat";
import { JsonPayloadViewer } from "./JsonPayloadViewer";

interface CoordinatorEventCardProps {
  event: AgentEvent;
}

function iconFor(kind: string) {
  if (kind === "coordinator_dispatch" || kind === "worker_dispatched") return SendHorizonal;
  if (kind === "coordinator_phase_blocked" || kind === "team_phase_blocked") return PauseCircle;
  if (kind === "coordinator_synthesis" || kind === "subagent_aggregate" || kind.startsWith("team_synthesis_")) return GitMerge;
  return ListTree;
}

function listFromPayload(value: unknown) {
  return Array.isArray(value) ? value : [];
}

function text(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return typeof value === "string" ? value : "";
}

function numberValue(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return typeof value === "number" ? value : Number(value ?? 0);
}

function stageLabels(activePhase: string) {
  const order = ["research", "implementation", "verification", "review", "synthesis"];
  const activeIndex = Math.max(0, order.indexOf(activePhase));
  return order.map((phase, index) => ({
    phase,
    state: index < activeIndex ? "completed" : index === activeIndex ? "active" : "pending",
  }));
}

export function CoordinatorEventCard({ event }: CoordinatorEventCardProps) {
  const Icon = iconFor(event.kind);
  const plan = event.payload.team_plan && typeof event.payload.team_plan === "object"
    ? (event.payload.team_plan as Record<string, unknown>)
    : event.payload.plan && typeof event.payload.plan === "object"
      ? (event.payload.plan as Record<string, unknown>)
      : {};
  const workers = listFromPayload(event.payload.workers ?? event.payload.tasks ?? event.payload.dispatched_workers ?? event.payload.worker_tasks);
  const activePhase = text(event.payload, "active_phase");
  const objective = text(event.payload, "objective") || text(plan, "objective");
  const status = text(event.payload, "status");
  const mode = text(event.payload, "mode") || text(plan, "mode");
  const reason = text(event.payload, "reason") || text(plan, "reason");
  const riskLevel = text(event.payload, "risk_level") || text(plan, "risk_level");
  const phase = text(event.payload, "phase");
  const phases = listFromPayload(plan.phases ?? event.payload.phases);
  const newTaskIds = listFromPayload(event.payload.new_task_ids);
  const failedTaskIds = listFromPayload(event.payload.failed_task_ids);
  const cancelledTaskIds = listFromPayload(event.payload.cancelled_task_ids);
  const blockedTasks = event.payload.blocked_tasks && typeof event.payload.blocked_tasks === "object"
    ? (event.payload.blocked_tasks as Record<string, unknown>)
    : {};
  const nextActions = listFromPayload(event.payload.next_actions);
  const countsByType = event.payload.counts_by_agent_type && typeof event.payload.counts_by_agent_type === "object"
    ? Object.entries(event.payload.counts_by_agent_type as Record<string, unknown>)
    : [];

  return (
    <article className="rounded-lg border border-cyan-400/20 bg-cyan-400/5 p-4">
      <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-cyan-100">
        <Icon size={17} />
        {event.kind.startsWith("team_") ? "Team" : "Coordinator"}
        <span className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs font-normal text-[var(--muted)]">{event.kind}</span>
      </div>
      {objective ? <p className="mb-3 text-sm leading-6 text-[var(--muted)]">目标：{objective}</p> : null}
      {reason ? <p className="mb-3 text-xs leading-5 text-[var(--muted)]">原因：{reason}</p> : null}
      {activePhase || phase ? (
        <div className="mb-3 grid grid-cols-4 gap-2">
          {stageLabels(activePhase || phase).map((item) => (
            <div
              key={item.phase}
              className={`rounded-md px-2 py-2 text-center text-xs ${
                item.state === "completed"
                  ? "bg-emerald-500/10 text-emerald-200"
                  : item.state === "active"
                    ? "bg-cyan-500/10 text-cyan-100"
                    : "bg-black/10 text-[var(--subtle)]"
              }`}
            >
              {item.phase}
            </div>
          ))}
        </div>
      ) : null}
      {event.content ? <p className="whitespace-pre-wrap text-sm leading-6 text-[var(--text)]">{event.content}</p> : null}
      <div className="mt-3 grid grid-cols-2 gap-2 text-xs text-[var(--muted)]">
        {status ? <div>状态：{status}</div> : null}
        {mode ? <div>模式：{mode}</div> : null}
        {riskLevel ? <div>风险：{riskLevel}</div> : null}
        {phase ? <div>阶段：{phase}</div> : null}
        {newTaskIds.length ? <div>新任务：{newTaskIds.length}</div> : null}
        {failedTaskIds.length ? <div>失败任务：{failedTaskIds.length}</div> : null}
        {cancelledTaskIds.length ? <div>取消任务：{cancelledTaskIds.length}</div> : null}
        {"completed_workers" in event.payload ? <div>完成 worker：{numberValue(event.payload, "completed_workers")}</div> : null}
        {"running_workers" in event.payload ? <div>运行中 worker：{numberValue(event.payload, "running_workers")}</div> : null}
      </div>
      {countsByType.length ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {countsByType.map(([agentType, count]) => (
            <span key={agentType} className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">
              {agentType}: {String(count)}
            </span>
          ))}
        </div>
      ) : null}
      {workers.length ? (
        <div className="mt-3 grid gap-2">
          {workers.slice(0, 6).map((worker, index) => (
            <div key={index} className="rounded-md bg-black/10 px-3 py-2 text-sm text-[var(--muted)]">
              {typeof worker === "string" ? worker : JSON.stringify(worker)}
            </div>
          ))}
        </div>
      ) : null}
      {phases.length ? (
        <div className="mt-3 grid gap-2">
          {phases.slice(0, 5).map((item, index) => {
            const phaseItem = item && typeof item === "object" ? (item as Record<string, unknown>) : {};
            const phaseName = text(phaseItem, "phase") || text(phaseItem, "name") || `phase-${index + 1}`;
            const tasks = listFromPayload(phaseItem.tasks);
            return (
              <div key={`${phaseName}-${index}`} className="rounded-md border border-[var(--border)] bg-black/10 px-3 py-2">
                <div className="flex items-center justify-between gap-2 text-sm">
                  <span>{phaseName}</span>
                  <span className="text-xs text-[var(--muted)]">{tasks.length} tasks</span>
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
      {Object.keys(blockedTasks).length ? (
        <div className="mt-3 rounded-md border border-amber-500/20 bg-amber-500/10 px-3 py-2 text-sm text-amber-100">
          {Object.entries(blockedTasks).map(([key, value]) => `${key}: ${String(value)}`).join(" / ")}
        </div>
      ) : null}
      {nextActions.length ? (
        <div className="mt-3 space-y-2">
          {nextActions.slice(0, 4).map((action, index) => (
            <div key={index} className="rounded-md bg-black/10 px-3 py-2 text-sm text-[var(--muted)]">
              {typeof action === "string" ? action : JSON.stringify(action)}
            </div>
          ))}
        </div>
      ) : null}
      <div className="mt-3">
        <JsonPayloadViewer value={event.payload} title="Coordinator Payload" />
      </div>
    </article>
  );
}
