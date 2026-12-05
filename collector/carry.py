"""빠른 갱신용: 직전 실행의 기사 목록을 이어받기.

- 매 실행마다 수집한 기사 전체를 docs/articles.json 으로 게시 (저장소에는 커밋하지 않음).
- 빠른 갱신은 언론사 RSS만 새로 받고, 구글 검색 등으로 찾은 기사는 게시된 articles.json 에서 이어받음.
  → 빠른 갱신 때도 기사 목록이 줄지 않고, 저장소 용량도 늘지 않음.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from sources import Article, SourceStatus, http_get


def site_url() -> str:
    """게시 주소. GitHub Actions에서는 GITHUB_REPOSITORY(소유자/저장소)로 계산."""
    if os.environ.get("SITE_URL"):
        return os.environ["SITE_URL"].rstrip("/")
    repo = os.environ.get("GITHUB_REPOSITORY", "")
    if "/" in repo:
        owner, name = repo.split("/", 1)
        return f"https://{owner}.github.io/{name}"
    return ""


def save_articles(path: Path, articles: list[Article], meta: dict) -> None:
    rows = []
    for a in articles:
        d = asdict(a)
        d["published"] = a.published.isoformat()
        rows.append(d)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"meta": meta, "articles": rows}, ensure_ascii=False), encoding="utf-8")


def load_previous(local: Path, since: datetime) -> tuple[list[Article], dict, str]:
    """(지난 기사 중 수집 기간 안의 것, meta, 출처 설명). 게시 사이트 → 로컬 파일 순으로 시도.
    파일 이름은 local 경로의 이름과 같게 게시됨 (articles.json, foreign.json)."""
    raw, where = None, ""
    url = site_url()
    if url:
        try:
            raw, where = http_get(f"{url}/{local.name}", timeout=20, retries=1), "게시 사이트"
        except Exception:
            raw = None
    if raw is None and local.exists():
        raw, where = local.read_bytes(), "로컬 파일"
    if raw is None:
        return [], {}, "직전 기사 없음"
    data = json.loads(raw)
    out = []
    for d in data.get("articles", []):
        d["published"] = datetime.fromisoformat(d["published"])
        if d["published"] >= since:
            out.append(Article(**d))
    return out, data.get("meta", {}), where


def carried_statuses(meta: dict) -> list[SourceStatus]:
    """빠른 갱신에서 건너뛴 소스는 직전 전체 수집 결과를 '이어받음'으로 표시."""
    full_at = meta.get("full_at", "")
    when = f"{full_at[5:7]}/{full_at[8:10]} {full_at[11:16]}" if full_at else "?"
    return [SourceStatus(f"{s['name']} — 이어받음", s["ok"], s["count"], f"빠른 갱신이라 건너뜀 · {when} 전체 수집 결과 사용")
            for s in meta.get("search_statuses", [])]
