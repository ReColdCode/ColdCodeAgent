import { useMemo, useState } from "react";

import type { AgentEvent, AgentRun } from "../../types/chat";
import type { DiffReview } from "../../types/diff";
import { CoordinatorEventCard } from "./CoordinatorEventCard";
import { DiffReviewCard } from "./DiffReviewCard";
import { LoopInspector } from "./LoopInspector";
import { ContextPanel } from "./ContextPanel";
import { RunDetailsPanel } from "./RunDetailsPanel";
import { RuntimeLogPanel } from "./RuntimeLogPanel";
import { WorkerPanel } from "./WorkerPanel";

interface RunInspectorPanelProps {
  run?: AgentRun | null;
  events: AgentEvent[];
}

type InspectorTab = "details" | "workers" | "diff" | "context" | "logs";

const tabs: { id: InspectorTab; label: string }[] = [
  { id: "details", label: "详情" },
  { id: "workers", label: "Workers" },
  { id: "diff", label: "Diff" },
  { id: "context", label: "Context" },
  { id: "logs", label: "Logs" },
];

function objectValue(value: unknown) {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : null;
}

export function RunInspectorPanel({ run, events }: RunInspectorPanelProps) {
  const [tab, setTab] = useState<InspectorTab>("details");
  const [selectedDiffId, setSelectedDiffId] = useState<string | null>(null);
  const coordinatorEvents = useMemo(
    () =>
      events.filter((event) =>
        ["coordinator_phase_plan", "coordinator_phase_blocked", "coordinator_dispatch", "coordinator_synthesis", "subagent_aggregate"].includes(event.kind) ||
        event.kind.startsWith("team_") ||
        event.kind.startsWith("worker_"),
      ),
    [events],
  );
  const diffs = useMemo(
    () =>
      events.flatMap((event) => {
        const diffReview = objectValue(event.payload.diff_review);
        const directDiff = typeof event.payload.diff === "string" ? event.payload.diff : "";
        if (diffReview && (diffReview.available === true || diffReview.diff)) {
          return [{ id: event.id, event, diffReview: { ...diffReview, available: true } as DiffReview }];
        }
        if (directDiff) {
          return [{
            id: event.id,
            event,
            diffReview: { available: true, diff: directDiff, path: String(event.payload.path ?? "") } as DiffReview,
          }];
        }
        return [];
      }),
    [events],
  );
  const selectedDiff = diffs.find((item) => item.id === (selectedDiffId ?? diffs[0]?.id)) ?? diffs[0] ?? null;

  return (
    <aside className="hidden w-[360px] shrink-0 border-l border-[var(--border)] bg-[var(--canvas-bg)] xl:flex xl:flex-col">
      <div className="border-b border-[var(--border)] p-3">
        <div className="mb-3">
          <div className="text-sm font-semibold">Agent 观察器</div>
          <div className="mt-1 text-xs text-[var(--muted)]">Run、Worker、Diff、上下文和调试日志</div>
        </div>
        <div className="grid grid-cols-5 gap-1 rounded-lg bg-[var(--card-bg)] p-1">
          {tabs.map((item) => (
            <button
              key={item.id}
              type="button"
              className={`rounded-md px-2 py-1.5 text-xs ${tab === item.id ? "bg-[var(--active)] text-[var(--text)]" : "text-[var(--muted)] hover:text-[var(--text)]"}`}
              onClick={() => setTab(item.id)}
            >
              {item.label}
            </button>
          ))}
        </div>
      </div>
      <div className="min-h-0 flex-1 overflow-auto p-3">
        {tab === "details" ? (
          <div className="space-y-3">
            <RunDetailsPanel run={run} events={events} />
            <LoopInspector run={run} events={events} />
            {coordinatorEvents.length ? (
              <section className="space-y-3">
                <div className="px-1 text-xs uppercase tracking-[0.12em] text-[var(--subtle)]">Coordinator</div>
                {coordinatorEvents.slice(-2).map((event) => (
                  <CoordinatorEventCard key={event.id} event={event} />
                ))}
              </section>
            ) : null}
          </div>
        ) : null}
        {tab === "workers" ? <WorkerPanel events={events} /> : null}
        {tab === "diff" ? (
          <div className="space-y-3">
            {diffs.length ? (
              <>
                <div className="grid gap-2">
                  {diffs.map(({ id, event, diffReview }) => {
                    const path = String(diffReview.relative_path ?? diffReview.path ?? `Diff #${event.sequence}`);
                    return (
                      <button
                        key={id}
                        type="button"
                        onClick={() => setSelectedDiffId(id)}
                        className={`rounded-lg border px-3 py-2 text-left ${
                          selectedDiff?.id === id
                            ? "border-[var(--accent)] bg-[var(--active)]"
                            : "border-[var(--border)] bg-[var(--card-bg)] hover:bg-[var(--hover)]"
                        }`}
                      >
                        <div className="truncate text-sm font-medium">{path}</div>
                        <div className="mt-1 text-xs text-[var(--muted)]">sequence #{event.sequence}</div>
                      </button>
                    );
                  })}
                </div>
                {selectedDiff ? (
                  <DiffReviewCard
                    diffReview={selectedDiff.diffReview}
                    title={`Diff #${selectedDiff.event.sequence}`}
                    maxHeightClass="max-h-[26rem]"
                  />
                ) : null}
              </>
            ) : (
              <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4 text-sm text-[var(--muted)]">当前 run 没有 diff。</div>
            )}
          </div>
        ) : null}
        {tab === "context" ? <ContextPanel events={events} /> : null}
        {tab === "logs" ? <RuntimeLogPanel events={events} /> : null}
      </div>
    </aside>
  );
}
