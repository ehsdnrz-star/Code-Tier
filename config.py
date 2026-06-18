"""
config.py — 봇 설정값 모음
이 파일만 수정하면 됨

⚠️ 민감 정보 (토큰)는 .env 파일에 별도 저장!
"""
import os
from pathlib import Path

# .env 파일 로드 (있으면)
def _load_env():
    env_path = Path(__file__).parent / ".env"
    if env_path.exists():
        with open(env_path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    key, val = line.split("=", 1)
                    os.environ.setdefault(key.strip(), val.strip())

_load_env()

# ===== Discord 설정 =====
# .env 파일에 DISCORD_TOKEN=xxxxx 형식으로 저장
DISCORD_TOKEN     = os.environ.get("DISCORD_TOKEN", "")
RESULT_CHANNEL_ID = int(os.environ.get("RESULT_CHANNEL_ID", "123456789"))  # 내전 결과 자동 전송할 채널 ID

# ===== DB 설정 =====
DB_PATH = "clan_bot.db"

# ===== 레이팅 시스템 =====
DEFAULT_RATING = 1000          # 기본 시작 점수 (등록 안 한 신규 인원)
K_FACTOR       = 32            # ELO 변동폭

# 포지션 배율 (등록 순서별 차등)
MAIN_POSITION_MULT = 1.0   # 메인포지션 → 100%
SUB_POSITION_MULTS = [
    0.9,   # 서브1 → 90%
    0.8,   # 서브2 → 80%
    0.7,   # 서브3 → 70%
    0.6,   # 서브4 → 60%
]
OFF_POSITION_MULT  = 0.75  # 등록 안 된 포지션 → 75%
MAX_SUB_POSITIONS  = 4     # 서브포지션 최대 등록 수

# 연승/연패 보정
STREAK_BONUS_THRESHOLD = 3     # 3연승 이상 보너스
STREAK_BONUS_AMOUNT    = 3     # 연승 보너스 점수 (5 → 3 약화)
STREAK_LOSS_DAMPENING  = 1.0   # 연패 완화 제거 (0.8 → 1.0, 약자가 자기 점수로 빠르게 수렴)

# 기여도 보너스/패널티 (KDA + 딜점유율 기반, 최대 ±5점)
CONTRIBUTION_MAX = 5.0

# ===== 내전 업로드 누락 감지 =====
UPLOAD_REMINDER_HOURS = 6      # 내전시작 마킹 후 N시간 내 업로드 없으면 알림
# ===== 내전 세션 설정 =====
SCRIM_SESSION_TIMEOUT_MIN = 15  # 세션 모집 자동 만료 시간 (분)


# ===== 포지션 정의 =====
VALID_POSITIONS = ["Top", "Jungle", "Middle", "Bot", "Supporter"]
POSITION_ALIASES = {
    # 한글
    "탑": "Top", "정글": "Jungle", "미드": "Middle",
    "원딜": "Bot", "봇": "Bot", "서폿": "Supporter", "서포터": "Supporter",
    # 영문 (대소문자 무관)
    "top": "Top", "jungle": "Jungle", "jng": "Jungle", "jg": "Jungle",
    "mid": "Middle", "middle": "Middle",
    "bot": "Bot", "adc": "Bot",
    "sup": "Supporter", "supp": "Supporter", "supporter": "Supporter",
}

POSITION_EMOJI = {
    "Top": "🛡️", "Jungle": "🌲", "Middle": "⚔️",
    "Bot": "🏹", "Supporter": "💊"
}

POSITION_KR = {
    "Top": "탑", "Jungle": "정글", "Middle": "미드",
    "Bot": "원딜", "Supporter": "서폿"
}


def normalize_position(text: str) -> str:
    """포지션 이름 정규화 — 한글/영문/약어를 표준 형식으로"""
    text = text.strip()
    if text in VALID_POSITIONS:
        return text
    return POSITION_ALIASES.get(text.lower(), POSITION_ALIASES.get(text, ""))


# ===== 게스트 시스템 =====
GUEST_TAG = "GUEST"             # 게스트 라이엇 태그 (고정)
GUEST_PREFIX = "게스트/"         # 게스트 닉네임 prefix
GUEST_MAX_PER_SESSION = 2       # 게임당 최대 게스트 수

# 티어별 표준 레이팅
GUEST_TIER_RATINGS = {
    "골드":         1000,
    "플래티넘":     1150,
    "에메랄드":     1250,
    "다이아":       1400,
    "마스터":       1600,
    "그랜드마스터": 1700,
    "챌린저":       1850,
}

# 티어 별칭 (한글/영문/약어 → 표준명)
TIER_ALIASES = {
    # 골드
    "골드": "골드", "골": "골드", "gold": "골드",
    # 플래티넘
    "플래티넘": "플래티넘", "플래": "플래티넘", "플레": "플래티넘", "플": "플래티넘",
    "platinum": "플래티넘", "plat": "플래티넘",
    # 에메랄드
    "에메랄드": "에메랄드", "에메": "에메랄드", "에": "에메랄드",
    "emerald": "에메랄드",
    # 다이아
    "다이아": "다이아", "다이아몬드": "다이아", "다이": "다이아", "다": "다이아",
    "diamond": "다이아", "dia": "다이아",
    # 마스터
    "마스터": "마스터", "마": "마스터", "master": "마스터",
    # 그랜드마스터
    "그랜드마스터": "그랜드마스터", "그마": "그랜드마스터", "그랜드": "그랜드마스터",
    "grandmaster": "그랜드마스터", "gm": "그랜드마스터",
    # 챌린저
    "챌린저": "챌린저", "챌": "챌린저", "challenger": "챌린저",
}

# 게스트 닉네임에 표시되는 짧은 티어 (예: 게스트/미드/플)
TIER_SHORT = {
    "골드":         "골",
    "플래티넘":     "플",
    "에메랄드":     "에",
    "다이아":       "다",
    "마스터":       "마",
    "그랜드마스터": "그마",
    "챌린저":       "챌",
}

# 게스트 닉네임에 표시되는 짧은 포지션 (예: 게스트/미드/플)
POSITION_KR_SHORT = {
    "Top": "탑", "Jungle": "정글", "Middle": "미드",
    "Bot": "원딜", "Supporter": "서폿"
}


def normalize_tier(text: str) -> str:
    """티어 이름 정규화 — 한글/영문/약어를 표준 형식으로. 매칭 안 되면 빈 문자열"""
    text = text.strip().lower()
    return TIER_ALIASES.get(text, "")


def get_guest_rating(tier: str) -> int:
    """티어로 표준 레이팅 반환. 매칭 안 되면 0"""
    normalized = normalize_tier(tier)
    return GUEST_TIER_RATINGS.get(normalized, 0)


def is_guest_name(riot_name: str) -> bool:
    """라이엇 닉네임이 게스트인지 판별 (게스트/로 시작)"""
    return bool(riot_name) and riot_name.startswith(GUEST_PREFIX)


def parse_guest_input(text: str):
    """
    '게스트/미드/플래' → ('Middle', '플래티넘', 1150, '게스트/미드/플')
    파싱 실패 시 (None, None, 0, '')
    """
    text = text.strip()
    if not text.startswith(GUEST_PREFIX):
        return None, None, 0, ""
    parts = text.split("/")
    if len(parts) != 3:
        return None, None, 0, ""

    _, pos_input, tier_input = parts
    position = normalize_position(pos_input)
    tier = normalize_tier(tier_input)
    if not position or not tier:
        return None, None, 0, ""

    rating = GUEST_TIER_RATINGS.get(tier, 0)
    # 정규화된 닉 (예: '게스트/미드/플')
    normalized_nick = f"{GUEST_PREFIX}{POSITION_KR_SHORT[position]}/{TIER_SHORT[tier]}"
    return position, tier, rating, normalized_nick


# ===== 닉네임 정규화 (검색/매칭용) =====
def normalize_nick(name: str) -> str:
    """
    닉네임 정규화 — 공백 제거 + 소문자 변환

    예시:
        'Code CK'  → 'codeck'
        'CODE CK'  → 'codeck'
        'codeck'   → 'codeck'
        'Code  CK' → 'codeck'  (공백 2개도)

    클랜 내 닉 중복 없음 가정. 정규화 키로 검색/매칭에 사용.
    """
    if not name:
        return ""
    return name.replace(" ", "").lower()


def parse_nick_input(text: str):
    """
    사용자 입력에서 (닉, 태그) 추출. 태그 없어도 OK.

    예시:
        'Code CK'        → ('Code CK', '')
        'Code CK#KR1'    → ('Code CK', 'KR1')
        '코드 ck'         → ('코드 ck', '')
    """
    text = (text or "").strip()
    if "#" in text:
        parts = text.rsplit("#", 1)
        return parts[0].strip(), parts[1].strip()
    return text, ""


# ===============================================================
# 시즌 2: 새 점수 시스템 (단순 ±20 + 매치업 + 가속)
# ===============================================================

# 기본 변동량
BASE_WIN_POINTS  = 20      # 승리 기본 점수
BASE_LOSE_POINTS = -20     # 패배 기본 점수

# 매치업 보정 (옵션 C: 약자 우선 혼합)
# 약팀 vs 강팀 점수차 기반
MATCHUP_TIER1_THRESHOLD = 200     # 200점 이상 차이
MATCHUP_TIER2_THRESHOLD = 400     # 400점 이상 차이

# 약팀이 이김 (반전!): +1 or +2
# 약팀이 짐 (예상):    +1 or +2 (어려운 매치, 부분 보호)
# 강팀이 이김 (예상):  -1 or -2 (당연한 결과)
# 강팀이 짐 (반전):    -2 or -4 (큰 페널티)

# 연승/연패 단계별 가속
STREAK_LEVELS = [
    # (최소 연승/연패 수, 보너스/페널티)
    (3, 3),   # 3-4연승: +3
    (5, 5),   # 5-6연승: +5
    (7, 7),   # 7-8연승: +7
    (9, 9),   # 9+: +9
]


# ===============================================================
# 티어 매핑 (50점 단위)
# ===============================================================
# 4 = 최하위, 1 = 최상위 (LoL 표준)

TIER_RANGES = [
    # (min_rating, tier_name, sub_division, emoji)
    # 챌린저 (단일)
    (2200, "챌린저",   None, "👑"),
    # 그랜드마스터 (단일)
    (2000, "그랜드마스터", None, "🔴"),
    # 마스터 (단일)
    (1800, "마스터",   None, "🟣"),
    # 다이아 (4단계)
    (1750, "다이아", 1, "💎"),
    (1700, "다이아", 2, "💎"),
    (1650, "다이아", 3, "💎"),
    (1600, "다이아", 4, "💎"),
    # 에메랄드
    (1550, "에메랄드", 1, "🟢"),
    (1500, "에메랄드", 2, "🟢"),
    (1450, "에메랄드", 3, "🟢"),
    (1400, "에메랄드", 4, "🟢"),
    # 플래티넘
    (1350, "플래티넘", 1, "🔵"),
    (1300, "플래티넘", 2, "🔵"),
    (1250, "플래티넘", 3, "🔵"),
    (1200, "플래티넘", 4, "🔵"),
    # 골드
    (1150, "골드", 1, "🟡"),
    (1100, "골드", 2, "🟡"),
    (1050, "골드", 3, "🟡"),
    (1000, "골드", 4, "🟡"),
    # 실버 이하 (1000 미만)
    (0,    "실버이하", None, "⚪"),
]


def get_tier_info(rating: float) -> dict:
    """
    점수를 티어 정보로 변환

    예시:
        1720 → {"tier": "다이아", "division": 2, "emoji": "💎",
                "label": "💎 다이아 2", "full": "1720 💎 다이아 2"}
        1850 → {"tier": "마스터", "division": None, "emoji": "🟣",
                "label": "🟣 마스터", "full": "1850 🟣 마스터"}
    """
    rating = int(rating)
    for min_r, tier, div, emoji in TIER_RANGES:
        if rating >= min_r:
            if div is None:
                label = f"{emoji} {tier}"
            else:
                label = f"{emoji} {tier} {div}"
            return {
                "rating": rating,
                "tier": tier,
                "division": div,
                "emoji": emoji,
                "label": label,
                "full": f"{rating} {label}",
            }
    # 최하위 fallback
    return {
        "rating": rating, "tier": "실버이하", "division": None,
        "emoji": "⚪", "label": "⚪ 실버이하",
        "full": f"{rating} ⚪ 실버이하",
    }


def tier_to_rating_range(tier_input: str) -> tuple:
    """
    티어명을 점수 범위로 변환 (운영진 산정 보조)

    예시:
        "다이아 2"  → (1700, 1749)
        "마스터"    → (1800, 1999)
        "골드 4"    → (1000, 1050)
    """
    tier_input = tier_input.strip()
    # 티어명 + 숫자 분리
    parts = tier_input.split()
    if len(parts) == 2:
        tier_name, div = parts[0], parts[1]
        try:
            div = int(div)
        except ValueError:
            div = None
    else:
        tier_name = parts[0]
        div = None

    # 한글 변환 (영문 입력 대응)
    tier_kr_map = {
        "iron": "아이언", "bronze": "브론즈", "silver": "실버",
        "gold": "골드", "platinum": "플래티넘", "plat": "플래티넘",
        "emerald": "에메랄드", "eme": "에메랄드",
        "diamond": "다이아", "dia": "다이아",
        "master": "마스터", "grandmaster": "그랜드마스터",
        "gm": "그랜드마스터", "challenger": "챌린저", "chal": "챌린저",
    }
    tier_name = tier_kr_map.get(tier_name.lower(), tier_name)

    # 매칭
    for min_r, t, d, _ in TIER_RANGES:
        if t == tier_name and (d == div or (d is None and div is None)):
            # 자기보다 큰 min_r 중 가장 작은 것 = 바로 위 티어 시작점
            higher = [m for m, *_ in TIER_RANGES if m > min_r]
            max_r = min(higher) - 1 if higher else min_r + 199
            return (min_r, max_r)
    return None
