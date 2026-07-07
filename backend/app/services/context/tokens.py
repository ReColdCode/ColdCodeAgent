from __future__ import annotations

from functools import lru_cache
from typing import Protocol


class TokenCounter(Protocol):
    name: str

    def count_text(self, text: str) -> int:
        raise NotImplementedError

    def count_many(self, values: list[str]) -> int:
        return sum(self.count_text(value) for value in values)


class ApproximateTokenCounter:
    name = "approximate_char_4"

    def count_text(self, text: str) -> int:
        return max(1, len(text) // 4)

    def count_many(self, values: list[str]) -> int:
        return sum(self.count_text(value) for value in values)


class TiktokenTokenCounter:
    def __init__(self, *, model: str = "deepseek-chat") -> None:
        self.model = model
        try:
            import tiktoken

            try:
                self._encoding = tiktoken.encoding_for_model(model)
                self.name = f"tiktoken:{model}"
            except KeyError:
                self._encoding = tiktoken.get_encoding("cl100k_base")
                self.name = "tiktoken:cl100k_base"
        except Exception:
            self._encoding = None
            self.name = "approximate_char_4"

    def count_text(self, text: str) -> int:
        if self._encoding is None:
            return ApproximateTokenCounter().count_text(text)
        return max(1, len(self._encoding.encode(text)))

    def count_many(self, values: list[str]) -> int:
        return sum(self.count_text(value) for value in values)


@lru_cache(maxsize=8)
def get_token_counter(model: str = "deepseek-chat") -> TokenCounter:
    return TiktokenTokenCounter(model=model)


def estimate_tokens(text: str, *, model: str = "deepseek-chat") -> int:
    return get_token_counter(model).count_text(text)
