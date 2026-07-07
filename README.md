# ColdCodeAgent

ColdCodeAgent is a local AI Coding Agent workspace inspired by Codex and Claude Code. It is built for personal developers and "solo builder" workflows, with a focus on turning a chat-style coding assistant into an observable, recoverable, auditable, and extensible Agent Harness.

The project currently includes a FastAPI backend, a React frontend, an Agent Runtime, tool calling, approval and diff review, context management, memory, skills, MCP tool extension, Coordinator / Worker multi-agent orchestration, and thread handoff.

> Status: active personal project / learning-oriented engineering demo. Some modules are still evolving.

## What This Project Explores

ColdCodeAgent is not only a wrapper around a model API. The core goal is to study and implement the engineering pieces that make a coding agent usable in a real codebase:

- how an Agent Loop plans, calls tools, observes results, and continues;
- how risky actions are paused for approval before touching files;
- how model context is built, compressed, and kept explainable;
- how long-term memory and project rules are loaded without polluting every prompt;
- how reusable skills can be discovered, loaded, and distilled from successful runs;
- how external tools can be connected through MCP;
- how complex tasks can be split into Coordinator / Worker workflows;
- how long threads can hand off structured context to a new thread.

## Architecture Overview

```text
Frontend Workspace
  -> Chat / Run UI
  -> Timeline / Tool / Approval / Context / Worker Panels
  -> SSE event stream + polling fallback

Backend API
  -> Session / Run / Event APIs
  -> Approval APIs
  -> Context report and compact APIs
  -> Handoff APIs

Agent Runtime
  -> Intent classification
  -> Context building
  -> Planner model call
  -> Tool execution
  -> Observation feedback
  -> Approval pause / resume
  -> Recovery and event persistence

Tool Layer
  -> File tools
  -> Search tools
  -> Shell tools
  -> Web tools
  -> Skill tools
  -> MCP tools
  -> Subagent tools

Context / Memory / Skill Layer
  -> Layered context sections
  -> Token budget and compaction
  -> Project instructions
  -> Memory index and on-demand memory loading
  -> Skill discovery and on-demand skill loading

Multi-Agent Layer
  -> Coordinator
  -> Team Plan
  -> Worker dispatch
  -> WorkerResult aggregation
  -> Team synthesis
```

## Core Features

### Agent Runtime / Harness

- Recoverable Agent Loop with planning, tool execution, observation feedback, and continued reasoning.
- Run lifecycle states such as `created`, `running`, `waiting_approval`, `completed`, `failed`, and `cancelled`.
- Persistent run events for frontend visualization and debugging.
- Approval pause / resume support using checkpointed pending tool calls.
- Timeout, max-step guardrails, cancellation, and interrupted run recovery.

### Tool Calling and Approval

- Unified tool definitions with name, description, input schema, permission level, read/write metadata, and result normalization.
- File read/write, search, shell, web, skill, MCP, and subagent tools.
- Diff review for file creation and edits.
- Approval gate for risky actions such as file mutation and shell execution.
- Safer default behavior: ordinary text file writes should prefer file tools over shell commands.

### Context Engineering

The context system is designed as a layered pipeline instead of blindly concatenating everything into one prompt.

- Stable system prompt and dynamic context are separated.
- Project rules, runtime environment, recent messages, tool observations, agent events, memory, skills, and handoff packages are represented as structured sections.
- Token budget, reserved output tokens, auto-compact threshold, and remaining context capacity are tracked.
- Context compaction supports lightweight previews, structured summaries, manual compaction, automatic compaction, and post-compact restoration.
- Large tool outputs are summarized or persisted by reference so the event timeline and frontend are not overloaded by huge payloads.

### Memory System

- Supports both explicit project instructions and automatically distilled memory.
- Uses a memory index to describe available memories without always loading full content.
- Loads relevant memory files on demand based on the current task.
- Supports session memory, long-term memory extraction, memory recall, memory disable rules, and memory write events.
- Designed to avoid treating old memory as higher priority than the current user instruction.

### Skill System

The skill module borrows ideas from Hermes Agent style "skill self-distillation".

- Skills are discovered through lightweight metadata first.
- Full skill content is loaded only when a task actually needs it.
- Successful agent runs can be analyzed to produce reusable skill candidates.
- Skill candidates can include task goal, tool chain, changed files, validation evidence, and reusable workflow notes.
- The intended loop is: execute -> review -> distill -> reuse.

### MCP and Tool Extension

- Supports MCP-style external tool discovery and invocation.
- MCP tools are normalized into the same tool registry used by built-in tools.
- Includes handling for tool schema mapping, tool name conflicts, resource reading, errors, and fallback diagnostics.
- Keeps the Agent Loop extensible without hard-coding every tool into the planner.

### Coordinator / Worker Multi-Agent

ColdCodeAgent uses a Coordinator / Worker model rather than a free-form swarm.

- Coordinator generates a Team Plan for complex tasks.
- Workers can be assigned roles such as researcher, coder, tester, and reviewer.
- Worker tasks can run in the background and report structured results.
- Team phases can be started, completed, blocked, and synthesized.
- WorkerResult payloads expose findings, changed files, commands, validation results, risks, and blockers.

### Thread Handoff

- Generates a structured handoff package from an existing conversation.
- Captures task goal, current state, completed work, pending work, key decisions, related files, commands, validation results, risks, and next steps.
- Allows a new thread to continue with the important context instead of replaying the whole conversation.

## Tech Stack

### Backend

- Python
- FastAPI
- SQLAlchemy
- Pydantic / pydantic-settings
- SQLite or MySQL-compatible database
- OpenAI-compatible / DeepSeek-compatible chat completions
- SSE event streaming

### Frontend

- React
- TypeScript
- Vite
- TanStack Query
- Zustand
- Tailwind CSS
- lucide-react

### Agent Concepts

- Agent Loop
- Tool Use
- Human-in-the-loop approval
- Diff Review
- Context Engineering
- Memory
- Skill
- MCP
- Coordinator / Worker multi-agent orchestration

## Repository Layout

```text
backend/
  app/
    agent/              Agent runtime, planner, intent, events, subagents
    api/                FastAPI routes
    core/               Configuration and workspace helpers
    db/                 SQLAlchemy session and tables
    models/             API models
    services/           Context, memory, security, handoff services
    tools/              Built-in tool implementations and registry
  pyproject.toml
  uv.lock

frontend/
  src/
    api/                API client
    components/codex/   Agent workspace UI
    store/              UI state
    types/              Frontend types
  package.json
  pnpm-lock.yaml

scripts/
  start-backend.ps1
  start-frontend.ps1
```

## Quick Start

### 1. Backend

```powershell
cd backend
uv sync
copy .env.dev.example .env.dev
```

Edit `backend/.env.dev` and configure your model provider:

```env
CODEAGENT_OPENAI_BASE_URL="https://api.deepseek.com"
CODEAGENT_OPENAI_API_KEY=""
CODEAGENT_OPENAI_MODEL="your_model_name"
```

Start the backend:

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 18787 --reload
```

### 2. Frontend

```powershell
cd frontend
pnpm install
pnpm dev
```

Default frontend URL:

```text
http://127.0.0.1:15173
```

## Environment Notes

- Do not commit real `.env` files.
- Use `.env.dev.example` as the public template.
- Model keys, web search keys, database passwords, and local workspace paths should only exist in your private local environment.

## Public Repository Hygiene

The repository intentionally excludes:

- local environment files;
- virtual environments and dependencies;
- build output;
- runtime storage and databases;
- reference projects used for learning;
- local test artifacts and temporary files.

## License

This project is currently maintained as a personal learning and portfolio project. Add a license before using it as a public open-source project.
