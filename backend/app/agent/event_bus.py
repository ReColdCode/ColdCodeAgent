from __future__ import annotations

import asyncio
import json
from collections import defaultdict
from collections.abc import AsyncIterator
from dataclasses import dataclass
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class AgentEventEnvelope:
    id: str
    run_id: str
    session_id: str
    kind: str
    sequence: int
    content: str
    payload: dict[str, Any]
    created_at: str

    def to_sse(self) -> str:
        data = json.dumps(self.__dict__, ensure_ascii=False)
        return f"id: {self.sequence}\nevent: {self.kind}\ndata: {data}\n\n"


class AgentEventBus:
    def __init__(self) -> None:
        self._subscribers: dict[str, set[asyncio.Queue[AgentEventEnvelope]]] = defaultdict(set)

    def publish(self, row: Any) -> None:
        subscribers = list(self._subscribers.get(row.run_id, set()))
        if not subscribers:
            return
        envelope = envelope_from_row(row)
        for queue in subscribers:
            queue.put_nowait(envelope)

    async def subscribe(self, run_id: str) -> AsyncIterator[AgentEventEnvelope]:
        queue: asyncio.Queue[AgentEventEnvelope] = asyncio.Queue()
        self._subscribers[run_id].add(queue)
        try:
            while True:
                try:
                    yield await queue.get()
                except asyncio.CancelledError:
                    return
        finally:
            self._subscribers[run_id].discard(queue)
            if not self._subscribers[run_id]:
                self._subscribers.pop(run_id, None)


def envelope_from_row(row: Any) -> AgentEventEnvelope:
    created_at = row.created_at
    if isinstance(created_at, datetime):
        created_at_value = created_at.isoformat()
    else:
        created_at_value = str(created_at)
    return AgentEventEnvelope(
        id=row.id,
        run_id=row.run_id,
        session_id=row.session_id,
        kind=row.kind,
        sequence=row.sequence,
        content=row.content,
        payload=decode_payload(row),
        created_at=created_at_value,
    )


def decode_payload(row: Any) -> dict[str, Any]:
    try:
        value = json.loads(row.payload_json)
    except json.JSONDecodeError:
        return {}
    return value if isinstance(value, dict) else {}


agent_event_bus = AgentEventBus()
