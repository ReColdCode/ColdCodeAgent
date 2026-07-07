import { useMemo, useState } from "react";

import type { AgentEvent } from "../../types/chat";
import type { TeamPhaseSummary, TeamPlanSummary, WorkerSummary } from "../../types/worker";
import { WorkerCard } from "./WorkerCard";
import { WorkerDetail } from "./WorkerDetail";

interface WorkerPanelProps {
  events: AgentEvent[];
}

function text(value: unknown) {
  return typeof value === "string" ? value : "";
}

function bool(value: unknown) {
  return value === true || value === "true";
}

function list(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function textList(value: unknown): string[] {
  return list(value).map((item) => (typeof item === "string" ? item : "")).filter(Boolean);
}

function objectValue(value: unknown): Record<string, unknown> | null {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

function workerIdFromPayload(payload: Record<string, unknown>) {
  return (
    text(payload.subagent_task_id) ||
    text(payload.task_id) ||
    text(payload.worker_task_id) ||
    text(payload.worker_id) ||
    text(payload.id)
  );
}

function statusFromEventKind(kind: string) {
  if (kind === "worker_dispatched" || kind === "subagent_started") return "running";
  if (kind === "worker_waiting") return "waiting";
  if (kind === "worker_result_received" || kind === "subagent_result" || kind === "subagent_completed") return "completed";
  if (kind === "subagent_timeout") return "timeout";
  if (kind.startsWith("subagent_")) return kind.replace("subagent_", "");
  return "";
}

function emptyWorker(id: string): WorkerSummary {
  return {
    id,
    name: id,
    description: "",
    agentType: "",
    status: "created",
    stage: "",
    stageHistory: [],
    progressMessage: "",
    progressEvents: [],
    childRunId: "",
    outputPath: "",
    result: "",
    prompt: "",
    error: "",
    background: false,
    lastHeartbeat: "",
    aggregateSummary: "",
    scope: [],
    allowedTools: [],
    expectedOutput: "",
    successCriteria: [],
    failurePolicy: "",
    concurrency: "",
    parentRunId: "",
    resultPreview: "",
    outputArtifactPath: "",
    workerResult: null,
  };
}

function mergeWorker(existing: WorkerSummary | undefined, patch: Partial<WorkerSummary>, event?: AgentEvent): WorkerSummary {
  const base = existing ?? emptyWorker(patch.id || "worker");
  const nextStage = patch.stage || base.stage;
  const progress = patch.progressMessage || (event?.content ?? "") || "";
  return {
    ...base,
    ...patch,
    id: patch.id || base.id,
    name: patch.name || base.name,
    description: patch.description || base.description,
    agentType: patch.agentType || base.agentType,
    status: patch.status || base.status,
    stage: nextStage,
    stageHistory: Array.from(new Set([...base.stageHistory, nextStage].filter(Boolean))),
    progressMessage: progress || base.progressMessage,
    progressEvents: [...base.progressEvents, progress].filter(Boolean),
    childRunId: patch.childRunId || base.childRunId,
    outputPath: patch.outputPath || base.outputPath,
    result: patch.result || base.result,
    prompt: patch.prompt || base.prompt,
    error: patch.error || base.error,
    background: patch.background || base.background,
    lastHeartbeat: event?.created_at || patch.lastHeartbeat || base.lastHeartbeat,
    aggregateSummary: patch.aggregateSummary || base.aggregateSummary,
    scope: patch.scope?.length ? patch.scope : base.scope,
    allowedTools: patch.allowedTools?.length ? patch.allowedTools : base.allowedTools,
    expectedOutput: patch.expectedOutput || base.expectedOutput,
    successCriteria: patch.successCriteria?.length ? patch.successCriteria : base.successCriteria,
    failurePolicy: patch.failurePolicy || base.failurePolicy,
    concurrency: patch.concurrency || base.concurrency,
    parentRunId: patch.parentRunId || base.parentRunId,
    resultPreview: patch.resultPreview || base.resultPreview,
    outputArtifactPath: patch.outputArtifactPath || base.outputArtifactPath,
    workerResult: patch.workerResult || base.workerResult,
  };
}

function workerPatchFromSpec(spec: Record<string, unknown>, phase?: string): Partial<WorkerSummary> {
  const id = text(spec.task_id) || text(spec.id) || text(spec.worker_task_id);
  const result = objectValue(spec.worker_result) || objectValue(spec.result);
  return {
    id,
    name: text(spec.title) || text(spec.name) || id,
    description: text(spec.description) || text(spec.prompt),
    agentType: text(spec.agent_type) || text(spec.worker_type),
    status: text(spec.status) || "created",
    stage: text(spec.phase) || phase || "",
    scope: textList(spec.scope),
    allowedTools: textList(spec.allowed_tools),
    expectedOutput: text(spec.expected_output),
    successCriteria: textList(spec.success_criteria),
    failurePolicy: text(spec.failure_policy),
    concurrency: text(spec.concurrency),
    prompt: text(spec.prompt),
    resultPreview: text(spec.result_preview),
    outputArtifactPath: text(spec.output_path),
    workerResult: result,
  };
}

function patchFromEvent(event: AgentEvent): Partial<WorkerSummary> | null {
  const payload = event.payload;
  const task = objectValue(payload.task) || objectValue(payload.worker) || objectValue(payload.task_spec);
  const id = workerIdFromPayload(payload) || (task ? workerIdFromPayload(task) : "");
  if (!id) return null;
  const result = objectValue(payload.worker_result) || objectValue(payload.result);
  return {
    ...workerPatchFromSpec(task ?? {}, text(payload.phase)),
    id,
    name: text(payload.name) || text(payload.agent_name) || text(payload.title) || text(task?.title) || text(task?.name) || id,
    description: text(payload.description) || text(task?.description) || text(task?.prompt),
    agentType: text(payload.agent_type) || text(payload.worker_type) || text(task?.agent_type) || text(task?.worker_type),
    status: text(payload.status) || statusFromEventKind(event.kind),
    stage: text(payload.stage) || text(payload.phase) || text(task?.phase),
    progressMessage: text(payload.progress_message) || text(payload.message) || text(payload.summary) || event.content,
    childRunId: text(payload.child_run_id),
    parentRunId: text(payload.parent_run_id),
    outputPath: text(payload.output_path),
    outputArtifactPath: text(payload.output_path),
    result: text(payload.result) || text(payload.summary) || (event.kind === "subagent_result" || event.kind === "worker_result_received" ? event.content : ""),
    resultPreview: text(payload.result_preview) || text(payload.preview),
    prompt: text(payload.prompt) || text(task?.prompt),
    error: text(payload.error),
    background: bool(payload.background),
    aggregateSummary: text(payload.aggregate_summary) || text(payload.summary),
    allowedTools: textList(payload.allowed_tools).length ? textList(payload.allowed_tools) : textList(task?.allowed_tools),
    scope: textList(payload.scope).length ? textList(payload.scope) : textList(task?.scope),
    expectedOutput: text(payload.expected_output) || text(task?.expected_output),
    successCriteria: textList(payload.success_criteria).length ? textList(payload.success_criteria) : textList(task?.success_criteria),
    failurePolicy: text(payload.failure_policy) || text(task?.failure_policy),
    concurrency: text(payload.concurrency) || text(task?.concurrency),
    workerResult: result,
  };
}

function buildTeamPlan(events: AgentEvent[]): TeamPlanSummary | null {
  const planEvent = [...events].reverse().find((event) => event.kind === "team_plan_created" || event.kind === "coordinator_phase_plan");
  if (!planEvent) return null;
  const payload = planEvent.payload;
  const plan = objectValue(payload.team_plan) || objectValue(payload.plan) || payload;
  const phases = list(plan.phases).map((phaseValue, index): TeamPhaseSummary => {
    const phase = objectValue(phaseValue) ?? {};
    const phaseName = text(phase.phase) || text(phase.name) || `phase-${index + 1}`;
    return {
      id: text(phase.id) || phaseName,
      phase: phaseName,
      status: text(phase.status),
      taskCount: list(phase.tasks).length,
      dependsOn: textList(phase.depends_on),
      summary: text(phase.summary) || text(phase.description),
    };
  });
  return {
    objective: text(plan.objective),
    mode: text(plan.mode),
    reason: text(plan.reason),
    riskLevel: text(plan.risk_level),
    constraints: textList(plan.constraints),
    successCriteria: textList(plan.success_criteria),
    phases,
  };
}

function buildWorkers(events: AgentEvent[]): WorkerSummary[] {
  const map = new Map<string, WorkerSummary>();

  for (const event of events) {
    if (event.kind === "team_plan_created" || event.kind === "coordinator_phase_plan") {
      const payload = event.payload;
      const plan = objectValue(payload.team_plan) || objectValue(payload.plan) || payload;
      for (const phaseValue of list(plan.phases)) {
        const phase = objectValue(phaseValue);
        if (!phase) continue;
        const phaseName = text(phase.phase) || text(phase.name);
        for (const taskValue of list(phase.tasks)) {
          const task = objectValue(taskValue);
          if (!task) continue;
          const patch = workerPatchFromSpec(task, phaseName);
          if (!patch.id) continue;
          map.set(patch.id, mergeWorker(map.get(patch.id), patch, event));
        }
      }
      continue;
    }
    if (!(event.kind.startsWith("subagent_") || event.kind.startsWith("worker_"))) continue;
    const payload = event.payload;
    const patch = patchFromEvent(event);
    if (!patch?.id) continue;
    map.set(patch.id, mergeWorker(map.get(patch.id), patch, event));
  }

  return Array.from(map.values());
}

function stageProgress(stage: string) {
  const normalized = stage.toLowerCase();
  if (normalized.includes("research")) return 25;
  if (normalized.includes("implement")) return 50;
  if (normalized.includes("verif")) return 75;
  if (normalized.includes("synth")) return 90;
  if (normalized.includes("complete")) return 100;
  if (normalized.includes("cancel")) return 100;
  if (normalized.includes("fail")) return 100;
  return 10;
}

export function WorkerPanel({ events }: WorkerPanelProps) {
  const workers = useMemo(() => buildWorkers(events), [events]);
  const teamPlan = useMemo(() => buildTeamPlan(events), [events]);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const selected = workers.find((worker) => worker.id === (selectedId ?? workers[0]?.id));
  const groupedWorkers = useMemo(() => {
    const groups = new Map<string, WorkerSummary[]>();
    for (const worker of workers) {
      const key = worker.agentType || "unknown";
      groups.set(key, [...(groups.get(key) ?? []), worker]);
    }
    return Array.from(groups.entries());
  }, [workers]);
  const stats = useMemo(() => {
    return {
      total: workers.length,
      running: workers.filter((worker) => worker.status === "running").length,
      completed: workers.filter((worker) => worker.status === "completed").length,
      failed: workers.filter((worker) => worker.status === "failed").length,
      cancelled: workers.filter((worker) => worker.status === "cancelled").length,
      avgProgress: workers.length
        ? Math.round(workers.reduce((sum, worker) => sum + stageProgress(worker.stage), 0) / workers.length)
        : 0,
    };
  }, [workers]);

  if (!workers.length && !teamPlan) {
    return <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4 text-sm text-[var(--muted)]">当前 run 还没有 worker 事件。</div>;
  }

  return (
    <div className="space-y-3">
      {teamPlan ? <TeamPlanCard plan={teamPlan} /> : null}
      <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4">
        <div className="mb-3 flex items-center justify-between gap-3">
          <h3 className="text-sm font-semibold">Worker 概览</h3>
          <span className="text-xs text-[var(--muted)]">平均进度 {stats.avgProgress}%</span>
        </div>
        <div className="mb-3 h-2 overflow-hidden rounded-full bg-black/20">
          <div className="h-full rounded-full bg-[var(--accent)]" style={{ width: `${stats.avgProgress}%` }} />
        </div>
        <div className="grid grid-cols-3 gap-2 text-xs text-[var(--muted)]">
          <div>总数：{stats.total}</div>
          <div>运行中：{stats.running}</div>
          <div>已完成：{stats.completed}</div>
          <div>失败：{stats.failed}</div>
          <div>已取消：{stats.cancelled}</div>
          <div>类型组：{groupedWorkers.length}</div>
        </div>
      </div>
      <div className="space-y-3">
        {groupedWorkers.map(([agentType, items]) => (
          <section key={agentType} className="space-y-2">
            <div className="flex items-center justify-between px-1 text-xs uppercase tracking-[0.12em] text-[var(--subtle)]">
              <span>{agentType}</span>
              <span>{items.length}</span>
            </div>
            <div className="grid gap-2">
              {items.map((worker) => (
                <WorkerCard
                  key={worker.id}
                  worker={worker}
                  selected={selected?.id === worker.id}
                  onSelect={() => setSelectedId(worker.id)}
                />
              ))}
            </div>
          </section>
        ))}
      </div>
      {workers.length ? <WorkerDetail worker={selected} events={events} /> : null}
    </div>
  );
}

function TeamPlanCard({ plan }: { plan: TeamPlanSummary }) {
  return (
    <section className="rounded-lg border border-cyan-400/20 bg-cyan-400/5 p-4">
      <div className="mb-2 flex items-center justify-between gap-2">
        <h3 className="text-sm font-semibold text-cyan-100">Team Plan</h3>
        {plan.mode ? <span className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">{plan.mode}</span> : null}
      </div>
      {plan.objective ? <p className="text-sm leading-6 text-[var(--text)]">{plan.objective}</p> : null}
      {plan.reason ? <p className="mt-2 text-xs leading-5 text-[var(--muted)]">{plan.reason}</p> : null}
      <div className="mt-3 grid gap-2">
        {plan.phases.map((phase) => (
          <div key={phase.id} className="rounded-md border border-[var(--border)] bg-black/10 px-3 py-2">
            <div className="flex items-center justify-between gap-2 text-sm">
              <span className="font-medium">{phase.phase}</span>
              <span className="text-xs text-[var(--muted)]">{phase.taskCount} tasks</span>
            </div>
            {phase.summary ? <p className="mt-1 line-clamp-2 text-xs leading-5 text-[var(--muted)]">{phase.summary}</p> : null}
          </div>
        ))}
      </div>
      {plan.successCriteria.length ? (
        <div className="mt-3 flex flex-wrap gap-2">
          {plan.successCriteria.slice(0, 4).map((item) => (
            <span key={item} className="rounded bg-emerald-500/10 px-2 py-1 text-xs text-emerald-100">
              {item}
            </span>
          ))}
        </div>
      ) : null}
    </section>
  );
}
