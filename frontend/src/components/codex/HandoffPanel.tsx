import { ArrowRight, Check, ClipboardCopy, Info, Loader2, RefreshCw, Save, ShieldCheck, X } from "lucide-react";
import { useEffect, useMemo, useState } from "react";

import type { HandoffPackage, HandoffPackageContent, HandoffStatus } from "../../types/chat";

export interface HandoffPanelProps {
  handoff: HandoffPackage | null;
  isOpen: boolean;
  isGenerating?: boolean;
  isSaving?: boolean;
  isCreatingSession?: boolean;
  error?: string;
  onClose: () => void;
  onGenerate: () => Promise<unknown> | void;
  onSave: (handoffId: string, input: { title: string; status: HandoffStatus; content: HandoffPackageContent }) => Promise<unknown> | void;
  onCreateSession: (handoffId: string) => Promise<unknown> | void;
}

type ListField = keyof Pick<
  HandoffPackageContent,
  "completed" | "pending" | "decisions" | "files" | "commands" | "risks" | "next_steps"
>;

const listFields: Array<{ key: ListField; label: string; placeholder: string }> = [
  { key: "completed", label: "已完成", placeholder: "已经完成的动作，每行一条" },
  { key: "pending", label: "待完成", placeholder: "还没完成的事项，每行一条" },
  { key: "decisions", label: "关键决策", placeholder: "重要判断、约束或取舍，每行一条" },
  { key: "files", label: "相关文件", placeholder: "涉及的文件路径，每行一条" },
  { key: "commands", label: "相关命令", placeholder: "运行过或后续需要运行的命令，每行一条" },
  { key: "risks", label: "风险提醒", placeholder: "需要新线程小心验证的风险，每行一条" },
  { key: "next_steps", label: "下一步", placeholder: "建议新线程接着做什么，每行一条" },
];

function emptyContent(): HandoffPackageContent {
  return {
    goal: "",
    current_state: "",
    completed: [],
    pending: [],
    decisions: [],
    files: [],
    commands: [],
    risks: [],
    next_steps: [],
  };
}

function linesToList(value: string) {
  return value
    .split(/\r?\n/)
    .map((line) => line.trim())
    .filter(Boolean);
}

function listToLines(value: string[]) {
  return value.join("\n");
}

function statusLabel(status: HandoffStatus) {
  const map: Record<HandoffStatus, string> = {
    draft: "草稿",
    confirmed: "已确认",
    used: "已使用",
    archived: "已归档",
  };
  return map[status] ?? status;
}

function handoffQuality(content: HandoffPackageContent) {
  const missing: string[] = [];
  if (!content.goal.trim()) missing.push("目标");
  if (!content.current_state.trim()) missing.push("当前状态");
  if (!content.completed.length) missing.push("已完成");
  if (!content.pending.length) missing.push("待完成");
  if (!content.files.length) missing.push("相关文件");
  if (!content.next_steps.length) missing.push("下一步");
  if (!content.risks.length) missing.push("风险提醒");
  return missing;
}

function handoffQualityScore(content: HandoffPackageContent) {
  const checks = [
    Boolean(content.goal.trim()),
    Boolean(content.current_state.trim()),
    Boolean(content.completed.length),
    Boolean(content.pending.length),
    Boolean(content.files.length),
    Boolean(content.commands.length),
    Boolean(content.risks.length),
    Boolean(content.next_steps.length),
  ];
  const passed = checks.filter(Boolean).length;
  return Math.round((passed / checks.length) * 100);
}

function relayPrompt(content: HandoffPackageContent) {
  const next = content.next_steps.slice(0, 3).map((item) => `- ${item}`).join("\n");
  return [
    "请先阅读交接包，不要盲目继续旧线程动作。",
    "第一步请先复核当前项目状态，优先使用只读工具确认相关文件、命令结果和风险是否仍然成立。",
    content.goal ? `目标：${content.goal}` : "",
    content.current_state ? `当前状态：${content.current_state}` : "",
    next ? `建议下一步：\n${next}` : "",
    "复核完成后，请告诉我你准备怎么继续；除非我明确要求，不要直接写文件或进入审批。",
  ]
    .filter(Boolean)
    .join("\n");
}

export function HandoffPanel({
  handoff,
  isOpen,
  isGenerating = false,
  isSaving = false,
  isCreatingSession = false,
  error = "",
  onClose,
  onGenerate,
  onSave,
  onCreateSession,
}: HandoffPanelProps) {
  const [title, setTitle] = useState("");
  const [status, setStatus] = useState<HandoffStatus>("draft");
  const [content, setContent] = useState<HandoffPackageContent>(emptyContent);
  const [copyState, setCopyState] = useState<"idle" | "copied" | "failed">("idle");

  useEffect(() => {
    if (!handoff) {
      setTitle("");
      setStatus("draft");
      setContent(emptyContent());
      return;
    }
    setTitle(handoff.title);
    setStatus(handoff.status);
    setContent({
      ...emptyContent(),
      ...handoff.content,
    });
  }, [handoff]);

  const sectionCount = useMemo(
    () =>
      [
        content.goal,
        content.current_state,
        ...listFields.flatMap((field) => content[field.key]),
      ].filter((item) => item.trim()).length,
    [content],
  );
  const missingFields = useMemo(() => handoffQuality(content), [content]);
  const qualityScore = useMemo(() => handoffQualityScore(content), [content]);
  const starterPrompt = useMemo(() => relayPrompt(content), [content]);

  if (!isOpen) return null;

  function updateListField(key: ListField, value: string) {
    setContent((current) => ({
      ...current,
      [key]: linesToList(value),
    }));
  }

  const canUse = Boolean(handoff) && status !== "used" && !isSaving && !isCreatingSession;

  async function copyStarterPrompt() {
    try {
      await navigator.clipboard.writeText(starterPrompt);
      setCopyState("copied");
    } catch {
      setCopyState("failed");
    }
    window.setTimeout(() => setCopyState("idle"), 1500);
  }

  return (
    <div className="absolute inset-y-0 right-0 z-30 flex w-[460px] max-w-[calc(100vw-24px)] flex-col border-l border-[var(--border)] bg-[var(--panel-bg)] shadow-2xl">
      <header className="flex h-[62px] shrink-0 items-center justify-between border-b border-[var(--border)] px-5">
        <div className="min-w-0">
          <div className="text-sm font-semibold text-[var(--text)]">线程交接包</div>
          <p className="mt-1 truncate text-xs text-[var(--muted)]">
            把当前线程的目标、状态和下一步交给新线程，不等同于长期记忆。
          </p>
        </div>
        <button type="button" title="关闭" aria-label="关闭交接包" className="icon-soft" onClick={onClose}>
          <X size={17} />
        </button>
      </header>

      {error ? (
        <div className="border-b border-rose-500/20 bg-rose-500/10 px-5 py-3 text-sm leading-6 text-rose-100">
          {error}
        </div>
      ) : null}

      <div className="min-h-0 flex-1 overflow-auto px-5 py-5">
        {!handoff ? (
          <div className="rounded-xl border border-[var(--border)] bg-[var(--card-bg)] p-5">
            <div className="text-sm font-semibold text-[var(--text)]">还没有交接包</div>
            <p className="mt-2 text-sm leading-6 text-[var(--muted)]">
              生成后可以先检查和编辑，再用它创建一个带背景的新线程。交接包只用于这次接力，不会自动写入长期记忆。
            </p>
            <div className="mt-4 space-y-2 rounded-lg border border-sky-400/20 bg-sky-400/5 p-3 text-sm leading-6 text-sky-50">
              <div className="flex items-center gap-2 font-medium">
                <Info size={15} />
                推荐写清楚这些内容
              </div>
              <p className="text-sky-50/75">目标、当前状态、已完成、待完成、相关文件、风险和下一步。新线程会先验证当前项目状态，再继续执行。</p>
            </div>
            <button
              type="button"
              className="mt-4 inline-flex h-9 items-center gap-2 rounded-md bg-[var(--send-bg)] px-3 text-sm text-[var(--send-text)] disabled:opacity-50"
              onClick={() => void onGenerate()}
              disabled={isGenerating}
            >
              {isGenerating ? <Loader2 size={15} className="animate-spin" /> : <RefreshCw size={15} />}
              生成交接包
            </button>
          </div>
        ) : (
          <div className="space-y-4">
            <div className="rounded-xl border border-[var(--border)] bg-[var(--card-bg)] p-4">
              <div className="flex items-center justify-between gap-3">
                <div>
                  <div className="text-xs text-[var(--subtle)]">当前状态</div>
                  <div className="mt-1 text-sm text-[var(--text)]">{statusLabel(handoff.status)}</div>
                </div>
                <div className="flex items-center gap-2">
                  <div className="rounded-full border border-[var(--border)] bg-[var(--chip-bg)] px-3 py-1 text-xs text-[var(--muted)]">
                    {sectionCount} 条信息
                  </div>
                  <div className={`rounded-full border px-3 py-1 text-xs ${
                    qualityScore >= 80
                      ? "border-emerald-400/25 bg-emerald-400/10 text-emerald-50"
                      : qualityScore >= 55
                        ? "border-amber-400/25 bg-amber-400/10 text-amber-50"
                        : "border-rose-400/25 bg-rose-400/10 text-rose-50"
                  }`}>
                    完整度 {qualityScore}%
                  </div>
                </div>
              </div>
              <div className="mt-3 rounded-lg border border-sky-400/20 bg-sky-400/5 px-3 py-2 text-xs leading-5 text-sky-50">
                交接包是一次性接力上下文，不是长期记忆，也不是绝对事实。新线程应先复核当前文件和工具结果，再继续执行。
              </div>
              {missingFields.length ? (
                <div className="mt-3 rounded-lg border border-amber-400/25 bg-amber-400/10 px-3 py-2 text-xs leading-5 text-amber-50">
                  建议补全：{missingFields.join("、")}。这些信息越清楚，新线程越不容易误解任务。
                </div>
              ) : (
                <div className="mt-3 flex items-center gap-2 rounded-lg border border-emerald-400/20 bg-emerald-400/10 px-3 py-2 text-xs leading-5 text-emerald-50">
                  <ShieldCheck size={14} />
                  关键字段已比较完整，适合创建接力线程。
                </div>
              )}
              {handoff.target_session_id ? (
                <div className="mt-3 rounded-lg border border-emerald-500/20 bg-emerald-500/10 px-3 py-2 text-xs leading-5 text-emerald-100">
                  已创建接力线程：{handoff.target_session_id}
                </div>
              ) : null}
            </div>

            <div className="rounded-xl border border-[var(--border)] bg-[var(--card-bg)] p-4">
              <div className="mb-3 flex items-center justify-between gap-3">
                <div>
                  <div className="text-sm font-semibold text-[var(--text)]">接力开场提示</div>
                  <p className="mt-1 text-xs leading-5 text-[var(--muted)]">
                    新线程第一轮建议先验证当前项目状态，再决定是否继续执行。
                  </p>
                </div>
                <button
                  type="button"
                  className={`inline-flex h-8 shrink-0 items-center gap-2 rounded-md border px-2 text-xs hover:bg-[var(--hover)] ${
                    copyState === "copied"
                      ? "border-emerald-400/30 bg-emerald-400/10 text-emerald-50"
                      : copyState === "failed"
                        ? "border-rose-400/30 bg-rose-400/10 text-rose-50"
                        : "border-[var(--border)] text-[var(--muted)]"
                  }`}
                  onClick={() => void copyStarterPrompt()}
                >
                  <ClipboardCopy size={13} />
                  {copyState === "copied" ? "已复制" : copyState === "failed" ? "复制失败" : "复制提示"}
                </button>
              </div>
              <div className="rounded-lg border border-[var(--border)] bg-black/10 px-3 py-2 text-xs leading-6 text-[var(--muted)]">
                {starterPrompt}
              </div>
            </div>

            <label className="block">
              <span className="text-xs font-medium text-[var(--muted)]">标题</span>
              <input
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                className="mt-2 h-10 w-full rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 text-sm outline-none focus:border-[var(--accent)]"
              />
            </label>

            <label className="block">
              <span className="text-xs font-medium text-[var(--muted)]">目标</span>
              <textarea
                value={content.goal}
                onChange={(event) => setContent((current) => ({ ...current, goal: event.target.value }))}
                rows={3}
                className="mt-2 w-full resize-none rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-sm leading-6 outline-none focus:border-[var(--accent)]"
                placeholder="新线程需要继续完成什么"
              />
            </label>

            <label className="block">
              <span className="text-xs font-medium text-[var(--muted)]">当前状态</span>
              <textarea
                value={content.current_state}
                onChange={(event) => setContent((current) => ({ ...current, current_state: event.target.value }))}
                rows={4}
                className="mt-2 w-full resize-none rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-sm leading-6 outline-none focus:border-[var(--accent)]"
                placeholder="现在做到哪一步，当前页面/后端/测试是什么状态"
              />
            </label>

            {listFields.map((field) => (
              <label key={field.key} className="block">
                <span className="text-xs font-medium text-[var(--muted)]">{field.label}</span>
                <textarea
                  value={listToLines(content[field.key])}
                  onChange={(event) => updateListField(field.key, event.target.value)}
                  rows={3}
                  className="mt-2 w-full resize-none rounded-lg border border-[var(--border)] bg-[var(--card-bg)] px-3 py-2 text-sm leading-6 outline-none focus:border-[var(--accent)]"
                  placeholder={field.placeholder}
                />
              </label>
            ))}
          </div>
        )}
      </div>

      <footer className="shrink-0 border-t border-[var(--border)] px-5 py-4">
        {handoff ? (
          <div className="flex flex-wrap justify-end gap-2">
            <button
              type="button"
              className="inline-flex h-9 items-center gap-2 rounded-md border border-[var(--border)] px-3 text-sm text-[var(--text)] hover:bg-[var(--hover)] disabled:opacity-50"
              onClick={() => void onGenerate()}
              disabled={isGenerating || isSaving || isCreatingSession}
            >
              {isGenerating ? <Loader2 size={15} className="animate-spin" /> : <RefreshCw size={15} />}
              重新生成
            </button>
            <button
              type="button"
              className="inline-flex h-9 items-center gap-2 rounded-md border border-[var(--border)] px-3 text-sm text-[var(--text)] hover:bg-[var(--hover)] disabled:opacity-50"
              onClick={() => void onSave(handoff.id, { title, status: "confirmed", content })}
              disabled={isSaving || isCreatingSession}
            >
              {isSaving ? <Loader2 size={15} className="animate-spin" /> : <Save size={15} />}
              保存确认
            </button>
            <button
              type="button"
              className="inline-flex h-9 items-center gap-2 rounded-md bg-[var(--send-bg)] px-3 text-sm text-[var(--send-text)] disabled:opacity-50"
              onClick={async () => {
                if (!handoff) return;
                await onSave(handoff.id, { title, status: "confirmed", content });
                await onCreateSession(handoff.id);
              }}
              disabled={!canUse}
            >
              {isCreatingSession ? <Loader2 size={15} className="animate-spin" /> : <ArrowRight size={15} />}
              保存并接力
            </button>
          </div>
        ) : (
          <div className="flex items-center gap-2 text-xs leading-5 text-[var(--muted)]">
            <Check size={14} />
            交接包会保留在项目数据库里，供新线程一次性接手使用。
          </div>
        )}
      </footer>
    </div>
  );
}
