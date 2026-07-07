from __future__ import annotations

from datetime import datetime, timezone

try:
    from enum import StrEnum
except ImportError:  # Python 3.10 local development compatibility.
    from enum import Enum

    class StrEnum(str, Enum):  # noqa: UP042
        pass


def utc_now() -> datetime:
    return datetime.now(timezone.utc)  # noqa: UP017


__all__ = ["StrEnum", "utc_now"]
