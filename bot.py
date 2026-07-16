"""
bot.py — Discord 봇 메인

기능:
- A) 리플레이 자동 분석 & DB 저장
- B) 등록된 시작점수 + 포지션 기반 레이팅 산정
- C) 10명 자동 팀 구성
- 업로드 누락 감지 (내전시작 마킹 후 N시간 내 업로드 없으면 알림)
"""

import os
import asyncio
import sqlite3
from datetime import datetime, timedelta
from typing import Optional

import discord
from champion_kr import to_korean as champ_kr
import time
from discord.ext import commands, tasks

from config import (
    DISCORD_TOKEN, RESULT_CHANNEL_ID,
    UPLOAD_REMINDER_HOURS, DEFAULT_RATING,
    SCRIM_SESSION_TIMEOUT_MIN, MAX_SUB_POSITIONS,
    POSITION_EMOJI, POSITION_KR, VALID_POSITIONS,
    normalize_position, get_tier_info, tier_to_rating_range
)
import db
import mileage_util
from rating import calculate_rating_change
from team_balance import auto_balance, get_player_positions, split_20_to_two_balanced_games, split_by_rating_tier
from rofl_handler import (
    is_parser_available, parse_rofl_file, extract_match_info,
    download_attachment, cleanup_temp_file, normalize_riot_position
)
from nickname_matcher import match_discord_users_to_players, find_best_match


intents = discord.Intents.default()
intents.message_content = True
bot = commands.Bot(command_prefix="!", intents=intents)


# ============================================================
# 권한 체크 — 3단계 권한 시스템
# 관리자 > 운영진 > 내전 스태프 > 모두
# 상위 권한자는 하위 권한 명령어도 자동 통과
# ============================================================

ROLE_MANAGER = "운영진"
ROLE_STAFF   = "내전 스태프"


def _has_role(ctx, role_name: str) -> bool:
    return any(r.name == role_name for r in ctx.author.roles)


def _check_admin(ctx) -> bool:
    return ctx.author.guild_permissions.administrator


def _check_manager(ctx) -> bool:
    return _check_admin(ctx) or _has_role(ctx, ROLE_MANAGER)


def _check_staff(ctx) -> bool:
    return _check_manager(ctx) or _has_role(ctx, ROLE_STAFF)


def admin_only():
    """관리자만 사용 가능"""
    async def predicate(ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if _check_admin(ctx):
            return True
        raise commands.CheckFailure("🔱 이 명령어는 **관리자**만 사용할 수 있습니다.")
    return commands.check(predicate)


def manager_only():
    """관리자 또는 운영진만 사용 가능"""
    async def predicate(ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if _check_manager(ctx):
            return True
        raise commands.CheckFailure(
            f"👑 이 명령어는 **관리자** 또는 **`{ROLE_MANAGER}`** 역할만 사용할 수 있습니다."
        )
    return commands.check(predicate)


def staff_only():
    """관리자 / 운영진 / 내전 스태프 사용 가능"""
    async def predicate(ctx):
        if not ctx.guild:
            raise commands.NoPrivateMessage()
        if _check_staff(ctx):
            return True
        raise commands.CheckFailure(
            f"🎮 이 명령어는 **관리자**, **`{ROLE_MANAGER}`**, **`{ROLE_STAFF}`** 역할만 사용할 수 있습니다."
        )
    return commands.check(predicate)


# ============================================================
# 이벤트 핸들러
# ============================================================

@bot.event
async def on_ready():
    print(f"✅ 봇 로그인 완료: {bot.user}")
    db.init_db()
    print("✅ DB 초기화 완료")

    if is_parser_available():
        print("✅ 리플레이 파서(rofl_parser.exe) 발견")
    else:
        print("⚠️  리플레이 파서 없음 — .rofl 파일 자동 분석 불가")

    upload_reminder_loop.start()
    scrim_expiry_loop.start()


@bot.event
async def on_message(message: discord.Message):
    if message.author.bot:
        return

    # .rofl 파일 우선 처리
    rofl_attachments = [
        att for att in message.attachments
        if att.filename.lower().endswith(".rofl")
    ]
    if rofl_attachments:
        await handle_rofl_upload(message, rofl_attachments)

    # 여러 줄 명령어 감지
    lines = [line.strip() for line in message.content.split("\n")]
    command_lines = [line for line in lines if line.startswith(bot.command_prefix)]

    if len(command_lines) <= 1:
        # 한 줄 — 기본 처리
        await bot.process_commands(message)
        return

    # 여러 줄 — 각 줄을 순차 처리
    original_content = message.content
    success_count = 0
    fail_count = 0

    for idx, line in enumerate(command_lines, 1):
        message.content = line
        try:
            await bot.process_commands(message)
            success_count += 1
        except Exception as e:
            fail_count += 1
            print(f"[일괄 명령 {idx}/{len(command_lines)}] 오류: {e}")

    message.content = original_content

    # 처리 완료 요약
    try:
        await message.channel.send(
            f"📦 **일괄 명령어 처리 완료** — 총 {len(command_lines)}개 실행"
        )
    except Exception:
        pass


# ============================================================
# 리플레이 업로드 처리
# ============================================================

async def handle_rofl_upload(message: discord.Message, attachments: list):
    if not is_parser_available():
        await message.reply(
            "⚠️ 리플레이 파서가 설치되어 있지 않습니다.\n"
            "`rofl_parser.exe` 파일을 봇 폴더에 두고 다시 시도해주세요."
        )
        return

    for att in attachments:
        msg = await message.reply(f"📼 `{att.filename}` 분석 중...")

        file_path = None
        try:
            file_path = await download_attachment(att)
            if not file_path:
                await msg.edit(content=f"❌ `{att.filename}` 다운로드 실패")
                continue

            raw_data = await parse_rofl_file(file_path)
            if not raw_data:
                await msg.edit(content=f"❌ `{att.filename}` 파싱 실패 (콘솔 로그 확인)")
                continue

            match_info = extract_match_info(raw_data)
            if not match_info or not match_info.get("players"):
                await msg.edit(content=f"❌ `{att.filename}` 게임 정보 추출 실패")
                continue

            # 중복 업로드 체크
            if match_info["match_id"] and db.is_match_uploaded(match_info["match_id"]):
                await msg.edit(content=f"⚠️ 이미 처리된 경기입니다 (match_id: `{match_info['match_id']}`)")
                continue

            # ============== 닉네임 변경 자동 감지 (검증 전!) ==============
            # PUUID 기반으로 player_aliases + discord_alias_link 자동 업데이트
            # → 검증 시 새 닉으로 매칭되어 닉 변경자도 정상 처리됨
            nickname_changes = []
            for p in match_info["players"]:
                pid = p.get("puuid") or p.get("puu_id")
                if not pid:
                    continue
                change = db.check_and_update_nickname(
                    pid, p["riot_name"], p["riot_tag"],
                    match_id=match_info["match_id"]
                )
                if change.get("changed"):
                    nickname_changes.append(change)

            # 닉 변경 감지 시 채널에 알림
            if nickname_changes:
                print(f"📢 닉네임 변경 감지: {len(nickname_changes)}건")
                embed = build_nickname_change_embed(nickname_changes)
                await message.channel.send(embed=embed)

            # ============== 세션 참가자 매칭 검증 ==============
            pending_session = PENDING_REPLAY_LINKS.get(message.channel.id)
            is_force_mode = message.channel.id in FORCE_REPLAY_LINKS
            guest_puuids = set()  # 게스트 자리의 puuid (레이팅 반영 제외)

            if pending_session:
                # 세션 참가자 ↔ 리플레이 참가자 검증
                # (강제 모드라도 게스트 자리 식별을 위해 호출)
                validation = validate_replay_against_session(
                    pending_session, match_info["players"]
                )

                # 검증 실패 처리 (강제 모드 아닐 때만)
                if not validation["passed"] and not is_force_mode:
                    embed = build_validation_failure_embed(
                        pending_session, validation, match_info
                    )
                    await msg.edit(content=None, embed=embed)
                    print(f"⚠️ 매칭 검증 실패: {pending_session}")
                    continue

                # 게스트 자리의 puuid 수집 → process_match에서 제외 처리
                for gp in validation.get("guest_slots", []):
                    pid = gp.get("puuid") or gp.get("puu_id")
                    if pid:
                        guest_puuids.add(pid)

                if guest_puuids:
                    print(f"🎫 게스트 자리 {len(guest_puuids)}명 — 레이팅 반영 제외")

            # 검증 통과 또는 강제 모드 → 레이팅 처리
            results = await process_match(
                match_info,
                uploaded_by=str(message.author.id),
                exclude_puuids=guest_puuids
            )
            if not results:
                await msg.edit(content=f"⚠️ `{att.filename}` 처리할 플레이어가 없습니다")
                continue

            db.mark_match_uploaded()

            # 세션 연결
            pending_session = PENDING_REPLAY_LINKS.pop(message.channel.id, None)
            FORCE_REPLAY_LINKS.discard(message.channel.id)
            session_link_note = ""
            if pending_session:
                linked = db.link_replay_to_session(pending_session, match_info["match_id"])
                if linked:
                    session_link_note = f"\n🔗 **`{pending_session}` 세션에 연결되었습니다."
                    if is_force_mode:
                        session_link_note += " ⚠️ (강제 등록 모드)"
                    session_link_note += "**"

            embed = build_match_result_embed(match_info, results, guest_puuids=guest_puuids)
            if session_link_note:
                embed.description = (embed.description or "") + session_link_note
            await msg.edit(content=None, embed=embed)
            print(f"✅ 리플레이 처리 완료: {att.filename} ({len(results)}명)")

        except Exception as e:
            await msg.edit(content=f"❌ 처리 중 오류: {str(e)[:200]}")
            import traceback
            traceback.print_exc()
        finally:
            if file_path:
                cleanup_temp_file(file_path)


async def process_match(match_info: dict, uploaded_by: str, exclude_puuids: set = None) -> list:
    """
    경기 정보를 받아 10명의 레이팅을 업데이트하고 DB에 저장

    exclude_puuids: 게스트 자리의 puu_id 집합 (해당 puuid는 레이팅 반영 + DB 저장 X)
                    팀 평균 계산에는 게스트의 등록된 레이팅이 사용됨
    """
    exclude_puuids = exclude_puuids or set()

    # 경기 저장
    db.save_match(
        match_id=match_info["match_id"],
        game_version=match_info["game_version"],
        game_length_ms=match_info["game_length_ms"],
        winning_team=match_info["winning_team"] or "",
        played_at=datetime.now().isoformat(),
        uploaded_by=uploaded_by
    )

    # 양 팀 평균 레이팅 계산 (게스트 자리는 게스트의 등록 레이팅 사용)
    from config import GUEST_TAG, is_guest_name
    team_players = {"100": [], "200": []}
    team_guests = {"100": [], "200": []}  # 게스트 자리의 외부인원 (등록 레이팅 참조용)

    for p in match_info["players"]:
        if not p["puuid"]:
            continue

        if p["puuid"] in exclude_puuids:
            # 게스트 자리 — 해당 외부인원은 player DB에 등록 안 함
            # 대신 같은 팀에 어떤 게스트가 배정되었는지 찾아서 그 레이팅을 평균에 사용
            team_guests[p["team"]].append(p)
            continue

        player_info = db.get_or_create_player(p["puuid"], p["riot_name"], p["riot_tag"])
        team_players[p["team"]].append((p, player_info))

    # 게스트 자리의 평균 레이팅 (등록된 게스트 레이팅의 평균 사용)
    # 단순화: 그냥 게스트들의 평균 점수를 가져옴 (DEFAULT_RATING 같은 기본값으로 대체)
    guest_avg_ratings = {}
    for team, guest_list in team_guests.items():
        if guest_list:
            # 게스트 자리에는 어느 게스트(등록된)가 갔는지 알기 어려움
            # 단순화: 평균 1300 (적당한 중간값) 사용
            # 더 정확히 하려면 selected_teams DB에서 게스트 정보 조회 필요
            guest_avg_ratings[team] = [DEFAULT_RATING + 300] * len(guest_list)

    team_avg = {}
    for t, members in team_players.items():
        ratings = [pi["rating"] for _, pi in members]
        ratings.extend(guest_avg_ratings.get(t, []))
        team_avg[t] = sum(ratings) / len(ratings) if ratings else DEFAULT_RATING

    results = []
    for team, members in team_players.items():
        opponent = "200" if team == "100" else "100"
        for raw_p, player_info in members:
            played_pos = normalize_riot_position(raw_p["position"])
            rating_result = calculate_rating_change(
                current_rating=player_info["rating"],
                team_avg=team_avg[team],
                opponent_avg=team_avg[opponent],
                won=raw_p["won"],
                played_position=played_pos,
                main_position=player_info["main_position"] or "",
                sub_positions=player_info["sub_positions"],
                kda=raw_p["kda"],
                damage_share=raw_p["damage_share"],
                current_streak=player_info["current_streak"],
                sub_mults=player_info.get("sub_mults", [])
            )

            # DB 업데이트
            db.update_player_after_match(
                player_info["puu_id"],
                rating_result["new_rating"],
                raw_p["won"],
                rating_result["new_streak"]
            )

            # 경기별 기록 저장
            db.save_match_player(match_info["match_id"], {
                "puu_id":   player_info["puu_id"],
                "team":     team,
                "position": played_pos,
                "champion": raw_p["champion"],
                "kills":    raw_p["kills"],
                "deaths":   raw_p["deaths"],
                "assists":  raw_p["assists"],
                "kda":      raw_p["kda"],
                "damage_to_champions": raw_p["damage_to_champions"],
                "damage_taken":         raw_p["damage_taken"],
                "gold_earned":          raw_p["gold_earned"],
                "vision_score":         raw_p["vision_score"],
                "won":      raw_p["won"],
                "rating_before":  player_info["rating"],
                "rating_after":   rating_result["new_rating"],
                "rating_change":  rating_result["total_change"],
                "is_main_position": rating_result["is_main"],
                "contribution_score": rating_result["contribution"]
            })

            db.save_rating_history(
                player_info["puu_id"], match_info["match_id"],
                player_info["rating"], rating_result["new_rating"],
                f"{'승' if raw_p['won'] else '패'} | {champ_kr(raw_p['champion'])} | "
                f"KDA {raw_p['kda']:.2f} | {rating_result['position_type']}"
            )

            results.append({
                "riot_name": raw_p["riot_name"],
                "riot_tag":  raw_p["riot_tag"],
                "team":      team,
                "position":  played_pos,
                "champion":  raw_p["champion"],
                "kills":     raw_p["kills"],
                "deaths":    raw_p["deaths"],
                "assists":   raw_p["assists"],
                "kda":       raw_p["kda"],
                "won":       raw_p["won"],
                "old_rating": player_info["rating"],
                "new_rating": rating_result["new_rating"],
                "change":     rating_result["total_change"],
                "position_type": rating_result["position_type"],
                "contribution":  rating_result["contribution"],
                "streak_note":   rating_result["streak_note"],
            })

    # ============================================================
    # 마일리지 자동 지급 (웹 연동)
    # - 참여 +50 MP (전원)
    # - 승리 +20 MP 추가 (승자만)
    # - MVP +30 MP 추가 (contribution 최고)
    # ============================================================
    try:
        # results에서 마일리지 지급용 데이터 추출
        mileage_data = []
        for r in results:
            # puu_id 조회
            player_info_row = db.get_player_by_riot_name(r["riot_name"], r["riot_tag"])
            if not player_info_row:
                continue
            mileage_data.append({
                "puu_id": player_info_row["puu_id"],
                "won": r["won"],
                "contribution_score": r["contribution"],
            })

        if mileage_data:
            award_result = mileage_util.award_match_mileage(
                match_info["match_id"],
                mileage_data
            )
            awarded_count = len(award_result.get("awarded", []))
            if awarded_count > 0:
                print(f"[MILEAGE] 매치 {match_info['match_id']}: {awarded_count}명에게 지급")
    except Exception as e:
        print(f"[MILEAGE] 지급 실패: {e}")
        import traceback
        traceback.print_exc()
    return results


def build_match_result_embed(match_info: dict, results: list,
                              guest_puuids: set = None) -> discord.Embed:
    guest_puuids = guest_puuids or set()
    winning = match_info.get("winning_team") or "100"
    is_blue = winning == "100"

    embed = discord.Embed(
        title=f"📼 내전 결과 ({'🔵 블루팀' if is_blue else '🔴 레드팀'} 승리)",
        description=f"패치: {match_info.get('game_version', '')[:8]} | 경기 시간: {match_info.get('game_length_ms', 0) // 60000}분",
        color=0x5599FF if is_blue else 0xCC5555,
        timestamp=datetime.now()
    )

    blue = [r for r in results if r["team"] == "100"]
    red  = [r for r in results if r["team"] == "200"]

    # 게스트 자리 (match_info에서 추출, results에는 없음)
    blue_guests = [p for p in match_info["players"]
                   if p["team"] == "100" and p.get("puuid") in guest_puuids]
    red_guests  = [p for p in match_info["players"]
                   if p["team"] == "200" and p.get("puuid") in guest_puuids]

    for team_name, members, team_guests in [
        ("🔵 블루팀", blue, blue_guests),
        ("🔴 레드팀", red, red_guests),
    ]:
        if not members and not team_guests:
            continue
        lines = []
        for r in members:
            arrow = "🔺" if r["change"] > 0 else "🔻"
            pos_emoji = POSITION_EMOJI.get(r["position"], "❓")
            streak = f" [{r['streak_note']}]" if r["streak_note"] else ""
            lines.append(
                f"{pos_emoji} **{r['riot_name']}** ({champ_kr(r['champion'])}) "
                f"{r['kills']}/{r['deaths']}/{r['assists']} "
                f"| {r['old_rating']:.0f}→{r['new_rating']:.0f} {arrow}{abs(r['change']):.1f}"
                f"{streak}"
            )
        # 게스트 자리는 회색조로 별도 표시 (레이팅 변동 없음)
        for g in team_guests:
            pos_emoji = POSITION_EMOJI.get(normalize_riot_position(g.get("position", "")), "❓")
            lines.append(
                f"{pos_emoji} 🎫 _{g.get('riot_name', '?')}#{g.get('riot_tag', '?')}_ "
                f"({champ_kr(g.get('champion', ''))}) "
                f"{g.get('kills', 0)}/{g.get('deaths', 0)}/{g.get('assists', 0)} "
                f"| 게스트 자리 (레이팅 반영 X)"
            )
        embed.add_field(name=team_name, value="\n".join(lines), inline=False)

    embed.set_footer(text="리플레이 파일 자동 분석")
    return embed


# ============================================================
# 명령어 — 등록/수정/삭제
# ============================================================

def parse_riot_id(text: str) -> tuple:
    """
    '개프리#CODE' → ('개프리', 'CODE')
    '개프리'      → ('개프리', '')  (태그 생략)
    """
    text = text.strip()
    if "#" in text:
        name, tag = text.split("#", 1)
        return name.strip(), tag.strip()
    return text, ""


def parse_two_riot_ids(text: str) -> tuple:
    """
    공백이 있는 닉네임도 정확히 분리.
    '최강#Code 최 강#Code'  → ('최강#Code', '최 강#Code')
    'Whether#KR1 Whether#CODE' → ('Whether#KR1', 'Whether#CODE')
    'AB#CD EF#GH'          → ('AB#CD', 'EF#GH')

    원리: 라이엇 태그에는 공백이 없다는 사실 활용.
      # 두 번 등장 → 가운데 'tag1 name2' 구간 → 첫 공백 기준 분리
    반환: (id1, id2) 또는 (None, None) 실패 시
    """
    text = text.strip()
    if text.count("#") != 2:
        return None, None
    parts = text.split("#")  # ["name1", "tag1 name2", "tag2"]
    if len(parts) != 3:
        return None, None

    middle = parts[1]
    first_space = middle.find(" ")
    if first_space == -1:
        return None, None

    name1 = parts[0].strip()
    tag1  = middle[:first_space].strip()
    name2 = middle[first_space:].strip()
    tag2  = parts[2].strip()

    if not name1 or not tag1 or not name2 or not tag2:
        return None, None

    return f"{name1}#{tag1}", f"{name2}#{tag2}"


def find_player_flexible(name: str, tag: str = ""):
    """
    태그가 있으면 정확 매칭, 없으면 닉네임 부분 검색

    반환:
      - (alias_dict, None)         : 정확 1명 찾음
      - (None, candidates_list)    : 여러 명 후보 있음 (모호함)
      - (None, [])                 : 못 찾음
    """
    if tag:
        # 태그 있으면 정확 매칭
        result = db.find_alias(name, tag)
        if result:
            return result, None
        return None, []

    # 태그 없으면 닉네임 부분 검색
    all_aliases = db.list_all_aliases()
    candidates = [
        a for a in all_aliases
        if name.lower() in a["riot_name"].lower()
    ]

    if len(candidates) == 1:
        # 1명만 매칭 — 정확히 찾음
        return candidates[0], None
    elif len(candidates) == 0:
        return None, []
    else:
        # 여러 명 — 사용자에게 선택 요구
        return None, candidates


def parse_sub_positions(text: str, main_position: str):
    """
    서브포지션 파싱 — '번호 포지션 [배율%] 번호 포지션 [배율%] ...' 형식

    배율은 선택사항 (생략 시 슬롯 기본 배율 사용):
      서브1=90%, 서브2=80%, 서브3=70%, 서브4=60%

    예시:
      "1 미드 3 탑"             → 서브1=미드(기본 90%), 서브3=탑(기본 70%)
      "1 미드 95% 3 탑 75%"    → 서브1=미드(95%), 서브3=탑(75%)
      "1 미드 95% 3 탑"         → 서브1=미드(95%), 서브3=탑(기본 70%)
      "1 서폿 2 탑 3 4 미드"   → 서브1=서폿, 서브2=탑, 서브3=빈칸, 서브4=미드
      ""                         → 빈 리스트

    반환: (slots_list, mults_list, error_msg)
      slots_list: ["미드", "", "탑", ""]
      mults_list: [0.95, None, 0.75, None]  (None = 기본 배율 사용)
    """
    if not text or not text.strip():
        return [], [None] * MAX_SUB_POSITIONS, None

    slots = [""] * MAX_SUB_POSITIONS
    custom_mults = [None] * MAX_SUB_POSITIONS  # None = 기본 배율
    used_positions = {main_position} if main_position else set()

    tokens = text.split()

    i = 0
    while i < len(tokens):
        slot_str = tokens[i]

        # 1) 슬롯 번호 확인
        try:
            slot_num = int(slot_str)
        except ValueError:
            return None, None, (
                f"❌ 슬롯 번호가 숫자가 아닙니다: `{slot_str}`\n"
                "올바른 형식: `1 미드 [95%] 3 탑 [70%]`"
            )

        if slot_num < 1 or slot_num > MAX_SUB_POSITIONS:
            return None, None, (
                f"❌ 슬롯 번호는 1~{MAX_SUB_POSITIONS} 사이여야 합니다: `{slot_num}`"
            )

        # 2) 다음 토큰 확인
        next_token = tokens[i + 1] if i + 1 < len(tokens) else None

        # 다음 토큰이 없거나 다시 숫자면 → 이 슬롯은 비움
        if next_token is None or next_token.isdigit():
            i += 1
            continue

        # 3) 포지션 정규화
        normalized = normalize_position(next_token.strip())
        if not normalized:
            return None, None, (
                f"❌ 잘못된 포지션: `{next_token}` "
                "(사용 가능: 탑/정글/미드/원딜/서폿)"
            )

        if normalized in used_positions:
            return None, None, f"❌ 이미 등록된 포지션입니다: `{next_token}`"

        if slots[slot_num - 1]:
            return None, None, f"❌ 서브{slot_num} 슬롯이 중복 지정되었습니다"

        slots[slot_num - 1] = normalized
        used_positions.add(normalized)

        # 4) 배율 토큰 확인 (선택사항)
        #    '95%' / '95' / '85.5' 모두 가능
        #    단, 1~4 정수는 다음 슬롯 번호로 해석 (배율 1~4%는 의미 없으므로 사용 불가)
        mult_consumed = False
        if i + 2 < len(tokens):
            mult_token = tokens[i + 2]
            mult_val = None

            # % 기호로 끝나면 무조건 배율
            if mult_token.endswith("%"):
                mult_str = mult_token.rstrip("%")
                try:
                    mult_val = float(mult_str)
                except ValueError:
                    return None, None, f"❌ 잘못된 배율: `{mult_token}`"
            # % 없는 숫자 — 5 이상 또는 소수점 있으면 배율로 인식
            else:
                try:
                    parsed = float(mult_token)
                    if parsed >= 5 or "." in mult_token:
                        mult_val = parsed
                except ValueError:
                    pass

            if mult_val is not None:
                if mult_val < 1 or mult_val > 200:
                    return None, None, (
                        f"❌ 배율은 1~200 사이여야 합니다: `{mult_token}`"
                    )
                custom_mults[slot_num - 1] = mult_val / 100.0
                mult_consumed = True

        i += 3 if mult_consumed else 2

    return slots, custom_mults, None


@bot.command(name="등록")
@manager_only()
async def cmd_register(ctx, *, args: str = ""):
    """
    !등록 개프리#CODE 1300 원딜 미드/탑
    !등록 Code Agent#kr1 1200 원딜 탑
    (닉네임에 공백이 있어도 OK — 첫 # 이후 첫 띄어쓰기를 기준으로 자름)
    """
    args = args.strip()
    if not args:
        await ctx.send(
            "❌ 사용법: `!등록 닉#태그 점수 메인포지션 [서브1/서브2/서브3]`\n"
            "예: `!등록 개프리#CODE 1300 원딜 미드/탑`\n"
            "**게스트 등록**: `!등록 게스트/포지션/티어`\n"
            "예: `!등록 게스트/미드/플래`"
        )
        return

    # ===== 게스트 등록 분기 =====
    if args.startswith("게스트/"):
        await _register_guest(ctx, args)
        return

    # 닉#태그를 먼저 파싱 (공백이 닉네임에 있을 수 있음)
    if "#" not in args:
        await ctx.send(
            "❌ 등록 시에는 `닉네임#태그` 형식이 필요합니다.\n"
            "  • 리플레이 자동 매칭을 위해 태그가 필수예요\n"
            "  • 라이엇 게임에서 본인 프로필 확인 후 입력해주세요\n"
            "예: `!등록 개프리#CODE 1300 원딜 1=미드`"
        )
        return

    # # 뒤의 첫 공백을 기준으로 [닉#태그] / [나머지] 분리
    hash_pos = args.find("#")
    space_after_hash = args.find(" ", hash_pos)
    if space_after_hash == -1:
        await ctx.send(
            "❌ 점수와 포지션 정보가 빠졌어요.\n"
            "예: `!등록 개프리#CODE 1300 원딜 미드/탑`"
        )
        return

    riot_id = args[:space_after_hash].strip()
    rest_parts = args[space_after_hash:].strip().split()

    if len(rest_parts) < 2:
        await ctx.send(
            "❌ 점수와 메인포지션은 필수입니다.\n"
            "예: `!등록 개프리#CODE 1300 원딜 미드/탑`"
        )
        return

    # 점수
    try:
        rating = int(rest_parts[0])
    except ValueError:
        await ctx.send(f"❌ 점수는 숫자여야 합니다: `{rest_parts[0]}`")
        return

    # 메인 포지션
    main_pos = rest_parts[1]
    sub_pos_str = " ".join(rest_parts[2:]) if len(rest_parts) > 2 else ""

    name, tag = parse_riot_id(riot_id)
    if not tag:
        await ctx.send(f"❌ 닉네임 형식 오류: `{riot_id}` — 예: `개프리#CODE`")
        return

    main_normalized = normalize_position(main_pos)
    if not main_normalized:
        await ctx.send(
            f"❌ 메인 포지션이 잘못됐어요: `{main_pos}`\n"
            f"사용 가능: 탑/정글/미드/원딜/서폿"
        )
        return

    # 서브포지션 파싱 (배율 수기 입력 포함)
    subs, sub_mults, parse_error = parse_sub_positions(sub_pos_str, main_normalized)
    if parse_error:
        await ctx.send(parse_error)
        return

    try:
        success = db.register_alias(name, tag, rating, main_normalized, subs, sub_mults)
    except Exception as e:
        await ctx.send(f"❌ DB 오류: {str(e)[:200]}")
        return

    if success:
        from config import SUB_POSITION_MULTS
        sub_lines = []
        for i, s in enumerate(subs):
            if not s:
                continue
            # 커스텀 배율 우선
            if i < len(sub_mults) and sub_mults[i] is not None:
                mult = sub_mults[i]
                mark = "★"  # 커스텀 표시
            else:
                mult = SUB_POSITION_MULTS[i] if i < len(SUB_POSITION_MULTS) else SUB_POSITION_MULTS[-1]
                mark = ""
            sub_lines.append(f"서브{i+1}: {POSITION_KR.get(s, s)} ({int(mult*100)}%{mark})")
        sub_str = " / ".join(sub_lines) if sub_lines else "없음"

        await ctx.send(
            f"✅ 등록 완료\n"
            f"`{name}#{tag}` | ⭐{rating} | "
            f"메인: {POSITION_KR.get(main_normalized)} {POSITION_EMOJI.get(main_normalized)} (100%)\n"
            f"{sub_str}"
        )
    else:
        await ctx.send(f"❌ `{name}#{tag}` 등록 실패")


@bot.command(name="수정")
@manager_only()
async def cmd_update(ctx, *, args: str = ""):
    """
    태그 있어도 OK, 없어도 OK (정규화 매칭)

    [형식 A] 한 번에 여러 필드
      !수정 개프리 1500 원딜 1 미드 95 3 탑 65
      !수정 개프리#CODE 1500 원딜              (태그 호환)
      !수정 codeck 1500 원딜 1 미드            (정규화)

    [형식 B] 키워드 스타일 (필드 하나씩)
      !수정 개프리 점수 1500
      !수정 개프리 메인 미드
      !수정 개프리 서브 1 정글 3 서폿
    """
    args = args.strip()
    if not args:
        await ctx.send(
            "❌ 사용법:\n"
            "**형식 A** (한 번에): `!수정 닉 점수 메인 서브정보...`\n"
            "  예: `!수정 개프리 1500 원딜 1 미드 95`\n\n"
            "**형식 B** (키워드): `!수정 닉 [점수|메인|서브] 값`\n"
            "  예: `!수정 개프리 점수 1500`\n\n"
            "_※ 태그(#KR1) 없이도 OK_"
        )
        return

    FIELD_KEYWORDS = ["점수", "rating", "메인", "main", "서브", "sub"]

    # ============ 닉/나머지 분리 ============
    riot_id = None
    rest_str = None

    # Case 1: # 포함 — 기존 방식
    if "#" in args:
        hash_pos = args.find("#")
        space_after_hash = args.find(" ", hash_pos)
        if space_after_hash == -1:
            await ctx.send("❌ 수정할 내용이 빠졌습니다.")
            return
        riot_id = args[:space_after_hash].strip()
        rest_str = args[space_after_hash:].strip()
    else:
        # Case 2: # 없음 — 키워드 위치 찾기 (형식 B)
        tokens = args.split()
        field_idx = -1
        for i, t in enumerate(tokens):
            if t.lower() in FIELD_KEYWORDS:
                field_idx = i
                break

        if field_idx >= 1:
            # 형식 B
            riot_id = " ".join(tokens[:field_idx])
            rest_str = " ".join(tokens[field_idx:])
        else:
            # Case 3: # 없음 + 키워드 없음 — 첫 숫자 위치 찾기 (형식 A)
            num_idx = -1
            for i, t in enumerate(tokens):
                try:
                    int(t)
                    num_idx = i
                    break
                except ValueError:
                    continue

            if num_idx >= 1:
                riot_id = " ".join(tokens[:num_idx])
                rest_str = " ".join(tokens[num_idx:])
            else:
                await ctx.send(
                    "❌ 형식 인식 실패\n"
                    "**형식 A**: `!수정 닉 점수 메인 서브...`\n"
                    "  예: `!수정 개프리 1500 원딜 1 미드`\n\n"
                    "**형식 B**: `!수정 닉 [점수|메인|서브] 값`\n"
                    "  예: `!수정 개프리 점수 1500`"
                )
                return

    name, tag = parse_riot_id(riot_id)

    # 유연한 검색
    player, candidates = find_player_flexible(name, tag)
    if not player:
        if candidates:
            cand_list = "\n".join(f"  • `{c['riot_name']}#{c['riot_tag']}`" for c in candidates)
            await ctx.send(
                f"❌ `{name}`에 매칭되는 인원이 여러 명입니다. 태그를 포함해서 다시 입력해주세요:\n{cand_list}"
            )
        else:
            await ctx.send(f"❌ `{name}{('#' + tag) if tag else ''}` 플레이어를 찾을 수 없습니다")
        return

    name = player["riot_name"]
    tag = player["riot_tag"]

    # ===== 형식 판별 =====
    rest_tokens = rest_str.split()
    if not rest_tokens:
        await ctx.send("❌ 수정할 내용이 없습니다.")
        return

    first_token_lower = rest_tokens[0].lower()
    is_keyword_format = first_token_lower in ["점수", "rating", "메인", "main", "서브", "sub"]

    # ============== 형식 A — !등록 스타일 ==============
    if not is_keyword_format:
        # 첫 토큰: 점수 (숫자 필수)
        try:
            new_rating = int(rest_tokens[0])
        except ValueError:
            await ctx.send(
                f"❌ 형식 A의 첫 값은 점수(숫자)여야 합니다: `{rest_tokens[0]}`\n"
                f"키워드 형식: `!수정 {name}#{tag} 점수 1500`"
            )
            return

        updates_applied = []

        # 점수 업데이트
        if db.update_player_field(name, tag, "점수", new_rating,
                                    by_user_id=str(ctx.author.id),
                                    by_user_name=ctx.author.display_name):
            updates_applied.append(f"⭐ 점수 → {new_rating}")
        else:
            await ctx.send(f"❌ 점수 수정 실패")
            return

        # 메인 (있으면)
        if len(rest_tokens) >= 2:
            main_pos = rest_tokens[1]
            main_normalized = normalize_position(main_pos)
            if not main_normalized:
                await ctx.send(
                    f"⚠️ 점수만 수정됨. 메인 포지션 잘못됨: `{main_pos}`\n"
                    f"사용 가능: 탑/정글/미드/원딜/서폿"
                )
                return
            if db.update_player_field(name, tag, "메인", main_normalized,
                                        by_user_id=str(ctx.author.id),
                                        by_user_name=ctx.author.display_name):
                updates_applied.append(f"📍 메인 → {POSITION_KR.get(main_normalized, main_normalized)}")
            else:
                await ctx.send("⚠️ 점수만 수정됨. 메인 수정 실패")
                return

        # 서브 (있으면)
        if len(rest_tokens) >= 3:
            existing = db.find_alias(name, tag)
            main_for_sub = existing["main_position"] if existing else ""
            sub_str = " ".join(rest_tokens[2:])
            subs, sub_mults, parse_error = parse_sub_positions(sub_str, main_for_sub)
            if parse_error:
                await ctx.send(f"⚠️ 점수/메인은 수정됨. 서브 파싱 오류: {parse_error}")
                return
            if db.update_sub_positions(name, tag, subs, sub_mults,
                                        by_user_id=str(ctx.author.id),
                                        by_user_name=ctx.author.display_name):
                # 서브 표시
                from config import SUB_POSITION_MULTS
                sub_lines = []
                for i, s in enumerate(subs):
                    if not s:
                        continue
                    if i < len(sub_mults) and sub_mults[i] is not None:
                        mult = sub_mults[i]; mark = "★"
                    else:
                        mult = SUB_POSITION_MULTS[i] if i < len(SUB_POSITION_MULTS) else SUB_POSITION_MULTS[-1]
                        mark = ""
                    sub_lines.append(f"{i+1}:{POSITION_KR.get(s, s)}({int(mult*100)}%{mark})")
                updates_applied.append(f"📌 서브 → {' '.join(sub_lines) if sub_lines else '(빈)'}")
            else:
                await ctx.send("⚠️ 점수/메인은 수정됨. 서브 수정 실패")
                return

        await ctx.send(
            f"✅ 수정 완료: `{name}#{tag}`\n" + "\n".join(updates_applied)
        )
        return

    # ============== 형식 B — 키워드 스타일 ==============
    rest = rest_str.split(maxsplit=1)
    if len(rest) < 2:
        await ctx.send("❌ 필드와 값이 모두 필요합니다.")
        return

    field, value = rest[0], rest[1]
    final_value = value
    field_lower = field.lower()

    if field_lower in ["점수", "rating"]:
        try:
            final_value = int(value)
        except ValueError:
            await ctx.send("❌ 점수는 숫자여야 합니다")
            return

    elif field_lower in ["메인", "main"]:
        normalized = normalize_position(value)
        if not normalized:
            await ctx.send(f"❌ 잘못된 포지션: {value}")
            return
        final_value = normalized

    elif field_lower in ["서브", "sub"]:
        existing = db.find_alias(name, tag)
        main = existing["main_position"] if existing else ""

        subs, sub_mults, parse_error = parse_sub_positions(value, main)
        if parse_error:
            await ctx.send(parse_error)
            return

        success = db.update_sub_positions(name, tag, subs, sub_mults,
                                            by_user_id=str(ctx.author.id),
                                            by_user_name=ctx.author.display_name)
        if success:
            await ctx.send(f"✅ 수정 완료: `{name}#{tag}` 서브포지션")
        else:
            await ctx.send(f"❌ 수정 실패")
        return

    success = db.update_player_field(name, tag, field, final_value,
                                        by_user_id=str(ctx.author.id),
                                        by_user_name=ctx.author.display_name)
    if success:
        await ctx.send(f"✅ 수정 완료: `{name}#{tag}` {field} → {value}")
    else:
        await ctx.send(f"❌ 수정 실패. `{name}#{tag}` 등록 여부 확인 필요")


@bot.command(name="삭제")
@manager_only()
async def cmd_delete(ctx, *, args: str = ""):
    """
    !삭제 개프리#CODE   (태그 있음 — 정확 매칭)
    !삭제 개프리        (태그 없음 — 부분 검색, 1명만 매칭되면 자동 삭제)
    !삭제 Code 카키#CODE (공백 닉네임 OK)
    """
    args = args.strip()
    if not args:
        await ctx.send("❌ 사용법: `!삭제 닉[#태그]` 예: `!삭제 개프리` 또는 `!삭제 개프리#CODE`")
        return

    name, tag = parse_riot_id(args)

    player, candidates = find_player_flexible(name, tag)
    if not player:
        if candidates:
            cand_list = "\n".join(f"  • `{c['riot_name']}#{c['riot_tag']}`" for c in candidates)
            await ctx.send(
                f"❌ `{name}`에 매칭되는 인원이 여러 명입니다. 태그를 포함해서 다시 입력해주세요:\n{cand_list}"
            )
        else:
            await ctx.send(f"❌ `{name}{('#' + tag) if tag else ''}` 플레이어를 찾을 수 없습니다")
        return

    # 매칭된 정확한 name/tag로 삭제
    name = player["riot_name"]
    tag = player["riot_tag"]

    success = db.delete_player(name, tag)
    if success:
        await ctx.send(f"✅ 삭제 완료: `{name}#{tag}`")
    else:
        await ctx.send(f"❌ `{name}#{tag}` 삭제 실패")


@bot.command(name="등록목록", aliases=["list", "members"])
async def cmd_list(ctx, page: int = 1):
    """
    등록된 클랜원 목록 (페이지당 24명)
    !등록목록      → 1페이지
    !등록목록 2    → 2페이지
    """
    aliases = db.list_all_aliases()
    if not aliases:
        await ctx.send("등록된 클랜원이 없습니다.")
        return

    # 페이지 계산 (디스코드 임베드 필드 한계 25개 → 24명/페이지로 안전하게)
    PER_PAGE = 24
    total = len(aliases)
    total_pages = (total + PER_PAGE - 1) // PER_PAGE

    if page < 1 or page > total_pages:
        await ctx.send(
            f"❌ 페이지 범위를 벗어났습니다. 1~{total_pages} 사이로 입력해주세요.\n"
            f"전체: {total}명 / 총 {total_pages}페이지"
        )
        return

    start = (page - 1) * PER_PAGE
    end = start + PER_PAGE
    page_aliases = aliases[start:end]

    embed = discord.Embed(
        title=f"📋 등록된 클랜원 ({total}명) — {page}/{total_pages} 페이지",
        color=0x5599FF
    )

    from config import SUB_POSITION_MULTS
    for a in page_aliases:
        main = POSITION_EMOJI.get(a["main_position"], "❓") + " " + POSITION_KR.get(a["main_position"], "")
        sub_parts = []
        for i, s in enumerate(a["sub_positions"]):
            if s and s.strip():
                custom = a.get("sub_mults", [None]*4)
                if i < len(custom) and custom[i] is not None:
                    pct = int(custom[i] * 100)
                    sub_parts.append(f"S{i+1}:{POSITION_KR.get(s, s)}({pct}%★)")
                else:
                    default_pct = int(SUB_POSITION_MULTS[i] * 100) if i < len(SUB_POSITION_MULTS) else 50
                    sub_parts.append(f"S{i+1}:{POSITION_KR.get(s, s)}({default_pct}%)")
        subs = " ".join(sub_parts) if sub_parts else "—"
        # 게스트는 🎫 표시
        from config import is_guest_name
        if is_guest_name(a["riot_name"]):
            link_status = "🎫"
        else:
            link_status = "🔗" if a["linked"] else "⚪"

        # 부계정 정보
        sub_accounts = db.get_sub_accounts(a["riot_name"], a["riot_tag"])
        sub_line = ""
        if sub_accounts:
            sub_line = "\n🪪 " + ", ".join(f"`{s['riot_name']}#{s['riot_tag']}`" for s in sub_accounts[:3])
            if len(sub_accounts) > 3:
                sub_line += f" 외 {len(sub_accounts)-3}개"

        embed.add_field(
            name=f"{link_status} {a['riot_name']}#{a['riot_tag']}",
            value=f"⭐{a['initial_rating']:.0f} | 메인: {main} | 서브: {subs}{sub_line}",
            inline=True
        )

    footer_lines = ["🔗 = 리플레이 매칭 완료 / ⚪ = 매칭 대기"]
    if total_pages > 1:
        footer_lines.append(f"다른 페이지: !등록목록 [페이지번호]")
    embed.set_footer(text=" | ".join(footer_lines))

    await ctx.send(embed=embed)


@bot.command(name="미매칭", aliases=["unlinked", "orphans"])
@manager_only()
async def cmd_unlinked(ctx):
    """리플레이의 닉네임과 등록 닉네임이 매칭 안 된 인원 조회"""
    unlinked_aliases = db.find_unlinked_aliases()
    orphan_players = db.find_orphan_players()

    embed = discord.Embed(
        title="🔗 닉네임 매칭 현황",
        color=0xFFAA00,
        description=(
            "리플레이 분석 시 등록 정보와 연결되지 못한 인원들입니다.\n"
            "`!연결 puu_id닉#태그 등록닉#등록태그` 로 수동 연결 가능"
        )
    )

    # 등록은 됐는데 puu_id 연결 안 됨
    if unlinked_aliases:
        lines = []
        for a in unlinked_aliases[:15]:
            lines.append(f"⚪ `{a['riot_name']}#{a['riot_tag']}` ⭐{a['initial_rating']:.0f}")
        embed.add_field(
            name=f"📋 등록 있음, 리플레이 매칭 안 됨 ({len(unlinked_aliases)}명)",
            value="\n".join(lines) or "없음",
            inline=False
        )

    # 리플레이로 자동 등록된 1000점 인원
    if orphan_players:
        lines = []
        for p in orphan_players[:15]:
            lines.append(
                f"🆕 `{p['riot_name']}#{p['riot_tag']}` "
                f"⭐{p['rating']:.0f} ({p['wins']}W/{p['losses']}L)"
            )
        embed.add_field(
            name=f"⚠️ 자동 등록됨 (등록 없음, {len(orphan_players)}명)",
            value="\n".join(lines) or "없음",
            inline=False
        )

    if not unlinked_aliases and not orphan_players:
        embed.description = "✅ 모든 인원이 정상적으로 매칭되어 있습니다!"

    embed.set_footer(text="연결: !연결 자동등록닉#태그 → 등록닉#태그")
    await ctx.send(embed=embed)


@bot.command(name="연결", aliases=["link"])
@manager_only()
async def cmd_link_player(ctx, *, args: str = ""):
    """
    !연결 자동등록닉#태그 등록닉#태그
    → 자동 등록된 1000점 인원을 등록된 클랜원과 연결 (점수도 복원)

    예: !연결 Whether#KR1 Whether#CODE
    """
    args = args.strip()
    if not args:
        await ctx.send(
            "❌ 사용법: `!연결 자동등록닉#태그 등록닉#태그`\n"
            "예: `!연결 Whether#KR1 Whether#CODE`\n"
            "  → 리플레이에 'Whether#KR1'으로 들어간 1000점 인원을 'Whether#CODE'와 같은 사람으로 인식"
        )
        return

    # 두 개의 닉#태그 파싱 (공백 있는 닉네임도 지원)
    orphan_id, alias_id = parse_two_riot_ids(args)
    if not orphan_id or not alias_id:
        await ctx.send(
            "❌ 형식이 잘못되었습니다. 예시:\n"
            "  `!연결 Whether#KR1 Whether#CODE`\n"
            "  `!연결 최 강#Code 최강#Code` (공백 있는 닉도 OK)"
        )
        return

    orphan_name, orphan_tag = parse_riot_id(orphan_id)
    alias_name, alias_tag = parse_riot_id(alias_id)

    # orphan 인원의 puu_id 찾기
    orphans = db.find_orphan_players()
    target = None
    for o in orphans:
        if o["riot_name"] == orphan_name and o["riot_tag"] == orphan_tag:
            target = o
            break

    if not target:
        await ctx.send(
            f"❌ 자동 등록된 인원 중 `{orphan_name}#{orphan_tag}`를 찾을 수 없습니다.\n"
            f"`!미매칭` 명령어로 정확한 닉네임 확인 가능"
        )
        return

    result = db.link_orphan_to_alias(target["puu_id"], alias_name, alias_tag)
    if result["success"]:
        await ctx.send(
            f"✅ 연결 완료\n"
            f"`{orphan_name}#{orphan_tag}` ↔ `{alias_name}#{alias_tag}`\n"
            f"⭐ 레이팅이 **{result['new_rating']:.0f}** 으로 복원되었습니다."
        )
    else:
        await ctx.send(f"❌ 연결 실패: {result.get('error')}")


@bot.command(name="자동연결", aliases=["autolink"])
@manager_only()
async def cmd_auto_link(ctx):
    """
    !자동연결
    → 모든 자동 등록(orphan) 인원을 유사도 매칭으로 한 번에 연결 시도
    → 0.85 이상 매칭되는 것만 자동 연결
    """
    orphans = db.find_orphan_players()
    unlinked = db.find_unlinked_aliases()

    if not orphans:
        await ctx.send("✅ 자동 연결할 orphan 인원이 없습니다.")
        return

    if not unlinked:
        await ctx.send(
            "❌ 매칭할 등록 인원이 없습니다.\n"
            "_등록은 됐지만 puu_id가 연결되지 않은 인원이 있어야 매칭 가능_"
        )
        return

    # 미리보기 생성
    from nickname_matcher import score_pair

    candidates = []  # [(orphan, best_match, score, method), ...]
    for o in orphans:
        best_score = 0.0
        best_match = None
        best_method = ""

        for a in unlinked:
            score, method = score_pair(o["riot_name"], a["riot_name"], a["riot_tag"])
            if score >= 0.85 and score > best_score:
                best_score = score
                best_match = a
                best_method = method

        if best_match:
            candidates.append((o, best_match, best_score, best_method))

    if not candidates:
        await ctx.send(
            "❌ 유사도 0.85 이상 매칭되는 후보가 없습니다.\n"
            "_개별로 `!연결 자동등록닉#태그 등록닉#태그` 사용_"
        )
        return

    # 미리보기 표시
    preview_lines = []
    for o, a, score, method in candidates:
        preview_lines.append(
            f"  • `{o['riot_name']}#{o['riot_tag']}` "
            f"⭐{o['rating']:.0f} → `{a['riot_name']}#{a['riot_tag']}` "
            f"⭐{a['initial_rating']:.0f} ({int(score*100)}%)"
        )

    embed = discord.Embed(
        title=f"🔗 자동 연결 미리보기 — {len(candidates)}건",
        description=(
            "\n".join(preview_lines[:25])
            + (f"\n_+ {len(preview_lines)-25}건 더_" if len(preview_lines) > 25 else "")
        ),
        color=0xFFAA00
    )
    embed.set_footer(text="30초 안에 ✅ 반응을 눌러 실행하세요 (취소: ❌)")

    confirm = await ctx.send(embed=embed)
    await confirm.add_reaction("✅")
    await confirm.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author
                and reaction.message.id == confirm.id
                and str(reaction.emoji) in ["✅", "❌"])

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await confirm.edit(content="⏱️ 시간 초과 — 취소됨", embed=None)
        return

    if str(reaction.emoji) == "❌":
        await confirm.edit(content="❌ 취소됨", embed=None)
        return

    # 실제 연결 실행
    success_count = 0
    fail_count = 0
    for o, a, score, method in candidates:
        result = db.link_orphan_to_alias(o["puu_id"], a["riot_name"], a["riot_tag"])
        if result["success"]:
            success_count += 1
        else:
            fail_count += 1

    done = discord.Embed(
        title="✅ 자동 연결 완료",
        description=(
            f"성공: **{success_count}건** / 실패: {fail_count}건\n"
            f"각 인원의 레이팅이 등록 시작점수로 복원되었습니다."
        ),
        color=0x00CC88
    )
    await confirm.edit(embed=done)


@bot.command(name="등록목록엑셀", aliases=["listexcel", "listcsv", "excel", "export"])
@manager_only()
async def cmd_list_excel(ctx):
    """
    !등록목록엑셀
    → 등록된 모든 클랜원 정보를 CSV 파일로 첨부 (Excel에서 바로 열림)

    포함 정보:
      유형(본계정/부계정), 라이엇 닉, 태그, 초기점수, 현재점수, 티어,
      메인 포지션, 서브 포지션, 서브 배율, 승/패, 승률, 연승, 디스코드 매핑, PUUID
    """
    import csv
    import io
    from datetime import datetime
    from config import get_tier_info, POSITION_KR

    # 데이터 수집
    all_aliases = db.list_all_aliases(include_subs=True)
    if not all_aliases:
        await ctx.send("❌ 등록된 클랜원이 없습니다.")
        return

    # 각 alias의 상세 정보 수집
    rows = []
    for a in all_aliases:
        stats = db.get_player_stats(a["riot_name"])

        # 유형 판별
        parent_name = a.get("parent_riot_name")
        parent_tag = a.get("parent_riot_tag")
        if a["riot_name"].startswith("게스트/"):
            type_str = "게스트"
        elif parent_name:
            type_str = f"부계정 (본: {parent_name})"
        else:
            type_str = "본계정"

        # 포지션
        main_pos = POSITION_KR.get(a.get("main_position", ""), a.get("main_position", ""))
        sub_positions = a.get("sub_positions", [])
        sub_pos_str = " / ".join(
            f"{i+1}:{POSITION_KR.get(p, p)}" for i, p in enumerate(sub_positions) if p
        )
        sub_mults = a.get("sub_mults", []) or []
        custom_mults = []
        for i, m in enumerate(sub_mults):
            if m is not None:
                custom_mults.append(f"{i+1}:{int(m*100)}%")
        custom_mults_str = ", ".join(custom_mults) if custom_mults else ""

        # 점수 / 티어
        current_rating = stats["rating"] if stats else a.get("initial_rating", 0)
        tier_info = get_tier_info(current_rating)

        # 승률
        wins = stats["wins"] if stats else 0
        losses = stats["losses"] if stats else 0
        total = wins + losses
        winrate = (wins / total * 100) if total > 0 else 0
        streak = stats.get("streak", 0) if stats else 0
        if streak >= 3:
            streak_str = f"{streak}연승"
        elif streak <= -3:
            streak_str = f"{abs(streak)}연패"
        else:
            streak_str = ""

        # 디스코드 매핑 여부
        discord_id = ""
        conn = db.get_conn()
        c = conn.cursor()
        d_row = c.execute("""
            SELECT discord_id FROM discord_alias_link
            WHERE LOWER(riot_name) = LOWER(?) AND LOWER(riot_tag) = LOWER(?)
        """, (a["riot_name"], a["riot_tag"])).fetchone()
        conn.close()
        if d_row:
            discord_id = d_row[0]

        # PUUID 짧게
        puu_short = (a.get("puu_id") or "")[:20] + "..." if a.get("puu_id") else "미매핑"

        rows.append({
            "유형": type_str,
            "라이엇 닉": a["riot_name"],
            "태그": a["riot_tag"],
            "초기 점수": int(a.get("initial_rating", 0)),
            "현재 점수": int(current_rating),
            "티어": tier_info["label"],
            "메인 포지션": main_pos,
            "서브 포지션": sub_pos_str,
            "커스텀 배율": custom_mults_str,
            "승": wins,
            "패": losses,
            "총 게임": total,
            "승률(%)": f"{winrate:.1f}" if total > 0 else "",
            "연승/연패": streak_str,
            "디스코드 ID": discord_id,
            "PUUID": puu_short,
        })

    # 정렬: 본계정 → 부계정 → 게스트, 점수 내림차순
    def sort_key(r):
        type_order = 0 if r["유형"] == "본계정" else (1 if "부계정" in r["유형"] else 2)
        return (type_order, -r["현재 점수"])
    rows.sort(key=sort_key)

    # CSV 생성 (UTF-8 with BOM — 엑셀에서 한글 정상 표시)
    output = io.StringIO()
    output.write("\ufeff")  # BOM
    fieldnames = list(rows[0].keys())
    writer = csv.DictWriter(output, fieldnames=fieldnames)
    writer.writeheader()
    for row in rows:
        writer.writerow(row)

    csv_bytes = output.getvalue().encode("utf-8")
    file_obj = io.BytesIO(csv_bytes)
    filename = f"clan_members_{datetime.now().strftime('%Y%m%d_%H%M')}.csv"

    # 통계 요약
    본계정_수 = sum(1 for r in rows if r["유형"] == "본계정")
    부계정_수 = sum(1 for r in rows if "부계정" in r["유형"])
    게스트_수 = sum(1 for r in rows if r["유형"] == "게스트")

    embed = discord.Embed(
        title="📊 등록 클랜원 목록 — CSV",
        description=(
            f"총 **{len(rows)}건** ({본계정_수}명 본계정 / {부계정_수}명 부계정 / {게스트_수}명 게스트)\n"
            "_UTF-8 BOM 인코딩 — Excel에서 바로 열립니다._"
        ),
        color=0x2ECC71,
    )
    await ctx.send(embed=embed, file=discord.File(fp=file_obj, filename=filename))


@bot.command(name="등록요약", aliases=["summary"])
async def cmd_list_summary(ctx):
    """등록된 클랜원 한 줄 요약 (인원수 + 매칭 통계 포함)"""
    aliases = db.list_all_aliases(include_subs=False)
    if not aliases:
        await ctx.send("📋 등록된 클랜원이 **0명** 입니다.")
        return

    # 통계 계산
    total = len(aliases)
    linked = sum(1 for a in aliases if a["linked"])
    unlinked = total - linked

    # 포지션별 분포
    pos_count = {}
    for a in aliases:
        main = a["main_position"]
        if main:
            pos_count[main] = pos_count.get(main, 0) + 1

    pos_summary = " / ".join(
        f"{POSITION_EMOJI.get(p, '')}{POSITION_KR.get(p, p)} {c}명"
        for p, c in sorted(pos_count.items(), key=lambda x: -x[1])
    )

    # 헤더 메시지
    header = (
        f"📋 **등록된 클랜원 총 {total}명**\n"
        f"🔗 리플레이 매칭 완료: {linked}명 / ⚪ 매칭 대기: {unlinked}명\n"
        f"📍 메인 분포: {pos_summary or '없음'}\n"
        f"━━━━━━━━━━━━━━━━━━━━━━━━━━━"
    )

    from config import SUB_POSITION_MULTS
    lines = []
    for a in aliases:
        link = "🔗" if a["linked"] else "⚪"
        main_kr = POSITION_KR.get(a["main_position"], "")
        sub_parts = []
        for i, s in enumerate(a["sub_positions"]):
            if s and s.strip():
                custom = a.get("sub_mults", [None]*4)
                if i < len(custom) and custom[i] is not None:
                    pct = int(custom[i] * 100)
                    sub_parts.append(f"{i+1}{POSITION_KR.get(s, s)}{pct}★")
                else:
                    default_pct = int(SUB_POSITION_MULTS[i] * 100) if i < len(SUB_POSITION_MULTS) else 50
                    sub_parts.append(f"{i+1}{POSITION_KR.get(s, s)}{default_pct}")
        subs = "/".join(sub_parts) if sub_parts else "-"
        lines.append(
            f"{link} `{a['riot_name']}#{a['riot_tag']}` "
            f"⭐{a['initial_rating']:.0f} | {main_kr} | 서브:{subs}"
        )

    # 디스코드 메시지 한도 (2000자) 고려해서 나눠 보내기
    chunks = []
    current = header + "\n"
    for line in lines:
        if len(current) + len(line) + 2 > 1900:
            chunks.append(current)
            current = ""
        current += line + "\n"
    if current.strip():
        chunks.append(current)

    # 청크가 여러 개면 페이지 번호 추가
    for i, chunk in enumerate(chunks):
        if len(chunks) > 1:
            footer = f"\n_📄 페이지 {i+1}/{len(chunks)}_"
            chunk += footer
        await ctx.send(chunk)

    # 청크가 여러 개면 마지막에 최종 요약 메시지
    if len(chunks) > 1:
        await ctx.send(f"✅ **총 {total}명** 조회 완료")


# ============================================================
# 명령어 — 조회
# ============================================================

@bot.command(name="랭킹", aliases=["ranking", "rank"])
async def cmd_ranking(ctx, *, args: str = ""):
    """
    !랭킹                      → 전체 랭킹 (15명)
    !랭킹 20                   → 전체 랭킹 (20명)
    !랭킹 미드                 → 미드 메인 랭킹
    !랭킹 미드 전체            → 미드 메인 + 서브 랭킹
    !랭킹 원딜 10              → 원딜 메인 10명
    !랭킹 정글 전체 20         → 정글 가능자 20명
    """
    args = (args or "").strip()
    tokens = args.split()

    # 인자 파싱
    top = 15
    position_filter = None
    include_subs = False

    for t in tokens:
        if t.isdigit():
            top = max(1, min(int(t), 50))
        elif t.lower() in ["전체", "all", "가능", "포함"]:
            include_subs = True
        else:
            normalized = normalize_position(t)
            if normalized:
                position_filter = normalized
            else:
                await ctx.send(
                    f"❌ 알 수 없는 인자: `{t}`\n"
                    f"사용법:\n"
                    f"  `!랭킹` (전체)\n"
                    f"  `!랭킹 20` (전체 20명)\n"
                    f"  `!랭킹 미드` (미드 메인만)\n"
                    f"  `!랭킹 미드 전체` (미드 메인+서브)\n"
                    f"  `!랭킹 원딜 10` (원딜 메인 10명)\n"
                    f"  사용 가능: 탑/정글/미드/원딜/서폿"
                )
                return

    # 포지션 필터 없이 "전체"만 입력하면 의미 없음 → 안내
    if include_subs and not position_filter:
        await ctx.send(
            "❌ `전체` 옵션은 포지션과 함께 사용해주세요.\n"
            "예: `!랭킹 미드 전체`"
        )
        return

    # 더 많이 가져온 후 필터링
    fetch_limit = top * 5 if position_filter else top
    ranking = db.get_ranking(limit=fetch_limit)

    if position_filter:
        if include_subs:
            # 메인 + 서브 포함
            filtered = []
            for p in ranking:
                if p["main_position"] == position_filter:
                    filtered.append({**p, "_pos_label": "메인"})
                else:
                    for i, sp in enumerate(p["sub_positions"]):
                        if sp.strip() == position_filter:
                            filtered.append({**p, "_pos_label": f"서브{i+1}"})
                            break
            ranking = filtered[:top]
        else:
            ranking = [p for p in ranking if p["main_position"] == position_filter][:top]
    else:
        ranking = ranking[:top]

    if not ranking:
        if position_filter and include_subs:
            msg = f"`{POSITION_KR.get(position_filter)}` 메인 또는 서브로 등록된 클랜원이 없습니다."
        elif position_filter:
            msg = f"`{POSITION_KR.get(position_filter)}` 메인으로 등록된 클랜원이 없습니다."
        else:
            msg = "아직 등록된 클랜원이 없습니다."
        await ctx.send(msg)
        return

    title = "🏆 내전 레이팅 랭킹"
    if position_filter:
        emoji = POSITION_EMOJI.get(position_filter, "")
        kr = POSITION_KR.get(position_filter)
        title = f"🏆 {emoji} {kr} 랭킹"
        if include_subs:
            title += " (메인 + 서브)"
        else:
            title += " (메인만)"

    embed = discord.Embed(
        title=title,
        color=0xFFAA00,
        timestamp=datetime.now()
    )

    medals = ["🥇", "🥈", "🥉"]
    lines = []
    for i, p in enumerate(ranking):
        rank = medals[i] if i < 3 else f"`{i+1:2d}`"
        pos = POSITION_EMOJI.get(p["main_position"], "❓")
        streak = ""
        if p["streak"] >= 3:
            streak = f" 🔥{p['streak']}연승"
        elif p["streak"] <= -3:
            streak = f" ❄️{abs(p['streak'])}연패"

        total = p["total_games"]
        record = f"{p['wins']}승{p['losses']}패 ({p['winrate']:.0f}%)" if total else "전적 없음"

        # 포지션 라벨 (전체 옵션일 때만)
        label = p.get("_pos_label", "")
        label_str = f" `[{label}]`" if label else ""

        lines.append(
            f"{rank} {pos} **{p['riot_name']}**{label_str} "
            f"{get_tier_info(p['rating'])['full']} | {record}{streak}"
        )

    embed.description = "\n".join(lines)
    embed.set_footer(text=f"총 {len(ranking)}명 표시")
    await ctx.send(embed=embed)


@bot.command(name="전적", aliases=["stats", "stat"])
async def cmd_stats(ctx, *, name: str = None):
    """!전적 개프리"""
    if not name:
        await ctx.send("사용법: `!전적 닉네임`")
        return

    player = db.get_player_stats(name)
    if not player:
        await ctx.send(f"❌ `{name}` 플레이어를 찾을 수 없습니다")
        return

    from config import SUB_POSITION_MULTS
    pos_emoji = POSITION_EMOJI.get(player["main_position"], "❓")
    sub_parts = []
    for i, s in enumerate(player["sub_positions"]):
        if s and s.strip():
            custom = player.get("sub_mults", [None]*4)
            if i < len(custom) and custom[i] is not None:
                pct = int(custom[i] * 100)
                sub_parts.append(f"S{i+1}:{POSITION_KR.get(s, s)}({pct}%★)")
            else:
                default_pct = int(SUB_POSITION_MULTS[i] * 100) if i < len(SUB_POSITION_MULTS) else 50
                sub_parts.append(f"S{i+1}:{POSITION_KR.get(s, s)}({default_pct}%)")
    subs_kr = " ".join(sub_parts) if sub_parts else "—"

    total = player["wins"] + player["losses"]
    winrate = (player["wins"] / total * 100) if total > 0 else 0

    embed = discord.Embed(
        title=f"{pos_emoji} {player['riot_name']}#{player['riot_tag']}",
        color=0x5599FF,
        timestamp=datetime.now()
    )

    # 부계정 검색 인디케이터
    desc_lines = []
    if player.get("searched_as_sub"):
        sub_name, sub_tag = player["searched_as_sub"]
        desc_lines.append(
            f"🪪 `{sub_name}#{sub_tag}` 는 부계정입니다 — 본계정 전적 표시 중"
        )

    # 매칭 상태 경고 (alias와 player가 분리된 경우)
    if not player.get("linked") and total > 0:
        desc_lines.append(
            "⚠️ **매칭 미연결 상태**\n"
            "리플레이 닉네임과 등록 닉네임이 정확히 매칭되지 않아 두 기록이 분리되어 있습니다.\n"
            "`!자동연결` 명령어로 자동 정리 또는 `!연결`로 수동 정리해주세요."
        )

    if desc_lines:
        embed.description = "\n\n".join(desc_lines)

    embed.add_field(
        name="⭐ 레이팅",
        value=f"**{get_tier_info(player['rating'])['full']}**",
        inline=False
    )
    embed.add_field(name="📍 메인", value=POSITION_KR.get(player["main_position"], "—"), inline=True)
    embed.add_field(name="📌 서브", value=subs_kr, inline=True)
    embed.add_field(name="📊 전적",
                    value=f"{total}전 {player['wins']}승 {player['losses']}패\n승률 {winrate:.1f}%",
                    inline=True)

    if player["streak"] >= 3:
        embed.add_field(name="🔥 연승", value=f"{player['streak']}연승", inline=True)
    elif player["streak"] <= -3:
        embed.add_field(name="❄️ 연패", value=f"{abs(player['streak'])}연패", inline=True)

    # ⏱️ 게임 시간 통계 (본계정 + 부계정 통합)
    if player["puu_id"]:
        # 본계정 + 부계정 puuid 모두 수집
        target_puuids = {player["puu_id"]}
        conn = db.get_conn()
        conn.row_factory = sqlite3.Row
        c = conn.cursor()
        sub_rows = c.execute("""
            SELECT p.puu_id FROM player_aliases pa
            LEFT JOIN players p ON LOWER(pa.riot_name)=LOWER(p.riot_name)
                               AND LOWER(pa.riot_tag)=LOWER(p.riot_tag)
            WHERE LOWER(pa.parent_riot_name) = LOWER(?)
              AND LOWER(pa.parent_riot_tag) = LOWER(?)
        """, (player["riot_name"], player["riot_tag"])).fetchall()
        for r in sub_rows:
            if r["puu_id"]:
                target_puuids.add(r["puu_id"])

        # 게임 시간 통계
        placeholders = ",".join("?" * len(target_puuids))
        time_rows = c.execute(f"""
            SELECT DISTINCT m.match_id, m.game_length_ms
            FROM matches m
            JOIN match_players mp ON m.match_id = mp.match_id
            WHERE m.game_length_ms > 0
              AND mp.puu_id IN ({placeholders})
        """, tuple(target_puuids)).fetchall()
        conn.close()

        if time_rows:
            lengths = [r["game_length_ms"] / 60000 for r in time_rows]
            avg_min = sum(lengths) / len(lengths)
            total_h = sum(lengths) / 60
            min_t, max_t = min(lengths), max(lengths)

            embed.add_field(
                name="⏱️ 게임 시간",
                value=(
                    f"평균 **{avg_min:.1f}분** | "
                    f"최단 {min_t:.0f}분 / 최장 {max_t:.0f}분\n"
                    f"누적 **{total_h:.1f}시간** ({len(time_rows)}경기)"
                ),
                inline=False
            )

    # 최근 경기 5개
    if player["puu_id"]:
        recent = db.get_recent_matches(player["puu_id"], limit=5)
        if recent:
            lines = []
            for m in recent:
                arrow = "🔺" if m["rating_change"] > 0 else "🔻"
                outcome = "✅" if m["won"] else "❌"
                lines.append(
                    f"{outcome} {champ_kr(m['champion'])} {m['kills']}/{m['deaths']}/{m['assists']} "
                    f"{arrow}{abs(m['rating_change']):.1f}"
                )
            embed.add_field(name="📜 최근 5경기", value="\n".join(lines), inline=False)

    await ctx.send(embed=embed)


# ============================================================
# 명령어 — 내전 시작 마킹 / 누락 확인
# ============================================================

# ============================================================
# 내전 세션 (참여자 모집) — 버튼 UI
# ============================================================

class ScrimJoinView(discord.ui.View):
    """선착순 참여 버튼 + 모집마감 버튼"""

    # 클래스 레벨 쿨다운 — 모든 세션 공유 (연타 방지)
    _click_cooldown = {}      # {discord_id: last_click_timestamp}
    COOLDOWN_SECONDS = 3.0    # 사용자별 3초 쿨다운

    def __init__(self, session_code: str):
        super().__init__(timeout=None)
        self.session_code = session_code

    def _check_cooldown(self, user_id: str):
        """쿨다운 체크. 쿨다운 중이면 남은 시간(초), 아니면 None"""
        now = time.time()
        last = self._click_cooldown.get(user_id, 0)
        elapsed = now - last
        if elapsed < self.COOLDOWN_SECONDS:
            return self.COOLDOWN_SECONDS - elapsed
        return None

    def _set_cooldown(self, user_id: str):
        """클릭 시간 기록 + 오래된 기록(60초+) 청소"""
        now = time.time()
        self._click_cooldown[user_id] = now
        # 메모리 누수 방지 — 60초 이상 오래된 기록은 삭제
        self._click_cooldown = {
            k: v for k, v in self._click_cooldown.items()
            if now - v < 60
        }

    # ───── Row 0: 참여하기 (단독, 가장 자주 클릭) ─────
    @discord.ui.button(label="✋ 참여하기", style=discord.ButtonStyle.primary,
                       custom_id="scrim_join", row=0)
    async def join_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_id = str(interaction.user.id)
        display_name = interaction.user.display_name or interaction.user.name
        click_time = time.time()

        # 쿨다운 체크 — 3초 안 됐으면 거부
        remaining = self._check_cooldown(user_id)
        if remaining:
            try:
                await interaction.response.send_message(
                    f"⏳ **{remaining:.1f}초** 후에 다시 시도해주세요. _(연타 방지)_",
                    ephemeral=True
                )
            except Exception as e:
                print(f"[JOIN-COOLDOWN] {display_name}: 응답 실패 - {e}")
            return
        self._set_cooldown(user_id)

        # 응답 defer — 3초 제한 회피, 최대 15분까지 응답 가능
        try:
            await interaction.response.defer(ephemeral=True)
        except Exception as e:
            print(f"[JOIN-DEFER] {display_name}: defer 실패 - {e}")
            return

        # DB 참여 처리
        result = db.add_scrim_participant(
            session_code=self.session_code,
            discord_id=user_id,
            discord_name=display_name
        )
        elapsed = time.time() - click_time
        print(f"[JOIN] {display_name} ({user_id}) → {result.get('success')} "
              f"count={result.get('current_count', '?')}/{result.get('max_players', '?')} "
              f"elapsed={elapsed*1000:.0f}ms")

        if result["success"]:
            # 백그라운드 임베드 갱신 (블록 안 함)
            asyncio.create_task(update_scrim_message(interaction, self.session_code))
            # followup으로 응답
            try:
                await interaction.followup.send(
                    f"✅ 참여 완료! ({result['current_count']}/{result['max_players']})",
                    ephemeral=True
                )
            except Exception as e:
                print(f"[JOIN-FOLLOWUP] {display_name}: {e}")
            # 정원 다 차면 자동 마감
            if result.get("is_full"):
                await finalize_scrim_session(interaction.channel, self.session_code)
        else:
            try:
                await interaction.followup.send(
                    f"❌ {result.get('reason', '참여 실패')}",
                    ephemeral=True
                )
            except Exception as e:
                print(f"[JOIN-FOLLOWUP-FAIL] {display_name}: {e}")

    @discord.ui.button(label="❌ 참여 취소", style=discord.ButtonStyle.secondary,
                       custom_id="scrim_leave", row=2)
    async def leave_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        user_id = str(interaction.user.id)
        display_name = interaction.user.display_name or interaction.user.name

        # 쿨다운 체크
        remaining = self._check_cooldown(user_id)
        if remaining:
            try:
                await interaction.response.send_message(
                    f"⏳ **{remaining:.1f}초** 후에 다시 시도해주세요. _(연타 방지)_",
                    ephemeral=True
                )
            except Exception as e:
                print(f"[LEAVE-COOLDOWN] {display_name}: {e}")
            return
        self._set_cooldown(user_id)

        try:
            await interaction.response.defer(ephemeral=True)
        except Exception as e:
            print(f"[LEAVE-DEFER] {display_name}: {e}")
            return

        removed = db.remove_scrim_participant(self.session_code, user_id)
        print(f"[LEAVE] {display_name} ({user_id}) → removed={removed}")

        if removed:
            asyncio.create_task(update_scrim_message(interaction, self.session_code))
            try:
                await interaction.followup.send("참여를 취소했습니다.", ephemeral=True)
            except Exception as e:
                print(f"[LEAVE-FOLLOWUP] {display_name}: {e}")
        else:
            try:
                await interaction.followup.send("참여 중이 아닙니다.", ephemeral=True)
            except Exception as e:
                print(f"[LEAVE-FOLLOWUP-FAIL] {display_name}: {e}")

    # ───── Row 2: 참여 취소 (좌) + 모집마감 (우) ─────
    # 참여하기와 분리해 잘못 클릭 방지
    @discord.ui.button(label="🔒 모집마감", style=discord.ButtonStyle.danger,
                       custom_id="scrim_close", row=2)
    async def close_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        # 권한 체크
        if not (interaction.user.guild_permissions.administrator
                or any(r.name in (ROLE_MANAGER, ROLE_STAFF) for r in interaction.user.roles)):
            await interaction.response.send_message(
                f"🎮 모집마감은 **`{ROLE_MANAGER}`** 또는 **`{ROLE_STAFF}`** 만 가능합니다.",
                ephemeral=True
            )
            return

        await interaction.response.defer()
        await finalize_scrim_session(interaction.channel, self.session_code, forced_by=str(interaction.user.id))


async def update_scrim_message(interaction: discord.Interaction, session_code: str):
    """
    모집 메시지 갱신 — 카운터 기반 재실행 보장

    동시성 처리:
      1. 요청마다 카운터 증가 (모든 클릭 기록)
      2. 이미 진행 중이면 return (카운터로 이 요청도 반영됨)
      3. 락 안에서 update 후 카운터 재확인
      4. 그 사이 새 요청 있으면 다시 update — 마지막 클릭까지 100% 반영
      5. 락 안에서 최신 DB 조회 → race condition 없음
    """
    # 요청 카운터 증가
    SESSION_REQUEST_COUNT[session_code] = SESSION_REQUEST_COUNT.get(session_code, 0) + 1

    # 이미 실행 중이면 return (카운터로 이 요청도 반영됨)
    if session_code in SESSION_UPDATE_ACTIVE:
        return
    SESSION_UPDATE_ACTIVE.add(session_code)

    lock = SESSION_UPDATE_LOCKS.setdefault(session_code, asyncio.Lock())
    channel = interaction.channel
    message_id_for_fetch = interaction.message.id if interaction.message else None

    try:
        async with lock:
            # 초기 디바운싱 — 빠른 연속 클릭을 한 번에 합침
            await asyncio.sleep(0.3)

            # 마지막 요청까지 반영 보장 (최대 5회 반복)
            for iteration in range(5):
                count_before = SESSION_REQUEST_COUNT.get(session_code, 0)

                session = db.get_scrim_session(session_code)
                if not session:
                    print(f"[UPDATE-SKIP] {session_code}: 세션 없음")
                    return
                participants = db.get_scrim_participants(session_code)
                cancelled = db.get_scrim_cancelled(session_code)
                print(f"[UPDATE#{iteration+1}] {session_code}: 참여 {len(participants)}명 / 취소 {len(cancelled)}명 (req_count={count_before})")
                embed = build_scrim_embed(session, participants, closed=False, cancelled=cancelled)

                # 가능하면 메시지를 fresh fetch (stale message 방지)
                target_msg = None
                try:
                    msg_id = session.get("message_id") or message_id_for_fetch
                    if msg_id and channel:
                        target_msg = await channel.fetch_message(msg_id)
                except Exception as e:
                    print(f"[UPDATE-FETCH] {session_code}: fetch 실패 - {e}")

                # 편집 시도 + 실패 시 fallback
                edit_ok = False
                try:
                    if target_msg:
                        await target_msg.edit(embed=embed)
                        edit_ok = True
                    elif interaction.message:
                        await interaction.message.edit(embed=embed)
                        edit_ok = True
                except Exception as e:
                    print(f"[UPDATE-EDIT] {session_code}: edit 실패 - {e}")

                # 그 사이에 새 요청 들어왔는지 확인
                count_after = SESSION_REQUEST_COUNT.get(session_code, 0)
                if count_after == count_before and edit_ok:
                    break  # 새 요청 없고 편집 성공 → 종료
                # 새 요청 있거나 편집 실패 → 짧게 대기 후 다시
                await asyncio.sleep(0.2)
    finally:
        SESSION_UPDATE_ACTIVE.discard(session_code)


async def finalize_scrim_session(channel, session_code: str, forced_by: str = None):
    """
    모집 마감 처리 — 인원수에 따라 분기:
      < 10명  → 세션 파기 (취소)
     10~15명  → 1~10번 참여 + 11~15번 스택 표기
     16~19명  → 1~10번 참여 + 11~19번 무시
     20~25명  → 1~20번 참여 + 21~25번 스택 표기
     26~29명  → 1~20번 참여 + 21~29번 무시
     30명     → 30명 전원 참여 (3게임 자동 분할)
    """
    session = db.get_scrim_session(session_code)
    if not session:
        return

    participants = db.get_scrim_participants(session_code)
    count = len(participants)

    # 모집 메시지 비활성화 (모든 버튼 disabled)
    try:
        msg = await channel.fetch_message(session["message_id"])
    except Exception as e:
        print(f"메시지 조회 실패: {e}")
        msg = None

    # ============== Case 1: 10명 미만 → 세션 파기 ==============
    if count < 10:
        # DB에서 완전 삭제
        db.delete_scrim_session(session_code)

        # 메시지 업데이트
        embed = discord.Embed(
            title=f"❌ 내전 취소 — `{session_code}`",
            description=(
                f"참여 인원이 **{count}명** 으로 10명 미만이라 세션이 파기되었습니다.\n"
                + (f"마감자: <@{forced_by}>\n" if forced_by else "")
                + "_새로 모집하려면 `!내전시작 #새코드`로 시작해주세요._"
            ),
            color=0xCC3333
        )
        view = _make_disabled_view()
        if msg:
            try:
                await msg.edit(embed=embed, view=view)
            except Exception:
                pass

        await channel.send(f"❌ `{session_code}` 세션이 파기되었습니다. (인원 부족: {count}명)")
        return

    # ============== Case 2: 10명 이상 → 분기별 처리 ==============
    if count == 30:
        playing = participants
        stack = []
        extra = []
    elif 26 <= count <= 29:
        # 20명 참여 + 21~29번 파기
        playing = participants[:20]
        stack = []
        extra = participants[20:]
        db.remove_extra_participants(session_code, 20)
    elif 20 <= count <= 25:
        # 20명 참여 + 21~25번 스택 (표시용, DB에서는 파기)
        playing = participants[:20]
        stack = participants[20:]
        extra = []
        if count > 20:
            db.remove_extra_participants(session_code, 20)
    elif 16 <= count <= 19:
        playing = participants[:10]
        stack = []
        extra = participants[10:]
        # ▼ 11번 이후 인원을 DB에서 파기
        db.remove_extra_participants(session_code, 10)
    elif 10 <= count <= 15:
        playing = participants[:10]
        stack = participants[10:]  # 11~15번 스택 (메모리에만 유지, 표시용)
        extra = []
        # ▼ 스택 인원도 DB에서 파기 (실제 게임 인원만 DB에 남김)
        if count > 10:
            db.remove_extra_participants(session_code, 10)
    else:
        # 이론적으론 도달 안 함
        playing = participants[:10]
        stack = []
        extra = []

    # 세션 상태를 'finalized'로 변경 (자동 취소 루프에서 제외)
    db.mark_scrim_finalized(session_code)

    # 결과 메시지 만들기
    embed = build_finalized_embed(session, playing, stack, extra, count, forced_by)
    view = _make_disabled_view()
    if msg:
        try:
            await msg.edit(embed=embed, view=view)
        except Exception as e:
            print(f"메시지 갱신 실패: {e}")

    # 안내 메시지
    if count == 30:
        await channel.send(
            f"🎉 `{session_code}` 모집 완료 — **30명 전원 참여!**\n"
            f"`!팀짜기 #{session_code}` 으로 세 게임 자동 분리를 진행해주세요."
        )
    elif count == 20:
        await channel.send(
            f"🎉 `{session_code}` 모집 완료 — **20명 전원 참여!**\n"
            f"`!팀짜기 #{session_code}` 으로 두 게임 자동 분리를 진행해주세요."
        )
    elif (20 <= count <= 25 or 10 <= count <= 15) and stack:
        stack_mentions = " ".join(f"<@{p['discord_id']}>" for p in stack)
        await channel.send(
            f"🎉 `{session_code}` 모집 완료 — **{len(playing)}명 참여 / {len(stack)}명 스택**\n"
            f"📌 **스택**: {stack_mentions}\n"
            f"`!팀짜기 #{session_code}` 으로 진행해주세요."
        )
    elif extra:  # 16~19명, 26~29명 — 파기된 인원
        extra_mentions = " ".join(f"<@{p['discord_id']}>" for p in extra)
        await channel.send(
            f"🎉 `{session_code}` 모집 완료 — **{len(playing)}명 참여 / {len(extra)}명 파기**\n"
            f"❌ **파기**: {extra_mentions}\n"
            f"`!팀짜기 #{session_code}` 으로 진행해주세요."
        )
    else:
        await channel.send(
            f"🎉 `{session_code}` 모집 완료 — **{len(playing)}명 참여**\n"
            f"`!팀짜기 #{session_code}` 으로 진행해주세요."
        )


def _make_disabled_view() -> discord.ui.View:
    """모든 버튼이 비활성화된 빈 View — 마감 후 동일 레이아웃 유지"""
    view = discord.ui.View()
    btn1 = discord.ui.Button(label="✋ 참여 (마감됨)",
                             style=discord.ButtonStyle.secondary, disabled=True, row=0)
    btn2 = discord.ui.Button(label="❌ 취소 (마감됨)",
                             style=discord.ButtonStyle.secondary, disabled=True, row=2)
    btn3 = discord.ui.Button(label="🔒 마감됨",
                             style=discord.ButtonStyle.secondary, disabled=True, row=2)
    view.add_item(btn1)
    view.add_item(btn2)
    view.add_item(btn3)
    return view


def build_finalized_embed(session, playing, stack, extra, total, forced_by=None) -> discord.Embed:
    """마감 후 결과 임베드"""
    code = session["session_code"]
    played = len(playing)

    if played == 30:
        title = f"🎉 내전 모집 마감 — `{code}` (30명 전원 참여)"
        color = 0x00CC88
    elif played == 20:
        if stack:
            title = f"🎉 내전 모집 마감 — `{code}` (참여 20명 + 스택 {len(stack)}명)"
        else:
            title = f"🎉 내전 모집 마감 — `{code}` (20명 전원 참여)"
        color = 0x00CC88
    elif played == 10:
        if stack:
            title = f"🎉 내전 모집 마감 — `{code}` (참여 10명 + 스택 {len(stack)}명)"
        else:
            title = f"🎉 내전 모집 마감 — `{code}` (10명 전원 참여)"
        color = 0x00CC88
    else:
        title = f"🎉 내전 모집 마감 — `{code}` (참여 {played}명)"
        color = 0x00CC88

    desc_lines = [f"총 신청 인원: **{total}명**"]
    if forced_by:
        desc_lines.append(f"마감자: <@{forced_by}>")

    embed = discord.Embed(title=title, description="\n".join(desc_lines), color=color, timestamp=datetime.now())

    # 참여 인원 (1~10번)
    if playing:
        lines = []
        for i, p in enumerate(playing, 1):
            via = "🔧" if p.get("joined_by") and p["joined_by"] != p["discord_id"] else "✋"
            lines.append(f"`{i:2d}.` {via} <@{p['discord_id']}>")
        embed.add_field(
            name=f"✅ 참여 ({len(playing)}명)",
            value="\n".join(lines), inline=False
        )

    # 스택 (11~15번)
    if stack:
        stack_mentions = " ".join(f"<@{p['discord_id']}>" for p in stack)
        embed.add_field(
            name=f"📌 스택 ({len(stack)}명)",
            value=stack_mentions, inline=False
        )

    # 무시된 인원 (16~19번 케이스에서 11~19번)
    if extra:
        extra_mentions = " ".join(f"<@{p['discord_id']}>" for p in extra)
        embed.add_field(
            name=f"➖ 미참여 ({len(extra)}명)",
            value=extra_mentions, inline=False
        )

    return embed


def build_scrim_embed(session: dict, participants: list, closed: bool = False,
                      cancelled: list = None) -> discord.Embed:
    code = session["session_code"]
    current = len(participants)
    max_p = session["max_players"]

    if closed or current >= max_p:
        color = 0x00CC88
        title = f"🔒 내전 모집 마감 — `{code}`"
    else:
        color = 0x5599FF
        title = f"📢 내전 모집 중 — `{code}`"

    embed = discord.Embed(
        title=title,
        description=f"**{current} / {max_p}** 명 참여",
        color=color,
        timestamp=datetime.now()
    )

    if participants:
        lines = []
        for i, p in enumerate(participants, 1):
            via = "🔧" if p.get("joined_by") and p["joined_by"] != p["discord_id"] else "✋"
            lines.append(f"`{i:2d}.` {via} <@{p['discord_id']}>")
        embed.add_field(name="✋ 참여자", value="\n".join(lines), inline=False)

    # 취소자 명단 (있는 경우만)
    if cancelled:
        lines = []
        for i, p in enumerate(cancelled, 1):
            lines.append(f"`{i:2d}.` <@{p['discord_id']}>")
        embed.add_field(
            name=f"❌ 취소자 ({len(cancelled)}명)",
            value="\n".join(lines),
            inline=False
        )

    embed.set_footer(text="✋=직접 참여 / 🔧=추가됨   |   참여/취소: 아래 버튼")
    return embed


@bot.command(name="내전시작", aliases=["scrimstart", "start"])
@staff_only()
async def cmd_scrim_start(ctx, *, args: str = ""):
    """
    !내전시작 #260522-01                  ← 빈 모집 시작 (최대 30명)
    !내전시작 #260522-01 @닉1 @닉2 ...     ← 멘션된 인원 자동 1번부터 참가
    """
    args = args.strip()
    if not args:
        await ctx.send(
            "❌ 사용법: `!내전시작 #YYMMDD-순번 [@디스코드유저 ...]`\n"
            "예시:\n"
            "  `!내전시작 #260601-01`              (빈 모집)\n"
            "  `!내전시작 #260601-01 @개프리 @칸나` (2명 자동 참가)"
        )
        return

    # 세션 코드는 첫 토큰
    tokens = args.split()
    session_code = tokens[0].lstrip("#").strip()
    if not session_code:
        await ctx.send("❌ 세션 코드가 필요합니다. 예: `!내전시작 #260601-01`")
        return

    # 멘션된 사용자 추출
    auto_members = ctx.message.mentions or []

    # 무조건 max 30명 (10/20/30명 자동 분할 지원)
    MAX_PLAYERS = 30

    # 세션 생성
    success = db.create_scrim_session(
        session_code=session_code,
        max_players=MAX_PLAYERS,
        created_by=str(ctx.author.id),
        channel_id=ctx.channel.id
    )
    if not success:
        await ctx.send(f"❌ 이미 존재하는 세션 코드입니다: `{session_code}`")
        return

    # 10초 카운트다운
    countdown_msg = await ctx.send(
        f"⏳ **`{session_code}` 내전 모집 시작 10초 전... (최대 30명)**"
    )
    await asyncio.sleep(10)

    # 자동 참가 처리 (멘션된 인원)
    auto_added = []
    for member in auto_members:
        name = member.display_name or member.name
        result = db.add_scrim_participant(
            session_code=session_code,
            discord_id=str(member.id),
            discord_name=name,
            joined_by=str(ctx.author.id)
        )
        if result["success"]:
            auto_added.append(member)

    # 모집 시작 메시지 + 버튼
    session = db.get_scrim_session(session_code)
    participants = db.get_scrim_participants(session_code)
    cancelled = db.get_scrim_cancelled(session_code)
    embed = build_scrim_embed(session, participants, cancelled=cancelled)
    view = ScrimJoinView(session_code)

    info_msg = (
        f"🎮 **`{session_code}` 내전 모집 시작! (최대 30명)**\n"
        f"✋ **참여하기**: 누구나 클릭 가능\n"
        f"🔒 **모집마감**: `{ROLE_STAFF}` 또는 `{ROLE_MANAGER}` 이상\n"
        f"⏱️ {SCRIM_SESSION_TIMEOUT_MIN}분 안에 마감되지 않으면 자동 취소됩니다."
    )
    if auto_added:
        names_str = " ".join(f"<@{m.id}>" for m in auto_added)
        info_msg += f"\n\n📋 자동 참가 등록: {names_str}"

    join_msg = await ctx.send(info_msg, embed=embed, view=view)
    db.set_scrim_message_id(session_code, join_msg.id)

    try:
        await countdown_msg.delete()
    except Exception:
        pass


@bot.command(name="내전추가", aliases=["scrimadd"])
@staff_only()
async def cmd_scrim_add(ctx, session_code_arg: str = None, *members: discord.Member):
    """
    !내전추가 #260522-01 @디스코드유저1 @디스코드유저2 ...
    → 외부에서 들어온 인원을 세션에 강제 추가
    """
    if not session_code_arg or not members:
        await ctx.send(
            "❌ 사용법: `!내전추가 #세션코드 @유저1 @유저2 ...`\n"
            "예: `!내전추가 #260522-01 @개프리 @칸나`"
        )
        return

    session_code = session_code_arg.strip("#").strip()
    session = db.get_scrim_session(session_code)
    if not session:
        await ctx.send(f"❌ 세션을 찾을 수 없습니다: `{session_code}`")
        return

    added = []
    skipped = []
    max_increased = False

    for member in members:
        result = db.add_scrim_participant(
            session_code=session_code,
            discord_id=str(member.id),
            discord_name=member.display_name,
            joined_by=str(ctx.author.id),
            force=True  # 마감 상태도 통과 + 정원 자동 증가
        )
        if result["success"]:
            added.append(member.display_name)
            if result.get("max_increased"):
                max_increased = True
        else:
            skipped.append(f"{member.display_name} ({result.get('reason', '')})")

    # 메시지 갱신
    if session.get("message_id"):
        try:
            channel = bot.get_channel(session["channel_id"])
            if channel:
                msg = await channel.fetch_message(session["message_id"])
                participants = db.get_scrim_participants(session_code)
                updated_session = db.get_scrim_session(session_code)
                is_full = len(participants) >= updated_session["max_players"]
                cancelled = db.get_scrim_cancelled(session_code)
                embed = build_scrim_embed(updated_session, participants, closed=is_full, cancelled=cancelled)
                if is_full:
                    view = discord.ui.View()
                    view.add_item(discord.ui.Button(label="🔒 모집 마감",
                                                    style=discord.ButtonStyle.secondary, disabled=True))
                    await msg.edit(embed=embed, view=view)
                else:
                    await msg.edit(embed=embed)
        except Exception as e:
            print(f"메시지 갱신 실패: {e}")

    # 응답
    response_parts = []
    if added:
        response_parts.append(f"✅ 추가됨: {', '.join(added)}")
    if max_increased:
        updated_session = db.get_scrim_session(session_code)
        response_parts.append(f"📈 정원이 자동으로 늘어났습니다 → 현재 정원: **{updated_session['max_players']}명**")
    if skipped:
        response_parts.append(f"⚠️ 제외됨: {', '.join(skipped)}")
    await ctx.send("\n".join(response_parts) or "변경 사항 없음")


@bot.command(name="내전참여자", aliases=["scrimlist"])
@staff_only()
async def cmd_scrim_list(ctx, session_code_arg: str = None):
    """!내전참여자 #260522-01 — 현재 참여자 목록"""
    if not session_code_arg:
        await ctx.send("❌ 사용법: `!내전참여자 #세션코드`")
        return

    session_code = session_code_arg.strip("#").strip()
    session = db.get_scrim_session(session_code)
    if not session:
        await ctx.send(f"❌ 세션을 찾을 수 없습니다: `{session_code}`")
        return

    participants = db.get_scrim_participants(session_code)
    cancelled = db.get_scrim_cancelled(session_code)
    embed = build_scrim_embed(session, participants, cancelled=cancelled,
                              closed=(session["status"] != "open"))
    await ctx.send(embed=embed)


# 기존 내전시작 마킹 기능은 !업로드알림으로 이름 변경
@bot.command(name="업로드알림", aliases=["markupload"])
@manager_only()
async def cmd_mark_upload(ctx):
    """리플레이 업로드 누락 감지용 마킹"""
    marking_id = db.mark_match_started(str(ctx.author.id), ctx.channel.id)
    await ctx.send(
        f"📌 업로드 알림 마킹 완료 (ID: {marking_id})\n"
        f"`{UPLOAD_REMINDER_HOURS}시간` 안에 리플레이를 업로드해주세요!"
    )


@bot.command(name="경기목록", aliases=["matches"])
@manager_only()
async def cmd_matches(ctx, limit: int = 10):
    """!경기목록 [숫자] — 최근 등록된 경기 목록"""
    matches = db.list_recent_matches(limit=limit)
    if not matches:
        await ctx.send("등록된 경기가 없습니다.")
        return

    embed = discord.Embed(
        title=f"📜 최근 경기 ({len(matches)}건)",
        color=0x5599FF
    )

    for m in matches:
        played = m["played_at"][:16].replace("T", " ") if m["played_at"] else "—"
        winner = "🔵 블루" if m["winning_team"] == "100" else "🔴 레드" if m["winning_team"] == "200" else "—"
        embed.add_field(
            name=f"🆔 `{m['match_id'][:30]}`",
            value=f"📅 {played}\n🏆 {winner} 승 | 👥 {m['player_count']}명",
            inline=False
        )

    embed.set_footer(text="삭제하려면: !경기삭제 매치ID")
    await ctx.send(embed=embed)


@bot.command(name="경기삭제", aliases=["delmatch"])
@manager_only()
async def cmd_delete_match(ctx, match_id: str = None):
    """!경기삭제 매치ID — 경기 1건 삭제 + 레이팅 롤백"""
    if not match_id:
        await ctx.send(
            "❌ 사용법: `!경기삭제 매치ID`\n"
            "매치ID는 `!경기목록` 명령어로 확인할 수 있습니다."
        )
        return

    # 미리보기
    summary = db.get_match_summary(match_id)
    if not summary:
        await ctx.send(f"❌ 매치ID `{match_id}`를 찾을 수 없습니다.")
        return

    # 확인 메시지
    preview = discord.Embed(
        title="⚠️ 정말 삭제하시겠어요?",
        description=f"매치 ID: `{match_id}`\n참여자 **{len(summary['players'])}명**의 레이팅이 롤백됩니다.",
        color=0xFFAA00
    )

    blue_lines = []
    red_lines = []
    for p in summary["players"]:
        line = f"{p['riot_name']} {p['rating_change']:+.1f}"
        if p["team"] == "100":
            blue_lines.append(line)
        else:
            red_lines.append(line)

    if blue_lines:
        preview.add_field(name="🔵 블루팀 (롤백량)", value="\n".join(blue_lines), inline=True)
    if red_lines:
        preview.add_field(name="🔴 레드팀 (롤백량)", value="\n".join(red_lines), inline=True)

    preview.set_footer(text="30초 안에 ✅ 반응을 눌러주세요 (취소: ❌)")

    confirm_msg = await ctx.send(embed=preview)
    await confirm_msg.add_reaction("✅")
    await confirm_msg.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author
                and reaction.message.id == confirm_msg.id
                and str(reaction.emoji) in ["✅", "❌"])

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await confirm_msg.edit(content="⏱️ 시간 초과 — 삭제 취소됨", embed=None)
        return

    if str(reaction.emoji) == "❌":
        await confirm_msg.edit(content="❌ 삭제 취소됨", embed=None)
        return

    # 실제 삭제 실행
    result = db.delete_match(match_id)

    if result["success"]:
        done_embed = discord.Embed(
            title="✅ 경기 삭제 완료",
            description=f"매치 ID: `{match_id}`\n{len(result['rolled_back'])}명의 레이팅이 롤백되었습니다.",
            color=0x00CC88
        )
        await confirm_msg.edit(embed=done_embed)
    else:
        await confirm_msg.edit(
            content=f"❌ 삭제 실패: {result.get('error', '알 수 없는 오류')}",
            embed=None
        )


@bot.command(name="전체등록삭제", aliases=["delallaliases"])
@admin_only()
async def cmd_delete_all_aliases(ctx):
    """!전체등록삭제 — 모든 클랜원 등록 정보 삭제 (경기 기록은 유지)"""
    preview = discord.Embed(
        title="⚠️ 정말 모든 클랜원 등록을 삭제하시겠어요?",
        description=(
            "**삭제될 것:**\n"
            "- 모든 클랜원 등록 정보 (닉네임, 점수, 포지션)\n\n"
            "**유지될 것:**\n"
            "- 과거 경기 기록 (matches)\n"
            "- 세션 기록\n\n"
            "_경기 기록까지 모두 지우려면 `!완전초기화`를 사용하세요._"
        ),
        color=0xFFAA00
    )
    preview.set_footer(text="30초 안에 ✅ 반응을 눌러주세요 (취소: ❌)")

    confirm = await ctx.send(embed=preview)
    await confirm.add_reaction("✅")
    await confirm.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author
                and reaction.message.id == confirm.id
                and str(reaction.emoji) in ["✅", "❌"])

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await confirm.edit(content="⏱️ 시간 초과 — 취소됨", embed=None)
        return

    if str(reaction.emoji) == "❌":
        await confirm.edit(content="❌ 취소됨", embed=None)
        return

    result = db.delete_all_aliases()
    if result["success"]:
        done = discord.Embed(
            title="✅ 클랜원 등록 삭제 완료",
            description=f"**{result['deleted_count']}명**의 등록 정보를 삭제했습니다.",
            color=0x00CC88
        )
        await confirm.edit(embed=done)
    else:
        await confirm.edit(content=f"❌ 실패: {result.get('error')}", embed=None)


@bot.command(name="세션삭제", aliases=["delscrim", "delsession"])
@staff_only()
async def cmd_delete_scrim(ctx, session_code: str = None):
    """
    !세션삭제 #260601-01
    → 특정 세션을 수동 삭제 (참가자, 팀짜기 옵션, 선택된 팀 모두 삭제)
    → 경기 기록은 유지됨
    """
    if not session_code:
        await ctx.send(
            "❌ 사용법: `!세션삭제 #세션코드`\n"
            "예: `!세션삭제 #260601-01`"
        )
        return

    session_code = session_code.lstrip("#").strip()
    session = db.get_scrim_session(session_code)
    if not session:
        await ctx.send(f"❌ 세션을 찾을 수 없습니다: `{session_code}`")
        return

    # 참가자 정보 조회 (미리보기용)
    participants = db.get_scrim_participants(session_code)
    selected = db.get_balance_option(session_code, 1) is not None

    # 미리보기 + 확인
    preview = discord.Embed(
        title=f"⚠️ 세션 삭제 확인 — `{session_code}`",
        description=(
            f"**현재 상태:**\n"
            f"- 참가자: {len(participants)}명\n"
            f"- 상태: `{session.get('status', 'unknown')}`\n"
            f"- 팀짜기: {'있음' if selected else '없음'}\n\n"
            f"**삭제되는 것:**\n"
            f"- 세션 + 참가자 + 팀짜기 옵션 + 선택된 팀\n\n"
            f"**유지되는 것:**\n"
            f"- 경기 기록 (matches)\n"
            f"- 레이팅 변동 이력"
        ),
        color=0xFFAA00
    )
    preview.set_footer(text="30초 안에 ✅ 반응을 눌러주세요 (취소: ❌)")

    confirm = await ctx.send(embed=preview)
    await confirm.add_reaction("✅")
    await confirm.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author
                and reaction.message.id == confirm.id
                and str(reaction.emoji) in ["✅", "❌"])

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await confirm.edit(content="⏱️ 시간 초과 — 취소됨", embed=None)
        return

    if str(reaction.emoji) == "❌":
        await confirm.edit(content="❌ 취소됨", embed=None)
        return

    result = db.delete_scrim_session(session_code)
    if result.get("success") or result is True:
        done = discord.Embed(
            title=f"✅ 세션 삭제 완료 — `{session_code}`",
            description=f"참가자 {len(participants)}명 및 관련 데이터가 모두 삭제되었습니다.",
            color=0x00CC88
        )
        await confirm.edit(embed=done)
    else:
        await confirm.edit(content=f"❌ 삭제 실패", embed=None)


@bot.command(name="완전초기화", aliases=["resetall"])
@admin_only()
async def cmd_reset_everything(ctx):
    """!완전초기화 — 모든 데이터 삭제 (등록 + 경기 + 세션 + 리플레이 기록)"""
    preview = discord.Embed(
        title="🚨🚨🚨 정말 모든 데이터를 초기화하시겠어요?",
        description=(
            "**이 작업은 되돌릴 수 없습니다.**\n\n"
            "**모두 삭제됩니다:**\n"
            "- 모든 클랜원 등록 정보\n"
            "- 모든 경기 기록 + 레이팅 이력\n"
            "- 모든 세션 + 참여자 + 팀짜기 옵션\n"
            "- 모든 누락 알림\n\n"
            "**완전한 백지 상태로 돌아갑니다.**"
        ),
        color=0xFF0000
    )
    preview.set_footer(text="30초 안에 ✅ 반응을 눌러주세요 (취소: ❌)")

    confirm = await ctx.send(embed=preview)
    await confirm.add_reaction("✅")
    await confirm.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author
                and reaction.message.id == confirm.id
                and str(reaction.emoji) in ["✅", "❌"])

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await confirm.edit(content="⏱️ 시간 초과 — 취소됨", embed=None)
        return

    if str(reaction.emoji) == "❌":
        await confirm.edit(content="❌ 취소됨", embed=None)
        return

    result = db.reset_everything()
    if result["success"]:
        lines = []
        total = 0
        for table, count in result["deleted"].items():
            if isinstance(count, int) and count > 0:
                lines.append(f"  • {table}: {count}건")
                total += count
        done = discord.Embed(
            title="✅ 완전 초기화 완료",
            description=(
                f"총 **{total}건**의 데이터가 삭제되었습니다.\n\n"
                + ("\n".join(lines) if lines else "_(삭제된 데이터 없음)_")
            ),
            color=0x00CC88
        )
        await confirm.edit(embed=done)
    else:
        await confirm.edit(content=f"❌ 실패: {result.get('error')}", embed=None)


@bot.command(name="전체경기삭제", aliases=["delallmatches"])
@admin_only()
async def cmd_delete_all_matches(ctx):
    """!전체경기삭제 — 모든 경기 기록 삭제 + 레이팅 초기화"""
    preview = discord.Embed(
        title="⚠️⚠️⚠️ 정말로 모든 경기를 삭제하시겠어요?",
        description=(
            "**이 작업은 되돌릴 수 없습니다.**\n\n"
            "- 모든 경기 기록 삭제\n"
            "- 모든 클랜원의 레이팅을 **등록 시 입력한 시작점수**로 복원\n"
            "- 승/패/연승 카운트 모두 초기화\n\n"
            "클랜원 등록 정보(닉네임, 포지션, 시작점수)는 유지됩니다."
        ),
        color=0xFF4444
    )
    preview.set_footer(text="30초 안에 ✅ 반응을 눌러주세요 (취소: ❌)")

    confirm_msg = await ctx.send(embed=preview)
    await confirm_msg.add_reaction("✅")
    await confirm_msg.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author
                and reaction.message.id == confirm_msg.id
                and str(reaction.emoji) in ["✅", "❌"])

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await confirm_msg.edit(content="⏱️ 시간 초과 — 삭제 취소됨", embed=None)
        return

    if str(reaction.emoji) == "❌":
        await confirm_msg.edit(content="❌ 삭제 취소됨", embed=None)
        return

    result = db.delete_all_matches()

    if result["success"]:
        done_embed = discord.Embed(
            title="✅ 전체 경기 삭제 완료",
            description=f"**{result['affected_players']}명**의 레이팅이 초기 점수로 복원되었습니다.",
            color=0x00CC88
        )
        await confirm_msg.edit(embed=done_embed)
    else:
        await confirm_msg.edit(
            content=f"❌ 삭제 실패: {result.get('error', '알 수 없는 오류')}",
            embed=None
        )


@bot.command(name="누락확인", aliases=["pending"])
@manager_only()
async def cmd_pending(ctx):
    """업로드 안 된 내전 마킹 확인"""
    pending = db.get_pending_uploads(unnotified_only=False)
    if not pending:
        await ctx.send("✅ 누락 알림이 없습니다!")
        return

    embed = discord.Embed(
        title="⚠️ 리플레이 업로드 누락",
        color=0xFFAA00,
        description=(
            f"총 {len(pending)}건의 마킹이 남아있습니다.\n"
            "삭제: `!누락삭제 ID` 또는 `!누락초기화`"
        )
    )

    for p in pending[:10]:
        started = datetime.fromisoformat(p["started_at"]).strftime("%m-%d %H:%M")
        embed.add_field(
            name=f"ID `{p['id']}` | {started}",
            value=f"마킹: <@{p['started_by']}>",
            inline=True
        )

    await ctx.send(embed=embed)


@bot.command(name="누락삭제", aliases=["dismisspending"])
@manager_only()
async def cmd_dismiss_pending(ctx, marking_id: int = None):
    """!누락삭제 ID — 누락 알림 1건 삭제"""
    if marking_id is None:
        await ctx.send(
            "❌ 사용법: `!누락삭제 ID`\n"
            "ID는 `!누락확인`으로 확인할 수 있습니다."
        )
        return

    if db.delete_pending_upload(marking_id):
        await ctx.send(f"✅ 누락 알림 ID `{marking_id}` 삭제 완료")
    else:
        await ctx.send(f"❌ ID `{marking_id}`를 찾을 수 없습니다")


@bot.command(name="누락초기화", aliases=["clearpending"])
@manager_only()
async def cmd_clear_pending(ctx):
    """모든 누락 알림 일괄 삭제"""
    pending = db.get_pending_uploads(unnotified_only=False)
    if not pending:
        await ctx.send("✅ 삭제할 누락 알림이 없습니다.")
        return

    # 확인 메시지
    confirm = await ctx.send(
        f"⚠️ **{len(pending)}건의 누락 알림을 모두 삭제할까요?**\n"
        f"30초 안에 ✅ 반응을 눌러주세요."
    )
    await confirm.add_reaction("✅")
    await confirm.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author
                and reaction.message.id == confirm.id
                and str(reaction.emoji) in ["✅", "❌"])

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await confirm.edit(content="⏱️ 시간 초과 — 취소됨")
        return

    if str(reaction.emoji) == "❌":
        await confirm.edit(content="❌ 취소됨")
        return

    count = db.clear_all_pending_uploads()
    await confirm.edit(content=f"✅ 누락 알림 **{count}건** 전체 삭제 완료")


# ============================================================
# 명령어 — 팀 자동 구성
# ============================================================

@bot.command(name="팀짜기", aliases=["team", "balance", "특별팀짜기", "specialteam"])
@staff_only()
async def cmd_team(ctx, *, args: str = ""):
    """
    !팀짜기 #260522-01           → 일반 모드 (메인 우선)
    !특별팀짜기 #260522-01       → 특별내전 (서브 포지션으로만 팀 구성)
    """
    # 특별 모드 감지 (alias로 호출됐는지)
    is_special = ctx.invoked_with in ("특별팀짜기", "specialteam")

    args = args.strip()
    if not args:
        if is_special:
            await ctx.send(
                "❌ 사용법: `!특별팀짜기 #세션코드`\n"
                "예: `!특별팀짜기 #260522-01`\n"
                "_※ 모든 참가자가 서브 포지션으로만 게임_"
            )
        else:
            await ctx.send(
                "❌ 사용법: `!팀짜기 #세션코드`\n"
                "예: `!팀짜기 #260522-01`"
            )
        return

    session_code = args.strip("#").strip()
    session = db.get_scrim_session(session_code)
    if not session:
        await ctx.send(f"❌ 세션을 찾을 수 없습니다: `{session_code}`")
        return

    # 참여자 목록
    all_participants = db.get_scrim_participants(session_code)
    total_count = len(all_participants)

    # 인원수별 처리 기준:
    #  - 정확히 10명          → !팀짜기 진행
    #  - 11~15명             → 1~10번만 (11~15번은 스택)
    #  - 16~19명             → 모집마감 시점에 11번 이후 파기되어 10명만 남음
    #  - 정확히 20명          → 두 게임 분할
    #  - 21~25명             → 20명만 (21~25번은 스택)
    #  - 26~29명             → 모집마감 시점에 21번 이후 파기되어 20명만 남음
    #  - 정확히 30명          → 세 게임 분할
    if total_count < 10:
        await ctx.send(
            f"❌ 팀짜기는 **최소 10명**이 필요합니다.\n"
            f"현재 참여자: **{total_count}명**"
        )
        return

    if total_count == 30:
        participants = all_participants
        stack_or_extra = []
    elif 20 <= total_count <= 25:
        # 20명 → 그대로 / 21~25명 → 처음 20명 + 스택
        participants = all_participants[:20]
        stack_or_extra = all_participants[20:]
    elif 10 <= total_count <= 15:
        # 10명 → 그대로 / 11~15명 → 처음 10명 + 스택
        participants = all_participants[:10]
        stack_or_extra = all_participants[10:]
    else:
        # 16~19명, 26~29명은 이미 모집마감 시 파기되었으니 도달 불가
        await ctx.send(
            f"❌ 예상치 못한 인원수: **{total_count}명**\n"
            f"모집마감을 다시 진행해주세요."
        )
        return

    # 등록된 클랜원 정보 가져오기
    # 자동 매칭 후보 = 본계정만 (부계정으로 잘못 매칭되는 것 방지)
    all_aliases = db.list_all_aliases(include_subs=False)
    if not all_aliases:
        await ctx.send("❌ 등록된 클랜원이 없습니다. `!등록` 명령어로 먼저 등록해주세요.")
        return

    # 디스코드 닉네임 → 라이엇 닉네임 매칭
    # 1단계: 수동 매핑 먼저 확인 (영구 매핑된 사용자는 자동 매칭 안 거침)
    from config import GUEST_TAG, is_guest_name
    discord_users = []
    pre_matched = []  # 수동 매핑된 사용자 + 게스트

    for p in participants:
        # ===== 게스트 처리 (discord_id가 'guest_' 로 시작) =====
        if p["discord_id"].startswith("guest_") or is_guest_name(p["discord_name"]):
            # 게스트는 discord_name이 곧 라이엇 닉
            guest_alias = db.find_alias(p["discord_name"], GUEST_TAG)
            if guest_alias:
                pre_matched.append({
                    "discord": {"discord_id": p["discord_id"], "discord_name": p["discord_name"]},
                    "player": guest_alias,
                    "score": 1.0,
                    "method": "🎫 게스트"
                })
                continue
            else:
                # 게스트 등록이 사라진 경우 — 매칭 실패
                discord_users.append({"discord_id": p["discord_id"], "discord_name": p["discord_name"]})
                continue

        link = db.get_discord_link(p["discord_id"])
        if link:
            # 영구 매핑이 부계정을 가리키면 본계정으로 자동 변환
            resolved = db.resolve_to_main(link["riot_name"], link["riot_tag"])
            target_name = resolved["riot_name"] if resolved else link["riot_name"]
            target_tag  = resolved["riot_tag"]  if resolved else link["riot_tag"]

            # 매핑된 alias 찾기 (본계정만 후보에 있으므로 본계정과 비교)
            for alias in all_aliases:
                if alias["riot_name"] == target_name and alias["riot_tag"] == target_tag:
                    pre_matched.append({
                        "discord": {"discord_id": p["discord_id"], "discord_name": p["discord_name"]},
                        "player": alias,
                        "score": 1.0,
                        "method": "수동 매핑 (저장됨)"
                    })
                    break
            else:
                # 매핑된 라이엇 닉이 더이상 등록 안 되어 있으면 자동 매칭으로 폴백
                discord_users.append({"discord_id": p["discord_id"], "discord_name": p["discord_name"]})
        else:
            discord_users.append({"discord_id": p["discord_id"], "discord_name": p["discord_name"]})

    # 수동 매핑된 라이엇 인원은 자동 매칭 후보에서 제외
    used_aliases = {(m["player"]["riot_name"], m["player"]["riot_tag"]) for m in pre_matched}
    remaining_aliases = [a for a in all_aliases
                         if (a["riot_name"], a["riot_tag"]) not in used_aliases]

    # 2단계: 나머지는 자동 매칭
    match_result = match_discord_users_to_players(discord_users, remaining_aliases, min_score=0.55)
    match_result["matched"].extend(pre_matched)

    if match_result["unmatched"]:
        # 매칭 안 된 사람마다 가장 가까웠던 후보 3명 표시
        from nickname_matcher import score_pair
        lines = []
        for u in match_result["unmatched"]:
            # 매칭 안 된 사람의 점수 후보 계산
            scored = []
            for p in all_aliases:
                score, method = score_pair(u["discord_name"], p["riot_name"], p.get("riot_tag", ""))
                if score > 0.3:  # 최소 점수
                    scored.append((p, score, method))
            scored.sort(key=lambda x: x[1], reverse=True)

            line = f"• `{u['discord_name']}` (<@{u['discord_id']}>)"
            if scored:
                top3 = scored[:3]
                cand_str = " / ".join(
                    f"`{p['riot_name']}#{p['riot_tag']}` ({int(s*100)}%)"
                    for p, s, m in top3
                )
                line += f"\n  → 가까운 후보: {cand_str}"
            lines.append(line)

        await ctx.send(
            f"❌ 다음 인원의 라이엇 닉네임을 찾지 못했습니다:\n"
            + "\n".join(lines)
            + "\n\n💡 디스코드 닉네임을 라이엇 닉네임과 비슷하게 맞추거나, "
              "`!등록`으로 새로 등록해주세요."
        )
        return

    # 매칭 결과 미리보기 (낮은 점수가 있으면 알려주기)
    low_score_matches = [m for m in match_result["matched"] if m["score"] < 0.85]
    if low_score_matches:
        warn_lines = []
        for m in low_score_matches:
            warn_lines.append(
                f"`{m['discord']['discord_name']}` → `{m['player']['riot_name']}#{m['player']['riot_tag']}` "
                f"({m['method']})"
            )
        warn_embed = discord.Embed(
            title="⚠️ 닉네임 매칭 확인 필요",
            description="아래 매칭이 정확한지 확인해주세요:\n\n" + "\n".join(warn_lines),
            color=0xFFAA00
        )
        await ctx.send(embed=warn_embed)

    # 팀짜기용 플레이어 데이터 구성
    players = []
    for m in match_result["matched"]:
        p = m["player"]
        # 최신 rating 조회 (player_aliases의 initial_rating이 아닌 players의 현재 rating)
        stats = db.get_player_stats(p["riot_name"])
        current_rating = stats["rating"] if stats else p.get("initial_rating", DEFAULT_RATING)

        # 특별 모드: main_position 비우기 → 등록된 서브 포지션만 사용
        # (메인 자리에 못 가니까 본인 메인이 아닌 서브 자리로만 배정됨)
        if is_special:
            main_pos = ""
            sub_pos = list(p.get("sub_positions", []))  # 메인 추가 X (진짜 서브만)
        else:
            main_pos = p.get("main_position", "")
            sub_pos = p.get("sub_positions", [])

        players.append({
            "riot_name": p["riot_name"],
            "riot_tag":  p["riot_tag"],
            "discord_id": m["discord"]["discord_id"],
            "discord_name": m["discord"]["discord_name"],
            "rating": current_rating,
            "main_position": main_pos,
            "sub_positions": sub_pos,
            "sub_mults": p.get("sub_mults", [None] * 4)
        })

    try:
        if len(players) == 10:
            # ===== 10명 — 1,2안 (기존) + 3안 (1,2안과 다른 구성) =====
            # 1,2안: 점수 낮은 사람 메인 우선 보너스 적용
            # 특별 모드: 비등록 포지션 금지
            results_normal = auto_balance(players, top_n=2,
                                          use_low_main_bonus=True,
                                          forbid_off=is_special)

            if not results_normal:
                if is_special:
                    await ctx.send(
                        "❌ 특별내전 팀 구성 불가\n"
                        "참가자들의 서브 포지션이 부족해서 비등록 자리 없이는 5:5 매치가 안 됩니다.\n"
                        "_(서브 포지션을 더 등록한 인원이 필요합니다)_"
                    )
                else:
                    await ctx.send("❌ 적절한 팀 구성을 찾을 수 없습니다.")
                return

            # 1,2안 팀 분할을 제외 목록에 추가
            from team_balance import get_split_key, get_red_split_key
            exclude = set()
            for r in results_normal[:2]:
                exclude.add(get_split_key(r))
                # 대칭 (blue↔red 교환)도 같은 분할이므로 추가
                exclude.add(get_red_split_key(r))

            # 3안: 보너스 제외 + 1,2안과 다른 팀 구성
            results_no_bonus = auto_balance(
                players, top_n=1, use_low_main_bonus=False,
                exclude_splits=exclude, forbid_off=is_special
            )

            # 만약 무보너스 알고리즘으로 다른 게 안 나오면, 보너스 모드로 다음 후보 시도
            if not results_no_bonus:
                results_no_bonus = auto_balance(
                    players, top_n=1, use_low_main_bonus=True,
                    exclude_splits=exclude, forbid_off=is_special
                )

            # 그래도 못 찾으면 기존 동작 (특별 모드여도 일반 사용)
            if not results_no_bonus:
                results_no_bonus = auto_balance(players, top_n=1,
                                                use_low_main_bonus=False,
                                                forbid_off=is_special)

            # 3개 합치기 — 1, 2안은 기존 / 3안은 무보너스 (혹은 다른 조합)
            all_three = results_normal[:2] + results_no_bonus[:1]

            # DB 저장 (팀선택 시 사용)
            db.save_balance_options(session_code, all_three)

            if is_special:
                # 특별내전: SPECIAL_SESSIONS 마킹 + 1시간 자동 파기
                SPECIAL_SESSIONS.add(session_code)
                asyncio.create_task(
                    auto_expire_special_session(session_code, ctx.channel)
                )
                await ctx.send(
                    f"🌟 **`{session_code}` 특별내전 팀 구성 — 3개 후보**\n"
                    f"_서브 포지션 전용 — 점수 영향 없는 이벤트성 내전_\n\n"
                    f"⚠️ **리플레이 등록 안 됨 (점수 반영 X)**\n"
                    f"⏱️ **1시간 후 세션 자동 파기**\n"
                    f"👇 아래 안 중 하나로 게임 진행하세요!"
                )
            else:
                await ctx.send(
                    f"⚖️ **`{session_code}` 자동 팀 구성 — 3개 후보**\n"
                    f"`#1` `#2` 안: 낮은 점수자 메인 우선 알고리즘 적용\n"
                    f"`#3` 안: 1·2안과 다른 팀 구성 (대안 제시)\n"
                    f"👇 아래 버튼으로 선택하세요."
                )

            for idx, result in enumerate(all_three, 1):
                # 3안 표시는 살짝 다르게
                label = f"#{idx}안" + (" (대안)" if idx == 3 else "")
                embed = build_balance_embed(result, idx, session_code, 3,
                                             label=label, is_special=is_special)
                await ctx.send(embed=embed)

            # 팀선택 버튼 메시지 (마지막에) - 특별 모드는 선택 의미 없으니 생략
            if not is_special:
                select_view = TeamSelectView(session_code, num_options=3)
                await ctx.send(
                    "**🎯 위 안 중 하나를 선택해주세요** (스태프/운영진만 가능)",
                    view=select_view
                )

        else:
            # ===== 20명 또는 30명 — 점수 상위/중위/하위로 그룹 분할 =====
            # - 비슷한 점수대끼리 매칭 → 각 그룹 안에서 밸런스
            # - 20/30명은 메인 배치 최대화 우선 (prioritize_main=True)
            # - 저점수자 메인 우선 보너스 삭제 (use_low_main_bonus=False)
            num_players = len(players)
            num_groups = 2 if num_players == 20 else 3  # 20→2게임, 30→3게임

            groups = split_by_rating_tier(players, num_groups)  # [상위10, (중위10,) 하위10]
            group_labels = ["1번방 (상위)", "2번방 (하위)"] if num_groups == 2 else \
                           ["1번방 (상위)", "2번방 (중위)", "3번방 (하위)"]

            # 각 그룹의 discord_id 목록
            group_discord_ids = [
                [p["discord_id"] for p in g if p.get("discord_id")]
                for g in groups
            ]

            # 세션 분리 — 첫 그룹은 원본에 유지, 나머지 그룹은 새 세션으로 이동
            # 30명이면 두 번 분리 필요
            all_session_codes = [session_code]

            # 원본에서 그룹2+3의 인원을 새 세션1로 이동
            remaining_to_move = []
            for g_ids in group_discord_ids[1:]:
                remaining_to_move.extend(g_ids)

            if remaining_to_move:
                new_code_1 = db.split_session_for_20_players(
                    session_code, remaining_to_move, str(ctx.author.id)
                )
                if not new_code_1:
                    await ctx.send("❌ 세션 분리 실패 — 새 세션을 생성할 수 없습니다.")
                    return
                all_session_codes.append(new_code_1)

            # 30명이면 새 세션1에서 그룹3을 다시 새 세션2로 분리
            if num_groups == 3 and len(all_session_codes) == 2:
                new_code_2 = db.split_session_for_20_players(
                    all_session_codes[1], group_discord_ids[2], str(ctx.author.id)
                )
                if not new_code_2:
                    await ctx.send("❌ 세션 분리 실패 — 3번방 세션 생성 실패.")
                    return
                all_session_codes.append(new_code_2)

            # 평균 점수 계산
            group_avgs = [sum(p["rating"] for p in g) / 10 for g in groups]

            # 알림 메시지 조립
            msg_lines = [f"⚖️ **{num_players}명 균형 분배 — 세션 자동 분리**"]
            for i, (label, code, avg) in enumerate(zip(group_labels, all_session_codes, group_avgs)):
                emoji = ["🏟️", "🏟️", "🏟️"][i]
                msg_lines.append(f"{emoji} **{label}**: `{code}` (평균 ⭐{avg:.0f})")
            msg_lines.append("")
            msg_lines.append("_리플레이 등록은 각 방의 세션 코드에 맞춰 진행해주세요:_")
            for code in all_session_codes:
                msg_lines.append(f"  `!리플레이등록 #{code}`")
            await ctx.send("\n".join(msg_lines))

            # 각 그룹별 팀 구성 (메인 우선 알고리즘)
            for room_num, (label, group, room_code) in enumerate(
                zip(group_labels, groups, all_session_codes), 1
            ):
                game_results = auto_balance(
                    group, top_n=1,
                    use_low_main_bonus=False,  # 저점수자 메인 우선 보너스 삭제
                    prioritize_main=True       # 메인 배치 최대화
                )
                if not game_results:
                    await ctx.send(f"❌ {label} 팀 구성 실패")
                    continue
                result = game_results[0]

                # 각 세션에 팀 구성 저장 + 자동 선택
                db.save_balance_options(room_code, [result])
                db.select_team_composition(room_code, 1, str(ctx.author.id))

                embed = build_balance_embed(result, room_num, room_code, 2,
                                            label=f"🏟️ {label}")
                embed.title = f"🏟️ {label} — `{room_code}`"
                await ctx.send(embed=embed)

            # 🚫 오늘의 글로벌밴 자동 첨부 (모든 게임 공통)
            try:
                bans_info = get_active_bans()
                if bans_info and bans_info.get("mode") != "none" and bans_info.get("champions"):
                    ban_embed = build_global_bans_embed(bans_info)
                    await ctx.send(embed=ban_embed)
            except Exception as e:
                print(f"[TEAM-MULTI-BAN-EMBED] 글로벌밴 첨부 실패: {e}")
    except ValueError as e:
        await ctx.send(f"❌ {e}")
        return


def build_balance_embed(result: dict, option_num: int, session_code: str, total: int,
                       label: str = None, is_special: bool = False) -> discord.Embed:
    """팀짜기 결과 임베드 생성"""
    from team_balance import get_position_multiplier, get_position_label

    color_map = {1: 0xFFD700, 2: 0xC0C0C0, 3: 0xCD7F32}
    if is_special:
        color_map = {1: 0xFF66CC, 2: 0xCC66FF, 3: 0x9966FF}

    title_prefix = "🌟 특별내전 " if is_special else "⚖️ "
    title_text = label or f"#{option_num}안"

    main_count = result['blue']['main_count'] + result['red']['main_count']
    desc_lines = [
        f"**유효 점수차**: {result['effective_diff']:.0f} (원본 점수차: {result['rating_diff']:.0f})"
    ]
    if is_special:
        desc_lines.append(f"_🌟 서브 포지션 전용 모드 — 메인 미배정 정상_")
    else:
        desc_lines.append(f"배치 적합도: {main_count}/10 메인 배치")

    embed = discord.Embed(
        title=f"{title_prefix}{title_text} — `{session_code}`",
        description="\n".join(desc_lines),
        color=color_map.get(option_num, 0x5599FF)
    )

    for team_name, team_data in [("🔵 블루팀 (강팀)", result["blue"]), ("🔴 레드팀", result["red"])]:
        lines = []
        for pos in VALID_POSITIONS:
            player = team_data["assignment"].get(pos)
            if not player:
                continue
            pos_emoji = POSITION_EMOJI[pos]

            label = get_position_label(player, pos)
            mult = get_position_multiplier(player, pos)
            eff_rating = player["rating"] * mult

            if label == "메인":
                pos_mark = "✅"
            elif label.startswith("서브"):
                pos_mark = "🔹"
            else:
                pos_mark = "⚠️"

            mention = f" <@{player['discord_id']}>" if player.get("discord_id") else ""

            lines.append(
                f"{pos_emoji} {pos_mark} **{player['riot_name']}**{mention} "
                f"⭐{player['rating']:.0f}×{int(mult*100)}%={eff_rating:.0f} ({label})"
            )

        eff_total = sum(
            get_position_multiplier(team_data["assignment"][pos], pos) *
            team_data["assignment"][pos]["rating"]
            for pos in VALID_POSITIONS if pos in team_data["assignment"]
        )

        embed.add_field(
            name=f"{team_name} 유효 ⭐{eff_total:.0f}",
            value="\n".join(lines) or "—",
            inline=False
        )

    if option_num == total:
        embed.set_footer(text=f"선택: !팀선택 #{session_code} #번호")

    return embed


@bot.command(name="매칭", aliases=["mappings"])
@manager_only()
async def cmd_link_list(ctx):
    """수동 매핑된 디스코드↔라이엇 목록 조회"""
    links = db.list_discord_links()
    if not links:
        await ctx.send("등록된 수동 매핑이 없습니다.")
        return

    embed = discord.Embed(
        title=f"🔗 수동 닉네임 매핑 ({len(links)}건)",
        color=0x5599FF
    )

    for link in links[:25]:
        embed.add_field(
            name=f"<@{link['discord_id']}>",
            value=f"→ `{link['riot_name']}#{link['riot_tag']}`",
            inline=True
        )

    embed.set_footer(text="수정: !매칭추가 @유저 닉#태그 / 삭제: !매칭삭제 @유저")
    await ctx.send(embed=embed)


@bot.command(name="매칭테스트", aliases=["matchtest"])
@manager_only()
async def cmd_match_test(ctx, member: discord.Member = None):
    """
    !매칭테스트 @디스코드유저
    → 이 유저가 등록된 어떤 라이엇 닉과 매칭되는지 점수 모두 확인
    """
    if not member:
        await ctx.send(
            "❌ 사용법: `!매칭테스트 @디스코드유저`\n"
            "→ 그 유저의 디스코드 닉네임과 모든 등록 인원의 매칭 점수를 확인합니다."
        )
        return

    from nickname_matcher import score_pair, normalize_for_match

    display_name = member.display_name or member.name
    all_aliases = db.list_all_aliases()

    if not all_aliases:
        await ctx.send("❌ 등록된 클랜원이 없습니다.")
        return

    # 1) 영구 매핑 확인
    link = db.get_discord_link(str(member.id))

    # 2) 모든 매칭 점수 계산
    scored = []
    for a in all_aliases:
        score, method = score_pair(display_name, a["riot_name"], a["riot_tag"])
        scored.append((a, score, method))
    scored.sort(key=lambda x: x[1], reverse=True)

    # 디스코드 닉 디버그 정보
    raw_bytes = display_name.encode("utf-8")
    norm = normalize_for_match(display_name)

    embed = discord.Embed(
        title=f"🔍 매칭 테스트 — {member.mention}",
        color=0x5599FF,
        description=(
            f"**디스코드 닉네임**: `{display_name}`\n"
            f"**바이트 수**: {len(raw_bytes)} bytes\n"
            f"**정규화 결과**: `{norm}`\n"
            f"**문자 코드**: " + " ".join(f"{ord(c):04X}" for c in display_name)
        )
    )

    # 영구 매핑 정보
    if link:
        embed.add_field(
            name="🔗 영구 매핑 등록됨",
            value=f"→ `{link['riot_name']}#{link['riot_tag']}`",
            inline=False
        )

    # 상위 5개 매칭 점수
    top_lines = []
    for a, score, method in scored[:5]:
        emoji = "✅" if score >= 0.85 else "⚠️" if score >= 0.55 else "❌"
        top_lines.append(
            f"{emoji} `{a['riot_name']}#{a['riot_tag']}` — **{int(score*100)}%** ({method})"
        )

    embed.add_field(
        name="📊 매칭 점수 (상위 5명)",
        value="\n".join(top_lines) or "_매칭 후보 없음_",
        inline=False
    )

    embed.add_field(
        name="📌 매칭 임계값",
        value="**55% 이상**일 때만 자동 매칭됨\n_그 이하면 미매칭으로 처리_",
        inline=False
    )

    await ctx.send(embed=embed)


@bot.command(name="매핑리셋", aliases=["resetmapping", "재매핑"])
@manager_only()
async def cmd_reset_mapping(ctx, *, name: str = None):
    """
    !매핑리셋 닉네임
    → 잘못된 PUUID 매핑을 초기화 (100점 등록 오류 등 복구용)

    처리:
      1. alias의 puu_id → NULL 리셋
      2. 그 PUUID로 잘못 등록된 players 데이터 삭제
      3. 매치 이력(match_players)은 유지 (통계 손실 방지)

    다음 리플레이 등록 시 정규화 매칭으로 정상 alias에 자동 연결됨.
    """
    if not name:
        await ctx.send(
            "❌ 사용법: `!매핑리셋 닉네임`\n"
            "예: `!매핑리셋 꼬 꼬`\n"
            "_잘못된 PUUID 매핑을 리셋해서 다음 리플레이 등록 시 정상 매칭되도록 합니다._"
        )
        return

    name = name.strip()
    # # 있으면 닉만 추출
    if "#" in name:
        name = name.split("#")[0].strip()

    # 정규화로 alias 검색
    from config import normalize_nick
    target_norm = normalize_nick(name)
    all_aliases = db.list_all_aliases(include_subs=True)
    matched = None
    for a in all_aliases:
        if normalize_nick(a["riot_name"]) == target_norm:
            matched = a
            break

    if not matched:
        await ctx.send(f"❌ `{name}` alias를 찾을 수 없습니다.")
        return

    riot_name = matched["riot_name"]
    riot_tag = matched["riot_tag"]
    current_puu_id = matched.get("puu_id")

    # 현재 상태 확인
    conn = db.get_conn()
    c = conn.cursor()

    # 그 puu_id로 등록된 player 정보
    player_row = None
    if current_puu_id:
        player_row = c.execute("""
            SELECT rating, wins, losses FROM players WHERE puu_id = ?
        """, (current_puu_id,)).fetchone()
    conn.close()

    # 확인 메시지
    info_lines = [
        f"**대상 alias**: `{riot_name}#{riot_tag}` (initial {matched.get('initial_rating', '?')}점)",
        f"**현재 매핑된 PUUID**: `{current_puu_id or '없음'}`",
    ]
    if player_row:
        info_lines.append(f"**players 데이터**: {player_row[0]}점, {player_row[1]}승 {player_row[2]}패")
    else:
        info_lines.append("**players 데이터**: 없음")

    info_lines.append("")
    info_lines.append("**다음 작업을 수행합니다:**")
    info_lines.append("1. alias의 puu_id → NULL 리셋")
    if current_puu_id and player_row:
        info_lines.append(f"2. players에서 puu_id `{current_puu_id[:20]}...` 삭제")
    info_lines.append("3. 매치 이력(match_players)은 유지")
    info_lines.append("")
    info_lines.append("**다음 리플레이 등록 시** 정규화 매칭으로 이 alias에 자동 재연결됩니다.")
    info_lines.append("")
    info_lines.append("⚠️ 진행하려면 30초 안에 ✅ 클릭")

    embed = discord.Embed(
        title="🔄 매핑 리셋 확인",
        description="\n".join(info_lines),
        color=0xFF9900,
    )
    msg = await ctx.send(embed=embed)
    await msg.add_reaction("✅")
    await msg.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author and str(reaction.emoji) in ["✅", "❌"]
                and reaction.message.id == msg.id)

    try:
        reaction, _ = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await ctx.send("⏱️ 시간 초과 — 매핑 리셋 취소됨")
        return

    if str(reaction.emoji) == "❌":
        await ctx.send("❌ 매핑 리셋 취소됨")
        return

    # 실행
    conn = db.get_conn()
    c = conn.cursor()
    try:
        # 1. alias의 puu_id NULL 리셋
        c.execute("""
            UPDATE player_aliases SET puu_id = NULL
            WHERE riot_name = ? AND riot_tag = ?
        """, (riot_name, riot_tag))
        alias_updated = c.rowcount

        # 2. players에서 삭제 (있을 때만)
        players_deleted = 0
        if current_puu_id:
            c.execute("DELETE FROM players WHERE puu_id = ?", (current_puu_id,))
            players_deleted = c.rowcount

        conn.commit()

        result_embed = discord.Embed(
            title="✅ 매핑 리셋 완료",
            color=0x00CC88,
        )
        result_embed.add_field(name="alias puu_id 리셋", value=f"{alias_updated}건", inline=True)
        result_embed.add_field(name="players 삭제", value=f"{players_deleted}건", inline=True)
        result_embed.add_field(
            name="다음 단계",
            value=(
                "다음 리플레이 등록 시 자동으로:\n"
                f"→ `{riot_name}#{riot_tag}` alias에 새 PUUID 매핑\n"
                f"→ initial {matched.get('initial_rating', '?')}점부터 정상 시작"
            ),
            inline=False,
        )
        await ctx.send(embed=result_embed)
    except Exception as e:
        conn.rollback()
        await ctx.send(f"❌ 실행 실패: {e}")
    finally:
        conn.close()


@bot.command(name="디버그", aliases=["debug", "rawdata"])
@manager_only()
async def cmd_debug_player(ctx, *, name: str = None):
    """
    !디버그 닉네임
    → DB의 player_aliases + players 테이블 raw 데이터 조회
    """
    if not name:
        await ctx.send("❌ 사용법: `!디버그 닉네임`")
        return

    import sqlite3
    conn = sqlite3.connect("clan_bot.db")
    c = conn.cursor()

    # 1) player_aliases 조회
    aliases = c.execute("""
        SELECT riot_name, riot_tag, initial_rating, main_position,
               sub_positions, sub_mults, puu_id, created_at
        FROM player_aliases
        WHERE riot_name LIKE ?
        ORDER BY initial_rating DESC
    """, (f"%{name}%",)).fetchall()

    # 2) players 조회 (같은 이름의 모든 인원)
    players = c.execute("""
        SELECT puu_id, riot_name, riot_tag, rating, wins, losses,
               current_streak, main_position, updated_at
        FROM players
        WHERE riot_name LIKE ?
        ORDER BY rating DESC
    """, (f"%{name}%",)).fetchall()

    conn.close()

    embed = discord.Embed(
        title=f"🔧 DB 디버그 — '{name}'",
        color=0x9966FF
    )

    # alias 정보
    if aliases:
        alias_lines = []
        for a in aliases[:5]:
            puu_status = f"🔗 `{a[6][:12]}...`" if a[6] else "⚪ NULL"
            alias_lines.append(
                f"**{a[0]}#{a[1]}**\n"
                f"  → init_rating: `{a[2]}` / puu_id: {puu_status}\n"
                f"  → main: `{a[3]}` / subs: `{a[4]}` / mults: `{a[5]}`"
            )
        embed.add_field(
            name=f"📋 player_aliases ({len(aliases)}건)",
            value="\n\n".join(alias_lines) or "_없음_",
            inline=False
        )
    else:
        embed.add_field(
            name="📋 player_aliases",
            value="_없음 (등록 안 됨)_", inline=False
        )

    # players 정보
    if players:
        player_lines = []
        for p in players[:5]:
            puu_short = f"`{p[0][:12]}...`" if p[0] else "`NULL`"
            player_lines.append(
                f"**{p[1]}#{p[2]}** (puu: {puu_short})\n"
                f"  → rating: `{p[3]}` / {p[4]}승 {p[5]}패 / streak: `{p[6]}`"
            )
        embed.add_field(
            name=f"🎮 players ({len(players)}건)",
            value="\n\n".join(player_lines) or "_없음_",
            inline=False
        )
    else:
        embed.add_field(
            name="🎮 players",
            value="_없음 (리플레이 분석 안 됨)_", inline=False
        )

    # 결과 진단
    diagnosis = []
    if aliases and players:
        # alias의 puu_id가 player와 매칭되는지
        alias_puuid = aliases[0][6]
        player_puuids = [p[0] for p in players]
        if alias_puuid in player_puuids:
            diagnosis.append("✅ alias ↔ player 정상 연결됨 (puu_id 일치)")
        else:
            diagnosis.append("⚠️ alias.puu_id가 player.puu_id와 불일치 (분리 상태)")
            diagnosis.append("→ `!자동연결` 또는 `!연결` 권장")
    elif aliases and not players:
        diagnosis.append("📍 등록만 됨, 리플레이 분석 안 됨")
    elif not aliases and players:
        diagnosis.append("⚠️ 등록 없음, 자동 등록만 됨 (orphan)")
    else:
        diagnosis.append("❌ 데이터 없음")

    embed.add_field(name="🔍 진단", value="\n".join(diagnosis), inline=False)

    # !전적이 어떻게 처리되는지
    stats = db.get_player_stats(name)
    if stats:
        embed.add_field(
            name="📊 !전적 결과",
            value=(
                f"`{stats['riot_name']}#{stats['riot_tag']}` "
                f"⭐{stats['rating']:.0f} | "
                f"{stats['wins']}승 {stats['losses']}패 | "
                f"linked={stats.get('linked', False)}"
            ),
            inline=False
        )

    # ★ rating_history와 match_player 추적 ★
    if players:
        puu_id = players[0][0]
        conn = sqlite3.connect("clan_bot.db")
        c = conn.cursor()

        # rating_history 조회
        history = c.execute("""
            SELECT match_id, rating_before, rating_after, change, reason, timestamp
            FROM rating_history WHERE puu_id = ?
            ORDER BY timestamp DESC LIMIT 10
        """, (puu_id,)).fetchall()

        # match_players 조회
        match_records = c.execute("""
            SELECT match_id, won, rating_before, rating_after, rating_change
            FROM match_players WHERE puu_id = ?
            ORDER BY match_id DESC LIMIT 10
        """, (puu_id,)).fetchall()

        conn.close()

        if history:
            hist_lines = []
            for h in history[:5]:
                match_short = (h[0] or "")[:10]
                hist_lines.append(
                    f"• `{match_short}` {h[1]:.0f}→{h[2]:.0f} (Δ{h[3]:+.2f})"
                )
            embed.add_field(
                name=f"📜 rating_history ({len(history)}건)",
                value="\n".join(hist_lines), inline=False
            )
        else:
            embed.add_field(
                name="📜 rating_history",
                value="_없음 (저장 안 됨)_", inline=False
            )

        if match_records:
            match_lines = []
            for m in match_records[:5]:
                match_short = (m[0] or "")[:10]
                won_mark = "✅" if m[1] else "❌"
                match_lines.append(
                    f"• `{match_short}` {won_mark} "
                    f"{m[2]:.0f}→{m[3]:.0f} (Δ{m[4]:+.2f})"
                )
            embed.add_field(
                name=f"🎯 match_players ({len(match_records)}건)",
                value="\n".join(match_lines), inline=False
            )
        else:
            embed.add_field(
                name="🎯 match_players",
                value="_없음_", inline=False
            )

    await ctx.send(embed=embed)


@bot.command(name="매칭추가", aliases=["addlink"])
@manager_only()
async def cmd_link_add(ctx, member: discord.Member = None, *, riot_id: str = ""):
    """
    !매칭추가 @디스코드유저 라이엇닉#태그
    → 영구 매핑 (다음 팀짜기부터 자동 적용)
    """
    if not member or not riot_id:
        await ctx.send(
            "❌ 사용법: `!매칭추가 @디스코드유저 라이엇닉#태그`\n"
            "예: `!매칭추가 @Code크림 Code 크림#KR1`"
        )
        return

    if "#" not in riot_id:
        await ctx.send("❌ 라이엇 닉은 `닉#태그` 형식이어야 합니다")
        return

    name, tag = parse_riot_id(riot_id.strip())
    # 등록된 닉인지 확인
    alias = db.find_alias(name, tag)
    if not alias:
        await ctx.send(
            f"❌ `{name}#{tag}` 는 등록되지 않은 클랜원입니다.\n"
            f"`!등록` 으로 먼저 등록해주세요."
        )
        return

    db.set_discord_link(str(member.id), name, tag, str(ctx.author.id))
    await ctx.send(
        f"✅ 매핑 완료\n"
        f"<@{member.id}> ↔ `{name}#{tag}`\n"
        f"_이제 이 사용자는 자동 매칭에서 무조건 이 닉으로 잡힙니다._"
    )


@bot.command(name="매칭삭제", aliases=["dellink"])
@manager_only()
async def cmd_link_remove(ctx, member: discord.Member = None):
    """!매칭삭제 @디스코드유저 — 수동 매핑 해제"""
    if not member:
        await ctx.send("❌ 사용법: `!매칭삭제 @디스코드유저`")
        return

    if db.delete_discord_link(str(member.id)):
        await ctx.send(f"✅ <@{member.id}> 의 수동 매핑이 해제되었습니다.")
    else:
        await ctx.send(f"❌ <@{member.id}> 는 매핑된 적이 없습니다.")


class TeamSelectView(discord.ui.View):
    """팀짜기 결과 중 하나를 버튼으로 선택"""

    def __init__(self, session_code: str, num_options: int = 3):
        super().__init__(timeout=600)  # 10분
        self.session_code = session_code
        self.num_options = num_options
        self.selected = False

        # 옵션 개수만큼 버튼 추가 (1~3)
        styles = {
            1: discord.ButtonStyle.success,
            2: discord.ButtonStyle.primary,
            3: discord.ButtonStyle.secondary
        }
        emojis = {1: "🥇", 2: "🥈", 3: "🥉"}

        for i in range(1, num_options + 1):
            btn = discord.ui.Button(
                label=f"{i}안 선택",
                style=styles.get(i, discord.ButtonStyle.secondary),
                custom_id=f"team_select_{session_code}_{i}",
                emoji=emojis.get(i)
            )
            btn.callback = self._make_callback(i)
            self.add_item(btn)

    def _make_callback(self, option_num: int):
        async def callback(interaction: discord.Interaction):
            # 권한 체크 (스태프 이상)
            if not (interaction.user.guild_permissions.administrator
                    or any(r.name in (ROLE_MANAGER, ROLE_STAFF) for r in interaction.user.roles)):
                await interaction.response.send_message(
                    f"🎮 팀선택은 **`{ROLE_MANAGER}`** 또는 **`{ROLE_STAFF}`** 만 가능합니다.",
                    ephemeral=True
                )
                return

            # 이미 선택됨
            if self.selected:
                await interaction.response.send_message(
                    "❗ 이미 선택이 완료된 세션입니다.", ephemeral=True
                )
                return

            # DB에서 옵션 가져오기
            option_data = db.get_balance_option(self.session_code, option_num)
            if not option_data:
                await interaction.response.send_message(
                    f"❌ #{option_num}안을 찾을 수 없습니다. `!팀짜기 #{self.session_code}`을 다시 실행해주세요.",
                    ephemeral=True
                )
                return

            # 선택 저장
            success = db.select_team_composition(
                self.session_code, option_num, str(interaction.user.id)
            )
            if not success:
                await interaction.response.send_message("❌ 팀 선택 저장 실패", ephemeral=True)
                return

            # 모든 버튼 비활성화
            self.selected = True
            for item in self.children:
                item.disabled = True
                if hasattr(item, 'custom_id') and item.custom_id == f"team_select_{self.session_code}_{option_num}":
                    item.style = discord.ButtonStyle.success
                    item.label = f"✅ {option_num}안 선택됨"

            # 메시지 업데이트
            await interaction.response.edit_message(
                content=f"✅ **`{self.session_code}` #{option_num}안** 선택됨 (by <@{interaction.user.id}>)",
                view=self
            )

            # 선택된 팀 구성 임베드로 다시 표시
            embed = self._build_final_embed(option_data, option_num, interaction.user.id)
            await interaction.channel.send(embed=embed)

            # 🚫 오늘의 글로벌밴 자동 첨부 (최종 확정 이후)
            try:
                bans_info = get_active_bans()
                if bans_info and bans_info.get("mode") != "none" and bans_info.get("champions"):
                    ban_embed = build_global_bans_embed(bans_info)
                    await interaction.channel.send(embed=ban_embed)
            except Exception as e:
                print(f"[SELECT-BAN-EMBED] 글로벌밴 첨부 실패: {e}")

        return callback

    def _build_final_embed(self, option_data: dict, option_num: int, selector_id) -> discord.Embed:
        from team_balance import get_position_multiplier, get_position_label

        embed = discord.Embed(
            title=f"✅ #{option_num}안 확정 — `{self.session_code}`",
            description=(
                f"이 팀 구성으로 게임을 진행합니다.\n"
                f"선택: <@{selector_id}>"
            ),
            color=0x00CC88
        )

        for team_name, team_key in [("🔵 블루팀 (강팀)", "blue"), ("🔴 레드팀", "red")]:
            team_data = option_data[team_key]
            lines = []
            for pos in VALID_POSITIONS:
                player = team_data["assignment"].get(pos)
                if not player:
                    continue
                pos_emoji = POSITION_EMOJI[pos]
                lbl = get_position_label(player, pos)
                mult = get_position_multiplier(player, pos)

                pos_mark = "✅" if lbl == "메인" else ("🔹" if lbl.startswith("서브") else "⚠️")
                mention = f" <@{player['discord_id']}>" if player.get("discord_id") else ""
                lines.append(
                    f"{pos_emoji} {pos_mark} **{player['riot_name']}**{mention} "
                    f"⭐{player['rating']:.0f} ({lbl})"
                )
            embed.add_field(name=team_name, value="\n".join(lines), inline=False)

        embed.set_footer(text="내전 후 !리플레이등록 으로 결과를 등록해주세요")
        return embed


async def _register_guest(ctx, args: str):
    """
    게스트 등록 처리.
    args 예: '게스트/미드/플래'
    → '게스트/미드/플#GUEST' 로 등록 (포지션=Middle, 레이팅=1150)
    """
    from config import parse_guest_input, GUEST_TAG, GUEST_TIER_RATINGS

    position, tier, rating, normalized_nick = parse_guest_input(args)
    if not position:
        valid_tiers = ", ".join(GUEST_TIER_RATINGS.keys())
        await ctx.send(
            f"❌ 형식: `!등록 게스트/포지션/티어`\n"
            f"예: `!등록 게스트/미드/플래`\n"
            f"사용 가능 포지션: 탑/정글/미드/원딜/서폿\n"
            f"사용 가능 티어: {valid_tiers}"
        )
        return

    # 중복 체크
    existing = db.find_alias(normalized_nick, GUEST_TAG)
    if existing:
        await ctx.send(
            f"⚠️ 이미 등록된 게스트입니다: `{normalized_nick}#{GUEST_TAG}` "
            f"⭐{existing['initial_rating']:.0f} | {POSITION_KR.get(existing['main_position'])}"
        )
        return

    # 등록
    success = db.register_alias(
        normalized_nick, GUEST_TAG, rating, position, ["", "", "", ""]
    )

    if success:
        emoji = POSITION_EMOJI.get(position, "")
        await ctx.send(
            f"🎫 게스트 등록 완료\n"
            f"닉네임: `{normalized_nick}#{GUEST_TAG}`\n"
            f"포지션: {emoji} {POSITION_KR.get(position)}\n"
            f"티어: **{tier}** (⭐{rating}점)\n"
            f"\n_`!게스트추가 #세션코드 게스트/포지션/티어` 로 내전에 추가 가능_"
        )
    else:
        await ctx.send("❌ 게스트 등록 실패")


@bot.command(name="게스트추가", aliases=["addguest", "guest"])
@staff_only()
async def cmd_add_guest(ctx, session_code_arg: str = None, *, guest_arg: str = ""):
    """
    !게스트추가 #세션코드 게스트/포지션/티어
    → 사전 등록된 게스트를 세션에 추가 (게임당 최대 2명)
    """
    from config import parse_guest_input, GUEST_TAG, GUEST_MAX_PER_SESSION, is_guest_name

    if not session_code_arg or not guest_arg.strip():
        await ctx.send(
            "❌ 사용법: `!게스트추가 #세션코드 게스트/포지션/티어`\n"
            "예: `!게스트추가 #260608-01 게스트/미드/플래`"
        )
        return

    session_code = session_code_arg.strip("#").strip()
    session = db.get_scrim_session(session_code)
    if not session:
        await ctx.send(f"❌ 세션을 찾을 수 없습니다: `{session_code}`")
        return

    if session.get("status") == "finalized":
        await ctx.send(f"⚠️ `{session_code}` 는 이미 마감된 세션입니다.")
        return

    # 게스트 파싱
    position, tier, rating, normalized_nick = parse_guest_input(guest_arg.strip())
    if not position:
        await ctx.send(
            f"❌ 형식이 잘못되었습니다. 예: `!게스트추가 #{session_code} 게스트/미드/플래`"
        )
        return

    # 등록된 게스트인지 확인
    alias = db.find_alias(normalized_nick, GUEST_TAG)
    if not alias:
        await ctx.send(
            f"❌ `{normalized_nick}#{GUEST_TAG}` 가 등록되어 있지 않습니다.\n"
            f"먼저 `!등록 {guest_arg.strip()}` 으로 게스트를 등록해주세요."
        )
        return

    # 게스트 수 제한 체크
    participants = db.get_scrim_participants(session_code)
    guest_count = sum(1 for p in participants if is_guest_name(p["discord_name"]))
    if guest_count >= GUEST_MAX_PER_SESSION:
        await ctx.send(
            f"❌ 게스트는 게임당 최대 **{GUEST_MAX_PER_SESSION}명**까지만 가능합니다.\n"
            f"현재 게스트: {guest_count}명"
        )
        return

    # 게스트 추가 — 동일 닉이 여러 명 가능하도록 unique discord_id 생성
    import time
    safe_nick = normalized_nick.replace("/", "_")
    guest_discord_id = f"guest_{safe_nick}_{int(time.time() * 1000)}"

    result = db.add_scrim_participant(
        session_code=session_code,
        discord_id=guest_discord_id,
        discord_name=normalized_nick  # 표시용 — 게스트/미드/플 형식
    )

    if result["success"]:
        emoji = POSITION_EMOJI.get(position, "")
        await ctx.send(
            f"🎫 **게스트 추가** ({result['current_count']}/{result['max_players']})\n"
            f"`{normalized_nick}#{GUEST_TAG}` {emoji} {POSITION_KR.get(position)} | {tier} ⭐{rating}"
        )

        # 정원 다 차면 자동 마감
        if result.get("is_full"):
            await finalize_scrim_session(ctx.channel, session_code)
    else:
        await ctx.send(f"❌ 추가 실패: {result.get('reason', '알 수 없는 오류')}")


@bot.command(name="부계정", aliases=["부계정추가", "addsub", "subaccount"])
@manager_only()
async def cmd_add_sub_account(ctx, *, args: str = ""):
    """
    !부계정 본계정닉#태그 부계정닉#태그
    → 부계정을 본계정에 연결 (리플레이 분석 시 본계정으로 인식)

    예: !부계정 개프리#CODE 개프리부캐#KR2
    """
    args = args.strip()
    if not args:
        await ctx.send(
            "❌ 사용법: `!부계정 본계정닉#태그 부계정닉#태그`\n"
            "예: `!부계정 개프리#CODE 개프리부캐#KR2`\n"
            "  → 리플레이에서 '개프리부캐'가 발견되면 '개프리' 본계정으로 인식됩니다."
        )
        return

    # 두 개의 닉#태그 파싱 (공백 있는 닉네임도 지원)
    main_id, sub_id = parse_two_riot_ids(args)
    if not main_id or not sub_id:
        await ctx.send(
            "❌ 형식이 잘못되었습니다. 예시:\n"
            "  `!부계정 개프리#CODE 개프리부캐#KR2`\n"
            "  `!부계정 최강#Code 최 강#Code` (공백 있는 닉도 OK)"
        )
        return

    main_name, main_tag = parse_riot_id(main_id)
    sub_name, sub_tag = parse_riot_id(sub_id)

    result = db.add_sub_account(main_name, main_tag, sub_name, sub_tag)
    if result["success"]:
        await ctx.send(
            f"✅ 부계정 연결 완료\n"
            f"🪪 부계정: `{result['sub']['riot_name']}#{result['sub']['riot_tag']}`\n"
            f"⬆️ 본계정: `{result['main']['riot_name']}#{result['main']['riot_tag']}`\n\n"
            f"_이제 리플레이에서 부계정이 발견되어도 본계정 레이팅에 반영됩니다._"
        )
    else:
        await ctx.send(f"❌ {result.get('error', '실패')}")


@bot.command(name="별칭병합", aliases=["mergealias", "merge"])
@manager_only()
async def cmd_merge_aliases(ctx, *, args: str = ""):
    """
    !별칭병합 본계정닉#태그 합칠닉#태그
    → 같은 사람의 두 등록 닉을 하나로 합침 (둘 다 등록되어 있을 때만)
    → 두번째 닉은 첫번째의 부계정으로 변환됨

    예: !별칭병합 최강#Code 최 강#Code
        → 최강#Code (본계정), 최 강#Code (부계정으로 변환)
    """
    args = args.strip()
    if not args:
        await ctx.send(
            "❌ 사용법: `!별칭병합 본계정닉#태그 합칠닉#태그`\n"
            "예: `!별칭병합 최강#Code 최 강#Code`\n"
            "  → '최강#Code'를 본계정으로, '최 강#Code'를 부계정으로 변환\n\n"
            "💡 같은 사람이 두 번 등록된 경우 사용 (둘 다 등록된 ⚪ 상태)"
        )
        return

    keep_id, remove_id = parse_two_riot_ids(args)
    if not keep_id or not remove_id:
        await ctx.send(
            "❌ 형식이 잘못되었습니다. 예시:\n"
            "  `!별칭병합 최강#Code 최 강#Code` (공백 있는 닉도 OK)"
        )
        return

    keep_name, keep_tag = parse_riot_id(keep_id)
    remove_name, remove_tag = parse_riot_id(remove_id)

    result = db.merge_aliases(keep_name, keep_tag, remove_name, remove_tag)
    if result["success"]:
        msg = (
            f"✅ 별칭 병합 완료\n"
            f"⬆️ 본계정 (유지): `{result['keep']['riot_name']}#{result['keep']['riot_tag']}`\n"
            f"🪪 부계정 (변환): `{result['sub']['riot_name']}#{result['sub']['riot_tag']}`\n\n"
            f"_이제 두 닉이 같은 사람으로 인식됩니다._"
        )
        if result.get("merged_player"):
            msg += "\n_⚠️ 양쪽 게임 기록이 있어 두 번째 player 행이 삭제됐어요._"
        await ctx.send(msg)
    else:
        await ctx.send(f"❌ {result.get('error', '병합 실패')}")


@bot.command(name="부계정삭제", aliases=["delsub", "removesub"])
@manager_only()
async def cmd_remove_sub_account(ctx, *, args: str = ""):
    """
    !부계정삭제 부계정닉#태그
    → 부계정 매핑 해제 (본계정과의 연결만 끊고 부계정 정보는 제거)
    """
    args = args.strip()
    if not args or "#" not in args:
        await ctx.send(
            "❌ 사용법: `!부계정삭제 부계정닉#태그`\n"
            "예: `!부계정삭제 개프리부캐#KR2`"
        )
        return

    sub_name, sub_tag = parse_riot_id(args)
    result = db.remove_sub_account(sub_name, sub_tag)

    if result["success"]:
        await ctx.send(f"✅ 부계정 연결 해제: `{sub_name}#{sub_tag}`")
    else:
        await ctx.send(f"❌ {result.get('error', '실패')}")


@bot.command(name="부계정목록", aliases=["subaccounts", "sublist"])
async def cmd_sub_accounts_list(ctx):
    """모든 부계정 매핑 조회"""
    mappings = db.list_all_sub_account_mappings()

    if not mappings:
        await ctx.send("📋 등록된 부계정이 없습니다.")
        return

    # 본계정별로 묶기
    by_main = {}
    for m in mappings:
        key = f"{m['main_name']}#{m['main_tag']}"
        by_main.setdefault(key, []).append(f"{m['sub_name']}#{m['sub_tag']}")

    embed = discord.Embed(
        title=f"🪪 부계정 매핑 — 본계정 {len(by_main)}명 / 부계정 {len(mappings)}개",
        color=0x5599FF,
        description="_부계정으로 게임하면 자동으로 본계정 레이팅에 반영됩니다._"
    )

    for main_id, subs in list(by_main.items())[:25]:
        sub_lines = "\n".join(f"  └ `{s}`" for s in subs)
        embed.add_field(
            name=f"⬆️ {main_id}",
            value=sub_lines, inline=False
        )

    await ctx.send(embed=embed)


@bot.command(name="팀선택", aliases=["pickteam", "selectteam"])
@staff_only()
async def cmd_pick_team(ctx, *, args: str = ""):
    """
    !팀선택 #260527-01 #1 (또는 #2, #3)
    → 팀짜기 옵션 중 하나를 선택해서 확정
    """
    tokens = [t.strip("#").strip() for t in args.split() if t.strip()]
    if len(tokens) < 2:
        await ctx.send(
            "❌ 사용법: `!팀선택 #세션코드 #옵션번호`\n"
            "예: `!팀선택 #260527-01 #1`"
        )
        return

    session_code = tokens[0]
    try:
        option_num = int(tokens[1])
    except ValueError:
        await ctx.send(f"❌ 옵션 번호는 숫자여야 합니다: `{tokens[1]}`")
        return

    if option_num < 1 or option_num > 3:
        await ctx.send("❌ 옵션 번호는 1~3 사이여야 합니다.")
        return

    # 세션 확인
    session = db.get_scrim_session(session_code)
    if not session:
        await ctx.send(f"❌ 세션을 찾을 수 없습니다: `{session_code}`")
        return

    # 옵션 존재 확인
    option_data = db.get_balance_option(session_code, option_num)
    if not option_data:
        await ctx.send(
            f"❌ `{session_code}` 세션에 #{option_num}안이 없습니다.\n"
            f"먼저 `!팀짜기 #{session_code}`로 후보를 만들어주세요."
        )
        return

    # 선택 저장
    success = db.select_team_composition(session_code, option_num, str(ctx.author.id))
    if not success:
        await ctx.send("❌ 팀 선택 저장 실패")
        return

    # 선택된 팀 구성 출력
    embed = discord.Embed(
        title=f"✅ #{option_num}안 선택됨 — `{session_code}`",
        description=(
            f"이 팀 구성으로 게임을 진행합니다.\n"
            f"선택: <@{ctx.author.id}>"
        ),
        color=0x00CC88
    )

    from team_balance import get_position_multiplier, get_position_label

    for team_name, team_key in [("🔵 블루팀 (강팀)", "blue"), ("🔴 레드팀", "red")]:
        team_data = option_data[team_key]
        lines = []
        for pos in VALID_POSITIONS:
            player = team_data["assignment"].get(pos)
            if not player:
                continue
            pos_emoji = POSITION_EMOJI[pos]
            label = get_position_label(player, pos)
            mult = get_position_multiplier(player, pos)

            if label == "메인":
                pos_mark = "✅"
            elif label.startswith("서브"):
                pos_mark = "🔹"
            else:
                pos_mark = "⚠️"

            mention = f" <@{player['discord_id']}>" if player.get("discord_id") else ""
            lines.append(
                f"{pos_emoji} {pos_mark} **{player['riot_name']}**{mention} "
                f"⭐{player['rating']:.0f} ({label})"
            )

        embed.add_field(name=team_name, value="\n".join(lines), inline=False)

    embed.set_footer(text="내전 후 !리플레이등록 으로 결과를 등록해주세요")
    await ctx.send(embed=embed)


# ============================================================
# 정기 작업 — 업로드 누락 알림
# ============================================================

@tasks.loop(minutes=1)
async def scrim_expiry_loop():
    """1분마다 만료된 모집 세션 자동 삭제"""
    expired = db.get_expired_open_sessions(SCRIM_SESSION_TIMEOUT_MIN)
    if not expired:
        return

    for s in expired:
        session_code = s["session_code"]
        # 삭제 전 참여자 확인
        participants = db.get_scrim_participants(session_code)

        # 삭제 실행
        result = db.delete_scrim_session(session_code)
        if not result["success"]:
            continue

        # 채널에 알림 + 기존 모집 메시지 정리
        channel = bot.get_channel(s["channel_id"])
        if not channel:
            continue

        try:
            # 기존 모집 메시지 비활성화
            if s.get("message_id"):
                try:
                    msg = await channel.fetch_message(s["message_id"])
                    embed = discord.Embed(
                        title=f"⏱️ 모집 취소 — `{session_code}`",
                        description=f"**{SCRIM_SESSION_TIMEOUT_MIN}분** 동안 정원이 채워지지 않아 자동 취소되었습니다.\n"
                                    f"마지막 인원: {len(participants)}명",
                        color=0x888888
                    )
                    view = discord.ui.View()
                    view.add_item(discord.ui.Button(label="🚫 모집 취소됨", style=discord.ButtonStyle.secondary, disabled=True))
                    await msg.edit(embed=embed, view=view)
                except Exception as e:
                    print(f"모집 메시지 정리 실패: {e}")

            # 알림
            await channel.send(
                f"⏱️ `{session_code}` 세션이 **{SCRIM_SESSION_TIMEOUT_MIN}분** 동안 정원이 차지 않아 자동 취소되었습니다.\n"
                f"기록과 참여자 목록이 모두 삭제되었습니다."
            )
        except Exception as e:
            print(f"만료 알림 실패: {e}")


# ============================================================
# 세션에 리플레이 등록 (수동)
# ============================================================

# 세션 코드 → 다음 업로드를 어디에 연결할지 임시 저장
PENDING_REPLAY_LINKS = {}    # {channel_id: session_code}
FORCE_REPLAY_LINKS  = set()  # 강제 등록 대기 중인 channel_id (검증 스킵)
SPECIAL_SESSIONS    = set()  # 특별내전 세션 코드 (리플레이 등록 금지)

# ===== 임베드 갱신 동시성 제어 =====
# 여러 명이 빠르게 ✋/❌ 클릭 시 race condition + rate limit 방지
SESSION_UPDATE_LOCKS   = {}   # {session_code: asyncio.Lock}
SESSION_UPDATE_ACTIVE  = set() # 현재 update 실행 중인 세션
SESSION_REQUEST_COUNT  = {}   # {session_code: 누적 update 요청 수} — 마지막 요청까지 반영 보장


async def auto_expire_special_session(session_code: str, channel):
    """특별내전 세션을 1시간 후 자동 파기"""
    try:
        await asyncio.sleep(3600)  # 1시간

        # 세션이 아직 존재하는지 확인
        session = db.get_scrim_session(session_code)
        if session:
            db.delete_scrim_session(session_code)
            SPECIAL_SESSIONS.discard(session_code)
            try:
                await channel.send(
                    f"🌟 특별내전 세션 `{session_code}` 자동 파기 완료\n"
                    f"_1시간 경과 — 세션 데이터 삭제됨_"
                )
            except Exception:
                pass
        else:
            # 이미 삭제됨
            SPECIAL_SESSIONS.discard(session_code)
    except asyncio.CancelledError:
        pass
    except Exception as e:
        print(f"❌ 특별내전 자동 파기 오류 ({session_code}): {e}")


def build_nickname_change_embed(changes: list) -> discord.Embed:
    """닉네임 변경 감지 알림 임베드"""
    embed = discord.Embed(
        title="📢 닉네임 변경 자동 감지",
        description="리플레이에서 PUUID 기준으로 닉네임 변경을 감지했습니다.\n"
                    "**자동으로 업데이트 처리되었습니다** ✅",
        color=0xFFAA00,
        timestamp=datetime.now()
    )

    for ch in changes[:10]:  # 최대 10건 표시
        account_type = "본계정" if ch.get("was_main_account") else "부계정"
        embed.add_field(
            name=f"{account_type} 닉 변경",
            value=(
                f"`{ch['old_name']}#{ch['old_tag']}`\n"
                f"  ↓\n"
                f"`{ch['new_name']}#{ch['new_tag']}`"
            ),
            inline=True
        )

    embed.add_field(
        name="자동 처리 항목",
        value=(
            "✅ 등록 정보 (player_aliases)\n"
            "✅ 디스코드 매핑 (discord_alias_link)\n"
            "✅ 부계정 parent 정보 (해당 시)\n"
            "✅ 변경 이력 기록 (nickname_history)"
        ),
        inline=False
    )

    embed.set_footer(text="이력 조회: !닉이력 닉네임")
    return embed


@bot.command(name="닉이력", aliases=["nickhistory", "닉변경", "닉네임이력"])
async def cmd_nickname_history(ctx, *, args: str = ""):
    """!닉이력 닉네임 또는 !닉이력 닉네임#태그"""
    args = args.strip()
    if not args:
        await ctx.send(
            "❌ 사용법: `!닉이력 닉네임` 또는 `!닉이력 닉네임#태그`\n"
            "옛 닉으로 검색해도 현재 닉의 이력이 표시됩니다."
        )
        return

    # 닉#태그 파싱
    if "#" in args:
        parts = args.rsplit("#", 1)
        riot_name = parts[0].strip()
        riot_tag = parts[1].strip()
    else:
        riot_name = args
        riot_tag = None

    info = db.get_nickname_history(riot_name, riot_tag)
    if not info:
        await ctx.send(f"❌ `{args}` 에 해당하는 클랜원을 찾을 수 없습니다.\n"
                       "_(PUUID가 매핑된 경우에만 추적됩니다 — 등록 후 최소 1경기 필요)_")
        return

    embed = discord.Embed(
        title=f"🎭 닉네임 변경 이력",
        color=0x5599FF,
        timestamp=datetime.now()
    )

    # 현재 정보
    sub_info = ""
    if info["is_sub"]:
        sub_info = f"\n_(부계정 — 본계정: `{info['parent_name']}#{info['parent_tag']}`)_"

    embed.add_field(
        name="현재 닉네임",
        value=f"`{info['current_name']}#{info['current_tag']}`{sub_info}",
        inline=False
    )

    # 변경 이력
    if info["history"]:
        lines = []
        for h in info["history"]:
            try:
                date_str = h["detected_at"][:10]
            except (TypeError, IndexError):
                date_str = "?"
            match_info = f" [경기: {h['match_id']}]" if h["match_id"] else ""
            lines.append(
                f"📅 `{date_str}`{match_info}\n"
                f"   `{h['old_name']}#{h['old_tag']}` → `{h['new_name']}#{h['new_tag']}`"
            )
        embed.add_field(
            name=f"변경 이력 ({len(info['history'])}건)",
            value="\n\n".join(lines[:10]),  # 최대 10건
            inline=False
        )
    else:
        embed.add_field(
            name="변경 이력",
            value="_없음 (이 닉네임으로 계속 사용 중)_",
            inline=False
        )

    embed.set_footer(text=f"총 {info['match_count']} 경기 진행 | PUUID로 자동 추적")
    await ctx.send(embed=embed)


@bot.command(name="게임시간", aliases=["gametime", "duration", "시간통계", "평균시간"])
async def cmd_game_time(ctx, *, args: str = ""):
    """
    경기 시간 통계 조회

    사용법:
      !게임시간              → 전체 통계
      !게임시간 7            → 최근 7일
      !게임시간 30           → 최근 30일
      !게임시간 월           → 월별 통계
      !게임시간 2026-06      → 특정 월 통계

    _(개인 통계는 !전적 명령어에서 확인)_
    """
    from datetime import datetime, timedelta

    args = (args or "").strip()
    mode = "all"        # all / days / month_summary / specific_month
    days = None
    target_month = None
    title_suffix = "전체"

    if args:
        if args.isdigit():
            mode = "days"
            days = max(1, min(int(args), 365))
            title_suffix = f"최근 {days}일"
        elif args in ["월", "month", "monthly", "월별"]:
            mode = "month_summary"
            title_suffix = "월별"
        elif len(args) == 7 and args[4] == "-":  # YYYY-MM
            mode = "specific_month"
            target_month = args
            title_suffix = args
        else:
            await ctx.send(
                "❌ 사용법:\n"
                "  `!게임시간` (전체)\n"
                "  `!게임시간 7` (최근 N일)\n"
                "  `!게임시간 월` (월별 통계)\n"
                "  `!게임시간 2026-06` (특정 월)\n"
                "_(개인 통계는 `!전적 닉` 에서 확인 가능)_"
            )
            return

    # DB에서 경기 데이터 가져오기
    conn = db.get_conn()
    conn.row_factory = sqlite3.Row
    c = conn.cursor()
    rows = c.execute("""
        SELECT match_id, game_length_ms, played_at, winning_team
        FROM matches
        WHERE game_length_ms > 0
        ORDER BY played_at DESC
    """).fetchall()
    conn.close()

    if not rows:
        await ctx.send("❌ 저장된 경기 데이터가 없습니다.")
        return

    # 필터링
    matches = []
    now = datetime.now()
    for r in rows:
        if not r["played_at"]:
            continue
        try:
            d = datetime.fromisoformat(r["played_at"])
        except (ValueError, TypeError):
            continue
        minutes = r["game_length_ms"] / 60000

        if mode == "days":
            if (now - d).days <= days:
                matches.append((d, minutes))
        elif mode == "specific_month":
            if d.strftime("%Y-%m") == target_month:
                matches.append((d, minutes))
        else:
            matches.append((d, minutes))

    if not matches:
        await ctx.send(f"❌ `{title_suffix}` 기간에 해당하는 경기가 없습니다.")
        return

    # 월별 통계 모드
    if mode == "month_summary":
        from collections import defaultdict
        monthly = defaultdict(list)
        for d, m in matches:
            monthly[d.strftime("%Y-%m")].append(m)

        embed = discord.Embed(
            title="📊 월별 경기 시간 통계",
            color=0x5599FF,
            timestamp=datetime.now()
        )

        lines = []
        for month in sorted(monthly.keys(), reverse=True)[:12]:  # 최근 12개월
            games = monthly[month]
            avg = sum(games) / len(games)
            total_h = sum(games) / 60
            lines.append(
                f"📅 **{month}**: {len(games)}경기 | 평균 {avg:.1f}분 | 총 {total_h:.1f}h"
            )

        embed.description = "\n".join(lines)
        embed.set_footer(text=f"전체 {len(matches)}경기 분석")
        await ctx.send(embed=embed)
        return

    # 일반 통계
    lengths = [m for _, m in matches]
    n = len(lengths)
    avg = sum(lengths) / n
    median = sorted(lengths)[n // 2]
    mn, mx = min(lengths), max(lengths)
    total_min = sum(lengths)
    total_h = total_min / 60

    # 분포
    ranges = [(0, 20), (20, 25), (25, 30), (30, 35), (35, 40), (40, 9999)]
    range_labels = ["~20분", "20-25분", "25-30분", "30-35분", "35-40분", "40분+"]
    dist = []
    for (lo, hi), label in zip(ranges, range_labels):
        cnt = sum(1 for x in lengths if lo <= x < hi)
        pct = cnt / n * 100
        bar = "█" * int(pct / 4) if pct > 0 else ""
        dist.append(f"`{label:8}` {bar:13} {cnt:>3}경기 ({pct:.0f}%)")

    embed = discord.Embed(
        title=f"⏱️ 경기 시간 통계 — {title_suffix}",
        color=0x5599FF,
        timestamp=datetime.now()
    )

    embed.add_field(
        name="📊 기본 통계",
        value=(
            f"총 경기 수: **{n}경기**\n"
            f"평균 시간: **{avg:.1f}분**\n"
            f"중간값: {median:.1f}분\n"
            f"최단/최장: {mn:.1f}분 / {mx:.1f}분\n"
            f"총 플레이: {total_min:.0f}분 ({total_h:.1f}시간)"
        ),
        inline=False
    )

    embed.add_field(
        name="📊 시간대별 분포",
        value="\n".join(dist),
        inline=False
    )

    if matches:
        latest = max(matches, key=lambda x: x[0])
        earliest = min(matches, key=lambda x: x[0])
        period = f"{earliest[0].strftime('%Y-%m-%d')} ~ {latest[0].strftime('%Y-%m-%d')}"
        embed.set_footer(text=f"기간: {period}")

    await ctx.send(embed=embed)


# ============================================================
# ============================================================
# 글로벌 밴 (수동 설정 or !글로벌벤 자동 명령 실행 시에만 변경)
# 저장된 밴은 다시 명령어 입력 전까지 계속 유지 (날짜 자동 초기화 X)
# ============================================================


def get_active_bans() -> Optional[dict]:
    """
    현재 활성화된 글로벌밴 조회
    - 저장된 게 있으면 그대로 반환
    - 없으면 None (자동 계산 절대 X)
    """
    return db.get_current_global_bans()


def build_global_bans_embed(bans_info: dict) -> discord.Embed:
    """글로벌밴 표시용 임베드 생성"""
    from champion_kr import to_korean
    mode = bans_info.get("mode", "none")
    champs = bans_info.get("champions", [])

    if mode == "none" or not champs:
        return discord.Embed(
            title="🚫 글로벌밴",
            description="_설정된 밴 없음_",
            color=0x666666,
        )

    # 한글로 변환하여 나열
    kr_champs = [to_korean(c) for c in champs]
    banned_str = " · ".join(kr_champs)

    if mode == "manual":
        setter = bans_info.get("set_by_name", "운영진")
        set_at = bans_info.get("set_at", "")[:10]  # YYYY-MM-DD
        footer_text = f"수동 설정 ({set_at} by {setter})"
        color = 0xE74C3C
    else:  # auto (수동으로 !글로벌벤 자동 실행)
        source = bans_info.get("source_match_id", "")
        set_at = bans_info.get("set_at", "")[:10]
        footer_text = f"자동 — {set_at} 최근 경기 {source[:12]}... 기준"
        color = 0xE67E22

    embed = discord.Embed(
        title=f"🚫 글로벌밴 ({len(champs)}개)",
        description=f"**{banned_str}**",
        color=color,
    )
    embed.set_footer(text=footer_text)
    return embed


@bot.command(name="글로벌벤", aliases=["글로벌밴", "globalban", "gb"])
@staff_only()
async def cmd_global_ban(ctx, *, args: str = ""):
    """
    글로벌 밴 관리 (수동으로만 변경, 다시 입력 전까지 유지)

    사용법:
      !글로벌벤                  → 현재 밴 조회
      !글로벌벤 자동             → 최근 등록된 리플레이 챔피언 10개로 설정
      !글로벌벤 없음             → 현재 밴 완전 삭제 (없음 상태)
      !글로벌벤 자헨 아리 야스오 ...  → 수동 설정 (챔피언 리스트)

    ⚠️ 자동 초기화 없음. 위 명령을 다시 실행하기 전까지 계속 유지됩니다.
    """
    from champion_kr import to_english, to_korean
    args = (args or "").strip()

    # 케이스 1: 조회 (인자 없음)
    if not args:
        bans_info = get_active_bans()
        if not bans_info:
            await ctx.send(
                "📭 현재 설정된 글로벌밴이 없습니다.\n\n"
                "**설정 방법:**\n"
                "  `!글로벌벤 자동` — 최근 등록된 리플레이 챔피언 10개로 자동 설정\n"
                "  `!글로벌벤 자헨 아리 야스오 ...` — 수동으로 직접 입력"
            )
            return
        embed = build_global_bans_embed(bans_info)
        await ctx.send(embed=embed)
        return

    # 케이스 2: 자동 — 마지막 등록된 리플레이의 챔피언 10개
    if args.lower() in ["자동", "auto"]:
        # days_lookback=365로 확장 (사실상 시간 제한 없이 최근 등록된 리플레이)
        result = db.get_last_match_champions(days_lookback=365)
        if not result or not result["champions"]:
            await ctx.send(
                "❌ 자동 설정 실패 — 등록된 리플레이 기록이 없습니다.\n"
                "_수동으로 설정: `!글로벌벤 챔피언1 챔피언2 ...`_"
            )
            return
        db.set_current_global_bans(
            mode="auto",
            champions=result["champions"],
            source_match_id=result["match_id"],
            set_by_id=str(ctx.author.id),
            set_by_name=ctx.author.display_name,
        )
        bans_info = get_active_bans()
        embed = build_global_bans_embed(bans_info)
        embed.title = f"✅ 자동 글로벌밴 설정 완료 ({len(result['champions'])}개)"
        await ctx.send(embed=embed)
        return

    # 케이스 3: 삭제 (없음)
    if args.lower() in ["없음", "스킵", "skip", "none", "삭제", "clear"]:
        db.clear_current_global_bans()
        await ctx.send(
            "🗑️ 글로벌밴 **삭제** 완료 — 설정된 밴 없음\n"
            "_팀짜기 시 밴 목록 출력 안 됨_"
        )
        return

    # 케이스 4: 수동 설정 (챔피언 리스트)
    tokens = args.split()
    if len(tokens) < 1:
        await ctx.send("❌ 최소 1개 이상의 챔피언명이 필요합니다.")
        return

    # 각 챔피언명을 영문 정규화 키로 변환
    normalized = []
    for t in tokens:
        en_key = to_english(t)
        normalized.append(en_key)

    # 저장
    db.set_current_global_bans(
        mode="manual",
        champions=normalized,
        set_by_id=str(ctx.author.id),
        set_by_name=ctx.author.display_name,
    )
    bans_info = get_active_bans()
    embed = build_global_bans_embed(bans_info)
    embed.title = f"✅ 글로벌밴 수동 설정 ({len(normalized)}개)"
    await ctx.send(embed=embed)


@bot.command(name="티어변환", aliases=["티어", "tier"])
async def cmd_tier_convert(ctx, *, args: str = ""):
    """
    티어 ↔ 점수 양방향 변환

    사용법:
      !티어변환 1720         → 점수 → 티어
      !티어변환 다이아 2     → 티어 → 점수 범위
      !티어변환 마스터       → 티어 → 점수 범위
    """
    from config import get_tier_info, tier_to_rating_range

    args = (args or "").strip()
    if not args:
        await ctx.send(
            "❌ 사용법:\n"
            "  `!티어변환 1720`       → 점수 → 티어\n"
            "  `!티어변환 다이아 2`   → 티어 → 점수 범위\n"
            "  `!티어변환 마스터`     → 티어 → 점수 범위"
        )
        return

    # 숫자인지 확인
    try:
        rating = int(args)
        info = get_tier_info(rating)
        embed = discord.Embed(
            title="🎯 티어 변환 — 점수 → 티어",
            description=f"## {info['full']}",
            color=0x5599FF,
        )
        await ctx.send(embed=embed)
        return
    except ValueError:
        pass

    # 티어명으로 검색
    rng = tier_to_rating_range(args)
    if rng:
        info_low = get_tier_info(rng[0])
        info_high = get_tier_info(rng[1])
        embed = discord.Embed(
            title="🎯 티어 변환 — 티어 → 점수",
            description=(
                f"**{info_low['label']}**\n"
                f"점수 범위: **{rng[0]} ~ {rng[1]}**"
            ),
            color=0x5599FF,
        )
        await ctx.send(embed=embed)
        return

    await ctx.send(
        f"❌ `{args}` 인식 불가\n"
        "예: `1720`, `다이아 2`, `에메랄드 1`, `마스터`, `챌린저`"
    )


@bot.command(name="시즌초기화", aliases=["seasonreset", "reset"])
@commands.has_permissions(administrator=True)
async def cmd_season_reset(ctx, *, args: str = ""):
    """
    시즌 초기화 — 모든 점수 0으로, 기존 데이터 백업

    사용법:
      !시즌초기화 시즌1백업
        → 기존 데이터를 'players_시즌1백업' 같은 백업 테이블로
        → 모든 클랜원의 점수/승패/연승 초기화

    ⚠️ 관리자 전용. 확인 메시지 후 진행.
    """
    args = (args or "").strip()
    if not args:
        await ctx.send(
            "❌ 사용법: `!시즌초기화 백업이름`\n"
            "예: `!시즌초기화 season1` → 'players_season1' 등 백업 테이블 생성"
        )
        return

    # 백업 이름 정규화 (영문/숫자/_만)
    import re
    clean_name = re.sub(r'[^a-zA-Z0-9_가-힣]', '', args)
    if not clean_name:
        await ctx.send("❌ 백업 이름은 영문/숫자/한글만 사용 가능합니다.")
        return

    # 확인 메시지
    confirm_embed = discord.Embed(
        title="⚠️ 시즌 초기화 확인",
        description=(
            f"**다음 작업을 수행합니다:**\n\n"
            f"1. 모든 player 점수/승패/연승 → **0** 초기화\n"
            f"2. 모든 alias initial_rating → 0\n"
            f"3. 기존 데이터를 백업 테이블로 보관:\n"
            f"   - `players_{clean_name}`\n"
            f"   - `aliases_{clean_name}`\n"
            f"   - `rating_history_{clean_name}`\n\n"
            f"**보존되는 것:**\n"
            f"- 등록 정보 (닉, 메인/서브 포지션)\n"
            f"- 디스코드 매핑 / 부계정 매핑\n"
            f"- 매치 기록 (matches, match_players)\n"
            f"- 닉네임 히스토리\n\n"
            f"⚠️ **되돌릴 수 없습니다.** 진행하시려면 30초 안에 ✅ 클릭."
        ),
        color=0xFF6666,
    )
    msg = await ctx.send(embed=confirm_embed)
    await msg.add_reaction("✅")
    await msg.add_reaction("❌")

    def check(reaction, user):
        return (user == ctx.author and str(reaction.emoji) in ["✅", "❌"]
                and reaction.message.id == msg.id)

    try:
        reaction, user = await bot.wait_for("reaction_add", timeout=30.0, check=check)
    except asyncio.TimeoutError:
        await ctx.send("⏱️ 시간 초과 — 초기화 취소됨")
        return

    if str(reaction.emoji) == "❌":
        await ctx.send("❌ 시즌 초기화 취소됨")
        return

    # 진행
    await ctx.send("🔄 시즌 초기화 진행 중...")
    result = db.reset_season(season_name=clean_name)

    if result["success"]:
        embed = discord.Embed(
            title="✅ 시즌 초기화 완료",
            color=0x00CC88,
        )
        embed.add_field(name="백업된 클랜원", value=f"{result['backed_up']}명", inline=True)
        embed.add_field(name="초기화된 점수", value=f"{result['reset_players']}명", inline=True)
        embed.add_field(name="초기화된 alias", value=f"{result['reset_aliases']}개", inline=True)
        embed.add_field(
            name="백업 테이블",
            value=f"`players_{clean_name}`\n`aliases_{clean_name}`\n`rating_history_{clean_name}`",
            inline=False
        )
        embed.add_field(
            name="다음 단계",
            value=(
                "1. 운영진이 클랜원 점수 재산정\n"
                "2. `!수정 닉 점수 X` 로 각자 입력\n"
                "   또는 `!등록`으로 다시 등록\n"
                "3. `!티어변환` 명령어로 점수 가이드 활용"
            ),
            inline=False,
        )
        await ctx.send(embed=embed)
    else:
        await ctx.send(f"❌ 초기화 실패: {result.get('error', '알 수 없음')}")


@bot.command(name="수정이력", aliases=["updatehistory", "edithistory"])
@staff_only()
async def cmd_update_history(ctx, *, riot_id: str = ""):
    """
    !수정이력 닉
    → 특정 alias의 모든 !수정 변경 기록 (최신순)

    예: !수정이력 개프리
        !수정이력 Code CK
    """
    riot_id = riot_id.strip()
    if not riot_id:
        await ctx.send(
            "❌ 사용법: `!수정이력 닉네임`\n"
            "예: `!수정이력 개프리` / `!수정이력 Code CK`"
        )
        return

    # # 있으면 닉만 추출
    if "#" in riot_id:
        riot_id = riot_id.split("#")[0].strip()

    logs = db.get_alias_update_history(riot_id, limit=20)

    if not logs:
        await ctx.send(
            f"📭 `{riot_id}` 의 수정 이력이 없습니다.\n"
            f"_(시즌2 알고리즘 적용 후의 !수정 기록만 추적됩니다)_"
        )
        return

    embed = discord.Embed(
        title=f"📋 수정 이력 — {logs[0]['riot_name']}#{logs[0]['riot_tag']}",
        description=f"최근 {len(logs)}건 (최신순)",
        color=0x5599FF,
    )

    for log in logs[:15]:
        try:
            dt = datetime.fromisoformat(log["updated_at"])
            when = dt.strftime("%m-%d %H:%M")
        except Exception:
            when = log["updated_at"][:16]

        # 값 표시 정리
        old_val = log["old_value"] or "-"
        new_val = log["new_value"] or "-"
        if log["field"] == "서브":
            old_val = old_val or "(없음)"
            new_val = new_val or "(없음)"

        embed.add_field(
            name=f"⏰ {when} — by {log['updated_by_name']}",
            value=f"**{log['field']}**: `{old_val}` → `{new_val}`",
            inline=False,
        )

    if len(logs) > 15:
        embed.set_footer(text=f"... 그 외 {len(logs) - 15}건 더 있음")

    await ctx.send(embed=embed)


@bot.command(name="수정로그", aliases=["updatelog", "editlog"])
@staff_only()
async def cmd_update_log(ctx, *, args: str = ""):
    """
    !수정로그            → 최근 7일 모든 수정 기록
    !수정로그 1          → 최근 1일
    !수정로그 30         → 최근 30일
    """
    args = (args or "").strip()
    try:
        days = int(args) if args else 7
    except ValueError:
        await ctx.send(
            "❌ 사용법: `!수정로그 [일수]`\n"
            "예: `!수정로그` (7일) / `!수정로그 30` (30일)"
        )
        return

    if days < 1 or days > 365:
        await ctx.send("❌ 일수는 1~365 사이여야 합니다.")
        return

    logs = db.get_recent_update_logs(days=days, limit=100)

    if not logs:
        await ctx.send(f"📭 최근 {days}일간 수정 기록이 없습니다.")
        return

    embed = discord.Embed(
        title=f"📋 수정 로그 — 최근 {days}일",
        description=f"총 {len(logs)}건 (최신순, 최대 100건)",
        color=0x5599FF,
    )

    # 통계
    user_counts = {}
    for log in logs:
        user_counts[log["updated_by_name"]] = user_counts.get(log["updated_by_name"], 0) + 1
    top_editors = sorted(user_counts.items(), key=lambda x: -x[1])[:5]
    editor_summary = ", ".join(f"{u} ({c})" for u, c in top_editors)
    embed.add_field(
        name="👥 변경 횟수 TOP",
        value=editor_summary or "없음",
        inline=False,
    )

    # 최근 변경 (최대 15건)
    lines = []
    for log in logs[:15]:
        try:
            dt = datetime.fromisoformat(log["updated_at"])
            when = dt.strftime("%m-%d %H:%M")
        except Exception:
            when = log["updated_at"][:16]

        target = log["riot_name"]
        field = log["field"]
        old_val = (log["old_value"] or "-")[:20]
        new_val = (log["new_value"] or "-")[:20]

        lines.append(
            f"⏰ `{when}` **{target}** — {field}: `{old_val}` → `{new_val}` "
            f"_(by {log['updated_by_name']})_"
        )

    embed.add_field(
        name=f"📝 최근 변경 (15건)",
        value="\n".join(lines)[:1024] or "없음",
        inline=False,
    )

    if len(logs) > 15:
        embed.set_footer(text=f"... 그 외 {len(logs) - 15}건 더 있음")

    await ctx.send(embed=embed)


def validate_replay_against_session(session_code: str, replay_players: list) -> dict:
    """
    리플레이의 10명과 세션 참가자의 10명을 비교 검증

    매칭 기준 (우선순위):
      1) 영구 매핑 (discord_alias_link)
      2) 자동 매칭 (nickname_matcher, score >= 0.55)

    게스트 처리:
      - 세션의 게스트(N명)은 매칭 대상에서 제외
      - 리플레이의 매칭 안 된 인원 N명을 게스트 자리로 인식
      - 그 N명의 puu_id는 레이팅 반영에서 제외됨

    반환: {
        passed: bool,
        matched: [{discord, replay_player, ...}],
        guest_slots: [리플레이 플레이어 — 게스트 자리에 들어온 외부인원],
        unmatched_session: [세션 참가자 중 리플레이에 없는 인원],
        unmatched_replay:  [리플레이 중 세션 참가자가 아닌 인원 (게스트 외)],
        session_count, replay_count, clan_count, guest_count
    }
    """
    from nickname_matcher import score_pair
    from config import is_guest_name

    # 세션 참가자 (스택 제외 — 첫 10명만 실제 게임 참여자)
    participants = db.get_scrim_participants(session_code)[:10]
    all_aliases = db.list_all_aliases()

    # ===== 클랜원과 게스트 분리 =====
    clan_members = [p for p in participants if not is_guest_name(p["discord_name"])]
    guests = [p for p in participants if is_guest_name(p["discord_name"])]

    # 클랜원만 매칭 시도 (게스트는 매칭 안 함 — 외부인원이 그 자리에 있음)
    session_riot_targets = []
    for p in clan_members:
        link = db.get_discord_link(p["discord_id"])
        if link:
            session_riot_targets.append({
                "discord_id": p["discord_id"],
                "discord_name": p["discord_name"],
                "linked_riot": (link["riot_name"], link["riot_tag"]),
                "method": "영구 매핑"
            })
        else:
            best = None
            best_score = 0.55
            for a in all_aliases:
                if a.get("is_sub"):
                    continue  # 부계정도 매칭 대상에서 제외 (본계정으로만)
                score, _ = score_pair(p["discord_name"], a["riot_name"], a["riot_tag"])
                if score > best_score:
                    best_score = score
                    best = (a["riot_name"], a["riot_tag"])
            session_riot_targets.append({
                "discord_id": p["discord_id"],
                "discord_name": p["discord_name"],
                "linked_riot": best,
                "method": f"자동 매칭 ({int(best_score*100)}%)" if best else "매칭 실패"
            })

    # 리플레이 닉 set
    replay_riots = {
        (rp["riot_name"].lower(), rp["riot_tag"].lower()): rp
        for rp in replay_players
    }

    # 클랜원 매칭
    matched = []
    unmatched_session = []
    for st in session_riot_targets:
        if not st["linked_riot"]:
            unmatched_session.append({**st, "reason": "라이엇 닉네임 매핑 실패"})
            continue
        rname, rtag = st["linked_riot"]
        key = (rname.lower(), rtag.lower())
        if key in replay_riots:
            matched.append({
                "discord_id": st["discord_id"],
                "discord_name": st["discord_name"],
                "riot_name": rname,
                "riot_tag": rtag,
                "method": st["method"]
            })
            del replay_riots[key]
        else:
            unmatched_session.append({**st, "reason": "리플레이에서 찾을 수 없음"})

    # 리플레이에 남은 인원 = 외부인원
    leftover_replay = list(replay_riots.values())

    # ===== 게스트 자리 식별 =====
    # 외부인원 수가 게스트 수와 일치하면 → 그 외부인원들이 게스트 자리
    guest_slots = []
    unmatched_replay = []

    if len(guests) > 0 and len(leftover_replay) == len(guests):
        # 외부인원 = 게스트 수 → 정상
        guest_slots = leftover_replay
    elif len(guests) == 0 and len(leftover_replay) == 0:
        # 게스트 없고 외부인원도 없음 → 정상
        pass
    else:
        # 수가 맞지 않음 → 외부인원으로 표시
        unmatched_replay = leftover_replay

    passed = (
        len(unmatched_session) == 0
        and len(unmatched_replay) == 0
        and (len(matched) + len(guest_slots)) == 10  # 매칭 + 게스트 자리 = 10명
    )

    return {
        "passed": passed,
        "matched": matched,
        "guest_slots": guest_slots,
        "unmatched_session": unmatched_session,
        "unmatched_replay": unmatched_replay,
        "session_count": len(participants),
        "replay_count": len(replay_players),
        "clan_count": len(clan_members),
        "guest_count": len(guests),
    }


def build_validation_failure_embed(session_code: str, validation: dict,
                                    match_info: dict) -> discord.Embed:
    """검증 실패 시 상세 안내 임베드"""
    embed = discord.Embed(
        title=f"⚠️ 리플레이 매칭 검증 실패 — `{session_code}`",
        description=(
            f"**세션 참가자와 리플레이의 인원이 일치하지 않습니다.**\n"
            f"_레이팅이 반영되지 않았습니다. 아래 정보를 확인하세요._"
        ),
        color=0xCC3333,
        timestamp=datetime.now()
    )

    # 매칭 성공한 인원
    if validation["matched"]:
        lines = [
            f"✅ <@{m['discord_id']}> → `{m['riot_name']}#{m['riot_tag']}` ({m['method']})"
            for m in validation["matched"][:10]
        ]
        embed.add_field(
            name=f"매칭 성공 ({len(validation['matched'])}/{validation.get('clan_count', 10)} 클랜원)",
            value="\n".join(lines), inline=False
        )

    # 게스트 자리 정보 표시
    if validation.get("guest_slots"):
        lines = [
            f"🎫 `{p['riot_name']}#{p['riot_tag']}` ← 게스트 자리"
            for p in validation["guest_slots"][:5]
        ]
        embed.add_field(
            name=f"🎫 게스트 자리 ({len(validation['guest_slots'])}명, 레이팅 반영 X)",
            value="\n".join(lines), inline=False
        )

    # 세션 참가자 중 리플레이에 없는 인원
    if validation["unmatched_session"]:
        lines = []
        for u in validation["unmatched_session"][:10]:
            riot_str = ""
            if u.get("linked_riot"):
                rname, rtag = u["linked_riot"]
                riot_str = f" (예상 `{rname}#{rtag}`)"
            lines.append(
                f"❌ <@{u['discord_id']}> {u['discord_name']}{riot_str}\n"
                f"   → {u['reason']}"
            )
        embed.add_field(
            name=f"❌ 세션 참가자 중 리플레이 미발견 ({len(validation['unmatched_session'])}명)",
            value="\n".join(lines), inline=False
        )

    # 리플레이의 외부 인원
    if validation["unmatched_replay"]:
        lines = [
            f"⚠️ `{p['riot_name']}#{p['riot_tag']}` ({p.get('team', '?')}팀)"
            for p in validation["unmatched_replay"][:10]
        ]
        embed.add_field(
            name=f"⚠️ 리플레이 추가 인원 ({len(validation['unmatched_replay'])}명)",
            value="\n".join(lines), inline=False
        )

    embed.add_field(
        name="🔧 해결 방법",
        value=(
            "1️⃣ **세션 참가자 확인** — 잘못된 세션 코드인지 확인\n"
            "2️⃣ **닉네임 매핑 등록** — `!매칭추가 @유저 라이엇닉#태그`\n"
            "3️⃣ **재시도** — `!리플레이등록 #세션코드` 다시 실행 후 업로드\n"
            "4️⃣ **강제 등록** — `!리플레이강제등록 #세션코드` (검증 스킵)"
        ),
        inline=False
    )

    return embed


@bot.command(name="리플레이강제등록", aliases=["forcelinkreplay", "forcereplay"])
@manager_only()
async def cmd_force_link_replay(ctx, session_code_arg: str = None):
    """
    !리플레이강제등록 #260601-01   → 특정 세션에 강제 등록 (매칭 검증 스킵)
    !리플레이강제등록              → 세션 없이 등록 (봇 꺼진 상태에서 진행한 내전용)

    - 자동 매칭이 실패하는 특이 케이스
    - 봇 없이 진행한 내전 리플레이 사후 등록
    """
    # 세션 인자 있음 → 기존 로직 (세션 검증 스킵)
    if session_code_arg:
        session_code = session_code_arg.strip("#").strip()
        session = db.get_scrim_session(session_code)
        if not session:
            await ctx.send(f"❌ 세션을 찾을 수 없습니다: `{session_code}`")
            return

        # 특별내전 세션은 리플레이 등록 불가
        if session_code in SPECIAL_SESSIONS:
            await ctx.send(
                f"🌟 `{session_code}` 는 **특별내전 세션**입니다.\n"
                "이벤트성 내전이라 강제 등록도 불가합니다."
            )
            return

        linked = db.get_session_with_replay(session_code)
        if linked and linked.get("match_id"):
            await ctx.send(
                f"⚠️ `{session_code}` 세션에는 이미 리플레이가 연결되어 있습니다."
            )
            return

        PENDING_REPLAY_LINKS[ctx.channel.id] = session_code
        FORCE_REPLAY_LINKS.add(ctx.channel.id)

        await ctx.send(
            f"⚠️ **강제 등록 모드** — `{session_code}` 세션\n"
            f"_매칭 검증을 건너뛰고 다음 `.rofl` 파일을 등록합니다._\n"
            f"이 채널에 `.rofl` 파일을 업로드해주세요. (5분 만료)"
        )

        async def expire():
            await asyncio.sleep(300)
            if PENDING_REPLAY_LINKS.get(ctx.channel.id) == session_code:
                PENDING_REPLAY_LINKS.pop(ctx.channel.id, None)
                FORCE_REPLAY_LINKS.discard(ctx.channel.id)
                try:
                    await ctx.send(f"⏱️ `{session_code}` 강제 등록 대기가 만료되었습니다.")
                except Exception:
                    pass
        asyncio.create_task(expire())
        return

    # 세션 인자 없음 → 세션 없이 등록 (봇 꺼진 상태 내전)
    # FORCE_REPLAY_LINKS만 마킹 (PENDING_REPLAY_LINKS는 안 씀)
    FORCE_REPLAY_LINKS.add(ctx.channel.id)

    await ctx.send(
        "⚠️ **세션 없이 강제 등록 모드**\n"
        "_매칭 검증 없이 리플레이만 등록합니다. (봇 꺼진 상태에서 진행한 내전용)_\n"
        "이 채널에 `.rofl` 파일을 업로드해주세요. (5분 만료)\n\n"
        "**주의:**\n"
        "• 리플레이의 10명 참가자 모두 클랜원으로 등록되어 있어야 정상 반영됩니다.\n"
        "• 게스트 자리 판별 불가 → 매칭되는 모든 인원이 레이팅 반영 대상\n"
        "• 세션 없이 매치 ID로만 저장됩니다."
    )

    async def expire():
        await asyncio.sleep(300)
        # 세션 인자 있는 경우와 구분하기 위해 채널 ID가 PENDING에 없는지도 확인
        if ctx.channel.id in FORCE_REPLAY_LINKS and ctx.channel.id not in PENDING_REPLAY_LINKS:
            FORCE_REPLAY_LINKS.discard(ctx.channel.id)
            try:
                await ctx.send("⏱️ 세션 없이 강제 등록 대기가 만료되었습니다.")
            except Exception:
                pass
    asyncio.create_task(expire())


@bot.command(name="리플레이등록", aliases=["linkreplay", "addreplay"])
@staff_only()
async def cmd_link_replay(ctx, session_code_arg: str = None):
    """
    !리플레이등록 #260522-01
    → 이후 같은 채널에서 업로드되는 첫 .rofl 파일을 세션에 연결
    """
    if not session_code_arg:
        await ctx.send(
            "❌ 사용법: `!리플레이등록 #세션코드`\n"
            "예: `!리플레이등록 #260522-01`"
        )
        return

    session_code = session_code_arg.strip("#").strip()
    session = db.get_scrim_session(session_code)
    if not session:
        await ctx.send(f"❌ 세션을 찾을 수 없습니다: `{session_code}`")
        return

    # 특별내전 세션은 리플레이 등록 불가 (점수 영향 없는 이벤트성)
    if session_code in SPECIAL_SESSIONS:
        await ctx.send(
            f"🌟 `{session_code}` 는 **특별내전 세션**입니다.\n"
            "이벤트성 내전이라 리플레이 등록(점수 반영)이 불가합니다.\n"
            "_세션은 1시간 후 자동 파기됩니다._"
        )
        return

    # 이미 리플레이가 연결되어 있는지 확인
    linked = db.get_session_with_replay(session_code)
    if linked and linked.get("match_id"):
        await ctx.send(
            f"⚠️ `{session_code}` 세션에는 이미 리플레이가 연결되어 있습니다.\n"
            f"매치 ID: `{linked['match_id']}`"
        )
        return

    # 채널 단위로 대기 등록
    PENDING_REPLAY_LINKS[ctx.channel.id] = session_code

    await ctx.send(
        f"📼 **`{session_code}` 세션에 리플레이를 연결합니다.**\n"
        f"이 채널에 `.rofl` 파일을 업로드해주세요.\n"
        f"_(5분 안에 업로드하지 않으면 대기가 취소됩니다)_"
    )

    # 5분 후 자동 취소
    async def expire():
        await asyncio.sleep(300)
        if PENDING_REPLAY_LINKS.get(ctx.channel.id) == session_code:
            PENDING_REPLAY_LINKS.pop(ctx.channel.id, None)
            try:
                await ctx.send(f"⏱️ `{session_code}` 리플레이 등록 대기가 만료되었습니다.")
            except Exception:
                pass
    asyncio.create_task(expire())


@tasks.loop(minutes=30)
async def upload_reminder_loop():
    """30분마다 미업로드 내전 체크"""
    pending = db.get_pending_uploads(unnotified_only=True)
    if not pending:
        return

    now = datetime.now()
    deadline = timedelta(hours=UPLOAD_REMINDER_HOURS)

    for p in pending:
        started = datetime.fromisoformat(p["started_at"])
        if now - started < deadline:
            continue

        # 알림 전송
        channel = bot.get_channel(p["channel_id"]) or bot.get_channel(RESULT_CHANNEL_ID)
        if channel:
            try:
                await channel.send(
                    f"⚠️ <@{p['started_by']}> "
                    f"`{UPLOAD_REMINDER_HOURS}시간` 전에 마킹된 내전(ID {p['id']})의 "
                    f"리플레이가 아직 업로드되지 않았습니다."
                )
                db.mark_pending_notified(p["id"])
            except Exception as e:
                print(f"알림 전송 실패: {e}")


# ============================================================
# 도움말
# ============================================================

@bot.event
async def on_command_error(ctx, error):
    """모든 명령어 에러를 채널에 표시"""
    if isinstance(error, commands.CommandNotFound):
        return  # 일반 메시지는 무시
    if isinstance(error, commands.MissingPermissions):
        await ctx.send("❌ 관리자 권한이 필요한 명령어입니다")
        return
    if isinstance(error, commands.CheckFailure):
        # 권한 부족 (운영진/내전 스태프 역할 없음)
        await ctx.send(
            f"🔒 이 명령어는 `{ALLOWED_ROLES[0]}` 또는 `{ALLOWED_ROLES[1]}` "
            f"역할이 있는 사람만 사용할 수 있습니다."
        )
        return
    if isinstance(error, commands.NoPrivateMessage):
        await ctx.send("❌ 이 명령어는 서버에서만 사용할 수 있습니다.")
        return
    if isinstance(error, commands.MissingRequiredArgument):
        await ctx.send(f"❌ 인자가 빠졌습니다: `{error.param.name}`\n자세한 사용법은 `!도움말`")
        return

    # 기타 에러는 짧게 표시
    err_msg = str(error)[:300]
    await ctx.send(f"❌ 오류: `{err_msg}`")

    # 콘솔에도 자세히
    import traceback
    print(f"[명령어 에러] {ctx.command}")
    traceback.print_exception(type(error), error, error.__traceback__)


@bot.command(name="도움말", aliases=["help_kr"])
async def cmd_help(ctx):
    embed = discord.Embed(title="📖 명령어 목록", color=0x7289DA)

    embed.add_field(name="🌐 모두 가능", value=(
        "`!랭킹 [수]` / `!전적 닉` / `!등록목록` / `!도움말`\n"
        "**`✋ 참여하기 버튼`** (내전 모집 시)"
    ), inline=False)

    embed.add_field(name="🎮 내전 스태프 이상", value=(
        "`!내전시작 #세션 #인원`  `!내전추가 #세션 @유저`\n"
        "`!내전참여자 #세션`  `!리플레이등록 #세션`\n"
        "`!팀짜기 #세션`  `!팀선택 #세션 #번호`"
    ), inline=False)

    embed.add_field(name="👑 운영진 이상", value=(
        "`!등록`  `!수정`  `!삭제`\n"
        "`!경기목록`  `!경기삭제`  `!누락확인`  `!업로드알림`"
    ), inline=False)

    embed.add_field(name="🔱 관리자 전용", value=(
        "`!전체경기삭제`"
    ), inline=False)

    embed.add_field(name="📝 !등록 사용법", value=(
        "**`!등록 닉#태그 점수 메인 번호 포지션 [배율] ...`**\n\n"
        "**기본 (자동 배율):**\n"
        "  `!등록 개프리#CODE 1300 원딜 1 미드 3 탑`\n"
        "  → 서브1=미드(90%), 서브3=탑(70%)\n\n"
        "**커스텀 배율 (5 이상 숫자):**\n"
        "  `!등록 개프리#CODE 1300 원딜 1 미드 95 3 탑 65`\n"
        "  `!등록 개프리#CODE 1300 원딜 1 미드 95% 3 탑 65%` (% 써도 OK)\n"
        "  → 서브1=미드(95%★), 서브3=탑(65%★)\n\n"
        "**빈 슬롯 (숫자 뒤 숫자):**\n"
        "  `!등록 ... 원딜 1 서폿 2 탑 3 4 미드`\n"
        "  → 서브3은 비움 → 정글 갈 때 50% 적용"
    ), inline=False)

    embed.add_field(name="💡 추가 팁", value=(
        "• **일괄 명령어**: 한 메시지에 여러 줄 `!등록`을 적으면 모두 처리\n"
        "• **닉네임 검색**: `!삭제 개프리`처럼 #태그 없이도 OK (등록 시엔 필수)\n"
        "• **리플레이**: 채널에 `.rofl` 파일 업로드하면 자동 분석"
    ), inline=False)

    await ctx.send(embed=embed)


# ============================================================
# 실행
# ============================================================
# ============================================================
# 마일리지 명령어
# ============================================================
@bot.command(name="마일리지", aliases=["포인트", "mp"])
async def cmd_mileage(ctx):
    """
    !마일리지
    → 내 현재 마일리지 잔액 + 최근 이력 표시
    """
    discord_id = str(ctx.author.id)

    balance = mileage_util.get_balance(discord_id)
    logs = mileage_util.get_recent_logs(discord_id, limit=10)

    embed = discord.Embed(
        title=f"💎 {ctx.author.display_name}님의 마일리지",
        color=0xF59E0B,
    )
    embed.add_field(
        name="💰 현재 잔액",
        value=f"**{balance['current_points']:,}** MP",
        inline=True,
    )
    embed.add_field(
        name="📊 누적 획득",
        value=f"{balance['total_earned']:,} MP",
        inline=True,
    )

    if logs:
        history_lines = []
        for log in logs[:10]:
            sign = "+" if log["delta"] > 0 else ""
            date = log["created_at"][:10] if log.get("created_at") else ""
            emoji = "🟢" if log["delta"] > 0 else "🔴"
            history_lines.append(
                f"{emoji} `{sign}{log['delta']:,}` MP · {log['reason']} ({date})"
            )
        embed.add_field(
            name="📜 최근 이력 (최대 10건)",
            value="\n".join(history_lines) or "이력 없음",
            inline=False,
        )
    else:
        embed.add_field(
            name="📜 최근 이력",
            value="_아직 이력이 없어요_",
            inline=False,
        )

    embed.set_footer(text="자세한 이력과 상점은 클랜 웹사이트에서 확인하세요!")
    await ctx.send(embed=embed)


@bot.command(name="마일리지지급", aliases=["mpgive", "포인트지급"])
@manager_only()
async def cmd_mileage_give(ctx, target: discord.Member = None, amount: int = None, *, reason: str = "운영진 지급"):
    """
    !마일리지지급 @유저 500 이벤트 참여 보상
    → 관리자가 특정 유저에게 마일리지 지급

    !마일리지지급 @유저 -200 잘못 지급 회수
    → 음수로 차감도 가능
    """
    if target is None or amount is None:
        await ctx.send(
            "❌ 사용법: `!마일리지지급 @유저 금액 사유`\n"
            "예: `!마일리지지급 @개프리 500 이벤트 참여 보상`\n"
            "음수는 차감: `!마일리지지급 @개프리 -200 잘못 지급 회수`"
        )
        return

    discord_id = str(target.id)
    result = mileage_util.add_mileage(
        discord_id=discord_id,
        delta=amount,
        reason=reason,
        ref_type="manual",
        ref_id=str(ctx.author.id),
        created_by=str(ctx.author.id),
    )

    sign = "+" if amount > 0 else ""
    emoji = "🟢" if amount > 0 else "🔴"

    embed = discord.Embed(
        title=f"{emoji} 마일리지 {'지급' if amount > 0 else '차감'} 완료",
        color=0x22C55E if amount > 0 else 0xEF4444,
    )
    embed.add_field(name="대상", value=target.mention, inline=True)
    embed.add_field(name="변경", value=f"**{sign}{amount:,}** MP", inline=True)
    embed.add_field(name="사유", value=reason, inline=False)
    embed.add_field(name="새 잔액", value=f"**{result['new_balance']:,}** MP", inline=True)
    embed.set_footer(text=f"처리자: {ctx.author.display_name}")
    await ctx.send(embed=embed)


@bot.command(name="마일리지랭킹", aliases=["mprank", "포인트랭킹"])
async def cmd_mileage_ranking(ctx, limit: int = 10):
    """
    !마일리지랭킹
    → 누적 획득 마일리지 TOP N
    """
    if limit < 1 or limit > 30:
        limit = 10

    conn = db.get_conn()
    try:
        rows = conn.execute("""
            SELECT
                m.discord_id, m.total_earned, m.current_points,
                dal.riot_name, dal.riot_tag
            FROM mileage m
            LEFT JOIN discord_alias_link dal ON m.discord_id = dal.discord_id
            WHERE m.total_earned > 0
            ORDER BY m.total_earned DESC
            LIMIT ?
        """, (limit,)).fetchall()
    finally:
        conn.close()

    if not rows:
        await ctx.send("📊 아직 마일리지 이력이 없어요.")
        return

    lines = []
    for i, r in enumerate(rows, start=1):
        if hasattr(r, "keys"):
            total = r["total_earned"]
            riot_name = r["riot_name"]
            riot_tag = r["riot_tag"]
        else:
            total = r[1]
            riot_name = r[3]
            riot_tag = r[4]

        display = f"{riot_name}" if riot_name else f"<@{r[0] if not hasattr(r, 'keys') else r['discord_id']}>"

        medal = "🥇" if i == 1 else "🥈" if i == 2 else "🥉" if i == 3 else f"`{i:2d}`"
        lines.append(f"{medal} **{display}** — `{total:,}` MP")

    embed = discord.Embed(
        title=f"💎 마일리지 랭킹 TOP {len(rows)}",
        description="\n".join(lines),
        color=0xF59E0B,
    )
    embed.set_footer(text="누적 획득 기준")
    await ctx.send(embed=embed)
if __name__ == "__main__":
    bot.run(DISCORD_TOKEN)
