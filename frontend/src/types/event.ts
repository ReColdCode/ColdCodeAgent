export type EventType =
  | "user_message"
  | "agent_message"
  | "tool_call"
  | "terminal_output"
  | "file_change"
  | "approval_required"
  | "system_log";

export interface SessionEvent {
  id: string;
  type: EventType;
  title: string;
  content: string;
  timestamp: string;
  status?: string | null;
  metadata: Record<string, string>;
}
