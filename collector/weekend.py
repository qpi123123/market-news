"""장이 쉰 동안의 주요 뉴스 — 목록은 최근 24시간만 담아서, 월요일 아침에는 금·토요일의 큰 뉴스가 사라짐.

마지막 장 마감(15:30) 뒤에 나왔고 24시간이 지나 목록에서 빠진 것 중 여러 곳이 다룬 것을 날짜별 기록(data/archive)에서 다시 꺼냄.
평일(마감 뒤 24시간 안)과 그날 장이 끝난 뒤에는 비움.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from bigevents import about
from misses import _at
from process import bigrams
from pubdate import last_session
from sources import KST

_HEAD = re.compile(r"^\s*\[(?:속보|\d보|종합|상보)\]\s*|\s*｜[^｜]*$")   # 지난 뉴스라 '속보' 머리말과 끝의 코너 이름은 뗌
MIN_OUTLETS = 5
TOP = 7
_MARKET = re.compile(r"뉴욕증시|마감|개장\s*전|특징주|마켓톡스|반도체지수|국제유가 \d|환율 (?:하락|상승)|신년사")   # 지난 시황은 지나면 쓸모가 없음


def _same(a: frozenset, b: frozenset) -> bool:
    return len(a & b) >= 0.4 * min(len(a), len(b), 30)


def since_close(archive: Path, now: datetime, stories: list) -> list[dict]:
    day = last_session(now)
    close = datetime(day.year, day.month, day.day, 15, 30, tzinfo=KST)
    if now - close < timedelta(hours=24):
        return []
    bigs = {s.big["key"] for s in stories if s.big}
    # 대표 제목만 보면 같은 사건을 놓침 → 묶인 기사 제목까지 비교. 짧은 제목은 우연히 겹치므로 뺌
    have = [g for s in stories if len(s.outlets) >= 2 for g in {bigrams(a.title) for a in s.articles} if len(g) >= 8]
    rows: dict[str, dict] = {}
    for f in sorted(archive.glob("*.json"))[-8:]:
        d = json.loads(f.read_text(encoding="utf-8"))
        for r in d.get("aged", []) + d["top"]:
            first = _at(d["date"], r.get("first", "")).replace(tzinfo=KST)
            if close <= first <= now - timedelta(hours=24) and r["outlets"] >= MIN_OUTLETS:
                rows[r["title"]] = {**r, "at": first}
    out: list[dict] = []
    for r in sorted(rows.values(), key=lambda r: -r["outlets"]):
        g = bigrams(r["title"])
        if _MARKET.search(r["title"]) or any(about(b, r["title"]) for b in bigs) or any(_same(g, h) for h in have):
            continue
        have.append(g)
        out.append({**r, "title": _HEAD.sub("", r["title"])})
    return sorted(out[:TOP], key=lambda r: r["at"], reverse=True)
