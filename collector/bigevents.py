"""큰 사건 묶기 — 같은 주체·행동이 짧은 시간에 쏟아지면 뒤따르는 소식까지 한 줄로 합침.

제목이 비슷한지는 보지 않음. ① 분쟁 주체(이란·러시아…) + 군사 행동이 제목에 함께 있는 기사가
BURST_HOURS 안에 BURST_OUTLETS곳 이상에서 나오면 그 시점을 사건의 시작으로 봄.
② 시작 뒤 SPAN_HOURS 안의 기사 중 그 주체를 말하거나, 그 지역의 파장(호르무즈·유가…)을 다룬 것을 모음.
시작 전 기사(공습설·전망)와 상장사 이름이 제목에 있는 기사(개별 종목 재료)는 따로 둠.
합친 뒤에는 보복·유가·정부 대응처럼 세부 소식으로 나눠 보여줌 (Story.big).
"""

from __future__ import annotations

import re
from collections import Counter
from dataclasses import replace
from datetime import timedelta

ACTION = re.compile(r"공습|공격|타격|폭격|침공|미사일|전쟁|교전|폭발|피격|반격|보복|포격|격추")
# 주체 → (제목에서 찾는 말, 본문에 주체가 나올 때만 인정하는 파장)
_OIL = r"중동|호르무즈|유가|원유|휘발유|최고가격제|유조선|청해부대|하늘길"
ACTORS = {
    "이란": (r"이란|테헤란|하메네이|혁명수비대|혁수대|페제시키안", _OIL),
    "러시아·우크라이나": (r"우크라|러시아|키이우|젤렌스키|푸틴", r"유가|천연가스|곡물|흑해"),
    "이스라엘": (r"이스라엘|가자|하마스|헤즈볼라|레바논", _OIL),
    "북한": (r"북한|김정은|평양|北", r"방산|NSC|안보실|한미"),
    "대만": (r"대만해협|대만", r"반도체|TSMC|해상 봉쇄"),
    "쿠바": (r"쿠바|아바나", r"카리브"),
    "베네수엘라": (r"베네수엘라|마두로", r"유가|원유"),
    "예멘": (r"예멘|후티", r"홍해|유가|해운"),
}
BURST_HOURS, BURST_OUTLETS = 1, 5
LEAD_MIN = 20        # 몰리기 직전의 첫 속보(폭발음 등)도 같은 사건으로 봄
SPAN_HOURS = 24
MIN_OUTLETS = 8      # 합친 뒤 이보다 적으면 큰 사건으로 보지 않음

LABELS = [
    ("증시·금융", re.compile(r"코스피|코스닥|증시|비트코인|환율|금리|주식|월가|기업 이익|금융시장")),
    ("정부 대응", re.compile(r"정부|산업부|(?<!中)외교부|국방부|안보실|NSC|재경|재정경제부|금융위|차관|청해부대|최고가격|교민|재외국민|체류 국민|靑|與|野|국회|대통령실|이 대통령|진보당|혁신당|권대영")),
    ("유가·물류", re.compile(r"유가|원유|에너지|브렌트|LNG|휘발유|호르무즈|유조선|해운|항구|상선|물류|하늘길|공항|석유")),
    ("보복·확전", re.compile(r"보복|반격|미사일|요르단|UAE|카타르|바레인|키프로스|방공|요격|대응 개시|대응할|대응…|미군기지|드론|사이렌|복수")),
    ("각국 반응", re.compile(r"민주당?|의회|의원|탄핵|유엔|외교부|총리|쿠바|왕세자|우방|시민단체|단체|대사관|규탄|가디언|부통령|밴스")),
]
MAIN = "공습·현지 상황"


def about(key: str, title: str) -> bool:
    """제목이 그 큰 사건(key '전쟁:이란')이나 그 파장을 말하나."""
    who, effect = ACTORS.get(key.split(":", 1)[-1], ("$^", "$^"))
    return bool(re.search(f"{who}|{effect}", title))


def label(title: str) -> str:
    return next((name for name, pat in LABELS if pat.search(title)), MAIN)


def _words(title: str) -> set[str]:
    t = re.sub(r"\[[^\]]*\]", " ", title).replace("美", "미국 ").replace("재공습", "공습 재개").replace("재공격", "공습 재개")
    return {w for w in re.findall(r"[가-힣]{2,}|[A-Za-z]{2,}", t)}


def _headline(stories: list):
    """대표 제목: 주체와 행동이 다 들어 있고, 사건 안에서 가장 많이 쓰인 말로 된 짧은 제목."""
    df = Counter(w for s in stories for w in _words(s.lead.title))

    def rank(s):
        t = s.lead.title
        ws = _words(t)
        v = sum(df[w] for w in ws) / max(len(ws), 4) + min(len(s.outlets), 6)
        v -= 6 * (label(t) != MAIN) + 4 * bool(re.search(r"[\"“”]|했다$|\?", t)) + 3 * (len(t) > 45)
        return v
    return max(stories, key=rank)


def _start(anchors: list):
    """기사가 몰리기 시작한 시각. 없으면 None. anchors: [(시각, 언론사들)] 시간순."""
    for i, (t, _) in enumerate(anchors):
        seen = set()
        for t2, outs in anchors[i:]:
            if t2 - t > timedelta(hours=BURST_HOURS):
                break
            seen |= set(outs)
        if len(seen) >= BURST_OUTLETS:
            return t
    return None


def merge_big(stories: list, matcher=None) -> list:
    rest = list(stories)
    for name, (who, effect) in ACTORS.items():
        who, effect = re.compile(who), re.compile(effect)
        anchors = sorted(((s.first_published, s.outlets) for s in rest
                          if not getattr(s, "big", None) and who.search(s.lead.title) and ACTION.search(s.lead.title)), key=lambda x: x[0])
        start = _start(anchors)
        if start is None:
            continue
        members = []
        for s in rest:
            if getattr(s, "big", None) or not start - timedelta(minutes=LEAD_MIN) <= s.first_published <= start + timedelta(hours=SPAN_HOURS):
                continue
            t = s.lead.title
            if matcher is not None and matcher.find(t):   # 개별 종목 재료는 따로
                continue
            if who.search(t) or effect.search(t) and who.search(f"{s.summary} {s.lead_text}") \
                    or re.search(r"중동", t) and effect.search("중동"):
                members.append(s)
        outlets = {o for s in members for o in s.outlets}
        if len(members) < 2 or len(outlets) < MIN_OUTLETS:
            continue
        head = _headline([s for s in members if who.search(s.lead.title) and ACTION.search(s.lead.title)])
        subs = [(label(s.lead.title), s) for s in sorted(members, key=lambda s: -len(s.outlets)) if s is not head]
        arts = sorted((a for s in members for a in s.articles), key=lambda a: (a.published, a.via == "구글", a.url))
        lead = replace(head.lead, title=re.sub(r"^\s*\[[^\]]*\]\s*", "", head.lead.title))   # 한 줄 제목에서 [속보] 뗌
        big = type(head)(articles=[lead] + [a for a in arts if a is not head.lead],
                         first_published=min(s.first_published for s in members),
                         latest_published=max(s.latest_published for s in members))
        order = [MAIN] + [n for n, _ in LABELS]
        big.big = {"key": f"전쟁:{name}", "id": f"전쟁:{name}:{start:%Y-%m-%d}",
                   "subs": [(n, [x for lab, x in subs if lab == n]) for n in order if any(lab == n for lab, _ in subs)]}
        rest = [s for s in rest if not any(s is x for x in members)] + [big]
    return rest
