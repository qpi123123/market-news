"""주요 공시 — 금융감독원 OpenDART 공식 API (키: DART_API_KEY, 무료).

공시는 기사보다 먼저 나오는 1차 재료. 테마주 단기 모멘텀에 직접 영향을 주는 유형만 골라
- 모멘텀 탭 맨 위 '오늘 주요 공시' 카드
- 같은 종목이 거론된 뉴스의 모멘텀 점수 가산
에 사용. 키가 없으면 건너뜀.
"""

from __future__ import annotations

import json
import os
import urllib.parse
from datetime import datetime, timedelta

from sources import SourceStatus, http_get

API = "https://opendart.fss.or.kr/api/list.json"
VIEW = "https://dart.fss.or.kr/dsaf001/main.do?rcpNo="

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
                            "url": VIEW + r["rcept_no"], "rm": r.get("rm", "")})
            if int(data.get("total_page", 1) or 1) <= page:
                break
    except Exception as e:
        return out, SourceStatus(label, bool(out), len(out), f"일부 실패: {str(e)[:60]}")
    out.sort(key=lambda d: (d["date"], d["sign"] > 0), reverse=True)
    return out, SourceStatus(label, True, len(out), f"{start}~{end} · {pages}쪽 조회")
