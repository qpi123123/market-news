"""상장 종목 사전과 기사 제목 속 종목 찾기.

출처: 한국거래소 KIND 상장법인목록 (코스피·코스닥·코넥스). 7일마다 새로 받아 data/stocks.json에 저장.
"""

from __future__ import annotations

import json
import re
from datetime import datetime, timedelta
from pathlib import Path

from sources import KST, http_get

KIND_URL = "https://kind.krx.co.kr/corpgeneral/corpList.do?method=download&searchType=13"
REFRESH_DAYS = 7

# 두 글자 종목명은 일반 단어와 헷갈려서 아래만 인정 (예: '대상', '동방'은 일반 단어로도 쓰임)
SHORT_NAME_ALLOW = {"기아", "한화", "효성", "농심", "풍산", "한샘", "동서", "SK", "LG", "KT", "GS", "LS", "CJ", "DL", "HL"}
# 세 글자 이상이지만 일반 단어로 자주 쓰여 오탐이 나는 이름
NAME_STOPLIST = {"디지털", "인터넷", "에이스", "유니온", "미래산업", "대한제당"}
SPORTS = re.compile(r"감독|연승|연패|세트|프로야구|프로농구|프로배구|K리그|V리그|KOVO|KBL|KBO|홈경기|원정|득점|선발|우승"
                    r"|완승|완패|진땀승|역전승|블로킹|\d+-\d+")
# 드라마·서비스 이름 등과 겹치는 종목: 제목에 증시 문맥이 있을 때만 종목으로 봄
AMBIGUOUS = {"덱스터", "오로라", "레이", "노을"}
MARKET_CTX = re.compile(r"주가|주식|증시|상장|코스닥|코스피|공시|수주|실적|매출|영업이익|특징주|상한가|하한가|급등|급락|목표가"
                        r"|신고가|투자|계약|인수|합병|공급|자사주|배당|증자|시총|株|↑|↓")


CACHE_VERSION = 2  # 업종 추가


def short_industry(text: str) -> str:
    """'반도체 제조업' → '반도체', '소프트웨어 개발 및 공급업' → '소프트웨어 개발 및 공급'."""
    text = re.sub(r"\s*(제조업|서비스업|도매업|소매업|업)$", "", text.strip())
    return text[:14]


def _parse_kind(html: str) -> list[dict]:
    stocks = []
    for row in re.findall(r"<tr>(.*?)</tr>", html, flags=re.S):
        cells = [re.sub(r"<[^>]+>|\s+", " ", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)]
        if len(cells) < 3:
            continue
        name, market, code = cells[0], cells[1], cells[2].zfill(6)
        industry = cells[3] if len(cells) > 3 else ""
        if not re.fullmatch(r"[0-9A-Z]{6}", code) or "스팩" in name:
            continue
        stocks.append({"name": name, "market": market, "code": code, "industry": short_industry(industry)})
    return stocks


def load_stocks(cache: Path) -> tuple[list[dict], str]:
    """(종목 목록, 상태 메시지). 받기 실패하면 이전 캐시 사용."""
    cached = json.loads(cache.read_text(encoding="utf-8")) if cache.exists() else None
    if (cached and cached.get("v") == CACHE_VERSION
            and datetime.fromisoformat(cached["fetched"]) > datetime.now(KST) - timedelta(days=REFRESH_DAYS)):
        return cached["stocks"], f"캐시 사용 ({cached['fetched'][:10]})"
    try:
        stocks = _parse_kind(http_get(KIND_URL, timeout=30).decode("euc-kr", errors="replace"))
        if len(stocks) < 1000:
            raise ValueError(f"종목 수가 너무 적음 ({len(stocks)})")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps({"v": CACHE_VERSION, "fetched": datetime.now(KST).isoformat(), "stocks": stocks},
                                    ensure_ascii=False), encoding="utf-8")
        return stocks, "새로 받음"
    except Exception as e:
        if cached:
            return cached["stocks"], f"받기 실패, 이전 캐시 사용 ({str(e)[:40]})"
        return [], f"받기 실패 ({str(e)[:60]})"


# 기사 제목에 자주 나오는 이름·줄임말 → 종목코드 (공식명이 '현대자동차'·'한국전력공사'·'케이티앤지'라 기사 표기와 다름)
ALIASES = {
    "삼전": "005930", "하닉": "000660", "SK하닉": "000660", "하이닉스": "000660",
    "HD현대일렉": "267260", "LG엔솔": "373220", "엔솔": "373220", "현대차": "005380", "현차": "005380",
    "한국전력": "015760", "한전": "015760", "KT&G": "033780", "삼바": "207940",
    "한화에어로": "012450", "HD현중": "329180", "카뱅": "323410", "SK이노": "096770", "포스코홀딩스": "005490",
}
# 화면에 보일 이름 (공식명 대신 기사에서 쓰는 이름)
DISPLAY = {"005380": "현대차", "015760": "한국전력", "033780": "KT&G"}


# 반도체 기사에서 '삼성·SK'는 삼성전자·SK하이닉스 (지주사 SK가 아님), '삼전닉스'도 같은 말
_CHIP = re.compile(r"반도체|메모리|HBM|D램|낸드|파운드리|첨단\s*공정")
_DUO = re.compile(r"(?<![가-힣])삼성\s*[·ㆍ,/]\s*SK(?![가-힣A-Za-z]{2})|(?<![가-힣])삼전\s*[·ㆍ]?\s*닉스")


def expand(text: str) -> str:
    return _DUO.sub(lambda m: "삼성전자·SK하이닉스" if "닉스" in m.group(0) or _CHIP.search(text) else m.group(0), text)


# 한글 종목명 뒤에 한글이 두 글자 넘게 붙을 때 인정하는 말 (조사·그룹·주가 등). 그 밖엔 다른 낱말
# ('하이브리드'의 하이브, '아스트라제네카'의 아스트, '동서남북'의 동서)
_TAIL = (r"(?:까지|에서|에게|에는|에도|에만|에선|에겐|으로|로는|로부터|로서|보다|마저|부터|조차|이라|라며|라고|라는|처럼|만의|만이|만은|"
         r"과의|와의|과는|와는|이나|이란|이고|이며|하고|측[은이에의]|등[은이에의을도]|그룹|노조|주가|주식|주주|회장|사장|대표|직원|임직원|공장|본사)")


class StockMatcher:
    """제목에서 종목명을 찾음. 긴 이름 우선 (삼성전자우 < 삼성전자 < 삼성)."""

    def __init__(self, stocks: list[dict]):
        names = {}
        for s in stocks:
            n = s["name"]
            if n in NAME_STOPLIST or (len(n) <= 2 and n not in SHORT_NAME_ALLOW):
                continue
            names[n] = s["code"]
        valid = set(names.values())
        by_code = {c: DISPLAY.get(c, n) for n, c in names.items()}
        self.alias = {a: by_code[c] for a, c in ALIASES.items() if c in valid and a not in names}
        names = {**names, **{a: c for a, c in ALIASES.items() if a in self.alias}}
        for c, d in DISPLAY.items():   # 공식명으로 찾아도 화면 이름으로
            for n, cc in list(names.items()):
                if cc == c and n != d:
                    self.alias.setdefault(n, d)
        names.update({d: c for c, d in DISPLAY.items() if c in valid})
        self.codes = names
        self.industry = {s["code"]: s.get("industry", "") for s in stocks}
        self.market = {s["code"]: s.get("market", "") for s in stocks}
        if not names:
            self.pattern = None
            return
        alts = []
        for n in sorted(names, key=len, reverse=True):
            if re.fullmatch(r"[A-Za-z0-9&]+", n):  # 영문 이름은 앞뒤가 영문·숫자가 아니어야 함
                # 'SK하닉'처럼 영문 뒤에 한글이 두 글자 넘게 붙으면 다른 말 ('SK가', 'SK의' 같은 조사 한 글자는 허용)
                alts.append(rf"(?<![A-Za-z0-9]){re.escape(n)}(?![A-Za-z0-9])(?![가-힣]{{2}})")
            else:  # 한글 이름은 앞에 한글이 붙어 있으면 다른 단어의 일부로 봄
                alts.append(rf"(?<![가-힣]){re.escape(n)}(?:(?![가-힣]{{2}})|(?={_TAIL}))")
        self.pattern = re.compile("|".join(alts))

    def find(self, text: str) -> list[tuple[str, str, str]]:
        """[(종목명, 종목코드, 업종)]"""
        if not self.pattern or SPORTS.search(text):  # 스포츠 기사의 구단 이름(현대건설 배구단 등) 제외
            return []
        text = expand(text)
        found = dict.fromkeys(self.alias.get(m.group(0), m.group(0)) for m in self.pattern.finditer(text))
        if not MARKET_CTX.search(text):
            found = {n: None for n in found if n not in AMBIGUOUS}
        return [(n, self.codes[n], self.industry.get(self.codes[n], "")) for n in found]
