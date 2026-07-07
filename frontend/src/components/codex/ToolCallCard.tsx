import { CheckCircle2, CircleAlert, Code2, Edit3, FileSearch, GitBranch, Globe2, Plug, Terminal } from "lucide-react";

type ToolStatus = "pending" | "running" | "success" | "error";

interface ToolCallCardProps {
  toolName: string;
  input?: Record<string, unknown>;
  result?: string;
  status?: ToolStatus;
  error?: string | null;
  toolCallId?: string;
  permission?: string;
  readOnly?: boolean;
  modifiesWorkspace?: boolean;
}

function toolIcon(toolName: string) {
  const normalized = toolName.toLowerCase();
  if (normalized.includes("shell") || normalized.includes("powershell") || normalized.includes("bash")) return Terminal;
  if (normalized.includes("write") || normalized.includes("edit")) return Edit3;
  if (normalized.includes("grep") || normalized.includes("glob") || normalized.includes("read_file") || normalized.includes("file")) return FileSearch;
  if (normalized.includes("delegate") || normalized.includes("agent")) return GitBranch;
  if (normalized.includes("web") || normalized.includes("search")) return Globe2;
  if (normalized.includes("mcp")) return Plug;
  return Code2;
}

function statusText(status: ToolStatus) {
  const labels: Record<ToolStatus, string> = {
    pending: "Pending",
    running: "Running",
    success: "Done",
    error: "Error",
  };
  return labels[status];
}

function renderJson(value: Record<string, unknown>) {
  const text = JSON.stringify(value, null, 2);
  return text.length > 1200 ? `${text.slice(0, 1200)}\n...` : text;
}

export function ToolCallCard({
  toolName,
  input = {},
  result,
  status = "pending",
  error = null,
  toolCallId,
  permission,
  readOnly,
  modifiesWorkspace,
}: ToolCallCardProps) {
  const Icon = toolIcon(toolName);
  const isError = status === "error";

  return (
    <article className="rounded-lg border border-[var(--border)] bg-[var(--message-bg)] p-4">
      <div className="mb-3 flex items-center justify-between gap-3">
        <div className="flex min-w-0 items-center gap-2">
          <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-md bg-[var(--chip-bg)] text-[var(--muted)]">
            <Icon size={17} />
          </span>
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold">{toolName}</div>
            <div className="text-xs text-[var(--muted)]">{toolCallId || "Tool call"}</div>
          </div>
        </div>
        <span className="inline-flex shrink-0 items-center gap-1 rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">
          {isError ? <CircleAlert size={13} /> : <CheckCircle2 size={13} />}
          {statusText(status)}
        </span>
      </div>

      <div className="mb-3 flex flex-wrap gap-2 text-xs text-[var(--muted)]">
        {permission ? <span className="rounded bg-[var(--chip-bg)] px-2 py-1">权限：{permission}</span> : null}
        {readOnly !== undefined ? (
          <span className="rounded bg-[var(--chip-bg)] px-2 py-1">{readOnly ? "只读" : "可写"}</span>
        ) : null}
        {modifiesWorkspace !== undefined ? (
          <span className="rounded bg-[var(--chip-bg)] px-2 py-1">
            {modifiesWorkspace ? "会修改工作区" : "不修改工作区"}
          </span>
        ) : null}
      </div>

      {Object.keys(input).length ? (
        <pre className="max-h-40 overflow-auto rounded-md bg-black/20 p-3 text-xs leading-5 text-[var(--muted)]">
          {renderJson(input)}
        </pre>
      ) : null}

      {result ? (
        <pre className="mt-3 max-h-56 overflow-auto whitespace-pre-wrap rounded-md bg-black/20 p-3 text-sm leading-6 text-[var(--text)]">
          {result}
        </pre>
      ) : null}

      {error ? <div className="mt-3 text-sm text-rose-300">{error}</div> : null}
    </article>
  );
}
