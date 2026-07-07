from __future__ import annotations

from app.agent.intent.model_classifier import ModelIntentClassifier
from app.agent.intent.policy import intent_policy
from app.agent.intent.resolver import IntentResolver
from app.agent.intent.rule_classifier import RuleIntentClassifier
from app.agent.intent.schema import IntentFrame


class IntentEngine:
    def __init__(
        self,
        *,
        rule_classifier: RuleIntentClassifier | None = None,
        model_classifier: ModelIntentClassifier | None = None,
        resolver: IntentResolver | None = None,
    ) -> None:
        self.rule_classifier = rule_classifier or RuleIntentClassifier()
        self.model_classifier = model_classifier or ModelIntentClassifier()
        self.resolver = resolver or IntentResolver()

    def classify_turn(
        self,
        *,
        prompt: str,
        run_id: str | None,
        session_id: str | None,
        is_handoff_session: bool = False,
        available_tool_names: list[str] | None = None,
        recent_user_messages: list[str] | None = None,
    ) -> IntentFrame:
        rule_candidate = self.rule_classifier.classify(
            prompt,
            is_handoff_session=is_handoff_session,
        )
        model_candidate = None
        model_error = None
        if self._should_call_model(rule_candidate):
            model_candidate, model_error = self.model_classifier.classify(
                prompt=prompt,
                rule_candidate=rule_candidate,
                is_handoff_session=is_handoff_session,
                available_tool_names=available_tool_names,
                recent_user_messages=recent_user_messages,
            )
        final_candidate, model_used, resolved_error = self.resolver.resolve(
            rule_candidate,
            model_candidate,
            model_error=model_error,
        )
        allowed_tools, blocked_tools, requires_approval = intent_policy.apply(final_candidate)
        return IntentFrame.from_candidate(
            final_candidate,
            run_id=run_id,
            session_id=session_id,
            allowed_tools=allowed_tools,
            blocked_tools=blocked_tools,
            requires_approval=requires_approval,
            model_used=model_used,
            model_error=resolved_error,
        )

    @staticmethod
    def _should_call_model(candidate) -> bool:
        if candidate.confidence >= 0.85 and not candidate.should_call_model:
            return False
        return candidate.should_call_model or candidate.confidence < 0.85


intent_engine = IntentEngine()
