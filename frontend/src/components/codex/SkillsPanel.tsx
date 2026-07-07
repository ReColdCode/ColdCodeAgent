import { CheckCircle2, Clock3, GitBranchPlus, Sparkles, X } from "lucide-react";

import { useUiStore } from "../../store/uiStore";

const lifecycleItems = [
  {
    title: "候选",
    description: "run 成功后由后端提炼 skill_candidate，前端展示草稿、原因、置信度和 diff。",
    icon: Sparkles,
  },
  {
    title: "保存",
    description: "用户确认后由 A 层调用 B 层 skill_manage，前端复用 diff_review 和审批体验。",
    icon: CheckCircle2,
  },
  {
    title: "复用",
    description: "新任务匹配后展示 skill_loaded 或 skill_suggested，不绕过审批和工具权限。",
    icon: GitBranchPlus,
  },
  {
    title: "改进",
    description: "失败或纠偏后展示 skill_update_candidate，确认后通过 patch 更新。",
    icon: Clock3,
  },
];

const expectedFields = [
  "skill_name",
  "description",
  "reason",
  "confidence",
  "target_path",
  "draft_markdown",
  "allowed_tools",
  "diff_review",
  "usage_count",
  "success_count",
  "failure_count",
  "last_used_at",
  "status",
];

export function SkillsPanel() {
  const open = useUiStore((state) => state.skillsOpen);
  const setOpen = useUiStore((state) => state.setSkillsOpen);
  if (!open) return null;

  return (
    <div className="fixed inset-0 z-30 bg-black/30" onClick={() => setOpen(false)}>
      <section
        className="absolute left-[410px] top-20 max-h-[calc(100vh-7rem)] w-[420px] overflow-auto rounded-2xl border border-[var(--border)] bg-[var(--panel-bg)] p-5 shadow-2xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="mb-4 flex items-center justify-between">
          <div>
            <h2 className="text-lg font-semibold">Skill 能力包</h2>
            <p className="mt-1 text-xs leading-5 text-[var(--muted)]">展示候选、保存、复用和更新状态；真实列表等待后端 skill 列表接口接入。</p>
          </div>
          <button
            className="icon-soft"
            type="button"
            title="关闭 Skill 面板"
            aria-label="关闭 Skill 面板"
            onClick={() => setOpen(false)}
          >
            <X size={18} />
          </button>
        </div>

        <div className="space-y-3">
          {lifecycleItems.map((item) => {
            const Icon = item.icon;
            return (
              <div key={item.title} className="rounded-lg border border-[var(--border)] bg-[var(--card-bg)] p-3">
                <div className="flex items-center gap-2 text-sm font-semibold text-[var(--text)]">
                  <Icon size={16} className="text-amber-100" />
                  {item.title}
                </div>
                <div className="mt-1 text-xs leading-5 text-[var(--muted)]">{item.description}</div>
              </div>
            );
          })}
        </div>

        <div className="mt-4 rounded-lg border border-[var(--border)] bg-black/10 p-3">
          <div className="mb-2 text-xs font-semibold text-[var(--subtle)]">前端读取的稳定字段</div>
          <div className="flex flex-wrap gap-2">
            {expectedFields.map((field) => (
              <span key={field} className="rounded bg-white/5 px-2 py-1 text-[11px] text-[var(--muted)]">
                {field}
              </span>
            ))}
          </div>
        </div>

        <div className="mt-4 rounded-lg border border-sky-400/20 bg-sky-400/5 px-3 py-2 text-xs leading-5 text-sky-50">
          前端不会直接写 Skill 文件；保存、更新、删除和使用记录都应由 A 层调用 B 层工具完成。
        </div>
      </section>
    </div>
  );
}
