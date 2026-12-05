"""새 재료 판정 — 지난 14일 기록(data/history.json)과 제목이 '비슷한' 사건을 찾아 재탕 재료를 표시.

'같은 사건'(제목 80% 이상 일치, process.py)보다 느슨한 기준: 글자쌍 TF-IDF 코사인 유사도.
흔한 단어(코스피·급락 등)는 가중치가 낮고, 종목명·고유 표현이 겹칠수록 높게 나옴.
며칠 전에 비슷한 재료가 이미 나왔다면 모멘텀 점수에서 감점 (테마주는 재료 신선도가 핵심).
"""

from __future__ import annotations

import json
import math
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path

from process import Story, bigrams

THRESHOLD = 0.5      # 이 이상이면 '비슷한 재료'
MIN_DAYS_AGO = 2     # 이 이상 지난 기록과만 비교 (어제오늘 후속 보도는 제외)


def mark_rehash(stories: list[Story], history_path: Path, now: datetime) -> int:
    if not history_path.exists():
        return 0
    records = json.loads(history_path.read_text(encoding="utf-8"))
    cutoff = now - timedelta(days=MIN_DAYS_AGO)
    old = [(r["title"], datetime.fromisoformat(r["first"])) for r in records
           if datetime.fromisoformat(r["first"]) < cutoff]
    if not old:
        return 0

    docs = [bigrams(t) for t, _ in old]
    df: dict[str, int] = defaultdict(int)
    for d in docs:
        for g in d:
            df[g] += 1
    n = len(docs)
    idf = {g: math.log((n + 1) / (c + 1)) + 1 for g, c in df.items()}
    norms = [math.sqrt(sum(idf[g] ** 2 for g in d)) or 1 for d in docs]
    index: dict[str, list[int]] = defaultdict(list)
    for i, d in enumerate(docs):
        for g in d:
            index[g].append(i)

    marked = 0
    for s in stories:
        s.novelty = None
        if not s.stock_related or s.days_old >= 2:
            continue
        q = bigrams(s.lead.title)
        if len(q) < 6:
            continue
        qn = math.sqrt(sum(idf.get(g, math.log(n + 1) + 1) ** 2 for g in q)) or 1
        score: dict[int, float] = defaultdict(float)
        for g in q:
            w = idf.get(g)
            if w:
                for i in index[g]:
                    score[i] += w * w
        if not score:
            continue
        i, dot = max(score.items(), key=lambda kv: kv[1])
        sim = dot / (qn * norms[i])
        if sim >= THRESHOLD:
            title, first = old[i]
            s.novelty = ((now.date() - first.date()).days, title, round(sim, 2))
            marked += 1
    return marked
