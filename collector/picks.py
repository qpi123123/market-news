"""모멘텀 성과 추적 — '모멘텀 점수가 실제로 맞았나'를 숫자로 확인.

- 전체 수집 때 모멘텀 상위 10개 재료의 종목(종목당 1건, 기사에 직접 나온 종목만)을 data/picks/거래일.json에 기록.
- 매수 시점 = 뉴스를 보고 처음 살 수 있는 가격 (모두 첫 보도 시각보다 뒤):
  · 거래일 장중(15:30 전) 첫 보도 → 그날 종가
  · 장 마감 후·주말·휴장일 첫 보도 → 다음 거래일 시가
  주말·휴장일에 만든 기록은 다음 거래일 파일에 합침 (같은 종목은 점수 높은 쪽).
- 결과: 매수 후 첫 번째·세 번째 종가 수익률. 같은 시점 기준 지수 수익률(코스피 종목은 코스피, 코스닥 종목은 코스닥)로 초과수익.
- 대조군: 같은 날 주식 관련 기사에 직접 나왔지만 모멘텀 재료가 아닌 종목 10개(날짜로 고정한 무작위 추출).
  같은 매수 규칙으로 수익률을 채워, '모멘텀 점수가 아무 종목 고르기보다 나은가'를 비교.
- 페이지 '복기' 탭에 적중률·평균 수익률·촉매별 성과·대조군 비교를 보여줌. 매수 추천 아님, 지표 검증용.
"""

from __future__ import annotations

import json
import random
import urllib.parse
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

from briefing import is_trading_day
from momentum import _CAT_RE, CATALYSTS, bad_news
from process import Story
from sources import SourceStatus, http_get

TOP_N = 10
MAX_EVAL_CODES = 40     # 한 실행에 시세를 조회할 최대 종목 수 (Yahoo 요청 제한 대비)
BENCH = {"코스피": "^KS11", "코스닥": "^KQ11"}


def entry_point(first: datetime) -> tuple[date, str]:
    """첫 보도 시각 → (매수일, 'close' 그날 종가 | 'open' 그날 시가)."""
    d = first.date()
    if is_trading_day(d) and (first.hour, first.minute) < (15, 30):
        return d, "close"
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d, "open"


def _record_day(now: datetime) -> date:
    d = now.date()
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def earlier(folder: Path, archive: Path, now: datetime, matcher, shown: set[str]) -> dict:
    """모멘텀 탭이 빈 휴장일·월요일 아침용: 기록해 둔 재료 중 24시간이 지난 것. 원문 주소를 모르면 뺌."""
    files = sorted(folder.glob("*.json"))
    if not files:
        return {}
    d = json.loads(files[-1].read_text(encoding="utf-8"))
    urls = {r["title"]: r.get("url", "") for f in sorted(archive.glob("*.json"))[-7:]
            for r in json.loads(f.read_text(encoding="utf-8")).get("top", [])}
    rows = []
    for p in d["picks"]:
        first = datetime.fromisoformat(p["first"])
        url = p.get("url") or urls.get(p["title"], "")
        cats = list(dict.fromkeys(label for w, label in CATALYSTS.items() if _CAT_RE[w].search(p["title"])))   # 지금 규칙으로 다시 봄
        if (p["code"] in shown or not url or not cats or bad_news(p["title"]) or now - first < timedelta(hours=24)
                or p["code"] not in {c for _, c, _ in matcher.find(p["title"])}):
            continue
        rows.append({"name": p["name"], "title": p["title"], "url": url, "cats": cats[:2], "first": first})
    return {"date": d["date"], "rows": rows}


def save_picks(folder: Path, now: datetime, stories: list[Story], moves: dict, markets: dict[str, str]) -> int:
    picks, codes = [], set()
    for s in sorted(stories, key=lambda s: s.momentum, reverse=True):
        if s.momentum <= 0:
            break
        # 기사에 종목이 직접 나온 재료만 기록 (동반 언급으로 추정한 '후보'는 성과 검증을 흐려서 제외)
        target = s.stocks[0][:2] if s.stocks else None
        if not target:
            continue
        name, code = target
        if code in codes:   # 같은 종목은 하루 1건만
            continue
        day, kind = entry_point(s.first_published)
        picks.append({
            "title": s.lead.title, "url": s.lead.url, "name": name, "code": code, "market": markets.get(code, ""), "mom": s.momentum,
            "catalysts": next((r[4:].split(", ") for r in s.mom_reasons if r.startswith("촉매: ")), []),
            "first": s.first_published.isoformat(timespec="minutes"),
            "entry_day": day.isoformat(), "entry_type": kind,   # 가격은 그날 시세가 나온 뒤 evaluate가 채움
            "priced": any(r.startswith("이미 반영") for r in s.mom_reasons),
            "flags": s.mom_flags,
        })
        codes.add(code)
        if len(picks) >= TOP_N:
            break
    if not picks:
        return 0
    rec = _record_day(now)
    folder.mkdir(parents=True, exist_ok=True)
    f = folder / f"{rec.isoformat()}.json"
    old_data = json.loads(f.read_text(encoding="utf-8")) if f.exists() else {}
    control = _control(stories, codes, markets, rec, old_data.get("control", []))
    if f.exists() and rec != now.date():   # 주말·휴장일 기록 → 다음 거래일 파일에 합침
        old = [p for p in old_data.get("picks", []) if not bad_news(p["title"])]   # 아직 매수 전 기록은 지금 악재 규칙으로 다시 거름
        merged = {p["code"]: p for p in old}
        for p in picks:
            if p["code"] not in merged or p["mom"] > merged[p["code"]]["mom"]:
                merged[p["code"]] = p
        picks = sorted(merged.values(), key=lambda p: -p["mom"])[:TOP_N]
    elif f.exists() and rec == now.date():   # 거래일 당일: 주말에 쌓인 기록은 남기고 오늘 실행 결과로 갱신
        old = [p for p in old_data.get("picks", []) if date.fromisoformat(p["first"][:10]) < rec and not bad_news(p["title"])]
        merged = {p["code"]: p for p in old}
        for p in picks:
            if p["code"] not in merged or p["mom"] > merged[p["code"]]["mom"]:
                merged[p["code"]] = p
        picks = sorted(merged.values(), key=lambda p: -p["mom"])[:TOP_N]
    f.write_text(json.dumps({"date": rec.isoformat(), "saved": now.strftime("%m-%d %H:%M"), "picks": picks, "control": control},
                            ensure_ascii=False, indent=0), encoding="utf-8")
    return len(picks)


def _control(stories: list[Story], taken: set, markets: dict[str, str], rec: date, old: list[dict]) -> list[dict]:
    """대조군: 기사에 직접 나온 종목 중 모멘텀 재료가 아닌 것 TOP_N개. 이미 뽑아 둔 대조군은 유지(결과가 바뀌지 않게)."""
    keep = [c for c in old if c["code"] not in taken][:TOP_N]
    have = {c["code"] for c in keep} | taken
    pool = {}
    for s in stories:
        if not s.stock_related or s.momentum > 0 or not s.stocks:
            continue
        name, code = s.stocks[0][:2]
        if code not in have and code not in pool:
            pool[code] = (name, s)
    codes = sorted(pool)
    random.Random(rec.isoformat()).shuffle(codes)   # 날짜로 고정 → 다시 돌려도 같은 대조군
    for code in codes[:max(0, TOP_N - len(keep))]:
        name, s = pool[code]
        day, kind = entry_point(s.first_published)
        keep.append({"title": s.lead.title, "name": name, "code": code, "market": markets.get(code, ""),
                     "first": s.first_published.isoformat(timespec="minutes"), "entry_day": day.isoformat(), "entry_type": kind})
    return keep


def _candles(symbol: str, span: str = "3mo", high: bool = False) -> list[tuple]:
    """(날짜, 시가, 종가) 최근 span 기간. high면 고가를 덧붙임."""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range={span}&interval=1d"
    r = json.loads(http_get(url, timeout=10, retries=1))["chart"]["result"][0]
    off = timedelta(seconds=r["meta"].get("gmtoffset", 32400))
    q = r["indicators"]["quote"][0]
    out = []
    for t, o, c, h in zip(r.get("timestamp", []), q.get("open", []), q["close"], q.get("high") or q["close"]):
        if c is not None:
            out.append(((datetime.fromtimestamp(t, timezone.utc) + off).date(), o, c) + ((h or c,) if high else ()))
    return out


def _path(candles: list, day: date, kind: str) -> tuple[float | None, list[float]]:
    """매수가와 그 뒤 종가들. open: 그날 시가 → 그날 종가부터, close: 그날 종가 → 다음 날 종가부터."""
    for i, (d, o, c, *_) in enumerate(candles):
        if d == day:
            if kind == "open":
                return o, [x[2] for x in candles[i:]]
            return c, [x[2] for x in candles[i + 1:]]
        if d > day:   # 그날 시세가 없음 (거래정지 등) → 다음 날 시가
            return o, [x[2] for x in candles[i:]]
    return None, []


def _peak(candles: list, day: date, kind: str) -> float | None:
    """매수 뒤 세 번째 종가까지의 장중 최고가 (고가가 있는 시세만)."""
    i = next((i for i, x in enumerate(candles) if x[0] >= day), None)
    if i is None:
        return None
    i += candles[i][0] == day and kind == "close"   # 종가에 샀으면 다음 날부터
    days = candles[i:i + 3]
    return max(x[3] for x in days) if len(days) == 3 and len(days[0]) > 3 else None


def _waiting(p: dict, now: datetime) -> bool:
    """결과를 기다리는 기록인가. 3주가 지나도 시세가 없으면 (거래정지·비상장) 더 조회하지 않음."""
    return "ret3" not in p and "entry_day" in p and timedelta(0) <= now.date() - date.fromisoformat(p["entry_day"]) <= timedelta(days=21)


def evaluate(folder: Path, now: datetime) -> SourceStatus:
    files = sorted(folder.glob("*.json")) if folder.exists() else []
    todo = []
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        if any(_waiting(p, now) for p in data["picks"] + data.get("control", [])):
            todo.append((f, data))
    sym = lambda p: p["code"] + (".KQ" if p["market"] == "코스닥" else ".KS")
    codes = list(dict.fromkeys(sym(p) for _, d in todo for p in d["picks"] + d.get("control", [])
                               if _waiting(p, now)))[:MAX_EVAL_CODES]
    cache: dict[str, list] = {}
    for s_ in codes + list(BENCH.values()):
        try:
            cache[s_] = _candles(s_, high=True)
        except Exception:
            pass
    filled = 0
    for f, data in todo:
        for p in data["picks"] + data.get("control", []):
            if "entry_day" not in p or "ret3" in p:
                continue
            day = date.fromisoformat(p["entry_day"])
            entry, after = _path(cache.get(sym(p), []), day, p["entry_type"])
            if not entry:
                continue
            p["entry"] = round(entry, 2)
            b_entry, b_after = _path(cache.get(BENCH.get(p["market"], "^KQ11"), []), day, p["entry_type"])
            for n, key in ((1, "ret1"), (3, "ret3")):
                if key in p or len(after) < n:
                    continue
                p[key] = round((after[n - 1] / entry - 1) * 100, 2)
                if b_entry and len(b_after) >= n:
                    p[key + "_bench"] = round((b_after[n - 1] / b_entry - 1) * 100, 2)
                filled += 1
            top = _peak(cache[sym(p)], day, p["entry_type"])
            if top:
                p["up3"] = round((top / entry - 1) * 100, 2)   # 3거래일 안 장중 최고 상승률
        f.write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
    return SourceStatus("모멘텀 성과 추적 (Yahoo 시가·종가)", True, filled, f"결과 대기 {len(todo)}일치 · 이번에 {filled}건 채움")


def load_records(folder: Path, days: int) -> tuple[list[dict], list[dict]]:
    """최근 days개 파일의 (모멘텀 기록, 대조군). 같은 재료가 이틀 연속 뽑히면 매수일·종목이 같으므로 처음 1건만 셈."""
    files = sorted(folder.glob("*.json"))[-days:] if folder.exists() else []
    out: dict[str, dict] = {"picks": {}, "control": {}}
    for f in files:
        d = json.loads(f.read_text(encoding="utf-8"))
        for kind, seen in out.items():
            for p in d.get(kind, []):
                if "entry_day" in p:   # 예전 방식(저장 시점 시세로 매수가) 기록은 빼고 집계
                    key = (p["code"], p["entry_day"], p["entry_type"])
                    old = seen.get(key)
                    # 결과는 더 채워진 쪽을 쓰되 날짜는 처음 기록된 날
                    if old is None or len(p.keys() & {"ret1", "ret3"}) > len(old.keys() & {"ret1", "ret3"}):
                        seen[key] = {**p, "date": old["date"] if old else d["date"]}
    return list(out["picks"].values()), list(out["control"].values())


def _reach(rows: list[dict], pct: float = 5) -> dict | None:
    """3거래일 안에 장중 pct% 이상 오른 비율."""
    v = [r["up3"] for r in rows if "up3" in r]
    return {"n": len(v), "hit": round(sum(x >= pct for x in v) / len(v) * 100)} if v else None


def summary(folder: Path, days: int = 30) -> dict:
    """복기 탭용 요약: 최근 days일 기록."""
    files = sorted(folder.glob("*.json"))[-days:] if folder.exists() else []
    rows, ctrl = load_records(folder, days)

    def stats(key: str, items: list[dict]) -> dict | None:
        vals = [r[key] for r in items if key in r]
        if not vals:
            return None
        ex = [r[key] - r[key + "_bench"] for r in items if key in r and key + "_bench" in r]
        return {"n": len(vals), "avg": round(sum(vals) / len(vals), 2), "hit": round(sum(v > 0 for v in vals) / len(vals) * 100),
                "excess": round(sum(ex) / len(ex), 2) if ex else None}

    by_cat: dict[str, list] = {}
    for r in rows:
        for c in r.get("catalysts", []) or ["(촉매 없음)"]:
            by_cat.setdefault(c, []).append(r)
    cats = sorted(((c, stats("ret1", rs)) for c, rs in by_cat.items()), key=lambda kv: -(kv[1]["n"] if kv[1] else 0))
    return {"days": len(files), "ret1": stats("ret1", rows), "ret3": stats("ret3", rows),
            "ctrl1": stats("ret1", ctrl), "ctrl3": stats("ret3", ctrl),
            "priced": stats("ret1", [r for r in rows if r.get("priced")]),
            "fresh": stats("ret1", [r for r in rows if "priced" in r and not r["priced"]]),
            "up3": [_reach(rows), _reach(ctrl)],
            "cats": [(c, s) for c, s in cats if s][:8], "recent": [r for r in rows if "ret1" in r][-20:][::-1]}
