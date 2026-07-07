from __future__ import annotations

import os
from pathlib import Path


class WorkspaceBoundaryError(ValueError):
    pass


class WorkspaceGuard:
    protected_names = {
        ".env",
        ".env.dev",
        ".env.local",
        ".git",
        "id_rsa",
        "id_ed25519",
    }

    def __init__(self, workspace_root: Path | str) -> None:
        self.workspace_root = Path(workspace_root).expanduser().resolve()

    def validate_path(self, value: str | None, *, allow_protected: bool = False) -> Path:
        relative = value or "."
        if os.name == "nt" and relative.startswith("\\\\"):
            raise WorkspaceBoundaryError("path is outside the workspace")
        candidate = (self.workspace_root / relative).resolve()
        if candidate != self.workspace_root and self.workspace_root not in candidate.parents:
            raise WorkspaceBoundaryError("path is outside the workspace")
        if not allow_protected and self._is_protected_path(candidate):
            raise WorkspaceBoundaryError("path is protected by workspace policy")
        return candidate

    def _is_protected_path(self, candidate: Path) -> bool:
        relative = candidate.relative_to(self.workspace_root)
        return any(part.lower() in self.protected_names for part in relative.parts)
