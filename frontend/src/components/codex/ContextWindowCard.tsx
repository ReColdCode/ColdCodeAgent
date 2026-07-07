import { useEffect, useMemo, useRef, useState } from "react";

import type { AgentEvent, AgentRun } from "../../types/chat";

interface ContextWindowCardProps {
  events: AgentEvent[];
  run?: AgentRun | null;
}

type ContextWindowFields = Record<string, unknown> & {
  effective_context_window?: unknown;
  current_used_tokens?: unknown;
  remaining_tokens?: unknown;
  remaining_until_auto_compact?: unknown;
  total_context_budget?: unknown;
  reserved_output_tokens?: unknown;
  auto_compact_threshold?: unknown;
  current_usage_basis?: unknown;
  context_sections?: unknown;
  used_before_compaction?: unknown;
  used_after_compaction?: unknown;
};

type DragPosition = {
  x: number;
  y: number;
};

function asString(value: unknown) {
  return typeof value === "string" ? value : "";
}

function asNumber(value: unknown) {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

function contextWindowPayload(payload: Record<string, unknown>) {
  return {
    effective_context_window: payload.effective_context_window,
    current_used_tokens: payload.current_used_tokens,
    remaining_tokens: payload.remaining_tokens,
    remaining_until_auto_compact: payload.remaining_until_auto_compact,
    total_context_budget: payload.total_context_budget,
    reserved_output_tokens: payload.reserved_output_tokens,
    auto_compact_threshold: payload.auto_compact_threshold,
    current_usage_basis: payload.current_usage_basis,
    context_sections: payload.context_sections,
    used_before_compaction: payload.used_before_compaction,
    used_after_compaction: payload.used_after_compaction,
  } as ContextWindowFields;
}

function latestHook(events: AgentEvent[], hookName: string) {
  return [...events]
    .reverse()
    .find((event) => event.kind === "runtime_hook" && asString(event.payload.hook) === hookName);
}

function latestEvent(events: AgentEvent[], kind: string) {
  return [...events].reverse().find((event) => event.kind === kind);
}

function latestContextPipelineEvent(events: AgentEvent[]) {
  const kinds = new Set(["context_report_generated", "post_compact_cleanup", "context_compacted", "context_microcompacted", "context_snipped"]);
  return [...events].reverse().find((event) => kinds.has(event.kind));
}

function formatCompactNumber(value: number | null) {
  if (value === null) return "未知";
  if (value >= 1000) return `${(value / 1000).toFixed(1)}K`;
  return `${value}`;
}

function computeContextState(events: AgentEvent[]) {
  const modelBefore = latestHook(events, "model_before");
  const compactBefore = latestHook(events, "context_compact_before");
  const compactAfter = latestHook(events, "context_compact_after");
  const compactEvent = latestEvent(events, "context_compacted");
  const pipelineEvent = latestContextPipelineEvent(events);
  const contextWindow: ContextWindowFields =
    (modelBefore ? contextWindowPayload(modelBefore.payload) : undefined) ??
    (pipelineEvent ? contextWindowPayload(pipelineEvent.payload) : undefined) ??
    (compactEvent ? contextWindowPayload(compactEvent.payload) : undefined) ??
    {};

  const capacity =
    asNumber(contextWindow.effective_context_window) ??
    asNumber(compactBefore?.payload.effective_context_window);
  const used =
    asNumber(contextWindow.current_used_tokens) ??
    asNumber(modelBefore?.payload.context_token_estimate) ??
    asNumber(compactAfter?.payload.token_estimate) ??
    asNumber(compactEvent?.payload.token_estimate);
  const remaining = capacity !== null && used !== null ? Math.max(0, capacity - used) : null;
  const percentLeft = capacity !== null && remaining !== null ? Math.max(0, Math.min(100, (remaining / capacity) * 100)) : null;
  const percentUsed = capacity !== null && used !== null ? Math.max(0, Math.min(100, (used / capacity) * 100)) : null;

  return {
    capacity,
    used,
    remaining,
    percentLeft,
    percentUsed,
    hasContextSnapshot: capacity !== null && used !== null,
  };
}

export function ContextWindowCard({ events, run }: ContextWindowCardProps) {
  const cardRef = useRef<HTMLDivElement | null>(null);
  const dragStateRef = useRef<{
    pointerId: number;
    offsetX: number;
    offsetY: number;
  } | null>(null);
  const [position, setPosition] = useState<DragPosition | null>(null);
  const context = useMemo(() => computeContextState(events), [events]);

  useEffect(() => {
    if (position !== null) return;
    const width = 320;
    const height = 98;
    const nextX = Math.max(12, window.innerWidth - width - 24);
    const nextY = Math.max(12, window.innerHeight - height - 24);
    setPosition({ x: nextX, y: nextY });
  }, [position]);

  useEffect(() => {
    function handleResize() {
      setPosition((current) => {
        if (!current || !cardRef.current) return current;
        const rect = cardRef.current.getBoundingClientRect();
        const maxX = Math.max(12, window.innerWidth - rect.width - 12);
        const maxY = Math.max(12, window.innerHeight - rect.height - 12);
        return {
          x: Math.min(Math.max(current.x, 12), maxX),
          y: Math.min(Math.max(current.y, 12), maxY),
        };
      });
    }

    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, []);

  if (!run && !events.length) return null;
  if (!context.hasContextSnapshot) return null;
  if (position === null) return null;

  function handlePointerDown(event: React.PointerEvent<HTMLDivElement>) {
    if (!cardRef.current) return;
    const rect = cardRef.current.getBoundingClientRect();
    dragStateRef.current = {
      pointerId: event.pointerId,
      offsetX: event.clientX - rect.left,
      offsetY: event.clientY - rect.top,
    };
    cardRef.current.setPointerCapture(event.pointerId);
  }

  function handlePointerMove(event: React.PointerEvent<HTMLDivElement>) {
    if (!dragStateRef.current || !cardRef.current) return;
    if (dragStateRef.current.pointerId !== event.pointerId) return;
    const rect = cardRef.current.getBoundingClientRect();
    const maxX = Math.max(12, window.innerWidth - rect.width - 12);
    const maxY = Math.max(12, window.innerHeight - rect.height - 12);
    setPosition({
      x: Math.min(Math.max(event.clientX - dragStateRef.current.offsetX, 12), maxX),
      y: Math.min(Math.max(event.clientY - dragStateRef.current.offsetY, 12), maxY),
    });
  }

  function handlePointerUp(event: React.PointerEvent<HTMLDivElement>) {
    if (!cardRef.current) return;
    if (dragStateRef.current?.pointerId === event.pointerId) {
      dragStateRef.current = null;
      cardRef.current.releasePointerCapture(event.pointerId);
    }
  }

  const leftText = context.percentLeft !== null ? `${context.percentLeft.toFixed(1)}%` : "--";
  const ratioText = `${formatCompactNumber(context.used)} / ${formatCompactNumber(context.capacity)}`;
  const progressWidth = context.percentUsed ?? 0;

  return (
    <div
      ref={cardRef}
      className="fixed z-20 w-[320px] max-w-[calc(100vw-24px)] cursor-grab rounded-2xl border border-white/10 bg-[color:rgba(30,34,42,0.92)] px-4 py-3 text-white shadow-2xl backdrop-blur-md active:cursor-grabbing"
      style={{ left: position.x, top: position.y }}
      onPointerDown={handlePointerDown}
      onPointerMove={handlePointerMove}
      onPointerUp={handlePointerUp}
      onPointerCancel={handlePointerUp}
      role="status"
      aria-label="上下文窗口容量"
      title="上下文窗口容量"
    >
      <div className="min-w-0">
        <div className="text-[13px] font-medium tracking-[0.01em] text-white/90">上下文窗口剩余 {leftText}</div>
        <div className="mt-1 text-lg font-semibold leading-none text-white">{ratioText}</div>
      </div>

      <div className="mt-3 h-3 overflow-hidden rounded-full bg-white/10">
        <div
          className="h-full rounded-full bg-[linear-gradient(90deg,#0ea5e9_0%,#14b8a6_55%,#22c55e_100%)] transition-all duration-300"
          style={{ width: `${progressWidth}%` }}
        />
      </div>
    </div>
  );
}
