"""데이터 수집: 구글 뉴스 검색, 언론사 RSS, 네이버 뉴스 검색 API(선택), 시세(Yahoo Finance)."""

from __future__ import annotations

import html
import json
import os
import random
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime

import config

KST = timezone(timedelta(hours=9))
USER_AGENT = "Mozilla/5.0 (compatible; market-news-collector/1.0)"


@dataclass
class Article:
    title: str
    summary: str      # 첫 문장(또는 리드)
    url: str
    outlet: str
    published: datetime  # KST
    via: str          # "구글", "RSS", "네이버"
    author: str = ""
    lead: str = ""    # 기사 앞부분 몇 문장 (패널 표시용)
    targeted: bool = False  # 시장 관련 검색어로 찾은 기사
    world: bool = False     # 해외 뉴스 소스에서 온 기사
    checked: str = ""       # 구글 기사만: 발행일을 언론사 쪽에서 확인했으면 "ok", 못 했으면 "no" (pubdate.py)


@dataclass
class SourceStatus:
    name: str
    ok: bool
    count: int = 0
    error: str = ""


@dataclass
class Quote:
    group: str
    name: str
    unit: str
    price: float | None = None
    change: float | None = None
    pct: float | None = None
    as_of: datetime | None = None
    note: str = ""
    flags: list[str] = field(default_factory=list)  # "big", "stale"


# ---------------------------------------------------------------------------
# 공통
# ---------------------------------------------------------------------------
def http_get(url: str, headers: dict | None = None, timeout: int = 15, retries: int = 3,
             data: bytes | None = None) -> bytes:
    """GET (data가 있으면 POST). 429(요청 과다)·503(일시 차단)이면 점점 길게 쉬었다가 재시도."""
    req = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, **(headers or {})})
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return resp.read()
        except urllib.error.HTTPError as e:
            if e.code not in (429, 503) or attempt == retries:
                raise
            time.sleep(4 * (attempt + 1) + random.random() * 2)
    raise RuntimeError("unreachable")


def clean_text(raw: str) -> str:
    """CDATA·태그·HTML 엔티티(이중 인코딩 포함) 제거."""
    text = re.sub(r"<!\[CDATA\[(.*?)\]\]>", r"\1", raw, flags=re.S)
    for _ in range(2):  # 일부 매체는 &amp;quot; 처럼 두 번 인코딩됨
        text = html.unescape(text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = text.translate(str.maketrans({"＇": "'", "＂": '"', "｀": "'", "`": "'"}))   # 전각·백틱 따옴표 통일
    return re.sub(r"\s+", " ", text).strip()


def strip_dateline(text: str) -> str:
    """"(서울=연합뉴스) 홍길동 기자 = " 같은 머리말 제거."""
    text = re.sub(r"^\s*[\(\[][^)\]]{0,30}[\)\]]\s*([^=]{0,20}기자\s*=\s*)?", "", text)
    return re.sub(r"^[^=]{0,20}기자\s*=\s*", "", text)


def lead_text(text: str, limit: int = 420) -> str:
    """패널에 보여줄 기사 앞부분 (몇 문장)."""
    text = strip_dateline(text)
    text = re.sub(r"([다요음])\.(?=[가-힣A-Za-z\"“‘'])", r"\1. ", text)   # 했다.트럼프 → 했다. 트럼프
    if len(text) <= limit:
        if re.search(r"[.!?…\"”'’)]\s*$", text):
            return text
        end = max(text.rfind("다. "), text.rfind("다.\""), text.rfind("다.”"), text.rfind("다."))
        return text[: end + 2] if end > len(text) * 0.4 else text.rstrip() + "…"   # 매체가 RSS에서 문장 중간에 자른 경우
    cut = text[:limit]
    end = max(cut.rfind("다. "), cut.rfind("다."))
    return cut[: end + 2] if end > limit * 0.5 else cut.rstrip() + "…"


def first_sentence(text: str, limit: int = 160) -> str:
    text = strip_dateline(text)
    m = re.search(r"(.+?(?:다|음|함|됨|요)\.)(\s|$)", text)
    sentence = m.group(1) if m else text
    return sentence if len(sentence) <= limit else sentence[: limit - 1] + "…"


def parse_date(raw: str) -> datetime | None:
    raw = clean_text(raw)
    if not raw:
        return None
    try:
        dt = parsedate_to_datetime(raw)  # RFC 822 (대부분 RSS·네이버)
    except (TypeError, ValueError):
        dt = None
    if dt is None:
        for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
            try:
                dt = datetime.strptime(raw[:25], fmt)
                break
            except ValueError:
                continue
    if dt is None:
        return None
    if dt.tzinfo is None:  # 시간대 없는 국내 매체 날짜는 KST로 간주
        dt = dt.replace(tzinfo=KST)
    return dt.astimezone(KST)


def decode(body: bytes) -> str:
    m = re.search(rb'encoding=["\']([\w-]+)["\']', body[:200])
    enc = m.group(1).decode() if m else "utf-8"
    try:
        return body.decode(enc, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# RSS
# ---------------------------------------------------------------------------
def _tag(block: str, *names: str) -> str:
    for name in names:
        m = re.search(rf"<{name}[^>]*>(.*?)</{name}>", block, flags=re.S)
        if m:
            return m.group(1)
    return ""


def fetch_rss(outlet: str, section: str, url: str, since: datetime, world: bool = False) -> tuple[list[Article], SourceStatus]:
    name = f"{outlet} {section} (RSS{', 해외' if world else ''})"
    try:
        text = decode(http_get(url))
        if "<item" not in text:
            raise ValueError("RSS 형식이 아님 (차단 페이지일 수 있음)")
        articles = []
        for block in re.findall(r"<item[\s>].*?</item>", text, flags=re.S):
            published = parse_date(_tag(block, "pubDate", "dc:date"))
            title = clean_text(_tag(block, "title"))
            link = clean_text(_tag(block, "link"))
            description = clean_text(_tag(block, "description"))
            if not (title and link and published) or published < since:
                continue
            articles.append(Article(
                title=title,
                summary=first_sentence(description), lead=lead_text(description),
                url=link, outlet=outlet, published=published, via="RSS",
                author=clean_text(_tag(block, "author", "dc:creator")), world=world,
            ))
        return articles, SourceStatus(name, True, len(articles))
    except Exception as e:  # 소스 하나가 실패해도 전체는 계속
        return [], SourceStatus(name, False, error=str(e)[:120])


# ---------------------------------------------------------------------------
# 검색 공통
# ---------------------------------------------------------------------------
def outlet_from_url(url: str) -> str | None:
    host = urllib.parse.urlparse(url).hostname or ""
    host = host.removeprefix("www.").removeprefix("m.")
    if config.OUTLETS is None:
        return host
    # 가장 긴 도메인부터 매칭 (biz.chosun.com이 chosun.com보다 우선)
    for domain in sorted(config.OUTLETS, key=len, reverse=True):
        if host == domain or host.endswith("." + domain):
            return config.OUTLETS[domain]
    return None


def run_queries(label: str, fetch_one, workers: int) -> tuple[list[Article], SourceStatus]:
    """검색어 전체를 돌리고, 실패한 검색어는 모아서 상태에 기록."""
    queries = [q for qs in config.SEARCH_QUERIES.values() for q in qs]
    articles: list[Article] = []
    failed: list[str] = []

    def run(q):
        try:
            return fetch_one(q), None
        except urllib.error.HTTPError as e:
            hint = {401: "인증 실패 — 키 또는 앱의 '검색' API 권한 확인", 429: "호출 한도 초과",
                    503: "일시 차단 — 잠시 후 재시도"}.get(e.code, "")
            return [], f"{q}: HTTP {e.code} {hint}".strip()
        except Exception as e:
            return [], f"{q}: {str(e)[:60]}"

    with ThreadPoolExecutor(max_workers=workers) as pool:
        for found, err in pool.map(run, queries):
            articles.extend(found)
            if err:
                failed.append(err)

    error = f"검색어 {len(failed)}개 실패: " + "; ".join(failed[:3]) if failed else ""
    return articles, SourceStatus(f"{label} (검색어 {len(queries)}개)", len(failed) < len(queries), len(articles), error)


# ---------------------------------------------------------------------------
# 구글 뉴스 RSS 검색 (주력, 키 불필요)
# ---------------------------------------------------------------------------
def parse_google_rss(text: str, since: datetime, targeted: bool, world: bool = False) -> list[Article]:
    articles = []
    for block in re.findall(r"<item>.*?</item>", text, flags=re.S):
        published = parse_date(_tag(block, "pubDate"))
        source = re.search(r'<source url="([^"]*)"[^>]*>(.*?)</source>', block, flags=re.S)
        if not (published and source) or published < since:
            continue
        outlet = outlet_from_url(source.group(1))
        if outlet is None:
            continue
        source_name = clean_text(source.group(2))
        title = clean_text(_tag(block, "title"))
        while source_name and title.endswith(f" - {source_name}"):  # "제목 - 언론사" 꼬리 제거
            title = title[: -len(f" - {source_name}")]
        articles.append(Article(
            title=title, summary="",  # 구글 RSS에는 본문이 없음 (같은 사건의 언론사 RSS 기사에서 채워짐)
            url=clean_text(_tag(block, "link")), outlet=outlet, published=published, via="구글",
            targeted=targeted, world=world,
        ))
    return articles


def fetch_google_query(query: str, since: datetime, when: str = "") -> list[Article]:
    when = when or f"{max(1, -(-config.WINDOW_HOURS // 24))}d"  # 올림
    params = urllib.parse.urlencode({"q": f"{query} when:{when}", "hl": "ko", "gl": "KR", "ceid": "KR:ko"})
    return parse_google_rss(decode(http_get(f"{config.GOOGLE_NEWS_URL}?{params}")), since, targeted=True)


def fetch_surge(since: datetime) -> tuple[list[Article], list[SourceStatus]]:
    """빠른 갱신용: 최근 2시간의 급등 기사만 검색."""
    out, fails = [], []
    for q in config.QUICK_QUERIES:
        try:
            out += fetch_google_query(q, since, "2h")
        except Exception as e:
            fails.append(f"{q}: {str(e)[:60]}")
    return out, [SourceStatus(f"구글 급등 기사 검색 (검색어 {len(config.QUICK_QUERIES)}개)", len(fails) < len(config.QUICK_QUERIES), len(out), "; ".join(fails))]


def fetch_google_topic(name: str, url: str, since: datetime) -> tuple[list[Article], SourceStatus]:
    label = f"구글 뉴스 {name}"
    try:
        found = parse_google_rss(decode(http_get(url)), since, targeted=False, world=(name == "세계"))
        return found, SourceStatus(label, True, len(found))
    except Exception as e:
        return [], SourceStatus(label, False, error=str(e)[:120])


def fetch_google(since: datetime) -> tuple[list[Article], list[SourceStatus]]:
    # 동시 요청을 많이 보내면 구글이 일시 차단(429·503)하므로 2개로 제한
    articles, status = run_queries("구글 뉴스 검색", lambda q: fetch_google_query(q, since), workers=2)
    statuses = [status]
    for name, url in config.GOOGLE_TOPIC_FEEDS:  # 검색이 끝난 뒤 하나씩 (구글 요청이 몰리지 않게)
        found, st = fetch_google_topic(name, url, since)
        articles += found
        statuses.append(st)
    return articles, statuses


# ---------------------------------------------------------------------------
# 네이버 뉴스 검색 API (선택)
# ---------------------------------------------------------------------------
def fetch_naver_query(query: str, since: datetime, client_id: str, secret: str) -> list[Article]:
    endpoint, id_header, secret_header = config.NAVER_ENDPOINTS[config.NAVER_API]
    articles = []
    for page in range(config.NAVER_MAX_PAGES):
        params = urllib.parse.urlencode({"query": query, "display": 100, "start": 1 + page * 100,
                                         "sort": "date", "format": "json"})
        body = http_get(f"{endpoint}?{params}", headers={id_header: client_id, secret_header: secret})
        items = json.loads(body).get("items", [])
        oldest = None
        for it in items:
            published = parse_date(it.get("pubDate", ""))
            if published is None:
                continue
            oldest = published if oldest is None else min(oldest, published)
            url = it.get("originallink") or it.get("link", "")
            outlet = outlet_from_url(url)
            if published < since or outlet is None:
                continue
            description = clean_text(it.get("description", ""))
            articles.append(Article(
                title=clean_text(it.get("title", "")),
                summary=first_sentence(description), lead=lead_text(description),
                url=url, outlet=outlet, published=published, via="네이버", targeted=True,
            ))
        if len(items) < 100 or (oldest and oldest < since):
            break  # 기간 밖으로 넘어가면 다음 페이지 불필요
    return articles


def fetch_naver(since: datetime) -> tuple[list[Article], list[SourceStatus]]:
    client_id = os.environ.get("NAVER_CLIENT_ID", "")
    secret = os.environ.get("NAVER_CLIENT_SECRET", "")
    if not (client_id and secret):
        return [], [SourceStatus("네이버 뉴스 검색 (선택)", True, error="키 없음 — 건너뜀")]
    articles, status = run_queries("네이버 뉴스 검색", lambda q: fetch_naver_query(q, since, client_id, secret), workers=4)
    return articles, [status]


# ---------------------------------------------------------------------------
# 시세
# ---------------------------------------------------------------------------
def ecos_raw(code: str, key: str, days: int) -> dict:
    table, item = code.split("/")
    end = datetime.now(KST).date()
    return json.loads(http_get(
        f"https://ecos.bok.or.kr/api/StatisticSearch/{urllib.parse.quote(key)}/json/kr/1/400/"
        f"{table}/D/{end - timedelta(days=days):%Y%m%d}/{end:%Y%m%d}/{item}", timeout=20, retries=1))


def ecos_candles(code: str) -> list[tuple]:
    """1년 일별 값을 (날짜, None, 종가)로 — 업종 시그널 채점용."""
    rows = ecos_raw(code, os.environ.get("ECOS_API_KEY", ""), 366)["StatisticSearch"]["row"]
    return sorted((datetime.strptime(r["TIME"], "%Y%m%d").date(), None, float(r["DATA_VALUE"])) for r in rows)


def fetch_ecos(q: Quote, code: str) -> Quote:
    """한국은행 ECOS 일별 통계 (예: 817Y002/010200000 = 국고채 3년). 최근 두 영업일 값으로 변화폭 계산."""
    key = os.environ.get("ECOS_API_KEY", "")
    if not key:
        q.note = "ECOS_API_KEY 없음"
        return q
    try:
        data = ecos_raw(code, key, 14)
        rows = data.get("StatisticSearch", {}).get("row", [])
        if not rows:
            msg = data.get("RESULT", {}).get("MESSAGE", "자료 없음")
            q.note = f"확인 못 함 (ECOS: {msg[:30]})"
            return q
        rows.sort(key=lambda r: r["TIME"])
        last = float(rows[-1]["DATA_VALUE"])
        q.price = last
        q.as_of = datetime.strptime(rows[-1]["TIME"], "%Y%m%d").replace(hour=15, minute=30, tzinfo=KST)
        if len(rows) >= 2:
            prev = float(rows[-2]["DATA_VALUE"])
            q.change = last - prev
            q.pct = (last - prev) / prev * 100 if prev else None
        if datetime.now(KST) - q.as_of > timedelta(days=5):
            q.flags.append("stale")
    except Exception as e:
        q.note = f"확인 못 함 ({str(e)[:40]})"
    return q


ALWAYS_OPEN = {"BTC-USD"}   # 24시간 거래 → '직전 종가'(UTC 자정 = 한국 09:00) 대신 24시간 전 대비


def pct_24h(timestamps: list[int], closes: list, now_ts: int, price: float) -> float | None:
    """시간봉에서 24시간 전에 가장 가까운 가격 대비 등락률(%)."""
    pts = [(t, c) for t, c in zip(timestamps, closes) if c]
    if not pts:
        return None
    t0, c0 = min(pts, key=lambda tc: abs(tc[0] - (now_ts - 86400)))
    if abs(t0 - (now_ts - 86400)) > 2 * 3600:   # 24시간 전 값이 없음
        return None
    return (price - c0) / c0 * 100


def fetch_quote(group: str, name: str, symbol: str | None, scale: float, unit: str) -> Quote:
    q = Quote(group=group, name=name, unit=unit)
    if symbol is None:
        q.note = "무료 API 없음"
        return q
    if symbol.startswith("ecos:"):
        return fetch_ecos(q, symbol[5:])
    try:
        url = f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=1mo&interval=1d"   # 5d는 선물(유가·금)에 빈 값을 줄 때가 있음 (2026-12-31~)
        result = json.loads(http_get(url))["chart"]["result"][0]
        meta = result["meta"]
        price = meta["regularMarketPrice"]
        as_of = datetime.fromtimestamp(meta["regularMarketTime"], KST)
        offset = timedelta(seconds=meta.get("gmtoffset", 0))

        # 직전 거래일 종가: 마지막 일봉이 현재가와 같은 날이면 그 앞 봉을 사용
        bars = [(datetime.fromtimestamp(t, timezone.utc) + offset).date()
                for t in result.get("timestamp", [])]
        closes = result["indicators"]["quote"][0]["close"]
        pairs = [(d, c) for d, c in zip(bars, closes) if c is not None]
        today = (datetime.fromtimestamp(meta["regularMarketTime"], timezone.utc) + offset).date()
        prev_closes = [c for d, c in pairs if d < today]
        prev = prev_closes[-1] if prev_closes else None

        q.price = price * scale
        q.as_of = as_of
        if prev:
            q.change = (price - prev) * scale
            q.pct = (price - prev) / prev * 100
        if symbol in ALWAYS_OPEN:   # 24시간 전 대비로 덮어씀
            h = json.loads(http_get(f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(symbol)}?range=2d&interval=1h"))["chart"]["result"][0]
            p24 = pct_24h(h.get("timestamp", []), h["indicators"]["quote"][0]["close"], meta["regularMarketTime"], price)
            if p24 is not None:
                q.pct = p24
                q.change = price * scale * p24 / (100 + p24)
                q.flags.append("24h")
        if datetime.now(KST) - as_of > timedelta(days=4):
            q.flags.append("stale")
    except Exception as e:
        q.note = f"확인 못 함 ({str(e)[:40]})"
    return q


def fetch_quotes() -> list[Quote]:
    with ThreadPoolExecutor(max_workers=6) as pool:
        quotes = list(pool.map(lambda args: fetch_quote(*args), config.QUOTES))
    for q in quotes:
        if q.pct is None:
            continue
        big = (
            (q.group in ("국내", "미국", "아시아") and q.name != "VIX" and abs(q.pct) >= config.BIG_MOVE["index_pct"])
            or (q.group == "유가" and abs(q.pct) >= config.BIG_MOVE["oil_pct"])
            or (q.name == "원/달러" and abs(q.change or 0) >= config.BIG_MOVE["usdkrw_won"])
        )
        if big:
            q.flags.append("big")
    return quotes


# ---------------------------------------------------------------------------
# 전체 수집
# ---------------------------------------------------------------------------
def collect(now: datetime, quick: bool = False, kept: list[Quote] | None = None) -> tuple[list[Article], list[SourceStatus], list[Quote], list[SourceStatus]]:
    """반환: (기사, 소스 상태, 시세, 검색 소스 상태)
    quick=True(빠른 갱신): 언론사 RSS·시세와 급등 기사 검색만. 나머지 검색은 건너뜀."""
    since = now - timedelta(hours=config.WINDOW_HOURS)
    articles: list[Article] = []
    statuses: list[SourceStatus] = []
    search_statuses: list[SourceStatus] = []

    with ThreadPoolExecutor(max_workers=8) as pool:
        rss_jobs = [pool.submit(fetch_rss, o, s, u, since) for o, s, u in config.RSS_FEEDS]
        rss_jobs += [pool.submit(fetch_rss, o, s, u, since, True) for o, s, u in config.WORLD_FEEDS]
        search_jobs = [pool.submit(fetch_surge, since)] if quick else [pool.submit(fetch_google, since), pool.submit(fetch_naver, since)]
        quotes_job = None if kept else pool.submit(fetch_quotes)   # kept: 빠른 갱신에서 다시 쓰는 직전 시세

        for job in search_jobs:
            found, status = job.result()
            articles += found
            search_statuses += status
        for job in rss_jobs:
            found, status = job.result()
            articles += found
            statuses.append(status)
        quotes = kept or quotes_job.result()

    return articles, search_statuses + statuses, quotes, search_statuses
