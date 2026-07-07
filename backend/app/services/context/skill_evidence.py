from __future__ import annotations

from dataclasses import replace
from typing import Any

from app.services.context.models import AgentContext, CompactResult
from app.services.context.strategy import truncate_text


def render_skill_evidence_from_material(
    material: dict[str, Any] | None,
    *,
    max_chars: int = 260,
) -> str | None:
    if not isinstance(material, dict):
        return None
    lines: list[str] = []
    workflow = [
        str(item)
        for item in material.get("successful_workflow") or []
        if str(item).strip()
    ]
    validation = [
        str(item)
        for item in material.get("validation_results") or []
        if str(item).strip()
    ]
    corrections = [
        str(item)
        for item in material.get("user_corrections") or []
        if str(item).strip()
    ]
    failures = [
        str(item)
        for item in material.get("failure_recoveries") or []
        if str(item).strip()
    ]
    approvals = [
        str(item)
        for item in material.get("approval_records") or []
        if str(item).strip()
    ]
    if workflow:
        lines.append(f"- Tool chain: {truncate_text(' -> '.join(workflow[-6:]), max_chars)}")
    if validation:
        lines.append(f"- Validation: {truncate_text(' | '.join(validation[-3:]), max_chars)}")
    if corrections:
        lines.append(f"- Corrections/feedback: {truncate_text(' | '.join(corrections[-3:]), max_chars)}")
    if failures:
        lines.append(f"- Failure recovery: {truncate_text(' | '.join(failures[-3:]), max_chars)}")
    if approvals:
        lines.append(f"- Approval records: {truncate_text(' | '.join(approvals[-3:]), max_chars)}")
    return "\n".join(lines) if lines else None


def with_skill_evidence_from_material(
    context: AgentContext,
    material: dict[str, Any] | None,
) -> AgentContext:
    if not context.compact_result:
        return context
    evidence = render_skill_evidence_from_material(material)
    if not evidence:
        return context
    compact_result = context.compact_result
    summary_sections = dict(compact_result.summary_sections)
    summary_sections["Skill Evidence"] = evidence
    diagnostics = dict(compact_result.diagnostics)
    diagnostics["skill_evidence_source"] = "skill_material"
    diagnostics["skill_evidence_material_diagnostics"] = (
        material.get("diagnostics") if isinstance(material, dict) else None
    )
    return replace(
        context,
        compact_result=replace(
            compact_result,
            summary_sections=summary_sections,
            diagnostics=diagnostics,
        ),
    )
