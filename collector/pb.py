"""PB 뷰 — 가상 고객 포트폴리오에 닿는 뉴스를 '무슨 일 → 고객 종목에 +/− → 고객에게 할 말 한 줄'로 정리.

- 고객과 보유 종목은 collector/clients.json (가상 고객, 실제 고객 정보 아님).
- 연결과 방향은 모두 규칙 계산 (AI 아님):
  · 직접: 기사에 보유 종목이 직접 나옴 → 제목의 호재·악재 단어로 + / − / ±(기대와 부담 공존)
  · 변수: 금리·환율·유가·관세 등이 제목에 나온 시장 기사 → 변수가 오르는지 내리는지 × 종목 민감도 부호
  · 업종: 보유 종목의 업종 테마 기사 → 제목의 호재·악재 단어
  방향을 정할 수 없는 기사는 고객에게 할 말이 없으므로 뺌. 같은 변수·같은 방향 기사는 영향 큰 1건만.
- '할 말 한 줄'만 AI (task "pb"). 정해진 방향을 반드시 담아야 하고, 근거 기사에 있는 숫자만 허용,
  매수·매도 권유나 '지켜보겠습니다'만 있는 문장은 버리고 규칙 문장으로 대신함. 모든 문장은 원문 기사 링크와 함께만 표시.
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
from process import Story, is_caption, is_feature, is_noise
from sources import SourceStatus

MAX_ITEMS = 8          # 고객당 최대 항목
MAX_FACTOR = 3         # 그중 변수(금리·환율…) 기사
MAX_THEME = 3          # 그중 업종 기사
CACHE_DAYS = 3
CACHE_V = "v5"         # 문장 형식이 바뀌면 올림 (예전 문장 재사용 안 함)

# 변수 → (제목에서 찾을 말, 이름, 오를 때 말, 내릴 때 말, 오름 단어, 내림 단어)
FACTORS: dict[str, tuple[re.Pattern, str, str, str, re.Pattern, re.Pattern]] = {
    "금리": (re.compile(r"기준금리|금통위|국고채|국채\s*금리|금리\s*(?:인하|인상|동결|결정)|연준|FOMC|파월"), "금리",
             "금리 상승 신호", "금리 하락 신호",
             # '인하 지연·인하 기다리다'는 금리가 내려간다는 뜻이 아님
             re.compile(r"인상|상승|올려|올릴|올린|매파|긴축|급등|고금리\s*장기|인하\s*(?:지연|늦|멀어|후퇴)"),
             re.compile(r"인하(?!\s*(?:지연|늦|멀어|후퇴|기다|어려|불투명|신중|기대))|하락|내려|내릴|내린|비둘기|완화")),
    "환율": (re.compile(r"환율|원·달러|원/달러|원달러|달러\s*(?:강세|약세)|원화\s*(?:강세|약세)|외환"), "원·달러 환율",
             "환율 상승(원화 약세)", "환율 하락(원화 강세)",
             re.compile(r"상승|급등|오름|올라|원화\s*약세|달러\s*강세|돌파|고환율"), re.compile(r"하락|급락|내림|내려|원화\s*강세|달러\s*약세")),
    "유가": (re.compile(r"유가|WTI|브렌트|원유|OPEC"), "유가", "유가 상승", "유가 하락",
             re.compile(r"상승|급등|오름|올라|강세|감산|치솟"), re.compile(r"하락|급락|내림|약세|증산")),
    "전기요금": (re.compile(r"전기\s*요금|전기료"), "전기요금", "전기요금 인상", "전기요금 인하",
               re.compile(r"인상|올려|올린|오른"), re.compile(r"인하|내려|내린")),
    "관세": (re.compile(r"관세|무역확장법"), "미국 관세", "관세 강화", "관세 완화",
             re.compile(r"부과|인상|강화|확대|폭탄|위협|발동"), re.compile(r"인하|면제|유예|철회|타결|합의|완화|제외")),
    "미국 반도체": (re.compile(r"엔비디아|마이크론|브로드컴|필라델피아\s*반도체|TSMC|AMD|반도체\s*지수"), "미국·대만 반도체",
                "미국 반도체 강세", "미국 반도체 약세",
                re.compile(r"급등|상승|호실적|사상\s*최대|강세|서프라이즈|신고가"),
                re.compile(r"급락|하락|부진|우려|약세|쇼크|연기|약점|폭락|논란")),
    # 다른 회사의 배당·자사주 기사는 고객 종목과 무관 → 제도·정책 기사만
    "주주환원": (re.compile(r"밸류업|배당소득|분리과세|상법\s*개정|주주환원\s*(?:정책|제도|세제|촉진)|자사주\s*(?:의무\s*)?소각\s*(?:의무|법)"),
              "주주환원 제도", "주주환원 제도 강화", "주주환원 제도 후퇴",
              re.compile(r"확대|도입|상향|소각|증액|역대|강화|늘"), re.compile(r"축소|중단|삭감|줄")),
    "지정학": (re.compile(r"우크라|러시아|중동|이스라엘|이란|북한|미사일|나토|NATO|호르무즈"), "분쟁·안보",
            "안보 긴장 고조", "안보 긴장 완화",
            re.compile(r"긴장|공습|공격|미사일|충돌|격화|추락|경고|확전|도발|(?:휴전|종전)\S*\s*(?:종료|위반|파기|결렬|무산)"), re.compile(r"(?:휴전|종전)(?!\S*\s*(?:종료|위반|파기|결렬|무산))|평화|협상\s*타결")),
}

# 직접 기사: 제목 단어 → (무슨 일, 부호). 위에서부터 먼저 맞는 것. 부호 0 = 기대와 부담 공존(±)
DIRECT_RULES: list[tuple[re.Pattern, str, int]] = [
    (re.compile(r"철회|취소|무산|중단|보류"), "계획 철회·중단", -1),
    (re.compile(r"적자|급락|하한가|신저가|부진|쇼크|하향|감소|털썩|추락|하락세|곤두박질|폭락"), "실적·주가 부진", -1),
    (re.compile(r"소송|제재|과징금|조사|압수수색|해킹|유출|리콜|사고|화재"), "사건·규제", -1),
    (re.compile(r"인수|합병|M&A|빅딜"), "인수·합병", 0),
    (re.compile(r"증설|공장|착공|설비\s*투자|대규모\s*투자"), "설비 투자", 0),
    (re.compile(r"수주|공급\s*계약|계약\s*체결|위탁\s*생산|CMO|CDMO"), "수주·공급 계약", 1),
    (re.compile(r"흑자|최대\s*실적|사상\s*최대|서프라이즈|호실적|상향|증가|개선"), "실적 개선", 1),
    (re.compile(r"배당|자사주|밸류업|주주환원|소각"), "주주환원", 1),
    (re.compile(r"임상|허가|FDA|승인|기술\s*이전|기술수출"), "임상·허가 진전", 1),
    (re.compile(r"급등|상한가|신고가"), "주가 급등", 1),
]
# 업종 기사 방향
THEME_UP = re.compile(r"수주|호황|호조|수요\s*(?:증가|확대|급증)|급등|강세|훈풍|반등")
THEME_DOWN = re.compile(r"급락|약세|부진|감소|우려|둔화|적자|쇼크|하락|규제|악재")

SIGN = {1: "+", -1: "−", 0: "±"}
KIND_KO = {"direct": "직접", "factor": "변수", "theme": "업종"}

SYSTEM = """너는 증권사 PB(프라이빗 뱅커)의 보조다. 가상의 고객에게 보유 종목과 관련된 뉴스를 설명할 말을 쓴다.
- 항목마다 정확히 한 문장, 80자 안팎, 고객에게 말하는 존댓말(~습니다/~입니다).
- 주어진 '고객 종목 영향'의 방향(+ 유리, − 불리, ± 기대와 부담 공존)을 반드시 문장에 담는다. 방향을 바꾸지 않는다.
- '지켜보겠습니다', '확인하겠습니다'로만 끝내지 않는다. 무엇이 왜 유리·불리한지 말한다.
- 주어진 제목·기사 앞부분에 있는 사실만 쓴다. 숫자는 주어진 글에 있는 것만 쓴다.
- 매수·매도·비중 조절 권유, 목표가, 전망 단정은 금지.
- 쉬운 말로. 전문용어는 풀어서.
- 출력은 '번호. 문장' 줄만. 다른 말은 쓰지 않는다."""

NUM = re.compile(r"\d+(?:[.,]\d+)*")
DIR_WORDS = re.compile(r"유리|긍정|도움|호재|부담|불리|부정|악재|늘|줄|개선|악화|높아|낮아|커|작아|기대")
POS_W = re.compile(r"유리|긍정|도움|호재|개선|늘어|늘려|높여|커지|기대")
NEG_W = re.compile(r"불리|부정|부담|악재|악화|줄어|줄여|낮춰|위축|떨어")
WORD = re.compile(r"[가-힣A-Za-z]{2,}")
STOPW = {"투자", "전망", "시장", "주가", "관련", "기대", "우려", "증시", "실적", "업종", "소식", "신호", "보유", "고객", "분위기", "내년", "올해"}
EMPTY_END = re.compile(r"(?:지켜보|확인하|살펴보|점검하)겠습니다\.?$")


def load_clients(path: Path) -> list[dict]:
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8")).get("clients", [])


def head_article(s: Story):
    """사진 설명이 아닌 첫 기사 (대표 제목·링크용)."""
    return next((a for a in s.articles if not is_caption(a.title)), s.lead)


def factor_dir(fk: str, title: str) -> int:
    """제목에서 변수가 오르는지(+1) 내리는지(-1). 둘 다 있거나 없으면 0."""
    up, down = FACTORS[fk][4].search(title), FACTORS[fk][5].search(title)
    return 1 if up and not down else -1 if down and not up else 0


TAG = re.compile(r"\[[^\]]*\]?")   # [ET특징주] [급등주 분석] 같은 말머리 (잘린 것 포함)


def direct_dir(title: str) -> tuple[str, int] | None:
    t = TAG.sub(" ", title)
    return next(((what, sign) for pat, what, sign in DIRECT_RULES if pat.search(t)), None)


def theme_dir(title: str, theme: str) -> int:
    """업종 이름이 들어 있는 구절에서만 방향을 봄 ('반도체·선박 호조, 자동차는 감소' → 반도체 +)."""
    clause = next((c for c in re.split(r"[,…]|\.\.\.|\s-\s", TAG.sub(" ", title)) if theme in c), "")
    up, down = THEME_UP.search(clause), THEME_DOWN.search(clause)
    return 1 if up and not down else -1 if down and not up else 0


# 남의 나라 금리 (중국 국채금리 하락은 국내 은행 예대마진과 무관)
_FOREIGN_RATE = re.compile(r"中|중국|日|일본|BOJ|ECB|유럽|유로존|英|영란|인도|튀르키예|호주|브라질|러시아")
_HOME_RATE = re.compile(r"美|미국|연준|FOMC|파월|한은|한국은행|금통위|국고채")
# 사실이 아니라 주장·가정인 제목 ('호황 때 개혁해야', '반도체 빼면 적자')
_CLAIM = re.compile(r"해야|빼면|제외하면|만약|가정하면|(?:할|될|올)까")


def off_target(fk: str, title: str) -> bool:
    return bool(_CLAIM.search(title)) or fk == "금리" and bool(_FOREIGN_RATE.search(title)) and not _HOME_RATE.search(title)


def _match(client: dict, stories: list[Story], ids: dict[int, str]) -> list[dict]:
    """고객 1명에 닿는 기사 목록 (규칙). 각 항목: what(무슨 일), effects[(종목, 부호, 이유)]"""
    found: dict[str, dict] = {}
    for s in stories:
        if is_noise(s):   # 사진 설명만 있는 사건·스포츠 등
            continue
        sid = ids[id(s)]
        codes = {st[1] for st in s.stocks}
        title = s.lead.title if s.big else head_article(s).title
        direct = [h for h in client["holdings"] if h["code"] in codes]
        if direct:
            d = direct_dir(title)
            if d:
                what, sign = d
                found[sid] = {"kind": "direct", "s": s, "key": ("direct", sid), "what": what,
                              "effects": [(h, sign, what) for h in direct]}
            continue
        if not s.stock_related or is_feature(s):   # 기획·전망 기사로 변수·업종 방향을 정하지 않음
            continue
        hit = None
        for fk, spec in FACTORS.items():
            hs = [h for h in client["holdings"] if fk in h.get("factors", {})]
            if hs and spec[0].search(title) and not off_target(fk, title):
                hit = (fk, hs)
                break
        if hit:
            fk, hs = hit
            d = factor_dir(fk, title)
            if d:
                found[sid] = {"kind": "factor", "s": s, "key": ("factor", fk, d),
                              "what": FACTORS[fk][2] if d > 0 else FACTORS[fk][3],
                              "effects": [(h, d * h["factors"][fk][0], h["factors"][fk][1]) for h in hs]}
            continue
        hs = [h for h in client["holdings"] if set(h.get("themes", [])) & set(s.themes)]
        if hs:
            th = next(t for t in s.themes if any(t in h.get("themes", []) for h in hs))
            d = 0 if _CLAIM.search(title) else theme_dir(title, th)
            hs = [h for h in hs if th in h.get("themes", [])]
            if d:
                found[sid] = {"kind": "theme", "s": s, "key": ("theme", th, d),
                              "what": f"{th} 업종 {'호재' if d > 0 else '악재'}",
                              "effects": [(h, d, f"{th} 업종 분위기") for h in hs]}
    order = {"direct": 0, "factor": 1, "theme": 2}
    items = sorted(found.items(), key=lambda kv: (order[kv[1]["kind"]], -kv[1]["s"].score))
    out, n, keys = [], {"factor": 0, "theme": 0}, set()
    per_code: dict[str, int] = {}
    for sid, it in items:
        k = it["kind"]
        if it["key"] in keys:   # 같은 변수·같은 방향 (FOMC 기사 3건 등) → 영향 큰 1건만
            continue
        keys.add(it["key"])
        if k == "direct":   # 같은 종목 직접 기사는 영향 큰 순 2건까지
            main = it["effects"][0][0]["code"]
            if per_code.get(main, 0) >= 2:
                continue
            per_code[main] = per_code.get(main, 0) + 1
        if k in n:
            if n[k] >= (MAX_FACTOR if k == "factor" else MAX_THEME):
                continue
            n[k] += 1
        it["id"] = sid
        out.append(it)
        if len(out) >= MAX_ITEMS:
            break
    return out


def _effect_text(effects) -> str:
    """'KB금융·신한지주 + (예대마진), 한국전력 − (부채 이자)'"""
    groups: dict[tuple[int, str], list[str]] = {}
    for h, sign, why in effects:
        groups.setdefault((sign, why), []).append(h["name"])
    return ", ".join(f"{'·'.join(ns)} {SIGN[sign]} ({why})" for (sign, why), ns in groups.items())


def _ro(word: str) -> str:
    """'신호' → '신호로', '부진' → '부진으로' (받침 따라 조사)."""
    last = word[-1]
    if "가" <= last <= "힣":
        jong = (ord(last) - 0xAC00) % 28
        return word + ("으로" if jong and jong != 8 else "로")
    return word + "로"


def _fallback(it: dict) -> str:
    """규칙 문장: 방향을 꼭 담음."""
    eff = it["effects"]
    names = lambda sg: "·".join(h["name"] for h, x, _ in eff if x == sg)   # noqa: E731
    why = lambda sg: next(w for _, x, w in eff if x == sg)   # noqa: E731
    signs = {x for _, x, _ in eff}
    if it["kind"] == "direct":
        sg = next(iter(signs))
        if sg > 0:
            return f"보유하신 {names(1)}에 유리한 {it['what']} 소식입니다."
        if sg < 0:
            return f"보유하신 {names(-1)}에 부담이 되는 {it['what']} 소식입니다."
        return f"보유하신 {names(0)}의 {it['what']} 소식으로, 사업 확대 기대와 자금·비용 부담이 함께 있습니다."
    parts = []
    if 1 in signs:
        parts.append(f"{names(1)}에는 {why(1)} 면에서 유리하고" if -1 in signs else f"{names(1)}에는 {why(1)} 면에서 유리할 수 있습니다")
    if -1 in signs:
        parts.append(f"{names(-1)}에는 {why(-1)} 면에서 부담이 될 수 있습니다")
    return f"{_ro(it['what'])}, 보유하신 " + ", ".join(parts) + "."


def _matches_item(sentence: str, it: dict) -> bool:
    """AI가 번호를 밀려 쓴 경우 대비: ① 그 항목 제목·'무슨 일'과 단어가 하나 이상 겹치고 ② 방향이 칩과 같아야 함."""
    names = {h["name"] for h, _, _ in it["effects"]}
    words = {w for w in WORD.findall(head_article(it["s"]).title + " " + it["what"]) if w not in names and w[:2] not in STOPW}
    if not any(w[:2] in sentence for w in words):
        return False
    signs = {sg for _, sg, _ in it["effects"]}
    if signs == {1}:
        return bool(POS_W.search(sentence)) and not (NEG_W.search(sentence) and not POS_W.search(sentence))
    if signs == {-1}:
        return bool(NEG_W.search(sentence))
    return True


def _ok(sentence: str, source: str, names: list[str] | None = None) -> bool:
    """권유 표현 없음 · 방향 단어 있음 · '지켜보겠습니다'로만 끝나지 않음 · 숫자는 입력에 있는 것만 · 길이 적당."""
    if not sentence or len(sentence) > 150 or BANNED.search(sentence):
        return False
    if not DIR_WORDS.search(sentence) or EMPTY_END.search(sentence):
        return False
    if names and not any(n in sentence for n in names):   # 고객 종목과 연결 안 된 일반론
        return False
    src = set(NUM.findall(source))
    return all(n in src for n in NUM.findall(sentence))


def _ask(client: dict, items: list[dict]) -> dict[int, str]:
    lines, src, names = [], {}, {}
    for i, it in enumerate(items, 1):
        s = it["s"]
        lead = (s.lead_text or s.summary or "")[:220]
        eff = _effect_text(it["effects"])
        lines.append(f"{i}. 제목: {head_article(s).title}\n   기사 앞부분: {lead}\n   무슨 일: {it['what']}\n   고객 종목 영향: {eff}")
        src[i] = f"{head_article(s).title} {lead} {eff}"
        names[i] = [h["name"] for h, _, _ in it["effects"]]
    user = (f"고객 유형: {client['type']} ({client['profile']})\n\n" + "\n".join(lines)
            + f"\n\n위 {len(items)}개 항목 각각에 대해 고객에게 할 말 한 문장을 써라.")
    text = groq.chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": user}],
                     config.FX_MODELS, max_tokens=900, temperature=0.2, timeout=60, task="pb")
    out = {}
    for line in text.splitlines():
        m = re.match(r"^\s*(\d+)[.)]\s*(.+)$", line)
        if m:
            n, sent = int(m.group(1)), m.group(2).strip().strip('"“”')
            if n in src and _ok(sent, src[n], names[n]) and _matches_item(sent, items[n - 1]):
                out[n] = sent
    return out


def build(path: Path, cache_path: Path, stories: list[Story], ids: dict[int, str], moves: dict,
          disclosures: list | None, calendar: list | None, quotes: list, now: datetime, quick: bool,
          deadline: float = float("inf")) -> tuple[list[dict], SourceStatus]:
    """반환: [{client 정보, items: [{id, kind, title, url, outlets, first, what, effects, say, say_ai}]}]"""
    clients = load_clients(path)
    if not clients:
        return [], SourceStatus("PB 고객 뷰", True, 0, "고객 설정 없음")
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    cache = {k: v for k, v in cache.items()
             if k.startswith(CACHE_V + "|") and datetime.fromisoformat(v["at"]) > now - timedelta(days=CACHE_DAYS)}
    has_key = bool(os.environ.get("GEMINI_API_KEY") or os.environ.get("GROQ_API_KEY"))
    # AI 호출: 전체 수집이거나 Gemini 키가 있을 때만 (빠른 갱신에 Groq 한도를 쓰지 않음)
    may_ask = has_key and (not quick or bool(os.environ.get("GEMINI_API_KEY")))
    n_ai = n_banned = 0
    result = []
    domestic = [s for s in stories if not s.is_world]
    for c in clients:
        items = _match(c, domestic, ids)
        ck = lambda it: f"{CACHE_V}|{c['id']}|{it['id']}"   # noqa: E731
        todo = [it for it in items if ck(it) not in cache]
        if todo and may_ask and time.time() < deadline:
            try:
                got = _ask(c, todo)
                for i, it in enumerate(todo, 1):
                    if i in got:
                        cache[ck(it)] = {"s": got[i], "at": now.isoformat(timespec="minutes")}
                        n_ai += 1
                    else:
                        n_banned += 1
            except Exception:
                pass
        out_items = []
        for it in items:
            s = it["s"]
            a = head_article(s)
            hit = cache.get(ck(it))
            out_items.append({
                "id": it["id"], "kind": it["kind"], "title": a.title, "url": a.url,
                "outlets": s.outlets[:3], "n_out": len(s.outlets), "first": s.first_published,
                "what": it["what"],
                "effects": [{"name": h["name"], "sign": sg, "why": why} for h, sg, why in it["effects"]],
                "say": hit["s"] if hit else _fallback(it), "say_ai": bool(hit),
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
