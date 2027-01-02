"""기사 날짜 확인 — 구글 뉴스가 준 시각은 옛 기사를 새 기사처럼 보여줄 때가 있어 그대로 믿지 않음.

(2027-01-02: 지난해 10월 '검은 목요일 7%대 급락 마감'이 1/1 19:41 기사로 들어옴)

1) 같은 언론사의 RSS에 같은 제목이 있으면 그 시각을 씀
2) 언론사가 robots.txt에 공개한 최신 기사 목록(사이트맵)에서 같은 제목을 찾아 그 시각을 씀
3) 둘 다 없으면 '미확인'으로 두고 점수에서 감점 (process.tag_and_score)
구글 경유 주소를 풀어 원문을 여는 방법은 구글 robots.txt가 막아 둔 경로라 쓰지 않음.

시각과 상관없이 제목만으로 옛 기사임이 드러나는 것(stale_title)은 아예 뺌.
"""

from __future__ import annotations

import html
import json
import re
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

from carry import site_url
from krx import is_trading_day
from sources import KST, Article, SourceStatus, http_get

# 언론사 → 최신 기사 목록 (2027-01-02 응답 확인). {y}{m}{d}는 오늘·어제 날짜로 바뀜
SITEMAPS = {
    "조선일보": ["https://www.chosun.com/arc/outboundfeeds/news-sitemap/?outputType=xml"],
    "조선비즈": ["https://biz.chosun.com/arc/outboundfeeds/news-sitemap/?outputType=xml"],
    "매일경제": ["https://www.mk.co.kr/sitemap/latest-articles/"],
    "뉴시스": ["https://www.newsis.com/newsis_news_google.xml"],
    "KBS": ["https://news.kbs.co.kr/sitemap/recentNewsList.xml"],
    "SBS": ["https://news.sbs.co.kr/news/sitemap.do"],
    "뉴스1": ["https://www.news1.kr/api/feeds/google/"],
    "머니투데이": ["https://www.mt.co.kr/sitemap/latest.xml"],
    "뉴스핌": ["https://www.newspim.com/sitemap/recent/all_1"],
    "YTN": ["https://www.ytn.co.kr/sitemap/sitemap0.xml", "https://www.ytn.co.kr/sitemap/sitemap1.xml"],
    "중앙일보": ["https://www.joongang.co.kr/sitemap/articles/{y}/{y}{m}{d}"],
    "서울경제": ["https://www.sedaily.com/sitemap/latestnews"],
    "동아일보": ["https://www.donga.com/sitemap/donga-newsmap.xml"],
    "헤럴드경제": ["https://biz.heraldcorp.com/sitemap/latest-articles"],
    "파이낸셜뉴스": ["https://www.fnnews.com/sitemap/news/latest.xml"],
    "문화일보": ["https://www.munhwa.com/sitemap/latest-articles"],
    "세계일보": ["https://www.segye.com/sitemap_day0.xml", "https://www.segye.com/sitemap_day1.xml"],
    "연합뉴스": ["https://www.yna.co.kr/news-sitemap3.xml", "https://www.yna.co.kr/news-sitemap4.xml"],
    "아주경제": ["https://www.ajunews.com/sitemap.php"],
    "경향신문": ["https://www.khan.co.kr/sitemap/latest-articles.xml"],
    "한국일보": ["https://www.hankookilbo.com/sitemap/latest-articles"],
    "아시아경제": ["https://www.asiae.co.kr/news/sitemap-latest-article"],
    "한국경제": ["https://www.hankyung.com/sitemap/latest-article.xml"],
    "디지털타임스": ["https://www.dt.co.kr/sitemap/latest-articles"],
    "비즈니스워치": ["https://news.bizwatch.co.kr/sitemap/sitemap_cur_news.xml"],
    "디지털데일리": ["https://www.ddaily.co.kr/sitemap.xml"],
    "전자신문": ["https://rss.etnews.com/Section901.xml"],
    "이데일리": ["https://rss.edaily.co.kr/edaily_news.xml", "https://rss.edaily.co.kr/stock_news.xml"],
}
# 목록에 최근 몇 시간치만 있는 곳 → 빠른 갱신 때마다 받아 30시간치를 쌓음 (docs/dates.json으로 게시, 저장소에는 안 남김)
SHORT = {"조선일보", "조선비즈", "뉴스1", "전자신문", "이데일리", "비즈니스워치"}
STORE_HOURS = 30


def load_store(local: Path) -> dict[str, dict[str, tuple[datetime, bool]]]:
    """직전 실행까지 쌓은 {언론사: {제목: (발행 시각, 시각까지 있나)}}"""
    url = site_url()
    try:
        raw = http_get(f"{url}/{local.name}", timeout=15, retries=0) if url else local.read_bytes()
        return {o: {t: (datetime.fromisoformat(d), bool(full)) for t, (d, full) in v.items()} for o, v in json.loads(raw).items()}
    except Exception:
        return {}


def save_store(local: Path, store: dict, now: datetime) -> None:
    cut = now - timedelta(hours=STORE_HOURS)
    data = {o: {t: (d.isoformat(), int(full)) for t, (d, full) in v.items() if d >= cut} for o, v in store.items() if o in SHORT}
    local.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def norm(title: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]", "", html.unescape(title)).lower()


def confirmed(a: Article) -> bool:
    """발행일이 확인된 기사인가. 언론사 RSS·네이버 시각은 언론사가 직접 준 것."""
    return a.via != "구글" or a.checked == "ok"


def _when(raw: str) -> datetime | None:
    raw = raw.strip()
    try:
        d = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        from sources import parse_date
        return parse_date(raw)
    if len(raw) <= 10:   # 날짜만 있으면 그날 낮으로 (시각은 믿지 않음)
        return d.replace(hour=12, tzinfo=KST)
    return (d if d.tzinfo else d.replace(tzinfo=KST)).astimezone(KST)


def parse_listing(text: str) -> dict[str, tuple[datetime, bool]]:
    """사이트맵·RSS → {정리한 제목: (발행 시각, 시각까지 있나)}"""
    out = {}
    for block in re.findall(r"<url>.*?</url>|<item>.*?</item>", text, flags=re.S):
        block = re.sub(r"<!\[CDATA\[|\]\]>", "", block)
        when = re.search(r"<(?:\w+:)?(?:publication_date|pubDate)>([^<]+)<", block)
        d = _when(when.group(1)) if when else None
        if d is None:
            continue
        for t in re.findall(r"<(?:\w+:)?title>([^<]+)<", block):
            out.setdefault(norm(t), (d, len(when.group(1).strip()) > 10))
    return out


def _listing(outlet: str, now: datetime) -> dict[str, tuple[datetime, bool]]:
    urls = []
    for u in SITEMAPS[outlet]:
        days = [now, now - timedelta(days=1)] if "{d}" in u else [now]
        urls += [u.format(y=f"{t:%Y}", m=f"{t:%m}", d=f"{t:%d}") if "{d}" in u else u for t in days]
    out = {}
    for u in urls:
        try:
            out.update(parse_listing(http_get(u, timeout=10, retries=0).decode("utf-8", "replace")))
        except Exception:
            continue   # 못 받으면 미확인으로 남음
    return out


_FOREIGN = re.compile(r"뉴욕|미국|美|월가|나스닥|다우|S&P|유럽|日|닛케이|도쿄|中|상하이|홍콩|항셍|비트코인|이더리움|코인|환율|유가|금값")
_CLOSE = re.compile(r"(?:급락|급등|하락|상승|폭락|폭등|약세|강세|보합|반등)\s*(?:로\s*|해\s*)?(?:마감|장\s*마쳐|출발)|(?:사이드카|서킷브레이커)\s*발동|거래를?\s*마쳤|마감했다")
_DOMESTIC = re.compile(r"코스피|코스닥|증시|유가증권시장")
_SPECIAL = re.compile(r"\[[^\]]*특징주[^\]]*\]|^\s*특징주|상장 첫날|입성 첫날")
_DAY = re.compile(r"(?<![\d.])(\d{1,2})일\s*(?:코스피|코스닥|유가증권시장|서울\s*외환시장|원[·/]?달러)")


def last_session(d: datetime):
    """그 시각에 가장 최근인 국내 거래일 (개장 전이면 전 거래일)."""
    day = d.date() if (d.hour, d.minute) >= (9, 0) else d.date() - timedelta(days=1)
    while not is_trading_day(day):
        day -= timedelta(days=1)
    return day


def stale_title(title: str, published: datetime) -> bool:
    """받은 시각에는 나올 수 없는 국내 장 기사인가.
    ① 'N일 코스피는 …'의 N일이 최근 거래일이 아님 ② 국내 장이 쉰 지 하루가 넘었는데 '급락 마감'·특징주."""
    session = last_session(published)
    m = _DAY.search(title)
    if m and int(m.group(1)) not in {session.day, published.day, (published + timedelta(days=1)).day}:
        return True
    closed = datetime(session.year, session.month, session.day, 15, 30, tzinfo=KST)
    if published - closed < timedelta(hours=16):   # 마감 당일 밤·다음 날 아침 정리 기사는 정상
        return False
    if _SPECIAL.search(title) and not _FOREIGN.search(title):
        return True
    return bool(_CLOSE.search(title) and _DOMESTIC.search(title) and not _FOREIGN.search(title))


_SURGE = re.compile(r"특징주|상한가|급등")


def verify(articles: list[Article], now: datetime, since: datetime, quick: bool = False, store: dict | None = None) -> tuple[list[Article], SourceStatus]:
    """구글로 찾은 기사의 시각을 언론사 시각으로 바로잡고, 옛 기사를 뺌. 빠른 갱신 때는 목록이 짧은 언론사와 최근 3시간 급등 기사만 새로 받음.
    store: 짧은 목록을 쌓아 둔 것 (여기서 채움)."""
    own = {(a.outlet, norm(a.title)): a.published for a in articles if a.via != "구글"}
    todo = []
    for a in articles:
        if a.via != "구글" or a.checked == "ok":
            continue
        t = own.get((a.outlet, norm(a.title)))
        if t:
            a.published, a.checked = t, "ok"
        else:
            a.checked = "no"
            todo.append(a)
    store = {} if store is None else store
    look = [a for a in todo if _SURGE.search(a.title) and now - a.published < timedelta(hours=3)] if quick else todo
    if todo:
        outlets = sorted({a.outlet for a in look} & set(SITEMAPS) | SHORT)
        with ThreadPoolExecutor(max_workers=8) as pool:
            listing = dict(zip(outlets, pool.map(lambda o: _listing(o, now), outlets)))
        for o in SHORT:
            listing[o] = store[o] = {**store.get(o, {}), **listing.get(o, {})}
        for a in todo:
            hit = listing.get(a.outlet, {}).get(norm(a.title))
            if hit:
                a.checked = "ok"
                if hit[1] or abs(hit[0] - a.published) > timedelta(days=1):
                    a.published = hit[0]
    google = [a for a in articles if a.via == "구글"]
    kept = [a for a in articles if a.published >= since and not stale_title(a.title, a.published)]
    n_ok = sum(a.checked == "ok" for a in google)
    return kept, SourceStatus("구글 기사 발행일 확인", True, n_ok,
                              f"{len(google)}건 중 {n_ok}건 확인, 나머지는 감점 · 옛 기사 {len(articles) - len(kept)}건 뺌")
