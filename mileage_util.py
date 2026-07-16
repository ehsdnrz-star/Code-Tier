"""
마일리지 시스템 유틸 (봇 <-> 웹 연동)
- DB 스키마는 db.py의 init_db()에서 생성됨
- 이 모듈은 마일리지 조작 (증감/조회) 담당
"""
import sqlite3
from datetime import datetime
from typing import Optional
import db as db_module


# ============================================================
# 헬퍼: DB 연결
# ============================================================
def _get_conn() -> sqlite3.Connection:
    return db_module.get_conn()


# ============================================================
# 마일리지 조회
# ============================================================
def get_balance(discord_id: str) -> dict:
    """
    현재 마일리지 잔액 조회
    - 없으면 자동 생성 (0 MP)
    """
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT current_points, total_earned, updated_at FROM mileage WHERE discord_id = ?",
            (discord_id,)
        ).fetchone()

        if not row:
            # 없으면 생성
            now = datetime.now().isoformat()
            conn.execute("""
                INSERT INTO mileage (discord_id, current_points, total_earned, updated_at)
                VALUES (?, 0, 0, ?)
            """, (discord_id, now))
            conn.commit()
            return {
                "discord_id": discord_id,
                "current_points": 0,
                "total_earned": 0,
                "updated_at": now,
            }

        return {
            "discord_id": discord_id,
            "current_points": row[0] if not hasattr(row, "keys") else row["current_points"],
            "total_earned": row[1] if not hasattr(row, "keys") else row["total_earned"],
            "updated_at": row[2] if not hasattr(row, "keys") else row["updated_at"],
        }
    finally:
        conn.close()


# ============================================================
# 마일리지 증감 (핵심)
# ============================================================
def add_mileage(
    discord_id: str,
    delta: int,
    reason: str,
    ref_type: Optional[str] = None,
    ref_id: Optional[str] = None,
    created_by: str = "bot"
) -> dict:
    """
    마일리지 증감 (양수: 획득, 음수: 차감)
    - 이력 자동 기록
    """
    now = datetime.now().isoformat()
    conn = _get_conn()
    try:
        # 현재 잔액 확인 (없으면 생성)
        row = conn.execute(
            "SELECT current_points, total_earned FROM mileage WHERE discord_id = ?",
            (discord_id,)
        ).fetchone()

        if row:
            current = row[0] if not hasattr(row, "keys") else row["current_points"]
            total = row[1] if not hasattr(row, "keys") else row["total_earned"]
        else:
            current = 0
            total = 0

        new_current = current + delta
        new_total = total + delta if delta > 0 else total  # 획득만 total에 반영

        # UPDATE 또는 INSERT
        if row:
            conn.execute("""
                UPDATE mileage
                SET current_points = ?, total_earned = ?, updated_at = ?
                WHERE discord_id = ?
            """, (new_current, new_total, now, discord_id))
        else:
            conn.execute("""
                INSERT INTO mileage (discord_id, current_points, total_earned, updated_at)
                VALUES (?, ?, ?, ?)
            """, (discord_id, new_current, new_total, now))

        # 이력 기록
        conn.execute("""
            INSERT INTO mileage_log
            (discord_id, delta, reason, ref_type, ref_id, created_at, created_by)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (discord_id, delta, reason, ref_type, ref_id, now, created_by))

        conn.commit()

        return {
            "discord_id": discord_id,
            "delta": delta,
            "reason": reason,
            "new_balance": new_current,
            "total_earned": new_total,
        }
    finally:
        conn.close()


# ============================================================
# discord_id 조회 (riot_name 기반)
# ============================================================
def get_discord_id_by_riot_name(riot_name: str, riot_tag: str) -> Optional[str]:
    """
    riot_name#riot_tag → discord_id 조회
    - 매칭 없으면 None
    """
    conn = _get_conn()
    try:
        row = conn.execute("""
            SELECT discord_id FROM discord_alias_link
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
            LIMIT 1
        """, (riot_name, riot_tag)).fetchone()

        if not row:
            return None
        return row[0] if not hasattr(row, "keys") else row["discord_id"]
    finally:
        conn.close()


def get_discord_id_by_puuid(puu_id: str) -> Optional[str]:
    """
    puu_id → riot_name 조회 후 → discord_id 매칭
    """
    conn = _get_conn()
    try:
        # puu_id로 riot_name 찾기
        row = conn.execute(
            "SELECT riot_name, riot_tag FROM players WHERE puu_id = ?",
            (puu_id,)
        ).fetchone()

        if not row:
            return None

        riot_name = row[0] if not hasattr(row, "keys") else row["riot_name"]
        riot_tag = row[1] if not hasattr(row, "keys") else row["riot_tag"]

        return get_discord_id_by_riot_name(riot_name, riot_tag)
    finally:
        conn.close()


# ============================================================
# 최근 이력 조회
# ============================================================
def get_recent_logs(discord_id: str, limit: int = 10) -> list:
    """최근 마일리지 이력"""
    conn = _get_conn()
    try:
        rows = conn.execute("""
            SELECT id, delta, reason, ref_type, ref_id, created_at
            FROM mileage_log
            WHERE discord_id = ?
            ORDER BY id DESC
            LIMIT ?
        """, (discord_id, limit)).fetchall()

        result = []
        for r in rows:
            if hasattr(r, "keys"):
                result.append(dict(r))
            else:
                result.append({
                    "id": r[0], "delta": r[1], "reason": r[2],
                    "ref_type": r[3], "ref_id": r[4], "created_at": r[5],
                })
        return result
    finally:
        conn.close()


# ============================================================
# 매치 참가 시 마일리지 지급 (핵심 자동화 함수)
# ============================================================
def award_match_mileage(
    match_id: str,
    match_players: list,  # [{"puu_id", "won", "contribution_score", ...}, ...]
) -> dict:
    """
    매치 종료 후 자동 마일리지 지급
    - 참여: +50 MP (전원)
    - 승리: +20 MP 추가 (승자만)
    - MVP: +30 MP 추가 (매치에서 contribution_score 최고)

    반환: {"awarded": [{"riot_name", "delta", "reasons": [...]}]}
    """
    if not match_players:
        return {"awarded": []}

    # MVP 찾기 (contribution_score 최고, tie는 첫 등장 사람)
    mvp_puu = None
    max_score = -999999
    for p in match_players:
        score = p.get("contribution_score", 0) or 0
        if score > max_score:
            max_score = score
            mvp_puu = p.get("puu_id")

    awarded = []
    for p in match_players:
        puu_id = p.get("puu_id")
        won = p.get("won", 0)

        # discord_id 매칭
        discord_id = get_discord_id_by_puuid(puu_id)
        if not discord_id:
            continue  # 매핑 안 된 사람은 스킵

        total_delta = 0
        reasons = []

        # 참여 (전원)
        total_delta += 50
        reasons.append("내전 참여 +50")
        add_mileage(discord_id, 50, "내전 참여", "match", match_id)

        # 승리 (승자만)
        if won:
            total_delta += 20
            reasons.append("내전 승리 +20")
            add_mileage(discord_id, 20, "내전 승리", "match", match_id)

        # MVP
        if puu_id == mvp_puu:
            total_delta += 30
            reasons.append("MVP +30")
            add_mileage(discord_id, 30, "MVP", "match", match_id)

        awarded.append({
            "puu_id": puu_id,
            "discord_id": discord_id,
            "delta": total_delta,
            "reasons": reasons,
        })

    return {"awarded": awarded, "mvp_puu": mvp_puu}