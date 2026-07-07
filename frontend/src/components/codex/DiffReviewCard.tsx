import type { DiffReview } from "../../types/diff";
import { DiffViewer } from "./DiffViewer";

interface DiffReviewCardProps {
  diffReview: DiffReview;
  title?: string;
  maxHeightClass?: string;
}

function formatBytes(value: unknown) {
  const size = typeof value === "number" ? value : Number(value ?? 0);
  if (!Number.isFinite(size)) return "0 B";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function operationLabel(operation?: string) {
  const map: Record<string, string> = {
    create: "创建",
    update: "更新",
    edit: "编辑",
    delete: "删除",
  };
  return operation ? map[operation] ?? operation : "";
}

export function DiffReviewCard({
  diffReview,
  title = "审批前差异预览",
  maxHeightClass = "max-h-80",
}: DiffReviewCardProps) {
  const path = diffReview.relative_path || diffReview.path || "未知文件";
  const operation = operationLabel(diffReview.operation);

  return (
    <section className="overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--card-bg)]">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-[var(--border)] px-3 py-2">
        <div className="min-w-0">
          <div className="text-sm font-semibold text-[var(--text)]">{title}</div>
          <div className="mt-1 truncate text-xs text-[var(--muted)]">{path}</div>
        </div>
        <div className="flex shrink-0 flex-wrap items-center gap-2 text-xs text-[var(--muted)]">
          {operation ? <span className="runtime-chip">{operation}</span> : null}
          {diffReview.created ? <span className="runtime-chip">新文件</span> : null}
          <span>
            {formatBytes(diffReview.old_size)} -&gt; {formatBytes(diffReview.new_size)}
          </span>
        </div>
      </div>
      {diffReview.error || diffReview.reason ? (
        <div className="border-b border-[var(--border)] px-3 py-2 text-sm text-amber-200">
          {diffReview.error || diffReview.reason}
        </div>
      ) : null}
      <DiffViewer diff={diffReview.diff} maxHeightClass={maxHeightClass} />
    </section>
  );
}
