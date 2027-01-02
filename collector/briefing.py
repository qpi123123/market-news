"""아침 브리핑 — 수집한 기사만 근거로 AI(Groq)가 개조식 브리핑을 씀. 텔레그램 알림도 여기서.

- 아침 전체 수집(06:30·08:00) 때, 또는 오늘 브리핑이 아직 없으면 생성. data/briefing.json에 저장.
- 각 문장 끝 [번호]는 근거 기사 → 페이지에서 누르면 그 기사가 열림. 근거 없는 내용·투자 권유 금지.
- 텔레그램(키: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID): 아침 브리핑 + 강한 모멘텀 재료(14점 이상) 새로 뜰 때.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timedelta
from pathlib import Path

import config
import brief_check as bc
import groq
from krx import KRX_HOLIDAYS, is_trading_day  # noqa: F401
from process import Story
from pubdate import confirmed
from sources import SourceStatus, Quote, http_get

GROQ = "https://api.groq.com/openai/v1/chat/completions"
MORNING_HOURS = range(5, 10)
ALERT_MIN = 14.0
MAX_ALERTS = 5

BRIEF_VERSION = 23   # 구성이 바뀌면 올림 → 오늘 브리핑이 예전 형식이면 다시 만듦

SYSTEM = """너는 증권사 PB에게 시황 메일을 쓰는 리서치 담당이다. 독자는 국내 테마주 단기 매매를 하는 개인 투자자.
주어진 시장 숫자·뉴스 목록만 근거로 쓴다. 숫자는 목록에 있는 것만, 근거 없는 내용·종목 추천·매수 권유 금지.
'매수 기회', '추격 매수', '담아', '비중 확대' 같은 매매 권유 표현은 절대 쓰지 않는다. 관찰할 점만 쓴다.
날짜: 맨 위 '오늘' 날짜를 기준으로 한다. 입력에 없는 날짜·요일은 절대 쓰지 않는다. 날짜를 모르면 쓰지 않는다.
문체: 개조식 단문, '~임/~함/~음/~ 가능성' 종결. 한 문장에 원인 1개와 그 국내 영향 1개만. 미사여구 금지.
환율이 업종(수출주·수입·항공)에 주는 영향은 질문·답변·요약 어디에도 쓰지 않는다 (따로 들어감).
금리 상승 = 성장주·바이오에 부담. 유가 상승 = 항공·운송에 부담. 시장 숫자 괄호 안은 전일 대비 등락률(%)이고, VIX도 포인트가 아니라 %.
국내와 미국을 섞지 않는다: 미국 업종·지수의 등락을 국내 업종이 오르내린 것처럼 쓰지 않고, 국내 업종은 '국내 업종' 숫자로만 말한다.
원인(누가 샀는지, 왜 움직였는지)은 그 원인이 적힌 뉴스가 있을 때만 쓰고 그 뉴스 번호를 붙인다. 없으면 숫자만 쓴다.
뉴스가 하락을 다뤘으면 상승의 근거로 쓰지 않는다. 문장 내용이 실제로 적힌 뉴스 번호만 붙인다. 같은 내용을 여러 항목에 되풀이하지 않는다. 본문에 '(뉴스 3)'이라고 쓰지 않는다. **굵은 글씨** 같은 꾸밈 기호 금지.
금리·유가·환율·지수가 움직였으면 '변동이 없다'고 쓰지 않는다. 질문도 시장 숫자와 맞아야 한다.
뉴스 1번이 [지금 핵심 1위]면 3줄 요약과 '간밤 해외'에서 반드시 다루고, 국내 시장에 닿는 길(유가·금리·환율·업종)까지 쓴다.
환율은 '원화 강세' 또는 '원화 약세' 중 하나로만 표현 (원·달러 상승/하락, 원/엔 같은 표현 금지).
모든 문장 끝에 근거 뉴스 번호를 [3]처럼 붙인다. 뉴스 내용을 말하면 반드시 그 뉴스 번호, 시장 숫자(지수·환율·금리 등)만 말하면 [시세].
근거 표시가 없는 문장은 자동으로 삭제되니 한 문장도 빼먹지 않는다.
출력 형식 (다른 말 없이, 제목 그대로):
## 오늘 시장 3줄 요약
- 정확히 3개. ① 지수·업종 흐름 ② 그 원인 ③ 다음 거래일에 볼 점. 고객에게 바로 읽어 줄 수 있는 쉬운 말
## 고객 질문
Q: 고객이 실제로 물어볼 말투의 질문 (예: '삼성전자 왜 빠졌어요?', '금리 오르면 성장주는요?')
A: 2~3문장 존댓말(~습니다) 답. 문장마다 끝에 근거 번호. 사라·팔라·전망 단정 금지
  첫 문장은 질문에 바로 답한다: '왜?' → 원인 한 줄, '어떻게 보나요?/계속 밀릴까요?' → '단기적으로는 ○○가 부담이고 ○○가 변수입니다'처럼
  판단의 기준을 먼저. 둘째 문장부터 근거 사실. 모든 문장은 앞 문장 없이도 읽히게 쓰고 '여기에', '이에 따라' 같은 접속어로 시작하지 않는다
- 질문은 2~3개. 뉴스 목록에서 보도가 많거나 시세가 크게 움직인 소재로
## 간밤 해외
- 3~4개. 미국 증시 결과와 원인, 그게 국내 어느 업종에 어떤 영향인지까지
## 오늘 국내 체크포인트
- 3~5개. 다음 국내 거래일 장에서 지켜볼 업종·테마·재료와 이유. 해외 원문 중 국내 미보도 재료가 있으면 우선.
  주말·휴장일이면 '간밤', '오늘 장' 대신 '지난 미국장', '다음 거래일'로 쓴다
## 리스크
- 1~2개. 하락 요인·주의할 점"""


SCHEDULE = re.compile(r"일정|예정|앞두고|발표 ?(?:날|일)|이번 ?주|다음 ?주|내주|FOMC|금통위|CPI|고용지표|실적 발표|청약|상장 ?(?:예정|첫날)|보호예수")


def top_story(stories: list[Story]) -> Story | None:
    """목록 맨 위(영향순 1위) 사건."""
    return max((s for s in stories if s.stock_related), key=lambda s: s.score, default=None)


def _urls(s: Story) -> set[str]:
    return {hashlib.md5(a.url.encode()).hexdigest()[:10] for a in s.articles}


def top_info(s: Story) -> dict:
    return {"key": s.big["key"] if s.big else "", "title": s.lead.title, "urls": sorted(_urls(s))}


REWRITE_GAP = timedelta(minutes=60)
REWRITE_MAX = 6      # 하루에 다시 쓰는 횟수 상한 (AI 무료 한도)
REWRITE_LEAD = 1.0   # 예전 1위보다 이만큼은 앞서야 바뀐 것으로 봄 (엎치락뒤치락 방지)


def top_changed(saved: dict, stories: list[Story], now: datetime) -> bool:
    """브리핑을 쓴 뒤 핵심 1위 사건이 다른 사건으로 바뀌었나."""
    top, old = top_story(stories), saved.get("top")
    if not top or not old:
        return False
    at = datetime.fromisoformat(f"{saved['date']}T{saved['at']}:00").replace(tzinfo=now.tzinfo)
    if now - at < REWRITE_GAP or saved["date"] == now.date().isoformat() and saved.get("rev", 0) >= REWRITE_MAX:
        return False
    urls = set(old["urls"])

    def same(s: Story) -> bool:
        return bool(old["key"] and s.big and s.big["key"] == old["key"] or urls & _urls(s))
    if same(top):
        return False
    before = next((s for s in stories if s.stock_related and same(s)), None)
    return before is None or top.score >= before.score + REWRITE_LEAD


def _items(stories: list[Story], ids: dict[int, str], fx: list[Story] | None = None,
           fx_ids: dict[int, str] | None = None, since: list[dict] | None = None) -> tuple[str, dict[int, str]]:
    # 발행일을 확인하지 못한 기사뿐인 사건은 브리핑 근거로 쓰지 않음
    stories = [s for s in stories if not bc.RETRO.search(s.lead.title) and any(confirmed(a) for a in s.articles)]
    top = top_story(stories)
    rest = [s for s in stories if s is not top]
    mom = sorted([s for s in rest if s.momentum > 0], key=lambda s: -s.momentum)[:8]
    taken = {id(s) for s in mom}
    rel = sorted([s for s in rest if s.stock_related and id(s) not in taken and not s.is_world], key=lambda s: -s.score)[:8]
    taken |= {id(s) for s in rel}
    world = sorted([s for s in rest if s.is_world], key=lambda s: -s.world_score)[:5]
    sched = [s for s in sorted(rest, key=lambda s: -s.score) if id(s) not in taken and SCHEDULE.search(s.lead.title)][:6]
    fxs = sorted([s for s in (fx or []) if s.ai and s.ai.get("ko")], key=lambda s: -s.score)[:8]
    lines, refs, n = [], {}, 1
    src: dict[str, dict] = {}   # 근거 기사 id → 언론사·제목·주소 (지난 브리핑에서도 원문으로 가게 저장)
    if top:
        subs = " / 세부 소식: " + "; ".join(f"{n} — {x[0].lead.title}" for n, x in top.big["subs"]) if top.big else ""
        lines += ["[지금 핵심 1위]", f"{n}. {top.lead.title} ({len(top.outlets)}곳 보도) / {(top.lead_text or top.summary)[:200]}{subs}"]
        refs[n] = ids[id(top)]
        a = next((a for a in top.articles if a.via != "구글"), top.lead)
        src[refs[n]] = {"o": a.outlet, "t": top.lead.title, "u": a.url}
        n += 1
    for s in fxs:   # 해외 원문: 국내 보도 여부를 함께 줌
        dom = getattr(s, "dom", None)
        tag = "국내 미보도" if dom is None else "국내 보도됨"
        if s is fxs[0]:
            lines.append("[해외 원문 (영문 기사 번역)]")
        lines.append(f"{n}. {s.ai['ko']} ({', '.join(s.outlets[:3])} · {tag}){' / ' + s.ai['sum'] if s.ai.get('sum') else ''}")
        refs[n] = fx_ids[id(s)]
        src[refs[n]] = {"o": s.outlets[0] if s.outlets else "", "t": s.ai["ko"], "u": s.lead.url}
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
            a = next((a for a in s.articles if a.via != "구글"), s.lead)   # 언론사 직접 주소 우선
            src[refs[n]] = {"o": a.outlet, "t": s.lead.title, "u": a.url}
            n += 1
    if since:   # 연휴·주말: 24시간이 지나 목록에서 빠진 큰 뉴스 (weekend.py)
        lines.append("[장이 쉬는 동안 나온 주요 뉴스]")
        for r in since:
            lines.append(f"{n}. {r['title']} ({r['first'][:5]} · {r['outlets']}곳 보도){' / ' + r['lead'][:120] if r.get('lead') else ''}")
            refs[n] = hashlib.md5(r["url"].encode()).hexdigest()[:10]
            src[refs[n]] = {"o": r["outlet"], "t": r["title"], "u": r["url"]}
            n += 1
    return "\n".join(lines), refs, src


NUM = re.compile(r"\d+(?:[.,]\d+)*")
# 앞 문장에 기대는 접속어 — 앞 문장이 빠졌거나 답의 첫 문장이면 떼어냄 ('여기에 미국 연준의…'로 시작하던 문제)
CONNECTIVE = re.compile(r"^(?:여기에|이에\s*따라|따라서|또한|한편|이로\s*인해|이로써|그\s*결과|더불어|아울러|게다가|그러나|하지만|반면)(?:\s*,\s*|\s+)")


def strip_connective(t: str) -> str:
    out = CONNECTIVE.sub("", t, count=1)
    return out if len(out) >= 8 else t


BRIEF_KEEP = 90   # 날짜별 보관 일수


def archive_brief(folder: Path, brief: dict) -> None:
    """data/briefs/날짜.json — 그날 마지막으로 만든 브리핑. 지난 브리핑 페이지(docs/brief/)를 여기서 만듦."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / f"{brief['date']}.json").write_text(json.dumps(brief, ensure_ascii=False, indent=1), encoding="utf-8")
    for old in sorted(folder.glob("*.json"))[:-BRIEF_KEEP]:
        old.unlink()


WD = "월화수목금토일"
CAL_DAYS = 8   # 화면 일정표(8일 이내)와 같은 범위

# 매매 권유로 읽히는 표현 → 문장째 버림
BANNED = re.compile(r"추격 ?매수|매수 ?기회|매도 ?기회|저가 ?매수|매수 ?(?:추천|권유|유효|관점)|담아|비중 ?(?:확대|축소)|"
                    r"사야|팔아야|매수하|매도하|진입 ?(?:기회|시점)|(?<!순)매수\s*[·/]\s*매도|타이밍|매매 ?시점")


def next_trading_day(now: datetime):
    """지금 이후 처음 열리는 국내 장 날짜 (오늘 15:30 전이면 오늘)."""
    d = now.date()
    if is_trading_day(d) and (now.hour, now.minute) < (15, 30):
        return d
    d += timedelta(days=1)
    while not is_trading_day(d):
        d += timedelta(days=1)
    return d


def _today_text(now: datetime) -> str:
    nd = next_trading_day(now)
    off = "" if is_trading_day(now.date()) else " · 오늘은 국내 휴장일(주말·공휴일)"
    return (f"오늘: {now:%Y-%m-%d}({WD[now.weekday()]}) {now:%H:%M} 한국 시간{off}\n"
            f"다음 국내 거래일: {nd:%Y-%m-%d}({WD[nd.weekday()]})\n\n")


DATE_MD = re.compile(r"(\d{1,2})\s*월\s*(\d{1,2})\s*일|(?<![\d.])(\d{1,2})/(\d{1,2})(?![\d/])")
DATE_M = re.compile(r"(?<!\d)(\d{1,2})\s*월")   # "4월 8~12일" 같은 범위도 달로 걸러냄


def _dates_in(text: str) -> tuple[set, set]:
    md = set()
    for m in DATE_MD.finditer(text):
        a, b = (m.group(1), m.group(2)) if m.group(1) else (m.group(3), m.group(4))
        if 1 <= int(a) <= 12 and 1 <= int(b) <= 31:
            md.add((int(a), int(b)))
    months = {int(x) for x in DATE_M.findall(text) if 1 <= int(x) <= 12}
    return md, months


def _bad_date(line: str, allowed_md: set, allowed_m: set) -> bool:
    """입력(오늘·일정·기사)에 없는 날짜나 달이 나오면 True."""
    md, months = _dates_in(line)
    return any(x not in allowed_md for x in md) or any(m not in allowed_m for m in months)


def _calendar_text(calendar: list[dict] | None, now: datetime) -> str:
    """공식 일정(한국 시간) 중 중요도 2 이상, 8일 이내 → 프롬프트 몇 줄."""
    rows = [e for e in (calendar or []) if e["imp"] >= 2 and e["at"] <= now + timedelta(days=CAL_DAYS)][:8]
    if not rows:
        return ""
    wd = "월화수목금토일"
    return "공식 일정(한국 시간):\n" + "\n".join(
        f"- {e['at'].month}/{e['at'].day}({wd[e['at'].weekday()]}) {e.get('tm') or format(e['at'], '%H:%M')} {e['ko']}" for e in rows) + "\n\n"


def _quotes_text(quotes: list[Quote]) -> str:
    out = []
    for q in quotes:
        if q.price is None or q.pct is None:
            continue
        chg = f"{q.change:+.2f}%p" if q.unit == "%" else f"{q.pct:+.2f}%"
        out.append(f"{q.name} {q.price:,.2f} ({chg})")
    return ", ".join(out)


def kr_live(quotes: list[Quote], now: datetime) -> bool:
    """국내 장이 열려 있나 — 오늘 09:00~15:30이고 코스피 시세가 오늘 것 (휴장일엔 시세가 전날 것이라 False)."""
    q = next((q for q in quotes if q.name == "코스피" and q.as_of), None)
    return bool(q and q.as_of.date() == now.date() and (9, 0) <= (now.hour, now.minute) < (15, 30))


def _market_text(quotes: list[Quote], local: tuple[str, dict], live: bool = False) -> tuple[str, bool]:
    """시장 숫자를 나라별로 나눠 기준 시각과 함께. 반환: (글, 미국 숫자가 국내 마지막 장보다 앞선 것인지)."""
    groups: dict[str, list[Quote]] = {}
    for q in quotes:
        groups.setdefault({"미국 업종": "미국 업종 ETF"}.get(q.group, q.group), []).append(q)
    def at(name):
        return max((q.as_of for q in groups.get(name, []) if q.as_of), default=None)
    lines = []
    for g, qs in groups.items():
        text = _quotes_text(qs)
        if text:
            t = at(g)
            when = f" ({t.month}/{t.day} {t:%H:%M} 한국 시간{' · 장중, 아직 마감 전' if live and g == '국내' else ''})" if t and g in ("국내", "미국 업종 ETF") else ""
            lines.append(f"- {g}{when}: {text}")
    if local[1]:
        lines.insert(1, f"- 국내 업종 ({int(local[0][5:7])}/{int(local[0][8:10])} 종가, 업종 ETF): " + ", ".join(f"{k} {v:+.2f}%" for k, v in local[1].items()))
    kr, us = at("국내"), at("미국 업종 ETF")
    older = bool(kr and us and us < kr)
    if older:
        lines.append("(미국 숫자는 국내 마지막 장이 열리기 전에 나온 것 — 그 장의 앞선 배경일 뿐, 이후의 새 소식이 아님)")
    return "시장 숫자:\n" + "\n".join(lines), older


def us_closed(quotes: list[Quote], now: datetime) -> bool:
    """미국 정규장이 끝났나 — 미국 상장 ETF의 마지막 체결이 20분 넘게 지났으면 마감 (겨울 06:00, 여름 05:00)."""
    q = next((q for q in quotes if q.name == "MSCI 한국(EWY)"), None)
    return not q or not q.as_of or now - q.as_of > timedelta(minutes=20)


def make_briefing(path: Path, stories: list[Story], ids: dict[int, str], quotes: list[Quote],
                  now: datetime, quick: bool, fx: list[Story] | None = None,
                  fx_ids: dict[int, str] | None = None,
                  calendar: list[dict] | None = None, signals: list[tuple] | None = None,
                  local: tuple[str, dict] = ("", {}), moved: list[dict] | None = None,
                  since: list[dict] | None = None) -> tuple[dict | None, SourceStatus, bool]:
    """반환: (브리핑, 상태, 새로 만들었는지)"""
    saved = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    fresh_today = saved and saved.get("date") == now.date().isoformat() and saved.get("v") == BRIEF_VERSION
    closed = us_closed(quotes, now)
    # 쓰는 때: ① 미국장 마감 뒤 아침 전체 수집 ② 아침 것을 놓쳤으면 그 뒤 첫 실행 ③ 핵심 1위 사건이 바뀌었을 때
    want = not quick and closed and now.hour in MORNING_HOURS or not quick and now.hour >= 6 and not fresh_today
    # 미국장 마감 뒤 첫 실행이면 빠른 갱신이라도 만듦: 오늘 브리핑이 없거나, 마감 전 시세로 쓴 것뿐일 때 (예약 실행이 자주 늦거나 빠짐)
    want = want or (closed and 6 <= now.hour < 15 and (not fresh_today or saved.get("pre")))
    # Gemini가 막혀 작은 모델로 쓴 날은 낮 12시 전 전체 수집 때 한 번 더 시도 (rev로 횟수 제한)
    want = want or not quick and closed and now.hour < 12 and bool(fresh_today) and saved.get("by", "").startswith("Groq") and saved.get("rev", 0) < 3
    changed = bool(saved) and not want and top_changed(saved, stories, now)
    want = want or changed
    key = os.environ.get("GROQ_API_KEY", "") or os.environ.get("GEMINI_API_KEY", "")
    if not want or not key or not config.AI_ENABLED:
        why = "키 없음" if not key else "오늘 브리핑 있음 · 핵심 1위 그대로" if fresh_today else "아침 전체 수집 때만 생성"
        return saved, SourceStatus(f"AI 아침 브리핑 ({groq.used('brief') or 'Gemini·Groq'})", True, 0, why), False
    items, refs, src = _items(stories, ids, fx, fx_ids, since)
    state = "" if closed else "미국장은 아직 열려 있음: 미국 숫자는 마감 전 장중 값이니 '마감'이라고 쓰지 않는다.\n"
    live = kr_live(quotes, now)   # 예약 실행이 늦어 장중에 쓰는 날 — 장중 숫자를 '마감'으로 쓴 일 (12/22)
    if live:
        state += "국내 장은 지금 열려 있음: 코스피·코스닥 숫자는 장중 값이니 '마감'이라고 쓰지 않고 '장중'이라고 쓴다. 국내 업종 숫자는 전 거래일 종가라 오늘 장중 흐름과 다를 수 있으니 섞지 않는다.\n"
    lead_event = top_story([s for s in stories if any(confirmed(a) for a in s.articles)])
    started = lead_event.first_published if lead_event and lead_event.big else None
    if started and not any(q.as_of and q.as_of >= started for q in quotes if q.name in ("WTI", "다우", "S&P500")):
        state += (f"핵심 1위 사건은 {started.month}/{started.day} {started:%H:%M}에 시작됐고, 아래 시장 숫자는 모두 그 전에 끝난 값이다. "
                  "숫자가 이 사건 때문에 움직였다고 쓰지 않는다. 사건의 영향은 다음 장에서의 가능성으로만 쓴다.\n")
    market, us_old = _market_text(quotes, local, live)
    # 업종 방향 대조는 국내 업종 숫자가 코스피와 같은 날 종가일 때만. 장중에는 전날 종가라 오늘 흐름과 다를 수 있음
    kospi = next((q.as_of for q in quotes if q.name == "코스피" and q.as_of), None)
    moves = local[1] if not live and kospi and kospi.date().isoformat() == local[0] else {}
    sig = "" if us_old else ", ".join(f"{n} {v}({why})" for n, v, why in signals or [] if v != "중립")
    sig = f"업종 시그널(규칙 계산, 방향은 이와 다르게 쓰지 않음): {sig}\n\n" if sig else ""
    user = f"{_today_text(now)}{state}{market}\n\n{sig}{_calendar_text(calendar, now)}뉴스:\n{items}"
    if moved:   # 시세가 크게 움직인 이유를 추측하지 않게 기사 제목을 함께 줌
        user = user.replace("\n\n뉴스:\n", "\n\n크게 움직인 시세의 이유(기사 제목 그대로):\n" + "\n".join(f"- {m['n']} {m['chg']}: {m['t']}" for m in moved) + "\n\n뉴스:\n", 1)
    learned = bc.lessons(path.parent / "briefs")   # 최근 브리핑에서 되풀이된 실수 → 이번 지시문에 추가
    system = SYSTEM + ("\n\n최근 브리핑에서 되풀이된 실수 (이번에는 하지 않는다):\n" + "\n".join(f"- {bc.LESSONS[k]}" for k in learned) if learned else "")
    messages = [{"role": "system", "content": system}, {"role": "user", "content": user}]
    allowed_md, allowed_m = _dates_in(user)
    for d in (now.date(), next_trading_day(now)):
        allowed_md.add((d.month, d.day)); allowed_m.add(d.month)
    allowed_m |= {m for m, _ in allowed_md}
    article = {refs[int(m.group(1))]: m.group(2) for m in re.finditer(r"^(\d+)\. (.+)$", items, re.M) if int(m.group(1)) in refs}
    known_nums = {n.replace(",", "") for n in NUM.findall(user)}
    quote_nums = {n.replace(",", "") for n in NUM.findall(_quotes_text(quotes))} | {f"{abs(v):.2f}" for v in local[1].values()}
    try:
        text = groq.chat(messages, config.BRIEF_MODELS, max_tokens=2200, temperature=0.2, task="brief")
    except groq.AllLimited:
        return saved, SourceStatus(f"AI 아침 브리핑 ({groq.used('brief') or 'Gemini·Groq'})", False, 0, "모든 모델 사용량 한도 초과 — 이전 브리핑 유지"), False
    except Exception as e:
        return saved, SourceStatus(f"AI 아침 브리핑 ({groq.used('brief') or 'Gemini·Groq'})", False, 0, f"생성 실패 ({str(e)[:40]}) — 이전 브리핑 유지"), False
    WORD = re.compile(r"[가-힣A-Za-z]{2,}")
    STOP = {"관련", "전망", "시장", "투자", "확대", "지속", "가능성", "우려", "영향", "기대", "발표", "이후", "있습니다", "됩니다"}
    dropped: dict[str, int] = {}
    bad: list[dict] = []      # 걸러낸 문장과 이유 (다시 쓰게 할 때와 복기용)

    def drop(t: str, why: str) -> None:
        dropped[why] = dropped.get(why, 0) + 1
        bad.append({"t": t, "why": why})

    titles = {rid: {w for w in WORD.findall(info.get("t", "")) if w not in STOP} for rid, info in src.items()}

    def match_ref(t: str) -> list[str]:
        """근거 번호를 빠뜨린 문장 → 제목 단어가 2개 이상 겹치는 기사 하나 (AI가 뉴스 내용에 [시세]를 단 경우 대비)."""
        words = {w for w in WORD.findall(t) if w not in STOP}
        best = max(((len(words & ws), rid) for rid, ws in titles.items()), default=(0, None))
        return [best[1]] if best[0] >= 2 else []

    def sentences(body: str) -> list[dict]:
        """한 줄을 문장으로 나눠 근거 확인. 같은 줄에서 근거 번호를 끝에 한 번만 단 경우 앞 문장도 그 근거로 봄.
        버리는 문장: 줄 전체에 근거 없음 · [시세]인데 시세 숫자가 없음 · 입력에 없는 숫자·날짜 · 권유 표현."""
        parts = []
        for piece in re.split(r"(?<=\])[.。]?\s+(?=\S)|(?<=[다요음함임됨짐]\.)\s+(?=\S)", body):
            piece = re.sub(r"\s*[\[(]뉴스\s*(\d+)[\])]", r"[]", piece)   # 본문 속 '(뉴스 3)'도 근거 번호로
            nums = [int(x) for x in re.findall(r"\[(\d+)\]", piece)]
            quote = bool(re.search(r"\[[^\]]*시세[^\]]*\]", piece))
            t = re.sub(r"\s*\[[^\]]*\]", "", piece).replace("**", "").strip()
            if re.search(r"(?:습니다|입니다|니다|어요|에요|세요)$", t):
                t += "."   # '[1].'처럼 근거 뒤에 있던 마침표를 문장 끝으로
            if t:
                parts.append([t, [refs[n] for n in nums if n in refs], quote])
        for i, part in enumerate(parts):   # 근거 없는 문장 → 기사 제목 대조, 안 되면 같은 줄 앞(없으면 뒤) 문장의 근거
            if not part[1] and not part[2]:
                part[1] = match_ref(part[0])
            if not part[1] and not part[2]:
                donor = next((q for q in parts[:i][::-1] if q[1] or q[2]), None) or next((q for q in parts[i + 1:] if q[1] or q[2]), None)
                if donor:
                    part[1], part[2] = donor[1], donor[2]
        out, prev_kept = [], False
        for t, r, quote in parts:
            t, wrong_way, fixed = bc.check_quotes(t, quotes)
            if fixed:
                dropped["단위 고침"] = dropped.get("단위 고침", 0) + 1
            t_nums = [x.replace(",", "") for x in NUM.findall(t)]
            cited = bool(r)
            r = [x for x in r if bc.related(t, article.get(x) or src.get(x, {}).get("t", ""))]   # 문장과 다른 얘기인 출처는 뗌
            lost = cited and not r
            if len(r) == 1:
                r = [bc.best_source(t, r[0], {k: article.get(k) or v["t"] for k, v in src.items()})]
            if not r:
                r = match_ref(t)
            has_num = any(x in quote_nums for x in t_nums)
            if quote and not has_num or lost and not r:   # 시세 숫자 없이 [시세]만 단 문장은 시세로 확인되는 말일 때만
                quote = has_num or bc.states_quote(t, quotes)
            why = ("권유 표현" if BANNED.search(t)
                   else "입력에 없는 날짜" if _bad_date(t, allowed_md, allowed_m)
                   else "입력에 없는 숫자" if any(x not in known_nums for x in t_nums)
                   else "시세와 방향 반대" if wrong_way
                   else "시세표와 다름" if bc.against_table(t, quotes)
                   else "시세가 사건보다 먼저" if bc.quote_before_event(t, quotes, started)
                   else "장중인데 마감" if live and bc.closed_while_live(t)
                   else "환율 영향" if bc.effect_key(t) == "원화"
                   else "영향이 거꾸로" if bc.reversed_effect(t)
                   else "방향이 뒤섞임" if bc.muddled(t)
                   else "방어주 아님" if bc.not_defensive(t)
                   else "업종 방향 반대" if bc.against_local(t, moves)
                   else "출처가 다른 얘기" if lost and not r and not quote
                   else "근거 없음" if not r and not quote
                   else "원인에 출처 없음" if not r and bc.NEEDS_ARTICLE.search(t)
                   else "기사와 반대" if bc.against_article(t, [src[x]["t"] for x in r if x in src])
                   else "")
            if why:
                drop(t, why)
            else:
                if not prev_kept:   # 이 줄의 첫 문장이거나 바로 앞 문장이 빠짐 → 접속어 떼기
                    t = strip_connective(t)
                out.append({"text": t, "refs": r + (["@시세"] if quote else [])})
                prev_kept = True
                continue
            prev_kept = False
        return out

    def parse(text: str) -> tuple[list[dict], dict, list[dict]]:
        dropped.clear(); bad.clear()
        sections, cur, skip_answer = [], None, False
        for line in text.splitlines():
            line = line.strip()
            if line.startswith("##"):
                cur = {"title": line.lstrip("# ").strip(), "lines": []}
                if cur["title"] == "고객 질문":
                    cur["qa"] = []
                sections.append(cur)
                continue
            if not line or cur is None or line.startswith(("#", "```")) or cur["title"] == "일정":
                continue   # 일정은 공식 일정표로 코드가 직접 보여줌
            body = line.lstrip("-•* ").strip()
            if "qa" in cur:
                m = re.match(r"^(Q|질문)\s*[:.：]\s*(.+)$", body)
                if m:
                    q = re.sub(r"\s*\[[^\]]*\]", "", m.group(2)).strip()
                    why = "권유 표현" if BANNED.search(q) else "국내·미국 혼동" if bc.against_local(q, moves) else "시세표와 다름" if bc.against_table(q, quotes) else "시세가 사건보다 먼저" if bc.quote_before_event(q, quotes, started)                         else "환율 영향" if bc.effect_key(q) == "원화" else ""
                    if why:   # 질문을 버리면 그 답도 버림
                        drop(q, why)
                        skip_answer = True
                        continue
                    skip_answer = False
                    cur["qa"].append({"q": q, "a": []})
                    continue
                m = re.match(r"^(A|답|답변)\s*[:.：]\s*(.+)$", body)
                if cur["qa"] and not skip_answer:
                    cur["qa"][-1]["a"] += sentences(m.group(2) if m else body)
                continue
            got = sentences(body)
            if got:   # 한 줄 = 한 항목 (문장이 여러 개면 근거를 합침)
                cur["lines"].append({"text": " ".join(g["text"] for g in got),
                                     "refs": list(dict.fromkeys(r for g in got for r in g["refs"]))})
        for sec in sections:
            if "qa" in sec:
                sec["qa"] = [x for x in sec["qa"] if x["a"]][:3]
                sec["lines"] = [{"text": x["q"], "refs": []} for x in sec["qa"]]   # 빈 섹션 판정용
        said: set[str] = set()
        for sec in sections:
            if "qa" in sec:
                for a in (a for x in sec["qa"] for a in x["a"]):
                    if not re.search(r"(?:니다|요)[.?!]?$", a["text"]):   # 지우지는 않고 다시 쓰게만 함
                        drop(a["text"], "답변 말투")
                continue
            keep = []
            for l in sec["lines"]:   # '원화 약세 → 수출주 유리'가 세 군데 나오던 문제 → 처음 한 번만
                k = bc.effect_key(l["text"])
                if not k or k not in said:
                    keep.append(l)
                said.add(k)
            sec["lines"] = keep
        return [sec for sec in sections if sec["lines"]], dict(dropped), list(bad)

    def quality(res: tuple) -> int:
        """남은 문장 수 − 걸러낸 문장 수. 꼭 있어야 할 요약 3줄·질문이 비면 크게 감점."""
        got = {sec["title"]: sec for sec in res[0]}
        kept = sum(len(sec["lines"]) for sec in res[0])
        return kept - len(res[2]) - 3 * max(0, 3 - len(got.get("오늘 시장 3줄 요약", {"lines": []})["lines"])) - 3 * ("고객 질문" not in got)

    result = parse(text)
    cut_log = list(result[2])   # 걸러낸 문장 원문 — 제대로 걸렀는지 나중에 확인
    short = not any(sec["title"] == "오늘 시장 3줄 요약" and len(sec["lines"]) >= 3 for sec in result[0])
    if result[2] or short:   # 걸러낸 문장이 있거나 요약이 모자라면 이유를 알려주고 한 번 다시 씀 → 더 나은 쪽을 씀
        note = "\n".join(f"- \"{x['t']}\" → {bc.LESSONS[x['why']]}" for x in result[2][:8])
        ask = ("방금 쓴 브리핑을 검사한 결과 아래 문장이 잘못돼 삭제됐다. 바로잡아 전체를 같은 형식으로 처음부터 다시 쓴다.\n" + note
               + ("\n- '오늘 시장 3줄 요약'은 근거가 붙은 문장 정확히 3개" if short else ""))
        try:
            second = parse(groq.chat(messages + [{"role": "assistant", "content": text}, {"role": "user", "content": ask}],
                                     config.BRIEF_MODELS, max_tokens=2200, temperature=0.2, task="brief"))
            cut_log += second[2]
            if quality(second) > quality(result):
                # 첫 시도의 실수도 기록에 남겨 다음 브리핑이 배우게 함
                merged = {k: max(result[1].get(k, 0), second[1].get(k, 0)) for k in result[1] | second[1]}
                result = (second[0], merged, second[2])
        except Exception:
            pass   # 한도 초과 등 → 첫 결과 그대로
    sections, first_dropped, _ = result
    abroad = next((sec for sec in sections if sec["title"] == "간밤 해외"), None)
    head = next((sec for sec in sections if sec["title"] == "오늘 시장 3줄 요약"), None)
    if head is None and sections:
        head = {"title": "오늘 시장 3줄 요약", "lines": []}
        sections.insert(0, head)
    if head:
        top = top_story([s for s in stories if any(confirmed(a) for a in s.articles)])
        if top and not any(ids[id(top)] in l["refs"] for l in head["lines"]):   # AI가 핵심 1위를 빠뜨리면 제목 그대로 넣음
            head["lines"] = [{"text": f"지금 가장 큰 사건: {top.lead.title}", "refs": [ids[id(top)]]}] + head["lines"][:2]
        head["lines"] = bc.summary_fill(head["lines"], quotes, moves, live)
    if abroad:
        bc.add_lines(abroad["lines"], quotes)
    if not sections:
        return saved, SourceStatus(f"AI 아침 브리핑 ({groq.used('brief') or 'Gemini·Groq'})", False, 0, "형식 이상 — 이전 브리핑 유지"), False
    nd = next_trading_day(now)
    used_ids = {r for sec in sections for l in sec["lines"] + [a for x in sec.get("qa", []) for a in x["a"]] for r in l["refs"]}
    brief = {"date": now.date().isoformat(), "at": now.strftime("%H:%M"), "sections": sections, "v": BRIEF_VERSION,
             "off": not is_trading_day(now.date()), "next": nd.isoformat(), "dropped": first_dropped, "pre": not closed, "learned": learned, "bad": cut_log[:20],
             "by": groq.used("brief"), "q": bc.snapshot(quotes), "top": top_info(top_story(stories)) if top_story(stories) else None,
             "rev": saved.get("rev", 0) + 1 if fresh_today else 0,
             "src": {k: v for k, v in src.items() if k in used_ids}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(brief, ensure_ascii=False, indent=1), encoding="utf-8")
    archive_brief(path.parent / "briefs", brief)
    cut = " · ".join(f"{k} {v}문장" for k, v in first_dropped.items() if v)
    return brief, SourceStatus(f"AI 아침 브리핑 ({groq.used('brief') or 'Gemini·Groq'})", True, 1, f"{now:%H:%M} 생성" + (f" · {cut}" if cut else "")), True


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
                if "qa" in sec:
                    for x in sec["qa"]:
                        parts += [f"Q. {x['q']}", "A. " + " ".join(a["text"] for a in x["a"])]
                else:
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
