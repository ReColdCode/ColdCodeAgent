import { CircleAlert, Copy } from "lucide-react";

import type { AgentEvent } from "../../types/chat";
import { JsonPayloadViewer } from "./JsonPayloadViewer";

interface ErrorCardProps {
  event: AgentEvent;
}

function payloadText(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return typeof value === "string" ? value : "";
}

export function ErrorCard({ event }: ErrorCardProps) {
  const errorType = payloadText(event.payload, "error_type") || payloadText(event.payload, "type") || "运行错误";
  const toolName = payloadText(event.payload, "tool_name") || payloadText(event.payload, "requested_tool_name");

  return (
    <article className="rounded-lg border border-rose-500/30 bg-rose-500/10 p-4">
      <div className="mb-3 flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <CircleAlert size={18} className="text-rose-300" />
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold text-rose-100">{errorType}</div>
            <div className="text-xs text-[var(--muted)]">{toolName ? `相关工具：${toolName}` : `Run：${event.run_id}`}</div>
          </div>
        </div>
        <button
          type="button"
          title="复制错误信息"
          aria-label="复制错误信息"
          className="icon-soft h-7 w-7"
          onClick={() => void navigator.clipboard?.writeText(event.content || JSON.stringify(event.payload))}
        >
          <Copy size={13} />
        </button>
      </div>
      <p className="whitespace-pre-wrap text-sm leading-6 text-[var(--text)]">{event.content || "后端返回了错误事件。"}</p>
      <div className="mt-3">
        <JsonPayloadViewer value={event.payload} title="错误 Payload" />
      </div>
    </article>
  );
}
