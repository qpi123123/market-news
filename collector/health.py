"""수집 자체 검사 — 화면은 멀쩡한데 내용이 비는 경우를 잡음 (2027-01-02).

- 기사 수 급감: 새로 받은 기사가 최근 12시간 같은 종류 수집의 가운데값의 절반 미만. 12시간만 보는 것은 주말에 자연히 줄기 때문.
- 큰 뉴스 실종: 직전까지 8곳 이상이던 주식 관련 사건이 시간이 지나지 않았는데 목록에 없음.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path
from statistics import median

from rankcheck import url_key

BIG = 8
MIN_RUNS = 3


def check(path: Path, stories: list, fresh: int, quick: bool, now: datetime) -> list[str]:
    """이상한 점을 짧은 문장으로 반환 (없으면 빈 목록)."""
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"runs": [], "big": []}
    out: list[str] = []
    recent = [r["n"] for r in state["runs"] if r["quick"] == quick and now - datetime.fromisoformat(r["at"]) <= timedelta(hours=12)]
    usual = median(recent) if len(recent) >= MIN_RUNS else 0
    if fresh == 0 or fresh < usual * 0.5:
        out.append(f"기사 수 급감 {usual:.0f}→{fresh}건" if usual else "새로 받은 기사 0건")

    related = [s for s in stories if s.stock_related]
    shown = {url_key(a.url) for s in related for a in s.articles}
    limit = now - timedelta(hours=22)   # 24시간 창 끝에서 자연히 빠지는 것은 실종이 아님
    lost = [b for b in state["big"] if datetime.fromisoformat(b["last"]) > limit and not shown & set(b["u"])]
    if lost:
        out.append(f"큰 뉴스 {len(lost)}건 빠짐: " + " / ".join(b["t"][:40] for b in lost[:3]))
    big = []
    for s in related:
        if len(s.outlets) >= BIG:
            arts = sorted((a for a in s.articles if a.published > limit), key=lambda a: a.published, reverse=True)[:30]
            if arts:
                big.append({"t": s.lead.title, "last": arts[0].published.isoformat(), "u": [url_key(a.url) for a in arts]})
    runs = [r for r in state["runs"] if now - datetime.fromisoformat(r["at"]) <= timedelta(hours=24)]
    runs.append({"at": now.isoformat(timespec="minutes"), "quick": quick, "n": fresh})
    path.write_text(json.dumps({"runs": runs, "big": big + lost}, ensure_ascii=False, indent=0), encoding="utf-8")
    return out
