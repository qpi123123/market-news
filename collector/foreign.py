"""해외 원문 속보 — 영문 원문 제목을 모아 AI(Groq)로 번역, 국내 증시 영향 있는 것만 보여줌.

- 소스: 공식 RSS(MarketWatch·WSJ·CNBC·연준) + 영문 구글 뉴스 검색 제목(로이터·블룸버그 등, 주요 매체만).
- 유료 기사(로이터·블룸버그·WSJ·FT)는 본문을 가져오지 않음 — 제목·짧은 소개문만 번역하고 원문 링크 제공.
- 번역·판별 결과는 data/foreign_cache.json에 14일 저장 → 같은 사건은 다시 보내지 않음.
- 국내 뉴스와 완전히 분리 (해외 탭에서만 표시).
"""

from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

import config
from process import Story, group_stories
from sources import Article, SourceStatus, decode, fetch_rss, http_get, parse_date, clean_text, _tag

FEEDS = [
    ("MarketWatch", "Top", "https://feeds.content.dowjones.io/public/rss/mw_topstories"),
    ("MarketWatch", "Market Pulse", "https://feeds.content.dowjones.io/public/rss/mw_marketpulse"),
    ("WSJ", "Markets", "https://feeds.a.dj.com/rss/RSSMarketsMain.xml"),
    ("CNBC", "Top News", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=100003114"),
    ("CNBC", "Markets", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=20910258"),
    ("CNBC", "Technology", "https://search.cnbc.com/rs/search/combinedcms/view.xml?partnerId=wrss01&id=19854910"),
    ("Federal Reserve", "Press", "https://www.federalreserve.gov/feeds/press_all.xml"),
]
QUERIES = ["stock market", "Wall Street stocks", "Nvidia", "semiconductor chips", "Federal Reserve", "Treasury yields",
           "oil prices", "China economy", "tariffs", "FDA approval", "OpenAI", "Apple", "Tesla", "Samsung Electronics",
           "SK Hynix", "Bitcoin", "earnings beat", "acquisition deal", "Middle East", "Japan yen"]
OUTLETS = {
    "reuters.com": "Reuters", "bloomberg.com": "Bloomberg", "wsj.com": "WSJ", "ft.com": "FT", "cnbc.com": "CNBC",
    "marketwatch.com": "MarketWatch", "apnews.com": "AP", "nytimes.com": "NYT", "barrons.com": "Barron's",
    "investors.com": "IBD", "asia.nikkei.com": "Nikkei Asia",   # Yahoo Finance는 종목 분석 광고성 글이 많아 제외
    "economist.com": "Economist", "axios.com": "Axios", "theinformation.com": "The Information",
    "federalreserve.gov": "Federal Reserve", "scmp.com": "SCMP", "techcrunch.com": "TechCrunch",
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
- theme: 영향받을 국내 테마 하나 (반도체, AI, 2차전지, 바이오, 원전, 방산, 조선, 자동차, 전력기기, 로봇, 금융, 게임, 엔터, 가상자산, 우주항공, 양자 중) 또는 빈칸.
출력: 기사 하나당 한 줄, 다른 말 없이 6칸을 | 로 구분: id|ko|sum|rel|imp|theme"""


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
    return articles, statuses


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
                         "theme": cells[5][:8] if len(cells) > 5 else ""}
    return out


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
            payload = {"model": config.AI_MODELS[0], "temperature": 0, "max_tokens": 2500, "reasoning_effort": "low",
                       "messages": [{"role": "system", "content": SYSTEM},
                                    {"role": "user", "content": "기사(id<TAB>제목<TAB>소개문):\n" + "\n".join(lines)}]}
            try:
                raw = http_get(GROQ, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                               data=json.dumps(payload).encode(), timeout=90, retries=0)
                res = _parse(json.loads(raw)["choices"][0]["message"]["content"] or "", {ids[id(s)] for s in batch})
            except urllib.error.HTTPError as e:
                error = "사용량 한도 초과 — 다음 실행에서 이어서" if e.code == 429 else f"Groq 오류 HTTP {e.code}"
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
    left = sum(1 for s in stories if not s.ai or s.ai.get("v") != VERSION)
    note = f"새로 {done}건 번역 · 번역 대기 {left}건" + (f" · {error}" if error else "") + ("" if key else " · GROQ_API_KEY 없음")
    return SourceStatus("해외 원문 번역 (Groq)", not error or done > 0, done, note)


def build(articles: list[Article]) -> list[Story]:
    """영문 기사 → 같은 사건 묶기 (process.group_stories 재사용, 영어 제목은 단어 단위 비교)."""
    stories = group_stories(articles)
    for s in stories:
        s.score = len(s.outlets) * 2 + max(0.0, 6 - (datetime.now(s.latest_published.tzinfo) - s.latest_published).total_seconds() / 14400)
    return stories
