"""결과 페이지(HTML 1장) 생성 — ver.3

화면 구성
- 상단 바(고정): 시장 지표 · 보기(주식 관련 / 국내 전체 / 해외 / 관심) · 검색 · 테마 · 정렬 · NEW · 관심종목
- 시장 지표: 버튼을 누를 때만 펼침
- 국내: 한 줄에 한 건. 기본 중요도순, 최신순이면 장 전·장중·장 마감 후 구분선
- 해외: 중요도 상위 20건만 카드로 (제목 + 기사 앞부분)
- 오른쪽 패널: 요약 → 종목·AI 추정 → 같은 사건 보도 → 원문
- 읽음·NEW·관심종목: 서버 없이 브라우저 localStorage에만 저장
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta
from html import escape

import config
import keywords as kw
import signals
from bigevents import about
from foreign import KEY_MIN
from themestocks import top_for_theme
from process import OLD_NEWS_DAYS, Story
from stocks import DISPLAY
from sources import Quote, SourceStatus

STAR_N = 15
MOM_MIN = 8.0     # 이 점수 이상이면 '모멘텀' 보기에 나옴
WEEKDAYS = "월화수목금토일"


# ---------------------------------------------------------------------------
# 포맷 도우미
# ---------------------------------------------------------------------------
def md(dt: datetime) -> str:
    return f"{dt.month}/{dt.day}"


def fmt_number(value: float) -> str:
    if abs(value) >= 10000:
        return f"{value:,.0f}"
    return f"{value:,.2f}" if abs(value) >= 10 else f"{value:,.3f}"


def safe_url(url: str) -> str:
    return url if url.startswith(("http://", "https://")) else ""


def story_id(s: Story) -> str:
    # 큰 사건은 대표 제목이 바뀌어도 같은 id (읽음 표시·요약 저장 기준)
    return hashlib.md5((s.big["id"] if s.big else s.lead.url).encode()).hexdigest()[:10]


def short_time(dt: datetime, now: datetime, stacked: bool = True) -> str:
    """오늘 기사는 '14:24', 그 전 기사는 날짜+시각 '12/5 17:50' (목록 칸에서는 날짜를 위에 작게 두 줄로)."""
    if (now.date() - dt.date()).days <= 0:
        return f"<small>오늘</small>{dt:%H:%M}" if stacked else f"{dt:%H:%M}"
    return f"<small>{dt.month}/{dt.day}</small>{dt:%H:%M}" if stacked else f"{dt.month}/{dt.day} {dt:%H:%M}"


def session_of(dt: datetime) -> tuple[str, str]:
    """(정렬 키, 구분선 이름). 국내 장 시간 기준."""
    day = f"{md(dt)}({WEEKDAYS[dt.weekday()]})"
    if dt.weekday() >= 5:
        return f"{dt:%Y%m%d}0", f"{day} 주말"
    minutes = dt.hour * 60 + dt.minute
    if minutes < 9 * 60:
        return f"{dt:%Y%m%d}1", f"{day} 장 전 · 미국장 시간대 포함"
    if minutes < 15 * 60 + 30:
        return f"{dt:%Y%m%d}2", f"{day} 장중"
    return f"{dt:%Y%m%d}3", f"{day} 장 마감 후"


def change_html(q: Quote) -> str:
    if q.pct is None:
        return ""
    d = "up" if q.change > 0 else "down" if q.change < 0 else ""
    arrow = {"up": "▲", "down": "▼"}.get(d, "")
    value = f"{abs(q.change):.2f}%p" if q.unit == "%" else f"{abs(q.pct):.2f}%"
    return f'<i class="{d}">{arrow} {value}</i>'


# ---------------------------------------------------------------------------
# 시장 지표 (접힘)
# ---------------------------------------------------------------------------
def render_flow_link() -> str:
    """투자자별 매매동향: 무료 공식 API가 없어 직접 수집하지 않고 한국거래소 공식 화면으로 연결."""
    return ('<div class="mcard mflow"><h3>투자자별 매매동향</h3>'
            '<a class="fl-link" href="https://data.krx.co.kr/" target="_blank" rel="noopener">'
            '한국거래소 정보데이터시스템에서 보기 ↗</a>'
            '<p class="note">주식 → 거래실적 → 투자자별 거래실적</p></div>')


HIDDEN_GROUPS = {"미국 업종"}   # 지표판에선 뺌 (브리핑 '업종 시그널' 계산에는 그대로 씀)


def render_market(quotes: list[Quote], now: datetime) -> str:
    groups: dict[str, list[Quote]] = {}
    for q in quotes:
        if q.group in HIDDEN_GROUPS:
            continue
        groups.setdefault(q.group, []).append(q)
    cards = []
    for group, items in groups.items():
        rows = []
        for q in items:
            if q.price is None:
                rows.append(f'<div class="mq missing"><span>{escape(q.name)}</span><span class="mv">확인 못 함</span></div>')
                continue
            as_of = "" if not q.as_of else (f"{q.as_of:%H:%M}" if q.as_of.date() == now.date() else md(q.as_of))
            cls = "mq" + (" big" if "big" in q.flags else "") + (" stale" if "stale" in q.flags else "")
            rows.append(f'<div class="{cls}"><span>{escape(q.name)}</span><b class="mv">{fmt_number(q.price)}</b>'
                        f'{change_html(q)}<small>{as_of}</small></div>')
        cards.append(f'<div class="mcard"><h3>{escape(group)}</h3>{"".join(rows)}</div>')
    cards.insert(1, render_flow_link())   # '국내' 지수 바로 다음
    return (f'<section id="market" hidden><div class="mgrid">{"".join(cards)}</div>'
            f'<p class="note">직전 종가 대비, 비트코인은 24시간 전 대비 · '
            f'흐린 값은 오래된 값 · Yahoo Finance, 한국은행</p></section>')


def market_button(quotes: list[Quote]) -> str:
    kospi = next((q for q in quotes if q.name == "코스피" and q.price), None)
    head = f'<span class="mk-l">코스피</span><b>{fmt_number(kospi.price)}</b>{change_html(kospi)}' if kospi else "시장 지표"
    n_big = sum("big" in q.flags for q in quotes)
    badge = f'<span class="bigc">큰 변동 {n_big}</span>' if n_big else ""
    return f'<span class="caret">▾</span>{head}{badge}'


# ---------------------------------------------------------------------------
# 국내 한 줄 / 해외 카드
# ---------------------------------------------------------------------------
def common_attrs(s: Story, sid: str) -> str:
    # 검색어: 대표 제목은 화면 글자에서 읽으므로 빼고, 같은 사건의 다른 제목 3개·언론사·종목·테마만 (페이지 용량 절감)
    others = list(dict.fromkeys(a.title for a in s.articles[1:6] if a.title != s.lead.title))[:3]
    if s.big:   # 한 줄로 합쳐진 세부 소식도 검색에 걸리게
        others = [x.lead.title for _, subs in s.big["subs"] for x in subs]
    search = escape(" ".join([*others, *s.outlets, *(st[0] for st in s.stocks), *s.themes]).lower())
    return (f'data-id="{sid}" data-cats="{" ".join(s.categories)}" data-themes="{escape(" ".join(s.themes))}" '
            f'data-stocks="{escape("|".join(st[0] for st in s.stocks))}" '
            f'data-time="{s.first_published.timestamp():.0f}" data-search="{search}"')


def chip_basis(m: dict) -> str:
    """칩에 쓰는 짧은 기준: '12/4 종가' 또는 '장중'."""
    b = m.get("basis") or m.get("at", "")
    return "장중" if b.startswith("장중") else b


def stock_chip(name: str, code: str, moves: dict, warn: str = "") -> str:
    """종목 칩: '삼성전자 12/4 종가 −6.1%'. warn(제목과 시세가 반대)이면 등락률을 숨기고 '확인'."""
    m = moves.get(code)
    if not m or m.get("pct") is None:
        return f'<span class="sk">{escape(name)}</span>'
    if warn:
        return (f'<span class="sk warn" title="시세 확인 필요 · {escape(warn)} — 기사 날짜·원문 확인 (등락률 숨김)">'
                f'<span class="skn">{escape(name)}</span><b class="skw">확인</b></span>')
    pct = m["pct"]
    cls = "up" if pct > 0 else "down" if pct < 0 else ""
    full = m.get("basis") or m.get("at", "")
    return (f'<span class="sk" title="{escape(name)} · {escape(full)} 기준 등락률 (Yahoo 지연 시세)"><span class="skn">{escape(name)}</span>'
            f' <small class="skd">{escape(chip_basis(m))}</small><i class="{cls}">{pct:+.1f}%</i></span>')


SUB_MAX = 3   # 큰 사건 세부 소식: 갈래마다 보여줄 제목 수 (보도 많은 순)


def render_subs(s: Story) -> str:
    """큰 사건 아래 접어 둔 세부 소식."""
    if not s.big:
        return ""
    groups = []
    for name, subs in s.big["subs"]:
        items = []
        for x in subs[:SUB_MAX]:
            src = next((a for a in x.articles if a.via != "구글"), x.lead)
            items.append(f'<li><a href="{escape(safe_url(src.url))}" target="_blank" rel="noopener">{escape(x.lead.title)}</a><em>{len(x.outlets)}곳</em></li>')
        groups.append(f'<section><h4>{escape(name)}<small>{len(subs)}건</small></h4><ul>{"".join(items)}</ul></section>')
    total = sum(len(subs) for _, subs in s.big["subs"])
    return f'<details class="subs"><summary>세부 소식 {total}건</summary><div class="sgs">{"".join(groups)}</div></details>'


def why_line(lead: str, bullets: list | None) -> str:
    """핵심 10 제목 아래 한 줄: 기사 첫 문장 → 없으면 AI 요약 첫 문장 (원문에 없는 숫자·날짜가 있는 문장은 건너뜀)."""
    first = re.split(r"(?<=[다요음함]\.)\s", lead.strip(), maxsplit=1)[0]
    if re.search(r"[다요음함]\.$", first) and 20 <= len(first) <= 220:
        return first
    return next((b for b, unsure in bullets or [] if not unsure), "")


def other_title(s: Story) -> str:
    """기사 본문도 요약도 없을 때: 같은 사건의 다른 제목 중 새 낱말이 가장 많은 것 ('중앙일보: …')."""
    base = s.lead.title
    best, most = "", 2   # 새 낱말이 3개는 돼야 보여줄 값어치가 있음
    for a in s.articles[1:]:
        if len(a.title) > 80 or a.title.startswith("["):
            continue
        fresh = {w[:2] for w in re.findall(r"[가-힣A-Za-z0-9%]{2,}", a.title)} - {w[:2] for w in re.findall(r"[가-힣A-Za-z0-9%]{2,}", base)}
        if len(fresh) > most:
            best, most = f"{a.outlet}: {a.title}", len(fresh)
    return best


def render_row(s: Story, sid: str, now: datetime, starred: bool, moves: dict | None = None, why: str = "") -> str:
    bucket_key, bucket_label = session_of(s.first_published)
    mm = getattr(s, "mom_mismatch", "")
    stocks = stock_chip(s.stocks[0][0], s.stocks[0][1], moves or {}, mm) if s.stocks else ""   # 한 줄엔 대표 종목 1개
    if not s.stocks and s.related_stocks:   # 종목명 없는 테마 뉴스: 관련 종목 후보 (점선 칩)
        n, c = s.related_stocks[0]
        stocks = stock_chip(n, c, moves or {}).replace('class="sk"', 'class="sk cand" data-cand="후보"', 1)
    catalyst = next((r[4:].split(",")[0] for r in s.mom_reasons if r.startswith("촉매: ")), "")
    cat_tag = f'<span class="cat">{escape(catalyst)}</span>' if catalyst and s.momentum >= MOM_MIN else ""
    old = s.days_old >= OLD_NEWS_DAYS
    classes = ("row" + (" top" if starred else "") + (" old" if old else "")
               + (" rel" if s.stock_related else "") + (" world" if s.is_world else "") + (" un" if s.unclassified else "")
               + (" mom" if s.momentum >= MOM_MIN else ""))
    return (
        f'<div class="{classes}" {common_attrs(s, sid)} data-score="{s.score:.1f}" data-buzz="{s.buzz:.1f}" data-mom="{s.momentum:.1f}" '
        f'data-bucket="{bucket_key}" data-label="{escape(bucket_label)}">'
        f'<span class="tm{" ago" if (now.date() - s.first_published.date()).days > 0 else ""}" title="첫 보도 {md(s.first_published)} {s.first_published:%H:%M}">{short_time(s.first_published, now)}</span>'
        f'<span class="st">{"★" if starred else ""}</span>'
        f'{f"<span class=mscore style=--h:{min(1, max(0, (s.momentum - 8) / 12)):.2f}>{s.momentum:.0f}</span>" if s.momentum >= MOM_MIN else ""}'
        f'<span class="ti">{escape(s.lead.title)}</span>'
        f'{f"<span class=why>{escape(why)}</span>" if why else ""}'
        # 칸 고정: [종목·등락률] [촉매] [보도 수] — 값이 없어도 칸을 비워 두어 위아래 줄이 맞게
        f'<span class="meta"><span class="m-stock">{stocks}</span><span class="m-cat">{cat_tag}</span>'
        f'<span class="n">{len(s.outlets)}곳</span></span>{render_subs(s)}</div>'
    )


def render_world_card(s: Story, sid: str, now: datetime, rank: int) -> str:
    cat = s.world_cats[0] if s.world_cats else "국제"
    lead = s.lead_text or s.summary
    lead_html = f'<p class="wl">{escape(lead)}</p>' if lead else ""
    return (
        f'<article class="wcard" {common_attrs(s, sid)} data-score="{s.world_score:.1f}">'
        f'<div class="wtop"><span class="wrank">{rank}</span><span class="wcat c-{escape(cat)}">{escape(cat)}</span>'
        f'<span class="wmeta">{short_time(s.first_published, now, stacked=False)} · {len(s.outlets)}곳</span></div>'
        f'<h3>{escape(s.lead.title)}</h3>{lead_html}</article>'
    )


def _fx_lag(s: Story) -> int | None:
    """국내 첫 보도가 원문보다 몇 분 늦었는지. 국내 미보도면 None."""
    dom = getattr(s, "dom", None)
    return None if not dom else int((dom[0] - s.first_published).total_seconds() // 60)


def _lag_text(minutes: int) -> str:
    return f"{minutes // 60}시간 {minutes % 60}분" if minutes >= 120 else f"{minutes}분"


def render_fx_row(s: Story, sid: str, now: datetime, fold: bool = False) -> str:
    """해외 원문 한 줄: 시각 · 매체 · 번역 제목 · 국내 대비 · 테마 · 보도 수."""
    ai = s.ai or {}
    theme = ai.get("theme", "")
    key = s.score >= KEY_MIN
    lag = _fx_lag(s)
    if getattr(s, "dom", None) is None:
        badge = '<span class="lag new" title="국내 언론에서 아직 같은 내용을 찾지 못함">국내 미보도</span>'
    elif lag >= 10:
        badge = f'<span class="lag fast" title="국내 첫 보도보다 {_lag_text(lag)} 먼저 나옴">국내보다 {_lag_text(lag) if lag < 120 else str(lag // 60) + "시간"}↑</span>'
    else:
        badge = '<span class="lag done" title="국내에서도 비슷한 시각에(또는 먼저) 보도됨"></span>'
    search = escape(" ".join([ai.get("ko", ""), s.lead.title, ai.get("sum", ""), *s.outlets, theme]).lower())
    return (
        f'<div class="row frow{" top" if key else ""}" data-id="{sid}" data-time="{s.first_published.timestamp():.0f}" '
        f'data-imp="{ai.get("imp", 0)}"{" data-fold=1 hidden" if fold else ""} data-search="{search}">'
        f'<span class="tm" title="첫 보도 {md(s.first_published)} {s.first_published:%H:%M} (KST)">{short_time(s.first_published, now)}</span>'
        f'<span class="src">{escape(s.lead.outlet)}</span>'
        f'<span class="ti" title="{escape(s.lead.title)}">{escape(ai.get("ko") or s.lead.title)}</span>'
        f'<span class="meta"><span class="m-stock">{f"<span class=sk>{escape(theme)}</span>" if theme else ""}</span>'
        f'<span class="m-cat">{badge}</span>'
        f'<span class="n">{f"{len(s.outlets)}곳" if len(s.outlets) > 1 else ""}</span></span></div>'
    )


FX_BIG_KEEP = 3   # 해외 원문: 같은 큰 사건은 이만큼만 펼쳐 두고 나머지는 접음


def render_fx_list(fx: list[Story], ids: dict[int, str], now: datetime, big: list[str] | None = None) -> tuple[str, int]:
    """'지금 볼 것'(핵심 · 최근 12시간 · 국내보다 빠르거나 미보도) + 전체(최신순). 반환: (HTML, 지금 볼 것 수)"""
    def fresh_edge(s):
        lag = _fx_lag(s)
        return (now - s.first_published).total_seconds() < 12 * 3600 and (lag is None or lag >= 10)
    hot = sorted([s for s in fx if s.score >= KEY_MIN and fresh_edge(s)], key=lambda s: -s.score)[:8]
    taken = {id(s) for s in hot}
    rest = sorted([s for s in fx if id(s) not in taken], key=lambda s: -s.first_published.timestamp())
    out = []
    if hot:
        out.append('<div class="fx-h">지금 볼 것<small>국내보다 빠르거나 국내 미보도 · 12시간 이내</small></div>')
        out += [render_fx_row(s, ids[id(s)], now) for s in hot]
    folded, names = set(), []
    for key in big or []:
        same = sorted([s for s in rest if id(s) not in folded and about(key, (s.ai or {}).get("ko") or "")], key=lambda s: -s.score)
        if len(same) >= FX_BIG_KEEP + 2:
            folded |= {id(s) for s in same[FX_BIG_KEEP:]}
            names.append(key.split(":", 1)[-1])
    more = f'<button type="button" id="fxfold" aria-expanded="false">{escape("·".join(names))} 소식 {len(folded)}건 더</button>' if folded else ""
    out.append(f'<div class="fx-h">전체<small>최신순</small>{more}</div>')
    out += [render_fx_row(s, ids[id(s)], now, id(s) in folded) for s in rest]
    return "".join(out), len(hot)


def fx_panel_data(s: Story, theme_map: dict | None = None, dom_id: str | None = None) -> dict:
    ai = s.ai or {}
    direct = next((a for a in s.articles if a.via != "구글"), None)
    src = direct or s.lead
    dom = getattr(s, "dom", None)
    return {
        "fx": 1, "title": ai.get("ko") or s.lead.title, "title_en": s.lead.title, "sum": ai.get("sum", ""),
        "lead_en": (s.lead_text or s.summary or "")[:300],
        "first": f"{md(s.first_published)} {s.first_published:%H:%M}", "outlets": s.outlets,
        "theme": ai.get("theme", ""), "imp": ai.get("imp", 0), "rel": ai.get("rel", False),
        "score": s.score, "key": s.score >= KEY_MIN, "why": ai.get("why", ""),
        "bullets": getattr(s, "fx_sum", []) or [], "dom_id": dom_id,
        "cands": [[n, c] for n, c, _ in top_for_theme(theme_map, ai["theme"], 5)] if theme_map and ai.get("theme") in theme_map else [],
        "dom": [f"{md(dom[0])} {dom[0]:%H:%M}", dom[1], dom[2], _fx_lag(s)] if dom else None,
        "url": safe_url(src.url), "outlet": src.outlet, "via_google": direct is None,
        "arts": [[a.outlet, f"{md(a.published)} {a.published:%H:%M}", a.title, safe_url(a.url)] for a in s.articles[:12]],
        "more": max(0, len(s.articles) - 12),
    }


SORT_TIP = "영향순 = 보도 무게(언론사마다 통신사 1.5·경제지 1.2·기타 1.0·업계지 0.8, 최대 12) + 시장 범위(지수 단어·시장 분야·테마) + 종목 크기(대형주 3·코스피 1.5·코스닥 1) + AI 판단 + 신선도 − 감점(오래된 재료·이슈성 기사). 기사를 열면 점수 내역이 보임"


ARTS_MAX = 8     # 패널 '같은 사건 보도' 목록 최대
LEAD_MAX = 320   # 패널 기사 앞부분 최대 글자 (상세 파일 용량)


def panel_data(s: Story) -> dict:
    # 원문 링크: 구글 경유 주소보다 언론사 직접 주소를 우선
    direct = next((a for a in s.articles if a.via != "구글"), None)
    source = direct or s.lead
    ai = s.ai or {}
    # 같은 사건 보도 목록: 같은 언론사·같은 제목(구글 경유와 직접 주소 중복)은 직접 주소 하나만, 최대 ARTS_MAX건
    arts: dict[tuple[str, str], object] = {}
    for a in s.articles:
        k = (a.outlet, a.title)
        if k not in arts or (arts[k].via == "구글" and a.via != "구글"):
            arts[k] = a
    uniq = list(arts.values())
    return {
        "title": s.lead.title,
        "first": f"{md(s.first_published)} {s.first_published:%H:%M}",
        "old": s.days_old if s.days_old >= OLD_NEWS_DAYS else 0,
        "outlets": s.outlets,
        "tags": ([c for c in s.world_cats] if s.is_world else [])
                + [kw.CATEGORIES[c][0] for c in s.categories if c != "issue"] + s.themes,
        "related": s.stock_related,
        "score": round(s.score, 1), "parts": {k: v for k, v in s.score_parts.items() if v},
        "stocks": [[n, c] for n, c, _ in s.stocks],
        "lead": (s.lead_text or s.summary)[:LEAD_MAX],
        "url": safe_url(source.url),
        "outlet": source.outlet,
        "via_google": direct is None,
        "arts": [[a.outlet, f"{md(a.published)} {a.published:%H:%M}", a.title, safe_url(a.url)]
                 for a in uniq[:ARTS_MAX]] if len(uniq) > 1 else [],   # 1건이면 제목·주소와 같아서 뺌
        "more": max(0, len(uniq) - ARTS_MAX),
    }


# ---------------------------------------------------------------------------
# 테마 흐름 (날짜별 기록 기반)
# ---------------------------------------------------------------------------
# 순차 파랑 (dataviz 기준 팔레트 blue 100→600). 0건은 빈 칸.
HEAT = ["#eeeef0", "#e0e0e3", "#d0d0d4", "#bcbcc2", "#a3a3aa", "#6a6a71", "#47474d", "#29292d"]   # 무채색 (빨강·파랑은 등락에만)


def render_disclosures(disclosures: list[dict], moves: dict) -> str:
    """모멘텀 보기 맨 위: 오늘 주요 공시 (OpenDART)."""
    if not disclosures:
        return ""
    good = [d for d in disclosures if d["sign"] > 0][:10]
    bad = [d for d in disclosures if d["sign"] < 0][:6]
    other = [d for d in disclosures if d["sign"] == 0][:6]

    def li(d):
        m = moves.get(d["code"])
        pct = ""
        if m and m.get("pct") is not None:
            cls = "up" if m["pct"] > 0 else "down" if m["pct"] < 0 else ""
            pct = f'<i class="{cls}">{m["pct"]:+.1f}%</i>'
        sign = {1: "pos", -1: "neg", 0: "neu"}[d["sign"]]
        amt = f'<span class="amt">{escape(d["amt"])}</span>' if d.get("amt") else ""
        return (f'<li><span class="dt {sign}">{escape(d["type"])}</span><b>{escape(d["name"])}</b>{pct}{amt}'
                f'<a href="{escape(safe_url(d["url"]))}" target="_blank" rel="noopener">{escape(d["title"])}</a>'
                f'<small>{d["date"][4:6]}/{d["date"][6:]} · {escape(d["market"])}</small></li>')
    cols = "".join(f'<div><h3>{t}</h3><ul>{"".join(li(d) for d in ds)}</ul></div>'
                   for t, ds in (("호재성", good), ("주의", bad), ("기타 주요", other)) if ds)
    return (f'<section id="disc" class="disc" hidden><h2>오늘 주요 공시 <small>OpenDART · 어제 장 마감 후~오늘 · '
            f'등락률은 직전 거래일 대비 지연 시세</small></h2><div class="disc-cols">{cols}</div></section>')


def render_earlier(e: dict | None) -> str:
    """모멘텀 탭 아래: 24시간이 지났지만 다음 장까지 남아 있는 재료 (휴장일·월요일 아침)."""
    if not e or not e.get("rows"):
        return ""
    day = datetime.strptime(e["date"], "%Y-%m-%d")
    li = "".join(f'<li><span class="sk">{escape(r["name"])}</span><a href="{escape(safe_url(r["url"]))}" target="_blank" rel="noopener">{escape(r["title"])}</a>'
                 f'<small>{r["first"]:%m/%d %H:%M} · {escape(" · ".join(r["cats"]))}</small></li>' for r in e["rows"])
    return f'<section id="earlier" hidden><div class="div">앞서 나온 재료 · {day.month}/{day.day} 장 전</div><ul class="erl">{li}</ul></section>'


def _since_li(rows: list) -> str:
    return "".join(f'<li><a href="{escape(safe_url(r["url"]))}" target="_blank" rel="noopener">{escape(r["title"])}</a>'
                   f'<small>{escape(r["first"])} · {r["outlets"]}곳</small></li>' for r in rows)


def render_since(rows: list | None) -> str:
    """주식 관련 목록 위: 장이 쉬는 동안의 큰 뉴스 중 24시간이 지나 목록에서 빠진 것 (접어 둠)."""
    if not rows:
        return ""
    return (f'<details id="since"><summary>장이 쉬는 동안 주요 뉴스 {len(rows)}건</summary><ul class="erl">{_since_li(rows)}</ul></details>')


def render_warns(warns: list | None) -> str:
    """수집 이상이 있을 때만 보이는 표시 (health.py)."""
    return "".join(f'<b class="warn" title="{escape(w)}">{escape(w.split(":")[0])}</b>' for w in warns or [])


def trading_days(now: datetime) -> str:
    """오늘부터 열흘 안의 거래일 — 갱신이 멈췄는지 화면에서 따질 때 씀 (휴장일에는 경고하지 않게)."""
    from briefing import is_trading_day
    days = [now.date() + timedelta(days=i) for i in range(10)]
    return " ".join(d.isoformat() for d in days if is_trading_day(d))


def render_hot(groups: list | None) -> str:
    """모멘텀 탭 아래: 최근 3거래일 급등 기사가 나온 테마."""
    if not groups:
        return ""
    li = "".join(
        f'<li><span class="sk">{escape(g["theme"])}</span><div>'
        + "".join(f'<a href="{escape(safe_url(u))}" target="_blank" rel="noopener">{escape(t)}</a>' for t, u in g["links"])
        + f'</div><small>{g["day"][5:].replace("-", "/")} · {escape(" · ".join(g["names"][:5]))}</small></li>' for g in groups)
    return f'<section id="hot" hidden><div class="div">오르는 테마 · 최근 3거래일 급등 기사</div><ul class="erl">{li}</ul></section>'


# 브리핑 숫자판 (증권사 모닝 브리핑의 'Market' 칸) — 수집한 시세 그대로, AI 거치지 않음
BRIEF_BOARD = [
    ("미국 증시", ["다우", "S&P500", "나스닥", "반도체(SOX)", "VIX"]),
    ("한국 관련", ["MSCI 한국(EWY)", "원/달러", "원/엔(100엔)", "달러인덱스"]),
    ("금리", ["미 국채 2년", "미 국채 10년", "국고채 3년", "국고채 10년"]),
    ("원자재", ["WTI", "금", "구리"]),   # 비트코인은 장 마감이 없어 브리핑에서 뺌
]

def _qmap(quotes: list[Quote]) -> dict[str, Quote]:
    return {q.name: q for q in quotes if q.price is not None}


def _chg(q: Quote) -> tuple[str, str]:
    """(표시 문자열, up/down 클래스). 금리(%)는 %p 변화."""
    if q.unit == "%":
        v = q.change or 0.0
        return f"{v:+.2f}%p", "up" if v > 0 else "down" if v < 0 else ""
    v = q.pct or 0.0
    return f"{v:+.2f}%", "up" if v > 0 else "down" if v < 0 else ""


def brief_basis(brief: dict) -> str:
    """브리핑을 쓸 때 마지막 국내 종가가 어느 날 것이었나 ('국내 12/30 종가 기준')."""
    from briefing import is_trading_day
    d = datetime.fromisoformat(f'{brief["date"]}T{brief["at"]}')
    day = d.date() if (d.hour, d.minute) >= (15, 30) else d.date() - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return f"국내 {day.month}/{day.day} 종가 기준"


def render_brief_board(quotes: list[Quote]) -> str:
    qm = _qmap(quotes)
    cols = []
    for title, names in BRIEF_BOARD:
        rows = []
        for n in names:
            q = qm.get(n)
            if not q or "stale" in q.flags:   # 며칠 지난 값은 최신처럼 보이지 않게 뺌
                continue
            chg, cls = _chg(q)
            val = f"{q.price:.2f}%" if q.unit == "%" else fmt_number(q.price)
            rows.append(f'<div class="bq"><span>{escape(n)}</span><b>{val}</b><i class="{cls}">{chg}</i></div>')
        if rows:
            cols.append(f'<div class="bcol"><h4>{escape(title)}</h4>{"".join(rows)}</div>')
    return f'<div class="bboard">{"".join(cols)}</div>' if cols else ""


def render_movers(moved: list | None) -> str:
    """크게 움직인 시세와 이유 기사 (movers.py)."""
    rows = []
    for m in moved or []:
        link = safe_url(m["u"])
        if link:
            rows.append(f'<li><b>{escape(m["n"])}</b><i class="{"up" if m["up"] else "down"}">{escape(m["chg"])}</i>'
                        f'<a href="{escape(link)}" target="_blank" rel="noopener">{escape(m["t"])}</a></li>')
    return f'<h4 class="mv-h">크게 움직인 이유</h4><ul class="mvs">{"".join(rows)}</ul>' if rows else ""


def render_sector_signals(quotes: list[Quote], graded: dict | None = None, started: datetime | None = None) -> str:
    """신호가 있는 업종만 근거와 함께, 나머지는 한 줄로. started: 핵심 1위 큰 사건의 시작 — 그 전 시세로 계산했으면 알림."""
    rows, flat = [], []
    for sector, sig, why in signals.today(quotes, graded):
        if sig == "중립":
            flat.append(sector)
            continue
        g = (graded or {}).get("sectors", {}).get(sector) or {}
        tip = f' title="지난 1년 적중률 {g["hit"]}% ({g["n"]}번)"' if g.get("n") else ""
        rows.append(f'<tr{tip}><td>{escape(sector)}</td><td><span class="sig {"up" if sig == "우호" else "down"}">{sig}</span></td>'
                    f'<td class="sw">{escape(why)}</td></tr>')
    if not rows and not flat:
        return ""
    us = [q.as_of for q in quotes if q.as_of and q.name in ("다우", "S&P500", "나스닥")]
    before = bool(started and us and max(us) < started)
    sub = "간밤 해외 가격 기준" + (" · 핵심 1위 사건 전 시세" if before else "")
    return (f'<div class="b-sec"><h3 title="간밤 해외 가격으로 본 국내 업종 분위기. 지난 1년간 잘 안 맞은 업종은 중립으로 표시">업종 시그널 <small>{sub}</small></h3>'
            + (f'<table class="sigt"><tbody>{"".join(rows)}</tbody></table>' if rows else "")
            + (f'<p class="sig-flat"><b>중립</b> {escape(" · ".join(flat))}</p>' if flat else "") + '</div>')


def render_brief_grade(graded: dict | None, briefs: list[dict] | None) -> str:
    """복기 탭: 브리핑 채점 — 업종 시그널이 맞았나, 잘못 쓴 문장을 얼마나 걸렀나."""
    secs = (graded or {}).get("sectors") or {}
    if not secs:
        return ""
    def act(v):
        return "" if v["thr"] == signals.BASE else "끔" if v["thr"] is None else f'기준 ±{v["thr"]:g}%'
    day = max(v["last"][0] for v in secs.values())
    rows = []
    for name, v in sorted(secs.items(), key=lambda kv: -(kv[1]["hit"] or 0)):
        d, sig, ret = v["last"]
        said = signals.label(sig, v["thr"])
        mark = "" if said == "중립" else " ○" if sig * ret > 0 else " ×"
        last = f'{said} → {ret:+.1f}%{mark}' if d == day else "–"
        rows.append(f'<tr title="신호 {v["n"]}번"><td>{escape(name)}</td><td class="num">{v["hit"] if v["hit"] is not None else "–"}%</td>'
                    f'<td>{act(v)}</td><td class="num" style="white-space:nowrap">{last}</td></tr>')
    cut: dict[str, int] = {}
    for b in briefs or []:
        for k, n in b.get("dropped", {}).items():
            cut[k] = cut.get(k, 0) + n
    cut_txt = " · ".join(f"{escape(k)} {n}" for k, n in sorted(cut.items(), key=lambda kv: -kv[1]) if n) or "없음"
    return ('<div class="fl-card"><h2 title="업종 시그널 방향과 그날 국내 업종 ETF 등락을 비교. 끔 = 잘 안 맞아 중립으로만 표시">브리핑 채점 <small>지난 1년 · 50%면 동전 던지기</small></h2>'
            f'<table class="pf-t"><thead><tr><th>업종</th><th class="num">적중</th><th>조정</th>'
            f'<th class="num">{int(day[5:7])}/{int(day[8:10])} 결과</th></tr></thead><tbody>{"".join(rows)}</tbody></table>'
            f'<p class="fl-note">최근 브리핑 {len(briefs or [])}개에서 거르거나 고친 문장: {cut_txt}</p></div>')


def render_calendar(calendar: list, now: datetime) -> str:
    """미국 경제지표·FOMC 공식 일정 (한국 시간) — 규칙 표시, AI 안 거침."""
    rows = [e for e in calendar if e["imp"] >= 1][:10]
    if not rows:
        return ('<div class="b-sec"><h3>일정 <small>한국 시간 · 공식 일정표 · 8일 이내</small></h3>'
                '<p class="fl-note">확인된 주요 일정 없음</p></div>')
    wd = "월화수목금토일"
    items = []
    for e in rows:
        at = e["at"]
        day = "오늘" if at.date() == now.date() else f"{at.month}/{at.day}({wd[at.weekday()]})"
        stars = "●" * e["imp"] + "○" * (3 - e["imp"])
        items.append(f'<li class="i{e["imp"]}"><span class="cd">{day}</span><span class="ct">{e.get("tm") or f"{at:%H:%M}"}</span>'
                     f'<b>{escape(e["ko"])}</b><span class="ci" title="시장 영향 {e["imp"]}/3">{stars}</span></li>')
    return ('<div class="b-sec"><h3>일정 <small>한국 시간 · 공식 일정표 · 8일 이내</small></h3>'
            f'<ul class="b-cal">{"".join(items)}</ul></div>')


def ref_chip(r: str, valid: dict, src: dict) -> str:
    """브리핑 문장의 출처 표시: 언론사 이름 (문장에 붙어 '…가능성 근거'처럼 읽히지 않게).
    지금 목록에 있는 기사 → 누르면 패널, 지난 기사 → 원문 링크, '@시세' → 시장 지표 열기."""
    if r == "@시세":
        return ' <button class="ref src" type="button" data-mk="1" title="시장 지표(지연 시세) 근거">시세</button>'
    if r in valid:
        return (f' <button class="ref src" type="button" data-ref="{escape(r)}" title="근거 기사: {escape(valid[r]["title"])}">'
                f'{escape(valid[r]["outlet"])}</button>')
    info = src.get(r)
    link = safe_url(info["u"]) if info else ""
    if link:
        return (f' <a class="ref src" href="{escape(link)}" target="_blank" rel="noopener" title="근거 기사: {escape(info["t"])}">'
                f'{escape(info["o"] or "원문")}</a>')
    return ""


def render_qa(sec: dict | None, chips) -> str:
    """고객 질문과 답변 예시 (PB 연습용)."""
    if not sec or not sec.get("qa"):
        return ""
    def answer(sents):
        # 이어지는 문장이 같은 기사를 근거로 하면 출처 표시는 마지막 문장 뒤에 한 번만
        out = []
        for i, a in enumerate(sents):
            nxt = sents[i + 1]["refs"] if i + 1 < len(sents) else None
            out.append(escape(a["text"]) + ("" if nxt == a["refs"] else chips(a["refs"])))
        return " ".join(out)
    items = "".join('<div class="qa"><p class="qa-q">' + escape(x["q"]) + '</p><p class="qa-a">' + answer(x["a"]) + "</p></div>"
                    for x in sec["qa"])
    return ('<div class="b-sec b-qa"><h3>고객 질문</h3>'
            + items + '</div>')


def brief_title(off: bool, day) -> str:
    return "모닝 브리핑" if not off else "주말 정리" if day.weekday() >= 5 else "휴장일 정리"


def render_brief(brief: dict | None, now: datetime, quotes: list[Quote] | None = None,
                 mom: list | None = None, fx_hot: list | None = None, disclosures: list | None = None,
                 valid: dict | None = None, calendar: list | None = None, past_dates: list | None = None,
                 graded: dict | None = None, moved: list | None = None, started: datetime | None = None) -> str:
    """증권사 모닝 브리핑 구성: 결론 → 숫자판 → 업종 시그널 → 간밤 해외 → 국내 체크포인트 → 오늘의 재료 → 공시 → 일정 → 리스크.
    mom: [(id, 제목, 종목, 촉매, 등락률)], fx_hot: [(id, 번역 제목, 국내 대비 표시)]."""
    quotes = quotes or []
    valid = valid or {}
    when = f'{now.month}/{now.day} {"월화수목금토일"[now.weekday()]}'
    sections = {sec["title"]: sec["lines"] for sec in (brief or {}).get("sections", [])}

    src = (brief or {}).get("src", {})

    def chips(refs):
        return "".join(ref_chip(r, valid, src) for r in refs[:2])

    def lines_html(lines):
        return "".join(f'<li>{escape(l["text"])}{chips(l["refs"])}</li>' for l in lines)

    def ai_sec(title, sub="", show=None):
        lines = sections.get(title)
        if not lines:
            return ""
        return f'<div class="b-sec"><h3>{escape(show or title)}{f" <small>{sub}</small>" if sub else ""}</h3><ul>{lines_html(lines)}</ul></div>'

    if brief:
        stale = brief["date"] != now.date().isoformat()
        meta = (f'AI 작성 {brief["date"][5:].replace("-", "/")} {brief["at"]} · 수집한 기사·시세만 근거 · 투자 권유 아님'
                + (" · 미국장 마감 전 작성" if brief.get("pre") else "") + (" · 오늘 브리핑 아님" if stale else ""))
    else:
        meta = "AI 문장은 아침 전체 수집 때 생성 · 숫자·재료·공시는 지금 기준"
    off = (brief or {}).get("off", now.weekday() >= 5)
    nxt = (brief or {}).get("next")
    nxt_txt = f'{int(nxt[5:7])}/{int(nxt[8:10])}' if nxt else ""
    bday = datetime.fromisoformat(brief["date"]) if brief else now   # 새 브리핑 전에는 쓴 날짜로 표시
    when = f'{bday.month}/{bday.day} {"월화수목금토일"[bday.weekday()]}'
    title = brief_title(off, bday)
    past = "".join(f'<option value="brief/{d}.html">{int(d[5:7])}/{int(d[8:10])} ({"월화수목금토일"[datetime.fromisoformat(d).weekday()]})</option>'
                   for d in (past_dates or [])[::-1])
    pick = ('<select class="b-past" aria-label="지난 브리핑 보기" onchange="if(this.value)location.href=this.value">'
            f'<option value="">지난 브리핑</option>{past}</select>') if past else ""
    head = f'<div class="b-head"><h2>{title} <span>{when}</span></h2><p>{meta}</p>{pick}</div>'

    summ = sections.get("오늘 시장 3줄 요약")
    concl = sections.get("한 줄 결론")   # 예전 형식
    concl_html = ""
    if summ:
        concl_html = ('<div class="b-concl"><small>시장 3줄 · ' + brief_basis(brief) + '</small><ol class="b-three">'
                      + "".join(f'<li>{escape(l["text"])}{chips(l["refs"])}</li>' for l in summ[:3]) + "</ol></div>")
    elif concl:
        concl_html = f'<div class="b-concl"><small>한 줄 결론</small><p>{escape(concl[0]["text"])}</p></div>'
    qa_html = render_qa(next((x for x in (brief or {}).get("sections", []) if "qa" in x), None), chips)

    board = render_brief_board(quotes)
    dow = next((q.as_of for q in quotes if q.name == "다우" and q.as_of), None)
    us_day = f"미국 {md(dow - timedelta(hours=12))} 마감 · " if dow and (now - dow).days < 7 and dow.hour < 9 else ""
    board_html = f'<div class="b-sec"><h3>{"지난 해외 시장" if off else "간밤 시장"} <small>{us_day}지연 시세</small></h3>{board}{render_movers(moved)}</div>' if board else ""

    # 간밤 해외: AI 요약 + 국내 미보도 원문
    fx_html = ""
    if fx_hot:
        fx_html = '<div class="b-sub">원문 속보 · 국내보다 빠른 재료</div><ul class="b-list">' + "".join(
            f'<li><button class="ref link" type="button" data-ref="{escape(i)}">{escape(t)}</button><em>{escape(tag)}</em></li>'
            for i, t, tag in fx_hot[:4]) + "</ul>"
    us = sections.get("간밤 해외") or []
    us_html = ""
    if us or fx_html:
        us_html = (f'<div class="b-sec"><h3>{"지난 미국장·해외" if off else "간밤 해외"}</h3>{"<ul>" + lines_html(us) + "</ul>" if us else ""}{fx_html}</div>')

    mom_html = ""
    if mom:
        mom_html = ('<div class="b-sec"><h3>오늘의 재료 <small>모멘텀 점수순</small></h3><ul class="b-list">'
                    + "".join(
                        f'<li><button class="ref link" type="button" data-ref="{escape(i)}">{escape(t)}</button>'
                        f'<em>{escape(" · ".join(x for x in (stock, cat) if x))}'
                        f'{f" <b class={chr(39)}{"up" if pct > 0 else "down"}{chr(39)}>{pct:+.1f}%</b>" if pct is not None else ""}</em></li>'
                        for i, t, stock, cat, pct in mom[:5]) + "</ul></div>")

    disc_html = ""
    good = [d for d in (disclosures or []) if d["sign"] > 0][:5]
    bad = [d for d in (disclosures or []) if d["sign"] < 0][:3]
    if good or bad:
        def li(d, cls):
            link = safe_url(d.get("url", ""))
            name = f'<a href="{escape(link)}" target="_blank" rel="noopener">{escape(d["name"])}</a>' if link else escape(d["name"])
            what = d["amt"] if d.get("amt") else d["title"][:40]
            return f'<li><span class="dn">{name}</span><span class="dt {cls}">{escape(d["type"])}</span><em>{escape(what)}</em></li>'
        disc_html = ('<div class="b-sec"><h3>공시 하이라이트 <small>전자공시(DART) 최근 · 호재성 / 주의</small></h3><ul class="b-disc">'
                     + "".join(li(d, "up") for d in good) + "".join(li(d, "down") for d in bad) + "</ul></div>")

    empty = "" if brief else ('<p class="fl-note">AI 문장(결론·간밤 해외·체크포인트·리스크)은 아직 없음 — '
                              'Groq 키가 있으면 아침 전체 수집 때 만들어짐.</p>')
    body = (head + concl_html + qa_html + board_html + render_sector_signals(quotes, graded, started) + us_html
            + ai_sec("오늘 국내 체크포인트", f"{nxt_txt} 장 기준" if off and nxt_txt else "",
                     show="다음 거래일 체크포인트" if off else None) + mom_html + disc_html
            + render_calendar(calendar or [], now)
            + ai_sec("리스크") + empty)
    # 예전 형식(v1) 브리핑 섹션도 보여줌
    for title in sections:
        if title not in ("한 줄 결론", "오늘 시장 3줄 요약", "고객 질문", "간밤 해외", "오늘 국내 체크포인트", "일정", "리스크"):   # 예전 AI '일정'은 안 보임
            body += ai_sec(title)
    return f'<section id="brief" class="brief" hidden>{body}</section>'


def render_pb(pb: list | None, now: datetime, valid: set) -> str:
    """PB 뷰: 가상 고객별 보유 종목에 닿는 뉴스 — 무슨 일 → 고객 종목에 +/− → 고객에게 할 말 한 줄."""
    if not pb:
        return ('<section id="pb" class="pb" hidden><div class="b-head"><h2>고객 포트폴리오</h2></div>'
                '<p class="fl-note">고객 설정(collector/clients.json)이 없음</p></section>')
    kind_ko = {"direct": "직접", "factor": "변수", "theme": "업종"}
    kind_tip = {"direct": "기사에 보유 종목이 직접 나옴", "factor": "보유 종목이 민감한 변수(금리·환율 등) 기사",
                "theme": "보유 종목과 같은 업종 기사"}
    pick, bodies = [], []
    for i, c in enumerate(pb):
        on = " on" if i == 0 else ""
        pick.append(f'<button class="pb-c{on}" type="button" role="tab" aria-selected="{"true" if not i else "false"}" '
                    f'data-client="{escape(c["id"])}"><b>{escape(c["name"])}</b><small>{escape(c["type"])}</small>'
                    f'<i>{len(c["items"])}</i></button>')
        hold = []
        for h in c["holdings"]:
            m = h.get("move")
            pct = (f'<b class="{"up" if m["pct"] > 0 else "down" if m["pct"] < 0 else ""}">{m["pct"]:+.1f}%</b>'
                   if m and m.get("pct") is not None else "")
            hold.append(f'<li><span>{escape(h["name"])}</span><em>{h["weight"]}%</em>{pct}</li>')
        items = []
        for it in c["items"]:
            link = safe_url(it["url"])
            title = (f'<a href="{escape(link)}" target="_blank" rel="noopener">{escape(it["title"])}</a>'
                     if link else escape(it["title"]))
            ref = (f'<button class="ref link sm" type="button" data-ref="{escape(it["id"])}">상세</button>'
                   if it["id"] in valid else "")
            outlets = escape(it["outlets"][0]) + (f" 외 {it['n_out'] - 1}곳" if it["n_out"] > 1 else "")
            say_tag = ('<small class="pb-ai" title="AI가 근거 기사 제목·앞부분으로 쓴 문장 · 권유 표현·근거에 없는 숫자 검사 통과">AI</small>'
                       if it["say_ai"] else '<small class="pb-ai rule" title="AI 문장이 없거나 검사에서 빠져 규칙으로 만든 문장">규칙</small>')
            sign_cls = {1: "up", -1: "down", 0: "mix"}
            sign_ko = {1: "+", -1: "−", 0: "±"}
            sign_tip = {1: "유리", -1: "불리", 0: "기대와 부담 공존"}
            effs = "".join(f'<li class="{sign_cls[e["sign"]]}" title="{escape(e["name"])} {sign_tip[e["sign"]]} · {escape(e["why"])}">'
                           f'{escape(e["name"])}<b>{sign_ko[e["sign"]]}</b></li>' for e in it["effects"])
            items.append(
                f'<article class="pb-item"><div class="pb-top"><span class="pb-k k-{it["kind"]}" title="{kind_tip[it["kind"]]}">{kind_ko[it["kind"]]}</span>'
                f'<span class="pb-meta">{escape(it["what"])} · {outlets} · {short_time(it["first"], now, stacked=False)}</span>{ref}</div>'
                f'<p class="pb-t">{title}</p><ul class="pb-eff" aria-label="고객 종목 영향">{effs}</ul>'
                f'<p class="pb-say">{escape(it["say"])} {say_tag}</p></article>')
        empty = '<p class="fl-note">지금 수집된 기사 중 이 고객의 보유 종목·업종·민감 변수에 닿는 뉴스 없음</p>'
        bodies.append(f'<div class="pb-client" data-client="{escape(c["id"])}"{"" if not i else " hidden"}>'
                      f'<div class="pb-prof"><p>{escape(c["profile"])}</p><ul class="pb-hold">{"".join(hold)}</ul></div>'
                      f'<div class="pb-list">{"".join(items) or empty}</div></div>')
    head = ('<div class="b-head"><h2>고객 포트폴리오 <span>가상 고객 ' + str(len(pb)) + '명</span></h2>'
            '<p>+ 유리 · − 불리 · ± 둘 다 · 투자 권유 아님</p></div>')
    note = ('<p class="fl-note pb-note">연습용 가상 고객 · <b>직접</b> 보유 종목 기사 · <b>변수</b> 금리·환율·유가·관세 · <b>업종</b> 같은 업종 기사</p>')
    return (f'<section id="pb" class="pb" hidden>{head}<div class="pb-pick" role="tablist" aria-label="고객 선택">{"".join(pick)}</div>'
            f'{"".join(bodies)}{note}</section>')


def render_brief_page(brief: dict) -> str:
    """docs/brief/날짜.html — 그날 AI 브리핑 (3줄 요약·질문 답변·해외·체크포인트·리스크, 근거는 원문 링크).
    시세판·공시·일정은 그때 화면 기준이라 빠짐."""
    d = datetime.fromisoformat(brief["date"])
    sections = {sec["title"]: sec for sec in brief.get("sections", [])}
    src = brief.get("src", {})

    def chips(refs):
        return "".join(ref_chip(r, {}, src) for r in refs[:2])

    def sec(title, show=None):
        x = sections.get(title)
        if not x or not x["lines"]:
            return ""
        return (f'<div class="b-sec"><h3>{escape(show or title)}</h3><ul>'
                + "".join(f'<li>{escape(l["text"])}{chips(l["refs"])}</li>' for l in x["lines"]) + "</ul></div>")
    summ = sections.get("오늘 시장 3줄 요약") or sections.get("한 줄 결론")
    top = ""
    if summ:
        top = ('<div class="b-concl"><small>' + escape(summ["title"]) + '</small><ol class="b-three">'
               + "".join(f'<li>{escape(l["text"])}{chips(l["refs"])}</li>' for l in summ["lines"][:3]) + "</ol></div>")
    body = (f'<p class="b-back"><a href="../index.html">← 오늘 화면</a></p>'
            f'<div class="b-head"><h2>{brief_title(brief.get("off"), d)} <span>{d.month}/{d.day} {"월화수목금토일"[d.weekday()]}</span></h2>'
            f'<p>AI 작성 {brief.get("at", "")} · 수집한 기사·시세만 근거 · 투자 권유 아님 · 지난 브리핑 보관본</p></div>'
            + top + render_qa(next((x for x in brief.get("sections", []) if "qa" in x), None), chips)
            + sec("간밤 해외", "지난 미국장·해외" if brief.get("off") else None)
            + sec("오늘 국내 체크포인트", "다음 거래일 체크포인트" if brief.get("off") else None) + sec("리스크"))
    return ('<!doctype html><html lang="ko"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">'
            '<meta name="color-scheme" content="light"><link rel="icon" href="../icon.svg" type="image/svg+xml">'
            f'<title>브리핑 · {d.month}/{d.day}</title><style>{CSS}</style></head>'
            f'<body class="brief-page"><main><section class="brief">{body}</section></main></body></html>')


def render_today(brief: dict | None, stories: list[Story], moved: list, calendar: list, now: datetime, full_at: str, hot: list | None = None, since: list | None = None, warns: list | None = None) -> str:
    """docs/today.html — 탭을 누르지 않아도 글자로 다 읽히는 한 장 (듀엣 같은 도구·인쇄용). 스크립트 없음."""
    core = sorted((s for s in stories if s.stock_related), key=lambda s: -s.score)[:10]
    li = []
    for s in core:
        direct = next((a for a in s.articles if a.via != "구글"), s.lead)
        why = why_line(s.lead_text, None) or other_title(s)
        li.append(f'<li><a href="{escape(safe_url(direct.url))}">{escape(s.lead.title)}</a>'
                  f'<small>{md(s.first_published)} {s.first_published:%H:%M} · {len(s.outlets)}곳{" · " + escape(s.stocks[0][0]) if s.stocks else ""}</small>'
                  + (f'<p>{escape(why)}</p>' if why else "") + "</li>")
    news = f'<div class="b-sec"><h3>지금 핵심 10</h3><ol class="td">{"".join(li)}</ol></div>' if li else ""
    mv = render_movers(moved)
    themes = "".join(f'<li>{escape(g["theme"])} ({g["day"][5:].replace("-", "/")}) — ' + " / ".join(
        f'<a href="{escape(safe_url(u))}">{escape(t)}</a>' for t, u in g["links"]) + "</li>" for g in hot or [])
    if since:
        news += f'<div class="b-sec"><h3>장이 쉬는 동안 주요 뉴스</h3><ol class="td">{_since_li(since)}</ol></div>'
    if themes:
        news += f'<div class="b-sec"><h3>오르는 테마 <small>최근 3거래일 급등 기사</small></h3><ul>{themes}</ul></div>'
    tail = news + (f'<div class="b-sec">{mv}</div>' if mv else "") + render_calendar(calendar, now)
    page = render_brief_page(brief or {"date": now.date().isoformat(), "at": "", "sections": []})
    page = page.replace("../", "").replace(" · 지난 브리핑 보관본", "").replace("← 오늘 화면", "← 앱 화면")
    if brief:
        page = page.replace("<small>오늘 시장 3줄 요약</small>", f"<small>시장 3줄 · {brief_basis(brief)}</small>")
        if brief["date"] != now.date().isoformat():
            page = page.replace("투자 권유 아님</p>", f"투자 권유 아님 · {md(datetime.fromisoformat(brief['date']))} 브리핑</p>")
    stamp = datetime.fromisoformat(full_at) if full_at else now
    page = page.replace('<p class="b-back">', f'<p class="b-back"><span>기사 {md(now)} {now:%H:%M} · 전체 수집 {md(stamp)} {stamp:%H:%M}{" · 수집 이상: " + escape(" · ".join(warns)) if warns else ""}</span> ')
    return page.replace("</section></main>", tail + "</section></main>")


def render_perf(perf: dict | None) -> str:
    perf = perf or {}
    if not perf.get("days"):
        return ('<div class="fl-card"><h2>모멘텀 성과</h2><p class="fl-note">아직 기록 없음 — 모멘텀 상위 10개 재료의 종목을 기록하고, '
                '뉴스를 보고 처음 살 수 있는 가격(장중 뉴스는 그날 종가, 장 마감 후·주말 뉴스는 다음 거래일 시가)에서 '
                '첫 번째·세 번째 종가까지의 수익률을 채움.</p></div>')

    def stat(label, st):
        if not st:
            return f'<div class="pf"><small>{label}</small><b>결과 대기</b></div>'
        cls = "up" if st["avg"] > 0 else "down" if st["avg"] < 0 else ""
        ex = f'<span>지수 대비 {st["excess"]:+.2f}%p</span>' if st.get("excess") is not None else ""
        return (f'<div class="pf"><small>{label}</small><b class="{cls}">{st["avg"]:+.2f}%</b>'
                f'<span>적중률 {st["hit"]}% · {st["n"]}건</span>{ex}</div>')
    cats = "".join(f'<tr><td>{escape(c)}</td><td class="num">{st["n"]}</td>'
                   f'<td class="num {"up" if st["avg"] > 0 else "down"}">{st["avg"]:+.2f}%</td><td class="num">{st["hit"]}%</td></tr>'
                   for c, st in perf.get("cats", []))
    rec = "".join(
        f'<tr><td>{r["date"][5:].replace("-", "/")}</td><td>{escape(r["name"])}{" <small>후보</small>" if r.get("related") else ""}</td>'
        f'<td class="ti2" title="{escape(r["title"])}">{escape(r["title"])}</td>'
        + "".join(f'<td class="num {"up" if r.get(k, 0) > 0 else "down" if r.get(k, 0) < 0 else ""}">'
                  f'{(f"{r[k]:+.1f}%") if k in r else "–"}</td>' for k in ("ret1", "ret3")) + "</tr>"
        for r in perf.get("recent", [])[:20])
    t = perf.get("tune") or {}
    if not t:
        tune_note = ""
    elif not t["active"]:
        tune_note = f'자동 조정: 기록 쌓는 중 ({min(t["days"], t["need"])}/{t["need"]}거래일)'
    elif t["weights"]:
        tune_note = "자동 조정: " + " · ".join(f"{escape(c)} ×{w:g}" for c, w in sorted(t["weights"].items(), key=lambda kv: -kv[1]))
    else:
        tune_note = "자동 조정: 아직 뚜렷한 차이가 없어 점수 그대로"
    e = t.get("edge")
    if e:
        gap = f'대조군보다 하루 평균 {e["diff"]:+.2f}%p'
        verdict = (f'{gap} — 우연으로 볼 수 있는 차이라 점수가 쓸모 있다는 증거는 아직 없음' if abs(e["diff"]) < 2 * e["se"]
                   else f'{gap} — 우연으로 보기 어려운 차이')
        tune_note = f'{verdict} · {tune_note}' if tune_note else verdict
    if tune_note:
        tune_note = f'<p class="fl-note" title="촉매별 성과가 대조군보다 꾸준히 좋거나 나쁠 때만 점수를 0.5~1.5배로 조정">{tune_note}</p>'
    return (f'<div class="fl-card"><h2 title="매수가는 첫 보도 뒤 처음 살 수 있는 가격. 코스피·코스닥 종목은 각 지수와 비교">모멘텀 성과 <small>최근 {perf["days"]}거래일 · 상위 10개 재료 · 매수 추천 아님</small></h2>'
            f'<div class="pf-row">{stat("매수 후 첫 종가", perf.get("ret1"))}{stat("세 번째 종가", perf.get("ret3"))}</div>{tune_note}'
            f'<h3 class="pf-h">대조군 <small>같은 날 기사에 나온 다른 종목 10개</small></h3>'
            f'<div class="pf-row">{stat("대조군 첫 종가", perf.get("ctrl1"))}{stat("대조군 세 번째 종가", perf.get("ctrl3"))}</div>'
            + (f'<h3 class="pf-h">급등주를 먼저 골랐나 <small>{perf["misses"]["since"][5:].replace("-", "/")}부터 · 8% 이상 급등 기사</small></h3>'
               f'<p class="fl-note">{perf["misses"]["n"]}건 중 먼저 고른 것 <b>{perf["misses"]["picked"]}건</b> · 많이 놓친 유형: '
               + escape(" · ".join(f"{k} {v}" for k, v in perf["misses"]["why"])) + '</p>' if perf.get("misses", {}).get("n") else "")
            + render_rank(perf.get("rank"))
            + (f'<h3 class="pf-h">이미 반영 표시별 첫 종가 성과 <small>이미 크게 오른 재료인지</small></h3>'
               f'<div class="pf-row">{stat("이미 반영 아님", perf.get("fresh"))}{stat("이미 반영", perf.get("priced"))}</div>'
               if perf.get("fresh") or perf.get("priced") else "")
            + (f'<h3 class="pf-h">촉매별 첫 종가 성과</h3><table class="pf-t"><thead><tr><th>촉매</th><th class="num">건</th><th class="num">평균</th><th class="num">적중</th></tr></thead><tbody>{cats}</tbody></table>' if cats else "")
            + (f'<h3 class="pf-h">최근 기록</h3><table class="pf-t rec picks"><thead><tr><th>날짜</th><th>종목</th><th>재료</th><th class="num">첫 종가</th><th class="num">셋째 종가</th></tr></thead><tbody>{rec}</tbody></table>' if rec else "")
            + '</div>')


def render_lead(lead: dict) -> str:
    """원문 선행 기록 — 매매 복기용."""
    if not lead or not lead.get("n"):
        return ('<div class="fl-card"><h2>원문 선행 기록 <small>매매 복기용</small></h2><p class="fl-note">아직 기록 없음 — '
                "'지금 볼 것'에 뜬 해외 원문이 국내 기사보다 얼마나 먼저였는지 쌓임.</p></div>")
    med = f'{_lag_text(lead["median"])}' if lead.get("median") is not None else "–"
    themes = " · ".join(f"{escape(t)} {n}" for t, n in lead.get("themes", [])) or "–"
    rows = "".join(
        f'<tr><td>{v["d"][5:].replace("-", "/")}</td><td class="ti2" title="{escape(v["t"])}">{escape(v["t"])}</td>'
        f'<td>{escape(v["th"] or "")}</td><td class="num">{_lag_text(v["lag"]) if v["lag"] is not None else "미보도"}</td></tr>'
        for v in lead["rows"])
    return (f'<div class="fl-card"><h2>원문 선행 기록 <small>최근 7일 · 국내 기사보다 먼저 나온 해외 원문 · 매매 복기용</small></h2>'
            f'<div class="pf-row"><div class="pf"><small>선행 재료</small><b>{lead["n"]}건</b><span>국내 보도 {lead["covered"]} · 끝내 미보도 {lead["never"]}</span></div>'
            f'<div class="pf"><small>국내 보도까지 (중앙값)</small><b>{med}</b><span>{themes}</span></div></div>'
            f'<table class="pf-t rec"><thead><tr><th>날짜</th><th>원문 (번역)</th><th>테마</th><th class="num">국내까지</th></tr></thead>'
            f'<tbody>{rows}</tbody></table></div>')


def render_usage(usage: list) -> str:
    """AI 토큰 사용량 — 날짜별, 작업별."""
    if not usage:
        return ""
    rows = []
    for u in usage:
        tasks = " · ".join(f'{escape(k)} {(v["in"] + v["out"]) / 1000:,.1f}k ({escape(", ".join(v.get("models", [])))})'
                           for k, v in sorted(u["tasks"].items(), key=lambda kv: -(kv[1]["in"] + kv[1]["out"])))
        gem = f'{u["gemini"] / 1000:,.1f}k' if u["gemini"] else "–"
        grq = f'{u.get("groq", u["total"] - u["gemini"]) / 1000:,.1f}k' if u["total"] - u["gemini"] else "–"
        rows.append(f'<tr><td>{u["date"][5:].replace("-", "/")}</td><td class="num">{u["total"] / 1000:,.1f}k</td>'
                    f'<td class="num">{grq}</td><td class="num">{gem}</td><td class="ti2" title="{tasks}">{tasks}</td></tr>')
    return ('<div class="fl-card"><h2>AI 토큰 사용량 <small>최근 7일 · 입력+출력 · k=천 토큰 · 무료 한도 관리용</small></h2>'
            '<table class="pf-t rec usage"><thead><tr><th>날짜</th><th class="num">합계</th><th class="num">Groq</th><th class="num">Gemini</th><th>작업별 (모델)</th></tr></thead>'
            f'<tbody>{"".join(rows)}</tbody></table></div>')


def render_rank(r: dict | None) -> str:
    """번진 뉴스를 먼저 올렸나 (rankcheck.py) — 채점이 끝난 날이 있을 때만."""
    if not r or not r["grown"] + r["late"]:
        return ""
    return (f'<h3 class="pf-h">크게 번진 뉴스를 먼저 올렸나 <small>{r["since"][5:].replace("-", "/")}부터 · 24시간 안에 8곳 이상 보도</small></h3>'
            f'<p class="fl-note">3곳 이하일 때 본 {r["grown"]}건 중 10위 안 <b>{r["hit"]}건</b> · 이미 퍼진 뒤 처음 본 것 {r["late"]}건</p>')


def render_flow(log: dict, dates: list, now: datetime, perf: dict | None = None, extras: dict | None = None) -> str:
    extras = extras or {}
    from datetime import timedelta
    today = now.date()
    days = [today - timedelta(days=i) for i in range(13, -1, -1)]          # 최근 14일
    # 주간 비교는 다 모인 날만: 어제까지 7일 vs 그 전 7일 (요일 구성이 같음). 오늘은 수집 중이라 뺌
    end = today - timedelta(days=1)
    wk_days = [end - timedelta(days=i) for i in range(6, -1, -1)]
    pv_days = [end - timedelta(days=i) for i in range(13, 6, -1)]
    week = [d.isoformat() for d in wk_days if d.isoformat() in log]
    prev = [d.isoformat() for d in pv_days if d.isoformat() in log]
    full = len(week) == 7 and len(prev) == 7       # 둘 다 7일이 차면 합계, 아니면 하루 평균으로 비교
    rng = lambda ds: f"{ds[0].month}/{ds[0].day}~{ds[-1].month}/{ds[-1].day}"

    def total(theme, keys):
        v = sum(log.get(k, {}).get(theme, 0) for k in keys)
        return v if full or not keys else round(v / len(keys))

    themes = sorted({t for k in (week + prev) for t in log.get(k, {})},
                    key=lambda t: (-total(t, week), -total(t, prev), t))
    n_days = len(log)
    has_prev = any(k in log for k in prev)

    # 1) 주간 변화
    if has_prev:
        diffs = [(t, total(t, week) - total(t, prev), total(t, week), total(t, prev)) for t in themes]
        ups = sorted([d for d in diffs if d[1] > 0], key=lambda d: -d[1])[:6]
        downs = sorted([d for d in diffs if d[1] < 0], key=lambda d: d[1])[:6]
        scale = max([abs(d[1]) for d in ups + downs] or [1])

        def bars(rows, cls):
            if not rows:
                return '<p class="fl-none">해당 없음</p>'
            return "".join(
                f'<div class="fb" title="{escape(t)}: {rng(wk_days)} {w}건 · {rng(pv_days)} {p}건{"" if full else " (하루 평균)"}">'
                f'<span class="fb-n">{escape(t)}</span><span class="fb-track"><span class="fb-bar {cls}" '
                f'style="width:{max(4, abs(d) / scale * 100):.0f}%"></span></span>'
                f'<span class="fb-v">{"+" if d > 0 else "−"}{abs(d)}</span><span class="fb-sub">{p}→{w}</span></div>'
                for t, d, w, p in rows)
        weekly = (f'<div class="fl-cols"><div><h3>뜨는 테마 <small>{rng(wk_days)} − {rng(pv_days)} {"건수" if full else "하루 평균 건수"} · 오늘은 수집 중이라 제외</small></h3>{bars(ups, "up")}</div>'
                  f'<div><h3>지는 테마</h3>{bars(downs, "down")}</div></div>')
    else:
        top = [(t, total(t, week)) for t in themes[:10]]
        scale = max([v for _, v in top] or [1])
        weekly = ('<p class="fl-note">지난주 기록이 쌓이면(기록 8일째부터) 이번 주와 지난주를 비교한 뜨는·지는 테마가 나옴. '
                  '지금은 이번 주 누적 순위.</p>' + "".join(
                      f'<div class="fb" title="{escape(t)}: 이번 주 {v}건"><span class="fb-n">{escape(t)}</span>'
                      f'<span class="fb-track"><span class="fb-bar seq" style="width:{max(4, v / scale * 100):.0f}%"></span></span>'
                      f'<span class="fb-v">{v}</span><span class="fb-sub"></span></div>' for t, v in top))

    # 2) 히트맵 (테마 × 최근 14일)
    vmax = max([log.get(d.isoformat(), {}).get(t, 0) for d in days for t in themes] or [1]) or 1
    head = "".join(
        f'<th class="{"today" if d == today else ""}{" we" if d.weekday() >= 5 else ""}">'
        f'{d.month}/{d.day}<small>{WEEKDAYS[d.weekday()]}</small></th>' for d in days)
    body = []
    for t in themes:
        cells = []
        for d in days:
            k = d.isoformat()
            if k not in log:
                cells.append('<td class="nd" title="기록 없음"></td>')
                continue
            v = log[k].get(t, 0)
            if not v:
                cells.append(f'<td class="z" title="{escape(t)} · {d.month}/{d.day} · 0건">·</td>')
                continue
            step = min(len(HEAT) - 1, max(0, round(v / vmax * (len(HEAT) - 1))))
            ink = "#fff" if step >= 5 else "#1d1d1f"   # 글자 대비 4.5:1 이상
            cells.append(f'<td style="background:{HEAT[step]};color:{ink}" '
                         f'title="{escape(t)} · {d.month}/{d.day} · 주식 관련 뉴스 {v}건">{v}</td>')
        body.append(f'<tr><th class="rt">{escape(t)}</th>{"".join(cells)}</tr>')
    swatches = "".join(f'<i style="background:{c}"></i>' for c in HEAT)
    heat = (f'<div class="hm-wrap"><table class="hm"><thead><tr><th></th>{head}</tr></thead>'
            f'<tbody>{"".join(body) or "<tr><td>기록 없음</td></tr>"}</tbody></table></div>'
            f'<div class="hm-legend"><span>적음</span>{swatches}<span>많음</span>'
            f'</div>')

    opts = "".join(f'<option value="archive/{d}.html">{int(d[5:7])}/{int(d[8:10])} ({WEEKDAYS[datetime.fromisoformat(d).weekday()]})</option>' for d in dates)
    archive = (f'<select class="b-past" aria-label="지난 날짜 뉴스 보기" onchange="if(this.value)location.href=this.value">'
               f'<option value="">날짜 선택</option>{opts}</select>') if opts else "아직 없음"
    return (f'<section id="flow" hidden>{render_perf(perf)}{render_brief_grade(extras.get("graded"), extras.get("briefs"))}{render_lead(extras.get("lead") or {})}'
            f'<div class="fl-card"><h2>내 피드백 <small>기사 패널의 👍/👎 — 판별 기준 개선용</small></h2>'
            f'<p class="fl-note" id="fbcount">아직 없음</p><button id="fbexport" class="pill" type="button">피드백 파일 내려받기</button>'
            f'<p class="fl-note">내려받은 파일을 Claude에게 주면 AI 판별·모멘텀 기준을 고치는 데 씀. 이 브라우저에만 저장됨.</p></div>'
            f'<div class="fl-card"><h2>이번 주 테마 변화 <small>주식 관련 뉴스 건수 · {n_days}일째 기록</small></h2>{weekly}</div>'
            f'<div class="fl-card"><h2>최근 14일 테마 흐름</h2>{heat}</div>'
            f'<div class="fl-card"><h2>지난 날짜 뉴스</h2>{archive}</div>'
            f'{render_usage(extras.get("usage") or [])}</section>')


# ---------------------------------------------------------------------------
# 수집 정보 (맨 아래, 접힘)
# ---------------------------------------------------------------------------
def render_info(statuses: list[SourceStatus], n_articles: int, n_ai: int, stories: list[Story],
                now: datetime, window_hours: int) -> str:
    failed = sum(not st.ok for st in statuses)
    rows = "".join(
        f'<tr class="{"ok" if st.ok else "fail"}"><td>{"✓" if st.ok else "✕"}</td>'
        f'<td>{escape(st.name)}</td><td class="num">{st.count:,}</td><td>{escape(st.error)}</td></tr>'
        for st in statuses
    )
    n_rel = sum(s.stock_related for s in stories)
    n_mom = sum(s.momentum >= MOM_MIN for s in stories)
    n_outlets = len({o for s in stories for o in s.outlets})
    health = f"소스 {failed}개 실패" if failed else "소스 모두 정상"
    return (
        f'<details class="info"><summary>수집 정보 · {md(now)} {now:%H:%M} · 지난 {window_hours}시간 · 기사 {n_articles:,}건 '
        f'(AI 작성 {n_ai}건 제외) → 사건 {len(stories):,}개, 그중 주식 관련 {n_rel:,}개 · 언론사 {n_outlets}곳 · {health}</summary>'
        f'<p>주식 관련: AI 판별(Groq) 결과. 아직 판별 못 한 기사는 미분류에 두고 다음 수집 때 판별. 스포츠·연예·지역 사건사고는 상장사·업종 영향이 없으면 뺌. '
        f'모멘텀 = 촉매 단어·신선도·종목 거론(코스닥 가산)·테마 급증·AI 단기 반응 가능성 합산 점수 {MOM_MIN:.0f}점 이상. ★ = 2곳 이상 보도한 주식 관련 사건 중 영향순 상위 {STAR_N}건 (최신순·보도순에서만 표시). 영향순 산식: {SORT_TIP}. 해외 = 여러 언론사 보도 + 분쟁·테러·정치·외교·경제 키워드 + AI 중요도 상위 {config.WORLD_TOP_N}건. '
        f'시각 = 첫 보도 시각(KST). AI는 분류만 하고 기사·요약은 쓰지 않음. 장중 빠른 갱신(언론사 RSS·시세)과 전체 수집을 예약해 두지만, GitHub 사정으로 하루 몇 번만 늦게 실행되는 날이 많음 → 위쪽 갱신 시각 확인.</p>'
        f'<table><thead><tr><th></th><th>소스</th><th>건수</th><th>비고</th></tr></thead><tbody>{rows}</tbody></table>'
        f'<p>자동 수집 결과. 투자 판단 전 원문 확인.</p></details>'
    )


# ---------------------------------------------------------------------------
# 페이지
# ---------------------------------------------------------------------------
LAST_DETAIL = ""       # render_page가 만든 기사 상세 JSON — 최근 것 (main이 docs/detail.json으로 저장, 페이지가 뜨면 받음)
LAST_DETAIL_OLD = ""   # 지난 날짜 기사 상세 (docs/detail-old.json, 누를 때 받음)
DETAIL_RECENT_H = 24


def stamp(iso: str | None) -> str:
    if not iso:
        return "기록 없음"
    t = datetime.fromisoformat(iso)
    return f"{t.month}/{t.day} {t:%H:%M}"


def render_page(stories: list[Story], quotes: list[Quote], statuses: list[SourceStatus],
                n_articles: int, n_ai: int, now: datetime, window_hours: int,
                stock_list: list[dict] | None = None, theme_log: dict | None = None,
                archive_dates: list[str] | None = None,
                mode: str = "full", summaries: dict | None = None, moves: dict | None = None,
                theme_map: dict | None = None, disclosures: list | None = None, perf: dict | None = None,
                brief: dict | None = None, foreign: list | None = None, extras: dict | None = None) -> str:
    extras = extras or {}
    # 종목 등락률은 브리핑(아침에 보는 장 마감 기준)에만 씀. 목록·패널·공시·고객 탭에는 지연 시세를 보여주지 않음
    # (실시간 데이터를 받기 전까지: 옛 가격으로 잘못 판단하지 않게)
    brief_moves, moves = (moves or {}), {}
    # foreign(해외 원문 번역)은 수집·번역까지만 연결됨 — 해외 탭 화면은 다음 작업에서 추가
    stories = sorted(stories, key=lambda s: s.score, reverse=True)
    starred = {id(s) for s in [s for s in stories if s.stock_related and len(s.outlets) >= 2][:STAR_N]}   # 1곳만 쓴 기사는 ★ 없음
    ids = {id(s): story_id(s) for s in stories}

    # 파일 안의 순서도 핵심부터 (글자만 읽는 도구가 위에서부터 읽어도 중요한 것이 먼저 나오게)
    by_rank = sorted(stories, key=lambda s: (not s.stock_related or s.is_world and not s.big, -s.score))
    rows = "".join(render_row(s, ids[id(s)], now, id(s) in starred, moves, why_line(s.lead_text, (summaries or {}).get(ids[id(s)])) or other_title(s)) for s in by_rank)

    world = sorted([s for s in stories if s.is_world], key=lambda s: s.world_score, reverse=True)[:config.WORLD_TOP_N]
    world_cards = "".join(render_world_card(s, ids[id(s)], now, i + 1) for i, s in enumerate(world))

    panel = {ids[id(s)]: panel_data(s) for s in stories}
    # 해외 원문: 번역된 것 중 국내 증시 영향(rel) 또는 중요도 2 이상만 (국내 목록과 완전히 분리)
    fx = sorted([f for f in (foreign or []) if f.ai and (f.ai.get("rel") or f.ai.get("imp", 0) >= 2 or f.score >= KEY_MIN)],
                key=lambda f: f.first_published, reverse=True)
    fx_pending = sum(1 for f in (foreign or []) if not f.ai)
    fx_ids = {id(f): story_id(f) for f in fx}
    fx_rows, fx_hot = render_fx_list(fx, fx_ids, now, [s.big["key"] for s in stories if s.big])
    for f in fx:
        ds = getattr(f, "dom_story", None)
        panel[fx_ids[id(f)]] = fx_panel_data(f, theme_map, ids.get(id(ds)) if ds is not None else None)
    for sid, bullets in (summaries or {}).items():
        if sid in panel:
            panel[sid]["ai_sum"] = bullets
    for s in stories:
        d = panel[ids[id(s)]]
        d["mom"] = s.momentum if s.momentum >= MOM_MIN else 0
        d["mom_reasons"] = s.mom_reasons if s.momentum >= MOM_MIN else []
        if getattr(s, "mom_mismatch", ""):
            d["mismatch"] = s.mom_mismatch
        codes = [c for _, c, _ in s.stocks] + [c for _, c in s.related_stocks]
        d["moves"] = {c: (moves or {})[c] for c in codes if c in (moves or {})}
        d["cands"] = [[n, c] for n, c in s.related_stocks]
    mom_top = sorted([s for s in stories if s.momentum >= MOM_MIN], key=lambda s: -s.momentum)[:5]
    brief_mom = []
    for s in mom_top:
        st = s.stocks[0] if s.stocks else None
        cat = next((r[4:].split(",")[0].strip() for r in s.mom_reasons if r.startswith("촉매: ")), "")
        mv = brief_moves.get(st[1]) if st else None
        brief_mom.append((ids[id(s)], s.lead.title, st[0] if st else "", cat, mv["pct"] if mv else None))
    fx_edge = sorted([f for f in fx if f.score >= KEY_MIN and (getattr(f, "dom", None) is None or _fx_lag(f) >= 10)],
                     key=lambda f: -f.score)
    brief_fx = [(fx_ids[id(f)], f.ai.get("ko") or f.lead.title,
                 "국내 미보도" if getattr(f, "dom", None) is None else f"국내보다 {_lag_text(_fx_lag(f))} 빠름") for f in fx_edge]
    brief_html = render_brief(brief, now, quotes, brief_mom, brief_fx, disclosures, panel, extras.get("calendar"),
                              extras.get("brief_dates"), extras.get("graded"), extras.get("moved"), extras.get("started"))
    # 기사 상세(패널) 데이터는 페이지에 넣지 않고 docs/detail.json으로 따로 씀 → 첫 화면 용량 절반 이하
    global LAST_DETAIL, LAST_DETAIL_OLD
    cut = now - timedelta(hours=DETAIL_RECENT_H)
    old_ids = {ids[id(s)] for s in stories if s.first_published < cut}
    LAST_DETAIL = json.dumps({k: v for k, v in panel.items() if k not in old_ids}, ensure_ascii=False, separators=(",", ":"))
    LAST_DETAIL_OLD = json.dumps({k: v for k, v in panel.items() if k in old_ids}, ensure_ascii=False, separators=(",", ":"))
    names = json.dumps(sorted({s["name"] for s in (stock_list or [])} | (set(DISPLAY.values()) if stock_list else set())), ensure_ascii=False).replace("</", "<\\/")

    used_themes = sorted({t for s in stories for t in s.themes})
    cats = '<option value="">분야</option>' + "".join(
        f'<option value="{key}">{escape(label)}</option>' for key, (label, _) in kw.CATEGORIES.items()
    )
    themes = '<option value="">테마</option>' + "".join(f'<option>{escape(t)}</option>' for t in used_themes)
    n_rel = sum(s.stock_related for s in stories)
    n_mom = sum(s.momentum >= MOM_MIN for s in stories)
    n_dom = sum(not s.is_world for s in stories)
    n_un = sum(s.unclassified for s in stories)

    return f"""<!doctype html>
<html lang="ko">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="color-scheme" content="light">
<link rel="icon" href="icon.svg" type="image/svg+xml">
<link rel="apple-touch-icon" href="icon-180.png">
<link rel="manifest" href="manifest.webmanifest">
<meta name="theme-color" content="#f5f5f7">
<title>증시 뉴스 · {md(now)} {now:%H:%M}</title>
<link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
<link rel="stylesheet" href="https://fonts.googleapis.com/css2?family=Noto+Serif+KR:wght@400;500;600;700;800&display=swap">
<style>{CSS}</style>
</head>
<body>
<header class="bar">
  <div class="bar-row">
    <span class="logo">증시 뉴스</span>
    <button id="mk" class="mk" type="button" title="시장 지표 펼치기">{market_button(quotes)}</button>
    <nav class="seg" id="scope"><span class="seg-thumb" aria-hidden="true"></span>
      <div class="grp" data-group="kr">
        <button class="gbtn on" type="button" data-group="kr">국내 <b class="gsub">주식 관련</b><i class="gcaret" title="세부 보기 고르기">▾</i></button>
        <div class="gmenu" hidden>
          <button data-scope="rel" type="button">주식 관련<span>{n_rel:,}</span></button>
          <button data-scope="mom" type="button" title="테마주 단기 모멘텀 재료">모멘텀<span>{n_mom:,}</span></button>
          <button data-scope="dom" type="button">국내 전체<span>{n_dom:,}</span></button>
          <button data-scope="un" type="button" title="AI가 아직 판별하지 못한 기사">미분류<span>{n_un:,}</span></button>
          <button data-scope="watch" type="button">관심 종목<span id="watchcount">0</span></button>
        </div>
      </div>
      <div class="grp" data-group="fx">
        <button class="gbtn" type="button" data-group="fx">해외 <b class="gsub">원문 속보</b><i class="gcaret" title="세부 보기 고르기">▾</i></button>
        <div class="gmenu" hidden>
          <button data-scope="fx" type="button" title="영문 원문 기계 번역 · 국내 증시 영향 있는 것만">원문 속보<span>{fx_hot or len(fx):,}</span></button>
          <button data-scope="world" type="button" title="국내 언론이 정리한 해외 핵심 20건">핵심 정리<span>{len(world)}</span></button>
        </div>
      </div>
      <button class="gbtn" data-scope="brief" type="button" title="AI 아침 브리핑 (수집 기사 기반)">브리핑</button>
      <button class="gbtn" data-scope="pb" type="button" title="가상 고객 포트폴리오에 닿는 뉴스 (PB 연습용)">고객</button>
      <button class="gbtn" data-scope="flow" type="button" title="모멘텀 성과·테마 흐름·지난 날짜">복기</button>
    </nav>
    <div class="ctl">
      <label class="search"><svg viewBox="0 0 20 20" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="9" cy="9" r="6"/><path d="m14 14 4 4"/></svg><input id="q" type="search" placeholder="종목·키워드 검색"></label>
      <button id="filterbtn" class="icon-btn" type="button" title="정렬·분야·테마" aria-label="정렬·분야·테마 필터" aria-expanded="false"><svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"><path d="M3 5h14M6 10h8M8.5 15h3"/></svg></button>
      <select id="catsel" title="분야">{cats}</select>
      <select id="theme" title="테마">{themes}</select>
      <select id="sort" title="{SORT_TIP}"><option value="score" title="{SORT_TIP}">영향순</option><option value="buzz" title="몇 곳이 보도했나">보도순</option><option value="time">최신순</option></select>
      <button id="newonly" class="pill new" type="button" hidden>NEW <span id="newcount"></span></button>
      <span id="shown" class="shown"></span>
      <button id="watchbtn" class="icon-btn" type="button" title="관심종목 설정" aria-label="관심종목 설정">☆</button>
      <button id="live" class="pill live" type="button" aria-live="polite" aria-label="새 기사 불러오기" hidden></button>
      <button id="refresh" class="icon-btn" type="button" title="새로고침 (새 수집 결과 확인)" aria-label="새로고침">↻</button>
    </div>
  </div>
</header>

{render_market(quotes, now)}

<div id="watchbox" class="watchbox" hidden>
  <div class="wb-in">
    <input id="watchin" list="stocknames" placeholder="종목명 입력 후 Enter (예: 삼성전자)">
    <datalist id="stocknames"></datalist>
    <div id="watchlist" class="wb-list"></div>
    <p class="note">관심종목이 나온 뉴스는 왼쪽에 진한 막대로 표시되고 '관심 종목' 보기에 모임 · 이 브라우저에만 저장</p>
  </div>
</div>

<div class="wrap open">
  <main>
    <p class="stamp"><b id="lag" data-days="{trading_days(now)}" hidden></b>{render_warns(extras.get("warns"))}<span title="구글 검색까지 모두 새로 수집">마지막 전체 수집 <b>{stamp(extras.get("full_at"))}</b></span><span title="언론사 RSS만 새로 수집">마지막 빠른 갱신 <b>{stamp(extras.get("quick_at"))}</b></span></p>
    {render_since(extras.get("since"))}
    {render_disclosures(disclosures or [], moves or {})}
    {brief_html}
    {render_pb(extras.get("pb"), now, set(panel))}
    <div id="list">{rows}</div>
    {render_hot(extras.get("hot"))}
    {render_earlier(extras.get("earlier"))}
    <div id="foreign" hidden>
      <p class="wnote">로이터·블룸버그·WSJ 등 영문 원문 AI 번역{f" · 번역 대기 {fx_pending}건" if fx_pending else ""}</p>
      <div id="fxlist">{fx_rows or '<p class="empty">아직 번역된 해외 원문 없음 — 다음 수집 때 채워짐</p>'}</div>
    </div>
    <div id="world" hidden>
      <p class="wnote">여러 언론사가 다룬 해외 뉴스 상위 {len(world)}건</p>
      <div class="wgrid">{world_cards}</div>
    </div>
    {render_flow(theme_log or {}, archive_dates or [], now, perf, extras)}
    <p class="empty" id="empty" hidden>조건에 맞는 뉴스 없음</p>
    {render_info(statuses, n_articles, n_ai, stories, now, window_hours)}
  </main>
  <aside id="panel">
    <button id="close" class="close" type="button" title="선택 해제 (Esc)" hidden>✕</button>
    <div id="pbody"></div>
  </aside>
</div>
<script>const GENERATED = {json.dumps(now.isoformat())}; const DATA = {{}}; const DETAIL_URL = {json.dumps("detail.json?v=" + now.strftime("%Y%m%d%H%M%S"))}; const STOCK_NAMES = {names}; const SORT_TIP = {json.dumps(SORT_TIP, ensure_ascii=False)};{JS}</script>
</body>
</html>"""


CSS = """
:root{
  --bg:#fff;--soft:#f7f8fa;--soft2:#f2f4f6;--text:#191f28;--sub:#4e5968;--faint:#8b95a1;--line:#eceef1;
  --accent:#3182f6;--accent-soft:#e8f3ff;--up:#f04452;--down:#3182f6;--big:#fff4e0;--star:#ffb000;--new:#f04452;
  --shadow:0 1px 2px rgba(0,27,55,.06),0 4px 16px rgba(0,27,55,.05);
}
*{box-sizing:border-box}
[hidden]{display:none!important}
html,body{margin:0;background:var(--bg);color:var(--text)}
body{font-family:"Pretendard Variable",Pretendard,-apple-system,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;
  font-size:14.5px;line-height:1.5;-webkit-font-smoothing:antialiased;letter-spacing:-.01em}
button,input,select{font:inherit;color:inherit;letter-spacing:inherit}
.up{color:var(--up)}.down{color:var(--down)}

/* 상단 바 */
.bar{position:sticky;top:0;z-index:10;background:rgba(255,255,255,.96);backdrop-filter:blur(8px);
  border-bottom:1px solid var(--line)}
.bar-row{display:flex;flex-wrap:wrap;align-items:center;gap:8px 10px;padding:9px 20px}
@media (min-width:1101px){
  .bar-row{flex-wrap:nowrap}
  .seg{flex:0 1 auto;min-width:0;overflow-x:auto;scrollbar-width:none}
  .ctl{flex:1 1 auto;min-width:0;flex-wrap:nowrap}
  .ctl input{flex:1 1 120px;min-width:90px}
  .ctl select{flex:0 0 auto;max-width:118px}
  .updated{font-size:11.5px}
}
@media (min-width:1101px) and (max-width:1380px){ .logo,.updated{display:none} .seg button span{display:none} }
.bar-row.sub{padding:0 20px 8px}
.logo{font-weight:800;font-size:16px;letter-spacing:-.03em;margin-right:4px}
.mk{display:flex;align-items:center;gap:6px;border:1px solid var(--line);background:var(--bg);border-radius:10px;
  padding:5px 12px;cursor:pointer;font-size:13px;white-space:nowrap;font-variant-numeric:tabular-nums}
.mk:hover{background:var(--soft)}
.mk .mk-l{color:var(--faint)}
.mk i{font-style:normal;font-size:12.5px}
.caret{color:var(--faint);font-size:11px;transition:transform .15s;transform:rotate(-90deg)}
.mk.open .caret{transform:none}
.bigc{background:var(--big);color:#b25e00;border-radius:6px;padding:0 6px;font-size:11.5px;font-weight:600}
.seg{display:flex;gap:2px;background:var(--soft2);border-radius:10px;padding:3px}
.seg button{border:0;background:none;border-radius:8px;padding:4px 12px;font-size:13.5px;cursor:pointer;color:var(--sub);font-weight:500}
.seg button span{color:var(--faint);font-size:11.5px;margin-left:5px;font-variant-numeric:tabular-nums}
.seg button.on{background:var(--bg);color:var(--text);font-weight:700;box-shadow:0 1px 3px rgba(0,27,55,.1)}
.ctl{display:flex;gap:6px;align-items:center;flex:1 1 360px;justify-content:flex-end}
#catsel,#theme,#sort{cursor:pointer}
.ctl input,.ctl select{font-size:13px;padding:6px 10px;border:1px solid var(--line);border-radius:8px;background:var(--bg)}
.ctl input{flex:0 1 230px;min-width:0}
.ctl input:focus,.ctl select:focus,.wb-in input:focus{outline:2px solid var(--accent-soft);border-color:var(--accent)}
.pill{border:1px solid var(--line);background:var(--bg);border-radius:999px;padding:5px 12px;font-size:12.5px;cursor:pointer;color:var(--sub);white-space:nowrap}
.pill:hover{background:var(--soft)}
.pill.new{color:var(--new);font-weight:700;border-color:#ffd6da}
.pill.new.on{background:var(--new);color:#fff}
.icon-btn{border:1px solid var(--line);background:var(--bg);border-radius:999px;width:30px;height:30px;
  font-size:16px;line-height:1;cursor:pointer;color:var(--sub);flex:0 0 auto}
.icon-btn:hover{background:var(--soft)}
.icon-btn.spin{animation:spin .8s linear infinite}
@keyframes spin{to{transform:rotate(360deg)}}
.toast{position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#191f28;color:#fff;font-size:13px;
  padding:8px 14px;border-radius:999px;z-index:50;transition:opacity .3s}
.toast.out{opacity:0}
.pill.live{background:var(--accent);border-color:var(--accent);color:#fff;font-weight:700;animation:pulse 2s ease-in-out 3}
@keyframes pulse{50%{box-shadow:0 0 0 6px var(--accent-soft)}}
.updated,.shown{color:var(--faint);font-size:12px;white-space:nowrap;font-variant-numeric:tabular-nums}
.chips{display:flex;gap:6px;overflow-x:auto;scrollbar-width:none;flex:1}
.chip{flex:0 0 auto;border:1px solid var(--line);background:var(--bg);color:var(--sub);border-radius:999px;padding:3px 12px;font-size:12.5px;cursor:pointer}
.chip:hover{background:var(--soft)}
.chip.on{background:var(--text);border-color:var(--text);color:#fff}

/* 시장 지표 */
#market{background:var(--soft);border-bottom:1px solid var(--line);padding:14px 20px}
.mgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(250px,1fr));gap:10px}
.mcard{background:var(--bg);border-radius:12px;padding:10px 14px;box-shadow:var(--shadow)}
.mcard h3{margin:0 0 4px;font-size:12px;color:var(--faint);font-weight:600}
.mq{display:grid;grid-template-columns:1fr auto 72px 34px;gap:6px;align-items:baseline;font-size:13px;padding:2px 0;font-variant-numeric:tabular-nums}
.mq .mv{font-weight:700}
.mq i{font-style:normal;text-align:right;font-size:12.5px}
.mq small{text-align:right;color:var(--faint);font-size:11px}
.mq.big{background:var(--big);border-radius:6px;margin:0 -6px;padding:2px 6px}
.mq.stale,.mq.missing{opacity:.45}
.mq.missing{grid-template-columns:1fr auto}
.mq.missing .mv{font-weight:400;font-size:12px;color:var(--faint)}
.note{margin:8px 0 0;font-size:11.5px;color:var(--faint)}
.mflow h3 small{font-weight:400;margin-left:4px}
.fl-row{display:grid;grid-template-columns:44px repeat(3,1fr);gap:6px;align-items:baseline;padding:3px 0;font-size:13px;font-variant-numeric:tabular-nums}
.fl-row+.fl-row{border-top:1px dashed var(--line)}
.fl-m{font-weight:600}
.fv{font-weight:700;text-align:right;white-space:nowrap}
.fv small{display:block;font-size:10.5px;font-weight:500;color:var(--faint)}
.fl-link{display:inline-block;margin:4px 0 2px;color:var(--accent);font-weight:600;font-size:13px;text-decoration:none}
.fl-link:hover{text-decoration:underline}
.fl-src a:hover{color:var(--accent)}

/* 관심종목 설정 */
.watchbox{border-bottom:1px solid var(--line);background:var(--soft);padding:12px 20px}
.wb-in input{width:min(360px,100%);padding:8px 12px;border:1px solid var(--line);border-radius:8px;font-size:14px}
.wb-list{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.wb-list span{background:var(--accent-soft);color:var(--accent);border-radius:999px;padding:3px 6px 3px 12px;font-size:13px;font-weight:600}
.wb-list button{border:0;background:none;color:var(--accent);cursor:pointer;padding:0 4px}

/* 목록 */
.wrap{display:grid;grid-template-columns:minmax(0,1fr)}
.wrap.open{grid-template-columns:minmax(0,1fr) min(42vw,640px)}
main{min-width:0}
.div{position:sticky;top:var(--bar-h,92px);z-index:2;background:var(--soft);padding:7px 20px;
  font-size:12px;font-weight:700;color:var(--sub);border-bottom:1px solid var(--line)}
.row{position:relative;display:grid;grid-template-columns:42px 14px minmax(0,1fr) auto;align-items:center;column-gap:10px;
  padding:0 20px;min-height:38px;border-bottom:1px solid var(--line);cursor:pointer;transition:background .08s}
.row:hover{background:var(--soft)}
.row.sel{background:var(--accent-soft)}
.row.watch::before{content:"";position:absolute;left:0;top:6px;bottom:6px;width:3px;border-radius:0 3px 3px 0;background:var(--accent)}
.tm.ago{color:#b0b8c1}
.tm{color:var(--faint);font-size:12.5px;font-variant-numeric:tabular-nums;line-height:1.1}
.st{color:var(--star);font-size:12px;text-align:center}
.ti{min-width:0;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;padding:8px 0;font-weight:500}
.top .ti{font-weight:700}
.row.read .ti{color:var(--faint);font-weight:400}
.row.old .ti{color:var(--faint)}
.row.new .tm::after{content:"NEW";display:block;font-size:9.5px;font-weight:800;color:var(--new);margin-top:1px}
.meta{display:grid;grid-template-columns:154px 64px 34px;gap:8px;align-items:center;white-space:nowrap}
.m-stock{display:flex;justify-content:flex-end;min-width:0;overflow:hidden}
.m-stock .sk{max-width:100%;overflow:hidden;text-overflow:ellipsis}
.m-cat{display:flex;justify-content:flex-start;min-width:0;overflow:hidden}
.sk{font-size:12px;color:var(--accent);background:var(--accent-soft);padding:1px 8px;border-radius:6px;font-weight:600}
.n{color:var(--faint);font-size:12px;font-variant-numeric:tabular-nums;min-width:32px;text-align:right}
.oldb{font-size:11.5px;color:#c77400;font-weight:600}


/* 해외 핵심 */
#world{padding:16px 20px 8px}
.wnote{margin:0 0 12px;color:var(--faint);font-size:12.5px}
.wgrid{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,420px),1fr));gap:12px}
.wcard{background:var(--bg);border:1px solid var(--line);border-radius:14px;padding:16px 18px;cursor:pointer;transition:box-shadow .12s,border-color .12s}
.wcard:hover{box-shadow:var(--shadow);border-color:transparent}
.wcard.sel{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.wcard.read h3{color:var(--faint)}
.wtop{display:flex;align-items:center;gap:8px;margin-bottom:6px}
.wrank{font-weight:800;color:var(--accent);font-size:14px;min-width:18px}
.wcat{font-size:12px;font-weight:700;border-radius:6px;padding:1px 8px;background:var(--soft2);color:var(--sub)}
.wmeta{color:var(--faint);font-size:12px;margin-left:auto;font-variant-numeric:tabular-nums}
.wcard h3{margin:0;font-size:16px;line-height:1.45;font-weight:700}
.wl{margin:6px 0 0;color:var(--sub);font-size:13.5px;line-height:1.6;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden}

/* 테마 흐름 */
#flow{padding:16px 20px 8px;max-width:1280px}
.fl-note{margin:0 0 12px;color:var(--faint);font-size:12.5px}
.fl-card{border:1px solid var(--line);border-radius:14px;padding:16px 18px;margin-bottom:14px}
.fl-card h2{font-size:15px;margin:0 0 12px}
.fl-cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(320px,1fr));gap:8px 28px}
.fl-cols h3{font-size:13px;margin:0 0 6px;color:var(--sub)}
.fl-cols h3 small{color:var(--faint);font-weight:400;margin-left:6px}
.fl-none{color:var(--faint);font-size:13px;margin:4px 0}
.fb{display:grid;grid-template-columns:88px minmax(0,1fr) 40px 64px;align-items:center;gap:8px;padding:4px 0;font-size:13px}
.fb-n{font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.fb-track{height:10px;background:var(--soft2);border-radius:4px;overflow:hidden}
.fb-bar{display:block;height:100%;border-radius:0 4px 4px 0}
.fb-bar.up{background:var(--up)}.fb-bar.down{background:var(--down)}.fb-bar.seq{background:#3987e5}
.fb-v{text-align:right;font-weight:700;font-variant-numeric:tabular-nums}
.fb-sub{color:var(--faint);font-size:11.5px;font-variant-numeric:tabular-nums}
.hm-wrap{overflow-x:auto}
.hm{border-collapse:separate;border-spacing:2px;font-variant-numeric:tabular-nums}
.hm th{font-size:11.5px;color:var(--faint);font-weight:600;padding:2px 4px;white-space:nowrap}
.hm thead th{text-align:center;line-height:1.2}
.hm thead th small{display:block;font-weight:400}
.hm thead th.today{color:var(--accent)}
.hm thead th.we{color:var(--faint)}
.hm th.rt{text-align:right;color:var(--sub);font-size:12.5px;padding-right:8px}
.hm td{width:40px;min-width:40px;height:28px;text-align:center;font-size:12px;font-weight:600;border-radius:4px;cursor:default}
.hm td:hover{outline:2px solid var(--text);outline-offset:-1px}
.hm td.z{background:var(--soft);color:#c4cad1;font-weight:400}
.hm td.nd{background:repeating-linear-gradient(45deg,var(--soft),var(--soft) 3px,#fff 3px,#fff 6px)}
.hm-legend{display:flex;align-items:center;gap:3px;margin-top:10px;font-size:11.5px;color:var(--faint)}
.hm-legend i{display:inline-block;width:18px;height:10px;border-radius:2px}
.hm-legend span{margin:0 4px}
.hm-legend .hm-k{margin-left:12px}
.hm-legend i.nd{background:repeating-linear-gradient(45deg,var(--soft),var(--soft) 3px,#fff 3px,#fff 6px);border:1px solid var(--line)}
.arch{display:flex;flex-wrap:wrap;gap:6px}
.arch a{border:1px solid var(--line);border-radius:8px;padding:3px 10px;font-size:12.5px;color:var(--sub);text-decoration:none;font-variant-numeric:tabular-nums}
.arch a:hover{border-color:var(--accent);color:var(--accent)}

/* 오른쪽 패널 */
#panel{position:sticky;top:var(--bar-h,92px);height:calc(100vh - var(--bar-h,92px));overflow-y:auto;
  border-left:1px solid var(--line);background:var(--bg);padding:28px 30px 36px;box-shadow:-12px 0 32px rgba(0,27,55,.04)}
.p-empty{height:100%;min-height:50vh;display:flex;flex-direction:column;align-items:center;justify-content:center;
  text-align:center;color:var(--faint)}
.p-empty-ic{font-size:34px;opacity:.5;margin-bottom:10px}
.p-empty p{margin:0 0 6px;font-size:14px;color:var(--sub)}
.p-empty small{font-size:12px}
.close{position:absolute;right:14px;top:12px;border:0;background:var(--soft2);border-radius:8px;width:30px;height:30px;
  font-size:13px;color:var(--sub);cursor:pointer}
.close:hover{background:var(--line)}
.p-tags{display:flex;flex-wrap:wrap;gap:5px;margin-bottom:10px}
.p-tags span{font-size:12px;background:var(--soft2);color:var(--sub);padding:2px 9px;border-radius:6px;font-weight:500}
.p-tags .rel{background:var(--accent);color:#fff;font-weight:700}
#panel h2{font-size:21px;line-height:1.45;margin:0 36px 8px 0;letter-spacing:-.02em}
.p-meta{font-size:12.5px;color:var(--faint);margin-bottom:18px}
.p-meta b{color:var(--sub);font-weight:600}
.p-meta .oldb{margin-left:6px}
.cat{font-size:12px;color:#c2410c;font-weight:700;overflow:hidden;text-overflow:ellipsis}
.cat::before{content:"● ";font-size:7px;vertical-align:2px}
.sk i{font-style:normal;font-weight:700;margin-left:2px}
.p-mom{background:linear-gradient(180deg,#fff7ed,#fff);border:1px solid #fed7aa;border-radius:12px;padding:12px 16px;margin:0 0 14px}
.p-mom h3{color:#c2410c!important;margin:0 0 6px!important}
.p-mom h3 small{color:var(--faint);font-weight:400;margin-left:8px}
.p-mom ul{margin:0;padding-left:18px}
.p-mom li{font-size:13.5px;line-height:1.7;color:#333d4b}
.p-moves{display:flex;flex-wrap:wrap;gap:6px;margin-top:8px}
.p-moves span{background:#fff;border:1px solid var(--line);border-radius:8px;padding:2px 10px;font-size:13px;font-weight:700;font-variant-numeric:tabular-nums}
.p-moves-note{display:block;color:var(--faint);font-size:11.5px;margin-top:4px}
.sk.cand{background:#fff;border:1px dashed #a8c8ff;color:var(--sub)}
.sk.cand::before{content:attr(data-cand) " ";font-weight:500;color:var(--faint);font-size:11px}
.row.fb-down .ti{color:var(--faint);text-decoration:line-through;text-decoration-color:#d0d5dc}
.p-fb{display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin:18px 0 0;padding-top:14px;border-top:1px solid var(--line);font-size:13px;color:var(--sub)}
.fbb{border:1px solid var(--line);background:var(--bg);border-radius:999px;padding:4px 12px;font-size:13px;cursor:pointer}
.fbb.on{background:var(--accent-soft);border-color:var(--accent);color:var(--accent);font-weight:700}
.disc{padding:12px 20px 4px;border-bottom:1px solid var(--line);background:#fbfcfe}
.disc h2{font-size:14px;margin:0 0 8px}.disc h2 small,.brief h2 small,.fl-card h2 small{font-size:11.5px;color:var(--faint);font-weight:400;margin-left:6px}
.disc-cols{display:grid;grid-template-columns:repeat(auto-fit,minmax(300px,1fr));gap:4px 20px}
.disc h3{font-size:12px;color:var(--faint);margin:2px 0 4px}
.disc ul{list-style:none;margin:0 0 8px;padding:0}
.disc li{display:flex;flex-wrap:wrap;align-items:baseline;gap:4px 6px;padding:4px 0;border-bottom:1px dashed var(--line);font-size:13px}
.disc li b{font-weight:700}.disc li i{font-style:normal;font-weight:700;font-size:12px}
.disc li a{color:var(--sub);text-decoration:none;flex:1 1 100%;font-size:12.5px}.disc li a:hover{color:var(--accent)}
.disc li small{color:var(--faint);font-size:11px}
.dt{font-size:11.5px;font-weight:700;border-radius:5px;padding:0 6px}
.dt.pos{background:#ffeef0;color:#d22030}.dt.neg{background:#e8f3ff;color:#1b64da}.dt.neu{background:var(--soft2);color:var(--sub)}
.brief{padding:18px 20px 40px;max-width:980px}
.b-head{display:flex;align-items:baseline;gap:12px;flex-wrap:wrap;margin-bottom:12px}
.b-head h2{margin:0;font-size:19px;letter-spacing:-.3px}.b-head h2 span{color:var(--sub);font-weight:500;font-size:15px;margin-left:6px}
.b-head p{margin:0;color:var(--faint);font-size:12px}
.b-concl{background:var(--ink);color:#f2f3f5;border-radius:14px;padding:14px 18px;margin-bottom:12px}
.b-concl small{color:#a9aeb6;font-size:11.5px;font-weight:600;letter-spacing:.3px}
.b-concl p{margin:4px 0 0;font-size:16px;font-weight:600;line-height:1.55}
.bboard{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px}
.bcol{background:var(--soft);border-radius:10px;padding:8px 10px}
.bcol h4{margin:0 0 4px;font-size:11.5px;color:var(--faint);font-weight:600}
.bq{display:grid;grid-template-columns:minmax(0,1fr) auto 62px;gap:6px;font-size:12.5px;padding:2px 0;font-variant-numeric:tabular-nums}
.bq span{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;color:var(--sub)}.bq b{font-weight:600}.bq i{font-style:normal;text-align:right}
.sigt{width:100%;border-collapse:collapse;font-size:13px}
.sigt td{padding:6px 4px;border-top:1px solid var(--line)}.sigt tr:first-child td{border-top:0}
.sigt td:first-child{font-weight:600;width:150px}.sigt td:nth-child(2){width:56px}
.sigt .why{color:var(--faint);font-size:12px;font-variant-numeric:tabular-nums}
.sig{display:inline-block;font-size:11.5px;font-weight:700;padding:1px 8px;border-radius:999px}
.sig.up{background:#fdecee;color:var(--up)}.sig.down{background:#e9f1fd;color:var(--down)}.sig.flat{background:var(--soft2);color:var(--sub)}
.b-sub{font-size:12px;font-weight:700;color:var(--sub);margin:10px 0 4px}
.b-list{list-style:none;margin:0;padding:0}
.b-list li{display:flex;gap:10px;align-items:baseline;justify-content:space-between;padding:6px 0;border-top:1px solid var(--line);font-size:14px}
.b-list li:first-child{border-top:0}
.b-list em{font-style:normal;color:var(--faint);font-size:12px;white-space:nowrap}
.ref.link{background:none;padding:0;font-size:14px;color:var(--text);text-align:left;cursor:pointer;line-height:1.5}
.ref.link:hover{text-decoration:underline;background:none;color:var(--text)}
.b-disc{list-style:none;margin:0;padding:0}
.b-disc li{display:grid;grid-template-columns:120px 92px minmax(0,1fr);gap:8px;padding:5px 0;border-top:1px solid var(--line);font-size:13px;align-items:baseline}
.b-disc li:first-child{border-top:0}
.b-disc a{color:var(--text);font-weight:600}.b-disc .dt{font-size:12px;font-weight:600}.b-disc em{font-style:normal;color:var(--faint);font-size:12px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
@media (max-width:760px){.bboard{grid-template-columns:1fr}.b-disc li{grid-template-columns:96px 80px}.b-disc em{display:none}
  .sigt td:first-child{width:auto}.b-list li{flex-direction:column;gap:2px}}
.brief h2{font-size:17px;margin:0 0 12px}
.b-sec{border:1px solid var(--line);border-radius:14px;padding:12px 16px;margin-bottom:12px}
.b-sec h3{margin:0 0 8px;font-size:14px;color:var(--text)}
.b-sec h3 small{font-size:11.5px;color:var(--faint);font-weight:400;margin-left:6px}
.b-sec ul{margin:0;padding-left:18px}.b-sec li{font-size:14.5px;line-height:1.75;color:#333d4b}
.ref{border:0;background:var(--soft2);color:var(--sub);border-radius:5px;font-size:11px;padding:0 6px;cursor:pointer;vertical-align:1px}
.ref:hover{background:var(--accent-soft);color:var(--accent)}
.pf-row{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:10px;margin-bottom:10px}
.pf{background:var(--soft);border-radius:12px;padding:10px 14px;display:flex;flex-direction:column;gap:2px}
.pf small{color:var(--faint);font-size:12px}.pf b{font-size:22px;font-variant-numeric:tabular-nums}
.pf span{font-size:12px;color:var(--sub)}
.pf-h{font-size:13px;color:var(--sub);margin:12px 0 4px}
.pf-t{width:100%;border-collapse:collapse;font-size:12.5px}
.pf-t th,.pf-t td{padding:4px 6px;border-bottom:1px solid var(--line);text-align:left}
.pf-t .num{text-align:right;font-variant-numeric:tabular-nums}
.pf-t .ti2{max-width:360px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;color:var(--sub)}
.p-sum{background:linear-gradient(180deg,#f3f8ff,#fff);border:1px solid #d6e6ff;border-radius:12px;padding:12px 16px;margin:0 0 18px}
.p-sum h3{color:var(--accent)!important;margin:0 0 6px!important}
.p-sum h3 small{color:var(--faint);font-weight:400;margin-left:8px}
.p-sum ul{margin:0;padding-left:18px}
.p-sum li{font-size:14.5px;line-height:1.7;color:#333d4b;margin:2px 0}
.p-lead{font-size:15.5px;line-height:1.8;margin:0 0 20px;color:#333d4b}
.p-none{font-size:13.5px;color:var(--faint);margin:0 0 20px;background:var(--soft);border-radius:10px;padding:12px 14px}
.p-box{background:var(--soft);border-radius:12px;padding:12px 14px;margin:0 0 20px}
.p-box h3{margin:0 0 6px}
.p-stocks{display:flex;flex-wrap:wrap;gap:6px}
.p-stocks a{background:var(--bg);border:1px solid var(--line);border-radius:8px;padding:3px 10px;font-size:13px;color:var(--text);text-decoration:none;font-weight:600}
.p-stocks a small{color:var(--faint);font-weight:400;margin-left:4px}
.p-stocks a:hover{border-color:var(--accent);color:var(--accent)}
.p-ai{font-size:13.5px;color:var(--sub);margin-top:8px}
.p-ai b{color:var(--text)}
.p-ai small{display:block;color:var(--faint);font-size:11.5px;margin-top:2px}
#panel h3{font-size:12.5px;color:var(--faint);margin:0 0 8px;font-weight:600}
.p-arts{list-style:none;margin:0 0 24px;padding:0}
.p-arts li{padding:8px 0;border-bottom:1px solid var(--line)}
.p-arts li:last-child{border-bottom:0}
.p-arts a{color:var(--text);text-decoration:none;font-size:14px}
.p-arts a:hover{color:var(--accent)}
.p-arts small{display:block;color:var(--faint);font-size:11.5px;margin-bottom:1px}
.p-src{border-top:1px solid var(--line);padding-top:16px}
.p-src a.url{display:block;word-break:break-all;color:var(--accent);font-size:13px;margin:2px 0 12px;text-decoration:none}
.p-src a.url:hover{text-decoration:underline}
.p-src .via{color:var(--faint);font-size:12.5px;margin:0 0 12px}
.p-src a.open{display:inline-block;background:var(--accent);color:#fff;text-decoration:none;border-radius:10px;padding:9px 18px;font-size:14px;font-weight:700}
.p-src a.open:hover{background:#1b64da}

.empty{text-align:center;color:var(--faint);padding:32px}
.info{margin:20px;font-size:12.5px;color:var(--faint)}
.info summary{cursor:pointer}
.info table{border-collapse:collapse;margin:8px 0;width:100%;max-width:980px}
.info td,.info th{text-align:left;padding:4px 6px;border-bottom:1px solid var(--line);vertical-align:top}
.info .num{text-align:right;font-variant-numeric:tabular-nums}
.info tr.fail td{color:var(--up)}


/* ---------- 2단 탭 ---------- */
#scope{overflow:visible!important}
.grp{position:relative}
.gbtn{border:0;background:none;border-radius:9px;padding:5px 12px;font-size:13.5px;cursor:pointer;color:var(--sub);font-weight:500;white-space:nowrap}
.gbtn:hover:not(.on){color:var(--text)}
.gbtn.on{background:var(--bg);color:var(--text);font-weight:700;box-shadow:0 1px 2px rgba(0,27,55,.08),0 2px 8px rgba(0,27,55,.06)}
.gsub{font-weight:700;color:var(--accent);margin-left:4px}
.gbtn:not(.on) .gsub{color:var(--faint);font-weight:500}
.gcaret{font-style:normal;font-size:10px;color:var(--faint);margin-left:4px;display:inline-block;transition:transform .12s}
.grp.open .gcaret{transform:rotate(180deg)}
.gmenu{position:absolute;top:calc(100% + 6px);left:0;z-index:30;min-width:170px;background:#fff;border:1px solid var(--line);
  border-radius:12px;box-shadow:0 10px 30px rgba(0,27,55,.12);padding:5px}
.gmenu button{display:flex;justify-content:space-between;align-items:center;gap:12px;width:100%;border:0;background:none;
  border-radius:8px;padding:8px 10px;font-size:13.5px;cursor:pointer;color:var(--text);text-align:left}
.gmenu button:hover{background:var(--soft)}
.gmenu button.on{background:var(--accent-soft);color:var(--accent);font-weight:700}
.gmenu button span{color:var(--faint);font-size:12px;font-variant-numeric:tabular-nums}
/* 해외 원문 */
#foreign{padding:0}
#foreign .wnote{padding:10px 20px 6px;margin:0}
.fx-h{padding:14px 20px 6px;font-size:13px;font-weight:700;color:var(--text);border-bottom:1px solid var(--line);background:var(--soft)}
.fx-h small{font-weight:400;color:var(--faint);margin-left:8px;font-size:11.5px}
.frow .meta{grid-template-columns:96px 92px 34px!important}
.lag{font-size:11.5px;font-weight:600;white-space:nowrap}
.lag.new{color:var(--text)}
.lag.new::before{content:"";display:inline-block;width:6px;height:6px;border-radius:50%;background:var(--text);margin-right:5px;vertical-align:1px}
.lag.fast{color:var(--sub)}
.lag.done{color:var(--faint);font-weight:400}
.p-dom{background:var(--soft);border-radius:10px;padding:10px 12px;font-size:13px;margin:10px 0;color:var(--sub);line-height:1.55}
.p-dom b{color:var(--text);margin-right:2px}
.ref.link.sm{font-size:13px;color:var(--text);text-decoration:underline;text-underline-offset:2px}
.p-why{background:var(--ink);color:#eceef1;border-radius:10px;padding:10px 14px;margin:10px 0}
.p-why small{color:#a3a9b1;font-size:11px;font-weight:600}.p-why p{margin:3px 0 0;font-size:14px;line-height:1.6;font-weight:500}
.p-sum li.imp{font-weight:600}
.p-cands{display:flex;flex-wrap:wrap;gap:6px}.p-box h3 small{font-weight:400;color:var(--faint)}
.p-tags .key{background:var(--text)!important;color:#fff!important}
.frow{grid-template-columns:42px 92px minmax(0,1fr) auto!important}
.src{font-size:11.5px;font-weight:700;color:var(--sub);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.p-en{color:var(--faint);font-size:13px;line-height:1.6;margin:0 0 12px;font-style:italic}

/* ---------- 디자인 다듬기 ---------- */
::-webkit-scrollbar{width:9px;height:9px}
::-webkit-scrollbar-thumb{background:#d7dce2;border-radius:9px;border:2px solid #fff}
::-webkit-scrollbar-thumb:hover{background:#b9c0c9}
.logo{display:flex;align-items:center;gap:7px}
.logo::before{content:"";width:22px;height:22px;border-radius:6px;background:url(icon.svg) center/cover}
.mk{border-radius:999px}
.seg{padding:3px;border-radius:12px}
.seg button{border-radius:9px;padding:5px 12px;transition:background .12s,color .12s}
.seg button:hover:not(.on){color:var(--text)}
.seg button.on{box-shadow:0 1px 2px rgba(0,27,55,.08),0 2px 8px rgba(0,27,55,.06)}
.search{position:relative;display:flex;align-items:center;flex:1 1 150px;min-width:0;color:var(--faint)}
.search svg{position:absolute;left:10px;pointer-events:none}
.search input{width:100%;padding-left:31px!important}
.ctl input,.ctl select{border-radius:999px;padding:6px 12px;height:32px;transition:border-color .12s}
.ctl select{appearance:none;-webkit-appearance:none;padding-right:28px;background:#fff url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='10' height='6' viewBox='0 0 10 6'%3E%3Cpath d='M1 1l4 4 4-4' fill='none' stroke='%238b95a1' stroke-width='1.6' stroke-linecap='round'/%3E%3C/svg%3E") no-repeat right 11px center}
.ctl select:hover,.ctl input:hover{border-color:#cfd5dc}
.ctl select:disabled{opacity:.4;cursor:default}
.icon-btn{width:32px;height:32px}
/* 목록 */
.row{min-height:42px;column-gap:12px}
.ti{font-size:15px;letter-spacing:-.015em}
.row:hover{background:#f8fafc}
.row.sel{background:var(--accent-soft)}
.row.sel::after{content:"";position:absolute;left:0;top:0;bottom:0;width:3px;background:var(--accent)}
.div{font-size:11.5px;letter-spacing:.02em;color:var(--faint);background:#fafbfc}
.sk{border-radius:999px;padding:1px 9px}
.n{font-size:11.5px}
/* 모멘텀 점수 배지: 모멘텀 보기에서만 */
.mscore{display:none}
body[data-scope="mom"] .row{grid-template-columns:42px 34px minmax(0,1fr) auto}
body[data-scope="mom"] .st{display:none}
body[data-scope="mom"] .mscore{display:inline-flex;align-items:center;justify-content:center;width:30px;height:22px;border-radius:7px;
  font-size:12px;font-weight:800;font-variant-numeric:tabular-nums;
  color:hsl(24 90% calc(55% - var(--h) * 20%));background:hsl(28 100% calc(96% - var(--h) * 10%))}
/* 패널 */
#panel{padding:30px 32px 40px}
#panel h2{font-size:22px;margin-bottom:10px}
.p-box,.p-mom,.p-sum{border-radius:14px}
.p-empty-ic{color:#c9d2dc;opacity:1}
.p-empty p{font-weight:500}
.p-src a.open{border-radius:999px;padding:9px 20px}
/* 해외 카드·복기 카드 */
.wcard,.fl-card,.b-sec{border-radius:16px}
.wcard:hover{transform:translateY(-1px)}
.wcard{transition:box-shadow .12s,border-color .12s,transform .12s}
@media (max-width:760px){
  body[data-scope="mom"] .row{grid-template-columns:38px 30px minmax(0,1fr) auto}
  .logo::before{display:none}
  .search{flex:1 1 110px;min-width:96px}
  .gbtn{padding:5px 9px;font-size:13px}
  .gmenu{left:auto;right:auto}
  .frow{grid-template-columns:38px minmax(0,1fr) auto!important}
  .frow .src{display:none}
  .meta{grid-template-columns:auto 28px;gap:6px}
  .m-cat{display:none}
  .m-stock .sk{max-width:118px}
  .frow .meta{grid-template-columns:auto 28px!important}
  .frow .m-cat{display:block}
  .frow .m-stock{display:none}
  .fx-h{padding:12px 14px 6px}
  .fx-h small{display:block;margin:2px 0 0}
  .ti{font-size:14.5px}
}

/* 모바일 */
@media (max-width:760px){
  /* 상단 바: 검색·정렬·관심·새로고침을 한 줄로 */
  .ctl{flex-wrap:nowrap!important}
  .ctl input{flex:1 1 auto!important;min-width:0}
  #theme{display:none}
  #catsel{flex:0 0 auto;max-width:96px;padding:6px 4px}
  .shown{display:none}
  #newonly{padding:4px 8px;flex:0 0 auto}
  #sort{flex:0 0 auto;max-width:92px;padding:6px 4px}
  #refresh{flex:0 0 auto}
  /* 시장 지표: 그룹 상자 대신 작은 타일 4열로 한눈에 */
  #market{padding:8px}
  .mgrid{grid-template-columns:repeat(4,minmax(0,1fr));gap:5px}
  .mcard{display:contents}
  .mcard h3{display:none}
  .mq{display:flex;flex-direction:column;align-items:flex-start;gap:0;background:var(--bg);border-radius:9px;
    padding:5px 7px;margin:0;box-shadow:var(--shadow);font-size:10.5px;min-width:0;line-height:1.35}
  .mq.missing{display:none}
  .mq span:first-child{color:var(--faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}
  .mq .mv{font-size:13px}
  .mq i{font-size:10.5px;text-align:left}
  .mq small{display:none}
  .mq.big{margin:0;padding:5px 7px}
  .mflow{display:block!important;order:99;grid-column:1/-1;background:var(--bg);border-radius:9px;padding:7px 9px;box-shadow:var(--shadow)}
  .mflow h3{display:block!important;margin:0 0 2px}
  .fl-row{font-size:12px}
  .fl-src{display:none}
  .note{font-size:10px;margin-top:6px}
  /* 패널: 전체 화면, 오른쪽으로 밀어서 닫기 */
  #panel{box-shadow:-8px 0 24px rgba(0,27,55,.12);will-change:transform}
  #panel .close{left:12px;right:auto;width:auto;padding:0 12px;font-size:0}
  #panel .close::before{content:"‹ 목록";font-size:13.5px;font-weight:600}
  .bar-row{padding:8px 12px;gap:6px 8px}
  .bar-row.sub{padding:0 12px 6px}
  .logo{display:none}
  .seg{order:3;width:100%;overflow-x:auto}
  .seg button{padding:4px 10px;white-space:nowrap}
  .ctl{order:4;flex-basis:100%;justify-content:flex-start;flex-wrap:wrap}
  .ctl input{flex:1 1 100%}
  .updated{display:none}
  .wrap.open{grid-template-columns:minmax(0,1fr)}
  #panel{position:fixed;inset:0;z-index:20;height:100vh;border:0;padding:52px 20px 32px;display:none}
  body.panel-on #panel{display:block}
  .row{grid-template-columns:38px minmax(0,1fr) auto;padding:0 12px}
  .st,.cat{display:none}
  .sk + .sk{display:none}
  .top .ti::before{content:"★ ";color:var(--star)}
  .ti{white-space:normal;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;padding:0;margin:9px 0;line-height:1.45}
  .div{padding:7px 12px}
  #world{padding:12px}
}

/* ===== 종이 테마: 따뜻한 미색 바탕 · 종이 카드 · 먹색 글씨 (색은 등락 빨강·파랑과 NEW만) ===== */
:root{--paper:#fbf9f4;--canvas:#f3efe6;--canvas2:#ebe6da;--ink:#2e2a25;--ink2:#4a443c;--text:#2b2824;--sub:#5d574e;--faint:#968e82;
  --line:#e4ded2;--line2:#d6cebf;--soft:#f6f2ea;--soft2:#ece7dc;--bg:var(--paper);
  --accent:#3a352f;--accent-soft:#ece6da;--up:#d23c45;--down:#2f6bc8;--big:#f1e7d3;--new:#d23c45;
  --serif:"Noto Serif KR","Nanum Myeongjo","AppleMyungjo",serif;
  --card-shadow:0 1px 0 rgba(60,50,35,.04),0 1px 3px rgba(60,50,35,.05)}
html,body{background:var(--canvas)}
body{background-image:url("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' width='160' height='160'%3E%3Cfilter id='n'%3E%3CfeTurbulence type='fractalNoise' baseFrequency='.9' numOctaves='2' stitchTiles='stitch'/%3E%3CfeColorMatrix values='0 0 0 0 .35 0 0 0 0 .3 0 0 0 0 .22 0 0 0 .035 0'/%3E%3C/filter%3E%3Crect width='160' height='160' filter='url(%23n)'/%3E%3C/svg%3E")}
main{background:transparent}
::-webkit-scrollbar-thumb{background:#d3cbbb;border-color:var(--canvas)}
::-webkit-scrollbar-thumb:hover{background:#b9af9c}
/* 상단 바: 신문 머리 — 밝은 종이 + 이중 괘선 */
.bar{background:rgba(247,244,237,.97);border-bottom:3px double var(--line2);backdrop-filter:blur(6px)}
.logo{font-family:var(--serif);font-weight:800;font-size:17px;letter-spacing:-.02em;color:var(--ink)}
.mk{background:var(--paper);border-color:var(--line2);color:var(--text)}
.mk:hover{background:#fff}
.bigc{background:var(--big);color:#8a5a12}
.seg{background:var(--canvas2);border:1px solid var(--line)}
.gbtn{color:var(--sub)}
.gbtn:hover:not(.on){color:var(--ink)}
.gbtn.on{background:var(--paper);color:var(--ink);box-shadow:0 1px 2px rgba(60,50,35,.12)}
.gsub{color:var(--ink)}.gbtn:not(.on) .gsub{color:var(--faint)}
.gmenu{background:var(--paper);border-color:var(--line2);box-shadow:0 10px 28px rgba(60,50,35,.14)}
.gmenu button:hover{background:var(--soft)}
.gmenu button.on{background:var(--soft2);color:var(--ink)}
.ctl input,.ctl select{background-color:var(--paper);border-color:var(--line2);color:var(--text)}
.ctl input::placeholder{color:var(--faint)}
.ctl select:hover,.ctl input:hover{border-color:#bfb5a3}
.ctl input:focus,.ctl select:focus,.wb-in input:focus{outline:2px solid var(--soft2);border-color:var(--ink2)}
.pill,.icon-btn{background:var(--paper);border-color:var(--line2);color:var(--sub)}
.pill:hover,.icon-btn:hover{background:#fff}
.pill.new{color:var(--new);border-color:#efc9c9}
.pill.live{background:var(--ink);border-color:var(--ink)}
.chip{background:var(--paper);border-color:var(--line2)}
.chip.on{background:var(--ink);border-color:var(--ink);color:var(--paper)}
#market{background:var(--canvas2);border-bottom:1px solid var(--line2)}
.mcard{background:var(--paper);box-shadow:var(--card-shadow);border:1px solid var(--line)}
.toast{background:var(--ink);color:var(--paper)}
.watchbox{background:var(--canvas2)}
.wb-list span{background:var(--soft2);color:var(--ink)}
.wb-list button{color:var(--ink)}
/* 목록: 기사 한 줄 = 둥근 종이 카드 */
#list,#fxlist{padding:4px 14px 18px}
.div,.fx-h{position:sticky;top:var(--bar-h,92px);z-index:2;background:var(--canvas);border:0;
  padding:12px 6px 6px;font-size:11.5px;font-weight:700;letter-spacing:.06em;color:var(--faint)}
.fx-h{position:static;color:var(--ink);font-size:13px;letter-spacing:0;padding:14px 6px 6px}
.row{background:var(--paper);border:1px solid var(--line);border-radius:11px;margin:0 0 6px;padding:0 14px;
  box-shadow:var(--card-shadow);transition:border-color .1s,background .1s}
.row:hover{background:#fffdf8;border-color:var(--line2)}
.row.sel{background:#fffdf8;border-color:var(--ink2);box-shadow:0 0 0 1px var(--ink2)}
.row.sel::after{display:none}
.row.watch::before{left:-1px;top:8px;bottom:8px;width:3px;background:var(--ink)}
.row.read{background:var(--soft)}
.tm.ago{color:#b6ad9f}
.ti{color:var(--text)}
.sk{color:var(--ink2);background:var(--soft2);font-weight:600}
.sk.cand{background:transparent;color:var(--sub);border:1px dashed var(--line2)}
.cat{color:var(--ink2)}
.st{color:#b8862b}
.top .ti::before{color:#b8862b}
.row.new .tm::after{color:var(--new)}
body[data-scope="mom"] .mscore{color:var(--ink);background:rgba(58,53,47,calc(.07 + var(--h) * .22))}
.lag.new{color:var(--ink)}.lag.new::before{background:var(--new)}
/* 오른쪽 패널: 종이 바탕 + 카드 */
#panel{background:var(--soft);border-left:1px solid var(--line2);box-shadow:none}
#panel h2{font-family:var(--serif);font-weight:700;letter-spacing:-.02em;color:var(--ink)}
.p-box,.p-sum,.p-mom,.p-dom{background:var(--paper);border:1px solid var(--line);box-shadow:var(--card-shadow)}
.p-sum h3,.p-mom h3{color:var(--ink)!important}
.p-lead{color:#3a352f}
.p-none{background:var(--soft2)}
.p-tags span{background:var(--soft2);color:var(--ink2)}
.p-tags .rel,.p-tags .key{background:var(--ink)!important;color:var(--paper)!important}
.p-why{background:var(--canvas2);color:var(--text);border-left:3px solid var(--ink)}
.p-why small{color:var(--faint)}
.p-src a.url{color:var(--ink2)}
.p-src a.open{background:var(--ink);color:var(--paper)}
.p-src a.open:hover{background:#000}
.p-stocks a{background:var(--paper)}
.p-stocks a:hover{border-color:var(--ink2);color:var(--ink)}
.close{background:var(--soft2)}
.fbb{background:var(--paper)}.fbb.on{background:var(--soft2);border-color:var(--ink2);color:var(--ink)}
/* 브리핑·해외 카드·복기·공시: 종이 카드 */
#brief,#world,#flow,#disc{background:transparent}
.disc{border-bottom:1px solid var(--line2)}
.b-sec,.wcard,.fl-card{background:var(--paper);border:1px solid var(--line);box-shadow:var(--card-shadow)}
.wcard:hover{border-color:var(--line2);box-shadow:0 3px 12px rgba(60,50,35,.08)}
.wcard.sel{border-color:var(--ink2);box-shadow:0 0 0 1px var(--ink2)}
.wrank{color:var(--ink)}
.wcard h3,.fl-card h2,.b-sec h3,.b-head h2,.disc h2{font-family:var(--serif);color:var(--ink)}
.b-head h2{font-size:21px}
.b-concl{background:var(--paper);color:var(--text);border:1px solid var(--line);border-left:4px solid var(--ink);box-shadow:var(--card-shadow)}
.b-concl small{color:var(--faint)}
.b-concl p{font-family:var(--serif);font-size:17px;font-weight:700;color:var(--ink)}
.bcol,.pf{background:var(--soft)}
.b-sec li{color:#3a352f}
.ref{background:var(--soft2);color:var(--sub)}
.ref:hover{background:var(--ink);color:var(--paper)}
.ref.link:hover{background:none;color:var(--ink)}
.sig.flat{background:var(--soft2)}
.b-cal{list-style:none;margin:0;padding:0}
.b-cal li{display:grid;grid-template-columns:74px 48px minmax(0,1fr) auto;gap:8px;align-items:baseline;padding:6px 0;
  border-top:1px dotted var(--line2);font-size:13.5px;font-variant-numeric:tabular-nums}
.b-cal li:first-child{border-top:0}
.b-cal .cd{color:var(--sub);font-weight:600}.b-cal .ct{color:var(--faint)}
.b-cal li.i1 b{font-weight:500;color:var(--sub)}
.b-cal .ci{font-size:9px;letter-spacing:1px;color:var(--ink2)}
.disc .amt,.b-disc em .amt{font-size:12px;font-weight:700;color:var(--ink);background:var(--soft2);border-radius:5px;padding:0 6px}
.dt.neu{background:var(--soft2)}
.hm td.z{background:var(--soft);color:#c9c0b1}
.hm thead th.today{color:var(--ink)}
.fb-bar.seq{background:var(--ink2)}
.arch a:hover{border-color:var(--ink2);color:var(--ink)}
.info{color:var(--faint)}
/* 글꼴: 전부 명조(Noto Serif KR)로 통일 */
body,button,input,select,textarea{font-family:var(--serif)}
body{letter-spacing:-.005em}
.ti{letter-spacing:-.01em}
.tm,.n,.mq,.bq,.pf b,.num,.b-cal,.fv,.wmeta,.updated,.shown{font-variant-numeric:tabular-nums lining-nums}
@media (max-width:760px){
  #list,#fxlist{padding:2px 8px 14px}
  .row{padding:0 10px;margin-bottom:5px;border-radius:10px}
  .div{padding:10px 4px 5px}
  #panel{background:var(--soft)}
  #sort,#catsel{padding-right:22px!important;background-position:right 7px center}
}
/* ===== 겹침 방지: 자리가 모자라면 겹치지 않고 다음 줄로 (PC·모바일 공통) ===== */
html,body{max-width:100%;overflow-x:clip}
.bar-row{flex-wrap:wrap!important}
.seg{flex:0 0 auto!important;min-width:0}
.ctl{flex:1 0 auto!important;min-width:auto!important;flex-wrap:nowrap!important;justify-content:flex-end}
.ctl > *{flex-shrink:0}
.search{flex:1 0 200px!important;min-width:200px!important;max-width:none}
.ctl input{min-width:0!important}
.ctl select{flex:0 0 auto!important;max-width:none!important;width:auto;padding-left:12px!important;padding-right:30px!important;
  background-position:right 11px center!important}
.updated{flex-shrink:1;min-width:0;overflow:hidden;text-overflow:ellipsis}
@media (min-width:761px) and (max-width:1300px){.updated{display:none}}
.info{overflow-x:auto}
.info table{table-layout:auto}
.info td{overflow-wrap:anywhere}
.pf-t,.b-cal,.sigt{max-width:100%}
.hm-wrap,.pf-t{overflow-x:auto}
@media (max-width:760px){
  .bar-row{padding:8px 10px!important}
  .seg{flex:1 1 100%!important;overflow-x:auto!important;scrollbar-width:none}
  .ctl{flex:1 1 100%!important;gap:5px!important;justify-content:flex-start}
  .search{flex:1 1 0!important;min-width:0!important;max-width:none}
  .ctl select{font-size:12.5px!important;padding:6px 24px 6px 9px!important;background-position:right 8px center!important;height:32px}
  #newonly{padding:4px 8px!important;font-size:12px}
  .icon-btn{width:30px!important;height:30px!important}
  #panel{max-width:100vw}
  .pf-t .ti2{max-width:46vw}
  .b-cal li{grid-template-columns:62px 42px minmax(0,1fr) auto}
}
@media (max-width:540px){ #catsel{display:none!important} }
.fl-cols{grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr))!important}
.bboard{grid-template-columns:repeat(auto-fit,minmax(min(100%,200px),1fr))!important}
@media (max-width:400px){.fb{grid-template-columns:76px minmax(0,1fr) 34px 58px;gap:6px}}
/* ===== 디테일 점검 반영 (Vercel 인터페이스 가이드·WCAG 2.2·Apple HIG 기준) ===== */
/* 글자 대비: 보조 글씨도 4.5:1 이상 */
:root{--faint:#736b5f;--sub:#544e45;--up:#c2303a;--down:#2a5fb4}
.tm.ago{color:var(--faint)}
.st,.top .ti::before{color:#8a6416}
.gbtn:not(.on) .gsub,.gcaret{color:var(--sub)}
.row.read .ti,.row.old .ti{color:#6f685c}
/* 키보드 포커스 표시 */
:focus-visible{outline:2px solid var(--ink);outline-offset:2px;border-radius:6px}
.row:focus-visible{outline-offset:-2px;border-radius:11px}
input:focus-visible,select:focus-visible{outline-offset:0}
/* 터치: 두 번 탭 확대 막기, 누를 때 반응 */
button,a,select,.row,.wcard{touch-action:manipulation;-webkit-tap-highlight-color:transparent}
.row:active,.wcard:active{background:#f4efe4}
.gbtn:active,.pill:active,.icon-btn:active,.ref:active{transform:translateY(1px)}
/* 작은 버튼은 보이는 크기는 두고 누르는 영역만 넓힘 */
.ref{position:relative}
.ref::after{content:"";position:absolute;inset:-8px -4px}
/* 패널 스크롤이 뒤 목록으로 새지 않게 */
#panel{overscroll-behavior:contain}
/* 제목 줄바꿈 균형 */
#panel h2,.b-concl p,.wcard h3{text-wrap:balance}
.p-lead,.b-sec li{text-wrap:pretty}
/* 빈 결과에서 바로 되돌리기 */
.empty button{display:inline-block;margin-top:10px;border:1px solid var(--line2);background:var(--paper);border-radius:999px;
  padding:8px 16px;font:inherit;font-size:13.5px;color:var(--ink);cursor:pointer}
/* 움직임 줄이기 설정 존중 */
@media (prefers-reduced-motion:reduce){*,*::before,*::after{animation:none!important;transition:none!important;scroll-behavior:auto!important}}
/* 모바일: 손가락 기준 44px, 입력 글자 16px(아이폰 확대 방지), 아이폰 하단 안전 영역 */
@media (max-width:760px){
  .ctl input,.ctl select,.wb-in input{font-size:16px!important;height:40px!important}
  .ctl select{padding:6px 24px 6px 9px!important}
  .icon-btn{width:40px!important;height:40px!important;position:relative}
  .icon-btn::after,.gbtn::after,.mk::after{content:"";position:absolute;inset:-3px}
  .gbtn{position:relative;min-height:40px}
  .mk{position:relative;min-height:38px}
  #newonly{min-height:40px}
  .row{min-height:52px}
  .arch a{padding:12px 14px}
  .ref::after{inset:-14px -8px}
  .ctl .search{height:40px}
  .fbb,#fbexport{min-height:44px}
  #live{bottom:calc(18px + env(safe-area-inset-bottom))!important}
  #panel{padding-bottom:calc(32px + env(safe-area-inset-bottom))!important}
}
/* 표: 숫자 오른쪽 정렬·머리줄 정렬 일치(NN/g), 머리줄 구분 */
.pf-t th{font-weight:600;color:var(--sub);font-size:12px;border-bottom:1px solid var(--line2)}
.pf-t th.num,.pf-t td.num{text-align:right}
.pf-t td{font-variant-numeric:tabular-nums}
.pf-t tbody tr:hover{background:var(--soft)}
/* 종목 칩: 이름이 길면 이름만 줄이고 등락률은 항상 보이게 */
.sk{display:inline-flex;align-items:baseline;gap:3px;min-width:0;white-space:nowrap}
.skn{overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.sk i{flex:0 0 auto}
@media (max-width:350px){ .m-stock .sk{max-width:96px!important} .row{column-gap:8px!important;padding:0 8px!important} }
@media (max-width:360px){ body[data-scope="mom"] .m-stock .sk{max-width:80px!important} }
/* 태블릿·좁은 PC: 오른쪽 정보 칸 줄이기 */
@media (min-width:761px) and (max-width:1100px){
  .shown{display:none}
  .search{flex:1 0 160px!important;min-width:160px!important}
  .meta{grid-template-columns:minmax(0,120px) 30px}
  .m-cat{display:none}
  .frow .meta{grid-template-columns:auto 30px!important}
  .frow .m-cat{display:block}
  .frow .m-stock{display:none}
}
/* '새 기사 n건' 버튼: 좁은 화면에서는 아래쪽에 떠 있는 버튼으로 (상단 줄을 밀어내지 않게) */
@media (max-width:1100px){
  .bar{backdrop-filter:none!important;-webkit-backdrop-filter:none!important;background:#f5f5f7!important}  /* 흐림 효과가 있으면 떠 있는 버튼이 바 안에 갇힘 */
  #live{position:fixed;left:50%;bottom:18px;transform:translateX(-50%);z-index:40;padding:9px 18px;font-size:13.5px;
    box-shadow:0 6px 20px rgba(46,42,37,.25);max-width:calc(100vw - 32px);overflow:hidden;text-overflow:ellipsis}
}
@media (max-width:480px){
  .m-stock .sk{max-width:118px!important}
  #newonly{padding:4px 7px!important}
}
@media (max-width:380px){ body[data-scope="mom"] .m-stock .sk{max-width:96px!important} }
@media (max-width:350px){ .m-stock .sk{max-width:96px!important} .row{column-gap:8px!important;padding:0 8px!important} }
@media (max-width:360px){ body[data-scope="mom"] .m-stock .sk{max-width:80px!important} }
@media (max-width:350px){ #sort{display:none!important} }
/* ===== 애플 라이트 테마 (2026-12-06): 애플 기본 회색 바탕 · 흰 묶음 목록 · 괘선 없음 · 부드러운 움직임 ===== */
:root{--ease:cubic-bezier(.32,.72,0,1);
  --paper:#fff;--canvas:#f5f5f7;--canvas2:#ebebf0;--ink:#1d1d1f;--ink2:#3a3a3c;--text:#1d1d1f;--sub:#424245;--faint:#636368;--new:#b02a33;
  --line:#e3e3e8;--line2:#d2d2d7;--soft:#f5f5f7;--soft2:#ececf0;--bg:#fff;--accent:#1d1d1f;--accent-soft:#ececf0;
  --big:#ececf0;--fill:rgba(118,118,128,.12);--fill2:rgba(118,118,128,.18);
  --card-shadow:0 0 0 1px rgba(0,0,0,.045),0 1px 2px rgba(0,0,0,.04)}
html,body{background:#f5f5f7}
body{background-image:none}
::-webkit-scrollbar-thumb{background:#c7c7cc;border-color:#f5f5f7}
::-webkit-scrollbar-thumb:hover{background:#aeaeb2}
/* 상단 바: 반투명 유리 + 가는 선 하나 */
.bar{background:rgba(245,245,247,.78);border-bottom:1px solid rgba(0,0,0,.08);
  backdrop-filter:saturate(1.8) blur(20px);-webkit-backdrop-filter:saturate(1.8) blur(20px)}
.logo{font-size:18px;letter-spacing:-.03em}
.mk{background:var(--fill);border-color:transparent;border-radius:999px}
.mk:hover{background:var(--fill2)}
.bigc{color:var(--ink)}
/* 탭: 회색 홈 + 미끄러지는 흰 판 */
.seg{position:relative;background:var(--fill);border:0;border-radius:10px;padding:2px}
.seg-thumb{position:absolute;top:2px;left:0;width:0;height:0;border-radius:8px;background:#fff;pointer-events:none;
  box-shadow:0 1px 1px rgba(0,0,0,.05),0 3px 8px rgba(0,0,0,.08);transition:transform .38s var(--ease),width .38s var(--ease),height .2s}
.seg-thumb.still{transition:none}
.seg .grp,.seg>.gbtn{position:relative;z-index:1}
.gbtn,.gbtn.on{background:transparent!important;box-shadow:none!important}
.gbtn{border-radius:8px;transition:color .25s var(--ease),transform .2s var(--ease)}
.gbtn.on{color:var(--ink)}
.gmenu{background:rgba(255,255,255,.92);backdrop-filter:blur(20px);-webkit-backdrop-filter:blur(20px);border:0;border-radius:12px;
  box-shadow:0 0 0 1px rgba(0,0,0,.06),0 12px 32px rgba(0,0,0,.14);transform-origin:top left}
.gmenu:not([hidden]){animation:mn-pop .22s var(--ease)}
@keyframes mn-pop{from{opacity:0;transform:scale(.96) translateY(-4px)}}
.gmenu button:hover{background:var(--fill)}
.gmenu button.on{background:var(--fill2)}
/* 검색·선택·버튼: 테두리 대신 옅은 회색 면 */
.ctl input,.ctl select{background-color:var(--fill);border-color:transparent;border-radius:10px}
.ctl select:hover,.ctl input:hover{border-color:transparent;background-color:var(--fill2)}
.ctl input:focus,.ctl select:focus,.wb-in input:focus{outline:3px solid rgba(0,0,0,.12);border-color:transparent;background-color:#fff}
.pill,.icon-btn{background:var(--fill);border-color:transparent;color:var(--sub)}
.pill:hover,.icon-btn:hover{background:var(--fill2)}
.pill.new{color:var(--new);border-color:transparent}
.pill.live{background:var(--ink);color:#fff}
.chip{background:var(--fill);border-color:transparent}
.chip.on{background:var(--ink);color:#fff}
#market,.watchbox{background:#ebebf0;border-bottom:1px solid rgba(0,0,0,.06)}
.mcard{background:#fff;border:0;border-radius:14px;box-shadow:var(--card-shadow)}
.toast{background:rgba(29,29,31,.92);color:#fff;border-radius:999px;backdrop-filter:blur(12px)}
.wb-list span{background:#fff;box-shadow:var(--card-shadow)}
/* 누를 때 살짝 작아짐 */
.gbtn:active,.pill:active,.icon-btn:active,.mk:active,.fbb:active,.empty button:active,.p-src a.open:active{transform:scale(.95)}
.pill,.icon-btn,.mk,.fbb,.p-src a.open{transition:transform .2s var(--ease),background-color .2s}
#live{transition:background-color .2s}
/* 휴대폰 필터 버튼: 540px 이하에서만. 정렬·분야·테마는 버튼을 눌렀을 때 둘째 줄로 */
#filterbtn{display:none;position:relative}
#filterbtn.on::before{content:"";position:absolute;top:6px;right:6px;width:7px;height:7px;border-radius:50%;background:var(--ink)}
@media (max-width:540px){
  #filterbtn{display:inline-flex;align-items:center;justify-content:center}
  .ctl #sort,.ctl #catsel,.ctl #theme{display:none!important}
  body.filters-open .ctl{flex-wrap:wrap!important;row-gap:8px}
  body.filters-open .ctl::after{content:"";order:15;flex:0 0 100%;height:0}   /* 선택 상자는 항상 둘째 줄로 */
  body.filters-open .ctl #sort,body.filters-open .ctl #catsel,body.filters-open .ctl #theme{display:block!important;order:20;flex:1 1 0!important;min-width:0!important;width:0}
  body.filters-open #filterbtn{background:var(--ink);color:#fff}
  body.filters-open[data-scope="mom"] .ctl #sort{display:none!important}   /* 모멘텀 보기는 항상 점수순 */
  body.filters-open #filterbtn.on::before{background:#fff}
}
/* 화면 밖 기사 줄은 그리기 생략 (긴 목록 스크롤·첫 화면 속도) */
#list .row,#fxlist .row{content-visibility:auto;contain-intrinsic-size:auto 44px}
/* 지난 기사 시각: 날짜를 위에 작게, 시각은 아래 (칸 폭 그대로) */
.tm small{display:block;font-size:10.5px;line-height:1.15;color:var(--faint);letter-spacing:-.01em}
/* 시세 불일치: 칩 안 작은 '확인' 표시 + 패널 안내 (애플식: 옅은 면, 진한 글씨) */
.sk.warn{box-shadow:inset 0 0 0 1px #d9a23a}
.skw{flex:0 0 auto;font-size:10.5px;font-weight:700;color:#8a5a00;margin-left:2px}
.p-warn{display:flex;flex-direction:column;gap:2px;background:#fff8e8;border-radius:14px;padding:12px 16px;margin:0 0 14px;font-size:13.5px;line-height:1.6;color:var(--sub)}
.p-warn b{color:#8a5a00;font-size:13px}  /* 떠 있는 버튼 위치(transform)는 즉시 바뀌게 */
@media (max-width:400px){ #refresh{display:none!important} }
/* 마우스를 올린 줄·키보드로 고른 줄이 바로 보이게 (흰 바탕에서 옅은 회색은 안 보였음) */
@media (hover:hover){
  #list .row:hover,#fxlist .row:hover{background-color:#eeeef2}
  .wcard:hover{background:#fafafc}
}
#list .row.sel,#fxlist .row.sel{background-color:#e4e4ea}
.row.sel::after{display:block!important;content:"";position:absolute;left:0;top:6px;bottom:6px;width:3px;border-radius:0 3px 3px 0;background:var(--ink)}
.row.sel .ti{color:var(--ink)!important}
.wcard.sel{box-shadow:0 0 0 2px var(--ink)!important}
.row,.wcard{scroll-margin-top:calc(var(--bar-h,92px) + 40px);scroll-margin-bottom:24px}
/* 진하게 칠해진 줄 위의 종목 칩은 흰 바탕으로 (회색 위 회색이면 등락률 글자가 흐려짐) */
#list .row.sel .sk,#fxlist .row.sel .sk{background:#fff}
@media (hover:hover){ #list .row:hover .sk,#fxlist .row:hover .sk{background:#fff} }

  /* 휴대폰은 당겨서 새로고침이 있으니 검색창에 자리 양보 */
/* ---- 기사 목록: 묶음 목록 (흰 그릇 하나 + 가는 구분선) ---- */
#list,#fxlist{padding:6px 16px 22px}
.div,.fx-h{background:#f5f5f7;border:0;padding:16px 8px 7px;font-size:12px;font-weight:700;letter-spacing:.02em;color:var(--faint)}
.fx-h{color:var(--ink);font-size:13px}
.row{background-color:#fff;border:0;border-radius:0;margin:0;box-shadow:none;transition:background-color .18s var(--ease)}
#list .row,#fxlist .row{background-image:linear-gradient(var(--line),var(--line));background-repeat:no-repeat;background-size:calc(100% - 58px) 1px;background-position:right top}
/* 묶음의 첫 줄: 위쪽 둥글게, 구분선 없음 */
#list .row.g1,#fxlist .row.g1{border-top-left-radius:14px;border-top-right-radius:14px;background-image:none}
/* 묶음의 끝 줄: 아래쪽 둥글게 */
#list .row.gN,#fxlist .row.gN{border-bottom-left-radius:14px;border-bottom-right-radius:14px}
.row:hover{background-color:#f9f9fb;border-color:transparent}
.row:active{background-color:#ececf0}
.row.sel{background-color:#ececf0;border-color:transparent;box-shadow:none}
.row.sel::after{display:none}
.row.read{background-color:#fff}
.row.read .ti,.row.old .ti{color:#636368}
.row.watch::before{left:0;top:10px;bottom:10px;width:3px;border-radius:0 3px 3px 0;background:var(--ink)}
.row:focus-visible{border-radius:10px}
.sk{background:var(--fill);color:var(--ink2)}
.sk.cand{background:transparent;border:1px dashed var(--line2)}
.tm.ago{color:var(--faint)}
body[data-scope="mom"] .mscore{background:rgba(29,29,31,calc(.06 + var(--h) * .2))}
/* ---- 오른쪽 패널: 회색 바탕 위 흰 상자, 옆에서 부드럽게 들어옴 ---- */
#panel{background:#f5f5f7;border-left:1px solid rgba(0,0,0,.06)}
.p-box,.p-sum,.p-mom,.p-dom{background:#fff;border:0;border-radius:14px;box-shadow:var(--card-shadow)}
.p-why{background:#fff;border-left:0;border-radius:14px;box-shadow:var(--card-shadow)}
.p-none{background:var(--fill)}
.p-tags span{background:var(--fill)}
.close{background:var(--fill)}
.close:hover{background:var(--fill2)}
.p-src a.open{border-radius:12px}
.p-src a.open:hover{background:#000}
.p-stocks a{background:#fff;border-color:transparent;box-shadow:var(--card-shadow)}
.fbb{background:#fff;border-color:transparent;box-shadow:var(--card-shadow)}
.fbb.on{background:var(--ink);color:#fff;box-shadow:none}
#pbody.pin{animation:mn-slide .25s var(--ease)}
@keyframes mn-slide{from{opacity:.75;transform:translateX(8px)}}
/* ---- 브리핑·해외 카드·복기·공시: 흰 상자, 테두리 대신 아주 옅은 윤곽 ---- */
.disc{background:transparent;border-bottom:1px solid rgba(0,0,0,.06)}
.b-sec,.wcard,.fl-card{background:#fff;border:0;border-radius:16px;box-shadow:var(--card-shadow)}
.wcard{transition:box-shadow .25s var(--ease),transform .25s var(--ease)}
.wcard:hover{box-shadow:0 0 0 1px rgba(0,0,0,.05),0 6px 18px rgba(0,0,0,.07)}
.wcard:active{transform:scale(.99);background:#fff}
.wcard.sel{box-shadow:0 0 0 2px var(--ink)}
.b-concl{background:#fff;border:0;border-radius:16px;box-shadow:var(--card-shadow)}
.bcol,.pf{background:#f5f5f7;border-radius:12px}
.ref{background:var(--fill)}
.sig.flat,.dt.neu{background:var(--fill)}
.disc .amt,.b-disc em .amt{background:var(--fill)}
.b-cal li{border-top:1px solid var(--line)}
.hm td.z{background:#f5f5f7;color:var(--faint)}
.arch a{border-color:transparent;background:#fff;box-shadow:var(--card-shadow);border-radius:999px}
.empty button{background:#fff;border-color:transparent;box-shadow:var(--card-shadow)}
.pf-t tbody tr:hover{background:#f5f5f7}
@media (max-width:760px){
  #list,#fxlist{padding:2px 10px 16px}
  #list .row,#fxlist .row{background-size:calc(100% - 50px) 1px}
  #panel{background:#f5f5f7}
}
@media (max-width:1100px){ .bar{background:#f5f5f7!important;border-bottom:1px solid rgba(0,0,0,.08)} }
.fl-card,.b-sec{min-width:0;overflow-x:auto}
@media (max-width:400px){ .fl-card,.b-sec{padding:14px 12px} }
@media (max-width:480px){ body[data-scope="mom"] #sort{display:none!important} }  /* 모멘텀 보기는 항상 점수순이라 정렬 상자가 쓸모없음 */
.ref.src{font-size:10.5px;font-weight:500;padding:1px 7px;border-radius:999px;margin-left:2px;white-space:nowrap}
.ref.src::before{content:"↗ ";opacity:.7}
.p-chk{display:inline-block;font-size:11px;font-weight:600;color:#8a5a00;background:#fff3d6;border-radius:5px;padding:0 6px;vertical-align:1px;white-space:nowrap}
.p-score{margin:-6px 0 14px;font-size:12px;color:var(--faint);line-height:1.6;font-variant-numeric:tabular-nums}
/* 브리핑: 3줄 요약·고객 질문·지난 브리핑 */
.b-three{margin:6px 0 0;padding-left:20px}
.b-three li{font-size:15.5px;font-weight:600;line-height:1.65;color:var(--ink);margin:2px 0}
.b-qa .qa{padding:10px 0;background-image:linear-gradient(var(--line),var(--line));background-size:100% 1px;background-repeat:no-repeat}
.b-qa .qa:first-of-type{background-image:none;padding-top:2px}
.qa-q{margin:0 0 4px;font-size:14.5px;font-weight:600;color:var(--ink)}
.qa-q::before{content:"Q ";color:var(--faint);font-weight:700}
.qa-a{margin:0;font-size:14px;line-height:1.7;color:var(--ink2)}
#flow .b-past,.b-head .b-past{margin-left:auto;font:inherit;font-size:12.5px;color:var(--ink2);background:var(--fill);border:0;border-radius:9px;padding:5px 10px;cursor:pointer}
a.ref.src{text-decoration:none;display:inline-block}
.brief-page main{max-width:980px;margin:0 auto}
.b-back{margin:0 0 8px;font-size:13px}.b-back a{color:var(--ink2);text-decoration:none}
/* 종목 칩 기준일 ('12/4 종가') */
.skd{font-size:10.5px;font-weight:500;color:var(--faint);letter-spacing:0}
.meta{grid-template-columns:150px 54px 34px;gap:6px}
.frow .meta{grid-template-columns:96px 92px 34px!important}
/* 1100px 이하(패널이 열리면 목록이 좁아짐)·휴대폰: 종목 칩·촉매를 제목 아래 줄로 → 제목이 폭 전체 */
@media (min-width:761px) and (max-width:1100px){
  #list .row{grid-template-areas:"tm st ti n" "tm st sk n";grid-template-columns:42px 14px minmax(0,1fr) auto;row-gap:0}
  body[data-scope="mom"] #list .row{grid-template-areas:"tm ms ti n" "tm ms sk n";grid-template-columns:42px 34px minmax(0,1fr) auto}
  #list .row>.st{grid-area:st}
  #list .row>.tm{grid-area:tm}#list .row>.mscore{grid-area:ms}#list .row>.ti{grid-area:ti}
  #list .row .meta{display:contents}
  #list .row .n{grid-area:n;align-self:center}
  #list .row .m-stock{grid-area:sk;justify-content:flex-start;margin:-6px 0 8px}
  #list .row .m-cat{grid-area:sk;justify-self:end;margin:-6px 0 8px}
  #list .row .m-stock:empty,#list .row .m-cat:empty{display:none}
  #list .row .m-stock .sk{max-width:100%!important}
}
@media (max-width:760px){
  #list .row{grid-template-areas:"tm ti n" "tm sk n";grid-template-columns:38px minmax(0,1fr) auto;row-gap:0}
  body[data-scope="mom"] #list .row{grid-template-areas:"tm ms ti n" "tm ms sk n";grid-template-columns:38px 30px minmax(0,1fr) auto}
  #list .row>.tm{grid-area:tm}#list .row>.mscore{grid-area:ms}#list .row>.ti{grid-area:ti}
  #list .row .meta{display:contents}
  #list .row .n{grid-area:n;align-self:center}
  #list .row .m-stock{grid-area:sk;justify-content:flex-start;margin:-5px 0 9px}
  #list .row .m-cat{grid-area:sk;justify-self:end;margin:-5px 0 9px}
  #list .row .m-stock:empty,#list .row .m-cat:empty{display:none}
  #list .row .m-stock .sk{max-width:100%!important}
}
/* 탭 5개(국내·해외·브리핑·고객·복기)가 좁은 휴대폰에서 한 줄에 들어가게: 세부 보기 이름은 메뉴에서만 */
/* ★는 영향순에선 숨김 (위가 전부 ★) · 같은 종목 칩은 두 번째부터 숨김 */
body[data-sort="score"] .row .st,body[data-sort="mom"] .row .st{visibility:hidden}
body[data-sort="score"] .top .ti::before,body[data-sort="mom"] .top .ti::before{content:none}
.m-stock .sk.dup{display:none}
/* 시장 지표: 상단 바 아래에 떠서 열림 (스크롤을 올리지 않아도 됨) */
#market{position:fixed;top:var(--bar-h,92px);left:0;right:0;z-index:9;max-height:calc(100vh - var(--bar-h,92px) - 24px);overflow-y:auto;
  overscroll-behavior:contain;box-shadow:0 18px 40px rgba(0,0,0,.14)}
#market:not([hidden]){animation:mn-pop .22s var(--ease)}
/* 탭 ▾: 누르기 쉬운 크기 */
.gcaret{padding:6px 2px 6px 6px;margin:-6px -4px -6px 0;cursor:pointer}
@media (max-width:440px){ .gsub{display:none} .seg .gbtn{padding-left:9px;padding-right:9px} }
/* ---- PB 뷰 ---- */
.pb{padding:18px 20px 40px;max-width:980px}
.pb-pick{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:4px;padding:4px;border-radius:14px;background:var(--fill);margin:0 0 12px}
.pb-c{position:relative;display:flex;flex-direction:column;align-items:flex-start;gap:1px;min-width:0;padding:8px 34px 8px 12px;border:0;border-radius:11px;
  background:transparent;color:var(--ink);font:inherit;text-align:left;cursor:pointer;transition:background-color .2s var(--ease),box-shadow .2s var(--ease),transform .2s var(--ease)}
.pb-c b{font-size:14px;font-weight:600}
.pb-c small{font-size:12px;color:var(--sub);white-space:nowrap;overflow:hidden;text-overflow:ellipsis;max-width:100%}
.pb-c i{position:absolute;right:10px;top:50%;transform:translateY(-50%);font-style:normal;font-size:12px;color:var(--sub);font-variant-numeric:tabular-nums}
.pb-c.on{background:#fff;box-shadow:0 1px 3px rgba(0,0,0,.1),0 0 0 .5px rgba(0,0,0,.04)}
@media (hover:hover){.pb-c:not(.on):hover{background:rgba(255,255,255,.55)}}
.pb-c:active{transform:scale(.97)}
.pb-c:focus-visible{outline:2px solid var(--ink);outline-offset:1px}
.pb-prof{background:#fff;border-radius:16px;box-shadow:var(--card-shadow);padding:12px 16px;margin-bottom:12px}
.pb-prof p{margin:0 0 8px;font-size:13px;color:var(--sub)}
.pb-hold{list-style:none;margin:0;padding:0;display:flex;flex-wrap:wrap;gap:6px}
.pb-hold li{display:inline-flex;align-items:baseline;gap:6px;padding:4px 10px;border-radius:9px;background:var(--soft);font-size:13px;color:var(--ink);max-width:100%;min-width:0}
.pb-hold span{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;min-width:0}
.pb-hold em{font-style:normal;color:var(--sub);font-size:12px;font-variant-numeric:tabular-nums}
.pb-hold b{font-weight:600;font-size:12px;font-variant-numeric:tabular-nums}
.pb-list{background:#fff;border-radius:16px;box-shadow:var(--card-shadow);overflow:hidden}
.pb-list>.fl-note{padding:16px}
.pb-item{padding:14px 16px;background-image:linear-gradient(var(--line),var(--line));background-size:calc(100% - 32px) 1px;background-position:center top;background-repeat:no-repeat;min-width:0}
.pb-item:first-child{background-image:none}
.pb-top{display:flex;align-items:center;gap:8px;min-width:0;margin-bottom:8px}
.pb-k{flex:none;font-size:11.5px;font-weight:600;padding:2px 8px;border-radius:6px;line-height:1.5}
.k-direct{background:var(--ink);color:#fff}.k-factor{background:var(--fill2);color:var(--ink)}.k-theme{background:var(--fill);color:var(--ink2)}
.pb-meta{flex:1;min-width:0;font-size:12px;color:var(--faint);white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.pb-top .ref{flex:none}
.pb-t{margin:0 0 8px;font-size:15px;line-height:1.55;min-width:0;overflow-wrap:anywhere;text-wrap:pretty}
.pb-eff{list-style:none;margin:0 0 8px;padding:0;display:flex;flex-wrap:wrap;gap:6px}
.pb-eff li{display:inline-flex;align-items:center;gap:5px;padding:3px 9px;border-radius:8px;font-size:13px;color:var(--ink);background:var(--soft);max-width:100%}
.pb-eff b{font-weight:700;font-size:14px;line-height:1}
.pb-eff li.up{background:#fdecee}.pb-eff li.up b{color:var(--up)}
.pb-eff li.down{background:#e9f1fd}.pb-eff li.down b{color:var(--down)}
.pb-eff li.mix b{color:var(--sub)}
.pb-say{margin:0;font-size:14px;line-height:1.65;overflow-wrap:anywhere;text-wrap:pretty}
.pb-t a{color:var(--ink);font-weight:600;text-decoration:none}
@media (hover:hover){.pb-t a:hover{text-decoration:underline;text-underline-offset:3px}}
.pb-say{color:var(--ink)!important}
.pb-ai{display:inline-block;font-size:10.5px;font-weight:600;padding:0 6px;border-radius:5px;background:var(--fill);color:var(--sub);vertical-align:1px;margin-left:2px}
.pb-note{margin-top:12px}
.pb-note b{font-weight:600;color:var(--sub)}
@media (max-width:540px){
  .pb{padding:14px 12px 32px}
  .pb-pick{grid-template-columns:1fr}
  .pb-c{flex-direction:row;align-items:baseline;gap:8px}
  .pb-item{padding:12px 14px}
  .pb-prof{padding:12px 14px}
}

/* 수집 시각 · 큰 사건 세부 소식 */
.stamp{display:flex;flex-wrap:wrap;gap:2px 14px;justify-content:flex-end;margin:0;padding:10px 8px 0;font-size:12px;color:#636368;font-variant-numeric:tabular-nums lining-nums}
.stamp b{font-weight:600;color:var(--ink)}#lag,.stamp .warn{background:var(--ink);color:#fff;border-radius:999px;padding:1px 9px}
.subs{grid-column:1/-1;margin:-8px 0 10px;padding-left:80px;min-width:0;cursor:default}
body[data-scope="mom"] .subs{padding-left:86px}
.subs summary{display:inline-block;cursor:pointer;font-size:12.5px;font-weight:600;color:#515156;padding:5px 0;list-style:none}
.subs summary::-webkit-details-marker{display:none}
.subs summary::after{content:" ▾"}.subs[open] summary::after{content:" ▴"}
.sgs section{padding:8px 0 2px}
.sgs h4{margin:0 0 3px;font-size:12.5px;font-weight:700;color:var(--ink)}
.sgs h4 small{margin-left:6px;font-weight:500;color:#636368}
.sgs ul{margin:0;padding:0;list-style:none}
.sgs li{display:flex;gap:10px;align-items:baseline;padding:3px 0;font-size:13.5px;line-height:1.45}
.sgs a{flex:1;min-width:0;color:var(--ink);text-decoration:none}.sgs a:hover{text-decoration:underline}
.sgs em{flex:none;font-style:normal;font-size:12px;color:#636368}
@media (max-width:760px){ .subs,body[data-scope="mom"] .subs{padding-left:50px} }
/* 패널이 늘 열린 PC 폭: 빈 칸을 줄이고 제목에 폭을 줌 */
@media (min-width:1101px) and (max-width:1700px){ .meta{grid-template-columns:auto auto 34px} }
/* 지금 핵심 10: 제목을 끝까지 + 요약 한 줄 */
.why{display:none}
/* 해외 원문 줄: 윗줄 제목 전체, 아랫줄 매체·국내 대비·테마 */
#fxlist .frow{grid-template-areas:"tm ti ti ti" "tm src cat sk"!important;grid-template-columns:42px auto auto minmax(0,1fr)!important;row-gap:2px;align-items:center;padding-top:10px;padding-bottom:10px}
#fxlist .frow .tm{grid-area:tm;align-self:start}#fxlist .frow .meta{display:contents}
#fxlist .frow .ti{grid-area:ti;white-space:normal;display:block;overflow:visible;line-height:1.45}
#fxlist .frow .src{grid-area:src;display:block;font-size:12px;font-weight:500;color:var(--sub)}
#fxlist .frow .m-cat{grid-area:cat;display:block}#fxlist .frow .m-stock{grid-area:sk;display:flex;justify-content:flex-start}
#fxlist .frow{column-gap:0!important}#fxlist .frow .ti,#fxlist .frow .src{margin-left:12px}#fxlist .frow .ti{align-self:start;padding:2px 0 0;margin-top:0;margin-bottom:0}
#fxlist .frow .m-cat:has(.lag:not(.done)),#fxlist .frow .m-stock:has(.sk){margin-left:10px}
#fxlist .frow .n{display:none}#fxlist .lag.done{display:none}
@media (max-width:760px){#fxlist .frow{grid-template-columns:38px auto auto minmax(0,1fr)!important}}
.sigt td.sw{display:table-cell;color:var(--sub);font-size:13px;text-align:right}
.sig-flat{margin:8px 0 0;font-size:13px;line-height:1.6;color:var(--sub)}.sig-flat b{font-weight:600;color:var(--ink2);margin-right:4px}
.b-sec ul:is(.b-list,.b-cal,.b-disc){padding-left:0;margin-left:0}
/* 낱말 중간에서 줄이 끊기지 않게 */
.ti,.why,#panel h2,#panel li,.p-lead,.wcard h3,.wl,.b-sec li,.b-three li,.b-concl p,.mvs a,.pb-t,.pb-say,.ph-top button,.qa-a,.sig-flat,.fl-note{word-break:keep-all;overflow-wrap:anywhere}
.fx-h{display:flex;flex-wrap:wrap;align-items:center;gap:0 8px}.fx-h small{display:inline;margin:0}
body[data-scope="fx"] .ctl :is(#filterbtn,select),body[data-scope="world"] .ctl :is(#filterbtn,select){display:none!important}   /* 해외에선 못 쓰는 필터 */
#fxfold{margin-left:auto;border:0;background:var(--fill);color:var(--ink);font:inherit;font-size:12.5px;font-weight:600;padding:4px 12px;border-radius:999px;cursor:pointer}
#earlier>.div,#hot>.div{padding-left:24px}.erl div a{display:block}.erl div a+a{margin-top:4px}
.td{margin:0;padding-left:22px}.td li{padding:7px 0;line-height:1.5}.td a{color:var(--ink);text-decoration:none;font-weight:600}
.td small{display:block;color:var(--sub);font-size:12px}.td p{margin:2px 0 0;font-size:14px;color:var(--ink2)}.b-back span{float:right;color:var(--sub);font-size:12px}
.fb-bar.up{background:var(--ink)}.fb-bar.down{background:#a3a3aa}   /* 뉴스 건수는 시세가 아니라 무채색 */
.hm th.rt{position:sticky;left:0;background:#fff;z-index:1}
.pf-t.rec:not(.picks) td:nth-child(n+3){white-space:nowrap}.pf-t.rec:not(.picks) td:last-child:not(.num){white-space:normal}
.hm thead th:first-child{position:sticky;left:0;background:#fff;z-index:2}
#flow .b-past{margin:0;padding:8px 12px;font-size:14px}.hm-legend span{white-space:nowrap}
@media (max-width:760px){.usage :is(th,td):last-child{display:none}}
@media (max-width:760px){.pf-t.rec:not(.picks) .ti2{white-space:normal;max-width:none;word-break:keep-all;overflow-wrap:anywhere}}
/* 복기 최근 기록: 휴대폰에선 두 줄 (종목·수익률 / 재료) */
.picks td:nth-child(2){white-space:nowrap;font-weight:600}.pf-t th{white-space:nowrap}
@media (max-width:760px){
.picks,.picks thead,.picks tbody{display:block}
.picks tr{display:grid;grid-template-columns:42px minmax(0,1fr) 58px 62px;gap:2px 6px;align-items:baseline;padding:8px 0;border-bottom:1px solid var(--line)}
.picks th,.picks td{border:0;padding:0}.picks th:nth-child(3){display:none}
.picks td:nth-child(3){grid-row:2;grid-column:2/-1;max-width:none;white-space:normal;word-break:keep-all;overflow-wrap:anywhere}
.picks td:nth-child(2){overflow:hidden;text-overflow:ellipsis}}
#since{margin:8px 0 0}#since summary{cursor:pointer;padding:10px 24px;font-size:13px;font-weight:600;color:var(--sub);list-style-position:inside}
#since .erl li{grid-template-columns:minmax(0,1fr)}#since .erl small{grid-column:1}
.erl{list-style:none;margin:0 16px;padding:0 16px;background:#fff;border-radius:16px;box-shadow:var(--card-shadow)}
.erl li{display:grid;grid-template-columns:112px minmax(0,1fr);gap:4px 10px;align-items:baseline;padding:10px 0}.erl .sk{justify-self:start;max-width:100%}.erl li+li{border-top:1px solid var(--line)}
.erl a{color:var(--ink);text-decoration:none;font-size:15px;line-height:1.45;word-break:keep-all;overflow-wrap:anywhere}
.erl small{grid-column:2;color:var(--sub);font-size:12px}
/* 태블릿 너비(패널과 나란히): 제목이 너무 짧게 잘리지 않게 두 줄까지 */
@media (min-width:761px) and (max-width:1100px){#list .row:not(.core)>.ti{white-space:normal;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;padding:0;margin:8px 0;line-height:1.4}}
@media (max-width:760px){
#earlier>.div,#hot>.div{padding-left:18px}.erl{margin:0 10px}
.erl li{grid-template-columns:minmax(0,1fr)}.erl .sk{justify-self:start}.erl small{grid-column:1}
body[data-scope="mom"] #list .row>.ti{-webkit-line-clamp:3}}
.mv-h{margin:12px 0 2px;font-size:12px;font-weight:600;color:var(--sub)}
.b-sec ul.mvs{list-style:none;margin:0;padding:0}
.b-sec .mvs li{display:grid;grid-template-columns:auto auto minmax(0,1fr);gap:8px;align-items:baseline;padding:6px 0;font-size:13.5px;line-height:1.5}
.mvs li+li{border-top:1px solid var(--line)}.mvs b{font-weight:600}.mvs i{font-style:normal;font-variant-numeric:tabular-nums}.mvs a{color:var(--ink);text-decoration:none}.mvs a:hover{text-decoration:underline}
/* 브리핑·고객·복기: 쓸 수 없는 검색·필터 줄을 숨김 */
body:is([data-scope=brief],[data-scope=pb],[data-scope=flow]) .ctl{display:none}
.b-head{row-gap:0}.b-head p{order:3;flex-basis:100%}
.b-sec .bboard{grid-template-columns:repeat(2,minmax(0,1fr))!important}
.pill.new{color:var(--ink)}.row.new .tm::after{color:var(--ink)}   /* 빨강은 상승에만 */
.pill.new.on{background:var(--ink);color:#fff}
@media (max-width:760px){
  .b-sec .bboard{grid-template-columns:1fr!important}
  .pb-pick{grid-template-columns:repeat(3,minmax(0,1fr))!important}
  .pb-c{flex-direction:row!important;justify-content:center;align-items:baseline;gap:6px;padding:9px 4px!important}
  .pb-c small{display:none}.pb-c i{position:static;transform:none}
  .pf-row{grid-template-columns:repeat(2,minmax(0,1fr))!important}
}
.p-home{padding:6px 2px 24px}.ph-sec{margin-bottom:22px}
.ph-sec h3{margin:0 0 6px;font-size:13px;font-weight:700;color:var(--sub)}
.ph-sec .b-three{margin:0}.ph-sec .b-three li{font-size:14.5px;font-weight:500}
.ph-top{list-style:none;margin:0;padding:0}.ph-top li+li{border-top:1px solid var(--line)}
.ph-top button{display:block;width:100%;text-align:left;background:none;border:0;padding:9px 0;font:inherit;font-size:14.5px;line-height:1.5;color:var(--ink);cursor:pointer}
.ph-top button:hover{text-decoration:underline}
#list .row.core{grid-template-areas:"tm st ti n" "tm st why n" "tm st sk n";grid-template-columns:42px 14px minmax(0,1fr) auto;row-gap:0;align-items:start;contain-intrinsic-size:auto 84px}
#list .row.core>.tm{grid-area:tm;padding-top:10px}#list .row.core>.st{grid-area:st}
#list .row.core>.mscore{display:none}
#list .row.core>.ti{grid-area:ti;white-space:normal;display:block;overflow:visible;margin:0;padding:10px 0 9px;line-height:1.45;font-weight:700}
#list .row.core>.why{grid-area:why;display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;overflow:hidden;margin:-5px 0 10px;font-size:13.5px;line-height:1.55;color:#515156}
#list .row.core .meta{display:contents}
#list .row.core .n{grid-area:n;align-self:start;padding-top:11px}
#list .row.core .m-stock{grid-area:sk;justify-content:flex-start;margin:-4px 0 10px}
#list .row.core .m-cat{grid-area:sk;justify-self:end;margin:-4px 0 10px}
#list .row.core .m-stock:not(:has(.sk:not(.dup))),#list .row.core .m-cat:empty{display:none}
@media (max-width:760px){
  #list .row.core{grid-template-areas:"tm ti n" "tm why n" "tm sk n";grid-template-columns:38px minmax(0,1fr) auto}
}
"""

JS = r"""
(() => {
  const $ = id => document.getElementById(id);
  const list = $('list'), worldBox = $('world'), panel = $('panel'), pbody = $('pbody'), wrap = document.querySelector('.wrap');
  const rows = [...list.querySelectorAll('.row')];
  const cards = [...worldBox.querySelectorAll('.wcard')];
  const frows = [...document.querySelectorAll('#fxlist .frow')];
  const items = [...rows, ...cards, ...frows];
  const q = $('q'), theme = $('theme'), sort = $('sort'), newBtn = $('newonly');
  let cat = '', scope = 'rel', newOnly = false, selected = null, visible = [];
  const catsel = $('catsel');

  // 기사 상세는 목록에 처음 손을 댈 때(마우스 올림·터치·키보드) 받음 → 보기만 하고 닫으면 받지 않음 (폰 데이터 절약)
  let dataP = null;
  const loadDetail = () => dataP || (dataP = fetch(DETAIL_URL).then(r => r.json()).then(j => { Object.assign(DATA, j); }).catch(() => {}));
  ['pointerover', 'pointerdown', 'focusin'].forEach(ev => document.addEventListener(ev, e => {
    if (e.target.closest && e.target.closest('main,#panel')) loadDetail();
  }, { once: false, passive: true }));
  // 지난(24시간 넘은) 기사 상세는 처음 누를 때 한 번만 받음
  let oldReady = null;
  const loadOld = () => oldReady || (oldReady = fetch(DETAIL_URL.replace('detail.json', 'detail-old.json'))
    .then(r => r.json()).then(j => { Object.assign(DATA, j); }).catch(() => {}));
  const load = (k, d) => { try { return JSON.parse(localStorage.getItem(k)) ?? d; } catch { return d; } };
  const save = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch {} };
  const el = (tag, attrs = {}, text) => {
    const e = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text != null) e.textContent = text;
    return e;
  };

  // ---- 읽음 ----
  const read = new Set(load('mn_read', []));
  items.forEach(r => { if (read.has(r.dataset.id)) r.classList.add('read'); });
  const markRead = id => {
    read.add(id); save('mn_read', [...read].slice(-4000));
    items.forEach(r => { if (r.dataset.id === id) r.classList.add('read'); });
  };

  // ---- NEW: 이 페이지가 만들어지기 전에 본 적 없는 뉴스 ----
  let seen = load('mn_seen', null);
  if (!seen || seen.gen !== GENERATED) {
    const prev = seen ? seen.ids : [];
    seen = { gen: GENERATED, base: prev, ids: [...new Set([...prev, ...items.map(r => r.dataset.id)])].slice(-8000) };
    save('mn_seen', seen);
  }
  const base = new Set(seen.base);
  if (base.size) rows.forEach(r => { if (!base.has(r.dataset.id)) r.classList.add('new'); });

  // ---- 피드백 ----
  const fb = load('mn_fb', {});
  function applyFb() {
    rows.forEach(r => r.classList.toggle('fb-down', fb[r.dataset.id]?.v === 'down'));
    const n = Object.keys(fb).length, up = Object.values(fb).filter(x => x.v === 'up').length;
    const c = document.getElementById('fbcount');
    if (c) c.textContent = n ? `👍 ${up} · 👎 ${n - up} (총 ${n}건)` : '아직 없음 — 기사 패널 아래 👍/👎를 눌러주세요';
  }
  document.addEventListener('click', e => {
    if (e.target.id === 'fbexport') {
      const blob = new Blob([JSON.stringify({ exported: new Date().toISOString(), feedback: fb }, null, 1)], { type: 'application/json' });
      const a = el('a', { href: URL.createObjectURL(blob), download: `market-news-feedback-${new Date().toISOString().slice(0, 10)}.json` });
      document.body.append(a); a.click(); a.remove();
    }
    const ref = e.target.closest('.ref');
    if (ref && ref.dataset.mk) { setMarket(true); return; }
    if (ref && ref.tagName === 'A') return;
    if (ref) {
      const it = items.find(x => x.dataset.id === ref.dataset.ref);
      if (it) openPanel(it); else toast('해당 기사는 지금 목록에 없음');
    }
  });

  // ---- 관심종목 ----
  let watch = load('mn_watch', []);
  const dl = $('stocknames');
  STOCK_NAMES.forEach(n => dl.append(el('option', { value: n })));
  function applyWatch() {
    const w = new Set(watch);
    let n = 0;
    rows.forEach(r => {
      const hit = r.dataset.stocks && r.dataset.stocks.split('|').some(s => w.has(s));
      r.classList.toggle('watch', !!hit); if (hit) n++;
    });
    $('watchcount').textContent = n;
    const box = $('watchlist'); box.replaceChildren();
    watch.forEach(name => {
      const chip = el('span', {}, name);
      const x = el('button', { type: 'button', title: '삭제' }, '✕');
      x.addEventListener('click', () => { watch = watch.filter(v => v !== name); save('mn_watch', watch); applyWatch(); render(); });
      chip.append(x); box.append(chip);
    });
  }
  $('watchbtn').addEventListener('click', () => { $('watchbox').hidden = !$('watchbox').hidden; if (!$('watchbox').hidden) $('watchin').focus(); setBarH(); });
  $('watchin').addEventListener('keydown', e => {
    if (e.key !== 'Enter') return;
    const v = e.target.value.trim();
    if (v && !watch.includes(v)) { watch.push(v); save('mn_watch', watch); applyWatch(); render(); }
    e.target.value = '';
  });

  // ---- 시장 지표 ----
  const mk = $('mk'), market = $('market');
  const setMarket = open => { if (open) setBarH(); market.hidden = !open; mk.classList.toggle('open', open); };
  mk.addEventListener('click', () => setMarket(market.hidden));
  document.addEventListener('click', e => { if (!market.hidden && !e.target.closest('#market,#mk,.ref')) setMarket(false); });
  document.addEventListener('keydown', e => { if (e.key === 'Escape' && !market.hidden) setMarket(false); });

  // ---- 오른쪽 패널 ----
  function openFxPanel(item, d) {
    const parts = [];
    const tags = el('div', { class: 'p-tags' });
    tags.append(el('span', { class: 'rel' }, '해외 원문 · 기계 번역'));
    if (d.theme) tags.append(el('span', {}, d.theme));
    if (d.key) tags.append(el('span', { class: 'key' }, '핵심'));
    if (d.imp >= 1) tags.append(el('span', {}, 'AI 중요도 ' + d.imp + '/3'));
    parts.push(tags, el('h2', {}, d.title));
    parts.push(el('p', { class: 'p-en' }, d.title_en));
    const meta = el('div', { class: 'p-meta' });
    meta.append('첫 보도 ', el('b', {}, d.first + ' (KST)'), ` · ${d.outlets.length}곳: ${d.outlets.join(', ')}`);
    parts.push(meta);
    const dm = el('div', { class: 'p-dom' + (d.dom ? '' : ' none') });
    if (!d.dom) dm.append(el('b', {}, '국내 미보도'), ' — 지금까지 수집한 국내 기사에서 같은 내용을 찾지 못함');
    else {
      const m = d.dom[3], t = m >= 120 ? `${Math.floor(m / 60)}시간 ${m % 60}분` : `${m}분`;
      dm.append(el('b', {}, m >= 10 ? `국내보다 ${t} 빠름` : '국내도 보도함'), ` — 국내 첫 보도 ${d.dom[0]} ${d.dom[2]}: `);
      if (d.dom_id) dm.append(el('button', { class: 'ref link sm', type: 'button', 'data-ref': d.dom_id }, d.dom[1] + ' ›'));
      else dm.append(el('span', {}, d.dom[1]));
    }
    parts.push(dm);
    if (d.why) {
      const w = el('div', { class: 'p-why' });
      w.append(el('small', {}, '국내 영향 (AI 판단)'), el('p', {}, d.why));
      parts.push(w);
    }
    if (d.bullets && d.bullets.length) {
      const b = el('div', { class: 'p-sum' });
      const bh = el('h3', {}, '원문 핵심 요약 '); bh.append(el('small', {}, 'AI가 원문 본문을 읽고 요약 · 참고용')); b.append(bh);
      const ul = el('ul');
      d.bullets.forEach(x => ul.append(el('li', { class: x.startsWith('국내 영향') ? 'imp' : '' }, x)));
      b.append(ul); parts.push(b);
    } else if (d.sum) parts.push(el('p', { class: 'p-lead' }, d.sum));
    else parts.push(el('p', { class: 'p-none' }, '유료 매체 기사라 제목만 번역됨 (본문 요약은 CNBC·AP·연준 등 무료 매체 핵심 기사만). 아래 원문에서 확인.'));
    if (d.cands && d.cands.length) {
      const c = el('div', { class: 'p-box' });
      const ch = el('h3', {}, `관련 국내 종목 후보 · ${d.theme} `); ch.append(el('small', {}, '뉴스 동반 언급 기준 추정 · 매수 추천 아님')); c.append(ch);
      const w = el('div', { class: 'p-cands' });
      d.cands.forEach(([n, code]) => w.append(el('span', { class: 'sk cand' }, n)));
      c.append(w); parts.push(c);
    }
    if (d.lead_en) parts.push(el('p', { class: 'p-en' }, d.lead_en));
    if (d.arts.length > 1) {
      parts.push(el('h3', {}, `같은 사건 보도 ${d.arts.length + d.more}건`));
      const ul = el('ul', { class: 'p-arts' });
      d.arts.forEach(([o, t, ti, u]) => { const li = el('li'); li.append(el('small', {}, `${o} · ${t}`), u ? el('a', { href: u, target: '_blank', rel: 'noopener' }, ti) : el('span', {}, ti)); ul.append(li); });
      parts.push(ul);
    }
    const src = el('div', { class: 'p-src' });
    src.append(el('h3', {}, `원문 · ${d.outlet}`));
    if (d.url) {
      if (d.via_google) src.append(el('p', { class: 'via' }, '구글 뉴스를 거쳐 원문 매체로 이동'));
      else src.append(el('a', { class: 'url', href: d.url, target: '_blank', rel: 'noopener' }, d.url));
      src.append(el('a', { class: 'open', href: d.url, target: '_blank', rel: 'noopener' }, '원문 열기 ↗'));
    }
    parts.push(src);
    pbody.replaceChildren(...parts);
  }
  function openPanel(item) {
    const id = item.dataset.id, d = DATA[id];
    if (!d) { loadDetail().then(() => DATA[id] || loadOld()).then(() => DATA[id] && openPanel(item)); return; }
    if (d.fx) {
      selected?.classList.remove('sel'); selected = item; item.classList.add('sel'); markRead(id);
      openFxPanel(item, d);
      $('close').hidden = false; panel.scrollTop = 0; replayPanel();
      if (isMobile() && !document.body.classList.contains('panel-on')) { document.body.classList.add('panel-on'); history.pushState({ panel: 1 }, ''); }
      return;
    }
    selected?.classList.remove('sel');
    selected = item; item.classList.add('sel'); markRead(id);

    const tags = el('div', { class: 'p-tags' });
    if (d.related) tags.append(el('span', { class: 'rel' }, '주식 관련'));
    [...new Set(d.tags)].forEach(t => tags.append(el('span', {}, t)));

    const meta = el('div', { class: 'p-meta' });
    meta.append('첫 보도 ', el('b', {}, d.first), ` · ${d.outlets.length}곳 보도: ${d.outlets.slice(0, 4).join(', ')}${d.outlets.length > 4 ? ' 외' : ''}`);
    const scoreLine = d.parts && Object.keys(d.parts).length
      ? el('p', { class: 'p-score', title: SORT_TIP }, `영향 점수 ${d.score} = ` + Object.entries(d.parts).map(([k, v]) => `${k} ${v > 0 ? '+' : ''}${v}`).join(' · '))
      : null;
    if (d.old) meta.append(el('span', { class: 'oldb' }, `${d.old}일 전 재료 — 이미 반영됐을 수 있음`));

    const parts = [tags, el('h2', {}, d.title), meta];
    if (scoreLine) parts.push(scoreLine);
    if (d.mismatch) {
      const w = el('div', { class: 'p-warn' });
      w.append(el('b', {}, '시세 확인 필요'), el('span', {}, d.mismatch + ' — 제목의 등락과 실제 등락이 반대라 목록 태그의 등락률을 숨기고 모멘텀·브리핑에서 뺐음. 옛 기사 재게재이거나 기사 날짜가 틀렸을 수 있음.'));
      parts.push(w);
    }
    if (d.mom) {
      const box = el('div', { class: 'p-mom' });
      const h = el('h3', {}, `단기 모멘텀 ${d.mom}점`);
      h.append(el('small', {}, '규칙 기반 점수 · 매수 추천 아님'));
      box.append(h);
      const ul = el('ul');
      d.mom_reasons.forEach(t => ul.append(el('li', {}, t)));
      box.append(ul);
      const mv = d.stocks.filter(([, c]) => d.moves[c]);
      if (mv.length) {
        const row = el('div', { class: 'p-moves' });
        mv.forEach(([n, c]) => {
          const m = d.moves[c];
          const chip = el('span', { class: m.pct > 0 ? 'up' : m.pct < 0 ? 'down' : '' }, `${n} ${m.basis || m.at} ${m.pct > 0 ? '+' : ''}${m.pct.toFixed(2)}%`);
          chip.title = `${m.basis || m.at} 기준 (Yahoo 지연 시세)`;
          row.append(chip);
        });
        box.append(row);
        box.append(el('small', { class: 'p-moves-note' }, '등락률은 직전 거래일 종가 대비 · 지연 시세 — 이미 오른 종목은 재료가 반영됐을 수 있음'));
      }
      parts.push(box);
    }
    if (d.ai_sum && d.ai_sum.length) {
      const box = el('div', { class: 'p-sum' });
      const h = el('h3', {}, 'AI 요약');
      h.append(el('small', {}, '기사 본문 기반'));
      box.append(h);
      const ul = el('ul');
      d.ai_sum.forEach(t => {   // [문장, 원문에 없는 숫자 있음]
        const [txt, bad] = Array.isArray(t) ? t : [t, false];
        const li = el('li', {}, txt);
        if (bad) li.append(' ', el('b', { class: 'p-chk', title: '요약의 숫자가 기사 본문에 없음 — 원문에서 확인' }, '원문 확인 필요'));
        ul.append(li);
      });
      box.append(ul);
      parts.push(box);
      if (d.lead) parts.push(el('h3', {}, '기사 앞부분'));
    }
    if (d.lead) parts.push(el('p', { class: 'p-lead' }, d.lead));

    if (d.cands && d.cands.length) {
      const box = el('div', { class: 'p-box' });
      box.append(el('h3', {}, '관련 종목 후보 (뉴스 동반 언급 기준 · 추정)'));
      const s = el('div', { class: 'p-stocks' });
      d.cands.forEach(([name, code]) => {
        const m = d.moves[code];
        const a = el('a', { href: `https://finance.naver.com/item/main.naver?code=${code}`, target: '_blank', rel: 'noopener' }, name);
        if (m && m.pct != null) a.append(el('small', { class: m.pct > 0 ? 'up' : m.pct < 0 ? 'down' : '' }, `${m.pct > 0 ? '+' : ''}${m.pct.toFixed(1)}%`));
        s.append(a);
      });
      box.append(s);
      box.append(el('small', { class: 'p-moves-note' }, '기사에 종목명은 없음. 같은 테마 기사에 자주 함께 나온 종목을 보여주는 것이라 실제 수혜 여부는 확인 필요.'));
      parts.push(box);
    }
    if (d.stocks.length) {
      const box = el('div', { class: 'p-box' });
      {
        box.append(el('h3', {}, '거론된 종목'));
        const s = el('div', { class: 'p-stocks' });
        d.stocks.forEach(([name, code]) => {
          const a = el('a', { href: `https://finance.naver.com/item/main.naver?code=${code}`, target: '_blank', rel: 'noopener', title: '네이버 증권에서 보기' }, name);
          a.append(el('small', {}, code)); s.append(a);
        });
        box.append(s);
      }
      parts.push(box);
    }

    if (d.arts.length) {   // 한 곳만 보도한 기사는 목록 없이 아래 '원문'만
      parts.push(el('h3', {}, `같은 사건 보도 ${d.arts.length + d.more}건`));
      const arts = el('ul', { class: 'p-arts' });
      d.arts.forEach(([outlet, time, title, url]) => {
        const li = el('li');
        li.append(el('small', {}, `${outlet} · ${time}`));
        li.append(url ? el('a', { href: url, target: '_blank', rel: 'noopener' }, title) : el('span', {}, title));
        arts.append(li);
      });
      if (d.more) arts.append(el('li', {}, `외 ${d.more}건`));
      parts.push(arts);
    }

    const src = el('div', { class: 'p-src' });
    src.append(el('h3', {}, `원문 · ${d.outlet}`));
    if (d.url) {
      if (d.via_google) src.append(el('p', { class: 'via' }, '구글 뉴스를 거쳐 언론사 페이지로 이동'));
      else src.append(el('a', { class: 'url', href: d.url, target: '_blank', rel: 'noopener' }, d.url));
      src.append(el('a', { class: 'open', href: d.url, target: '_blank', rel: 'noopener' }, '원문 열기 ↗'));
    }
    parts.push(src);

    // 👍/👎 피드백 (이 브라우저에만 저장, '복기'에서 파일로 내려받기)
    const fbBox = el('div', { class: 'p-fb' });
    fbBox.append(el('span', {}, '이 기사, 쓸모 있었나요?'));
    [['up', '👍 쓸모 있음'], ['down', '👎 별로']].forEach(([v, label]) => {
      const b = el('button', { type: 'button', class: 'fbb' + (fb[id]?.v === v ? ' on' : '') }, label);
      b.addEventListener('click', () => {
        if (fb[id]?.v === v) delete fb[id];
        else fb[id] = { v, t: d.title, mom: d.mom || 0, rel: d.related, at: new Date().toISOString() };
        save('mn_fb', fb); applyFb(); openPanel(item);
      });
      fbBox.append(b);
    });
    parts.push(fbBox);

    pbody.replaceChildren(...parts);
    $('close').hidden = false; panel.scrollTop = 0; replayPanel();
    if (isMobile() && !document.body.classList.contains('panel-on')) {
      document.body.classList.add('panel-on');   // 모바일: 전체 화면으로 열림
      history.pushState({ panel: 1 }, '');         // 휴대폰 '뒤로' 버튼으로도 닫히게
    }
  }
  const isMobile = () => window.matchMedia('(max-width:760px)').matches;
  if ($('fxfold')) {
    const b = $('fxfold'), t = b.textContent;
    b.addEventListener('click', () => { fxOpen = !fxOpen; b.textContent = fxOpen ? '접기' : t; b.setAttribute('aria-expanded', fxOpen); render(); });
  }
  function emptyPanel() {
    // 빈 칸 대신: 뉴스 탭 → 브리핑 3줄·일정, 브리핑·고객 탭 → 지금 핵심 5건 (같은 내용이 한 화면에 두 번 나오지 않게)
    const box = el('div', { class: 'p-home' });
    const sec = (title, node) => { const d = el('div', { class: 'ph-sec' }); d.append(el('h3', {}, title), node); box.append(d); };
    if (scope === 'brief' || scope === 'pb') {
      const ul = el('ul', { class: 'ph-top' });
      rows.filter(r => r.classList.contains('rel')).sort((a, b) => b.dataset.score - a.dataset.score).slice(0, 5).forEach(r => {
        const b = el('button', { type: 'button' }, r.querySelector('.ti').textContent.trim());
        b.addEventListener('click', () => openPanel(r));
        const li = el('li'); li.append(b); ul.append(li);
      });
      if (ul.children.length) sec('지금 핵심', ul);
    } else {
      const three = document.querySelector('#brief .b-three'), cal = document.querySelector('#brief .b-cal');
      if (three) {
        const c = three.cloneNode(true); c.querySelectorAll('.ref').forEach(x => x.remove());
        sec(document.querySelector('#brief .b-concl small').textContent, c);
      }
      if (cal) {
        const c = cal.cloneNode(true); [...c.children].slice(5).forEach(x => x.remove());
        sec('다가오는 일정', c);
      }
    }
    pbody.replaceChildren(box);
  }
  function closePanel(fromHistory) {
    selected?.classList.remove('sel'); selected = null;
    $('close').hidden = true;
    const wasOpen = document.body.classList.contains('panel-on');
    document.body.classList.remove('panel-on');
    panel.style.transform = ''; panel.style.transition = '';
    emptyPanel();
    if (wasOpen && !fromHistory && history.state && history.state.panel) history.back();
  }
  window.addEventListener('popstate', () => {
    if (document.body.classList.contains('panel-on')) closePanel(true);
  });
  // 오른쪽으로 밀어서 닫기 (모바일)
  let sx = 0, sy = 0, dragging = false;
  panel.addEventListener('touchstart', e => {
    if (!document.body.classList.contains('panel-on')) return;
    sx = e.touches[0].clientX; sy = e.touches[0].clientY; dragging = false;
  }, { passive: true });
  panel.addEventListener('touchmove', e => {
    if (!document.body.classList.contains('panel-on')) return;
    const dx = e.touches[0].clientX - sx, dy = e.touches[0].clientY - sy;
    if (!dragging && dx > 12 && Math.abs(dx) > Math.abs(dy) * 1.5) dragging = true;
    if (dragging) { panel.style.transition = 'none'; panel.style.transform = `translateX(${Math.max(0, dx)}px)`; }
  }, { passive: true });
  panel.addEventListener('touchend', e => {
    if (!dragging) return;
    const dx = e.changedTouches[0].clientX - sx;
    panel.style.transition = 'transform .18s ease-out';
    if (dx > Math.min(110, window.innerWidth * 0.28)) {
      panel.style.transform = 'translateX(100%)';
      setTimeout(() => closePanel(), 170);
    } else {
      panel.style.transform = '';
    }
    dragging = false;
  });
  document.querySelector('main').addEventListener('click', e => {
    if (e.target.closest('.subs')) return;   // 세부 소식 펼치기·링크
    const it = e.target.closest('.row,.wcard,.frow'); if (it) openPanel(it);
  });
  $('close').addEventListener('click', () => closePanel());
  document.addEventListener('keydown', e => {
    if (e.target.matches('input,select')) return;
    if (e.key === 'Escape') closePanel();
    const down = e.key === 'ArrowDown' || e.key === 'j', up = e.key === 'ArrowUp' || e.key === 'k';
    if ((down || up) && visible.length) {
      e.preventDefault();
      const i = visible.indexOf(selected);
      const next = visible[Math.max(0, Math.min(visible.length - 1, i + (down ? 1 : -1)))];
      openPanel(next); next.scrollIntoView({ block: 'nearest' });
    }
  });

  // ---- 필터·정렬·구분선 ----
  // 검색 대상: 화면 제목 + data-search(같은 사건 다른 제목·언론사·종목·테마), 한 번 만들어 둠
  const hay = r => r._hay || (r._hay = ((r.querySelector('.ti,h3,.ft')?.textContent || '') + ' ' + (r.dataset.search || '')).toLowerCase());
  function match(r, words) {
    return (!cat || (r.dataset.cats || '').split(' ').includes(cat)) &&
      (!theme.value || (r.dataset.themes || '').split(' ').includes(theme.value)) &&
      words.every(w => hay(r).includes(w));
  }
  let fxOpen = false;   // 해외 원문: 접어 둔 큰 사건 소식을 펼쳤나
  function render() {
    const words = q.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
    document.body.dataset.scope = scope;
    const isFx = scope === 'fx';
    $('foreign').hidden = !isFx;
    const isWorld = scope === 'world' || isFx, isBrief = scope === 'brief', isPb = scope === 'pb', isFlow = scope === 'flow' || isBrief || isPb;
    wrap.classList.toggle('open', scope !== 'flow'); panel.hidden = scope === 'flow';
    list.hidden = isWorld || isFlow; worldBox.hidden = !isWorld;
    $('flow').hidden = scope !== 'flow'; if (scope === 'flow') document.querySelectorAll('.hm-wrap').forEach(w => w.scrollLeft = w.scrollWidth);   // 최신 날짜부터
    $('brief').hidden = !isBrief; $('pb').hidden = !isPb;
    if ($('disc')) $('disc').hidden = scope !== 'mom';
    if ($('since')) $('since').hidden = scope !== 'rel' || !!words.length;
    if ($('hot')) $('hot').hidden = scope !== 'mom' || !!words.length;
    if ($('earlier')) $('earlier').hidden = scope !== 'mom' || !!words.length;
    catsel.disabled = isWorld || isFlow;
    theme.disabled = isWorld || isFlow; sort.disabled = isWorld || isFlow || scope === 'mom'; q.disabled = isFlow;

    if (isFlow) {
      visible = [];
      $('shown').textContent = ''; $('empty').hidden = true; newBtn.hidden = true;
      setBarH(); return;
    }
    if (isFx) {
      worldBox.hidden = true;
      visible = frows.filter(r => words.every(w => hay(r).includes(w)) && (words.length || fxOpen || !r.dataset.fold));
      if ($('fxfold')) $('fxfold').hidden = !!words.length;
      frows.forEach(r => r.hidden = !visible.includes(r)); markGroups($('fxlist'));
    } else if (isWorld) {
      visible = cards.filter(c => words.every(w => hay(c).includes(w)));
      cards.forEach(c => c.hidden = !visible.includes(c));
    } else {
      const key = scope === 'mom' ? 'mom' : sort.value;   // 모멘텀 보기는 항상 모멘텀 점수순
      visible = rows.filter(r =>
        (scope === 'mom' ? r.classList.contains('mom') :
         scope === 'rel' ? r.classList.contains('rel') :
         scope === 'un' ? r.classList.contains('un') :
         scope === 'dom' ? !r.classList.contains('world') : r.classList.contains('watch')) &&
        (!newOnly || r.classList.contains('new')) && match(r, words));
      visible.sort((a, b) => b.dataset[key] - a.dataset[key]);
      const frag = document.createDocumentFragment();
      let bucket = null;
      const top10 = scope === 'rel' && key === 'score' && !newOnly && !words.length && !cat && !theme.value && visible.length > 10;
      for (const [i, r] of visible.entries()) {
        if (top10 && (i === 0 || i === 10)) frag.append(el('div', { class: 'div' }, i ? '그 밖의 뉴스' : '지금 핵심 10'));
        if (key === 'time' && r.dataset.bucket !== bucket) {
          bucket = r.dataset.bucket;
          frag.append(el('div', { class: 'div' }, r.dataset.label));
        }
        r.classList.toggle('core', top10 && i < 10);
        frag.append(r);
      }
      list.replaceChildren(frag); markGroups(list);
      document.body.dataset.sort = key;
      const seenSk = new Set();   // 같은 종목 칩은 목록에서 처음 나올 때만
      for (const r of visible) {
        const sk = r.querySelector('.m-stock .sk'); if (!sk) continue;
        const n = (sk.querySelector('.skn') || sk).textContent.trim();
        sk.classList.toggle('dup', seenSk.has(n)); seenSk.add(n);
      }
    }
    $('shown').textContent = visible.length.toLocaleString() + '건';
    $('empty').hidden = visible.length > 0;
    if (scope === 'watch' && !watch.length) { $('empty').hidden = false; $('empty').textContent = '관심종목 설정에서 종목을 추가하면 여기에 모임'; }
    else {
      const filtered = q.value.trim() || cat || theme.value || newOnly;
      $('empty').replaceChildren(document.createTextNode(filtered ? '조건에 맞는 뉴스 없음' : '아직 뉴스 없음 — 다음 수집 때 채워짐'));
      if (filtered) {
        const b = el('button', { type: 'button' }, '검색어·필터 모두 지우기');
        b.addEventListener('click', () => { q.value = ''; cat = ''; catsel.value = ''; theme.value = ''; newOnly = false; newBtn.classList.remove('on'); render(); q.focus(); });
        $('empty').append(document.createElement('br'), b);
      }
    }

    const nNew = rows.filter(r => r.classList.contains('new') && (scope !== 'rel' || r.classList.contains('rel'))
                                  && (scope !== 'mom' || r.classList.contains('mom'))).length;
    newBtn.hidden = isWorld || (!nNew && !newOnly); $('newcount').textContent = nNew;
    setBarH();
  }

  // ---- 2단 탭: 국내 ▾ / 해외 ▾ / 브리핑 / 복기 ----
  const GROUP = { rel: 'kr', mom: 'kr', dom: 'kr', un: 'kr', watch: 'kr', fx: 'fx', world: 'fx' };
  const lastSub = load('mn_sub', { kr: 'rel', fx: 'fx' });

  // ---- 탭 선택 표시: 선택된 탭 아래로 흰 판이 미끄러짐 ----
  const thumb = document.querySelector('#scope .seg-thumb');
  const placeThumb = (instant) => {
    if (!thumb) return;
    const on = document.querySelector('#scope .gbtn.on'); if (!on) return;
    thumb.classList.toggle('still', !!instant);
    thumb.style.width = on.offsetWidth + 'px'; thumb.style.height = on.offsetHeight + 'px';
    const seg = thumb.parentElement, a = on.getBoundingClientRect(), b = seg.getBoundingClientRect();
    thumb.style.transform = `translate(${a.left - b.left + seg.scrollLeft - seg.clientLeft}px, ${a.top - b.top - seg.clientTop - 2}px)`;
  };
  window.addEventListener('resize', () => placeThumb(true));
  document.fonts && document.fonts.ready.then(() => placeThumb(true));
  // 묶음 목록: 제목줄 사이 보이는 줄 중 첫 줄(g1)·끝 줄(gN) 표시 → 모서리 둥글게, 첫 줄 구분선 없음
  const markGroups = box => {
    let first = true, last = null;
    for (const c of box.children) {
      if (!c.classList.contains('row')) { if (last) last.classList.add('gN'); first = true; last = null; continue; }
      c.classList.remove('g1', 'gN');
      if (c.hidden) continue;
      if (first) { c.classList.add('g1'); first = false; }
      last = c;
    }
    if (last) last.classList.add('gN');
  };
  const replayPanel = () => { pbody.classList.remove('pin'); void pbody.offsetWidth; pbody.classList.add('pin'); };
  function closeMenus() { document.querySelectorAll('.gmenu').forEach(m => m.hidden = true); document.querySelectorAll('.grp').forEach(g => g.classList.remove('open')); }
  function setScope(sc) {
    scope = sc;
    const g = GROUP[sc];
    if (g) { lastSub[g] = sc; save('mn_sub', lastSub); }
    document.querySelectorAll('#scope .gbtn').forEach(b => b.classList.toggle('on', (b.dataset.group || b.dataset.scope) === (g || sc)));
    document.querySelectorAll('#scope .gmenu button').forEach(b => b.classList.toggle('on', b.dataset.scope === sc));
    requestAnimationFrame(() => placeThumb(false));
    document.querySelectorAll('#scope .grp').forEach(grp => {
      const cur = grp.querySelector(`.gmenu button[data-scope="${lastSub[grp.dataset.group]}"]`);
      grp.querySelector('.gsub').textContent = cur ? cur.firstChild.textContent.trim() : '';
    });
    closeMenus(); render();
    if (!selected) emptyPanel();
  }
  $('scope').addEventListener('click', e => {
    const b = e.target.closest('button'); if (!b) return;
    if (b.dataset.scope) return setScope(b.dataset.scope);
    // 그룹 버튼: 이름 → 마지막으로 보던 세부 보기로 바로 이동 / 오른쪽 ▾ → 세부 보기 메뉴
    const grp = b.closest('.grp'), g = b.dataset.group, menu = grp.querySelector('.gmenu');
    const wasOpen = !menu.hidden;
    if (GROUP[scope] !== g) setScope(lastSub[g]);
    closeMenus();
    if (e.target.closest('.gcaret') && !wasOpen) { menu.hidden = false; grp.classList.add('open'); }
  });
  document.addEventListener('click', e => { if (!e.target.closest('#scope')) closeMenus(); });
  catsel.addEventListener('change', () => {
    cat = catsel.value; render();
  });
  newBtn.addEventListener('click', () => { newOnly = !newOnly; newBtn.classList.toggle('on', newOnly); render(); });
  q.addEventListener('input', render);
  theme.addEventListener('change', render);
  sort.addEventListener('change', render);
  // ---- 휴대폰: 정렬·분야·테마를 필터 버튼 하나로 접음 (누르면 둘째 줄에 펼침) ----
  const fbtn = $('filterbtn');
  const markFilter = () => fbtn.classList.toggle('on', !!(catsel.value || theme.value || sort.value !== 'score'));
  fbtn.addEventListener('click', () => {
    const open = !document.body.classList.contains('filters-open');
    document.body.classList.toggle('filters-open', open); fbtn.setAttribute('aria-expanded', open); setBarH();
  });
  [catsel, theme, sort].forEach(e => e.addEventListener('change', markFilter));
  setTimeout(markFilter);   // 이전 화면 상태를 되살린 뒤 표시

  // ---- PB 뷰: 고객 고르기 (이 브라우저에 기억) ----
  const pbPick = document.querySelector('.pb-pick');
  function setClient(id) {
    if (!pbPick || !pbPick.querySelector(`[data-client="${id}"]`)) return;
    pbPick.querySelectorAll('.pb-c').forEach(b => { const on = b.dataset.client === id; b.classList.toggle('on', on); b.setAttribute('aria-selected', on); });
    document.querySelectorAll('.pb-client').forEach(d => d.hidden = d.dataset.client !== id);
    save('mn_pbc', id);
  }
  if (pbPick) {
    pbPick.addEventListener('click', e => { const b = e.target.closest('.pb-c'); if (b) setClient(b.dataset.client); });
    setClient(load('mn_pbc', pbPick.querySelector('.pb-c').dataset.client));
  }

  function setBarH() {
    document.documentElement.style.setProperty('--bar-h', document.querySelector('.bar').offsetHeight + 'px');
  }
  window.addEventListener('resize', setBarH);
  if (window.ResizeObserver) new ResizeObserver(setBarH).observe(document.querySelector('.bar'));   // 바 높이가 바뀌면 바로 (지표판·구분선 위치)
  setMarket(false);
  applyWatch();
  applyFb();
  emptyPanel();

  // ---- 새 버전 확인: 열어둔 페이지가 3분마다 version.json을 보고, 새 기사가 있으면 안내 ----
  const liveBtn = $('live');
  // 거래일 08:05~15:40에 40분 넘게 새 수집이 없으면 알림 (낡은 화면을 최신으로 착각하지 않게)
  function lagMinutes(generated, now, days) {
    const kst = new Date(now.getTime() + 9 * 3600e3), day = kst.toISOString().slice(0, 10), t = kst.getUTCHours() * 60 + kst.getUTCMinutes();
    if (!days.includes(day) || t < 485 || t > 940) return 0;
    const open = new Date(day + 'T08:05:00+09:00');
    return Math.floor((now - Math.max(new Date(generated), open)) / 60000);
  }
  function showLag(generated) {
    const m = lagMinutes(generated, new Date(), $('lag').dataset.days.split(' '));
    $('lag').hidden = m < 40;
    $('lag').textContent = `갱신 ${m}분째 멈춤`;
  }
  window.lagMinutes = lagMinutes;
  async function checkLive() {
    showLag(GENERATED);
    try {
      const v = await (await fetch('version.json?t=' + Date.now(), { cache: 'no-store' })).json();
      if (v.generated) showLag(v.generated);
      if (!v.generated || v.generated === GENERATED) return false;
      const known = new Set([...document.querySelectorAll('[data-id]')].map(e => e.dataset.id));
      const n = v.ids.filter(id => !known.has(id)).length;
      liveBtn.textContent = n ? `새 기사 ${n}건 · 새로고침` : '업데이트됨 · 새로고침';
      liveBtn.hidden = false;
      return true;
    } catch { return null; }
  }
  function reloadKeepingView() {
    // 보던 보기·정렬·검색·스크롤 위치를 기억했다가 새로고침 후 복원
    sessionStorage.setItem('mn_view', JSON.stringify({ scope, sort: sort.value, q: q.value, cat, y: window.scrollY }));
    location.reload();
  }
  liveBtn.addEventListener('click', reloadKeepingView);
  // ↻ 버튼: 새 수집 결과가 있으면 새로고침, 없으면 '최신 상태' 안내
  const refreshBtn = $('refresh');
  refreshBtn.addEventListener('click', async () => {
    refreshBtn.classList.add('spin');
    const fresh = await checkLive();
    if (fresh === false) {
      refreshBtn.classList.remove('spin');
      toast('이미 최신 상태 · ' + new Date(GENERATED).toLocaleTimeString('ko-KR', { hour: '2-digit', minute: '2-digit' }) + ' 수집');
    } else {
      reloadKeepingView();   // 새 결과가 있거나 확인 실패 → 그냥 새로고침
    }
  });
  function toast(msg) {
    const t = el('div', { class: 'toast', role: 'status' }, msg);
    document.body.append(t);
    setTimeout(() => t.classList.add('out'), 1600);
    setTimeout(() => t.remove(), 2000);
  }
  checkLive();
  setInterval(checkLive, 180000);
  document.addEventListener('visibilitychange', () => { if (!document.hidden) checkLive(); });

  const view = (() => { try { return JSON.parse(sessionStorage.getItem('mn_view')); } catch { return null; } })();
  sessionStorage.removeItem('mn_view');
  if (view) {
    scope = view.scope || scope; sort.value = view.sort || sort.value; q.value = view.q || ''; cat = view.cat || '';
    setScope(scope);
    catsel.value = cat;
  }
  render();
  if (view) requestAnimationFrame(() => window.scrollTo(0, view.y || 0));
})();
"""
