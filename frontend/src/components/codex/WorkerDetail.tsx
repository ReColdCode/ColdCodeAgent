import type { AgentEvent } from "../../types/chat";
import type { WorkerSummary } from "../../types/worker";
import { JsonPayloadViewer } from "./JsonPayloadViewer";

interface WorkerDetailProps {
  worker?: WorkerSummary | null;
  events: AgentEvent[];
}

export function WorkerDetail({ worker, events }: WorkerDetailProps) {
  if (!worker) {
    return <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4 text-sm text-[var(--muted)]">选择一个 worker 查看详情。</div>;
  }

  const workerEvents = events.filter((event) => {
    const taskId = event.payload.subagent_task_id || event.payload.task_id || event.payload.worker_task_id || event.payload.worker_id || event.payload.id;
    return taskId === worker.id;
  });

  return (
    <section className="space-y-3">
      <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4">
        <h3 className="text-sm font-semibold">{worker.name}</h3>
        {worker.description ? <p className="mt-2 text-sm leading-6 text-[var(--muted)]">{worker.description}</p> : null}
        <div className="mt-3 grid grid-cols-2 gap-2 text-xs text-[var(--muted)]">
          <div>类型：{worker.agentType || "-"}</div>
          <div>阶段：{worker.stage || "-"}</div>
          <div>子 Run：{worker.childRunId || "-"}</div>
          <div>父 Run：{worker.parentRunId || "-"}</div>
          <div>并发：{worker.concurrency || "-"}</div>
          <div>失败策略：{worker.failurePolicy || "-"}</div>
          <div>心跳：{worker.lastHeartbeat || "-"}</div>
        </div>
        {worker.stageHistory.length ? (
          <div className="mt-3 flex flex-wrap gap-2">
            {worker.stageHistory.map((stage) => (
              <span key={stage} className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">
                {stage}
              </span>
            ))}
          </div>
        ) : null}
      </div>
      {worker.aggregateSummary ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3 text-sm leading-6 text-[var(--text)]">
          {worker.aggregateSummary}
        </div>
      ) : null}
      {worker.scope.length || worker.allowedTools.length || worker.successCriteria.length || worker.expectedOutput ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-sm font-semibold">任务规格</div>
          {worker.scope.length ? (
            <div className="mb-2">
              <div className="mb-1 text-xs text-[var(--subtle)]">范围</div>
              <div className="flex flex-wrap gap-1">
                {worker.scope.map((item) => (
                  <span key={item} className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">
                    {item}
                  </span>
                ))}
              </div>
            </div>
          ) : null}
          {worker.allowedTools.length ? (
            <div className="mb-2">
              <div className="mb-1 text-xs text-[var(--subtle)]">允许工具</div>
              <div className="flex flex-wrap gap-1">
                {worker.allowedTools.map((tool) => (
                  <span key={tool} className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">
                    {tool}
                  </span>
                ))}
              </div>
            </div>
          ) : null}
          {worker.expectedOutput ? (
            <div className="mb-2 text-sm leading-6 text-[var(--text)]">
              <span className="text-xs text-[var(--subtle)]">输出：</span>
              {worker.expectedOutput}
            </div>
          ) : null}
          {worker.successCriteria.length ? (
            <ul className="space-y-1 text-sm leading-6 text-[var(--text)]">
              {worker.successCriteria.map((item) => (
                <li key={item}>- {item}</li>
              ))}
            </ul>
          ) : null}
        </div>
      ) : null}
      {worker.prompt ? <JsonPayloadViewer value={{ prompt: worker.prompt }} title="Worker Prompt" defaultOpen /> : null}
      {worker.result ? (
        <pre className="max-h-56 overflow-auto rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3 text-sm leading-6 text-[var(--text)]">
          {worker.result}
        </pre>
      ) : null}
      {worker.resultPreview ? (
        <pre className="max-h-56 overflow-auto rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3 text-sm leading-6 text-[var(--text)]">
          {worker.resultPreview}
        </pre>
      ) : null}
      {worker.outputPath || worker.outputArtifactPath ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3 text-sm text-[var(--muted)]">
          输出文件：{worker.outputPath || worker.outputArtifactPath}
        </div>
      ) : null}
      {worker.workerResult ? <JsonPayloadViewer value={worker.workerResult} title="Worker Result" defaultOpen /> : null}
      {worker.error ? <div className="rounded-lg border border-rose-500/25 bg-rose-500/10 p-3 text-sm text-rose-200">{worker.error}</div> : null}
      {worker.progressEvents.length ? (
        <JsonPayloadViewer value={worker.progressEvents} title="Progress Timeline" />
      ) : null}
      <JsonPayloadViewer value={workerEvents.map((event) => ({ kind: event.kind, content: event.content, payload: event.payload }))} title="Worker Events" />
    </section>
  );
}
