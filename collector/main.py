"""실행: python collector/main.py            (전체 수집)
       COLLECT_MODE=quick python collector/main.py   (빠른 갱신: 언론사 RSS·시세만, 나머지는 직전 결과 이어받음)

순서: 수집 → 정리(AI 작성 기사 제외·같은 사건 묶기·종목/테마 태그·점수)
      → AI 판별(Groq, 키가 있을 때) → 패널 요약 보강 → 보관 → 페이지 생성

결과
- docs/index.html    : 페이지 (GitHub Pages가 이 폴더를 서비스)
- data/history.json  : 사건별 첫 보도 시각 기록 ('N일 전 재료' 판단)
- data/stocks.json   : 상장 종목 목록 캐시 (7일마다 갱신)
- data/themes.json   : 날짜별 테마 건수 (테마 흐름)
- data/ai_cache.json : AI 판별 결과 저장 (14일, 같은 사건은 다시 보내지 않음)
- data/summary_cache.json : 기사 AI 요약 저장 (14일)
- data/archive/      : 날짜별 상위 뉴스 기록 → docs/archive/*.html
- docs/articles.json : 이번 수집 기사 전체 (빠른 갱신이 이어받음, 커밋 안 함)
- docs/version.json  : 페이지 버전 (열려 있는 페이지가 새 기사 확인용으로 읽음)
"""

import json
import os
import sys
import time
import traceback
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import config  # noqa: E402
from ai import classify  # noqa: E402
from archive import build_archive_pages, save_snapshot, update_theme_log  # noqa: E402
from brief_check import screen  # noqa: E402
from briefing import kr_live, make_briefing, notify, top_story  # noqa: E402
import movers  # noqa: E402
from calendar_us import update_calendar  # noqa: E402
import groq  # noqa: E402
import leadlog  # noqa: E402
from foreign import KEY_MIN  # noqa: E402
from carry import site_url  # noqa: E402
from dart import fetch_disclosures  # noqa: E402
from foreign import build as build_foreign, collect_foreign, fx_score, match_domestic, summarize_fx, translate  # noqa: E402
from novelty import mark_rehash  # noqa: E402
import pb  # noqa: E402
from picks import earlier, evaluate, save_picks, summary as picks_summary  # noqa: E402
from themestocks import attach_related, update_map  # noqa: E402
from carry import carried_statuses, load_previous, save_articles  # noqa: E402
from enrich import fill_leads  # noqa: E402
import misses  # noqa: E402
import weekend  # noqa: E402
import health  # noqa: E402
import rankcheck  # noqa: E402
from momentum import score_momentum, stock_moves  # noqa: E402
from learn import tune  # noqa: E402
import signals  # noqa: E402
import quotecache  # noqa: E402
from process import process  # noqa: E402
import pubdate  # noqa: E402
from render import render_page, story_id  # noqa: E402
from sources import KST, SourceStatus, collect  # noqa: E402
from stocks import StockMatcher, load_stocks  # noqa: E402
from summarize import summarize  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def load_dotenv(path: Path) -> None:
    """로컬 실행용 .env 읽기 (GitHub Actions에서는 Secrets가 환경변수로 들어옴)."""
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.lstrip().startswith("#"):
            key, value = line.split("=", 1)
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


def main() -> None:
    load_dotenv(ROOT / ".env")
    started = time.time()
    now = datetime.now(KST)

    quick = os.environ.get("COLLECT_MODE", "full") == "quick"
    articles_json = ROOT / "docs" / "articles.json"

    stock_list, stock_msg = load_stocks(ROOT / "data" / "stocks.json")
    brief_path, quote_path = ROOT / "data" / "briefing.json", ROOT / "data" / "quotes.json"
    kept = quotecache.load(quote_path, now, quick, json.loads(brief_path.read_text(encoding="utf-8")) if brief_path.exists() else None)
    articles, statuses, quotes, search_statuses = collect(now, quick, kept and kept[0])
    fresh = len(articles)   # 이번에 새로 받은 기사 (직전 것을 이어받기 전)
    meta = {"full_at": now.isoformat(), "search_statuses": [asdict(st) for st in search_statuses]}
    runs_path = ROOT / "data" / "runs.json"   # 마지막 빠른 갱신 시각 (전체 수집 때도 화면에 보여주려고 따로 기록)
    if quick:
        runs_path.write_text(json.dumps({"quick_at": now.isoformat()}), encoding="utf-8")
    quick_at = json.loads(runs_path.read_text(encoding="utf-8"))["quick_at"] if runs_path.exists() else ""
    if quick:
        # 빠른 갱신: 구글·네이버로 찾았던 기사는 직전 실행 결과에서 이어받음
        prev, prev_meta, where = load_previous(articles_json, now - timedelta(hours=config.WINDOW_HOURS))
        known = {a.url for a in prev if a.via == "구글"}      # 이미 발행일을 확인한 기사는 직전 것을 그대로 씀
        articles = [a for a in articles if not (a.via == "구글" and a.url in known)]
        new_urls = {a.url for a in articles}
        articles += [a for a in prev if a.url not in new_urls]
        meta = {"full_at": prev_meta.get("full_at", ""), "search_statuses": prev_meta.get("search_statuses", [])}
        statuses = carried_statuses(meta) + statuses
        statuses.append(SourceStatus("직전 기사 이어받기", bool(prev), len(prev), where))
    statuses.append(SourceStatus("상장 종목 목록 (KRX)", bool(stock_list), len(stock_list), stock_msg))

    dates_path = ROOT / "docs" / "dates.json"
    articles, date_status = pubdate.verify(articles, now, now - timedelta(hours=config.WINDOW_HOURS), quick, dates := pubdate.load_store(dates_path))
    dates_path.parent.mkdir(exist_ok=True)
    pubdate.save_store(dates_path, dates, now)
    statuses.append(date_status)
    stories, n_ai = process(articles, ROOT / "data" / "history.json", now, matcher := StockMatcher(stock_list))
    ids = {id(s): story_id(s) for s in stories}
    ai_deadline = time.time() + config.AI_TIME_BUDGET["quick" if quick else "full"]
    # 판별이 시간의 2/3까지, 요약은 남은 시간
    statuses.append(classify(stories, ids, ROOT / "data" / "ai_cache.json",
                             deadline=time.time() + config.AI_TIME_BUDGET["quick" if quick else "full"] * 2 / 3))
    summaries, sum_status = summarize(stories, ids, ROOT / "data" / "summary_cache.json", quick, deadline=ai_deadline)
    statuses.append(sum_status)
    # 테마-종목 사전 (전체 수집 때만 갱신) → 종목명 없는 테마 뉴스에 관련 종목 후보
    data = ROOT / "data"
    ts_path = data / "theme_stocks.json"
    if quick and ts_path.exists():
        theme_map = json.loads(ts_path.read_text(encoding="utf-8"))["map"]
    else:
        theme_map = update_map(ts_path, data / "archive", stories, ids, stock_list, now)
    attach_related(stories, theme_map)
    # 재탕 재료 표시 (지난 14일 기록과 비교) + 주요 공시
    n_rehash = mark_rehash(stories, data / "history.json", now)
    statuses.append(SourceStatus("새 재료 판정 (지난 14일 비교)", True, n_rehash, f"비슷한 재료가 이미 있던 사건 {n_rehash}건"))
    disclosures, disc_status = fetch_disclosures(now)
    statuses.append(disc_status)
    # 단기 모멘텀 (테마 급증은 지난 기록과 비교) + 거론 종목 등락률
    themes_path = data / "themes.json"
    prev_log = json.loads(themes_path.read_text(encoding="utf-8")) if themes_path.exists() else {}
    stock_markets = {st["code"]: st["market"] for st in stock_list}
    tuned = tune(data / "picks")   # 복기 기록이 20거래일 쌓이면 촉매별 점수를 성과에 맞춰 조정
    score_momentum(stories, prev_log, stock_markets, now, disclosures, tuned["weights"],
                   misses.rising(data / "misses.json", now))
    if kept:
        moves, move_status = kept[1], SourceStatus("시세 (Yahoo, 지연)", True, len(kept[1]), "직전 값 사용 — 전체 수집 때만 새로 받음")
    else:
        moves, move_status = stock_moves(stories, stock_markets, disclosures, pb.holding_codes(ROOT / "collector" / "clients.json"))
        quotecache.save(quote_path, now, quotes, moves)
    # 지연 시세로 하는 판단(제목·시세 불일치, '이미 반영', 영향순 주가 반응)은 실시간 데이터를 받기 전까지 끔.
    # 등락률은 아침 브리핑(장 마감 기준)에만 씀 — momentum.price_checks, process.add_reaction
    statuses.append(move_status)
    # 모멘텀 성과 추적: 지난 기록 채점(전체 수집 때) + 오늘 상위 10개 기록
    if not quick:
        statuses.append(evaluate(data / "picks", now))
        save_picks(data / "picks", now, stories, moves, stock_markets)
    perf = {**picks_summary(data / "picks"), "tune": tuned, "misses": misses.update(data / "misses.json", data, stories, now)}
    # 해외 원문 (국내와 분리): 빠른 갱신 때는 영문 검색 기사를 직전 결과에서 이어받음
    foreign_json = ROOT / "docs" / "foreign.json"
    fx_articles, fx_statuses = collect_foreign(now, quick)
    if quick:
        prev_fx, _, _ = load_previous(foreign_json, now - timedelta(hours=config.WINDOW_HOURS))
        seen_urls = {a.url for a in fx_articles}
        fx_articles += [a for a in prev_fx if a.url not in seen_urls]
    fx_stories = build_foreign(fx_articles)
    fx_ids = {id(s): story_id(s) for s in fx_stories}
    statuses += fx_statuses
    statuses.append(translate(fx_stories, fx_ids, data / "foreign_cache.json",
                              deadline=time.time() + (60 if quick else 150)))
    match_domestic(fx_stories, stories)   # 국내(한국어) 보도와 대조 → 국내 미보도 / 국내보다 몇 분 빠른지
    for s in fx_stories:
        s.score = fx_score(s, now)
    statuses.append(summarize_fx(fx_stories, fx_ids, data / "foreign_summary.json",
                                 deadline=time.time() + (30 if quick else 120)))

    leadlog.update(data / "fx_lead.json", fx_stories, fx_ids, KEY_MIN, now)   # 원문 선행 기록 (복기용)
    calendar, cal_status = update_calendar(data / "us_calendar.json", now, quick)
    statuses.append(cal_status)

    # 아침 브리핑 + 텔레그램
    closed = [q for q in quotes if q.group != "가상자산"]   # 브리핑은 장 마감 시세만 (24시간 거래 비트코인 제외)
    graded, sig_status = signals.update(data / "signals.json", now, quick)   # 업종 시그널 채점·기준 조정 (지난 1년 시세)
    if sig_status:
        statuses.append(sig_status)
    top = top_story(stories)
    moved = movers.update(data / "movers.json", closed, stories, fx_stories, now, top.first_published if top and top.big else None)
    try:
        since = weekend.since_close(data / "archive", now, stories)
    except Exception:   # 곁다리 기능이 수집·게시를 멈추지 않게
        traceback.print_exc()
        since = []
    try:
        brief, brief_status, brief_new = make_briefing(data / "briefing.json", stories, ids, closed, now, quick,
                                                       fx_stories, fx_ids, calendar, signals.today(closed, graded), signals.local_moves(graded), moved, since)
    except Exception as e:   # 브리핑 오류로 뉴스 수집·게시까지 멈추지 않게 (2027-01-02)
        traceback.print_exc()
        brief = json.loads(brief_path.read_text(encoding="utf-8")) if brief_path.exists() else None
        brief_status, brief_new = SourceStatus("AI 아침 브리핑", False, 0, f"오류 ({type(e).__name__}) — 이전 브리핑 유지"), False
    statuses.append(brief_status)
    statuses.append(notify(data / "telegram_sent.json", brief, brief_new, stories, ids, site_url(), now))
    statuses.append(fill_leads(stories))
    # PB 뷰: 가상 고객 보유 종목에 닿는 기사 + 고객 설명 문장
    pb_view, pb_status = pb.build(ROOT / "collector" / "clients.json", data / "pb_cache.json", stories, ids, {},
                                  disclosures, calendar, quotes, now, quick, deadline=time.time() + 60)
    statuses.append(pb_status)
    statuses.append(groq.save_usage(data / "ai_usage.json", now))
    # 스스로 점검: 순위 채점(기록만) + 수집 이상
    warns: list[str] = []
    try:
        perf["rank"] = rankcheck.update(data / "rank.json", stories, now)
        warns = health.check(data / "health.json", stories, fresh, quick, now)
    except Exception:   # 점검이 수집·게시를 멈추지 않게
        traceback.print_exc()
    statuses.append(SourceStatus("수집 자체 검사", not warns, fresh, " · ".join(warns) or "새로 받은 기사 수와 큰 뉴스 정상"))
    for w in warns:
        print(f"::warning::{w}")

    # 날짜별 보관 — 전체 수집 때만 (빠른 갱신은 소스가 적어 테마 건수가 왜곡됨)
    if quick:
        theme_log = json.loads(themes_path.read_text(encoding="utf-8")) if themes_path.exists() else {}
    else:
        theme_log = update_theme_log(themes_path, now, stories)
        save_snapshot(ROOT / "data" / "archive", now, stories)
    archive_dates = build_archive_pages(ROOT / "data" / "archive", ROOT / "docs" / "archive")
    # 지난 브리핑: data/briefs/날짜.json → docs/brief/날짜.html (오늘 것은 브리핑 탭에 있으니 목록에서 뺌)
    import render as _r
    from briefing import archive_brief
    if brief and not (data / "briefs" / f"{brief['date']}.json").exists():
        archive_brief(data / "briefs", brief)   # 보관 기능 이전에 만든 오늘 브리핑도 넣어 둠
    brief_dir = ROOT / "docs" / "brief"
    brief_dir.mkdir(parents=True, exist_ok=True)
    brief_dates, briefs = [], []
    for f in sorted((data / "briefs").glob("*.json")):
        b = json.loads(f.read_text(encoding="utf-8"))
        briefs.append(b)
        (brief_dir / f"{f.stem}.html").write_text(_r.render_brief_page(b), encoding="utf-8")
        if not brief or f.stem != brief["date"]:
            brief_dates.append(f.stem)

    shown_brief = screen(brief, quotes, kr_live(quotes, now))
    (ROOT / "docs" / "today.html").write_text(_r.render_today(shown_brief, stories, moved, calendar, now, meta["full_at"], (perf.get("misses") or {}).get("hot"), since, warns), encoding="utf-8")
    page = render_page(stories, quotes, statuses, len(articles), n_ai, now, config.WINDOW_HOURS, stock_list,
                       theme_log, archive_dates, mode="quick" if quick else "full", summaries=summaries, moves=moves,
                       theme_map=theme_map, disclosures=disclosures, perf=perf,
                       brief=shown_brief, foreign=fx_stories,
                       extras={"full_at": meta["full_at"], "quick_at": quick_at, "calendar": calendar, "usage": groq.usage_summary(data / "ai_usage.json"),
                               "lead": leadlog.summary(data / "fx_lead.json", now), "pb": pb_view, "moved": moved, "earlier": earlier(data / "picks", data / "archive", now, matcher, {s.stocks[0][1] for s in stories if s.momentum > 0 and s.stocks}), "started": top.first_published if top and top.big else None, "brief_dates": brief_dates,
                               "graded": graded, "since": since, "warns": warns, "hot": (perf.get("misses") or {}).get("hot"), "briefs": briefs[-14:]})
    out = ROOT / "docs" / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")
    import render as _render
    (ROOT / "docs" / "detail.json").write_text(_render.LAST_DETAIL, encoding="utf-8")
    (ROOT / "docs" / "detail-old.json").write_text(_render.LAST_DETAIL_OLD, encoding="utf-8")

    # 아이콘·홈 화면 설정 파일 복사
    for f in (ROOT / "collector" / "static").iterdir():
        (ROOT / "docs" / f.name).write_bytes(f.read_bytes())

    # 다음 빠른 갱신이 이어받을 기사 + 열려 있는 페이지가 확인할 버전 정보
    save_articles(articles_json, articles, meta)
    save_articles(foreign_json, fx_articles, {})
    (ROOT / "docs" / "version.json").write_text(json.dumps(
        {"generated": now.isoformat(), "mode": "quick" if quick else "full",
         "ids": [ids[id(s)] for s in stories if s.stock_related or s.is_world]}), encoding="utf-8")

    n_world = sum(s.is_world for s in stories)
    print(f"[{'빠른 갱신' if quick else '전체 수집'}] 기사 {len(articles):,}건 (AI 작성 {n_ai}건 제외) → 사건 {len(stories):,}개 "
          f"(주식 관련 {sum(s.stock_related for s in stories)}, 해외 {n_world}) ({time.time() - started:.0f}초)")
    for st in statuses:
        print(f"  {'OK ' if st.ok else 'ERR'} {st.name}: {st.count}건 {st.error}")
    print(f"저장: {out}")


if __name__ == "__main__":
    main()
