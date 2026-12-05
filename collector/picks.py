"""모멘텀 성과 추적 — '모멘텀 점수가 실제로 맞았나'를 숫자로 확인.

- 매일 마지막 전체 수집 때 모멘텀 상위 10개 재료의 종목(재료당 1개)과 그때 가격(직전 종가)을 data/picks/날짜.json에 기록.
  같은 날 여러 번 돌면 마지막 실행으로 덮어씀 (평일은 15:40 장 마감 후 실행이 기준).
- 이후 실행마다 아직 결과가 없는 기록에 '다음 거래일 종가', '3거래일 뒤 종가' 수익률과
  같은 기간 코스닥 지수 수익률(초과수익 계산용)을 채움.
- 페이지 '복기' 탭에 적중률·평균 수익률·촉매별 성과를 보여줌. 매수 추천 아님, 지표 검증용.
"""

from __future__ import annotations

import json
import urllib.parse
from datetime import date, datetime, timedelta
from pathlib import Path

from process import Story
from sources import KST, SourceStatus, http_get

TOP_N = 10
MAX_EVAL_CODES = 40     # 한 실행에 종가를 조회할 최대 종목 수 (Yahoo 요청 제한 대비)
BENCH = "^KQ11"         # 코스닥 지수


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
        m = moves.get(code)
        if not m or m.get("price") is None:
            continue
        picks.append({
            "title": s.lead.title, "name": name, "code": code, "market": markets.get(code, ""),
            "related": not s.stocks, "mom": s.momentum,
            "catalysts": next((r[4:].split(", ") for r in s.mom_reasons if r.startswith("촉매: ")), []),
            "entry": m["price"], "entry_at": m.get("at", ""),
            "priced": any(r.startswith("이미 반영") for r in s.mom_reasons),
        })
        codes.add(code)
        if len(picks) >= TOP_N:
            break
    if not picks:
        return 0
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{now.date().isoformat()}.json").write_text(
        json.dumps({"date": now.date().isoformat(), "saved": now.strftime("%H:%M"), "picks": picks}, ensure_ascii=False, indent=0),
        encoding="utf-8")
    return len(picks)


def _closes(symbol: str) -> list[tuple[date, float]]:
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=1mo&interval=1d"
    r = json.loads(http_get(url, timeout=10, retries=1))["chart"]["result"][0]
    off = timedelta(seconds=r["meta"].get("gmtoffset", 32400))
    out = []
    for t, c in zip(r.get("timestamp", []), r["indicators"]["quote"][0]["close"]):
        if c is not None:
            out.append(((datetime.utcfromtimestamp(t) + off).date(), c))
    return out


def _after(closes: list[tuple[date, float]], day: date, n: int) -> float | None:
    """day 다음 n번째 거래일 종가."""
    later = [c for d, c in closes if d > day]
    return later[n - 1] if len(later) >= n else None


def evaluate(folder: Path, now: datetime) -> SourceStatus:
    files = sorted(folder.glob("*.json")) if folder.exists() else []
    todo = []
    for f in files:
        data = json.loads(f.read_text(encoding="utf-8"))
        if date.fromisoformat(data["date"]) >= now.date():
            continue
        if any("ret3" not in p for p in data["picks"]):
            todo.append((f, data))
    codes = list(dict.fromkeys(p["code"] + (".KQ" if p["market"] == "코스닥" else ".KS")
                               for _, d in todo for p in d["picks"] if "ret3" not in p))[:MAX_EVAL_CODES]
    cache: dict[str, list] = {}
    for sym in codes + [BENCH]:
        try:
            cache[sym] = _closes(sym)
        except Exception:
            pass
    filled = 0
    for f, data in todo:
        day = date.fromisoformat(data["date"])
        bench = cache.get(BENCH, [])
        b0 = next((c for d, c in reversed(bench) if d <= day), None)
        for p in data["picks"]:
            sym = p["code"] + (".KQ" if p["market"] == "코스닥" else ".KS")
            closes = cache.get(sym)
            if not closes:
                continue
            for n, key in ((1, "ret1"), (3, "ret3")):
                if key in p:
                    continue
                c = _after(closes, day, n)
                b = _after(bench, day, n)
                if c is not None:
                    p[key] = round((c / p["entry"] - 1) * 100, 2)
                    if b is not None and b0:
                        p[key + "_bench"] = round((b / b0 - 1) * 100, 2)
                    filled += 1
        f.write_text(json.dumps(data, ensure_ascii=False, indent=0), encoding="utf-8")
    return SourceStatus("모멘텀 성과 추적 (Yahoo 종가)", True, filled, f"결과 대기 {len(todo)}일치 · 이번에 {filled}건 채움")


def summary(folder: Path, days: int = 30) -> dict:
    """복기 탭용 요약: 최근 days일 기록."""
    files = sorted(folder.glob("*.json"))[-days:] if folder.exists() else []
    rows = []
    for f in files:
        d = json.loads(f.read_text(encoding="utf-8"))
        for p in d["picks"]:
            rows.append({**p, "date": d["date"]})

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
            "priced": stats("ret1", [r for r in rows if r.get("priced")]),
            "fresh": stats("ret1", [r for r in rows if "priced" in r and not r["priced"]]),
            "cats": [(c, s) for c, s in cats if s][:8], "recent": rows[-30:][::-1]}
