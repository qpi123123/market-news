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
- data/flows.json    : 투자자별 순매수 마지막 값 (주말·휴일에도 표시)
- data/summary_cache.json : 기사 AI 요약 저장 (14일)
- data/archive/      : 날짜별 상위 뉴스 기록 → docs/archive/*.html
- docs/articles.json : 이번 수집 기사 전체 (빠른 갱신이 이어받음, 커밋 안 함)
- docs/version.json  : 페이지 버전 (열려 있는 페이지가 새 기사 확인용으로 읽음)
"""

import json
import os
import sys
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

import config  # noqa: E402
from ai import classify  # noqa: E402
from archive import build_archive_pages, save_snapshot, update_theme_log  # noqa: E402
from carry import carried_statuses, load_previous, save_articles  # noqa: E402
from enrich import fill_leads  # noqa: E402
from flows import collect_flows  # noqa: E402
from momentum import score_momentum, stock_moves  # noqa: E402
from process import process  # noqa: E402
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
    articles, statuses, quotes, search_statuses = collect(now, quick)
    meta = {"full_at": now.isoformat(), "search_statuses": [asdict(st) for st in search_statuses]}
    if quick:
        # 빠른 갱신: 구글·네이버로 찾았던 기사는 직전 실행 결과에서 이어받음
        prev, prev_meta, where = load_previous(articles_json, now - timedelta(hours=config.WINDOW_HOURS))
        new_urls = {a.url for a in articles}
        articles += [a for a in prev if a.url not in new_urls]
        meta = {"full_at": prev_meta.get("full_at", ""), "search_statuses": prev_meta.get("search_statuses", [])}
        statuses = carried_statuses(meta) + statuses
        statuses.append(SourceStatus("직전 기사 이어받기", bool(prev), len(prev), where))
    statuses.append(SourceStatus("상장 종목 목록 (KRX)", bool(stock_list), len(stock_list), stock_msg))

    stories, n_ai = process(articles, ROOT / "data" / "history.json", now, StockMatcher(stock_list))
    ids = {id(s): story_id(s) for s in stories}
    ai_deadline = time.time() + config.AI_TIME_BUDGET["quick" if quick else "full"]
    # 판별이 시간의 2/3까지, 요약은 남은 시간
    statuses.append(classify(stories, ids, ROOT / "data" / "ai_cache.json",
                             deadline=time.time() + config.AI_TIME_BUDGET["quick" if quick else "full"] * 2 / 3))
    summaries, sum_status = summarize(stories, ids, ROOT / "data" / "summary_cache.json", quick, deadline=ai_deadline)
    statuses.append(sum_status)
    # 단기 모멘텀 (테마 급증은 지난 기록과 비교) + 거론 종목 등락률
    themes_path = ROOT / "data" / "themes.json"
    prev_log = json.loads(themes_path.read_text(encoding="utf-8")) if themes_path.exists() else {}
    stock_markets = {st["code"]: st["market"] for st in stock_list}
    score_momentum(stories, prev_log, stock_markets, now)
    moves, move_status = stock_moves(stories, stock_markets)
    statuses.append(move_status)
    statuses.append(fill_leads(stories))
    flows, flow_status = collect_flows(now, ROOT / "data" / "flows.json")
    statuses.append(flow_status)

    # 날짜별 보관 — 전체 수집 때만 (빠른 갱신은 소스가 적어 테마 건수가 왜곡됨)
    if quick:
        theme_log = json.loads(themes_path.read_text(encoding="utf-8")) if themes_path.exists() else {}
    else:
        theme_log = update_theme_log(themes_path, now, stories)
        save_snapshot(ROOT / "data" / "archive", now, stories)
    archive_dates = build_archive_pages(ROOT / "data" / "archive", ROOT / "docs" / "archive")

    page = render_page(stories, quotes, statuses, len(articles), n_ai, now, config.WINDOW_HOURS, stock_list,
                       theme_log, archive_dates, flows, mode="quick" if quick else "full", summaries=summaries, moves=moves)
    out = ROOT / "docs" / "index.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(page, encoding="utf-8")

    # 아이콘·홈 화면 설정 파일 복사
    for f in (ROOT / "collector" / "static").iterdir():
        (ROOT / "docs" / f.name).write_bytes(f.read_bytes())

    # 다음 빠른 갱신이 이어받을 기사 + 열려 있는 페이지가 확인할 버전 정보
    save_articles(articles_json, articles, meta)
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
