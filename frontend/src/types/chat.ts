export type ChatMessageRole = "user" | "assistant" | "system";
export type AttachmentKind = "file" | "image" | "folder";

export interface Project {
  id: string;
  slug: string;
  name: string;
  root_path: string | null;
  active: boolean;
}

export interface ChatMessage {
  id: string;
  role: ChatMessageRole;
  content: string;
  created_at: string;
}

export interface ChatAttachment {
  id: string;
  session_id: string | null;
  filename: string;
  content_type: string;
  size: number;
  kind: AttachmentKind;
  stored_path: string;
  created_at: string;
}

export interface ChatSession {
  id: string;
  project_id: string;
  title: string;
  handoff_package_id: string | null;
  source_session_id: string | null;
  updated_at: string;
  messages: ChatMessage[];
  attachments: ChatAttachment[];
}

import type { AgentRunStatus } from "./agent";

export interface AgentRun {
  id: string;
  session_id: string;
  parent_run_id: string | null;
  agent_role: string;
  agent_name: string | null;
  agent_type: string | null;
  status: AgentRunStatus | string;
  created_at: string;
  updated_at: string;
  error_message: string | null;
}

export interface AgentEvent {
  id: string;
  run_id: string;
  session_id: string;
  kind: string;
  sequence: number;
  content: string;
  payload: Record<string, unknown>;
  created_at: string;
}

export interface UiPreferences {
  theme_id: string;
  sidebar_width: number;
  outputs_open: boolean;
}

export type HandoffStatus = "draft" | "confirmed" | "used" | "archived";

export interface HandoffPackageContent {
  goal: string;
  current_state: string;
  completed: string[];
  pending: string[];
  decisions: string[];
  files: string[];
  commands: string[];
  risks: string[];
  next_steps: string[];
}

export interface HandoffPackage {
  id: string;
  project_id: string;
  source_session_id: string;
  target_session_id: string | null;
  title: string;
  status: HandoffStatus;
  content: HandoffPackageContent;
  source_event_ids: string[];
  created_at: string;
  updated_at: string;
  confirmed_at: string | null;
  used_at: string | null;
}

export interface GenerateHandoffResponse {
  handoff: HandoffPackage;
  diagnostics: Record<string, unknown>;
}

export interface CreateSessionFromHandoffResponse {
  session_id: string;
  handoff: HandoffPackage;
}
