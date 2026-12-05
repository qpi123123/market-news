"""주요 공시 — 금융감독원 OpenDART 공식 API (키: DART_API_KEY, 무료).

공시는 기사보다 먼저 나오는 1차 재료. 테마주 단기 모멘텀에 직접 영향을 주는 유형만 골라
- 모멘텀 탭 맨 위 '오늘 주요 공시' 카드
- 같은 종목이 거론된 뉴스의 모멘텀 점수 가산
에 사용. 키가 없으면 건너뜀.
"""

from __future__ import annotations

import io
import json
import os
import re
import urllib.parse
import zipfile
from pathlib import Path
from datetime import datetime, timedelta

from sources import SourceStatus, http_get

API = "https://opendart.fss.or.kr/api/list.json"
VIEW = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="
DOC = "https://opendart.fss.or.kr/api/document.xml"
AMOUNT_TYPES = ("공급계약", "기술이전", "지분 취득")   # 본문에서 금액·매출 대비 %를 뽑는 유형

# 공시 제목 키워드 → (짧은 이름, 방향 +1 호재 / -1 악재 / 0 중립)
TYPES = [
    ("단일판매", "공급계약", 1), ("공급계약", "공급계약", 1), ("무상증자", "무상증자", 1),
    ("자기주식취득", "자사주 매입", 1), ("주식소각", "자사주 소각", 1), ("자기주식소각", "자사주 소각", 1),
    ("기술이전", "기술이전", 1), ("품목허가", "품목허가", 1), ("임상시험", "임상", 0), ("특허권", "특허", 1),
    ("영업(잠정)실적", "잠정실적", 0), ("매출액또는손익구조", "실적 변동", 0), ("타법인주식및출자증권취득", "지분 취득", 0),
    ("합병", "합병", 0), ("공개매수", "공개매수", 1), ("최대주주변경", "최대주주 변경", 0),
    ("유상증자", "유상증자", -1), ("전환사채", "CB 발행", -1), ("신주인수권부사채", "BW 발행", -1),
    ("감자", "감자", -1), ("상장폐지", "상장폐지", -1), ("횡령", "횡령·배임", -1), ("배임", "횡령·배임", -1),
    ("불성실공시", "불성실공시", -1), ("거래정지", "거래정지", -1),
]
SKIP = ("[기재정정]", "[첨부정정]", "[발행조건확정]")


def classify(report_nm: str) -> tuple[str, int] | None:
    if any(x in report_nm for x in SKIP):
        return None
    name = report_nm.replace(" ", "")
    for key, label, sign in TYPES:
        if key in name:
            return label, sign
    return None


def fetch_disclosures(now: datetime) -> tuple[list[dict], SourceStatus]:
    key = os.environ.get("DART_API_KEY", "")
    label = "주요 공시 (OpenDART)"
    if not key:
        return [], SourceStatus(label, True, error="DART_API_KEY 없음 — 건너뜀")
    start = (now - timedelta(days=1)).strftime("%Y%m%d")   # 어제 장 마감 후 공시까지
    end = now.strftime("%Y%m%d")
    out, pages = [], 0
    try:
        for page in range(1, 6):   # 최대 500건
            params = urllib.parse.urlencode({"crtfc_key": key, "bgn_de": start, "end_de": end,
                                             "page_count": 100, "page_no": page})
            data = json.loads(http_get(f"{API}?{params}", timeout=20, retries=1))
            if data.get("status") not in ("000", "013"):   # 013 = 조회 결과 없음
                return [], SourceStatus(label, False, error=f"OpenDART {data.get('status')}: {data.get('message', '')[:40]}")
            pages += 1
            for r in data.get("list", []):
                if r.get("corp_cls") not in ("Y", "K") or not r.get("stock_code"):
                    continue   # 코스피(Y)·코스닥(K) 상장사만
                c = classify(r.get("report_nm", ""))
                if not c:
                    continue
                out.append({"name": r["corp_name"], "code": r["stock_code"], "market": "코스피" if r["corp_cls"] == "Y" else "코스닥",
                            "title": r["report_nm"].strip(), "type": c[0], "sign": c[1], "date": r["rcept_dt"],
                            "url": VIEW + r["rcept_no"], "rcpt": r["rcept_no"], "rm": r.get("rm", "")})
            if int(data.get("total_page", 1) or 1) <= page:
                break
    except Exception as e:
        return out, SourceStatus(label, bool(out), len(out), f"일부 실패: {str(e)[:60]}")
    out.sort(key=lambda d: (d["date"], d["sign"] > 0), reverse=True)
    n_amt = add_amounts(out, key, Path(__file__).resolve().parent.parent / "data" / "dart_amount.json",
                        limit=4 if os.environ.get("COLLECT_MODE") == "quick" else 15)
    return out, SourceStatus(label, True, len(out), f"{start}~{end} · {pages}쪽 조회 · 계약 금액 확인 {n_amt}건")


def _won(text: str) -> int | None:
    try:
        v = int(text.replace(",", ""))
    except ValueError:
        return None
    return v if v > 0 else None


def parse_amount(text: str) -> dict:
    """공시 원문에서 계약(거래)금액·최근 매출액·매출액 대비 % 추출."""
    text = re.sub(r"(?is)<style[^>]*>.*?</style>", " ", text)
    t = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text)).replace("&nbsp;", " ")
    out = {}
    m = re.search(r"(?:계약금액|확정 계약금액|계약금액 총액|거래금액|취득금액|양수금액)\s*(?:\(원\))?\s*:?\s*([\d,]{7,})", t)
    if m:
        out["amt"] = _won(m.group(1))
    m = re.search(r"최근\s*(?:사업연도\s*)?매출액\s*(?:\(원\))?\s*:?\s*([\d,]{7,})", t)
    if m:
        out["sales"] = _won(m.group(1))
    m = re.search(r"매출액\s*대비\s*(?:\(%\))?\s*:?\s*([\d.]+)", t)
    if m:
        try:
            out["ratio"] = float(m.group(1))
        except ValueError:
            pass
    if "ratio" not in out and out.get("amt") and out.get("sales"):
        out["ratio"] = round(out["amt"] / out["sales"] * 100, 2)
    return {k: v for k, v in out.items() if v}


def amount_text(a: dict) -> str:
    """'312억 · 매출 대비 24.5%'"""
    parts = []
    if a.get("amt"):
        eok = a["amt"] / 1e8
        parts.append(f"{eok / 1e4:,.1f}조" if eok >= 1e4 else f"{eok:,.0f}억")
    if a.get("ratio"):
        parts.append(f"매출 대비 {a['ratio']:.1f}%")
    return " · ".join(parts)


def add_amounts(items: list[dict], key: str, cache_path: Path, limit: int) -> int:
    """공급계약 등은 원문(document.xml)을 받아 금액·매출 대비 %를 붙임. 결과는 저장해 다시 안 받음."""
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    fetched = 0
    for d in items:
        if d["type"] not in AMOUNT_TYPES:
            continue
        rc = d.get("rcpt", "")
        if (rc not in cache or (cache[rc].get("v") != 3 and not cache[rc].get("amt"))) and fetched < limit:
            fetched += 1
            try:
                raw = http_get(f"{DOC}?{urllib.parse.urlencode({'crtfc_key': key, 'rcept_no': rc})}", timeout=20, retries=1)
                text = ""
                with zipfile.ZipFile(io.BytesIO(raw)) as z:
                    for n in z.namelist()[:3]:
                        b = z.read(n)
                        try:
                            text += b.decode("utf-8")
                        except UnicodeDecodeError:   # 거래소 공시 원문은 EUC-KR(CP949)
                            text += b.decode("cp949", "replace")
                got = parse_amount(text)
                cache[rc] = {**got, "date": d["date"], "v": 3}
                if not got:   # 형식 확인용: 금액 근처 원문 조금 (공개 공시 문서)
                    plain = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", text))
                    i = max(plain.find("금액"), 0)
                    cache[rc]["snip"] = d["type"] + " | " + plain[max(0, i - 80):i + 220]
            except Exception:
                cache[rc] = {"date": d["date"], "err": 1}   # 원문 없음(거래소 공시 등) → 다시 시도 안 함
        a = cache.get(rc) or {}
        if a.get("amt") or a.get("ratio"):
            d["amt"] = amount_text(a)
            d["ratio"] = a.get("ratio")
    keep = sorted(cache.items(), key=lambda kv: kv[1].get("date", ""))[-400:]
    cache_path.parent.mkdir(parents=True, exist_ok=True)
    cache_path.write_text(json.dumps(dict(keep), ensure_ascii=False), encoding="utf-8")
    return sum(1 for d in items if d.get("amt"))
