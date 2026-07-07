import { ArrowUp, File, Image, ListChecks, Loader2, Plus, Target, X } from "lucide-react";
import { type ChangeEvent, type ClipboardEvent, useRef, useState } from "react";

import { useUiStore, type ComposerAttachment } from "../../store/uiStore";
import type { Project } from "../../types/chat";

interface HomeComposerProps {
  onSubmit: (prompt: string, attachments: ComposerAttachment[]) => Promise<unknown> | void;
  isSubmitting?: boolean;
  projects?: Project[];
  activeProjectId?: string;
  onSelectProject?: (projectId: string) => void;
}

const contextOptions = [
  { id: "file", label: "选择文件", icon: File },
  { id: "plan", label: "计划模式", icon: ListChecks },
  { id: "goal", label: "目标模式", icon: Target },
] as const;

export function HomeComposer({
  onSubmit,
  isSubmitting = false,
  projects = [],
  activeProjectId,
  onSelectProject,
}: HomeComposerProps) {
  const [prompt, setPrompt] = useState("");
  const contextMenuOpen = useUiStore((state) => state.contextMenuOpen);
  const setContextMenuOpen = useUiStore((state) => state.setContextMenuOpen);
  const attachments = useUiStore((state) => state.attachments);
  const addAttachments = useUiStore((state) => state.addAttachments);
  const removeAttachment = useUiStore((state) => state.removeAttachment);
  const clearAttachments = useUiStore((state) => state.clearAttachments);
  const homeModeType = useUiStore((state) => state.homeModeType);
  const setHomeModeType = useUiStore((state) => state.setHomeModeType);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);

  async function submit() {
    if ((!prompt.trim() && attachments.length === 0) || isSubmitting) return;
    await onSubmit(prompt.trim() || "请分析附件", attachments);
    setPrompt("");
    clearAttachments();
    setContextMenuOpen(false);
  }

  function fileToAttachment(file: File): ComposerAttachment {
    const isImage = file.type.startsWith("image/");
    const relativePath = "webkitRelativePath" in file ? String(file.webkitRelativePath || "") : "";
    return {
      id: `${Date.now()}-${Math.random().toString(16).slice(2)}`,
      name: relativePath || file.name,
      type: file.type || "application/octet-stream",
      size: file.size,
      kind: isImage ? "image" : "file",
      file,
      previewUrl: isImage ? URL.createObjectURL(file) : undefined,
      relativePath,
    };
  }

  function handleFileChange(event: ChangeEvent<HTMLInputElement>) {
    const files = Array.from(event.target.files ?? []);
    if (files.length) {
      addAttachments(files.map((file) => fileToAttachment(file)));
      inputRef.current?.focus();
    }
    event.target.value = "";
  }

  function handlePaste(event: ClipboardEvent<HTMLTextAreaElement>) {
    const files = Array.from(event.clipboardData.files ?? []);
    const imageFiles = files.filter((file) => file.type.startsWith("image/"));
    if (!imageFiles.length) return;

    addAttachments(imageFiles.map((file) => fileToAttachment(file)));
    event.preventDefault();
    inputRef.current?.focus();
  }

  function formatSize(size: number) {
    if (size < 1024) return `${size} B`;
    if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
    return `${(size / 1024 / 1024).toFixed(1)} MB`;
  }

  return (
    <section className="flex h-full items-center justify-center px-8">
      <div className="w-full max-w-[910px] -translate-y-12">
        <div className="mb-10 flex flex-wrap items-center justify-between gap-4">
          <div>
            <h1 className="text-4xl font-medium tracking-normal text-[var(--text)]">今天想在 CodeAgent 里做什么？</h1>
            <p className="mt-3 text-sm text-[var(--muted)]">这里不是普通聊天框，而是一个 Agent 工作台入口。</p>
          </div>
          {projects.length && onSelectProject ? (
            <div className="rounded-2xl border border-[var(--border)] bg-[var(--card-bg)] p-3">
              <div className="mb-2 text-xs uppercase tracking-[0.12em] text-[var(--subtle)]">当前项目</div>
              <div className="flex flex-wrap gap-2">
                {projects.map((project) => (
                  <button
                    key={project.id}
                    type="button"
                    className={`rounded-full px-3 py-1.5 text-sm ${
                      project.id === activeProjectId
                        ? "bg-[var(--active)] text-[var(--text)]"
                        : "bg-[var(--chip-bg)] text-[var(--muted)] hover:text-[var(--text)]"
                    }`}
                    onClick={() => onSelectProject(project.id)}
                  >
                    {project.name}
                  </button>
                ))}
              </div>
            </div>
          ) : null}
        </div>
        <div className="overflow-hidden rounded-[22px] bg-[var(--composer-bg)] shadow-2xl shadow-black/20">
          {isSubmitting ? (
            <div className="border-b border-sky-400/20 bg-sky-400/10 px-4 py-3 text-sm text-sky-100">
              <div className="flex items-center gap-2">
                <Loader2 size={16} className="animate-spin" />
                正在创建会话并启动 Agent。由于当前后端是同步执行，这一步可能需要等待一段时间。
              </div>
            </div>
          ) : null}
          <textarea
            ref={inputRef}
            value={prompt}
            onChange={(event) => setPrompt(event.target.value)}
            onPaste={handlePaste}
            onKeyDown={(event) => {
              if ((event.ctrlKey || event.metaKey) && event.key === "Enter") void submit();
            }}
            placeholder={
              homeModeType === "plan"
                ? "输入一个任务，我会优先把计划和执行步骤铺开"
                : homeModeType === "goal"
                  ? "输入一个目标，我会围绕目标持续推进"
                  : "输入任务、问题或修改需求"
            }
            disabled={isSubmitting}
            className="min-h-[74px] w-full resize-none bg-transparent px-4 py-4 text-base text-[var(--text)] outline-none placeholder:text-[var(--subtle)]"
          />
          {attachments.length ? (
            <div className="flex flex-wrap gap-2 border-t border-[var(--border-soft)] px-4 py-3">
              {attachments.map((attachment) => (
                <div
                  key={attachment.id}
                  className="flex max-w-[260px] items-center gap-2 rounded-lg bg-[var(--chip-bg)] px-3 py-2 text-sm text-[var(--muted)]"
                >
                  {attachment.kind === "image" && attachment.previewUrl ? (
                    <img
                      src={attachment.previewUrl}
                      alt={attachment.name}
                      className="h-8 w-8 rounded object-cover"
                    />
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
                    onClick={() => removeAttachment(attachment.id)}
                    className="text-[var(--subtle)] hover:text-[var(--text)]"
                  >
                    <X size={14} />
                  </button>
                </div>
              ))}
            </div>
          ) : null}
          <div className="relative flex items-center justify-between border-t border-[var(--border-soft)] px-4 py-3">
            <input
              ref={fileInputRef}
              type="file"
              multiple
              className="hidden"
              onChange={(event) => handleFileChange(event)}
            />
            <button
              type="button"
              title="添加上下文"
              aria-label="添加上下文"
              className={`icon-soft ${contextMenuOpen ? "bg-[var(--active)] text-[var(--text)]" : ""}`}
              onClick={() => setContextMenuOpen(!contextMenuOpen)}
            >
              <Plus size={20} />
            </button>
            {contextMenuOpen ? (
              <div className="absolute bottom-14 left-3 z-20 w-44 rounded-xl border border-[var(--border)] bg-[var(--panel-bg)] p-1 text-sm shadow-2xl">
                {contextOptions.map((option) => {
                  const Icon = option.icon;
                  return (
                    <button
                      key={option.id}
                      type="button"
                      className="menu-item flex items-center gap-2"
                      onClick={() => {
                        if (option.id === "file") {
                          fileInputRef.current?.click();
                        } else {
                          setHomeModeType(option.id);
                        }
                        setContextMenuOpen(false);
                        inputRef.current?.focus();
                      }}
                    >
                      <Icon size={15} />
                      {option.label}
                    </button>
                  );
                })}
              </div>
            ) : null}
            <button
              type="button"
              title="提交"
              aria-label="提交"
              onClick={() => void submit()}
              disabled={isSubmitting || (!prompt.trim() && !attachments.length)}
              className="flex h-9 w-9 items-center justify-center rounded-full bg-[var(--send-bg)] text-[var(--send-text)] disabled:opacity-40"
            >
              {isSubmitting ? <Loader2 size={18} className="animate-spin" /> : <ArrowUp size={20} />}
            </button>
          </div>
        </div>
      </div>
    </section>
  );
}
