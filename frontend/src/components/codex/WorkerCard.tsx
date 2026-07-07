import { GitBranch } from "lucide-react";

import type { WorkerSummary } from "../../types/worker";
import { RunStatusBadge } from "./RunStatusBadge";

interface WorkerCardProps {
  worker: WorkerSummary;
  selected?: boolean;
  onSelect: () => void;
}

export function WorkerCard({ worker, selected = false, onSelect }: WorkerCardProps) {
  const stageProgress = (() => {
    const normalized = worker.stage.toLowerCase();
    if (normalized.includes("research")) return 25;
    if (normalized.includes("implement")) return 50;
    if (normalized.includes("verif")) return 75;
    if (normalized.includes("synth")) return 90;
    if (normalized.includes("complete")) return 100;
    if (normalized.includes("fail") || normalized.includes("cancel")) return 100;
    return worker.status === "completed" ? 100 : worker.status === "running" ? 40 : 10;
  })();

  return (
    <button
      type="button"
      onClick={onSelect}
      className={`w-full rounded-lg border p-3 text-left ${
        selected ? "border-[var(--accent)] bg-[var(--active)]" : "border-[var(--border)] bg-[var(--card-bg)] hover:bg-[var(--hover)]"
      }`}
    >
      <div className="mb-2 flex items-center justify-between gap-2">
        <div className="flex min-w-0 items-center gap-2">
          <GitBranch size={15} className="text-violet-200" />
          <span className="truncate text-sm font-medium">{worker.name}</span>
        </div>
        <RunStatusBadge status={worker.status} compact />
      </div>
      <div className="flex flex-wrap gap-1 text-xs text-[var(--muted)]">
        {worker.agentType ? <span>{worker.agentType}</span> : null}
        {worker.stage ? <span>· {worker.stage}</span> : null}
        {worker.concurrency ? <span>· {worker.concurrency}</span> : null}
        {worker.background ? <span>· 后台</span> : null}
      </div>
      {worker.allowedTools.length ? (
        <div className="mt-2 flex flex-wrap gap-1">
          {worker.allowedTools.slice(0, 4).map((tool) => (
            <span key={tool} className="rounded bg-[var(--chip-bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">
              {tool}
            </span>
          ))}
          {worker.allowedTools.length > 4 ? (
            <span className="rounded bg-[var(--chip-bg)] px-1.5 py-0.5 text-[11px] text-[var(--muted)]">
              +{worker.allowedTools.length - 4}
            </span>
          ) : null}
        </div>
      ) : null}
      {worker.progressMessage ? (
        <p className="mt-2 line-clamp-2 text-xs leading-5 text-[var(--muted)]">{worker.progressMessage}</p>
      ) : null}
      <div className="mt-3 h-1.5 overflow-hidden rounded-full bg-black/20">
        <div className="h-full rounded-full bg-[var(--accent)]" style={{ width: `${stageProgress}%` }} />
      </div>
    </button>
  );
}
