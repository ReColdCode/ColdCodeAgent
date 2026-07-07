from __future__ import annotations

import uuid
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.agent.events import append_event, commit_agent_progress
from app.agent.state import AgentEventKind, AgentRunStatus
from app.db.tables import AgentEventTable, AgentRunTable
from app.models.tool import ToolContext


PROPOSE_TOOL_NAME = "skill_propose_from_run"
DISCOVER_TOOL_NAME = "discover_skills"
MATCH_TOOL_NAME = "skill_match"
SKILL_MATCH_AUTO_LOAD_THRESHOLD = 0.78
SKILL_MATCH_SUGGEST_THRESHOLD = 0.45


class SkillLifecycleCoordinator:
    def maybe_suggest_skills_for_prompt(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        tools: Any,
        prompt: str,
    ) -> None:
        if not prompt.strip():
            return
        tool_name = MATCH_TOOL_NAME if _has_tool(tools, MATCH_TOOL_NAME) else DISCOVER_TOOL_NAME
        if not _has_tool(tools, tool_name):
            return
        tool_input = (
            {
                "query": prompt,
                "scope": "all",
                "max_results": 5,
                "auto_load_threshold": SKILL_MATCH_AUTO_LOAD_THRESHOLD,
                "suggest_threshold": SKILL_MATCH_SUGGEST_THRESHOLD,
            }
            if tool_name == MATCH_TOOL_NAME
            else {"query": prompt, "limit": 3}
        )
        self._append_skill_match_started(
            db,
            run=run,
            source=tool_name,
            query=prompt,
            tool_input=tool_input,
        )
        commit_agent_progress(db)
        try:
            result = tools.execute(
                tool_name,
                tool_input,
                _tool_context(tools, run, f"skill-suggest-{uuid.uuid4().hex[:8]}", db),
            )
        except Exception as exc:
            self._append_skill_match_failed(
                db,
                run=run,
                source=tool_name,
                query=prompt,
                reason=str(exc),
            )
            commit_agent_progress(db)
            return
        if not getattr(result, "success", False):
            self._append_skill_match_failed(
                db,
                run=run,
                source=tool_name,
                query=prompt,
                reason=str(getattr(result, "content", "") or "skill_match_failed"),
                payload=dict(getattr(result, "payload", {}) or {}),
            )
            commit_agent_progress(db)
            return
        payload = dict(getattr(result, "payload", {}) or {})
        matches = _extract_skill_matches(payload)
        if not matches:
            self._append_skill_match_no_match(
                db,
                run=run,
                source=tool_name,
                query=prompt,
                payload=payload,
            )
            commit_agent_progress(db)
            return
        load_matches = [
            item
            for item in matches
            if item.get("decision") == "load" or item.get("event_type") == AgentEventKind.SKILL_LOADED.value
        ]
        suggest_matches = [item for item in matches if item not in load_matches]
        if load_matches:
            self._append_skill_match_event(
                db,
                run=run,
                kind=AgentEventKind.SKILL_LOADED,
                source=tool_name,
                matches=load_matches,
                title="已加载 Skill",
                summary="已加载高相关 Skill，planner 可按此流程执行。",
            )
        if suggest_matches:
            self._append_skill_match_event(
                db,
                run=run,
                kind=AgentEventKind.SKILL_SUGGESTED,
                source=tool_name,
                matches=suggest_matches,
                title="建议使用 Skill",
                summary="发现可能相关的 Skill，可按需加载。",
            )
        commit_agent_progress(db)

    def _append_skill_match_started(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        source: str,
        query: str,
        tool_input: dict[str, Any],
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.SKILL_MATCH_STARTED,
            content="正在匹配可复用 Skill。",
            payload={
                "event_type": AgentEventKind.SKILL_MATCH_STARTED.value,
                "summary": "正在根据当前任务匹配可复用 Skill。",
                "source": source,
                "query": query,
                "threshold": {
                    "auto_load_threshold": tool_input.get("auto_load_threshold"),
                    "suggest_threshold": tool_input.get("suggest_threshold"),
                },
                "max_results": tool_input.get("max_results") or tool_input.get("limit"),
                "display_title": "匹配 Skill",
                "display_summary": "正在根据当前任务匹配可复用 Skill。",
                "display_detail": query[:240],
                "status_text": "正在匹配可复用 Skill。",
                "progress_state": "running",
            },
        )

    def _append_skill_match_no_match(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        source: str,
        query: str,
        payload: dict[str, Any],
    ) -> None:
        top = _extract_top_scores(payload)
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.SKILL_MATCH_NO_MATCH,
            content="没有匹配到可复用 Skill。",
            payload={
                "event_type": AgentEventKind.SKILL_MATCH_NO_MATCH.value,
                "summary": "没有匹配到可复用 Skill。",
                "source": source,
                "query": query,
                "match_count": 0,
                "top_scores": top,
                "threshold": {
                    "auto_load_threshold": SKILL_MATCH_AUTO_LOAD_THRESHOLD
                    if source == MATCH_TOOL_NAME
                    else None,
                    "suggest_threshold": SKILL_MATCH_SUGGEST_THRESHOLD
                    if source == MATCH_TOOL_NAME
                    else None,
                },
                "display_title": "未匹配 Skill",
                "display_summary": "没有匹配到可复用 Skill。",
                "display_detail": f"top_scores={top}",
                "status_text": "没有匹配到可复用 Skill。",
                "progress_state": "completed",
            },
        )

    def _append_skill_match_failed(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        source: str,
        query: str,
        reason: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.SKILL_MATCH_FAILED,
            content=f"Skill 匹配失败：{reason}",
            payload={
                **(payload or {}),
                "event_type": AgentEventKind.SKILL_MATCH_FAILED.value,
                "summary": "Skill 匹配失败。",
                "source": source,
                "query": query,
                "reason": reason,
                "display_title": "Skill 匹配失败",
                "display_summary": reason,
                "display_detail": reason,
                "status_text": reason,
                "progress_state": "failed",
            },
        )

    def _append_skill_match_event(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        kind: AgentEventKind,
        source: str,
        matches: list[dict[str, Any]],
        title: str,
        summary: str,
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=kind,
            content=summary,
            payload={
                "event_type": kind.value,
                "summary": summary,
                "source": source,
                "source_run_id": run.id,
                "matches": matches,
                "skill_names": [item.get("skill_name") for item in matches if item.get("skill_name")],
                "confidence": _best_score(matches),
                "display_title": title,
                "display_summary": summary,
                "display_detail": " / ".join(
                    str(item.get("skill_name") or item.get("name") or "") for item in matches[:3]
                ),
                "status_text": summary,
                "progress_state": "completed",
            },
        )

    def maybe_propose_skill_from_run(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        tools: Any,
        finish_reason: str,
    ) -> None:
        if run.agent_role == "worker":
            return
        if not self._eligible_for_skill_candidate(db, run=run, finish_reason=finish_reason):
            return
        if not _has_tool(tools, PROPOSE_TOOL_NAME):
            return
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.SKILL_CANDIDATE_STARTED,
            content="正在分析本次 run 是否值得沉淀为 Skill。",
            payload={
                "event_type": AgentEventKind.SKILL_CANDIDATE_STARTED.value,
                "summary": "正在分析本次成功任务是否包含可复用流程。",
                "source_run_id": run.id,
                "finish_reason": finish_reason,
                "display_title": "分析 Skill 候选",
                "display_summary": "正在分析本次成功任务是否包含可复用流程。",
                "display_detail": "正在调用 skill_propose_from_run 生成候选草稿。",
                "status_text": "正在生成 Skill 候选。",
                "progress_state": "running",
            },
        )
        commit_agent_progress(db)
        try:
            result = tools.execute(
                PROPOSE_TOOL_NAME,
                {
                    "run_id": run.id,
                    "session_id": run.session_id,
                    "scope": "project",
                    "min_tool_calls": 5,
                    "min_steps": 4,
                },
                _tool_context(tools, run, f"skill-propose-{uuid.uuid4().hex[:8]}", db),
            )
        except Exception as exc:
            self._append_candidate_rejected(
                db,
                run=run,
                reason=f"skill_propose_from_run 调用失败：{exc}",
                source="a_layer_exception",
            )
            return
        payload = dict(getattr(result, "payload", {}) or {})
        if not getattr(result, "success", False):
            self._append_candidate_rejected(
                db,
                run=run,
                reason=str(payload.get("error") or getattr(result, "content", "") or "candidate_failed"),
                source=PROPOSE_TOOL_NAME,
            )
            return
        if payload.get("should_propose") is True:
            evidence = _run_skill_evidence(db, run.id)
            candidate_payload = _candidate_payload_with_evidence(payload, evidence)
            append_event(
                db,
                run_id=run.id,
                session_id=run.session_id,
                kind=AgentEventKind.SKILL_CANDIDATE,
                content=str(candidate_payload.get("summary") or "已生成 Skill 候选。"),
                payload={
                    **candidate_payload,
                    "event_type": AgentEventKind.SKILL_CANDIDATE.value,
                    "source_run_id": candidate_payload.get("source_run_id") or run.id,
                    "display_title": (
                        "用户描述的 Skill 草稿"
                        if candidate_payload.get("draft_only")
                        else "发现可复用 Skill"
                    ),
                    "display_summary": str(
                        candidate_payload.get("summary")
                        or "这次任务包含稳定的多步流程，可以保存为 Skill。"
                    ),
                    "display_detail": str(candidate_payload.get("reason") or ""),
                    "status_text": (
                        "已生成 Skill 草稿，需要人工补充和确认。"
                        if candidate_payload.get("draft_only")
                        else "已生成 Skill 候选，等待用户确认保存。"
                    ),
                    "progress_state": "waiting_approval",
                },
            )
            commit_agent_progress(db)
            return
        self._append_candidate_rejected(
            db,
            run=run,
            reason=str(payload.get("reason") or "B 层判断本次 run 不适合沉淀为 Skill。"),
            source=PROPOSE_TOOL_NAME,
            payload=payload,
        )

    def _eligible_for_skill_candidate(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        finish_reason: str,
    ) -> bool:
        if run.status != AgentRunStatus.COMPLETED.value or finish_reason != "completed":
            return False
        if _has_event(db, run.id, AgentEventKind.SKILL_CANDIDATE) or _has_event(
            db,
            run.id,
            AgentEventKind.SKILL_CANDIDATE_REJECTED,
        ):
            return False
        rows = _run_events(db, run.id)
        if any(item.kind == AgentEventKind.RUN_CANCELLED.value for item in rows):
            return False
        if any(_approval_rejected(item) for item in rows):
            return False
        if any(item.kind == AgentEventKind.ERROR.value for item in rows):
            return False
        tool_call_count = sum(1 for item in rows if item.kind == AgentEventKind.TOOL_CALL.value)
        step_count = _max_step(rows)
        explicit = any(_explicit_skill_instruction(item) for item in rows)
        return explicit or tool_call_count >= 5 or (step_count >= 4 and tool_call_count > 0)

    def _append_candidate_rejected(
        self,
        db: Session,
        *,
        run: AgentRunTable,
        reason: str,
        source: str,
        payload: dict[str, Any] | None = None,
    ) -> None:
        append_event(
            db,
            run_id=run.id,
            session_id=run.session_id,
            kind=AgentEventKind.SKILL_CANDIDATE_REJECTED,
            content=f"未生成 Skill 候选：{reason}",
            payload={
                **(payload or {}),
                "event_type": AgentEventKind.SKILL_CANDIDATE_REJECTED.value,
                "summary": "本次 run 未生成 Skill 候选。",
                "reason": reason,
                "source": source,
                "source_run_id": run.id,
                "display_title": "未生成 Skill 候选",
                "display_summary": reason,
                "display_detail": reason,
                "status_text": reason,
                "progress_state": "completed",
            },
        )
        commit_agent_progress(db)


def _tool_context(tools: Any, run: AgentRunTable, tool_use_id: str, db: Session) -> ToolContext:
    return ToolContext(
        workspace_root=str(getattr(tools, "workspace_root", "")),
        run_id=run.id,
        session_id=run.session_id,
        tool_use_id=tool_use_id,
        db_session=db,
    )


def _has_tool(tools: Any, name: str) -> bool:
    has_tool = getattr(tools, "has_tool", None)
    if callable(has_tool):
        try:
            return bool(has_tool(name))
        except Exception:
            return False
    try:
        return any(item.get("name") == name for item in tools.list_tools())
    except Exception:
        return False


def _run_events(db: Session, run_id: str) -> list[AgentEventTable]:
    return list(
        db.scalars(
            select(AgentEventTable)
            .where(AgentEventTable.run_id == run_id)
            .order_by(AgentEventTable.sequence)
        )
    )


def _has_event(db: Session, run_id: str, kind: AgentEventKind) -> bool:
    pending = any(
        isinstance(event, AgentEventTable)
        and event.run_id == run_id
        and event.kind == kind.value
        for event in db.new
    )
    if pending:
        return True
    return bool(
        db.scalar(
            select(AgentEventTable.id)
            .where(AgentEventTable.run_id == run_id, AgentEventTable.kind == kind.value)
            .limit(1)
        )
    )


def _max_step(rows: list[AgentEventTable]) -> int:
    max_step = 0
    for row in rows:
        payload = _payload(row)
        value = payload.get("step")
        if isinstance(value, int):
            max_step = max(max_step, value)
    return max_step


def _payload(row: AgentEventTable) -> dict[str, Any]:
    import json

    try:
        value = json.loads(row.payload_json)
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _approval_rejected(row: AgentEventTable) -> bool:
    if row.kind != AgentEventKind.APPROVAL_RESOLVED.value:
        return False
    payload = _payload(row)
    return payload.get("approved") is False or payload.get("decision") == "reject"


def _run_skill_evidence(db: Session, run_id: str) -> dict[str, Any]:
    rows = _run_events(db, run_id)
    tool_call_count = sum(1 for item in rows if item.kind == AgentEventKind.TOOL_CALL.value)
    tool_result_count = sum(1 for item in rows if item.kind == AgentEventKind.TOOL_RESULT.value)
    tool_names: list[str] = []
    validation_markers = 0
    for row in rows:
        payload = _payload(row)
        if row.kind == AgentEventKind.TOOL_CALL.value:
            name = payload.get("tool_name")
            if isinstance(name, str) and name not in tool_names:
                tool_names.append(name)
        if row.kind == AgentEventKind.TOOL_RESULT.value:
            text = f"{row.content}\n{payload.get('summary') or ''}".lower()
            if any(marker in text for marker in ("passed", "success", "exit_code=0", "build", "test")):
                validation_markers += 1
    return {
        "tool_call_count": tool_call_count,
        "tool_result_count": tool_result_count,
        "max_step": _max_step(rows),
        "tool_names": tool_names,
        "has_executed_workflow": tool_call_count > 0 and tool_result_count > 0,
        "has_validation_evidence": validation_markers > 0,
    }


def _candidate_payload_with_evidence(
    payload: dict[str, Any],
    evidence: dict[str, Any],
) -> dict[str, Any]:
    candidate = dict(payload)
    candidate["run_evidence"] = evidence
    if evidence.get("has_executed_workflow"):
        candidate.setdefault("draft_only", False)
        candidate.setdefault("needs_human_authoring", False)
        return candidate
    candidate["draft_only"] = True
    candidate["needs_human_authoring"] = True
    candidate["candidate_quality"] = "user_described_unexecuted_workflow"
    candidate["confidence"] = min(float(candidate.get("confidence") or 0.4), 0.45)
    candidate["reason"] = (
        f"{candidate.get('reason') or '用户描述了可复用流程'}；"
        "但本次 run 没有实际工具调用或验证结果，只能作为低置信草稿，需要人工补充。"
    )
    candidate["summary"] = (
        "已根据用户描述生成低置信 Skill 草稿；本次 run 未实际执行该流程，保存前需要人工确认。"
    )
    return candidate


def _explicit_skill_instruction(row: AgentEventTable) -> bool:
    if row.kind != AgentEventKind.USER_MESSAGE.value:
        return False
    content = row.content.lower()
    markers = (
        "记住这个流程",
        "下次也这么做",
        "以后按这个来",
        "保存成 skill",
        "沉淀为 skill",
        "create skill",
        "save as skill",
    )
    return any(marker in content for marker in markers)


def _extract_skill_matches(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = payload.get("matches") or payload.get("skills") or payload.get("results") or []
    if not isinstance(raw, list):
        return []
    matches: list[dict[str, Any]] = []
    for item in raw[:3]:
        if not isinstance(item, dict):
            continue
        name = item.get("skill_name") or item.get("name")
        if not name:
            continue
        matches.append(
            {
                "skill_name": name,
                "path": item.get("path") or item.get("source_path"),
                "score": item.get("score") or item.get("confidence"),
                "decision": item.get("decision") or _decision_from_event_type(item.get("event_type")),
                "event_type": item.get("event_type"),
                "matched_reason": item.get("matched_reason") or item.get("reason"),
                "description": item.get("description"),
                "when_to_use": item.get("when_to_use"),
                "allowed_tools": item.get("allowed_tools") or [],
                "matched_terms": item.get("matched_terms") or [],
                "matched_fields": item.get("matched_fields") or [],
            }
        )
    return matches


def _decision_from_event_type(value: Any) -> str:
    if value == AgentEventKind.SKILL_LOADED.value:
        return "load"
    return "suggest"


def _best_score(matches: list[dict[str, Any]]) -> float | None:
    scores: list[float] = []
    for item in matches:
        try:
            scores.append(float(item.get("score")))
        except (TypeError, ValueError):
            continue
    return max(scores) if scores else None


def _extract_top_scores(payload: dict[str, Any]) -> list[dict[str, Any]]:
    raw = (
        payload.get("top_matches")
        or payload.get("candidates")
        or payload.get("matches")
        or payload.get("skills")
        or []
    )
    if not isinstance(raw, list):
        return []
    items: list[dict[str, Any]] = []
    for item in raw[:5]:
        if not isinstance(item, dict):
            continue
        items.append(
            {
                "skill_name": item.get("skill_name") or item.get("name"),
                "score": item.get("score") or item.get("confidence"),
                "decision": item.get("decision"),
                "matched_reason": item.get("matched_reason") or item.get("reason"),
            }
        )
    return items


skill_lifecycle = SkillLifecycleCoordinator()
