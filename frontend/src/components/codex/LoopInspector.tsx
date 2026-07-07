import { CheckCircle2, Circle, Loader2 } from "lucide-react";

import type { AgentEvent, AgentRun } from "../../types/chat";

interface LoopInspectorProps {
  run?: AgentRun | null;
  events: AgentEvent[];
}

const stages = [
  { id: "input", label: "接收用户输入", kinds: ["user_message"] },
  {
    id: "context",
    label: "构建上下文",
    hook: ["context", "memory"],
    kinds: ["memory_context_loaded", "context_snipped", "context_microcompacted", "context_compacted", "post_compact_cleanup", "context_report_generated"],
  },
  { id: "planner", label: "调用 Planner / 模型", hook: ["model_before", "model_after"] },
  { id: "policy", label: "安全策略检查", hook: ["tool_before"], kinds: ["approval_request"] },
  { id: "tool", label: "执行工具", kinds: ["tool_call"] },
  { id: "observation", label: "工具结果回灌", kinds: ["tool_result"] },
  { id: "decision", label: "再次决策", kinds: ["plan", "assistant_message"] },
  { id: "done", label: "完成 / 等待审批 / 失败", kinds: ["approval_request", "error", "run_cancelled"] },
];

function hitStage(event: AgentEvent, stage: (typeof stages)[number]) {
  if (stage.kinds?.includes(event.kind)) return true;
  if (event.kind === "runtime_hook") {
    const hook = String(event.payload.hook ?? "");
    return stage.hook?.some((item) => hook.includes(item));
  }
  return false;
}

export function LoopInspector({ run, events }: LoopInspectorProps) {
  const lastEvent = events[events.length - 1];
  let activeIndex = 0;
  for (let index = stages.length - 1; index >= 0; index -= 1) {
    if (lastEvent && hitStage(lastEvent, stages[index])) {
      activeIndex = index;
      break;
    }
  }

  return (
    <div className="space-y-2">
      {stages.map((stage, index) => {
        const seen = events.some((event) => hitStage(event, stage));
        const active = run?.status === "running" && index === activeIndex;
        return (
          <div key={stage.id} className={`flex items-center gap-3 rounded-lg border px-3 py-2 text-sm ${active ? "border-sky-400/30 bg-sky-400/10" : "border-[var(--border)] bg-[var(--card-bg)]"}`}>
            {active ? (
              <Loader2 size={15} className="animate-spin text-sky-200" />
            ) : seen ? (
              <CheckCircle2 size={15} className="text-emerald-300" />
            ) : (
              <Circle size={15} className="text-[var(--subtle)]" />
            )}
            <span className={seen || active ? "text-[var(--text)]" : "text-[var(--muted)]"}>{stage.label}</span>
          </div>
        );
      })}
    </div>
  );
}
