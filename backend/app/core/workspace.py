from __future__ import annotations

from pathlib import Path

from app.core.config import settings


def resolve_workspace_root(configured: str | None = None) -> Path:
    configured_root = configured or settings.agent_workspace_root
    if configured_root:
        return Path(configured_root).expanduser().resolve()

    backend_dir = Path(__file__).resolve().parents[2]
    for candidate in (backend_dir, *backend_dir.parents):
        if (candidate / "backend").is_dir() and (candidate / "frontend").is_dir():
            return candidate.resolve()
    return backend_dir.resolve()
