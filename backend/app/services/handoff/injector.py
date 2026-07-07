from __future__ import annotations

from sqlalchemy.orm import Session

from app.db.tables import ChatSessionTable
from app.services.handoff.models import HandoffPackage, HandoffPackageContent
from app.services.handoff.prompts import HANDOFF_CONTEXT_PREAMBLE
from app.services.handoff.store import HandoffStore


class HandoffInjector:
    def __init__(self, store: HandoffStore | None = None) -> None:
        self.store = store or HandoffStore()

    def package_for_session(
        self,
        db: Session,
        *,
        session_id: str,
    ) -> HandoffPackage | None:
        package = self.store.latest_for_target_session(db, target_session_id=session_id)
        if package is not None:
            return package
        session = db.get(ChatSessionTable, session_id)
        if session is None or not session.handoff_package_id:
            return None
        try:
            return self.store.get_handoff(db, session.handoff_package_id)
        except KeyError:
            return None

    def build_handoff_context(
        self,
        db: Session,
        *,
        session_id: str,
    ) -> str | None:
        package = self.package_for_session(db, session_id=session_id)
        if package is None:
            return None
        return self.render_package(package)

    @staticmethod
    def render_package(package: HandoffPackage) -> str:
        content = package.content
        sections = [
            HANDOFF_CONTEXT_PREAMBLE.strip(),
            f"handoff_id: {package.id}",
            f"source_session_id: {package.source_session_id}",
            f"title: {package.title}",
            _section("任务目标", content.goal),
            _section("当前状态", content.current_state),
            _list_section("已完成", content.completed),
            _list_section("待完成", content.pending),
            _list_section("关键决策", content.decisions),
            _list_section("相关文件", content.files),
            _list_section("执行命令", content.commands),
            _list_section("风险", content.risks),
            _list_section("下一步", content.next_steps),
        ]
        return "\n\n".join(section for section in sections if section.strip())


def _section(title: str, value: str) -> str:
    return f"{title}:\n{value.strip() or 'unknown'}"


def _list_section(title: str, values: list[str]) -> str:
    if not values:
        return f"{title}:\n- unknown"
    return title + ":\n" + "\n".join(f"- {item}" for item in values)
