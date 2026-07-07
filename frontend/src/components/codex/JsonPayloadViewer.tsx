import { ChevronDown, ChevronRight, Copy } from "lucide-react";
import { useMemo, useState } from "react";

interface JsonPayloadViewerProps {
  value: unknown;
  title?: string;
  defaultOpen?: boolean;
  maxHeightClass?: string;
}

export function JsonPayloadViewer({
  value,
  title = "Payload",
  defaultOpen = false,
  maxHeightClass = "max-h-72",
}: JsonPayloadViewerProps) {
  const [open, setOpen] = useState(defaultOpen);
  const text = useMemo(() => JSON.stringify(value ?? {}, null, 2), [value]);

  return (
    <div className="overflow-hidden rounded-lg border border-[var(--border)] bg-[var(--card-bg)]">
      <div className="flex items-center justify-between gap-2 border-b border-[var(--border)] px-3 py-2">
        <button
          type="button"
          className="flex min-w-0 items-center gap-2 text-left text-xs font-medium text-[var(--muted)] hover:text-[var(--text)]"
          onClick={() => setOpen(!open)}
        >
          {open ? <ChevronDown size={14} /> : <ChevronRight size={14} />}
          <span className="truncate">{title}</span>
        </button>
        <button
          type="button"
          title="复制 JSON"
          aria-label="复制 JSON"
          className="icon-soft h-7 w-7"
          onClick={() => void navigator.clipboard?.writeText(text)}
        >
          <Copy size={13} />
        </button>
      </div>
      {open ? (
        <pre className={`${maxHeightClass} overflow-auto p-3 text-xs leading-5 text-[var(--muted)]`}>{text}</pre>
      ) : null}
    </div>
  );
}
