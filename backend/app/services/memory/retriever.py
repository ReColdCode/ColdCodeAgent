from __future__ import annotations

import re
from dataclasses import dataclass


@dataclass(frozen=True)
class MemoryScore:
    keyword_score: int
    kind_score: int = 0
    vector_score: float | None = None

    @property
    def total(self) -> float:
        return float(self.keyword_score + self.kind_score) + float(self.vector_score or 0.0)


class KeywordMemoryRetriever:
    kind_boosts = {
        "architecture_fact": 2,
        "project_fact": 1,
        "user_preference": 1,
        "feedback": 2,
        "reference": 1,
        "session_memory": 2,
        "session_summary": 0,
    }

    def keywords_for(self, text: str) -> list[str]:
        words = re.findall(r"[\w\u4e00-\u9fff]+", text.lower())
        seen: set[str] = set()
        keywords: list[str] = []
        for word in words:
            if len(word) < 2 or word in seen:
                continue
            seen.add(word)
            keywords.append(word)
        return keywords[:24]

    def score(self, query: str, content: str, keywords: list[str], *, kind: str = "") -> int:
        return int(self.score_detail(query, content, keywords, kind=kind).total)

    def score_detail(
        self,
        query: str,
        content: str,
        keywords: list[str],
        *,
        kind: str = "",
    ) -> MemoryScore:
        query_words = set(self.keywords_for(query))
        if not query_words:
            return MemoryScore(keyword_score=0, kind_score=0, vector_score=None)
        keyword_score = len(query_words.intersection(set(keywords))) * 3
        content_lower = content.lower()
        content_score = sum(1 for word in query_words if word in content_lower)
        kind_score = self.kind_boosts.get(kind, 0) if keyword_score or content_score else 0
        return MemoryScore(
            keyword_score=keyword_score + content_score,
            kind_score=kind_score,
            vector_score=None,
        )
