"""크게 움직인 시세에 이유가 적힌 기사를 짝지음 — 규칙만 사용, 출처 링크가 없으면 표시하지 않음.

- 대상: 지수 ±2%, 유가 ±3%, 금 ±2%, 구리 ±4%, 미 국채 10년 ±0.10%p, 원/달러 ±10원, VIX ±15%
- 기사: 제목에 그 시세 이름과 같은 방향의 말이 있고, 장 마감 30시간 전 ~ 12시간 뒤에 나온 것
- 마감 뒤에 시작된 큰 사건의 기사는 뺌 (1/2 공습을 12/31 유가 상승의 이유로 달지 않게)
- 한 번 찾은 이유는 data/movers.json에 남겨 주말·휴장일에도 보임
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from process import is_feature

LIMIT = {"코스피": 2, "코스닥": 2, "다우": 2, "S&P500": 2, "나스닥": 2, "반도체(SOX)": 3, "VIX": 15, "WTI": 3, "금": 2, "구리": 4}
NAMES = {"코스피": r"코스피", "코스닥": r"코스닥", "다우": r"뉴욕\s*증시|다우|미\s*증시", "S&P500": r"뉴욕\s*증시|S&P|미\s*증시",
         "나스닥": r"나스닥|뉴욕\s*증시|기술주", "반도체(SOX)": r"반도체", "VIX": r"VIX|공포\s*지수|변동성\s*지수", "WTI": r"유가|원유|WTI",
         "금": r"금값|금\s*(?:가격|선물|시세)", "구리": r"구리|전기동", "원/달러": r"환율|원[·/]달러|원화", "미 국채 10년": r"국채\s*금리|10년물"}
UP = re.compile(r"급등|상승|올라|올랐|오름|강세|돌파|뛰|치솟|폭등|최고|랠리|반등")
DOWN = re.compile(r"급락|하락|내려|내렸|내림|약세|붕괴|추락|밀려|폭락|최저|뚝|후퇴|출렁")
CAUSE = re.compile(r"에\s|로\s|…|관세|우려|기대|발표|충격|여파|속에?|덕|탓")
# 이유가 아니라 전망·중간 상황을 말하는 제목
NOT = re.compile(r"전망|목표|가능|열쇠|관건|비중|[?？]|내리면|오르면|출발|장\s*(?:초반|중)|프리뷰|전략|리포트|노트|압력|수출물가|손실|내년|비판|증권|證|업계|수익")
KEEP_DAYS = 6
SHOW = 4


def is_big(q) -> bool:
    if q.price is None or q.pct is None or q.as_of is None:
        return False
    if q.name == "미 국채 10년":
        return abs(q.change or 0) >= 0.10
    if q.name == "원/달러":
        return abs(q.change or 0) >= 10
    return q.name in LIMIT and abs(q.pct) >= LIMIT[q.name]


def same_way(title: str, name: str, up: bool) -> bool:
    """제목이 그 시세가 같은 방향으로 움직였다고 말하나. 시세 이름 바로 뒤의 방향 말을 봄 ('유가 급등에 증시 하락')."""
    if NOT.search(title) or not CAUSE.search(title):
        return False
    if name == "미 국채 10년" and re.search(r"국채가\S*\s*(?:급락|하락|약세)", title):   # 국채 가격이 내리면 금리는 오름
        return up
    for m in re.finditer(NAMES[name], title):
        after = title[m.end():m.end() + 14]
        u, d = UP.search(after), DOWN.search(after)
        if u and d:
            u, d = (u, None) if u.start() < d.start() else (None, d)
        if u or d:
            return bool(u if up else d)
    return False


def find(q, pool: list[dict], started: datetime | None = None) -> dict | None:
    """pool: [{"t": 제목, "u": 주소, "o": 언론사, "n": 보도 수, "at": 첫 보도}]. 가장 많이 보도된 제목 하나."""
    lo, hi = q.as_of - timedelta(hours=30), q.as_of + timedelta(hours=12)
    if started and q.as_of < started:
        hi = min(hi, started)
    got = [x for x in pool if x["u"] and lo <= x["at"] <= hi and same_way(x["t"], q.name, q.pct > 0)]
    best = max(got, key=lambda x: (x["n"], -abs((x["at"] - q.as_of).total_seconds())), default=None)
    return {k: best[k] for k in ("t", "u", "o")} if best else None


def _pool(stories: list, fx: list, archive: Path, now: datetime) -> list[dict]:
    """지금 목록 + 지난 며칠 보관 기록 (주말에도 금요일 시세의 이유를 찾게)."""
    out = [{"t": s.lead.title, "u": s.lead.url, "o": s.lead.outlet, "n": len(s.outlets), "at": s.first_published}
           for s in stories if not is_feature(s)]
    out += [{"t": s.ai["ko"], "u": s.lead.url, "o": s.lead.outlet, "n": len(s.outlets), "at": s.first_published}
            for s in fx if s.ai and s.ai.get("ko")]
    for f in sorted(archive.glob("*.json"))[-KEEP_DAYS:]:
        d = json.loads(f.read_text(encoding="utf-8"))
        for r in d.get("top", []) + d.get("world", []):
            try:
                at = datetime.strptime(f"{d['date'][:4]}/{r['first']}", "%Y/%m/%d %H:%M").replace(tzinfo=now.tzinfo)
            except (KeyError, ValueError):
                continue
            if at > now:   # 1월 기록에 들어 있는 12월 기사
                at = at.replace(year=at.year - 1)
            out.append({"t": r["title"], "u": r.get("url", ""), "o": r.get("outlet", ""), "n": r.get("outlets", 1), "at": at})
    return out


def update(path: Path, quotes: list, stories: list, fx: list, now: datetime, started: datetime | None = None) -> list[dict]:
    """화면에 보일 목록: [{"n", "chg", "up", "t", "u", "o"}] — 이유를 찾은 것만, 많이 움직인 순."""
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    pool = _pool(stories, fx, path.parent / "archive", now)
    out = []
    for q in quotes:
        if not is_big(q) or now - q.as_of > timedelta(days=KEEP_DAYS):
            continue
        key = f"{q.name}|{q.as_of.date().isoformat()}|{'+' if q.pct > 0 else '-'}"
        hit = find(q, pool, started) or saved.get(key)
        if hit:
            saved[key] = hit
            chg = f"{q.change:+.2f}%p" if q.unit == "%" else f"{q.pct:+.2f}%"
            out.append({"n": q.name, "chg": chg, "up": q.pct > 0, "size": abs(q.pct) / LIMIT.get(q.name, 2), **hit})
    oldest = (now - timedelta(days=KEEP_DAYS + 2)).date().isoformat()
    saved = {k: v for k, v in saved.items() if k.split("|")[1] >= oldest}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(saved, ensure_ascii=False, indent=0), encoding="utf-8")
    seen, rows = set(), []
    for r in sorted(out, key=lambda r: -r["size"]):   # 같은 기사(뉴욕증시 셋)는 한 줄로
        if r["u"] not in seen:
            seen.add(r["u"])
            rows.append(r)
    return rows[:SHOW]
