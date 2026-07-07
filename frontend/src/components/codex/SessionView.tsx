import { File, GitBranchPlus, Image, ListChecks, Loader2, MoreHorizontal, Paperclip, Plus, Send, Square, Target, Terminal, X } from "lucide-react";
import { type ChangeEvent, type ClipboardEvent, useRef, useState } from "react";

import { useUiStore, type ComposerAttachment } from "../../store/uiStore";
import type { AgentEvent, AgentRun, HandoffPackage } from "../../types/chat";
import type { ActiveSession } from "./CodexDesktopShell";
import { HandoffPanel, type HandoffPanelProps } from "./HandoffPanel";
import { RunInspectorPanel } from "./RunInspectorPanel";
import { RunReadableView } from "./RunReadableView";
import { RunStatusBadge } from "./RunStatusBadge";

interface SessionViewProps {
  session: ActiveSession;
  isLoading: boolean;
  onAppendMessage: (sessionId: string, prompt: string, attachments: ComposerAttachment[]) => Promise<unknown> | void;
  onRenameSession: (sessionId: string, title: string) => Promise<unknown> | void;
  onDeleteSession: (sessionId: string) => Promise<unknown> | void;
  agentRun?: AgentRun | null;
  agentEvents?: AgentEvent[];
  streamError?: string;
  isResolvingApproval?: boolean;
  onResolveApproval?: (runId: string, approved: boolean) => Promise<unknown> | void;
  isCancellingRun?: boolean;
  onCancelRun?: (runId: string) => Promise<unknown> | void;
  isSubmittingMessage?: boolean;
  handoff?: HandoffPackage | null;
  handoffOpen?: boolean;
  handoffError?: string;
  isGeneratingHandoff?: boolean;
  isSavingHandoff?: boolean;
  isCreatingHandoffSession?: boolean;
  onOpenHandoff?: () => void;
  onCloseHandoff?: () => void;
  onGenerateHandoff?: (sessionId: string) => Promise<unknown> | void;
  onSaveHandoff?: HandoffPanelProps["onSave"];
  onCreateHandoffSession?: (handoffId: string) => Promise<unknown> | void;
}

export function SessionView({
  session,
  isLoading,
  onAppendMessage,
  onRenameSession,
  onDeleteSession,
  agentRun,
  agentEvents = [],
  streamError = "",
  isResolvingApproval = false,
  onResolveApproval,
  isCancellingRun = false,
  onCancelRun,
  isSubmittingMessage = false,
  handoff = null,
  handoffOpen = false,
  handoffError = "",
  isGeneratingHandoff = false,
  isSavingHandoff = false,
  isCreatingHandoffSession = false,
  onOpenHandoff,
  onCloseHandoff,
  onGenerateHandoff,
  onSaveHandoff,
  onCreateHandoffSession,
}: SessionViewProps) {
  const [draft, setDraft] = useState("");
  const [menuOpen, setMenuOpen] = useState(false);
  const [composerMenuOpen, setComposerMenuOpen] = useState(false);
  const [inspectorOpen, setInspectorOpen] = useState(false);
  const [attachments, setAttachments] = useState<ComposerAttachment[]>([]);
  const toggleTerminal = useUiStore((state) => state.toggleTerminal);
  const modeType = useUiStore((state) => state.homeModeType);
  const setModeType = useUiStore((state) => state.setHomeModeType);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  async function submit() {
    if ((!draft.trim() && !attachments.length) || isSubmittingMessage) return;
    const prompt = draft.trim() || "请分析附件";
    const pendingAttachments = attachments;
    const modePrompt =
      modeType === "plan"
        ? `请以计划模式处理以下请求：\n${prompt}`
        : modeType === "goal"
          ? `请以目标模式持续推进以下请求：\n${prompt}`
          : prompt;
    setDraft("");
    setAttachments([]);
    setComposerMenuOpen(false);
    for (const attachment of pendingAttachments) {
      if (attachment.previewUrl) URL.revokeObjectURL(attachment.previewUrl);
    }
    await onAppendMessage(session.id, modePrompt, pendingAttachments);
  }

  async function rename() {
    const title = window.prompt("请输入新的会话名称", session.title);
    if (title) await onRenameSession(session.id, title);
    setMenuOpen(false);
  }

  async function remove() {
    if (!window.confirm("确定要删除这个线程对话吗？")) return;
    await onDeleteSession(session.id);
    setMenuOpen(false);
  }

  const canCancel = agentRun?.status === "running";
  const isBlankThread = !session.messages.length && !agentRun && !agentEvents.length;
  const canUseHandoff = session.source === "后端" && Boolean(onGenerateHandoff && onSaveHandoff && onCreateHandoffSession);

  function fileToAttachment(file: File): ComposerAttachment {
    const isImage = file.type.startsWith("image/");
    return {
      id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
      name: file.name,
      type: file.type || "application/octet-stream",
      size: file.size,
      kind: isImage ? "image" : "file",
      file,
      previewUrl: isImage ? URL.createObjectURL(file) : undefined,
    };
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    if (files.length) {
      setAttachments((current) => [...current, ...files.map((file) => fileToAttachment(file))]);
      inputRef.current?.focus();
    }
    event.target.value = "";
  }

  function handlePaste(event: ClipboardEvent<HTMLTextAreaElement>) {
    const files = Array.from(event.clipboardData.files ?? []);
    const imageFiles = files.filter((file) => file.type.startsWith("image/"));
    if (!imageFiles.length) return;
    setAttachments((current) => [...current, ...imageFiles.map((file) => fileToAttachment(file))]);
    event.preventDefault();
    inputRef.current?.focus();
  }

  function formatSize(size: number) {
    if (size < 1024) return `${size} B`;
    if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
    return `${(size / 1024 / 1024).toFixed(1)} MB`;
  }

  const modeSummary =
    modeType === "plan"
      ? { label: "计划模式", Icon: ListChecks }
      : modeType === "goal"
        ? { label: "目标模式", Icon: Target }
        : null;

  return (
    <section className="flex h-full min-h-0">
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="flex h-[62px] shrink-0 items-center justify-between border-b border-[var(--border)] px-5">
          <div className="min-w-0">
            <div className="flex items-center gap-3">
              <h2 className="truncate text-base font-semibold">{session.title}</h2>
              {agentRun ? <RunStatusBadge status={agentRun.status} /> : null}
            </div>
            <p className="mt-1 text-xs text-[var(--muted)]">
              {session.handoffPackageId
                ? `接力线程 · 已带入交接包 ${session.handoffPackageId}`
                : agentRun
                  ? `${session.source} · 正在这个线程中继续对话`
                  : "输入第一条消息后开始运行"}
            </p>
            {session.handoffPackageId ? (
              <p className="mt-1 max-w-2xl truncate text-xs text-sky-200/80">
                交接包只作为本线程的接力背景，执行前仍应重新检查当前项目状态。
              </p>
            ) : null}
          </div>
          <div className="relative flex items-center gap-2">
            {canCancel && onCancelRun ? (
              <button
                type="button"
                title="取消当前 Run"
                aria-label="取消当前 Run"
                className="inline-flex h-9 items-center gap-2 rounded-md border border-rose-500/30 px-3 text-sm text-rose-200 hover:bg-rose-500/10"
                onClick={() => void onCancelRun(agentRun.id)}
                disabled={isCancellingRun}
              >
                {isCancellingRun ? <Loader2 size={15} className="animate-spin" /> : <Square size={14} />}
                取消
              </button>
            ) : null}
            <button type="button" title="终端" aria-label="终端" className="icon-soft" onClick={toggleTerminal}>
              <Terminal size={17} />
            </button>
            {canUseHandoff ? (
              <button
                type="button"
                title="线程交接"
                aria-label="线程交接"
                className={`icon-soft ${handoffOpen ? "bg-[var(--active)] text-[var(--text)]" : ""}`}
                onClick={() => onOpenHandoff?.()}
              >
                <GitBranchPlus size={17} />
              </button>
            ) : null}
            <button
              type="button"
              title="调试观察器"
              aria-label="调试观察器"
              className={`icon-soft ${inspectorOpen ? "bg-[var(--active)] text-[var(--text)]" : ""}`}
              onClick={() => setInspectorOpen((open) => !open)}
            >
              <ListChecks size={17} />
            </button>
            <button
              type="button"
              title="更多"
              aria-label="更多"
              className="icon-soft"
              onClick={() => setMenuOpen(!menuOpen)}
            >
              <MoreHorizontal size={18} />
            </button>
            {menuOpen ? (
              <div className="absolute right-0 top-10 z-20 w-44 rounded-lg border border-[var(--border)] bg-[var(--panel-bg)] p-1 text-sm shadow-xl">
                <button className="menu-item" type="button" onClick={() => void rename()}>
                  重命名
                </button>
                <button className="menu-item text-rose-300" type="button" onClick={() => void remove()}>
                  删除线程对话
                </button>
              </div>
            ) : null}
          </div>
        </header>

        {streamError ? (
          <div className="border-b border-amber-500/20 bg-amber-500/10 px-5 py-2 text-sm text-amber-100">
            {streamError}
          </div>
        ) : null}

        <div className="min-h-0 flex-1 overflow-auto px-6 py-6 xl:px-8">
          {isLoading ? <div className="mb-4 text-sm text-[var(--muted)]">正在加载会话内容...</div> : null}
          {isBlankThread ? (
            <div className="mx-auto flex h-full max-w-[920px] items-center justify-center">
              <div className="max-w-md text-center">
                <div className="text-base font-semibold text-[var(--text)]">开始一个新的线程</div>
                <p className="mt-2 text-sm leading-6 text-[var(--muted)]">
                  这里还没有任何运行内容。发送第一条消息后，系统会创建 Run，并在这里展示执行过程和最终回复。
                </p>
              </div>
            </div>
          ) : (
            <RunReadableView
              messages={session.messages}
              agentEvents={agentEvents}
              agentRun={agentRun}
              isResolvingApproval={isResolvingApproval}
              onResolveApproval={onResolveApproval}
            />
          )}
        </div>

        <div className="shrink-0 border-t border-[var(--border)] px-6 py-4 xl:px-8">
          <div className="relative mx-auto max-w-[920px] rounded-2xl bg-[var(--composer-bg)]">
            {isSubmittingMessage ? (
              <div className="border-b border-sky-400/20 bg-sky-400/10 px-4 py-2 text-sm text-sky-100">
                正在提交这条消息，Agent 可能需要几十秒到几分钟才能返回。你现在看到的是后端真实运行中的等待状态。
              </div>
            ) : null}
            {attachments.length ? (
              <div className="flex flex-wrap gap-2 border-b border-[var(--border-soft)] px-4 py-3">
                {attachments.map((attachment) => (
                  <div
                    key={attachment.id}
                    className="flex max-w-[260px] items-center gap-2 rounded-lg bg-[var(--chip-bg)] px-3 py-2 text-sm text-[var(--muted)]"
                  >
                    {attachment.kind === "image" && attachment.previewUrl ? (
                      <img src={attachment.previewUrl} alt={attachment.name} className="h-8 w-8 rounded object-cover" />
                    ) : attachment.kind === "image" ? (
                      <Image size={16} />
                    ) : (
                      <File size={16} />
                    )}
                    <span className="min-w-0 flex-1 truncate">
                      {attachment.name}
                      <span className="ml-2 text-xs text-[var(--subtle)]">{formatSize(attachment.size)}</span>
                    </span>
                    <button
                      type="button"
                      title="移除附件"
                      aria-label="移除附件"
                      onClick={() =>
                        setAttachments((current) => {
                          const next = current.filter((item) => item.id !== attachment.id);
                          if (attachment.previewUrl) URL.revokeObjectURL(attachment.previewUrl);
                          return next;
                        })
                      }
                      className="text-[var(--subtle)] hover:text-[var(--text)]"
                    >
                      <X size={14} />
                    </button>
                  </div>
                ))}
              </div>
            ) : null}
            <div className="flex items-end gap-3 p-3">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                className="hidden"
                onChange={(event) => handleFileChange(event)}
              />
              <div className="relative shrink-0">
                <button
                  type="button"
                  title="添加"
                  aria-label="添加"
                  className={`icon-soft ${composerMenuOpen ? "bg-[var(--active)] text-[var(--text)]" : ""}`}
                  onClick={() => setComposerMenuOpen((open) => !open)}
                >
                  <Plus size={18} />
                </button>
                {composerMenuOpen ? (
                  <div className="absolute bottom-12 left-0 z-40 w-56 rounded-xl border border-[var(--border)] bg-[var(--panel-bg)] p-1 text-sm shadow-2xl">
                    <button
                      type="button"
                      className="menu-item flex items-center gap-2"
                      onClick={() => {
                        setComposerMenuOpen(false);
                        fileInputRef.current?.click();
                        inputRef.current?.focus();
                      }}
                    >
                      <Paperclip size={15} />
                      选择文件
                    </button>
                    <button
                      type="button"
                      className="menu-item flex items-center gap-2"
                      onClick={() => {
                        setModeType("plan");
                        setComposerMenuOpen(false);
                        inputRef.current?.focus();
                      }}
                    >
                      <ListChecks size={15} />
                      计划模式
                    </button>
                    <button
                      type="button"
                      className="menu-item flex items-center gap-2"
                      onClick={() => {
                        setModeType("goal");
                        setComposerMenuOpen(false);
                        inputRef.current?.focus();
                      }}
                    >
                      <Target size={15} />
                      目标模式
                    </button>
                  </div>
                ) : null}
              </div>
              <textarea
                ref={inputRef}
                value={draft}
                onChange={(event) => setDraft(event.target.value)}
                onPaste={handlePaste}
                onKeyDown={(event) => {
                  if ((event.ctrlKey || event.metaKey) && event.key === "Enter") void submit();
                }}
                placeholder={
                  modeType === "plan"
                    ? "继续输入任务，我会优先铺开计划和执行步骤"
                    : modeType === "goal"
                      ? "继续输入目标，我会围绕目标持续推进"
                      : "继续输入追问、修改需求，或让 Agent 继续调查"
                }
                disabled={isSubmittingMessage}
                className="min-h-[52px] flex-1 resize-none bg-transparent px-2 py-2 outline-none placeholder:text-[var(--subtle)]"
              />
              {modeSummary ? (
                <div className="hidden shrink-0 items-center gap-1 rounded-full bg-[var(--chip-bg)] px-3 py-2 text-xs text-[var(--muted)] lg:flex">
                  <modeSummary.Icon size={14} />
                  {modeSummary.label}
                </div>
              ) : null}
              <button
                type="button"
                title="提交"
                aria-label="提交"
                onClick={() => void submit()}
                disabled={isSubmittingMessage || (!draft.trim() && !attachments.length)}
                className="flex h-10 w-10 items-center justify-center rounded-full bg-[var(--send-bg)] text-[var(--send-text)] disabled:opacity-40"
              >
                {isSubmittingMessage ? <Loader2 size={18} className="animate-spin" /> : <Send size={18} />}
              </button>
            </div>
          </div>
        </div>
      </div>

      {!isBlankThread && inspectorOpen ? <RunInspectorPanel run={agentRun} events={agentEvents} /> : null}
      {canUseHandoff && onCloseHandoff && onGenerateHandoff && onSaveHandoff && onCreateHandoffSession ? (
        <HandoffPanel
          handoff={handoff}
          isOpen={handoffOpen}
          isGenerating={isGeneratingHandoff}
          isSaving={isSavingHandoff}
          isCreatingSession={isCreatingHandoffSession}
          error={handoffError}
          onClose={onCloseHandoff}
          onGenerate={() => onGenerateHandoff(session.id)}
          onSave={onSaveHandoff}
          onCreateSession={onCreateHandoffSession}
        />
      ) : null}
    </section>
  );
}
