export type WorkerStatus = "created" | "running" | "completed" | "failed" | "cancelled" | string;

export interface WorkerSummary {
  id: string;
  name: string;
  description: string;
  agentType: string;
  status: WorkerStatus;
  stage: string;
  stageHistory: string[];
  progressMessage: string;
  progressEvents: string[];
  childRunId: string;
  outputPath: string;
  result: string;
  prompt: string;
  error: string;
  background: boolean;
  lastHeartbeat: string;
  aggregateSummary: string;
  scope: string[];
  allowedTools: string[];
  expectedOutput: string;
  successCriteria: string[];
  failurePolicy: string;
  concurrency: string;
  parentRunId: string;
  resultPreview: string;
  outputArtifactPath: string;
  workerResult: Record<string, unknown> | null;
}

export interface TeamPhaseSummary {
  id: string;
  phase: string;
  status: string;
  taskCount: number;
  dependsOn: string[];
  summary: string;
}

export interface TeamPlanSummary {
  objective: string;
  mode: string;
  reason: string;
  riskLevel: string;
  constraints: string[];
  successCriteria: string[];
  phases: TeamPhaseSummary[];
}
