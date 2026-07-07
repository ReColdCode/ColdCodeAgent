from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import suppress
from typing import Annotated

from fastapi import APIRouter, Depends
from fastapi.responses import StreamingResponse
from sqlalchemy.orm import Session

from app.agent.event_bus import AgentEventEnvelope, agent_event_bus, envelope_from_row
from app.agent.runtime import agent_runtime
from app.db.session import get_db

router = APIRouter()
DbSession = Annotated[Session, Depends(get_db)]

TERMINAL_EVENTS = {"assistant_message", "error", "run_cancelled"}
HEARTBEAT_SECONDS = 10.0


@router.get("/chat/runs/{run_id}/events/stream")
async def stream_agent_events(
    run_id: str,
    db: DbSession,
    after_sequence: int = 0,
) -> StreamingResponse:
    return StreamingResponse(
        iter_agent_event_sse(run_id, db, after_sequence=after_sequence),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


async def iter_agent_event_sse(
    run_id: str,
    db: Session,
    *,
    after_sequence: int = 0,
) -> AsyncIterator[str]:
    sequence = after_sequence
    replayed = agent_runtime.list_run_events_after(
        db,
        run_id=run_id,
        after_sequence=sequence,
    )
    for row in replayed:
        sequence = row.sequence
        envelope = envelope_from_row(row)
        yield envelope.to_sse()
        if _is_terminal(envelope):
            return

    subscription = agent_event_bus.subscribe(run_id)
    pending = asyncio.create_task(anext(subscription))
    try:
        while True:
            try:
                envelope = await asyncio.wait_for(
                    asyncio.shield(pending),
                    timeout=HEARTBEAT_SECONDS,
                )
            except TimeoutError:
                yield _heartbeat_sse(sequence)
                continue
            except StopAsyncIteration:
                return

            pending = asyncio.create_task(anext(subscription))
            if envelope.sequence <= sequence:
                continue
            sequence = envelope.sequence
            yield envelope.to_sse()
            if _is_terminal(envelope):
                return
    finally:
        pending.cancel()
        with suppress(asyncio.CancelledError, StopAsyncIteration):
            await pending
        await subscription.aclose()


def _is_terminal(envelope: AgentEventEnvelope) -> bool:
    return envelope.kind in TERMINAL_EVENTS


def _heartbeat_sse(sequence: int) -> str:
    return f"id: {sequence}\nevent: heartbeat\ndata: {{\"sequence\": {sequence}}}\n\n"
