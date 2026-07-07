import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";

import {
  appendChatMessage,
  cancelAgentRun,
  createAgentEventsStreamUrl,
  createSessionFromHandoff,
  createChatSession,
  createProject,
  deleteChatSession,
  deleteProject,
  generateHandoff,
  getAgentEvents,
  getAgentRuns,
  getChatSessions,
  getPreferences,
  getProjects,
  renameChatSession,
  resolveAgentApproval,
  selectProject,
  updateHandoff,
  uploadAttachment,
} from "../../api/chatApi";
import { useUiStore, type ComposerAttachment, type LocalSession, type OutputItem } from "../../store/uiStore";
import type { AgentEvent, ChatSession, HandoffPackage, HandoffPackageContent, HandoffStatus, Project } from "../../types/chat";
import type { SessionEvent } from "../../types/event";
import { CodexSidebar } from "./CodexSidebar";
import { ContextWindowCard } from "./ContextWindowCard";
import { DesktopMenuBar } from "./DesktopMenuBar";
import { HomeComposer } from "./HomeComposer";
import { SessionView } from "./SessionView";
import { SettingsPanel } from "./SettingsPanel";
import { SkillsPanel } from "./SkillsPanel";
import { TerminalDrawer } from "./TerminalDrawer";

export interface SessionSummary {
  id: string;
  projectId: string;
  title: string;
  updatedAt: string;
  source: "后端" | "本地";
  runStatus?: string | null;
}

export interface ActiveSession {
  id: string;
  title: string;
  projectId: string;
  handoffPackageId?: string | null;
  sourceSessionId?: string | null;
  messages: SessionEvent[];
  outputs: OutputItem[];
  source: "后端" | "本地";
}

const fallbackProject: Project = {
  id: "test",
  slug: "test",
  name: "测试",
  root_path: null,
  active: true,
};

function chatToEvents(session: ChatSession): SessionEvent[] {
  return session.messages.map((message) => ({
    id: message.id,
    type: message.role === "user" ? "user_message" : "agent_message",
    title: message.role === "user" ? "你" : "CodeAgent",
    content: message.content,
    timestamp: message.created_at,
    metadata: {},
  }));
}

function localToActiveSession(session: LocalSession): ActiveSession {
  return {
    id: session.id,
    title: session.title,
    projectId: session.projectId,
    messages: session.messages,
    outputs: session.outputs,
    source: "本地",
  };
}

function remoteToActiveSession(session: ChatSession): ActiveSession {
  return {
    id: session.id,
    title: session.title,
    projectId: session.project_id,
    handoffPackageId: session.handoff_package_id,
    sourceSessionId: session.source_session_id,
    messages: chatToEvents(session),
    outputs: [],
    source: "后端",
  };
}

async function uploadComposerAttachments(attachments: ComposerAttachment[]) {
  const uploaded = await Promise.all(
    attachments
      .filter((attachment) => attachment.file)
      .map((attachment) => uploadAttachment(attachment.file as File)),
  );
  return uploaded.map((attachment) => attachment.id);
}

export function CodexDesktopShell() {
  const queryClient = useQueryClient();
  const themeId = useUiStore((state) => state.themeId);
  const homeMode = useUiStore((state) => state.homeMode);
  const setActiveSession = useUiStore((state) => state.setActiveSession);
  const activeSessionId = useUiStore((state) => state.activeSessionId);
  const activeProjectId = useUiStore((state) => state.activeProjectId);
  const setActiveProjectId = useUiStore((state) => state.setActiveProjectId);
  const goHome = useUiStore((state) => state.goHome);
  const setHomeModeType = useUiStore((state) => state.setHomeModeType);
  const localSessions = useUiStore((state) => state.localSessions);
  const createBlankLocalSession = useUiStore((state) => state.createBlankLocalSession);
  const appendLocalUserMessage = useUiStore((state) => state.appendLocalUserMessage);
  const createLocalSession = useUiStore((state) => state.createLocalSession);
  const appendLocalPrompt = useUiStore((state) => state.appendLocalPrompt);
  const renameLocalSession = useUiStore((state) => state.renameLocalSession);
  const deleteLocalSession = useUiStore((state) => state.deleteLocalSession);
  const [sidebarCollapsed, setSidebarCollapsed] = useState(false);
  const [streamAgentEvents, setStreamAgentEvents] = useState<AgentEvent[]>([]);
  const [streamError, setStreamError] = useState("");
  const [handoffOpen, setHandoffOpen] = useState(false);
  const [activeHandoff, setActiveHandoff] = useState<HandoffPackage | null>(null);
  const [handoffError, setHandoffError] = useState("");

  const projectsQuery = useQuery({ queryKey: ["chat-projects"], queryFn: getProjects });
  const preferencesQuery = useQuery({ queryKey: ["ui-preferences"], queryFn: getPreferences });
  const sessionsQuery = useQuery({
    queryKey: ["chat-sessions", activeProjectId],
    queryFn: () => getChatSessions(activeProjectId),
  });

  const projects = projectsQuery.data?.length ? projectsQuery.data : [fallbackProject];
  const remoteSessions = sessionsQuery.data ?? [];
  const runQueries = useQueries({
    queries: remoteSessions.map((session) => ({
      queryKey: ["agent-runs", session.id],
      queryFn: () => getAgentRuns(session.id),
      enabled: Boolean(session.id),
      staleTime: 5000,
    })),
  });
  const remoteRunStatusBySession = useMemo(() => {
    const entries: Array<[string, string | null]> = remoteSessions.map((session, index) => [
      session.id,
      runQueries[index]?.data?.[0]?.status ?? null,
    ]);
    return new Map<string, string | null>(entries);
  }, [remoteSessions, runQueries]);

  useEffect(() => {
    document.documentElement.dataset.theme = themeId;
  }, [themeId]);

  useEffect(() => {
    const preferences = preferencesQuery.data;
    if (!preferences) return;
    useUiStore.setState((state) => ({
      ...state,
      themeId: preferences.theme_id as typeof state.themeId,
      sidebarWidth: preferences.sidebar_width,
    }));
  }, [preferencesQuery.data]);

  useEffect(() => {
    const activeProject = projects.find((project) => project.active);
    if (activeProject && activeProjectId === "test" && activeProject.id !== activeProjectId) {
      setActiveProjectId(activeProject.id);
    }
  }, [activeProjectId, projects, setActiveProjectId]);

  const sessions = useMemo<SessionSummary[]>(
    () => [
      ...localSessions
        .filter((session) => session.projectId === activeProjectId)
        .map((session) => ({
          id: session.id,
          projectId: session.projectId,
          title: session.title,
          updatedAt: session.updatedAt,
          source: "本地" as const,
        })),
      ...remoteSessions.map((session) => ({
        id: session.id,
        projectId: session.project_id,
        title: session.title,
        updatedAt: session.updated_at,
        source: "后端" as const,
        runStatus: remoteRunStatusBySession.get(session.id) ?? null,
      })),
    ],
    [activeProjectId, localSessions, remoteRunStatusBySession, remoteSessions],
  );

  const createProjectMutation = useMutation({
    mutationFn: (name: string) => createProject(name),
    onSuccess: async (project) => {
      setActiveProjectId(project.id);
      await queryClient.invalidateQueries({ queryKey: ["chat-projects"] });
    },
  });

  const deleteProjectMutation = useMutation({
    mutationFn: (projectId: string) => deleteProject(projectId),
    onSuccess: async (_result, projectId) => {
      if (activeProjectId === projectId) goHome();
      await queryClient.invalidateQueries({ queryKey: ["chat-projects"] });
      const refreshed = await queryClient.fetchQuery({ queryKey: ["chat-projects"], queryFn: getProjects });
      const nextProject = refreshed.find((project) => project.active) ?? refreshed[0];
      if (nextProject) setActiveProjectId(nextProject.id);
    },
  });

  const selectProjectMutation = useMutation({
    mutationFn: (projectId: string) => selectProject(projectId),
    onSuccess: async (project) => {
      setActiveProjectId(project.id);
      await queryClient.invalidateQueries({ queryKey: ["chat-projects"] });
      await queryClient.invalidateQueries({ queryKey: ["chat-sessions", project.id] });
    },
  });

  const createSessionMutation = useMutation({
    mutationFn: async ({
      prompt,
      attachments,
    }: {
      prompt: string;
      attachments: ComposerAttachment[];
      fallbackToLocal?: boolean;
    }) => {
      const attachmentIds = await uploadComposerAttachments(attachments);
      return createChatSession(prompt, activeProjectId, attachmentIds);
    },
    onSuccess: async (session) => {
      setActiveSession(session.id);
      await queryClient.invalidateQueries({ queryKey: ["chat-sessions", session.project_id] });
      await queryClient.invalidateQueries({ queryKey: ["agent-runs", session.id] });
    },
    onError: (_error, variables) => {
      if (variables.fallbackToLocal === false) return;
      createLocalSession(variables.prompt);
    },
  });

  const appendMessageMutation = useMutation({
    mutationFn: async ({
      sessionId,
      prompt,
      attachments,
    }: {
      sessionId: string;
      prompt: string;
      attachments: ComposerAttachment[];
    }) => {
      const attachmentIds = await uploadComposerAttachments(attachments);
      return appendChatMessage(sessionId, prompt, attachmentIds);
    },
    onSuccess: async (session) => {
      await queryClient.invalidateQueries({ queryKey: ["chat-sessions", session.project_id] });
      await queryClient.invalidateQueries({ queryKey: ["agent-runs", session.id] });
    },
    onError: (_error, variables) => {
      appendLocalPrompt(variables.sessionId, variables.prompt);
    },
  });

  const renameSessionMutation = useMutation({
    mutationFn: ({ sessionId, title }: { sessionId: string; title: string }) => renameChatSession(sessionId, title),
    onSuccess: async (session) => {
      await queryClient.invalidateQueries({ queryKey: ["chat-sessions", session.project_id] });
    },
    onError: (_error, variables) => {
      renameLocalSession(variables.sessionId, variables.title);
    },
  });

  const deleteSessionMutation = useMutation({
    mutationFn: (sessionId: string) => deleteChatSession(sessionId),
    onSuccess: async () => {
      goHome();
      await queryClient.invalidateQueries({ queryKey: ["chat-sessions", activeProjectId] });
    },
    onError: (_error, sessionId) => {
      deleteLocalSession(sessionId);
    },
  });

  const generateHandoffMutation = useMutation({
    mutationFn: (sessionId: string) => generateHandoff(sessionId),
    onMutate: () => {
      setHandoffOpen(true);
      setHandoffError("");
    },
    onSuccess: (result) => {
      setActiveHandoff(result.handoff);
    },
    onError: (error) => {
      setHandoffError(error instanceof Error ? error.message : "生成交接包失败。");
    },
  });

  const saveHandoffMutation = useMutation({
    mutationFn: ({
      handoffId,
      title,
      status,
      content,
    }: {
      handoffId: string;
      title: string;
      status: HandoffStatus;
      content: HandoffPackageContent;
    }) => updateHandoff(handoffId, { title, status, content }),
    onMutate: () => {
      setHandoffError("");
    },
    onSuccess: (handoff) => {
      setActiveHandoff(handoff);
    },
    onError: (error) => {
      setHandoffError(error instanceof Error ? error.message : "保存交接包失败。");
    },
  });

  const createHandoffSessionMutation = useMutation({
    mutationFn: (handoffId: string) => createSessionFromHandoff(handoffId),
    onMutate: () => {
      setHandoffError("");
    },
    onSuccess: async (result) => {
      setActiveHandoff(result.handoff);
      setActiveSession(result.session_id);
      setHandoffOpen(false);
      await queryClient.invalidateQueries({ queryKey: ["chat-sessions", activeProjectId] });
      await queryClient.invalidateQueries({ queryKey: ["agent-runs", result.session_id] });
    },
    onError: (error) => {
      setHandoffError(error instanceof Error ? error.message : "创建接力线程失败。");
    },
  });

  const activeRemoteSession = remoteSessions.find((session) => session.id === activeSessionId);
  const activeLocalSession = localSessions.find((session) => session.id === activeSessionId);
  const activeRunQuery = useQuery({
    queryKey: ["agent-runs", activeRemoteSession?.id],
    queryFn: () => getAgentRuns(activeRemoteSession?.id ?? ""),
    enabled: Boolean(activeRemoteSession?.id),
    refetchInterval: (query) => {
      const runs = (query.state.data as Awaited<ReturnType<typeof getAgentRuns>> | undefined) ?? [];
      const latest = [...runs].sort((left, right) => new Date(right.created_at).getTime() - new Date(left.created_at).getTime())[0];
      return latest && ["created", "running", "waiting_approval"].includes(String(latest.status)) ? 3000 : false;
    },
    refetchIntervalInBackground: true,
  });
  const sessionRuns = useMemo(
    () =>
      [...(activeRunQuery.data ?? [])].sort(
        (left, right) => new Date(right.created_at).getTime() - new Date(left.created_at).getTime(),
      ),
    [activeRunQuery.data],
  );
  const activeRun = sessionRuns[0] ?? null;
  const activeEventsQuery = useQuery({
    queryKey: ["agent-events", activeRun?.id],
    queryFn: () => getAgentEvents(activeRun?.id ?? ""),
    enabled: Boolean(activeRun?.id),
    refetchInterval: activeRun && !["created", "running", "waiting_approval"].includes(activeRun.status) ? false : 5000,
    refetchIntervalInBackground: true,
  });
  const baseAgentEvents = activeEventsQuery.data ?? [];
  const mergedAgentEvents = useMemo(() => {
    const map = new Map<string, AgentEvent>();
    for (const event of baseAgentEvents) map.set(event.id, event);
    for (const event of streamAgentEvents) map.set(event.id, event);
    return Array.from(map.values()).sort((a, b) => a.sequence - b.sequence);
  }, [baseAgentEvents, streamAgentEvents]);

  useEffect(() => {
    setStreamAgentEvents([]);
    setStreamError("");
    if (activeRun?.id) void activeEventsQuery.refetch();
  }, [activeRun?.id]);

  useEffect(() => {
    if (!activeRun?.id || !["completed", "failed", "cancelled", "canceled"].includes(String(activeRun.status))) return;
    void activeEventsQuery.refetch();
  }, [activeRun?.id, activeRun?.status, activeEventsQuery]);

  useEffect(() => {
    if (!activeRun?.id || !["created", "running", "waiting_approval"].includes(activeRun.status)) return;

    const currentRun = activeRun;
    let reconnectAttempted = false;
    let source: EventSource | null = null;
    let timer: number | undefined;

    function connect(afterSequence: number) {
      source = new EventSource(createAgentEventsStreamUrl(currentRun.id, afterSequence));
      source.onmessage = (message) => {
        try {
          const event = JSON.parse(message.data) as AgentEvent;
          setStreamAgentEvents((current) => (current.some((item) => item.id === event.id) ? current : [...current, event]));
          setStreamError("");
          if (["assistant_message", "error", "run_cancelled"].includes(event.kind)) {
            source?.close();
            void activeEventsQuery.refetch();
            void queryClient.invalidateQueries({ queryKey: ["agent-runs", currentRun.session_id] });
            void queryClient.invalidateQueries({ queryKey: ["agent-events", currentRun.id] });
            void queryClient.invalidateQueries({ queryKey: ["chat-sessions", activeProjectId] });
          }
        } catch {
          setStreamError("实时事件解析失败，已保留轮询兜底。");
        }
      };
      source.onerror = () => {
        source?.close();
        if (!reconnectAttempted) {
          reconnectAttempted = true;
          const nextSequence = mergedAgentEvents.length ? mergedAgentEvents[mergedAgentEvents.length - 1]?.sequence ?? afterSequence : afterSequence;
          timer = window.setTimeout(() => connect(nextSequence), 1000);
          return;
        }
        setStreamError("实时事件流已断开，正在使用轮询兜底。");
        void activeEventsQuery.refetch();
      };
    }

    connect(mergedAgentEvents.length ? mergedAgentEvents[mergedAgentEvents.length - 1]?.sequence ?? 0 : 0);

    return () => {
      source?.close();
      if (timer) window.clearTimeout(timer);
    };
  }, [activeProjectId, activeRun?.id, activeRun?.session_id, activeRun?.status, activeEventsQuery, mergedAgentEvents, queryClient]);

  useEffect(() => {
    setActiveHandoff(null);
    setHandoffError("");
  }, [activeSessionId]);

  const session = activeLocalSession
    ? localToActiveSession(activeLocalSession)
    : activeRemoteSession
      ? remoteToActiveSession(activeRemoteSession)
      : null;

  const resolveApprovalMutation = useMutation({
    mutationFn: ({ runId, approved }: { runId: string; approved: boolean }) =>
      resolveAgentApproval(runId, approved),
    onSuccess: async (run) => {
      await queryClient.invalidateQueries({ queryKey: ["agent-runs", run.session_id] });
      await queryClient.invalidateQueries({ queryKey: ["agent-events", run.id] });
      await queryClient.invalidateQueries({ queryKey: ["chat-sessions", activeProjectId] });
    },
  });
  const cancelRunMutation = useMutation({
    mutationFn: (runId: string) => cancelAgentRun(runId),
    onSuccess: async (run) => {
      await queryClient.invalidateQueries({ queryKey: ["agent-runs", run.session_id] });
      await queryClient.invalidateQueries({ queryKey: ["agent-events", run.id] });
      await queryClient.invalidateQueries({ queryKey: ["chat-sessions", activeProjectId] });
    },
  });

  async function renameSession(sessionId: string, title: string) {
    if (localSessions.some((item) => item.id === sessionId)) {
      renameLocalSession(sessionId, title);
      return;
    }
    await renameSessionMutation.mutateAsync({ sessionId, title });
  }

  async function deleteSession(sessionId: string) {
    if (localSessions.some((item) => item.id === sessionId)) {
      deleteLocalSession(sessionId);
      return;
    }
    await deleteSessionMutation.mutateAsync(sessionId);
  }

  async function submitMessage(sessionId: string, prompt: string, attachments: ComposerAttachment[]) {
    const targetLocalSession = localSessions.find((item) => item.id === sessionId);
    if (targetLocalSession && targetLocalSession.messages.length === 0) {
      appendLocalUserMessage(sessionId, prompt);
      try {
        const session = await createSessionMutation.mutateAsync({ prompt, attachments, fallbackToLocal: false });
        deleteLocalSession(sessionId);
        setActiveSession(session.id);
      } catch {
        return;
      }
      return;
    }

    await appendMessageMutation.mutateAsync({ sessionId, prompt, attachments });
  }

  return (
    <div className="codex-shell flex h-screen min-h-[720px] flex-col overflow-hidden bg-[var(--app-bg)] text-[var(--text)]">
      <DesktopMenuBar />
      <div className="flex min-h-0 flex-1">
        <CodexSidebar
          projects={projects}
          sessions={sessions}
          activeProjectId={activeProjectId}
          activeSessionId={activeSessionId}
          onSelectProject={(projectId) => selectProjectMutation.mutate(projectId)}
          onCreateProject={() => {
            const name = window.prompt("请输入项目目录名称", "新项目");
            if (name) createProjectMutation.mutate(name);
          }}
          onDeleteProject={(projectId) => {
            if (projects.length <= 1) {
              window.alert("至少需要保留一个项目。");
              return;
            }
            if (window.confirm("确定要删除这个项目和下面的全部线程吗？")) {
              deleteProjectMutation.mutate(projectId);
            }
          }}
          onCreateThread={(projectId) => {
            setActiveProjectId(projectId);
            setHomeModeType("chat");
            createBlankLocalSession("新的线程对话");
          }}
          onRenameThread={(sessionId, title) => {
            void renameSession(sessionId, title);
          }}
          onDeleteThread={(sessionId) => {
            if (window.confirm("确定要删除这个线程对话吗？")) {
              void deleteSession(sessionId);
            }
          }}
          onSelectSession={setActiveSession}
          collapsed={sidebarCollapsed}
          onToggleCollapsed={() => setSidebarCollapsed((value) => !value)}
        />
        <main className="relative min-w-0 flex-1 overflow-hidden rounded-tl-2xl border border-r-0 border-[var(--border)] bg-[var(--canvas-bg)]">
          {projectsQuery.isError ? (
            <div className="absolute left-6 top-5 z-10 rounded-lg border border-amber-500/30 bg-amber-500/10 px-3 py-2 text-sm text-amber-200">
              后端连接失败，仍可使用本地临时对话。
            </div>
          ) : null}
          {homeMode || !session ? (
            <HomeComposer
              onSubmit={(prompt, attachments) => createSessionMutation.mutateAsync({ prompt, attachments })}
              isSubmitting={createSessionMutation.isPending}
              projects={projects}
              activeProjectId={activeProjectId}
              onSelectProject={(projectId) => selectProjectMutation.mutate(projectId)}
            />
          ) : (
            <SessionView
              session={session}
              isLoading={sessionsQuery.isLoading}
              onAppendMessage={submitMessage}
              isSubmittingMessage={appendMessageMutation.isPending || createSessionMutation.isPending}
              onRenameSession={renameSession}
              onDeleteSession={deleteSession}
              agentRun={activeRun}
              agentEvents={mergedAgentEvents}
              streamError={streamError}
              isResolvingApproval={resolveApprovalMutation.isPending}
              onResolveApproval={(runId, approved) =>
                resolveApprovalMutation.mutateAsync({ runId, approved })
              }
              isCancellingRun={cancelRunMutation.isPending}
              onCancelRun={(runId) => cancelRunMutation.mutateAsync(runId)}
              handoff={activeHandoff}
              handoffOpen={handoffOpen}
              handoffError={handoffError}
              isGeneratingHandoff={generateHandoffMutation.isPending}
              isSavingHandoff={saveHandoffMutation.isPending}
              isCreatingHandoffSession={createHandoffSessionMutation.isPending}
              onOpenHandoff={() => setHandoffOpen(true)}
              onCloseHandoff={() => setHandoffOpen(false)}
              onGenerateHandoff={(sessionId) => generateHandoffMutation.mutateAsync(sessionId)}
              onSaveHandoff={(handoffId, input) =>
                saveHandoffMutation.mutateAsync({
                  handoffId,
                  title: input.title,
                  status: input.status,
                  content: input.content,
                })
              }
              onCreateHandoffSession={(handoffId) => createHandoffSessionMutation.mutateAsync(handoffId)}
            />
          )}
          <ContextWindowCard events={mergedAgentEvents} run={activeRun} />
        </main>
      </div>
      <SettingsPanel />
      <SkillsPanel />
      <TerminalDrawer events={mergedAgentEvents} run={activeRun} />
    </div>
  );
}
