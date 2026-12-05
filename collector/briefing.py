"""아침 브리핑 — 수집한 기사만 근거로 AI(Groq)가 개조식 브리핑을 씀. 텔레그램 알림도 여기서.

- 아침 전체 수집(06:30·08:00) 때, 또는 오늘 브리핑이 아직 없으면 생성. data/briefing.json에 저장.
- 각 문장 끝 [번호]는 근거 기사 → 페이지에서 누르면 그 기사가 열림. 근거 없는 내용·투자 권유 금지.
- 텔레그램(키: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID): 아침 브리핑 + 강한 모멘텀 재료(14점 이상) 새로 뜰 때.
"""

from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import config
import groq
from process import Story
from sources import SourceStatus, Quote, http_get

GROQ = "https://api.groq.com/openai/v1/chat/completions"
MORNING_HOURS = range(5, 10)
ALERT_MIN = 14.0
MAX_ALERTS = 5

BRIEF_VERSION = 2   # 구성이 바뀌면 올림 → 오늘 브리핑이 예전 형식이면 다시 만듦

SYSTEM = """너는 증권사 PB에게 아침마다 시황 메일을 쓰는 리서치 담당이다. 독자는 국내 테마주 단기 매매를 하는 개인 투자자.
주어진 시장 숫자·뉴스 목록만 근거로 쓴다. 숫자는 목록에 있는 것만, 근거 없는 내용·종목 추천·매수 권유 금지.
문체: 개조식 단문, '~임/~함/~음/~ 가능성' 종결. 한 문장에 사실 하나와 그 의미(국내 영향) 하나. 미사여구 금지.
각 문장 끝에 근거 뉴스 번호를 [3]처럼 붙인다 (숫자만 근거면 번호 생략 가능).
출력 형식 (다른 말 없이, 제목 그대로):
## 한 줄 결론
- 오늘 국내 장에서 가장 중요한 포인트와 예상 분위기 한 문장 (예: '반도체 약세 출발 가능성, 실적 이벤트 대기')
## 간밤 해외
- 3~4개. 미국 증시 결과와 원인, 그게 국내 어느 업종에 어떤 영향인지까지
## 오늘 국내 체크포인트
- 3~5개. 오늘 장에서 지켜볼 업종·테마·재료와 이유. 해외 원문 중 국내 미보도 재료가 있으면 우선
## 일정
- 주어진 '공식 일정'과 뉴스에 나온 국내 일정 중 오늘~이번 주 시장에 중요한 것 2~4개와 왜 중요한지 (없으면 '확인된 주요 일정 없음')
## 리스크
- 1~2개. 하락 요인·주의할 점"""


SCHEDULE = re.compile(r"일정|예정|앞두고|발표 ?(?:날|일)|이번 ?주|다음 ?주|내주|FOMC|금통위|CPI|고용지표|실적 발표|청약|상장 ?(?:예정|첫날)|보호예수")


def _items(stories: list[Story], ids: dict[int, str], fx: list[Story] | None = None,
           fx_ids: dict[int, str] | None = None) -> tuple[str, dict[int, str]]:
    mom = sorted([s for s in stories if s.momentum > 0], key=lambda s: -s.momentum)[:8]
    taken = {id(s) for s in mom}
    rel = sorted([s for s in stories if s.stock_related and id(s) not in taken and not s.is_world], key=lambda s: -s.score)[:8]
    taken |= {id(s) for s in rel}
    world = sorted([s for s in stories if s.is_world], key=lambda s: -s.world_score)[:5]
    sched = [s for s in sorted(stories, key=lambda s: -s.score) if id(s) not in taken and SCHEDULE.search(s.lead.title)][:6]
    fxs = sorted([s for s in (fx or []) if s.ai and s.ai.get("ko")], key=lambda s: -s.score)[:8]
    lines, refs, n = [], {}, 1
    for s in fxs:   # 해외 원문: 국내 보도 여부를 함께 줌
        dom = getattr(s, "dom", None)
        tag = "국내 미보도" if dom is None else "국내 보도됨"
        if n == 1:
            lines.append("[해외 원문 (영문 기사 번역)]")
        lines.append(f"{n}. {s.ai['ko']} ({', '.join(s.outlets[:3])} · {tag}){' / ' + s.ai['sum'] if s.ai.get('sum') else ''}")
        refs[n] = fx_ids[id(s)]
        n += 1
    for group, items in (("국내 모멘텀 재료", mom), ("국내 주요 뉴스", rel), ("국내 언론의 해외 뉴스", world), ("일정 관련 기사", sched)):
        if not items:
            continue
        lines.append(f"[{group}]")
        for s in items:
            extra = "; ".join(s.mom_reasons[:2]) if s.mom_reasons else ""
            lead = (s.lead_text or s.summary)[:120]
            lines.append(f"{n}. {s.lead.title} ({len(s.outlets)}곳 보도){' — ' + extra if extra else ''}{' / ' + lead if lead else ''}")
            refs[n] = ids[id(s)]
            n += 1
    return "\n".join(lines), refs


def _calendar_text(calendar: list[dict] | None, now: datetime) -> str:
    """공식 일정(한국 시간) 중 중요도 2 이상, 4일 이내 → 프롬프트 몇 줄."""
    rows = [e for e in (calendar or []) if e["imp"] >= 2 and e["at"] <= now + timedelta(days=4)][:8]
    if not rows:
        return ""
    wd = "월화수목금토일"
    return "공식 일정(한국 시간):\n" + "\n".join(
        f"- {e['at'].month}/{e['at'].day}({wd[e['at'].weekday()]}) {e['at']:%H:%M} {e['ko']}" for e in rows) + "\n\n"


def _quotes_text(quotes: list[Quote]) -> str:
    out = []
    for q in quotes:
        if q.price is None or q.pct is None:
            continue
        chg = f"{q.change:+.2f}%p" if q.unit == "%" else f"{q.pct:+.2f}%"
        out.append(f"{q.name} {q.price:,.2f} ({chg})")
    return ", ".join(out)


def make_briefing(path: Path, stories: list[Story], ids: dict[int, str], quotes: list[Quote],
                  now: datetime, quick: bool, fx: list[Story] | None = None,
                  fx_ids: dict[int, str] | None = None,
                  calendar: list[dict] | None = None) -> tuple[dict | None, SourceStatus, bool]:
    """반환: (브리핑, 상태, 새로 만들었는지)"""
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    fresh_today = saved and saved.get("date") == now.date().isoformat() and saved.get("v") == BRIEF_VERSION
    want = not quick and (now.hour in MORNING_HOURS or not fresh_today)
    key = os.environ.get("GROQ_API_KEY", "")
    if not want or not key or not config.AI_ENABLED:
        why = "키 없음" if not key else "오늘 아침 브리핑 있음" if fresh_today else "아침 전체 수집 때만 생성"
        return saved, SourceStatus("AI 아침 브리핑 (Groq)", True, 0, why), False
    items, refs = _items(stories, ids, fx, fx_ids)
    messages = [{"role": "system", "content": SYSTEM},
                {"role": "user", "content": f"시장 숫자: {_quotes_text(quotes)}\n\n{_calendar_text(calendar, now)}뉴스:\n{items}"}]
    try:
        text = groq.chat(messages, config.BRIEF_MODELS, max_tokens=2200, temperature=0.2, task="brief")
    except groq.AllLimited:
        return saved, SourceStatus("AI 아침 브리핑 (Groq)", False, 0, "모든 모델 사용량 한도 초과 — 이전 브리핑 유지"), False
    except Exception as e:
        return saved, SourceStatus("AI 아침 브리핑 (Groq)", False, 0, f"생성 실패 ({str(e)[:40]}) — 이전 브리핑 유지"), False
    sections, cur = [], None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("##"):
            cur = {"title": line.lstrip("# ").strip(), "lines": []}
            sections.append(cur)
        elif line and cur is not None and not line.startswith(("#", "```")):   # '-' 없이 쓴 줄도 받음
            body = line.lstrip("-•* ").strip()
            nums = [int(x) for x in re.findall(r"\[(\d+)\]", body)]
            text = re.sub(r"\s*\[[^\]]*\]", "", body).strip()   # [3], [시장 숫자] 같은 표시 제거
            if text:
                cur["lines"].append({"text": text, "refs": [refs[n] for n in nums if n in refs]})
    if not sections:
        return saved, SourceStatus("AI 아침 브리핑 (Groq)", False, 0, "형식 이상 — 이전 브리핑 유지"), False
    brief = {"date": now.date().isoformat(), "at": now.strftime("%H:%M"), "sections": sections, "v": BRIEF_VERSION}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(brief, ensure_ascii=False, indent=1), encoding="utf-8")
    return brief, SourceStatus("AI 아침 브리핑 (Groq)", True, 1, f"{now:%H:%M} 생성"), True


# ---------------------------------------------------------------------------
# 텔레그램
# ---------------------------------------------------------------------------
def _send(token: str, chat: str, text: str) -> None:
    http_get(f"https://api.telegram.org/bot{token}/sendMessage",
             headers={"Content-Type": "application/json"},
             data=json.dumps({"chat_id": chat, "text": text[:3900], "disable_web_page_preview": True}).encode(),
             timeout=15, retries=1)


def notify(sent_path: Path, brief: dict | None, brief_new: bool, stories: list[Story], ids: dict[int, str],
           site: str, now: datetime) -> SourceStatus:
    token, chat = os.environ.get("TELEGRAM_BOT_TOKEN", ""), os.environ.get("TELEGRAM_CHAT_ID", "")
    if not (token and chat):
        return SourceStatus("텔레그램 알림", True, error="키 없음 — 건너뜀")
    sent = json.loads(sent_path.read_text(encoding="utf-8")) if sent_path.exists() else {}
    cutoff = (now - timedelta(days=7)).isoformat()
    sent = {k: v for k, v in sent.items() if v >= cutoff}
    n = 0
    try:
        if brief and brief_new:
            parts = [f"📰 아침 브리핑 {brief['date'][5:].replace('-', '/')} {brief['at']}"]
            for sec in brief["sections"]:
                parts.append(f"\n■ {sec['title']}")
                parts += [f"- {l['text']}" for l in sec["lines"]]
            parts.append(f"\n{site}")
            _send(token, chat, "\n".join(parts))
            n += 1
        hot = sorted([s for s in stories if s.momentum >= ALERT_MIN and ids[id(s)] not in sent],
                     key=lambda s: -s.momentum)[:MAX_ALERTS]
        for s in hot:
            stocks = ", ".join(st[0] for st in s.stocks[:2]) or ", ".join(r[0] for r in s.related_stocks[:2])
            reasons = "\n".join("· " + r for r in s.mom_reasons[:3])
            _send(token, chat, f"🔥 모멘텀 {s.momentum:.0f}점{' · ' + stocks if stocks else ''}\n{s.lead.title}\n{reasons}\n{site}")
            sent[ids[id(s)]] = now.isoformat()
            n += 1
    except Exception as e:
        sent_path.write_text(json.dumps(sent), encoding="utf-8")
        return SourceStatus("텔레그램 알림", False, n, f"전송 실패 ({str(e)[:40]})")
    sent_path.parent.mkdir(parents=True, exist_ok=True)
    sent_path.write_text(json.dumps(sent), encoding="utf-8")
    return SourceStatus("텔레그램 알림", True, n, f"{n}건 전송")
