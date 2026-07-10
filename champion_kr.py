"""
champion_kr.py — LoL 챔피언 영어 internal name → 한글 표시명 매핑

리플레이 분석 시 챔피언 이름은 영어로 추출되지만, 한국 클랜 환경이라
모든 화면 표시는 한글로 변환합니다.

매핑되지 않은 챔피언은 영어 원본을 그대로 반환 (안전한 폴백).
"""

# 영어 internal name (대소문자, 공백 무관) → 한글 표시명
CHAMPION_KR = {
    # A
    "aatrox": "아트록스",
    "ahri": "아리",
    "akali": "아칼리",
    "akshan": "아크샨",
    "alistar": "알리스타",
    "ambessa": "암베사",
    "amumu": "아무무",
    "anivia": "애니비아",
    "annie": "애니",
    "aphelios": "아펠리오스",
    "ashe": "애쉬",
    "aurelionsol": "아우렐리온 솔",
    "aurora": "오로라",
    "azir": "아지르",
    # B
    "bard": "바드",
    "belveth": "벨베스",
    "blitzcrank": "블리츠크랭크",
    "brand": "브랜드",
    "braum": "브라움",
    "briar": "브라이어",
    # C
    "caitlyn": "케이틀린",
    "camille": "카밀",
    "cassiopeia": "카시오페아",
    "chogath": "초가스",
    "corki": "코르키",
    # D
    "darius": "다리우스",
    "diana": "다이애나",
    "drmundo": "문도 박사",
    "draven": "드레이븐",
    # E
    "ekko": "에코",
    "elise": "엘리스",
    "evelynn": "이블린",
    "ezreal": "이즈리얼",
    # F
    "fiddlesticks": "피들스틱",
    "fiora": "피오라",
    "fizz": "피즈",
    # G
    "galio": "갈리오",
    "gangplank": "갱플랭크",
    "garen": "가렌",
    "gnar": "나르",
    "gragas": "그라가스",
    "graves": "그레이브즈",
    "gwen": "그웬",
    # H
    "hecarim": "헤카림",
    "heimerdinger": "하이머딩거",
    "hwei": "흐웨이",
    # I
    "illaoi": "일라오이",
    "irelia": "이렐리아",
    "ivern": "아이번",
    # J
    "janna": "잔나",
    "jarvaniv": "자르반 4세",
    "jax": "잭스",
    "jayce": "제이스",
    "jhin": "진",
    "jinx": "징크스",
    # K
    "kaisa": "카이사",
    "kalista": "칼리스타",
    "karma": "카르마",
    "karthus": "카서스",
    "kassadin": "카사딘",
    "katarina": "카타리나",
    "kayle": "케일",
    "kayn": "케인",
    "kennen": "케넨",
    "khazix": "카직스",
    "kindred": "킨드레드",
    "kled": "클레드",
    "kogmaw": "코그모",
    "ksante": "크산테",
    # L
    "leblanc": "르블랑",
    "leesin": "리 신",
    "leona": "레오나",
    "lillia": "릴리아",
    "lissandra": "리산드라",
    "locke": "로크",
    "lucian": "루시안",
    "lulu": "룰루",
    "lux": "럭스",
    # M
    "malphite": "말파이트",
    "malzahar": "말자하",
    "maokai": "마오카이",
    "masteryi": "마스터 이",
    "mel": "멜",
    "milio": "밀리오",
    "missfortune": "미스 포츈",
    "monkeyking": "오공",          # 내부 ID
    "wukong": "오공",                # 별칭
    "mordekaiser": "모데카이저",
    "morgana": "모르가나",
    # N
    "naafiri": "나피리",
    "nami": "나미",
    "nasus": "나서스",
    "nautilus": "노틸러스",
    "neeko": "니코",
    "nidalee": "니달리",
    "nilah": "닐라",
    "nocturne": "녹턴",
    "nunu": "누누와 윌럼프",
    # O
    "olaf": "올라프",
    "orianna": "오리아나",
    "ornn": "오른",
    # P
    "pantheon": "판테온",
    "poppy": "뽀삐",
    "pyke": "파이크",
    # Q
    "qiyana": "키아나",
    "quinn": "퀸",
    # R
    "rakan": "라칸",
    "rammus": "람머스",
    "reksai": "렉사이",
    "rell": "렐",
    "renata": "레나타 글라스크",
    "renataglasc": "레나타 글라스크",
    "renekton": "레넥톤",
    "rengar": "렝가",
    "riven": "리븐",
    "rumble": "럼블",
    "ryze": "라이즈",
    # S
    "samira": "사미라",
    "sejuani": "세주아니",
    "senna": "세나",
    "seraphine": "세라핀",
    "sett": "세트",
    "shaco": "샤코",
    "shen": "쉔",
    "shyvana": "쉬바나",
    "singed": "신지드",
    "sion": "사이온",
    "sivir": "시비르",
    "skarner": "스카너",
    "smolder": "스몰더",
    "sona": "소나",
    "soraka": "소라카",
    "swain": "스웨인",
    "sylas": "사일러스",
    "syndra": "신드라",
    # T
    "tahmkench": "탐 켄치",
    "taliyah": "탈리야",
    "talon": "탈론",
    "taric": "타릭",
    "teemo": "티모",
    "thresh": "쓰레쉬",
    "tristana": "트리스타나",
    "trundle": "트런들",
    "tryndamere": "트린다미어",
    "twistedfate": "트위스티드 페이트",
    "twitch": "트위치",
    # U
    "udyr": "우디르",
    "urgot": "우르곳",
    # V
    "varus": "바루스",
    "vayne": "베인",
    "veigar": "베이가",
    "velkoz": "벨코즈",
    "vex": "벡스",
    "vi": "바이",
    "viego": "비에고",
    "viktor": "빅토르",
    "vladimir": "블라디미르",
    "volibear": "볼리베어",
    # W
    "warwick": "워윅",
    # X
    "xayah": "자야",
    "xerath": "제라스",
    "xinzhao": "신 짜오",
    # Y
    "yasuo": "야스오",
    "yone": "요네",
    "yorick": "요릭",
    "yuumi": "유미",
    "yunara": "유나라",
    # Z
    "zac": "자크",
    "zaahen": "자헨",
    "zed": "제드",
    "zeri": "제리",
    "ziggs": "직스",
    "zilean": "질리언",
    "zoe": "조이",
    "zyra": "자이라",
}


def to_korean(champion_name: str) -> str:
    """
    챔피언 영어명을 한글로 변환.
    - 매핑 없으면 영어 원본 그대로 반환 (안전한 폴백)
    - 대소문자, 공백 무관 비교

    예:
      to_korean("Aatrox")      → "아트록스"
      to_korean("KhaZix")      → "카직스"
      to_korean("Miss Fortune") → "미스 포츈"
      to_korean("새챔피언")     → "새챔피언" (매핑 없음, 원본 반환)
    """
    if not champion_name:
        return ""
    # 소문자 + 공백 제거로 정규화
    key = champion_name.lower().replace(" ", "").replace("_", "").replace("'", "")
    return CHAMPION_KR.get(key, champion_name)  # 폴백: 영어 원본


# 한글 → 영문 역변환 매핑
_KR_TO_EN = None

def _build_reverse_map():
    global _KR_TO_EN
    _KR_TO_EN = {}
    for en_key, kr in CHAMPION_KR.items():
        # 한글 정규화 (공백 제거)
        kr_norm = kr.replace(" ", "")
        _KR_TO_EN[kr_norm] = en_key


def to_english(champion_input: str) -> str:
    """
    챔피언 한글/영문 입력을 영문 정규화 키로 변환
    - 한글 입력: "자헨" → "zaahen"
    - 영문 입력: "Zaahen" → "zaahen"
    - 매핑 없으면 정규화된 원본 반환

    예:
      to_english("자헨")     → "zaahen"
      to_english("미스 포츈") → "missfortune"
      to_english("Aatrox")   → "aatrox"
      to_english("Miss Fortune") → "missfortune"
    """
    if not champion_input:
        return ""

    # 공백 제거 + 소문자
    normalized = champion_input.strip().replace(" ", "").replace("_", "").replace("'", "")

    # 이미 영문 매핑에 있으면 그대로
    en_key = normalized.lower()
    if en_key in CHAMPION_KR:
        return en_key

    # 한글이면 역변환
    global _KR_TO_EN
    if _KR_TO_EN is None:
        _build_reverse_map()
    if normalized in _KR_TO_EN:
        return _KR_TO_EN[normalized]

    # 매핑 없음 → 정규화만 해서 반환
    return en_key
