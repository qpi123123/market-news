"""단기 모멘텀 점수 — 테마주 매매용. '종목에 짧게 강한 수급이 붙을 만한 재료'를 위로 올림.

점수 구성 (높을수록 위)
- 촉매 단어: 수주·공급계약·임상·승인·특허·신제품·정책 수혜·상한가·특징주 등
- 신선도: 첫 보도가 최근일수록 가산, 며칠 전 재료면 크게 감점
- 개별 종목 거론: 종목이 있으면 가산, 코스닥 종목이면 추가 가산 (대형 이슈보다 개별 재료 우선)
- 테마 급증: 오늘 그 테마 뉴스 건수가 최근 7일 평균의 1.5배 이상
- AI 판단: 단기 주가 반응 가능성(0~3)
거론 종목의 당일 등락률(Yahoo, 지연 시세)을 함께 붙여 이미 반영됐는지 볼 수 있게 함.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import re
from datetime import datetime, timedelta

import keywords as kw
from process import OLD_NEWS_DAYS, Story
from sources import SourceStatus, fetch_quote

MAX_PRICE_LOOKUPS = 25   # 한 실행에 등락률을 조회할 종목 수 (Yahoo 요청 제한 대비)
SURGE_RATIO = 1.5

# 촉매 단어 → 패널에 보여줄 짧은 이름
CATALYSTS = {
    "수주": "수주", "공급계약": "공급계약", "단일판매": "공급계약", "계약 체결": "계약", "납품": "납품",
    "임상": "임상", "FDA": "FDA", "품목허가": "허가", "승인": "승인", "기술이전": "기술이전", "특허": "특허",
    "신제품": "신제품", "출시": "출시", "양산": "양산", "세계 최초": "세계 최초", "국내 최초": "국내 최초", "독점": "독점",
    "수혜": "정책 수혜", "국책": "국책과제", "선정": "선정", "지정": "지정", "예산": "예산",
    "인수": "M&A", "합병": "M&A", "M&A": "M&A", "지분 투자": "지분 투자", "MOU": "MOU", "공동개발": "공동개발",
    "흑자전환": "흑자전환", "어닝 서프라이즈": "어닝 서프라이즈", "최대 실적": "최대 실적", "무상증자": "무상증자",
    "자사주 소각": "자사주 소각", "상한가": "상한가", "급등": "급등", "신고가": "신고가", "특징주": "특징주",
}
NEGATIVE = ["하한가", "급락", "유상증자", "횡령", "배임", "거래정지", "상장폐지", "감사의견", "불성실공시", "소송", "실패", "철회"]

# 짧은 촉매 단어는 다른 단어 안에 든 경우 무시 ('무인수상정'의 '인수', '인수위', '자승인' 등)
_BOUNDED = {"인수", "승인", "지정", "선정", "특허", "수주", "임상", "출시", "독점", "예산", "수혜", "납품", "양산"}
_CAT_RE = {w: re.compile(rf"(?<![가-힣]){re.escape(w)}(?!위|인계|자)" if w in _BOUNDED else re.escape(w)) for w in CATALYSTS}
# 국내 종목 없이 미국 종목만 다룬 기사 (미국장 분야에서 보여주고, 국내 단기 모멘텀에서는 뺌)
US_ONLY = re.compile(r"美\s*특징주|미국 ?특징주|\[GAM\]|뉴욕증시|개장\s?전|시간외|나스닥|월가")
# 칼럼·사설·훈계형 제목
OPINION = re.compile(r"\[(?:칼럼|사설|시론|기고|데스크|기자수첩|오피니언|논단|시평)|마라[…\.\"'”’]*$|마라…|말아야")

# 종목 추천 홍보성 기사(방송·리딩 광고)는 모멘텀에서 제외
PROMO = re.compile(r"고래사냥|적중|대박|예감|투자본부|내일장|월요일에 선택|이 종목은|종목은\?|추천주|급등주 공개|무료 공개|리딩|수익률 \d+%|매수 타이밍|top\s*\d|TOP\s*\d")


def score_momentum(stories: list[Story], theme_log: dict, stock_markets: dict[str, str], now: datetime,
                   disclosures: list[dict] | None = None) -> None:
    # 종목별 오늘 공시 (호재·악재)
    disc: dict[str, list[dict]] = {}
    for d in disclosures or []:
        disc.setdefault(d["code"], []).append(d)
    # 테마 급증: 오늘(주식 관련 사건 기준) vs 지난 7일 평균
    today = {}
    for s in stories:
        if s.stock_related:
            for t in s.themes:
                today[t] = today.get(t, 0) + 1
    past_days = [(now.date() - timedelta(days=i)).isoformat() for i in range(1, 8)]
    hot = set()
    for t, n in today.items():
        past = [theme_log.get(d, {}).get(t, 0) for d in past_days if d in theme_log]
        avg = sum(past) / len(past) if past else 0
        if past and n >= 3 and n >= SURGE_RATIO * max(avg, 1):
            hot.add(t)

    for s in stories:
        s.momentum, s.mom_reasons = 0.0, []
        if not s.stock_related or PROMO.search(s.lead.title) or OPINION.search(s.lead.title):
            continue
        if not s.stocks and US_ONLY.search(s.lead.title):
            continue
        text = " ".join(a.title for a in s.articles[:6])
        cats = list(dict.fromkeys(label for word, label in CATALYSTS.items() if _CAT_RE[word].search(text)))
        negs = kw.find(text, NEGATIVE)
        hours = (now - s.first_published).total_seconds() / 3600
        kosdaq = [st[0] for st in s.stocks if stock_markets.get(st[1]) == "코스닥"]
        surge = [t for t in s.themes if t in hot]
        ai_mom = (s.ai or {}).get("mom", 0)
        related = [r[0] for r in s.related_stocks] if not s.stocks else []
        good_disc = [(st[0], d["type"] + (f"({d['amt']})" if d.get("amt") else "")) for st in s.stocks
                     for d in disc.get(st[1], []) if d["sign"] > 0]
        big_disc = any((d.get("ratio") or 0) >= 10 for st in s.stocks for d in disc.get(st[1], []) if d["sign"] > 0)
        bad_disc = [(st[0], d["type"]) for st in s.stocks for d in disc.get(st[1], []) if d["sign"] < 0]

        score = (
            2.5 * min(len(cats), 3)
            + (4 if hours < 6 else 2 if hours < 24 else 0)
            - (8 if s.days_old >= OLD_NEWS_DAYS else 0)
            + (3 if s.stocks else 0) + (2 if kosdaq else 0)
            + 3 * bool(surge)
            + 2.5 * ai_mom
            + 0.5 * min(len(s.outlets), 6)
            - 1.5 * len(negs)
            + (0.5 if related else 0)                  # 종목명은 없지만 테마 관련 종목 후보가 있음 (추정이라 작게)
            - (4 if s.novelty else 0)                  # 며칠 전에 비슷한 재료가 이미 나옴
            + (3 if good_disc else 0) + (2 if big_disc else 0) - (2 if bad_disc else 0)
        )
        # 재료 근거(촉매 단어·테마 급증·AI 최고점(3)·호재 공시)가 하나도 없으면 모멘텀으로 보지 않음
        if not (cats or surge or ai_mom >= 3 or good_disc):
            continue
        s.momentum = round(score, 1)
        if cats:
            s.mom_reasons.append("촉매: " + ", ".join(cats[:4]))
        if hours < 24:
            s.mom_reasons.append(f"새 재료 (첫 보도 {int(hours)}시간 전)" if hours >= 1 else "새 재료 (1시간 이내)")
        if kosdaq:
            s.mom_reasons.append("코스닥 개별 종목: " + ", ".join(kosdaq[:3]))
        if good_disc:
            s.mom_reasons.append("같은 종목 공시: " + ", ".join(f"{n} {t}" for n, t in good_disc[:2]))
        if related:
            s.mom_reasons.append("관련 종목 후보(뉴스 동반 언급): " + ", ".join(related))
        if surge:
            s.mom_reasons.append("테마 뉴스 급증: " + ", ".join(surge))
        if ai_mom:
            s.mom_reasons.append(f"AI 판단 단기 반응 가능성 {ai_mom}/3")
        if negs:
            s.mom_reasons.append("주의 단어: " + ", ".join(negs[:3]))
        if bad_disc:
            s.mom_reasons.append("주의 공시: " + ", ".join(f"{n} {t}" for n, t in bad_disc[:2]))
        if s.novelty:
            s.mom_reasons.append(f"비슷한 재료가 {s.novelty[0]}일 전에도 보도됨 (재탕 가능성)")

    # 같은 종목·같은 촉매 재료가 제목이 달라 여러 사건으로 나뉜 경우 → 보도 많은 사건 하나만 모멘텀에 남김
    # (1곳짜리 '어떤 회사길래' 같은 제목보다 여러 매체가 다룬 사실 위주 제목이 대표가 되게)
    seen: set[tuple[str, str]] = set()
    for s in sorted((s for s in stories if s.momentum > 0), key=lambda s: (-len(s.outlets), -s.momentum)):
        cat = next((r[4:].split(",")[0].strip() for r in s.mom_reasons if r.startswith("촉매: ")), "")
        keys = {(st[1], cat) for st in s.stocks[:2]} if cat and s.stocks else set()
        if keys & seen:
            s.momentum, s.mom_reasons = 0.0, []
            continue
        seen |= keys


def _quote(code: str, market: str):
    q = fetch_quote("종목", code, code + (".KQ" if market == "코스닥" else ".KS"), 1, "")
    if q.price is None or q.pct is None:
        return code, None
    return code, {"pct": round(q.pct, 2), "price": q.price,
                  "at": f"{q.as_of.month}/{q.as_of.day} {q.as_of:%H:%M}" if q.as_of else ""}


def stock_moves(stories: list[Story], stock_markets: dict[str, str],
                disclosures: list[dict] | None = None) -> tuple[dict, SourceStatus]:
    """모멘텀 상위 사건에 거론된 종목(+관련 종목 후보, 호재 공시 종목)의 등락률."""
    codes = []
    for s in sorted(stories, key=lambda s: s.momentum, reverse=True):
        for code in [st[1] for st in s.stocks[:2]] + [r[1] for r in s.related_stocks[:1]]:
            if code not in codes:
                codes.append(code)
        if len(codes) >= MAX_PRICE_LOOKUPS:
            break
    for d in (disclosures or [])[:12]:
        if d["code"] not in codes:
            codes.append(d["code"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        moves = {c: m for c, m in pool.map(lambda c: _quote(c, stock_markets.get(c, "")), codes) if m}
    return moves, SourceStatus("거론 종목 등락률 (Yahoo, 지연 시세)", bool(moves) or not codes, len(moves),
                               f"{len(codes)}종목 조회")
