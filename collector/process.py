"""수집한 기사 정리: 시장 관련 필터 → 같은 사건 묶기 → 첫 보도 시각 → 태그 → 중요도."""

from __future__ import annotations

import json
import math
import re
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

import config
from bigevents import merge_big
from brief_check import RETRO
import keywords as kw
from pubdate import confirmed
from sources import KST, Article

# 같은 사건 판정: 제목 글자쌍(bigram)이 MIN_SHARED개 이상 겹치고, 짧은 쪽 제목의 MIN_OVERLAP 이상이 겹치면 같은 사건.
# (2026-11-22 실측: 같은 사건은 7개 이상·30~64% 겹침, 다른 사건은 3개 이하)
MIN_SHARED = 6
MIN_OVERLAP = 0.35
STRONG_SHARED, STRONG_OVERLAP = 8, 0.8   # 거의 같은 제목이면 주어가 달라도 같은 사건 (0.6은 수출의 탑 수상 기사끼리 묶임)
# 며칠 전 사건과 같은지(= 'N일 전 재료') 판정은 훨씬 엄격하게. 매일 비슷한 문구로 나오는 기사
# (환율 기준가, 마감, 사이드카, 기름값 N주째 등)가 예전 사건으로 잘못 이어지는 것 방지.
HISTORY_MIN_SHARED = 10
HISTORY_MIN_OVERLAP = 0.8
HISTORY_DAYS = 14        # 첫 보도 기록 보관 기간
OLD_NEWS_DAYS = 2        # 이 이상 지난 재료는 '오래된 재료'로 표시
BIG_WIDE = 15             # 큰 사건 중 이만큼 많은 언론사가 다뤄야 '시장 전체' 가산 (가자지구 공격 7곳은 제외)
BIG_ISSUE_OUTLETS = 5    # 시장 키워드가 없어도 이만큼 많은 언론사가 다루면 주식 관련으로 봄


@dataclass
class Story:
    """같은 사건을 다룬 기사 묶음."""
    articles: list[Article]
    first_published: datetime
    latest_published: datetime
    categories: list[str] = field(default_factory=list)  # keywords.CATEGORIES 키
    themes: list[str] = field(default_factory=list)
    score: float = 0.0                                    # 시장 영향 점수 (기본 정렬·★)
    buzz: float = 0.0                                     # 보도량 점수 (매체 수·최신)
    stock_related: bool = False  # 주식 관련 판별 결과
    unclassified: bool = False   # AI가 아직 판별 못 함 → 주식 목록에 넣지 않고 '미분류'에 둠
    stocks: list[tuple[str, str, str]] = field(default_factory=list)  # (종목명, 종목코드, 업종)
    ai: dict | None = None       # AI 판별 결과 {"rel", "imp", "wcat", "mom"}
    related_stocks: list[tuple[str, str]] = field(default_factory=list)  # 관련 종목 후보 (themestocks.py)
    novelty: tuple | None = None                          # (며칠 전, 비슷한 예전 제목) — novelty.py
    momentum: float = 0.0                                 # 단기 모멘텀 점수 (momentum.py)
    mom_reasons: list[str] = field(default_factory=list)  # 모멘텀 근거
    mom_flags: list[str] = field(default_factory=list)    # 뽑힐 때의 조건 (복기 학습용)
    world_cats: list[str] = field(default_factory=list)  # 해외 뉴스 분류
    world_score: float = 0.0
    score_parts: dict = field(default_factory=dict)       # 영향순 점수 내역 (화면 패널에 표시)
    big: dict | None = None                               # 큰 사건: {"key", "id", "subs": [(세부 이름, [Story])]} — bigevents.py

    @property
    def is_world(self) -> bool:
        """해외 소스 기사가 절반 이상이면 해외 뉴스."""
        return sum(a.world for a in self.articles) * 2 >= len(self.articles)
    days_old: int = 0   # 첫 보도 후 지난 일수 (실행 기록 기준)

    @property
    def lead(self) -> Article:
        return self.articles[0]  # 가장 먼저 나온 기사

    @property
    def outlets(self) -> list[str]:
        return list(dict.fromkeys(a.outlet for a in self.articles))

    @property
    def summary(self) -> str:
        return next((a.summary for a in self.articles if a.summary), "")

    @property
    def lead_text(self) -> str:
        """가장 긴 리드 (구글 기사는 리드가 없어서 같은 사건의 RSS 기사에서 가져옴)."""
        return max((a.lead for a in self.articles), key=len, default="")


# ---------------------------------------------------------------------------
# 제목 유사도
# ---------------------------------------------------------------------------
EN_STOPWORDS = {"the", "and", "for", "with", "from", "that", "this", "after", "over", "into", "says", "will", "its", "are"}


# 비교할 때 떼는 말: [속보]·[美 이란공격 재개]·【】·(종합)·(2보)·(종합1보)·(상보)·'속보:'
HEAD = re.compile(r"\[[^\]]*\]|【[^】]*】|\((?:종합\d*보?|\d+보|상보|속보|영상|사진)[^)]*\)|^\s*(?:속보|단독|종합)\s*[:：|]")


def bigrams(title: str) -> frozenset[str]:
    """제목 비교 단위. 한글 제목은 글자쌍, 영어 제목은 단어 (영어 글자쌍은 흔한 조합이 많아 오판이 잦음)."""
    t = HEAD.sub("", title)                              # [특징주] 같은 말머리 제거
    t = re.sub(r"\s*[｜|]\s*[^｜|]*$", "", t)            # '｜Global Money Club' 같은 연재·매체 꼬리 제거
    if len(re.findall(r"[가-힣]", t)) < 3:
        words = re.findall(r"[a-z0-9]{3,}", t.lower())
        return frozenset(w for w in words if w not in EN_STOPWORDS)
    t = re.sub(r"[^0-9A-Za-z가-힣]", "", t).lower()
    return frozenset(t[i:i + 2] for i in range(len(t) - 1))


_PARTICLE = re.compile(r"(?:으로|에서|까지|부터|[은는이가을를의에도서와과측])$")


_GENERIC_SUBJ = {"매체", "외신", "정부", "당국", "국내", "업계", "증권가", "전문가", "시장", "속보", "단독", "종합", "오늘",
                 "내일", "올해", "지난해", "현지", "외국인", "개인", "기관", "투자자", "이번", "결국", "사실상", "ai", "전국",
                 "한국", "미국", "중국", "일본", "글로벌", "세계", "국제", "최대", "최초", "역대", "사상"}


def subject(title: str) -> str:
    """제목 맨 앞 주어(회사·기관명 등). '11번가서 …' → '11번', '개인정보위, …' → '개인정보위'. 한글 제목만."""
    t = re.sub(r"\([^)]*\)", " ", HEAD.sub(" ", title))
    t = re.sub(r"^[\s\"'“”‘’<《「]*(?:(?:美|中|日|韓|北|英|獨|佛|EU)\s*)?", "", t)
    m = re.match(r"[0-9A-Za-z가-힣·&]+", t)
    if not m or len(re.findall(r"[가-힣]", title)) < 3:
        return ""
    w = _PARTICLE.sub("", m.group(0)).lower()
    if len(w) < 2 or w in _GENERIC_SUBJ or re.fullmatch(r"[0-9]+[년월일명개억만원조달러불배%]*", w):
        return ""
    return w


def _subject_ok(subj: str, text: str) -> bool:
    """'엔비디아·오픈ai' 처럼 여러 개면 하나만 있어도 됨."""
    return any(p and p in text for p in re.split(r"[·&]", subj))


def _norm(title: str) -> str:
    return re.sub(r"[^0-9A-Za-z가-힣]", "", title).lower()


class SimilarIndex:
    """bigram 역색인으로 비슷한 제목을 빠르게 찾음. 각 제목은 그룹 번호(key)에 속함."""

    def __init__(self):
        self.grams: list[frozenset[str]] = []
        self.keys: list[int] = []
        self.index: dict[str, list[int]] = defaultdict(list)

    def add(self, grams: frozenset[str], key: int | None = None) -> int:
        idx = len(self.grams)
        self.grams.append(grams)
        self.keys.append(idx if key is None else key)
        for g in grams:
            self.index[g].append(idx)
        return self.keys[idx]

    def best_match(self, grams: frozenset[str], min_shared: int = MIN_SHARED,
                   min_overlap: float = MIN_OVERLAP, accept=None) -> int | None:
        """가장 비슷한 제목이 속한 그룹 번호. 없으면 None. accept(그룹 번호)가 False면 그 그룹은 건너뜀."""
        if len(grams) < min_shared:
            return None
        shared: dict[int, int] = defaultdict(int)
        for g in grams:
            for idx in self.index.get(g, ()):
                shared[idx] += 1
        best, best_rank = None, (min_overlap, 0)
        for idx, n in sorted(shared.items()):   # 순서를 고정: 동점일 때 실행마다 다른 묶음에 들어가 매체 수가 바뀌던 문제
            rank = (n / min(len(grams), len(self.grams[idx])), n)
            if n >= min_shared and rank > best_rank and (accept is None or accept(self.keys[idx])):
                best, best_rank = self.keys[idx], rank
        return best


# ---------------------------------------------------------------------------
# 단계별 처리
# ---------------------------------------------------------------------------
PHOTO = re.compile(r"^\s*[\[【(](?:포토|사진|화보|영상|포토뉴스|카드뉴스|그래픽)[^\]】)]*[\]】)]")
# 사진 설명이 제목으로 들어온 경우: '출처=아산시', '(사진=페르소나AI)', '사진제공', '자료=' 또는 긴 서술문('~했다.')
CAPTION = re.compile(r"출처\s*=|사진\s*=|\(사진|사진\s*제공|자료\s*=|제공\s*=|\[사진")


def is_caption(title: str) -> bool:
    t = title.strip()
    # 제목은 마침표로 끝나지 않음 → 40자 넘는 '~다.' 서술문은 사진 설명으로 봄
    if t.startswith(("(보도설명)", "(설명)", "[보도설명]", "(해명)")):   # 정부 해명자료는 서술문이어도 뉴스
        return False
    return bool(CAPTION.search(t)) or (len(t) >= 40 and t.endswith("다."))
NOISE = re.compile(
    r"^\s*[\[【](?:부고|인사|부음|게시판|오늘의 ?운세|운세|날씨|내주날씨|주말날씨|오늘 날씨|알림|사고|정정|바로잡습니다)[\]】]"
    r"|V리그|K리그|KBO|KBL|KOVO|프로야구|프로농구|프로배구|\d+연승|\d+연패|진땀승|완승|역전승|홈런|LPGA|PGA투어|EPL|챔피언스리그"
    r"|호우(?:주의보|경보|특보)|강풍(?:주의보|경보)|풍랑(?:주의보|경보)|대설(?:주의보|경보)|건조(?:주의보|경보)|빙판길|눈비 가능성")


# 상장사·업종에 영향이 있다는 말 → 아래 세 가지 잡음이어도 남김
IMPACT = re.compile(r"주가|관련주|수혜|특징주|테마주|실적|매출|영업이익|상장|공시|급등|급락|상한가|하한가|증시|코스피|코스닥|과징금|보험|산업|업계|업종|"
                    r"공장|배터리|ESS|데이터센터|반도체|항공기|여객기|유조선|조선소|제철|제강|원전|발전소|리콜|중대재해|물류센터|전기차|건설|해킹|개인정보|파업|의약품|백신|중계권|스폰서")
SPORT = re.compile(r"프로배구|프로농구|프로야구|프로축구|여자농구|여자배구|V-?리그|K리그|KBO|KBL|WKBL|KOVO|NBA|MLB|LPGA|올스타전|현장리뷰|정규리그|경기 최다 득점")
SHOW = re.compile(r"열애|비공개 결혼|파혼|이혼설|예능|시청률|박스오피스|컴백|팬미팅|배우 [가-힣]{2,3}|개그맨|아이돌|걸그룹|보이그룹|방송 복귀|안방극장")
INCIDENT = re.compile(r"숨져|숨진|사상사고|선로(?:에| )|추락해|중상|음주운전|칼부림|흉기|살인(?!적)|성폭행|절도|실종|교통사고|추돌|차량 전복|인명피해|서 화재|서 불(?:[…\s]|$)|"
                      r"온수관 파열|정전 (?:잇따|사고|피해)|폭설 피해|강풍에 피해|"
                      r"\d0대[^,]*(?:실형|징역|집행유예|벌금|구속|입건|체포|검거|송치|붙잡)|(?:실형|징역|집행유예|입건|체포|검거|붙잡)[^,]*\d0대|"   # 개인 범죄
                      r"(?:강원|충북|충남|대전|세종|전북|전남|광주|대구|경북|경남|부산|울산|제주|인천|호남|영남)[^,…]{0,8}(?:소비자\s*)?물가")   # 지역 물가
WAR = re.compile(r"이란|이스라엘|공습|미사일|러시아|우크라|북한|전쟁|테러")


def is_offtopic(s: "Story") -> bool:
    """스포츠·연예·지역 사건사고. 상장사·업종에 영향이 있다는 말이 제목에 있으면 아님.
    스포츠는 구단 이름이 상장사인 경우가 많아(한국전력·삼성생명) 종목이 잡혀도 뺌 — 제목에 리그 이름이 없으면 본문 첫머리로 확인."""
    titles = " ".join(a.title for a in s.articles[:5])
    if IMPACT.search(titles):
        return False
    if SPORT.search(s.lead.title) or SPORT.search(f"{s.summary[:200]} {s.lead_text[:200]}"):
        return True
    if s.stocks:
        return False
    return bool(SHOW.search(s.lead.title)) or (not WAR.search(titles) and bool(INCIDENT.search(s.lead.title)))


def is_noise(s: "Story") -> bool:
    """스포츠·연예·사건사고·날씨·부고·사진만 있는 사건 → 주식 관련에서 뺌."""
    if is_offtopic(s):
        return True
    titles = [a.title for a in s.articles[:5]]
    if all(PHOTO.search(t) for t in titles):
        return not s.stocks
    if all(is_caption(t) for t in titles):   # 사진 설명만 있는 사건은 종목이 있어도 뺌
        return True
    return bool(NOISE.search(s.lead.title)) and not s.stocks


def is_ai_written(a: Article) -> bool:
    """AI·로봇 자동 작성 기사 여부 (config.AI_ARTICLE_MARKERS)."""
    text = f"{a.title} {a.summary} {a.author}"
    return any(m in text for m in config.AI_ARTICLE_MARKERS)


def group_stories(articles: list[Article]) -> list[Story]:
    # 같은 URL(네이버·RSS 양쪽에서 받은 기사) 제거
    unique = {a.url: a for a in sorted(articles, key=lambda a: (a.published, a.url), reverse=True)}
    # 오래된 것부터 → 묶음 대표 = 첫 보도. 같은 시각이면 언론사 직접 링크 → 주소 순으로 정해
    # 실행할 때마다 대표 기사(= 사건 id)가 바뀌지 않게 함 (AI 판별·요약 저장, 읽음·NEW 표시가 이 id 기준)
    ordered = sorted(unique.values(), key=lambda a: (a.published, a.via == "구글", a.url))

    index = SimilarIndex()
    groups: list[list[Article]] = []
    texts: list[str] = []   # 그룹별 제목 전체 (주어 확인용)
    for a in ordered:
        grams = bigrams(a.title)
        subj = subject(a.title)
        # 주어가 다른 사건(예: '한전 개인정보 유출' vs '11번가 개인정보 유출')이 글자만 많이 겹쳐 묶이는 것 방지:
        # 이 기사 제목의 주어가 그 묶음의 제목들 어디에도 없으면 같은 사건으로 보지 않음
        match = index.best_match(grams, STRONG_SHARED, STRONG_OVERLAP)   # 거의 같은 제목은 주어 확인 없이
        if match is None:
            match = index.best_match(grams, accept=(lambda g: _subject_ok(subj, texts[g])) if subj else None)
        if match is None:
            match = len(groups)
            groups.append([])
            texts.append("")
        groups[match].append(a)
        texts[match] += " " + _norm(a.title)
        index.add(grams, key=match)  # 묶음 안 모든 제목과 비교되도록 전부 등록

    out = []
    for g in groups:
        first, last = g[0].published, g[-1].published
        # [포토]·[영상] 기사가 먼저 나왔으면 첫 일반 기사를 대표로 (대표 제목이 사진 설명이 되지 않게)
        body = [a for a in g if not PHOTO.search(a.title) and not is_caption(a.title)]
        if body and body[0] is not g[0]:
            g = [body[0]] + [a for a in g if a is not body[0]]
        out.append(Story(articles=g, first_published=first, latest_published=last))
    return out


# 2차 묶기: 제목 표현이 달라도 '같은 대상 + 같은 종류의 일'이면 같은 사건
# 예) '삼성전자, 모덱서스 인수 막바지' · '삼성전자 10조원 빅딜 눈앞' → (삼성전자, 인수·합병)
#     '비트코인 급락' · '비트코인 5만달러선 위태…2년여 만에 최저' → (비트코인, 하락)
EVENT_KINDS = [
    ("철회", re.compile(r"철회|취소|무산|백지화|중단|보류")),
    ("인수", re.compile(r"인수|합병|M&A|빅딜|매각")),
    ("계약", re.compile(r"수주|공급\s*계약|계약\s*체결")),
    ("실적", re.compile(r"실적|영업이익|어닝|분기\s*매출")),
    ("투자", re.compile(r"투자|공장|증설|착공")),
    ("하락", re.compile(r"급락|폭락|하락|약세|추락|최저|붕괴|무너|위태")),
    ("상승", re.compile(r"급등|폭등|상승|강세|최고치|돌파|랠리")),
    ("관세", re.compile(r"관세")),
    ("금리 결정", re.compile(r"금리\s*(?:인상|인하|동결)|매파|비둘기파")),
]
# 종목이 아닌 묶기 대상 (제목에 있을 때)
EVENT_ENTITIES = re.compile(r"비트코인|이더리움|코스피|코스닥|원·달러|환율|국제유가|유가|금값|엔비디아|테슬라|나스닥|국채금리|10년물|연준|한은|금통위|트럼프")
_SAME_ENT = {"국제유가": "유가", "10년물": "국채금리", "금통위": "한은"}
# 매일 오르내리는 시세는 같은 날 기사끼리만 묶음 ('15일 5010 마감'과 1/2 기사가 한 사건이 되던 문제)
_DAILY = {"코스피", "코스닥", "원·달러", "환율", "유가", "금값", "나스닥", "국채금리", "비트코인", "이더리움"}
_RECALL = re.compile(r"지난해|작년|악몽|되풀이|재현|당시|했던|연대기|역사")
# 전망·경고·회고 제목은 오늘 오르내린 일이 아님 ('엔비디아 65% 폭락 경고' ↔ '44% 폭락한 엔비디아, 올해 전망'이 합쳐지던 문제)
_NOT_NOW = re.compile(r"전망|경고|시나리오|예상|낙관론|비관론|뇌관|올해|내년|지난해|작년|악몽|스캔들")
MERGE_HOURS = 20


# 미국의 대중 수출통제는 제목마다 주어가 달라(美·미 상무부·트럼프) 따로 묶음. 중국의 보복·반발과 주가 기사는 다른 일
_EXPORT = re.compile(r"(?:美|미국|미\s|트럼프).*(?:중국|대중|對中|中).*수출\s*(?:통제|규제)|(?:美|미국|미\s).*(?:AI\s*칩|반도체).*수출\s*(?:통제|규제)")
_EXPORT_NOT = re.compile(r"보복|맞대응|반발|맞서|급등|급락|강세|약세|관련주|수혜|여파|우려|영향")
_SOON = re.compile(r"임박|예정|앞두고|초읽기|눈앞")
_DONE = re.compile(r"발효|시행|통과|발표|확정|서명|타결")


def _event_key(s: Story, matcher) -> tuple | None:
    title = s.lead.title
    ent = None
    if matcher is not None:
        found = matcher.find(title)
        if found:
            ent = found[0][1]
    if ent is None and _EXPORT.search(title) and not _EXPORT_NOT.search(title):
        return ("미국", "대중 수출통제")
    if ent is None:
        m = EVENT_ENTITIES.search(title)
        ent = _SAME_ENT.get(m.group(0), m.group(0)) if m else None
    if ent is None:
        return None
    # 트럼프는 거의 모든 기사에 나오므로 제목에 일의 종류까지 있어야 묶음
    for text in (title,) if ent == "트럼프" else (title, (s.summary or "")[:120]):
        kind = next((k for k, pat in EVENT_KINDS if pat.search(text)), None)
        if kind:
            if kind in ("하락", "상승") and _NOT_NOW.search(title):
                return None
            if ent in _DAILY:
                return None if _RECALL.search(title) else (ent, kind, s.is_world, s.first_published.date())
            return (ent, kind, s.is_world)
    return None


def merge_events(stories: list[Story], matcher=None) -> list[Story]:
    """같은 (대상, 일의 종류)이고 첫 보도가 MERGE_HOURS 안이면 한 사건으로 합침. 대표 기사 = 가장 먼저 나온 일반 기사."""
    out: list[Story] = []
    seen: dict[tuple, list[Story]] = {}
    for s in sorted(stories, key=lambda s: s.first_published):
        key = _event_key(s, matcher)
        tgt = None
        if key:
            tgt = next((t for t in seen.get(key, [])
                        if abs((s.first_published - t.first_published).total_seconds()) <= MERGE_HOURS * 3600), None)
        if tgt is None:
            out.append(s)
            if key:
                seen.setdefault(key, []).append(s)
            continue
        _absorb(tgt, s)
    return out


def _absorb(tgt: Story, s: Story) -> None:
    """s의 기사를 tgt에 합침 (매체 수는 articles에서 계산되므로 함께 합쳐짐)."""
    arts = sorted(tgt.articles + s.articles, key=lambda a: (a.published, a.via == "구글", a.url))
    body = [a for a in arts if not PHOTO.search(a.title) and not is_caption(a.title)]
    if body and _SOON.search(body[0].title):   # '임박'으로 시작한 일이 '발효'되면 발효 기사를 대표로
        body.sort(key=lambda a: not (_DONE.search(a.title) and not _SOON.search(a.title)))
    if body and body[0] is not arts[0]:
        arts = [body[0]] + [a for a in arts if a is not body[0]]
    tgt.articles = arts
    tgt.first_published = min(tgt.first_published, s.first_published)
    tgt.latest_published = max(tgt.latest_published, s.latest_published)


# 3차 묶기: 표현이 달라도 드문 단어가 여럿 겹치면 같은 사건
# 예) '진짜 사람 같은 테슬라 로봇…드리블에 슛까지' · '원격조종 없이 드리블에 슛까지…테슬라 로봇 충격 영상'
# 흔한 단어(이란·공습)는 가볍게, 드문 단어(드리블)는 무겁게 셈. 기준은 2027-01-02 기사 1,418건으로 정함:
# 더 낮추면 '對中 무역 흑자' ↔ '日 무역 적자', '집값 전망'끼리 묶임
_TOKEN = re.compile(r"[가-힣]+|[A-Za-z][A-Za-z0-9]+|\d[\d.,]*[가-힣%]*")
_HANJA = {"美": "미국", "英": "영국", "中": "중국", "日": "일본", "韓": "한국", "北": "북한"}
_SYN = {"미": "미국", "재공습": "공습", "재공격": "공습", "공격": "공습", "타격": "공습"}
_COMMON = {"속보", "종합", "새해", "올해", "지난해", "작년", "내년", "오늘", "첫날", "위해", "대한", "관련", "가능성", "미국",
           "트럼프", "정부", "한국", "국내", "이번", "이후", "다시"}
_JOSA = re.compile(r"(?:으로|에서|까지|부터|에게|이라|라고|[은는이가을를의에도서와과로만])$")


def _tokens(title: str) -> set[str]:
    t = re.sub(r"[美英中日韓北]", lambda m: _HANJA[m[0]] + " ", HEAD.sub(" ", title))
    out = set()
    for w in _TOKEN.findall(t):
        w = w.lower()
        w = _JOSA.sub("", w) if len(w) >= 3 else w
        w = _SYN.get(w, w)
        if len(w) >= 2:
            out.add(w)
    return out - _COMMON


def merge_rare(stories: list[Story], matcher=None) -> list[Story]:
    titles = [_tokens(a.title) for s in stories for a in s.articles]
    n = max(len(titles), 2)
    df: dict[str, int] = defaultdict(int)
    for ws in titles:
        for w in ws:
            df[w] += 1
    idf = {w: math.log(n / c) / math.log(n) for w, c in df.items()}   # 한 번만 나온 단어 = 1
    frequent = {w for w, c in df.items() if c > max(5, 0.03 * n)}

    def weight(ws) -> float:
        return sum(idf.get(w, 0.0) for w in ws)

    out: list[Story] = []
    info: list[tuple[list[set[str]], set[str]]] = []   # 사건별 (합쳐진 대표 제목들의 단어, 종목코드)
    for s in sorted(stories, key=lambda s: s.first_published):
        ws = _tokens(s.lead.title)
        codes = {f[1] for f in matcher.find(s.lead.title)} if matcher else set()
        best, best_r = None, 0.0
        for i, t in enumerate(out):
            if abs((s.first_published - t.first_published).total_seconds()) > MERGE_HOURS * 3600:
                continue
            if codes and info[i][1] and not codes & info[i][1]:   # 서로 다른 상장사 얘기
                continue
            for other in info[i][0]:
                shared = ws & other
                if len(shared - frequent) < 3:
                    continue
                w = weight(shared)
                r = w / max(min(weight(ws), weight(other)), 0.01)
                if (r >= 0.40 and w >= 1.9 or r >= 0.35 and w >= 2.2) and r > best_r:
                    best, best_r = i, r
        if best is None:
            out.append(s)
            info.append(([ws], codes))
        else:
            _absorb(out[best], s)
            info[best][0].append(ws)
            info[best][1].update(codes)
    return out


def apply_history(stories: list[Story], path: Path, now: datetime) -> None:
    """이전 실행에서 본 사건이면 그때의 첫 보도 시각을 사용하고, 기록을 갱신."""
    records = json.loads(path.read_text(encoding="utf-8")) if path.exists() else []
    cutoff = now - timedelta(days=HISTORY_DAYS)
    records = [r for r in records if datetime.fromisoformat(r["first"]) >= cutoff]

    index = SimilarIndex()
    for r in records:
        index.add(bigrams(r["title"]))

    for s in stories:
        match = index.best_match(bigrams(s.lead.title), HISTORY_MIN_SHARED, HISTORY_MIN_OVERLAP)
        if match is not None:
            earlier = datetime.fromisoformat(records[match]["first"])
            if earlier < s.first_published:
                s.first_published = earlier
        else:
            records.append({"title": s.lead.title, "first": s.first_published.isoformat()})
            index.add(bigrams(s.lead.title))
        s.days_old = (now.date() - s.first_published.date()).days

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(records, ensure_ascii=False, indent=0), encoding="utf-8")


# 시장 전체를 흔드는 일: 기준금리·국채금리·관세 (전쟁은 bigevents가 큰 사건으로 묶음)
MACRO = re.compile(r"(?:연준|FOMC|한은|금통위|기준금리|국채|10년물)[^,]{0,25}(?:인상|인하|동결|급등|급락|최고|최저|쇼크)|"
                   r"(?:美|미국|트럼프|상호|보편|품목|中|중국|EU)[^,]{0,25}관세|관세[^,]{0,15}(?:부과|발효|인상|폭탄|유예|협상)")
# 많이 보도돼도 증시에는 작은 일: 개인정보 유출·해킹 사과, 생활 이슈. 주가·제재 얘기가 있으면 예외
MINOR = re.compile(r"개인정보|정보\s*유출|해킹")
_MINOR_OK = re.compile(r"주가|급락|하한가|과징금|영업정지|보안주|관련주|수혜")


# 기획·전망·칼럼: 새로 일어난 일이 아니라 해설 → 여러 곳이 다루지 않았으면 핵심에서 내림
_TAG = re.compile(r"[\[【<〈]([^\]】>〉]{2,30})[\]】>〉]")
_NEWS_TAG = re.compile(r"업데이트|임상|수주|실적|속보|단독|종합|상보|\d보|특징주|공시|영상|사진|포토|그래픽|마감|개장|오전|美|이란|외신|인사|부고")
_FEATURE = re.compile(
    r"[①-⑳]|프리뷰|신년사|신년\s*(?:인터뷰|기획|대담)|(?:다를까|줄까|올까|갈까|할까|될까|클까|불붙나|이어지나|흔들리나|오나|되나|뜨나|왜|뭐길래|누구길래)\s*[?…]?\s*$|"
    r"이유(?:는|가)?\s*\??\s*$|(?:까|열어|들여다|살펴|따져)보니|눈여겨|필승|알았더라면|이것\s*$|관전\s*포인트|성적표|주도주가?\s*보인다|기대됩니다|시나리오|고점론|"
    r"기대감\s*↑|과제\s*$|관건[\"”']?\s*$|\d+대\s*(?:뇌관|변수|과제|뉴스)|10가지|치열\s*$|총집결|격돌|출격|냉담|과연\s*[?…]|시대\s*(?:온다|열리나|끝나나)|묻지마\s*투자|청구서|만만찮|새해(?:에도)?[^,]{0,20}(?:변수|기대|증시)")
_FACT = re.compile(r"발효|발표|체결|수주|공개|인상|인하|흑자|적자|승인|허가|제재|부과|시행|합의|계약|착공|돌파|중단|공시|선포|인수|합병|파업|리콜|동결|상장\s*폐지|사상\s*최[대고저]")
FEATURE_MAX = 5   # 이만큼 여러 곳이 다루면 기획 기사로 보지 않음


def is_feature(s: Story) -> bool:
    if s.big or len(s.outlets) >= FEATURE_MAX and "신년사" not in s.lead.title:
        return False
    title = s.lead.title
    return bool(_FEATURE.search(title)) or any(not _NEWS_TAG.search(t) for t in _TAG.findall(title))


def is_minor(s: Story, reach: float) -> bool:
    """reach: 시장 범위 + 종목 크기 점수."""
    title = s.lead.title
    if MINOR.search(title):
        return not _MINOR_OK.search(title)
    return reach < 1.0


def tag_and_score(s: Story, now: datetime, matcher=None) -> None:
    text = " ".join(f"{a.title} {a.summary}" for a in s.articles[:5])
    if matcher:
        s.stocks = matcher.find(" ".join(a.title for a in s.articles[:5]))[:6]
    s.categories = [key for key, (_, words) in kw.CATEGORIES.items() if kw.find(text, words)] or ["issue"]
    s.themes = [name for name, words in kw.THEMES.items() if kw.find(text, words)]

    # 주식 관련 판별: 시장 검색어로 찾음 / 테마 키워드 / 시장 분야 키워드 / 언론사 다수가 다룬 큰 이슈
    s.stock_related = (
        any(a.targeted for a in s.articles)
        or bool(s.stocks)
        or bool(s.themes)
        or any(c != "issue" for c in s.categories)
        or len(s.outlets) >= BIG_ISSUE_OUTLETS
    ) and not is_noise(s)

    title_text = " ".join(a.title for a in s.articles[:5])
    if s.big:
        s.stocks, s.stock_related = [], True
        title_text = " ".join(a.title for a in s.articles)
    hours_since = (now - s.latest_published).total_seconds() / 3600

    fresh = max(0.0, 6.0 - hours_since / 4)                       # 최신일수록 가산
    old = 4.0 if s.days_old >= OLD_NEWS_DAYS else 0.0              # 오래된 재료 감점
    market_cats = [c for c in s.categories if c != "issue"]
    # 보도량: 몇 곳이 다뤘나 (사회 이슈도 크게 다루면 높음)
    s.buzz = round(3.0 * min(len(s.outlets), 8) + fresh - old, 1)
    # ── 영향순 점수 = ① 보도 무게 + ② 시장 범위 + ③ 종목 크기 + ④ 주가 반응 + ⑤ AI 판단 + ⑥ 신선도 − ⑦ 감점 ──
    # ① 보도 무게 (0~12): 다룬 언론사마다 출처 가중치를 더함 (통신사 1.5 · 주요 경제지 1.2 · 그 밖 1.0 · 업계지 0.8)
    #    → 1곳만 쓴 특징주(0.8)보다 11곳이 다룬 사건(약 12)이 확실히 위
    # ② 시장 범위 (0~11): 지수 움직이는 단어(코스피·금리·환율·반도체…) 개당 2.5(최대 2개) + 시장 분야 개당 1(최대 3) + 테마 1개 이상 1
    # ③ 종목 크기 (0~3): 대표 종목이 대형주 3 · 코스피 1.5 · 코스닥 1 (config.LARGE_CAPS)
    # ④ 주가 반응 (0~4): 대표 종목 실제 등락률 절댓값 × 0.4 (최대 10%) — 시세를 받은 뒤 main에서 더함 (add_reaction)
    #    제목과 시세가 반대면 반응 점수 대신 −6 (momentum.price_checks)
    # ⑤ AI 판단: 단기 주가 반응 가능성 × 1.5, 주식과 무관 −3 (ai.py)
    # ⑥ 신선도 (0~3): 마지막 보도가 최근일수록
    # ⑦ 감점: 14일 넘은 재료 −4 · 시장 분야·종목·테마 없는 사회 이슈 −4 · 지난 1년을 돌아보는 연재·결산 −8
    coverage = min(config.COVERAGE_MAX, sum(config.OUTLET_WEIGHT.get(o, config.OUTLET_DEFAULT) for o in s.outlets))
    scope = (2.5 * min(len(kw.find(title_text, kw.INDEX_MOVERS)), 2) + 1.0 * min(len(market_cats), 3)
             + (1.0 if s.themes else 0.0))
    code = s.stocks[0][1] if s.stocks else ""
    size = 0.0 if not code else 3.0 if code in config.LARGE_CAPS else (1.0 if (matcher and matcher.market.get(code) == "코스닥") else 1.5)
    # ⑧ 시장 전체 사건 +: 15곳 이상이 다룬 전쟁 10, 금리·관세 6 (3곳 이상)  ⑨ 증시와 거리가 먼 기사는 보도 무게를 3까지만
    # ⑩ 발행일을 확인하지 못한 기사뿐이면 −6
    macro = (10.0 if len(s.outlets) >= BIG_WIDE else 0.0) if s.big else 6.0 if len(s.outlets) >= 3 and MACRO.search(s.lead.title) else 0.0
    if not s.big and is_minor(s, scope + size):
        coverage = min(coverage, 3.0)
    kind = 0.0 if s.big else -6.0 if is_feature(s) else 2.5 if _FACT.search(s.lead.title) and scope + size >= 2 else 0.0   # ⑪ 해설 −6 · 새로 정해진 일 +2.5
    unsure = 0.0 if any(confirmed(a) for a in s.articles) else 6.0
    penalty = unsure + old + (4.0 if not market_cats and not s.stocks and not s.themes else 0.0) + (8.0 if RETRO.search(s.lead.title) else 0.0)
    s.score_parts = {"보도": round(coverage, 1), "시장 범위": round(scope, 1), "종목 크기": size, "시장 전체": macro,
                     "신선도": round(0.5 * fresh, 1), "감점": -penalty}
    if kind:
        s.score_parts["기획·전망" if kind < 0 else "새로 정해진 일"] = kind
    s.score = coverage + scope + size + macro + 0.5 * fresh + kind - penalty
    if unsure:
        s.score_parts["감점"] = -(penalty - unsure)
        s.score_parts["발행일 미확인"] = -unsure


def add_reaction(stories: list[Story], moves: dict) -> None:
    """④ 주가 반응: 대표 종목 등락률 절댓값 × 0.4 (최대 4). 제목·시세 불일치 기사는 이미 −6이라 건너뜀."""
    for s in stories:
        if not s.stocks or getattr(s, "mom_mismatch", ""):
            continue
        m = moves.get(s.stocks[0][1])
        if m and m.get("pct") is not None:
            v = round(0.4 * min(abs(m["pct"]), 10.0), 1)
            s.score += v
            s.score_parts["주가 반응"] = v


def score_world(s: Story, now: datetime) -> None:
    title_text = " ".join(a.title for a in s.articles[:5])
    s.world_cats = [c for c, words in kw.WORLD_CATS.items() if kw.find(title_text, words)]
    hours_since = (now - s.latest_published).total_seconds() / 3600
    s.world_score = (
        3.0 * min(len(s.outlets), 8)                  # 여러 매체가 다룬 사건
        + 2.0 * len(s.world_cats)                     # 분쟁·테러·정치·외교·경제 키워드
        + max(0.0, 6.0 - hours_since / 4)
        - (4.0 if s.days_old >= OLD_NEWS_DAYS else 0.0)
        + (20.0 if s.big and len(s.outlets) >= BIG_WIDE else 0.0)                    # 큰 사건은 해외 정리에서도 맨 위
    )


def process(articles: list[Article], history_path: Path, now: datetime, matcher=None) -> tuple[list[Story], int]:
    """반환: (중요도순 사건 목록, 제외한 AI 작성 기사 수)"""
    # 국내 주요 뉴스는 분야와 상관없이 전부 남김 (AI 작성 기사만 제외).
    # 시장 영향은 거르지 않고 중요도 점수·★로 표시.
    ai_written = [a for a in articles if is_ai_written(a)]
    stories = merge_rare(merge_events(group_stories([a for a in articles if not is_ai_written(a)]), matcher), matcher)
    stories = merge_big(stories, matcher)
    apply_history(stories, history_path, now)
    for s in stories:
        tag_and_score(s, now, matcher)
        if s.is_world:
            score_world(s, now)
    return sorted(stories, key=lambda s: s.score, reverse=True), len(ai_written)
