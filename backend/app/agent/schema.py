from __future__ import annotations

from sqlalchemy import inspect, text

from app.db.session import engine


def ensure_agent_schema() -> None:
    """Keep early-stage agent tables compatible with existing dev databases."""

    inspector = inspect(engine)
    if inspector.has_table("codeagent_chat_sessions"):
        session_columns = {
            column["name"] for column in inspector.get_columns("codeagent_chat_sessions")
        }
        session_ddl_by_column = {
            "handoff_package_id": "VARCHAR(64) NULL",
            "source_session_id": "VARCHAR(64) NULL",
        }
        with engine.begin() as conn:
            for column, ddl in session_ddl_by_column.items():
                if column not in session_columns:
                    conn.execute(
                        text(f"ALTER TABLE codeagent_chat_sessions ADD COLUMN {column} {ddl}")
                    )

    if not inspector.has_table("codeagent_agent_runs"):
        return

    existing = {column["name"] for column in inspector.get_columns("codeagent_agent_runs")}
    ddl_by_column = {
        "parent_run_id": "VARCHAR(64) NULL",
        "agent_role": "VARCHAR(32) NOT NULL DEFAULT 'coordinator'",
        "agent_name": "VARCHAR(96) NULL",
        "agent_type": "VARCHAR(96) NULL",
    }
    with engine.begin() as conn:
        for column, ddl in ddl_by_column.items():
            if column not in existing:
                conn.execute(text(f"ALTER TABLE codeagent_agent_runs ADD COLUMN {column} {ddl}"))

    if inspector.has_table("codeagent_subagent_tasks"):
        task_columns = {
            column["name"] for column in inspector.get_columns("codeagent_subagent_tasks")
        }
        if "aggregate_result" not in task_columns:
            with engine.begin() as conn:
                conn.execute(
                    text(
                        "ALTER TABLE codeagent_subagent_tasks "
                        "ADD COLUMN aggregate_result TEXT NULL"
                    )
                )
        task_ddl_by_column = {
            "stage": "VARCHAR(64) NULL",
            "progress_message": "TEXT NULL",
            "last_heartbeat_at": "DATETIME NULL",
        }
        with engine.begin() as conn:
            for column, ddl in task_ddl_by_column.items():
                if column not in task_columns:
                    conn.execute(
                        text(
                            "ALTER TABLE codeagent_subagent_tasks "
                            f"ADD COLUMN {column} {ddl}"
                        )
                    )
