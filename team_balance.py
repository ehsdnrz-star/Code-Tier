"""
team_balance.py — 10명을 5:5 균형 팀으로 자동 구성

알고리즘:
1. 10명의 등록 정보(주/서브 포지션, 점수) 수집
2. 모든 가능한 5:5 조합 (252가지) × 포지션 배치 시도
3. 각 조합을 점수화:
   - 양 팀 모두 5개 포지션 채워야 함 (필수)
   - 주포지션으로 배치되면 가중치 높음
   - 서브포지션 배치는 가중치 낮음
   - 양 팀 점수 합계 차이가 작을수록 가중치 높음
4. 최고 점수 조합 3개 반환
"""

from itertools import combinations, permutations
from typing import List, Optional
from config import VALID_POSITIONS, MAIN_POSITION_MULT, SUB_POSITION_MULTS, OFF_POSITION_MULT


def get_position_multiplier(player: dict, position: str) -> float:
    """
    이 플레이어가 해당 포지션을 갔을 때의 배율
    커스텀 배율(sub_mults)이 있으면 그것을 우선 사용
    """
    if position == player.get("main_position"):
        return MAIN_POSITION_MULT

    subs = player.get("sub_positions", []) or []
    custom_mults = player.get("sub_mults", []) or []

    for idx, sub in enumerate(subs):
        if not sub:
            continue
        if position == sub:
            # 커스텀 배율이 있으면 우선
            if idx < len(custom_mults) and custom_mults[idx] is not None:
                return custom_mults[idx]
            # 없으면 기본 슬롯 배율
            if idx < len(SUB_POSITION_MULTS):
                return SUB_POSITION_MULTS[idx]
            return SUB_POSITION_MULTS[-1]

    return OFF_POSITION_MULT


def get_position_label(player: dict, position: str) -> str:
    """배율 라벨 (메인/서브1/서브2/.../비등록)"""
    if position == player.get("main_position"):
        return "메인"

    subs = player.get("sub_positions", []) or []
    for idx, sub in enumerate(subs):
        if not sub:
            continue
        if position == sub:
            return f"서브{idx + 1}"

    return "비등록"


def effective_rating(player: dict, position: str) -> float:
    """플레이어가 해당 포지션을 갔을 때의 유효 점수 = rating × 배율"""
    return player["rating"] * get_position_multiplier(player, position)


def get_player_positions(player: dict) -> List[str]:
    """플레이어가 갈 수 있는 포지션 목록 (메인 + 등록된 서브만)"""
    positions = []
    if player.get("main_position"):
        positions.append(player["main_position"])
    for sub in player.get("sub_positions", []) or []:
        if sub and sub.strip() and sub not in positions:
            positions.append(sub)
    return positions


def assign_positions(team_members: List[dict], all_ratings: List[float] = None,
                     use_low_main_bonus: bool = True) -> Optional[dict]:
    """
    5명에게 5개 포지션을 배치
    - 유효 점수(rating × 배율) 기준
    - use_low_main_bonus=True: 점수 낮은 사람이 메인포지션 가도록 가산점
    - use_low_main_bonus=False: 보너스 없이 순수 배율/포지션만으로 평가 (3번안용)
    """
    if len(team_members) != 5:
        return None

    if all_ratings:
        avg_rating = sum(all_ratings) / len(all_ratings)
    else:
        avg_rating = sum(p["rating"] for p in team_members) / 5

    best = None
    best_score = -1

    for perm in permutations(VALID_POSITIONS):
        assignment = dict(zip(perm, team_members))
        main_count = 0
        sub_count = 0
        off_count = 0
        total_mult_sum = 0.0
        low_main_bonus = 0.0

        for pos, player in assignment.items():
            label = get_position_label(player, pos)
            mult = get_position_multiplier(player, pos)
            total_mult_sum += mult

            if label == "메인":
                main_count += 1
                # 옵션이 켜진 경우만 가산점
                if use_low_main_bonus:
                    rating_gap = avg_rating - player["rating"]
                    if rating_gap > 0:
                        low_main_bonus += min(rating_gap / 100, 5.0)
            elif label.startswith("서브"):
                sub_count += 1
            else:
                off_count += 1

        score = total_mult_sum * 10 - off_count * 5 + low_main_bonus

        if score > best_score:
            best_score = score
            best = {
                "assignment": assignment,
                "main_count": main_count,
                "sub_count": sub_count,
                "off_count": off_count,
                "score": score,
                "mult_sum": total_mult_sum,
                "low_main_bonus": low_main_bonus
            }

    return best


def evaluate_team_split(blue_players: List[dict], red_players: List[dict],
                        use_low_main_bonus: bool = True,
                        prioritize_main: bool = False) -> dict:
    """
    두 팀의 구성을 평가 — 포지션 배율이 반영된 '유효 점수' 기준

    prioritize_main: True 시 메인 포지션 배치 적합도 가중치 강화
                     (20/30명 내전용 — 점수차보다 메인 배치를 우선)
    """
    all_ratings = [p["rating"] for p in blue_players + red_players]
    blue_assign = assign_positions(blue_players, all_ratings, use_low_main_bonus)
    red_assign = assign_positions(red_players, all_ratings, use_low_main_bonus)

    if not blue_assign or not red_assign:
        return None

    # 유효 점수 = rating × 배율 (포지션 적합도가 반영된 실제 전력)
    blue_effective = sum(
        effective_rating(p, pos)
        for pos, p in blue_assign["assignment"].items()
    )
    red_effective = sum(
        effective_rating(p, pos)
        for pos, p in red_assign["assignment"].items()
    )

    # 참고용 원본 점수
    blue_raw = sum(p["rating"] for p in blue_players)
    red_raw  = sum(p["rating"] for p in red_players)

    # 유효 점수 차이가 핵심 밸런스 지표
    effective_diff = abs(blue_effective - red_effective)
    raw_diff = abs(blue_raw - red_raw)

    # 종합 점수
    # - 양 팀 포지션 배치 적합도 (배율 합)
    # - 유효 점수 차이가 작을수록 좋음
    position_score = blue_assign["score"] + red_assign["score"]

    if prioritize_main:
        # 20/30명 내전: 메인 배치 최대화 우선
        # position_score를 3배로 강화 + diff_penalty 완화
        diff_penalty = effective_diff / 100.0
        total_score = position_score * 3.0 - diff_penalty
    else:
        diff_penalty = effective_diff / 50.0
        total_score = position_score - diff_penalty

    # 유효 점수 더 높은 쪽을 블루(강팀), 낮은 쪽을 레드로 일관성있게 표시
    if blue_effective < red_effective:
        # swap
        blue_assign, red_assign = red_assign, blue_assign
        blue_raw, red_raw = red_raw, blue_raw
        blue_effective, red_effective = red_effective, blue_effective

    return {
        "blue":            blue_assign,
        "red":             red_assign,
        "blue_rating":     blue_raw,
        "red_rating":      red_raw,
        "blue_effective":  blue_effective,
        "red_effective":   red_effective,
        "rating_diff":     raw_diff,
        "effective_diff":  effective_diff,
        "position_score":  position_score,
        "total_score":     total_score
    }


def auto_balance(players: List[dict], top_n: int = 3,
                 use_low_main_bonus: bool = True,
                 exclude_splits: Optional[set] = None,
                 forbid_off: bool = False,
                 prioritize_main: bool = False) -> List[dict]:
    """
    10명을 받아 최적 5:5 조합 top_n개 반환
    use_low_main_bonus: 점수 낮은 사람 메인 우선 알고리즘 적용 여부
    exclude_splits: 제외할 팀 분할들 (frozenset of riot_name)
    forbid_off: True면 비등록 포지션이 한 명이라도 있는 조합 제외 (특별내전용)
    """
    if len(players) != 10:
        raise ValueError(f"정확히 10명이 필요합니다. (입력: {len(players)}명)")

    exclude_splits = exclude_splits or set()
    indices = list(range(10))
    results = []
    seen_splits = set()

    # 5명 조합 = C(10,5) = 252가지
    for blue_idx in combinations(indices, 5):
        blue_set = frozenset(blue_idx)
        # 대칭(블루↔레드 교환)은 중복이므로 한 번만
        if blue_set in seen_splits:
            continue
        red_set = frozenset(i for i in indices if i not in blue_idx)
        seen_splits.add(blue_set)
        seen_splits.add(red_set)

        # 제외 목록 체크 (이름 기반)
        blue_names = frozenset(players[i]["riot_name"] for i in blue_idx)
        red_names = frozenset(players[i]["riot_name"] for i in red_set)
        if blue_names in exclude_splits or red_names in exclude_splits:
            continue

        blue_team = [players[i] for i in blue_idx]
        red_team  = [players[i] for i in red_set]

        evaluation = evaluate_team_split(blue_team, red_team,
                                          use_low_main_bonus, prioritize_main)
        if evaluation:
            # 비등록 포지션 검사 (forbid_off=True일 때)
            if forbid_off:
                off_count = (evaluation["blue"].get("off_count", 0) +
                            evaluation["red"].get("off_count", 0))
                if off_count > 0:
                    continue
            results.append(evaluation)

    # 종합 점수 높은 순으로 정렬
    results.sort(key=lambda x: x["total_score"], reverse=True)
    return results[:top_n]


def get_split_key(result: dict) -> frozenset:
    """팀 분할의 고유 키 (blue 팀 이름 set). 1,2안과 3안 비교용"""
    blue = result.get("blue", {})
    assignment = blue.get("assignment", {}) if isinstance(blue, dict) else {}
    names = []
    for pos, p in assignment.items():
        if p and isinstance(p, dict):
            names.append(p.get("riot_name", ""))
    return frozenset(names)


def get_red_split_key(result: dict) -> frozenset:
    """red 팀 분할 키 (대칭 검사용)"""
    red = result.get("red", {})
    assignment = red.get("assignment", {}) if isinstance(red, dict) else {}
    names = []
    for pos, p in assignment.items():
        if p and isinstance(p, dict):
            names.append(p.get("riot_name", ""))
    return frozenset(names)


def split_by_rating_tier(players: List[dict], num_groups: int) -> List[List[dict]]:
    """
    N명(20 또는 30)을 점수 상위/중위/하위 그룹으로 분할

    20명 → 상위 10 / 하위 10 (num_groups=2)
    30명 → 상위 10 / 중위 10 / 하위 10 (num_groups=3)

    비슷한 점수대끼리 매칭되어 각 그룹 내부에서 밸런스 짜기 쉬움
    """
    expected = num_groups * 10
    if len(players) != expected:
        raise ValueError(f"정확히 {expected}명이 필요합니다. (입력: {len(players)}명)")

    sorted_players = sorted(players, key=lambda p: p["rating"], reverse=True)
    return [sorted_players[i*10:(i+1)*10] for i in range(num_groups)]


def split_20_to_two_balanced_games(players: List[dict]):
    """
    20명을 균형 잡힌 두 그룹으로 분할 — 지그재그 방식
    각 그룹의 평균 점수가 비슷해지도록 분배

    분배: 점수 순 정렬 후
      1등→그룹1, 2등→그룹2, 3등→그룹2, 4등→그룹1, (반복)
      5등→그룹1, 6등→그룹2, 7등→그룹2, 8등→그룹1, ...

    각 그룹 내에서는 다시 5:5 팀짜기로 균형 잡힌 게임 진행
    """
    if len(players) != 20:
        raise ValueError(f"정확히 20명이 필요합니다. (입력: {len(players)}명)")

    sorted_players = sorted(players, key=lambda p: p["rating"], reverse=True)
    game1, game2 = [], []

    # 4명 단위로 지그재그: i%4 ∈ {0,3} → game1, {1,2} → game2
    for i, p in enumerate(sorted_players):
        if i % 4 in (0, 3):
            game1.append(p)
        else:
            game2.append(p)

    return game1, game2
