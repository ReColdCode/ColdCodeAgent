import { CheckCircle2, Circle, Loader2, ListChecks } from "lucide-react";

import type { AgentEvent } from "../../types/chat";
import { JsonPayloadViewer } from "./JsonPayloadViewer";

interface PlanCardProps {
  event: AgentEvent;
}

function asArray(value: unknown): unknown[] {
  return Array.isArray(value) ? value : [];
}

function getStepText(value: unknown) {
  if (typeof value === "string") return value;
  if (value && typeof value === "object") {
    const item = value as Record<string, unknown>;
    return String(item.text ?? item.title ?? item.step ?? item.content ?? "");
  }
  return "";
}

function getStepStatus(value: unknown) {
  if (value && typeof value === "object") {
    const item = value as Record<string, unknown>;
    return String(item.status ?? item.state ?? "");
  }
  return "";
}

function StepIcon({ status }: { status: string }) {
  if (["completed", "done", "success"].includes(status)) return <CheckCircle2 size={15} className="text-emerald-300" />;
  if (["running", "in_progress"].includes(status)) return <Loader2 size={15} className="animate-spin text-sky-300" />;
  return <Circle size={15} className="text-[var(--subtle)]" />;
}

export function PlanCard({ event }: PlanCardProps) {
  const steps = asArray(event.payload.steps ?? event.payload.plan ?? event.payload.items);

  return (
    <article className="rounded-lg border border-sky-400/20 bg-sky-400/5 p-4">
      <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-sky-100">
        <ListChecks size={17} />
        Agent 计划
      </div>
      {event.content ? <p className="mb-3 whitespace-pre-wrap text-sm leading-6 text-[var(--text)]">{event.content}</p> : null}
      {steps.length ? (
        <div className="space-y-2">
          {steps.map((step, index) => {
            const status = getStepStatus(step);
            return (
              <div key={index} className="flex items-start gap-2 rounded-md bg-black/10 px-3 py-2 text-sm">
                <StepIcon status={status} />
                <span className="min-w-0 flex-1 text-[var(--text)]">{getStepText(step) || `步骤 ${index + 1}`}</span>
                {status ? <span className="text-xs text-[var(--muted)]">{status}</span> : null}
              </div>
            );
          })}
        </div>
      ) : null}
      <div className="mt-3">
        <JsonPayloadViewer value={event.payload} title="计划 Payload" />
      </div>
    </article>
  );
}
