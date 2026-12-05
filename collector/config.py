"""수집기 설정. 소스·검색어·키워드는 여기만 고치면 됨."""

# 수집 기간: 지금부터 몇 시간 전 기사까지 받을지
WINDOW_HOURS = 24

# ---------------------------------------------------------------------------
# 1) RSS 소스 (2026-11-22 응답 확인)
#    실패한 소스는 결과 페이지 하단 '수집 상태'에 표시됨
# ---------------------------------------------------------------------------
RSS_FEEDS = [
    # (출처명, 섹션, URL)
    ("연합뉴스", "마켓+", "https://www.yna.co.kr/rss/market.xml"),
    ("연합뉴스", "경제", "https://www.yna.co.kr/rss/economy.xml"),
    ("연합뉴스", "전체", "https://www.yna.co.kr/rss/news.xml"),
    ("연합뉴스", "산업", "https://www.yna.co.kr/rss/industry.xml"),
    ("연합뉴스", "사회", "https://www.yna.co.kr/rss/society.xml"),
    ("연합인포맥스", "전체", "https://news.einfomax.co.kr/rss/allArticle.xml"),
    ("한국경제", "증권", "https://www.hankyung.com/feed/finance"),
    ("한국경제", "경제", "https://www.hankyung.com/feed/economy"),
    ("한국경제", "IT", "https://www.hankyung.com/feed/it"),
    ("한국경제", "사회", "https://www.hankyung.com/feed/society"),
    ("매일경제", "증권", "https://www.mk.co.kr/rss/50200011/"),  # 봇 차단 간헐적
    ("매일경제", "경제", "https://www.mk.co.kr/rss/30100041/"),
    ("뉴시스", "경제", "https://www.newsis.com/RSS/economy.xml"),
    ("파이낸셜뉴스", "증권", "https://www.fnnews.com/rss/r20/fn_realnews_stock.xml"),
    ("아시아경제", "증권", "https://www.asiae.co.kr/rss/stock.htm"),
    ("헤럴드경제", "경제", "https://biz.heraldcorp.com/rss/google/economy"),
    ("머니투데이", "전체", "https://rss.mt.co.kr/mt_news.xml"),  # EUC-KR (자동 처리)
    # 영문 해외 원문(CNBC·MarketWatch·WSJ 등)은 collector/foreign.py 에서 따로 수집 (국내 목록과 분리)
]

# 해외 뉴스 칸 소스 (한국어 위주). 여기서 온 기사는 '해외'로 분류
WORLD_FEEDS = [
    ("연합뉴스", "국제", "https://www.yna.co.kr/rss/international.xml"),
    ("BBC 코리아", "전체", "https://feeds.bbci.co.uk/korean/rss.xml"),
    ("한국경제", "국제", "https://www.hankyung.com/feed/international"),
    ("뉴시스", "국제", "https://www.newsis.com/RSS/international.xml"),
]
WORLD_TOP_N = 20   # 해외 칸에 보여줄 개수

# ---------------------------------------------------------------------------
# 2) 검색어 — 구글 뉴스 검색(주력, 무료)과 네이버 API(선택)가 같이 사용
# ---------------------------------------------------------------------------
# 구글 뉴스 RSS 검색: 키 불필요. 검색어당 최대 약 100건. 비공식 사용이라 형식이 바뀔 수 있음.
GOOGLE_NEWS_URL = "https://news.google.com/rss/search"

# 구글 뉴스 주요 헤드라인·분야별 피드: 검색어로 못 잡는 국내 주요 뉴스까지 전부 수집
_G = "?hl=ko&gl=KR&ceid=KR:ko"
GOOGLE_TOPIC_FEEDS = [
    ("주요 헤드라인", f"https://news.google.com/rss{_G}"),
    ("경제", f"https://news.google.com/rss/headlines/section/topic/BUSINESS{_G}"),
    ("과학·기술", f"https://news.google.com/rss/headlines/section/topic/TECHNOLOGY{_G}"),
    ("사회", f"https://news.google.com/rss/headlines/section/topic/NATION{_G}"),
    ("세계", f"https://news.google.com/rss/headlines/section/topic/WORLD{_G}"),
]


# 네이버 뉴스 검색 API (선택): NAVER_CLIENT_ID / NAVER_CLIENT_SECRET 가 있을 때만 사용.
#   신규 키는 네이버클라우드 'NAVER API HUB'에서 발급 (현재 한시적 무료).
NAVER_API = "hub"     # "hub": API 허브 키 / "legacy": 기존 개발자센터 키 (2027-06-30까지)
NAVER_MAX_PAGES = 3   # 검색어 1개당 최대 호출 수 (1회 = 100건)
NAVER_ENDPOINTS = {
    "hub": ("https://naverapihub.apigw.ntruss.com/search/v1/news",
            "X-NCP-APIGW-API-KEY-ID", "X-NCP-APIGW-API-KEY"),
    "legacy": ("https://openapi.naver.com/v1/search/news.json",
               "X-Naver-Client-Id", "X-Naver-Client-Secret"),
}

SEARCH_QUERIES = {
    "시황": ["코스피 마감", "코스닥 마감", "코스피 외국인 순매도", "코스피 외국인 순매수", "증시 전망",
            "프로그램 매매", "공매도", "사이드카", "서킷브레이커", "신용융자"],
    "특징주": ["특징주", "상한가", "급등주", "하한가", "52주 신고가", "급락 종목", "테마주"],
    "미국장": ["뉴욕증시", "나스닥 마감", "엔비디아 주가", "필라델피아 반도체지수", "빅테크 실적",
             "미국 국채 금리", "연준 금리", "FOMC", "파월", "미국 고용지표", "미국 CPI"],
    "금리·환율·원자재": ["원달러 환율", "기준금리 한국은행", "금통위", "국고채 금리", "소비자물가",
                    "수출 실적", "경상수지", "국제유가", "금값", "구리 가격", "천연가스 가격", "엔화 환율",
                    "중국 경기"],
    "정책": ["금융위원회 발표", "기획재정부 발표", "밸류업 프로그램", "상법 개정", "세제 개편",
           "예산안", "부동산 대책", "가계부채", "증시 부양책"],
    "지정학·무역": ["관세 부과", "미중 무역", "중동 정세", "러시아 우크라이나", "북한 미사일", "대만 해협",
                "반도체 수출 규제"],
    "기업": ["잠정실적", "어닝 서프라이즈", "어닝 쇼크", "단일판매 공급계약", "대규모 수주",
           "유상증자 결정", "자사주 소각", "인수합병", "기술이전 계약", "임상 결과", "공모주 청약", "신규 상장"],
    # 특정 사건이 아니라 '주가에 번질 수 있는 사회·산업 이슈' 유형으로 검색
    "사회·산업 이슈": ["흥행 돌풍", "신작 흥행", "품귀 현상", "대규모 리콜", "개인정보 유출", "해킹 피해",
                  "파업", "공장 화재", "박스오피스", "소비 트렌드", "부정행위 논란", "규제 논란"],
    "테마": ["HBM", "AI 반도체", "로봇주", "휴머노이드", "2차전지주", "바이오 임상", "원전 SMR",
           "방산 수출", "조선 수주", "전력기기", "우주항공", "양자컴퓨터", "비트코인", "스테이블코인",
           "엔터주", "게임주", "자동차 관세"],
}

# 언론사 화이트리스트: 구글·네이버 검색 결과 중 아래 도메인만 남김.
# 언론사 RSS(위 RSS_FEEDS)와 이 목록에 있는 곳만 수집됨. 증권정보 업체·블로그형 매체는 넣지 않음.
OUTLETS = {
    "yna.co.kr": "연합뉴스", "einfomax.co.kr": "연합인포맥스", "hankyung.com": "한국경제",
    "mk.co.kr": "매일경제", "sedaily.com": "서울경제", "edaily.co.kr": "이데일리",
    "mt.co.kr": "머니투데이", "news.mt.co.kr": "머니투데이", "news1.kr": "뉴스1", "newsis.com": "뉴시스",
    "fnnews.com": "파이낸셜뉴스", "asiae.co.kr": "아시아경제", "heraldcorp.com": "헤럴드경제",
    "biz.chosun.com": "조선비즈", "chosun.com": "조선일보", "joongang.co.kr": "중앙일보",
    "donga.com": "동아일보", "hani.co.kr": "한겨레", "khan.co.kr": "경향신문", "hankookilbo.com": "한국일보",
    "etnews.com": "전자신문", "thebell.co.kr": "더벨", "newspim.com": "뉴스핌", "ajunews.com": "아주경제",
    "dt.co.kr": "디지털타임스", "ddaily.co.kr": "디지털데일리", "thelec.kr": "디일렉",
    "wowtv.co.kr": "한국경제TV", "biz.sbs.co.kr": "SBS Biz", "mbn.co.kr": "MBN", "ytn.co.kr": "YTN",
    "news.kbs.co.kr": "KBS", "imbc.com": "MBC", "news.sbs.co.kr": "SBS", "bizwatch.co.kr": "비즈니스워치",
    "seoul.co.kr": "서울신문", "kmib.co.kr": "국민일보",
    "munhwa.com": "문화일보", "segye.com": "세계일보", "businesspost.co.kr": "비즈니스포스트",
    "korea.kr": "정책브리핑", "bok.or.kr": "한국은행", "bbc.com": "BBC 코리아",
}

# ---------------------------------------------------------------------------
# AI 판별 — Groq 무료 사용량 (키: 환경변수 GROQ_API_KEY, GitHub에서는 Secrets)
# 앞 모델이 안 되면(없어짐·오류) 다음 모델로 넘어감. 2026-11 기준 Groq 일반 사용 텍스트 모델.
# (GitHub Models는 2026-07-30 서비스 종료되어 교체함)
# ---------------------------------------------------------------------------
AI_ENABLED = True
AI_MODELS = ["openai/gpt-oss-20b", "openai/gpt-oss-120b"]
# Groq 무료 한도는 모델마다 따로 → 작업별로 먼저 쓰는 모델을 나눠 서로 한도를 잡아먹지 않게
BRIEF_MODELS = ["openai/gpt-oss-120b", "openai/gpt-oss-20b", "llama-3.3-70b-versatile"]   # 아침 브리핑: 하루 1번, 품질 우선
FX_MODELS = ["openai/gpt-oss-20b", "llama-3.3-70b-versatile", "openai/gpt-oss-120b"]     # 해외 번역·요약
# 한 실행에서 AI(판별+요약)에 쓰는 최대 시간(초). 넘으면 남은 건 다음 실행에서 이어서.
# Groq 무료 '분당 토큰' 한도 때문에 요청 사이를 쉬어야 해서, 상한이 없으면 실행이 너무 길어짐.
AI_TIME_BUDGET = {"full": 420, "quick": 120}

# AI·로봇이 자동 작성한 기사 제외. 제목·첫 문장·기자명에 아래 표현이 있으면 버림.
# 새 유형이 보이면 여기에 추가. (2026-11 확인: 매일경제 'MK시그널' 등 'AI 기자' 시리즈)
AI_ARTICLE_MARKERS = [
    "AI 기자", "AI기자", "AI 리포터", "AI리포터", "AI 앵커", "로봇기자", "로봇 기자", "로보뉴스",
    "인공지능 기자", "AI가 작성", "AI로 작성", "AI가 쓴", "자동 생성된 기사", "자동생성 기사",
    "MK시그널", "골든크로스 돌파종목",
]

# ---------------------------------------------------------------------------
# 3) 시장 숫자 — Yahoo Finance 차트 API (비공식, 키 불필요)
#    'ecos:통계표/항목' 심볼은 한국은행 ECOS Open API (키: 환경변수 ECOS_API_KEY)
#    symbol=None: 무료 소스 없음 → '확인 못 함'
# ---------------------------------------------------------------------------
QUOTES = [
    # (그룹, 이름, 심볼, 배율, 단위)
    ("국내", "코스피", "^KS11", 1, ""),
    ("국내", "코스닥", "^KQ11", 1, ""),
    ("미국", "다우", "^DJI", 1, ""),
    ("미국", "S&P500", "^GSPC", 1, ""),
    ("미국", "나스닥", "^IXIC", 1, ""),
    ("미국", "반도체(SOX)", "^SOX", 1, ""),
    ("미국", "VIX", "^VIX", 1, ""),
    ("미국 업종", "MSCI 한국(EWY)", "EWY", 1, "$"),   # 간밤 한국 주식에 대한 해외 투자자 시각 (증권사 모닝 브리핑 단골 지표)
    # 해외는 개별 기업 대신 국내 테마와 짝이 되는 미국 업종 ETF로 봄
    ("미국 업종", "기술(XLK)", "XLK", 1, "$"),
    ("미국 업종", "2차전지(LIT)", "LIT", 1, "$"),
    ("미국 업종", "바이오(XBI)", "XBI", 1, "$"),
    ("미국 업종", "에너지(XLE)", "XLE", 1, "$"),
    ("미국 업종", "금융(XLF)", "XLF", 1, "$"),
    ("미국 업종", "방산(ITA)", "ITA", 1, "$"),
    ("미국 업종", "원전·우라늄(URA)", "URA", 1, "$"),
    ("미국 업종", "로봇·AI(BOTZ)", "BOTZ", 1, "$"),
    ("아시아", "닛케이225", "^N225", 1, ""),
    ("아시아", "상해종합", "000001.SS", 1, ""),
    ("아시아", "항셍", "^HSI", 1, ""),
    ("유가", "WTI", "CL=F", 1, "$"),
    ("유가", "브렌트", "BZ=F", 1, "$"),
    ("유가", "두바이유", None, 1, "$"),             # 무료 공식 API 없음 (오피넷은 화면 표시만)
    ("원자재", "금", "GC=F", 1, "$"),
    ("원자재", "구리", "HG=F", 1, "$"),
    ("원자재", "천연가스", "NG=F", 1, "$"),
    ("환율", "원/달러", "KRW=X", 1, "원"),
    ("환율", "원/엔(100엔)", "JPYKRW=X", 100, "원"),
    ("환율", "달러인덱스", "DX-Y.NYB", 1, ""),
    ("금리", "국고채 3년", "ecos:817Y002/010200000", 1, "%"),   # 한국은행 ECOS (일별, 키 필요)
    ("금리", "국고채 10년", "ecos:817Y002/010210000", 1, "%"),
    ("금리", "미 국채 2년", "2YY=F", 1, "%"),
    ("금리", "미 국채 10년", "^TNX", 1, "%"),
    ("가상자산", "비트코인", "BTC-USD", 1, "$"),
]

# 이 기준 이상 움직이면 표에서 강조
BIG_MOVE = {"index_pct": 2.0, "oil_pct": 3.0, "usdkrw_won": 10.0}

# 모멘텀: 거론 종목이 이만큼(%) 이상 이미 올랐으면 '이미 반영' 표시
PRICED_IN_PCT = 10.0
