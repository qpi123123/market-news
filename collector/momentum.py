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
from process import OLD_NEWS_DAYS, Story, is_feature
from sources import KST, SourceStatus, fetch_quote

MAX_PRICE_LOOKUPS = 25   # 한 실행에 등락률을 조회할 종목 수 (Yahoo 요청 제한 대비)
SURGE_RATIO = 1.5
FLAG_POINTS = 6

# 촉매 단어 → 패널에 보여줄 짧은 이름
CATALYSTS = {
    "수주": "수주", "공급계약": "공급계약", "단일판매": "공급계약", "계약 체결": "계약", "납품": "납품",
    "임상": "임상", "FDA": "FDA", "품목허가": "허가", "승인": "승인", "기술이전": "기술이전", "특허": "특허",
    "신제품": "신제품", "출시": "출시", "양산": "양산", "세계 최초": "세계 최초", "국내 최초": "국내 최초", "독점": "독점",
    "수혜": "정책 수혜", "국책": "국책과제", "선정": "사업자 선정", "지정": "지정", "예산": "예산",
    "인수": "M&A", "합병": "M&A", "M&A": "M&A", "지분 투자": "지분 투자", "MOU": "MOU", "공동개발": "공동개발",
    "흑자전환": "흑자전환", "어닝 서프라이즈": "어닝 서프라이즈", "최대 실적": "최대 실적", "무상증자": "무상증자",
    "자사주 소각": "자사주 소각", "매입·소각": "자사주 소각", "자사주 매입": "자사주 매입", "공개매수": "공개매수",
}
# 가격이 이미 움직였다는 단어 — 재료가 아니라 결과라서 촉매로 치지 않고 '이미 반영' 표시만 (점수 감점)
PRICED_WORDS = ["상한가", "급등", "신고가", "특징주", "급상승"]
# 악재: 감점이 아니라 모멘텀에서 제외. 단, 호재로 뒤집히는 조합은 예외
EXCLUDE = re.compile(r"철회|해지|취소|무산|횡령|배임|거래정지|상장폐지|유상증자|해킹|유출|과징금|압수수색|리콜|영업정지|하한가|존립|부도|파산|부적합|셧다운|(?:임상|시험|개발|입찰|인수|매각|계약)[^,…]{0,12}실패|실패[^,…]{0,6}(?:쇼크|충격)")
EXCLUDE_OK = re.compile(r"(?:해킹|유출)[^,]*(?:보안주|관련주|수혜|솔루션)|유상증자\s*(?:철회|취소|무산)|거래정지\s*해제|상장폐지\s*(?:사유\s*)?해소|관리종목\s*해제|취소\s*소송\s*승소")


def bad_news(title: str) -> bool:
    """악재 제목인가 (호재로 뒤집히는 말은 빼고 봄)."""
    return bool(EXCLUDE.search(EXCLUDE_OK.sub("", title)))


# 약한 재료(행사·수상) — 진짜 촉매가 없으면 제외, 있으면 감점
WEAK = re.compile(r"수상|표창|수출의\s*탑|기념|협약식|봉사|후원|시상|감사패|기부|캠페인|올해의|어워드|브랜드\s*대상|대상\s*받|랭킹|평판")
# 재료가 아닌 기사 형식 → 모멘텀 제외
#  · 해설·사례 분석 ('…포인트는', 'M&A 성공 전략', '어떤 회사길래')
#  · 펀드·ETF 상품 기사 ('레버리지 ETF 수익률')
#  · 통계·정부 발표 ('특허등록 한국 1위', '특허심사 공동연구')
NOT_CATALYST = re.compile(
    r"포인트는|포인트\?|길래|어떤\s*회사|비결|성공\s*전략|전략은|사례|분석\]|\[분석|해부|A to Z|총정리|"
    r"ETF|ETN|펀드|레버리지|인버스|수익률\s*(?:1위|상위|\d)|"
    r"특허청|특허\s*(?:심사|등록|출원)\s*(?:\S+\s*)?(?:1위|순위|건수|공동|통계|세계)|세계\s*정상|국가별|한국\s*1위|공동연구|통계")
# 제목 속 등락률 ('26% 급등', '12% 상승', '7%↓')
TITLE_UP = re.compile(r"주가\s*(\d+(?:\.\d+)?)\s*%\s*$")   # 특징주 제목 끝 '…주가 12%' (오름)
TITLE_MOVE = re.compile(r"(\d+(?:\.\d+)?)\s*%\s*(급등|상승|오름|올라|↑|강세|뛰|급락|하락|내림|내려|↓|약세|빠)")
NEGATIVE = ["하한가", "급락", "유상증자", "횡령", "배임", "거래정지", "상장폐지", "감사의견", "불성실공시", "소송", "실패", "철회"]

# 짧은 촉매 단어는 다른 단어 안에 든 경우 무시 ('무인수상정'의 '인수', '인수위', '자승인' 등)
_BOUNDED = {"인수", "승인", "지정", "선정", "특허", "수주", "임상", "출시", "독점", "예산", "수혜", "납품", "양산"}
_CAT_RE = {w: re.compile(rf"(?<![가-힣]){re.escape(w)}(?!위|인계|자)" if w in _BOUNDED else re.escape(w)) for w in CATALYSTS}
_CAT_RE["국책"] = re.compile(r"국책(?!은행|연구)")   # '국책은행' '국책연구원'은 과제가 아님
_CAT_RE["자사주 매입"] = re.compile(r"자사주[^,…]{0,8}매입")   # '자사주 추가 매입', '자사주 300억 매입'
# '선정'은 사업·과제를 따낸 경우만 ('올해의 항공사 선정' 같은 수상성 선정 제외)
_CAT_RE["선정"] = re.compile(r"(?:사업자|우선협상|협상대상|공급사|공급업체|협력사|파트너|과제|수행기관|주관사|시행사|납품업체|벤더)\S*\s*(?:로\s*|으로\s*)?선정")
# '승인'은 허가를 받은 경우만 ('사람 승인 필수', '승인 절차' 제외)
_CAT_RE["승인"] = re.compile(r"(?<![가-힣])승인(?!자|\s*(?:필수|필요|절차|없이|전|대기|여부|거부|불발))")
# '수혜'는 정책·제도 수혜만 ('수혜 기대 포인트는' 같은 막연한 수혜 제외)
_CAT_RE["수혜"] = re.compile(r"(?:정책|정부|법안|법|제도|규제|예산|보조금|관세|세제)\S*\s*(?:\S+\s*){0,2}수혜")
# 국내 종목 없이 미국 종목만 다룬 기사 (미국장 분야에서 보여주고, 국내 단기 모멘텀에서는 뺌)
US_ONLY = re.compile(r"美\s*특징주|미국 ?특징주|\[GAM\]|뉴욕증시|개장\s?전|시간외|나스닥|월가")
# 칼럼·사설·훈계형 제목
OPINION = re.compile(r"\[(?:칼럼|사설|시론|기고|데스크|기자수첩|오피니언|논단|시평)|마라[…\.\"'”’]*$|마라…|말아야")

# 종목 추천 홍보성 기사(방송·리딩 광고)는 모멘텀에서 제외
PROMO = re.compile(r"고래사냥|적중|대박|예감|투자본부|내일장|월요일에 선택|이 종목은|종목은\?|추천주|급등주 공개|무료 공개|리딩|수익률 \d+%|매수 타이밍|top\s*\d|TOP\s*\d")


def flags(hours: float, ai_mom: int, outlets: int, surge: bool, disc: bool, novelty: bool, rising: bool = False) -> list[str]:
    """뽑힐 때의 조건. 기록에 남겨 어떤 조건이 실제로 통했는지 learn.tune이 비교."""
    return [name for on, name in (
        (hours < 6, "6시간 안 보도"), (ai_mom >= 2, "AI 반응 2점↑"), (outlets >= 5, "언론사 5곳↑"), (outlets <= 1, "단독 보도"),
        (surge, "테마 급증"), (disc, "호재 공시"), (novelty, "재탕 의심"), (rising, "오르는 테마")) if on]


def score_momentum(stories: list[Story], theme_log: dict, stock_markets: dict[str, str], now: datetime,
                   disclosures: list[dict] | None = None, weights: dict[str, float] | None = None, rising=None) -> None:
    """weights: 복기 성과로 정한 촉매별 배수 (learn.tune). 비어 있으면 모두 1배.
    rising(제목, 테마들): 최근 급등 기사가 나온 테마에 속하나 (misses.rising)."""
    weights = weights or {}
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
        known = sum(bool(theme_log.get(d, {}).get(t)) for d in past_days) >= 2   # 사전에 새로 넣은 테마는 비교할 과거가 없음
        if past and known and n >= 3 and n >= SURGE_RATIO * max(avg, 1):
            hot.add(t)

    for s in stories:
        s.momentum, s.mom_reasons, s.mom_flags = 0.0, [], []
        if not s.stock_related or PROMO.search(s.lead.title) or OPINION.search(s.lead.title):
            continue
        if not s.stocks:   # 기사에 종목이 직접 나오지 않으면 모멘텀 아님 (테마·통계·정부 기사)
            continue
        if NOT_CATALYST.search(s.lead.title) or is_feature(s):   # 해설·펀드·통계 기사
            continue
        text = " ".join(a.title for a in s.articles[:6])
        if any(bad_news(a.title) for a in s.articles[:3]):   # 철회·해지·횡령 등 악재 → 모멘텀 아님
            continue
        priced = kw.find(text, PRICED_WORDS)
        weak = bool(WEAK.search(s.lead.title))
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
            2.5 * min(len(cats), 3) * (sum(weights.get(c, 1) for c in cats) / len(cats) if cats else 1)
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
            - (2 if priced else 0)                     # 이미 오른 뒤의 기사
            - (3 if weak else 0)                       # 수상·행사성 기사
        )
        # 재료 근거(촉매 단어·테마 급증·AI 최고점(3)·호재 공시)가 하나도 없으면 모멘텀으로 보지 않음
        if not (cats or surge or ai_mom >= 3 or good_disc):
            continue
        if weak and not (cats or good_disc):   # 수상·표창만 있는 기사는 재료로 보지 않음
            continue
        s.mom_flags = flags(hours, ai_mom, len(s.outlets), bool(surge), bool(good_disc), bool(s.novelty),
                            bool(rising and rising(s.lead.title, s.themes)))
        score += sum(FLAG_POINTS * (weights.get(f, 1) - 1) for f in s.mom_flags)   # 성과로 검증된 조건만 가감 (최대 ±3점)
        s.momentum = round(score, 1)
        if cats:
            s.mom_reasons.append("촉매: " + ", ".join(cats[:4]))
            tuned = [f"{c} ×{weights[c]:g}" for c in cats if c in weights]
            if tuned:
                s.mom_reasons.append("지난 성과 반영: " + ", ".join(tuned))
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
        if priced:
            s.mom_reasons.append("이미 반영: 기사에 " + ", ".join(priced[:2]) + " (가격이 먼저 움직임)")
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
        codes = [st[1] for st in s.stocks[:2]] or [r[1] for r in s.related_stocks[:1]]
        # 촉매가 같으면 같은 재료, 촉매가 없으면 종목만으로 같은 재료로 봄 (수상 기사 2건이 따로 뜨던 문제)
        keys = {(c, cat) for c in codes} if cat else {(c, "") for c in codes}
        if keys & seen:
            s.momentum, s.mom_reasons = 0.0, []
            continue
        seen |= keys | {(c, "") for c in codes}


# 숫자 없이 방향만 있는 제목 ('하락세', '급등') — 종목명이 제목에 있을 때만 봄
TITLE_DIR_UP = re.compile(r"급등|상한가|강세|상승세|오름세|신고가|치솟|껑충|반등")
TITLE_DIR_DOWN = re.compile(r"급락|하한가|약세|하락세|내림세|신저가|폭락|추락|곤두박질")


def _claim(title: str, name: str) -> tuple[float | None, str]:
    """제목이 말하는 등락: (숫자 %, '') 또는 (+1/-1, '방향'). 없으면 (None, '')."""
    t = TITLE_MOVE.search(title)
    if t:
        return float(t.group(1)) * (-1 if t.group(2) in ("급락", "하락", "내림", "내려", "↓", "약세", "빠") else 1), ""
    u = TITLE_UP.search(title.strip())
    if u:
        return float(u.group(1)), ""
    if name in title:
        up, down = bool(TITLE_DIR_UP.search(title)), bool(TITLE_DIR_DOWN.search(title))
        if up != down:
            return (1.0 if up else -1.0), "방향"
    return None, ""


def price_checks(stories: list[Story], moves: dict, priced_pct: float) -> int:
    """등락률을 받은 뒤 모든 기사 점검:
    ① 제목의 '20% 급등'·'하락세'와 실제 등락률 방향이 반대(또는 숫자가 크게 다름)면 '시세 불일치'
       → 목록의 종목 태그에서 등락률을 숨기고 '확인' 표시, 영향순 −6, 모멘텀·브리핑에서 뺌
       (예: 12/6 '깨끗한나라 20% 급등' 기사 ↔ 12/4 종가 −6.8%: 기사가 예전 재료이거나 날짜가 틀린 경우)
    ② 거론 종목이 이미 priced_pct% 넘게 올랐으면 '이미 반영' 표시. 반환: 모멘텀에서 뺀 건수."""
    cut = 0
    for s in stories:
        if not s.stocks:
            continue
        m = moves.get(s.stocks[0][1])
        if not m or m.get("pct") is None:
            continue
        pct = m["pct"]
        claim, kind = _claim(s.lead.title, s.stocks[0][0])
        if claim is not None:
            bad = (claim * pct < 0 and abs(pct) >= 1.0) if kind else                   (claim * pct < 0 or abs(claim - pct) >= max(10.0, abs(claim) * 0.7))
            if bad:
                said = ("상승" if claim > 0 else "하락") if kind else f"{claim:+.0f}%"
                s.mom_mismatch = f"제목 {said} · {m.get('basis', m.get('at', ''))} {pct:+.1f}%"
                s.score -= 6   # 믿기 어려운 기사 → 시장 영향 순위도 내림
                s.score_parts["시세 불일치"] = -6
                if s.momentum > 0:
                    s.momentum, s.mom_reasons = 0.0, []
                    cut += 1
                continue
        if s.momentum > 0 and pct >= priced_pct and not any(r.startswith("이미 반영") for r in s.mom_reasons):
            s.mom_reasons.append(f"이미 반영: {s.stocks[0][0]} {pct:+.1f}% 상승 후")
    return cut


def basis_label(as_of: datetime | None, now: datetime) -> str:
    """시세 기준: 장 마감 뒤·지난 날짜면 '12/4 종가', 오늘 장중이면 '장중 10:20'."""
    if not as_of:
        return ""
    if as_of.date() == now.date() and (as_of.hour, as_of.minute) < (15, 30):
        return f"장중 {as_of:%H:%M}"
    return f"{as_of.month}/{as_of.day} 종가"


def _quote(code: str, market: str):
    q = fetch_quote("종목", code, code + (".KQ" if market == "코스닥" else ".KS"), 1, "")
    if q.price is None or q.pct is None:
        return code, None
    return code, {"pct": round(q.pct, 2), "price": q.price,
                  "at": f"{q.as_of.month}/{q.as_of.day} {q.as_of:%H:%M}" if q.as_of else "",
                  "basis": basis_label(q.as_of, datetime.now(KST))}


def stock_moves(stories: list[Story], stock_markets: dict[str, str],
                disclosures: list[dict] | None = None, extra: list[str] | None = None) -> tuple[dict, SourceStatus]:
    """모멘텀 상위 사건에 거론된 종목(+관련 종목 후보, 호재 공시 종목, extra: PB 고객 보유 종목)의 등락률."""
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
    for c in extra or []:
        if c not in codes:
            codes.append(c)
    with ThreadPoolExecutor(max_workers=4) as pool:
        moves = {c: m for c, m in pool.map(lambda c: _quote(c, stock_markets.get(c, "")), codes) if m}
    return moves, SourceStatus("거론 종목 등락률 (Yahoo, 지연 시세)", bool(moves) or not codes, len(moves),
                               f"{len(codes)}종목 조회")
