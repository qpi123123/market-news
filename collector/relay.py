"""다음 수집을 언제·어떤 방식으로 부를지 (이어달리기).

GitHub 예약은 15분마다 걸어도 하루 2번쯤만 돌았음 (2026-12-18~31 실행 기록) → 수집이 끝날 때마다 다음 것을 직접 부름.
- next.yml이 이 파일로 기다릴 시간을 정하고, 기다린 뒤 collect.yml을 실행
- 거래일 07:50~12:30은 10분마다, 15:50까지는 20분마다. 그 밖의 시간·휴장일에는 멈춤 (다음 예약 실행이 다시 시작)
- FULL_AT 시각이 지나고 아직 전체 수집이 없으면 전체 수집으로 부름
"""

from __future__ import annotations

import os
import sys
from datetime import datetime, time, timedelta

from krx import is_trading_day
from morning import last_full
from sources import KST

FULL_AT = [time(6, 0), time(8, 5), time(12, 10), time(15, 45)]   # 아침 · 장 시작 전 · 점심 · 마감 직후
START, NOON, END = time(7, 50), time(12, 30), time(15, 50)
WAKE = time(6, 0)   # 이보다 이른 실행은 이어달리기를 시작하지 않음


def next_slot(now: datetime) -> datetime | None:
    """다음 수집 시각. 오늘 더 없으면 None."""
    if not is_trading_day(now.date()) or now.time() < WAKE:
        return None
    t = now.replace(hour=START.hour, minute=START.minute, second=0, microsecond=0)
    if now < t:
        return t
    while t <= now + timedelta(minutes=1):
        t += timedelta(minutes=10 if t.time() < NOON else 20)
    return t if t.time() <= END else None


def full_done(at: datetime, full: datetime | None) -> bool:
    """at 기준으로 지나간 마지막 전체 수집 시각 뒤에 이미 전체 수집을 했나."""
    past = [x for x in FULL_AT if x <= at.time()]
    return bool(full) and (not past or full >= datetime.combine(at.date(), past[-1], KST))


if __name__ == "__main__":
    now = datetime.now(KST)
    if sys.argv[1:] == ["skip"]:   # collect.yml: 늦게 온 낮 예약이 이미 한 전체 수집을 또 하지 않게
        print(f"run={'no' if is_trading_day(now.date()) and full_done(now, last_full()) else 'yes'}")
    elif os.environ.get("TEST_WAIT", "").isdigit():
        print(f"wait={os.environ['TEST_WAIT']}\nmode=quick")
    else:
        at = next_slot(now)
        print(f"wait={max(0, int((at - now).total_seconds())) if at else ''}")
        print(f"mode={'quick' if at and full_done(at, last_full()) else 'full'}")
