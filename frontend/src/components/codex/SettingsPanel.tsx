import { useMutation, useQueryClient } from "@tanstack/react-query";
import { X } from "lucide-react";

import { updatePreferences } from "../../api/chatApi";
import { useUiStore, type ThemeId } from "../../store/uiStore";

const themes: { id: ThemeId; name: string; color: string }[] = [
  { id: "dark", name: "默认深色", color: "#0d1117" },
  { id: "green", name: "墨绿", color: "#0c1713" },
  { id: "graphite", name: "石墨", color: "#171717" },
  { id: "indigo", name: "靛蓝", color: "#11152a" },
  { id: "warm", name: "暖灰", color: "#1b1714" },
  { id: "light", name: "浅色", color: "#f4f1eb" },
];

export function SettingsPanel() {
  const queryClient = useQueryClient();
  const open = useUiStore((state) => state.settingsOpen);
  const setOpen = useUiStore((state) => state.setSettingsOpen);
  const themeId = useUiStore((state) => state.themeId);
  const setThemeId = useUiStore((state) => state.setThemeId);
  const sidebarWidth = useUiStore((state) => state.sidebarWidth);
  const setSidebarWidth = useUiStore((state) => state.setSidebarWidth);
  const preferencesMutation = useMutation({
    mutationFn: updatePreferences,
    onSuccess: async () => {
      await queryClient.invalidateQueries({ queryKey: ["ui-preferences"] });
    },
  });

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-40 bg-black/40" onClick={() => setOpen(false)}>
      <section
        className="absolute right-5 top-16 w-[420px] rounded-2xl border border-[var(--border)] bg-[var(--panel-bg)] p-5 shadow-2xl"
        onClick={(event) => event.stopPropagation()}
      >
        <div className="mb-5 flex items-center justify-between">
          <div>
            <h2 className="text-lg font-semibold">设置</h2>
            <p className="mt-1 text-sm text-[var(--muted)]">调整 CodeAgent 的界面偏好。</p>
          </div>
          <button
            className="icon-soft"
            type="button"
            title="关闭设置"
            aria-label="关闭设置"
            onClick={() => setOpen(false)}
          >
            <X size={18} />
          </button>
        </div>
        <div>
          <h3 className="mb-3 text-sm font-medium">背景主题</h3>
          <div className="grid grid-cols-2 gap-2">
            {themes.map((theme) => (
              <button
                key={theme.id}
                type="button"
                onClick={() => {
                  setThemeId(theme.id);
                  void preferencesMutation.mutateAsync({ theme_id: theme.id });
                }}
                className={`flex items-center gap-3 rounded-lg border p-3 text-left text-sm ${
                  themeId === theme.id
                    ? "border-[var(--accent)] bg-[var(--active)]"
                    : "border-[var(--border)] bg-[var(--card-bg)]"
                }`}
              >
                <span className="h-5 w-5 rounded-full border border-white/20" style={{ backgroundColor: theme.color }} />
                {theme.name}
              </button>
            ))}
          </div>
        </div>
        <div className="mt-6">
          <div className="mb-3 flex items-center justify-between">
            <h3 className="text-sm font-medium">侧栏宽度</h3>
            <span className="text-xs text-[var(--muted)]">{sidebarWidth}px</span>
          </div>
          <input
            type="range"
            min={260}
            max={640}
            step={4}
            value={sidebarWidth}
            onChange={(event) => setSidebarWidth(Number(event.target.value))}
            onMouseUp={() => void preferencesMutation.mutateAsync({ sidebar_width: sidebarWidth })}
            onTouchEnd={() => void preferencesMutation.mutateAsync({ sidebar_width: sidebarWidth })}
            className="w-full accent-[var(--accent)]"
          />
        </div>
        <div className="mt-6 rounded-lg bg-[var(--card-bg)] p-3 text-sm leading-6 text-[var(--muted)]">
          偏好会即时生效，并同步到后端保存。
        </div>
      </section>
    </div>
  );
}
