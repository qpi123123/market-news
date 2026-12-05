"""미국 경제지표·이벤트 공식 일정 → 한국 시간으로 (모닝 브리핑 '일정' 칸).

- BEA(경제분석국): GDP, PCE 물가·개인소득, 무역수지 등 — bea.gov 공개 일정표
- Census(인구조사국): 소매판매, 내구재, 주택착공 등 — census.gov 공개 일정표
- FOMC: federalreserve.gov 회의 일정 (마지막 날 한국 시간 새벽 금리 결정)
- BLS(CPI·고용·PPI): bls.gov는 자동 수집을 막아서, FRED_API_KEY가 있으면 FRED 공식 API로 가져옴 (없으면 생략)
전체 수집 때 받아 data/us_calendar.json에 저장, 빠른 갱신은 저장본 사용.
"""

from __future__ import annotations

import html
import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path

from sources import SourceStatus, http_get

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:   # tzdata 없는 환경(윈도) 대비
    ET = timezone(timedelta(hours=-5))
KST = timezone(timedelta(hours=9))
UA = {"User-Agent": "market-news-collector/1.0"}
MONTHS = {m: i for i, m in enumerate(["January", "February", "March", "April", "May", "June", "July", "August",
                                      "September", "October", "November", "December"], 1)}

# 영문 지표 이름 → (한국어, 중요도 1~3)
NAMES = [
    (r"Consumer Price Index|^CPI", "미국 소비자물가(CPI)", 3),
    (r"Employment Situation", "미국 고용지표(비농업 고용·실업률)", 3),
    (r"Producer Price", "미국 생산자물가(PPI)", 2),
    (r"Personal Income and Outlays", "미국 PCE 물가·개인소득", 3),
    (r"^GDP|Gross Domestic Product", "미국 GDP", 3),
    (r"Advance Monthly Sales for Retail|Retail Trade|Retail Sales", "미국 소매판매", 3),
    (r"International Trade in Goods and Services", "미국 무역수지", 1),
    (r"Advance Report on Durable Goods|Durable Goods", "미국 내구재 주문", 2),
    (r"New Residential Construction", "미국 주택착공", 1),
    (r"New Residential Sales", "미국 신규주택판매", 1),
    (r"Job Openings|JOLTS", "미국 구인건수(JOLTS)", 2),
    (r"Unemployment Insurance Weekly Claims", "미국 신규 실업수당 청구", 1),
    (r"Manufacturers' Shipments|Construction Spending|Wholesale Trade|Business Formation", "", 0),   # 시장 영향 작아 제외
]


def _name(en: str) -> tuple[str, int]:
    for pat, ko, imp in NAMES:
        if re.search(pat, en):
            return ko, imp
    return "", 0


def _kst(y: int, mo: int, d: int, hm: str) -> datetime:
    m = re.match(r"(\d{1,2}):(\d{2})\s*([AP]M)", hm or "8:30 AM")
    h, mi = (int(m.group(1)) % 12 + (12 if m.group(3) == "PM" else 0), int(m.group(2))) if m else (8, 30)
    return datetime(y, mo, d, h, mi, tzinfo=ET).astimezone(KST)


def _cells(row: str) -> list[str]:
    return [re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row, re.S)]


def _bea(now: datetime) -> list[dict]:
    text = http_get("https://www.bea.gov/news/schedule", headers=UA, timeout=20, retries=1).decode("utf-8", "replace")
    out, year = [], now.year
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S):
        cells = [c for c in _cells(row) if c]
        y = next((int(m.group(1)) for c in cells for m in [re.match(r"Year (\d{4})", c)] if m), None)
        if y:
            year = y
            continue
        if len(cells) < 2:
            continue
        # 날짜 칸에 시각이 같이 들어 있음: "December 8 8:30 AM"
        m = re.match(r"([A-Z][a-z]+) (\d{1,2})\s*(\d{1,2}:\d{2}\s*[AP]M)?", cells[0])
        if not m or m.group(1) not in MONTHS:
            continue
        out.append({"en": cells[-1], "at": _kst(year, MONTHS[m.group(1)], int(m.group(2)), m.group(3) or "8:30 AM").isoformat(),
                    "src": "BEA"})
    return out


def _census() -> list[dict]:
    text = http_get("https://www.census.gov/economic-indicators/calendar-listview.html", headers=UA,
                    timeout=20, retries=1).decode("utf-8", "replace")
    out = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", text, re.S):
        cells = [c for c in _cells(row) if c]
        if len(cells) < 3:
            continue
        m = re.match(r"([A-Z][a-z]+) (\d{1,2}), (\d{4})", cells[1])
        if not m or m.group(1) not in MONTHS:
            continue
        out.append({"en": cells[0], "at": _kst(int(m.group(3)), MONTHS[m.group(1)], int(m.group(2)), cells[2]).isoformat(),
                    "src": "Census"})
    return out


def _fomc(now: datetime) -> list[dict]:
    text = http_get("https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm", headers=UA,
                    timeout=20, retries=1).decode("utf-8", "replace")
    out = []
    for year in (now.year, now.year + 1):
        i = text.find(f"{year} FOMC Meetings")
        if i < 0:
            continue
        block = text[i:i + 12000]
        for mon, days in re.findall(r'fomc-meeting__month[^>]*>\s*<strong>([^<]+)</strong>.*?fomc-meeting__date[^>]*>([^<]+)<',
                                    block, re.S):
            mon = mon.split("/")[-1].strip()
            last = re.findall(r"\d{1,2}", days)
            if mon not in MONTHS or not last:
                continue
            out.append({"en": "FOMC", "ko": "FOMC 금리 결정" + (" (경제전망 발표)" if "*" in days else ""), "imp": 3,
                        "at": _kst(year, MONTHS[mon], int(last[-1]), "2:00 PM").isoformat(), "src": "Fed"})
    return out


def _fred(now: datetime) -> list[dict]:
    key = os.environ.get("FRED_API_KEY", "")
    if not key:
        return []
    start, end = now.date().isoformat(), (now + timedelta(days=14)).date().isoformat()
    raw = http_get("https://api.stlouisfed.org/fred/releases/dates?" +
                   f"api_key={key}&file_type=json&realtime_start={start}&realtime_end={end}"
                   "&include_release_dates_with_no_data=true&limit=1000", headers=UA, timeout=20, retries=1)
    out = []
    for r in json.loads(raw).get("release_dates", []):
        name = r.get("release_name", "")
        if not re.search(r"Consumer Price Index|Employment Situation|Producer Price|Job Openings|Unemployment Insurance", name):
            continue
        y, mo, d = map(int, r["date"].split("-"))
        out.append({"en": name, "at": _kst(y, mo, d, "8:30 AM" if "Job Openings" not in name else "10:00 AM").isoformat(),
                    "src": "FRED"})
    return out


def update_calendar(path: Path, now: datetime, quick: bool) -> tuple[list[dict], SourceStatus]:
    """앞으로 8일 일정 (한국 시간). 빠른 갱신은 저장본."""
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {"events": []}
    events, fails, note = saved.get("events", []), [], ""
    if not quick:
        got = []
        for name, fn in (("BEA", lambda: _bea(now)), ("Census", _census), ("FOMC", lambda: _fomc(now)), ("FRED", lambda: _fred(now))):
            try:
                got += fn()
            except Exception:
                fails.append(name)
        if got:
            events = got
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps({"updated": now.isoformat(), "events": events}, ensure_ascii=False), encoding="utf-8")
        note = (f"실패: {', '.join(fails)} · " if fails else "") + ("" if os.environ.get("FRED_API_KEY") else "FRED 키 없음(CPI·고용 일정 생략)")
    out, seen = [], set()
    for e in events:
        at = datetime.fromisoformat(e["at"])
        if not (now - timedelta(hours=2) <= at <= now + timedelta(days=8)):
            continue
        ko, imp = (e["ko"], e["imp"]) if e.get("ko") else _name(e["en"])
        if not ko or (ko, at.date()) in seen:
            continue
        seen.add((ko, at.date()))
        out.append({"ko": ko, "en": e["en"], "imp": imp, "at": at, "src": e["src"]})
    out.sort(key=lambda e: e["at"])
    return out, SourceStatus("미국 경제지표 일정 (BEA·Census·Fed·FRED)", bool(out) or quick, len(out), note)
