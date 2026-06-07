"""
nickname_matcher.py — 디스코드 닉네임 ↔ 라이엇 닉네임 매칭 (강화)

매칭 우선순위:
1. 정확 일치 (정규화 후) → 100%
2. 라이엇 닉이 디스코드 닉에 통째로 포함 → 95%
3. 토큰 단위 매칭 (공백/슬래시 등으로 분리) → 70~90%
4. SequenceMatcher 유사도 → 60~99%
"""

from difflib import SequenceMatcher
from typing import List, Optional
import re


# 토큰 분리에 사용할 구분자: 공백, /, -, _, ,, ., |, 괄호 등
_TOKEN_SEP_RE = re.compile(r'[\s/\\\-_,.|()\[\]【】<>]+')


def normalize_for_match(text: str) -> str:
    """비교용 정규화 — 한/영/숫자만 남기고 소문자"""
    if not text:
        return ""
    cleaned = re.sub(r'[^\w가-힣]', '', text)
    return cleaned.lower()


def tokenize(text: str) -> List[str]:
    """공백/특수문자로 분리 후 소문자 토큰 리스트"""
    if not text:
        return []
    tokens = _TOKEN_SEP_RE.split(text.lower())
    return [t for t in tokens if t and len(t) >= 1]


def calc_similarity(a: str, b: str) -> float:
    """SequenceMatcher 기반 유사도"""
    if not a or not b:
        return 0.0
    a_norm = normalize_for_match(a)
    b_norm = normalize_for_match(b)
    if not a_norm or not b_norm:
        return 0.0
    if a_norm == b_norm:
        return 1.0
    return SequenceMatcher(None, a_norm, b_norm).ratio()


def score_pair(discord_name: str, riot_name: str, riot_tag: str = "") -> tuple:
    """
    디스코드명과 라이엇명의 매칭 점수 + 방법 반환
    반환: (score, method_str)
    """
    if not discord_name or not riot_name:
        return 0.0, "빈 값"

    d_norm = normalize_for_match(discord_name)
    r_norm = normalize_for_match(riot_name)

    if not d_norm or not r_norm:
        return 0.0, "빈 정규화"

    # 1. 정확 일치
    if d_norm == r_norm:
        return 1.0, "정확 일치"

    # 2. 라이엇명이 디스코드명에 통째로 포함 (가장 흔한 케이스)
    #    예: 디스코드 "Code Agent / 89" → 라이엇 "Code Agent" 포함
    if r_norm in d_norm:
        # 짧은 라이엇명일수록 우연 매칭 위험 ↑ → 길이 가중치
        ratio = len(r_norm) / len(d_norm)
        score = 0.85 + ratio * 0.10  # 0.85 ~ 0.95
        return score, f"라이엇명 포함 ({len(r_norm)}/{len(d_norm)}자)"

    # 3. 디스코드명이 라이엇명에 통째로 포함
    if d_norm in r_norm and len(d_norm) >= 2:
        ratio = len(d_norm) / len(r_norm)
        score = 0.80 + ratio * 0.10
        return score, f"디스코드명 포함"

    # 4. 토큰 단위 매칭 (강화: 핵심 토큰까지 매칭되어야 함)
    d_tokens = set(tokenize(discord_name))
    r_tokens = set(tokenize(riot_name))

    d_tokens_norm = {normalize_for_match(t) for t in d_tokens}
    r_tokens_norm = {normalize_for_match(t) for t in r_tokens}
    d_tokens_norm.discard("")
    r_tokens_norm.discard("")

    if d_tokens_norm and r_tokens_norm:
        common = d_tokens_norm & r_tokens_norm

        # 라이엇 토큰 중에서 공통이 아닌 것들 (핵심 식별자일 가능성)
        unique_r_tokens = r_tokens_norm - common
        unique_d_tokens = d_tokens_norm - common

        if common:
            # 공통 토큰의 글자수 합
            common_chars = sum(len(t) for t in common)
            # 라이엇명 전체 글자수
            total_r_chars = sum(len(t) for t in r_tokens_norm)

            # 라이엇 닉의 핵심 토큰이 디스코드 닉에 부분이라도 포함되는지 확인
            unique_match_count = 0
            for rt in unique_r_tokens:
                if len(rt) < 2:
                    continue
                # 디스코드 닉의 어떤 토큰과 부분 일치하는지
                for dt in d_tokens_norm:
                    if rt in dt or dt in rt:
                        unique_match_count += 1
                        break

            # 공통 글자수 비율
            char_ratio = common_chars / max(total_r_chars, 1)

            # 라이엇 핵심 토큰(unique)이 모두 디스코드에 있을 때만 높은 점수
            if unique_r_tokens:
                # 핵심 토큰 매칭 비율
                unique_match_ratio = unique_match_count / len(unique_r_tokens)
                # 핵심 토큰이 거의 안 맞으면 큰 페널티
                if unique_match_ratio < 0.5:
                    # "Code"만 공통이고 "크림" vs "CK"가 다른 경우
                    # 점수 깎음 (낮음)
                    score = 0.4 + char_ratio * 0.15  # 0.4 ~ 0.55
                    return score, f"약한 토큰 매칭 ({len(common)}/{len(r_tokens_norm)}, 핵심X)"
                else:
                    # 핵심 토큰도 어느 정도 맞음
                    score = 0.65 + char_ratio * 0.20 + unique_match_ratio * 0.10
                    return score, f"토큰 매칭 ({len(common)}/{len(r_tokens_norm)})"
            else:
                # 라이엇 토큰이 모두 공통 = 라이엇 토큰 전체가 디스코드에 있음
                score = 0.85 + char_ratio * 0.10
                return score, f"토큰 완전 매칭"

        # 부분 토큰 매칭 — 한 토큰이 다른 토큰에 포함
        partial_matches = 0
        for rt in r_tokens_norm:
            if len(rt) < 2:
                continue
            for dt in d_tokens_norm:
                if rt in dt or dt in rt:
                    partial_matches += 1
                    break
        if partial_matches >= max(1, len(r_tokens_norm) // 2 + 1):
            score = 0.55 + (partial_matches / len(r_tokens_norm)) * 0.20
            return score, f"부분 토큰 매칭 ({partial_matches}/{len(r_tokens_norm)})"

    # 5. SequenceMatcher 유사도 (최후)
    score = calc_similarity(discord_name, riot_name)
    return score, f"유사도 {score:.0%}"


def find_best_match(discord_name: str, candidates: List[dict],
                    min_score: float = 0.55) -> Optional[dict]:
    """
    디스코드 닉네임과 가장 비슷한 등록 정보 찾기
    """
    if not discord_name or not candidates:
        return None

    best = None
    best_score = 0.0
    best_method = ""

    for player in candidates:
        riot_name = player.get("riot_name", "")
        riot_tag = player.get("riot_tag", "")

        score, method = score_pair(discord_name, riot_name, riot_tag)

        # 정확 일치는 즉시 반환
        if score >= 0.99:
            return {"player": player, "score": score, "method": method}

        if score > best_score:
            best = player
            best_score = score
            best_method = method

    if best and best_score >= min_score:
        return {"player": best, "score": best_score, "method": best_method}
    return None


def match_discord_users_to_players(discord_users: List[dict],
                                   registered_players: List[dict],
                                   min_score: float = 0.55) -> dict:
    """
    여러 디스코드 사용자를 등록된 플레이어와 일괄 매칭
    중복 매칭 방지 (한 플레이어는 한 디스코드 사용자에만)
    """
    # 1차 매칭 — 모든 가능한 (디스코드, 등록) 쌍의 점수 계산
    all_matches = []
    for du in discord_users:
        for player in registered_players:
            score, method = score_pair(
                du["discord_name"],
                player["riot_name"],
                player.get("riot_tag", "")
            )
            if score >= min_score:
                all_matches.append({
                    "discord": du,
                    "player": player,
                    "score": score,
                    "method": method
                })

    # 점수 높은 순으로 정렬
    all_matches.sort(key=lambda x: x["score"], reverse=True)

    # 그리디 매칭 — 점수 높은 순으로 짝지어가며 중복 제거
    matched = []
    used_discord_ids = set()
    used_player_keys = set()

    for m in all_matches:
        d_id = m["discord"]["discord_id"]
        p_key = (m["player"]["riot_name"], m["player"]["riot_tag"])
        if d_id in used_discord_ids or p_key in used_player_keys:
            continue
        matched.append(m)
        used_discord_ids.add(d_id)
        used_player_keys.add(p_key)

    # 매칭 안 된 디스코드 사용자
    unmatched = [du for du in discord_users
                 if du["discord_id"] not in used_discord_ids]

    return {
        "matched": matched,
        "unmatched": unmatched
    }
