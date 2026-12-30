"""갱신 시계(.github/workflows/ticker.yml)가 15분마다 부름: 지금 수집할지, 시계를 계속 돌릴지 정함.

- 06:25~08:00: 미국장 마감 뒤 쓴 오늘 브리핑이 없으면 전체 수집
- 거래일 08:00~15:50: 빠른 갱신 (이때도 브리핑이 없으면 빠른 갱신이 만듦)
- 02:00 전이거나 할 일이 끝나면 멈춤 → 다음 예약이 다시 켬
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

from briefing import is_trading_day
from sources import KST


def decide(now: datetime, brief: dict | None) -> tuple[str, bool]:
    """반환: (수집 방식 'full'/'quick'/'', 시계를 계속 돌릴지)."""
    t, trading = (now.hour, now.minute), is_trading_day(now.date())
    done = bool(brief) and brief.get("date") == now.date().isoformat() and not brief.get("pre")
    if t < (2, 0) or t >= (15, 50):
        return "", False
    if t < (6, 25):
        return "", True
    if t < (8, 0):
        return ("" if done else "full"), trading or not done
    return ("quick", True) if trading else ("", False)


if __name__ == "__main__":
    path = Path(__file__).resolve().parent.parent / "data" / "briefing.json"
    mode, more = decide(datetime.now(KST), json.loads(path.read_text(encoding="utf-8")) if path.exists() else None)
    print(f"mode={mode}\nnext={'yes' if more else 'no'}")
