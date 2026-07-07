from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.agent.runtime import agent_runtime
from app.agent.subagents.coordinator_runtime import coordinator_runtime
from app.agent.subagents.runtime import subagent_runtime
from app.api.router import api_router
from app.core.config import settings
from app.core.logging import access_log_middleware, configure_logging
from app.db.session import SessionLocal, init_db


def create_app() -> FastAPI:
    configure_logging()
    app = FastAPI(title=settings.app_name, version=settings.app_version)

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    app.include_router(api_router)
    app.middleware("http")(access_log_middleware)

    @app.on_event("startup")
    def on_startup() -> None:
        init_db()
        with SessionLocal() as db:
            subagent_runtime.run_background_ready_tasks(db)
            coordinator_runtime.advance_ready_parent_runs(db)
            db.commit()
        with SessionLocal() as db:
            agent_runtime.recover_interrupted_runs(db)
            db.commit()

    return app


app = create_app()
