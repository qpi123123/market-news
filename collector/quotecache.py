"""빠른 갱신 때 시세를 다시 받지 않고 직전 값을 씀.

뉴스는 장중 10~20분마다 새로 받지만 Yahoo는 자동 수집을 허용하지 않으므로 요청을 늘리지 않음 (전체 수집 때만, 그 사이에는 4시간까지 다시 씀).
오늘 브리핑이 아직 없으면 새로 받음 — 미국장이 끝났는지를 시세 시각으로 판단하기 때문.
"""

from __future__ import annotations

import json
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

from sources import Quote

MAX_AGE = timedelta(minutes=250)


def save(path: Path, now: datetime, quotes: list[Quote], moves: dict) -> None:
    rows = [{**asdict(q), "as_of": q.as_of.isoformat() if q.as_of else None} for q in quotes]
    path.write_text(json.dumps({"at": now.isoformat(), "quotes": rows, "moves": moves}, ensure_ascii=False), encoding="utf-8")


def load(path: Path, now: datetime, quick: bool, brief: dict | None) -> tuple[list[Quote], dict] | None:
    done = bool(brief) and brief.get("date") == now.date().isoformat() and not brief.get("pre")
    if not (quick and done and path.exists()):
        return None
    d = json.loads(path.read_text(encoding="utf-8"))
    if not timedelta(0) <= now - datetime.fromisoformat(d["at"]) < MAX_AGE:
        return None
    return [Quote(**{**r, "as_of": datetime.fromisoformat(r["as_of"]) if r["as_of"] else None}) for r in d["quotes"]], d["moves"]
