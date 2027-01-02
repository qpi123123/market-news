"""뉴스 순위 자동 채점 — 나중에 크게 번진 뉴스를 초반에 위로 올렸나. 기록만 하고 순위는 바꾸지 않음.

- 정답: 처음 본 뒤 24시간 안에 GROWN곳 이상이 보도한 주식 관련 사건.
- 보도 수가 순위에 들어가므로, EARLY곳 이하일 때의 순위만 봄 (퍼진 뒤 1위가 된 것은 맞힌 것이 아님).
- 처음 봤을 때 이미 퍼져 있던 것은 '늦게 봄'으로 따로 셈 (순위가 아니라 수집 속도 문제).
- 한계: 1곳만 쓴 좋은 단독은 정답에 안 들어감. 여러 기사가 합쳐지는 큰 사건(s.big)은 뺌.
- 기준(3곳·8곳)은 2026-11-22~2027-01-02 기록으로 정함: 8곳 이상이 하루 약 18건.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

EARLY, GROWN, TOP = 3, 8, 10
JUDGE = timedelta(hours=24)
KEEP_DAYS = 120


def url_key(url: str) -> str:
    return hashlib.md5(url.encode()).hexdigest()[:8]


def _finish(t: dict, days: dict) -> None:
    d = days.setdefault(t["seen"][:10], {"early": 0, "top": 0, "top_grown": 0, "grown": 0, "hit": 0, "late": 0, "miss": []})
    grown = t["max"] >= GROWN
    if t["rank"] is None:
        d["late"] += grown
        return
    top = t["rank"] <= TOP
    d["early"] += 1
    d["top"] += top
    d["grown"] += grown
    d["hit"] += top and grown
    d["top_grown"] = d["hit"]
    if grown and not top:
        d["miss"] = sorted(d["miss"] + [{"t": t["t"], "rank": t["rank"], "n": t["max"]}], key=lambda m: -m["n"])[:5]


def update(path: Path, stories: list, now: datetime) -> dict:
    state = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    cold = state is None   # 처음 켠 때 이미 있던 사건은 언제 번졌는지 모르므로 채점하지 않음
    state = state or {"since": now.date().isoformat(), "tracks": [], "days": {}}
    tracks, days = state["tracks"], state["days"]
    by_url = {u: t for t in tracks for u in t["u"]}
    ranked = sorted((s for s in stories if s.stock_related), key=lambda s: -s.score)
    for rank, s in enumerate(ranked, 1):
        if s.big:
            continue
        urls = {url_key(a.url) for a in s.articles}
        found = list({id(by_url[u]): by_url[u] for u in urls if u in by_url}.values())
        n = len(s.outlets)
        if found:
            t = min(found, key=lambda t: t["seen"])
            for other in found:   # 따로 보던 사건이 하나로 묶임 → 하나로 셈
                if other is not t and not other.get("done") and not t.get("done"):
                    ranks = [r for r in (t["rank"], other["rank"]) if r is not None]
                    t["rank"] = min(ranks) if ranks else None
                    t["max"] = max(t["max"], other["max"])
                    t["u"] = sorted({*t["u"], *other["u"]})
                    other["gone"] = True
        else:
            t = {"t": s.lead.title, "seen": now.isoformat(timespec="minutes"), "rank": None, "max": 0, "u": []}
            if cold:
                t["done"] = True
            tracks.append(t)
            if n <= EARLY:
                t["rank"] = rank
        t["last"] = now.isoformat(timespec="minutes")
        t["u"] = sorted({*t["u"], *urls})
        by_url.update(dict.fromkeys(t["u"], t))
        if not t.get("done") and now - datetime.fromisoformat(t["seen"]) <= JUDGE:
            t["max"] = max(t["max"], n)
            if n <= EARLY and t["rank"] is not None:
                t["rank"] = min(t["rank"], rank)
    for t in tracks:
        if not t.get("done") and not t.get("gone") and now - datetime.fromisoformat(t["seen"]) > JUDGE:
            _finish(t, days)
            t["done"] = True
    # 채점이 끝난 것은 목록에서 사라진 뒤에 지움 (남아 있는 동안 새 사건으로 다시 세지 않게)
    state["tracks"] = [t for t in tracks if not t.get("gone")
                       and not (t.get("done") and now - datetime.fromisoformat(t["last"]) > timedelta(hours=12))]
    state["days"] = dict(sorted(days.items())[-KEEP_DAYS:])
    path.write_text(json.dumps(state, ensure_ascii=False, indent=0), encoding="utf-8")
    return summary(state)


def summary(state: dict, last: int = 14) -> dict:
    rows = list(state["days"].items())[-last:]
    total = {k: sum(d[k] for _, d in rows) for k in ("early", "top", "top_grown", "grown", "hit", "late")}
    return {**total, "since": rows[0][0] if rows else state["since"], "days": len(rows)}
