"""복기 기록으로 촉매 점수를 스스로 조정.

- 결과가 나온 기록이 MIN_DAYS 거래일 미만이면 아무것도 바꾸지 않음 (기록만 쌓음).
- 촉매마다 '첫 종가 지수 대비 초과수익'을 대조군(무작위 종목) 평균과 비교해, 꾸준히 나으면 점수를 올리고 못하면 내림.
- 우연에 맞추지 않기 위한 조건 (모두 만족해야 조정):
  · 기록 MIN_N건 이상, 서로 다른 매수일 MIN_CAT_DAYS일 이상
  · 같은 날 종목은 함께 움직이므로 하루를 1개 표본으로 묶어 평균이 표준오차의 2.7배를 넘음 (우연일 확률을 낮춤)
  · 기간을 반으로 나눴을 때 앞·뒤 모두 같은 방향
- 촉매뿐 아니라 뽑힐 때의 조건(보도 속도·AI 점수·언론사 수·테마 급증·공시·재탕)도 같은 기준으로 조정.
- 조정 폭은 표본이 적을수록 작고, 최대 0.5~1.5배. 아주 빼지는 않아서 다시 좋아지면 회복됨.
- 저장하는 상태 없이 매번 기록(data/picks)에서 다시 계산 → 기록이 바뀌면 배수도 따라 바뀌고, 같은 기록이면 항상 같은 값.
"""

from __future__ import annotations

from pathlib import Path
from statistics import mean, stdev

from picks import load_records

MIN_DAYS = 20        # 이만큼 거래일이 쌓이기 전에는 조정 안 함
MIN_N = 15
MIN_CAT_DAYS = 8
MIN_CONTROL = 60
WINDOW = 120         # 최근 기록 파일 수 (오래된 장세는 잊음)
CLIP = 15.0          # 상한가 한 번이 평균을 좌우하지 않게 자름 (%p)
SCALE = 4.0          # 대조군보다 4%p 나으면 최대 폭
MAX_STEP = 0.5


def _by_day(rows: list[dict]) -> list[tuple[str, float]]:
    """매수일별 평균 초과수익 (날짜순)."""
    days: dict[str, list[float]] = {}
    for r in rows:
        days.setdefault(r["entry_day"], []).append(max(-CLIP, min(CLIP, r["ret1"] - r["ret1_bench"])))
    return [(d, mean(v)) for d, v in sorted(days.items())]


def tune(folder: Path) -> dict:
    """{"days", "need", "active", "weights": {촉매: 배수}, "edge": 대조군과의 차이}"""
    rows, ctrl = load_records(folder, WINDOW)
    rows = [r for r in rows if "ret1" in r and "ret1_bench" in r]
    ctrl = [r for r in ctrl if "ret1" in r and "ret1_bench" in r]
    days = len({r["entry_day"] for r in rows})
    out = {"days": days, "need": MIN_DAYS, "active": days >= MIN_DAYS and len(ctrl) >= MIN_CONTROL, "weights": {}}
    # 같은 날끼리 비교한 점수 상위 종목 − 무작위 종목 (첫 종가, 지수 대비). 하루를 1개 표본으로 봄
    a, b = dict(_by_day(rows)), dict(_by_day(ctrl))
    gaps = [a[d] - b[d] for d in a.keys() & b.keys()]
    if len(gaps) >= MIN_CAT_DAYS:
        out["edge"] = {"diff": round(mean(gaps), 2) + 0.0, "se": round(stdev(gaps) / len(gaps) ** 0.5, 2), "n": len(gaps)}
    if not out["active"]:
        return out
    base = mean(v for _, v in _by_day(ctrl))
    groups: dict[str, list[dict]] = {}
    for r in rows:
        for c in (r.get("catalysts") or []) + (r.get("flags") or []):   # 촉매 + 뽑힐 때의 조건
            groups.setdefault(c, []).append(r)
    for cat, rs in groups.items():
        diffs = [v - base for _, v in _by_day(rs)]
        if len(rs) < MIN_N or len(diffs) < MIN_CAT_DAYS:
            continue
        m, half = mean(diffs), len(diffs) // 2
        if abs(m) < 2.7 * stdev(diffs) / len(diffs) ** 0.5:
            continue
        if mean(diffs[:half]) * m <= 0 or mean(diffs[half:]) * m <= 0:
            continue
        step = m * len(diffs) / (len(diffs) + 10) / SCALE      # 표본이 적을수록 1배 쪽으로
        w = round(1 + max(-MAX_STEP, min(MAX_STEP, step)), 2)
        if w != 1:
            out["weights"][cat] = w
    return out
