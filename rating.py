"""
rating.py — 레이팅 계산 로직

요소:
1. ELO 기본 변동 (승/패 + 양팀 평균 레이팅)
2. 포지션 배율 (주 100% / 서브 80% / 그 외 60%)
3. 기여도 보너스 (KDA + 데미지 점유율, ±5점)
4. 연승/연패 보정 (3연승 보너스, 3연패 손실 완화)
"""

from typing import List, Tuple
from config import (
    K_FACTOR, MAIN_POSITION_MULT, SUB_POSITION_MULTS, OFF_POSITION_MULT,
    STREAK_BONUS_THRESHOLD, STREAK_BONUS_AMOUNT, STREAK_LOSS_DAMPENING,
    CONTRIBUTION_MAX
)


def expected_score(rating_a: float, rating_b: float) -> float:
    """ELO 예상 승률

    분모 1200 = 표준 ELO(400)의 3배 — 매우 강한 완화 설정
    - 점수 차이가 변동량에 미치는 영향 매우 약함
    - 평균 회귀(점수 뭉침) 현상 거의 없음
    - 진짜 강자/약자의 점수 분리 매우 강력
    - 클랜 내전처럼 좁은 실력 분포에서 명확한 티어 형성에 적합

    예: 1800점 사람이 1500 평균과 경기 시
      분모 400:  이기면 +4.8, 지면 -27.2 (격차 32)
      분모 600:  이기면 +7.7, 지면 -24.3 (격차 17)
      분모 800:  이기면 +9.6, 지면 -22.4 (격차 13)
      분모 1200: 이기면 +12.0, 지면 -20.0 (격차 8)

    효과 (100경기 시뮬레이션, 70% 승률 강자):
      분모 400 → 1646점
      분모 600 → 1709점
      분모 800 → 1749점
      분모 1200 → 1800점

    강자(70%) vs 약자(30%) 점수차:
      분모 400 → 251
      분모 800 → 488
      분모 1200 → 690 (강한 분리)
    """
    return 1 / (1 + 10 ** ((rating_b - rating_a) / 1200))


def calc_position_multiplier(played_position: str, main_position: str,
                             sub_positions: List[str],
                             sub_mults: List = None) -> Tuple[float, str]:
    """
    플레이한 포지션 vs 등록 포지션 비교 → 배율 + 분류 반환

    sub_mults가 주어지면 그 값을 우선 사용, 없으면 기본 슬롯 배율
    """
    if not played_position or not main_position:
        return OFF_POSITION_MULT, "미등록"

    played = played_position.strip().lower()
    main = main_position.strip().lower()

    if played == main:
        return MAIN_POSITION_MULT, "메인포지션"

    sub_mults = sub_mults or []

    for idx, sub in enumerate(sub_positions):
        if not sub or not sub.strip():
            continue
        if played == sub.strip().lower():
            # 커스텀 배율 우선
            if idx < len(sub_mults) and sub_mults[idx] is not None:
                mult = sub_mults[idx]
            elif idx < len(SUB_POSITION_MULTS):
                mult = SUB_POSITION_MULTS[idx]
            else:
                mult = SUB_POSITION_MULTS[-1]
            return mult, f"서브{idx + 1}"

    return OFF_POSITION_MULT, "비등록"


def calc_contribution_score(kda: float, damage_share: float,
                            position: str) -> float:
    """
    기여도 점수 (±CONTRIBUTION_MAX)

    KDA 점수 (-3 ~ +3):
      KDA 5.0↑    → +3
      KDA 3.0~5.0 → +1.5
      KDA 2.0~3.0 → 0
      KDA 1.0~2.0 → -1.5
      KDA 1.0↓    → -3

    데미지 점유율 (-2 ~ +2):
      포지션별 기준 점유율과의 차이로 계산
      탑/미드/원딜: 25% 기준
      정글: 20% 기준
      서폿: 10% 기준
    """
    # KDA 점수
    if kda >= 5.0:
        kda_score = 3.0
    elif kda >= 3.0:
        kda_score = 1.5
    elif kda >= 2.0:
        kda_score = 0.0
    elif kda >= 1.0:
        kda_score = -1.5
    else:
        kda_score = -3.0

    # 데미지 점유율 점수 (포지션별 기대치)
    expected_share = {
        "Top": 0.22, "Middle": 0.25, "Bot": 0.27,
        "Jungle": 0.20, "Supporter": 0.10
    }.get(position, 0.20)

    # 기대치 대비 ±10% 차이를 점수로 환산
    diff = damage_share - expected_share
    dmg_score = max(-2.0, min(2.0, diff * 20))  # 5%당 1점

    total = kda_score + dmg_score
    return max(-CONTRIBUTION_MAX, min(CONTRIBUTION_MAX, total))


def calc_streak_adjustment(elo_change: float, current_streak: int,
                           won: bool) -> Tuple[float, str]:
    """
    연승/연패 보정
    반환: (보정된 ELO 변동량, 적용된 보정 설명)
    """
    # 현재 결과를 반영한 가상 streak
    if won:
        # 이번에 이겼으니까 streak이 더 늘어남
        future_streak = current_streak + 1 if current_streak >= 0 else 1
        # 3연승 이상 → 보너스
        if future_streak >= STREAK_BONUS_THRESHOLD:
            return elo_change + STREAK_BONUS_AMOUNT, f"{future_streak}연승 보너스 +{STREAK_BONUS_AMOUNT}"
    else:
        # 이번에 졌음
        future_streak = current_streak - 1 if current_streak <= 0 else -1
        # 3연패 이상 → 손실 완화 (완화 배율이 1.0이면 표시 안 함)
        if abs(future_streak) >= STREAK_BONUS_THRESHOLD and STREAK_LOSS_DAMPENING != 1.0:
            damped = elo_change * STREAK_LOSS_DAMPENING
            note = (f"{abs(future_streak)}연패 완화 ×{STREAK_LOSS_DAMPENING}"
                    if STREAK_LOSS_DAMPENING < 1.0
                    else f"{abs(future_streak)}연패 강화 ×{STREAK_LOSS_DAMPENING}")
            return damped, note

    return elo_change, ""


def calculate_rating_change(
    current_rating: float,
    team_avg: float,
    opponent_avg: float,
    won: bool,
    played_position: str,
    main_position: str,
    sub_positions: List[str],
    kda: float,
    damage_share: float,
    current_streak: int,
    sub_mults: List = None
) -> dict:
    """
    시즌2 새 알고리즘: 단순 ±20 + 매치업 보정 + 연승/연패 가속

    공식:
      최종 = (기본 ±20) × 포지션 배율
           + 기여도(±5)
           + 매치업 보정(±1 or ±2)
           + 연승/연패 가속(단계별)

    매치업 보정 (옵션 C):
      점수차 200~399: 약자 우선
        약팀 승: +1 / 약팀 패: +1 / 강팀 승: -1 / 강팀 패: -2
      점수차 400+:
        약팀 승: +2 / 약팀 패: +2 / 강팀 승: -2 / 강팀 패: -4

    연승/연패 가속:
      3-4: ±3 / 5-6: ±5 / 7-8: ±7 / 9+: ±9
    """
    from config import (
        BASE_WIN_POINTS, BASE_LOSE_POINTS,
        MATCHUP_TIER1_THRESHOLD, MATCHUP_TIER2_THRESHOLD,
        STREAK_LEVELS, STREAK_BONUS_THRESHOLD,
    )

    # 1. 기본 ±20
    base_change = BASE_WIN_POINTS if won else BASE_LOSE_POINTS

    # 2. 포지션 배율
    pos_mult, pos_type = calc_position_multiplier(
        played_position, main_position, sub_positions, sub_mults
    )
    base_with_pos = base_change * pos_mult

    # 3. 기여도 (±5)
    contribution = calc_contribution_score(kda, damage_share, played_position)

    # 4. 매치업 보정 (점수차 기반, 옵션 C: 약자 우선)
    team_diff = team_avg - opponent_avg  # 우리팀 - 상대팀
    abs_diff = abs(team_diff)

    matchup_bonus = 0
    matchup_note = ""
    if abs_diff >= MATCHUP_TIER1_THRESHOLD:
        is_weak_team = team_diff < 0  # 우리팀이 약함
        tier = 2 if abs_diff >= MATCHUP_TIER2_THRESHOLD else 1

        if is_weak_team:
            # 약팀: 이기든 지든 + (어려운 매치 보너스)
            if won:
                matchup_bonus = tier   # 약팀 승 (반전!)
                matchup_note = f"약팀 승리 +{tier}"
            else:
                matchup_bonus = tier   # 약팀 패 (예상, 부분 보호)
                matchup_note = f"약팀 매치 +{tier}"
        else:
            # 강팀
            if won:
                matchup_bonus = -tier   # 강팀 승 (당연, 보상 적음)
                matchup_note = f"강팀 승리 -{tier}"
            else:
                matchup_bonus = -tier * 2   # 강팀 패 (반전, 큰 페널티)
                matchup_note = f"강팀 패배 -{tier*2}"

    # 5. 연승/연패 가속 (단계별)
    if won:
        future_streak = current_streak + 1 if current_streak >= 0 else 1
    else:
        future_streak = current_streak - 1 if current_streak <= 0 else -1

    streak_bonus = 0
    streak_note = ""
    abs_streak = abs(future_streak)
    if abs_streak >= STREAK_BONUS_THRESHOLD:
        # 가장 높은 단계 찾기
        for min_count, amount in reversed(STREAK_LEVELS):
            if abs_streak >= min_count:
                if won:
                    streak_bonus = amount
                    streak_note = f"{abs_streak}연승 +{amount}"
                else:
                    streak_bonus = -amount
                    streak_note = f"{abs_streak}연패 {streak_bonus}"
                break

    # 6. 합산
    total_change = base_with_pos + contribution + matchup_bonus + streak_bonus
    new_rating = max(100, current_rating + total_change)

    # 새 streak
    new_streak = future_streak

    return {
        "new_rating":     new_rating,
        "total_change":   total_change,
        "elo_change":     base_with_pos,      # 기존 호환 (포지션 적용된 기본)
        "elo_raw":        base_change,        # 기본 ±20
        "position_mult":  pos_mult,
        "position_type":  pos_type,
        "contribution":   contribution,
        "matchup_bonus":  matchup_bonus,
        "matchup_note":   matchup_note,
        "streak_note":    streak_note,
        "streak_bonus":   streak_bonus,
        "new_streak":     new_streak,
        "is_main":        pos_type == "메인포지션",
    }
