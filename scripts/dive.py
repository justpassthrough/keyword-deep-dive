#!/usr/bin/env python3
"""
키워드 딥다이브 스캐너 — 메인 분석 스크립트
뿌리 키워드에서 복합키워드를 자동 확장하고 약사 블로그 글감 가치를 판단.
"""

import base64
import hashlib
import hmac
import json
import math
import os
import re
import sys
import time
import urllib.parse
from collections import Counter
from datetime import datetime, timedelta

import requests

# Windows 콘솔(cp949)에서 이모지 출력 시 UnicodeEncodeError 방지 — 출력 인코딩을 UTF-8로 고정
try:
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except (AttributeError, ValueError):
    pass

# ── 환경변수 ──────────────────────────────────────────────
NAVER_CLIENT_ID = os.environ.get("NAVER_CLIENT_ID", "")
NAVER_CLIENT_SECRET = os.environ.get("NAVER_CLIENT_SECRET", "")
NAVER_HEADERS = {
    "X-Naver-Client-Id": NAVER_CLIENT_ID,
    "X-Naver-Client-Secret": NAVER_CLIENT_SECRET,
}

# 검색광고(검색광고 키워드도구) API — 월간 절대 검색수 + 경쟁정도
NAVER_AD_CUSTOMER_ID = os.environ.get("NAVER_AD_CUSTOMER_ID", "")
NAVER_AD_API_KEY = os.environ.get("NAVER_AD_API_KEY", "")
NAVER_AD_SECRET_KEY = os.environ.get("NAVER_AD_SECRET_KEY", "")
SEARCHAD_BASE = "https://api.searchad.naver.com"

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(BASE_DIR, "data")
HISTORY_DIR = os.path.join(DATA_DIR, "history")

# ── API 호출 카운터 ────────────────────────────────────
DATALAB_DAILY_LIMIT = 1000
RUNS_PER_DAY = 2   # 07:30·19:00 (13:00 회차는 2026-09-18 제거 — daily_dive.yml 참고)
_api_counter = {"datalab": 0, "search": 0}

# ── 거의 빈 스캔은 저장하지 않는다 (2026-12-08) ─────────────
# 12-08 14:30 회차가 끊긴 망에서 뿌리 88개 중 7개만 읽고도 latest.json 을 덮어썼다(2.1MB → 22KB, 추천 0칸).
# 저장하지 않고 실패로 끝내면 run_local.py 가 커밋·push 를 건너뛰고, latest.json 의 시각이 그대로라
# 메우기 회차(run_local.py catchup, 04:00·16:00)가 알아서 다시 돈다. 읽는 쪽(블로그)은 이전 스캔을 계속 쓴다.
MIN_ROOT_COVERAGE = 0.5   # 읽힌 뿌리가 목록의 이 비율보다 적으면 저장하지 않는다
THIN_SCAN_EXIT = 3


def thin_scan_reason(n_roots, n_done, n_recs):
    """스캔이 저장하기엔 너무 비었으면 그 까닭을, 아니면 None.
    뿌리 몇 개가 빠진 스캔(예: 86/88)은 그대로 저장한다 — 여기서 막는 것은 망이 죽어 거의 못 읽은 스캔뿐."""
    if n_roots < 10:
        return None   # 뿌리 몇 개만 놓고 도는 시험 실행은 판단하지 않는다
    if n_done < n_roots * MIN_ROOT_COVERAGE:
        return f"뿌리 {n_roots}개 중 {n_done}개만 읽힘"
    if n_recs == 0:
        return f"추천이 0칸(읽힌 뿌리 {n_done}/{n_roots})"
    return None

# ── 약사 가치 판단 상수 ──────────────────────────────────
HIGH_PHARMA = ["부작용", "상호작용", "같이", "복용", "금기", "용량", "처방",
               "성분", "원리", "차이", "비교", "위험", "주의"]
MID_PHARMA = ["효과", "감량", "다이어트", "흡수", "품절", "품귀", "대체",
              "추천", "진짜", "가짜", "논란"]
LOW_PHARMA = ["후기", "경험", "기간", "결과", "전후"]
WEAK_PHARMA = ["가격", "최저가", "병원", "약국", "할인", "구매", "택배", "성지"]

# ── SEO 스팸 필터용 지역명 ────────────────────────────────
REGIONS = {
    "서울", "부산", "대구", "인천", "광주", "대전", "울산", "세종",
    "수원", "성남", "고양", "용인", "창원", "통영", "제주", "서귀포",
    "김해", "거제", "양산", "밀양", "사천", "진주", "포항", "경주",
    "안동", "영주", "상주", "문경", "김천", "구미", "영천", "마산",
    "전주", "익산", "군산", "목포", "여수", "순천", "천안", "아산", "청주",
    "강남", "홍대", "신촌", "잠실", "판교", "분당", "일산", "동탄",
    "해운대", "서면", "남포동", "동성로", "충장로", "둔산동",
}

# ── 불용어 ────────────────────────────────────────────────
STOPWORDS = {
    "그리고", "하지만", "그래서", "그런데", "또한", "이런", "저런",
    "있는", "하는", "되는", "않는", "없는", "같은", "많은", "좋은",
    "진짜", "정말", "완전", "역대급", "대박", "최고", "강추", "필수",
    "네이버", "블로그", "포스팅", "리뷰", "후기", "추천", "소개",
    "오늘", "지금", "최근", "요즘", "이번", "올해", "작년",
    "나는", "제가", "우리", "저희", "여러분",
}

# ── 미확인 후보에서 제외할 일반 단어 ─────────────────────
# 의도 키워드 + 카테고리어 + 마케팅 수식어 + 일반 의약 용어
# (제품/성분 고유명사가 아닌 것들)
_INTENT_WORDS = set(HIGH_PHARMA + MID_PHARMA + LOW_PHARMA + WEAK_PHARMA)
CANDIDATE_EXCLUDE = _INTENT_WORDS | {
    # 카테고리/분류어
    "비만약", "비만", "영양제", "건기식", "건강기능식품", "일반의약품", "전문의약품",
    "의약품", "처방약", "약품", "보충제", "건강식품", "기능식품", "식품",
    "치료제", "치료약", "주사제", "주사", "경구약", "내복약", "외용약",
    "다이어트약", "살빠지는약", "식욕억제제",
    # 마케팅/수식어
    "프리미엄", "골드", "플러스", "플래티넘", "스페셜", "울트라",
    "마시는", "씹어먹는", "고함량", "저용량", "고용량", "순수", "천연",
    "국산", "수입", "직구", "정품", "리뉴얼", "신제품",
    # 유통/기업 일반어
    "출시", "발매", "판매", "입고", "재입고", "예약", "예판",
    "제약", "제약사", "바이오", "헬스케어", "팜",
    # 일반 동사/형용사
    "먹는", "먹고", "먹으면", "드시는", "섭취", "복용법",
    "좋은", "나쁜", "좋다", "좋아요", "싫어요",
    "안전한", "위험한", "중요한", "필요한", "인기",
    # 단위/수량
    "정도", "이상", "이하", "미만", "이내", "하루", "매일",
    "한달", "개월", "시간", "분량", "용법",
    # 일반 의약/건강 용어
    "비만치료제", "비만치료", "항노화", "역노화", "노화방지",
    "효능", "효과적", "물질", "성분명", "앰플", "캡슐", "정제", "시럽",
    "융복합", "임상", "임상시험", "논문", "연구", "연구결과",
    # 기업/유통 고유명 (제품이 아닌 회사/매장명)
    "대원제약", "종근당", "유한양행", "동아제약", "한미약품", "광동제약",
    "일동제약", "녹십자", "보령제약", "JW중외", "대웅제약",
    "이랜드", "풀무원", "킴스클럽", "올리브영", "다이소",
    "CJ", "GC녹십자", "HK이노엔",
    # 기타 노이즈
    "AI", "김석훈", "박수지", "오한진",
    # 일반 명사/동사 (제품명 아닌 것)
    "건강", "이유", "진행", "시작", "방법", "종류", "크림", "필름",
    "런칭", "백세", "시누이", "미나", "경북대", "홈앤쇼핑",
    "단백질", "아미노산", "지방", "탄수화물", "칼로리", "혈당",
    "체중", "체지방", "근육", "면역", "면역력", "피로", "간수치",
}

# 회사·주식·유통 고유명사 (영양제 성분 뿌리에 딸려오는 off-topic) — 복합키워드에서 제외.
# 정확히 일치할 때만 제외(부분매칭 X) → "종근당 락토핏" 같은 정상 제품키워드는 유지.
COMPANY_EXCLUDE = {
    # 성분 뿌리(아연/구리 등)에 딸려오는 주식·금속 회사
    "고려아연", "영풍", "풍산",
    # 제약/유통 회사명 (제품이 아닌 회사 자체)
    "대원제약", "종근당", "유한양행", "동아제약", "한미약품", "광동제약",
    "일동제약", "녹십자", "보령제약", "대웅제약", "GC녹십자", "HK이노엔",
    "풀무원", "킴스클럽", "올리브영", "다이소",
}
# 공백 무시 비교용 (바이그램 "고려 아연", cosearch "고려아연" 등 표기차 모두 매칭)
COMPANY_EXCLUDE_NORM = {c.replace(" ", "") for c in COMPANY_EXCLUDE}

# 제품 광고모델 인물명 — "남진 쏘팔메토", "여에스더 철분"처럼 조합키워드로 딸려옴.
# 회사명과 달리 인물명+제품 조합이라 정확일치로 안 걸림 → '이름을 포함하면' 제외(부분일치).
# hot_combo의 인물검증과 별개로, 정보성 표(dive)·금맥에서도 광고모델 조합을 걸러내는 값싼 방어.
# 새 광고모델 발견 시 여기에 이름만 추가.
ENDORSER_EXCLUDE = {"남진", "오한진", "여에스더"}


def is_excluded_company(kw):
    """회사/주식명(공백무시 정확일치) 또는 광고모델 인물명(부분일치) 여부."""
    norm = kw.replace(" ", "")
    if norm in COMPANY_EXCLUDE_NORM:
        return True
    return any(name in norm for name in ENDORSER_EXCLUDE)


# 히어로(오늘 쓸 글감)/1순위에서 뺄 브랜드·제품 라인 이름(부분일치).
# shop_count(쇼핑 상품수)가 0으로 돌아와 못 걸리는 경우(트리어드 오메가3·하이퍼셀 코엔자임Q10 등, 2026-09-11 실측)를
# 이름 목록으로 직접 잡는다. 제조사(COMPANY_EXCLUDE)를 재사용 + DTC 건기식 브랜드를 더한다. 새 브랜드는 여기 이름만 추가.
SUPPLEMENT_BRANDS = {
    "솔가", "나우푸드", "커클랜드", "하이퍼셀", "트리어드", "덴프스", "뉴트리코어", "뉴트리원",
    "세노비스", "얼라이브", "프로메가", "고려은단", "안국건강", "캘리포니아골드", "라이프익스텐션",
    "닥터스베스트", "덴마크", "비에날씬", "에스더포뮬러", "드시모네", "한미양행", "일동후디스",
    "뉴트리라이트", "센트룸", "임팩타민", "아로나민", "삐콤씨", "비타500", "비맥스", "정관장",
}
BRAND_NAMES_NORM = COMPANY_EXCLUDE_NORM | {b.replace(" ", "") for b in SUPPLEMENT_BRANDS}
# 뿌리 성분에 이것만 붙으면 특정 제품(예: 알부민 골드). 뿌리를 뺀 나머지가 통째로 이 단어일 때만 잡는다
# ("메가"는 "오메가3"에 들어가 오탐이라 제외).
BRAND_TIERS_NORM = {"골드", "프리미엄", "플러스", "울트라"}


def brand_name_reason(keyword, roots_norm):
    """키워드가 브랜드/제품명이면 걸린 토큰을, 아니면 None. shop_count 보조(0으로 와도 이름으로 잡음)."""
    up = keyword.replace(" ", "").upper()
    for b in BRAND_NAMES_NORM:
        if b and b.upper() in up:
            return b
    mod = up
    for r in roots_norm:  # 뿌리 성분을 빼고 남은 수식어가 통째로 등급어면 특정 제품
        if r and r in mod:
            mod = mod.replace(r, "")
    return mod if mod in {t.upper() for t in BRAND_TIERS_NORM} else None


# ══════════════════════════════════════════════════════════
#  데이터 로드
# ══════════════════════════════════════════════════════════

def load_roots():
    """root_keywords.json에서 active + watch 뿌리만 로드."""
    path = os.path.join(DATA_DIR, "root_keywords.json")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return [r for r in data["roots"] if r["status"] in ("active", "watch")]


def load_all_roots():
    """root_keywords.json 전체 로드 (저장용)."""
    path = os.path.join(DATA_DIR, "root_keywords.json")
    with open(path, "r", encoding="utf-8") as f:
        return json.load(f)


def save_roots(data):
    """root_keywords.json 저장."""
    path = os.path.join(DATA_DIR, "root_keywords.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def load_known_products():
    """known_products.json 로드."""
    path = os.path.join(DATA_DIR, "known_products.json")
    with open(path, "r", encoding="utf-8") as f:
        data = json.load(f)
    return set(data["products"])


def load_previous():
    """이전 latest.json 로드 (추이 비교용)."""
    path = os.path.join(DATA_DIR, "latest.json")
    if not os.path.exists(path):
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return None


# ══════════════════════════════════════════════════════════
#  네이버 API 호출
# ══════════════════════════════════════════════════════════

def _naver_search(endpoint, params, timeout=10):
    """네이버 검색 API 공통 호출."""
    if not NAVER_CLIENT_ID:
        return {"items": [], "total": 0}
    url = f"https://openapi.naver.com/v1/search/{endpoint}.json"
    try:
        r = requests.get(url, headers=NAVER_HEADERS, params=params, timeout=timeout)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429:
            time.sleep(5)
            r = requests.get(url, headers=NAVER_HEADERS, params=params, timeout=timeout)
            if r.status_code == 200:
                return r.json()
        return {"items": [], "total": 0}
    except Exception:
        return {"items": [], "total": 0}


def fetch_blog_titles(root, count=100):
    """블로그 검색에서 제목 수집 (50개씩 2페이지)."""
    titles = []
    for start in [1, 51]:
        display = min(50, count - len(titles))
        if display <= 0:
            break
        data = _naver_search("blog", {
            "query": root, "display": display, "start": start, "sort": "date"
        })
        for item in data.get("items", []):
            title = re.sub(r"<[^>]+>", "", item.get("title", ""))
            titles.append(title)
        time.sleep(0.15)
    return titles


def fetch_news_titles(root, count=100):
    """뉴스 검색에서 제목 수집 (50개씩 2페이지)."""
    titles = []
    for start in [1, 51]:
        display = min(50, count - len(titles))
        if display <= 0:
            break
        data = _naver_search("news", {
            "query": root, "display": display, "start": start, "sort": "date"
        })
        for item in data.get("items", []):
            title = re.sub(r"<[^>]+>", "", item.get("title", ""))
            titles.append(title)
        time.sleep(0.15)
    return titles


def get_blog_total_count(query):
    """블로그 검색 totalCount 조회."""
    data = _naver_search("blog", {"query": query, "display": 1})
    return data.get("total", 0)


# 네이버 쇼핑 검색 API(/v1/search/shop)는 종료됨(2026-09-17 확인: 404 SE05 "존재하지 않는 검색 api").
# 07-04에 만든 '쇼핑 상품수로 브랜드 판별'은 그 뒤로 항상 0을 받아 아무것도 못 걸렀다.
# 지금은 이름 목록(brand_name_reason)만 쓰고, 상위 후보의 브랜드 여부는 실제 검색 화면 확인 단계(serp_check)가 맡는다.


def is_brand_product(compound, roots_norm):
    """히어로(오늘 쓸 글감)에서 제외할 '상업 제품/브랜드명' 여부.
    약사 교육 글감이 아니라 제품 리뷰가 되는 것(하이퍼셀 코엔자임Q10, 임산부오메가3 등) 차단.
    - 뿌리(성분·약물 자체: 베르베린·콜라겐 등)는 통과.
    - 이름 목록(brand_name_reason)에 걸리면 브랜드 제품 → True.
    (쇼핑 상품수 판별은 API 종료로 제거. 위 주석 참고) 결과를 compound에 캐시(_brand)."""
    if "_brand" in compound:
        return compound["_brand"]
    kw = compound.get("keyword", "")
    kw_norm = kw.replace(" ", "").upper()
    if kw_norm in roots_norm:  # 뿌리 성분 자체(오메가3·콜라겐 등)는 통과
        compound["_brand"] = False
        return False
    bn = brand_name_reason(kw, roots_norm)  # 이름 목록 = shop_count 0으로 새는 브랜드 방어(교육 의도여도 특정 제품이면 제외)
    if bn:
        compound["_brand_reason"] = bn
        compound["_brand"] = True
        return True
    compound["_brand"] = False
    return False


# ══════════════════════════════════════════════════════════
#  검색광고 키워드도구 API (월간 절대 검색수 + 경쟁정도)
# ══════════════════════════════════════════════════════════

def _searchad_signature(timestamp, method, path):
    """검색광고 API용 HMAC-SHA256 서명 생성."""
    message = f"{timestamp}.{method}.{path}"
    digest = hmac.new(
        NAVER_AD_SECRET_KEY.encode("utf-8"),
        message.encode("utf-8"),
        hashlib.sha256,
    ).digest()
    return base64.b64encode(digest).decode("utf-8")


def _parse_qc(value):
    """월간검색수 파싱. '< 10' 같은 문자열 → 정수."""
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        v = value.replace("<", "").replace(",", "").strip()
        if v.isdigit():
            return int(v)
        return 9  # "< 10" 류는 9로 근사
    return 0


def fetch_search_volume(keywords):
    """검색광고 API로 키워드들의 월간검색수(PC+모바일)와 경쟁정도 조회.
    keywords: 문자열 리스트. 반환: {키워드(공백제거,대문자): {pc, mobile, total, comp_idx}}.
    키가 없으면 빈 dict 반환(있는 기능에 영향 없음)."""
    result = {}
    if not (NAVER_AD_CUSTOMER_ID and NAVER_AD_API_KEY and NAVER_AD_SECRET_KEY):
        return result
    path = "/keywordstool"
    # API는 한 번에 hintKeywords 최대 5개 권장 → 5개씩 배치
    for i in range(0, len(keywords), 5):
        batch = keywords[i:i + 5]
        # 검색광고 API는 키워드의 공백을 무시함 → 공백 제거해서 전달
        hint = ",".join(k.replace(" ", "") for k in batch)
        timestamp = str(int(time.time() * 1000))
        headers = {
            "X-Timestamp": timestamp,
            "X-API-KEY": NAVER_AD_API_KEY,
            "X-Customer": str(NAVER_AD_CUSTOMER_ID),
            "X-Signature": _searchad_signature(timestamp, "GET", path),
        }
        try:
            r = requests.get(
                SEARCHAD_BASE + path,
                headers=headers,
                params={"hintKeywords": hint, "showDetail": "1"},
                timeout=10,
            )
            if r.status_code != 200:
                print(f"  [검색광고 경고] status {r.status_code}: {r.text[:120]}")
                time.sleep(0.5)
                continue
            for item in r.json().get("keywordList", []):
                rel = item.get("relKeyword", "")
                key = rel.replace(" ", "").upper()
                pc = _parse_qc(item.get("monthlyPcQcCnt", 0))
                mo = _parse_qc(item.get("monthlyMobileQcCnt", 0))
                result[key] = {
                    "pc": pc,
                    "mobile": mo,
                    "total": pc + mo,
                    "comp_idx": item.get("compIdx", ""),
                }
        except Exception as e:
            print(f"  [검색광고 경고] {e}")
        time.sleep(0.4)  # rate limit 보호
    return result


def lookup_volume(volume_map, keyword):
    """fetch_search_volume 결과에서 특정 키워드의 지표를 안전하게 꺼냄."""
    return volume_map.get(keyword.replace(" ", "").upper())


# 약사 적합도 보정(의도별). 조회수 정렬을 뒤집지 않게 좁은 범위(0.85~1.15)로만 넛지.
# 약사 강점 주제(부작용·용량·비교·전문지식)는 소폭 가산, 단순 가격/구매 검색은 소폭 감산.
FIT_MULT = {
    "안전성": 1.15, "복용법": 1.15, "비교": 1.15, "전문지식": 1.15,
    "효능": 1.05, "진위": 1.05, "공급": 1.05,
    "일반": 1.0, "경험담": 1.0, "선택": 1.0,
    "구매": 0.85, "접근성": 0.85,
    # '약국 ○○'은 약사 블로그가 실제로 상위에 드는 꼴(2026-09-17 검색 화면 실측: 약국 젖산마그네슘 1번째,
    # 약국 어린이 유산균순위 2번째, 유입 검색어에도 약국 베르베린·약국 밀크씨슬·약국 쏘팔메토) → 감점이 아니라 가산
    "약국": 1.1,
}


def momentum_of(change_rate, trend_rate):
    """모멘텀 = 3일 급등(같은 요일 비교)/7일 추세 중 '더 센 쪽'. 반짝 스파이크도, 지속 상승도 놓치지 않음.
    둘 다 요일 영향이 없는 비교라 max로 잡아도 요일 착시가 끼지 않는다."""
    vals = [v for v in (change_rate, trend_rate) if v is not None]
    return max(vals) if vals else None


def _momentum_mult(m):
    """모멘텀 배수 — 보너스이지 벌점 아님(평시=1.0). 반짝을 강하게 반영."""
    if m is None:
        return 1.0
    if m >= 40:
        return 1.6   # 급등
    if m >= 15:
        return 1.3   # 상승
    if m <= -15:
        return 0.7   # 하락
    return 1.0       # 평시(꾸준한 에버그린도 벌점 없음)


def position_mult(serp, prior=None):
    """실제 검색 화면에서 블로그 영역이 얼마나 위에 있나(미니PC serp-check 기록).
    아직 못 본 키워드는 prior(같은 뿌리에서 확인된 키워드들의 중앙값, root_position_priors)를 빌린다.
    1.0으로 두면 '확인돼서 감점된 키워드'를 '아직 안 본 키워드'가 앞지른다(2026-09-17 미리보기에서 확인).
    실측(2026-09-17): 내 유입 검색어 24개 중 12개가 2,000px 안, 스캐너 상위 후보 30개는 2개뿐.
    영양제는 쇼핑 블록이 위를 덮고 블로그가 5,000~10,000px 아래, 처방약은 쇼핑이 없고 블로그가 맨 위(176~1,100px)."""
    if not serp:
        return (prior if prior is not None else 1.0), 1.0
    # 비중은 작게 둔다(사용자 판단 2026-09-17): 쇼핑 블록이 위를 덮어도 블로그 글을 찾는 사람은 결국 내려서 본다 —
    # 스크롤 길이로 크게 감점하면 영양제 글감이 통째로 밀린다. 처음엔 1.5/1.25/1.0/0.7 × 쇼핑 0.85 였다.
    # '유입 검색어는 절반이 2,000px 안'이라는 실측은 있었지만 처방약 대 영양제라는 주제 차이가 섞인 비교라 인과로 보기 어렵다.
    # 2~3주 뒤 실제 유입으로 다시 맞출 때 이 배수의 크기도 같이 본다.
    y = serp.get("first_blog_y")
    if not isinstance(y, int):
        pos = 0.95   # 첫 화면들에 블로그 글이 아예 안 잡힘
    elif y < 1000:
        pos = 1.1
    elif y < 2500:
        pos = 1.05
    elif y < 5000:
        pos = 1.0
    else:
        pos = 0.95
    shop = 0.97 if serp.get("shop_above_blog") else 1.0
    return pos, shop


SATURATION_MULT = {"문서 적음": 1.2, "보통": 1.0, "도배됨": 0.8}


def root_position_priors(serp_items, roots):
    """뿌리별 '자리' 기본값: 그 뿌리 이름이 든 확인 완료 키워드들의 (자리×쇼핑) 중앙값. 없으면 전체 중앙값.
    영양제 뿌리는 0.6 근처, 처방약 뿌리는 1.25~1.5 로 갈린다."""
    def med(xs):
        xs = sorted(xs)
        return xs[len(xs) // 2] if xs else None
    vals = {}
    for key, hit in serp_items.items():
        if hit.get("status") != 200:
            continue
        pos, shop = position_mult(hit)
        vals[key] = round(pos * shop, 2)
    overall = med(list(vals.values()))
    priors = {}
    for r in roots:
        rk = r["keyword"].replace(" ", "").upper()
        priors[r["keyword"]] = med([v for k, v in vals.items() if rk in k]) or overall
    return priors


def calc_opportunity(search_volume, momentum, intent, sat_label=None, serp=None, position_prior=None):
    """기대 유입 점수 = log10(월 검색량) × 모멘텀 × 자리(블로그 영역 위치·쇼핑 덮임) × 문서 포화도 × 약사 보정.
    축은 '내가 이길 수 있는 키워드'(사용자 2026-09-17): 검색량이 커도 못 이기는 자리면 유입은 0.
    광고 경쟁도(comp_idx)는 광고주 입찰 경쟁이라 상위노출과 무관해 점수에서 뺐다(표시는 유지).
    배수는 초안 — 검색 화면 기록이 2~3주 쌓이면 실제 유입으로 다시 맞춘다.
    검색량 100 미만은 게이트(None). 반환: (점수, 항목별 배수)"""
    if search_volume is None or search_volume < 100:
        return None, None
    parts = {
        "volume": round(math.log10(search_volume), 2),
        "momentum": _momentum_mult(momentum),
        "saturation": SATURATION_MULT.get(sat_label, 1.0),
        "fit": FIT_MULT.get(intent, 1.0),
    }
    parts["position"], parts["shop"] = position_mult(serp, position_prior)
    parts["position_verified"] = bool(serp)
    score = 1.0
    for k, v in parts.items():
        if k != "position_verified":
            score *= v
    return round(score, 2), parts


def opportunity_label(search_volume, sat_label, serp=None):
    """검색량·포화도·자리 조합을 사람이 읽을 라벨로."""
    if search_volume is None:
        return None
    if search_volume < 100:
        return "수요 적음"
    y = (serp or {}).get("first_blog_y")
    top = isinstance(y, int) and y < 2500 and not (serp or {}).get("shop_above_blog")
    if search_volume >= 1000 and top and sat_label != "도배됨":
        return "💎황금(수요多·블로그가 위)"
    if top:
        return "양호(블로그가 위)"
    if sat_label == "도배됨":
        return "포화(문서 도배)"
    return "보통"


def datalab_search(keyword_groups, start_date=None, end_date=None):
    """DataLab 검색량 조회. keyword_groups: [{"groupName": k, "keywords": [k]}, ...]"""
    if not NAVER_CLIENT_ID:
        return None
    if not start_date:
        end_date = datetime.now().strftime("%Y-%m-%d")
        start_date = (datetime.now() - timedelta(days=28)).strftime("%Y-%m-%d")
    url = "https://openapi.naver.com/v1/datalab/search"
    body = {
        "startDate": start_date,
        "endDate": end_date,
        "timeUnit": "date",
        "keywordGroups": keyword_groups,
    }
    headers = {**NAVER_HEADERS, "Content-Type": "application/json"}
    try:
        _api_counter["datalab"] += 1
        r = requests.post(url, headers=headers, json=body, timeout=10)
        if r.status_code == 200:
            return r.json()
        if r.status_code == 429:
            time.sleep(5)
            _api_counter["datalab"] += 1
            r = requests.post(url, headers=headers, json=body, timeout=10)
            if r.status_code == 200:
                return r.json()
        return None
    except Exception:
        return None


# ══════════════════════════════════════════════════════════
#  함께 많이 찾는 (요즘 인기) 키워드 수집
# ══════════════════════════════════════════════════════════

MOBILE_UA = "Mozilla/5.0 (Linux; Android 13) AppleWebKit/537.36"


def fetch_cosearch_trending(keyword):
    """네이버 모바일 검색의 '함께 많이 찾는' 키워드 수집.

    2-step: (1) 모바일 검색 HTML에서 apiURL 추출 → (2) apiURL 호출하여 JSON 파싱.
    '요즘 인기' 배지가 붙은 키워드는 is_trending=True.

    Returns:
        list[dict]: [{"query": str, "is_trending": bool}, ...]
    """
    try:
        # Step 1: 모바일 검색 페이지에서 apiURL 추출
        encoded = urllib.parse.quote(keyword)
        search_url = f"https://m.search.naver.com/search.naver?query={encoded}"
        r = requests.get(search_url, headers={"User-Agent": MOBILE_UA}, timeout=10)
        if r.status_code != 200:
            print(f"  [cosearch] 모바일 검색 실패: HTTP {r.status_code}")
            return []

        m = re.search(r'"apiURL":"(https://s\.search\.naver\.com/p/qra/[^"]+)"', r.text)
        if not m:
            # "함께 많이 찾는" 섹션이 없는 키워드
            print(f"  [cosearch] apiURL 없음 ('{keyword}'에 연관검색어 섹션 없음)")
            return []

        api_url = m.group(1).replace("\\u002F", "/").replace("\\u0026", "&")

        time.sleep(1.5)  # 네이버 차단 방지

        # Step 2: apiURL 호출하여 JSON 파싱
        r2 = requests.get(api_url, headers={"User-Agent": MOBILE_UA}, timeout=10)
        if r2.status_code != 200:
            print(f"  [cosearch] API 호출 실패: HTTP {r2.status_code}")
            return []

        data = r2.json()
        contents = data.get("result", {}).get("contents", [])

        results = []
        for item in contents:
            query = item.get("query", "").strip()
            if not query:
                continue
            badge = item.get("badge")
            is_trending = (badge is not None and badge.get("text") == "요즘 인기")
            results.append({"query": query, "is_trending": is_trending})

        trending_count = sum(1 for r in results if r["is_trending"])
        print(f"  [cosearch] '{keyword}': {len(results)}개 수집 ({trending_count}개 요즘인기)")
        return results

    except Exception as e:
        print(f"  [cosearch] 에러 ({keyword}): {e}")
        return []


# ══════════════════════════════════════════════════════════
#  복합키워드 마이닝
# ══════════════════════════════════════════════════════════

def _clean_word(w):
    """단어 정제: HTML 태그, 특수문자 제거."""
    w = re.sub(r"<[^>]+>", "", w)
    w = re.sub(r"[^가-힣a-zA-Z0-9]", "", w)
    return w.strip()


def extract_bigrams(titles, root):
    """제목에서 '뿌리+X' / 'X+뿌리' 바이그램 추출."""
    counter = Counter()
    for title in titles:
        words = title.split()
        words = [_clean_word(w) for w in words if _clean_word(w)]
        for i, w in enumerate(words):
            if root in w:
                # 뒤따르는 단어
                if i + 1 < len(words):
                    nxt = words[i + 1]
                    if nxt not in STOPWORDS and len(nxt) >= 2:
                        compound = f"{root} {nxt}"
                        counter[compound] += 1
                # 앞선 단어
                if i - 1 >= 0:
                    prev = words[i - 1]
                    if prev not in STOPWORDS and len(prev) >= 2:
                        compound = f"{prev} {root}"
                        counter[compound] += 1
    return counter


def extract_cooccurrence(titles, root):
    """제목에서 뿌리와 동시에 등장하는 주요 단어 추출."""
    counter = Counter()
    for title in titles:
        if root not in title:
            continue
        words = title.split()
        words = [_clean_word(w) for w in words if _clean_word(w)]
        for w in words:
            if w == root or root in w or w in root:
                continue
            if w in STOPWORDS or len(w) < 2:
                continue
            counter[w] += 1
    return counter


def filter_seo_spam(titles):
    """SEO 스팸 템플릿 감지: 지역명/숫자 마스킹 후 동일 패턴 3건 이상 → 1건."""
    def mask(title):
        t = title
        for region in REGIONS:
            t = t.replace(region, "[지역]")
        t = re.sub(r"\d+", "[N]", t)
        return t

    pattern_groups = {}
    for title in titles:
        masked = mask(title)
        pattern_groups.setdefault(masked, []).append(title)

    cleaned = []
    for masked, group in pattern_groups.items():
        if len(group) >= 3:
            cleaned.append(group[0])  # 스팸 그룹 → 대표 1건만
        else:
            cleaned.extend(group)
    return cleaned


def mine_compound_keywords(root):
    """블로그+뉴스 제목에서 복합키워드 추출."""
    blog_titles = fetch_blog_titles(root, 100)
    news_titles = fetch_news_titles(root, 100)
    all_titles = filter_seo_spam(blog_titles + news_titles)

    bigrams = extract_bigrams(all_titles, root)
    cooccurrence = extract_cooccurrence(all_titles, root)

    # 바이그램 기반 복합키워드
    compounds = set()
    for kw, cnt in bigrams.most_common(30):
        if cnt >= 2 and not is_excluded_company(kw):
            compounds.add(kw)

    # 동시 출현 단어 → "뿌리 X" 형태로 추가
    for word, cnt in cooccurrence.most_common(20):
        if cnt >= 3 and not is_excluded_company(word):
            compound = f"{root} {word}"
            compounds.add(compound)

    return list(compounds), all_titles, news_titles


# ══════════════════════════════════════════════════════════
#  DataLab 비교 + 롱테일 판단
# ══════════════════════════════════════════════════════════

def compare_datalab(compounds):
    """DataLab으로 복합키워드 트렌드 조회. 5개씩 배치, 1초 간격.
    큰 뿌리와 묶으면 작은 키워드가 정규화로 0에 깔려 트렌드가 소실되므로,
    뿌리 없이 복합키워드끼리만 조회한다. change_rate는 자기 시계열 기준이라
    배치(정규화) 무관하게 비교 가능."""
    results = {}
    batches = [compounds[i:i+5] for i in range(0, len(compounds), 5)]

    for batch in batches:
        keyword_groups = [{"groupName": kw, "keywords": [kw]} for kw in batch]

        data = datalab_search(keyword_groups)
        time.sleep(1.0)  # DataLab 429 방지

        if not data or "results" not in data:
            for kw in batch:
                results[kw] = {"volume": None, "change_rate": None, "trend_rate": None, "type": "longtail"}
            continue

        for result in data["results"]:
            kw = result["title"]
            avg = _calc_recent_avg(result)
            change_short = _calc_change_rate_short(result)
            change_trend = _calc_change_rate_trend(result)
            results[kw] = {
                "volume": round(avg, 1) if avg else None,
                "change_rate": round(change_short, 1) if change_short is not None else None,
                "trend_rate": round(change_trend, 1) if change_trend is not None else None,
                "type": "datalab" if avg and avg > 0 else "longtail",
            }

        # DataLab에 데이터 없는 키워드
        found_names = {r["title"] for r in data["results"]}
        for kw in batch:
            if kw not in found_names and kw not in results:
                results[kw] = {"volume": None, "change_rate": None, "trend_rate": None, "type": "longtail"}

    return results


def _calc_recent_avg(result):
    """최근 7일 평균 검색 비율."""
    ratios = [d["ratio"] for d in result.get("data", [])]
    if not ratios:
        return 0
    recent = ratios[-7:]
    return sum(recent) / len(recent) if recent else 0


def _calc_change_rate_short(result):
    """단기 변화율: 최근 3일 vs '일주일 전 같은 요일' 3일. 빠른 급등 감지용.
    (2026-09-17 변경) 예전엔 직전 3일과 비교했는데, 건강 검색은 주말에 줄어서
    목요일엔 키워드의 47%가, 월요일엔 14%가 '급등'으로 잡히는 요일 착시였다(4주 실측).
    날짜로 맞춰 비교한다(DataLab은 검색이 없던 날을 빼고 줄 수 있어 위치로 자르면 어긋남)."""
    data = result.get("data", [])
    if len(data) < 6:
        return None
    by_day = {d["period"]: d["ratio"] for d in data}
    last = datetime.strptime(data[-1]["period"], "%Y-%m-%d")
    recent = [by_day.get((last - timedelta(days=i)).strftime("%Y-%m-%d"), 0) for i in range(3)]
    prev = [by_day.get((last - timedelta(days=i + 7)).strftime("%Y-%m-%d"), 0) for i in range(3)]
    if (last - timedelta(days=9)).strftime("%Y-%m-%d") < data[0]["period"]:
        return None  # 일주일 전 구간이 조회 범위 밖
    avg_prev = sum(prev) / 3
    avg_recent = sum(recent) / 3
    if avg_prev == 0:
        return 100.0 if avg_recent > 0 else 0.0
    return (avg_recent - avg_prev) / avg_prev * 100


def _calc_change_rate_trend(result):
    """추세 변화율: (최근7일 - 이전7일) / 이전7일 × 100. 지속성 판단용."""
    ratios = [d["ratio"] for d in result.get("data", [])]
    if len(ratios) < 14:
        return None
    prev = ratios[-14:-7]
    recent = ratios[-7:]
    avg_prev = sum(prev) / len(prev) if prev else 0
    avg_recent = sum(recent) / len(recent) if recent else 0
    if avg_prev == 0:
        return 100.0 if avg_recent > 0 else 0.0
    return (avg_recent - avg_prev) / avg_prev * 100


def evaluate_longtail(compound):
    """DataLab 없는 키워드 → 블로그 totalCount로 대체 판단."""
    total = get_blog_total_count(compound)
    time.sleep(0.15)
    return {"blog_count": total, "has_demand": total >= 50}


# ══════════════════════════════════════════════════════════
#  브릿지 키워드 감지
# ══════════════════════════════════════════════════════════

def detect_bridge(compound, active_roots):
    """복합키워드가 다른 active 뿌리를 포함하면 브릿지."""
    words = compound.split()
    for root_info in active_roots:
        rk = root_info["keyword"]
        if rk in words and rk != words[0]:
            return True, rk
    return False, None


# ══════════════════════════════════════════════════════════
#  전문가 갭 + 약사 가치
# ══════════════════════════════════════════════════════════

def calc_expert_gap(compound):
    """블로그 문서수만 조회한다(키워드당 1회).
    (2026-09-17 변경) 예전엔 '키워드 약사' 문서수도 조회해 전문가 갭을 냈는데, 84%가 '전문가 부족' 이상으로
    나와 변별력이 없었고 '약사'라는 단어가 든 글(광고 포함)을 세는 것이라 의미도 약했다.
    라벨은 검색량을 안 뒤 saturation_label()로 채운다. 필드 이름 expert_gap은 읽는 쪽 호환용으로 유지."""
    total = get_blog_total_count(compound)
    time.sleep(0.15)
    return {"total": total, "expert": None, "ratio": None, "label": ""}


def saturation_label(total_docs, search_volume):
    """문서 포화도 = 블로그 문서수 ÷ 월 검색수. 낮을수록 상위노출 여지가 크다.
    실측 분위(2026-09-17, 439개): 20%=2.0, 40%=9.0, 60%=31.6, 80%=102.5"""
    if not isinstance(search_volume, int) or search_volume <= 0 or total_docs is None:
        return None, "검색량 미확인"
    sat = total_docs / search_volume
    if sat <= 3:
        label = "문서 적음"
    elif sat <= 30:
        label = "보통"
    else:
        label = "도배됨"
    return round(sat, 1), label


def _classify_intent(compound):
    """복합키워드의 의도 분류 + 점수."""
    for word in HIGH_PHARMA:
        if word in compound:
            return _intent_label(word), 4
    for word in MID_PHARMA:
        if word in compound:
            return _intent_label(word), 3
    for word in LOW_PHARMA:
        if word in compound:
            return _intent_label(word), 2
    for word in WEAK_PHARMA:
        if word in compound:
            return _intent_label(word), 1
    return "일반", 2


def _intent_label(word):
    """의도 키워드 → 의도 카테고리."""
    mapping = {
        "부작용": "안전성", "상호작용": "안전성", "금기": "안전성", "위험": "안전성", "주의": "안전성",
        "같이": "복용법", "복용": "복용법", "용량": "복용법",
        "처방": "전문지식", "성분": "전문지식", "원리": "전문지식",
        "차이": "비교", "비교": "비교",
        "효과": "효능", "감량": "효능", "다이어트": "효능", "흡수": "효능",
        "품절": "공급", "품귀": "공급", "대체": "공급",
        "추천": "선택", "진짜": "진위", "가짜": "진위", "논란": "진위",
        "후기": "경험담", "경험": "경험담", "기간": "경험담", "결과": "경험담", "전후": "경험담",
        "가격": "구매", "최저가": "구매", "할인": "구매", "구매": "구매", "택배": "구매",
        "병원": "접근성", "약국": "약국", "성지": "접근성",
    }
    return mapping.get(word, "일반")


def calc_pharma_value(compound, intent_score, expert_gap):
    """약사 가치 = 의도점수. 시점 무관한 '전문성 적합도'.
    (전문가갭배수는 2026-09-17 제거 — calc_expert_gap 참고. 검색량 없는 키워드의 폴백 정렬에만 쓰인다)"""
    return round(float(intent_score), 1)


def calc_recommend_score(opportunity_score, pharma_value):
    """추천점수 = 조회수 기회점수 그 자체(모멘텀·경쟁·검색량·약사보정이 이미 안에 들어있음).
    별도 시의성 재곱 없음 → 이중계산·% 급등 함정 제거.
    검색광고 데이터가 없어 기회점수를 못 낸 키워드만 약사가치로 약하게 폴백(표에서 아래로)."""
    if opportunity_score is not None:
        return opportunity_score
    return round(pharma_value * 0.5, 2)


def winnable_spot(c, roots_norm):
    """추천(TOP7·1순위)에 올릴 글감인가: 병원 찾기(지역) 검색이 아니고,
    신제품 브랜드 꼴(쇼핑이 위를 덮음 + 문서가 검색량보다 적음 + 의도 '일반' + 뿌리 아님)이 아닐 것.
    블로그 영역 위치로는 막지 않는다(2026-09-17 밤 변경: 예전엔 화면 확인 + 5,000px 안만 추천했다). 화면을 아직 못 본 글감도 추천에 오른다."""
    if any(region in c.get("keyword", "") for region in REGIONS):
        return False   # '부산 마운자로' 같은 병원 찾기 검색 — 약사 블로그 글로 받을 의도가 아님
    sp = c.get("serp")
    if not sp:
        return True
    is_root = c.get("keyword", "").replace(" ", "").upper() in roots_norm
    sat = c.get("saturation")
    if sp.get("shop_above_blog") and c.get("intent") == "일반" and not is_root and isinstance(sat, (int, float)) and sat <= 1:
        return False
    return True


def _variant_keys(keyword):
    """같은 글감의 표기 변형을 잡는 키 2개: 띄어쓰기 무시 / 어순 무시.
    '활성 엽산'='활성엽산', '마운자로 일본'='일본 마운자로' — 글 하나로 다 잡히는 검색어들."""
    k = keyword.upper()
    return k.replace(" ", ""), "".join(sorted(k.split()))


def merge_variants(compounds):
    """정렬된 목록에서 표기 변형을 앞선(점수 높은) 하나로 합친다. 합쳐진 표기는 variants에 남긴다."""
    kept, seen = [], {}
    for c in compounds:
        keys = _variant_keys(c.get("keyword", ""))
        owner = next((seen[k] for k in keys if k in seen), None)
        if owner is not None:
            owner.setdefault("variants", []).append(c["keyword"])
            sv, osv = c.get("search_volume"), owner.get("search_volume")
            if isinstance(sv, int) and (not isinstance(osv, int) or sv > osv):
                owner["variant_max_volume"] = sv   # 어순이 다른 쪽 검색량이 더 크면 참고로 남김
            continue
        for k in keys:
            seen[k] = c
        kept.append(c)
    return kept


def _make_labels(intent_score, change_rate, is_bridge, datalab_type):
    """라벨 리스트 생성."""
    labels = []
    stars = {4: "★★★★", 3: "★★★", 2: "★★", 1: "★"}
    if intent_score in stars:
        labels.append(stars[intent_score])
    if change_rate is not None and change_rate >= 20:
        labels.append("🔥급등")
    if is_bridge:
        labels.append("🔗비교형")
    if datalab_type == "longtail":
        labels.append("📎롱테일")
    return labels


# ══════════════════════════════════════════════════════════
#  뉴스 이벤트 감지
# ══════════════════════════════════════════════════════════

NEWS_TRIGGERS = ["품절", "리콜", "허가", "승인", "보험", "급여", "부작용", "사망",
                 "소송", "가격인상", "인하", "출시", "발매", "FDA", "식약처"]

def detect_news_events(news_titles, root):
    """뉴스 제목에서 트리거 키워드 매칭 (뿌리 키워드가 제목에 포함된 경우만)."""
    events = []
    for title in news_titles[:50]:
        if root not in title:
            continue
        for trigger in NEWS_TRIGGERS:
            if trigger in title:
                events.append({"title": title, "trigger": trigger})
                break
    return events


# ══════════════════════════════════════════════════════════
#  이웃 발견 → 미확인 후보
# ══════════════════════════════════════════════════════════

def find_unidentified_candidates(all_titles, root, known_products, active_roots):
    """제목에서 빈도 높지만 known_products에 없는 단어 → 미확인 후보."""
    root_keywords = {r["keyword"] for r in active_roots}
    word_counter = Counter()

    for title in all_titles:
        words = title.split()
        for w in words:
            cleaned = _clean_word(w)
            if len(cleaned) >= 2 and cleaned not in STOPWORDS:
                if cleaned != root and cleaned not in root:
                    word_counter[cleaned] += 1

    # 뿌리 키워드가 포함된 합성어 제외용
    all_root_words = root_keywords | {root}

    candidates = []
    for word, cnt in word_counter.most_common(100):
        if cnt >= 3 and word not in known_products and word not in root_keywords:
            if word in CANDIDATE_EXCLUDE:
                continue
            # 뿌리 키워드가 포함된 합성어 제외 (예: "위고비마운자로")
            if any(rk in word for rk in all_root_words):
                continue
            # CANDIDATE_EXCLUDE 부분 매칭 (예: "킴스클럽과" ← "킴스클럽" 포함)
            if any(ex in word for ex in CANDIDATE_EXCLUDE if len(ex) >= 3):
                continue
            # 조사 붙은 단어 제외 (예: "킴스클럽과", "알부민을")
            stripped = re.sub(r"[은는이가을를과와의에서도만로]$", "", word)
            if stripped != word and (stripped in known_products or stripped in CANDIDATE_EXCLUDE):
                continue
            # 2글자 한글 명사 or 영문 약어만 후보로
            if re.match(r"^[가-힣]{2,}$", word) or re.match(r"^[A-Za-z0-9]{2,}$", word):
                candidates.append({"word": word, "count": cnt})

    return candidates[:10]  # 상위 10개


# ══════════════════════════════════════════════════════════
#  생명주기 관리
# ══════════════════════════════════════════════════════════

def update_lifecycle(root_data, results_by_root):
    """뿌리 생명주기 상태 업데이트.
    dormant 판단은 날짜 기반: last_active로부터 경과 일수로 계산.
    (하루 여러 번 실행해도 중복 카운트 방지)
    """
    today = datetime.now().strftime("%Y-%m-%d")

    for root_info in root_data["roots"]:
        kw = root_info["keyword"]
        result = results_by_root.get(kw)

        if result is None:
            continue

        has_rising = len(result.get("rising", [])) > 0

        if root_info["status"] == "watch":
            # watch → active: 유의미한 복합키워드 발견 시
            if len(result.get("compounds", [])) >= 5:
                root_info["status"] = "active"
                root_info["last_active"] = today
                root_info["consecutive_dormant_weeks"] = 0

        elif root_info["status"] == "active":
            if has_rising:
                root_info["last_active"] = today
                root_info["consecutive_dormant_weeks"] = 0
            else:
                # 날짜 기반 경과 주수 계산 (실행 횟수와 무관)
                last_active = root_info.get("last_active", today)
                try:
                    days_since = (datetime.strptime(today, "%Y-%m-%d")
                                  - datetime.strptime(last_active, "%Y-%m-%d")).days
                except ValueError:
                    days_since = 0
                weeks_dormant = days_since // 7
                root_info["consecutive_dormant_weeks"] = weeks_dormant
                if weeks_dormant >= 4:
                    root_info["status"] = "dormant"

        elif root_info["status"] == "dormant":
            if has_rising:
                root_info["status"] = "active"
                root_info["last_active"] = today
                root_info["consecutive_dormant_weeks"] = 0

    return root_data


# ══════════════════════════════════════════════════════════
#  추이 비교
# ══════════════════════════════════════════════════════════

def compare_with_previous(previous, current_roots):
    """이전 결과와 비교하여 변화 감지."""
    if not previous:
        return {"prev_time": None, "new_compounds": [], "gone_compounds": [],
                "rising_up": [], "rising_down": [], "new_rising": [],
                "value_up": [], "value_down": []}

    prev_time = previous.get("updated_at", "")

    # 이전 데이터를 {root: {compound_kw: detail}} 형태로 인덱싱
    prev_by_root = {}
    for r in previous.get("roots", []):
        prev_by_root[r["keyword"]] = {
            c["keyword"]: c for c in r.get("compounds", [])
        }

    new_compounds = []     # 이번에 새로 등장한 복합키워드
    gone_compounds = []    # 이전에 있었는데 사라진 복합키워드
    rising_up = []         # 변화율이 상승한 키워드
    rising_down = []       # 변화율이 하락한 키워드
    new_rising = []        # 이번에 새로 급등(🔥)된 키워드
    value_up = []          # 약사가치가 올라간 키워드
    value_down = []        # 약사가치가 내려간 키워드

    for r in current_roots:
        root = r["keyword"]
        prev_compounds = prev_by_root.get(root, {})
        curr_compounds = {c["keyword"]: c for c in r.get("compounds", [])}

        for kw, curr in curr_compounds.items():
            if kw not in prev_compounds:
                new_compounds.append({"keyword": kw, "root": root,
                                      "pharma_value": curr.get("pharma_value", 0)})
            else:
                prev = prev_compounds[kw]
                # 변화율 비교
                prev_cr = prev.get("change_rate")
                curr_cr = curr.get("change_rate")
                if prev_cr is not None and curr_cr is not None:
                    diff = curr_cr - prev_cr
                    if diff >= 10:
                        rising_up.append({"keyword": kw, "root": root,
                                          "prev": round(prev_cr, 1), "curr": round(curr_cr, 1),
                                          "diff": round(diff, 1)})
                    elif diff <= -10:
                        rising_down.append({"keyword": kw, "root": root,
                                            "prev": round(prev_cr, 1), "curr": round(curr_cr, 1),
                                            "diff": round(diff, 1)})

                # 새로 급등
                prev_labels = prev.get("labels", [])
                curr_labels = curr.get("labels", [])
                if "🔥급등" in curr_labels and "🔥급등" not in prev_labels:
                    new_rising.append({"keyword": kw, "root": root,
                                       "change_rate": curr_cr})

                # 약사가치 비교
                prev_val = prev.get("pharma_value", 0)
                curr_val = curr.get("pharma_value", 0)
                if curr_val - prev_val >= 0.5:
                    value_up.append({"keyword": kw, "root": root,
                                     "prev": prev_val, "curr": curr_val})
                elif prev_val - curr_val >= 0.5:
                    value_down.append({"keyword": kw, "root": root,
                                       "prev": prev_val, "curr": curr_val})

        # 사라진 키워드
        for kw in prev_compounds:
            if kw not in curr_compounds:
                gone_compounds.append({"keyword": kw, "root": root})

    # 중요도 순 정렬
    new_compounds.sort(key=lambda x: x["pharma_value"], reverse=True)
    rising_up.sort(key=lambda x: x["diff"], reverse=True)
    rising_down.sort(key=lambda x: x["diff"])

    return {
        "prev_time": prev_time,
        "new_compounds": new_compounds[:10],
        "gone_compounds": gone_compounds[:10],
        "rising_up": rising_up[:10],
        "rising_down": rising_down[:10],
        "new_rising": new_rising[:5],
        "value_up": value_up[:10],
        "value_down": value_down[:10],
    }


# ══════════════════════════════════════════════════════════
#  내가 이미 쓴 글 교차검증 (inflow-keyword-analyzer 연동)
# ══════════════════════════════════════════════════════════

# inflow-keyword-analyzer 저장소가 매일 갱신하는 내 블로그 글 목록(공개 raw JSON)
INFLOW_POSTS_URL = (
    "https://raw.githubusercontent.com/justpassthrough/"
    "inflow-keyword-analyzer/main/data/my_posts.json"
)


def fetch_my_posts():
    """내가 이미 쓴 블로그 글 목록을 가져온다.

    inflow-keyword-analyzer 저장소가 매일 RSS로 갱신하는 my_posts.json을
    그대로 읽어온다. 실패하면 빈 리스트를 돌려줘서 분석 자체는 멈추지 않게 한다.
    """
    try:
        r = requests.get(INFLOW_POSTS_URL, timeout=15)
        r.raise_for_status()
        data = r.json()
        posts = data.get("posts", []) if isinstance(data, dict) else []
        # 각 글의 검색용 텍스트(제목+요약)를 미리 만들어 둔다.
        for p in posts:
            text = f"{p.get('title', '')} {p.get('summary', '')}"
            p["_search_text"] = re.sub(r"\s+", " ", text).strip()
        print(f"  내 블로그 글 {len(posts)}개 로드 (교차검증용)")
        return posts
    except Exception as e:
        print(f"  [경고] 내 글 목록 로드 실패 — 교차검증 스킵: {e}")
        return []


REWRITE_AFTER_DAYS = 15


def load_serp():
    """실제 검색 화면 확인 결과(data/serp.json)를 읽는다. 없으면 빈 dict.
    serp.json 은 미니PC(집 IP)의 serp-check 가 상위 후보를 네이버 모바일 검색으로 열어 기록한 것
    (Actions IP 는 검색 페이지가 막혀서 여기서 직접 못 본다). 키워드별 최신 1건, 3일마다 갱신."""
    path = os.path.join(DATA_DIR, "serp.json")
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f).get("items", {})
    except (ValueError, OSError):
        return {}


SERP_FIELDS = ("checked_at", "median_age_days", "fresh_30d", "my_rank", "first_blog_y", "shop_y", "shop_above_blog")


def serp_for(items, keyword):
    """키워드의 검색 화면 기록(없으면 None). median_age_days=상위 5개 블로그 글 나이 중앙값, my_rank=내 글 순위,
    first_blog_y=블로그 영역이 화면 위에서 몇 px, shop_above_blog=쇼핑 블록이 블로그 위를 덮는지"""
    hit = items.get(keyword.replace(" ", "").upper())
    if not hit or hit.get("status") != 200:
        return None
    return {k: hit.get(k) for k in SERP_FIELDS}


def _days_since(date_str):
    try:
        return (datetime.now() - datetime.strptime(date_str[:10], "%Y-%m-%d")).days
    except (ValueError, TypeError):
        return None


# 같은 대상의 다른 표기(글 제목은 '코큐텐', 검색어는 '코엔자임Q10'). 유입 분석기의 ENTITY_ALIAS 와 같은 뜻으로 맞춘다.
# 일본 도시 이름은 '일본'으로 본다('오사카 마운자로' = '일본 마운자로' 글 하나로 받는 질문).
ENTITY_ALIAS = {
    "코큐텐": "코엔자임q10", "coq10": "코엔자임q10", "유비퀴놀": "코엔자임q10", "유비퀴논": "코엔자임q10",
    "밀크시슬": "밀크씨슬", "엠에스엠": "msm", "쿼세틴": "퀘르세틴", "쿼르세틴": "퀘르세틴",
    "오사카": "일본", "도쿄": "일본", "후쿠오카": "일본", "교토": "일본", "삿포로": "일본", "오키나와": "일본",
}
# 대상 없이 범위만 넓은 말. 같은 대상을 글 제목으로 쓴 적이 있으면 '○○ 효능' 은 같은 질문의 반복이라 이 말은 빼고 맞춘다
# (2026-09-19: '코엔자임Q10 효능'이 코큐텐 글 3편 직후에도 3일 내내 1순위로 나갔고 글쓰기 앱이 매번 탈락시켰다).
BROAD_TOKENS = {"효능", "효과", "영양제", "정보", "종류"}


def _norm_match(text):
    """매칭용 정규화: 소문자 + 띄어쓰기 제거 + 표기 통일('코엔자임 Q10' = '코엔자임Q10' = '코큐텐')."""
    t = re.sub(r"\s+", "", text.lower())
    for src, dst in ENTITY_ALIAS.items():
        t = t.replace(src, dst)
    return t


def _post_covers_keyword(keyword, post):
    """글 한 편이 복합키워드를 '이미 다뤘는지' 판단.

    복합키워드를 띄어쓰기로 쪼갠 모든 토큰이 글 제목+요약에 전부 들어 있으면
    그 주제를 이미 쓴 것으로 본다. (예: '마운자로 고용량' → '마운자로'와 '고용량'이
    모두 글에 등장해야 매칭) 띄어쓰기·표기 변형은 무시하고, 범위만 넓은 말(효능·효과…)은
    나머지 말이 글 제목에 있으면 맞은 것으로 친다.
    """
    text = post.get("_match_text")
    if text is None:
        text = post["_match_text"] = _norm_match(post.get("_search_text", ""))
        post["_match_title"] = _norm_match(post.get("title", ""))
    tokens = [_norm_match(t) for t in keyword.split() if t]
    if not tokens:
        return False
    specific = [t for t in tokens if t not in BROAD_TOKENS]
    if specific and len(specific) < len(tokens):
        return all(t in post["_match_title"] for t in specific)
    return all(t in text for t in tokens)


def mark_already_written(all_results, posts):
    """추천 복합키워드마다 '이미 쓴 글' 여부를 표시한다.

    all_results 안의 compound dict에 직접 필드를 추가하므로,
    같은 객체를 참조하는 top_recommendations 등에도 자동 반영된다.
    반환값은 (검사한 키워드 수, 이미 쓴 수)이다.
    """
    checked = 0
    written = 0
    for r in all_results:
        for c in r.get("compounds", []):
            kw = c.get("keyword", "")
            checked += 1
            matches = [p for p in posts if _post_covers_keyword(kw, p)]
            if matches:
                # 가장 최근에 쓴 글을 대표로 연결
                best = max(matches, key=lambda p: p.get("date", ""))
                days = _days_since(best.get("date", ""))
                # 15일이 지난 글은 '이미 씀'으로 막지 않는다(사용자 결정 2026-09-17: 아직 인기면 다시 쓸 만함).
                # already_written 은 읽는 쪽(글쓰기 앱)이 후보에서 빼는 표시라, 다시 쓸 수 있으면 False 로 둔다.
                c["already_written"] = days is None or days < REWRITE_AFTER_DAYS
                c["previously_written"] = True
                c["days_since_written"] = days
                c["matched_post"] = {
                    "title": best.get("title", ""),
                    "url": best.get("url", ""),
                    "date": best.get("date", ""),
                }
                if c["already_written"]:
                    written += 1
            else:
                c["already_written"] = False
                c["previously_written"] = False
                c["days_since_written"] = None
                c["matched_post"] = None
    return checked, written


# ══════════════════════════════════════════════════════════
#  메인 파이프라인
# ══════════════════════════════════════════════════════════

def main():
    print("=" * 60)
    print("키워드 딥다이브 스캐너 시작")
    print("=" * 60)

    if not NAVER_CLIENT_ID:
        print("[경고] NAVER_CLIENT_ID 환경변수가 없습니다. 빈 결과로 진행합니다.")

    previous = load_previous()
    roots = load_roots()
    known_products = load_known_products()
    root_data = load_all_roots()

    serp_items = load_serp()
    position_priors = root_position_priors(serp_items, roots)
    all_results = []
    results_by_root = {}
    all_unidentified = {}  # word → {count, found_from}

    all_roots_norm = {r["keyword"].replace(" ", "").upper() for r in roots}
    for root_info in roots:
        root = root_info["keyword"]
        root_norm = root.replace(" ", "").upper()
        print(f"\n── 뿌리: {root} ({root_info['status']}) ──")

        # 1. 복합키워드 마이닝
        compounds, all_titles, news_titles = mine_compound_keywords(root)
        print(f"  발견된 복합키워드: {len(compounds)}개")

        # 1.5. 함께 많이 찾는 (요즘 인기) 키워드 수집
        cosearch_results = fetch_cosearch_trending(root)
        cosearch_trending_set = set()  # "요즘 인기" 배지가 붙은 키워드
        for cs in cosearch_results:
            query = cs["query"]
            if cs["is_trending"]:
                cosearch_trending_set.add(query)
            # 다른 뿌리의 이름이 든 검색어는 그 뿌리에서 다룬다(레스베라트롤 밑에 '베르베린'이 붙어 같은 글감이 두 번 추천되던 것)
            qn = query.replace(" ", "").upper()
            if root_norm not in qn and any(o in qn for o in all_roots_norm if o != root_norm):
                continue
            # 기존 복합키워드 풀에 합류 (중복 방지)
            if query not in compounds:
                compounds.append(query)

        if cosearch_results:
            print(f"  → cosearch 합류 후 총 복합키워드: {len(compounds)}개")

        time.sleep(1.0)  # 다음 뿌리 처리 전 딜레이

        if not compounds:
            results_by_root[root] = {"compounds": [], "rising": [], "news_events": []}
            continue

        # 2. DataLab 비교
        datalab_results = compare_datalab(compounds)

        # 2.5. 검색광고 API — 월간 절대 검색수 + 경쟁정도 (키 없으면 빈 dict)
        volume_map = fetch_search_volume(compounds)
        if volume_map:
            print(f"  → 검색광고 검색량 수집: {len(volume_map)}개 키워드")

        # 3. 각 복합키워드 분석
        compound_details = []
        rising = []

        for kw in compounds:
            # 회사/주식명(고려아연 등)은 cosearch 경로로도 들어오므로 여기서 일괄 제외
            if is_excluded_company(kw):
                continue
            dl = datalab_results.get(kw, {"volume": None, "change_rate": None, "trend_rate": None, "type": "longtail"})
            intent, intent_score = _classify_intent(kw)

            # 롱테일: DataLab 데이터 없으면 블로그 카운트로 판단
            blog_count = None
            if dl["type"] == "longtail":
                lt = evaluate_longtail(kw)
                blog_count = lt["blog_count"]
                if not lt["has_demand"]:
                    continue  # 수요 없는 롱테일 스킵

            # 전문가 갭
            expert_gap = calc_expert_gap(kw)

            # 브릿지 감지
            is_bridge, bridge_target = detect_bridge(kw, roots)

            # 약사 가치 (시점 무관 전문성 적합도)
            pharma_value = calc_pharma_value(kw, intent_score, expert_gap)

            # 검색광고 기반 절대 검색량 + 경쟁정도 + 기회점수
            vol = lookup_volume(volume_map, kw)
            search_volume = vol["total"] if vol else None
            comp_idx = vol["comp_idx"] if vol else None
            # 모멘텀 = 3일 급등/7일 추세 중 강한 쪽
            momentum = momentum_of(dl.get("change_rate"), dl.get("trend_rate"))
            sat, sat_label = saturation_label(expert_gap.get("total"), search_volume)
            expert_gap["ratio"] = sat
            expert_gap["label"] = sat_label
            serp = serp_for(serp_items, kw)
            opportunity_score, score_parts = calc_opportunity(search_volume, momentum, intent, sat_label, serp,
                                                              position_priors.get(root))
            opp_label = opportunity_label(search_volume, sat_label, serp)

            # 추천점수 = 기회점수(모멘텀·경쟁·검색량·약사보정 이미 반영)
            recommend_score = calc_recommend_score(opportunity_score, pharma_value)

            # cosearch trending 여부
            is_cosearch_trending = kw in cosearch_trending_set

            # 라벨 (급등 배지는 모멘텀=3일/7일 중 강한 쪽 기준)
            labels = _make_labels(intent_score, momentum, is_bridge, dl["type"])
            if is_cosearch_trending:
                labels.append("🔍네이버인기")
            if opp_label and opp_label.startswith("💎"):
                labels.append("💎황금")

            detail = {
                "keyword": kw,
                "volume": dl["volume"],
                "change_rate": dl["change_rate"],
                "trend_rate": dl.get("trend_rate"),
                "momentum": momentum,
                "type": dl["type"],
                "intent": intent,
                "intent_score": intent_score,
                "expert_gap": expert_gap,
                "saturation": sat,
                "saturation_label": sat_label,
                "pharma_value": pharma_value,
                "recommend_score": recommend_score,
                "search_volume": search_volume,
                "comp_idx": comp_idx,
                "opportunity_score": opportunity_score,
                "score_parts": score_parts,
                "opportunity_label": opp_label,
                "serp": serp,
                "labels": labels,
                "is_bridge": is_bridge,
                "bridge_target": bridge_target,
                "cosearch_trending": is_cosearch_trending,
            }
            if blog_count is not None:
                detail["blog_count"] = blog_count

            compound_details.append(detail)

            # 급등 감지
            if dl.get("change_rate") is not None and dl["change_rate"] >= 20:
                rising.append(kw)

        # 기회점수순 정렬 (검색량 100 미만은 맨 뒤로).
        # 검색광고 데이터가 없으면 약사가치로 폴백.
        def _sort_key(x):
            sv = x.get("search_volume")
            opp = x.get("opportunity_score")
            score = opp if opp is not None else x.get("pharma_value", 0)
            has_demand = 1 if (isinstance(sv, int) and sv >= 100) else 0
            return (has_demand, score)
        compound_details.sort(key=_sort_key, reverse=True)
        compound_details = merge_variants(compound_details)

        # 4. 뉴스 이벤트
        news_events = detect_news_events(news_titles, root)

        # 5. 미확인 후보
        candidates = find_unidentified_candidates(all_titles, root, known_products, roots)
        for c in candidates:
            word = c["word"]
            if word in all_unidentified:
                all_unidentified[word]["count"] += c["count"]
                if root not in all_unidentified[word]["found_from"]:
                    all_unidentified[word]["found_from"].append(root)
            else:
                all_unidentified[word] = {
                    "count": c["count"],
                    "found_from": [root],
                    "first_seen": datetime.now().strftime("%Y-%m-%d"),
                }

        result = {
            "keyword": root,
            "status": root_info["status"],
            "category": root_info.get("category", ""),
            "compounds": compound_details[:20],  # 상위 20개
            "rising": rising,
            "news_events": news_events[:5],
        }
        all_results.append(result)
        results_by_root[root] = result

        print(f"  분석 완료: {len(compound_details)}개 복합키워드, {len(rising)}개 급등")

    # 급등 키워드 2차 cosearch('급등 키워드에서 추가 발견')는 2026-09-17 제거:
    # 급등 230개를 10분간 긁어 접힌 섹션 10개만 남기던 단계(사용자: 거의 안 봄). 필드는 읽는 쪽 호환용으로 빈 목록 유지.
    deep_cosearch = []

    # ── 전체 통합 추천 ──
    roots_norm = {r["keyword"].replace(" ", "").upper() for r in roots}
    # 브랜드/제품명(트리어드 오메가3·종근당 유산균 등)을 전체 표에서 제거한다(2026-09-11).
    #   히어로뿐 아니라 표 전체에서 빼야 대시보드·글쓰기 툴이 읽는 목록까지 브랜드가 안 섞인다.
    #   판별은 '이름 목록'(brand_name_reason, 오프라인)만 사용.
    #   뿌리 성분 자체(오메가3·콜라겐 등)는 남긴다.
    _brand_removed = []
    for r in all_results:
        kept = []
        for c in r["compounds"]:
            knorm = c.get("keyword", "").replace(" ", "").upper()
            if knorm not in roots_norm and brand_name_reason(c.get("keyword", ""), roots_norm):
                _brand_removed.append(c["keyword"])
                continue
            kept.append(c)
        r["compounds"] = kept
    if _brand_removed:
        print(f"  🧹 브랜드/제품명 {len(_brand_removed)}개 제외(표·추천에서 제거): "
              f"{', '.join(_brand_removed[:8])}{'…' if len(_brand_removed) > 8 else ''}")

    # ── 내가 이미 쓴 글 교차검증 (추천을 뽑기 전에 — 예전엔 뽑은 뒤라 TOP7에 쓴 글이 그대로 들어갔다) ──
    my_posts = fetch_my_posts()
    checked_cnt, written_cnt = mark_already_written(all_results, my_posts)
    coverage = {
        "my_posts_count": len(my_posts),
        "checked": checked_cnt,
        "already_written": written_cnt,
        "gap": checked_cnt - written_cnt,
    }
    if my_posts:
        print(f"\n── 교차검증: {checked_cnt}개 중 최근 {REWRITE_AFTER_DAYS}일 안에 쓴 글 {written_cnt}개 "
              f"(그보다 오래된 글은 재작성 후보로 남김) ──")

    serp_n = sum(1 for r in all_results for c in r["compounds"] if c.get("serp"))
    print(f"  검색 화면 확인 결과가 붙은 키워드: {serp_n}개")

    all_compounds = []
    for r in all_results:
        for c in r["compounds"]:
            c["root"] = r["keyword"]
            all_compounds.append(c)
    # 히어로(오늘 쓸 글감)는 '실제로 조회수 나올' 것만 → 검색량 하한 적용.
    # 월 300 이상, 또는 월 150 이상이면서 급등(모멘텀≥40%)인 반짝 키워드까지 허용.
    def _hero_ok(x):
        sv = x.get("search_volume")
        if not isinstance(sv, int):
            return False
        if sv >= 300:
            return True
        m = x.get("momentum")
        return sv >= 150 and m is not None and m >= 40
    hero_pool = [c for c in all_compounds if _hero_ok(c)]
    hero_pool.sort(key=lambda x: x.get("recommend_score") or 0, reverse=True)
    # 히어로 선정: 최근 15일 안에 쓴 글·브랜드 제품 제외 + 표기 변형(띄어쓰기·어순) 중복 제거.
    # 뿌리당 개수 제한은 두지 않는다(사용자 결정 2026-09-17: 잘 먹히는 분야가 다 차지해도 됨).
    top_recommendations = []
    _seen_hero = set()
    for c in hero_pool:
        keys = _variant_keys(c["keyword"])
        if any(k in _seen_hero for k in keys):
            continue
        if c.get("already_written"):
            continue
        if is_brand_product(c, roots_norm):
            continue
        if not winnable_spot(c, roots_norm):
            continue
        _seen_hero.update(keys)
        top_recommendations.append(c)
        if len(top_recommendations) >= 7:
            break

    # ── 지금 당장 쓸 1순위 ──
    # = 추천 목록의 맨 위(최근 15일 안에 쓴 글·브랜드는 이미 빠져 있음)
    today_pick = top_recommendations[0] if top_recommendations else None
    if today_pick:
        print(f"  🎯 지금 당장 쓸 1순위: {today_pick.get('keyword')} "
              f"(검색 {today_pick.get('search_volume')}, 기회 {today_pick.get('recommend_score')})")

    # ── 거의 빈 스캔이면 여기서 멈춘다 (아래의 뿌리 생명주기·latest.json·히스토리 저장을 모두 건너뜀) ──
    thin = thin_scan_reason(len(roots), len(all_results), len(top_recommendations))
    if thin:
        print(f"\n[중단] 스캔이 거의 비어 저장하지 않습니다 — {thin}.")
        print("  네트워크가 끊겼을 가능성이 큽니다. latest.json·root_keywords.json 은 이전 그대로 둡니다.")
        sys.exit(THIN_SCAN_EXIT)

    # ── 미확인 후보 정리 ──
    unidentified_list = [
        {"word": w, "count": info["count"], "found_from": info["found_from"],
         "first_seen": info["first_seen"]}
        for w, info in sorted(all_unidentified.items(), key=lambda x: x[1]["count"], reverse=True)
    ][:15]

    # ── 추이 비교 ──
    changes = compare_with_previous(previous, all_results)
    if changes["prev_time"]:
        print(f"\n── 이전({changes['prev_time']}) 대비 변화 ──")
        print(f"  새 복합키워드: {len(changes['new_compounds'])}개")
        print(f"  새 급등: {len(changes['new_rising'])}개")
        print(f"  변화율 상승: {len(changes['rising_up'])}개")
        print(f"  변화율 하락: {len(changes['rising_down'])}개")

    # ── 생명주기 업데이트 ──
    root_data = update_lifecycle(root_data, results_by_root)
    save_roots(root_data)

    # ── API 사용량 경고 ──
    datalab_this_run = _api_counter["datalab"]
    estimated_daily = datalab_this_run * RUNS_PER_DAY
    usage_pct = round(estimated_daily / DATALAB_DAILY_LIMIT * 100, 1)
    api_usage = {
        "datalab_this_run": datalab_this_run,
        "estimated_daily": estimated_daily,
        "daily_limit": DATALAB_DAILY_LIMIT,
        "usage_pct": usage_pct,
        "warning": usage_pct >= 80,
    }
    if usage_pct >= 80:
        print(f"\n⚠️ API 한도 경고: 이번 실행 DataLab {datalab_this_run}회 "
              f"× {RUNS_PER_DAY}회/일 = {estimated_daily}회 "
              f"(한도 {DATALAB_DAILY_LIMIT}의 {usage_pct}%)")
        print(f"   뿌리 키워드 정리가 필요합니다!")
    else:
        print(f"\n📊 API 사용량: DataLab {datalab_this_run}회/실행, "
              f"일 예상 {estimated_daily}회 ({usage_pct}%)")

    # ── 결과 저장 ──
    output = {
        "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
        # 실행 장소에 따라 updated_at 의 시간대가 다르다(Actions=UTC, 미니PC=KST) → 읽는 쪽이 헷갈리지 않게 시간대가 든 값도 함께 적는다
        "updated_at_iso": datetime.now().astimezone().isoformat(timespec="minutes"),
        "roots": all_results,
        "today_pick": today_pick,
        "top_recommendations": top_recommendations,
        "deep_cosearch_trending": deep_cosearch,
        "unidentified_candidates": unidentified_list,
        "changes": changes,
        "api_usage": api_usage,
        "coverage": coverage,
    }

    latest_path = os.path.join(DATA_DIR, "latest.json")
    with open(latest_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"\n결과 저장: {latest_path}")

    # 히스토리 저장
    os.makedirs(HISTORY_DIR, exist_ok=True)
    history_name = datetime.now().strftime("%Y%m%d_%H%M") + ".json"
    history_path = os.path.join(HISTORY_DIR, history_name)
    with open(history_path, "w", encoding="utf-8") as f:
        json.dump(output, f, ensure_ascii=False, indent=2)
    print(f"히스토리 저장: {history_path}")

    print("\n" + "=" * 60)
    print("딥다이브 스캐너 완료")
    print("=" * 60)


if __name__ == "__main__":
    main()
