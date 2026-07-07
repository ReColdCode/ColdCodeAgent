import type { AgentEvent } from "../../types/chat";
import { JsonPayloadViewer } from "./JsonPayloadViewer";

interface ContextPanelProps {
  events: AgentEvent[];
}

type ContextField = [string, unknown];

function asRecord(value: unknown): Record<string, unknown> {
  return value && typeof value === "object" && !Array.isArray(value) ? (value as Record<string, unknown>) : {};
}

function asNumber(value: unknown) {
  return typeof value === "number" ? value : null;
}

function asStringList(value: unknown) {
  return Array.isArray(value) ? value.map((item) => String(item)).filter(Boolean) : [];
}

function isContextPipelineEvent(kind: string) {
  return ["context_snipped", "context_microcompacted", "context_compacted", "post_compact_cleanup", "context_report_generated"].includes(kind);
}

function isContextEvent(event: AgentEvent) {
  if (isContextPipelineEvent(event.kind)) return true;
  if (event.kind === "memory_context_loaded") return true;
  if (event.kind === "memory_extracted") return true;
  if (event.kind === "model_before") return true;
  if (event.kind !== "runtime_hook") return false;
  const hook = String(event.payload.hook ?? "");
  return hook.includes("memory") || hook.includes("context") || hook.includes("cache") || hook.includes("prompt");
}

function classifyContextEvent(event: AgentEvent) {
  if (event.kind === "context_snipped") return "snip";
  if (event.kind === "context_microcompacted") return "microcompact";
  if (event.kind === "context_compacted") return "compaction";
  if (event.kind === "post_compact_cleanup") return "cleanup";
  if (event.kind === "context_report_generated") return "report";
  if (event.kind === "memory_context_loaded") return "memory_load";
  if (event.kind === "memory_extracted") return "memory_write";
  if (event.kind === "model_before") return "context";
  const hook = String(event.payload.hook ?? "");
  if (
    "prompt_cache_hit_tokens" in event.payload ||
    "prompt_cache_miss_tokens" in event.payload ||
    "prefix_hash" in event.payload ||
    "dynamic_hash" in event.payload ||
    hook.includes("cache") ||
    hook.includes("prompt")
  ) {
    return "prompt_cache";
  }
  if (hook.includes("memory")) return "memory";
  return "context";
}

function summaryTitle(event: AgentEvent) {
  const type = classifyContextEvent(event);
  if (type === "snip") return "已裁剪早期低相关上下文";
  if (type === "microcompact") return "已清理旧工具结果正文";
  if (type === "compaction") return "上下文已压缩";
  if (type === "cleanup") return "已清理压缩相关缓存状态";
  if (type === "report") return "上下文报告已生成";
  if (type === "memory_load") return "记忆加载";
  if (type === "memory_write") return "记忆写入 / 升级";
  if (type === "prompt_cache") return "Prompt Cache";
  if (type === "memory") return "记忆 / 检索";
  return "上下文 / Hook";
}

function listText(value: unknown) {
  return Array.isArray(value) ? value.map((item) => String(item)).filter(Boolean).join("、") : "";
}

function fieldValue(value: unknown) {
  if (value === undefined || value === null || value === "") return "未返回";
  if (typeof value === "boolean") return value ? "是" : "否";
  if (Array.isArray(value)) return value.length ? listText(value) : "空";
  return String(value);
}

function contextFields(event: AgentEvent): ContextField[] {
  const payload = event.payload;
  if (event.kind === "memory_context_loaded") {
    return [
      ["MEMORY.md 索引", payload.memory_index_loaded ?? payload.auto_memory_index_loaded],
      ["注入记忆正文", payload.injected_file_count ?? payload.auto_memory_file_count],
      ["注入文件", payload.injected_memory_files],
      ["候选文件", payload.candidate_memory_files],
      ["会话记忆", payload.session_memory_loaded ?? payload.has_session_memory],
      ["来源", payload.memory_sources],
      ["分类", payload.memory_categories],
    ];
  }
  if (event.kind === "memory_extracted") {
    return [
      ["候选数", payload.candidate_count],
      ["接受数", payload.accepted_count],
      ["写入数", payload.memory_write_count ?? payload.change_count],
      ["文件写入", payload.file_write_count],
      ["跳过数", payload.skipped_count],
      ["记忆层级", payload.memory_scope],
      ["升级原因", payload.promotion_reason],
      ["目标文件", payload.target_memory_files],
      ["分类", payload.memory_categories],
    ];
  }
  if (isContextPipelineEvent(event.kind) || event.kind === "model_before" || event.kind === "runtime_hook") {
    const renderedCount = Array.isArray(payload.context_rendered_messages) ? payload.context_rendered_messages.length : undefined;
    const sectionCount = Array.isArray(payload.context_sections) ? payload.context_sections.length : undefined;
    const contextStrategy = asRecord(payload.context_strategy);
    const snipResult = asRecord(payload.snip_result);
    const microcompactResult = asRecord(payload.microcompact_result);
    const postCompactRestore = asRecord(payload.post_compact_restore) || asRecord(asRecord(payload.diagnostics).post_compact_restore);
    return [
      ["策略模式", contextStrategy.mode],
      ["Snip 已应用", contextStrategy.snip_applied],
      ["Micro 已应用", contextStrategy.microcompact_applied],
      ["Snip 保存 token", snipResult.saved_tokens ?? payload.saved_tokens],
      ["Snip 区间", snipResult.snip_range_count ?? payload.snip_range_count],
      ["工具结果瘦身", microcompactResult.compacted_tool_result_count ?? payload.compacted_tool_result_count],
      ["恢复 section", postCompactRestore.restored_section_count],
      ["上下文窗口", payload.effective_context_window ?? payload.total_context_budget],
      ["已用 token", payload.current_used_tokens],
      ["剩余 token", payload.remaining_tokens],
      ["距自动压缩", payload.remaining_until_auto_compact],
      ["压缩前", payload.used_before_compaction ?? payload.original_tokens],
      ["压缩后", payload.used_after_compaction ?? payload.compacted_tokens],
      ["真实上下文块", renderedCount],
      ["诊断分组数", sectionCount],
      ["hook", payload.hook],
    ];
  }
  return [];
}

function sectionSummary(value: unknown) {
  if (!Array.isArray(value)) return "";
  return value
    .map((item) => {
      if (!item || typeof item !== "object") return String(item);
      const record = item as Record<string, unknown>;
      return [
        sectionTitle(String(record.title || record.key || "")),
        record.present === false ? "本轮没有内容" : "已进入上下文",
        record.summary,
        record.token_estimate ? `${record.token_estimate} tokens` : "",
        record.priority ? `重要性 ${sectionPriority(String(record.priority))}` : "",
        record.authority ? `依据 ${sectionAuthority(String(record.authority))}` : "",
        record.freshness ? `时效 ${sectionFreshness(String(record.freshness))}` : "",
      ]
        .filter(Boolean)
        .join(" · ");
    })
    .filter(Boolean)
    .join("\n");
}

function renderedMessageSummary(value: unknown) {
  if (!Array.isArray(value)) return "";
  return value
    .map((item) => {
      if (!item || typeof item !== "object") return String(item);
      const record = item as Record<string, unknown>;
      const index = record.index ? `第 ${record.index} 块` : "上下文块";
      return [
        index,
        sectionTitle(String(record.title || record.key || "")),
        record.token_estimate ? `${record.token_estimate} tokens` : "",
        record.summary || record.preview,
      ]
        .filter(Boolean)
        .join(" · ");
    })
    .filter(Boolean)
    .join("\n");
}

function sectionTitle(value: string) {
  const map: Record<string, string> = {
    runtime_env: "运行环境",
    system_prompt: "系统提示与规则",
    memory_index: "MEMORY.md 长期记忆索引",
    instruction_rules: "项目/用户规则",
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

function sectionPriority(value: string) {
  return ({ primary: "核心", supporting: "辅助", background: "背景" } as Record<string, string>)[value] ?? value;
}

function sectionAuthority(value: string) {
  const map: Record<string, string> = {
    current_task: "当前任务",
    user_instruction: "用户/项目指令",
    runtime_environment: "运行环境",
    tool_observation: "工具结果",
    user_input: "用户输入",
    summary: "压缩摘要",
    memory: "长期记忆",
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

function sectionFreshness(value: string) {
  return ({ current_run: "本次运行", current_session: "当前会话", historical: "历史长期信息" } as Record<string, string>)[value] ?? value;
}

function StatPill({ label, value, tone = "neutral" }: { label: string; value: string; tone?: "neutral" | "good" | "warn" | "bad" }) {
  const toneClass =
    tone === "good"
      ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-50"
      : tone === "warn"
        ? "border-amber-400/30 bg-amber-400/10 text-amber-50"
        : tone === "bad"
          ? "border-rose-400/30 bg-rose-400/10 text-rose-50"
          : "border-[var(--border)] bg-black/10 text-[var(--text)]";
  return (
    <div className={`rounded-lg border px-3 py-2 ${toneClass}`}>
      <div className="text-[11px] text-[var(--subtle)]">{label}</div>
      <div className="mt-1 text-sm font-medium">{value}</div>
    </div>
  );
}

function MiniList({ title, items, emptyText }: { title: string; items: string[]; emptyText: string }) {
  return (
    <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
      <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">{title}</div>
      {items.length ? (
        <div className="space-y-2">
          {items.slice(0, 8).map((item, index) => (
            <div key={`${item}-${index}`} className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-xs leading-5 text-[var(--text)]">
              {item}
            </div>
          ))}
        </div>
      ) : (
        <div className="text-sm leading-6 text-[var(--muted)]">{emptyText}</div>
      )}
    </div>
  );
}

function renderMemoryLoadSummary(event: AgentEvent) {
  const payload = event.payload;
  const diagnostics = asRecord(payload.diagnostics);
  const autoMemory = asRecord(diagnostics.auto_memory);
  const disabled = payload.memory_disabled_by_user === true || diagnostics.memory_disabled_by_user === true || autoMemory.memory_disabled_by_user === true;
  const indexLoaded = payload.memory_index_loaded === true || payload.auto_memory_index_loaded === true;
  const injectedFiles = asStringList(payload.injected_memory_files);
  const candidateFiles = asStringList(payload.candidate_memory_files);
  const sources = asStringList(payload.memory_sources);
  const categories = asStringList(payload.memory_categories);
  const sessionMemory = payload.session_memory_loaded === true || payload.has_session_memory === true;

  return (
    <div className="mt-3 space-y-3">
      {disabled ? (
        <div className="rounded-lg border border-emerald-400/30 bg-emerald-400/10 px-3 py-2 text-sm leading-6 text-emerald-50">
          本轮用户明确禁用记忆：自动记忆索引、独立记忆正文和会话记忆都不应进入模型上下文。
        </div>
      ) : null}

      <div className="grid gap-2 sm:grid-cols-3">
        <StatPill label="MEMORY.md 索引" value={indexLoaded ? "已加载" : "未加载"} tone={disabled || indexLoaded ? "good" : "warn"} />
        <StatPill label="独立记忆正文" value={`${injectedFiles.length} 个`} tone={disabled || injectedFiles.length === 0 ? "neutral" : "good"} />
        <StatPill label="会话记忆" value={sessionMemory ? "已加载" : "未加载"} tone={disabled && !sessionMemory ? "good" : "neutral"} />
      </div>

      <div className="grid gap-3 lg:grid-cols-2">
        <MiniList title="已注入的独立记忆正文" items={injectedFiles} emptyText="本轮没有读取独立记忆正文。" />
        <MiniList title="候选记忆文件" items={candidateFiles} emptyText="本轮没有候选记忆文件。" />
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        <MiniList title="记忆来源" items={sources} emptyText="后端没有返回来源。" />
        <MiniList title="记忆分类" items={categories} emptyText="后端没有返回分类。" />
      </div>
    </div>
  );
}

function renderMemoryWriteSummary(event: AgentEvent) {
  const payload = event.payload;
  const targetFiles = asStringList(payload.target_memory_files);
  const categories = asStringList(payload.memory_categories);
  const skipReasons = asStringList(payload.skip_reasons);
  const candidateCount = asNumber(payload.candidate_count) ?? 0;
  const acceptedCount = asNumber(payload.accepted_count) ?? asNumber(payload.memory_write_count) ?? 0;
  const fileWriteCount = asNumber(payload.file_write_count) ?? targetFiles.length;
  const skippedCount = asNumber(payload.skipped_count) ?? skipReasons.length;
  const scope = String(payload.memory_scope ?? payload.scope ?? "未返回");

  return (
    <div className="mt-3 space-y-3">
      <div className="grid gap-2 sm:grid-cols-4">
        <StatPill label="候选" value={`${candidateCount}`} />
        <StatPill label="接受" value={`${acceptedCount}`} tone={acceptedCount > 0 ? "good" : "neutral"} />
        <StatPill label="文件写入" value={`${fileWriteCount}`} tone={fileWriteCount > 0 ? "good" : "neutral"} />
        <StatPill label="跳过" value={`${skippedCount}`} tone={skippedCount > 0 ? "warn" : "neutral"} />
      </div>
      <div className="grid gap-3 lg:grid-cols-2">
        <MiniList title={`目标记忆文件（${scope}）`} items={targetFiles} emptyText="本轮没有写入独立记忆文件。" />
        <MiniList title="跳过原因" items={skipReasons} emptyText="后端没有返回跳过原因。" />
      </div>
      <MiniList title="记忆分类" items={categories} emptyText="后端没有返回分类。" />
    </div>
  );
}

function renderContextPipelineSummary(event: AgentEvent) {
  if (!isContextPipelineEvent(event.kind)) return null;
  const payload = event.payload;
  const strategy = asRecord(payload.context_strategy);
  const snipResult = asRecord(payload.snip_result);
  const microcompactResult = asRecord(payload.microcompact_result);
  const diagnostics = asRecord(payload.diagnostics);
  const restore = asRecord(payload.post_compact_restore) || asRecord(diagnostics.post_compact_restore);
  const cleanedItems = asStringList(payload.cleaned_items);
  const restoredSections = asStringList(restore.restored_sections);
  const restoredFiles = asStringList(restore.restored_files);
  const restoredAttachments = asStringList(restore.restored_attachments);
  const restoredToolOutputs = asStringList(restore.restored_tool_outputs);
  const rawReportFields: Array<[string, unknown]> = [
    ["大结果节省", payload.large_result_storage_savings],
    ["Snip 节省", payload.snip_savings ?? snipResult.saved_tokens],
    ["Micro 节省", payload.microcompact_savings ?? microcompactResult.saved_tokens],
    ["自动压缩阈值", payload.auto_compact_threshold],
    ["距自动压缩", payload.remaining_until_auto_compact],
  ];
  const reportFields = rawReportFields.filter(([, value]) => value !== undefined && value !== null);

  return (
    <div className="mt-3 space-y-3">
      <div className="grid gap-2 sm:grid-cols-3">
        <StatPill label="策略模式" value={fieldValue(strategy.mode)} />
        <StatPill label="Snip" value={fieldValue(strategy.snip_applied ?? payload.snip_applied)} tone={strategy.snip_applied || payload.snip_applied ? "good" : "neutral"} />
        <StatPill
          label="Micro-Compact"
          value={fieldValue(strategy.microcompact_applied ?? payload.microcompact_applied)}
          tone={strategy.microcompact_applied || payload.microcompact_applied ? "good" : "neutral"}
        />
      </div>
      {event.kind === "context_snipped" ? (
        <div className="grid gap-2 sm:grid-cols-3">
          <StatPill label="裁剪区间" value={fieldValue(snipResult.snip_range_count ?? payload.snip_range_count)} />
          <StatPill label="节省 token" value={fieldValue(snipResult.saved_tokens ?? payload.saved_tokens)} tone="good" />
          <StatPill label="诊断来源" value={fieldValue(asRecord(snipResult.diagnostics).source ?? asRecord(diagnostics.snip_result).source)} />
        </div>
      ) : null}
      {event.kind === "context_microcompacted" ? (
        <div className="grid gap-2 sm:grid-cols-3">
          <StatPill label="瘦身工具结果" value={fieldValue(microcompactResult.compacted_tool_result_count ?? payload.compacted_tool_result_count)} />
          <StatPill label="节省 token" value={fieldValue(microcompactResult.saved_tokens ?? payload.saved_tokens)} tone="good" />
          <StatPill label="保留策略" value={fieldValue(microcompactResult.retain_policy ?? payload.retain_policy)} />
        </div>
      ) : null}
      {event.kind === "context_compacted" ? (
        <div className="grid gap-3 lg:grid-cols-2">
          <MiniList title="压缩后恢复的 section" items={restoredSections} emptyText="后端没有返回 restored_sections。" />
          <MiniList title="恢复的文件/附件/工具输出" items={[...restoredFiles, ...restoredAttachments, ...restoredToolOutputs]} emptyText="后端没有返回恢复项目。" />
        </div>
      ) : null}
      {event.kind === "post_compact_cleanup" ? <MiniList title="清理的缓存状态" items={cleanedItems} emptyText="后端没有返回 cleaned_items。" /> : null}
      {event.kind === "context_report_generated" && reportFields.length ? (
        <div className="grid gap-2 sm:grid-cols-3">
          {reportFields.map(([label, value]) => (
            <StatPill key={label} label={label} value={fieldValue(value)} />
          ))}
        </div>
      ) : null}
    </div>
  );
}

export function ContextPanel({ events }: ContextPanelProps) {
  const contextEvents = events.filter(isContextEvent);

  if (!contextEvents.length) {
    return <div className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4 text-sm text-[var(--muted)]">还没有上下文压缩、记忆或 prompt cache 事件。</div>;
  }

  return (
    <div className="space-y-3">
      {contextEvents.map((event) => (
        <section key={event.id} className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-4">
          <div className="mb-2 flex items-center justify-between gap-2">
            <div className="text-sm font-semibold">{summaryTitle(event)}</div>
            <span className="rounded bg-[var(--chip-bg)] px-2 py-1 text-xs text-[var(--muted)]">#{event.sequence}</span>
          </div>
          {event.content ? <p className="mb-3 text-sm leading-6 text-[var(--muted)]">{event.content}</p> : null}
          <div className="grid grid-cols-2 gap-2 text-xs text-[var(--muted)]">
            {contextFields(event)
              .filter(([, value]) => value !== undefined)
              .slice(0, 12)
              .map(([label, value]) => (
                <div key={String(label)} className="min-w-0">
                  <span className="text-[var(--subtle)]">{label}：</span>
                  <span className="break-words">{fieldValue(value)}</span>
                </div>
              ))}
            {"original_tokens" in event.payload ? <div>原 token：{String(event.payload.original_tokens)}</div> : null}
            {"compacted_tokens" in event.payload ? <div>压缩后：{String(event.payload.compacted_tokens)}</div> : null}
            {"message_count" in event.payload ? <div>消息数：{String(event.payload.message_count)}</div> : null}
            {"reason" in event.payload ? <div>原因：{String(event.payload.reason)}</div> : null}
            {"prompt_cache_hit_tokens" in event.payload ? <div>命中 token：{String(event.payload.prompt_cache_hit_tokens)}</div> : null}
            {"prompt_cache_miss_tokens" in event.payload ? <div>未命中 token：{String(event.payload.prompt_cache_miss_tokens)}</div> : null}
            {"prefix_hash" in event.payload ? <div>prefix hash：{String(event.payload.prefix_hash).slice(0, 12)}</div> : null}
            {"dynamic_hash" in event.payload ? <div>dynamic hash：{String(event.payload.dynamic_hash).slice(0, 12)}</div> : null}
            {"expected_hit" in event.payload ? <div>预期命中：{String(event.payload.expected_hit)}</div> : null}
            {"break_reasons" in event.payload ? (
              <div>失效原因：{Array.isArray(event.payload.break_reasons) ? event.payload.break_reasons.join(", ") : String(event.payload.break_reasons)}</div>
            ) : null}
            {"memory_key" in event.payload ? <div>记忆 key：{String(event.payload.memory_key)}</div> : null}
            {"hook" in event.payload ? <div>hook：{String(event.payload.hook)}</div> : null}
          </div>
          {event.kind === "memory_context_loaded" ? renderMemoryLoadSummary(event) : null}
          {event.kind === "memory_extracted" ? renderMemoryWriteSummary(event) : null}
          {renderContextPipelineSummary(event)}
          {renderedMessageSummary(event.payload.context_rendered_messages) || sectionSummary(event.payload.context_sections) ? (
            <div className="mt-3 rounded-lg border border-[var(--border)] bg-black/10 p-3">
              <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">最终送入模型的上下文消息块</div>
              <pre className="whitespace-pre-wrap text-xs leading-5 text-[var(--muted)]">
                {renderedMessageSummary(event.payload.context_rendered_messages) || sectionSummary(event.payload.context_sections)}
              </pre>
            </div>
          ) : null}
          <div className="mt-3">
            <JsonPayloadViewer value={event.payload} title="Context Payload" />
          </div>
        </section>
      ))}
    </div>
  );
}
