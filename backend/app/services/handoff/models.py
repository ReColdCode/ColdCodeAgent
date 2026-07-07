from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Literal

HandoffPackageStatus = Literal["draft", "confirmed", "used", "archived"]


@dataclass(frozen=True)
class HandoffPackageContent:
    goal: str = ""
    current_state: str = ""
    completed: list[str] = field(default_factory=list)
    pending: list[str] = field(default_factory=list)
    decisions: list[str] = field(default_factory=list)
    files: list[str] = field(default_factory=list)
    commands: list[str] = field(default_factory=list)
    risks: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, object]:
        return {
            "goal": self.goal,
            "current_state": self.current_state,
            "completed": list(self.completed),
            "pending": list(self.pending),
            "decisions": list(self.decisions),
            "files": list(self.files),
            "commands": list(self.commands),
            "risks": list(self.risks),
            "next_steps": list(self.next_steps),
        }

    @classmethod
    def from_dict(cls, value: dict | None) -> "HandoffPackageContent":
        payload = value if isinstance(value, dict) else {}
        return cls(
            goal=_text(payload.get("goal")),
            current_state=_text(payload.get("current_state")),
            completed=_text_list(payload.get("completed")),
            pending=_text_list(payload.get("pending")),
            decisions=_text_list(payload.get("decisions")),
            files=_text_list(payload.get("files")),
            commands=_text_list(payload.get("commands")),
            risks=_text_list(payload.get("risks")),
            next_steps=_text_list(payload.get("next_steps")),
        )


@dataclass(frozen=True)
class HandoffPackage:
    id: str
    project_id: str
    source_session_id: str
    target_session_id: str | None
    title: str
    status: HandoffPackageStatus
    content: HandoffPackageContent
    source_event_ids: list[str]
    created_at: datetime
    updated_at: datetime
    confirmed_at: datetime | None = None
    used_at: datetime | None = None

    def to_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "project_id": self.project_id,
            "source_session_id": self.source_session_id,
            "target_session_id": self.target_session_id,
            "title": self.title,
            "status": self.status,
            "content": self.content.to_dict(),
            "source_event_ids": list(self.source_event_ids),
            "created_at": self.created_at.isoformat(),
            "updated_at": self.updated_at.isoformat(),
            "confirmed_at": self.confirmed_at.isoformat() if self.confirmed_at else None,
            "used_at": self.used_at.isoformat() if self.used_at else None,
        }


def _text(value: object) -> str:
    return str(value).strip() if value is not None else ""


def _text_list(value: object) -> list[str]:
    if not isinstance(value, list):
        return []
    return [text for item in value if (text := _text(item))]
