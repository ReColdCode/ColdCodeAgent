import { Minus, Terminal } from "lucide-react";

import type { AgentEvent, AgentRun } from "../../types/chat";
import { useUiStore } from "../../store/uiStore";

interface TerminalDrawerProps {
  events?: AgentEvent[];
  run?: AgentRun | null;
}

function text(payload: Record<string, unknown>, key: string) {
  const value = payload[key];
  return typeof value === "string" ? value : "";
}

export function TerminalDrawer({ events = [], run }: TerminalDrawerProps) {
  const open = useUiStore((state) => state.terminalOpen);
  const setOpen = useUiStore((state) => state.setTerminalOpen);
  if (!open) return null;

  const shellEvents = events.filter((event) => {
    const name = text(event.payload, "tool_name") || text(event.payload, "requested_tool_name");
    return event.kind === "tool_call" || event.kind === "tool_result"
      ? /shell|bash|powershell|command/i.test(name)
      : false;
  });

  return (
    <section className="fixed bottom-[92px] left-[420px] right-8 z-30 overflow-hidden rounded-2xl border border-[var(--border)] bg-black/90 shadow-2xl">
      <div className="flex h-10 items-center justify-between border-b border-white/10 px-4 text-sm text-slate-300">
        <div className="flex items-center gap-2">
          <Terminal size={16} />
          终端 {run ? `· ${run.status}` : ""}
        </div>
        <button className="icon-soft" type="button" title="最小化终端" aria-label="最小化终端" onClick={() => setOpen(false)}>
          <Minus size={17} />
        </button>
      </div>
      <div className="max-h-72 overflow-auto p-4 font-mono text-xs leading-6 text-emerald-200">
        {shellEvents.length ? (
          shellEvents.map((event) => {
            const name = text(event.payload, "tool_name") || text(event.payload, "requested_tool_name") || "shell";
            const input = event.payload.tool_input;
            const command =
              input && typeof input === "object" && !Array.isArray(input)
                ? text(input as Record<string, unknown>, "command") || text(input as Record<string, unknown>, "script")
                : "";
            return (
              <div key={event.id} className="mb-4 last:mb-0">
                <div className="text-slate-400">
                  [{event.kind}] {name}
                </div>
                {command ? <div>$ {command}</div> : null}
                {event.content ? <pre className="mt-1 whitespace-pre-wrap text-emerald-200">{event.content}</pre> : null}
              </div>
            );
          })
        ) : (
          <pre>
            当前没有 shell 工具轨迹。
            {"\n"}
            后续真实 shell streaming 接入后，这里会显示逐步输出。
          </pre>
        )}
      </div>
    </section>
  );
}
