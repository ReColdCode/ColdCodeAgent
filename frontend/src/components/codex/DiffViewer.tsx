import { Copy, Search } from "lucide-react";
import { useMemo, useState } from "react";

interface DiffViewerProps {
  diff?: string;
  maxHeightClass?: string;
}

function lineClass(line: string) {
  if (line.startsWith("+++") || line.startsWith("---")) return "bg-zinc-500/10 text-zinc-300";
  if (line.startsWith("@@")) return "bg-sky-500/10 text-sky-200";
  if (line.startsWith("+")) return "bg-emerald-500/12 text-emerald-200";
  if (line.startsWith("-")) return "bg-rose-500/12 text-rose-200";
  return "text-[var(--muted)]";
}

export function DiffViewer({ diff = "", maxHeightClass = "max-h-96" }: DiffViewerProps) {
  const [query, setQuery] = useState("");
  const lines = useMemo(() => (diff ? diff.split(/\r?\n/) : []), [diff]);
  const filteredLines = useMemo(() => {
    const normalizedQuery = query.trim().toLowerCase();
    if (!normalizedQuery) return lines;
    return lines.filter((line) => line.toLowerCase().includes(normalizedQuery));
  }, [lines, query]);

  if (!diff.trim()) {
    return <div className="px-3 py-3 text-sm text-[var(--muted)]">没有可展示的文本差异。</div>;
  }

  return (
    <div className="overflow-hidden rounded-lg border border-[var(--border)] bg-black/20">
      <div className="flex items-center justify-between border-b border-[var(--border)] px-3 py-2 text-xs text-[var(--muted)]">
        <div className="flex min-w-0 items-center gap-2">
          <span>Unified Diff</span>
          <div className="flex h-8 items-center gap-2 rounded-md border border-[var(--border)] bg-[var(--card-bg)] px-2 text-[var(--muted)]">
            <Search size={13} />
            <input
              value={query}
              onChange={(event) => setQuery(event.target.value)}
              placeholder="搜索 diff"
              className="w-28 bg-transparent text-xs outline-none placeholder:text-[var(--subtle)]"
            />
          </div>
        </div>
        <div className="flex items-center gap-2">
          {query.trim() ? <span>{filteredLines.length}/{lines.length}</span> : null}
          <button
            type="button"
            title="复制 Diff"
            aria-label="复制 Diff"
            className="icon-soft h-7 w-7"
            onClick={() => void navigator.clipboard?.writeText(diff)}
          >
            <Copy size={13} />
          </button>
        </div>
      </div>
      <pre className={`${maxHeightClass} overflow-auto py-2 font-mono text-xs leading-5`}>
        {filteredLines.map((line, index) => (
          <div key={`${index}-${line.slice(0, 12)}`} className={`px-3 ${lineClass(line)}`}>
            <span className="mr-3 inline-block w-8 select-none text-right text-[var(--subtle)]">{index + 1}</span>
            <span>{line || " "}</span>
          </div>
        ))}
      </pre>
    </div>
  );
}
