"""갱신 시계(.github/workflows/ticker.yml)가 15분마다 부름: 지금 수집할지, 시계를 계속 돌릴지 정함.

- 06:20~08:00: 오늘 아침 수집이 안 끝났으면 아침 수집 (판단은 morning.py)
- 거래일 08:00~15:50: 빠른 갱신. 아침 수집이 빠졌으면 그것부터
- 02:00 전이거나 할 일이 끝나면 멈춤 → 다음 예약이 다시 켬
"""

from __future__ import annotations

from datetime import datetime

import morning
from briefing import is_trading_day
from sources import KST


def decide(now: datetime, full: datetime | None) -> tuple[str, bool]:
    """full: 마지막 전체 수집 시각(못 읽으면 None). 반환: (수집 방식 'morning'/'quick'/'', 시계를 계속 돌릴지)."""
    t, trading = (now.hour, now.minute), is_trading_day(now.date())
    done = morning.done(now, full)
    if t < (2, 0) or t >= (15, 50):
        return "", False
    if t < (6, 20):
        return "", True
    if t < (8, 0):
        return ("" if done else "morning"), trading or not done
    if full and not done:   # 못 읽은 것(None)은 빠진 게 아니므로 빠른 갱신으로
        return "morning", trading
    return ("quick", True) if trading else ("", False)


if __name__ == "__main__":
    mode, more = decide(datetime.now(KST), morning.last_full())
    print(f"mode={mode}\nnext={'yes' if more else 'no'}")
