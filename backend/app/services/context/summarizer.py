from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.core.config import settings


class ContextSummaryError(RuntimeError):
    pass


class ContextSummarizer(Protocol):
    name: str

    def summarize(
        self,
        *,
        transcript: str,
        fallback_summary: str,
        custom_instructions: str | None = None,
    ) -> str:
        raise NotImplementedError


@dataclass(frozen=True)
class RuleBasedContextSummarizer:
    name: str = "rule_based"

    def summarize(
        self,
        *,
        transcript: str,
        fallback_summary: str,
        custom_instructions: str | None = None,
    ) -> str:
        return fallback_summary


class DeepSeekContextSummarizer:
    name = "deepseek_openai_compatible"

    def __init__(
        self,
        *,
        base_url: str | None = None,
        api_key: str | None = None,
        model: str | None = None,
        timeout_seconds: int | None = None,
        max_retries: int | None = None,
    ) -> None:
        self.base_url = base_url or settings.summary_model_base
        self.api_key = api_key if api_key is not None else settings.summary_model_key
        self.model = model or settings.summary_model_name
        self.timeout_seconds = timeout_seconds or settings.summary_model_timeout
        self.max_retries = (
            max_retries if max_retries is not None else settings.summary_model_retries
        )

    @property
    def available(self) -> bool:
        return bool(self.api_key)

    def summarize(
        self,
        *,
        transcript: str,
        fallback_summary: str,
        custom_instructions: str | None = None,
    ) -> str:
        if not self.available:
            raise ContextSummaryError("DeepSeek API key is not configured.")
        try:
            from openai import OpenAI
        except Exception as exc:
            raise ContextSummaryError("openai package is not installed.") from exc

        prompt = _build_compact_prompt(
            transcript=transcript,
            fallback_summary=fallback_summary,
            custom_instructions=custom_instructions,
        )
        try:
            client = OpenAI(
                api_key=self.api_key,
                base_url=self.base_url,
                timeout=self.timeout_seconds,
                max_retries=self.max_retries,
            )
            response = client.chat.completions.create(
                model=self.model,
                messages=[
                    {
                        "role": "system",
                        "content": (
                            "You summarize coding-agent conversations. Return only a "
                            "<summary>...</summary> block with the requested sections."
                        ),
                    },
                    {"role": "user", "content": prompt},
                ],
                temperature=0,
            )
        except Exception as exc:
            raise ContextSummaryError(str(exc)) from exc

        content = response.choices[0].message.content if response.choices else ""
        if not content or "<summary>" not in content:
            raise ContextSummaryError("Model did not return a valid <summary> block.")
        return content


def create_default_summarizer() -> ContextSummarizer:
    if settings.summary_model_key:
        return DeepSeekContextSummarizer()
    return RuleBasedContextSummarizer()


def _build_compact_prompt(
    *,
    transcript: str,
    fallback_summary: str,
    custom_instructions: str | None,
) -> str:
    instructions = custom_instructions or "No extra user instructions."
    return f"""Summarize the conversation for a coding agent that will continue the work.

Keep concrete technical details. Preserve user requirements, boundaries, files, errors,
decisions, pending tasks, and the current next step. Do not invent completed work.

Extra instructions:
{instructions}

Use this exact structure:
<summary>
1. Primary Request and Intent:
2. Key Technical Concepts:
3. Files and Code Sections:
4. Errors and Fixes:
5. Problem Solving:
6. All User Messages:
7. Pending Tasks:
8. Current Work:
9. Optional Next Step:
Key Timeline:
</summary>

Rule-based draft you may improve:
{fallback_summary}

Transcript:
{transcript}
"""
