"""브리핑 문장 검사 — 숫자·출처 유무만으로는 못 잡는 '내용이 틀린 문장'을 규칙으로 거름.

실제로 나왔던 오류 (2026-12-06~08):
- '원화 강세 → 수출기업 환율 부담 완화' (거꾸로), 'VIX 10.43포인트 상승' (%를 포인트로),
- 반도체 급락 문장에 아우디 공장 기사를 출처로, '무너뜨린 챗GPT 쇼크' 기사로 'AI주가 올라 코스피를 끌어올림'.
확실할 때만 거름: 방향이 둘 다 나오거나 애매하면 통과.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

UP = r"상승|급등|오르|올랐|올라|오름|반등|뛰었|뛰어|높아"
DOWN = r"하락|급락|폭락|내리|내렸|내려|내림|떨어|밀렸|밀려|낮아"
_HALT = r"(?:꺾|진정|멈|둔화|주춤|후퇴|약화|지연|중단|되돌)"

# 변수 → (오를 때 패턴, 내릴 때 패턴). '원화'는 원화 가치 기준
DRIVERS = {
    "원화": (re.compile(rf"원화\s*(?:가치\S*\s*)?(?:강세|절상|상승)|(?:원/달러|원·달러|원달러|환율)[^,.]{{0,18}}?(?:{DOWN})"),
            re.compile(rf"원화\s*(?:가치\S*\s*)?(?:약세|절하|하락)|(?:원/달러|원·달러|원달러|환율)[^,.]{{0,18}}?(?:{UP})")),
    "금리": (re.compile(rf"금리[^,.]{{0,12}}?(?:인상|{UP})"), re.compile(rf"금리[^,.]{{0,12}}?(?:인하|{DOWN})")),
    "유가": (re.compile(rf"(?:유가|WTI|원유)[^,.]{{0,18}}?(?:{UP})"), re.compile(rf"(?:유가|WTI|원유)[^,.]{{0,18}}?(?:{DOWN})")),
}
# (변수, 대상, 변수가 오를 때 대상에 +1 유리 / -1 불리)
EFFECTS = [
    ("원화", re.compile(r"수출"), -1),
    ("원화", re.compile(r"수입\s*(?:기업|업체|원가|물가|비용)|항공|여행"), 1),
    ("금리", re.compile(r"성장주|기술주|바이오"), -1),
    ("유가", re.compile(r"항공|운송"), -1),
]
GOOD = re.compile(r"(?:부담|압박|압력|우려|타격|악영향)\S*\s*(?:\S+\s+)?(?:감소|완화|줄(?=[어이었인임고며지])|덜|해소|낮)|유리|긍정|도움|수혜|호재|우호|개선")
BAD = re.compile(r"불리|부정|부담|악재|타격|압박|압력|위축|악화|약화|훼손|악영향|감소")
NEGATED = re.compile(r"(?:유리|불리|긍정|부정|도움|수혜|호재|부담)\S*\s*(?:\S+\s+)?(?:않|아니|못|없)")
CLAUSE = re.compile(r"(?<=지만)\s|(?<=으나)\s|(?<=으며)\s|(?<=하며)\s|(?<=반면)\s|[,;]\s")


# 원자재 값이 오르면 비용은 늘어남 ('구리 상승이 원재료 비용 개선에 기여' 12/31)
_COST = re.compile(rf"(?:구리|유가|WTI|원유|원자재)[^,.]{{0,12}}?({UP}|{DOWN})[^,.]{{0,20}}?(?:비용|원가)\S*\s*(?:\S+\s+)?(개선|감소|절감|완화|하락|줄|낮|증가|상승|확대|늘|높)")
# '상승·하락이 … 각각 약세·강세 영향' — 어느 쪽 얘기인지 알 수 없는 문장
_MUDDLED = re.compile(r"(?:상승·하락|하락·상승)(?=.*각각)|각각\s*(?:약세·강세|강세·약세)")


def reversed_effect(t: str) -> bool:
    """'원화 강세 → 수출주 유리'처럼 경제 상식과 반대인 문장."""
    m = _COST.search(t)
    if m and bool(re.fullmatch(UP, m.group(1))) == (m.group(2) in ("개선", "감소", "절감", "완화", "하락", "줄", "낮")):
        return True
    if re.search(rf"(?:강세|약세|상승|하락|인상|인하)\S*\s*(?:\S+\s+)?{_HALT}", t) or NEGATED.search(t):
        return False
    for name, subject, sign in EFFECTS:
        up, down = (bool(p.search(t)) for p in DRIVERS[name])
        if up == down:
            continue
        for c in CLAUSE.split(t):
            if not subject.search(c) or sum(bool(s.search(c)) for n, s, _ in EFFECTS if n == name) > 1:
                continue
            good = bool(GOOD.search(c))
            bad = bool(BAD.search(GOOD.sub("", c)))
            if good != bad and (1 if good else -1) != sign * (1 if up else -1):
                return True
    return False


_USDKRW = re.compile(r"달러\s*[-‐‑–/·]?\s*원(?:화)?\s*(?:환율\s*)?(?:이|가|은|는|의)?\s*(?:강세|약세|상승|하락|급등|급락)")
_FX_SUBJECT = re.compile(r"수출|수입|외국인|업종|기업|증시|코스피")


def effect_key(t: str) -> str:
    """'원화 → 수출주'처럼 어떤 변수의 영향을 말하는 문장인가 (같은 얘기가 되풀이되는지 보려고). 없으면 빈 문자열."""
    for name, subject, _ in EFFECTS:
        if subject.search(t) and any(p.search(t) for p in DRIVERS[name]):
            return name
    if _USDKRW.search(t) and _FX_SUBJECT.search(t):   # '달러-원 약세가 수출기업에 부담' (12/31)
        return "원화"
    return ""


# 시세 숫자만으로는 알 수 없는 말 (누가 샀는지, 왜 움직였는지) → 기사 근거가 있어야 함
NEEDS_ARTICLE = re.compile(r"외국인|기관(?:\s|·|의|이)|순매수|순매도|매수세|매도세|경기\s*회복|실적|때문|원인|반영된\s*결과")
# 국내 업종이 오르내렸다는 말인데 실제 국내 업종 ETF와 반대 ('코스피는 올랐는데 반도체는 왜 떨어졌나요?' — 떨어진 건 미국 지수)
_US_WORD = re.compile(r"미국|美|뉴욕|글로벌|해외|간밤|SOX|XLK|LIT|XBI|XLE|XLF|ITA|URA|BOTZ|나스닥|지수")


# '반도체·바이오 등 성장주 약세는' — 업종을 늘어놓고 강세·약세라고 한 말. 앞으로의 얘기(가능성·위험·경우)는 제외
_LISTED = re.compile(r"((?:[가-힣A-Za-z0-9]+(?:·|,\s*|와\s+|과\s+))*[가-힣A-Za-z0-9]+)(?:\s*등\s*(?:주요\s*)?(?:성장주|대형주|수출주|업종|섹터|테마)?)?(?:\s*(?:업종|섹터|테마|관련주))?(?:이|가|은|는|도|의)?\s*"
                     r"(?:모두\s*|동반\s*|일제히\s*|특히\s*|큰\s*폭의?\s*)*(약세|강세)(?!\S*\s*(?:\S+\s+){0,2}(?:가능|위험|경우|우려|예상|전망|시))")
_FIRST_CLAUSE = re.compile(r"미국|美|뉴욕|글로벌|해외|간밤|나스닥|[A-Z]{3,}|지수|ETF")


def against_local(t: str, local: dict[str, float]) -> bool:
    """국내 업종 얘기의 방향이 그날 국내 업종 ETF와 반대인가. 미국·지수라고 밝힌 문장과 앞으로의 얘기는 건너뜀."""
    for m in _LISTED.finditer(t):
        if _FIRST_CLAUSE.search(t[:m.end()]):   # 앞에서 해외라고 밝힌 말이면 건너뜀. 뒤에 나오는 미국은 원인 얘기
            break
        named = re.split(r"·|,\s*|와\s+|과\s+", m.group(1))
        for name, v in local.items():
            if name.split("·")[0].split("(")[0] in named and abs(v) >= 0.5 and (m.group(2) == "강세") != (v > 0):
                return True
    if _US_WORD.search(t):
        return False
    for name, v in local.items():
        key = name.split("·")[0].split("(")[0]
        m = re.search(rf"{re.escape(key)}(?:주|株|업종|섹터)?(?:은|는|이|가)?\s*(?:왜\s*)?(?:크게\s*|많이\s*)?(떨어졌|떨어진|하락했|하락한|급락했|급락한|내렸|내린|빠졌|빠진|올랐|오른|상승했|상승한|급등했|급등한)", t)
        if m and abs(v) >= 0.5 and (m.group(1)[0] in "올오상" or m.group(1).startswith("급등")) != (v > 0):
            return True
    return False


_CLOSED_ABROAD = re.compile(r"미국|美|뉴욕|다우|S&P|나스닥|필라델피아|SOX|유럽|일본|닛케이|중국|홍콩|간밤")


# 경기를 타는 업종을 방어주라고 부른 문장 ("반도체·은행·증권 등 방어형 업종" 12/31)
_NOT_DEFENSIVE = re.compile(r"(?:반도체|2차전지|전기차|은행|증권|로봇|인터넷|게임|조선|자동차|화학|항공)(?:주|업종)?(?:\s*[·,]\s*[가-힣0-9A-Za-z]+)*\s*(?:등|같은|와 같은)\s*(?:경기\s*)?방어(?:형|적|주|\s*업종|\s*섹터)")


def not_defensive(t: str) -> bool:
    return bool(_NOT_DEFENSIVE.search(t))


def closed_while_live(t: str) -> bool:
    """국내 장중인데 국내 얘기에 '마감'을 쓴 문장. 해외 증시 마감 얘기는 괜찮음."""
    return "마감" in t and not _CLOSED_ABROAD.search(t)


def fx_line(quotes: list) -> str:
    """환율이 업종에 주는 영향 — AI가 되풀이해 거꾸로 써서(12/08 네 번) 규칙으로 직접 씀. 움직임이 작으면 빈 문자열."""
    q = next((q for q in quotes if q.name == "원/달러" and q.pct is not None), None)
    if not q or abs(q.pct) < 0.2:
        return ""
    up = q.pct > 0
    day = f"{q.as_of.month}/{q.as_of.day} 서울 마감 " if q.as_of else ""
    return (f"원/달러 {day}{abs(q.pct):.2f}% {'상승, 원화 약세' if up else '하락, 원화 강세'} — 통상 수출주에는 {'유리' if up else '불리'}, "
            f"수입·항공에는 {'부담' if up else '유리'}.")


def rate_line(quotes: list) -> str:
    """미 10년물이 크게 움직인 날의 금리 문장 — 시세표 숫자로 직접 씀 (AI가 빠뜨리거나 '변동 없음'이라고 쓰던 문제)."""
    q = next((q for q in quotes if q.name == "미 국채 10년" and q.change is not None and q.price is not None), None)
    if not q or abs(q.change) < 0.05:
        return ""
    return (f"미 국채 10년물 금리 {q.price:.2f}%({q.change:+.2f}%p) {'상승' if q.change > 0 else '하락'} — "
            f"통상 성장주·바이오에 {'부담' if q.change > 0 else '유리'}.")


ALIASES = {"반도체(SOX)": ["SOX", "반도체"], "S&P500": ["S&P"], "원/달러": ["원/달러", "원·달러", "환율"], "WTI": ["WTI", "유가"],
           "미 국채 10년": ["국채 10년", "10년물"], "미 국채 2년": ["국채 2년", "2년물"]}
_NUM = re.compile(r"([+\-−]?)(\d+\.\d+)\s*(포인트|%p|bp|%|p(?![a-z]))?")


def check_quotes(t: str, quotes: list) -> tuple[str, bool, bool]:
    """시세 숫자의 단위를 바로잡고 방향을 대조. 반환: (고친 문장, 방향이 시세와 반대인가, 단위를 고쳤나)."""
    wrong = fixed = False
    out, pos = [], 0
    for m in _NUM.finditer(t):
        hits = []
        for q in quotes:
            v = q.change if q.unit == "%" else q.pct
            if v is None or f"{abs(v):.2f}" != m.group(2):
                continue
            names = ALIASES.get(q.name) or [q.name, *re.findall(r"\(([A-Z]+)\)", q.name)]
            if any(n in t for n in names):
                hits.append((q, v))
        if not hits:
            continue
        if len({q.unit == "%" for q, _ in hits}) == 1 and m.group(3):
            unit = "%p" if hits[0][0].unit == "%" else "%"
            if m.group(3) != unit and not (unit == "%p" and m.group(3) == "bp"):
                out.append(t[pos:m.start(3)] + unit)
                pos, fixed = m.end(3), True
        signs = {v > 0 for _, v in hits}
        if len(signs) != 1 or not any(v for _, v in hits) or t[:m.start()].rstrip().endswith(("원화", "원화가", "원화는")):
            continue
        real = signs.pop()
        if m.group(1):
            said = m.group(1) == "+"
        else:   # 숫자 바로 뒤에 처음 나오는 방향 단어 (중간에 다른 숫자 목록은 허용)
            w = re.match(rf"[\s\d.,·%p포인트\-−+이가나씩각]*?({UP}|{DOWN})", t[m.end():])
            if not w:
                continue
            said = bool(re.fullmatch(UP, w.group(1)))
        wrong |= said != real
    return "".join(out) + t[pos:], wrong, fixed


def states_quote(t: str, quotes: list) -> bool:
    """숫자 없이도 시세로 확인되는 말인가 ('VIX 상승' ↔ VIX가 실제로 오름)."""
    for q in quotes:
        if not q.pct:
            continue
        for n in ALIASES.get(q.name) or [q.name]:
            if re.search(rf"{re.escape(n)}\S{{0,3}}\s*(?:지수\S*\s*)?(?:{UP if q.pct > 0 else DOWN})", t):
                return True
    return False


# 숫자 없이 한 말도 시세표와 대조: '금리 변동이 없는데'(미 10년물 +0.14%p인 날, 2027-01-02), '유가 하락'(실제 상승)
_ASSETS = [   # (문장에서 부르는 말, 시세 이름, 방향 부호, '움직였다'고 볼 크기)
    (r"(?<!기준)금리|국채|10년물", ("미 국채 10년", "미 국채 2년"), 1, 0.03),
    (r"유가|WTI|원유|브렌트유?", ("WTI", "브렌트유", "브렌트"), 1, 0.3),
    (r"환율|원/달러|원·달러", ("원/달러",), 1, 0.2), (r"원화(?:\s*가치)?", ("원/달러",), -1, 0.2),
    (r"코스피", ("코스피",), 1, 0.2), (r"코스닥", ("코스닥",), 1, 0.2),
    (r"나스닥", ("나스닥",), 1, 0.2), (r"S&P\s*500?", ("S&P500",), 1, 0.2), (r"다우", ("다우",), 1, 0.2),
    (r"비트코인", ("비트코인",), 1, 0.5),
]
_FLAT = (r"(?:변동|변화|움직임|등락)(?:\s*폭)?(?:이|은|가|는|도)?\s*(?:거의\s*|크게\s*|별로\s*)?(?:없|미미|제한|적)|보합|제자리|횡보|"
         r"안정(?:세|적|된|을)|그대로(?:인|였|다)")
_IF = r"(?!\S{0,3}(?:면|을 경우|할 경우| 경우| 시(?:\s|,)|려면))(?!\S{0,3}\s*(?:가능성|우려|기대|전망|압력|위험|리스크|여부|요인|시에|때))"


def against_table(t: str, quotes: list) -> bool:
    """'변동 없음' 또는 오르내림을 시세표와 반대로 말한 문장. 가정('오르면')·전망('상승 우려')은 대상 아님."""
    by = {q.name: q for q in quotes}
    for word, names, sign, big in _ASSETS:
        moves = [sign * v for n in names if n in by
                 for v in [by[n].change if by[n].unit == "%" else by[n].pct] if v is not None]
        if not moves:
            continue
        if "금리" in word and re.search(r"국고채|(?:국내|한국|시중)\s*(?:시장\s*)?금리", t):   # 국내 금리 얘기를 미국 금리와 대조하지 않음
            continue
        if any(abs(v) >= big for v in moves) and re.search(rf"(?:{word})[^,.]{{0,8}}?(?:{_FLAT})", t):
            return True
        up, down = all(v >= big for v in moves), all(v <= -big for v in moves)
        pair = "환율" in word   # '원/달러: 원화 강세'의 강세는 환율이 아니라 원화 얘기
        wrong = DOWN + "|약세" * (not pair) if up else UP + "|강세" * (not pair) if down else ""
        right = (UP + "|강세" if up else DOWN + "|약세") + "|원화" * pair
        for m in re.finditer(rf"(?:{word})(?:이|가|는|은|도)?\s*(?:(?!{right})[^,.]){{0,6}}?(?:{wrong}){_IF}", t) if wrong else ():
            if not re.search(r"\d+\.\d", m.group(0)):   # 숫자가 붙은 말은 check_quotes가 봄
                return True
    return False


_EVENT = re.compile(r"공습|공격|충돌|확전|교전|전쟁|침공|보복|군사")
_BEFORE = re.compile(r"공격설|공습설|검토|앞두고|이전|전부터|전에")
_MOVED = re.compile(rf"(?:유가|WTI|브렌트|금리|환율|증시|지수|코스피|다우|S&P\S*|나스닥|VIX)[^,.]{{0,8}}?(?:{UP}|{DOWN}){_IF}")


def quote_before_event(t: str, quotes: list, started) -> bool:
    """사건이 나기 전에 끝난 시세를 그 사건 탓으로 돌린 문장인가. started: 핵심 1위 큰 사건의 시작 시각 (없으면 None).
    (2027-01-02 07:45 공습 → 1/1 마감 시세인 WTI +5.61%를 '공습으로 급등'이라고 씀)"""
    if started is None or not _EVENT.search(t) or _BEFORE.search(t):
        return False
    if not re.search(r"\d\.\d", t) and re.search(r"위험|수 있|우려|전망|가능성", t) and not re.search(r"급등(?:시|해|했|하며|함)|급락(?:시|해|했|하며|함)", t):
        return False   # '추가 상승시킬 위험이 있다'는 앞으로의 얘기
    old = [q for q in quotes if q.as_of and q.as_of < started and q.pct is not None]
    if any(q.as_of and q.as_of >= started for q in quotes if q.name in ("WTI", "다우", "S&P500")):
        return False   # 사건 뒤에 장이 다시 열림
    nums = set(re.findall(r"\d+\.\d{2}(?!\d)", t))
    return bool(nums & set(snapshot(old).values()) or old and _MOVED.search(t))


def snapshot(quotes: list) -> dict[str, str]:
    """브리핑을 쓸 때의 등락 숫자 — 나중에 화면 시세가 바뀌면 그 숫자를 말한 문장을 빼기 위해 저장."""
    return {q.name: f"{abs(v):.2f}" for q in quotes for v in [q.change if q.unit == "%" else q.pct] if v is not None}


def outdated(t: str, old: dict[str, str], now: dict[str, str]) -> bool:
    """문장이 말한 지수·환율·금리 숫자가 지금 시세표의 숫자와 다른가."""
    nums = set(re.findall(r"\d+\.\d{2}(?!\d)", t))
    for name, v in old.items():
        names = ALIASES.get(name) or [name, *re.findall(r"\(([A-Z]+)\)", name)]
        if v in nums and now.get(name, v) != v and any(n in t for n in names):
            return True
    return False


def add_lines(lines: list[dict], quotes: list) -> None:
    """간밤 해외 끝에 금리·환율 문장 (시세표 숫자 그대로). 이미 그 얘기가 있으면 넣지 않음."""
    for text, word in ((rate_line(quotes), r"10년물|국채 ?10년"), (fx_line(quotes), r"원/달러")):
        if text and not any(re.search(word, l["text"]) for l in lines):
            lines.append({"text": text, "refs": ["@시세"]})


def screen(brief: dict | None, quotes: list, live: bool = False) -> dict | None:
    """화면에 내보내기 직전: 지금 시세표와 어긋나는 AI 문장을 뺌 (저장된 브리핑은 그대로 둠)."""
    if not brief or "q" not in brief:
        return brief
    now = snapshot(quotes)

    def ok(t: str) -> bool:
        return not against_table(t, quotes) and not outdated(t, brief["q"], now)
    out = []
    for sec in brief["sections"]:
        sec = dict(sec)
        if "qa" in sec:
            sec["qa"] = [{"q": x["q"], "a": a} for x in sec["qa"] if ok(x["q"]) for a in [[y for y in x["a"] if ok(y["text"])]] if a]
            sec["lines"] = [{"text": x["q"], "refs": []} for x in sec["qa"]]
        else:
            sec["lines"] = [l for l in sec["lines"] if ok(l["text"])]
            if sec["title"] == "오늘 시장 3줄 요약":
                sec["lines"] = summary_fill(sec["lines"], quotes, {}, live)
        if sec["title"] == "간밤 해외":
            add_lines(sec["lines"], quotes)
        if sec["lines"]:
            out.append(sec)
    return {**brief, "sections": out}


# 지난 1년을 돌아보는 연재·결산 기사 — 오늘 시장의 원인이 될 수 없음 ('[2026 코스피 연대기②]'를 하락 이유로 단 12/31)
RETRO = re.compile(r"연대기|아듀\s*20\d\d|(?:연말|올해|올\s*한\s*해|20\d\d년?)\s*(?:증시|코스피|코스닥|시장|주식)?\s*결산(?!\s*(?:법인|배당))|(?:돌아본|되돌아본)|10대\s*뉴스")


def muddled(t: str) -> bool:
    return bool(_MUDDLED.search(t))


GENERIC = {"미국", "국내", "한국", "글로벌", "세계", "시장", "증시", "주가", "주식", "지수", "투자", "전망", "영향", "가능", "가능성", "관련", "발표",
           "확대", "지속", "우려", "기대", "상승", "하락", "급락", "급등", "강세", "약세", "오늘", "올해", "내년", "위해", "이후", "최대", "기업",
           "종목", "업종", "보도", "미보도", "보도됨", "주요", "추가", "이번", "다시", "대한", "통해", "따라", "새로", "재료", "촉매", "판단", "반응"}
TOPICS = {"연준", "금리", "환율", "유가", "관세", "원화", "외국인", "삼전", "닉스", "물가", "수주", "임상", "방산", "원전", "로봇", "조선"}
_TOK = re.compile(r"[가-힣]{2,}|[A-Za-z]{2,}")
_JOSA = re.compile(r"(?:에서|으로|까지|부터|에도|은|는|이|가|을|를|의|에|도|로|와|과)$")


def related(t: str, article: str) -> bool:
    """문장과 출처 기사가 같은 얘기인가: 흔한 말을 뺀 단어가 2개 이상, 또는 고유한 단어(3글자 이상·영문·핵심 주제) 1개가 겹치는지.
    (2글자 낱말 하나는 우연히 겹침: '위험 회피 심리' ↔ '관세 회피 위해')"""
    low, hits = t.lower(), set()
    for w in _TOK.findall(article):
        w = w.lower()
        stem = _JOSA.sub("", w) if len(w) >= 3 else w
        if len(stem) >= 2 and w not in GENERIC and stem not in GENERIC and stem in low:
            if len(stem) >= 3 or stem.isascii() or stem in TOPICS:
                return True
            hits.add(stem)
    return len(hits) >= 2


def _stems(text: str) -> set[str]:
    out = set()
    for w in _TOK.findall(text):
        w = w.lower()
        stem = _JOSA.sub("", w) if len(w) >= 3 else w
        if len(stem) >= 2 and w not in GENERIC and stem not in GENERIC:
            out.add(stem)
    return out


def best_source(t: str, cited: str, articles: dict[str, str]) -> str:
    """단 출처보다 훨씬 잘 맞는 기사가 목록에 있으면 그 기사로 바꿈 ('SK하이닉스 장비 투자' 문장에 동부건설 수주 기사를 단 12/31).
    여러 기사에 나오는 흔한 단어(하이닉스·반도체)는 가볍게, 드문 단어(장비)는 무겁게 셈."""
    low, stems = t.lower(), {k: _stems(v) for k, v in articles.items()}
    df: dict[str, int] = {}
    for ws in stems.values():
        for w in ws:
            df[w] = df.get(w, 0) + 1
    fit = {k: sum(1 / df[w] for w in ws if w in low) for k, ws in stems.items()}
    top = max(fit, key=fit.get, default=cited)
    if sum(w in low for w in stems.get(top, ())) < 2:   # '가격' 하나만 겹치는 기사로는 안 바꿈
        return cited
    return top if fit.get(top, 0) >= 1.5 * fit.get(cited, 0) + 0.2 else cited


def summary_fill(lines: list[dict], quotes: list, moves: dict[str, float], live: bool) -> list[dict]:
    """3줄 요약에서 틀린 문장을 지워 모자라면 시세만으로 확인되는 문장으로 채움."""
    said, q = " ".join(l["text"] for l in lines), {x.name: x for x in quotes if x.pct is not None}
    extra = []
    if "코스피" not in said and {"코스피", "코스닥"} <= q.keys():
        extra.append(f"코스피는 {'장중 ' if live else ''}{q['코스피'].pct:+.2f}%, 코스닥은 {q['코스닥'].pct:+.2f}%")
    if len(moves) >= 4:
        r = sorted(moves.items(), key=lambda kv: -kv[1])
        extra.append(f"국내 업종 중 가장 강한 곳은 {r[0][0]}({r[0][1]:+.2f}%), 가장 약한 곳은 {r[-1][0]}({r[-1][1]:+.2f}%)")
    if not re.search(r"다우|S&P|나스닥", said) and {"S&P500", "나스닥"} <= q.keys():
        extra.append(f"미국은 S&P500 {q['S&P500'].pct:+.2f}%, 나스닥 {q['나스닥'].pct:+.2f}%")
    return lines + [{"text": x, "refs": ["@시세"]} for x in extra[:max(0, 3 - len(lines))]]


_UPBEAT = re.compile(r"급등|상승|강세|반등|끌어올|견인")
_GLOOM = re.compile(r"급락|하락|폭락|무너|추락|고꾸라|약세|쇼크|우려|보릿고개|위기|부진|실패")
_OTHER = re.compile(r"금리|VIX|변동성|환율|원/달러|유가|물가|위험|리스크")


def against_article(t: str, titles: list[str]) -> bool:
    """문장은 올랐다고 하는데 출처 기사 중에 나쁜 소식만 다룬 제목이 섞인 경우."""
    body = re.sub(r"^.*?(?:에도(?:\s*불구하고)?|지만|으나)\s+", "", t)
    if _OTHER.search(body) or not _UPBEAT.search(body) or _GLOOM.search(_UPBEAT.sub("", body).replace("쇼크", "")):
        return False
    return any(_GLOOM.search(x) and not _UPBEAT.search(x) for x in titles)


# ---------------------------------------------------------------------------
# 실수에서 배우기: 최근 브리핑에서 되풀이된 실수를 다음 지시문에 넣음
# ---------------------------------------------------------------------------
LESSONS = {
    "권유 표현": "매매 시점·타이밍·매수·매도 얘기를 썼음. 관찰할 점만 쓸 것",
    "입력에 없는 날짜": "입력에 없는 날짜를 썼음. 날짜가 확실하지 않으면 빼고 쓸 것",
    "입력에 없는 숫자": "입력에 없는 숫자를 썼음. 계산하거나 반올림하지 말고 목록의 숫자를 그대로 옮길 것",
    "근거 없음": "근거 번호를 빠뜨렸음. 문장마다 끝에 [번호] 또는 [시세]를 붙일 것",
    "영향이 거꾸로": "금리·유가·원자재의 영향을 반대로 썼음. 금리 상승은 성장주·바이오에 부담, 유가 상승은 항공·운송에 부담, 구리·원자재 상승은 원재료 비용 증가",
    "방향이 뒤섞임": "'상승·하락이 각각 약세·강세 영향'처럼 어느 쪽 얘기인지 알 수 없게 썼음. 업종 하나에 방향 하나만 쓸 것",
    "업종 방향 반대": "국내 업종이 오른 날 약세, 내린 날 강세라고 썼음. '국내 업종' 숫자의 부호 그대로 쓸 것",
    "장중인데 마감": "장이 열려 있는데 코스피·코스닥을 '마감'이라고 썼음. 장중 숫자는 '장중'이라고 쓸 것",
    "환율 영향": "환율이 업종에 주는 영향을 썼음. 이 내용은 따로 들어가니 질문·답변·요약 어디에도 쓰지 말 것",
    "시세와 방향 반대": "시장 숫자의 부호를 반대로 썼음. 괄호 안 +는 상승, -는 하락",
    "출처가 다른 얘기": "문장과 상관없는 뉴스 번호를 붙였음. 그 내용이 실제로 적힌 뉴스 번호만 붙일 것",
    "기사와 반대": "하락을 다룬 뉴스를 상승의 근거로 썼음. 뉴스가 말한 방향 그대로 쓸 것",
    "원인에 출처 없음": "누가 샀는지·왜 움직였는지를 [시세]만 달고 썼음. 원인은 그 원인이 적힌 뉴스 번호가 있을 때만 쓸 것",
    "국내·미국 혼동": "미국 업종 등락을 국내 업종 등락처럼 썼음. 국내 업종은 '국내 업종' 숫자로, 미국은 '미국 반도체 지수'처럼 나라를 밝힐 것",
    "시세가 사건보다 먼저": "공습이 시작되기 전에 마감한 시세를 공습 때문에 움직였다고 썼음. 시세 숫자와 공습은 서로 다른 문장에 쓰고, 공습의 영향은 '다음 장에서 ~할 가능성'으로만 쓸 것",
    "방어주 아님": "반도체·은행·증권처럼 경기를 타는 업종을 방어주라고 불렀음. 방어주라는 말을 빼고 업종 이름만 쓸 것",
    "시세표와 다름": "시세표에서 움직인 금리·유가·환율·지수를 '변동 없음'이나 반대 방향으로 썼음. 괄호 안 숫자의 부호와 크기를 보고 쓸 것",
    "답변 말투": "고객 답변을 '~함/~임'으로 끝냈음. 답변은 모두 '~습니다'로 끝낼 것",
    "단위 고침": "시장 숫자의 단위를 바꿔 썼음. VIX와 지수의 괄호 안 숫자는 포인트가 아니라 %",
}
LESSON_DAYS = 14
LESSON_MAX = 4


def lessons(folder: Path) -> list[str]:
    """최근 브리핑 LESSON_DAYS개 중 2번 이상의 브리핑에서 나온 실수, 잦은 순."""
    seen: dict[str, int] = {}
    for f in sorted(folder.glob("*.json"))[-LESSON_DAYS:] if folder.exists() else []:
        for why, n in json.loads(f.read_text(encoding="utf-8")).get("dropped", {}).items():
            if n and why in LESSONS:
                seen[why] = seen.get(why, 0) + 1
    return [k for k, n in sorted(seen.items(), key=lambda kv: -kv[1]) if n >= 2][:LESSON_MAX]
