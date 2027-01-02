"""기사 전체 AI 요약 — 중요도 상위 기사만, Groq 무료 사용량.

- 언론사 기사 페이지에서 본문 문단을 뽑아 3~4줄로 요약. 기사에 없는 내용은 쓰지 않게 지시.
- 결과는 data/summary_cache.json 에 14일 저장 → 같은 사건은 다시 요약하지 않음.
- 페이지에는 'AI 요약 (참고용)'으로 구분 표시. 기사 전문은 저작권 때문에 게시하지 않음.
- 키가 없거나 한도 초과면 건너뜀 (패널에는 기존처럼 기사 앞부분만).
"""

from __future__ import annotations

import html
import json
import os
import re
import time
import urllib.error
from datetime import datetime, timedelta
from pathlib import Path

import config
from ai import ENDPOINT, MAX_WAIT, _retry_after
from process import Story
from sources import KST, SourceStatus, http_get
import groq

TOP_FULL, TOP_QUICK, WORLD_FULL = 15, 5, 8
PAUSE = 20.0          # 분당 토큰 한도 대비
CACHE_DAYS = 14
MAX_CHARS = 2500      # 요약에 보내는 본문 길이

SYSTEM = """너는 증권사 리서치 보조다. 주어진 기사 본문만 근거로 투자자에게 필요한 핵심을 요약한다.
- 3~4개 문장, 각 문장은 '- '로 시작, 한 문장에 사실 하나.
- 숫자·날짜·회사명·인명은 본문 그대로 유지.
- 본문에 없는 내용, 전망, 투자 권유는 쓰지 않는다.
- 요약 외의 말은 출력하지 않는다."""

NOISE = re.compile(r"무단|재배포|저작권|Copyright|ⓒ|©|구독|기자\s*=|@\w+\.\w+|사진=|그래픽=|제보|광고|관련기사|많이 본")


def article_body(url: str) -> str:
    """기사 페이지에서 본문으로 보이는 문단만 모음 (한글 문장 위주, 짧은 메뉴·광고 줄 제외)."""
    raw = http_get(url, timeout=12, retries=1)
    m = re.search(rb'charset=["\']?([\w-]+)', raw[:5000])
    text = raw.decode(m.group(1).decode() if m else "utf-8", errors="replace")
    text = re.sub(r"(?is)<(script|style|noscript|header|footer|nav|aside|figure)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</div>", "\n", text)
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    lines = []
    for line in (re.sub(r"\s+", " ", l).strip() for l in text.split("\n")):
        hangul = len(re.findall(r"[가-힣]", line))
        if len(line) >= 40 and hangul >= len(line) * 0.4 and not NOISE.search(line) and line not in lines:
            lines.append(line)
    return "\n".join(lines)[:MAX_CHARS]


DATE = re.compile(r"(?:19|20)\d\d년\s*\d{1,2}월(?:\s*\d{1,2}일)?")   # 숫자가 따로따로 원문에 있어도 날짜 전체가 없으면 지어낸 것 ('2024년 3월 19일 … 출범', 2027-01-02)
NUM = re.compile(r"\d+(?:[.,]\d+)*")


def unverified(bullets: list[str], source: str) -> list[int]:
    """요약 문장 중 원문(제목+본문)에 없는 숫자가 있는 문장 번호. 숫자는 쉼표를 빼고 비교 ('1,200'='1200').
    작은 모델이 숫자를 지어내거나 반올림으로 바꾸는 것('2.37%'→'2.4%')을 잡음."""
    src = {n.replace(",", "") for n in NUM.findall(source)}
    flat = re.sub(r"\s+", "", source)
    return [i for i, b in enumerate(bullets) if any(n.replace(",", "") not in src for n in NUM.findall(b))
            or any(re.sub(r"\s+", "", d) not in flat for d in DATE.findall(b))]


def _call(key: str, model: str, title: str, body: str, low_reasoning: bool = True) -> list[str]:
    payload = {
        "model": model,
        "messages": [{"role": "system", "content": SYSTEM},
                     {"role": "user", "content": f"제목: {title}\n\n본문:\n{body}"}],
        "temperature": 0, "max_tokens": 800,
    }
    if low_reasoning:
        payload["reasoning_effort"] = "low"
    raw = http_get(ENDPOINT, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                   data=json.dumps(payload).encode(), timeout=90, retries=0)
    groq.record("summary", model, raw)
    content = json.loads(raw)["choices"][0]["message"]["content"] or ""
    bullets = [re.sub(r"^[-•*·]\s*", "", l).strip() for l in content.splitlines() if re.match(r"^\s*[-•*·]\s+\S", l)]
    return [b for b in bullets if b][:4]


def summarize(stories: list[Story], ids: dict[int, str], cache_path: Path, quick: bool,
              deadline: float = float("inf")) -> tuple[dict, SourceStatus]:
    """반환: ({사건 id: [요약 문장]}, 상태)"""
    now = datetime.now(KST)
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    cache = {k: v for k, v in cache.items() if datetime.fromisoformat(v["at"]) > now - timedelta(days=CACHE_DAYS)}
    # 화면에는 [문장, 원문 확인 필요 여부]로 넘김 (예전 저장분은 대조 기록이 없어 표시 없음)
    result = {ids[id(s)]: [[b, i in cache[ids[id(s)]].get("chk", []) or "d" not in cache[ids[id(s)]] and bool(DATE.search(b))] for i, b in enumerate(cache[ids[id(s)]]["s"])]
              for s in stories if ids[id(s)] in cache}

    if not config.AI_ENABLED or not os.environ.get("GROQ_API_KEY"):
        return result, SourceStatus(f"AI 요약 (Groq {config.AI_MODELS[0].split('/')[-1]})", True, len(result), "키 없음 — 저장된 요약만 사용")

    by_score = sorted(stories, key=lambda s: s.score, reverse=True)
    targets = [s for s in by_score if s.stock_related][: TOP_QUICK if quick else TOP_FULL]
    if not quick:
        targets += sorted([s for s in stories if s.is_world], key=lambda s: s.world_score, reverse=True)[:WORLD_FULL]
    targets = [s for s in targets if ids[id(s)] not in cache]

    key, model = os.environ["GROQ_API_KEY"], config.AI_MODELS[0]
    done, skipped, error, flagged = 0, 0, "", 0
    low_reasoning = True
    out_of_time = 0
    for n, s in enumerate(targets):
        if time.time() + PAUSE > deadline:          # 시간 상한 → 남은 건 다음 실행에서
            out_of_time = len(targets) - n
            break
        direct = next((a for a in s.articles if a.via != "구글"), None)
        if direct is None:          # 구글 경유 링크만 있으면 본문을 받을 수 없음
            skipped += 1
            continue
        try:
            body = article_body(direct.url)
        except Exception:
            body = ""
        if len(body) < 200:
            skipped += 1
            continue
        if done:
            time.sleep(PAUSE)
        bullets = None
        for _ in range(3):
            try:
                bullets = _call(key, model, s.lead.title, body, low_reasoning)
                break
            except urllib.error.HTTPError as e:
                text = e.read()[:600].decode("utf-8", "replace") if e.fp else ""
                if e.code == 400 and low_reasoning:   # 'reasoning_effort'를 모르는 모델 → 빼고 재시도
                    low_reasoning = False
                    continue
                wait = _retry_after(e, text) if e.code == 429 else None
                if wait is not None and wait <= MAX_WAIT:
                    time.sleep(wait + 1)
                    continue
                error = "사용량 한도 초과" if e.code == 429 else f"Groq 오류 HTTP {e.code}"
                break
            except Exception:
                break
        if error:
            break
        if bullets:
            sid = ids[id(s)]
            chk = unverified(bullets, " ".join((s.lead.title, direct.title, body)))
            cache[sid] = {"s": bullets, "at": now.isoformat(), "chk": chk, "d": 1}   # d: 날짜까지 대조함
            result[sid] = [[b, i in chk] for i, b in enumerate(bullets)]
            done += 1
            flagged += bool(chk)
        else:
            skipped += 1

    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    note = f"새로 {done}건 요약 · 저장된 요약 {len(result) - done}건 사용"
    if flagged:
        note += f" · 원문에 없는 숫자가 있어 '원문 확인 필요' 표시 {flagged}건"
    if skipped:
        note += f" · 본문을 못 받아 건너뜀 {skipped}건"
    if out_of_time:
        note += f" · 시간 상한으로 {out_of_time}건은 다음 실행에서"
    if error:
        note += f" · {error}"
    return result, SourceStatus(f"AI 요약 (Groq {config.AI_MODELS[0].split('/')[-1]})", True, len(result), note)
