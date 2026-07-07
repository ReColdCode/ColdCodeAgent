import { API_BASE, apiRequest } from "./client";
import type {
  AgentEvent,
  AgentRun,
  ChatAttachment,
  ChatSession,
  CreateSessionFromHandoffResponse,
  GenerateHandoffResponse,
  HandoffPackage,
  HandoffPackageContent,
  HandoffStatus,
  Project,
  UiPreferences,
} from "../types/chat";

export function getProjects() {
  return apiRequest<Project[]>("/api/projects");
}

export function selectProject(projectId: string) {
  return apiRequest<Project>("/api/projects/select", {
    method: "POST",
    body: JSON.stringify({ project_id: projectId }),
  });
}

export function createProject(name: string, rootPath?: string) {
  return apiRequest<Project>("/api/projects", {
    method: "POST",
    body: JSON.stringify({ name, root_path: rootPath ?? null }),
  });
}

export function deleteProject(projectId: string) {
  return apiRequest<void>(`/api/projects/${projectId}`, {
    method: "DELETE",
  });
}

export function getChatSessions(projectId?: string) {
  const query = projectId ? `?project_id=${encodeURIComponent(projectId)}` : "";
  return apiRequest<ChatSession[]>(`/api/chat/sessions${query}`);
}

export function createChatSession(prompt: string, projectId = "test", attachmentIds: string[] = []) {
  return apiRequest<ChatSession>("/api/chat/sessions", {
    method: "POST",
    body: JSON.stringify({
      project_id: projectId,
      prompt,
      attachment_ids: attachmentIds,
    }),
  });
}

export function appendChatMessage(sessionId: string, prompt: string, attachmentIds: string[] = []) {
  return apiRequest<ChatSession>(`/api/chat/sessions/${sessionId}/messages`, {
    method: "POST",
    body: JSON.stringify({ prompt, attachment_ids: attachmentIds }),
  });
}

export function renameChatSession(sessionId: string, title: string) {
  return apiRequest<ChatSession>(`/api/chat/sessions/${sessionId}`, {
    method: "PATCH",
    body: JSON.stringify({ title }),
  });
}

export function deleteChatSession(sessionId: string) {
  return apiRequest<void>(`/api/chat/sessions/${sessionId}`, {
    method: "DELETE",
  });
}

export function getAgentRuns(sessionId: string) {
  return apiRequest<AgentRun[]>(`/api/chat/sessions/${sessionId}/runs`);
}

export function getAgentEvents(runId: string) {
  return apiRequest<AgentEvent[]>(`/api/chat/runs/${runId}/events`);
}

export interface ManualCompactRequest {
  custom_instructions?: string | null;
  preserve_files?: string[];
  preserve_attachments?: string[];
  preserve_memory_files?: string[];
  preserve_skills?: string[];
}

export function getContextReport(sessionId: string, runId?: string) {
  const query = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
  return apiRequest<Record<string, unknown>>(`/api/chat/sessions/${sessionId}/context-report${query}`);
}

export function compactSessionContext(sessionId: string, request: ManualCompactRequest = {}, runId?: string) {
  const query = runId ? `?run_id=${encodeURIComponent(runId)}` : "";
  return apiRequest<Record<string, unknown>>(`/api/chat/sessions/${sessionId}/compact${query}`, {
    method: "POST",
    body: JSON.stringify(request),
  });
}

export function compactRunContext(runId: string, request: ManualCompactRequest = {}) {
  return apiRequest<Record<string, unknown>>(`/api/chat/runs/${runId}/compact`, {
    method: "POST",
    body: JSON.stringify(request),
  });
}

export function resolveAgentApproval(runId: string, approved: boolean) {
  return apiRequest<AgentRun>(`/api/chat/runs/${runId}/approval`, {
    method: "POST",
    body: JSON.stringify({ approved }),
  });
}

export function cancelAgentRun(runId: string) {
  return apiRequest<AgentRun>(`/api/chat/runs/${runId}/cancel`, {
    method: "POST",
  });
}

export function generateHandoff(sessionId: string) {
  return apiRequest<GenerateHandoffResponse>(`/api/chat/sessions/${sessionId}/handoffs`, {
    method: "POST",
  });
}

export function getHandoff(handoffId: string) {
  return apiRequest<HandoffPackage>(`/api/handoffs/${handoffId}`);
}

export function updateHandoff(
  handoffId: string,
  input: {
    title?: string;
    status?: HandoffStatus;
    content?: HandoffPackageContent;
  },
) {
  return apiRequest<HandoffPackage>(`/api/handoffs/${handoffId}`, {
    method: "PATCH",
    body: JSON.stringify(input),
  });
}

export function createSessionFromHandoff(handoffId: string, prompt?: string) {
  return apiRequest<CreateSessionFromHandoffResponse>(`/api/handoffs/${handoffId}/create-session`, {
    method: "POST",
    body: JSON.stringify({ prompt: prompt || null }),
  });
}

export function createAgentEventsStreamUrl(runId: string, afterSequence = 0) {
  const url = new URL(`${API_BASE}/api/chat/runs/${runId}/events/stream`);
  if (afterSequence > 0) {
    url.searchParams.set("after_sequence", String(afterSequence));
  }
  return url.toString();
}

export function uploadAttachment(file: File) {
  const formData = new FormData();
  formData.append("file", file);
  return apiRequest<ChatAttachment>("/api/attachments", {
    method: "POST",
    body: formData,
    headers: {},
  });
}

export function getPreferences() {
  return apiRequest<UiPreferences>("/api/preferences");
}

export function updatePreferences(preferences: Partial<UiPreferences>) {
  return apiRequest<UiPreferences>("/api/preferences", {
    method: "PATCH",
    body: JSON.stringify(preferences),
  });
}
