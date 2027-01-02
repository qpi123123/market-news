"""AI 호출 공통 — Groq + (키가 있으면) Google Gemini, 그리고 토큰 사용량 기록.

- Groq 무료 한도는 모델마다 따로라서, 한도 초과(429)면 다음 모델로 넘어감.
- GEMINI_API_KEY가 있으면 브리핑·해외 번역·해외 요약은 Gemini를 먼저 쓰고, 막히면 Groq로 (Groq 한도를 판별·요약에 남김).
- 호출마다 응답의 usage(입력·출력 토큰)를 모아 data/ai_usage.json에 날짜별로 쌓음 → '복기' 탭에 표시.
"""

from __future__ import annotations

import json
import os
import time
import urllib.error
from datetime import datetime
from pathlib import Path

from sources import SourceStatus, http_get

ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"
GEMINI = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
# 작업 → Gemini 모델 순서 (이름이 바뀌어 404가 나면 다음 이름으로)
GEMINI_MODELS = {
    # 2026-12-01부터 2.5-flash는 3.5-flash-lite로 자동 연결돼 브리핑을 약한 모델이 쓰고 있었음 → 무료 티어의 현재 모델을 직접 지정
    # (aistudio.google.com/docs/pricing·deprecations, 2027-01-02 확인)
    "brief": ["gemini-3.8-flash", "gemini-3.6-flash", "gemini-flash-latest", "gemini-3.5-flash-lite"],
    "fx": ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"],
    "classify": ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"],   # Groq 한도가 찼을 때만
    "pb": ["gemini-3.5-flash-lite", "gemini-flash-lite-latest"],
}
DAYS_KEPT = 30
RETRY_WAIT = 6.0
GEMINI_TIMEOUT = 60    # 한 번 부를 때 기다리는 한도(초)
GEMINI_BUDGET = 180    # 한 번의 수집에서 Gemini에 쓰는 총 시간(초). 넘으면 Groq로 — 아침 수집이 장 시작 전에 끝나게
SPENT = [0.0]
THINK_ROOM = 4000   # Gemini 3 계열은 '생각' 토큰도 max_tokens에 들어감 → 답이 잘리지 않게 여유

FAILS: list[str] = []          # Gemini가 막힌 이유 (상태 줄에 남김 — 한도인지 혼잡인지 알 수 있게)
DEAD: set[str] = set()          # 이번 실행에서 막힌 모델 — 기다리느라 수집이 늦어지지 않게 다시 부르지 않음
USAGE: dict[str, dict] = {}   # "작업|모델" → {calls, in, out}


class AllLimited(Exception):
    """모든 모델이 사용량 한도 초과."""


def record(task: str, model: str, raw: bytes | dict) -> None:
    """응답 JSON의 usage를 작업·모델별로 누적."""
    try:
        u = (raw if isinstance(raw, dict) else json.loads(raw)).get("usage") or {}
    except Exception:
        u = {}
    d = USAGE.setdefault(f"{task}|{model}", {"calls": 0, "in": 0, "out": 0})
    d["calls"] += 1
    d["in"] += int(u.get("prompt_tokens") or 0)
    d["out"] += int(u.get("completion_tokens") or 0)


def _post(url: str, key: str, payload: dict, timeout: int) -> dict:
    raw = http_get(url, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                   data=json.dumps(payload).encode(), timeout=timeout, retries=0)
    return json.loads(raw)


def _gemini(task: str, messages: list[dict], max_tokens: int, temperature: float, timeout: int) -> str | None:
    key = os.environ.get("GEMINI_API_KEY", "")
    if not key or task not in GEMINI_MODELS:
        return None
    for model in GEMINI_MODELS[task]:
        if model in DEAD or SPENT[0] > GEMINI_BUDGET:
            continue
        payload = {"model": model, "messages": messages, "max_tokens": max_tokens + THINK_ROOM, "temperature": temperature,
                   "reasoning_effort": "low" if task == "brief" else "minimal"}   # '생각' 토큰 최소화
        for n in range(3):
            began = time.monotonic()
            try:
                try:
                    data = _post(GEMINI, key, payload, min(timeout, GEMINI_TIMEOUT))
                finally:
                    SPENT[0] += time.monotonic() - began
                record(task, model, data)
                choice = data["choices"][0]
                text = choice["message"].get("content") or ""
                if text.strip() and choice.get("finish_reason") != "length":
                    return text
                FAILS.append(f"{task} {short_model(model)} {'답이 잘림' if text.strip() else '빈 답'}")
                break
            except urllib.error.HTTPError as e:
                if e.code == 400 and "reasoning_effort" in payload:   # 이 모델이 설정을 모름 → 빼고 재시도
                    payload.pop("reasoning_effort")
                    continue
                FAILS.append(f"{task} {short_model(model)} HTTP {e.code}")
                if e.code in (500, 502, 503, 504) and n < 2:   # 서버 혼잡 → 잠깐 뒤 다시
                    time.sleep(RETRY_WAIT * (n + 1))
                    continue
                DEAD.add(model)
                break   # 429(한도)·404(모델명 바뀜)·기타 → 다음 모델
            except Exception as e:
                FAILS.append(f"{task} {short_model(model)} {type(e).__name__}")
                DEAD.add(model)
                break
    return None


def chat(messages: list[dict], models: list[str], max_tokens: int, temperature: float = 0.0,
         timeout: int = 90, task: str = "") -> str:
    """(Gemini 먼저, 키 있을 때) → Groq models 순서대로. 429·404면 다음 모델, 다른 오류는 그대로 올림."""
    text = _gemini(task, messages, max_tokens, temperature, timeout)
    if text is not None:
        return text
    key = os.environ.get("GROQ_API_KEY", "")
    for model in models:
        payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        if model.startswith("openai/gpt-oss"):
            payload["reasoning_effort"] = "low"   # '생각' 토큰을 줄여 한도 절약
        try:
            data = _post(ENDPOINT, key, payload, timeout)
        except urllib.error.HTTPError as e:
            if e.code in (429, 404):   # 한도 초과 또는 모델 없어짐 → 다음 모델
                continue
            raise
        record(task or "기타", model, data)
        return data["choices"][0]["message"]["content"] or ""
    raise AllLimited()


def short_model(model: str) -> str:
    """'gemini-flash-lite-latest' → 'Gemini flash-lite', 'openai/gpt-oss-20b' → 'Groq gpt-oss-20b'"""
    if model.startswith("gemini"):
        return "Gemini " + model.replace("gemini-", "").replace("-latest", "")
    return "Groq " + model.split("/")[-1]


def used(task: str) -> str:
    """이번 실행에서 그 작업에 실제로 쓴 모델 ('Gemini 2.5-flash' 등). 안 썼으면 ''."""
    models = [k.split("|", 1)[1] for k, v in USAGE.items() if k.split("|", 1)[0] == task and v["calls"]]
    return " · ".join(dict.fromkeys(short_model(m) for m in models))


TASK_KO = {"classify": "판별", "summary": "국내 요약", "fx": "해외 번역·요약", "brief": "브리핑", "pb": "PB 설명", "기타": "기타"}


def save_usage(path: Path, now: datetime) -> SourceStatus:
    """이번 실행 사용량을 날짜별 누적에 더함."""
    log = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
    day = log.setdefault(now.date().isoformat(), {})
    for k, v in USAGE.items():
        d = day.setdefault(k, {"calls": 0, "in": 0, "out": 0})
        for f in ("calls", "in", "out"):
            d[f] += v[f]
    log = dict(sorted(log.items())[-DAYS_KEPT:])
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(log, ensure_ascii=False), encoding="utf-8")
    tin, tout = sum(v["in"] for v in USAGE.values()), sum(v["out"] for v in USAGE.values())
    calls = sum(v["calls"] for v in USAGE.values())
    return SourceStatus("AI 토큰 사용량 (이번 실행)", True, calls, f"입력 {tin:,} · 출력 {tout:,} 토큰" + (f" · Gemini 막힘: {', '.join(dict.fromkeys(FAILS))}" if FAILS else ""))


def usage_summary(path: Path) -> list[dict]:
    """복기 탭용: 최근 7일, 날짜별 작업 합계."""
    if not path.exists():
        return []
    log = json.loads(path.read_text(encoding="utf-8"))
    out = []
    for date, items in sorted(log.items())[-7:][::-1]:
        tasks: dict[str, dict] = {}
        gem = 0
        for k, v in items.items():
            task, model = k.split("|", 1)
            t = tasks.setdefault(TASK_KO.get(task, task), {"in": 0, "out": 0, "calls": 0, "models": []})
            for f in ("in", "out", "calls"):
                t[f] += v[f]
            if short_model(model) not in t["models"]:
                t["models"].append(short_model(model))
            if model.startswith("gemini"):
                gem += v["in"] + v["out"]
        total = sum(t["in"] + t["out"] for t in tasks.values())
        out.append({"date": date, "tasks": tasks, "total": total, "gemini": gem, "groq": total - gem})
    return out
