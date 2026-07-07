import { create } from "zustand";
import { persist } from "zustand/middleware";

import type { SessionEvent } from "../types/event";

export type ThemeId = "dark" | "green" | "graphite" | "indigo" | "warm" | "light";
export type HomeModeType = "chat" | "plan" | "goal";

export interface LocalSession {
  id: string;
  projectId: string;
  title: string;
  updatedAt: string;
  messages: SessionEvent[];
  outputs: OutputItem[];
}

export interface OutputItem {
  id: string;
  label: string;
  kind: "file" | "link" | "source";
  detail: string;
}

export interface ComposerAttachment {
  id: string;
  name: string;
  type: string;
  size: number;
  kind: "file" | "image" | "folder";
  file?: File;
  backendId?: string;
  previewUrl?: string;
  relativePath?: string;
}

export interface UiState {
  contextMenuOpen: boolean;
  selectedContext: string | null;
  sidebarWidth: number;
  themeId: ThemeId;
  settingsOpen: boolean;
  terminalOpen: boolean;
  homeMode: boolean;
  homeModeType: HomeModeType;
  activeProjectId: string;
  activeSessionId: string | null;
  searchOpen: boolean;
  searchQuery: string;
  skillsOpen: boolean;
  selectedOutputId: string | null;
  attachments: ComposerAttachment[];
  history: string[];
  historyIndex: number;
  localSessions: LocalSession[];
  setActiveProjectId: (projectId: string) => void;
  setContextMenuOpen: (open: boolean) => void;
  setSelectedContext: (context: string | null) => void;
  setSidebarWidth: (width: number) => void;
  setThemeId: (themeId: ThemeId) => void;
  setSettingsOpen: (open: boolean) => void;
  setTerminalOpen: (open: boolean) => void;
  toggleTerminal: () => void;
  goHome: () => void;
  setHomeModeType: (mode: HomeModeType) => void;
  setActiveSession: (sessionId: string) => void;
  setSearchOpen: (open: boolean) => void;
  setSearchQuery: (query: string) => void;
  setSkillsOpen: (open: boolean) => void;
  setSelectedOutputId: (id: string | null) => void;
  addAttachments: (attachments: ComposerAttachment[]) => void;
  removeAttachment: (id: string) => void;
  clearAttachments: () => void;
  createBlankLocalSession: (title?: string) => string;
  appendLocalUserMessage: (sessionId: string, prompt: string) => void;
  createLocalSession: (prompt: string) => string;
  appendLocalPrompt: (sessionId: string, prompt: string) => void;
  renameLocalSession: (sessionId: string, title: string) => void;
  deleteLocalSession: (sessionId: string) => void;
  navigateBack: () => void;
  navigateForward: () => void;
}

function nowIso() {
  return new Date().toISOString();
}

function makeAgentReply(prompt: string, sessionId: string): SessionEvent {
  return {
    id: `${sessionId}-agent-${Date.now()}`,
    type: "agent_message",
    title: "CodeAgent",
    content: `我会先根据“${prompt}”整理任务范围，然后给出一个可执行的最小改动方案。当前为前端兜底回复，后续会接入真实 agent。`,
    timestamp: nowIso(),
    metadata: {},
  };
}

function makeUserMessage(prompt: string, sessionId: string): SessionEvent {
  return {
    id: `${sessionId}-user-${Date.now()}`,
    type: "user_message",
    title: "你",
    content: prompt,
    timestamp: nowIso(),
    metadata: {},
  };
}

function makeOutputs(sessionId: string): OutputItem[] {
  return [
    { id: `${sessionId}-readme`, label: "README.md", kind: "file", detail: "项目说明文件预览" },
    { id: `${sessionId}-arch`, label: "architecture.md", kind: "file", detail: "架构说明预览" },
    { id: `${sessionId}-preview`, label: "localhost:15173", kind: "link", detail: "本地预览地址" },
  ];
}

export const useUiStore = create<UiState>()(
  persist(
    (set, get) => ({
      contextMenuOpen: false,
      selectedContext: null,
      sidebarWidth: 384,
      themeId: "dark",
      settingsOpen: false,
      terminalOpen: false,
      homeMode: true,
      homeModeType: "chat",
      activeProjectId: "test",
      activeSessionId: null,
      searchOpen: false,
      searchQuery: "",
      skillsOpen: false,
      selectedOutputId: null,
      attachments: [],
      history: [],
      historyIndex: -1,
      localSessions: [],
      setActiveProjectId: (projectId) => set({ activeProjectId: projectId, homeMode: true, activeSessionId: null }),
      setContextMenuOpen: (open) => set({ contextMenuOpen: open }),
      setSelectedContext: (context) => set({ selectedContext: context, contextMenuOpen: false }),
      setSidebarWidth: (width) => set({ sidebarWidth: Math.min(640, Math.max(260, width)) }),
      setThemeId: (themeId) => set({ themeId }),
      setSettingsOpen: (open) => set({ settingsOpen: open }),
      setTerminalOpen: (open) => set({ terminalOpen: open }),
      toggleTerminal: () => set((state) => ({ terminalOpen: !state.terminalOpen })),
      goHome: () => set({ homeMode: true, homeModeType: "chat", activeSessionId: null, selectedOutputId: null }),
      setHomeModeType: (homeModeType) => set({ homeModeType }),
      setActiveSession: (sessionId) =>
        set((state) => {
          const trimmedHistory = state.history.slice(0, state.historyIndex + 1);
          const history = [...trimmedHistory, sessionId];
          return {
            homeMode: false,
            activeSessionId: sessionId,
            selectedOutputId: null,
            history,
            historyIndex: history.length - 1,
          };
        }),
      setSearchOpen: (open) => set({ searchOpen: open, searchQuery: open ? get().searchQuery : "" }),
      setSearchQuery: (query) => set({ searchQuery: query }),
      setSkillsOpen: (open) => set({ skillsOpen: open }),
      setSelectedOutputId: (id) => set({ selectedOutputId: id }),
      addAttachments: (attachments) =>
        set((state) => ({
          attachments: [...state.attachments, ...attachments],
          contextMenuOpen: false,
        })),
      removeAttachment: (id) =>
        set((state) => ({
          attachments: state.attachments.filter((attachment) => attachment.id !== id),
        })),
      clearAttachments: () => {
        for (const attachment of get().attachments) {
          if (attachment.previewUrl) URL.revokeObjectURL(attachment.previewUrl);
        }
        set({ attachments: [] });
      },
      createBlankLocalSession: (title = "新的线程对话") => {
        const sessionId = `local-${Date.now()}`;
        set((state) => ({
          localSessions: [
            {
              id: sessionId,
              projectId: state.activeProjectId,
              title: title.trim() || "新的线程对话",
              updatedAt: nowIso(),
              messages: [],
              outputs: [],
            },
            ...state.localSessions,
          ],
        }));
        get().setActiveSession(sessionId);
        return sessionId;
      },
      appendLocalUserMessage: (sessionId, prompt) =>
        set((state) => ({
          localSessions: state.localSessions.map((session) =>
            session.id === sessionId
              ? {
                  ...session,
                  title: prompt.trim().slice(0, 24) || session.title,
                  updatedAt: nowIso(),
                  messages: [...session.messages, makeUserMessage(prompt, sessionId)],
                }
              : session,
          ),
        })),
      createLocalSession: (prompt) => {
        const sessionId = `local-${Date.now()}`;
        const title = prompt.trim().slice(0, 24) || "新的对话";
        const messages = [makeUserMessage(prompt, sessionId), makeAgentReply(prompt, sessionId)];
        set((state) => ({
          localSessions: [
            {
              id: sessionId,
              projectId: state.activeProjectId,
              title,
              updatedAt: nowIso(),
              messages,
              outputs: makeOutputs(sessionId),
            },
            ...state.localSessions,
          ],
        }));
        get().setActiveSession(sessionId);
        return sessionId;
      },
      appendLocalPrompt: (sessionId, prompt) =>
        set((state) => ({
          localSessions: state.localSessions.map((session) =>
            session.id === sessionId
              ? {
                  ...session,
                  updatedAt: nowIso(),
                  messages: [
                    ...session.messages,
                    makeUserMessage(prompt, sessionId),
                    makeAgentReply(prompt, sessionId),
                  ],
                }
              : session,
          ),
        })),
      renameLocalSession: (sessionId, title) =>
        set((state) => ({
          localSessions: state.localSessions.map((session) =>
            session.id === sessionId ? { ...session, title: title.trim() || session.title } : session,
          ),
        })),
      deleteLocalSession: (sessionId) =>
        set((state) => ({
          localSessions: state.localSessions.filter((session) => session.id !== sessionId),
          activeSessionId: state.activeSessionId === sessionId ? null : state.activeSessionId,
          homeMode: state.activeSessionId === sessionId ? true : state.homeMode,
        })),
      navigateBack: () =>
        set((state) => {
          if (state.historyIndex <= 0) return state;
          const nextIndex = state.historyIndex - 1;
          return { historyIndex: nextIndex, activeSessionId: state.history[nextIndex], homeMode: false };
        }),
      navigateForward: () =>
        set((state) => {
          if (state.historyIndex >= state.history.length - 1) return state;
          const nextIndex = state.historyIndex + 1;
          return { historyIndex: nextIndex, activeSessionId: state.history[nextIndex], homeMode: false };
        }),
    }),
    {
      name: "codeagent-ui",
      merge: (persisted, current) => {
        const persistedState = persisted && typeof persisted === "object" ? (persisted as Partial<UiState>) : {};
        const { homeModeType: _ignored, ...rest } = persistedState;
        return { ...current, ...rest, homeModeType: "chat" };
      },
      partialize: (state) => ({
        themeId: state.themeId,
        terminalOpen: state.terminalOpen,
        activeProjectId: state.activeProjectId,
        selectedContext: state.selectedContext,
        sidebarWidth: state.sidebarWidth,
      }),
    },
  ),
);
