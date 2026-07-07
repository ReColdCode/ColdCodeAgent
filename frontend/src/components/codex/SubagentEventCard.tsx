import { GitBranch, Loader2, UserRoundCheck, UserRoundX } from "lucide-react";

import type { AgentEvent } from "../../types/chat";
import { JsonPayloadViewer } from "./JsonPayloadViewer";
import { RunStatusBadge } from "./RunStatusBadge";

interface SubagentEventCardProps {
  event: AgentEvent;
}

function payloadText(payload: Record<string, unknown>, ...keys: string[]) {
  for (const key of keys) {
    const value = payload[key];
    if (typeof value === "string" && value) return value;
  }
  return "";
}

function iconFor(kind: string) {
  if (kind.includes("failed") || kind.includes("timeout")) return UserRoundX;
  if (kind.includes("completed") || kind.includes("result")) return UserRoundCheck;
  if (kind.includes("running") || kind.includes("progress") || kind.includes("waiting")) return Loader2;
  return GitBranch;
}

export function SubagentEventCard({ event }: SubagentEventCardProps) {
  const Icon = iconFor(event.kind);
  const taskId = payloadText(event.payload, "subagent_task_id", "task_id", "worker_task_id", "worker_id", "id");
  const agentType = payloadText(event.payload, "agent_type", "worker_type");
  const stage = payloadText(event.payload, "stage", "phase");
  const status = payloadText(event.payload, "status") || event.kind.replace("subagent_", "").replace("worker_", "");
  const outputPath = payloadText(event.payload, "output_path");
  const parentRunId = payloadText(event.payload, "parent_run_id");
  const childRunId = payloadText(event.payload, "child_run_id");
  const resultPreview = payloadText(event.payload, "result_preview", "preview");
  const progressMessage = payloadText(event.payload, "progress_message", "summary");
  const isSpinning = Icon === Loader2;

  return (
    <article className="rounded-lg border border-violet-400/20 bg-violet-400/5 p-4">
      <div className="mb-3 flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <Icon size={17} className={`text-violet-200 ${isSpinning ? "animate-spin" : ""}`} />
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold">Worker 事件</div>
            <div className="truncate text-xs text-[var(--muted)]">{taskId || event.kind}</div>
          </div>
        </div>
        <RunStatusBadge status={status} />
      </div>
      <div className="mb-3 flex flex-wrap gap-2 text-xs text-[var(--muted)]">
        {agentType ? <span className="rounded bg-[var(--chip-bg)] px-2 py-1">{agentType}</span> : null}
        {stage ? <span className="rounded bg-[var(--chip-bg)] px-2 py-1">{stage}</span> : null}
        {parentRunId ? <span className="rounded bg-[var(--chip-bg)] px-2 py-1">parent {parentRunId}</span> : null}
        {childRunId ? <span className="rounded bg-[var(--chip-bg)] px-2 py-1">child {childRunId}</span> : null}
        {outputPath ? <span className="rounded bg-[var(--chip-bg)] px-2 py-1">{outputPath}</span> : null}
      </div>
      {progressMessage ? <p className="mb-2 text-sm leading-6 text-[var(--muted)]">{progressMessage}</p> : null}
      {event.content ? <p className="whitespace-pre-wrap text-sm leading-6 text-[var(--text)]">{event.content}</p> : null}
      {resultPreview ? (
        <pre className="mt-3 max-h-40 overflow-auto rounded-md bg-black/10 p-3 text-sm leading-6 text-[var(--text)]">
          {resultPreview}
        </pre>
      ) : null}
      <div className="mt-3">
        <JsonPayloadViewer value={event.payload} title="Worker Payload" />
      </div>
    </article>
  );
}
