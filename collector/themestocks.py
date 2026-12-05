"""테마-종목 사전: 실제 뉴스에서 같은 테마와 함께 거론된 종목을 쌓아 '관련 종목 후보'를 만듦.

- AI가 기억으로 지어내지 않도록, 수집한 기사 제목에서 테마와 종목이 같이 나온 횟수만 셈.
- 같은 사건은 한 번만 셈 (사건 id 기록). 오래된 언급은 하루 5%씩 가중치가 줄어듦.
- 처음에는 data/archive(날짜별 기록)로 채움.
- 종목명이 없는 테마 뉴스에 '관련 종목 후보(뉴스 동반 언급 기준)'를 붙임 → 모멘텀 탭에서 수혜 후보 확인.
"""

from __future__ import annotations

import json
from datetime import date, datetime
from pathlib import Path

from process import Story

DECAY = 0.95          # 하루마다 곱하는 감쇠
MIN_WEIGHT = 2.0      # 이 이상 쌓인 종목만 후보로
TOP_PER_THEME = 30
SEEN_DAYS = 14


def _decay(m: dict, last: str, today: date) -> None:
    days = (today - date.fromisoformat(last)).days if last else 0
    if days <= 0:
        return
    f = DECAY ** days
    for theme in list(m):
        for code in list(m[theme]):
            m[theme][code][1] = round(m[theme][code][1] * f, 3)
            if m[theme][code][1] < 0.3:
                del m[theme][code]


def _seed_from_archive(folder: Path, names_to_code: dict[str, str]) -> dict:
    m: dict = {}
    for f in sorted(folder.glob("*.json")):
        snap = json.loads(f.read_text(encoding="utf-8"))
        age = (date.today() - date.fromisoformat(snap["date"])).days
        w = DECAY ** max(age, 0)
        for r in snap.get("top", []):
            for t in r.get("themes", []):
                for name in r.get("stocks", [])[:3]:
                    code = names_to_code.get(name)
                    if code:
                        e = m.setdefault(t, {}).setdefault(code, [name, 0.0])
                        e[1] = round(e[1] + w, 3)
    return m


def update_map(path: Path, archive: Path, stories: list[Story], ids: dict[int, str],
               stock_list: list[dict], now: datetime) -> dict:
    names_to_code = {s["name"]: s["code"] for s in stock_list}
    if path.exists():
        data = json.loads(path.read_text(encoding="utf-8"))
    else:
        data = {"updated": now.date().isoformat(), "map": _seed_from_archive(archive, names_to_code), "seen": {}}
    m, seen = data["map"], data["seen"]
    _decay(m, data.get("updated", ""), now.date())

    for s in stories:
        sid = ids[id(s)]
        if not s.stock_related or not s.themes or not s.stocks or sid in seen:
            continue
        seen[sid] = now.date().isoformat()
        for t in s.themes:
            for name, code, _ in s.stocks[:3]:
                e = m.setdefault(t, {}).setdefault(code, [name, 0.0])
                e[1] = round(e[1] + 1, 3)
    for t in m:   # 테마별 상위만 보관
        m[t] = dict(sorted(m[t].items(), key=lambda kv: -kv[1][1])[:TOP_PER_THEME])
    cutoff = now.date().toordinal() - SEEN_DAYS
    data["seen"] = {k: v for k, v in seen.items() if date.fromisoformat(v).toordinal() >= cutoff}
    data["updated"] = now.date().isoformat()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    return m


def _spread(m: dict) -> dict[str, int]:
    """종목별로 몇 개 테마에 걸쳐 언급되는지 (여러 테마에 흩어진 대형주는 특정 테마 수혜주로 보기 어려움)."""
    out: dict[str, int] = {}
    for t in m:
        for code, (_, w) in m[t].items():
            if w >= 1:
                out[code] = out.get(code, 0) + 1
    return out


# 범위가 넓은 테마는 특정 종목을 '수혜 후보'로 고르는 게 의미가 없어 후보를 붙이지 않음
BROAD_THEMES = {"반도체", "AI", "2차전지", "자동차", "금융", "가상자산", "바이오", "게임", "엔터"}
MAX_SPREAD = 2        # 3개 이상 테마에 두루 나오는 종목(삼성전자 같은 대형주)은 '테마 수혜 후보'에서 제외


def _ranked(m: dict, theme: str, spread: dict[str, int]) -> list[tuple[str, str, float]]:
    rows = [(v[0], c, v[1] / max(1, spread.get(c, 1)) ** 0.7) for c, v in m.get(theme, {}).items()
            if v[1] >= MIN_WEIGHT and spread.get(c, 1) <= MAX_SPREAD]
    return sorted(rows, key=lambda r: -r[2])


def attach_related(stories: list[Story], m: dict, limit: int = 3) -> None:
    """종목명이 없는 테마 뉴스에 관련 종목 후보를 붙임 (동반 언급 가중치 ÷ 테마 분산도)."""
    spread = _spread(m)
    for s in stories:
        s.related_stocks = []
        if s.stocks or not s.themes:
            continue
        # 지정학·사회 이슈로만 분류된 기사(북한 통신사 행사, 유조선 피격 등)엔 종목 후보를 붙이지 않음
        if set(s.categories) <= {"geo", "issue"}:
            continue
        pool: dict[str, list] = {}
        for t in s.themes:
            if t in BROAD_THEMES:
                continue
            for name, code, score in _ranked(m, t, spread):
                e = pool.setdefault(code, [name, 0.0])
                e[1] += score
        s.related_stocks = [(v[0], c) for c, v in sorted(pool.items(), key=lambda kv: -kv[1][1])[:limit]]


def top_for_theme(m: dict, theme: str, n: int = 8) -> list[tuple[str, str, float]]:
    return _ranked(m, theme, _spread(m))[:n]
