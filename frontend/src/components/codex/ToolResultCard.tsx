import { CheckCircle2, CircleAlert, FileText, Search } from "lucide-react";
import { useMemo, useState } from "react";

import type { AgentEvent } from "../../types/chat";
import type { DiffReview } from "../../types/diff";
import { DiffReviewCard } from "./DiffReviewCard";
import { JsonPayloadViewer } from "./JsonPayloadViewer";

interface ToolResultCardProps {
  event: AgentEvent;
}

function payloadText(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return typeof value === "string" ? value : "";
}

function payloadObject(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

export function ToolResultCard({ event }: ToolResultCardProps) {
  const [query, setQuery] = useState("");
  const success = event.payload.success !== false;
  const diff = payloadText(event.payload, "diff");
  const persistedPath = payloadText(event.payload, "path") || payloadText(event.payload, "full_result_path");
  const diffReview = payloadObject(event.payload, "diff_review") as DiffReview;
  const hasDiff = Boolean(diff || diffReview.diff);
  const contentLines = useMemo(() => (event.content ? event.content.split(/\r?\n/) : []), [event.content]);
  const filteredContent = useMemo(() => {
    const normalizedQuery = query.trim().toLowerCase();
    if (!normalizedQuery) return contentLines;
    return contentLines.filter((line) => line.toLowerCase().includes(normalizedQuery));
  }, [contentLines, query]);

  return (
    <article className={`rounded-lg border p-4 ${success ? "border-emerald-500/20 bg-emerald-500/5" : "border-rose-500/25 bg-rose-500/5"}`}>
      <div className="mb-3 flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          {success ? <CheckCircle2 size={17} className="text-emerald-300" /> : <CircleAlert size={17} className="text-rose-300" />}
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold">工具结果</div>
            <div className="text-xs text-[var(--muted)]">sequence #{event.sequence}</div>
          </div>
        </div>
        <span className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">
          {success ? "成功" : "失败"}
        </span>
      </div>
      {event.content ? (
        <div className="overflow-hidden rounded-md border border-[var(--border)] bg-black/20">
          <div className="flex items-center justify-between gap-3 border-b border-[var(--border)] px-3 py-2 text-xs text-[var(--muted)]">
            <div className="flex min-w-0 items-center gap-2">
              <span>输出摘要</span>
              <div className="flex h-8 items-center gap-2 rounded-md border border-[var(--border)] bg-[var(--card-bg)] px-2">
                <Search size={13} />
                <input
                  value={query}
                  onChange={(event) => setQuery(event.target.value)}
                  placeholder="搜索输出"
                  className="w-28 bg-transparent text-xs outline-none placeholder:text-[var(--subtle)]"
                />
              </div>
            </div>
            {query.trim() ? <span>{filteredContent.length}/{contentLines.length}</span> : null}
          </div>
          <pre className="max-h-56 overflow-auto p-3 text-sm leading-6 text-[var(--text)]">
            {filteredContent.join("\n")}
          </pre>
        </div>
      ) : null}
      {persistedPath ? (
        <div className="mt-3 flex items-center gap-2 rounded-md border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-sm text-[var(--muted)]">
          <FileText size={15} />
          完整结果已保存到 {persistedPath}
        </div>
      ) : null}
      {hasDiff ? (
        <div className="mt-3">
          <DiffReviewCard diffReview={{ ...diffReview, diff: diffReview.diff || diff, available: true }} title="工具结果 Diff" />
        </div>
      ) : null}
      <div className="mt-3">
        <JsonPayloadViewer value={event.payload} title="结果 Payload" />
      </div>
    </article>
  );
}
