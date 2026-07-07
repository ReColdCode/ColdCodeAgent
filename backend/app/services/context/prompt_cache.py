from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import Column, DateTime, Integer, MetaData, String, Table, Text, case, select
from sqlalchemy.orm import Session

from app.agent.events import new_agent_id
from app.core.compat import utc_now
from app.db.session import engine

metadata = MetaData()

prompt_cache_events_table = Table(
    "codeagent_prompt_cache_events",
    metadata,
    Column("id", String(64), primary_key=True),
    Column("session_id", String(64), nullable=True, index=True),
    Column("run_id", String(64), nullable=True, index=True),
    Column("cache_key", String(64), nullable=False, index=True),
    Column("prefix_hash", String(64), nullable=False),
    Column("dynamic_hash", String(64), nullable=False),
    Column("model", String(128), nullable=False),
    Column("status", String(32), nullable=False),
    Column("hit_tokens", Integer, nullable=False, default=0),
    Column("miss_tokens", Integer, nullable=False, default=0),
    Column("metadata_json", Text, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)


@dataclass(frozen=True)
class PromptCachePlan:
    system_prompt: str
    user_prompt: str
    prefix_hash: str
    dynamic_hash: str
    cache_key: str
    expected_hit: bool
    break_reasons: list[str]
    system_hash: str = ""
    tool_hash: str = ""
    response_format_hash: str = ""
    temperature_hash: str = ""
    request_params_hash: str = ""
    cache_strategy: str = "deepseek_stable_prefix"


@dataclass(frozen=True)
class PromptCacheUsage:
    hit_tokens: int = 0
    miss_tokens: int = 0
    supported: bool = False

    @property
    def total_tokens(self) -> int:
        return self.hit_tokens + self.miss_tokens

    @property
    def hit_ratio(self) -> float:
        if self.total_tokens <= 0:
            return 0.0
        return round(self.hit_tokens / self.total_tokens, 4)


@dataclass(frozen=True)
class PromptCachePendingChanges:
    system_prompt_changed: bool = False
    tool_catalog_changed: bool = False
    model_changed: bool = False
    stable_prefix_changed: bool = False
    response_format_changed: bool = False
    temperature_changed: bool = False
    cache_strategy_changed: bool = False
    dynamic_tail_changed: bool = False
    previous_model: str = ""
    new_model: str = ""
    previous_cache_strategy: str = ""
    new_cache_strategy: str = ""
    previous_tool_names: list[str] = field(default_factory=list)
    new_tool_names: list[str] = field(default_factory=list)
    added_tools: list[str] = field(default_factory=list)
    removed_tools: list[str] = field(default_factory=list)
    changed_tools: list[str] = field(default_factory=list)

    @property
    def any_cache_key_change(self) -> bool:
        return (
            self.system_prompt_changed
            or self.tool_catalog_changed
            or self.model_changed
            or self.stable_prefix_changed
            or self.response_format_changed
            or self.temperature_changed
            or self.cache_strategy_changed
        )

    def reasons(self) -> list[str]:
        reasons: list[str] = []
        if self.model_changed:
            reasons.append("model_changed")
        if self.system_prompt_changed:
            reasons.append("system_prompt_changed")
        if self.tool_catalog_changed:
            reasons.append("tool_catalog_changed")
        if self.stable_prefix_changed:
            reasons.append("stable_prefix_changed")
        if self.response_format_changed:
            reasons.append("response_format_changed")
        if self.temperature_changed:
            reasons.append("temperature_changed")
        if self.cache_strategy_changed:
            reasons.append("cache_strategy_changed")
        return reasons

    def to_metadata(self) -> dict[str, Any]:
        return {
            "system_prompt_changed": self.system_prompt_changed,
            "tool_catalog_changed": self.tool_catalog_changed,
            "model_changed": self.model_changed,
            "stable_prefix_changed": self.stable_prefix_changed,
            "response_format_changed": self.response_format_changed,
            "temperature_changed": self.temperature_changed,
            "cache_strategy_changed": self.cache_strategy_changed,
            "dynamic_tail_changed": self.dynamic_tail_changed,
            "previous_model": self.previous_model,
            "new_model": self.new_model,
            "previous_cache_strategy": self.previous_cache_strategy,
            "new_cache_strategy": self.new_cache_strategy,
            "previous_tool_names": self.previous_tool_names,
            "new_tool_names": self.new_tool_names,
            "added_tools": self.added_tools,
            "removed_tools": self.removed_tools,
            "changed_tools": self.changed_tools,
        }


@dataclass
class PromptCacheState:
    prefix_hash: str
    dynamic_hash: str
    system_hash: str
    tool_hash: str
    tool_hashes_by_name: dict[str, str]
    tool_names: list[str]
    model: str
    response_format_hash: str
    temperature_hash: str
    request_params_hash: str
    cache_strategy: str
    call_count: int = 1
    previous_hit_tokens: int | None = None
    previous_miss_tokens: int | None = None
    previous_response_at: datetime | None = None
    pending_changes: PromptCachePendingChanges | None = None
    compaction_reset_pending: bool = False
    cache_deletion_pending: bool = False


class PromptCacheService:
    """C-layer prompt cache planner and diagnostics.

    Claude Code explicitly marks cache breakpoints for Anthropic. DeepSeek's cache is
    provider-side, so this service follows the same idea in a DeepSeek-friendly way:
    keep a byte-stable prefix, put changing conversation data in the tail, then use
    returned prompt_cache_* tokens to detect and explain cache breaks.
    """

    stable_cache_version = "codeagent-prompt-cache-v2"
    cache_strategy = "deepseek_stable_prefix"
    break_min_drop_tokens = 2_000
    break_drop_ratio = 0.05
    ttl_seconds = 300
    max_tracked_states = 20

    def __init__(self) -> None:
        self._states: dict[str, PromptCacheState] = {}

    def ensure_schema(self) -> None:
        metadata.create_all(bind=engine, tables=[prompt_cache_events_table])

    def build_planner_prompt(
        self,
        *,
        model: str,
        tool_descriptions: str,
        context_lines: list[str],
        observation_text: str,
        prompt: str,
        session_id: str | None = None,
        run_id: str | None = None,
        response_format: dict[str, Any] | None = None,
        temperature: float = 0.2,
    ) -> PromptCachePlan:
        response_format = response_format or {"type": "json_object"}
        request_params_hash = self._hash(
            {
                "model": model,
                "response_format": response_format,
                "temperature": temperature,
            }
        )
        system_prompt = self._stable_system_prompt()
        dynamic_context = "\n".join(context_lines[-12:])
        user_prompt = (
            "当前上下文:\n"
            + dynamic_context
            + "\n\n已有工具观察:\n"
            + observation_text
            + "\n\n用户最新需求:\n"
            + prompt
        )
        system_hash = self._hash(system_prompt)
        tool_hash = self._hash(self._canonical_json(tool_descriptions))
        response_format_hash = self._hash(response_format)
        temperature_hash = self._hash(temperature)
        prefix_hash = self._hash(
            {
                "version": self.stable_cache_version,
                "cache_strategy": self.cache_strategy,
                "model": model,
                "system_hash": system_hash,
                "tool_hash": tool_hash,
                "request_params_hash": request_params_hash,
            }
        )
        dynamic_hash = self._hash(
            {
                "context": dynamic_context,
                "observations": observation_text,
                "prompt": prompt,
            }
        )
        cache_key = self._tracking_key(session_id=session_id, run_id=run_id)
        return PromptCachePlan(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            prefix_hash=prefix_hash,
            dynamic_hash=dynamic_hash,
            cache_key=cache_key,
            expected_hit=False,
            break_reasons=[],
            system_hash=system_hash,
            tool_hash=tool_hash,
            response_format_hash=response_format_hash,
            temperature_hash=temperature_hash,
            request_params_hash=request_params_hash,
            cache_strategy=self.cache_strategy,
        )

    def record_request(
        self,
        db: Session | None,
        *,
        plan: PromptCachePlan,
        session_id: str | None,
        run_id: str | None,
        model: str,
        tool_descriptions: str = "",
    ) -> PromptCachePlan:
        state, changes = self.record_prompt_state(
            plan=plan,
            model=model,
            tool_descriptions=tool_descriptions,
        )
        break_reasons = ["cold_start"] if state.call_count == 1 else changes.reasons()
        if state.compaction_reset_pending:
            break_reasons.append("context_compacted")
        if state.cache_deletion_pending:
            break_reasons.append("cache_deletion_pending")
        planned = PromptCachePlan(
            system_prompt=plan.system_prompt,
            user_prompt=plan.user_prompt,
            prefix_hash=plan.prefix_hash,
            dynamic_hash=plan.dynamic_hash,
            cache_key=plan.cache_key,
            expected_hit=state.call_count > 1 and not break_reasons,
            break_reasons=break_reasons,
            system_hash=plan.system_hash,
            tool_hash=plan.tool_hash,
            response_format_hash=plan.response_format_hash,
            temperature_hash=plan.temperature_hash,
            request_params_hash=plan.request_params_hash,
            cache_strategy=plan.cache_strategy,
        )
        self._insert_event(
            db,
            session_id=session_id,
            run_id=run_id,
            plan=planned,
            model=model,
            status="request",
            usage=PromptCacheUsage(),
            metadata={
                "expected_hit": planned.expected_hit,
                "break_reasons": break_reasons,
                "changes": changes.to_metadata(),
                "call_count": state.call_count,
                "request_params_hash": plan.request_params_hash,
                "prefix_hash": plan.prefix_hash,
                "dynamic_hash": plan.dynamic_hash,
            },
        )
        return planned

    def record_prompt_state(
        self,
        *,
        plan: PromptCachePlan,
        model: str,
        tool_descriptions: str = "",
    ) -> tuple[PromptCacheState, PromptCachePendingChanges]:
        tool_names = self._tool_names(tool_descriptions)
        tool_hashes_by_name = self._tool_hashes_by_name(tool_descriptions)
        state = self._states.get(plan.cache_key)
        if state is None:
            self._evict_old_states_if_needed()
            state = PromptCacheState(
                prefix_hash=plan.prefix_hash,
                dynamic_hash=plan.dynamic_hash,
                system_hash=plan.system_hash,
                tool_hash=plan.tool_hash,
                tool_hashes_by_name=tool_hashes_by_name,
                tool_names=tool_names,
                model=model,
                response_format_hash=plan.response_format_hash,
                temperature_hash=plan.temperature_hash,
                request_params_hash=plan.request_params_hash,
                cache_strategy=plan.cache_strategy,
            )
            self._states[plan.cache_key] = state
            changes = PromptCachePendingChanges()
            state.pending_changes = changes
            return state, changes

        changes = self._compare_state(
            state,
            plan=plan,
            model=model,
            tool_names=tool_names,
            tool_hashes_by_name=tool_hashes_by_name,
        )
        state.call_count += 1
        state.prefix_hash = plan.prefix_hash
        state.dynamic_hash = plan.dynamic_hash
        state.system_hash = plan.system_hash
        state.tool_hash = plan.tool_hash
        state.tool_hashes_by_name = tool_hashes_by_name
        state.tool_names = tool_names
        state.model = model
        state.response_format_hash = plan.response_format_hash
        state.temperature_hash = plan.temperature_hash
        state.request_params_hash = plan.request_params_hash
        state.cache_strategy = plan.cache_strategy
        state.pending_changes = changes
        return state, changes

    def record_response(
        self,
        db: Session | None,
        *,
        plan: PromptCachePlan,
        session_id: str | None,
        run_id: str | None,
        model: str,
        response_body: dict[str, Any],
    ) -> PromptCacheUsage:
        usage = self.extract_usage(response_body)
        state = self._states.get(plan.cache_key)
        metadata = self._response_metadata(plan=plan, usage=usage, state=state)
        status = self._response_status(usage=usage, metadata=metadata)
        self._insert_event(
            db,
            session_id=session_id,
            run_id=run_id,
            plan=plan,
            model=model,
            status=status,
            usage=usage,
            metadata=metadata,
        )
        if state is not None:
            state.previous_hit_tokens = usage.hit_tokens if usage.supported else None
            state.previous_miss_tokens = usage.miss_tokens if usage.supported else None
            state.previous_response_at = utc_now()
            state.compaction_reset_pending = False
            state.cache_deletion_pending = False
            state.pending_changes = None
        return usage

    def notify_compaction(self, db: Session | None, *, session_id: str, run_id: str | None) -> None:
        tracking_key = self._tracking_key(session_id=session_id, run_id=run_id)
        state = self._states.get(tracking_key)
        if state is not None:
            state.previous_hit_tokens = None
            state.previous_miss_tokens = None
            state.previous_response_at = None
            state.compaction_reset_pending = True
            state.pending_changes = None
        plan = PromptCachePlan(
            system_prompt="",
            user_prompt="",
            prefix_hash="compaction",
            dynamic_hash="compaction",
            cache_key=tracking_key,
            expected_hit=False,
            break_reasons=["context_compacted"],
        )
        self._insert_event(
            db,
            session_id=session_id,
            run_id=run_id,
            plan=plan,
            model="",
            status="compaction_reset",
            usage=PromptCacheUsage(),
            metadata={"reason": "context_compacted"},
        )

    def notify_cache_deletion(
        self,
        db: Session | None,
        *,
        session_id: str | None,
        run_id: str | None,
        deleted_refs: list[str] | None = None,
    ) -> None:
        tracking_key = self._tracking_key(session_id=session_id, run_id=run_id)
        state = self._states.get(tracking_key)
        if state is not None:
            state.cache_deletion_pending = True
        plan = PromptCachePlan(
            system_prompt="",
            user_prompt="",
            prefix_hash="cache_deletion",
            dynamic_hash="cache_deletion",
            cache_key=tracking_key,
            expected_hit=False,
            break_reasons=["cache_deletion_pending"],
        )
        self._insert_event(
            db,
            session_id=session_id,
            run_id=run_id,
            plan=plan,
            model="",
            status="cache_deletion_pending",
            usage=PromptCacheUsage(),
            metadata={"deleted_refs": deleted_refs or []},
        )

    @staticmethod
    def extract_usage(response_body: dict[str, Any]) -> PromptCacheUsage:
        usage = response_body.get("usage")
        if not isinstance(usage, dict):
            return PromptCacheUsage()
        has_hit = "prompt_cache_hit_tokens" in usage
        has_miss = "prompt_cache_miss_tokens" in usage
        if not has_hit and not has_miss:
            return PromptCacheUsage()
        return PromptCacheUsage(
            hit_tokens=int(usage.get("prompt_cache_hit_tokens") or 0),
            miss_tokens=int(usage.get("prompt_cache_miss_tokens") or 0),
            supported=True,
        )

    def latest_for_session(
        self,
        db: Session,
        *,
        session_id: str,
    ) -> dict[str, Any] | None:
        self.ensure_schema()
        row = (
            db.execute(
                select(prompt_cache_events_table)
                .where(prompt_cache_events_table.c.session_id == session_id)
                .order_by(
                    prompt_cache_events_table.c.created_at.desc(),
                    case(
                        (prompt_cache_events_table.c.status == "cache_break", 0),
                        (prompt_cache_events_table.c.status == "hit", 1),
                        (prompt_cache_events_table.c.status == "miss", 1),
                        (prompt_cache_events_table.c.status == "unknown", 1),
                        (prompt_cache_events_table.c.status == "request", 2),
                        (prompt_cache_events_table.c.status == "compaction_reset", 3),
                        (prompt_cache_events_table.c.status == "cache_deletion_pending", 3),
                        else_=2,
                    ).asc(),
                    prompt_cache_events_table.c.id.desc(),
                )
                .limit(1)
            )
            .mappings()
            .one_or_none()
        )
        return dict(row) if row else None

    def _response_metadata(
        self,
        *,
        plan: PromptCachePlan,
        usage: PromptCacheUsage,
        state: PromptCacheState | None,
    ) -> dict[str, Any]:
        changes = state.pending_changes if state else None
        previous_hit = state.previous_hit_tokens if state else None
        previous_miss = state.previous_miss_tokens if state else None
        previous_response_at = state.previous_response_at if state else None
        token_drop = (
            previous_hit - usage.hit_tokens
            if usage.supported and previous_hit is not None
            else 0
        )
        drop_ratio = (
            round(token_drop / previous_hit, 4)
            if usage.supported and previous_hit and token_drop > 0
            else 0.0
        )
        possible_ttl_expiry = self._possible_ttl_expiry(previous_response_at)
        expected_drop = bool(
            state and (state.compaction_reset_pending or state.cache_deletion_pending)
        )
        cache_break_detected = (
            usage.supported
            and not expected_drop
            and previous_hit is not None
            and token_drop >= self.break_min_drop_tokens
            and drop_ratio > self.break_drop_ratio
        )
        reason = self._cache_break_reason(
            cache_break_detected=cache_break_detected,
            changes=changes,
            possible_ttl_expiry=possible_ttl_expiry,
        )
        return {
            "expected_hit": plan.expected_hit,
            "provider_usage_supported": usage.supported,
            "hit_ratio": usage.hit_ratio,
            "previous_hit_tokens": previous_hit,
            "previous_miss_tokens": previous_miss,
            "current_hit_tokens": usage.hit_tokens,
            "current_miss_tokens": usage.miss_tokens,
            "token_drop": token_drop,
            "drop_ratio": drop_ratio,
            "cache_break_detected": cache_break_detected,
            "expected_drop": expected_drop,
            "possible_ttl_expiry": possible_ttl_expiry,
            "reason": reason,
            "break_reasons": plan.break_reasons,
            "request_params_hash": plan.request_params_hash,
            "prefix_hash": plan.prefix_hash,
            "dynamic_hash": plan.dynamic_hash,
            "changes": (
                changes.to_metadata()
                if changes
                else PromptCachePendingChanges().to_metadata()
            ),
        }

    def _response_status(self, *, usage: PromptCacheUsage, metadata: dict[str, Any]) -> str:
        if not usage.supported:
            return "unknown"
        if metadata["cache_break_detected"]:
            return "cache_break"
        if usage.hit_tokens > 0:
            return "hit"
        return "miss"

    def _insert_event(
        self,
        db: Session | None,
        *,
        session_id: str | None,
        run_id: str | None,
        plan: PromptCachePlan,
        model: str,
        status: str,
        usage: PromptCacheUsage,
        metadata: dict[str, Any],
    ) -> None:
        if db is None:
            return
        self.ensure_schema()
        db.execute(
            prompt_cache_events_table.insert().values(
                id=new_agent_id("pcache"),
                session_id=session_id,
                run_id=run_id,
                cache_key=plan.cache_key,
                prefix_hash=plan.prefix_hash,
                dynamic_hash=plan.dynamic_hash,
                model=model,
                status=status,
                hit_tokens=usage.hit_tokens,
                miss_tokens=usage.miss_tokens,
                metadata_json=json.dumps(metadata, ensure_ascii=False),
                created_at=utc_now(),
            )
        )

    def _compare_state(
        self,
        state: PromptCacheState,
        *,
        plan: PromptCachePlan,
        model: str,
        tool_names: list[str],
        tool_hashes_by_name: dict[str, str],
    ) -> PromptCachePendingChanges:
        previous_tools = set(state.tool_names)
        new_tools = set(tool_names)
        changed_tools = self._changed_tool_names(
            previous_hashes=state.tool_hashes_by_name,
            new_hashes=tool_hashes_by_name,
            common_tools=previous_tools & new_tools,
        )
        return PromptCachePendingChanges(
            system_prompt_changed=state.system_hash != plan.system_hash,
            tool_catalog_changed=state.tool_hash != plan.tool_hash,
            model_changed=state.model != model,
            stable_prefix_changed=state.prefix_hash != plan.prefix_hash,
            response_format_changed=state.response_format_hash != plan.response_format_hash,
            temperature_changed=state.temperature_hash != plan.temperature_hash,
            cache_strategy_changed=state.cache_strategy != plan.cache_strategy,
            dynamic_tail_changed=state.dynamic_hash != plan.dynamic_hash,
            previous_model=state.model,
            new_model=model,
            previous_cache_strategy=state.cache_strategy,
            new_cache_strategy=plan.cache_strategy,
            previous_tool_names=state.tool_names,
            new_tool_names=tool_names,
            added_tools=sorted(new_tools - previous_tools),
            removed_tools=sorted(previous_tools - new_tools),
            changed_tools=changed_tools,
        )

    def _evict_old_states_if_needed(self) -> None:
        while len(self._states) >= self.max_tracked_states:
            oldest_key = next(iter(self._states))
            self._states.pop(oldest_key, None)

    @staticmethod
    def _cache_break_reason(
        *,
        cache_break_detected: bool,
        changes: PromptCachePendingChanges | None,
        possible_ttl_expiry: bool,
    ) -> str:
        if not cache_break_detected:
            return ""
        reasons = changes.reasons() if changes else []
        if reasons:
            return ", ".join(reasons)
        if possible_ttl_expiry:
            return "possible_ttl_expiry"
        return "likely_server_side_or_unknown"

    def _possible_ttl_expiry(self, previous_response_at: datetime | None) -> bool:
        if previous_response_at is None:
            return False
        return utc_now() - previous_response_at > timedelta(seconds=self.ttl_seconds)

    @staticmethod
    def _stable_system_prompt() -> str:
        return (
            "你是 CodeAgent 的编排决策器。只输出 JSON，不要输出 Markdown。\n"
            "JSON 格式: "
            '{"kind":"reply|tool|done","content":"说明",'
            '"tool_calls":[{"id":"可选","name":"工具名","input":{}}],'
            '"plan":["步骤"]}。\n'
            "只有需要继续执行工具时才输出 kind=tool。\n"
            "如果已有观察足够回答，就输出 kind=done。\n"
            "可用工具由本次模型请求的 tools 字段提供；不要调用未提供的工具。\n"
            "系统提示词只描述稳定行为规则。工具 schema、MEMORY.md 索引、记忆正文、"
            "SKILL.md 全文和上下文诊断信息都不属于 system prompt 主体。\n"
            "工具使用原则：读取文件用 read_file，列目录用 list_project_files，搜索用 "
            "grep_project 或 glob_files，创建或覆盖普通文本文件用 write_file，定点替换用 "
            "edit_file。只有用户明确要求执行终端命令，或专用文件工具无法完成任务时，"
            "才使用 run_shell_command。\n"
            "写入、shell、删除、外部访问等风险动作必须经过安全策略和审批链路。"
        )

    @staticmethod
    def _tracking_key(*, session_id: str | None, run_id: str | None) -> str:
        return session_id or run_id or "planner-main"

    @staticmethod
    def _canonical_json(value: str) -> Any:
        try:
            return json.loads(value)
        except json.JSONDecodeError:
            return value

    @classmethod
    def _tool_names(cls, tool_descriptions: str) -> list[str]:
        value = cls._canonical_json(tool_descriptions)
        if not isinstance(value, list):
            return []
        names: list[str] = []
        for item in value:
            if isinstance(item, dict) and item.get("name"):
                names.append(str(item["name"]))
        return sorted(names)

    @classmethod
    def _tool_hashes_by_name(cls, tool_descriptions: str) -> dict[str, str]:
        value = cls._canonical_json(tool_descriptions)
        if not isinstance(value, list):
            return {}
        hashes: dict[str, str] = {}
        for index, item in enumerate(value):
            if not isinstance(item, dict):
                continue
            name = str(item.get("name") or f"__tool_{index}")
            hashes[name] = cls._hash(item)
        return hashes

    @staticmethod
    def _changed_tool_names(
        *,
        previous_hashes: dict[str, str],
        new_hashes: dict[str, str],
        common_tools: set[str],
    ) -> list[str]:
        return sorted(
            name
            for name in common_tools
            if previous_hashes.get(name) != new_hashes.get(name)
        )

    @staticmethod
    def _hash(value: Any) -> str:
        payload = json.dumps(value, ensure_ascii=False, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
