"""업종 시그널 — 간밤 해외 가격 → 오늘 국내 업종 분위기. 지난 1년 시세로 채점하고, 안 맞는 신호는 스스로 낮춤.

- 채점: 국내 거래일마다 그 전날까지의 해외 등락으로 신호를 다시 계산하고, 그날 국내 업종 ETF 등락(전일 종가 대비)과 방향을 비교.
  신호가 규칙 계산이라 과거 시세만으로 똑같이 되풀이할 수 있음 (기록이 쌓이길 기다릴 필요 없음).
- 조정: 기본은 ±1%에서 우호/부담. 이 기준의 적중률이 낮으면 ±2%로 올리고, 그래도 낮으면 '중립'으로만 표시.
  채점은 늘 ±1% 기준으로도 계속하므로, 다시 맞기 시작하면 저절로 돌아옴.
- 하루 한 번(국내 장 마감 뒤 첫 전체 수집) 다시 계산해 data/signals.json에 저장.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

import config
from picks import _candles
from sources import Quote, SourceStatus, ecos_candles

# 업종, [(해외 시세 이름, 부호)], 채점용 국내 ETF·지수
SECTOR_SIGNALS = [
    ("반도체", [("반도체(SOX)", 1)], ["091160.KS"]),
    ("2차전지·전기차", [("2차전지(LIT)", 1)], ["305720.KS"]),
    ("바이오", [("바이오(XBI)", 1)], ["244580.KS"]),
    ("인터넷·게임·SW", [("기술(XLK)", 1)], ["365000.KS", "157490.KS"]),
    ("방산", [("방산(ITA)", 1)], ["449450.KS"]),
    ("원전", [("원전·우라늄(URA)", 1)], ["434730.KS"]),
    ("로봇", [("로봇·AI(BOTZ)", 1)], ["445290.KS"]),
    ("은행·증권", [("금융(XLF)", 1)], ["091170.KS", "102970.KS"]),
    ("국내 증시 전반", [("MSCI 한국(EWY)", 1)], ["^KS11"]),
    ("수출주(자동차·조선)", [("원/달러", 1)], ["091180.KS", "466920.KS"]),
    ("정유·화학", [("WTI", 1), ("에너지(XLE)", 1)], ["117460.KS"]),
    ("항공·운송", [("WTI", -1)], ["140710.KS"]),
    ("전선·비철금속", [("구리", 1)], ["117680.KS", "487240.KS"]),
]
OUTLIER = {"구리": 6.0}    # 하루 이보다 크게 움직이면 시그널에서 뺌 (2026-12-31 미국 구리 관세로 미국 가격만 +10.9% → '전선 우호'로 잘못 읽음)
BASE, HIGH = 1.0, 2.0      # 우호/부담으로 부르는 기준 (%)
MIN_N = 20                 # 이만큼 신호가 나온 업종만 조정
OK_HIT = 55                # 적중률이 이보다 낮으면 기준을 올림 (동전 던지기 50)


def _pct(candles: list) -> dict[date, float]:
    return {b[0]: (b[2] / a[2] - 1) * 100 for a, b in zip(candles, candles[1:]) if a[2]}


def _mean(vals: list[float]) -> float:
    return sum(vals) / len(vals)


def grade(refs: list[dict[date, float]], signs: list[int], local: list[dict[date, float]]) -> list[tuple[date, float, float]]:
    """(국내 거래일, 해외 신호값, 국내 업종 등락). 해외는 그날보다 앞선 마지막 거래일, 직전 국내 거래일 이후 값만."""
    days = sorted(set.intersection(*(set(x) for x in local))) if local else []
    out = []
    for prev, d in zip(days, days[1:]):
        vals = []
        for r, sign in zip(refs, signs):
            last = max((x for x in r if x < d), default=None)
            if last is not None and last >= prev:
                vals.append(sign * r[last])
        if len(vals) == len(refs):
            out.append((d, _mean(vals), _mean([x[d] for x in local])))
    return out


def judge(rows: list[tuple[date, float, float]]) -> dict:
    """채점표와 조정 결과. thr=None이면 우호/부담을 부르지 않음."""
    def hit(thr):
        sel = [s * r > 0 for _, s, r in rows if abs(s) >= thr]
        return len(sel), round(sum(sel) / len(sel) * 100) if sel else None
    n1, h1 = hit(BASE)
    out = {"n": n1, "hit": h1, "thr": BASE}
    if n1 >= MIN_N and h1 < OK_HIT:
        n2, h2 = hit(HIGH)
        out["thr"] = HIGH if n2 >= MIN_N // 2 and h2 >= OK_HIT else None
    return out


def update(path: Path, now: datetime, quick: bool) -> tuple[dict, SourceStatus | None]:
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    stamp = now.date().isoformat() + ("b" if (now.hour, now.minute) >= (16, 0) else "a")
    if saved.get("stamp") == stamp or (quick and saved):
        return saved, None
    symbols = {name: sym for _, name, sym, _, _ in config.QUOTES}
    need = {symbols[n] for _, refs, _ in SECTOR_SIGNALS for n, _ in refs} | {s for _, _, loc in SECTOR_SIGNALS for s in loc}
    pct: dict[str, dict] = {}
    for s in sorted(need):
        try:
            c = ecos_candles(s[5:]) if s.startswith("ecos:") else _candles(s, "1y")
            if (now.hour, now.minute) < (16, 0):   # 장중 값으로 채점하지 않음
                c = [x for x in c if x[0] < now.date()]
            pct[s] = _pct(c)
        except Exception:
            pass
    sectors, behind = {}, False
    for name, refs, local in SECTOR_SIGNALS:
        if any(symbols[n] not in pct for n, _ in refs) or any(s not in pct for s in local):
            if name in saved.get("sectors", {}):
                sectors[name] = saved["sectors"][name]
            continue
        rows = grade([pct[symbols[n]] for n, _ in refs], [s for _, s in refs], [pct[s] for s in local])
        if rows:
            d, sig, ret = rows[-1]
            sectors[name] = {**judge(rows), "last": [d.isoformat(), round(sig, 2), round(ret, 2)]}
            old = saved.get("sectors", {}).get(name)
            if old and old["last"][0] > d.isoformat():   # 이미 채점한 날이 이번 응답에 없음 (12/31 00:10, 12/30 → 12/29) → 뒤로 가지 않게
                sectors[name], behind = old, True
    out = {"stamp": stamp if len(sectors) == len(SECTOR_SIGNALS) and not behind else "", "sectors": sectors}
    path.write_text(json.dumps(out, ensure_ascii=False, indent=0), encoding="utf-8")
    cut = sum(v["thr"] != BASE for v in sectors.values())
    return out, SourceStatus("업종 시그널 채점 (Yahoo 1년)", bool(sectors), len(sectors), f"기준을 올리거나 끈 업종 {cut}개")


def local_moves(graded: dict | None) -> tuple[str, dict[str, float]]:
    """채점에 쓴 마지막 국내 거래일의 업종 ETF 등락 (날짜, {업종: %}) — 브리핑이 미국 업종과 헷갈리지 않게 함께 줌."""
    secs = (graded or {}).get("sectors") or {}
    if not secs:
        return "", {}
    day = max(v["last"][0] for v in secs.values())
    return day, {k: v["last"][2] for k, v in secs.items() if v["last"][0] == day and k != "국내 증시 전반"}


def label(value: float, thr: float | None) -> str:
    return "중립" if thr is None or abs(value) < thr else "우호" if value > 0 else "부담"


def today(quotes: list[Quote], graded: dict | None) -> list[tuple[str, str, str]]:
    """[(업종, 우호/부담/중립, 근거)] — 지금 해외 시세 + 채점으로 정한 기준."""
    qm = {q.name: q for q in quotes if q.price is not None and q.pct is not None}
    out = []
    for sector, refs, _ in SECTOR_SIGNALS:
        got = [(n, s, qm[n].pct) for n, s in refs if n in qm]
        if not got:
            continue
        thr = ((graded or {}).get("sectors", {}).get(sector) or {"thr": BASE})["thr"]
        if any(abs(p) >= OUTLIER.get(n, 99) for n, _, p in got):
            out.append((sector, "중립", " · ".join(f"{n} {p:+.1f}%" for n, _, p in got) + " (이례적 급변, 판단 보류)"))
            continue
        out.append((sector, label(_mean([s * p for _, s, p in got]), thr), " · ".join(f"{n} {p:+.1f}%" for n, _, p in got)))
    return out
