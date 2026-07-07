import type { AgentEvent, AgentRun } from "../../types/chat";
import type { SessionEvent } from "../../types/event";
import { useMemo, useState } from "react";
import { AgentEventCard, type TimelineItem } from "./AgentEventCard";

interface AgentTimelineProps {
  messages: SessionEvent[];
  agentEvents: AgentEvent[];
  agentRun?: AgentRun | null;
  isResolvingApproval?: boolean;
  onResolveApproval?: (runId: string, approved: boolean) => Promise<unknown> | void;
}

function toTime(value: string) {
  const time = new Date(value).getTime();
  return Number.isNaN(time) ? 0 : time;
}

function eventTimestamp(event: AgentEvent) {
  return event.created_at;
}

export function AgentTimeline({
  messages,
  agentEvents,
  agentRun,
  isResolvingApproval = false,
  onResolveApproval,
}: AgentTimelineProps) {
  const [filter, setFilter] = useState<"all" | "tools" | "approval" | "workers" | "errors">("all");
  const timelineEvents = useMemo(
    () =>
      agentEvents.filter((event) => {
        if (event.kind === "user_message" || event.kind === "assistant_message") return false;
        if (filter === "tools") return event.kind === "tool_call" || event.kind === "tool_result";
        if (filter === "approval") return event.kind === "approval_request" || event.kind === "approval_resolved";
        if (filter === "workers") {
          return (
            event.kind.startsWith("subagent_") ||
            event.kind.startsWith("coordinator_") ||
            event.kind.startsWith("team_") ||
            event.kind.startsWith("worker_")
          );
        }
        if (filter === "errors") return event.kind === "error" || event.kind === "run_cancelled";
        return true;
      }),
    [agentEvents, filter],
  );
  const items: TimelineItem[] = [
    ...messages.map((message) => ({
      source: "message" as const,
      id: `message-${message.id}`,
      timestamp: message.timestamp,
      message,
    })),
    ...timelineEvents.map((event) => ({
      source: "event" as const,
      id: `event-${event.id}`,
      timestamp: eventTimestamp(event),
      event,
    })),
  ].sort((a, b) => toTime(a.timestamp) - toTime(b.timestamp));

  return (
    <div className="mx-auto max-w-[920px] space-y-4">
      <div className="flex flex-wrap gap-2">
        {[
          { id: "all", label: "全部" },
          { id: "tools", label: "工具" },
          { id: "approval", label: "审批" },
          { id: "workers", label: "Workers" },
          { id: "errors", label: "错误" },
        ].map((item) => (
          <button
            key={item.id}
            type="button"
            onClick={() => setFilter(item.id as typeof filter)}
            className={`rounded-full px-3 py-1.5 text-sm ${
              filter === item.id
                ? "bg-[var(--active)] text-[var(--text)]"
                : "bg-[var(--card-bg)] text-[var(--muted)] hover:text-[var(--text)]"
            }`}
          >
            {item.label}
          </button>
        ))}
      </div>
      {items.map((item, index) => {
        const nextEvent = items.slice(index + 1).find((next): next is Extract<TimelineItem, { source: "event" }> => next.source === "event")?.event;
        return (
          <AgentEventCard
            key={item.id}
            item={item}
            nextAgentEvent={nextEvent}
            agentRun={agentRun}
            isResolvingApproval={isResolvingApproval}
            onResolveApproval={onResolveApproval}
          />
        );
      })}
      {!items.length ? <div className="text-sm text-[var(--muted)]">这个会话还没有事件。</div> : null}
    </div>
  );
}
