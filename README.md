# ColdCodeAgent

ColdCodeAgent 是一个参考 Codex / Claude Code 架构实现的本地 AI Coding Agent 工作台，面向个人开发者和“超级个体”工作流。项目重点不是简单封装模型 API，而是探索一个真正可运行的 Agent Harness：让模型能够在真实代码仓库中完成代码理解、文件修改、命令执行、审批确认、上下文管理、记忆召回、技能复用和复杂任务协作。

当前项目包含 FastAPI 后端、React 前端、Agent Runtime、工具调用、安全审批、Diff Review、上下文工程、记忆系统、Skill 自我沉淀、MCP 工具扩展、Coordinator / Worker 多 Agent 协作和 Thread Handoff 线程接力等模块。

> 当前状态：个人学习与作品集项目，核心链路已经具备 Demo 能力，部分模块仍在持续迭代。

## 项目目标

ColdCodeAgent 想解决的问题是：普通聊天式代码助手只能“回答问题”，但真实开发任务往往需要一套完整的工程链路。

这个项目重点探索：

- Agent 如何进行“规划 -> 执行 -> 观察 -> 再规划”的循环；
- 如何让模型调用工具，而不是只生成自然语言建议；
- 如何在写文件、编辑文件、执行 Shell 前进行安全审批；
- 如何让前端实时看到模型规划、工具调用、审批等待、上下文压缩等运行过程；
- 如何管理长会话上下文，避免把所有历史内容都塞进模型窗口；
- 如何通过记忆索引和按需加载，让长期记忆服务当前任务；
- 如何把成功任务沉淀成可复用 Skill；
- 如何通过 MCP 扩展外部工具；
- 如何用 Coordinator / Worker 模式拆分复杂任务；
- 如何通过 Thread Handoff 解决长线程卡顿和跨线程上下文断裂。

## 架构概览

```text
前端工作台
  -> 会话 / Run 展示
  -> 工具调用 / 审批 / Diff / 上下文 / Worker 面板
  -> SSE 实时事件流 + 轮询兜底

后端 API
  -> Session / Run / Event 接口
  -> 审批接口
  -> 上下文报告与压缩接口
  -> Thread Handoff 接口

Agent Runtime
  -> 意图识别
  -> 上下文构建
  -> Planner 模型调用
  -> 工具执行
  -> Observation 回灌
  -> 审批暂停 / 恢复
  -> 运行恢复与事件持久化

工具层
  -> 文件工具
  -> 搜索工具
  -> Shell 工具
  -> Web 工具
  -> Skill 工具
  -> MCP 工具
  -> Subagent 工具

上下文 / 记忆 / Skill 层
  -> 分层上下文 section
  -> token 预算与上下文压缩
  -> 项目规则
  -> 记忆索引与按需加载
  -> Skill 发现与按需加载

多 Agent 层
  -> Coordinator
  -> Team Plan
  -> Worker 派发
  -> WorkerResult 聚合
  -> 团队综合
```

## 核心能力

### 1. Agent Runtime / Harness

- 实现可恢复的 Agent Loop，支持模型规划、工具调用、工具结果回灌和继续决策。
- 支持 `created`、`running`、`waiting_approval`、`completed`、`failed`、`cancelled` 等运行状态。
- 将运行过程持久化为事件，方便前端展示和问题排查。
- 支持审批暂停、审批恢复、超时控制、最大步数限制、取消运行和中断恢复。

### 2. 工具调用与安全审批

- 使用统一 Tool Definition 管理工具名称、描述、参数 Schema、权限等级、只读/写入属性和结果摘要。
- 已接入文件读写、代码搜索、Shell、Web、Skill、MCP、Subagent 等工具。
- 对文件写入、文件编辑、Shell 命令等高风险操作加入审批门禁。
- 写文件和编辑文件时生成结构化 Diff Review，让用户能在真实修改前确认变更。
- 普通文本文件写入优先走文件工具，避免模型默认用 Shell 绕过更清晰的 Diff 展示。

### 3. 上下文工程

项目没有简单把所有内容拼进 prompt，而是采用分层上下文策略。

- 区分稳定系统提示词和动态任务上下文。
- 将项目规则、运行环境、最近消息、工具结果、Agent 事件、记忆、Skill、线程交接包等组织成结构化 section。
- 跟踪上下文总预算、保留输出 token、自动压缩阈值、当前已用 token 和剩余窗口。
- 支持轻量预览、结构化摘要、自动压缩、手动压缩和压缩后关键内容恢复。
- 大工具输出不会完整塞进事件流和前端时间线，而是优先保留摘要、预览或引用，避免展示层拖垮运行。

### 4. 记忆系统

- 区分用户显式维护的项目规则和系统自动沉淀的长期记忆。
- 使用记忆索引描述可召回内容，不默认加载所有记忆正文。
- 根据当前任务按需召回相关记忆文件，减少历史信息对当前任务的污染。
- 支持会话记忆、长期记忆抽取、记忆召回、禁用记忆、记忆写入事件和记忆摘要展示。
- 当前用户指令优先级高于历史记忆，避免旧记忆覆盖当前任务约束。

### 5. Skill 自我沉淀

Skill 模块融合了 Hermes Agent 中“技能自我沉淀”的思想。

- 先做轻量 Skill 发现，只暴露技能名称、摘要和适用场景。
- 只有当前任务需要时，才按需加载完整 Skill 内容。
- 能从成功 Agent Run 中提取可复用经验，生成 Skill 候选。
- Skill 候选会结合任务目标、工具调用链、文件变更、验证结果和用户反馈。
- 目标是形成“执行 -> 复盘 -> 沉淀 -> 复用”的个人能力积累闭环。

### 6. MCP 与工具扩展

- 接入 MCP 协议，将外部工具纳入统一 Tool Registry。
- 支持 MCP 工具发现、动态注册、参数映射、调用结果归一化和错误降级。
- 避免把所有工具写死在 Agent 主流程里，使系统可以持续扩展外部工具能力。

### 7. Coordinator / Worker 多 Agent 协作

ColdCodeAgent 不做自由 swarm，而是采用更可控的 Coordinator / Worker 模式。

- Coordinator 负责生成 Team Plan，并拆分复杂任务。
- Worker 可按 researcher、coder、tester、reviewer 等角色执行子任务。
- 支持 worker 后台执行、阶段推进、结果回收、失败阻塞和团队综合。
- WorkerResult 会结构化输出发现、相关文件、执行命令、验证结果、风险和阻塞点。

### 8. Thread Handoff 线程接力

- 从旧会话中提取任务目标、当前状态、已完成工作、待处理事项、关键决策、相关文件、命令结果、风险和下一步建议。
- 生成结构化交接包，并注入新线程。
- 解决长线程卡顿、新线程缺少背景、跨会话重复解释上下文的问题。

## 技术栈

### 后端

- Python
- FastAPI
- SQLAlchemy
- Pydantic / pydantic-settings
- SQLite / MySQL-compatible database
- OpenAI-compatible / DeepSeek-compatible Chat Completions
- SSE 事件流

### 前端

- React
- TypeScript
- Vite
- TanStack Query
- Zustand
- Tailwind CSS
- lucide-react

### Agent 相关

- Agent Loop
- Tool Use
- Human-in-the-loop Approval
- Diff Review
- Context Engineering
- Memory
- Skill
- MCP
- Coordinator / Worker Multi-Agent

## 目录结构

```text
backend/
  app/
    agent/              Agent Runtime、Planner、意图识别、事件、多 Agent
    api/                FastAPI 路由
    core/               配置与工作区工具
    db/                 SQLAlchemy session 与数据表
    models/             API 数据模型
    services/           上下文、记忆、安全审批、线程交接等服务
    tools/              内置工具实现与工具注册
  pyproject.toml
  uv.lock

frontend/
  src/
    api/                API 客户端
    components/codex/   Agent 工作台 UI
    store/              前端状态管理
    types/              前端类型定义
  package.json
  pnpm-lock.yaml

scripts/
  start-backend.ps1
  start-frontend.ps1
```

## 快速启动

### 1. 启动后端

```powershell
cd backend
uv sync
copy .env.dev.example .env.dev
```

编辑 `backend/.env.dev`，配置你的模型服务：

```env
CODEAGENT_OPENAI_BASE_URL="https://api.deepseek.com"
CODEAGENT_OPENAI_API_KEY=""
CODEAGENT_OPENAI_MODEL="your_model_name"
```

启动后端：

```powershell
uv run uvicorn app.main:app --host 127.0.0.1 --port 18787 --reload
```

### 2. 启动前端

```powershell
cd frontend
pnpm install
pnpm dev
```

默认前端地址：

```text
http://127.0.0.1:15173
```

## 环境变量说明

- 不要提交真实 `.env` 文件。
- 使用 `.env.dev.example` 作为公开配置模板。
- 模型 API Key、搜索 API Key、数据库密码、本地工作区路径等信息只应存在于你的本地环境。

## 公开仓库排除内容

当前公开仓库会排除：

- 本地真实环境变量文件；
- 虚拟环境和依赖目录；
- 前端构建产物；
- 运行时 storage、数据库和日志；
- 本地参考项目；
- 本地测试目录和临时产物；
- 个人 Agent 记忆目录。

## 说明

这是一个个人学习和作品集项目，主要用于展示 AI Coding Agent 的工程化设计与实现思路。项目仍在持续演进中，部分能力是 Demo 级实现，后续会继续围绕上下文管理、工具安全、多 Agent 协作和 Skill 自我沉淀做增强。
