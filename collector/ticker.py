"""갱신 시계(.github/workflows/ticker.yml)가 15분마다 부름: 지금 수집할지, 시계를 계속 돌릴지 정함.

- 06:20~08:00: 오늘 아침 수집이 안 끝났으면 아침 수집 (판단은 morning.py)
- 거래일 08:00~15:40: 빠른 갱신. 아침 수집이 빠졌으면 그것부터
- 거래일 08:05(장 시작 전)·12:10(점심)·15:40(마감 뒤): 그 시각 뒤로 전체 수집이 없었으면 전체 수집
- 02:00 전이거나 할 일이 끝나면 멈춤 → 다음 예약이 다시 켬
"""

from __future__ import annotations

import sys
from datetime import datetime, time

import morning
from briefing import is_trading_day
from sources import KST


FULL_AT = [time(6, 0), time(8, 5), time(12, 10), time(15, 40)]


def full_due(now: datetime, full: datetime | None) -> bool:
    """지나간 마지막 전체 수집 시각 뒤로 아직 전체 수집을 안 했나."""
    past = [x for x in FULL_AT if x <= now.time()]
    return bool(past) and bool(full) and full < now.replace(hour=past[-1].hour, minute=past[-1].minute, second=0, microsecond=0)


def decide(now: datetime, full: datetime | None) -> tuple[str, bool]:
    """full: 마지막 전체 수집 시각(못 읽으면 None). 반환: (수집 방식 'morning'/'full'/'quick'/'', 시계를 계속 돌릴지)."""
    t, trading = (now.hour, now.minute), is_trading_day(now.date())
    done = morning.done(now, full)
    if t < (2, 0) or t >= (16, 30):
        return "", False
    if t < (6, 20):
        return "", True
    if t < (8, 0):
        return ("" if done else "morning"), trading or not done
    if full and not done:   # 못 읽은 것(None)은 빠진 게 아니므로 빠른 갱신으로
        return "morning", trading
    if not trading:
        return "", False
    if t >= (15, 40):   # 마감 뒤 전체 수집 한 번 하고 끝
        return ("full" if full_due(now, full) else ""), False
    return ("full" if full_due(now, full) else "quick"), True


if __name__ == "__main__":
    if sys.argv[1:] == ["late"]:   # collect.yml: 늦게 온 낮 예약이 이미 한 전체 수집을 또 하지 않게
        now, full = datetime.now(KST), morning.last_full()
        print(f"run={'no' if full and not full_due(now, full) else 'yes'}")
        raise SystemExit
    mode, more = decide(datetime.now(KST), morning.last_full())
    print(f"mode={mode}\nnext={'yes' if more else 'no'}")
