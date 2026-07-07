# Agent Orchestration Layer

`app/agent` 是 A 负责的编排层。它参考 Claude Code 学习项目里的 `QueryEngine`,
`query loop`, `runTools`, `canUseTool`, `compact boundary` 思路，但只保留适合当前项目阶段的
工程骨架。

## Boundary

A 只负责链路推进：

- 创建和恢复 agent run。
- 构建上下文并记录压缩边界。
- 调用 planner 得到下一步动作。
- 调用安全策略判断工具是否允许执行。
- 调用工具层执行工具。
- 记录 transcript 事件。
- 处理审批暂停、审批恢复、取消、失败和完成状态。

A 不负责：

- 具体工具业务实现的长期扩展。
- 复杂安全规则和命令分类。
- 长期记忆、项目索引和召回策略。
- 前端展示细节。

这些能力后续由 B/C 在稳定接口后面继续替换。

## Current Flow

```text
user message
  -> AgentRuntime.start_turn
  -> AgentLoop.run
  -> ContextAdapter.build
  -> AgentPlanner.plan
  -> SecurityAdapter.evaluate
  -> ToolAdapter.execute
  -> ToolObservation
  -> AgentPlanner.plan again
  -> assistant message / waiting approval / failed / cancelled
```

## Current Real Capabilities

- The planner can call an OpenAI-compatible chat-completions endpoint.
- If no API key is configured, planner falls back to local deterministic rules.
- Model planner output is validated before the loop accepts it.
- Model planner calls classify errors and retry transient failures.
- Tool actions are restricted to the registered tool whitelist.
- Context building uses a configurable token budget and records compaction metadata.
- Runs have configurable max-step and timeout guards.
- Tool execution is real, not mock:
  - `project_tree` is a compatibility alias for B's `list_project_files` tool.
  - `read_file` reads text files inside the workspace.
  - `write_file` is a compatibility alias for B's `propose_file_edit` tool and writes approved workspace files.
- Security checks enforce workspace path boundaries.
- Mutating tools require approval.
- Run events are persisted and ordered.
- Pending approval stores checkpoint state for resume.
- Tool call fingerprints prevent repeated execution in one run.
- Persisted tool events can rebuild observations and executed call keys.
- `events/stream` exposes run events through SSE for future frontend streaming.
- `AgentEventBus` publishes committed events to live subscribers after DB commit.
- `AgentRunLocks` protects approval/cancel resume paths inside one backend process.
- Approval and cancellation use database conditional status claims before resuming.
- Runs can be cancelled.

## Extension Rules

- Add new tools behind `ToolAdapter` or a future tool registry. Do not edit `loop.py` for every new tool.
- Add new safety rules behind `SecurityAdapter`. Do not place permission details in `loop.py`.
- Add memory and compaction improvements behind `ContextAdapter`.
- Keep `loop.py` focused on state transitions and event order.

## Claude Code Ideas Mapped Here

- `QueryEngine` main loop -> `AgentLoop._drive_loop`.
- model action validation -> `AgentPlanner.validate_action_payload`.
- model retry and fallback -> `AgentPlanner._plan_with_model`.
- `runTools` -> `ToolAdapter.execute`.
- `canUseTool` -> `SecurityAdapter.evaluate`.
- `compact boundary` -> `ContextAdapter.build` plus `context_compacted` event.
- `tool_use -> tool_result` transcript pairing -> persisted `tool_call` and `tool_result` events.
- resume protection -> pending checkpoint plus `recover_run_state`.
- streaming transcript -> committed-event `AgentEventBus` plus SSE replay.
- orphaned or duplicate resume protection -> run status checks plus `AgentRunLocks`.
- multi-worker resume protection -> conditional status claims in `AgentRuntime`.
- max turns / timeout guard -> `AgentLoop._drive_loop`.
