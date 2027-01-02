"""해외 원문 속보 — 영문 원문 제목을 모아 AI(Groq)로 번역, 국내 증시 영향 있는 것만 보여줌.

- 소스: 공식 RSS(MarketWatch·WSJ·CNBC·연준) + 영문 구글 뉴스 검색 제목(로이터·블룸버그 등, 주요 매체만).
- 유료 기사(로이터·블룸버그·WSJ·FT)는 본문을 가져오지 않음 — 제목·짧은 소개문만 번역하고 원문 링크 제공.
- 번역·판별 결과는 data/foreign_cache.json에 14일 저장 → 같은 사건은 다시 보내지 않음.
- 국내 뉴스와 완전히 분리 (해외 탭에서만 표시).
"""

from __future__ import annotations

import json
import math
import os
import re
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import config
import groq
import process as P
from process import Story
from sources import Article, SourceStatus, decode, fetch_rss, http_get, parse_date, clean_text, _tag

FEEDS = [
    ("MarketWatch", "Top", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("MarketWatch", "Market Pulse", "https://feeds.content.dowjones.io/public/rss/mw_marketpulse"),
    ("WSJ", "Markets", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("CNBC", "Top News", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"),
    ("CNBC", "Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"),
    ("CNBC", "Technology", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910"),
    ("Federal Reserve", "Press", "https://www.federalreserve.gov/feeds/press_all.xml"),
    ("Federal Reserve", "Speeches", "https://www.federalreserve.gov/feeds/speeches.xml"),
    ("USTR", "Press", "https://ustr.gov/rss.xml"),   # 미국무역대표부 — 관세·무역협상 1차 발표
]
# SEC 8-K (미국 상장사 중요사항 공시) — SEC는 연락처가 적힌 User-Agent를 요구 → SEC_USER_AGENT가 있을 때만
SEC_CIKS = {"NVIDIA": 1045810, "Micron": 723125, "Tesla": 1318605, "Apple": 320193, "Microsoft": 789019, "AMD": 2488,
            "Broadcom": 1730168, "Meta": 1326801, "Alphabet": 1652044, "Amazon": 1018724, "Intel": 50863,
            "Qualcomm": 804328, "Applied Materials": 6951, "Lam Research": 707549, "Oracle": 1341439}
SEC_ITEMS = {"1.01": "material agreement", "1.05": "cybersecurity incident", "2.01": "acquisition or sale completed",
             "2.02": "quarterly results", "2.05": "restructuring costs", "2.06": "impairment", "3.01": "delisting notice",
             "5.02": "executive or director change", "7.01": "Regulation FD disclosure", "8.01": "other material event"}
QUERIES = ["stock market", "Wall Street stocks", "Nvidia", "semiconductor chips", "Federal Reserve", "Treasury yields",
           "oil prices", "China economy", "tariffs", "FDA approval", "OpenAI", "Apple", "Tesla", "Samsung Electronics",
           "SK Hynix", "Bitcoin", "earnings beat", "acquisition deal", "Middle East", "Japan yen"]
OUTLETS = {
    "reuters.com": "Reuters", "bloomberg.com": "Bloomberg", "wsj.com": "WSJ", "ft.com": "FT", "cnbc.com": "CNBC",
    "marketwatch.com": "MarketWatch", "apnews.com": "AP", "nytimes.com": "NYT", "barrons.com": "Barron's",
    "investors.com": "IBD", "asia.nikkei.com": "Nikkei Asia",   # Yahoo Finance는 종목 분석 광고성 글이 많아 제외
    "economist.com": "Economist", "axios.com": "Axios", "theinformation.com": "The Information",
    "federalreserve.gov": "Federal Reserve", "ustr.gov": "USTR", "sec.gov": "SEC", "scmp.com": "SCMP", "techcrunch.com": "TechCrunch",
}
GROQ = "https://api.groq.com/openai/v1/chat/completions"
BATCH = 15
PAUSE = 15.0
CACHE_DAYS = 14
VERSION = 2   # 번역 지침이 바뀌면 올림 → 예전 번역은 다시 번역

SYSTEM = """너는 증권사 해외 뉴스 데스크다. 영문 뉴스 제목(과 짧은 소개문)을 한국 투자자용으로 번역·분류한다.
- ko: 한국어 제목. 국내 경제신문 기사 제목체로 간결하게. 숫자 정확히, 원문에 없는 내용 금지.
  영어 단어를 남기지 말 것: 회사·인물·지명은 국내 언론 표기로 (Nvidia→엔비디아, Jensen Huang→젠슨 황, Fed→연준, Treasury yields→미 국채 금리, S&P 500→S&P500, Wall Street→뉴욕증시). 종목 티커·약어(AI, FDA, ETF)는 그대로.
- sum: 소개문이 있으면 그 내용만 한국어 한 문장으로. 없으면 빈칸. 원문에 없는 내용 추가 금지.
- rel: 한국 증시(코스피·코스닥, 국내 업종·종목, 환율·금리)에 영향을 줄 수 있으면 1, 아니면 0.
- imp: 시장 중요도 0~3 (3=연준 결정·주요국 정책 급변·빅테크 실적 쇼크·전쟁 등).
- theme: 영향받을 국내 테마 하나 (반도체, AI, 2차전지, 바이오, 원전, 방산, 조선, 자동차, 전력기기, 로봇, 금융, 게임, 엔터, 가상자산, 우주항공, 양자, 정유, 항공, 해운 중) 또는 빈칸.
- why: rel=1이면 국내 증시에 어떤 경로로 영향을 주는지 한 문장 (예: '엔비디아 실적 우려 → 국내 HBM 공급사 투자심리 부담 가능성'). 단정 금지, 종목 추천 금지. rel=0이면 빈칸.
출력: 기사 하나당 한 줄, 다른 말 없이 7칸을 | 로 구분: id|ko|sum|rel|imp|theme|why"""


def _outlet(url: str) -> str | None:
    host = (urllib.parse.urlparse(url).hostname or "").removeprefix("www.")
    for d in sorted(OUTLETS, key=len, reverse=True):
        if host == d or host.endswith("." + d):
            return OUTLETS[d]
    return None


def _google(query: str, since: datetime) -> list[Article]:
    params = urllib.parse.urlencode({"q": f"{query} when:1d", "hl": "en-US", "gl": "US", "ceid": "US:en"})
    text = decode(http_get(f"https://news.google.com/rss/search?{params}", timeout=15, retries=2))
    out = []
    for block in re.findall(r"<item>.*?</item>", text, flags=re.S):
        published = parse_date(_tag(block, "pubDate"))
        src = re.search(r'<source url="([^"]*)"[^>]*>(.*?)</source>', block, flags=re.S)
        if not (published and src) or published < since:
            continue
        outlet = _outlet(src.group(1))
        if not outlet:
            continue
        name = clean_text(src.group(2))
        title = clean_text(_tag(block, "title"))
        while name and title.endswith(f" - {name}"):
            title = title[: -len(f" - {name}")]
        out.append(Article(title=title, summary="", url=clean_text(_tag(block, "link")), outlet=outlet,
                           published=published, via="구글"))
    return out


def collect_foreign(now: datetime, quick: bool) -> tuple[list[Article], list[SourceStatus]]:
    since = now - timedelta(hours=config.WINDOW_HOURS)
    articles, statuses = [], []
    with ThreadPoolExecutor(max_workers=4) as pool:
        rss = [pool.submit(fetch_rss, o, s, u, since) for o, s, u in FEEDS]
        for job in rss:
            found, st = job.result()
            articles += found
            st.name = st.name.replace("(RSS)", "(해외 원문)")
            statuses.append(st)
    if not quick:   # 구글 영문 검색은 전체 수집 때만 (요청 수 절약)
        found, failed = [], 0
        for q in QUERIES:
            try:
                found += _google(q, since)
            except Exception:
                failed += 1
        articles += found
        statuses.append(SourceStatus(f"구글 뉴스 영문 검색 (검색어 {len(QUERIES)}개)", failed < len(QUERIES), len(found),
                                     f"검색어 {failed}개 실패" if failed else ""))
    found, st = _sec_8k(since)
    articles += found
    statuses.append(st)
    return articles, statuses


def _sec_8k(since: datetime) -> tuple[list[Article], SourceStatus]:
    """주요 빅테크·반도체 15곳의 8-K 공시 (EDGAR 공식 피드). SEC_USER_AGENT(이름+이메일) 없으면 건너뜀."""
    ua = os.environ.get("SEC_USER_AGENT", "")
    label = "SEC 8-K 공시 (미국 빅테크·반도체 15곳)"
    if not ua:
        return [], SourceStatus(label, True, 0, "SEC_USER_AGENT 없음 — 건너뜀 (SEC는 연락처 기재 요구)")
    out, failed = [], 0
    for name, cik in SEC_CIKS.items():
        try:
            raw = http_get(f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}&type=8-K"
                           "&dateb=&owner=include&count=5&output=atom", headers={"User-Agent": ua}, timeout=15, retries=1)
            time.sleep(0.25)   # SEC 권장: 초당 10회 이하
        except Exception:
            failed += 1
            continue
        text = decode(raw)
        for entry in re.findall(r"<entry>(.*?)</entry>", text, re.S):
            when = parse_date(_tag(entry, "updated") or "")
            link = re.search(r'<link[^>]*href="([^"]+)"', entry)
            if not when or when < since or not link:
                continue
            items = re.findall(r"\b(\d\.\d{2})\b", clean_text(_tag(entry, "summary") or ""))
            what = ", ".join(SEC_ITEMS[i] for i in dict.fromkeys(items) if i in SEC_ITEMS) or "material event"
            out.append(Article(title=f"{name} files 8-K: {what}", summary="", url=link.group(1), outlet="SEC",
                               published=when, via="SEC", world=True))
    return out, SourceStatus(label, failed < len(SEC_CIKS), len(out), f"{failed}곳 실패" if failed else "")


def _parse(content: str, valid: set[str]) -> dict[str, dict]:
    out = {}
    for line in content.splitlines():
        cells = [c.strip() for c in line.strip().strip("`").split("|")]
        if len(cells) < 5 or cells[0] not in valid or not re.search(r"[가-힣]", cells[1]):
            continue   # 한국어 제목이 아니면(영어 그대로 돌려준 경우) 버리고 다음 실행에서 다시 번역
        try:
            rel, imp = bool(int(cells[3] or 0)), max(0, min(3, int(cells[4] or 0)))
        except ValueError:
            continue
        out[cells[0]] = {"ko": cells[1][:120], "sum": cells[2][:200], "rel": rel, "imp": imp,
                         "theme": cells[5][:8] if len(cells) > 5 else "", "why": cells[6][:140] if len(cells) > 6 else ""}
    return out


# AI가 고른 테마를 제목으로 바로잡음 ('항공편 운항 차질'에 방산, '유가 상승'에 전력기기가 붙던 문제)
_THEME_FIX = [(r"항공편|항공사|항공 여행|하늘길|에어프랑스|노선 운항", "항공"), (r"유조선|해상 운송|해협|해운", "해운"), (r"유가|원유|브렌트|WTI|OPEC", "정유")]
_THEME_NEED = {"전력기기": r"전력|변압기|전선|송전|배전|데이터센터|전기 ?수요"}
_THEMES = set("반도체 AI 2차전지 바이오 원전 방산 조선 자동차 전력기기 로봇 금융 게임 엔터 가상자산 우주항공 양자 항공 해운 정유 화학".split())


def fix_theme(theme: str, title: str) -> str:
    if not theme:
        return ""
    if theme in ("방산", "전력기기", "에너지", "자원", "전쟁"):
        theme = next((t for pat, t in _THEME_FIX if re.search(pat, title)), theme)
    if theme not in _THEMES or theme in _THEME_NEED and not re.search(_THEME_NEED[theme], title):
        return ""
    return theme


def translate(stories: list[Story], ids: dict[int, str], cache_path: Path, deadline: float) -> SourceStatus:
    now = datetime.now().astimezone()
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    cache = {k: v for k, v in cache.items() if datetime.fromisoformat(v["at"]) > now - timedelta(days=CACHE_DAYS)}
    for s in stories:
        s.ai = cache.get(ids[id(s)])   # 예전 지침 번역도 새 번역이 나올 때까지는 그대로 보여줌
    key = os.environ.get("GROQ_API_KEY", "")
    # 번역 순서: 아예 없는 것 → 예전 지침 번역(재번역), 각각 보도 많은 순·최신순
    pending = [s for s in sorted(stories, key=lambda s: (ids[id(s)] in cache, -len(s.outlets), -s.latest_published.timestamp()))
               if cache.get(ids[id(s)], {}).get("v") != VERSION]
    done, error = 0, ""
    if pending and key and config.AI_ENABLED:
        for n in range(0, len(pending), BATCH):
            if time.time() + PAUSE > deadline:
                break
            if n:
                time.sleep(PAUSE)
            batch = pending[n:n + BATCH]
            lines = []
            for s in batch:
                snippet = (s.lead_text or s.summary or "")[:200].replace("|", " ").replace("\n", " ")
                lines.append(f"{ids[id(s)]}\t{s.lead.title.replace('|', ' ')}" + (f"\t{snippet}" if snippet else ""))
            messages = [{"role": "system", "content": SYSTEM},
                        {"role": "user", "content": "기사(id<TAB>제목<TAB>소개문):\n" + "\n".join(lines)}]
            try:
                res = _parse(groq.chat(messages, config.FX_MODELS, max_tokens=3500, task="fx"), {ids[id(s)] for s in batch})
            except groq.AllLimited:
                error = "사용량 한도 초과 — 다음 실행에서 이어서"
                break
            except urllib.error.HTTPError as e:
                error = f"Groq 오류 HTTP {e.code}"
                break
            except Exception:
                continue
            for s in batch:
                r = res.get(ids[id(s)])
                if r:
                    cache[ids[id(s)]] = {**r, "at": now.isoformat(), "v": VERSION}
                    s.ai = cache[ids[id(s)]]
                    done += 1
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    for s in stories:
        if s.ai:
            s.ai = {**s.ai, "theme": fix_theme(s.ai.get("theme", ""), s.ai.get("ko", ""))}
    left = sum(1 for s in stories if not s.ai or s.ai.get("v") != VERSION)
    note = f"새로 {done}건 번역 · 번역 대기 {left}건" + (f" · {error}" if error else "") + ("" if key else " · GROQ_API_KEY 없음")
    return SourceStatus(f"해외 원문 번역 ({groq.used('fx') or 'Gemini·Groq'})", not error or done > 0, done, note)


# ---------------------------------------------------------------------------
# 영문 제목 사건 묶기
# ---------------------------------------------------------------------------
# 자동 생성 시세 기사·영상 표시 등 (속보 가치 없음)
AUTO = re.compile(r"\bstock (?:rises|falls|outperforms|underperforms)\b.*\b(?:market|competitors)\b"
                  r"|\bshares? (?:up|down) [\d.]+% (?:on|in)\b.*\b(?:session|trading)\b", re.I)
_STOP = set("""the a an and or for with from that this after over into says say said will its are was were be been is to of
in on at by as how why what who when where which than then but not no new more most just about amid ahead could would should
may might can his her their our your it he she they we you up down out off all any some top big first last report reports
reportedly here there these those has have had do does did get gets got make makes made take takes week day today year years
live update updates watch video""".split())
_SYN = {"10q": "filing", "quarterly": "filing", "shares": "stock", "stocks": "stock", "equities": "stock", "slides": "fall",
        "slide": "fall", "drops": "fall", "drop": "fall", "falls": "fall", "tumble": "fall", "tumbles": "fall", "sinks": "fall",
        "slip": "fall", "slips": "fall", "plunge": "fall", "plunges": "fall", "rises": "rise", "jumps": "rise", "surges": "rise",
        "soars": "rise", "gains": "rise", "rally": "rise", "rallies": "rise", "delays": "delay", "delayed": "delay",
        "federal": "fed", "reserve": "fed", "jobs": "job", "payrolls": "job", "employment": "job",
        "tariffs": "tariff", "chips": "chip", "chipmakers": "chip", "semiconductor": "chip", "semiconductors": "chip",
        "acquire": "deal", "acquisition": "deal", "acquires": "deal", "merger": "deal", "takeover": "deal",
        "testimony": "hearing", "testifies": "hearing", "grilling": "hearing", "jensen": "huang", "weaknesses": "weakness"}
CLUSTER_MIN = 0.45   # 드문 단어 가중치(IDF) 기준 겹침 비율


def _tokens(title: str) -> frozenset[str]:
    t = title.lower().replace("’", "'").replace("10-q", "10q")
    out = set()
    for w in re.findall(r"[a-z0-9][a-z0-9.&'-]*[a-z0-9]|[a-z0-9]", t):
        w = w.strip("'").removesuffix("'s")
        if w in _STOP or len(w) < 2:
            continue
        w = _SYN.get(w, w)
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = _SYN.get(w[:-1], w[:-1])
        out.add(w)
    return frozenset(out)


def build(articles: list[Article]) -> list[Story]:
    """영문 기사 → 같은 사건 묶기. 영어 헤드라인은 매체마다 표현이 달라서
    드문 단어(고유명사·10-Q 같은 핵심어)에 가중치를 둔 겹침으로 판단."""
    unique = {a.url: a for a in articles if not AUTO.search(a.title)}
    for a in unique.values():
        a.title = re.sub(r"^Watch:?\s+", "", a.title)
    ordered = sorted(unique.values(), key=lambda a: (a.published, a.via == "구글", a.url))
    toks = [_tokens(a.title) for a in ordered]
    distinct = set(toks)
    df: dict[str, int] = {}
    for ts in distinct:
        for w in ts:
            df[w] = df.get(w, 0) + 1
    idf = {w: math.log((len(distinct) + 1) / (c + 0.5)) for w, c in df.items()}
    weight = lambda ts: sum(idf[w] for w in ts) or 1.0
    groups: list[list[Article]] = []
    members: list[list[frozenset[str]]] = []
    for a, ts in zip(ordered, toks):
        best, best_sim = None, CLUSTER_MIN
        for g, gts in enumerate(members):
            for o in gts:
                shared = ts & o
                if len(shared) < 2:
                    continue
                sim = sum(idf[w] for w in shared) / min(weight(ts), weight(o))
                if sim >= best_sim:
                    best, best_sim = g, sim
        if best is None:
            groups.append([a]); members.append([ts])
        else:
            groups[best].append(a); members[best].append(ts)
    return [Story(articles=g, first_published=g[0].published, latest_published=max(x.published for x in g)) for g in groups]


# ---------------------------------------------------------------------------
# 중요도 (국내 투자자가 지금 알아야 하는가)
# ---------------------------------------------------------------------------
KOREA = re.compile(r"\b(?:Samsung|SK Hynix|Hynix|Hyundai|Kia|LG|Korea|Korean|KOSPI|won|Hanwha|POSCO|Naver|Kakao|Celltrion"
                   r"|Doosan|HD Hyundai|Coupang|Seoul)\b")
MACRO = re.compile(r"\b(?:Fed|FOMC|Powell|rate (?:cut|hike|hikes|cuts)|CPI|PCE|inflation|payrolls?|jobs report|GDP|Treasury yields?"
                   r"|tariffs?|sanctions?|OPEC|BOJ|Bank of Japan|PBOC|ECB|yen|yuan|recession|shutdown)\b", re.I)
BIGTECH = re.compile(r"\b(?:Nvidia|OpenAI|Apple|Microsoft|Tesla|TSMC|Micron|Broadcom|AMD|Meta|Alphabet|Google|Amazon"
                     r"|Anthropic|Intel|ASML|Qualcomm|Arm)\b")
SHOCK = re.compile(r"\b(?:plunge|plunges|soar|soars|crash|halt|halts|ban|bans|probe|default|war|strike|attack|record|surprise"
                   r"|beats?|miss(?:es)?|guidance|downgrade|upgrade|bankruptcy|delay|delays)\b", re.I)


def fx_score(s: Story, now: datetime) -> float:
    ai = s.ai or {}
    text = " ".join(a.title for a in s.articles[:6])
    hours = (now - s.first_published).total_seconds() / 3600
    return round(
        3.0 * ai.get("imp", 0) + 2.0 * bool(ai.get("rel"))
        + 1.5 * min(len(s.outlets), 5)
        + 3.0 * bool(KOREA.search(text)) + 2.0 * bool(MACRO.search(text)) + 1.5 * bool(BIGTECH.search(text))
        + 1.0 * bool(SHOCK.search(text))
        + 2.0 * ("Federal Reserve" in s.outlets) + 2.0 * ("USTR" in s.outlets) + 1.5 * ("SEC" in s.outlets)
        + (3.0 if hours < 3 else 1.5 if hours < 8 else 0.0), 1)


KEY_MIN = 13.0   # 이 점수 이상이면 '핵심'


# ---------------------------------------------------------------------------
# 국내 보도 대조 — 원문 속보를 만든 목적: 국내 기사보다 먼저 시장 재료를 보는 것
# ---------------------------------------------------------------------------
_KO_SYN = {"연기": "지연", "늦춰": "지연", "급락": "하락", "폭락": "하락", "추락": "하락", "약세": "하락", "떨어져": "하락",
           "급등": "상승", "폭등": "상승", "강세": "상승", "뛰어": "상승", "인수합병": "인수", "매입": "인수", "국채": "금리",
           "수익률": "금리", "일자리": "고용", "고용지표": "고용", "분기보고서": "보고서", "10-q": "보고서", "재무보고": "보고서",
           "미국": "", "미": "", "美": "", "중국": "中", "中": "中"}
_KO_STOP = {"관련", "전망", "발표", "위해", "이후", "앞두고", "가능성", "우려", "속", "대해", "따라", "이유", "기록", "지속",
            "확대", "강조", "밝혀", "밝힘", "주장", "보도", "속보", "종합", "단독", "상보", "1보", "2보", "올해", "오늘", "지난해"}


def _ko_words(title: str) -> set[str]:
    out = set()
    for w in re.findall(r"[가-힣A-Za-z0-9.\-]+", title):
        w = P._PARTICLE.sub("", w).lower()
        w = _KO_SYN.get(w, w)
        if len(w) >= 2 and w not in _KO_STOP:
            out.add(w)
    return out


def _entity(w: str) -> bool:
    """회사·인물·지명·숫자처럼 사건을 특정하는 단어 (일반 동사·명사보다 길거나 숫자·영문 포함)."""
    return len(w) >= 3 or bool(re.search(r"[0-9a-z]", w))


def match_domestic(fx_stories: list[Story], domestic: list[Story]) -> None:
    """번역 제목을 국내 기사 제목과 단어 단위로 대조 → s.dom = (국내 첫 보도 시각, 국내 제목, 매체) 또는 None.
    '국내 미보도'가 틀리면 오해를 부르므로 넉넉하게 찾음: 사건을 특정하는 단어 1개 이상 + 합쳐서 2개 이상 겹치면 같은 내용."""
    dom = []
    for d in domestic:
        words, grams = set(), set()
        for a in d.articles[:40]:
            words |= _ko_words(a.title)
            grams |= P.bigrams(a.title)
        dom.append((d, words, grams))
    for s in fx_stories:
        s.dom, s.dom_story = None, None
        ko = (s.ai or {}).get("ko", "")
        if not ko:
            continue
        mine, my_grams = _ko_words(ko), P.bigrams(ko)
        best, best_key = None, None
        for d, words, grams in dom:
            if abs((d.first_published - s.first_published).total_seconds()) > 36 * 3600:
                continue
            shared = mine & words
            ents = [w for w in shared if _entity(w)]
            if not ents:
                continue
            g = len(my_grams & grams)
            # 단어 2개 이상 겹침, 또는 '재무보고 내부통제'↔'재무통제'처럼 복합어가 갈려도 글자쌍이 35% 이상 겹치면 같은 내용
            if len(shared) < 2 and not (g >= 5 and g >= 0.35 * len(my_grams)):
                continue
            key = (len(shared) + len(ents) + g / 10, -d.first_published.timestamp())
            if best_key is None or key > best_key:
                best, best_key = d, key
        if best is not None:
            s.dom = (best.first_published, best.lead.title, best.lead.outlet)
            s.dom_story = best


# ---------------------------------------------------------------------------
# 원문 본문 AI 요약 — 무료로 열리는 매체(CNBC·AP·연준·MarketWatch 등)의 핵심 기사만
# ---------------------------------------------------------------------------
OPEN_OUTLETS = {"CNBC", "AP", "Federal Reserve", "TechCrunch", "Axios", "SCMP", "USTR"}   # MarketWatch는 직접 접근 차단(401)
SUM_MAX = 8            # 한 실행에 새로 요약할 최대 건수 (Groq 무료 한도)
SUM_SYSTEM = """너는 증권사 해외 데스크다. 영문 기사 본문만 근거로 한국 투자자용 핵심을 한국어로 요약한다.
- 개조식 3줄: 무슨 일인지 / 핵심 숫자·발언 / 시장 반응·배경. 숫자·고유명사 정확히, 본문에 없는 내용 금지.
- 마지막 줄은 '국내 영향: '으로 시작해 국내 업종·종목에 미칠 수 있는 경로를 한 문장 ('~ 가능성'). 근거가 약하면 이 줄은 생략.
- 각 줄은 '- '로 시작. 다른 말 없이."""


def _english_body(url: str) -> str:
    raw = http_get(url, timeout=12, retries=1)
    text = raw.decode("utf-8", errors="replace")
    text = re.sub(r"(?is)<(script|style|noscript|header|footer|nav|aside|figure)[^>]*>.*?</\1>", " ", text)
    paras = []
    for m in re.finditer(r"(?is)<p[^>]*>(.*?)</p>", text):
        line = clean_text(m.group(1))
        if len(line) >= 60 and len(re.findall(r"[A-Za-z]", line)) >= len(line) * 0.6 and line not in paras \
                and not re.search(r"(?i)subscribe|sign up|newsletter|all rights reserved|cookie|\.gov website|official websites|lock \(", line):
            paras.append(line)
    return "\n".join(paras)[:3500]


def summarize_fx(stories: list[Story], ids: dict[int, str], cache_path: Path, deadline: float) -> SourceStatus:
    now = datetime.now().astimezone()
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    cache = {k: v for k, v in cache.items() if datetime.fromisoformat(v["at"]) > now - timedelta(days=CACHE_DAYS)}
    for s in stories:
        s.fx_sum = cache.get(ids[id(s)], {}).get("lines", [])
    key = os.environ.get("GROQ_API_KEY", "")
    targets = []
    for s in sorted(stories, key=lambda s: -s.score):
        if ids[id(s)] in cache or not s.ai or (s.score < KEY_MIN and s.ai.get("imp", 0) < 2):
            continue
        art = next((a for a in s.articles if a.outlet in OPEN_OUTLETS and a.via != "구글"), None)
        if art:
            targets.append((s, art))
    done, error = 0, ""
    if key and config.AI_ENABLED:
        for n, (s, art) in enumerate(targets[:SUM_MAX]):
            if time.time() + PAUSE > deadline:
                break
            try:
                body = _english_body(art.url)
            except Exception:
                continue
            if len(body) < 300:
                continue
            if done:
                time.sleep(PAUSE)
            messages = [{"role": "system", "content": SUM_SYSTEM},
                        {"role": "user", "content": f"제목: {art.title}\n\n본문:\n{body}"}]
            try:
                content = groq.chat(messages, config.FX_MODELS, max_tokens=900, task="fx")
            except groq.AllLimited:
                error = "사용량 한도 초과"
                break
            except urllib.error.HTTPError as e:
                error = f"HTTP {e.code}"
                break
            except Exception:
                continue
            lines = [re.sub(r"^[-•*·]\s*", "", l).strip() for l in content.splitlines() if re.match(r"^\s*[-•*·]\s+\S", l)]
            lines = [l for l in lines if re.search(r"[가-힣]", l)][:4]
            if lines:
                cache[ids[id(s)]] = {"lines": lines, "outlet": art.outlet, "at": now.isoformat()}
                s.fx_sum = lines
                done += 1
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    return SourceStatus(f"해외 원문 본문 요약 ({groq.used('fx') or 'Gemini·Groq'})", not error or done > 0, done,
                        f"새로 {done}건 · 대상 {len(targets)}건 (무료 매체 핵심 기사)" + (f" · {error}" if error else ""))
