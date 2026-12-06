"""원문 선행 기록 (매매 복기용, 가볍게) — '지금 볼 것'에 뜬 해외 원문이 국내 기사보다 얼마나 먼저였는지 쌓음.

data/fx_lead.json: {사건 id: {d: 날짜, t: 한국어 제목, th: 테마, o: 매체, at: 원문 시각, lag: 국내 보도까지 분(미보도면 null)}}
같은 사건은 실행마다 갱신(나중에 국내 보도가 나오면 lag가 채워짐). 30일 보관.
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta
from pathlib import Path

KEEP_DAYS = 30


def update(path: Path, fx_stories: list, fx_ids: dict[int, str], key_min: float, now: datetime) -> None:
    log = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    for s in fx_stories:
        ai = s.ai or {}
        if s.score < key_min or not ai.get("ko") or now - s.first_published > timedelta(hours=12):
            continue
        dom = getattr(s, "dom", None)
        lag = int((dom[0] - s.first_published).total_seconds() // 60) if dom else None
        if lag is not None and lag < 10:
            # 국내와 거의 동시이거나 국내가 먼저(음수) → 선행 아님. 처음엔 '미보도'로 적혔다가
            # 나중에 더 이른 국내 기사가 찾아진 경우도 기록에서 지움 (예: −663분)
            log.pop(fx_ids[id(s)], None)
            continue
        sid = fx_ids[id(s)]
        prev = log.get(sid, {})
        log[sid] = {"d": s.first_published.date().isoformat(), "t": ai["ko"][:80], "th": ai.get("theme", ""),
                    "o": ", ".join(s.outlets[:2]), "at": s.first_published.isoformat(),
                    "lag": lag if lag is not None else prev.get("lag")}
    cutoff = (now - timedelta(days=KEEP_DAYS)).date().isoformat()
    log = {k: v for k, v in log.items() if v["d"] >= cutoff}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")


def summary(path: Path, now: datetime) -> dict:
    if not path.exists():
        return {}
    log = json.loads(path.read_text(encoding="utf-8"))
    week = (now - timedelta(days=7)).date().isoformat()
    recent = sorted([v for v in log.values() if v["d"] >= week and (v["lag"] is None or v["lag"] >= 10)],   # 예전 음수 기록 제외
                    key=lambda v: v["at"], reverse=True)
    lags = [v["lag"] for v in recent if v["lag"] is not None]
    themes: dict[str, int] = {}
    for v in recent:
        if v["th"]:
            themes[v["th"]] = themes.get(v["th"], 0) + 1
    return {"n": len(recent), "covered": len(lags), "median": sorted(lags)[len(lags) // 2] if lags else None,
            "never": len(recent) - len(lags), "themes": sorted(themes.items(), key=lambda kv: -kv[1])[:6],
            "rows": recent[:12]}
