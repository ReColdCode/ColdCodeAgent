from __future__ import annotations


class MemorySummarizer:
    def summarize_session(self, messages: list[str]) -> str:
        if not messages:
            return "空会话。"
        head = "；".join(message[:160] for message in messages[-6:])
        return f"会话摘要({len(messages)} 条消息): {head}"
