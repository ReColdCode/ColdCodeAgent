import type { AgentRunStatus } from "../../types/agent";

interface RunStatusBadgeProps {
  status?: AgentRunStatus | string | null;
  compact?: boolean;
}

const statusConfig: Record<string, { label: string; className: string }> = {
  created: { label: "已创建", className: "border-slate-400/25 bg-slate-400/10 text-slate-200" },
  running: { label: "运行中", className: "border-sky-400/30 bg-sky-400/10 text-sky-200" },
  waiting_approval: { label: "等待审批", className: "border-amber-400/35 bg-amber-400/15 text-amber-100" },
  completed: { label: "已完成", className: "border-emerald-400/30 bg-emerald-400/10 text-emerald-200" },
  failed: { label: "失败", className: "border-rose-400/35 bg-rose-400/10 text-rose-200" },
  cancelled: { label: "已取消", className: "border-zinc-400/25 bg-zinc-400/10 text-zinc-300" },
};

export function RunStatusBadge({ status, compact = false }: RunStatusBadgeProps) {
  const config = statusConfig[status ?? ""] ?? {
    label: status || "无 Run",
    className: "border-[var(--border)] bg-[var(--chip-bg)] text-[var(--muted)]",
  };

  return (
    <span
      className={`inline-flex items-center rounded-full border px-2 py-0.5 text-xs font-medium ${config.className}`}
      title={status ?? undefined}
    >
      {compact ? config.label.slice(0, 2) : config.label}
    </span>
  );
}
