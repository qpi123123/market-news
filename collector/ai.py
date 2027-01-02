"""AI 주식 관련 판별 — Groq 무료 사용량 + 판별 결과 저장(캐시).

- 기사를 쓰거나 요약하지 않음. 제목만 보고 '주식 관련 여부 / 중요도 / 해외 분류 / 단기 모멘텀 가능성'만 분류.
- 한 번 판별한 사건은 data/ai_cache.json에 저장 → 다음 실행부터는 새 사건만 보냄 (무료 한도 절약).
- 키(GROQ_API_KEY)가 없거나 오류·한도 초과로 판별 못 한 사건은 주식 목록에 넣지 않고 '미분류'로 둠 → 다음 실행에서 판별.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path

import config
from process import Story, is_feature, is_noise
from sources import KST, SourceStatus, http_get
import groq

ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
BATCH = 25            # 요청 1회에 보내는 제목 수
PAUSE = 20.0          # 요청 사이 간격(초) — 무료 '분당 토큰' 제한(약 6,000) 대비
MAX_REQUESTS = 12     # 한 번 실행에 보낼 최대 요청 수 (나머지는 다음 실행에서)
CACHE_DAYS = 14
MAX_BACKUP = 4        # Groq 한도가 찼을 때 Gemini로 판별할 최대 요청 수 (번역·브리핑 몫을 남김)
MAX_WAIT = 70.0       # 한도 초과 시 Groq가 알려준 대기 시간이 이 이하면 기다렸다 재시도
MAX_RATE_RETRIES = 4  # 한 실행에서 한도 초과 재시도 최대 횟수


def _retry_after(e: urllib.error.HTTPError, body: str) -> float | None:
    """429 응답에서 대기 시간(초). 헤더 retry-after 또는 본문 'try again in 12.3s / 450ms / 1m2s'."""
    header = e.headers.get("retry-after") if e.headers else None
    if header:
        try:
            return float(header)
        except ValueError:
            pass
    m = re.search(r"try again in ((?:\d+(?:\.\d+)?(?:ms|m|s))+)", body)
    if not m:
        return None
    total = 0.0
    for num, unit in re.findall(r"(\d+(?:\.\d+)?)(ms|m|s)", m.group(1)):
        total += float(num) * {"ms": 0.001, "s": 1, "m": 60}[unit]
    return total

SYSTEM = """너는 한국 주식시장 뉴스 분류기다. 각 뉴스 제목이 국내 상장 주식(개별 종목, 업종, 코스피·코스닥 지수)의 가격이나 투자심리에 영향을 줄 수 있는지 판단한다.
- 관련(rel=1): 기업 실적·수주·공시, 금리·환율·원자재, 정책·규제, 지정학, 해외 증시·빅테크, 그리고 사회·산업 이슈라도 특정 업종이나 기업 매출·비용·규제로 번질 수 있는 것(예: 대형 게임 흥행, AI 부정행위 논란에 따른 규제·보안 수요, 파업, 대형 사고, 소비 트렌드).
- 무관(rel=0): 스포츠 경기·선수(구단 이름이 상장사여도 무관), 연예 가십, 지역 행정, 지역·개인 사건사고, 날씨 일반, 인사·부고. 단 상장사 매출·비용·규제나 업종에 번지는 것은 관련.
- imp: 세계·국내 정세에서 이 뉴스의 중요도 0~3 (3=전쟁 발발·대형 테러·주요국 정권 교체·글로벌 시장 급변, 0=가십).
- wcat: 해외 뉴스면 "경제", "분쟁·전쟁", "테러·안보", "정치", "외교" 중 하나, 국내 뉴스면 빈 문자열.
- mom: 테마주 관점에서 특정 종목·테마에 며칠 안에 강한 매수세(단기 급등)를 부를 가능성 0~3.
  3=개별 종목의 대형 수주·임상 성공·정책 직접 수혜·신기술 첫 공개 등 강한 신규 재료, 0=재료 아님·이미 지난 재료·시황 요약.
출력 형식: 뉴스 하나당 한 줄, 다른 말 없이 아래 5칸을 | 로 구분.
id|rel|imp|wcat|mom
예) a1b2c3|1|2||2
예) d4e5f6|0|0||0"""


def _parse(content: str, valid_ids: set[str]) -> dict[str, dict]:
    """'id|rel|imp|wcat|mom' 줄들 → 결과. 형식이 깨진 줄은 버림."""
    out = {}
    for line in content.splitlines():
        cells = [c.strip() for c in line.strip().strip("`").split("|")]
        if len(cells) < 3 or cells[0] not in valid_ids:
            continue
        sid, rel, imp = cells[:3]
        wcat = cells[3] if len(cells) > 3 else ""
        try:
            rel_b = bool(int(rel))
            imp_i = max(0, min(3, int(imp or 0)))
            mom_i = max(0, min(3, int(cells[4] or 0))) if len(cells) > 4 else 0
        except ValueError:
            continue
        out[sid] = {"rel": rel_b, "imp": imp_i, "wcat": wcat[:10], "mom": mom_i}
    return out


def _call(key: str, model: str, batch: list[tuple[str, str]], low_reasoning: bool) -> dict[str, dict]:
    user = "\n".join(f"{sid}\t{title}" for sid, title in batch)
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": f"아래 뉴스(id<TAB>제목)를 분류:\n{user}"}],
        "temperature": 0,
        "max_tokens": 2000,
    }
    if low_reasoning:   # gpt-oss는 답 전에 '생각' 토큰을 씀 → 낮춰서 분당 토큰 한도 절약
        payload["reasoning_effort"] = "low"
    raw = http_get(ENDPOINT, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                   data=json.dumps(payload).encode(), timeout=90, retries=0)
    groq.record("classify", model, raw)
    try:
        content = json.loads(raw)["choices"][0]["message"]["content"] or ""
    except Exception:
        raise ValueError(f"응답 형식 이상: {raw[:150]!r}")
    return _parse(content, {sid for sid, _ in batch})


def _backup(batch: list[tuple[str, str]]) -> dict[str, dict]:
    """Groq 한도가 찼을 때 같은 기준으로 Gemini에 물어봄. 키가 없거나 막히면 {}."""
    user = "\n".join(f"{sid}\t{title}" for sid, title in batch)
    text = groq._gemini("classify", [{"role": "system", "content": SYSTEM},
                                     {"role": "user", "content": f"아래 뉴스(id<TAB>제목)를 분류:\n{user}"}], 2000, 0, 45)
    return _parse(text or "", {sid for sid, _ in batch})


def _apply(s: Story, r: dict) -> None:
    s.ai = r
    s.stock_related = bool(s.big) or r["rel"] and not is_noise(s)
    if not s.is_world:
        v = 1.5 * r.get("mom", 0) + (0 if r["rel"] or s.big else -3)
        if is_feature(s):
            v = min(v, 0.0)   # 기획·전망은 가산점 없음
        elif not s.big and r["rel"]:   # 정세 중요도 2 → +1.5, 3 → +3
            v += 1.5 * max(0, r["imp"] - 1)
        s.score += v
        s.score_parts["AI 판단"] = round(v, 1)   # AI가 본 주가 반응 가능성 → 시장 영향 점수
    if s.is_world:
        s.world_score += 3.0 * r["imp"]
        if r["wcat"] and r["wcat"] not in s.world_cats:
            s.world_cats.insert(0, r["wcat"])


def classify(stories: list[Story], ids: dict[int, str], cache_path: Path, deadline: float = float("inf")) -> SourceStatus:
    """stories에 AI 판별 결과를 반영. ids: id(story) → 사건 id."""
    if not config.AI_ENABLED:
        return SourceStatus("AI 판별 (Groq)", True, error="꺼짐 — 키워드 규칙 사용")

    now = datetime.now(KST)
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    cache = {k: v for k, v in cache.items()
             if datetime.fromisoformat(v["at"]) > now - timedelta(days=CACHE_DAYS) and "mom" in v}

    by_sid = {ids[id(s)]: s for s in stories}
    reused = 0
    for sid, s in by_sid.items():
        # 묶기가 바뀌어 대표 기사가 달라져도, 묶음 안 기사 중 판별된 것이 있으면 그 결과를 씀
        hit = next((k for k in [sid] + [hashlib.md5(a.url.encode()).hexdigest()[:10] for a in s.articles] if k in cache), None)
        if hit:
            cache[sid] = cache[hit]
            _apply(s, cache[sid])
            reused += 1

    # 중요도 높은 새 사건부터 판별
    pending = [(sid, s.lead.title[:90]) for sid, s in sorted(by_sid.items(),
                                                            key=lambda kv: (not kv[1].stock_related, -kv[1].score))
               if sid not in cache and not is_noise(s)]
    skipped = sum(1 for sid, s in by_sid.items() if sid not in cache and is_noise(s))
    key = os.environ.get("GROQ_API_KEY", "")
    models = [config.AI_MODELS[0]]   # 120b는 아침 브리핑·해외 번역 몫으로 남겨둠 (Groq 한도는 모델별)
    done, error, bad_batches, waits, backed = 0, "", 0, 0, 0
    low_reasoning, backup = True, 0
    if pending and not key:
        error = "GROQ_API_KEY 없음 — 새 기사는 미분류"
    elif pending:
        for n, i in enumerate(range(0, min(len(pending), BATCH * MAX_REQUESTS), BATCH)):
            if time.time() + PAUSE > deadline:      # 시간 상한 → 다음 실행에서 이어서
                break
            if n and not backup:
                time.sleep(PAUSE)
            batch = pending[i:i + BATCH]
            results = None
            while results is None and not backup:
                try:
                    results = _call(key, models[0], batch, low_reasoning)
                except urllib.error.HTTPError as e:
                    # 오류 본문에는 계정 정보가 들어 있을 수 있어 페이지에는 요약만 남김
                    body = e.read()[:600].decode("utf-8", "replace") if e.fp else ""
                    if e.code == 400 and low_reasoning:      # 'reasoning_effort'를 모르는 모델 → 빼고 재시도
                        low_reasoning = False
                        continue
                    if e.code in (400, 404) and len(models) > 1:   # 모델 문제 → 다음 모델로
                        models.pop(0)
                        continue
                    if e.code == 429:
                        wait = _retry_after(e, body)
                        if wait is not None and wait <= MAX_WAIT and waits < MAX_RATE_RETRIES:
                            waits += 1
                            time.sleep(wait + 1)
                            continue
                        error = "사용량 한도 초과 — 남은 기사는 다음 실행에서 이어서"
                    elif e.code in (401, 403):
                        error = "인증 실패 — GROQ_API_KEY 확인 필요"
                    else:
                        error = f"Groq 오류 HTTP {e.code}"
                    break
                except Exception:            # 응답 형식 문제 → 이 묶음만 건너뜀
                    results = {}
            if results is None:              # 한도 초과·인증 오류 → Gemini로 이어서, 그것도 막히면 중단
                backup += 1
                results = _backup(batch) if backup <= MAX_BACKUP else None
                if not results:
                    break
                backed += len(results)
            if not results:
                bad_batches += 1
            for sid, r in results.items():
                if sid in by_sid:
                    _apply(by_sid[sid], r)
                    cache[sid] = {**r, "at": now.isoformat()}
                    done += 1

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")

    for s in stories:
        if s.ai is None and not s.big:   # 큰 사건은 규칙으로 시장 전체 영향이 확인된 것
            s.unclassified = not is_noise(s)
            s.stock_related = False

    left = len(pending) - done
    note = f"저장된 결과 {reused}건 재사용 · 새로 {done}건 판별 · 규칙상 잡음 {skipped}건은 AI 생략"
    if left > 0:
        note += f" · 미분류 {left}건(다음 실행에서 이어서)"
    if backed:
        note += f" · Groq가 막혀 Gemini로 {backed}건 판별"
    if bad_batches:
        note += f" · 응답 형식 오류로 건너뛴 묶음 {bad_batches}개"
    if waits:
        note += f" · 한도 대기 {waits}회"
    if error:
        note += f" · {error}"
    ok = not error or done > 0 or reused > 0 or not key   # 키 미설정은 실패가 아님
    return SourceStatus(f"AI 판별 (Groq {models[0]})", ok, done + reused, note)
