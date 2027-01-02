"""규칙 회귀 테스트 — 실제로 잘못 잡혔던 기사 제목을 고정해 두고, 규칙을 고칠 때 다시 깨지지 않는지 확인.

실행: python -m unittest discover -s tests
(외부 패키지·네트워크 없이 돌아감. GitHub Actions에서도 수집 전에 실행)
"""

import json
import sys
import unittest
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "collector"))

from sources import KST, Article  # noqa: E402
from process import Story  # noqa: E402
import momentum  # noqa: E402
import briefing  # noqa: E402
import pb  # noqa: E402
import picks  # noqa: E402
import render  # noqa: E402,F401  (문법 오류가 수집 전에 드러나게)

NOW = datetime(2026, 12, 7, 8, 0, tzinfo=KST)


def story(title: str, stocks=(), outlets=1, hours=2) -> Story:
    t = NOW - timedelta(hours=hours)
    arts = [Article(title=title, summary="", url=f"https://example.com/{i}", outlet=f"언론{i}", published=t, via="RSS")
            for i in range(outlets)]
    s = Story(articles=arts, first_published=t, latest_published=t, stock_related=True)
    s.stocks = [(n, c, "") for n, c in stocks]
    return s


def mom(s: Story) -> float:
    momentum.score_momentum([s], {}, {}, NOW)
    return s.momentum


class MomentumNotCatalyst(unittest.TestCase):
    """12/07 복기 기록에 들어갔던, 촉매가 아닌 기사들 → 모멘텀 0."""

    def test_no_stock(self):
        self.assertEqual(mom(story("이산화탄소를 에탄올로…KIST, 생산 효율 2배 높인 촉매 개발")), 0)

    def test_stats_patent(self):
        self.assertEqual(mom(story("한·중·일, AI 특허심사 공동 연구한다")), 0)
        self.assertEqual(mom(story("K-뷰티 특허 세계 정상…뷰티 특허등록 한국 1위", [("아모레퍼시픽", "090430")])), 0)

    def test_award_selection(self):
        self.assertEqual(mom(story("대한항공, 美 여행 전문지 선정 ‘올해의 항공사’…기내식·서비스도 3관왕", [("대한항공", "003490")])), 0)

    def test_vague_benefit(self):
        self.assertEqual(mom(story("지놈앤컴퍼니 파트너 엘립시스파마 상장 추진…수혜 기대 포인트는", [("지놈앤컴퍼니", "314130")])), 0)

    def test_case_study(self):
        self.assertEqual(mom(story("두산밥캣·CJ제일제당 사례로 배우는 국경 넘은 M&A성공 전략", [("두산밥캣", "241560")])), 0)

    def test_fund(self):
        self.assertEqual(mom(story("\"일주일 새 65% 폭등\"…SK하닉 레버리지 ETF 수익률 싹쓸이[펀드와치]", [("SK하이닉스", "000660")])), 0)


class MomentumRealCatalyst(unittest.TestCase):
    """진짜 재료는 계속 잡혀야 함."""

    def test_order(self):
        self.assertGreater(mom(story("HD현대, 릴레이 가스운반선 수주", [("HD현대", "267250")])), 0)

    def test_trial(self):
        self.assertGreater(mom(story("[임상 업데이트] 올릭스, 탈모치료제 2a상 첫 환자 투여 완료", [("올릭스", "226950")])), 0)

    def test_ma(self):
        self.assertGreater(mom(story("삼성전자, 美 데이터센터 냉각업체 인수 막바지 협상… 역대 최대 ‘빅딜’", [("삼성전자", "005930")])), 0)

    def test_business_selection(self):
        self.assertGreater(mom(story("한화시스템, 국방 위성 사업 우선협상대상자 선정", [("한화시스템", "272210")])), 0)

    def test_policy_benefit(self):
        self.assertGreater(mom(story("원전株, 정부 원전 확대 정책 수혜 기대…한전기술 강세", [("한전기술", "052690")])), 0)


class BriefConnective(unittest.TestCase):
    """앞 문장이 빠져 '여기에 미국 연준의…'처럼 접속어로 시작하던 문제."""

    def test_strip(self):
        self.assertEqual(briefing.strip_connective("여기에 미국 연준의 추가 금리 인상 전망이 겹쳤습니다."),
                         "미국 연준의 추가 금리 인상 전망이 겹쳤습니다.")
        self.assertEqual(briefing.strip_connective("이에 따라 반도체 지수가 6.40% 급락했습니다."), "반도체 지수가 6.40% 급락했습니다.")

    def test_keep_normal(self):
        for t in ("이에스티 주가가 올랐습니다.", "또한", "한편의 드라마 같은 하루였습니다."):
            self.assertEqual(briefing.strip_connective(t), t)

    def test_in_briefing(self):
        """AI 답의 첫 문장이 근거 없음으로 빠지면 둘째 문장의 접속어를 뗌."""
        import groq
        from sources import Quote
        fake = "\n".join(["## 오늘 시장 3줄 요약", "- 코스피가 5.01% 내렸음 [시세]", "## 고객 질문", "Q: 계속 밀릴까요?",
                          "A: 코스피가 3.33% 더 빠질 수 있습니다 [시세]. 여기에 연준의 금리 인상 전망이 보도됐습니다 [1]."])
        old_chat, old_items = groq.chat, briefing._items
        groq.chat = lambda *a, **k: fake
        briefing._items = lambda *a, **k: ("1. 연준 금리 인상 전망", {1: "id1"}, {"id1": {"o": "언론", "t": "연준 금리 인상 전망", "u": ""}})
        try:
            import os, tempfile
            os.environ.setdefault("GROQ_API_KEY", "x")
            with tempfile.TemporaryDirectory() as d:
                b, _, _ = briefing.make_briefing(Path(d) / "b.json", [], {}, [Quote("국내", "코스피", "", 5241.55, None, -5.01)],
                                                 NOW, False)
        finally:
            groq.chat, briefing._items = old_chat, old_items
        qa = next(s for s in b["sections"] if "qa" in s)["qa"][0]["a"]
        self.assertTrue(qa[0]["text"].startswith("연준의"), qa)


class PbDirection(unittest.TestCase):
    """고객 탭: 방향(+/−)이 없는 기사는 빼고, 같은 변수·같은 방향은 1건만."""

    CLIENT = {"id": "t", "holdings": [
        {"name": "KB금융", "code": "105560", "themes": ["금융"], "factors": {"금리": [1, "예대마진"]}},
        {"name": "알테오젠", "code": "196170", "themes": ["바이오"], "factors": {"금리": [-1, "할인율"]}}]}

    def _items(self, titles):
        ss = [story(t) for t in titles]
        ids = {id(s): f"s{i}" for i, s in enumerate(ss)}
        return pb._match(self.CLIENT, ss, ids)

    def test_factor_direction(self):
        it = self._items(["美 연준, 내년 3차례 금리 인상 가능성"])[0]
        signs = {h["name"]: sg for h, sg, _ in it["effects"]}
        self.assertEqual(signs, {"KB금융": 1, "알테오젠": -1})
        self.assertIn("유리", pb._fallback(it)); self.assertIn("부담", pb._fallback(it))

    def test_no_direction_dropped(self):
        self.assertEqual(self._items(["FOMC 앞두고 시장 관망"]), [])

    def test_same_factor_once(self):
        got = self._items(["연준 금리 인상 시사", "파월, 추가 금리 인상 가능성 언급", "FOMC 위원들 긴축 기조 유지"])
        self.assertEqual(len(got), 1)

    def test_rate_cut_waiting_is_not_down(self):
        self.assertEqual(pb.factor_dir("금리", "\"금리 인하 기다리다 더 힘들어진다\"…전문가가 강조한 대출 구조조정"), 0)
        self.assertEqual(pb.factor_dir("금리", "연준 금리 인하 지연 전망"), 1)
        self.assertEqual(pb.factor_dir("금리", "한은, 기준금리 0.25%p 인하"), -1)

    def test_theme_clause(self):
        self.assertEqual(pb.theme_dir("내년 수출 1조 4000억 달러 전망…반도체·선박 호조, 자동차는 감소", "반도체"), 1)
        self.assertEqual(pb.theme_dir("삼성전자, 10조원 넘는 '역대 최대 빅딜' 눈앞…이번엔 '열' 잡는 기업", "반도체"), 0)
        self.assertEqual(pb.theme_dir("\"반등장서 뭘 살까\"…증권가가 다시 본 셀트리온·삼성SDS", "바이오"), 0)

    def test_tag_not_direction(self):
        self.assertEqual(pb.direct_dir("100만원 꿈꾸던 현대차, 26만원대 '털썩'…로봇랠리 다시 올까[급등주 분석]")[1], -1)

    def test_other_company_payout_not_factor(self):
        c = {"id": "t", "holdings": [{"name": "KB금융", "code": "105560", "themes": [], "factors": {"주주환원": [1, "배당"]}}]}
        s = story("삼성重은 자사주 소각, 현대重은 배당… 조선 3사 주주 환원 방식 다른 이유")
        self.assertEqual(pb._match(c, [s], {id(s): "s0"}), [])

    def test_theme_only_that_theme(self):
        c = {"id": "t", "holdings": [{"name": "삼성전자", "code": "005930", "themes": ["반도체"], "factors": {}},
                                     {"name": "현대차", "code": "005380", "themes": ["자동차"], "factors": {}}]}
        s = story("내년 수출 1조 4000억 달러 전망…반도체·선박 호조, 자동차는 감소"); s.themes = ["반도체", "자동차"]
        got = pb._match(c, [s], {id(s): "s0"})
        self.assertEqual([h["name"] for h, _, _ in got[0]["effects"]], ["삼성전자"])

    def test_shifted_ai_sentence_rejected(self):
        """AI가 번호를 밀려 써서 환율 기사에 반도체 문장이 붙던 문제."""
        c = {"id": "t", "holdings": [{"name": "SK하이닉스", "code": "000660", "themes": ["반도체"],
                                       "factors": {"환율": [1, "달러 매출"], "미국 반도체": [1, "수요 전망"]}}]}
        s = story("환율 하락에 복잡해진 투자 셈법…\"환차익보다 실적·환위험 따져야\"")
        it = pb._match(c, [s], {id(s): "s0"})[0]
        self.assertFalse(pb._matches_item("미국 반도체 약세로 메모리 수요 전망이 위축되면서 SK하이닉스에 불리합니다.", it))
        self.assertFalse(pb._matches_item("미국 반도체 약세로 인해 메모리 수요 전망과 투자 심리가 위축되면서 SK하이닉스에 불리합니다.", it))
        self.assertTrue(pb._matches_item("환율 하락으로 달러 매출의 원화 환산액이 줄어 SK하이닉스에 불리합니다.", it))
        self.assertFalse(pb._matches_item("환율 하락은 SK하이닉스에 유리합니다.", it))   # 칩은 −인데 문장은 +

    def test_ai_sentence_needs_direction(self):
        self.assertFalse(pb._ok("금리 관련 소식이라 흐름을 지켜보겠습니다.", ""))
        self.assertTrue(pb._ok("금리가 오르면 예대마진이 커져 KB금융에는 유리할 수 있습니다.", "", ["KB금융"]))
        self.assertFalse(pb._ok("AI 투자가 늘어난다는 전망입니다.", "", ["SK하이닉스"]))


class PicksControl(unittest.TestCase):
    def test_control_group(self):
        ss = [story(f"회사{i} 신임 대표 선임", [(f"회사{i}", f"{i:06d}")]) for i in range(20)]
        for s in ss:
            s.momentum = 0
        from datetime import date
        a = picks._control(ss, {"000001"}, {}, date(2026, 12, 7), [])
        b = picks._control(ss, {"000001"}, {}, date(2026, 12, 7), [])
        self.assertEqual(len(a), picks.TOP_N)
        self.assertEqual([x["code"] for x in a], [x["code"] for x in b])   # 날짜로 고정
        self.assertNotIn("000001", [x["code"] for x in a])                 # 모멘텀 종목은 빠짐


class Misses(unittest.TestCase):
    def test_surge(self):
        from misses import surge
        two = ["삼성전자", "SV인베스트먼트"]
        for title, name, others, want in (
                ("[특징주] 한샘, 300억원 자사주 추가 매입에 23% 급등", "한샘", [], 23.0),
                ("삼성전자, 리벨리온 3000억 투자 검토 소식에…SV인베스트먼트 22% 급등", "삼성전자", two, None),
                ("삼성전자, 리벨리온 3000억 투자 검토 소식에…SV인베스트먼트 22% 급등", "SV인베스트먼트", two, 22.0),
                ("엑스게이트·라닉스 줄줄이 상한가…양자보안주 '들썩'", "엑스게이트", ["엑스게이트", "라닉스"], 30.0),
                ("펩트론, 아이티켐 수주에 11%↑", "아이티켐", ["펩트론", "아이티켐"], None),
                ("인터엑스, 코스닥 상장 첫날 공모가 대비 182% 급등", "인터엑스", [], None),
                ("서진시스템, 영업익 40% 증가", "서진시스템", [], None)):
            self.assertEqual(surge(title, name, others), want, title + name)


class Rising(unittest.TestCase):
    def test_theme(self):
        import misses, tempfile
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "m.json"
            p.write_text(json.dumps({"2026-12-29|가": {"why": "로봇 테마", "title": "t", "url": "u", "pct": 20, "picked": False}}), encoding="utf-8")
            f = misses.rising(p, datetime(2027, 1, 4, 8, 10, tzinfo=KST))
            self.assertEqual([f("가나, 휴머노이드 부품 공급", []), f("가나 신제품", ["로봇"]), f("가나 임상 승인", ["바이오"])], [True, True, False])
            self.assertFalse(misses.rising(Path(tmp) / "none.json", datetime(2027, 1, 4, 8, 10, tzinfo=KST))("가나", ["로봇"]))


class DateStore(unittest.TestCase):
    def test_store(self):
        import pubdate, tempfile
        from unittest import mock
        now = datetime(2027, 1, 4, 10, 0, tzinfo=KST)
        a = Article(title="삼성 새 공장 착공", summary="", url="u", outlet="조선일보", published=now - timedelta(hours=5), via="구글")
        old = {"조선일보": {pubdate.norm(a.title): (now - timedelta(hours=6), True), "옛제목": (now - timedelta(hours=40), True)}}
        with mock.patch.object(pubdate, "_listing", lambda o, n: {}), tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(pubdate, "site_url", lambda: ""):
            kept, _ = pubdate.verify([a], now, now - timedelta(hours=24), True, old)   # 지금 목록에 없어도 쌓아 둔 것으로 확인
            self.assertEqual(kept[0].checked, "ok")
            pubdate.save_store(Path(tmp) / "dates.json", old, now)
            self.assertEqual(list(pubdate.load_store(Path(tmp) / "dates.json")["조선일보"]), [pubdate.norm(a.title)])   # 30시간 지난 것은 버림


class Hot(unittest.TestCase):
    def test_window(self):
        from misses import hot
        r = lambda why: {"why": why, "title": "t" + why, "url": why, "pct": 10, "picked": False}
        rows = {"2026-12-24|가": r("보안 테마"), "2026-12-28|나": r("로봇 테마"), "2026-12-28|다": r("로봇 테마"), "2026-12-29|라": r("임상"), "2026-12-30|마": r("AI 테마")}
        self.assertEqual([(g["theme"], len(g["names"])) for g in hot(rows, date(2027, 1, 3))], [("로봇", 2), ("AI", 1)])   # 12/28·29·30


class SurgeDates(unittest.TestCase):
    def test_quick_checks_only_fresh_surge(self):
        import pubdate
        from unittest import mock
        now = datetime(2027, 1, 4, 10, 0, tzinfo=KST)
        outlet = "매일경제"   # 목록이 길어 갱신 때마다 받지 않는 곳
        def art(title, hours, outlet=outlet):
            return Article(title=title, summary="", url=title, outlet=outlet, published=now - timedelta(hours=hours), via="구글")
        a, b, c = art("[특징주] 가나다, 10% 급등", 1), art("가나다 신제품 공개", 1, "서울경제"), art("[특징주] 라마바, 12% 급등", 1)
        listing = {pubdate.norm(a.title): (now - timedelta(hours=1), True), pubdate.norm(c.title): (now - timedelta(days=12), True),
                   pubdate.norm(b.title): (now, True)}
        with mock.patch.object(pubdate, "_listing", lambda o, n: listing):
            kept, _ = pubdate.verify([a, b, c], now, now - timedelta(hours=24), quick=True)
        self.assertEqual([(x.title, x.checked) for x in kept], [(a.title, "ok"), (b.title, "no")])   # 옛 급등 기사는 빠짐


class Peak(unittest.TestCase):
    def test_window(self):
        c = [(date(2026, 12, d), 100, 100, h) for d, h in ((21, 150), (22, 104), (23, 109), (24, 101), (28, 130))]
        self.assertEqual(picks._peak(c, date(2026, 12, 21), "close"), 109)   # 산 날 고가는 안 셈
        self.assertEqual(picks._peak(c, date(2026, 12, 21), "open"), 150)
        self.assertIsNone(picks._peak(c, date(2026, 12, 24), "close"))       # 3일이 안 지남

    def test_waiting(self):
        now = datetime(2027, 1, 4, 20, tzinfo=timezone.utc)
        self.assertEqual([picks._waiting({"entry_day": d}, now) for d in ("2026-12-10", "2026-12-28", "2027-01-05")], [False, True, False])

    def test_flags(self):
        self.assertEqual(momentum.flags(2, 3, 6, False, True, False), ["6시간 안 보도", "AI 반응 2점↑", "언론사 5곳↑", "호재 공시"])


class Learn(unittest.TestCase):
    """복기 기록으로 촉매 점수 조정: 20거래일 전에는 그대로, 뒤에는 꾸준한 차이만 반영."""

    def run_tune(self, days, ret, dup=False):
        import json
        import tempfile
        from datetime import date
        import learn
        with tempfile.TemporaryDirectory() as tmp:
            for i in range(days):
                d = (date(2026, 12, 7) + timedelta(days=i)).isoformat()
                rec = lambda code, r, cats: {"code": code, "entry_day": d, "entry_type": "close", "catalysts": cats,
                                             "ret1": r, "ret1_bench": 0.0}
                noise = (-1) ** i * 0.5
                data = {"date": d, "picks": [rec("000001", ret(i) + noise, ["수주"]), rec("000002", noise, ["특허"])],
                        "control": [rec(f"1{j:05d}", noise, []) for j in range(5)]}
                for k in range(2 if dup else 1):   # dup: 같은 매수 건이 다른 날 파일에도 기록됨
                    (Path(tmp) / f"{d}-{k}.json").write_text(json.dumps(data), encoding="utf-8")
            return learn.tune(Path(tmp))

    def test_waits_until_20_days(self):
        t = self.run_tune(19, lambda i: 5)
        self.assertFalse(t["active"])
        self.assertEqual(t["weights"], {})

    def test_adjusts_only_steady_difference(self):
        self.assertEqual(list(self.run_tune(20, lambda i: 3)["weights"]), ["수주"])
        self.assertGreater(self.run_tune(20, lambda i: 3)["weights"]["수주"], 1)
        self.assertLess(self.run_tune(20, lambda i: -3)["weights"]["수주"], 1)
        self.assertEqual(self.run_tune(20, lambda i: 15 if i == 3 else 0)["weights"], {})    # 하루 대박은 무시
        self.assertEqual(self.run_tune(20, lambda i: 6 if i < 10 else -1)["weights"], {})    # 앞뒤가 다르면 무시
        self.assertLessEqual(self.run_tune(60, lambda i: 14)["weights"]["수주"], 1.5)

    def test_duplicate_counts_once(self):
        self.assertFalse(self.run_tune(11, lambda i: 5, dup=True)["active"])
        self.assertEqual(self.run_tune(11, lambda i: 5, dup=True)["days"], 11)

    def test_weight_changes_score(self):
        def score(w):
            s = story("한빛테크, 300억 규모 장비 수주", [("한빛테크", "000001")])
            momentum.score_momentum([s], {}, {}, NOW, None, w)
            return s.momentum, s.mom_reasons
        base, _ = score({})
        up, why = score({"수주": 1.4})
        self.assertAlmostEqual(up - base, 1.0, places=1)
        self.assertIn("지난 성과 반영: 수주 ×1.4", why)


class BriefCheck(unittest.TestCase):
    """12/06~08 브리핑에 실제로 나간 틀린 문장들."""

    def setUp(self):
        import brief_check
        from sources import Quote
        self.bc = brief_check
        self.q = [Quote("미국", "VIX", "", 23.26, 2.2, 10.43), Quote("국내", "코스피", "", 5200.0, -17.0, -0.34),
                  Quote("환율", "원/달러", "원", 1312.22, -4.2, -0.32), Quote("금리", "미 국채 10년", "%", 4.21, 0.05, 1.2),
                  Quote("미국", "다우", "", 50000.0, -380.0, -0.76), Quote("미국", "나스닥", "", 23000.0, -400.0, -1.70)]

    def test_reversed_effect(self):
        for t in ("원/달러 0.32% 하락으로 원화 강세가 지속, 수출기업 환율 부담 완화 가능성.",
                  "현재 원/달러 1,312.22원으로 원화 강세가 유지되고 있어 수출주 환율 부담이 감소할 가능성이 있습니다.",
                  "원화 약세로 수출주에 부담임", "유가 상승은 항공주에 긍정적임", "금리 인상은 성장주에 호재임"):
            self.assertTrue(self.bc.reversed_effect(t), t)
        for t in ("원화 강세로 수출주에 불리함", "원화 약세는 자동차 등 수출주에 유리할 수 있습니다.",
                  "원화 강세로 수입 원가 부담은 줄지만 수출주에는 불리함", "원화 강세가 진정되며 수출주 부담이 완화됨",
                  "금리 인상 우려로 바이오에 부담임", "유가 하락으로 항공주 비용 부담 완화 가능성",
                  "원화 약세와 해외 자금 유출 압력으로 코스피 추가 하락 위험", "원화 강세는 수출주에 유리하지 않음"):
            self.assertFalse(self.bc.reversed_effect(t), t)

    def test_quote_unit_and_direction(self):
        t, wrong, fixed = self.bc.check_quotes("VIX가 10.43포인트 상승해 위험 회피 심리가 확대됨.", self.q)
        self.assertEqual((t, wrong, fixed), ("VIX가 10.43% 상승해 위험 회피 심리가 확대됨.", False, True))
        self.assertTrue(self.bc.check_quotes("코스피가 0.34% 상승했습니다.", self.q)[1])
        self.assertTrue(self.bc.check_quotes("코스피 +0.34%로 마감", self.q)[1])
        self.assertEqual(self.bc.check_quotes("미 국채 10년 금리가 0.05% 상승", self.q)[0], "미 국채 10년 금리가 0.05%p 상승")
        for t in ("다우·나스닥이 각각 0.76%·1.70% 하락", "코스피는 0.34% 내렸고 VIX는 10.43% 급등",
                  "원/달러 0.32% 하락으로 원화 강세", "원화 0.32% 강세"):
            self.assertEqual(self.bc.check_quotes(t, self.q), (t, False, False), t)

    def test_source(self):
        t = "미국 주요 지수와 AI·반도체 주가 급락, VIX 상승이 위험 회피 심리를 강화함."
        self.assertFalse(self.bc.related(t, "아우디, 미국 관세 회피 위해 40억 달러 조지아 공장 건설 승인"))
        self.assertTrue(self.bc.states_quote(t, self.q))      # VIX는 실제로 올랐으니 시세 근거로 인정
        self.assertTrue(self.bc.related("연준 금리 인상 기대가 부담임", "연준, 금리 인상 준비…2027 인상 속도 논쟁 심화"))
        self.assertTrue(self.bc.related("LG에너지솔루션 사이버 공격 복구 진행 상황", "LG엔솔, 사이버 공격에 전 세계 생산시설 ‘셧다운’…재개 시점 미정"))

    def test_against_article(self):
        shock = ["삼전·하이닉스 무너뜨린 챗GPT의 쇼크 [머니 시그널]"]
        self.assertTrue(self.bc.against_article("반도체 지수 급락에도 코스피는 AI·챗GPT 관련 주식이 상승해 전체 흐름을 끌어올렸습니다.", shock))
        self.assertFalse(self.bc.against_article("챗GPT 충격으로 삼성전자가 하락함", shock))
        self.assertFalse(self.bc.against_article("코스피가 반등함", ["코스피 급락 하루 만에 반등"]))

    def test_banned(self):
        self.assertTrue(briefing.BANNED.search("단기 매수·매도 타이밍 판단에 활용 가능"))
        self.assertFalse(briefing.BANNED.search("외국인 순매수·순매도 상위 종목"))

    def test_lessons(self):
        import json
        import tempfile
        with tempfile.TemporaryDirectory() as d:
            for i, x in enumerate([{"단위 고침": 1}, {"단위 고침": 2, "근거 없음": 5}, {"권유 표현": 0}]):
                (Path(d) / f"{i}.json").write_text(json.dumps({"dropped": x}), encoding="utf-8")
            self.assertEqual(self.bc.lessons(Path(d)), ["단위 고침"])   # 두 번 이상의 브리핑에서 나온 것만

    def test_second_draft_errors(self):
        """12/08 밤 새 검사를 통과했던 틀린 문장."""
        self.assertTrue(self.bc.reversed_effect("다음 거래일에는 원/달러 상승에 따른 원화 약세가 수출주에 추가 압력을 줄 가능성을 주시할 필요가 있음."))
        self.assertTrue(self.bc.NEEDS_ARTICLE.search("코스피 상승은 외국인 순매수와 경기 회복 기대가 반영된 결과이며"))
        local = {"반도체": 2.39, "2차전지·전기차": 8.18, "방산": 0.56}
        self.assertTrue(self.bc.against_local("“코스피가 상승했는데 반도체는 왜 떨어졌나요?”", local))
        for t in ("간밤 미국 반도체가 떨어졌는데 괜찮나요?", "반도체가 왜 올랐나요?", "반도체 하락 가능성 주시", "바이오가 왜 떨어졌나요?"):
            self.assertFalse(self.bc.against_local(t, local), t)

    def test_sector_list_direction(self):
        up = {"반도체": -0.77, "바이오": 3.8, "2차전지·전기차": 4.08}
        for t in ("반도체·바이오 등 성장주 약세는 미국 국채금리 상승과 반도체주 약세 영향", "바이오 업종이 약세를 보였습니다.", "2차전지·바이오 동반 약세가 이어짐"):
            self.assertTrue(self.bc.against_local(t, up), t)
        for t in ("2차전지·전기차와 바이오가 특히 강세를 보임", "반도체 약세는 미국 금리 상승 영향", "바이오 약세 가능성 주시", "미국 바이오 약세가 국내 심리에 부담",
                  "바이오 약세가 지속될 경우 위험", "간밤 반도체·바이오 약세"):
            self.assertFalse(self.bc.against_local(t, up), t)
        self.assertFalse(self.bc.against_local("반도체·바이오 등 성장주 약세", {}))   # 장중이거나 날짜가 다르면 대조하지 않음

    def test_cost_muddled_retro(self):
        self.assertTrue(self.bc.reversed_effect("구리 상승이 원재료 비용 개선에 기여할 수 있음"))
        self.assertTrue(self.bc.reversed_effect("유가 하락으로 항공사 원가 증가가 예상됨"))
        self.assertFalse(self.bc.reversed_effect("구리 상승으로 원재료 비용 증가 가능성"))
        self.assertFalse(self.bc.reversed_effect("구리 +2.21% 상승으로 전선·비철금속 우호 흐름 확인"))
        self.assertTrue(self.bc.muddled("미국 증시 상승·하락이 반도체·바이오 관련 국내 업종에 각각 약세·강세 영향을 미침"))
        self.assertFalse(self.bc.muddled("코스피와 코스닥이 각각 2.00%, 3.15% 상승함"))
        self.assertTrue(self.bc.RETRO.search("하루 만에 12% 폭락·18% 폭등…급락장엔 개미, 반등장엔 외국인이 샀다 [2026 코스피 연대기②]"))
        for t in ("12월 결산법인 배당락일 주의", "연말 결산배당 노린 매수세", "코스피 급락 하루 만에 반등"):
            self.assertFalse(self.bc.RETRO.search(t), t)

    def test_holidays_and_title(self):
        from datetime import date
        import render
        self.assertEqual(briefing.next_trading_day(datetime(2027, 2, 5, 16, 0)), date(2027, 2, 10))
        self.assertEqual(briefing.next_trading_day(datetime(2027, 9, 13, 16, 0)), date(2027, 9, 17))
        self.assertEqual([render.brief_title(o, date(2026, 12, d)) for o, d in ((True, 31), (True, 26), (False, 30))],
                         ["휴장일 정리", "주말 정리", "모닝 브리핑"])

    def test_not_defensive(self):
        self.assertTrue(self.bc.not_defensive("코스피는 하락했으며, 반도체·은행·증권 등 방어형 업종이 약세를 보임"))
        for ok in ("통신·유틸리티 등 방어형 업종이 강세", "반도체가 내리고 통신 등 방어주로 자금이 이동"):
            self.assertFalse(self.bc.not_defensive(ok))

    def test_usdkrw_wording_and_weak_swap(self):
        for t in ("또한 달러‑원 약세가 수출기업 네고에 영향을 주어 추가 하락 압력이 가해졌습니다.", "달러-원 환율 상승이 수출주에 우호적"):
            self.assertEqual(self.bc.effect_key(t), "원화")
        self.assertEqual(self.bc.effect_key("미국이 100억 달러 원전 투자로 관련 업종 상승"), "")
        arts = {"a": "뉴욕증시 에너지주 약세", "b": "구리 수입품 관세 부과에 구리 가격 급등"}
        self.assertEqual(self.bc.best_source("XLE가 0.70% 하락했으며 원유 가격 상승 억제와 연관됨", "a", arts), "a")

    def _arts(self, *rows):
        from sources import Article, KST
        import inspect
        out = []
        for i, (title, outlet, *rest) in enumerate(rows):
            kw = {"title": title, "url": f"https://x/{i}", "outlet": outlet, "published": datetime(2027, 1, 2, 9, i, tzinfo=KST),
                  "summary": rest[0] if rest else ""}
            for name, p in inspect.signature(Article).parameters.items():
                if name not in kw and p.default is inspect.Parameter.empty:
                    kw[name] = ""
            out.append(Article(**kw))
        return out

    def test_same_event_merges_outlets(self):
        import process as P
        fill = [(f"{w} 소식 {i}번째 이야기", "기타") for i, w in enumerate(("감자", "바다", "연필", "구름", "시계", "창문", "모자", "기차"))]
        arts = self._arts(("[속보] 테슬라 로봇, 드리블에 슛까지 성공", "가"), ("[美 이란공격 재개] 테슬라 로봇, 드리블에 슛까지 성공(종합)", "나"),
                          ("진짜 사람 같은 테슬라 로봇…드리블에 슛까지", "다"), ("對中 무역 4년 만에 흑자…반도체 빼면 적자", "라"),
                          ("日 무역수지 6년 연속 적자…경상수지 흑자", "마"), *fill)
        st = P.merge_rare(P.merge_events(P.group_stories(arts)))
        robot = [s for s in st if "로봇" in s.lead.title]
        self.assertEqual([len(s.outlets) for s in robot], [3])
        self.assertEqual(len([s for s in st if "무역" in s.lead.title]), 2)

    def test_offtopic(self):
        import process as P
        def off(title, summary="", stocks=()):
            a = self._arts((title, "가", summary))
            return P.is_noise(P.Story(articles=a, first_published=a[0].published, latest_published=a[0].published, stocks=list(stocks)))
        kepco = [("한국전력", "015760", "전기")]
        self.assertTrue(off("한국전력 날개 방강호의 성장", "개인 한 경기 최다 득점 기록을 세웠다.", kepco))
        self.assertFalse(off("한국전력, 4분기 실적 개선", "프로배구단도 운영한다.", kepco))
        self.assertTrue(off("박보영·공명 열애 인정"))
        self.assertFalse(off("하이브 주가, 소속 아이돌 열애설에 급락", "", [("하이브", "352820", "엔터")]))
        self.assertTrue(off("KTX 진입중인 서울역 선로에 들어간 20대 남성 중상"))
        self.assertFalse(off("순천 제강공장서 불…생산 중단"))
        self.assertFalse(off("러시아 미사일에 민간인 숨져"))
        self.assertTrue(off("자동차 부품 빼돌려 중고거래 판매해 도박자금 마련 30대 실형"))
        self.assertTrue(off("지난해 강원 소비자물가, 전년 대비 2.9% 상승"))
        self.assertFalse(off("지난해 소비자물가 2.9% 상승…한은 목표 웃돌아"))

    def test_unclassified_not_in_stock_list(self):
        import ai, os, tempfile
        import process as P
        from pathlib import Path
        a = self._arts(("반도체 업황 개선 기대", "가"), ("반도체 수출 증가", "나"))
        st = [P.Story(articles=[x], first_published=x.published, latest_published=x.published, stock_related=True) for x in a]
        ids = {id(s): f"id{i}" for i, s in enumerate(st)}
        key = os.environ.pop("GROQ_API_KEY", None)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                p = Path(tmp) / "c.json"
                p.write_text(json.dumps({"id0": {"rel": True, "imp": 1, "wcat": "", "mom": 1, "at": datetime.now(ai.KST).isoformat()}}), encoding="utf-8")
                ai.classify(st, ids, p)
        finally:
            if key:
                os.environ["GROQ_API_KEY"] = key
        self.assertEqual([(s.stock_related, s.unclassified) for s in st], [(True, False), (False, True)])

    def test_classify_backup(self):
        import ai, groq, os, tempfile, urllib.error
        from unittest import mock
        import process as P
        from pathlib import Path
        a = self._arts(("반도체 업황 개선 기대", "가"))
        st = [P.Story(articles=a, first_published=a[0].published, latest_published=a[0].published, stock_related=True)]
        def full(*_):
            raise urllib.error.HTTPError("u", 429, "limit", {}, None)
        for answer, want in (("id0|1|2||3", (True, False)), (None, (False, True))):   # Gemini가 답하면 판별, 그것도 막히면 미분류
            st[0].ai, st[0].unclassified, st[0].stock_related = None, False, True
            with tempfile.TemporaryDirectory() as tmp, mock.patch.dict(os.environ, {"GROQ_API_KEY": "test"}), \
                    mock.patch.object(ai, "_call", full), mock.patch.object(groq, "_gemini", lambda *_: answer):
                ai.classify(st, {id(st[0]): "id0"}, Path(tmp) / "c.json")
            self.assertEqual((st[0].stock_related, st[0].unclassified), want)

    def test_quote_cache(self):
        import quotecache as qc, tempfile
        from pathlib import Path
        from sources import Quote, KST
        now = datetime(2027, 1, 4, 9, 15, tzinfo=KST)
        good = {"date": "2027-01-04", "pre": False}
        q = Quote("국내", "코스피", "", 5177.8, -60.6, -1.16); q.as_of = now
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "quotes.json"
            qc.save(p, now, [q], {"005930": {"pct": -2.0}})
            later = now + timedelta(minutes=30)
            self.assertEqual(qc.load(p, later, True, good), ([q], {"005930": {"pct": -2.0}}))
            for args in ((later, False, good), (later, True, {**good, "pre": True}), (later, True, None), (now + timedelta(hours=5), True, good)):
                self.assertIsNone(qc.load(p, *args))

    def test_ticker(self):
        from ticker import decide
        at = lambda h, m, day=4: datetime(2027, 1, day, h, m)
        good, old = at(6, 24), at(20, 0, 3)
        self.assertEqual(decide(at(0, 10), old), ("", False))
        self.assertEqual(decide(at(3, 0), old), ("", True))
        self.assertEqual(decide(at(6, 19), old), ("", True))
        self.assertEqual(decide(at(6, 30), at(0, 21)), ("morning", True))   # 자정 수집은 아침 수집이 아님 (2027-01-02에 빠진 일)
        self.assertEqual(decide(at(6, 30), None), ("morning", True))
        self.assertEqual(decide(at(6, 45), good), ("", True))
        self.assertEqual(decide(at(8, 7), good), ("full", True))      # 장 시작 전 전체 수집
        self.assertEqual(decide(at(9, 15), at(8, 8)), ("quick", True))
        self.assertEqual(decide(at(12, 15), at(8, 8)), ("full", True))
        self.assertEqual(decide(at(15, 41), at(12, 15)), ("full", False))
        self.assertEqual(decide(at(15, 55), at(15, 42)), ("", False))
        self.assertEqual(decide(at(9, 15), old), ("morning", True))
        self.assertEqual(decide(at(9, 15), None), ("quick", True))
        self.assertEqual(decide(at(16, 30), good), ("", False))
        self.assertEqual(decide(at(6, 30, 3), at(0, 21, 3)), ("morning", True))   # 일요일: 아침 수집까지만
        self.assertEqual(decide(at(6, 45, 3), at(6, 31, 3)), ("", False))
        self.assertEqual(decide(at(9, 15, 3), at(6, 31, 3)), ("", False))

    def test_morning_done(self):
        import morning
        at = lambda h, m, day=4: datetime(2027, 1, day, h, m)
        self.assertTrue(morning.done(at(7, 8), at(6, 23)))
        for full in (None, at(5, 59), at(0, 21), at(6, 30, 3)):
            self.assertFalse(morning.done(at(7, 8), full))

    def test_best_source_and_summary_fill(self):
        from sources import Quote
        arts = {"a": "동부건설, SK하이닉스 용인서 3213억원 수주…반도체 산업시설 수주 1조 돌파", "b": "SK하이닉스, ASML 칩제작 장비 70억 달러 투자 계획",
                "c": "삼전·SK하닉 하락…반도체 약세 여파", "d": "SK하이닉스 반도체 증설"}
        self.assertEqual(self.bc.best_source("미국 반도체 지수 약세와 SK하이닉스 장비 투자 뉴스 영향을 살펴볼 필요", "a", arts), "b")
        self.assertEqual(self.bc.best_source("동부건설이 SK하이닉스 용인 공사를 수주함", "a", arts), "a")
        q = [Quote("국내", "코스피", "", 1, 1, -1.16), Quote("국내", "코스닥", "", 1, 1, 2.27), Quote("미국", "S&P500", "", 1, 1, -0.6), Quote("미국", "나스닥", "", 1, 1, -0.7)]
        out = self.bc.summary_fill([{"text": "코스피 하락", "refs": []}], q, {"반도체": -0.8, "바이오": 3.8, "방산": -1.0, "로봇": 0.1}, False)
        self.assertEqual(len(out), 3)
        self.assertIn("가장 강한 곳은 바이오(+3.80%), 가장 약한 곳은 방산(-1.00%)", out[1]["text"])
        self.assertEqual(len(self.bc.summary_fill([{"text": "x", "refs": []}] * 3, q, {}, False)), 3)

    def test_edge_verdict(self):
        import render
        t = {"days": 17, "need": 20, "active": False, "weights": {}}
        html = lambda d: render.render_perf({"days": 18, "tune": {**t, "edge": {"diff": d, "se": 0.5, "n": 17}}})
        self.assertIn("증거는 아직 없음", html(0.3))
        self.assertIn("우연으로 보기 어려운", html(-1.4))

    def test_market_text_split_by_country(self):
        from sources import Quote
        kr = Quote("국내", "코스피", "", 5328.41, 104.0, 2.0); kr.as_of = NOW
        us = Quote("미국 업종", "바이오(XBI)", "$", 100.0, -1.8, -1.76); us.as_of = NOW - timedelta(hours=9)
        text, older = briefing._market_text([kr, us], ("2026-12-08", {"바이오": 3.29}))
        self.assertTrue(older)
        self.assertIn("국내 업종 (12/8 종가, 업종 ETF): 바이오 +3.29%", text)
        self.assertIn("- 미국 업종 ETF", text)

    def test_kr_live_market_is_not_closed(self):
        from sources import Quote
        now = datetime(2026, 12, 22, 11, 51)
        kr = Quote("국내", "코스피", "", 5196.77, -93.0, -1.77); kr.as_of = now - timedelta(minutes=2)
        self.assertTrue(briefing.kr_live([kr], now))
        self.assertFalse(briefing.kr_live([kr], now.replace(hour=16)))
        kr.as_of = now - timedelta(days=1)   # 휴장일: 시세가 전날 것
        self.assertFalse(briefing.kr_live([kr], now))
        kr.as_of = now
        text, _ = briefing._market_text([kr], ("2026-12-21", {"반도체": 3.27}), True)
        self.assertIn("장중, 아직 마감 전", text)
        self.assertTrue(self.bc.closed_while_live("코스피·코스닥 모두 전일 대비 하락 마감했으며, 반도체도 약세"))
        self.assertFalse(self.bc.closed_while_live("다우·S&P·나스닥 모두 상승 마감했습니다."))
        self.assertFalse(self.bc.closed_while_live("코스피가 장중 1.77% 하락 중임"))

    def test_fx_is_written_by_rule(self):
        from sources import Quote
        self.assertIn("수출주에는 불리, 수입·항공에는 유리", self.bc.fx_line(self.q))
        self.assertIn("수출주에는 유리, 수입·항공에는 부담", self.bc.fx_line([Quote("환율", "원/달러", "원", 1318.0, 3.0, 0.21)]))
        self.assertEqual(self.bc.fx_line([Quote("환율", "원/달러", "원", 1318.0, 0.1, 0.01)]), "")
        for t in ("특히 자동차·조선 등 수출주 섹터는 오늘 2.54% 상승했지만, 원화 약세가 지속될 경우 마진 압박이 우려됩니다.",
                  "원/달러 상승에 따른 원화 약세가 지속될 경우 수출주 마진 압박과 함께 항공·운송 섹터의 추가 하락 가능성",
                  "“원/달러가 올랐는데, 우리 수출주에 어떤 영향이 있나요?”"):
            self.assertEqual(self.bc.effect_key(t), "원화", t)
        self.assertTrue(self.bc.against_article(
            "2차전지·전기차 섹터는 전일 대비 8.18% 상승했으며, 이는 현대차의 CATL 사용 확대와 같은 공급계약 소식이 투자심리를 자극했기 때문입니다.",
            ["현대차마저 CATL 쓰니… K-배터리, 내년에도 전기차 ‘보릿고개’ 우려"]))
        self.assertTrue(self.bc.against_article(
            "2차전지·전기차 상승은 현대차·CATL 공급 이슈와 에코프로비엠 외국인·기관 순매수 등 국내 모멘텀 재료가 작용했음",
            ["[장중수급포착] 에코프로비엠, 외국인/기관 동시 순매수… 주가 +7.92%", "현대차마저 CATL 쓰니… K-배터리, 내년에도 전기차 ‘보릿고개’ 우려"]))

    def test_effect_key(self):
        a, b = "원/달러 0.21% 상승으로 원화 약세, 수출주에 유리 흐름", "원화 약세가 지속돼 수출주에 유리할 가능성 주시"
        self.assertTrue(self.bc.effect_key(a))
        self.assertEqual(self.bc.effect_key(a), self.bc.effect_key(b))
        self.assertEqual(self.bc.effect_key("반도체 수출이 늘어 긍정적"), "")

    def test_rewrite_once_with_reasons(self):
        """틀린 문장이 있으면 이유를 알려 한 번 다시 쓰게 하고, 실수는 기록에 남김."""
        import groq
        import os
        import tempfile
        head = "## 오늘 시장 3줄 요약\n- 코스피가 0.34% 내렸음 [시세]\n- 다우가 0.76% 내렸음 [시세]\n- {}\n## 고객 질문\nQ: 왜 내렸나요?\nA: 연준 금리 인상 전망이 부담입니다 [1]."
        replies = [head.format("연준 금리 인상은 성장주에 호재임 [1]"), head.format("연준 금리 인상은 성장주에 부담임 [1]")]
        calls = []
        old_chat, old_items = groq.chat, briefing._items
        groq.chat = lambda m, *a, **k: (calls.append(m), replies[len(calls) - 1])[1]
        briefing._items = lambda *a, **k: ("1. 연준 금리 인상 전망", {1: "id1"}, {"id1": {"o": "언론", "t": "연준 금리 인상 전망", "u": ""}})
        os.environ.setdefault("GROQ_API_KEY", "x")
        try:
            with tempfile.TemporaryDirectory() as d:
                b, _, _ = briefing.make_briefing(Path(d) / "b.json", [], {}, self.q, NOW, False)
        finally:
            groq.chat, briefing._items = old_chat, old_items
        self.assertEqual(len(calls), 2)
        self.assertIn("성장주·바이오에 부담", calls[1][-1]["content"])
        self.assertIn("부담", b["sections"][0]["lines"][2]["text"])
        self.assertEqual(b["dropped"], {"영향이 거꾸로": 1})


class SectorSignals(unittest.TestCase):
    def test_no_lookahead(self):
        """국내 장이 열리기 전에 끝난 해외 거래일만 씀."""
        import signals
        from datetime import date
        d = [date(2026, 12, x) for x in (1, 2, 3, 4)]
        us = {d[0]: 2.0, d[1]: -3.0, d[2]: 1.5}
        kr = {d[0]: 0.1, d[1]: 1.0, d[2]: -1.0, d[3]: 0.5}
        self.assertEqual(signals.grade([us], [1], [kr]), [(d[1], 2.0, 1.0), (d[2], -3.0, -1.0), (d[3], 1.5, 0.5)])

    def test_last_day_never_goes_back(self):
        import json, signals, tempfile
        from datetime import date
        from pathlib import Path
        from unittest import mock
        days = [date(2026, 12, x) for x in (24, 28, 29, 30)]
        candles = lambda n: [(d, 100.0, 100.0 + i) for i, d in enumerate(days[:n])]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "signals.json"
            with mock.patch.object(signals, "_candles", lambda s, span: candles(4)):
                signals.update(p, datetime(2026, 12, 30, 19, 43), False)
            with mock.patch.object(signals, "_candles", lambda s, span: candles(3)):
                out, _ = signals.update(p, datetime(2026, 12, 31, 0, 10), False)
            self.assertEqual(signals.local_moves(out)[0], "2026-12-30")
            self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["stamp"], "")   # 다음 전체 수집에서 다시 채점

    def test_judge(self):
        import signals
        from datetime import date
        day = date(2026, 1, 1)
        good = [(day, 1.5, 1.0)] * 30 + [(day, 1.5, -1.0)] * 10
        coin = [(day, 1.5, 1.0)] * 20 + [(day, 1.5, -1.0)] * 20
        strong = coin + [(day, 2.5, 1.0)] * 10 + [(day, 2.5, -1.0)] * 2 + [(day, -1.5, 1.0)] * 10
        self.assertEqual(signals.judge(good)["thr"], signals.BASE)
        self.assertIsNone(signals.judge(coin)["thr"])
        self.assertEqual(signals.judge(strong)["thr"], signals.HIGH)
        self.assertEqual(signals.judge(coin[:10])["thr"], signals.BASE)   # 표본이 적으면 안 건드림
        self.assertEqual(signals.label(3.0, None), "중립")


class Crypto24h(unittest.TestCase):
    """비트코인: UTC 자정 대비 +1.6%로 '우호'가 뜨던 문제 → 24시간 전 대비."""

    def test_pct_24h(self):
        import sources
        now = 1_800_000_000
        ts = [now - 86400 - 1800, now - 86400 + 1800, now - 3600]
        self.assertAlmostEqual(sources.pct_24h(ts, [45000, 45100, 43000], now, 43800), (43800 / 45000 - 1) * 100, places=3)
        self.assertIsNone(sources.pct_24h([now - 3600], [43000], now, 43800))   # 24시간 전 값 없음


class BigEvents(unittest.TestCase):
    """2027-01-02 이란 공습 재개 기사가 수십 줄로 나뉘고, 지난해 기사가 오늘 1위권에 오른 일."""
    T = datetime(2027, 1, 2, 7, 40, tzinfo=KST)

    def one(self, title, outlets=("연합뉴스",), minutes=0, via="RSS", summary="", checked=""):
        t = self.T + timedelta(minutes=minutes)
        arts = [Article(title=title, summary=summary, url=f"https://e.com/{title}{o}", outlet=o, published=t, via=via, checked=checked) for o in outlets]
        return Story(articles=arts, first_published=t, latest_published=t)

    def iran(self):
        return [self.one("[속보] 미, 이스라엘과 함께 이란 표적 공습", ("연합뉴스", "뉴시스", "뉴스1")),
                self.one('[속보] "트럼프, 이란 공습 재개 결정"', ("KBS", "SBS", "뉴시스"), 10),
                self.one("이란, 중동 미군기지 향해 미사일 보복", ("YTN", "MBC"), 80),
                self.one("국제유가 100달러 넘나…이란 공습에 급등", ("한국경제", "매일경제"), 120),
                self.one("산업부, 중동 사태에 최고가격제 재도입 검토", ("연합뉴스",), 300)]

    def test_one_row_with_subs(self):
        from bigevents import merge_big
        before = self.one("트럼프, 이란 공습 검토…유가 7% 급등", ("조선일보",), -600)
        other = self.one("SK하이닉스 신년사 발표", ("한국경제",), 60)
        out = merge_big(self.iran() + [before, other])
        big = [s for s in out if s.big]
        self.assertEqual(len(big), 1)
        self.assertEqual(len(out), 3)   # 공습 전날 기사·다른 사건은 따로
        self.assertEqual(len(big[0].outlets), 9)   # 겹치는 언론사는 한 번만
        self.assertEqual(big[0].lead.title, "미, 이스라엘과 함께 이란 표적 공습")
        self.assertTrue({"보복·확전", "유가·물류", "정부 대응"} <= {n for n, _ in big[0].big["subs"]})

    def test_few_outlets_not_big(self):
        from bigevents import merge_big
        self.assertFalse([s for s in merge_big(self.iran()[:1]) if s.big])

    def test_index_days_not_merged(self):
        from process import merge_events
        a = self.one("코스피 급락 마감", minutes=-600)
        b = self.one("코스피 장중 하락", minutes=60)
        c = self.one("이틀 새 18% 폭락했던 코스피…지난해 악몽 되풀이?", minutes=90)
        self.assertEqual(len(merge_events([a, b, c])), 3)

    def test_stale_titles(self):
        from pubdate import stale_title
        t = datetime(2027, 1, 1, 19, 41, tzinfo=KST)
        for x in ("'검은 목요일'에 패닉…코스피·코스닥, 7%대 급락 마감(종합)", "코스피 상승 마감", "[ET특징주]NC, 성장 둔화 우려에 하락세",
                  "15일 코스피는 전 거래일보다 121.20(2.36%) 하락한 5010."):
            self.assertTrue(stale_title(x, t), x)
        for x in ("뉴욕증시 하락 마감", "코스피 5000선 시험대…첫 증시 전망"):
            self.assertFalse(stale_title(x, t), x)
        self.assertFalse(stale_title("코스피 1.16% 하락 마감", datetime(2026, 12, 30, 16, 0, tzinfo=KST)))
        self.assertFalse(stale_title("코스피 1.16% 하락 마감", datetime(2026, 12, 31, 6, 0, tzinfo=KST)))

    def test_google_time_replaced(self):
        import pubdate
        g = self.one("국채금리 급등", ("매일경제",), via="구글").articles[0]
        r = self.one("국채금리 급등", ("매일경제",), -300).articles[0]
        x = self.one("어디에도 없는 기사", ("매일경제",), via="구글").articles[0]
        pubdate.verify([g, r, x], self.T, self.T - timedelta(hours=24), quick=True)
        self.assertEqual((g.published, g.checked, x.checked), (r.published, "ok", "no"))
        got = pubdate.parse_listing("<url><n:news><n:publication_date><![CDATA[2027-01-02T09:05:57.883Z]]></n:publication_date>"
                                    "<n:title><![CDATA[국채 금리 &quot;급등&quot;]]></n:title></n:news></url>")
        self.assertEqual(got["국채금리급등"][0], datetime(2027, 1, 2, 18, 5, 57, 883000, tzinfo=KST))

    def test_ranking(self):
        from bigevents import merge_big
        from process import tag_and_score
        big = next(s for s in merge_big(self.iran()) if s.big)
        leak = self.one("볼보코리아 고객 개인정보 해킹 유출 가능성", tuple(f"언론{i}" for i in range(10)))
        rate = self.one("연준, 기준금리 0.25%p 인상", ("연합뉴스", "한국경제", "KBS"))
        unsure = self.one("연준, 기준금리 0.5%p 인상", ("연합뉴스", "한국경제", "KBS"), via="구글", checked="no")
        for s in (big, leak, rate, unsure):
            tag_and_score(s, self.T + timedelta(hours=6))
        self.assertEqual(big.score_parts["시장 전체"], 0)   # 9곳뿐이면 시장 전체 사건으로 보지 않음
        big.articles += self.one("미, 이란 공습", tuple(f"매체{i}" for i in range(8))).articles
        tag_and_score(big, self.T + timedelta(hours=6))
        self.assertGreater(big.score, rate.score)
        self.assertGreater(rate.score, leak.score)
        self.assertAlmostEqual(rate.score - unsure.score, 6.0)


class StockTail(unittest.TestCase):
    def test_tail(self):
        from stocks import StockMatcher
        m = StockMatcher([{"name": n, "code": c, "market": "코스닥"} for n, c in
                          (("아스트", "067390"), ("하이브", "352820"), ("카카오게임즈", "293490"), ("현대자동차", "005380"), ("SK하이닉스", "000660"))])
        names = lambda t: [n for n, _, _ in m.find(t)]
        self.assertEqual(names("아스트라제네카, 美 리듬 112억달러에 인수"), [])
        self.assertEqual(names("하이브리드차 판매 급증"), [])
        self.assertEqual(names("아스트, 항공기 부품 수주"), ["아스트"])
        self.assertEqual(names("카카오게임즈에서 신작 출시"), ["카카오게임즈"])
        self.assertEqual(names("현대차그룹주 강세, 현대차마저 CATL"), ["현대차"])
        self.assertEqual(names("SK하이닉스가 양산"), ["SK하이닉스"])

    def test_bad_news(self):
        from momentum import _CAT_RE, bad_news
        for t in ("인보사 美 임상 두 번 모두 실패… 코오롱티슈진 존립 기로", "네오위즈 ‘피망’ 해킹으로 회원 5만7000명 개인정보 유출",
                  "LG엔솔, 해킹에 전 세계 15개 공장 멈췄다"):
            self.assertTrue(bad_news(t), t)
        for t in ("통신사 해킹에 보안주 강세", "올릭스, 황반변성 치료제 미국 임상 2a상 승인", "에이직랜드, 유상증자 철회"):
            self.assertFalse(bad_news(t), t)
        self.assertFalse(_CAT_RE["승인"].search('카카오, AI 안전 기준 강화…"결제·계약 전 사람 승인 필수"'))
        self.assertTrue(_CAT_RE["승인"].search("JW중외제약, 비만치료제 3상 임상계획 승인"))


class Basis(unittest.TestCase):
    def test_basis(self):
        from render import brief_basis
        self.assertEqual(brief_basis({"date": "2027-01-02", "at": "20:12"}), "국내 12/30 종가 기준")
        self.assertEqual(brief_basis({"date": "2027-01-05", "at": "08:09"}), "국내 1/4 종가 기준")

    def test_stale_hidden(self):
        from render import render_brief_board
        from sources import KST, Quote
        q = Quote("금리", "미 국채 2년", "%", 4.82, None, None, datetime(2026, 12, 21, tzinfo=KST))
        q.flags.append("stale")
        self.assertEqual(render_brief_board([q]), "")


class Today(unittest.TestCase):
    def test_page(self):
        from process import Story
        from render import render_today
        from sources import Article, KST
        now = datetime(2027, 1, 5, 8, 9, tzinfo=KST)
        s = Story([Article("한은, 기준금리 동결", "", "https://a/1", "연합뉴스", now, "RSS")], now, now)
        s.stock_related, s.score = True, 9.0
        brief = {"date": "2027-01-05", "at": "08:09", "sections": [{"title": "오늘 시장 3줄 요약", "lines": [{"text": "코스피 상승 마감함.", "refs": []}]}]}
        page = render_today(brief, [s], [], [], now, now.isoformat())
        for w in ("한은, 기준금리 동결", "https://a/1", "국내 1/4 종가 기준", "코스피 상승 마감함."):
            self.assertIn(w, page)
        self.assertNotIn("../", page)
        hot = [{"theme": "로봇", "names": ["가"], "day": "2027-01-04", "links": [("가 20% 급등", "https://a/2")]}]
        self.assertIn("가 20% 급등", render_today(brief, [s], [], [], now, now.isoformat(), hot))
        self.assertNotIn("<script", page)
        self.assertIn("한은", render_today(None, [s], [], [], now, ""))


def _st(title, outlets, t, score=1.0, rel=True):
    s = Story([Article(title, "", f"https://{o}/{title}", o, t, "RSS") for o in outlets], t, t)
    s.stock_related, s.score = rel, score
    return s


class RankCheck(unittest.TestCase):
    def test_grades(self):
        import tempfile, rankcheck as R
        t = datetime(2027, 1, 4, 8, 0, tzinfo=KST)
        few, many = ["가", "나"], [f"언론{i}" for i in range(8)]
        filler = [_st(f"채움{i}", ["다"], t, 50 - i) for i in range(12)]
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "r.json"
            R.update(p, [_st("원래 있던 것", few, t)], t)                                  # 첫 실행 것은 채점 안 함
            R.update(p, [_st("맞힘", few, t, 99), _st("묻힘", few, t, 1), _st("늦음", many, t, 98), *filler], t + timedelta(hours=1))
            R.update(p, [_st("맞힘", few + many, t, 99), _st("묻힘", few + many, t, 97), _st("늦음", many, t, 98), _st("원래 있던 것", few + many, t, 96)], t + timedelta(hours=5))
            got = R.update(p, [_st("맞힘", few + many, t, 99)], t + timedelta(hours=26))
            self.assertEqual((got["grown"], got["hit"], got["late"]), (2, 1, 1))           # 퍼진 뒤 순위가 오른 '묻힘'은 맞힌 것이 아님
            self.assertEqual(json.loads(p.read_text(encoding="utf-8"))["days"]["2027-01-04"]["miss"][0]["t"], "묻힘")
            again = R.update(p, [_st("맞힘", few + many, t, 99)], t + timedelta(hours=52))
            self.assertEqual(again["grown"], 2)                                            # 오래 남아 있어도 두 번 세지 않음


class Health(unittest.TestCase):
    def test_check(self):
        import tempfile, health as H
        t = datetime(2027, 1, 4, 8, 0, tzinfo=KST)
        big = _st("큰 뉴스", [f"언론{i}" for i in range(9)], t)
        small = _st("작은 뉴스", ["가"], t)
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "h.json"
            h = lambda k: t + timedelta(hours=k)
            for k in (0, 1, 2):
                self.assertEqual(H.check(p, [big, small], 1000, True, h(k)), [])
            self.assertEqual(H.check(p, [big], 600, True, h(3)), [])                        # 조금 준 것은 정상
            self.assertIn("기사 수 급감", H.check(p, [big], 300, True, h(3))[0])
            self.assertEqual(H.check(p, [big], 300, False, h(3)), [])                       # 전체 수집과 섞어 비교하지 않음
            self.assertIn("큰 뉴스 1건 빠짐", H.check(p, [small], 1000, True, h(4))[0])
            self.assertIn("큰 뉴스 1건 빠짐", H.check(p, [small], 1000, True, h(5))[0])       # 돌아올 때까지 계속 알림
            self.assertEqual(H.check(p, [small], 1000, True, h(23)), [])                    # 시간이 지나 빠진 것은 정상


class AgedOut(unittest.TestCase):
    def test_keep(self):
        from archive import aged_out
        row = lambda t, f, n: {"title": t, "url": "https://a/" + t, "first": f, "outlets": n}
        old = {"date": "2027-01-02", "top": [row("저녁", "01/01 21:01", 11), row("작은", "01/01 21:01", 2), row("묶임", "01/02 10:00", 9), row("남음", "01/01 21:30", 8)]}
        now = datetime(2027, 1, 2, 21, 3, tzinfo=KST)
        got = aged_out(old, [row("남음", "01/01 21:30", 8)], now)
        self.assertEqual([r["title"] for r in got], ["저녁"])
        again = aged_out({"date": "2027-01-02", "top": [], "aged": got}, [], now)   # 다음 수집에도 유지
        self.assertEqual([r["title"] for r in again], ["저녁"])


class Weekend(unittest.TestCase):
    def test_since_close(self):
        import tempfile, weekend, briefing as B
        top = [{"title": t, "url": "https://a/" + str(i), "outlet": "연합뉴스", "first": f, "outlets": n, "lead": ""} for i, (t, f, n) in enumerate((
            ("[속보] 트럼프, 정제 구리에 15% 관세｜코너", "12/31 12:34", 14), ("[뉴욕증시] 사흘째 하락", "12/31 06:23", 8), ("작은 소식", "12/31 10:00", 2),
            ("장 마감 전 소식 발표", "12/30 10:00", 9), ("미국 공장 지으면 10% 우대관세", "01/03 21:00", 11)))]
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "2027-01-03.json").write_text(json.dumps({"date": "2027-01-03", "top": top}), encoding="utf-8")
            f = lambda *a: [r["title"] for r in weekend.since_close(Path(tmp), datetime(*a, tzinfo=KST), [])]
            self.assertEqual(f(2027, 1, 4, 8, 10), ["트럼프, 정제 구리에 15% 관세"])   # 24시간 안의 것은 본 목록에 있음
            big = Story([Article("미국, 이란 공습", "", "u", "연합뉴스", datetime(2027, 1, 4, 7, 0, tzinfo=KST), "RSS")], datetime(2027, 1, 4, 7, 0, tzinfo=KST), datetime(2027, 1, 4, 7, 0, tzinfo=KST))
            big.big = {"key": "전쟁:이란", "subs": []}
            self.assertEqual(len(weekend.since_close(Path(tmp), datetime(2027, 1, 4, 8, 10, tzinfo=KST), [big])), 1)
            self.assertEqual(f(2027, 1, 5, 8, 10), [])                                  # 평일 아침에는 비움
            t = datetime(2027, 1, 4, 7, 0, tzinfo=KST)
            dup = Story([Article("구리 관세 폭탄에 전선주 들썩", "", "u1", "연합뉴스", t, "RSS"), Article("트럼프, 정제 구리에 15% 관세 부과", "", "u2", "한국경제", t, "RSS")], t, t)
            self.assertEqual(weekend.since_close(Path(tmp), datetime(2027, 1, 4, 8, 10, tzinfo=KST), [dup]), [])   # 본 목록에 있으면 또 보여주지 않음
            items, refs, src = B._items([], {}, since=weekend.since_close(Path(tmp), datetime(2027, 1, 4, 8, 10, tzinfo=KST), []))
        self.assertIn("1. 트럼프, 정제 구리에 15% 관세 (12/31 · 14곳 보도)", items)
        self.assertEqual(src[refs[1]]["u"], "https://a/0")


class ExportControl(unittest.TestCase):
    def test_merge(self):
        from process import merge_events
        t = datetime(2027, 1, 2, 11, 0, tzinfo=KST)
        st = lambda x, h: Story([Article(x, "", "https://a/" + x[:12], "연합뉴스", t + timedelta(hours=h), "RSS")], t + timedelta(hours=h), t + timedelta(hours=h))
        out = merge_events([st("美, 대중 반도체 수출통제 강화 임박…장비 기술지원도 제한", 0), st("美, 중국 겨냥 AI 칩 수출통제법 발효… 트럼프 거부권 기한 만료", 4),
                            st("中, 美 반도체 수출통제에 보복 예고", 5), st("美 대중 수출통제 여파…국내 장비주 약세", 5)])
        self.assertEqual(len(out), 3)
        self.assertIn("발효", out[0].lead.title)


class NotNow(unittest.TestCase):
    def test_outlook_not_merged(self):
        from process import Story, merge_events
        from sources import Article, KST
        t = datetime(2027, 1, 2, 7, 0, tzinfo=KST)
        st = lambda x, h: Story([Article(x, "", "https://a/" + x[:9], "연합뉴스", t + timedelta(hours=h), "RSS")], t + timedelta(hours=h), t + timedelta(hours=h))
        self.assertEqual(len(merge_events([st("엔비디아 65% 폭락·유가 30달러 경고…낙관론 뒤덮은 월가 '4대 뇌관'", 0),
                                           st("‘젠슨황 스캔들’에 44% 폭락한 엔비디아…“올해 66% 상승” 전망, 왜?", 3)])), 2)
        self.assertEqual(len(merge_events([st("엔비디아 7% 급락…반도체 동반 약세", 0), st("엔비디아 주가 폭락에 나스닥 휘청", 1)])), 1)


class OtherTitle(unittest.TestCase):
    def test_other(self):
        from process import Story
        from render import other_title
        from sources import Article, KST
        t = datetime(2027, 1, 2, 10, 0, tzinfo=KST)
        art = lambda o, x: Article(x, "", "https://a/" + o, o, t, "구글")
        s = Story([art("연합뉴스", "트럼프, 미국에 車공장 신·증설하는 기업에 '10% 우대관세'"), art("MBC", "트럼프, 미국에 자동차 공장 신·증설하는 기업에 '10% 우대관세'"),
                   art("중앙일보", "트럼프 “美 공장 늘리면 車 관세 10%로 인하”…현대차 수혜 주목")], t, t)
        self.assertTrue(other_title(s).startswith("중앙일보:"))
        self.assertEqual(other_title(Story(s.articles[:2], t, t)), "")


class Movers(unittest.TestCase):
    """크게 움직인 시세와 이유 기사 짝짓기."""

    def test_direction(self):
        from movers import same_way
        for t, name, up, want in (("국제유가 3% 급락…美 원유재고 급증에 중동 긴장에도 하락", "WTI", False, True),
                                  ("국제유가 3% 급락…美 원유재고 급증", "WTI", True, False),
                                  ("미국, 구리 수입품 관세 부과 발표에 구리 가격 급등", "구리", True, True),
                                  ("코스피 배당락에 1%대 하락 전망", "코스피", False, False),
                                  ("미 국채가 약세…유가 상승에 인플레 경계", "미 국채 10년", True, True)):
            self.assertEqual(same_way(t, name, up), want, t)

    def test_not_after_event(self):
        from movers import find
        from sources import KST, Quote
        q = Quote("유가", "WTI", "$", 80.64, 4.28, 5.61); q.as_of = datetime(2027, 1, 1, 7, 0, tzinfo=KST)
        def item(t, when):
            return {"t": t, "u": "https://a/1", "o": "연합뉴스", "n": 1, "at": when}
        late = item("이란 공습에 국제유가 급등…100달러 우려", datetime(2027, 1, 1, 12, 0, tzinfo=KST))
        before = item("국제유가 5% 급등…호르무즈 긴장 고조", datetime(2027, 1, 1, 6, 30, tzinfo=KST))
        event = datetime(2027, 1, 1, 9, 0, tzinfo=KST)
        self.assertEqual(find(q, [late, before], event)["t"], before["t"])
        self.assertIsNone(find(q, [late], event))

    def test_copper_outlier(self):
        import signals
        from sources import Quote
        got = {s: v for s, v, _ in signals.today([Quote("원자재", "구리", "$", 6.0, 0.59, 10.9)], {"sectors": {}})}
        self.assertEqual(got["전선·비철금속"], "중립")


class FxTheme(unittest.TestCase):
    def test_fix(self):
        from foreign import fix_theme
        for theme, title, want in (("방산", "중동 전역 항공편 운항 차질", "항공"), ("전력기기", "이란 재차 공습으로 국제유가 상승", "정유"),
                                   ("전력기기", "사우디, 미사일 요격", ""), ("전력기기", "데이터센터 전력 수요 급증", "전력기기"),
                                   ("방산", "폴란드, K2 전차 추가 구매", "방산"), ("반도체", "유가 상승에도 엔비디아 강세", "반도체"), ("1", "x", ""), ("", "유가", "")):
            self.assertEqual(fix_theme(theme, title), want, title)


class Calendar(unittest.TestCase):
    def test_fixed(self):
        import tempfile
        import calendar_us as c
        from datetime import date
        from sources import KST
        self.assertEqual(c.expiry(2027, 1), date(2027, 1, 14))
        self.assertEqual(c.expiry(2027, 9), date(2027, 9, 9))
        with tempfile.TemporaryDirectory() as tmp:
            got, _ = c.update_calendar(Path(tmp) / "c.json", datetime(2027, 1, 7, 9, 0, tzinfo=KST), True)
        names = [(e["ko"], e["at"].day) for e in got]
        self.assertIn(("미국 고용지표(비농업 고용·실업률)", 8), names)
        self.assertIn(("한국은행 금통위 기준금리 결정", 14), names)


class Feature(unittest.TestCase):
    """기획·전망 기사는 핵심에서 내리고, 새로 정해진 일은 올림 (2027-01-02)."""

    def story(self, title, n=1):
        from process import Story
        from sources import Article, KST
        t = datetime(2027, 1, 2, 10, 0, tzinfo=KST)
        return Story([Article(title, "", f"https://a/{i}", f"매체{i}", t, "RSS") for i in range(n)], t, t)

    def test_feature(self):
        from process import is_feature
        for t in ("23조원 기술수출 잭팟에도 주가 38% 폭락…K바이오, 올해는 다를까", "AI 반도체 특수 더 간다 [비즈360]",
                  "본업 망했는데 주가 폭등한 이유", "새해 '삼전·닉스'는 과연?··\"AI '묻지마 투자'는 끝\"", "삼성·SK 물밑 영업전 [CES 2027 프리뷰②]"):
            self.assertTrue(is_feature(self.story(t)), t)
        for t in ("美, 중국 겨냥 AI 칩 수출통제법 발효… 트럼프 거부권 기한 만료", "[속보] 안보실 필요 조치 지속", "[단독] 삼성전자, HBM 공급 계약 체결",
                  "테슬라, 휴머노이드 로봇 '옵티머스' 3세대 공개"):
            self.assertFalse(is_feature(self.story(t)), t)
        self.assertFalse(is_feature(self.story("엔비디아 급락한 이유", 6)))   # 여러 곳이 다루면 사건

    def test_pb_targets(self):
        from pb import factor_dir, off_target, FACTORS
        self.assertTrue(off_target("금리", "中경제, '추락 신호' 경고…국채금리, 대출증가세 '하락'"))
        self.assertFalse(off_target("금리", "한은 기준금리 인하, 일본은 동결"))
        self.assertIsNone(FACTORS["관세"][0].search("외국인 '232조' 매도 폭탄 버티다 무너진 코스피"))   # 금액
        self.assertEqual(factor_dir("지정학", "러·우크라 새해 휴전 종료…상대방 수천차례 휴전 위반 주장"), 1)
        self.assertEqual(factor_dir("지정학", "러·우크라 휴전 합의"), -1)

    def test_bad_news_not_momentum(self):
        from momentum import EXCLUDE, EXCLUDE_OK
        bad = lambda t: bool(EXCLUDE.search(EXCLUDE_OK.sub("", t)))
        self.assertTrue(bad("네오위즈 '피망' 해킹으로 회원 5만7000명 개인정보 유출"))
        self.assertFalse(bad("잇단 해킹에 보안주 수주 기대"))

    def test_samsung_sk(self):
        from stocks import expand
        self.assertIn("SK하이닉스", expand("AI 반도체 특수 더 간다…삼성·SK 증설 가속"))
        self.assertNotIn("SK하이닉스", expand("삼성·SK 총수, 신년 회동"))

    def test_why_line(self):
        from render import why_line
        self.assertEqual(why_line("", [["숫자가 다른 문장", True], ["맞는 문장", False]]), "맞는 문장")
        self.assertEqual(why_line("", None), "")
        self.assertEqual(why_line("정부가 24시간 점검체계를 가동하고 있다고 밝혔다. 이어 말했다.", None), "정부가 24시간 점검체계를 가동하고 있다고 밝혔다.")

    def test_summary_date(self):
        from summarize import unverified
        src = "119대 의회가 3일 낮 12시 출범. 2024년 선거. 3월 회의는 19일."
        self.assertEqual(unverified(["2024년 3월 19일 의회가 3일 출범한다."], src), [0])
        self.assertEqual(unverified(["의회가 3일 낮 12시 출범한다."], src), [])


class GeminiRetry(unittest.TestCase):
    def test_busy_then_ok(self):
        import groq, os, urllib.error
        calls = []
        def fake(url, key, payload, timeout):
            calls.append(payload["model"])
            if len(calls) < 3:
                raise urllib.error.HTTPError(url, 503, "busy", {}, None)
            return {"choices": [{"message": {"content": "답"}}]}
        keep = groq._post, groq.RETRY_WAIT, os.environ.get("GEMINI_API_KEY"), dict(groq.USAGE)
        groq._post, groq.RETRY_WAIT, os.environ["GEMINI_API_KEY"] = fake, 0, "x"
        try:
            self.assertEqual(groq._gemini("brief", [], 10, 0, 5), "답")
            self.assertEqual(len(set(calls)), 1)             # 같은 모델로 다시
            self.assertIn("HTTP 503", groq.FAILS[-1])
            groq.SPENT[0] = groq.GEMINI_BUDGET + 1
            self.assertIsNone(groq._gemini("brief", [], 10, 0, 5))   # 시간을 다 쓰면 Groq로 넘김
            groq.SPENT[0] = 0.0
            groq._post = lambda url, key, p, timeout: {"choices": [{"finish_reason": "length" if p["model"] == groq.GEMINI_MODELS["brief"][0] else "stop",
                                                                   "message": {"content": p["model"]}}]}
            self.assertEqual(groq._gemini("brief", [], 10, 0, 5), groq.GEMINI_MODELS["brief"][1])   # 잘린 답은 버리고 다음 모델
        finally:
            groq._post, groq.RETRY_WAIT = keep[0], keep[1]
            groq.USAGE.clear(); groq.USAGE.update(keep[3]); groq.FAILS.clear(); groq.DEAD.clear(); groq.SPENT[0] = 0.0
            if keep[2] is None:
                del os.environ["GEMINI_API_KEY"]
            else:
                os.environ["GEMINI_API_KEY"] = keep[2]


class BriefTable(unittest.TestCase):
    """'금리 변동이 없는데'라고 썼지만 미 10년물은 +0.14%p였던 2027-01-02 브리핑."""
    def q(self, name, v, unit=""):
        from sources import Quote
        return Quote("", name, unit, price=5.0, change=v, pct=v)

    def setUp(self):
        self.quotes = [self.q("미 국채 10년", 0.144, "%"), self.q("WTI", 5.61, "$"), self.q("코스피", -1.16),
                       self.q("코스닥", 2.27), self.q("S&P500", -0.90), self.q("나스닥", -0.96), self.q("원/달러", -0.51, "원")]

    def test_against_table(self):
        import brief_check as bc
        for t in ("금리 변동이 없는데 성장주에 어떤 영향을 줄까요?", "국제유가 하락으로 항공 업종에 유리함", "코스피는 보합으로 마감함", "미국 금리가 안정적임"):
            self.assertTrue(bc.against_table(t, self.quotes), t)
        for t in ("미 10년물 금리 상승은 성장주에 부담", "금리가 내리면 성장주에 유리", "유가 하락 시 항공 업종에 유리", "코스피 상승 가능성은 반도체에 달림",
                  "국고채 금리는 변동이 없음", "유가 급등에도 코스닥은 상승", "원/달러: 원화 강세가 이어짐", "코스피 하락에도 코스닥은 상승"):
            self.assertFalse(bc.against_table(t, self.quotes), t)

    def test_quote_before_event(self):
        import brief_check as bc
        start = datetime(2027, 1, 2, 7, 45, tzinfo=KST)
        for q in self.quotes:
            q.as_of = start - timedelta(hours=25)
        for t in ("미국과 이스라엘의 대이란 공습 시작으로 WTI가 80.64달러(+5.61%)로 급등함", "나스닥(-0.96%)은 중동 군사 충돌 재개 영향으로 하락 마감함",
                  "대이란 공습으로 국제유가가 급등해 정유 업종 확인 필요"):
            self.assertTrue(bc.quote_before_event(t, self.quotes, start), t)
        for t in ("이란의 보복 예고로 유가 급등 위험이 상존함", "이란 공습 재개가 국제 유가를 추가 상승시켜 운송 비용을 압박할 위험이 있습니다.", "공습 검토 소식에 유가가 5.61% 급등함", "WTI는 5.61% 상승함", "미, 이스라엘과 함께 이란 표적 공습"):
            self.assertFalse(bc.quote_before_event(t, self.quotes, start), t)
        for q in self.quotes:
            q.as_of = start + timedelta(hours=50)
        self.assertFalse(bc.quote_before_event("공습 여파로 WTI가 5.61% 급등함", self.quotes, start))

    def test_every_reason_has_lesson(self):
        """설명 없는 검사 이유가 있으면 다시 쓰게 할 때 KeyError로 수집 전체가 멈춤 (2027-01-02)."""
        import re
        import brief_check as bc
        code = Path(briefing.__file__).read_text(encoding="utf-8")
        whys = set(re.findall(r'(?:why = \(?|else )"([가-힣·][^"]+)" if (?:BANNED|_bad|any|wrong|bc\.|live|lost|not r)', code)) | {"답변 말투"}
        self.assertGreaterEqual(len(whys), 14)
        self.assertEqual(whys - set(bc.LESSONS), set())

    def test_rate_line(self):
        import brief_check as bc
        lines = []
        bc.add_lines(lines, self.quotes)
        self.assertIn("+0.14%p) 상승", lines[0]["text"])
        self.assertFalse(bc.against_table(lines[0]["text"], self.quotes))
        bc.add_lines(lines, self.quotes)
        self.assertEqual(len(lines), 2)   # 금리·환율 한 번씩만

    def test_screen_drops_outdated(self):
        import brief_check as bc
        brief = {"q": bc.snapshot(self.quotes), "sections": [
            {"title": "오늘 시장 3줄 요약", "lines": [{"text": "코스피는 1.16% 하락함", "refs": ["@시세"]}, {"text": "이란 공습 재개가 최대 변수임", "refs": ["a"]}]},
            {"title": "고객 질문", "lines": [], "qa": [{"q": "금리 변동이 없는데 성장주는요?", "a": [{"text": "x", "refs": []}]}]}]}
        now = [self.q("코스피", 0.52) if q.name == "코스피" else q for q in self.quotes]
        out = bc.screen(brief, now)
        text = " ".join(l["text"] for l in out["sections"][0]["lines"])
        self.assertNotIn("1.16", text)
        self.assertIn("이란", text)
        self.assertIn("+0.52%", text)
        self.assertEqual(len(out["sections"]), 1)

    def test_top_changed(self):
        now = NOW
        a, b = story("이란 공습 재개", outlets=9), story("연준 기준금리 인상", outlets=9)
        for i, x in enumerate(b.articles):
            x.url = f"https://b.com/{i}"
        a.score, b.score = 20, 15
        saved = {"date": now.date().isoformat(), "at": "06:30", "top": briefing.top_info(a)}
        self.assertFalse(briefing.top_changed(saved, [a, b], now))
        b.score = 20.5
        self.assertFalse(briefing.top_changed(saved, [a, b], now))   # 근소한 차이
        b.score = 25
        self.assertTrue(briefing.top_changed(saved, [a, b], now))
        self.assertFalse(briefing.top_changed({**saved, "at": "07:30"}, [a, b], now))   # 쓴 지 한 시간 안


if __name__ == "__main__":
    unittest.main()
