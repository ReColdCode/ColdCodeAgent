from fastapi import APIRouter

from app.api.routes import agent_stream, chat, handoffs, health

api_router = APIRouter()
api_router.include_router(health.router)
api_router.include_router(chat.router, prefix="/api", tags=["chat"])
api_router.include_router(agent_stream.router, prefix="/api", tags=["agent"])
api_router.include_router(handoffs.router, prefix="/api", tags=["handoffs"])
