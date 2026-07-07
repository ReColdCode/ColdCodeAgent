import { CheckCircle2, XCircle } from "lucide-react";

import type { AgentEvent } from "../../types/chat";
import { JsonPayloadViewer } from "./JsonPayloadViewer";

interface ApprovalResolvedCardProps {
  event: AgentEvent;
}

function payloadText(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return typeof value === "string" ? value : "";
}

export function ApprovalResolvedCard({ event }: ApprovalResolvedCardProps) {
  const approved = event.payload.approved === true || payloadText(event.payload, "decision") === "approve";
  const toolName = payloadText(event.payload, "tool_name") || payloadText(event.payload, "requested_tool_name") || "tool";

  return (
    <article
      className={`rounded-lg border p-4 ${
        approved ? "border-emerald-500/20 bg-emerald-500/5" : "border-rose-500/25 bg-rose-500/5"
      }`}
    >
      <div className="mb-3 flex items-center gap-2 text-sm font-semibold">
        {approved ? <CheckCircle2 size={17} className="text-emerald-300" /> : <XCircle size={17} className="text-rose-300" />}
        <span>{approved ? "审批已批准" : "审批已拒绝"}</span>
      </div>
      <p className="text-sm leading-6 text-[var(--muted)]">
        {approved ? `${toolName} 已通过审批，后续写入或执行可以继续。` : `${toolName} 已被拒绝，未执行对应写入或高风险操作。`}
      </p>
      {event.content ? <p className="mt-2 text-sm leading-6 text-[var(--text)]">{event.content}</p> : null}
      <div className="mt-3">
        <JsonPayloadViewer value={event.payload} title="审批结果 Payload" />
      </div>
    </article>
  );
}
