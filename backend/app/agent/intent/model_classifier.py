from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from typing import Any

from app.agent.intent.prompts import INTENT_CLASSIFIER_SYSTEM_PROMPT
from app.agent.intent.schema import IntentActionMode, IntentCandidate, IntentPhase, IntentSource
from app.core.config import settings

logger = logging.getLogger("app.agent.intent.model_classifier")


class ModelIntentClassifier:
    def classify(
        self,
        *,
        prompt: str,
        rule_candidate: IntentCandidate,
        is_handoff_session: bool = False,
        available_tool_names: list[str] | None = None,
        recent_user_messages: list[str] | None = None,
    ) -> tuple[IntentCandidate | None, str | None]:
        if not settings.intent_model_enable:
            return None, "intent_model_disabled"
        if not settings.intent_model_key:
            return None, "model_api_key_not_configured"
        payload = {
            "model": settings.intent_model_name,
            "messages": [
                {"role": "system", "content": INTENT_CLASSIFIER_SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "current_user_message": prompt,
                            "rule_candidate": self._candidate_payload(rule_candidate),
                            "is_handoff_session": is_handoff_session,
                            "available_tool_names": available_tool_names or [],
                            "recent_user_messages": recent_user_messages or [],
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        request = urllib.request.Request(
            settings.intent_model_base.rstrip("/") + "/chat/completions",
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={
                "Authorization": f"Bearer {settings.intent_model_key}",
                "Content-Type": "application/json",
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(
                request,
                timeout=settings.intent_model_timeout,
            ) as response:
                body = json.loads(response.read().decode("utf-8"))
            content = body["choices"][0]["message"]["content"]
            value = json.loads(content)
            return self._parse_candidate(value), None
        except (
            urllib.error.URLError,
            TimeoutError,
            KeyError,
            TypeError,
            json.JSONDecodeError,
            ValueError,
        ) as exc:
            logger.warning("intent_model_classifier_failed reason=%s", exc)
            return None, str(exc)

    @staticmethod
    def _candidate_payload(candidate: IntentCandidate) -> dict[str, Any]:
        return {
            "phase": candidate.phase.value,
            "action_mode": candidate.action_mode.value,
            "primary_goal": candidate.primary_goal,
            "confidence": candidate.confidence,
            "reason": candidate.reason,
            "evidence": candidate.evidence,
            "negative_constraints": candidate.negative_constraints,
            "target_files": candidate.target_files,
            "requested_tools": candidate.requested_tools,
        }

    @staticmethod
    def _parse_candidate(value: dict[str, Any]) -> IntentCandidate:
        phase = IntentPhase(str(value.get("phase") or IntentPhase.NORMAL_CHAT.value))
        action_mode = IntentActionMode(
            str(value.get("action_mode") or IntentActionMode.NO_TOOL.value)
        )
        confidence = float(value.get("confidence") or 0.0)
        return IntentCandidate(
            phase=phase,
            action_mode=action_mode,
            primary_goal=str(value.get("primary_goal") or ""),
            confidence=max(0.0, min(1.0, confidence)),
            source=IntentSource.MODEL,
            reason=str(value.get("reason") or "model_classifier"),
            evidence=[str(item) for item in value.get("evidence") or []],
            user_constraints=[str(item) for item in value.get("user_constraints") or []],
            negative_constraints=[str(item) for item in value.get("negative_constraints") or []],
            future_goals=[str(item) for item in value.get("future_goals") or []],
            target_files=[str(item) for item in value.get("target_files") or []],
            requested_tools=[str(item) for item in value.get("requested_tools") or []],
            requires_clarification=bool(value.get("requires_clarification") or False),
            clarification_question=(
                str(value.get("clarification_question"))
                if value.get("clarification_question")
                else None
            ),
            priority=str(value.get("priority") or "normal"),
            can_drive_action=bool(value.get("can_drive_action", True)),
        )
