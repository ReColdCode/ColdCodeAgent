import { Search } from "lucide-react";
import { useMemo, useState } from "react";

import type { AgentEvent } from "../../types/chat";
import { JsonPayloadViewer } from "./JsonPayloadViewer";

interface RuntimeLogPanelProps {
  events: AgentEvent[];
}

export function RuntimeLogPanel({ events }: RuntimeLogPanelProps) {
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState<"all" | "hooks" | "errors">("all");
  const logs = useMemo(
    () =>
      events.filter((event) => {
        const isRuntime = event.kind === "runtime_hook";
        const isError = event.kind === "error" || event.kind === "run_cancelled";
        if (filter === "hooks" && !isRuntime) return false;
        if (filter === "errors" && !isError) return false;
        if (filter === "all" && !isRuntime && !isError) return false;
        const normalizedQuery = query.trim().toLowerCase();
        if (!normalizedQuery) return true;
        return (
          event.kind.toLowerCase().includes(normalizedQuery) ||
          event.content.toLowerCase().includes(normalizedQuery) ||
          JSON.stringify(event.payload).toLowerCase().includes(normalizedQuery)
        );
      }),
    [events, filter, query],
  );

  function hookLabel(event: AgentEvent) {
    if (event.kind !== "runtime_hook") return event.kind;
    return String(event.payload.hook ?? event.content ?? "runtime_hook");
  }

  function summary(event: AgentEvent) {
    if (event.kind !== "runtime_hook") return event.content;
    const payload = event.payload;
    if ("tool_name" in payload) return `tool=${String(payload.tool_name)}`;
    if ("requested_tool_name" in payload) return `tool=${String(payload.requested_tool_name)}`;
    if ("model" in payload) return `model=${String(payload.model)}`;
    if ("prompt_cache_hit_tokens" in payload || "prompt_cache_miss_tokens" in payload) {
      return `cache hit=${String(payload.prompt_cache_hit_tokens ?? 0)} miss=${String(payload.prompt_cache_miss_tokens ?? 0)}`;
    }
    return event.content;
  }

  if (!logs.length) {
    return <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4 text-sm text-[var(--muted)]">还没有 runtime hook 或错误日志。</div>;
  }

  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center gap-2 rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
        {[
          { id: "all", label: "全部" },
          { id: "hooks", label: "Hooks" },
          { id: "errors", label: "错误" },
        ].map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setFilter(item.id as typeof filter)}
            className={`rounded-full px-3 py-1.5 text-sm ${
              filter === item.id
                ? "bg-[var(--active)] text-[var(--text)]"
                : "bg-black/10 text-[var(--muted)] hover:text-[var(--text)]"
            }`}
          >
            {item.label}
          </button>
        ))}
        <div className="ml-auto flex h-9 items-center gap-2 rounded-md border border-[var(--border)] bg-black/10 px-3 text-sm text-[var(--muted)]">
          <Search size={14} />
          <input
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="搜索日志"
            className="w-32 bg-transparent outline-none placeholder:text-[var(--subtle)]"
          />
        </div>
      </div>
      {logs.map((event) => (
        <section key={event.id} className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 flex items-center justify-between gap-2 text-sm">
            <span className="font-medium">{hookLabel(event)}</span>
            <span className="text-xs text-[var(--muted)]">#{event.sequence}</span>
          </div>
          {summary(event) ? <p className="mb-3 text-sm leading-6 text-[var(--muted)]">{summary(event)}</p> : null}
          <JsonPayloadViewer value={event.payload} title="Raw Payload" />
        </section>
      ))}
    </div>
  );
}
