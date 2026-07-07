from __future__ import annotations

import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from typing import Any

from app.core.config import settings

logger = logging.getLogger("app.services.memory.model_selector")


@dataclass(frozen=True)
class MemoryManifestItem:
    filename: str
    type: str
    title: str
    description: str
    keywords: list[str] = field(default_factory=list)
    updated_at: float | None = None


@dataclass(frozen=True)
class MemorySelectionResult:
    selected_files: list[str]
    rejected_files: list[str]
    selection_reasons: dict[str, str]
    selector_mode: str
    model_name: str
    diagnostics: dict[str, Any] = field(default_factory=dict)


class MemoryModelSelector:
    def select_relevant(
        self,
        *,
        query: str,
        manifest: list[MemoryManifestItem],
        recent_tools: list[str] | None = None,
        already_surfaced: set[str] | list[str] | None = None,
        limit: int = 5,
    ) -> MemorySelectionResult:
        already = {str(item) for item in (already_surfaced or set())}
        available = [item for item in manifest if item.filename not in already]
        if not settings.memory_selector_enable:
            return self._empty(
                manifest=manifest,
                selector_mode="model_disabled",
                reason="memory_selector_disabled",
            )
        if not settings.memory_selector_model_key:
            return self._empty(
                manifest=manifest,
                selector_mode="model_unavailable",
                reason="model_config_missing",
            )
        if not available:
            return self._empty(
                manifest=manifest,
                selector_mode="model_v1",
                reason="no_available_manifest_items",
            )
        try:
            payload = self._call_model(
                query=query,
                manifest=available,
                recent_tools=recent_tools or [],
                already_surfaced=sorted(already),
                limit=min(max(0, limit), 5),
            )
            return self._parse_model_payload(payload, manifest=available, limit=limit)
        except Exception as exc:
            logger.warning("memory_model_selector_failed reason=%s", exc)
            return self._empty(
                manifest=manifest,
                selector_mode="model_error",
                reason=str(exc),
            )

    def _call_model(
        self,
        *,
        query: str,
        manifest: list[MemoryManifestItem],
        recent_tools: list[str],
        already_surfaced: list[str],
        limit: int,
    ) -> dict[str, Any]:
        endpoint = settings.memory_selector_model_base.rstrip("/") + "/chat/completions"
        body = {
            "model": settings.memory_selector_model_name,
            "messages": [
                {
                    "role": "system",
                    "content": (
                        "You are selecting memories that will be useful to CodeAgent as it processes "
                        "a user's query. You will be given the user's query and a list of available "
                        "memory files with their filenames, types, descriptions, and keywords. "
                        "Return JSON only. Return a list of filenames for the memories that will "
                        "clearly be useful to CodeAgent as it processes the user's query, up to 5. "
                        "Only include memories that you are certain will be helpful based on their "
                        "filename, type, description, and keywords. If you are unsure whether a memory "
                        "will be useful, do not include it. If there are no memories that would clearly "
                        "be useful, return an empty list. Generic category words like project, user "
                        "preference, memory, reference, or Claude Code are not enough by themselves. "
                        "Never select MEMORY.md. If recently used tools are provided, do not select "
                        "ordinary usage reference or API documentation for those tools; do still select "
                        "warnings, gotchas, or known issues about those tools."
                    ),
                },
                {
                    "role": "user",
                    "content": json.dumps(
                        {
                            "query": query,
                            "limit": limit,
                            "recent_tools": recent_tools,
                            "already_surfaced": already_surfaced,
                            "manifest": [item.__dict__ for item in manifest],
                            "output_schema": {
                                "selected_files": ["path/from/manifest.md"],
                                "selection_reasons": {"path/from/manifest.md": "short reason"},
                            },
                        },
                        ensure_ascii=False,
                    ),
                },
            ],
            "temperature": 0,
            "response_format": {"type": "json_object"},
        }
        max_attempts = max(1, settings.memory_selector_model_retries + 1)
        last_error: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            request = urllib.request.Request(
                endpoint,
                data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {settings.memory_selector_model_key}",
                    "Content-Type": "application/json",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(
                    request,
                    timeout=settings.memory_selector_model_timeout,
                ) as response:
                    raw = response.read().decode("utf-8")
                data = json.loads(raw)
                content = data["choices"][0]["message"]["content"]
                return json.loads(content)
            except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, KeyError) as exc:
                last_error = exc
                if attempt >= max_attempts:
                    break
                time.sleep(min(0.2 * attempt, 1.0))
        raise RuntimeError(last_error or "memory selector failed")

    def _parse_model_payload(
        self,
        payload: dict[str, Any],
        *,
        manifest: list[MemoryManifestItem],
        limit: int,
    ) -> MemorySelectionResult:
        allowed = {item.filename for item in manifest}
        raw_selected = payload.get("selected_files") or payload.get("selected") or []
        raw_reasons = payload.get("selection_reasons") or payload.get("reasons") or {}
        selected: list[str] = []
        reasons: dict[str, str] = {}
        invalid: list[str] = []
        for item in raw_selected if isinstance(raw_selected, list) else []:
            filename = str(item)
            if filename not in allowed:
                invalid.append(filename)
                continue
            if filename in selected:
                continue
            selected.append(filename)
            reasons[filename] = str(raw_reasons.get(filename) or "model_selected")
            if len(selected) >= min(max(0, limit), 5):
                break
        rejected = [item.filename for item in manifest if item.filename not in selected]
        return MemorySelectionResult(
            selected_files=selected,
            rejected_files=rejected,
            selection_reasons=reasons,
            selector_mode="model_v1",
            model_name=settings.memory_selector_model_name,
            diagnostics={"invalid_selected_files": invalid},
        )

    @staticmethod
    def _empty(
        *,
        manifest: list[MemoryManifestItem],
        selector_mode: str,
        reason: str,
    ) -> MemorySelectionResult:
        return MemorySelectionResult(
            selected_files=[],
            rejected_files=[item.filename for item in manifest],
            selection_reasons={},
            selector_mode=selector_mode,
            model_name=settings.memory_selector_model_name,
            diagnostics={"reason": reason},
        )
