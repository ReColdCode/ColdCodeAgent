import {
  BrainCircuit,
  CheckCircle2,
  ChevronDown,
  Clock3,
  Copy,
  FileCog,
  FileSearch,
  FolderGit2,
  GitBranchPlus,
  Layers3,
  MessageSquareText,
  UserRound,
  ScanSearch,
  ShieldAlert,
  Sparkles,
  Target,
  TriangleAlert,
  WandSparkles,
  Wrench,
} from "lucide-react";
import { useState } from "react";

import type { AgentEvent, AgentRun } from "../../types/chat";
import { formatClockTime, formatDateTime } from "../../utils/time";
import { ApprovalCard } from "./ApprovalCard";
import { DiffReviewCard } from "./DiffReviewCard";
import { JsonPayloadViewer } from "./JsonPayloadViewer";
import { RunStatusBadge } from "./RunStatusBadge";

interface RunReadableViewProps {
  messages: Array<{ id: string; type: string; title: string; content: string; timestamp: string }>;
  agentEvents: AgentEvent[];
  agentRun?: AgentRun | null;
  isResolvingApproval?: boolean;
  onResolveApproval?: (runId: string, approved: boolean) => Promise<unknown> | void;
}

type CotNodeTone = "neutral" | "success" | "warning" | "error";

type CotNode = {
  id: string;
  sequence: number;
  title: string;
  summary: string;
  detail?: string;
  timestamp: string;
  tone: CotNodeTone;
  Icon: typeof BrainCircuit;
  renderExpanded?: () => JSX.Element;
  step?: number | null;
  progressState?: string;
};

type LoopPhase = "prepare" | "intent" | "decide" | "plan" | "safety" | "tool" | "observe" | "reply" | "handoff" | "memory" | "error" | "other";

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
  context_rendered_messages?: unknown;
  used_before_compaction?: unknown;
  used_after_compaction?: unknown;
};

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function asString(value: unknown) {
  return typeof value === "string" ? value : "";
}

function asNumber(value: unknown) {
  return typeof value === "number" ? value : null;
}

function displayTitle(event: AgentEvent, fallback: string) {
  return asString(event.payload.display_title) || fallback;
}

function displaySummary(event: AgentEvent, fallback: string) {
  return asString(event.payload.display_summary) || asString(event.payload.status_text) || asString(event.payload.summary) || fallback;
}

function progressState(event: AgentEvent, fallback = "") {
  return asString(event.payload.progress_state) || fallback;
}

function toneFromProgress(state: string, fallback: CotNodeTone = "neutral"): CotNodeTone {
  if (state === "completed") return "success";
  if (state === "failed" || state === "error") return "error";
  if (state === "waiting_approval" || state === "blocked") return "warning";
  return fallback;
}

function progressLabel(state?: string) {
  const map: Record<string, string> = {
    pending: "等待中",
    running: "执行中",
    completed: "已完成",
    failed: "失败",
    error: "失败",
    waiting_approval: "待审批",
    blocked: "已暂停",
  };
  return state ? map[state] ?? state : "";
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
    context_rendered_messages: payload.context_rendered_messages,
    used_before_compaction: payload.used_before_compaction,
    used_after_compaction: payload.used_after_compaction,
  } as ContextWindowFields;
}

function summarizeText(value: string, max = 180) {
  const normalized = value.replace(/\s+/g, " ").trim();
  if (!normalized) return "";
  if (normalized.length <= max) return normalized;
  return `${normalized.slice(0, max).trim()}...`;
}

function firstMeaningfulLines(value: string, count = 3) {
  return value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean)
    .slice(0, count)
    .join("\n");
}

function parseNumberFromLine(text: string, pattern: RegExp) {
  const match = text.match(pattern);
  if (!match) return null;
  const raw = match[1]?.replace(/,/g, "");
  const value = Number(raw);
  return Number.isFinite(value) ? value : null;
}

function contextSectionTitle(value: string) {
  const map: Record<string, string> = {
    runtime_env: "运行环境",
    system_prompt: "系统提示与规则",
    instruction_rules: "项目/用户规则",
    memory_index: "MEMORY.md 长期记忆索引",
    auto_memory_files: "按需加载的长期记忆正文",
    session_memory: "当前会话记忆",
    session_summary: "会话摘要",
    handoff_context: "线程交接上下文",
    attachments: "附件",
    recent_messages: "最近消息",
    recent_tool_results: "最近工具结果",
    timeline_summary: "最近 Agent 事件",
    summary: "压缩摘要",
    compaction_summary: "压缩摘要",
    constraints: "约束与边界",
    decisions: "关键决策",
    artifacts: "关键产物",
    pending: "待处理事项",
    "Primary Request and Intent": "主要请求与意图",
    "Key Technical Concepts": "关键技术概念",
    "Files and Code Sections": "相关文件和代码片段",
    "Errors and Fixes": "错误与修复",
    "Problem Solving": "问题处理过程",
    "All User Messages": "用户消息摘要",
    "Pending Tasks": "待处理任务",
    "Current Work": "当前工作",
    "Optional Next Step": "建议下一步",
    "Key Timeline": "关键时间线",
  };
  return map[value] ?? value;
}

function contextPriorityLabel(value: string) {
  const map: Record<string, string> = {
    primary: "核心",
    supporting: "辅助",
    background: "背景",
  };
  return map[value] ?? value;
}

function contextAuthorityLabel(value: string) {
  const map: Record<string, string> = {
    current_task: "当前任务",
    user_instruction: "用户/项目指令",
    runtime_environment: "运行环境",
    tool_observation: "工具结果",
    user_input: "用户输入",
    summary: "压缩摘要",
    memory: "长期记忆",
    session_memory: "会话记忆",
    environment: "运行环境",
    instruction_memory: "指令文件",
    memory_index: "MEMORY.md",
    auto_memory_file: "记忆文件",
    working_context: "会话上下文",
    compacted_recent_context: "压缩后保留内容",
    compaction_summary: "压缩摘要",
  };
  return map[value] ?? value;
}

function contextFreshnessLabel(value: string) {
  const map: Record<string, string> = {
    current_run: "本次运行",
    current_session: "当前会话",
    historical: "历史长期信息",
  };
  return map[value] ?? value;
}

function contextSourceLabel(value: string) {
  return contextAuthorityLabel(value);
}

function renderedContextRecords(value: unknown) {
  return Array.isArray(value)
    ? value
        .map((item) => (item && typeof item === "object" && !Array.isArray(item) ? (item as Record<string, unknown>) : null))
        .filter((item): item is Record<string, unknown> => item !== null)
    : [];
}

function plannerRequestPayload(payload: Record<string, unknown>) {
  return asRecord(payload.planner_request) || asRecord(payload.model_request) || asRecord(payload.request);
}

function systemContextRecord(payload: Record<string, unknown>) {
  const request = plannerRequestPayload(payload);
  const system = asRecord(request.system) || asRecord(payload.system) || asRecord(payload.system_prompt);
  const directContent =
    asString(payload.system_prompt_content) ||
    asString(payload.system_prompt) ||
    asString(payload.system_message) ||
    asString(system.content) ||
    asString(system.prompt) ||
    asString(system.text);
  const summary = asString(system.summary) || asString(payload.system_prompt_summary);
  const tokenEstimate = asNumber(system.token_estimate) ?? asNumber(payload.system_prompt_tokens);
  const included = system.included === true || payload.system_prompt_included === true || Boolean(directContent || summary);
  return {
    included,
    content: directContent,
    summary,
    tokenEstimate,
    displayPolicy: asString(system.display_policy) || asString(payload.system_prompt_display_policy),
  };
}

function contextWindowSectionRecords(payload: Record<string, unknown>) {
  const request = plannerRequestPayload(payload);
  const contextWindow = asRecord(request.context_window) || asRecord(payload.context_window);
  const sections = renderedContextRecords(contextWindow.sections);
  if (sections.length) return sections;
  return renderedContextRecords(payload.context_rendered_messages);
}

function contextWindowTokenEstimate(payload: Record<string, unknown>) {
  const request = plannerRequestPayload(payload);
  const contextWindow = asRecord(request.context_window) || asRecord(payload.context_window);
  return asNumber(contextWindow.token_estimate);
}

function plannerToolsRecord(payload: Record<string, unknown>) {
  const request = plannerRequestPayload(payload);
  return asRecord(request.tools);
}

function plannerMemoryRecord(payload: Record<string, unknown>) {
  const request = plannerRequestPayload(payload);
  return asRecord(request.memory);
}

function plannerSkillsRecord(payload: Record<string, unknown>) {
  const request = plannerRequestPayload(payload);
  return asRecord(request.skills);
}

function renderModelTiming(payload: Record<string, unknown>) {
  const elapsed = asNumber(payload.model_elapsed_ms);
  const firstDelta = asNumber(payload.first_delta_elapsed_ms);
  const attempts = asNumber(payload.model_attempt_count);
  const retries = asNumber(payload.model_retry_count);
  const modelName = asString(payload.model_name);
  if (elapsed === null && firstDelta === null && attempts === null && retries === null && !modelName) return null;
  return (
    <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-[var(--muted)]">
      {modelName ? <span>模型：{modelName}</span> : null}
      {elapsed !== null ? <span>模型耗时：{elapsed.toLocaleString()} ms</span> : null}
      {firstDelta !== null ? <span>首个输出：{firstDelta.toLocaleString()} ms</span> : null}
      {attempts !== null ? <span>尝试：{attempts}</span> : null}
      {retries !== null ? <span>重试：{retries}</span> : null}
    </div>
  );
}

function compactLineList(items: string[]) {
  return items.filter(Boolean).map((item) => (
    <div key={item} className="rounded-md bg-black/10 px-2 py-1 text-xs leading-5 text-[var(--text)]">
      {item}
    </div>
  ));
}

function renderSystemContext(payload: Record<string, unknown>) {
  const system = systemContextRecord(payload);
  if (!system.included) {
    return (
      <details className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
        <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-medium text-[var(--text)]">系统规则 system</span>
          <span className="rounded bg-white/5 px-2 py-0.5 text-[11px] text-[var(--muted)]">后端未暴露</span>
        </summary>
        <p className="mt-2 text-xs leading-5 text-[var(--muted)]">
          system 通常属于模型上下文窗口的一部分，但当前事件没有返回 system 的正文、摘要或 token 信息，前端不会自行伪造。
        </p>
      </details>
    );
  }
  return (
    <details className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
      <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium text-[var(--text)]">系统规则 system</span>
        <span className="rounded bg-emerald-400/10 px-2 py-0.5 text-[11px] text-emerald-100">
          已进入{system.tokenEstimate !== null ? ` · ${system.tokenEstimate.toLocaleString()} tokens` : ""}
        </span>
      </summary>
      {system.displayPolicy ? <p className="mt-2 text-xs text-[var(--muted)]">展示策略：{system.displayPolicy}</p> : null}
      {system.content ? (
        <pre className="mt-3 max-h-56 overflow-auto whitespace-pre-wrap rounded-md bg-black/20 p-3 text-xs leading-5 text-[var(--text)]">
          {system.content}
        </pre>
      ) : (
        <div className="mt-3 rounded-md bg-black/20 p-3 text-xs leading-5 text-[var(--text)]">
          {system.summary || "后端确认 system 已注入，但未开放正文。"}
        </div>
      )}
    </details>
  );
}

function renderPlannerTools(payload: Record<string, unknown>) {
  const tools = plannerToolsRecord(payload);
  const items = renderedContextRecords(tools.items);
  if (!items.length && Object.keys(tools).length === 0) {
    return (
      <details className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
        <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-medium text-[var(--text)]">可用工具 tools</span>
          <span className="rounded bg-white/5 px-2 py-0.5 text-[11px] text-[var(--muted)]">后端未暴露</span>
        </summary>
      </details>
    );
  }
  const count = asNumber(tools.count) ?? items.length;
  const schemaLocation = asString(tools.schema_location);
  const embedsSchema = tools.system_prompt_embeds_full_schema === true;
  return (
    <details className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
      <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium text-[var(--text)]">可用工具 tools</span>
        <span className="rounded bg-sky-400/10 px-2 py-0.5 text-[11px] text-sky-100">{count} 个</span>
      </summary>
      <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-[var(--muted)]">
        {schemaLocation ? <span>schema 位置：{schemaLocation}</span> : null}
        <span>system 内完整工具 schema：{embedsSchema ? "是" : "否"}</span>
      </div>
      <div className="mt-3 grid gap-2 md:grid-cols-2">
        {items.slice(0, 12).map((item, index) => {
          const name = asString(item.name) || `tool_${index + 1}`;
          const permission = asString(item.permission) || asString(item.required_permission);
          const flags = [
            item.is_read_only === true ? "只读" : "",
            item.mutates_workspace === true ? "会改工作区" : "",
            item.is_destructive === true ? "高风险" : "",
          ].filter(Boolean);
          return (
            <div key={`${name}-${index}`} className="rounded-md border border-[var(--border)] bg-black/10 p-2">
              <div className="text-xs font-semibold text-[var(--text)]">{humanToolName(name)}</div>
              <div className="mt-1 text-[11px] text-[var(--muted)]">{name}{permission ? ` · ${permission}` : ""}</div>
              {flags.length ? <div className="mt-1 text-[11px] text-[var(--subtle)]">{flags.join(" / ")}</div> : null}
            </div>
          );
        })}
      </div>
      {items.length > 12 ? <div className="mt-2 text-xs text-[var(--muted)]">还有 {items.length - 12} 个工具未展开显示。</div> : null}
    </details>
  );
}

function renderPlannerMemory(payload: Record<string, unknown>) {
  const memory = plannerMemoryRecord(payload);
  if (Object.keys(memory).length === 0) {
    return (
      <details className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
        <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-medium text-[var(--text)]">记忆 memory</span>
          <span className="rounded bg-white/5 px-2 py-0.5 text-[11px] text-[var(--muted)]">后端未暴露</span>
        </summary>
      </details>
    );
  }
  const instruction = asRecord(memory.instruction_memory);
  const memoryPolicy = asRecord(memory.memory_policy);
  const autoIndex = asRecord(memory.auto_memory_index);
  const injected = asRecord(memory.injected_auto_memory_files);
  const sessionMemory = asRecord(memory.session_memory);
  const candidates = asStringList(memory.candidate_memory_files);
  const selectedMemoryFiles = asStringList(memory.selected_memory_files);
  const instructionCount = asNumber(instruction.count) ?? renderedContextRecords(instruction.sections).length;
  const injectedCount = asNumber(injected.count) ?? renderedContextRecords(injected.files).length;
  const lines = [
    `指令记忆：${instructionCount} 条`,
    `记忆策略：${Object.keys(memoryPolicy).length ? "已进入" : "未进入"}`,
    `最终进入主模型的 MEMORY.md 索引：${Object.keys(autoIndex).length ? "已进入" : "未进入"}`,
    `selector 选中的记忆文件：${selectedMemoryFiles.length} 个`,
    `最终进入主模型的按需记忆正文：${injectedCount} 个文件`,
    `准备阶段候选记忆文件：${candidates.length} 个`,
    `最终进入主模型的会话记忆：${Object.keys(sessionMemory).length ? "已进入" : "未进入"}`,
  ];
  return (
    <details className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
      <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium text-[var(--text)]">记忆 memory</span>
        <span className="rounded bg-violet-400/10 px-2 py-0.5 text-[11px] text-violet-100">分层展示</span>
      </summary>
      <div className="mt-3 grid gap-2 sm:grid-cols-2">{compactLineList(lines)}</div>
      <div className="mt-2 text-xs leading-5 text-[var(--muted)]">
        这里展示的是本次主模型调用最终拿到的记忆内容；准备阶段检查到“可用”的记忆，不一定会进入最终上下文窗口。
      </div>
      {autoIndex.source_path ? <div className="mt-2 text-xs text-[var(--muted)]">索引文件：{String(autoIndex.source_path)}</div> : null}
      {selectedMemoryFiles.length ? <div className="mt-2 text-xs text-[var(--muted)]">选中正文：{selectedMemoryFiles.slice(0, 4).join("、")}</div> : null}
      {candidates.length ? <div className="mt-2 text-xs text-[var(--muted)]">候选只表示可匹配，不等同于已注入正文：{candidates.slice(0, 4).join("、")}</div> : null}
    </details>
  );
}

function renderPlannerSkills(payload: Record<string, unknown>) {
  const skills = plannerSkillsRecord(payload);
  if (Object.keys(skills).length === 0) {
    return (
      <details className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
        <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
          <span className="text-sm font-medium text-[var(--text)]">能力包 skills</span>
          <span className="rounded bg-white/5 px-2 py-0.5 text-[11px] text-[var(--muted)]">后端未暴露</span>
        </summary>
      </details>
    );
  }
  const discovered = renderedContextRecords(skills.discovered_skill_tools);
  const loaded = renderedContextRecords(skills.loaded_skills);
  return (
    <details className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
      <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
        <span className="text-sm font-medium text-[var(--text)]">能力包 skills</span>
        <span className="rounded bg-amber-400/10 px-2 py-0.5 text-[11px] text-amber-100">
          发现 {discovered.length} / 已加载 {loaded.length}
        </span>
      </summary>
      <div className="mt-2 text-xs leading-5 text-[var(--muted)]">
        {asString(skills.discovery_policy) || "轻量发现"}；{asString(skills.content_policy) || "SKILL.md 全文只在工具调用后进入观察结果。"}
      </div>
      {discovered.length ? (
        <div className="mt-3 grid gap-2 md:grid-cols-2">
          {discovered.map((item, index) => (
            <div key={`${asString(item.name)}-${index}`} className="rounded-md border border-[var(--border)] bg-black/10 p-2">
              <div className="text-xs font-semibold text-[var(--text)]">{asString(item.name) || `skill_tool_${index + 1}`}</div>
              {asString(item.description) ? <div className="mt-1 text-[11px] text-[var(--muted)]">{summarizeText(asString(item.description), 160)}</div> : null}
            </div>
          ))}
        </div>
      ) : null}
    </details>
  );
}

function renderContextWindowSections(records: Record<string, unknown>[]) {
  if (!records.length) {
    return (
      <div className="rounded-lg border border-amber-400/20 bg-amber-400/5 px-3 py-2 text-xs leading-5 text-amber-100">
        后端没有返回上下文窗口明细，前端无法确认本轮真正送入模型的动态上下文块。
      </div>
    );
  }
  return (
    <div className="space-y-2">
      {records.map((record, index) => {
        const key = asString(record.key) || asString(record.source_type) || `context_${index + 1}`;
        const title = asString(record.title) || contextSectionTitle(key);
        const tokenEstimate = asNumber(record.token_estimate);
        const sourceType = asString(record.source_type);
        const itemCount = asNumber(record.item_count);
        const content = asString(record.content) || asString(record.preview) || asString(record.summary);
        const truncated = record.truncated === true;
        const originalChars = asNumber(record.original_chars);
        return (
          <details key={`${key}-${index}`} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
            <summary className="flex cursor-pointer list-none flex-wrap items-center justify-between gap-2">
              <span className="text-sm font-medium text-[var(--text)]">{title}</span>
              <span className="rounded bg-emerald-400/10 px-2 py-0.5 text-[11px] text-emerald-100">
                已进入{tokenEstimate !== null ? ` · ${tokenEstimate.toLocaleString()} tokens` : ""}
              </span>
            </summary>
            <div className="mt-2 flex flex-wrap gap-2 text-[11px] text-[var(--muted)]">
              <span>key: {key}</span>
              {sourceType ? <span>来源: {contextSourceLabel(sourceType)}</span> : null}
              {itemCount !== null ? <span>条目: {itemCount}</span> : null}
              {truncated ? <span>已截断{originalChars !== null ? ` · 原始 ${originalChars.toLocaleString()} 字符` : ""}</span> : null}
            </div>
            <pre className="mt-3 max-h-56 overflow-auto whitespace-pre-wrap rounded-md bg-black/20 p-3 text-xs leading-5 text-[var(--text)]">
              {content || "后端没有返回这个上下文块的正文。"}
            </pre>
          </details>
        );
      })}
    </div>
  );
}

function formatDuration(ms: number | null) {
  if (!ms || ms < 1000) return "不足 1 秒";
  const totalSeconds = Math.floor(ms / 1000);
  const minutes = Math.floor(totalSeconds / 60);
  const seconds = totalSeconds % 60;
  if (minutes < 1) return `${seconds} 秒`;
  const hours = Math.floor(minutes / 60);
  const restMinutes = minutes % 60;
  if (hours < 1) return `${minutes} 分 ${seconds} 秒`;
  return `${hours} 小时 ${restMinutes} 分`;
}

function estimateRunDuration(run?: AgentRun | null) {
  if (!run) return null;
  const start = Date.parse(run.created_at);
  const end = Date.parse(run.updated_at);
  if (Number.isNaN(start) || Number.isNaN(end)) return null;
  return Math.max(0, end - start);
}

function latestEvent(events: AgentEvent[], kind: string) {
  const matches = events.filter((event) => event.kind === kind);
  return matches.length ? matches[matches.length - 1] : null;
}

function eventStep(event: AgentEvent) {
  return asNumber(event.payload.step);
}

function assistantDeltaText(event: AgentEvent) {
  return asString(event.payload.delta) || event.content || "";
}

function assistantDeltaKey(event: AgentEvent, fallbackStep: number | null) {
  return `${event.run_id}:${eventStep(event) ?? fallbackStep ?? "no-step"}`;
}

function aggregateAssistantDeltaText(events: AgentEvent[]) {
  return events
    .sort((left, right) => left.sequence - right.sequence)
    .map(assistantDeltaText)
    .join("");
}

function findAssistantDeltaDraft(events: AgentEvent[], run?: AgentRun | null) {
  const runEvents = run ? events.filter((event) => event.run_id === run.id) : events;
  const hasFinalReply = runEvents.some((event) => event.kind === "assistant_message" && event.content.trim());
  if (hasFinalReply) return null;

  const deltas = runEvents.filter((event) => event.kind === "assistant_delta" && assistantDeltaText(event));
  if (!deltas.length) return null;

  const ordered = [...deltas].sort((left, right) => left.sequence - right.sequence);
  return {
    id: `assistant-draft-${run?.id ?? ordered[0]?.run_id ?? "run"}`,
    type: "agent_message",
    title: "Agent",
    content: aggregateAssistantDeltaText(ordered),
    timestamp: ordered[ordered.length - 1]?.created_at ?? ordered[0]?.created_at ?? "",
  };
}

function extractAssistantReply(events: AgentEvent[], messages: RunReadableViewProps["messages"]) {
  const eventReply = [...events].reverse().find((event) => event.kind === "assistant_message");
  if (eventReply) return eventReply.content;
  const deltaDraft = findAssistantDeltaDraft(events);
  if (deltaDraft?.content) return deltaDraft.content;
  const messageReply = [...messages].reverse().find((message) => message.type === "assistant_message");
  return messageReply?.content ?? "";
}

function extractPrompt(events: AgentEvent[], messages: RunReadableViewProps["messages"]) {
  const userEvent = [...events].reverse().find((event) => event.kind === "user_message");
  if (userEvent) return userEvent.content;
  const userMessage = [...messages].reverse().find((message) => message.type === "user_message");
  return userMessage?.content ?? "";
}

function eventToMessage(event: AgentEvent): RunReadableViewProps["messages"][number] | null {
  if (event.kind === "user_message") {
    return {
      id: `event-message-${event.id}`,
      type: "user_message",
      title: "你",
      content: event.content,
      timestamp: event.created_at,
    };
  }
  if (event.kind === "assistant_message") {
    return {
      id: `event-message-${event.id}`,
      type: "agent_message",
      title: "Agent",
      content: event.content,
      timestamp: event.created_at,
    };
  }
  return null;
}

function buildConversationMessages(
  messages: RunReadableViewProps["messages"],
  events: AgentEvent[],
  run?: AgentRun | null,
) {
  const merged = [...messages];
  const runEvents = run ? events.filter((event) => event.run_id === run.id) : events;

  for (const event of runEvents) {
    const message = eventToMessage(event);
    if (!message?.content.trim()) continue;
    const alreadyVisible = merged.some(
      (item) =>
        item.content.trim() === message.content.trim() &&
        (item.type === message.type ||
          (message.type === "agent_message" && (item.type === "agent_message" || item.type === "assistant_message"))),
    );
    if (!alreadyVisible) merged.push(message);
  }

  const deltaDraft = findAssistantDeltaDraft(events, run);
  if (deltaDraft?.content.trim()) {
    const hasAssistantReply = merged.some(
      (item) => item.type === "agent_message" || item.type === "assistant_message",
    );
    if (!hasAssistantReply) merged.push(deltaDraft);
  }

  return merged.sort((left, right) => {
    const leftTime = Date.parse(left.timestamp);
    const rightTime = Date.parse(right.timestamp);
    if (Number.isNaN(leftTime) || Number.isNaN(rightTime)) return 0;
    return leftTime - rightTime;
  });
}

function detailPanel(lines: string[]) {
  const filtered = lines.filter(Boolean);
  if (!filtered.length) return undefined;
  return (
    <div className="space-y-2">
      {filtered.map((line, index) => (
        <div key={`${line}-${index}`} className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-sm leading-6 text-[var(--text)]">
          {line}
        </div>
      ))}
    </div>
  );
}

function markdownPreview(value: string, max = 1800) {
  const normalized = value.trim();
  if (!normalized) return "";
  if (normalized.length <= max) return normalized;
  return `${normalized.slice(0, max).trim()}\n...`;
}

function skillEventLabel(kind: string) {
  const map: Record<string, string> = {
    skill_candidate_started: "正在提炼 Skill 候选",
    skill_candidate: "发现可复用 Skill",
    skill_candidate_rejected: "Skill 候选已放弃",
    skill_saved: "Skill 已保存",
    skill_loaded: "已加载 Skill",
    skill_suggested: "建议使用 Skill",
    skill_update_candidate: "建议更新 Skill",
  };
  return map[kind] ?? "Skill 生命周期";
}

function skillLifecycleSummary(event: AgentEvent) {
  const skillName = asString(event.payload.skill_name) || asString(event.payload.name) || "Skill";
  const confidence = asNumber(event.payload.confidence);
  const reason = asString(event.payload.reason) || asString(event.payload.matched_reason) || asString(event.payload.summary);
  if (event.kind === "skill_candidate_started") return "系统正在判断这次成功流程是否值得沉淀成可复用 Skill。";
  if (event.kind === "skill_candidate") {
    return `${skillName} 可作为候选 Skill${confidence !== null ? `，置信度 ${Math.round(confidence * 100)}%` : ""}${reason ? `：${summarizeText(reason, 120)}` : "。"}`;
  }
  if (event.kind === "skill_saved") return `${skillName} 已通过 Skill 工具保存，后续相似任务可以发现或加载。`;
  if (event.kind === "skill_loaded") return `本轮已加载 ${skillName}，主模型会按这个流程继续执行。`;
  if (event.kind === "skill_suggested") return `系统建议这轮任务可参考 ${skillName}，但尚未强制加载。`;
  if (event.kind === "skill_update_candidate") return `${skillName} 有更新建议，通常来自失败恢复或用户纠偏。`;
  if (event.kind === "skill_candidate_rejected") return `${skillName} 候选没有保存。`;
  return summarizeText(event.content || reason || "Skill 生命周期事件。", 180);
}

function renderSkillLifecycleDetails(event: AgentEvent) {
  const payload = event.payload;
  const skillName = asString(payload.skill_name) || asString(payload.name);
  const description = asString(payload.description);
  const whenToUse = asString(payload.when_to_use);
  const reason = asString(payload.reason) || asString(payload.matched_reason);
  const confidence = asNumber(payload.confidence);
  const sourceRunId = asString(payload.source_run_id);
  const targetPath = asString(payload.target_path) || asString(payload.skill_path) || asString(payload.path);
  const operation = asString(payload.operation) || asString(payload.action);
  const scope = asString(payload.scope) || asString(payload.source);
  const allowedTools = asStringList(payload.allowed_tools);
  const draftMarkdown = asString(payload.draft_markdown) || asString(payload.markdown) || asString(payload.content);
  const diffReview = asRecord(payload.diff_review);
  const matches = asRecordList(payload.matches);
  const usageLines = [
    asNumber(payload.usage_count) !== null ? `使用次数：${asNumber(payload.usage_count)}` : "",
    asNumber(payload.success_count) !== null ? `成功次数：${asNumber(payload.success_count)}` : "",
    asNumber(payload.failure_count) !== null ? `失败次数：${asNumber(payload.failure_count)}` : "",
    asString(payload.last_used_at) ? `最近使用：${asString(payload.last_used_at)}` : "",
    asString(payload.status) ? `状态：${asString(payload.status)}` : "",
  ].filter(Boolean);

  return (
    <div className="space-y-3">
      {detailPanel([
        skillName ? `Skill 名称：${skillName}` : "",
        description ? `描述：${description}` : "",
        whenToUse ? `适用场景：${summarizeText(whenToUse, 260)}` : "",
        reason ? `原因：${summarizeText(reason, 260)}` : "",
        confidence !== null ? `置信度：${Math.round(confidence * 100)}%` : "",
        operation ? `操作：${skillOperationLabel(operation)}` : "",
        scope ? `范围：${scope === "project" ? "项目" : scope === "user" ? "用户" : scope}` : "",
        sourceRunId ? `来源 run：${sourceRunId}` : "",
        targetPath ? `目标路径：${targetPath}` : "",
        allowedTools.length ? `允许工具：${allowedTools.join("、")}` : "",
        ...usageLines,
      ])}

      {matches.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">匹配到的 Skill</div>
          <div className="space-y-2">
            {matches.slice(0, 5).map((match, index) => {
              const name = asString(match.skill_name) || asString(match.name) || `skill_${index + 1}`;
              const score = asNumber(match.score);
              return (
                <div key={`${name}-${index}`} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--text)]">
                  <div className="font-medium">{name}{score !== null ? ` · ${Math.round(score * 100)}%` : ""}</div>
                  <div className="text-xs text-[var(--muted)]">{summarizeText(asString(match.matched_reason) || asString(match.description) || asString(match.when_to_use), 220)}</div>
                </div>
              );
            })}
          </div>
        </div>
      ) : null}

      {draftMarkdown ? (
        <details className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3" open={event.kind === "skill_candidate" || event.kind === "skill_update_candidate"}>
          <summary className="cursor-pointer text-sm font-semibold text-[var(--text)]">SKILL.md 草稿预览</summary>
          <pre className="mt-3 max-h-96 overflow-auto whitespace-pre-wrap rounded-md border border-[var(--border)] bg-black/20 p-3 text-xs leading-5 text-[var(--muted)]">
            {markdownPreview(draftMarkdown)}
          </pre>
        </details>
      ) : null}

      {Object.keys(diffReview).length ? (
        <DiffReviewCard diffReview={diffReview} title="Skill 文件差异预览" maxHeightClass="max-h-96" />
      ) : null}

      {(event.kind === "skill_candidate" || event.kind === "skill_update_candidate") ? (
        <div className="rounded-lg border border-amber-400/20 bg-amber-400/5 p-3">
          <div className="mb-2 flex flex-wrap gap-2">
            {["保存", "放弃", "编辑后保存"].map((label) => (
              <button
                key={label}
                className="rounded-md border border-amber-300/20 bg-amber-300/10 px-3 py-1.5 text-xs text-amber-50 opacity-60"
                type="button"
                disabled
                title="等待 A 层提供确认/放弃/编辑保存动作接口"
              >
                {label}
              </button>
            ))}
          </div>
          <div className="text-xs leading-5 text-amber-50">
            保存、放弃或编辑后保存应由 A 层调用 B 层 Skill 工具完成；前端只展示候选和结构化字段，不直接写 Skill 文件。
          </div>
        </div>
      ) : null}

      <JsonPayloadViewer value={payload} title="Skill 事件 Payload" />
    </div>
  );
}

function memoryCategoryLabel(category: string) {
  const map: Record<string, string> = {
    user: "用户偏好",
    user_preference: "用户偏好",
    feedback: "协作边界/反馈",
    boundary: "协作边界/反馈",
    reference: "外部参考",
    project: "项目事实",
    project_fact: "项目事实",
    session_memory: "会话记忆",
    memory_index: "记忆索引",
    auto_memory_file: "自动记忆文件",
  };
  return map[category] ?? category;
}

function memoryScopeLabel(scope: string) {
  const map: Record<string, string> = {
    session: "会话记忆",
    session_memory: "会话记忆",
    candidate: "候选记忆",
    long_term: "长期记忆",
    longterm: "长期记忆",
    user: "长期记忆",
    project: "项目记忆",
    project_memory: "项目记忆",
  };
  return map[scope] ?? scope;
}

function inferMemoryScope(event: AgentEvent, changeCount: number, categories: string[]) {
  const explicit =
    asString(event.payload.memory_scope) ||
    asString(event.payload.scope) ||
    asString(event.payload.target_scope);
  if (explicit) return explicit;

  const files = Array.isArray(event.payload.target_memory_files)
    ? event.payload.target_memory_files.map((item) => String(item))
    : [];
  const sources = Array.isArray(event.payload.memory_sources)
    ? event.payload.memory_sources.map((item) => String(item))
    : [];
  const text = [...categories, ...files, ...sources, event.content].join("\n");
  if (/project_fact|project_memory|MEMORY\.md|\.codeagent\/memory|项目事实/i.test(text)) return "project";
  if (/user_preference|feedback|reference|long_term|长期记忆/i.test(text)) return "long_term";
  if (changeCount > 0) return "long_term";
  return "candidate";
}

function memoryStageRows(scope: string, changeCount: number) {
  const normalized = scope.replace(/-/g, "_").toLowerCase();
  return [
    {
      label: "会话记忆",
      active: normalized === "session" || normalized === "session_memory",
      done: normalized !== "candidate" && changeCount > 0,
      text: "先服务当前线程的多轮对话。",
    },
    {
      label: "候选记忆",
      active: normalized === "candidate",
      done: ["long_term", "longterm", "project", "project_memory", "user"].includes(normalized),
      text: "被抽取为可能值得保留的信息。",
    },
    {
      label: "长期/项目记忆",
      active: ["long_term", "longterm", "project", "project_memory", "user"].includes(normalized),
      done: false,
      text: "只有明确、稳定、可复用的信息才应该升级到这里。",
    },
  ];
}

function memorySummaryText(value: unknown) {
  if (typeof value === "string") return value;
  if (value && typeof value === "object") {
    const record = value as Record<string, unknown>;
    return [asString(record.title), asString(record.summary), asString(record.kind)].filter(Boolean).join("：");
  }
  return "";
}

function hasSuspiciousMemoryText(text: string) {
  return /不要记忆|不要保存|不要写入长期记忆|只在当前会话|临时|交接包|handoff|write_file|edit_file|不要只口头回复/i.test(text);
}

function intentPhaseLabel(value: string) {
  const map: Record<string, string> = {
    immediate_action: "立即执行",
    future_goal: "未来目标",
    negative_instruction: "禁止/约束",
    meta_discussion: "讨论系统行为",
    skill_operation: "Skill 操作",
    handoff_takeover: "线程接力",
    normal_chat: "普通对话",
  };
  return map[value] ?? (value || "未返回");
}

function actionModeLabel(value: string) {
  const map: Record<string, string> = {
    no_tool: "不调用工具",
    read_only: "只读工具",
    write: "可能写入",
    chat: "直接回答",
    tool: "调用工具",
  };
  return map[value] ?? (value || "未返回");
}

function stringFromListItem(value: unknown) {
  if (typeof value === "string" || typeof value === "number") return String(value);
  const record = asRecord(value);
  return (
    asString(record.path) ||
    asString(record.source_path) ||
    asString(record.relative_path) ||
    asString(record.file) ||
    asString(record.name) ||
    asString(record.title) ||
    asString(record.key)
  );
}

function asStringList(value: unknown): string[] {
  if (Array.isArray(value)) return value.map(stringFromListItem).filter(Boolean);
  const record = asRecord(value);
  const nested =
    record.files ??
    record.items ??
    record.sections ??
    record.paths ??
    record.selected_files ??
    record.selected_memory_files ??
    record.candidate_memory_files;
  if (nested && nested !== value) return asStringList(nested);
  const single = stringFromListItem(value);
  return single ? [single] : [];
}

function asRecordList(value: unknown) {
  return Array.isArray(value) ? value.map(asRecord).filter((item) => Object.keys(item).length > 0) : [];
}

function boolLabel(value: boolean) {
  return value ? "是" : "否";
}

function renderMemoryExtractedDetails(event: AgentEvent, changeCount: number, candidateCount: number, categories: string[], titles: string[]) {
  const rawSummaries = Array.isArray(event.payload.memory_summaries) ? event.payload.memory_summaries : [];
  const summaries = rawSummaries.map(memorySummaryText).filter(Boolean);
  const combined = [...titles, ...summaries, event.content].join("\n");
  const suspicious = changeCount > 0 && hasSuspiciousMemoryText(combined);
  const labels = Array.from(new Set(categories.map(memoryCategoryLabel)));
  const scope = inferMemoryScope(event, changeCount, categories);
  const promotionReason = asString(event.payload.promotion_reason) || asString(event.payload.reason);
  const confidence = asNumber(event.payload.confidence);
  const targetFiles = Array.isArray(event.payload.target_memory_files) ? event.payload.target_memory_files.map((item) => String(item)) : [];
  const acceptedCount = asNumber(event.payload.accepted_count);
  const fileWriteCount = asNumber(event.payload.file_write_count);
  const skippedCount = asNumber(event.payload.skipped_count);
  const skipReasons = Array.isArray(event.payload.skip_reasons) ? event.payload.skip_reasons.map((item) => String(item)) : [];
  const requiresConfirmation = event.payload.requires_user_confirmation === true;
  const stageRows = memoryStageRows(scope, changeCount);

  return (
    <div className="space-y-3">
      {suspicious ? (
        <div className="rounded-lg border border-amber-400/30 bg-amber-400/10 px-3 py-2 text-sm leading-6 text-amber-50">
          这次长期记忆写入可能需要复核：内容里出现了“不要记忆/只在当前会话/交接包/工具任务”等信号，正常情况下不一定应该进入长期记忆。
        </div>
      ) : null}
      <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
        <div className="mb-3 flex items-center gap-2 text-xs font-semibold text-[var(--subtle)]">
          <Layers3 size={14} />
          记忆升级路径
        </div>
        <div className="grid gap-2 sm:grid-cols-3">
          {stageRows.map((row) => (
            <div
              key={row.label}
              className={`rounded-lg border px-3 py-2 ${
                row.active
                  ? "border-sky-400/30 bg-sky-400/10 text-sky-50"
                  : row.done
                    ? "border-emerald-400/25 bg-emerald-400/10 text-emerald-50"
                    : "border-[var(--border)] bg-black/10 text-[var(--muted)]"
              }`}
            >
              <div className="text-sm font-medium">{row.label}</div>
              <div className="mt-1 text-xs leading-5 opacity-80">{row.text}</div>
            </div>
          ))}
        </div>
        <div className="mt-3 grid gap-2 sm:grid-cols-3">
          <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
            <div className="text-[11px] text-[var(--subtle)]">当前阶段</div>
            <div className="mt-1 text-sm text-[var(--text)]">{memoryScopeLabel(scope)}</div>
          </div>
          <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
            <div className="text-[11px] text-[var(--subtle)]">升级原因</div>
            <div className="mt-1 text-sm text-[var(--text)]">{promotionReason || "后端未返回"}</div>
          </div>
          <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2">
            <div className="text-[11px] text-[var(--subtle)]">置信度</div>
            <div className="mt-1 text-sm text-[var(--text)]">{confidence !== null ? `${Math.round(confidence * 100)}%` : "后端未返回"}</div>
          </div>
        </div>
      </div>
      <div className="grid gap-2 sm:grid-cols-3">
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2">
          <div className="text-[11px] text-[var(--subtle)]">候选</div>
          <div className="mt-1 text-sm text-[var(--text)]">{candidateCount}</div>
        </div>
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2">
          <div className="text-[11px] text-[var(--subtle)]">接受/写入</div>
          <div className="mt-1 text-sm text-[var(--text)]">
            {acceptedCount !== null ? acceptedCount : changeCount}
            {fileWriteCount !== null ? (
              <span className="text-[var(--muted)]"> · Markdown 文件 {fileWriteCount ?? 0}</span>
            ) : null}
          </div>
        </div>
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2">
          <div className="text-[11px] text-[var(--subtle)]">分类</div>
          <div className="mt-1 text-sm text-[var(--text)]">{labels.length ? labels.join("、") : "未返回"}</div>
        </div>
      </div>
      {skippedCount !== null || requiresConfirmation ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">跳过与确认</div>
          <div className="grid gap-2 sm:grid-cols-2">
            <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm text-[var(--text)]">
              跳过数量：{skippedCount ?? 0}
            </div>
            <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm text-[var(--text)]">
              需要用户确认：{requiresConfirmation ? "是" : "否"}
            </div>
          </div>
          {skipReasons.length ? (
            <div className="mt-2 space-y-2">
              {skipReasons.slice(0, 5).map((reason, index) => (
                <div key={`${reason}-${index}`} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--muted)]">
                  {reason}
                </div>
              ))}
            </div>
          ) : null}
        </div>
      ) : null}
      {targetFiles.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">目标记忆文件</div>
          <div className="space-y-2">
            {targetFiles.slice(0, 5).map((file, index) => (
              <div key={`${file}-${index}`} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--text)]">
                {file}
              </div>
            ))}
          </div>
        </div>
      ) : null}
      {titles.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">写入的记忆</div>
          <div className="space-y-2">
            {titles.slice(0, 6).map((title, index) => (
              <div key={`${title}-${index}`} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--text)]">
                {title}
              </div>
            ))}
          </div>
        </div>
      ) : null}
      {summaries.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">摘要</div>
          <div className="space-y-2">
            {summaries.slice(0, 4).map((summary, index) => (
              <div key={`${summary}-${index}`} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--text)]">
                {summarizeText(summary, 220)}
              </div>
            ))}
          </div>
        </div>
      ) : null}
      <JsonPayloadViewer value={event.payload} title="memory_extracted 原始 Payload" />
    </div>
  );
}

function renderMemoryLoadedDetails(event: AgentEvent) {
  const diagnostics = asRecord(event.payload.diagnostics);
  const autoMemory = asRecord(diagnostics.auto_memory);
  const indexLoaded = event.payload.memory_index_loaded === true || event.payload.auto_memory_index_loaded === true;
  const injectedFiles = asStringList(event.payload.injected_memory_files);
  const candidateFiles = asStringList(event.payload.candidate_memory_files);
  const memorySources = asStringList(event.payload.memory_sources);
  const sessionSummaryCount = asNumber(event.payload.session_summary_count) ?? 0;
  const sessionMemoryLoaded = event.payload.session_memory_loaded === true || event.payload.has_session_memory === true || sessionSummaryCount > 0;
  const selectionReasons = asRecord(event.payload.selection_reasons);
  const rejectedFiles = asStringList(autoMemory.rejected_files);
  const memoryRoot = asString(event.payload.memory_root);
  const memoryIndexPath = asString(event.payload.memory_index_path);
  const sessionMemoryUpdateSkipped = event.payload.session_memory_update_skipped === true;
  const sessionMemorySkipReason = asString(event.payload.session_memory_update_skip_reason);
  const selectorMode = asString(event.payload.selector_mode);
  const selectorModelName = asString(event.payload.selector_model_name);
  const alreadySurfacedCount = asNumber(event.payload.already_surfaced_count);
  const staleReminderCount = asNumber(event.payload.stale_reminder_count);

  const injectedSummaries = asRecordList(event.payload.memory_summaries).filter((item) => asString(item.kind) === "auto_memory_file");

  return (
    <div className="space-y-3">
      <div className="grid gap-2 sm:grid-cols-3">
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2">
          <div className="text-[11px] text-[var(--subtle)]">准备阶段发现 MEMORY.md 索引</div>
          <div className="mt-1 text-sm text-[var(--text)]">{indexLoaded ? "可用" : "未发现"}</div>
        </div>
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2">
          <div className="text-[11px] text-[var(--subtle)]">准备阶段选中的记忆正文</div>
          <div className="mt-1 text-sm text-[var(--text)]">{injectedFiles.length} 个文件</div>
        </div>
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2">
          <div className="text-[11px] text-[var(--subtle)]">准备阶段会话记忆</div>
          <div className="mt-1 text-sm text-[var(--text)]">{sessionMemoryLoaded ? "可用" : "未发现"}</div>
        </div>
      </div>

      <div className="grid gap-2 sm:grid-cols-2">
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2">
          <div className="text-[11px] text-[var(--subtle)]">候选记忆文件</div>
          <div className="mt-1 text-sm text-[var(--text)]">{candidateFiles.length}</div>
        </div>
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2">
          <div className="text-[11px] text-[var(--subtle)]">记忆来源</div>
          <div className="mt-1 text-sm text-[var(--text)]">{memorySources.length ? memorySources.join("、") : "未返回"}</div>
        </div>
      </div>

      {(selectorMode || selectorModelName || alreadySurfacedCount !== null || staleReminderCount !== null) ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">记忆选择器</div>
          <div className="grid gap-2 sm:grid-cols-2">
            {selectorMode ? <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm text-[var(--text)]">模式：{selectorMode}</div> : null}
            {selectorModelName ? <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm text-[var(--text)]">模型：{selectorModelName}</div> : null}
            {alreadySurfacedCount !== null ? <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm text-[var(--text)]">已展示过：{alreadySurfacedCount}</div> : null}
            {staleReminderCount !== null ? <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm text-[var(--text)]">陈旧提醒：{staleReminderCount}</div> : null}
          </div>
        </div>
      ) : null}

      {memoryRoot || memoryIndexPath || sessionMemoryUpdateSkipped || sessionMemorySkipReason ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">记忆路径与会话记忆更新</div>
          <div className="space-y-2 text-xs leading-5 text-[var(--muted)]">
            {memoryRoot ? <div>记忆目录：{memoryRoot}</div> : null}
            {memoryIndexPath ? <div>索引文件：{memoryIndexPath}</div> : null}
            <div>本轮跳过会话记忆更新：{sessionMemoryUpdateSkipped ? "是" : "否"}</div>
            {sessionMemorySkipReason ? <div>跳过原因：{sessionMemorySkipReason}</div> : null}
          </div>
        </div>
      ) : null}

      {injectedFiles.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">已加载的独立记忆正文</div>
          <div className="space-y-2">
            {injectedFiles.map((file) => (
              <div key={file} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--text)]">
                <div>{file}</div>
                {selectionReasons[file] ? <div className="mt-1 text-xs text-[var(--muted)]">选择原因：{String(selectionReasons[file])}</div> : null}
              </div>
            ))}
          </div>
        </div>
      ) : (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-sm leading-6 text-[var(--muted)]">
          本轮没有加载独立记忆文件正文；模型只拿到必要的当前上下文和索引/候选信息。
        </div>
      )}

      {candidateFiles.length || rejectedFiles.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">候选文件筛选</div>
          <div className="space-y-2">
            {candidateFiles.slice(0, 6).map((file) => (
              <div key={file} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--text)]">
                {file}
                <span className="ml-2 text-xs text-[var(--muted)]">
                  {injectedFiles.includes(file) ? "已注入正文" : "候选未注入"}
                </span>
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {injectedSummaries.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">注入正文摘要</div>
          <div className="space-y-2">
            {injectedSummaries.slice(0, 4).map((item, index) => (
              <div key={`${asString(item.title)}-${index}`} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--text)]">
                {summarizeText([asString(item.title), asString(item.summary)].filter(Boolean).join("："), 220)}
              </div>
            ))}
          </div>
        </div>
      ) : null}

      {memorySources.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-xs leading-5 text-[var(--muted)]">
          来源类型：{memorySources.join("、")}
        </div>
      ) : null}
      <div className="rounded-lg border border-sky-400/20 bg-sky-400/5 px-3 py-2 text-xs leading-5 text-sky-50">
        说明：这个节点只表示上下文构建前的记忆检查结果。真正送入主模型的内容，请看后面的“主模型读取上下文并决策”里的“上下文窗口”和“记忆 memory”。
      </div>
      <JsonPayloadViewer value={event.payload} title="memory_context_loaded 原始 Payload" />
    </div>
  );
}

function renderMemoryLoadedBriefDetails(event: AgentEvent) {
  const diagnostics = asRecord(event.payload.diagnostics);
  const autoMemory = asRecord(diagnostics.auto_memory);
  const disabled = event.payload.memory_disabled_by_user === true || diagnostics.memory_disabled_by_user === true || autoMemory.memory_disabled_by_user === true;
  const indexLoaded = event.payload.memory_index_loaded === true || event.payload.auto_memory_index_loaded === true;
  const injectedFiles = asStringList(event.payload.injected_memory_files);
  const candidateFiles = asStringList(event.payload.candidate_memory_files);
  const sessionSummaryCount = asNumber(event.payload.session_summary_count) ?? 0;
  const sessionMemoryLoaded = event.payload.session_memory_loaded === true || event.payload.has_session_memory === true || sessionSummaryCount > 0;
  const selectionReasons = asRecord(event.payload.selection_reasons);
  const memoryRoot = asString(event.payload.memory_root);
  const memoryIndexPath = asString(event.payload.memory_index_path);
  const sessionMemoryUpdateSkipped = event.payload.session_memory_update_skipped === true;
  const sessionMemorySkipReason = asString(event.payload.session_memory_update_skip_reason);
  const selectorMode = asString(event.payload.selector_mode);
  const selectorModelName = asString(event.payload.selector_model_name);
  const staleReminderCount = asNumber(event.payload.stale_reminder_count);

  const renderedMessages = contextWindowSectionRecords(event.payload);

  return (
    <div className="space-y-3">
      {disabled ? (
        <div className="rounded-lg border border-emerald-400/25 bg-emerald-400/10 px-3 py-2 text-sm leading-6 text-emerald-50">
          用户本轮要求不要使用记忆，系统没有加载自动记忆索引、独立记忆正文或会话记忆。
        </div>
      ) : null}

      <div className="grid gap-2 sm:grid-cols-2">
        {detailPanel([
          `准备阶段 MEMORY.md 索引：${indexLoaded ? "可用" : "未发现"}`,
          `准备阶段选中独立记忆正文：${injectedFiles.length ? `${injectedFiles.length} 个文件` : "未选中"}`,
          `准备阶段会话记忆：${sessionMemoryLoaded ? "可用" : "未发现"}`,
        ])}
        {detailPanel([
          `候选文件：${candidateFiles.length} 个`,
          `记忆来源：${asStringList(event.payload.memory_sources).join("、") || "未返回"}`,
          `记忆分类：${asStringList(event.payload.memory_categories).join("、") || "未返回"}`,
        ])}
      </div>

      {(memoryRoot || memoryIndexPath || sessionMemorySkipReason || "session_memory_update_skipped" in event.payload) ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-xs leading-5 text-[var(--muted)]">
          {memoryRoot ? <div>记忆目录：{memoryRoot}</div> : null}
          {memoryIndexPath ? <div>索引文件：{memoryIndexPath}</div> : null}
          <div>本轮跳过会话记忆更新：{sessionMemoryUpdateSkipped ? "是" : "否"}</div>
          {sessionMemorySkipReason ? <div>跳过原因：{sessionMemorySkipReason}</div> : null}
          {selectorMode ? <div>选择器模式：{selectorMode}</div> : null}
          {selectorModelName ? <div>选择器模型：{selectorModelName}</div> : null}
          {staleReminderCount !== null ? <div>陈旧记忆提醒：{staleReminderCount}</div> : null}
        </div>
      ) : null}

      {injectedFiles.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">准备阶段选中的记忆正文</div>
          <div className="space-y-2">
            {injectedFiles.slice(0, 4).map((file) => (
              <div key={file} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-sm leading-6 text-[var(--text)]">
                <div>{file}</div>
                {selectionReasons[file] ? <div className="mt-1 text-xs text-[var(--muted)]">原因：{String(selectionReasons[file])}</div> : null}
              </div>
            ))}
          </div>
        </div>
      ) : null}

      <div className="rounded-lg border border-sky-400/20 bg-sky-400/5 px-3 py-2 text-xs leading-5 text-sky-50">
        说明：这里是上下文构建前的准备检查，不等同于最终模型请求。最终进入模型的 system、tools、memory、skills 和上下文窗口，会在主模型决策节点里展示。
      </div>

      {renderedMessages.length ? (
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">上下文窗口明细</div>
          <div className="mb-2 space-y-2">
            {renderSystemContext(event.payload)}
            {renderPlannerTools(event.payload)}
            {renderPlannerMemory(event.payload)}
            {renderPlannerSkills(event.payload)}
          </div>
          {renderContextWindowSections(renderedMessages)}
        </div>
      ) : null}
    </div>
  );
}

function contextPipelineTitle(kind: string) {
  const map: Record<string, string> = {
    context_snipped: "裁剪早期低相关上下文",
    context_microcompacted: "清理旧工具结果正文",
    context_compacted: "生成接力摘要",
    post_compact_cleanup: "清理压缩缓存状态",
    context_report_generated: "生成上下文报告",
  };
  return map[kind] ?? "上下文管理";
}

function contextPipelineSummary(event: AgentEvent) {
  const strategy = asRecord(event.payload.context_strategy);
  const snipResult = asRecord(event.payload.snip_result);
  const microcompactResult = asRecord(event.payload.microcompact_result);
  const diagnostics = asRecord(event.payload.diagnostics);
  const restore = asRecord(event.payload.post_compact_restore) || asRecord(diagnostics.post_compact_restore);
  if (event.kind === "context_snipped") {
    const saved = asNumber(snipResult.saved_tokens) ?? asNumber(event.payload.saved_tokens);
    const ranges = asNumber(snipResult.snip_range_count) ?? asNumber(event.payload.snip_range_count);
    return `已裁剪 ${ranges ?? 0} 段早期低相关上下文${saved !== null ? `，节省约 ${saved.toLocaleString()} tokens` : ""}。`;
  }
  if (event.kind === "context_microcompacted") {
    const count = asNumber(microcompactResult.compacted_tool_result_count) ?? asNumber(event.payload.compacted_tool_result_count);
    const saved = asNumber(microcompactResult.saved_tokens) ?? asNumber(event.payload.saved_tokens);
    return `已瘦身 ${count ?? 0} 个旧工具结果${saved !== null ? `，节省约 ${saved.toLocaleString()} tokens` : ""}。`;
  }
  if (event.kind === "context_compacted") {
    const before = asNumber(event.payload.used_before_compaction) ?? asNumber(event.payload.original_tokens);
    const after = asNumber(event.payload.used_after_compaction) ?? asNumber(event.payload.compacted_tokens);
    const restored = asNumber(restore.restored_section_count);
    return `已生成接力摘要${before !== null && after !== null ? `，上下文约 ${before.toLocaleString()} -> ${after.toLocaleString()} tokens` : ""}${restored !== null ? `，恢复 ${restored} 个关键区块` : ""}。`;
  }
  if (event.kind === "post_compact_cleanup") {
    const cleaned = asStringList(event.payload.cleaned_items);
    return cleaned.length ? `已清理 ${cleaned.length} 类压缩相关缓存状态。` : "已完成压缩后的缓存状态清理。";
  }
  if (event.kind === "context_report_generated") {
    const mode = asString(strategy.mode);
    const remaining = asNumber(event.payload.remaining_until_auto_compact);
    return `上下文报告已生成${mode ? `，策略模式 ${mode}` : ""}${remaining !== null ? `，距离自动压缩约 ${remaining.toLocaleString()} tokens` : ""}。`;
  }
  return summarizeText(event.content || "上下文管理事件已完成。", 180);
}

function renderContextPipelineDetails(event: AgentEvent) {
  const strategy = asRecord(event.payload.context_strategy);
  const snipResult = asRecord(event.payload.snip_result);
  const microcompactResult = asRecord(event.payload.microcompact_result);
  const diagnostics = asRecord(event.payload.diagnostics);
  const restore = asRecord(event.payload.post_compact_restore) || asRecord(diagnostics.post_compact_restore);
  const cleanedItems = asStringList(event.payload.cleaned_items);
  const restoredItems = [
    ...asStringList(restore.restored_sections),
    ...asStringList(restore.restored_files),
    ...asStringList(restore.restored_attachments),
    ...asStringList(restore.restored_tool_outputs),
  ];
  const lines = [
    asString(strategy.mode) ? `策略模式：${asString(strategy.mode)}` : "",
    "snip_applied" in strategy ? `Snip 已应用：${boolLabel(strategy.snip_applied === true)}` : "",
    "microcompact_applied" in strategy ? `Micro-Compact 已应用：${boolLabel(strategy.microcompact_applied === true)}` : "",
    asNumber(snipResult.saved_tokens) !== null ? `Snip 节省 token：${asNumber(snipResult.saved_tokens)}` : "",
    asNumber(snipResult.snip_range_count) !== null ? `Snip 裁剪区间：${asNumber(snipResult.snip_range_count)}` : "",
    asNumber(microcompactResult.compacted_tool_result_count) !== null ? `瘦身工具结果：${asNumber(microcompactResult.compacted_tool_result_count)}` : "",
    asNumber(microcompactResult.saved_tokens) !== null ? `Micro 节省 token：${asNumber(microcompactResult.saved_tokens)}` : "",
    asNumber(restore.restored_section_count) !== null ? `恢复上下文区块：${asNumber(restore.restored_section_count)}` : "",
    cleanedItems.length ? `清理缓存：${cleanedItems.slice(0, 8).join("、")}` : "",
    restoredItems.length ? `恢复项目：${restoredItems.slice(0, 8).join("、")}` : "",
  ].filter(Boolean);
  return (
    <div className="space-y-3">
      {detailPanel(lines.length ? lines : [summarizeText(event.content || "后端返回了上下文管理事件。", 240)])}
      <JsonPayloadViewer value={event.payload} title="上下文管理 Payload" />
    </div>
  );
}

function humanToolName(name: string) {
  const map: Record<string, string> = {
    list_project_files: "查看项目文件结构",
    glob_files: "按模式搜索文件",
    read_file: "读取文件内容",
    write_file: "写入文件",
    edit_file: "修改文件",
    web_search: "联网搜索",
    web_fetch: "读取网页",
    run_shell_command: "运行命令",
    discover_skills: "查找可用 Skill",
    skill: "加载 Skill",
    skill_manage: "管理 Skill",
    skill_propose_from_run: "提炼 Skill 候选",
    skill_match: "匹配 Skill",
  };
  return map[name] ?? name;
}

function isSkillTool(name: string) {
  return ["discover_skills", "skill", "skill_manage", "skill_propose_from_run", "skill_match"].includes(name);
}

function skillOperationLabel(operation: string) {
  const map: Record<string, string> = {
    create: "创建",
    update: "更新",
    delete: "删除",
    patch: "补丁修改",
    write_file: "写入附属文件",
    remove_file: "移除附属文件",
    discover: "查询",
    load: "加载",
    candidate: "生成候选",
    draft: "生成草稿",
    record_usage: "记录使用结果",
    match: "匹配",
  };
  return map[operation] ?? operation;
}

function skillToolLines(toolCall: AgentEvent, toolResult?: AgentEvent) {
  const input = asRecord(toolCall.payload.tool_input);
  const payload = toolResult?.payload ?? {};
  const skills = Array.isArray(payload.skills) ? payload.skills : [];
  const firstSkill = skills.find((item) => item && typeof item === "object") as Record<string, unknown> | undefined;
  const metadata = asRecord(firstSkill?.metadata);
  const allowedTools = Array.isArray(metadata.allowed_tools)
    ? metadata.allowed_tools.map((item) => String(item))
    : Array.isArray(payload.allowed_tools)
      ? payload.allowed_tools.map((item) => String(item))
      : Array.isArray(input.allowed_tools)
        ? input.allowed_tools.map((item) => String(item))
        : [];
  const skillName =
    asString(payload.skill_name) ||
    asString(payload.skill) ||
    asString(input.name) ||
    asString(input.skill) ||
    asString(firstSkill?.name);
  const operation = asString(payload.operation) || asString(input.action) || (toolCall.payload.tool_name === "discover_skills" ? "discover" : "");
  const source = asString(payload.source) || asString(firstSkill?.source) || asString(input.scope);
  const whenToUse =
    asString(payload.when_to_use) ||
    asString(metadata.when_to_use) ||
    asString(input.when_to_use) ||
    asString(input.description);
  const targetPath = asString(payload.target_path) || asString(firstSkill?.path);
  const names = Array.isArray(payload.skill_names) ? payload.skill_names.map((item) => String(item)) : [];
  return [
    skillName ? `Skill 名称：${skillName}` : "",
    operation ? `操作类型：${skillOperationLabel(operation)}` : "",
    source ? `来源范围：${source === "project" ? "项目" : source === "user" ? "用户" : source}` : "",
    whenToUse ? `适用场景：${summarizeText(whenToUse, 260)}` : "",
    allowedTools.length ? `允许工具：${allowedTools.join("、")}` : "",
    targetPath ? `Skill 路径：${targetPath}` : "",
    names.length ? `匹配到的 Skill：${names.join("、")}` : "",
    toolResult?.payload.total !== undefined ? `Skill 总数：${String(toolResult.payload.total)}` : "",
  ].filter(Boolean);
}

function skillToolSummary(rawToolName: string, toolCall: AgentEvent, toolResult?: AgentEvent) {
  const input = asRecord(toolCall.payload.tool_input);
  const payload = toolResult?.payload ?? {};
  const skillName = asString(payload.skill_name) || asString(payload.skill) || asString(input.name) || asString(input.skill);
  const names = Array.isArray(payload.skill_names) ? payload.skill_names.map((item) => String(item)) : [];
  if (!toolResult) {
    if (rawToolName === "discover_skills") return "正在查询项目里可用的能力包。";
    if (rawToolName === "skill") return `正在加载 ${skillName || "指定"} Skill 的说明。`;
    if (rawToolName === "skill_manage") return `正在${skillOperationLabel(asString(input.action) || "管理")} ${skillName || "Skill"}。`;
    return "正在处理 Skill 能力包。";
  }
  if (toolResult.payload.success === false) return `${humanToolName(rawToolName)} 执行失败，未能得到可用的 Skill 信息。`;
  if (rawToolName === "discover_skills") {
    return names.length ? `找到 ${names.length} 个可用 Skill，可作为后续任务的能力包。` : "没有找到匹配的 Skill，后续会按普通流程执行。";
  }
  if (rawToolName === "skill_manage") {
    return `${skillName || "Skill"} 已处理完成，变更结果已返回主模型。`;
  }
  if (rawToolName === "skill") {
    return `${skillName || "指定 Skill"} 已加载，主模型可以按这个能力包继续执行。`;
  }
  return `${humanToolName(rawToolName)} 已完成。`;
}

function toolFailureHint(toolName: string, toolResult?: AgentEvent) {
  if (!toolResult || toolResult.payload.success !== false) return "";
  const errorCode = asString(toolResult.payload.error_code) || asString(toolResult.payload.error);
  const missingEnv = asString(toolResult.payload.missing_env);
  const provider = asString(toolResult.payload.provider);
  const content = toolResult.content || asString(toolResult.payload.summary) || asString(toolResult.payload.display_summary);
  if (toolName === "web_search" && errorCode === "tavily_api_key_not_configured") {
    return `联网搜索已切到 Tavily provider，但后端缺少 ${missingEnv || "CODEAGENT_TAVILY_API_KEY"}，所以无法真正搜索。`;
  }
  if (toolName === "web_search" && (errorCode === "search_endpoint_not_configured" || /No web search endpoint configured/i.test(content))) {
    return "联网搜索工具已被调用，但后端没有配置 CODEAGENT_WEB_SEARCH_ENDPOINT，所以无法真正搜索。";
  }
  if (toolName === "web_search" && missingEnv) return `联网搜索 provider${provider ? `（${provider}）` : ""}缺少配置：${missingEnv}`;
  if (errorCode) return `工具失败原因：${errorCode}`;
  return "工具执行失败，主模型没有拿到可用结果。";
}

function runFailureExplanation(events: AgentEvent[], run?: AgentRun | null) {
  const failedTool = [...events].reverse().find((event) => event.kind === "tool_result" && event.payload.success === false);
  if (failedTool) {
    const toolName = asString(failedTool.payload.canonical_tool_name) || asString(failedTool.payload.tool_name);
    const hint = toolFailureHint(toolName, failedTool);
    if (hint) return hint;
    const content = summarizeText(failedTool.content || asString(failedTool.payload.summary) || asString(failedTool.payload.display_summary), 260);
    if (content) return `工具 ${humanToolName(toolName)} 执行失败：${content}`;
  }

  const errorEvent = [...events].reverse().find((event) => event.kind === "error");
  if (errorEvent) {
    const content = summarizeText(errorEvent.content || asString(errorEvent.payload.message) || asString(errorEvent.payload.error), 260);
    if (content) return content;
  }

  return run?.error_message || "";
}

function plannedVerificationMissing(events: AgentEvent[]) {
  const planText = events
    .filter((event) => event.kind === "plan")
    .map((event) => {
      const items = Array.isArray(event.payload.items) ? event.payload.items.join("\n") : "";
      return `${items}\n${event.content}`;
    })
    .join("\n");
  if (!/运行|验证|测试|run|verify|test/i.test(planText)) return false;

  const toolNames = events
    .filter((event) => event.kind === "tool_call")
    .map((event) => asString(event.payload.canonical_tool_name) || asString(event.payload.tool_name));
  return !toolNames.some((name) => ["run_shell_command", "bash", "PowerShell", "python"].includes(name));
}

function hasWebSearchEndpointMissing(events: AgentEvent[]) {
  return events.some((event) => {
    if (event.kind !== "tool_result") return false;
    const name = asString(event.payload.canonical_tool_name) || asString(event.payload.tool_name);
    const error = asString(event.payload.error_code) || asString(event.payload.error);
    const content = `${event.content}\n${asString(event.payload.summary)}\n${asString(event.payload.display_summary)}`;
    return name === "web_search" && (error === "search_endpoint_not_configured" || error === "tavily_api_key_not_configured" || /No web search endpoint configured/i.test(content));
  });
}

function webSearchMissingConfigLabel(events: AgentEvent[]) {
  const event = events.find((candidate) => {
    if (candidate.kind !== "tool_result") return false;
    const name = asString(candidate.payload.canonical_tool_name) || asString(candidate.payload.tool_name);
    const error = asString(candidate.payload.error_code) || asString(candidate.payload.error);
    return name === "web_search" && (error === "search_endpoint_not_configured" || error === "tavily_api_key_not_configured");
  });
  const missing = asString(event?.payload.missing_env);
  const provider = asString(event?.payload.provider);
  if (missing) return `${missing}${provider ? `（${provider}）` : ""}`;
  return "搜索服务配置";
}

function suspiciousMemoryEvents(events: AgentEvent[]) {
  return events.filter((event) => {
    if (event.kind !== "memory_extracted") return false;
    const writeCount = asNumber(event.payload.memory_write_count) ?? asNumber(event.payload.change_count) ?? 0;
    if (writeCount <= 0) return false;
    const text = [
      event.content,
      ...(Array.isArray(event.payload.memory_titles) ? event.payload.memory_titles.map((item) => String(item)) : []),
      ...(Array.isArray(event.payload.memory_summaries) ? event.payload.memory_summaries.map(memorySummaryText) : []),
    ].join("\n");
    return hasSuspiciousMemoryText(text);
  });
}

function handoffMemoryRisk(events: AgentEvent[]) {
  const hasHandoff = events.some((event) => event.kind === "handoff_received");
  if (!hasHandoff) return false;
  return events.some((event) => event.kind === "memory_extracted" && (asNumber(event.payload.memory_write_count) ?? asNumber(event.payload.change_count) ?? 0) > 0);
}

function handoffToolMismatch(events: AgentEvent[]) {
  const handoff = events.find((event) => event.kind === "handoff_received");
  if (!handoff) return null;
  const contextText = [
    handoff.content,
    asString(handoff.payload.handoff_context),
    asString(handoff.payload.goal),
    asString(handoff.payload.summary),
  ].join("\n");
  const targetMatches = Array.from(contextText.matchAll(/storage\/[A-Za-z0-9_.\-/]+/g)).map((match) => match[0]);
  if (!targetMatches.length) return null;
  const toolTargets = events
    .filter((event) => event.kind === "tool_call" || event.kind === "tool_result" || event.kind === "approval_request")
    .map((event) => {
      const input = asRecord(event.payload.tool_input);
      return (
        asString(event.payload.target_path) ||
        asString(event.payload.path) ||
        asString(input.path) ||
        asString(input.file_path)
      ).replace(/\\/g, "/");
    })
    .filter(Boolean);
  const mismatched = toolTargets.find((target) => target.includes("storage/") && !targetMatches.some((expected) => target.includes(expected)));
  return mismatched ? { expected: Array.from(new Set(targetMatches)), actual: mismatched } : null;
}

function runInteractionWarnings(events: AgentEvent[], run?: AgentRun | null) {
  const warnings: Array<{ title: string; body: string; tone: "warning" | "error" }> = [];
  if (hasWebSearchEndpointMissing(events)) {
    const missingConfig = webSearchMissingConfigLabel(events);
    warnings.push({
      title: "联网搜索没有真正完成",
      body: `模型已经决定调用联网搜索，但后端缺少 ${missingConfig}，所以工具无法返回真实搜索结果。`,
      tone: "error",
    });
  }
  if (run?.status === "completed" && plannedVerificationMissing(events)) {
    warnings.push({
      title: "代码验证步骤缺失",
      body: "计划里包含运行/验证/测试，但本轮没有看到命令执行结果。复杂代码任务应该写完后继续运行验证。",
      tone: "warning",
    });
  }
  const suspiciousCount = suspiciousMemoryEvents(events).length;
  if (suspiciousCount) {
    warnings.push({
      title: "疑似错误写入长期记忆",
      body: `本轮有 ${suspiciousCount} 个记忆写入事件包含“不要记忆/临时/交接包/工具任务”等信号，需要 C 层复核。`,
      tone: "warning",
    });
  }
  if (handoffMemoryRisk(events)) {
    warnings.push({
      title: "交接包可能被当成长期记忆",
      body: "接力线程里出现了 handoff_received，同时又发生记忆写入。交接包应作为一次性上下文，默认不应进入长期记忆。",
      tone: "warning",
    });
  }
  const mismatch = handoffToolMismatch(events);
  if (mismatch) {
    warnings.push({
      title: "交接目标和实际工具目标不一致",
      body: `交接包里提到 ${mismatch.expected.slice(0, 2).join("、")}，但本轮工具目标出现了 ${mismatch.actual}。这通常说明旧记忆或 planner 把任务带偏了。`,
      tone: "error",
    });
  }
  return warnings;
}

function suspectedLayersForRun(events: AgentEvent[], run?: AgentRun | null) {
  const suspects: string[] = [];
  if (hasWebSearchEndpointMissing(events)) {
    suspects.push(`B/部署：web_search 已调用，但 ${webSearchMissingConfigLabel(events)} 未配置。`);
  }

  if (suspiciousMemoryEvents(events).length) {
    suspects.push("C：疑似把临时/禁止记忆/工具任务/交接包内容写入长期记忆。");
  }

  if (run?.status === "completed" && plannedVerificationMissing(events)) {
    suspects.push("A：计划包含运行/验证/测试，但未看到命令执行工具结果。");
  }

  const mismatch = handoffToolMismatch(events);
  if (mismatch) {
    suspects.push(`A/C：handoff 当前任务没有压过旧记忆或其它上下文，工具目标跑到 ${mismatch.actual}。`);
  }

  const approvalWithoutDiff = events.some((event) => event.kind === "approval_request" && !event.payload.diff_review);
  if (approvalWithoutDiff) {
    suspects.push("A/C：审批请求缺少 diff_review，需要检查策略预览链路。");
  }

  return suspects;
}

function buildRunDebugSummary(run: AgentRun | null | undefined, events: AgentEvent[]) {
  const latestAssistant = latestEvent(events, "assistant_message");
  const latestError = latestEvent(events, "error");
  const finishReason = asString(latestAssistant?.payload.finish_reason) || asString(latestError?.payload.finish_reason) || "";
  const tools = events
    .filter((event) => event.kind === "tool_call")
    .map((event) => asString(event.payload.canonical_tool_name) || asString(event.payload.tool_name) || "tool");
  const toolResults = events
    .filter((event) => event.kind === "tool_result")
    .map((event) => {
      const name = asString(event.payload.canonical_tool_name) || asString(event.payload.tool_name) || "tool";
      const success = event.payload.success === false ? "失败" : "成功";
      const error = asString(event.payload.error_code) || asString(event.payload.error);
      return `${name}:${success}${error ? `(${error})` : ""}`;
    });
  const approvals = events.filter((event) => event.kind === "approval_request");
  const memories = events.filter((event) => event.kind === "memory_extracted");
  const handoff = events.find((event) => event.kind === "handoff_received");
  const plans = events
    .filter((event) => event.kind === "plan")
    .flatMap((event) => (Array.isArray(event.payload.items) ? event.payload.items.map((item) => String(item)) : [event.content]))
    .filter(Boolean);
  const errors = events.filter((event) => event.kind === "error").map((event) => summarizeText(event.content, 180));
  const suspects = suspectedLayersForRun(events, run);
  return [
    "CodeAgent Run 排查摘要",
    `run_id: ${run?.id ?? "-"}`,
    `status: ${run?.status ?? "-"}`,
    finishReason ? `finish_reason: ${finishReason}` : "",
    `events: ${events.length}`,
    plans.length ? `plan: ${plans.slice(0, 5).join(" / ")}` : "",
    tools.length ? `tool_call: ${tools.join(", ")}` : "tool_call: 无",
    toolResults.length ? `tool_result: ${toolResults.join(", ")}` : "",
    approvals.length ? `approval_request: ${approvals.length} 个，diff=${approvals.some((event) => Boolean(event.payload.diff_review)) ? "有" : "无"}` : "",
    memories.length
      ? `memory_extracted: ${memories
          .map((event) => `write=${asNumber(event.payload.memory_write_count) ?? 0}, categories=${Array.isArray(event.payload.memory_categories) ? event.payload.memory_categories.join("/") : "-"}`)
          .join("; ")}`
      : "",
    handoff ? `handoff_received: ${asString(handoff.payload.handoff_id) || "是"}` : "",
    errors.length ? `error: ${errors.join(" / ")}` : "",
    suspects.length ? `suspected_layer: ${suspects.join(" | ")}` : "",
  ]
    .filter(Boolean)
    .join("\n");
}

function buildSequenceStepMap(events: AgentEvent[]) {
  const map = new Map<number, number>();
  let currentStep: number | null = null;
  for (const event of [...events].sort((a, b) => a.sequence - b.sequence)) {
    const payloadStep = asNumber(event.payload.step);
    if (payloadStep !== null) currentStep = payloadStep;
    if (currentStep !== null) map.set(event.sequence, currentStep);
  }
  return map;
}

function nodeStep(node: CotNode) {
  return typeof node.step === "number" && node.step > 0 ? node.step : null;
}

function groupNodesByStep(nodes: CotNode[]) {
  const preflight: CotNode[] = [];
  const steps = new Map<number, CotNode[]>();
  const trailing: CotNode[] = [];

  for (const node of nodes) {
    const step = nodeStep(node);
    if (step === null) {
      if (node.sequence < (nodes.find((item) => nodeStep(item) !== null)?.sequence ?? Number.MAX_SAFE_INTEGER)) {
        preflight.push(node);
      } else {
        trailing.push(node);
      }
      continue;
    }
    const bucket = steps.get(step) ?? [];
    bucket.push(node);
    steps.set(step, bucket);
  }

  return {
    preflight,
    steps: Array.from(steps.entries())
      .sort((a, b) => a[0] - b[0])
      .map(([step, items]) => ({ step, items })),
    trailing,
  };
}

function stepSummary(items: CotNode[]) {
  const intent = items.find((item) => classifyLoopPhase(item) === "intent");
  const decision = items.find((item) => classifyLoopPhase(item) === "decide");
  const toolCount = items.filter((item) => item.title.startsWith("调用工具")).length;
  const phases = Array.from(new Set(items.map((item) => phaseLabel(classifyLoopPhase(item))).filter((label) => label !== "事件")));
  const interrupted = items.find((item) => item.tone === "error");
  if (interrupted) return interrupted.summary;
  if (decision && toolCount > 0) return `${decision.summary} 本步共触发 ${toolCount} 个工具动作。`;
  if (decision) return decision.summary;
  if (intent) return intent.summary;
  if (phases.length) return `本步包含：${phases.join("、")}。`;
  return items[0]?.summary ?? "";
}

function displayLoopNumber(step: number) {
  return step;
}

function isInternalLowValueNode(node: CotNode) {
  return (
    (node.title === "检查是否要更新长期记忆" || node.title === "记忆检查完成") &&
    node.tone === "neutral" &&
    /没有发现|不需要|没有发现要新增/.test(node.summary)
  );
}

function classifyLoopPhase(node: CotNode): LoopPhase {
  if (node.tone === "error" || node.title.includes("中断") || node.title.includes("取消")) return "error";
  if (node.title.includes("交接")) return "handoff";
  if (node.title.includes("意图识别")) return "intent";
  if (node.title.includes("准备工作") || node.title.includes("准备上下文") || node.title.includes("整理上下文")) return "prepare";
  if (node.title.includes("制定计划")) return "plan";
  if (node.title.includes("安全") || node.title.includes("审批") || node.title.includes("批准") || node.title.includes("拒绝")) return "safety";
  if (node.title.startsWith("调用工具") || node.title.includes("工具执行")) return "tool";
  if (node.title.startsWith("工具返回") || node.title.includes("观察结果") || node.title.includes("观察结果并判断")) return "observe";
  if (node.title.includes("生成最终回复") || node.title.includes("最终回复")) return "reply";
  if (node.title.includes("主模型")) return "decide";
  if (node.title.includes("记忆")) return "memory";
  return "other";
}

function strongerTone(left: CotNodeTone, right: CotNodeTone): CotNodeTone {
  const order: Record<CotNodeTone, number> = {
    neutral: 0,
    success: 1,
    warning: 2,
    error: 3,
  };
  return order[right] > order[left] ? right : left;
}

function combinePrepareNodes(nodes: CotNode[]): CotNode {
  const ordered = [...nodes].sort((left, right) => left.sequence - right.sequence);
  const first = ordered[0];
  const last = ordered[ordered.length - 1];
  const hasMemory = ordered.some((node) => node.title.includes("记忆") || node.summary.includes("记忆"));
  const parts = [
    hasMemory ? "载入相关记忆" : "",
    "构建模型上下文",
  ].filter(Boolean);
  const tone = ordered.reduce((current, node) => strongerTone(current, node.tone), "neutral" as CotNodeTone);
  const progress = ordered.find((node) => node.progressState === "running")?.progressState ?? last.progressState;

  return {
    ...first,
    id: `prepare-${first.step ?? "pre"}-${first.id}`,
    sequence: first.sequence,
    title: "准备工作",
    summary: `系统完成${Array.from(new Set(parts)).join("、")}，随后进入意图识别和主模型决策。`,
    timestamp: last.timestamp,
    tone,
    Icon: ScanSearch,
    progressState: progress,
    renderExpanded: () => (
      <div className="space-y-3">
        {ordered.map((node) => (
          <div key={node.id} className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
            <div className="text-sm font-semibold text-[var(--text)]">{node.title}</div>
            <p className="mt-1 text-sm leading-6 text-[var(--muted)]">{node.summary}</p>
            {node.renderExpanded ? <div className="mt-3">{node.renderExpanded()}</div> : null}
          </div>
        ))}
      </div>
    ),
  };
}

function loopPhaseOrder(phase: LoopPhase) {
  const order: Record<LoopPhase, number> = {
    handoff: 0,
    prepare: 1,
    intent: 2,
    memory: 3,
    decide: 4,
    plan: 5,
    safety: 6,
    tool: 7,
    observe: 8,
    reply: 9,
    error: 10,
    other: 11,
  };
  return order[phase];
}

function withDisplayFields(event: AgentEvent, node: CotNode): CotNode {
  const state = progressState(event, node.progressState ?? "");
  return {
    ...node,
    tone: toneFromProgress(state, node.tone),
    progressState: state || node.progressState,
  };
}

function buildModelBeforeNode(event: AgentEvent, step: number | null): CotNode {
  const contextWindow = contextWindowPayload(event.payload);
  const contextTokens = asNumber(contextWindow.current_used_tokens) ?? asNumber(event.payload.context_token_estimate);
  const remainingUntilCompact = asNumber(contextWindow.remaining_until_auto_compact);
  const observationCount = asNumber(event.payload.observation_count);
  const renderedMessages = contextWindowSectionRecords(event.payload);
  const dynamicContextTokens = contextWindowTokenEstimate(event.payload);
  return {
    id: event.id,
    sequence: event.sequence,
    title: "主模型读取上下文并决策",
    summary: "主模型读取已经构建好的上下文，判断下一步是直接回答、调用工具、等待审批还是继续 loop。",
    timestamp: event.created_at,
    tone: "neutral",
    step,
    Icon: ScanSearch,
    renderExpanded: () => (
      <div className="space-y-3">
        {detailPanel([
          `当前是第 ${step !== null && step > 0 ? displayLoopNumber(step) : "?"} 轮 loop。`,
          contextTokens !== null ? `这一步带入了约 ${contextTokens.toLocaleString()} tokens 的上下文。` : "",
          dynamicContextTokens !== null ? `动态上下文约 ${dynamicContextTokens.toLocaleString()} tokens。` : "",
          remainingUntilCompact !== null ? `距离自动压缩阈值还剩约 ${remainingUntilCompact.toLocaleString()} tokens。` : "",
          observationCount !== null ? `上一轮工具结果回灌数量：${observationCount}` : "",
          "对应 Agent Loop：模型读取上下文，观察当前状态，并决定下一步动作。",
        ])}
        <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">上下文窗口明细</div>
          <div className="mb-2 space-y-2">
            {renderSystemContext(event.payload)}
            {renderPlannerTools(event.payload)}
            {renderPlannerMemory(event.payload)}
            {renderPlannerSkills(event.payload)}
          </div>
          {renderContextWindowSections(renderedMessages)}
        </div>
      </div>
    ),
  };
}

function buildModelAfterNode(event: AgentEvent, step: number | null): CotNode {
  const actionKind = asString(event.payload.action_kind);
  const toolNames = Array.isArray(event.payload.tool_names) ? event.payload.tool_names.map((item) => String(item)) : [];
  const observationCount = asNumber(event.payload.observation_count);
  const modelElapsed = asNumber(event.payload.model_elapsed_ms);
  const isDoneAfterObservation = actionKind === "done" && observationCount !== null && observationCount > 0;
  const actionSummary =
    actionKind === "tool"
      ? `这一轮判断结果是继续调用工具。`
      : actionKind === "done"
        ? isDoneAfterObservation
          ? `主模型观察工具结果后，判断证据已经足够，可以结束 loop 并回复用户。`
          : `主模型判断证据已经足够，可以结束 loop 并回复用户。`
        : `这一轮判断结果是 ${actionKind || "未知动作"}。`;
  return {
    id: event.id,
    sequence: event.sequence,
    title: actionKind === "tool" ? "主模型判断下一步动作" : isDoneAfterObservation ? "观察结果并判断证据足够" : "主模型判断证据足够",
    summary: actionSummary,
    timestamp: event.created_at,
    tone: actionKind === "done" ? "success" : "neutral",
    step,
    Icon: WandSparkles,
    renderExpanded: () => (
      <div className="space-y-3">
        {detailPanel([
          `决策类型：${actionKind || "-"}`,
          observationCount !== null ? `已观察到的工具结果：${observationCount}` : "",
          toolNames.length ? `准备调用的工具：${toolNames.map(humanToolName).join("、")}` : "这一轮不需要工具，系统会直接组织最终回复。",
          modelElapsed !== null ? `模型调用耗时：${modelElapsed.toLocaleString()} ms` : "",
        ])}
        {renderModelTiming(event.payload)}
      </div>
    ),
  };
}

function buildIntentNode(events: AgentEvent[], sequenceStepMap: Map<number, number>) {
  const classified = [...events].reverse().find((event) => event.kind === "intent_classified");
  const frame = [...events].reverse().find((event) => event.kind === "task_frame");
  const classifying = [...events].reverse().find((event) => event.kind === "intent_classifying");
  const source = classified ?? frame ?? classifying;
  if (!source) return null;

  const intent = asRecord(frame?.payload.latest_intent_frame) || {};
  const payload = classified?.payload ?? intent;
  const phase = asString(frame?.payload.phase) || asString(payload.phase);
  const actionMode = asString(payload.action_mode);
  const primaryGoal = asString(payload.primary_goal) || asString(frame?.payload.summary) || asString(source.payload.display_summary) || "识别当前输入的任务类型和执行边界。";
  const confidence = asNumber(payload.confidence);
  const allowsTools = frame?.payload.allows_tools;
  const allowsWriteTools = frame?.payload.allows_write_tools;
  const allowedTools = asStringList(frame?.payload.allowed_tools ?? payload.allowed_tools);
  const blockedTools = asStringList(payload.blocked_tools);
  const negativeConstraints = asStringList(payload.negative_constraints);
  const evidence = asStringList(payload.evidence);
  const requiresApproval = payload.requires_approval === true;
  const requiresClarification = payload.requires_clarification === true;

  return {
    id: `intent-${source.id}`,
    sequence: source.sequence,
    title: "理解输入与意图识别",
    summary: `${intentPhaseLabel(phase)} / ${actionModeLabel(actionMode)}${confidence !== null ? `，置信度 ${confidence.toFixed(2)}` : ""}。${primaryGoal}`,
    timestamp: source.created_at,
    tone: requiresClarification ? "warning" as CotNodeTone : "success" as CotNodeTone,
    step: null,
    Icon: ScanSearch,
    renderExpanded: () =>
      detailPanel([
        `任务类型：${intentPhaseLabel(phase)}`,
        `执行方式：${actionModeLabel(actionMode)}`,
        `当前目标：${primaryGoal}`,
        `允许调用工具：${typeof allowsTools === "boolean" ? boolLabel(allowsTools) : "后端未返回"}`,
        `允许写入工具：${typeof allowsWriteTools === "boolean" ? boolLabel(allowsWriteTools) : "后端未返回"}`,
        allowedTools.length ? `允许工具：${allowedTools.map(humanToolName).join("、")}` : "允许工具：无",
        blockedTools.length ? `禁止工具：${blockedTools.map(humanToolName).slice(0, 6).join("、")}` : "",
        negativeConstraints.length ? `用户限制：${negativeConstraints.join("、")}` : "",
        evidence.length ? `识别依据：${evidence.join("、")}` : "",
        requiresApproval ? "这类任务后续可能需要审批。" : "当前意图本身不要求审批。",
      ])!,
  };
}

function buildToolNode(toolCall: AgentEvent, toolResult?: AgentEvent): CotNode {
  const input = asRecord(toolCall.payload.tool_input);
  const rawToolName =
    asString(toolCall.payload.tool_name) ||
    asString(toolCall.payload.requested_tool_name) ||
    asString(toolCall.payload.canonical_tool_name) ||
    "tool";
  const toolName = humanToolName(rawToolName);
  const path =
    asString(toolCall.payload.target_path) ||
    asString(toolResult?.payload.target_path) ||
    asString(input.path) ||
    asString(toolResult?.payload.path) ||
    asString(toolResult?.payload.full_result_path);
  const pattern = asString(input.pattern);
  const command = asString(input.command) || asString(toolResult?.payload.command);
  const count = asNumber(toolResult?.payload.matched_count) ?? asNumber(toolResult?.payload.count);
  const exitCode = asNumber(toolResult?.payload.exit_code);
  const stdout = asString(toolResult?.payload.stdout);
  const stderr = asString(toolResult?.payload.stderr);
  const provider = asString(toolResult?.payload.provider);
  const answer = asString(toolResult?.payload.answer);
  const contentTruncated = toolResult?.payload.content_truncated === true;
  const contentOriginalChars = asNumber(toolResult?.payload.content_original_chars);
  const contentPreview = asString(toolResult?.payload.content_preview);
  const state = toolResult ? progressState(toolResult, toolResult.payload.success === false ? "failed" : "completed") : progressState(toolCall, "running");
  const success = toolResult ? toolResult.payload.success !== false && state !== "failed" : true;
  const outputPreview = summarizeText(
    firstMeaningfulLines(answer || asString(toolResult?.payload.display_summary) || asString(toolResult?.payload.summary) || asString(toolResult?.payload.display_content) || contentPreview || toolResult?.content || "", 4),
    260,
  );
  const failureHint = toolFailureHint(rawToolName, toolResult);
  const isSkill = isSkillTool(rawToolName);

  let summary = toolResult
    ? success
      ? `${toolName} 已执行完成，结果已回到主模型。`
      : `${toolName} 执行失败，主模型没有拿到可用结果。`
    : `${toolName} 正在执行。`;
  if (isSkill) summary = skillToolSummary(rawToolName, toolCall, toolResult);
  if (path) summary += `，目标是 ${path}`;
  else if (pattern) summary += `，匹配规则是 ${pattern}`;
  if (count !== null) summary += `，共返回 ${count} 条结果`;
  else if (toolResult && !asString(toolResult.payload.summary) && !asString(toolResult.payload.display_summary)) summary += success ? "，已经拿到结果" : "，执行失败";
  if (failureHint) summary = failureHint;

  const genericLines = [
    `工具类型：${rawToolName}`,
    asString(toolCall.payload.requested_tool_name) ? `请求工具名：${asString(toolCall.payload.requested_tool_name)}` : "",
    asString(toolCall.payload.canonical_tool_name) ? `实际工具名：${asString(toolCall.payload.canonical_tool_name)}` : "",
    provider ? `服务提供方：${provider}` : "",
    progressLabel(state) ? `当前状态：${progressLabel(state)}` : "",
    command ? `执行命令：${command}` : "",
    path ? `操作对象：${path}` : "",
    pattern ? `匹配规则：${pattern}` : "",
    count !== null ? `结果数量：${count}` : "",
    exitCode !== null ? `退出码：${exitCode}` : "",
    asNumber(toolResult?.payload.duration_ms) !== null ? `执行耗时：${asNumber(toolResult?.payload.duration_ms)} ms` : "",
    contentTruncated
      ? `工具结果较大：这里只展示预览，原始约 ${contentOriginalChars !== null ? contentOriginalChars.toLocaleString() : "未知"} 字符。`
      : "",
    failureHint,
    answer ? `搜索回答：${summarizeText(answer, 360)}` : "",
    stdout ? `标准输出：${summarizeText(stdout, 360)}` : "",
    stderr ? `错误输出：${summarizeText(stderr, 360)}` : "",
    outputPreview ? `核心结果：${outputPreview}` : "",
  ].filter(Boolean);
  const lines = isSkill ? [...skillToolLines(toolCall, toolResult), ...genericLines] : genericLines;

  return {
    id: `tool-${toolCall.id}`,
    sequence: toolCall.sequence,
    title: isSkill
      ? toolResult
        ? `处理 Skill：${toolName}`
        : `准备 Skill：${toolName}`
      : toolResult ? `调用工具并观察结果：${toolName}` : `调用工具：${toolName}`,
    summary,
    timestamp: toolResult?.created_at ?? toolCall.created_at,
    tone: toolResult ? (success ? "success" : "error") : "neutral",
    step: asNumber(toolCall.payload.step),
    Icon: isSkill ? Sparkles : rawToolName.includes("read") || rawToolName.includes("glob") || rawToolName.includes("list") ? FileSearch : rawToolName.includes("write") || rawToolName.includes("edit") ? FileCog : Wrench,
    progressState: state,
    renderExpanded: () => detailPanel(lines)!,
  };
}

function buildAssistantDeltaNodes(events: AgentEvent[], sequenceStepMap: Map<number, number>, run?: AgentRun | null) {
  if (run && !["created", "running", "waiting_approval"].includes(run.status)) return [];
  const finalReplySteps = new Set(
    events
      .filter((event) => event.kind === "assistant_message")
      .map((event) => eventStep(event) ?? sequenceStepMap.get(event.sequence) ?? null)
      .filter((step): step is number => typeof step === "number"),
  );
  const groups = new Map<
    string,
    {
      events: AgentEvent[];
      fallbackStep: number | null;
    }
  >();

  for (const event of events) {
    if (event.kind !== "assistant_delta" || !assistantDeltaText(event)) continue;
    const fallbackStep = sequenceStepMap.get(event.sequence) ?? null;
    const step = eventStep(event) ?? fallbackStep;
    if (typeof step === "number" && finalReplySteps.has(step)) continue;
    const key = assistantDeltaKey(event, fallbackStep);
    const group = groups.get(key) ?? { events: [], fallbackStep };
    group.events.push(event);
    if (group.fallbackStep === null) group.fallbackStep = fallbackStep;
    groups.set(key, group);
  }

  return Array.from(groups.values()).map(({ events: groupEvents, fallbackStep }) => {
    const ordered = [...groupEvents].sort((left, right) => left.sequence - right.sequence);
    const first = ordered[0];
    const last = ordered[ordered.length - 1];
    const content = aggregateAssistantDeltaText(ordered);
    const step = eventStep(first) ?? fallbackStep;
    const state = progressState(last, "running");
    const summary = content
      ? "主模型正在组织回复，内容会在完成后合并到最终回复里。"
      : "主模型已开始生成回复。";

    return withDisplayFields(last, {
      id: `assistant-delta-${assistantDeltaKey(first, fallbackStep)}`,
      sequence: first.sequence,
      title: "生成最终回复",
      summary,
      timestamp: last.created_at,
      tone: toneFromProgress(state, "neutral"),
      step,
      Icon: MessageSquareText,
      progressState: state,
      renderExpanded: () =>
        content.trim() ? (
          <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3 text-sm leading-7 text-[var(--text)]">
            <div className="mb-2 text-xs font-semibold uppercase tracking-[0.12em] text-[var(--subtle)]">
              运行中的回复草稿
            </div>
            <div className="whitespace-pre-wrap">{content}</div>
          </div>
        ) : (
          detailPanel(["模型已开始返回自然语言片段，等待后续内容。"])!
        ),
    });
  });
}

function buildCotNodes(
  events: AgentEvent[],
  run?: AgentRun | null,
  isResolvingApproval = false,
  onResolveApproval?: (runId: string, approved: boolean) => Promise<unknown> | void,
) {
  const consumed = new Set<string>();
  const nodes: CotNode[] = [];
  const sequenceStepMap = buildSequenceStepMap(events);
  const inferredStep = (event: AgentEvent) => sequenceStepMap.get(event.sequence) ?? null;
  const pushNode = (event: AgentEvent, node: CotNode) => nodes.push(withDisplayFields(event, node));
  for (const node of buildAssistantDeltaNodes(events, sequenceStepMap, run)) {
    nodes.push(node);
  }
  const intentNode = buildIntentNode(events, sequenceStepMap);
  if (intentNode) nodes.push(intentNode);

  for (const event of events) {
    if (consumed.has(event.id)) continue;
    if (event.kind === "user_message" || event.kind === "assistant_message" || event.kind === "assistant_delta") continue;
    if (event.kind === "intent_classifying" || event.kind === "intent_classified" || event.kind === "task_frame") continue;

    if (event.kind === "runtime_hook") {
      const hook = asString(event.payload.hook);
      const step = asNumber(event.payload.step);
      if (hook === "context_compact_before" || hook === "context_compact_after") {
        continue;
      }
      if (hook === "model_before") {
        pushNode(event, buildModelBeforeNode(event, step));
        continue;
      }
      if (hook === "model_after") {
        pushNode(event, buildModelAfterNode(event, step));
        continue;
      }
      if (hook === "tool_before") {
        continue;
      }
      if (hook === "tool_after") {
        continue;
      }
    }

    if (event.kind === "model_before") {
      pushNode(event, buildModelBeforeNode(event, inferredStep(event)));
      continue;
    }

    if (event.kind === "handoff_received") {
      const handoffId = asString(event.payload.handoff_id);
      const sourceSessionId = asString(event.payload.source_session_id);
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: "已接收线程交接",
        summary: "当前线程会带着旧线程的交接包继续任务，并先验证当前项目状态。",
        timestamp: event.created_at,
        tone: "success",
        step: inferredStep(event),
        Icon: GitBranchPlus,
        renderExpanded: () =>
          detailPanel([
            handoffId ? `交接包：${handoffId}` : "",
            sourceSessionId ? `来源线程：${sourceSessionId}` : "",
            "交接包不是长期记忆，也不是绝对事实；新线程会基于它快速理解背景，但执行前仍应重新检查当前代码和项目状态。",
          ])!,
      });
      continue;
    }

    if (event.kind === "model_waiting") {
      continue;
    }

    if (event.kind === "model_after") {
      pushNode(event, buildModelAfterNode(event, inferredStep(event)));
      continue;
    }

    if (event.kind === "tool_call") {
      const toolCallId = asString(event.payload.tool_call_id);
      const matchedResult = toolCallId
        ? events.find((candidate) => candidate.kind === "tool_result" && asString(candidate.payload.tool_call_id) === toolCallId)
        : undefined;
      if (matchedResult) consumed.add(matchedResult.id);
      const node = buildToolNode(event, matchedResult);
      node.step = inferredStep(event);
      nodes.push(node);
      continue;
    }

    if (event.kind === "tool_result") {
      const node = buildToolNode(event, event);
      node.step = inferredStep(event);
      nodes.push(node);
      continue;
    }

    if (event.kind === "plan") {
      const items = Array.isArray(event.payload.items)
        ? event.payload.items.map((item) => String(item))
        : event.content
            .split(/\r?\n/)
            .map((line) => line.replace(/^\d+\.\s*/, "").trim())
            .filter(Boolean);
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: "主模型制定计划",
        summary: items.length ? `主模型把当前任务拆成 ${items.length} 个执行步骤。` : summarizeText(event.content),
        timestamp: event.created_at,
        tone: "neutral",
        step: inferredStep(event),
        Icon: Target,
        renderExpanded: () =>
          detailPanel(items.map((item, index) => `步骤 ${index + 1}：${item}`))!,
      });
      continue;
    }

    if (event.kind === "memory_extracted") {
      const diagnostics = asRecord(event.payload.diagnostics);
      const changeCount = asNumber(event.payload.memory_write_count) ?? asNumber(event.payload.change_count) ?? 0;
      const candidateCount = asNumber(diagnostics.candidate_count) ?? 0;
      const categories = Array.isArray(event.payload.memory_categories) ? event.payload.memory_categories.map((item) => String(item)) : [];
      const titles = Array.isArray(event.payload.memory_titles) ? event.payload.memory_titles.map((item) => String(item)) : [];
      const summaries = Array.isArray(event.payload.memory_summaries) ? event.payload.memory_summaries.map(memorySummaryText).filter(Boolean) : [];
      const suspicious = changeCount > 0 && hasSuspiciousMemoryText([...titles, ...summaries, event.content].join("\n"));
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: changeCount > 0 ? "更新长期记忆" : "记忆检查完成",
        summary: changeCount > 0
          ? suspicious
            ? `系统写入了 ${changeCount} 处长期记忆，但内容可能包含“不要记忆/临时/交接包/工具任务”等需要复核的信号。`
            : `系统识别出 ${candidateCount} 个记忆候选，并新增或更新了 ${changeCount} 处长期记忆。`
          : "系统检查了这次对话是否需要记住，但没有发现要新增长期记忆的内容。",
        timestamp: event.created_at,
        tone: suspicious ? "warning" : changeCount > 0 ? "success" : "neutral",
        step: inferredStep(event),
        Icon: BrainCircuit,
        renderExpanded: () => renderMemoryExtractedDetails(event, changeCount, candidateCount, categories, titles),
      });
      continue;
    }

    if (event.kind === "memory_context_loaded") {
      const indexLoaded = event.payload.memory_index_loaded === true || event.payload.auto_memory_index_loaded === true;
      const injectedFiles = asStringList(event.payload.injected_memory_files);
      const candidateFiles = asStringList(event.payload.candidate_memory_files);
      const sessionSummaryCount = asNumber(event.payload.session_summary_count) ?? 0;
      const sessionMemoryLoaded = event.payload.session_memory_loaded === true || event.payload.has_session_memory === true || sessionSummaryCount > 0;
      const summaryParts = [
        indexLoaded ? "已加载 MEMORY.md 索引" : "未加载记忆索引",
        injectedFiles.length ? `注入 ${injectedFiles.length} 个记忆文件正文` : "未注入独立记忆正文",
        candidateFiles.length ? `候选 ${candidateFiles.length} 个记忆文件` : "",
        sessionMemoryLoaded ? "包含会话记忆" : "",
      ].filter(Boolean);
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: "准备工作：载入上下文",
        summary: summaryParts.length ? `${summaryParts.join("，")}。` : "已整理当前会话上下文，供主模型决策。",
        timestamp: event.created_at,
        tone: "success",
        step: null,
        Icon: FolderGit2,
        renderExpanded: () => renderMemoryLoadedBriefDetails(event),
      });
      continue;
    }

    if ([
      "skill_candidate_started",
      "skill_candidate",
      "skill_candidate_rejected",
      "skill_saved",
      "skill_loaded",
      "skill_suggested",
      "skill_update_candidate",
    ].includes(event.kind)) {
      const warningKinds = new Set(["skill_candidate", "skill_suggested", "skill_update_candidate"]);
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: skillEventLabel(event.kind),
        summary: skillLifecycleSummary(event),
        timestamp: event.created_at,
        tone: event.kind === "skill_saved" || event.kind === "skill_loaded" ? "success" : warningKinds.has(event.kind) ? "warning" : "neutral",
        step: inferredStep(event),
        Icon: Sparkles,
        renderExpanded: () => renderSkillLifecycleDetails(event),
      });
      continue;
    }

    if (["context_snipped", "context_microcompacted", "context_compacted", "post_compact_cleanup", "context_report_generated"].includes(event.kind)) {
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: contextPipelineTitle(event.kind),
        summary: contextPipelineSummary(event),
        timestamp: event.created_at,
        tone: event.kind === "context_compacted" ? "success" : "neutral",
        step: inferredStep(event),
        Icon: Layers3,
        renderExpanded: () => renderContextPipelineDetails(event),
      });
      continue;
    }

    if (event.kind === "approval_request") {
      const toolName = humanToolName(asString(event.payload.tool_name) || "写入操作");
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: "等待你批准后继续",
        summary: `${toolName} 涉及可能的修改操作，所以系统先暂停等待确认。`,
        timestamp: event.created_at,
        tone: "warning",
        step: inferredStep(event),
        Icon: ShieldAlert,
        renderExpanded:
          run && onResolveApproval
            ? () => (
                <ApprovalCard
                  event={event}
                  run={run}
                  isResolving={isResolvingApproval}
                  onResolve={(approved) => onResolveApproval(run.id, approved)}
                />
              )
            : () => detailPanel([summarizeText(event.content, 220)])!,
      });
      continue;
    }

    if (event.kind === "approval_resolved") {
      continue;
    }

    if (event.kind.startsWith("coordinator_") || event.kind.startsWith("subagent_")) {
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: "多 Agent 协作调度",
        summary: summarizeText(event.content || event.kind, 180),
        timestamp: event.created_at,
        tone: "neutral",
        step: inferredStep(event),
        Icon: Wrench,
        renderExpanded: () => detailPanel([summarizeText(JSON.stringify(event.payload), 320)])!,
      });
      continue;
    }

    if (event.kind === "error" || event.kind === "run_cancelled") {
      pushNode(event, {
        id: event.id,
        sequence: event.sequence,
        title: event.kind === "error" ? "本轮执行被中断" : "本轮执行已取消",
        summary: summarizeText(event.content || run?.error_message || "本轮执行未完成。"),
        timestamp: event.created_at,
        tone: "error",
        step: inferredStep(event),
        Icon: TriangleAlert,
        renderExpanded: () =>
          detailPanel([
            summarizeText(event.content || run?.error_message || "", 260),
            asNumber(event.payload.step) !== null ? `中断发生在第 ${asNumber(event.payload.step)} 步。` : "",
            asNumber(event.payload.timeout_seconds) !== null ? `超时阈值：${asNumber(event.payload.timeout_seconds)} 秒。` : "",
          ])!,
      });
      continue;
    }

    pushNode(event, {
      id: event.id,
      sequence: event.sequence,
      title: event.kind,
      summary: summarizeText(event.content || JSON.stringify(event.payload), 180),
      timestamp: event.created_at,
      tone: "neutral",
      step: inferredStep(event),
      Icon: Wrench,
    });
  }

  return ensureLoopSkeleton(compactCotNodes(nodes.sort((left, right) => left.sequence - right.sequence)), events, run);
}

function compactCotNodes(nodes: CotNode[]) {
  const result: CotNode[] = [];
  const seen = new Set<string>();

  const visibleNodes = nodes.filter((node) => !isInternalLowValueNode(node));
  const prepareBuckets = new Map<string, CotNode[]>();
  const prepareInsertIndex = new Map<string, number>();

  for (const node of visibleNodes) {
    const step = node.step ?? "pre";
    const phase = classifyLoopPhase(node);
    const phaseKey = `${phase}:${node.title}`;

    if (phase === "prepare") {
      const key = `${step}:prepare`;
      const bucket = prepareBuckets.get(key) ?? [];
      bucket.push(node);
      prepareBuckets.set(key, bucket);
      if (!prepareInsertIndex.has(key)) {
        prepareInsertIndex.set(key, result.length);
        result.push(combinePrepareNodes(bucket));
      } else {
        const index = prepareInsertIndex.get(key);
        if (typeof index === "number") result[index] = combinePrepareNodes(bucket);
      }
      seen.add(key);
      continue;
    }

    if (node.title.includes("上下文") && result.some((item) => item.step === node.step && classifyLoopPhase(item) === "prepare")) {
      continue;
    }

    if (phase === "reply") {
      const key = `${step}:reply`;
      if (seen.has(key)) {
        const index = result.findIndex((item) => item.step === node.step && classifyLoopPhase(item) === "reply");
        if (index >= 0 && node.sequence < result[index].sequence) result[index] = node;
        continue;
      }
      seen.add(key);
    }

    if (phase === "decide") {
      const key = `${step}:${node.title}`;
      if (seen.has(key)) continue;
      seen.add(key);
    }

    if (seen.has(`${step}:${phaseKey}:${node.sequence}`)) continue;
    seen.add(`${step}:${phaseKey}:${node.sequence}`);
    result.push(node);
  }

  const normalized = result.map((node) => {
    if (node.title !== "主模型判断证据足够" || typeof node.step !== "number") return node;
    const hasEarlierTool = result.some((item) => item.step === node.step && classifyLoopPhase(item) === "tool" && item.sequence < node.sequence);
    if (!hasEarlierTool) return node;
    return {
      ...node,
      title: "观察结果并判断证据足够",
      summary: "主模型观察工具结果后，判断证据已经足够，可以结束 loop 并回复用户。",
    };
  });

  return normalized.sort((left, right) => {
    const leftStep = left.step ?? -1;
    const rightStep = right.step ?? -1;
    if (leftStep !== rightStep) return leftStep - rightStep;
    const leftPhase = loopPhaseOrder(classifyLoopPhase(left));
    const rightPhase = loopPhaseOrder(classifyLoopPhase(right));
    if (leftPhase !== rightPhase) return leftPhase - rightPhase;
    return left.sequence - right.sequence;
  });
}

function toneClasses(tone: CotNodeTone) {
  if (tone === "success") return "border-emerald-500/20 bg-emerald-500/5 text-emerald-100";
  if (tone === "warning") return "border-amber-500/25 bg-amber-500/5 text-amber-100";
  if (tone === "error") return "border-rose-500/25 bg-rose-500/5 text-rose-100";
  return "border-[var(--border)] bg-[var(--message-bg)] text-[var(--text)]";
}

function phaseLabel(phase: LoopPhase) {
  const labels: Record<LoopPhase, string> = {
    handoff: "交接",
    prepare: "准备",
    intent: "意图",
    memory: "记忆",
    decide: "决策",
    plan: "计划",
    safety: "安全",
    tool: "工具",
    observe: "观察",
    reply: "回复",
    error: "异常",
    other: "事件",
  };
  return labels[phase];
}

function placeholderNode({
  id,
  sequence,
  step,
  title,
  summary,
  phase,
  tone = "neutral",
}: {
  id: string;
  sequence: number;
  step: number;
  title: string;
  summary: string;
  phase: LoopPhase;
  tone?: CotNodeTone;
}): CotNode {
  const iconMap: Record<LoopPhase, typeof BrainCircuit> = {
    handoff: GitBranchPlus,
    prepare: FolderGit2,
    intent: ScanSearch,
    memory: BrainCircuit,
    decide: WandSparkles,
    plan: Target,
    safety: ShieldAlert,
    tool: Wrench,
    observe: FileSearch,
    reply: MessageSquareText,
    error: TriangleAlert,
    other: Wrench,
  };
  return {
    id,
    sequence,
    title,
    summary,
    timestamp: "",
    tone,
    step,
    Icon: iconMap[phase],
    renderExpanded: () => detailPanel([summary])!,
  };
}

function ensureLoopSkeleton(nodes: CotNode[], events: AgentEvent[], run?: AgentRun | null) {
  const stepValues = new Set<number>();
  for (const node of nodes) {
    if (typeof node.step === "number" && node.step > 0) stepValues.add(node.step);
  }
  for (const event of events) {
    const step = asNumber(event.payload.step);
    if (step !== null && step > 0) stepValues.add(step);
  }

  const result = [...nodes];
  for (const step of Array.from(stepValues).sort((a, b) => a - b)) {
    const stepNodes = result.filter((node) => node.step === step);
    if (!stepNodes.length) continue;
    const baseSeq = Math.min(...stepNodes.map((node) => node.sequence));
    const hasPhase = (phase: LoopPhase) => stepNodes.some((node) => classifyLoopPhase(node) === phase);
    const hasTool = events.some((event) => asNumber(event.payload.step) === step && (event.kind === "tool_call" || event.kind === "tool_result"));
    const hasApproval = events.some((event) => asNumber(event.payload.step) === step && event.kind === "approval_request");
    const hasReply = events.some((event) => asNumber(event.payload.step) === step && event.kind === "assistant_message");
    const status = String(run?.status ?? "");
    const terminal = ["completed", "failed", "cancelled", "canceled", "timeout"].includes(status);

    if (!hasPhase("decide")) {
      result.push(placeholderNode({
        id: `loop-${step}-decide-placeholder`,
        sequence: baseSeq - 0.06,
        step,
        phase: "decide",
        title: "主模型决策",
        summary: "主模型会判断是直接回答、调用工具、进入审批，还是继续下一轮 loop。",
      }));
    }
    if (!hasPhase("safety")) {
      result.push(placeholderNode({
        id: `loop-${step}-safety-placeholder`,
        sequence: baseSeq - 0.05,
        step,
        phase: "safety",
        title: "安全检查",
        summary: hasApproval ? "本轮出现审批请求，等待用户确认。" : "本轮没有触发写入或高风险操作，因此无需人工审批。",
        tone: hasApproval ? "warning" : "success",
      }));
    }
    if (!hasPhase("tool")) {
      result.push(placeholderNode({
        id: `loop-${step}-tool-placeholder`,
        sequence: baseSeq - 0.04,
        step,
        phase: "tool",
        title: "工具执行",
        summary: hasTool ? "本轮工具事件已返回，但前端没有识别到具体工具节点。" : "本轮主模型没有选择调用工具。",
      }));
    }
    if (!hasPhase("observe")) {
      result.push(placeholderNode({
        id: `loop-${step}-observe-placeholder`,
        sequence: baseSeq - 0.03,
        step,
        phase: "observe",
        title: "观察结果",
        summary: hasTool ? "工具结果会回到主模型，由主模型判断证据是否足够。" : "没有工具结果需要观察，主模型直接基于当前上下文继续判断。",
      }));
    }
    if (!hasPhase("reply") && (hasReply || terminal)) {
      result.push(placeholderNode({
        id: `loop-${step}-reply-placeholder`,
        sequence: Math.max(...stepNodes.map((node) => node.sequence)) + 0.03,
        step,
        phase: "reply",
        title: "最终回复",
        summary: status === "failed" ? "本轮没有正常生成最终回复，请查看异常节点。" : "主模型结束本轮 loop，并把最终回复展示给用户。",
        tone: status === "failed" ? "error" : "success",
      }));
    }
  }

  return result.sort((left, right) => {
    const leftStep = left.step ?? -1;
    const rightStep = right.step ?? -1;
    if (leftStep !== rightStep) return leftStep - rightStep;
    const leftPhase = loopPhaseOrder(classifyLoopPhase(left));
    const rightPhase = loopPhaseOrder(classifyLoopPhase(right));
    if (leftPhase !== rightPhase) return leftPhase - rightPhase;
    return left.sequence - right.sequence;
  });
}

export function RunReadableView({
  messages,
  agentEvents,
  agentRun,
  isResolvingApproval = false,
  onResolveApproval,
}: RunReadableViewProps) {
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");
  const cotNodes = buildCotNodes(agentEvents, agentRun, isResolvingApproval, onResolveApproval);
  const grouped = groupNodesByStep(cotNodes);
  const prompt = extractPrompt(agentEvents, messages);
  const reply = extractAssistantReply(agentEvents, messages);
  const duration = formatDuration(estimateRunDuration(agentRun));
  const isRunActive = agentRun ? ["created", "running", "waiting_approval"].includes(agentRun.status) : Boolean(prompt);
  const latestContext = latestEvent(agentEvents, "context_compacted");
  const latestHook = [...agentEvents].reverse().find((event) => event.kind === "runtime_hook" && asString(event.payload.hook) === "model_before");
  const latestAssistantMessage = latestEvent(agentEvents, "assistant_message");
  const latestErrorEvent = latestEvent(agentEvents, "error");
  const latestContextWindow: ContextWindowFields =
    latestHook
      ? contextWindowPayload(latestHook.payload)
      : latestContext
        ? contextWindowPayload(latestContext.payload)
        : {};
  const contextTokens =
    asNumber(latestContextWindow.current_used_tokens) ??
    asNumber(latestContext?.payload.token_estimate) ??
    asNumber(latestHook?.payload.context_token_estimate);
  const promptSize = asNumber(latestHook?.payload.prompt_size);
  const conversationMessages = buildConversationMessages(messages, agentEvents, agentRun);
  const maxStep = Math.max(
    -1,
    ...agentEvents.map((event) => {
      const step = asNumber(event.payload.step);
      return step !== null && step > 0 ? step : -1;
    }),
  );
  const loopCount = maxStep > 0 ? displayLoopNumber(maxStep) : 0;
  const toolCount = agentEvents.filter((event) => event.kind === "tool_call").length;
  const approvalCount = agentEvents.filter((event) => event.kind === "approval_request").length;
  const finishReason = asString(latestAssistantMessage?.payload.finish_reason) || asString(latestErrorEvent?.payload.finish_reason);
  const failureExplanation = runFailureExplanation(agentEvents, agentRun);
  const shouldWarnMissingVerification = agentRun?.status === "completed" && plannedVerificationMissing(agentEvents);
  const interactionWarnings = runInteractionWarnings(agentEvents, agentRun);
  const finalStatusText =
    reply || agentRun?.status === "completed"
      ? reply
      : finishReason === "waiting_approval" || agentRun?.status === "waiting_approval"
        ? "本轮执行已进入审批等待，批准后才会继续。"
        : !agentRun
          ? "消息已发送，正在创建本轮 Run。"
        : agentRun.status === "created" || agentRun.status === "running"
          ? "Agent 正在处理这条消息，最终回复生成后会显示在这里。"
        : finishReason === "timeout"
          ? "本轮因为超时而结束。"
          : finishReason === "max_steps"
            ? "本轮达到最大循环步数后结束。"
            : finishReason === "failed"
              ? failureExplanation || "本轮执行失败。"
        : failureExplanation || "当前还没有生成最终回复。";

  const shouldOpenProcess = agentRun
    ? ["created", "running", "waiting_approval", "failed"].includes(agentRun.status)
    : false;
  const shouldShowRunStatusReply =
    shouldOpenProcess ||
    Boolean(agentRun && ["failed", "cancelled", "canceled"].includes(String(agentRun.status)));
  const debugSummary = buildRunDebugSummary(agentRun, agentEvents);

  async function copyDebugSummary() {
    try {
      await navigator.clipboard.writeText(debugSummary);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
    window.setTimeout(() => setCopyState("idle"), 1600);
  }

  return (
    <div className="mx-auto max-w-[920px] space-y-5">
      {conversationMessages.length ? (
        <section className="space-y-4">
          {conversationMessages.map((message) => (
            <ChatMessageCard key={message.id} message={message} />
          ))}
        </section>
      ) : prompt ? (
        <section className="space-y-4">
          <ChatMessageCard
            message={{
              id: "event-prompt",
              type: "user_message",
              title: "你",
              content: prompt,
              timestamp: agentEvents.find((event) => event.kind === "user_message")?.created_at ?? agentRun?.created_at ?? "",
            }}
          />
        </section>
      ) : null}

      <details className="group overflow-hidden rounded-2xl border border-[var(--border)] bg-[var(--panel-bg)]" open={shouldOpenProcess}>
        <summary className="flex cursor-pointer list-none items-start justify-between gap-4 px-5 py-4">
          <div>
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text)]">
              <BrainCircuit size={18} className="text-[var(--accent)]" />
              本轮执行过程
            </div>
            <p className="mt-2 max-w-2xl text-sm leading-6 text-[var(--muted)]">
              {agentRun?.status === "failed"
                ? "本轮执行失败，下面保留失败前的运行节点和错误原因。"
                : shouldOpenProcess
                ? "Agent 正在处理当前问题，下面会显示真实运行事件。"
                : "已完成的执行细节默认收起，需要排查时再展开查看。"}
            </p>
          </div>
          <div className="flex shrink-0 items-center gap-3">
            <RunStatusBadge status={agentRun?.status} compact />
            <ChevronDown size={18} className="text-[var(--muted)] transition group-open:rotate-180" />
          </div>
        </summary>
        <div className="border-t border-[var(--border)] p-5">
        <div className="flex flex-wrap items-start justify-between gap-4">
          <div>
            <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text)]">
              <BrainCircuit size={18} className="text-[var(--accent)]" />
              Agent 执行流程
            </div>
            <p className="mt-2 max-w-2xl text-sm leading-6 text-[var(--muted)]">
              这里把真实运行事件归纳成 Agent Loop：准备工作、理解输入、模型决策、工具执行、安全审批、观察结果和最终回复。默认只展示关键阶段，点开可看核心细节。
            </p>
          </div>
          <div className="flex flex-wrap gap-2">
            <button
              type="button"
              className={`inline-flex items-center gap-2 rounded-full border px-3 py-2 text-xs hover:bg-[var(--hover)] ${
                copyState === "copied"
                  ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-100"
                  : copyState === "failed"
                    ? "border-rose-400/30 bg-rose-400/10 text-rose-100"
                    : "border-[var(--border)] bg-[var(--card-bg)] text-[var(--muted)]"
              }`}
              onClick={() => void copyDebugSummary()}
              title="复制本轮排查摘要"
            >
              <Copy size={13} />
              {copyState === "copied" ? "已复制" : copyState === "failed" ? "复制失败" : "复制排查摘要"}
            </button>
            <MetricChip label="状态" value={<RunStatusBadge status={agentRun?.status} compact />} />
            <MetricChip label="耗时" value={duration} />
            <MetricChip label="Loop" value={loopCount ? `${loopCount} 轮` : "-"} />
            <MetricChip label="工具" value={`${toolCount} 次`} />
            <MetricChip label="审批" value={`${approvalCount} 次`} />
            <MetricChip label="上下文" value={contextTokens !== null ? `≈ ${contextTokens.toLocaleString()} tokens` : "-"} />
          </div>
        </div>

        <div className="mt-5 space-y-3">
          {cotNodes.length ? (
            <div className="space-y-4">
              {grouped.preflight.length ? (
                <section className="rounded-xl border border-[var(--border)] bg-[var(--card-bg)] p-4">
                  <div className="mb-3 text-xs font-semibold uppercase tracking-[0.12em] text-[var(--subtle)]">
                    {grouped.steps.length ? "准备阶段" : "本轮流程"}
                  </div>
                  <div className="space-y-3">
                    {grouped.preflight.map((node) => (
                      <CotNodeCard key={node.id} node={node} />
                    ))}
                  </div>
                </section>
              ) : null}

              {grouped.steps.map((group) => (
                <details key={`step-${group.step}`} className="group overflow-hidden rounded-xl border border-[var(--border)] bg-[var(--card-bg)]" open>
                  <summary className="flex cursor-pointer list-none items-start justify-between gap-4 px-4 py-4">
                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <span className="text-sm font-semibold text-[var(--text)]">第 {displayLoopNumber(group.step)} 轮 Loop</span>
                        <span className="rounded bg-[var(--chip-bg)] px-2 py-0.5 text-[11px] text-[var(--muted)]">{group.items.length} 个阶段</span>
                      </div>
                      <p className="mt-1 text-sm leading-6 text-[var(--muted)]">{stepSummary(group.items)}</p>
                    </div>
                    <div className="flex shrink-0 items-center gap-2 text-xs text-[var(--muted)]">
                      <Clock3 size={12} />
                      {formatClockTime(group.items[group.items.length - 1]?.timestamp ?? group.items[0]?.timestamp ?? "")}
                      <ChevronDown size={16} className="transition group-open:rotate-180" />
                    </div>
                  </summary>
                  <div className="border-t border-[var(--border)] px-4 py-4">
                    <div className="space-y-3">
                      {group.items.map((node) => (
                        <CotNodeCard key={node.id} node={node} />
                      ))}
                    </div>
                  </div>
                </details>
              ))}

              {grouped.trailing.length ? (
                <section className="rounded-xl border border-[var(--border)] bg-[var(--card-bg)] p-4">
                  <div className="mb-3 text-xs font-semibold uppercase tracking-[0.12em] text-[var(--subtle)]">
                    {grouped.steps.length ? "结束阶段" : "补充节点"}
                  </div>
                  <div className="space-y-3">
                    {grouped.trailing.map((node) => (
                      <CotNodeCard key={node.id} node={node} />
                    ))}
                  </div>
                </section>
              ) : null}
            </div>
          ) : (
            <div className="rounded-xl border border-sky-400/20 bg-sky-400/5 px-4 py-5 text-sm text-sky-100">
              <div className="flex items-center gap-2 font-medium">
                <Clock3 size={15} />
                {isRunActive
                  ? agentRun
                    ? "已发送，正在等待 Agent 开始处理"
                    : "已发送，正在创建 Run"
                  : "当前还没有可展示的执行节点"}
              </div>
              {isRunActive ? (
                <p className="mt-2 leading-6 text-sky-100/75">
                  前端正在持续刷新运行事件。后端返回第一条事件后，这里会逐步展示理解问题、调用工具和生成回复的过程。
                </p>
              ) : null}
            </div>
          )}
        </div>
        </div>
      </details>

      {!conversationMessages.some((message) => message.type === "agent_message" || message.type === "assistant_message") || shouldShowRunStatusReply ? (
      <section className="rounded-2xl border border-[var(--border)] bg-[var(--panel-bg)] p-5">
        <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-[var(--text)]">
          <MessageSquareText size={18} className="text-sky-300" />
          {agentRun?.status === "failed" ? "本轮失败原因" : shouldOpenProcess ? "Agent 回复生成中" : "Agent 回复"}
        </div>
        <div className="whitespace-pre-wrap text-sm leading-7 text-[var(--text)]">
          {finalStatusText}
        </div>
        {shouldWarnMissingVerification ? (
          <div className="mt-4 rounded-lg border border-amber-400/25 bg-amber-400/10 px-3 py-2 text-sm leading-6 text-amber-50">
            计划里包含运行或验证步骤，但本轮事件中没有看到命令执行工具结果。建议继续要求 Agent 运行验证，或让 A 层确保计划步骤不会提前结束。
          </div>
        ) : null}
      </section>
      ) : null}

      {interactionWarnings.length ? (
        <section className="rounded-2xl border border-[var(--border)] bg-[var(--panel-bg)] p-5">
          <div className="mb-3 flex items-center gap-2 text-sm font-semibold text-[var(--text)]">
            <TriangleAlert size={18} className="text-amber-300" />
            本轮需要关注
          </div>
          <div className="space-y-2">
            {interactionWarnings.map((warning) => (
              <div
                key={warning.title}
                className={`rounded-lg border px-3 py-2 text-sm leading-6 ${
                  warning.tone === "error"
                    ? "border-rose-400/25 bg-rose-400/10 text-rose-50"
                    : "border-amber-400/25 bg-amber-400/10 text-amber-50"
                }`}
              >
                <div className="font-medium">{warning.title}</div>
                <div className="mt-1 opacity-80">{warning.body}</div>
              </div>
            ))}
          </div>
        </section>
      ) : null}
    </div>
  );
}

function ChatMessageCard({
  message,
}: {
  message: RunReadableViewProps["messages"][number];
}) {
  const isUser = message.type === "user_message";
  const isAssistant = message.type === "agent_message" || message.type === "assistant_message";
  return (
    <article className={`flex ${isUser ? "justify-end" : "justify-start"}`}>
      <div
        className={`max-w-[78%] rounded-2xl border px-4 py-3 ${
          isUser
            ? "border-sky-400/20 bg-sky-400/10 text-sky-50"
            : "border-[var(--border)] bg-[var(--panel-bg)] text-[var(--text)]"
        }`}
      >
        <div className="mb-2 flex items-center gap-2 text-xs text-current/70">
          {isUser ? <UserRound size={14} /> : <MessageSquareText size={14} />}
          <span>{isUser ? "你" : isAssistant ? "Agent" : message.title}</span>
          {message.timestamp ? <span>{formatClockTime(message.timestamp)}</span> : null}
        </div>
        <div className="whitespace-pre-wrap text-sm leading-7">{message.content}</div>
      </div>
    </article>
  );
}

function CotNodeCard({ node }: { node: CotNode }) {
  const phase = classifyLoopPhase(node);
  return (
    <details className={`group overflow-hidden rounded-xl border ${toneClasses(node.tone)}`}>
      <summary className="flex cursor-pointer list-none items-start justify-between gap-4 px-4 py-4">
        <div className="flex min-w-0 items-start gap-3">
          <span className="mt-0.5 flex h-9 w-9 shrink-0 items-center justify-center rounded-lg bg-black/10">
            <node.Icon size={17} />
          </span>
          <div className="min-w-0">
            <div className="flex flex-wrap items-center gap-2">
              <span className="text-sm font-semibold">{node.title}</span>
              <span className="rounded bg-black/10 px-2 py-0.5 text-[11px] text-current/80">{phaseLabel(phase)}</span>
            </div>
            <p className="mt-1 text-sm leading-6 text-current/85">{node.summary}</p>
          </div>
        </div>
        <div className="flex shrink-0 items-center gap-2 text-xs text-current/70">
          <Clock3 size={12} />
          {formatClockTime(node.timestamp)}
          <ChevronDown size={16} className="transition group-open:rotate-180" />
        </div>
      </summary>
      <div className="border-t border-black/10 px-4 py-4">
        {node.renderExpanded ? (
          node.renderExpanded()
        ) : node.detail ? (
          <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3 text-sm leading-6 text-[var(--text)]">
            {node.detail}
          </div>
        ) : (
          <div className="text-sm text-[var(--muted)]">这个节点没有更多细节。</div>
        )}
      </div>
    </details>
  );
}

function MetricChip({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="rounded-full border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-xs text-[var(--muted)]">
      <span className="mr-1 text-[var(--subtle)]">{label}</span>
      <span className="text-[var(--text)]">{value}</span>
    </div>
  );
}
