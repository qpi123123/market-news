"""놓친 급등 — 급등 기사에 나온 종목을 그 전에 모멘텀으로 골랐는지 기록.

- 선별 성과(picks)는 '고른 것이 맞았나'만 봄. 여기서는 '오른 것을 미리 골랐나'를 봄.
- 제목에 종목명과 +8% 이상(또는 상한가)이 함께 나온 기사만. 신규 상장·시황·ETF·미국 종목은 뺌.
- data/misses.json에 종목·날짜별 1건. 이유(촉매·테마)별로 무엇을 놓치는지 복기 탭에 표시. 점수는 바꾸지 않음.
"""

from __future__ import annotations

import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path

from briefing import is_trading_day
from momentum import _CAT_RE, CATALYSTS, US_ONLY

MIN_PCT = 8.0
LOOKBACK = 7        # 며칠 전 기록까지 '미리 골랐다'고 볼지
KEEP_DAYS = 120
_UP = re.compile(r"급등|상승|오름|강세|뛰|↑|신고가|치솟|껑충")
_PCT = re.compile(r"(\d{1,2}(?:\.\d+)?)\s*%")
_LIMIT = re.compile(r"상한가")
_SKIP = re.compile(r"상장\s*(?:첫날|\d+\s*거래일)|입성|공모가|ETF|ETN|코스피|코스닥|상위\s*1%|이유$|목표가|목표주가|전망|영업익|매출|순익|급락|하락|반등")


# 종목명 바로 뒤가 이 꼴이어야 그 종목 이야기 ('아이티켐 수주에', '삼성전자 AI 안경 출시 앞두고'는 아님)
_SUBJ = r"(?:\s*[,·\-…'’\"”]|(?:이|가|은|는)?\s*(?:주가\s*)?(?:장중\s*)?(?:\d{1,2}(?:\.\d+)?\s*%|상한가|줄줄이|나란히))"


def surge(title: str, name: str, others: list[str] = ()) -> float | None:
    """제목이 그 종목의 급등 기사면 등락률 (상한가는 30), 아니면 None."""
    m0 = re.search(re.escape(name) + _SUBJ, title)
    if not m0 or _SKIP.search(title) or US_ONLY.search(title):
        return None
    at = m0.start()
    for o in others:   # 뒤에 다른 종목이 주어로 또 나오면 등락률은 그 종목 것 ('A·B 상한가'처럼 나란하면 둘 다)
        m1 = o != name and re.search(re.escape(o) + _SUBJ, title[at + len(name):])
        if m1 and "·" not in title[at + len(name):at + len(name) + m1.start() + 1]:
            return None
    tail = re.split(r"…|\.{3}|;", title[at + len(name):])
    for part in tail[:2]:
        if _LIMIT.search(part):
            return 30.0
        m = _PCT.search(part)
        if m and _UP.search(part[m.end():m.end() + 8]) and MIN_PCT <= float(m.group(1)) <= 30:
            return float(m.group(1))
    return None


def _picked(folder: Path) -> dict[str, list[tuple[str, str]]]:
    """종목명 → 모멘텀으로 뽑힌 재료의 (첫 보도 시각, 제목)."""
    out: dict[str, list[str]] = {}
    for f in folder.glob("*.json"):
        for p in json.loads(f.read_text(encoding="utf-8"))["picks"]:
            out.setdefault(p["name"], []).append((p["first"][:16], p["title"]))
    return out


_WHY = [(k, re.compile(v)) for k, v in (
    ("자사주", r"자사주"), ("공개매수", r"공개매수|자진상폐"), ("보안 테마", r"보안|해킹"), ("양자 테마", r"양자"),
    ("희토류 테마", r"희토류|영구자석"), ("로봇 테마", r"로봇|휴머노이드|피지컬\s*AI"))]


def _why(title: str, themes: list[str]) -> str:
    special = next((label for label, rx in _WHY if rx.search(title)), "")
    if special:
        return special
    cat = next((label for w, label in CATALYSTS.items() if _CAT_RE[w].search(title)), "")
    return cat or (f"{themes[0]} 테마" if themes else "이유 불명")


def add(rows: dict, items: list[dict], picked: dict[str, list[tuple[str, str]]]) -> None:
    """items: {title, url, at(보도 시각), stocks[이름], themes}"""
    for it in items:
        for name in it["stocks"][:2]:
            pct = surge(it["title"], name, it["stocks"])
            if pct is None:
                continue
            day = it["at"].date()
            # 어제 이전에 오른 기사가 다시 잡힌 것은 한 번만
            if any(f"{day - timedelta(days=i)}|{name}" in rows for i in range(0, 3)):
                continue
            start = (it["at"] - timedelta(days=LOOKBACK)).isoformat()[:16]
            rows[f"{day}|{name}"] = {
                "pct": pct, "title": it["title"], "url": it["url"], "why": _why(it["title"], it["themes"]),
                # 급등 기사보다 먼저 보도된 재료로 고른 경우만 '미리 고름' (급등 기사 자체를 고른 것은 제외)
                "picked": any(start <= d < it["at"].isoformat()[:16] and surge(t, name) is None for d, t in picked.get(name, []))}


def _at(day: str, first: str) -> datetime:
    """보관 파일의 첫 보도 '12/28 09:31' → 시각. 없으면 그날 0시."""
    d = date.fromisoformat(day)
    m = re.match(r"(\d+)/(\d+) (\d+):(\d+)", first)
    if not m:
        return datetime(d.year, d.month, d.day)
    mon, dd, h, mi = map(int, m.groups())
    return datetime(d.year - (mon > d.month), mon, dd, h, mi)


def update(path: Path, data: Path, stories: list, now: datetime) -> dict:
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    picked = _picked(data / "picks")
    if not rows:   # 처음 한 번: 보관된 날짜별 상위 기사로 채움
        for f in sorted((data / "archive").glob("*.json"))[-30:]:
            d = json.loads(f.read_text(encoding="utf-8"))
            add(rows, [{"title": r["title"], "url": r["url"], "at": _at(d["date"], r.get("first", "")), "themes": r.get("themes") or [],
                        "stocks": [x if isinstance(x, str) else x[0] for x in r.get("stocks") or []]} for r in d["top"]], picked)
    add(rows, [{"title": a.title, "url": a.url, "at": a.published, "themes": s.themes,
                "stocks": [x[0] for x in s.stocks]} for s in stories for a in s.articles
               if a.via != "구글" or a.checked == "ok"], picked)   # 발행일을 확인한 기사만 (구글이 옛 기사를 새것처럼 줄 때가 있음)
    cut = (now.date() - timedelta(days=KEEP_DAYS)).isoformat()
    rows = {k: v for k, v in sorted(rows.items()) if k[:10] >= cut}
    path.write_text(json.dumps(rows, ensure_ascii=False, indent=0), encoding="utf-8")
    return {**summary(rows), "hot": hot(rows, now.date() - timedelta(days=now.hour < 9))}


def hot(rows: dict, today: date) -> list[dict]:
    """최근 3거래일 안에 급등 기사가 나온 테마 (종목 많은 순). today: 장이 열린 마지막 날짜 기준. 회사 발표 재료만 보는 모멘텀 목록의 빈 곳을 채움."""
    day, left = today, 3
    while left:
        left -= is_trading_day(day)
        day -= timedelta(days=1)
    groups: dict[str, list] = {}
    for k, v in list(rows.items())[::-1]:
        if k[:10] > day.isoformat() and v["why"].endswith("테마"):
            groups.setdefault(v["why"][:-3], []).append({"day": k[:10], "name": k[11:], **v})
    return [{"theme": t, "names": list(dict.fromkeys(r["name"] for r in rs)), "day": rs[0]["day"],
             "links": list({r["url"]: (r["title"], r["url"]) for r in rs}.values())[:2]}
            for t, rs in sorted(groups.items(), key=lambda kv: -len({r["name"] for r in kv[1]}))][:5]


def rising(path: Path, now: datetime):
    """직전까지 기록한 급등으로, 새 기사가 오르는 테마에 속하는지 보는 함수."""
    rows = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    names = {g["theme"] for g in hot(rows, now.date() - timedelta(days=now.hour < 9))}
    return lambda title, themes: _why(title, [])[:-3] in names or any(t in names for t in themes)


def summary(rows: dict) -> dict:
    if not rows:
        return {}
    why: dict[str, int] = {}
    for v in rows.values():
        if not v["picked"]:
            why[v["why"]] = why.get(v["why"], 0) + 1
    return {"n": len(rows), "picked": sum(v["picked"] for v in rows.values()), "since": next(iter(rows))[:10],
            "why": sorted(why.items(), key=lambda kv: -kv[1])[:6],
            "recent": [{"day": k[:10], "name": k[11:], **v} for k, v in list(rows.items())[::-1][:12]]}
