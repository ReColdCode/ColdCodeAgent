import { useMutation } from "@tanstack/react-query";
import {
  Folder,
  MessageCircle,
  MoreHorizontal,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Search,
  Settings,
  Sparkles,
} from "lucide-react";
import { useCallback, useState } from "react";

import { updatePreferences } from "../../api/chatApi";
import { useUiStore } from "../../store/uiStore";
import type { Project } from "../../types/chat";
import { formatRelativeTime } from "../../utils/time";
import type { SessionSummary } from "./CodexDesktopShell";
import { RunStatusBadge } from "./RunStatusBadge";

interface CodexSidebarProps {
  projects: Project[];
  sessions: SessionSummary[];
  activeProjectId: string;
  activeSessionId: string | null;
  onSelectProject: (id: string) => void;
  onCreateProject: () => void;
  onDeleteProject: (projectId: string) => void;
  onCreateThread: (projectId: string) => void;
  onDeleteThread: (sessionId: string) => void;
  onRenameThread: (sessionId: string, title: string) => void;
  onSelectSession: (id: string) => void;
  collapsed: boolean;
  onToggleCollapsed: () => void;
}

export function CodexSidebar({
  projects,
  sessions,
  activeProjectId,
  activeSessionId,
  onSelectProject,
  onCreateProject,
  onDeleteProject,
  onCreateThread,
  onDeleteThread,
  onRenameThread,
  onSelectSession,
  collapsed,
  onToggleCollapsed,
}: CodexSidebarProps) {
  const [openMenu, setOpenMenu] = useState<string | null>(null);
  const preferencesMutation = useMutation({ mutationFn: updatePreferences });
  const goHome = useUiStore((state) => state.goHome);
  const searchOpen = useUiStore((state) => state.searchOpen);
  const searchQuery = useUiStore((state) => state.searchQuery);
  const setSearchOpen = useUiStore((state) => state.setSearchOpen);
  const setSearchQuery = useUiStore((state) => state.setSearchQuery);
  const setSkillsOpen = useUiStore((state) => state.setSkillsOpen);
  const setSettingsOpen = useUiStore((state) => state.setSettingsOpen);
  const sidebarWidth = useUiStore((state) => state.sidebarWidth);
  const setSidebarWidth = useUiStore((state) => state.setSidebarWidth);

  const startResize = useCallback(
    (event: React.PointerEvent<HTMLDivElement>) => {
      event.preventDefault();
      const startX = event.clientX;
      const startWidth = sidebarWidth;

      function onMove(moveEvent: PointerEvent) {
        setSidebarWidth(startWidth + moveEvent.clientX - startX);
      }

      function onUp() {
        window.removeEventListener("pointermove", onMove);
        window.removeEventListener("pointerup", onUp);
        document.body.style.cursor = "";
        document.body.style.userSelect = "";
        void preferencesMutation.mutateAsync({ sidebar_width: useUiStore.getState().sidebarWidth });
      }

      document.body.style.cursor = "col-resize";
      document.body.style.userSelect = "none";
      window.addEventListener("pointermove", onMove);
      window.addEventListener("pointerup", onUp);
    },
    [preferencesMutation, setSidebarWidth, sidebarWidth],
  );

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const filteredSessions = normalizedQuery
    ? sessions.filter((session) => session.title.toLowerCase().includes(normalizedQuery))
    : sessions;

  if (collapsed) {
    return (
      <aside className="relative flex w-12 shrink-0 flex-col items-center bg-[var(--sidebar-bg)] px-2 py-3 text-[var(--text)]">
        <button
          type="button"
          title="展开侧边栏"
          aria-label="展开侧边栏"
          className="icon-soft h-8 w-8"
          onClick={onToggleCollapsed}
        >
          <PanelLeftOpen size={17} />
        </button>
      </aside>
    );
  }

  return (
    <aside
      className="relative flex shrink-0 flex-col bg-[var(--sidebar-bg)] text-[var(--text)]"
      style={{ width: sidebarWidth }}
      onClick={() => setOpenMenu(null)}
    >
      <div className="space-y-2 p-4">
        <div className="mb-3 flex items-center justify-between">
          <button
            type="button"
            title="收起侧边栏"
            aria-label="收起侧边栏"
            className="icon-soft h-8 w-8"
            onClick={(event) => {
              event.stopPropagation();
              onToggleCollapsed();
            }}
          >
            <PanelLeftClose size={17} />
          </button>
        </div>
        <button className="codex-nav-button" type="button" onClick={goHome}>
          <MessageCircle size={18} />
          快速对话
        </button>
        <button className="codex-nav-button" type="button" onClick={() => setSearchOpen(!searchOpen)}>
          <Search size={18} />
          搜索
        </button>
        {searchOpen ? (
          <input
            autoFocus
            value={searchQuery}
            onChange={(event) => setSearchQuery(event.target.value)}
            placeholder="搜索会话"
            className="h-9 w-full rounded-md border border-[var(--border)] bg-[var(--card-bg)] px-3 text-sm outline-none focus:border-[var(--accent)]"
          />
        ) : null}
        <button className="codex-nav-button" type="button" onClick={() => setSkillsOpen(true)}>
          <Sparkles size={18} />
          技能
        </button>
      </div>

      <div className="min-h-0 flex-1 overflow-auto px-3 pb-4">
        <div className="flex items-center justify-between px-2 pb-4 pt-5 text-sm text-[var(--muted)]">
          <span>项目</span>
          <button
            type="button"
            title="新建项目目录"
            aria-label="新建项目目录"
            className="icon-soft h-7 w-7"
            onClick={(event) => {
              event.stopPropagation();
              onCreateProject();
            }}
          >
            <Plus size={15} />
          </button>
        </div>

        <div className="space-y-2">
          {projects.map((project) => (
            <div key={project.id}>
              <div className="group relative flex items-center gap-1">
                <button
                  type="button"
                  onClick={() => onSelectProject(project.id)}
                  className={`flex min-w-0 flex-1 items-center gap-2 rounded-md px-2 py-2 text-left text-[15px] ${
                    activeProjectId === project.id
                      ? "bg-[var(--active)] text-[var(--text)]"
                      : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                  }`}
                >
                  <Folder size={17} />
                  <span className="truncate">{project.name}</span>
                </button>
                <button
                  type="button"
                  title="新增线程对话"
                  aria-label="新增线程对话"
                  className="icon-soft h-8 w-8"
                  onClick={(event) => {
                    event.stopPropagation();
                    onCreateThread(project.id);
                  }}
                >
                  <Plus size={15} />
                </button>
                <button
                  type="button"
                  title="项目更多操作"
                  aria-label="项目更多操作"
                  className="icon-soft h-8 w-8"
                  onClick={(event) => {
                    event.stopPropagation();
                    setOpenMenu(openMenu === `project-${project.id}` ? null : `project-${project.id}`);
                  }}
                >
                  <MoreHorizontal size={15} />
                </button>
                {openMenu === `project-${project.id}` ? (
                  <div
                    className="absolute right-0 top-9 z-20 w-36 rounded-lg border border-[var(--border)] bg-[var(--panel-bg)] p-1 text-sm shadow-xl"
                    onClick={(event) => event.stopPropagation()}
                  >
                    <button
                      className="menu-item text-rose-300"
                      type="button"
                      onClick={() => {
                        setOpenMenu(null);
                        onDeleteProject(project.id);
                      }}
                    >
                      删除项目
                    </button>
                  </div>
                ) : null}
              </div>

              {activeProjectId === project.id
                ? filteredSessions.map((session) => (
                    <div key={session.id} className="group relative ml-8 mt-1 flex items-center gap-1">
                      <button
                        type="button"
                        onClick={() => onSelectSession(session.id)}
                        className={`flex min-h-[52px] min-w-0 flex-1 items-center justify-between rounded-lg px-3 py-2 text-left text-sm ${
                          activeSessionId === session.id
                            ? "bg-[var(--active)] text-[var(--text)]"
                            : "text-[var(--muted)] hover:bg-[var(--hover)] hover:text-[var(--text)]"
                        }`}
                      >
                        <div className="min-w-0 flex-1">
                          <div className="truncate">{session.title}</div>
                          <div className="mt-1 flex items-center gap-2 text-xs text-[var(--subtle)]">
                            {session.runStatus ? <RunStatusBadge status={session.runStatus} compact /> : null}
                            <span>{formatRelativeTime(session.updatedAt)}</span>
                          </div>
                        </div>
                      </button>
                      <button
                        type="button"
                        title="线程更多操作"
                        aria-label="线程更多操作"
                        className="icon-soft h-8 w-8 opacity-0 group-hover:opacity-100"
                        onClick={(event) => {
                          event.stopPropagation();
                          setOpenMenu(openMenu === `session-${session.id}` ? null : `session-${session.id}`);
                        }}
                      >
                        <MoreHorizontal size={15} />
                      </button>
                      {openMenu === `session-${session.id}` ? (
                        <div
                          className="absolute right-0 top-9 z-20 w-36 rounded-lg border border-[var(--border)] bg-[var(--panel-bg)] p-1 text-sm shadow-xl"
                          onClick={(event) => event.stopPropagation()}
                        >
                          <button
                            className="menu-item"
                            type="button"
                            onClick={() => {
                              const title = window.prompt("请输入新的线程名称", session.title);
                              if (title) onRenameThread(session.id, title);
                              setOpenMenu(null);
                            }}
                          >
                            重命名
                          </button>
                          <button
                            className="menu-item text-rose-300"
                            type="button"
                            onClick={() => {
                              setOpenMenu(null);
                              onDeleteThread(session.id);
                            }}
                          >
                            删除线程
                          </button>
                        </div>
                      ) : null}
                    </div>
                  ))
                : null}
            </div>
          ))}
        </div>
      </div>

      <button
        className="m-3 flex h-10 items-center gap-3 rounded-md px-2 text-left text-sm hover:bg-[var(--hover)]"
        type="button"
        onClick={() => setSettingsOpen(true)}
      >
        <Settings size={18} />
        设置
      </button>

      <div
        role="separator"
        aria-orientation="vertical"
        title="拖动调整侧边栏宽度"
        className="absolute right-0 top-0 h-full w-2 cursor-col-resize border-r border-[var(--border)] hover:bg-[var(--accent)]/20"
        onPointerDown={startResize}
      />
    </aside>
  );
}
