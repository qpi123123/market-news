"""오늘 아침 수집이 이미 끝났나 (예약이 여러 번 걸려 있어 한 번만 돌게 하려고).

게시된 articles.json의 마지막 전체 수집 시각으로 판단 → 수집만 되고 게시에 실패한 날은 다음 예약이 다시 함.
브리핑 유무로 보면 안 됨: 미국 휴장일·주말에는 자정에 쓴 브리핑도 '마감 뒤'라 아침 수집이 빠짐 (2027-01-02).
"""

from __future__ import annotations

import json
import time
from datetime import datetime

from carry import site_url
from sources import KST, http_get

OPEN_HOUR = 6   # 미국장 마감: 겨울 06:00, 서머타임 05:00 (한국시간)


def last_full() -> datetime | None:
    """게시 사이트에 올라간 마지막 전체 수집의 시작 시각. 못 읽으면 None."""
    try:
        raw = http_get(f"{site_url()}/articles.json?t={int(time.time())}", timeout=20, retries=1)
        return datetime.fromisoformat(json.loads(raw)["meta"]["full_at"])
    except Exception:
        return None


def done(now: datetime, full: datetime | None) -> bool:
    return bool(full) and full.date() == now.date() and full.hour >= OPEN_HOUR


if __name__ == "__main__":   # collect.yml의 '건너뛸지' 단계
    now, full = datetime.now(KST), last_full()
    skip = done(now, full) or now.hour < OPEN_HOUR
    print(f"run={'no' if skip else 'yes'}\nlast={full.isoformat() if full else '모름'}")
