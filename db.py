"""
db.py — 데이터베이스 스키마 및 CRUD 함수
"""

import sqlite3
from datetime import datetime
from typing import Optional, List, Tuple
import json
from config import DB_PATH, DEFAULT_RATING


def get_conn():
    """DB 연결 (외래키 활성화)"""
    conn = sqlite3.connect(DB_PATH)
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db():
    """DB 스키마 초기화"""
    conn = get_conn()
    c = conn.cursor()

    # ===== 플레이어 마스터 테이블 =====
    c.execute("""
        CREATE TABLE IF NOT EXISTS players (
            puu_id          TEXT PRIMARY KEY,
            riot_name       TEXT NOT NULL,
            riot_tag        TEXT NOT NULL,
            rating          REAL DEFAULT 1000,
            main_position   TEXT,
            sub_positions   TEXT,
            wins            INTEGER DEFAULT 0,
            losses          INTEGER DEFAULT 0,
            current_streak  INTEGER DEFAULT 0,
            created_at      TEXT,
            updated_at      TEXT
        )
    """)

    # 닉네임 별칭 — 등록은 닉네임만으로 가능하고, 리플레이 업로드 시 puu_id와 매칭
    c.execute("""
        CREATE TABLE IF NOT EXISTS player_aliases (
            riot_name       TEXT,
            riot_tag        TEXT,
            puu_id          TEXT,
            initial_rating  REAL,
            main_position   TEXT,
            sub_positions   TEXT,
            sub_mults       TEXT,
            created_at      TEXT,
            PRIMARY KEY (riot_name, riot_tag)
        )
    """)
    # 기존 DB에 sub_mults 컬럼이 없으면 추가 (마이그레이션)
    try:
        c.execute("ALTER TABLE player_aliases ADD COLUMN sub_mults TEXT")
    except sqlite3.OperationalError:
        pass

    # 부계정 시스템 (parent_riot_name, parent_riot_tag)
    try:
        c.execute("ALTER TABLE player_aliases ADD COLUMN parent_riot_name TEXT")
    except sqlite3.OperationalError:
        pass
    try:
        c.execute("ALTER TABLE player_aliases ADD COLUMN parent_riot_tag TEXT")
    except sqlite3.OperationalError:
        pass

    # ===== 경기 기록 =====
    c.execute("""
        CREATE TABLE IF NOT EXISTS matches (
            match_id        TEXT PRIMARY KEY,
            game_version    TEXT,
            game_length_ms  INTEGER,
            winning_team    TEXT,
            played_at       TEXT,
            uploaded_by     TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS match_players (
            id                  INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id            TEXT,
            puu_id              TEXT,
            team                TEXT,
            position            TEXT,
            champion            TEXT,
            kills               INTEGER,
            deaths              INTEGER,
            assists             INTEGER,
            kda                 REAL,
            damage_to_champions INTEGER,
            damage_taken        INTEGER,
            gold_earned         INTEGER,
            vision_score        INTEGER,
            won                 INTEGER,
            rating_before       REAL,
            rating_after        REAL,
            rating_change       REAL,
            is_main_position    INTEGER,
            contribution_score  REAL,
            FOREIGN KEY (match_id) REFERENCES matches(match_id)
        )
    """)

    # ===== 레이팅 변경 이력 =====
    c.execute("""
        CREATE TABLE IF NOT EXISTS rating_history (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            puu_id          TEXT,
            match_id        TEXT,
            rating_before   REAL,
            rating_after    REAL,
            change          REAL,
            reason          TEXT,
            timestamp       TEXT
        )
    """)

    # ===== 내전 시작 마킹 (업로드 누락 감지용) =====
    c.execute("""
        CREATE TABLE IF NOT EXISTS pending_uploads (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            started_at      TEXT,
            started_by      TEXT,
            channel_id      INTEGER,
            is_uploaded     INTEGER DEFAULT 0,
            is_notified     INTEGER DEFAULT 0
        )
    """)

    # ===== 내전 세션 (참여자 모집) =====
    c.execute("""
        CREATE TABLE IF NOT EXISTS scrim_sessions (
            session_code    TEXT PRIMARY KEY,
            max_players     INTEGER,
            created_by      TEXT,
            channel_id      INTEGER,
            message_id      INTEGER,
            status          TEXT DEFAULT 'open',
            created_at      TEXT,
            closed_at       TEXT
        )
    """)

    # 참여자 목록 (가입 순서대로)
    c.execute("""
        CREATE TABLE IF NOT EXISTS scrim_participants (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            session_code    TEXT,
            discord_id      TEXT,
            discord_name    TEXT,
            joined_at       TEXT,
            joined_by       TEXT,
            UNIQUE(session_code, discord_id),
            FOREIGN KEY (session_code) REFERENCES scrim_sessions(session_code)
        )
    """)

    # 팀짜기 옵션 (1, 2, 3안 저장)
    c.execute("""
        CREATE TABLE IF NOT EXISTS team_balance_options (
            session_code    TEXT,
            option_num      INTEGER,
            team_data_json  TEXT,
            created_at      TEXT,
            PRIMARY KEY (session_code, option_num)
        )
    """)

    # 수정 이력 (!수정으로 변경한 alias 정보 추적)
    c.execute("""
        CREATE TABLE IF NOT EXISTS alias_update_log (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            riot_name       TEXT,
            riot_tag        TEXT,
            field           TEXT,
            old_value       TEXT,
            new_value       TEXT,
            updated_by_id   TEXT,
            updated_by_name TEXT,
            updated_at      TEXT
        )
    """)

    # 선택된 팀 구성
    c.execute("""
        CREATE TABLE IF NOT EXISTS selected_teams (
            session_code    TEXT PRIMARY KEY,
            option_num      INTEGER,
            team_data_json  TEXT,
            selected_by     TEXT,
            selected_at     TEXT
        )
    """)

    # ===== 오늘의 글로벌 밴 (전날 마지막 경기 챔피언 10개 or 수동) =====
    c.execute("""
        CREATE TABLE IF NOT EXISTS global_bans (
            date              TEXT PRIMARY KEY,
            mode              TEXT,
            champions         TEXT,
            source_match_id   TEXT,
            set_by_id         TEXT,
            set_by_name       TEXT,
            set_at            TEXT
        )
    """)

    # ===== 디스코드 ↔ 라이엇 매핑 (수동 저장용) =====
    c.execute("""
        CREATE TABLE IF NOT EXISTS discord_alias_link (
            discord_id   TEXT PRIMARY KEY,
            riot_name    TEXT,
            riot_tag     TEXT,
            linked_at    TEXT,
            linked_by    TEXT
        )
    """)

    # ===== 닉네임 변경 이력 (PUUID 기반 자동 추적) =====
    c.execute("""
        CREATE TABLE IF NOT EXISTS nickname_history (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            puu_id          TEXT NOT NULL,
            old_riot_name   TEXT NOT NULL,
            old_riot_tag    TEXT NOT NULL,
            new_riot_name   TEXT NOT NULL,
            new_riot_tag    TEXT NOT NULL,
            detected_at     TEXT NOT NULL,
            detected_match  TEXT,
            FOREIGN KEY (puu_id) REFERENCES players(puu_id)
        )
    """)
    c.execute("CREATE INDEX IF NOT EXISTS idx_nickname_history_puu ON nickname_history(puu_id)")

# ========== 마일리지 시스템 (웹 연동) ==========
    c.execute("""
        CREATE TABLE IF NOT EXISTS mileage (
            discord_id TEXT PRIMARY KEY,
            current_points INTEGER DEFAULT 0,
            total_earned INTEGER DEFAULT 0,
            updated_at TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS mileage_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            discord_id TEXT,
            delta INTEGER,
            reason TEXT,
            ref_type TEXT,
            ref_id TEXT,
            created_at TEXT,
            created_by TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS mileage_items (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            name TEXT,
            description TEXT,
            price INTEGER,
            image_url TEXT,
            stock INTEGER DEFAULT -1,
            active INTEGER DEFAULT 1,
            display_order INTEGER DEFAULT 0,
            created_at TEXT
        )
    """)

    c.execute("""
        CREATE TABLE IF NOT EXISTS mileage_purchase (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            discord_id TEXT,
            item_id INTEGER,
            item_name TEXT,
            price INTEGER,
            status TEXT DEFAULT 'pending',
            purchased_at TEXT,
            fulfilled_at TEXT,
            fulfilled_by TEXT,
            memo TEXT
        )
    """)

    # 기본 상품 4개 (없을 때만 추가)
    existing = c.execute("SELECT COUNT(*) FROM mileage_items").fetchone()[0]
    if existing == 0:
        default_items = [
            ("스타벅스 아메리카노 (Tall)", "스타벅스 아메리카노 Tall 1잔 기프티콘", 5000, 1),
            ("배달의민족 상품권 1만원", "배달의민족 1만원권", 10000, 2),
            ("문화상품권 2만 5천원", "문화상품권 25,000원", 25000, 3),
            ("상품권 10만원", "원하는 상품권 10만원 (사전 협의)", 100000, 4),
        ]
        from datetime import datetime
        now = datetime.now().isoformat()
        for name, desc, price, order in default_items:
            c.execute("""
                INSERT INTO mileage_items
                (name, description, price, stock, active, display_order, created_at)
                VALUES (?, ?, ?, -1, 1, ?, ?)
            """, (name, desc, price, order, now))

    # ===== 마이그레이션 (기존 DB의 컬럼 누락 보완) =====
    # matches 테이블에 session_code 컬럼이 없으면 추가
    try:
        c.execute("ALTER TABLE matches ADD COLUMN session_code TEXT")
    except sqlite3.OperationalError:
        pass  # 이미 있음

    # scrim_participants에 status 컬럼 (참여 'active' / 취소 'cancelled')
    try:
        c.execute("ALTER TABLE scrim_participants ADD COLUMN status TEXT DEFAULT 'active'")
    except sqlite3.OperationalError:
        pass

    # scrim_participants에 cancelled_at 추가 (취소 시각)
    try:
        c.execute("ALTER TABLE scrim_participants ADD COLUMN cancelled_at TEXT")
    except sqlite3.OperationalError:
        pass

    # 안전장치: 기존 데이터 중 status가 NULL/빈값인 것 → 'active'로 채움
    # SQLite ALTER TABLE의 DEFAULT는 새 INSERT에만 적용, 기존 행은 NULL로 남을 수 있음
    c.execute("""
        UPDATE scrim_participants
        SET status = 'active'
        WHERE status IS NULL OR status = ''
    """)

    conn.commit()
    conn.close()




def _parse_sub_mults(mults_str):
    """저장된 sub_mults 문자열을 리스트로 변환"""
    if not mults_str:
        return [None, None, None, None]
    parts = mults_str.split(",")
    result = []
    for p in parts:
        if p and p.strip():
            try:
                result.append(float(p))
            except ValueError:
                result.append(None)
        else:
            result.append(None)
    # 4개로 패딩
    while len(result) < 4:
        result.append(None)
    return result[:4]

# ============================================================
# 플레이어 등록 / 수정 / 삭제
# ============================================================

def register_alias(riot_name: str, riot_tag: str, initial_rating: float,
                   main_position: str, sub_positions: List[str],
                   sub_mults: Optional[List] = None) -> bool:
    """
    닉네임으로 플레이어 사전 등록
    sub_mults: 슬롯별 커스텀 배율 (None = 기본 배율)
               예: [0.95, None, 0.75, None]
    """
    now = datetime.now().isoformat()
    sub_str = ",".join(sub_positions)

    # 배율을 문자열로 직렬화 (None은 빈칸)
    if sub_mults is None:
        sub_mults = [None] * len(sub_positions)
    mults_str = ",".join(
        f"{m:.4f}" if m is not None else ""
        for m in sub_mults
    )

    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            INSERT OR REPLACE INTO player_aliases
            (riot_name, riot_tag, puu_id, initial_rating, main_position,
             sub_positions, sub_mults, created_at)
            VALUES (?, ?, NULL, ?, ?, ?, ?, ?)
        """, (riot_name, riot_tag, initial_rating, main_position, sub_str, mults_str, now))

        c.execute("""
            UPDATE players
            SET rating = ?, main_position = ?, sub_positions = ?, updated_at = ?
            WHERE riot_name = ? AND riot_tag = ?
        """, (initial_rating, main_position, sub_str, now, riot_name, riot_tag))

        conn.commit()
        return True
    except Exception as e:
        print(f"등록 오류: {e}")
        return False
    finally:
        conn.close()


def update_player_field(riot_name: str, riot_tag: str, field: str, value,
                        by_user_id: str = None, by_user_name: str = None) -> bool:
    """등록된 플레이어 필드 수정 (case-insensitive 매칭)
    by_user_id/by_user_name 제공 시 alias_update_log에 자동 기록
    """
    valid_fields = {
        "점수": "rating", "rating": "rating",
        "메인": "main_position", "main": "main_position",
        "서브": "sub_positions", "sub": "sub_positions",
    }
    db_field = valid_fields.get(field.lower())
    if not db_field:
        return False

    now = datetime.now().isoformat()
    conn = get_conn()
    c = conn.cursor()
    try:
        # 기존 값 가져오기 (로깅용)
        old_value = None
        if by_user_id:
            alias_field = {"rating": "initial_rating"}.get(db_field, db_field)
            old = c.execute(f"""
                SELECT {alias_field} FROM player_aliases
                WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
            """, (riot_name, riot_tag)).fetchone()
            if old:
                old_value = old[0]

        # players 테이블 업데이트 (case-insensitive)
        c.execute(f"""
            UPDATE players SET {db_field} = ?, updated_at = ?
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
        """, (value, now, riot_name, riot_tag))

        # player_aliases 테이블도 업데이트 (case-insensitive)
        alias_field = {"rating": "initial_rating"}.get(db_field, db_field)
        c.execute(f"""
            UPDATE player_aliases SET {alias_field} = ?
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
        """, (value, riot_name, riot_tag))

        conn.commit()
        success = c.rowcount > 0

        # 로깅 (옵션, 값이 실제로 바뀐 경우만)
        if success and by_user_id:
            # 숫자 비교는 float로, 텍스트는 str로
            try:
                same = float(old_value) == float(value)
            except (ValueError, TypeError):
                same = str(old_value) == str(value)
            if not same:
                c.execute("""
                    INSERT INTO alias_update_log
                    (riot_name, riot_tag, field, old_value, new_value,
                     updated_by_id, updated_by_name, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """, (riot_name, riot_tag, field,
                      str(old_value), str(value),
                      by_user_id, by_user_name or by_user_id, now))
                conn.commit()

        return success
    finally:
        conn.close()


def delete_player(riot_name: str, riot_tag: str) -> bool:
    """플레이어 등록 삭제 (경기 기록은 남김, case-insensitive 매칭)"""
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            DELETE FROM player_aliases
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
        """, (riot_name, riot_tag))
        # players 테이블에서는 puu_id를 보존하기 위해 삭제하지 않고 rating만 리셋
        conn.commit()
        return c.rowcount > 0
    finally:
        conn.close()




def update_sub_positions(riot_name: str, riot_tag: str,
                        sub_positions: List[str], sub_mults: List,
                        by_user_id: str = None, by_user_name: str = None) -> bool:
    """서브 포지션 + 커스텀 배율 동시 업데이트"""
    now = datetime.now().isoformat()
    sub_str = ",".join(sub_positions)
    mults_str = ",".join(
        f"{m:.4f}" if m is not None else ""
        for m in sub_mults
    )

    conn = get_conn()
    c = conn.cursor()
    try:
        # 기존 값 조회 (로깅용)
        old_sub_str = ""
        if by_user_id:
            old = c.execute("""
                SELECT sub_positions FROM player_aliases
                WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
            """, (riot_name, riot_tag)).fetchone()
            if old:
                old_sub_str = old[0] or ""

        c.execute("""
            UPDATE player_aliases
            SET sub_positions = ?, sub_mults = ?
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
        """, (sub_str, mults_str, riot_name, riot_tag))
        rows = c.rowcount

        c.execute("""
            UPDATE players SET sub_positions = ?, updated_at = ?
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
        """, (sub_str, now, riot_name, riot_tag))

        conn.commit()
        success = rows > 0

        # 로깅 (옵션)
        if success and by_user_id and old_sub_str != sub_str:
            c.execute("""
                INSERT INTO alias_update_log
                (riot_name, riot_tag, field, old_value, new_value,
                 updated_by_id, updated_by_name, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            """, (riot_name, riot_tag, "서브",
                  old_sub_str, sub_str,
                  by_user_id, by_user_name or by_user_id, now))
            conn.commit()

        return success
    finally:
        conn.close()


def list_all_aliases(include_subs: bool = True) -> List[dict]:
    """
    등록된 모든 플레이어 별칭 조회
    include_subs=False면 본계정만 반환
    """
    conn = get_conn()
    c = conn.cursor()
    if include_subs:
        rows = c.execute("""
            SELECT riot_name, riot_tag, initial_rating, main_position,
                   sub_positions, sub_mults, puu_id,
                   parent_riot_name, parent_riot_tag
            FROM player_aliases ORDER BY initial_rating DESC
        """).fetchall()
    else:
        rows = c.execute("""
            SELECT riot_name, riot_tag, initial_rating, main_position,
                   sub_positions, sub_mults, puu_id,
                   parent_riot_name, parent_riot_tag
            FROM player_aliases
            WHERE parent_riot_name IS NULL
            ORDER BY initial_rating DESC
        """).fetchall()
    conn.close()
    return [
        {
            "riot_name": r[0], "riot_tag": r[1],
            "initial_rating": r[2], "main_position": r[3],
            "sub_positions": r[4].split(",") if r[4] else [],
            "sub_mults": _parse_sub_mults(r[5]),
            "puu_id": r[6],
            "linked": r[6] is not None,
            "parent_riot_name": r[7],
            "parent_riot_tag": r[8],
            "is_sub": r[7] is not None,
        } for r in rows
    ]


# ============================================================
# 부계정 시스템
# ============================================================

def add_sub_account(main_name: str, main_tag: str,
                    sub_name: str, sub_tag: str) -> dict:
    """
    부계정을 본계정에 연결.
    부계정은 점수/포지션 없이 매핑만 저장. 검색 시 본계정으로 리다이렉트됨.
    """
    main_name = main_name.strip()
    main_tag = main_tag.strip()
    sub_name = sub_name.strip()
    sub_tag = sub_tag.strip()

    # 본계정 존재 확인
    main = find_alias(main_name, main_tag)
    if not main:
        return {"success": False, "error": f"본계정 `{main_name}#{main_tag}` 이 등록되어 있지 않습니다"}

    # 본계정이 다른 계정의 부계정이면 안 됨
    if main.get("is_sub"):
        return {"success": False, "error": f"`{main_name}#{main_tag}` 는 이미 다른 계정의 부계정입니다"}

    # 정확한 본계정 정보로 덮어쓰기
    main_name, main_tag = main["riot_name"], main["riot_tag"]

    # 부계정과 본계정이 동일한가
    if main_name.lower() == sub_name.lower() and main_tag.lower() == sub_tag.lower():
        return {"success": False, "error": "본계정과 부계정이 동일합니다"}

    # 부계정 닉이 이미 있는지
    existing = find_alias(sub_name, sub_tag)
    if existing:
        if existing.get("is_sub"):
            parent = f"{existing['parent_riot_name']}#{existing['parent_riot_tag']}"
            return {"success": False, "error": f"이미 부계정으로 등록됨 (본계정: `{parent}`)"}
        else:
            return {"success": False, "error": f"`{sub_name}#{sub_tag}` 은 본계정으로 이미 등록되어 있습니다"}

    # 부계정 등록 — 별도 정보 없이 매핑만
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            INSERT INTO player_aliases
            (riot_name, riot_tag, puu_id, initial_rating, main_position,
             sub_positions, sub_mults, created_at,
             parent_riot_name, parent_riot_tag)
            VALUES (?, ?, NULL, 0, '', '', '', ?, ?, ?)
        """, (sub_name, sub_tag, datetime.now().isoformat(), main_name, main_tag))
        conn.commit()
        return {
            "success": True,
            "main": {"riot_name": main_name, "riot_tag": main_tag},
            "sub":  {"riot_name": sub_name,  "riot_tag": sub_tag},
        }
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        conn.close()


def remove_sub_account(sub_name: str, sub_tag: str) -> dict:
    """부계정 매핑 해제 (DB에서 부계정 행 삭제)"""
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            DELETE FROM player_aliases
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
              AND parent_riot_name IS NOT NULL
        """, (sub_name.strip(), sub_tag.strip()))
        deleted = c.rowcount > 0
        conn.commit()
        return {"success": deleted, "error": None if deleted else "부계정을 찾을 수 없습니다"}
    finally:
        conn.close()


def get_main_account(riot_name: str, riot_tag: str) -> Optional[dict]:
    """
    부계정이면 본계정 정보 반환
    본계정이거나 미등록이면 None
    """
    alias = find_alias(riot_name, riot_tag)
    if not alias or not alias.get("is_sub"):
        return None
    return find_alias(alias["parent_riot_name"], alias["parent_riot_tag"])


def resolve_to_main(riot_name: str, riot_tag: str = None) -> Optional[dict]:
    """
    어떤 닉으로 검색해도 본계정 정보 반환 (부계정 → 본계정 자동 변환)
    본계정이면 그대로, 부계정이면 본계정으로, 미등록이면 None
    """
    alias = find_alias(riot_name, riot_tag) if riot_tag else find_alias(riot_name)
    if not alias:
        return None
    if alias.get("is_sub"):
        return find_alias(alias["parent_riot_name"], alias["parent_riot_tag"])
    return alias


def get_sub_accounts(main_name: str, main_tag: str) -> List[dict]:
    """본계정에 연결된 부계정 목록"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT riot_name, riot_tag, created_at FROM player_aliases
        WHERE LOWER(parent_riot_name) = LOWER(?)
          AND LOWER(parent_riot_tag) = LOWER(?)
        ORDER BY created_at ASC
    """, (main_name.strip(), main_tag.strip())).fetchall()
    conn.close()
    return [
        {"riot_name": r[0], "riot_tag": r[1], "created_at": r[2]}
        for r in rows
    ]


def list_all_sub_account_mappings() -> List[dict]:
    """전체 부계정 매핑 목록 (관리 화면용)"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT riot_name, riot_tag, parent_riot_name, parent_riot_tag
        FROM player_aliases
        WHERE parent_riot_name IS NOT NULL
        ORDER BY parent_riot_name, parent_riot_tag, riot_name
    """).fetchall()
    conn.close()
    return [
        {
            "sub_name": r[0], "sub_tag": r[1],
            "main_name": r[2], "main_tag": r[3]
        } for r in rows
    ]


# ============================================================
# 플레이어 조회 (리플레이 처리 시 사용)
# ============================================================

def find_alias(riot_name: str, riot_tag: str = None) -> Optional[dict]:
    """
    닉네임으로 등록된 별칭 조회 — 정규화 키 기반

    정규화: 공백 제거 + 소문자 변환
    예) 'Code CK', 'CODE CK', 'codeck', 'Code  CK' → 모두 동일 매칭

    riot_tag는 무시됨 (있어도 OK, 호환성). 닉네임만으로 검색.
    동일 정규화 닉이 여러 개 있으면 본계정 우선 → initial_rating 높은 것 우선.
    """
    if not riot_name:
        return None

    # 앞뒤 공백 제거
    riot_name = riot_name.strip()

    from config import normalize_nick
    target_norm = normalize_nick(riot_name)
    if not target_norm:
        return None

    conn = get_conn()
    c = conn.cursor()

    # 모든 alias 가져와서 정규화 후 비교 (본계정 우선)
    rows = c.execute("""
        SELECT riot_name, riot_tag, initial_rating, main_position,
               sub_positions, sub_mults, puu_id,
               parent_riot_name, parent_riot_tag
        FROM player_aliases
        ORDER BY (parent_riot_name IS NULL) DESC, initial_rating DESC
    """).fetchall()
    conn.close()

    for row in rows:
        if normalize_nick(row[0]) == target_norm:
            return {
                "riot_name": row[0], "riot_tag": row[1],
                "initial_rating": row[2], "main_position": row[3],
                "sub_positions": row[4].split(",") if row[4] else [],
                "sub_mults": _parse_sub_mults(row[5]),
                "puu_id": row[6],
                "parent_riot_name": row[7],
                "parent_riot_tag": row[8],
                "is_sub": row[7] is not None,
            }

    return None


def get_or_create_player(puu_id: str, riot_name: str, riot_tag: str) -> dict:
    """puu_id로 플레이어 조회. 없으면 생성."""
    conn = get_conn()
    c = conn.cursor()

    row = c.execute("""
        SELECT puu_id, riot_name, riot_tag, rating, main_position, sub_positions,
               wins, losses, current_streak
        FROM players WHERE puu_id = ?
    """, (puu_id,)).fetchone()

    # 커스텀 배율은 player_aliases에서 가져옴
    alias_mults = c.execute("""
        SELECT sub_mults FROM player_aliases
        WHERE riot_name = ? AND riot_tag = ?
    """, (riot_name, riot_tag)).fetchone()
    sub_mults = _parse_sub_mults(alias_mults[0]) if alias_mults else [None]*4

    if row:
        c.execute("""
            UPDATE players SET riot_name = ?, riot_tag = ?, updated_at = ?
            WHERE puu_id = ?
        """, (riot_name, riot_tag, datetime.now().isoformat(), puu_id))
        conn.commit()
        conn.close()
        return {
            "puu_id": row[0], "riot_name": riot_name, "riot_tag": riot_tag,
            "rating": row[3], "main_position": row[4],
            "sub_positions": row[5].split(",") if row[5] else [],
            "sub_mults": sub_mults,
            "wins": row[6], "losses": row[7], "current_streak": row[8]
        }

    # 별칭에 있는지 조회 — 1차: 정확 매칭 (case-sensitive)
    alias_row = c.execute("""
        SELECT initial_rating, main_position, sub_positions, riot_name, riot_tag
        FROM player_aliases WHERE riot_name = ? AND riot_tag = ?
    """, (riot_name, riot_tag)).fetchone()

    # 2차: 대소문자 무시 매칭 (Code vs CODE, kr1 vs KR1 같은 케이스)
    if not alias_row:
        alias_row = c.execute("""
            SELECT initial_rating, main_position, sub_positions, riot_name, riot_tag
            FROM player_aliases
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
            LIMIT 1
        """, (riot_name, riot_tag)).fetchone()

    # 3차: 완전 정규화 매칭 (공백 제거 + 소문자) — "꼬 꼬" vs "꼬꼬" 같은 케이스
    if not alias_row:
        from config import normalize_nick
        target_norm = normalize_nick(riot_name)
        target_tag_norm = riot_tag.lower() if riot_tag else ""
        all_aliases = c.execute("""
            SELECT initial_rating, main_position, sub_positions, riot_name, riot_tag
            FROM player_aliases
        """).fetchall()
        for row_data in all_aliases:
            stored_name = row_data[3]
            stored_tag = row_data[4]
            if (normalize_nick(stored_name) == target_norm and
                (stored_tag or "").lower() == target_tag_norm):
                alias_row = row_data
                print(f"🔗 정규화 매칭: '{riot_name}#{riot_tag}' → '{stored_name}#{stored_tag}'")
                break

    if alias_row:
        rating, main_pos, sub_str, stored_name, stored_tag = alias_row
        sub_positions = sub_str.split(",") if sub_str else []
        # 정확 매칭이든 case-insensitive 매칭이든, 저장된 닉네임/태그를 실제 값으로 업데이트
        c.execute("""
            UPDATE player_aliases SET puu_id = ?, riot_name = ?, riot_tag = ?
            WHERE riot_name = ? AND riot_tag = ?
        """, (puu_id, riot_name, riot_tag, stored_name, stored_tag))
    else:
        # 3차: 유사도 매칭 (안전망) — 닉네임 자체가 살짝 다른 경우
        unlinked = c.execute("""
            SELECT riot_name, riot_tag, initial_rating, main_position,
                   sub_positions, sub_mults
            FROM player_aliases WHERE puu_id IS NULL
        """).fetchall()

        matched_alias = None
        if unlinked:
            try:
                from nickname_matcher import score_pair
                best_score = 0.0
                for u_row in unlinked:
                    u_name, u_tag = u_row[0], u_row[1]
                    score, _ = score_pair(riot_name, u_name, u_tag)
                    # 닉네임 유사도 0.85 이상이면 같은 사람으로 간주
                    if score >= 0.85 and score > best_score:
                        matched_alias = u_row
                        best_score = score
            except Exception as e:
                print(f"유사도 매칭 오류: {e}")

        if matched_alias:
            # 유사도 매칭 성공 → 그 인원으로 연결
            u_name, u_tag, rating, main_pos, sub_str, _ = matched_alias
            sub_positions = sub_str.split(",") if sub_str else []
            # 별칭에 puu_id + 새 닉네임/태그 업데이트
            c.execute("""
                UPDATE player_aliases
                SET puu_id = ?, riot_name = ?, riot_tag = ?
                WHERE riot_name = ? AND riot_tag = ?
            """, (puu_id, riot_name, riot_tag, u_name, u_tag))
            print(f"🔗 유사도 매칭: '{riot_name}#{riot_tag}' → '{u_name}#{u_tag}' (점수 {rating})")
        else:
            # 완전 신규
            rating = DEFAULT_RATING
            main_pos = ""
            sub_positions = []
            print(f"⚠️ 신규 등록: {riot_name}#{riot_tag} (기본 {DEFAULT_RATING}점)")

    now = datetime.now().isoformat()
    c.execute("""
        INSERT INTO players
        (puu_id, riot_name, riot_tag, rating, main_position, sub_positions,
         wins, losses, current_streak, created_at, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, 0, 0, 0, ?, ?)
    """, (puu_id, riot_name, riot_tag, rating, main_pos, ",".join(sub_positions), now, now))
    conn.commit()
    conn.close()

    return {
        "puu_id": puu_id, "riot_name": riot_name, "riot_tag": riot_tag,
        "rating": rating, "main_position": main_pos,
        "sub_positions": sub_positions,
        "sub_mults": sub_mults,
        "wins": 0, "losses": 0, "current_streak": 0
    }

def get_player_by_riot_name(riot_name: str, riot_tag: str) -> Optional[dict]:
    """
    riot_name + riot_tag → player 정보 조회
    (마일리지 지급용, 대소문자/공백 무관)
    """
    conn = get_conn()
    try:
        row = conn.execute("""
            SELECT puu_id, riot_name, riot_tag, rating
            FROM players
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
            LIMIT 1
        """, (riot_name, riot_tag)).fetchone()

        if not row:
            return None

        if hasattr(row, "keys"):
            return dict(row)
        return {
            "puu_id": row[0],
            "riot_name": row[1],
            "riot_tag": row[2],
            "rating": row[3],
        }
    finally:
        conn.close()

# ============================================================
# 경기 기록 저장
# ============================================================

def save_match(match_id: str, game_version: str, game_length_ms: int,
               winning_team: str, played_at: str, uploaded_by: str) -> bool:
    """경기 메타정보 저장 (중복이면 False)"""
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            INSERT OR IGNORE INTO matches
            (match_id, game_version, game_length_ms, winning_team, played_at, uploaded_by)
            VALUES (?, ?, ?, ?, ?, ?)
        """, (match_id, game_version, game_length_ms, winning_team, played_at, uploaded_by))
        is_new = c.rowcount > 0
        conn.commit()
        return is_new
    finally:
        conn.close()


def save_match_player(match_id: str, player_data: dict):
    """경기별 플레이어 기록 저장"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT INTO match_players
        (match_id, puu_id, team, position, champion,
         kills, deaths, assists, kda, damage_to_champions, damage_taken,
         gold_earned, vision_score, won,
         rating_before, rating_after, rating_change,
         is_main_position, contribution_score)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, (
        match_id, player_data["puu_id"], player_data["team"],
        player_data.get("position", ""), player_data.get("champion", ""),
        player_data["kills"], player_data["deaths"], player_data["assists"],
        player_data["kda"],
        player_data.get("damage_to_champions", 0), player_data.get("damage_taken", 0),
        player_data.get("gold_earned", 0), player_data.get("vision_score", 0),
        1 if player_data["won"] else 0,
        player_data["rating_before"], player_data["rating_after"],
        player_data["rating_change"],
        1 if player_data.get("is_main_position", False) else 0,
        player_data.get("contribution_score", 0.0)
    ))
    conn.commit()
    conn.close()


def update_player_after_match(puu_id: str, new_rating: float, won: bool, new_streak: int):
    """경기 후 플레이어 마스터 업데이트 (레이팅, 승/패, 연승)"""
    now = datetime.now().isoformat()
    conn = get_conn()
    c = conn.cursor()
    if won:
        c.execute("""
            UPDATE players
            SET rating = ?, wins = wins + 1, current_streak = ?, updated_at = ?
            WHERE puu_id = ?
        """, (new_rating, new_streak, now, puu_id))
    else:
        c.execute("""
            UPDATE players
            SET rating = ?, losses = losses + 1, current_streak = ?, updated_at = ?
            WHERE puu_id = ?
        """, (new_rating, new_streak, now, puu_id))
    conn.commit()
    conn.close()


def save_rating_history(puu_id: str, match_id: str, rating_before: float,
                        rating_after: float, reason: str):
    """레이팅 변경 이력 저장"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT INTO rating_history
        (puu_id, match_id, rating_before, rating_after, change, reason, timestamp)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (puu_id, match_id, rating_before, rating_after,
          rating_after - rating_before, reason, datetime.now().isoformat()))
    conn.commit()
    conn.close()


# ============================================================
# 조회용 함수들 (랭킹, 전적 등)
# ============================================================

def get_ranking(limit: int = 15) -> List[dict]:
    """레이팅 기준 랭킹 (player_aliases에 등록된 본계정만 — 부계정/게스트 제외)"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT a.riot_name, a.riot_tag, a.main_position, a.sub_positions,
               COALESCE(p.rating, a.initial_rating) AS rating,
               COALESCE(p.wins, 0), COALESCE(p.losses, 0),
               COALESCE(p.current_streak, 0)
        FROM player_aliases a
        LEFT JOIN players p ON a.puu_id = p.puu_id
        WHERE a.parent_riot_name IS NULL    -- 부계정 제외
          AND a.riot_tag != 'GUEST'         -- 게스트 제외
          AND a.riot_name NOT LIKE '게스트/%'
        ORDER BY rating DESC
        LIMIT ?
    """, (limit,)).fetchall()
    conn.close()
    return [
        {
            "riot_name": r[0], "riot_tag": r[1],
            "main_position": r[2],
            "sub_positions": r[3].split(",") if r[3] else [],
            "rating": r[4], "wins": r[5], "losses": r[6],
            "streak": r[7],
            "total_games": r[5] + r[6],
            "winrate": (r[5] / (r[5] + r[6]) * 100) if (r[5] + r[6]) > 0 else 0
        } for r in rows
    ]


def get_player_stats(riot_name: str) -> Optional[dict]:
    """소환사명으로 개인 전적 조회 (alias + players 통합 조회)"""
    conn = get_conn()
    c = conn.cursor()

    # 1) alias 조회 (등록 정보) — case-insensitive 부분 검색
    riot_name = (riot_name or "").strip()
    from config import normalize_nick
    target_norm = normalize_nick(riot_name)

    # 정규화 키로 본계정 우선 검색
    all_aliases = c.execute("""
        SELECT riot_name, riot_tag, main_position, sub_positions, sub_mults,
               initial_rating, puu_id, parent_riot_name, parent_riot_tag
        FROM player_aliases
        ORDER BY (parent_riot_name IS NULL) DESC, initial_rating DESC
    """).fetchall()

    alias = None
    for a in all_aliases:
        if normalize_nick(a[0]) == target_norm:
            alias = a
            break

    # 부계정이면 본계정 정보로 자동 리다이렉트
    sub_indicator = None
    if alias and alias[7]:  # parent_riot_name 존재 = 부계정
        sub_indicator = (alias[0], alias[1])  # 원래 부계정 닉
        parent_norm = normalize_nick(alias[7])
        for a in all_aliases:
            if a[7] is None and normalize_nick(a[0]) == parent_norm:
                alias = a
                break

    if not alias:
        conn.close()
        return None

    a_name, a_tag, main_pos, sub_str, sub_mults_str, init_rating, a_puu_id = alias[:7]

    # 2) players 조회 — 두 가지 경로
    player_row = None

    # 2-a) puu_id가 연결되어 있으면 그것으로 조회
    if a_puu_id:
        player_row = c.execute("""
            SELECT rating, wins, losses, current_streak, puu_id
            FROM players WHERE puu_id = ?
        """, (a_puu_id,)).fetchone()

    # 2-b) puu_id 미연결이거나 결과 없음 → 같은 닉네임의 players 찾기 (case-insensitive)
    if not player_row:
        player_row = c.execute("""
            SELECT rating, wins, losses, current_streak, puu_id
            FROM players
            WHERE LOWER(riot_name) = LOWER(?)
            ORDER BY (wins + losses) DESC LIMIT 1
        """, (a_name,)).fetchone()

    conn.close()

    if player_row:
        rating, wins, losses, streak, puu_id = player_row
        return {
            "riot_name": a_name, "riot_tag": a_tag,
            "main_position": main_pos,
            "sub_positions": sub_str.split(",") if sub_str else [],
            "sub_mults": _parse_sub_mults(sub_mults_str),
            "rating": rating, "wins": wins, "losses": losses,
            "streak": streak, "puu_id": puu_id,
            "linked": a_puu_id is not None,
            "searched_as_sub": sub_indicator  # 부계정으로 검색됐으면 (sub_name, sub_tag)
        }
    else:
        # 경기 기록 전혀 없음 — alias 정보만
        return {
            "riot_name": a_name, "riot_tag": a_tag,
            "main_position": main_pos,
            "sub_positions": sub_str.split(",") if sub_str else [],
            "sub_mults": _parse_sub_mults(sub_mults_str),
            "rating": init_rating, "wins": 0, "losses": 0,
            "streak": 0, "puu_id": None,
            "linked": False,
            "searched_as_sub": sub_indicator
        }


def get_recent_matches(puu_id: str, limit: int = 5) -> List[dict]:
    """puu_id로 최근 경기 조회"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT m.match_id, m.played_at, mp.team, mp.champion,
               mp.kills, mp.deaths, mp.assists, mp.kda,
               mp.won, mp.rating_before, mp.rating_after, mp.rating_change,
               mp.is_main_position
        FROM match_players mp
        JOIN matches m ON mp.match_id = m.match_id
        WHERE mp.puu_id = ?
        ORDER BY m.played_at DESC
        LIMIT ?
    """, (puu_id, limit)).fetchall()
    conn.close()
    return [
        {
            "match_id": r[0], "played_at": r[1], "team": r[2], "champion": r[3],
            "kills": r[4], "deaths": r[5], "assists": r[6], "kda": r[7],
            "won": bool(r[8]),
            "rating_before": r[9], "rating_after": r[10], "rating_change": r[11],
            "is_main_position": bool(r[12])
        } for r in rows
    ]


def is_match_uploaded(match_id: str) -> bool:
    """경기가 이미 업로드되었는지 확인"""
    conn = get_conn()
    c = conn.cursor()
    row = c.execute("SELECT 1 FROM matches WHERE match_id = ?", (match_id,)).fetchone()
    conn.close()
    return row is not None


# ============================================================
# 내전 시작 마킹 (업로드 누락 감지용)
# ============================================================

def mark_match_started(started_by: str, channel_id: int) -> int:
    """내전 시작 마킹 → 마킹 ID 반환"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT INTO pending_uploads (started_at, started_by, channel_id)
        VALUES (?, ?, ?)
    """, (datetime.now().isoformat(), started_by, channel_id))
    marking_id = c.lastrowid
    conn.commit()
    conn.close()
    return marking_id


def mark_match_uploaded(marking_id: Optional[int] = None):
    """가장 최근 미업로드 마킹을 '업로드됨'으로 변경"""
    conn = get_conn()
    c = conn.cursor()
    if marking_id:
        c.execute("UPDATE pending_uploads SET is_uploaded = 1 WHERE id = ?", (marking_id,))
    else:
        c.execute("""
            UPDATE pending_uploads SET is_uploaded = 1
            WHERE id = (SELECT id FROM pending_uploads WHERE is_uploaded = 0 ORDER BY id DESC LIMIT 1)
        """)
    conn.commit()
    conn.close()


def get_pending_uploads(unnotified_only: bool = True) -> List[dict]:
    """업로드 안 된 내전 마킹 조회"""
    conn = get_conn()
    c = conn.cursor()
    query = """
        SELECT id, started_at, started_by, channel_id, is_notified
        FROM pending_uploads
        WHERE is_uploaded = 0
    """
    if unnotified_only:
        query += " AND is_notified = 0"
    query += " ORDER BY started_at ASC"
    rows = c.execute(query).fetchall()
    conn.close()
    return [
        {
            "id": r[0], "started_at": r[1], "started_by": r[2],
            "channel_id": r[3], "is_notified": bool(r[4])
        } for r in rows
    ]


def mark_pending_notified(marking_id: int):
    """알림 발송 완료로 표시"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("UPDATE pending_uploads SET is_notified = 1 WHERE id = ?", (marking_id,))
    conn.commit()
    conn.close()



# ============================================================
# 경기 기록 삭제 + 레이팅 롤백
# ============================================================

def get_match_summary(match_id: str) -> Optional[dict]:
    """삭제 전 확인용 — 경기 정보 + 참여자 목록"""
    conn = get_conn()
    c = conn.cursor()
    match_row = c.execute("""
        SELECT match_id, game_version, winning_team, played_at
        FROM matches WHERE match_id = ?
    """, (match_id,)).fetchone()

    if not match_row:
        conn.close()
        return None

    players = c.execute("""
        SELECT mp.puu_id, p.riot_name, p.riot_tag, mp.team, mp.champion,
               mp.kills, mp.deaths, mp.assists, mp.won,
               mp.rating_before, mp.rating_after, mp.rating_change
        FROM match_players mp
        LEFT JOIN players p ON mp.puu_id = p.puu_id
        WHERE mp.match_id = ?
    """, (match_id,)).fetchall()
    conn.close()

    return {
        "match_id": match_row[0],
        "game_version": match_row[1],
        "winning_team": match_row[2],
        "played_at": match_row[3],
        "players": [
            {
                "puu_id": r[0], "riot_name": r[1], "riot_tag": r[2],
                "team": r[3], "champion": r[4],
                "kills": r[5], "deaths": r[6], "assists": r[7],
                "won": bool(r[8]),
                "rating_before": r[9], "rating_after": r[10], "rating_change": r[11]
            } for r in players
        ]
    }


def list_recent_matches(limit: int = 10) -> List[dict]:
    """최근 등록된 경기 목록"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT m.match_id, m.game_version, m.played_at, m.winning_team,
               COUNT(mp.id) AS player_count
        FROM matches m
        LEFT JOIN match_players mp ON m.match_id = mp.match_id
        GROUP BY m.match_id
        ORDER BY m.played_at DESC
        LIMIT ?
    """, (limit,)).fetchall()
    conn.close()
    return [
        {
            "match_id": r[0], "game_version": r[1],
            "played_at": r[2], "winning_team": r[3],
            "player_count": r[4]
        } for r in rows
    ]


def delete_match(match_id: str) -> dict:
    """
    경기 1개 삭제 + 해당 경기의 레이팅 변동 롤백
    반환: {success, rolled_back: [...], error}
    """
    conn = get_conn()
    c = conn.cursor()

    try:
        # 1. 해당 경기의 모든 참여자 정보 가져오기
        rows = c.execute("""
            SELECT puu_id, won, rating_before, rating_after, rating_change
            FROM match_players WHERE match_id = ?
        """, (match_id,)).fetchall()

        if not rows:
            conn.close()
            return {"success": False, "error": "해당 match_id를 찾을 수 없습니다"}

        rolled_back = []

        # 2. 각 참여자의 현재 레이팅에서 이 경기의 변동량을 차감
        #    승/패 카운트도 차감
        #    streak는 정확한 롤백이 어려우므로 그대로 두거나 0으로 리셋 권장
        for puu_id, won, rb, ra, change in rows:
            # 현재 레이팅에서 이 경기의 변동량 차감
            c.execute("""
                UPDATE players
                SET rating = rating - ?,
                    wins   = wins   - CASE WHEN ? = 1 THEN 1 ELSE 0 END,
                    losses = losses - CASE WHEN ? = 0 THEN 1 ELSE 0 END,
                    updated_at = ?
                WHERE puu_id = ?
            """, (change, won, won, datetime.now().isoformat(), puu_id))
            rolled_back.append({
                "puu_id": puu_id,
                "reverted_change": change,
                "was_win": bool(won)
            })

        # 3. match_players 삭제
        c.execute("DELETE FROM match_players WHERE match_id = ?", (match_id,))

        # 4. rating_history 삭제
        c.execute("DELETE FROM rating_history WHERE match_id = ?", (match_id,))

        # 5. matches 삭제
        c.execute("DELETE FROM matches WHERE match_id = ?", (match_id,))

        conn.commit()
        return {"success": True, "rolled_back": rolled_back}

    except Exception as e:
        conn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        conn.close()


def delete_all_matches() -> dict:
    """
    모든 경기 기록 삭제 + 전체 레이팅 복원 + 누락 알림도 정리
    """
    conn = get_conn()
    c = conn.cursor()

    try:
        # 1. 모든 경기 기록 삭제
        c.execute("DELETE FROM rating_history")
        c.execute("DELETE FROM match_players")
        c.execute("DELETE FROM matches")

        # 2. 누락 알림 마킹도 정리 (안 그러면 알림이 계속 옴)
        c.execute("DELETE FROM pending_uploads")

        # 3. 모든 players의 레이팅 복원
        c.execute("""
            UPDATE players
            SET rating = COALESCE(
                (SELECT initial_rating FROM player_aliases
                 WHERE riot_name = players.riot_name AND riot_tag = players.riot_tag),
                rating
            ),
            wins = 0,
            losses = 0,
            current_streak = 0,
            updated_at = ?
        """, (datetime.now().isoformat(),))

        affected = c.execute("SELECT COUNT(*) FROM players").fetchone()[0]

        conn.commit()
        return {"success": True, "affected_players": affected}

    except Exception as e:
        conn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        conn.close()



# ============================================================
# 내전 세션 (참여자 모집)
# ============================================================

def create_scrim_session(session_code: str, max_players: int,
                         created_by: str, channel_id: int) -> bool:
    """새 내전 세션 생성"""
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            INSERT INTO scrim_sessions
            (session_code, max_players, created_by, channel_id, status, created_at)
            VALUES (?, ?, ?, ?, 'open', ?)
        """, (session_code, max_players, created_by, channel_id, datetime.now().isoformat()))
        conn.commit()
        return True
    except sqlite3.IntegrityError:
        return False
    finally:
        conn.close()


def set_scrim_message_id(session_code: str, message_id: int):
    """세션의 모집 메시지 ID 저장 (버튼 갱신용)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("UPDATE scrim_sessions SET message_id = ? WHERE session_code = ?",
              (message_id, session_code))
    conn.commit()
    conn.close()


def get_scrim_session(session_code: str) -> Optional[dict]:
    conn = get_conn()
    c = conn.cursor()
    row = c.execute("""
        SELECT session_code, max_players, created_by, channel_id,
               message_id, status, created_at
        FROM scrim_sessions WHERE session_code = ?
    """, (session_code,)).fetchone()
    conn.close()
    if not row:
        return None
    return {
        "session_code": row[0], "max_players": row[1],
        "created_by": row[2], "channel_id": row[3],
        "message_id": row[4], "status": row[5], "created_at": row[6]
    }


def add_scrim_participant(session_code: str, discord_id: str,
                          discord_name: str, joined_by: Optional[str] = None,
                          force: bool = False) -> dict:
    """
    참여자 추가
    force=True 면 마감 상태도 무시하고 추가 + max_players 자동 증가
    반환: {success, current_count, max_players, reason}
    """
    conn = get_conn()
    c = conn.cursor()

    try:
        # 세션 상태 + 정원 확인
        session = c.execute("""
            SELECT max_players, status FROM scrim_sessions WHERE session_code = ?
        """, (session_code,)).fetchone()

        if not session:
            return {"success": False, "reason": "세션을 찾을 수 없습니다"}

        max_players, status = session

        # 'completed' 상태(리플레이 등록 완료)는 force여도 추가 금지
        if status == "completed":
            return {"success": False, "reason": "이미 리플레이가 등록된 세션입니다"}

        # 일반 사용자는 마감/완료 시 추가 불가
        if status != "open" and not force:
            return {"success": False, "reason": f"세션이 마감되었습니다 (상태: {status})"}

        current = c.execute("""
            SELECT COUNT(*) FROM scrim_participants
            WHERE session_code = ?
              AND (status = 'active' OR status IS NULL)
        """, (session_code,)).fetchone()[0]

        if current >= max_players and not force:
            return {"success": False, "reason": "정원 초과",
                    "current_count": current, "max_players": max_players}

        # 중복 체크 — status에 따라 다르게 처리 (NULL도 active로 취급)
        already = c.execute("""
            SELECT status FROM scrim_participants
            WHERE session_code = ? AND discord_id = ?
        """, (session_code, discord_id)).fetchone()
        if already:
            current_status = already[0] or 'active'  # NULL → active
            if current_status == 'active':
                return {"success": False, "reason": "이미 참여 중",
                        "current_count": current, "max_players": max_players}
            # 취소했던 사람 → 다시 참여 (status를 active로 부활)
            c.execute("""
                UPDATE scrim_participants
                SET status = 'active', cancelled_at = NULL,
                    joined_at = ?, joined_by = ?
                WHERE session_code = ? AND discord_id = ?
            """, (datetime.now().isoformat(), joined_by or discord_id,
                  session_code, discord_id))
            new_count = current + 1
            new_max = max_players
            # 정원 채워지면 자동 마감
            if new_count >= new_max:
                c.execute("""
                    UPDATE scrim_sessions SET status = 'full', closed_at = ?
                    WHERE session_code = ?
                """, (datetime.now().isoformat(), session_code))
            conn.commit()
            return {
                "success": True,
                "current_count": new_count,
                "max_players": new_max,
                "is_full": new_count >= new_max,
                "max_increased": False,
                "rejoined": True
            }

        # 강제 추가 시 정원 늘리기
        new_max = max_players
        if force and current >= max_players:
            new_max = current + 1
            c.execute("""
                UPDATE scrim_sessions SET max_players = ? WHERE session_code = ?
            """, (new_max, session_code))

        # 신규 추가
        c.execute("""
            INSERT INTO scrim_participants
            (session_code, discord_id, discord_name, joined_at, joined_by, status)
            VALUES (?, ?, ?, ?, ?, 'active')
        """, (session_code, discord_id, discord_name,
              datetime.now().isoformat(), joined_by or discord_id))

        new_count = current + 1

        # 정원 채워지면 자동 마감 (force여도 동일)
        if new_count >= new_max:
            c.execute("""
                UPDATE scrim_sessions SET status = 'full', closed_at = ?
                WHERE session_code = ?
            """, (datetime.now().isoformat(), session_code))
        else:
            # force로 인해 정원이 늘었지만 미달이면 'open'으로 되돌림
            c.execute("""
                UPDATE scrim_sessions SET status = 'open', closed_at = NULL
                WHERE session_code = ? AND status = 'full'
            """, (session_code,))

        conn.commit()
        return {
            "success": True,
            "current_count": new_count,
            "max_players": new_max,
            "is_full": new_count >= new_max,
            "max_increased": new_max != max_players
        }
    except Exception as e:
        return {"success": False, "reason": str(e)}
    finally:
        conn.close()


def remove_scrim_participant(session_code: str, discord_id: str) -> bool:
    """참여 취소 — 행 삭제하지 않고 status='cancelled'로 변경 (취소자 명단에 남김)"""
    conn = get_conn()
    c = conn.cursor()
    # 활성 참여 중인 사람만 취소 가능 (NULL status도 active로 취급)
    c.execute("""
        UPDATE scrim_participants
        SET status = 'cancelled', cancelled_at = ?
        WHERE session_code = ? AND discord_id = ?
          AND (status = 'active' OR status IS NULL)
    """, (datetime.now().isoformat(), session_code, discord_id))
    changed = c.rowcount > 0

    if changed:
        # 마감 풀기 (다시 모집 가능)
        c.execute("""
            UPDATE scrim_sessions SET status = 'open', closed_at = NULL
            WHERE session_code = ? AND status = 'full'
        """, (session_code,))

    conn.commit()
    conn.close()
    return changed


def get_scrim_cancelled(session_code: str) -> List[dict]:
    """취소자 명단 (취소한 시각 순)"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT discord_id, discord_name, joined_at, cancelled_at
        FROM scrim_participants
        WHERE session_code = ? AND status = 'cancelled'
        ORDER BY cancelled_at ASC
    """, (session_code,)).fetchall()
    conn.close()
    return [
        {
            "discord_id": r[0], "discord_name": r[1],
            "joined_at": r[2], "cancelled_at": r[3]
        } for r in rows
    ]


def get_scrim_participants(session_code: str) -> List[dict]:
    """참여자 목록 (참가 순서대로) — status='active' 만 (NULL도 active로 취급)"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT discord_id, discord_name, joined_at, joined_by
        FROM scrim_participants
        WHERE session_code = ?
          AND (status = 'active' OR status IS NULL)
        ORDER BY joined_at ASC
    """, (session_code,)).fetchall()
    conn.close()
    return [
        {
            "discord_id": r[0], "discord_name": r[1],
            "joined_at": r[2], "joined_by": r[3]
        } for r in rows
    ]


# ============================================================
# 세션 만료/삭제 + 리플레이 연결
# ============================================================

def delete_scrim_session(session_code: str) -> dict:
    """세션 + 참여자 + 팀짜기 옵션 + 선택된 팀 모두 삭제"""
    conn = get_conn()
    c = conn.cursor()
    try:
        # 참여자
        c.execute("DELETE FROM scrim_participants WHERE session_code = ?", (session_code,))
        participants_deleted = c.rowcount

        # 팀짜기 옵션
        c.execute("DELETE FROM team_balance_options WHERE session_code = ?", (session_code,))

        # 선택된 팀
        c.execute("DELETE FROM selected_teams WHERE session_code = ?", (session_code,))

        # 세션 본체
        c.execute("DELETE FROM scrim_sessions WHERE session_code = ?", (session_code,))
        session_deleted = c.rowcount

        conn.commit()
        return {
            "success": session_deleted > 0,
            "participants_deleted": participants_deleted
        }
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        conn.close()


def get_expired_open_sessions(timeout_minutes: int) -> List[dict]:
    """
    아직 모집 중(open)이지만 timeout_minutes 이상 지난 세션 조회
    """
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(minutes=timeout_minutes)).isoformat()

    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT session_code, max_players, created_by, channel_id, message_id, created_at
        FROM scrim_sessions
        WHERE status = 'open' AND created_at < ?
    """, (cutoff,)).fetchall()
    conn.close()
    return [
        {
            "session_code": r[0], "max_players": r[1],
            "created_by": r[2], "channel_id": r[3],
            "message_id": r[4], "created_at": r[5]
        } for r in rows
    ]


def link_replay_to_session(session_code: str, match_id: str) -> bool:
    """세션에 리플레이(매치) 연결"""
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            UPDATE scrim_sessions
            SET status = 'completed', closed_at = ?
            WHERE session_code = ?
        """, (datetime.now().isoformat(), session_code))

        # matches 테이블에 session_code 컬럼이 없으면 추가
        try:
            c.execute("ALTER TABLE matches ADD COLUMN session_code TEXT")
        except sqlite3.OperationalError:
            pass  # 이미 있음

        c.execute("UPDATE matches SET session_code = ? WHERE match_id = ?",
                  (session_code, match_id))
        conn.commit()
        return True
    except Exception as e:
        print(f"링크 실패: {e}")
        return False
    finally:
        conn.close()


def get_session_with_replay(session_code: str) -> Optional[dict]:
    """세션과 연결된 매치 조회"""
    conn = get_conn()
    c = conn.cursor()

    # 안전장치: session_code 컬럼이 없으면 추가
    try:
        c.execute("ALTER TABLE matches ADD COLUMN session_code TEXT")
    except sqlite3.OperationalError:
        pass

    try:
        row = c.execute("""
            SELECT s.session_code, s.status, m.match_id, m.played_at
            FROM scrim_sessions s
            LEFT JOIN matches m ON m.session_code = s.session_code
            WHERE s.session_code = ?
        """, (session_code,)).fetchone()
    except sqlite3.OperationalError:
        # 그래도 안 되면 매치 정보 없이 세션만 조회
        row = c.execute("""
            SELECT session_code, status, NULL, NULL
            FROM scrim_sessions WHERE session_code = ?
        """, (session_code,)).fetchone()

    conn.close()
    if not row:
        return None
    return {
        "session_code": row[0], "status": row[1],
        "match_id": row[2], "played_at": row[3]
    }



# ============================================================
# 팀짜기 옵션 / 선택
# ============================================================

import json as _json


def save_balance_options(session_code: str, options: List[dict]):
    """팀짜기 결과 1/2/3안 저장 (덮어쓰기)"""
    conn = get_conn()
    c = conn.cursor()

    # 기존 옵션 삭제
    c.execute("DELETE FROM team_balance_options WHERE session_code = ?", (session_code,))

    # 새로 저장
    now = datetime.now().isoformat()
    for i, opt in enumerate(options, 1):
        # 직렬화 가능한 형태로 변환
        serializable = _serialize_balance_option(opt)
        c.execute("""
            INSERT INTO team_balance_options
            (session_code, option_num, team_data_json, created_at)
            VALUES (?, ?, ?, ?)
        """, (session_code, i, _json.dumps(serializable, ensure_ascii=False), now))

    conn.commit()
    conn.close()


def _serialize_balance_option(opt):
    """팀짜기 옵션을 JSON 가능한 형태로 변환"""
    result = {
        "blue_rating": opt["blue_rating"],
        "red_rating": opt["red_rating"],
        "blue_effective": opt["blue_effective"],
        "red_effective": opt["red_effective"],
        "rating_diff": opt["rating_diff"],
        "effective_diff": opt["effective_diff"],
        "total_score": opt["total_score"],
        "blue": {
            "assignment": {
                pos: {
                    "riot_name": p["riot_name"],
                    "riot_tag": p["riot_tag"],
                    "discord_id": p.get("discord_id"),
                    "discord_name": p.get("discord_name"),
                    "rating": p["rating"],
                    "main_position": p.get("main_position", ""),
                    "sub_positions": p.get("sub_positions", []),
                    "sub_mults": p.get("sub_mults", [])
                } for pos, p in opt["blue"]["assignment"].items()
            },
            "main_count": opt["blue"]["main_count"],
            "sub_count": opt["blue"]["sub_count"],
            "off_count": opt["blue"]["off_count"]
        },
        "red": {
            "assignment": {
                pos: {
                    "riot_name": p["riot_name"],
                    "riot_tag": p["riot_tag"],
                    "discord_id": p.get("discord_id"),
                    "discord_name": p.get("discord_name"),
                    "rating": p["rating"],
                    "main_position": p.get("main_position", ""),
                    "sub_positions": p.get("sub_positions", []),
                    "sub_mults": p.get("sub_mults", [])
                } for pos, p in opt["red"]["assignment"].items()
            },
            "main_count": opt["red"]["main_count"],
            "sub_count": opt["red"]["sub_count"],
            "off_count": opt["red"]["off_count"]
        }
    }
    return result


def get_balance_option(session_code: str, option_num: int) -> Optional[dict]:
    """저장된 팀짜기 옵션 조회"""
    conn = get_conn()
    c = conn.cursor()
    row = c.execute("""
        SELECT team_data_json FROM team_balance_options
        WHERE session_code = ? AND option_num = ?
    """, (session_code, option_num)).fetchone()
    conn.close()
    if not row:
        return None
    return _json.loads(row[0])




def select_team_composition(session_code: str, option_num: int,
                            selected_by: str) -> bool:
    """팀짜기 옵션 중 하나를 선택해서 저장"""
    option_data = get_balance_option(session_code, option_num)
    if not option_data:
        return False

    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT OR REPLACE INTO selected_teams
        (session_code, option_num, team_data_json, selected_by, selected_at)
        VALUES (?, ?, ?, ?, ?)
    """, (session_code, option_num, _json.dumps(option_data, ensure_ascii=False),
          selected_by, datetime.now().isoformat()))
    conn.commit()
    conn.close()
    return True


def delete_pending_upload(marking_id: int) -> bool:
    """누락 알림 1건 삭제"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("DELETE FROM pending_uploads WHERE id = ?", (marking_id,))
    deleted = c.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


def clear_all_pending_uploads() -> int:
    """모든 누락 알림 삭제 → 삭제된 개수 반환"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("SELECT COUNT(*) FROM pending_uploads")
    count = c.fetchone()[0]
    c.execute("DELETE FROM pending_uploads")
    conn.commit()
    conn.close()
    return count



def delete_all_aliases() -> dict:
    """모든 클랜원 등록 정보 삭제 (경기 기록은 유지)"""
    conn = get_conn()
    c = conn.cursor()
    try:
        # 등록 정보 카운트
        count = c.execute("SELECT COUNT(*) FROM player_aliases").fetchone()[0]

        # player_aliases 전체 삭제
        c.execute("DELETE FROM player_aliases")

        # players 테이블의 puu_id 연결도 끊음 (재등록 시 신규 처리되도록)
        # 단, 경기 기록 보존을 위해 players 자체는 남김
        c.execute("""
            UPDATE players SET
                main_position = '',
                sub_positions = '',
                rating = ?
        """, (DEFAULT_RATING,))

        conn.commit()
        return {"success": True, "deleted_count": count}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        conn.close()


def reset_everything() -> dict:
    """모든 데이터 완전 초기화 — 백지 상태로"""
    conn = get_conn()
    c = conn.cursor()
    try:
        deleted = {}

        for table in [
            "rating_history", "match_players", "matches",
            "pending_uploads",
            "scrim_participants", "team_balance_options", "selected_teams",
            "scrim_sessions",
            "players", "player_aliases"
        ]:
            try:
                cnt = c.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
                c.execute(f"DELETE FROM {table}")
                deleted[table] = cnt
            except Exception as e:
                deleted[table] = f"오류: {e}"

        conn.commit()
        return {"success": True, "deleted": deleted}
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        conn.close()



def find_unlinked_aliases() -> List[dict]:
    """puu_id가 연결되지 않은 별칭 목록 (매칭 대기)"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT riot_name, riot_tag, initial_rating, main_position
        FROM player_aliases WHERE puu_id IS NULL
        ORDER BY initial_rating DESC
    """).fetchall()
    conn.close()
    return [
        {"riot_name": r[0], "riot_tag": r[1],
         "initial_rating": r[2], "main_position": r[3]}
        for r in rows
    ]


def find_orphan_players() -> List[dict]:
    """players에는 있지만 player_aliases에 없는 인원 (자동 등록된 1000점 인원)"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT p.puu_id, p.riot_name, p.riot_tag, p.rating,
               p.wins, p.losses
        FROM players p
        LEFT JOIN player_aliases a
            ON p.riot_name = a.riot_name AND p.riot_tag = a.riot_tag
        WHERE a.riot_name IS NULL
        ORDER BY p.rating DESC
    """).fetchall()
    conn.close()
    return [
        {"puu_id": r[0], "riot_name": r[1], "riot_tag": r[2],
         "rating": r[3], "wins": r[4], "losses": r[5]}
        for r in rows
    ]


def link_orphan_to_alias(puu_id: str, alias_name: str, alias_tag: str) -> dict:
    """
    자동등록된 player(puu_id)를 등록된 alias(name#tag)와 수동 연결
    + 그 인원의 시작 점수를 alias.initial_rating으로 리셋
    """
    conn = get_conn()
    c = conn.cursor()
    try:
        # 1. alias 정보 가져오기
        alias = c.execute("""
            SELECT initial_rating, main_position, sub_positions, puu_id
            FROM player_aliases WHERE riot_name = ? AND riot_tag = ?
        """, (alias_name, alias_tag)).fetchone()

        if not alias:
            return {"success": False, "error": f"등록되지 않은 닉네임: {alias_name}#{alias_tag}"}
        if alias[3] is not None:
            return {"success": False, "error": "이 별칭은 이미 다른 puu_id에 연결되어 있습니다"}

        rating, main_pos, sub_str = alias[0], alias[1], alias[2]

        # 2. 해당 puu_id의 player 정보 확인
        player = c.execute("SELECT riot_name, riot_tag FROM players WHERE puu_id = ?", (puu_id,)).fetchone()
        if not player:
            return {"success": False, "error": f"해당 puu_id 인원 없음"}

        # 3. alias에 puu_id 연결 + 닉네임 최신화
        c.execute("""
            UPDATE player_aliases
            SET puu_id = ?, riot_name = ?, riot_tag = ?
            WHERE riot_name = ? AND riot_tag = ?
        """, (puu_id, player[0], player[1], alias_name, alias_tag))

        # 4. players의 레이팅/포지션을 alias 값으로 복원
        c.execute("""
            UPDATE players SET
                rating = ?, main_position = ?, sub_positions = ?, updated_at = ?
            WHERE puu_id = ?
        """, (rating, main_pos, sub_str, datetime.now().isoformat(), puu_id))

        conn.commit()
        return {"success": True, "old_player": player, "new_rating": rating}
    finally:
        conn.close()



# ============================================================
# 디스코드 ↔ 라이엇 닉 수동 매핑
# ============================================================

def set_discord_link(discord_id: str, riot_name: str, riot_tag: str,
                     linked_by: str = "") -> bool:
    """디스코드 사용자와 라이엇 닉을 영구 매핑"""
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            INSERT OR REPLACE INTO discord_alias_link
            (discord_id, riot_name, riot_tag, linked_at, linked_by)
            VALUES (?, ?, ?, ?, ?)
        """, (discord_id, riot_name, riot_tag,
              datetime.now().isoformat(), linked_by))
        conn.commit()
        return True
    finally:
        conn.close()


def get_discord_link(discord_id: str) -> Optional[dict]:
    """디스코드 ID로 매핑된 라이엇 닉 조회"""
    conn = get_conn()
    c = conn.cursor()
    row = c.execute("""
        SELECT discord_id, riot_name, riot_tag, linked_at
        FROM discord_alias_link WHERE discord_id = ?
    """, (discord_id,)).fetchone()
    conn.close()
    if not row:
        return None
    return {
        "discord_id": row[0],
        "riot_name": row[1], "riot_tag": row[2],
        "linked_at": row[3]
    }


def delete_discord_link(discord_id: str) -> bool:
    """수동 매핑 해제"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("DELETE FROM discord_alias_link WHERE discord_id = ?", (discord_id,))
    deleted = c.rowcount > 0
    conn.commit()
    conn.close()
    return deleted


def list_discord_links() -> List[dict]:
    """모든 수동 매핑 목록"""
    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT discord_id, riot_name, riot_tag, linked_at
        FROM discord_alias_link
        ORDER BY linked_at DESC
    """).fetchall()
    conn.close()
    return [
        {"discord_id": r[0], "riot_name": r[1],
         "riot_tag": r[2], "linked_at": r[3]} for r in rows
    ]



def mark_scrim_finalized(session_code: str) -> bool:
    """세션을 'finalized' 상태로 변경 (모집마감 후 자동 취소 안 되도록)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        UPDATE scrim_sessions
        SET status = 'finalized', closed_at = ?
        WHERE session_code = ?
    """, (datetime.now().isoformat(), session_code))
    updated = c.rowcount > 0
    conn.commit()
    conn.close()
    return updated



def remove_extra_participants(session_code: str, keep_first_n: int) -> int:
    """
    모집마감 후 정원 초과 인원을 DB에서 삭제
    가입 순서대로 처음 N명만 남기고 나머지는 파기
    반환: 삭제된 인원 수
    """
    conn = get_conn()
    c = conn.cursor()
    try:
        c.execute("""
            DELETE FROM scrim_participants
            WHERE session_code = ? AND id NOT IN (
                SELECT id FROM scrim_participants
                WHERE session_code = ?
                ORDER BY id ASC
                LIMIT ?
            )
        """, (session_code, session_code, keep_first_n))
        deleted = c.rowcount
        conn.commit()
        return deleted
    finally:
        conn.close()



# ============================================================
# 20/30명 내전 — 여러 세션으로 분리
# ============================================================

def generate_next_session_code(base_code: str) -> Optional[str]:
    """
    260601-01 → 260601-02 (다음 사용 가능한 번호)
    이미 02가 있으면 03, 04... 빈 번호 찾기
    """
    parts = base_code.rsplit("-", 1)
    if len(parts) != 2:
        return base_code + "-2"

    prefix, num_str = parts
    try:
        num = int(num_str)
    except ValueError:
        return base_code + "-2"

    # 다음 번호부터 100개 시도
    conn = get_conn()
    c = conn.cursor()
    try:
        for next_num in range(num + 1, num + 100):
            # 원래 자리수 유지 (01 → 02)
            new_code = f"{prefix}-{next_num:0{len(num_str)}d}"
            existing = c.execute(
                "SELECT 1 FROM scrim_sessions WHERE session_code = ?",
                (new_code,)
            ).fetchone()
            if not existing:
                return new_code
        return None  # 100개 다 사용 중 (정상 상황 아님)
    finally:
        conn.close()


def split_session_for_20_players(original_code: str,
                                 game2_discord_ids: List[str],
                                 created_by: str) -> Optional[str]:
    """
    세션을 두 세션으로 분리 (20명/30명 내전 모두 사용)
    - 원본 세션에서 지정한 참가자들을 새 세션으로 이동
    - 30명 케이스는 이 함수를 두 번 호출하여 3개 세션으로 확장
    반환: 새 세션 코드 (실패 시 None)
    """
    # 1. 원본 세션 정보 + 게임2 참가자 정보 조회
    conn = get_conn()
    c = conn.cursor()

    try:
        # 원본 세션 정보
        orig = c.execute("""
            SELECT max_players, channel_id
            FROM scrim_sessions WHERE session_code = ?
        """, (original_code,)).fetchone()
        if not orig:
            return None

        # 게임2 참가자들의 가입 순서 + 정보 보존
        game2_info = []
        for d_id in game2_discord_ids:
            row = c.execute("""
                SELECT discord_id, discord_name, joined_at, joined_by
                FROM scrim_participants
                WHERE session_code = ? AND discord_id = ?
            """, (original_code, d_id)).fetchone()
            if row:
                game2_info.append({
                    "discord_id": row[0],
                    "discord_name": row[1],
                    "joined_at": row[2],
                    "joined_by": row[3]
                })

        conn.close()
    except Exception as e:
        conn.close()
        print(f"세션 분리 조회 오류: {e}")
        return None

    # 2. 다음 사용 가능한 세션 코드 생성
    new_code = generate_next_session_code(original_code)
    if not new_code:
        return None

    # 3. 새 세션 생성
    success = create_scrim_session(
        session_code=new_code,
        max_players=orig[0],
        created_by=created_by,
        channel_id=orig[1] if orig[1] else 0
    )
    if not success:
        return None

    # 4. 새 세션을 바로 'finalized' 상태로
    mark_scrim_finalized(new_code)

    # 5. 게임2 참가자를 새 세션으로 이동
    conn = get_conn()
    c = conn.cursor()
    try:
        for p in game2_info:
            # 새 세션에 추가
            c.execute("""
                INSERT INTO scrim_participants
                (session_code, discord_id, discord_name, joined_at, joined_by)
                VALUES (?, ?, ?, ?, ?)
            """, (new_code, p["discord_id"], p["discord_name"],
                  p["joined_at"], p["joined_by"]))
            # 원본 세션에서 제거
            c.execute("""
                DELETE FROM scrim_participants
                WHERE session_code = ? AND discord_id = ?
            """, (original_code, p["discord_id"]))

        conn.commit()
        return new_code
    except Exception as e:
        conn.rollback()
        print(f"세션 분리 실행 오류: {e}")
        return None
    finally:
        conn.close()



def merge_aliases(keep_name: str, keep_tag: str,
                  remove_name: str, remove_tag: str) -> dict:
    """
    같은 사람의 두 등록 alias를 하나로 합침.
    - keep: 유지할 본계정 (그대로 살림)
    - remove: 부계정으로 전환되거나 제거되는 쪽

    동작: remove 별칭의 puu_id가 NULL이면 부계정으로 변환,
          이미 puu_id가 연결되어 있다면 본계정 player에 통합
    """
    keep = find_alias(keep_name, keep_tag)
    remove = find_alias(remove_name, remove_tag)

    if not keep:
        return {"success": False, "error": f"`{keep_name}#{keep_tag}` 가 등록되어 있지 않습니다"}
    if not remove:
        return {"success": False, "error": f"`{remove_name}#{remove_tag}` 가 등록되어 있지 않습니다"}
    if keep.get("is_sub") or remove.get("is_sub"):
        return {"success": False, "error": "한쪽이 이미 부계정입니다. !부계정삭제 후 다시 시도하세요."}
    if keep["riot_name"].lower() == remove["riot_name"].lower() and keep["riot_tag"].lower() == remove["riot_tag"].lower():
        return {"success": False, "error": "동일한 닉네임은 병합할 수 없습니다"}

    keep_name, keep_tag = keep["riot_name"], keep["riot_tag"]
    remove_name, remove_tag = remove["riot_name"], remove["riot_tag"]

    conn = get_conn()
    c = conn.cursor()
    try:
        # remove 쪽 puu_id가 있고 keep과 다르면 → 본계정 puu_id로 통합
        merged_player = False
        if remove.get("puu_id") and remove["puu_id"] != keep.get("puu_id"):
            # remove의 player 행을 삭제 (keep의 player가 남음)
            # 또는 remove의 puu_id를 keep의 puu_id로 업데이트
            if keep.get("puu_id"):
                # 양쪽 다 puu_id 있음 — remove의 player 행 삭제
                # 경기 기록(match_players)은 puu_id로 추적되므로 그대로 둠
                c.execute("DELETE FROM players WHERE puu_id = ?", (remove["puu_id"],))
                merged_player = True
            else:
                # keep은 puu_id 없음 — remove의 puu_id를 keep으로 이전
                c.execute("""
                    UPDATE players SET riot_name = ?, riot_tag = ?
                    WHERE puu_id = ?
                """, (keep_name, keep_tag, remove["puu_id"]))
                c.execute("""
                    UPDATE player_aliases SET puu_id = ?
                    WHERE riot_name = ? AND riot_tag = ?
                """, (remove["puu_id"], keep_name, keep_tag))

        # remove를 부계정으로 변환
        c.execute("""
            UPDATE player_aliases
            SET parent_riot_name = ?, parent_riot_tag = ?,
                initial_rating = 0, main_position = '',
                sub_positions = '', sub_mults = '', puu_id = NULL
            WHERE riot_name = ? AND riot_tag = ?
        """, (keep_name, keep_tag, remove_name, remove_tag))

        conn.commit()
        return {
            "success": True,
            "keep": {"riot_name": keep_name, "riot_tag": keep_tag},
            "sub":  {"riot_name": remove_name, "riot_tag": remove_tag},
            "merged_player": merged_player
        }
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        conn.close()


# ===================================================================
# 닉네임 변경 자동 추적 (PUUID 기반)
# ===================================================================

def check_and_update_nickname(puu_id: str, new_name: str, new_tag: str,
                               match_id: str = None) -> dict:
    """
    PUUID 기반 닉네임 변경 감지 + 자동 업데이트
    
    리플레이의 플레이어 정보로 호출하면:
    - 같은 PUUID의 alias가 있고
    - 닉이 다르면
    - player_aliases / discord_alias_link / 부계정 parent 모두 자동 업데이트
    - nickname_history에 변경 기록
    
    반환:
        {changed: True, puu_id, old_name, old_tag, new_name, new_tag, was_main_account}
        {changed: False}
    """
    if not puu_id:
        return {"changed": False}
    
    conn = get_conn()
    c = conn.cursor()
    try:
        # PUUID로 alias 조회
        row = c.execute("""
            SELECT riot_name, riot_tag, parent_riot_name
            FROM player_aliases
            WHERE puu_id = ?
        """, (puu_id,)).fetchone()
        
        if not row:
            return {"changed": False}
        
        old_name, old_tag, parent_name = row[0], row[1], row[2]
        is_sub = parent_name is not None
        
        # 동일하면 변경 없음 (case-insensitive)
        if old_name.lower() == new_name.lower() and old_tag.lower() == new_tag.lower():
            return {"changed": False}
        
        # ===== 변경 감지 — 자동 업데이트 =====
        now = datetime.now().isoformat()
        
        # 1. 자신의 player_aliases 업데이트
        c.execute("""
            UPDATE player_aliases
            SET riot_name = ?, riot_tag = ?
            WHERE puu_id = ?
        """, (new_name, new_tag, puu_id))
        
        # 2. 본계정이면 → 자신을 parent로 가진 부계정들의 parent 정보도 업데이트
        if not is_sub:
            c.execute("""
                UPDATE player_aliases
                SET parent_riot_name = ?, parent_riot_tag = ?
                WHERE parent_riot_name = ? AND parent_riot_tag = ?
            """, (new_name, new_tag, old_name, old_tag))
        
        # 3. discord_alias_link 업데이트 (디스코드 매핑) — 정규화 기반 매칭
        from config import normalize_nick
        old_norm = normalize_nick(old_name)
        link_rows = c.execute("""
            SELECT discord_id, riot_name, riot_tag FROM discord_alias_link
        """).fetchall()
        for d_id, r_name, r_tag in link_rows:
            if normalize_nick(r_name) == old_norm:
                c.execute("""
                    UPDATE discord_alias_link
                    SET riot_name = ?, riot_tag = ?
                    WHERE discord_id = ?
                """, (new_name, new_tag, d_id))
        
        # 4. 히스토리 기록
        c.execute("""
            INSERT INTO nickname_history
            (puu_id, old_riot_name, old_riot_tag, new_riot_name, new_riot_tag,
             detected_at, detected_match)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (puu_id, old_name, old_tag, new_name, new_tag, now, match_id))
        
        conn.commit()
        
        return {
            "changed": True,
            "puu_id": puu_id,
            "old_name": old_name, "old_tag": old_tag,
            "new_name": new_name, "new_tag": new_tag,
            "was_main_account": not is_sub,
            "detected_at": now,
            "match_id": match_id
        }
    except Exception as e:
        conn.rollback()
        return {"changed": False, "error": str(e)}
    finally:
        conn.close()


def get_nickname_history(riot_name: str, riot_tag: str = None) -> Optional[dict]:
    """
    닉네임 변경 이력 조회 — 현재 닉 또는 옛 닉 모두 검색 가능
    
    반환:
        {
            puu_id, current_name, current_tag, is_sub, parent_info,
            history: [{old_name, old_tag, new_name, new_tag, detected_at, match_id}, ...]
        }
        없으면 None
    """
    conn = get_conn()
    c = conn.cursor()
    try:
        # 1) 현재 alias에서 찾기 (case-insensitive)
        if riot_tag:
            row = c.execute("""
                SELECT puu_id, riot_name, riot_tag, parent_riot_name, parent_riot_tag
                FROM player_aliases
                WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
                LIMIT 1
            """, (riot_name, riot_tag)).fetchone()
        else:
            row = c.execute("""
                SELECT puu_id, riot_name, riot_tag, parent_riot_name, parent_riot_tag
                FROM player_aliases
                WHERE LOWER(riot_name) = LOWER(?)
                LIMIT 1
            """, (riot_name,)).fetchone()
        
        if row and row[0]:  # PUUID 있어야 추적 가능
            puu_id = row[0]
            current_name, current_tag = row[1], row[2]
            parent_name, parent_tag = row[3], row[4]
        else:
            # 2) 히스토리에서 찾기 (옛 닉)
            if riot_tag:
                row = c.execute("""
                    SELECT puu_id FROM nickname_history
                    WHERE (LOWER(old_riot_name) = LOWER(?) AND LOWER(old_riot_tag) = LOWER(?))
                       OR (LOWER(new_riot_name) = LOWER(?) AND LOWER(new_riot_tag) = LOWER(?))
                    ORDER BY id DESC LIMIT 1
                """, (riot_name, riot_tag, riot_name, riot_tag)).fetchone()
            else:
                row = c.execute("""
                    SELECT puu_id FROM nickname_history
                    WHERE LOWER(old_riot_name) = LOWER(?) OR LOWER(new_riot_name) = LOWER(?)
                    ORDER BY id DESC LIMIT 1
                """, (riot_name, riot_name)).fetchone()
            
            if not row:
                return None
            
            puu_id = row[0]
            # 현재 정보 다시 조회
            cur = c.execute("""
                SELECT riot_name, riot_tag, parent_riot_name, parent_riot_tag
                FROM player_aliases WHERE puu_id = ?
            """, (puu_id,)).fetchone()
            if not cur:
                return None
            current_name, current_tag = cur[0], cur[1]
            parent_name, parent_tag = cur[2], cur[3]
        
        # 히스토리
        history = c.execute("""
            SELECT old_riot_name, old_riot_tag, new_riot_name, new_riot_tag,
                   detected_at, detected_match
            FROM nickname_history
            WHERE puu_id = ?
            ORDER BY detected_at ASC
        """, (puu_id,)).fetchall()
        
        # 경기 수
        match_count = c.execute("""
            SELECT COUNT(*) FROM match_players WHERE puu_id = ?
        """, (puu_id,)).fetchone()[0]
        
        return {
            "puu_id": puu_id,
            "current_name": current_name,
            "current_tag": current_tag,
            "is_sub": parent_name is not None,
            "parent_name": parent_name,
            "parent_tag": parent_tag,
            "match_count": match_count,
            "history": [
                {
                    "old_name": h[0], "old_tag": h[1],
                    "new_name": h[2], "new_tag": h[3],
                    "detected_at": h[4], "match_id": h[5]
                } for h in history
            ]
        }
    finally:
        conn.close()


# ===================================================================
# 시즌 초기화 (시즌 2 — 새 점수 시스템 적용)
# ===================================================================

def reset_season(season_name: str = "season1_backup") -> dict:
    """
    시즌 초기화 — 모든 점수를 0으로, 전적 백업

    처리:
    1. 기존 players 테이블 데이터를 백업 테이블로 복사
    2. 기존 rating_history도 백업
    3. players의 rating/wins/losses/streak을 초기화
    4. player_aliases의 initial_rating도 0으로
    5. 매치 기록은 그대로 (재계산 가능)

    반환: {"backed_up": N, "reset_players": N, "reset_aliases": N}
    """
    conn = get_conn()
    c = conn.cursor()
    try:
        # 1. 백업 테이블 생성
        backup_players = f"players_{season_name}"
        backup_aliases = f"aliases_{season_name}"
        backup_history = f"rating_history_{season_name}"

        c.execute(f"DROP TABLE IF EXISTS {backup_players}")
        c.execute(f"DROP TABLE IF EXISTS {backup_aliases}")
        c.execute(f"DROP TABLE IF EXISTS {backup_history}")

        c.execute(f"CREATE TABLE {backup_players} AS SELECT * FROM players")
        c.execute(f"CREATE TABLE {backup_aliases} AS SELECT * FROM player_aliases")
        c.execute(f"CREATE TABLE {backup_history} AS SELECT * FROM rating_history")

        backed_up = c.execute(f"SELECT COUNT(*) FROM {backup_players}").fetchone()[0]

        # 2. players 초기화 (puu_id, riot_name, riot_tag, main_position은 유지)
        c.execute("""
            UPDATE players SET
                rating = 0,
                wins = 0,
                losses = 0,
                current_streak = 0,
                updated_at = ?
        """, (datetime.now().isoformat(),))
        reset_players = c.execute("SELECT COUNT(*) FROM players").fetchone()[0]

        # 3. aliases 초기화 (등록 정보 유지, initial_rating만 0)
        c.execute("UPDATE player_aliases SET initial_rating = 0")
        reset_aliases = c.execute("SELECT COUNT(*) FROM player_aliases").fetchone()[0]

        # 4. rating_history는 백업했으니 새로 시작 (선택)
        # 기존 데이터 보존을 위해 history는 비우지 않음. 필요시 봇에서 시즌별 필터.

        conn.commit()
        return {
            "success": True,
            "backed_up": backed_up,
            "reset_players": reset_players,
            "reset_aliases": reset_aliases,
            "backup_players_table": backup_players,
        }
    except Exception as e:
        conn.rollback()
        return {"success": False, "error": str(e)}
    finally:
        conn.close()


# ===================================================================
# 수정 이력 추적 (alias_update_log)
# ===================================================================

def log_alias_update(riot_name: str, riot_tag: str, field: str,
                     old_value, new_value,
                     updated_by_id: str, updated_by_name: str) -> bool:
    """
    !수정 변경사항을 기록 (값이 실제로 바뀐 경우만)
    """
    if str(old_value) == str(new_value):
        return False  # 동일 값은 기록 안 함

    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT INTO alias_update_log
        (riot_name, riot_tag, field, old_value, new_value,
         updated_by_id, updated_by_name, updated_at)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?)
    """, (riot_name, riot_tag, field,
          str(old_value), str(new_value),
          updated_by_id, updated_by_name, datetime.now().isoformat()))
    conn.commit()
    conn.close()
    return True


def get_alias_update_history(riot_name: str, limit: int = 30) -> List[dict]:
    """특정 alias의 수정 이력 (최신순)"""
    from config import normalize_nick
    target_norm = normalize_nick(riot_name)

    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT riot_name, riot_tag, field, old_value, new_value,
               updated_by_id, updated_by_name, updated_at
        FROM alias_update_log
        ORDER BY updated_at DESC
    """).fetchall()
    conn.close()

    # 정규화로 매칭
    result = []
    for r in rows:
        if normalize_nick(r[0]) == target_norm:
            result.append({
                "riot_name": r[0], "riot_tag": r[1],
                "field": r[2], "old_value": r[3], "new_value": r[4],
                "updated_by_id": r[5], "updated_by_name": r[6],
                "updated_at": r[7],
            })
        if len(result) >= limit:
            break
    return result


def get_recent_update_logs(days: int = 7, limit: int = 100) -> List[dict]:
    """최근 N일간 모든 수정 로그 (최신순)"""
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days)).isoformat()

    conn = get_conn()
    c = conn.cursor()
    rows = c.execute("""
        SELECT riot_name, riot_tag, field, old_value, new_value,
               updated_by_id, updated_by_name, updated_at
        FROM alias_update_log
        WHERE updated_at >= ?
        ORDER BY updated_at DESC
        LIMIT ?
    """, (cutoff, limit)).fetchall()
    conn.close()

    return [
        {
            "riot_name": r[0], "riot_tag": r[1],
            "field": r[2], "old_value": r[3], "new_value": r[4],
            "updated_by_id": r[5], "updated_by_name": r[6],
            "updated_at": r[7],
        } for r in rows
    ]


# ===================================================================
# 글로벌 밴 관리
# ===================================================================

def get_global_bans(date_str: str) -> Optional[dict]:
    """특정 날짜의 글로벌 밴 조회 (없으면 None)"""
    conn = get_conn()
    c = conn.cursor()
    row = c.execute("""
        SELECT date, mode, champions, source_match_id, set_by_id, set_by_name, set_at
        FROM global_bans WHERE date = ?
    """, (date_str,)).fetchone()
    conn.close()
    if not row:
        return None
    return {
        "date": row[0], "mode": row[1],
        "champions": json.loads(row[2]) if row[2] else [],
        "source_match_id": row[3], "set_by_id": row[4],
        "set_by_name": row[5], "set_at": row[6],
    }


def set_global_bans(date_str: str, mode: str, champions: list,
                    source_match_id: str = None,
                    set_by_id: str = None, set_by_name: str = None) -> bool:
    """글로벌 밴 저장/덮어쓰기"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("""
        INSERT OR REPLACE INTO global_bans
        (date, mode, champions, source_match_id, set_by_id, set_by_name, set_at)
        VALUES (?, ?, ?, ?, ?, ?, ?)
    """, (date_str, mode, json.dumps(champions, ensure_ascii=False),
          source_match_id, set_by_id, set_by_name, datetime.now().isoformat()))
    conn.commit()
    conn.close()
    return True


def get_last_match_champions(days_lookback: int = 7) -> Optional[dict]:
    """
    최근 N일 안의 마지막 매치를 찾아서 챔피언 10개 추출
    반환: {"match_id": ..., "played_at": ..., "champions": [...]} 또는 None
    """
    from datetime import timedelta
    cutoff = (datetime.now() - timedelta(days=days_lookback)).isoformat()

    conn = get_conn()
    c = conn.cursor()
    # 최근 매치 하나
    match = c.execute("""
        SELECT match_id, played_at
        FROM matches
        WHERE played_at >= ? AND played_at < ?
        ORDER BY played_at DESC
        LIMIT 1
    """, (cutoff, datetime.now().isoformat())).fetchone()

    if not match:
        conn.close()
        return None

    match_id, played_at = match
    # 그 매치의 챔피언 10개
    rows = c.execute("""
        SELECT champion FROM match_players
        WHERE match_id = ? AND champion IS NOT NULL AND champion != ''
    """, (match_id,)).fetchall()
    conn.close()

    champs = [r[0] for r in rows if r[0]]
    if not champs:
        return None

    return {
        "match_id": match_id,
        "played_at": played_at,
        "champions": champs,
    }


# ===================================================================
# 현재 활성 글로벌밴 (단일 상태 — 날짜 무관, 수동 변경까지 유지)
# ===================================================================
_CURRENT_BAN_KEY = "__current__"


def get_current_global_bans() -> Optional[dict]:
    """현재 활성화된 글로벌밴 (수동으로 변경/삭제 전까지 유지)"""
    return get_global_bans(_CURRENT_BAN_KEY)


def set_current_global_bans(mode: str, champions: list,
                             source_match_id: str = None,
                             set_by_id: str = None,
                             set_by_name: str = None) -> bool:
    """현재 글로벌밴 저장/덮어쓰기 (기존 것 있으면 교체)"""
    return set_global_bans(_CURRENT_BAN_KEY, mode, champions,
                            source_match_id, set_by_id, set_by_name)


def clear_current_global_bans() -> bool:
    """현재 글로벌밴 완전 삭제 (없음 상태)"""
    conn = get_conn()
    c = conn.cursor()
    c.execute("DELETE FROM global_bans WHERE date = ?", (_CURRENT_BAN_KEY,))
    conn.commit()
    conn.close()
    return True
