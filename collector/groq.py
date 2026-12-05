"""Groq 호출 공통 — 무료 사용량 한도는 모델마다 따로라서, 한도 초과(429)면 다음 모델로 넘어감."""

from __future__ import annotations

import json
import os
import urllib.error

from sources import http_get

ENDPOINT = "https://api.groq.com/openai/v1/chat/completions"


class AllLimited(Exception):
    """모든 모델이 사용량 한도 초과."""


def chat(messages: list[dict], models: list[str], max_tokens: int, temperature: float = 0.0,
         timeout: int = 90) -> str:
    """models 순서대로 시도. 429면 다음 모델, 다른 오류는 그대로 올림."""
    key = os.environ.get("GROQ_API_KEY", "")
    for model in models:
        payload = {"model": model, "messages": messages, "max_tokens": max_tokens, "temperature": temperature}
        if model.startswith("openai/gpt-oss"):
            payload["reasoning_effort"] = "low"   # '생각' 토큰을 줄여 한도 절약
        try:
            raw = http_get(ENDPOINT, headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
                           data=json.dumps(payload).encode(), timeout=timeout, retries=0)
        except urllib.error.HTTPError as e:
            if e.code in (429, 404):   # 한도 초과 또는 모델 없어짐 → 다음 모델
                continue
            raise
        return json.loads(raw)["choices"][0]["message"]["content"] or ""
    raise AllLimited()
