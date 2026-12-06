"""PB 뷰 — 가상 고객 포트폴리오에 닿는 뉴스를 '무슨 일 / 영향 경로 / 고객 설명 한 문장 / 더 확인할 것'으로 정리.

- 고객과 보유 종목은 collector/clients.json (가상 고객, 실제 고객 정보 아님).
- 연결 규칙 (모두 규칙 계산, AI 아님):
  · 직접: 기사에 보유 종목이 직접 나옴
  · 변수: 보유 종목이 민감한 변수(금리·환율·유가·관세 등)가 제목에 나온 시장 기사
  · 업종: 보유 종목의 업종 테마 기사 (주식 관련 기사만)
- '고객 설명 한 문장'만 AI (task "pb"). 근거 기사 제목·앞부분·경로에 있는 숫자만 허용하고,
  매수·매도 권유 표현이 있으면 버리고 규칙 문장으로 대신함. 모든 문장은 원문 기사 링크와 함께만 표시.
- 결과 문장은 data/pb_cache.json에 3일 저장 → 같은 고객·같은 기사는 다시 묻지 않음.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta
from pathlib import Path

import config
import groq
from briefing import BANNED
from process import Story, is_caption, is_noise
from sources import SourceStatus

MAX_ITEMS = 8          # 고객당 최대 항목
MAX_FACTOR = 3         # 그중 변수(금리·환율…) 기사
MAX_THEME = 3          # 그중 업종 기사
CACHE_DAYS = 3

# 변수 → (제목에서 찾을 말, 경로 앞머리). 경로 뒤는 clients.json의 종목별 이유 ("금리": "예대마진…")
FACTORS: dict[str, tuple[re.Pattern, str]] = {
    "금리": (re.compile(r"기준금리|금통위|국고채|국채\s*금리|금리\s*(?:인하|인상|동결|결정)|연준|FOMC|파월"), "금리 방향"),
    "환율": (re.compile(r"환율|원·달러|원/달러|원달러|달러\s*(?:강세|약세)|원화\s*(?:강세|약세)|외환"), "원·달러 환율"),
    "유가": (re.compile(r"유가|WTI|브렌트|원유|OPEC"), "유가"),
    "전기요금": (re.compile(r"전기\s*요금|전기료"), "전기요금"),
    "관세": (re.compile(r"관세|통상\s*협상|무역\s*협상|232조"), "미국 관세"),
    "미국 반도체": (re.compile(r"엔비디아|마이크론|브로드컴|필라델피아\s*반도체|TSMC|AMD|반도체\s*지수"), "미국·대만 반도체 실적·주가"),
    "주주환원": (re.compile(r"배당|자사주|밸류업|주주환원"), "주주환원 정책"),
    "통신": (re.compile(r"통신사|통신비|요금제|5G|주파수|유심|이동통신"), "통신 정책·사고"),
    "지정학": (re.compile(r"우크라이나|러시아|중동|이스라엘|이란|북한|미사일|휴전|종전|나토|NATO"), "분쟁·안보 상황"),
}

# 직접 언급 기사의 경로: 제목 단어 → 경로 (위에서부터 먼저 맞는 것)
DIRECT_RULES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"철회|취소|무산|중단|연기|보류"), "계획 철회·지연 → 성장 계획·투자 부담 변화"),
    (re.compile(r"인수|합병|M&A|빅딜"), "인수·합병 → 사업 확장 기대와 인수 자금 부담"),
    (re.compile(r"수주|공급\s*계약|계약\s*체결|위탁\s*생산|CMO|CDMO"), "수주·공급 계약 → 앞으로의 매출"),
    (re.compile(r"실적|영업이익|매출|어닝|순이익|적자|흑자"), "실적 → 이익 전망"),
    (re.compile(r"배당|자사주|밸류업|주주환원|소각"), "주주환원 → 배당·주당 가치"),
    (re.compile(r"투자|공장|증설|설비|착공"), "설비 투자 → 생산 능력과 투자 비용"),
    (re.compile(r"임상|허가|FDA|승인|기술\s*이전|기술수출"), "임상·허가 → 신약 가치"),
    (re.compile(r"소송|제재|과징금|조사|압수수색|해킹|유출|리콜|사고|화재"), "사건·규제 → 비용·평판 위험"),
    (re.compile(r"급등|급락|상한가|하한가|특징주|신고가|신저가"), "주가 급등락 기사 → 이미 움직인 가격·단기 변동성"),
]

# 제목 규칙에 안 걸린 직접 기사: 분야별
CAT_PATH = {
    "corp": "회사 소식 → 이익 전망",
    "surge": "주가 급등락 기사 → 이미 움직인 가격·단기 변동성",
    "policy": "정부 정책·규제 → 사업 환경",
    "market": "시장 수급 기사 → 투자자 매매 흐름",
    "issue": "회사 관련 사건 → 평판·비용",
}

KIND_KO = {"direct": "직접", "factor": "변수", "theme": "업종"}

SYSTEM = """너는 증권사 PB(프라이빗 뱅커)의 보조다. 가상의 고객에게 보유 종목과 관련된 뉴스를 설명할 문장을 쓴다.
- 항목마다 정확히 한 문장, 70자 안팎, 고객에게 말하는 존댓말(~습니다/~입니다).
- 주어진 제목·기사 앞부분·영향 경로에 있는 사실만 쓴다. 숫자는 주어진 글에 있는 것만 쓴다.
- 매수·매도·비중 조절 권유, 목표가, 전망 단정은 금지. '~로 이어질 수 있습니다', '~인지 지켜보겠습니다' 수준으로.
- 고객이 이해할 수 있게 쉬운 말로. 전문용어는 풀어서.
- 출력은 '번호. 문장' 줄만. 다른 말은 쓰지 않는다."""

NUM = re.compile(r"\d+(?:[.,]\d+)*")


def load_clients(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("clients", [])


def head_article(s: Story):
    """사진 설명이 아닌 첫 기사 (대표 제목·링크용)."""
    return next((a for a in s.articles if not is_caption(a.title)), s.lead)


def _factor_path(fk: str, hs: list[dict]) -> str:
    """'금리 방향 → KB금융·신한지주 예대마진, 한국전력 부채 이자 부담'"""
    groups: dict[str, list[str]] = {}
    for h in hs:
        groups.setdefault(h["factors"][fk], []).append(h["name"])
    return FACTORS[fk][1] + " → " + ", ".join(f"{'·'.join(ns)} {why}" for why, ns in groups.items())


def _match(client: dict, stories: list[Story], ids: dict[int, str]) -> list[dict]:
    """고객 1명에 닿는 기사 목록 (규칙)."""
    found: dict[str, dict] = {}
    for s in stories:
        if is_noise(s):   # 사진 설명만 있는 사건·스포츠 등
            continue
        sid = ids[id(s)]
        codes = {st[1] for st in s.stocks}
        title = head_article(s).title
        direct = [h for h in client["holdings"] if h["code"] in codes]
        if direct:
            names = "·".join(h["name"] for h in direct)
            rule = next((path for pat, path in DIRECT_RULES if pat.search(title)), None)
            if rule is None:
                cat = next((c for c in ("corp", "surge", "policy", "issue", "market") if c in s.categories), "")
                rule = CAT_PATH.get(cat, "회사 직접 소식 → 주가")
            found[sid] = {"kind": "direct", "s": s, "holdings": direct, "factor": "",
                          "path": f"{names}: {rule}"}
            continue
        if not s.stock_related:
            continue
        # 변수: 제목에 변수 단어 + 그 변수에 민감한 보유 종목
        hit = None
        for fk, (pat, tmpl) in FACTORS.items():
            hs = [h for h in client["holdings"] if fk in h.get("factors", {})]
            if hs and pat.search(title):
                hit = (fk, hs, tmpl)
                break
        if hit:
            fk, hs, _ = hit
            found[sid] = {"kind": "factor", "s": s, "holdings": hs, "factor": fk, "path": _factor_path(fk, hs)}
            continue
        # 업종: 보유 종목의 테마 기사
        hs = [h for h in client["holdings"] if set(h.get("themes", [])) & set(s.themes)]
        if hs:
            th = next(t for t in s.themes if any(t in h.get("themes", []) for h in hs))
            found[sid] = {"kind": "theme", "s": s, "holdings": hs, "factor": "",
                          "path": f"{th} 업종 소식 → 같은 업종 투자심리·수요 전망 → {'·'.join(h['name'] for h in hs)}"}
    order = {"direct": 0, "factor": 1, "theme": 2}
    items = sorted(found.items(), key=lambda kv: (order[kv[1]["kind"]], -kv[1]["s"].score))
    out, n = [], {"factor": 0, "theme": 0}
    per_code: dict[str, int] = {}
    for sid, it in items:
        k = it["kind"]
        if k == "direct":   # 같은 종목 직접 기사는 영향 큰 순 2건까지 (같은 사건 다른 제목이 줄줄이 붙는 것 방지)
            main = it["holdings"][0]["code"]
            if per_code.get(main, 0) >= 2:
                continue
            per_code[main] = per_code.get(main, 0) + 1
        if k in n:
            cap = MAX_FACTOR if k == "factor" else MAX_THEME
            if n[k] >= cap:
                continue
            n[k] += 1
        it["id"] = sid
        out.append(it)
        if len(out) >= MAX_ITEMS:
            break
    return out


def _checks(it: dict, moves: dict, disclosures: list, calendar: list, quotes: list, now: datetime) -> list[str]:
    """'더 확인할 것' — 규칙. 최대 3개."""
    s: Story = it["s"]
    out = []
    if getattr(s, "mom_mismatch", ""):
        out.append(f"제목의 등락률과 실제 시세가 다름 ({s.mom_mismatch}) — 기사 날짜부터 확인")
    mv = [(h["name"], moves[h["code"]]) for h in it["holdings"][:3]
          if moves.get(h["code"]) and moves[h["code"]].get("pct") is not None]
    if mv:
        at = mv[0][1].get("at", "")
        txt = ", ".join(f"{n} {m['pct']:+.1f}%" for n, m in mv)
        basis = mv[0][1].get("basis") or at
        if _before(at, s.first_published):
            out.append(f"{basis} {txt} (뉴스 전 시세) — 뉴스 뒤 첫 거래일 반응 확인")
        else:
            out.append(f"{basis} {txt} — 뉴스가 이미 가격에 반영됐는지")
    codes = {h["code"] for h in it["holdings"]}
    disc = [d for d in disclosures if d.get("code") in codes]
    if disc:
        d = disc[0]
        out.append(f"관련 공시: {d['name']} {d['type']} — DART 원문으로 금액·조건 확인")
    elif it["kind"] == "direct" and "corp" in s.categories:
        out.append("기사 내용이 공시로 확정된 것인지 DART에서 확인")
    if it["factor"] == "금리":
        ev = next((e for e in calendar if "FOMC" in e.get("en", "") or "금리" in e.get("ko", "")), None)
        if ev:
            out.append(f"다음 금리 일정: {ev['at'].month}/{ev['at'].day} {ev['ko']}")
    if it["factor"] in ("환율", "관세"):
        q = next((q for q in quotes if q.name == "원/달러" and q.price), None)
        if q:
            out.append(f"원/달러 {q.price:,.1f}원 ({q.pct:+.2f}%) — 환율 수준이 고객 보유 종목 이익에 주는 방향")
    if it["factor"] == "유가":
        q = next((q for q in quotes if q.name == "WTI" and q.price), None)
        if q:
            out.append(f"WTI {q.price:,.2f}달러 ({q.pct:+.2f}%) — 연료비 부담 방향")
    if s.novelty:
        out.append(f"{s.novelty[0]}일 전에도 비슷한 재료 — 새로운 내용인지 확인")
    if len(s.outlets) == 1:
        out.append("한 곳만 보도 — 다른 매체·회사 발표로 교차 확인")
    if not out:
        out.append("원문에서 날짜·숫자 직접 확인")
    return out[:3]


def _before(at: str, first: datetime) -> bool:
    """시세 시각 '12/4 15:30'이 기사 첫 보도보다 앞인가."""
    m = re.match(r"(\d+)/(\d+) (\d+):(\d+)", at or "")
    if not m:
        return False
    mo, d, hh, mm = map(int, m.groups())
    year = first.year - (1 if mo > first.month else 0)
    return datetime(year, mo, d, hh, mm, tzinfo=first.tzinfo) < first


def _fallback(it: dict) -> str:
    names = ", ".join(h["name"] for h in it["holdings"][:3])
    if it["kind"] == "direct":
        return f"보유하신 {names} 관련 소식으로, 회사 이익 전망에 어떤 영향이 있는지 확인하고 있습니다."
    if it["kind"] == "factor":
        return f"{it['factor']} 관련 소식으로, 보유하신 {names}에 간접적으로 영향을 줄 수 있어 흐름을 지켜보겠습니다."
    return f"보유하신 {names}와 같은 업종 소식으로, 업종 분위기에 영향을 줄 수 있어 함께 보고 있습니다."


def _ok(sentence: str, source: str) -> bool:
    """권유 표현 없고, 숫자는 입력에 있는 것만, 길이 적당."""
    if not sentence or len(sentence) > 140 or BANNED.search(sentence):
        return False
    src = set(NUM.findall(source))
    return all(n in src for n in NUM.findall(sentence))


def _ask(client: dict, items: list[dict]) -> dict[int, str]:
    lines, src = [], {}
    for i, it in enumerate(items, 1):
        s = it["s"]
        lead = (s.lead_text or s.summary or "")[:220]
        names = ", ".join(h["name"] for h in it["holdings"])
        lines.append(f"{i}. 제목: {head_article(s).title}\n   기사 앞부분: {lead}\n   관련 보유 종목: {names}\n   영향 경로: {it['path']}")
        src[i] = f"{head_article(s).title} {lead} {it['path']} {names}"
    user = (f"고객 유형: {client['type']} ({client['profile']})\n\n" + "\n".join(lines)
            + f"\n\n위 {len(items)}개 항목 각각에 대해 고객에게 설명할 한 문장을 써라.")
    text = groq.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                     config.FX_MODELS, max_tokens=900, temperature=0.2, timeout=60, task="pb")
    out = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(\d+)[.)]\s*(.+)$", line)
        if m:
            n, sent = int(m.group(1)), m.group(2).strip().strip('"“”')
            if n in src and _ok(sent, src[n]):
                out[n] = sent
    return out


def build(path: Path, cache_path: Path, stories: list[Story], ids: dict[int, str], moves: dict,
          disclosures: list | None, calendar: list | None, quotes: list, now: datetime, quick: bool,
          deadline: float = float("inf")) -> tuple[list[dict], SourceStatus]:
    """반환: [{client 정보, items: [{id, kind, title, url, outlet, time, path, say, say_ai, checks, holdings}]}]"""
    clients = load_clients(path)
    if not clients:
        return [], SourceStatus("PB 고객 뷰", True, 0, "고객 설정 없음")
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    cache = {k: v for k, v in cache.items() if datetime.fromisoformat(v["at"]) > now - timedelta(days=CACHE_DAYS)}
    has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GROQ_API_KEY"))
    # AI 호출: 전체 수집이거나 Gemini 키가 있을 때만 (빠른 갱신에 Groq 한도를 쓰지 않음)
    may_ask = has_key and (not quick or bool(os.environ.get("GEMINI_API_KEY")))
    asked = n_ai = n_banned = 0
    result = []
    domestic = [s for s in stories if not s.is_world]
    for c in clients:
        items = _match(c, domestic, ids)
        todo = [it for it in items if f"{c['id']}|{it['id']}" not in cache]
        if todo and may_ask and time.time() < deadline:
            try:
                got = _ask(c, todo)
                asked += 1
                for i, it in enumerate(todo, 1):
                    if i in got:
                        cache[f"{c['id']}|{it['id']}"] = {"s": got[i], "at": now.isoformat(timespec="minutes")}
                        n_ai += 1
                    else:
                        n_banned += 1
            except Exception:
                pass
        out_items = []
        for it in items:
            s = it["s"]
            a = head_article(s)
            hit = cache.get(f"{c['id']}|{it['id']}")
            out_items.append({
                "id": it["id"], "kind": it["kind"], "title": a.title, "url": a.url,
                "outlets": s.outlets[:3], "n_out": len(s.outlets), "first": s.first_published,
                "path": it["path"], "say": hit["s"] if hit else _fallback(it), "say_ai": bool(hit),
                "checks": _checks(it, moves, disclosures or [], calendar or [], quotes, now),
                "holdings": [h["name"] for h in it["holdings"]],
            })
        result.append({**{k: c[k] for k in ("id", "name", "type", "profile")},
                       "holdings": [{**h, "move": moves.get(h["code"])} for h in c["holdings"]],
                       "items": out_items})
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(cache, ensure_ascii=False), encoding="utf-8")
    total = sum(len(r["items"]) for r in result)
    note = f"고객 {len(result)}명 · 연결 기사 {total}건 · AI 문장 새로 {n_ai}건" + (f" · 규칙 위반·누락 {n_banned}건 규칙 문장으로" if n_banned else "")
    return result, SourceStatus("PB 고객 뷰 (가상 고객)", True, total, note)


def holding_codes(path: Path) -> list[str]:
    return list(dict.fromkeys(h["code"] for c in load_clients(path) for h in c["holdings"]))
