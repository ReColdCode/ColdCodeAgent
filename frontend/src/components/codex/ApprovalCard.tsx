import { Loader2, ShieldAlert, XCircle } from "lucide-react";
import { useState } from "react";

import type { AgentEvent, AgentRun } from "../../types/chat";
import type { DiffReview } from "../../types/diff";
import { DiffReviewCard } from "./DiffReviewCard";

interface ApprovalCardProps {
  event: AgentEvent;
  run: AgentRun;
  isResolving: boolean;
  onResolve: (approved: boolean) => Promise<unknown> | void;
}

function payloadText(value: unknown) {
  if (value === null || value === undefined || value === "") return "";
  if (typeof value === "string") return value;
  return JSON.stringify(value);
}

function payloadObject(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function shortToolTarget(toolInput: unknown, diffReview: DiffReview) {
  const input = payloadObject(toolInput);
  const path =
    payloadText((diffReview as Record<string, unknown>).path) ||
    payloadText((diffReview as Record<string, unknown>).target_path) ||
    payloadText(input.path) ||
    payloadText(input.file_path);
  return path;
}

export function ApprovalCard({ event, run, isResolving, onResolve }: ApprovalCardProps) {
  const [error, setError] = useState("");
  const payload = event.payload;
  const toolName = payloadText(payload.tool_name) || "tool";
  const toolAction = payloadText(payload.tool_action);
  const riskLevel = payloadText(payload.risk_level);
  const permission = payloadText(payload.permission) || payloadText(payload.permission_level);
  const toolInput = payload.tool_input;
  const diffReview = payloadObject(payload.diff_review) as DiffReview;
  const hasDiffReview = diffReview.available === true;
  const targetPath = shortToolTarget(toolInput, diffReview);
  const isWaiting = run.status === "waiting_approval";

  async function resolve(approved: boolean) {
    setError("");
    try {
      await onResolve(approved);
    } catch (err) {
      setError(err instanceof Error ? err.message : "审批请求失败，请稍后重试。");
    }
  }

  return (
    <section className="rounded-lg border border-amber-500/30 bg-amber-500/10 p-4">
      <div className="mb-3 flex items-start gap-3">
        <ShieldAlert className="mt-0.5 shrink-0 text-amber-300" size={19} />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2 text-sm font-semibold text-amber-100">
            <span>{toolName}</span>
            {toolAction ? <span className="runtime-chip">{toolAction}</span> : null}
            {riskLevel ? <span className="runtime-chip">{riskLevel}</span> : null}
            {permission ? <span className="runtime-chip">{permission}</span> : null}
          </div>
          <p className="mt-2 text-sm leading-6 text-[var(--text)]">
            这个操作可能修改工作区内容，系统已暂停执行，批准前不会写入文件。
          </p>
          {targetPath ? (
            <div className="mt-3 rounded-lg border border-amber-400/20 bg-black/10 px-3 py-2 text-sm text-amber-50">
              目标文件：{targetPath}
            </div>
          ) : null}
          {event.content ? <p className="mt-2 text-xs leading-5 text-[var(--muted)]">{event.content}</p> : null}
          {hasDiffReview ? <div className="mt-3"><DiffReviewCard diffReview={diffReview} /></div> : null}
          {toolInput ? (
            <details className="mt-3 rounded-lg border border-[var(--border)] bg-black/10">
              <summary className="cursor-pointer list-none px-3 py-2 text-xs text-[var(--muted)]">
                查看工具输入
              </summary>
              <pre className="max-h-56 overflow-auto border-t border-[var(--border)] px-3 py-2 text-xs leading-5 text-[var(--text)]">
                {JSON.stringify(toolInput, null, 2)}
              </pre>
            </details>
          ) : null}
          {error ? <div className="mt-3 text-sm text-rose-200">{error}</div> : null}
        </div>
      </div>
      {isWaiting ? (
        <div className="flex justify-end gap-2">
          <button
            type="button"
            className="rounded-md border border-[var(--border)] px-3 py-2 text-sm text-[var(--muted)] hover:bg-[var(--hover)]"
            disabled={isResolving}
            onClick={() => void resolve(false)}
          >
            {isResolving ? "处理中..." : "拒绝"}
          </button>
          <button
            type="button"
            className="inline-flex items-center gap-2 rounded-md bg-amber-300 px-3 py-2 text-sm font-medium text-zinc-950 disabled:opacity-60"
            disabled={isResolving}
            onClick={() => void resolve(true)}
          >
            {isResolving ? <Loader2 size={14} className="animate-spin" /> : null}
            批准
          </button>
        </div>
      ) : (
        <div className="flex items-center gap-2 text-sm text-[var(--muted)]">
          <XCircle size={15} />
          <span>审批已处理，若已拒绝则不会执行写入。</span>
        </div>
      )}
    </section>
  );
}
