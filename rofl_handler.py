"""
rofl_handler.py — 롤 리플레이 파일(.rofl) 처리

C# 파서를 subprocess로 호출해서 JSON을 받아옴.
- Linux: rofl_parser_bin/rofl_parser.dll  (dotnet 실행)
- Windows: rofl_parser.exe (직접 실행)
파서가 없으면 None 반환 → 봇 메인에서 대응.
"""

import os
import sys
import json
import shutil
import asyncio
import tempfile
from typing import Optional

_BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# 파서 위치 자동 감지 (Windows .exe 우선, 없으면 Linux .dll)
PARSER_EXE = os.path.join(_BASE_DIR, "rofl_parser.exe")           # Windows
PARSER_DLL = os.path.join(_BASE_DIR, "rofl_parser_bin", "rofl_parser.dll")  # Linux (dotnet publish 결과)


def _resolve_parser_command():
    """파서 실행 방법 결정. (command_list, available)"""
    # 1) Windows .exe (또는 Linux에 .exe가 있어도 사용 시도)
    if os.path.isfile(PARSER_EXE):
        return [PARSER_EXE], True
    # 2) Linux .dll (dotnet으로 실행)
    if os.path.isfile(PARSER_DLL) and shutil.which("dotnet"):
        return ["dotnet", PARSER_DLL], True
    return None, False


def is_parser_available() -> bool:
    _, ok = _resolve_parser_command()
    return ok


async def parse_rofl_file(file_path: str, timeout: int = 30) -> Optional[dict]:
    """.rofl 파일을 C# 파서로 분석"""
    cmd, ok = _resolve_parser_command()
    if not ok:
        print(f"❌ 파서 실행파일 없음 (.exe 또는 .dll 둘 다 없음)")
        return None

    if not os.path.isfile(file_path):
        print(f"❌ 리플레이 파일 없음: {file_path}")
        return None

    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd, file_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE
        )

        try:
            stdout, stderr = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        except asyncio.TimeoutError:
            proc.kill()
            print(f"❌ 파서 타임아웃 ({timeout}초)")
            return None

        if proc.returncode != 0:
            err = stderr.decode("utf-8", errors="replace").strip()
            print(f"❌ 파서 오류 (코드 {proc.returncode}): {err}")
            return None

        try:
            return json.loads(stdout.decode("utf-8", errors="replace"))
        except json.JSONDecodeError as e:
            print(f"❌ JSON 파싱 실패: {e}")
            print(f"   출력 일부: {stdout[:300]}")
            return None
    except Exception as e:
        print(f"❌ 파서 호출 실패: {e}")
        return None


def extract_match_info(raw_data: dict) -> Optional[dict]:
    """
    파서 출력 JSON에서 우리가 쓸 정보만 추출.

    실제 roflxd.cs 3.2.0 출력 구조:
    {
      "Metadata": {
        "GameLength": int,
        "GameVersion": str,
        "PlayerStatistics": [
          {
            "RIOT_ID_GAME_NAME": str,
            "RIOT_ID_TAG_LINE": str,
            "TEAM": "100" or "200",
            "WIN": "Win" or "Fail",
            "CHAMPIONS_KILLED": str,
            "NUM_DEATHS": str,
            "ASSISTS": str,
            "SKIN": str (챔피언 이름),
            "INDIVIDUAL_POSITION": str,
            "TOTAL_DAMAGE_DEALT_TO_CHAMPIONS": str,
            ... 수많은 평면 필드들
          },
          ... 10명
        ]
      }
    }
    """
    try:
        metadata = raw_data.get("Metadata", {}) or raw_data

        game_version = metadata.get("GameVersion", "")
        game_length  = metadata.get("GameLength", 0)
        match_id     = str(metadata.get("MatchId") or metadata.get("GameId") or
                           raw_data.get("MatchId") or "")

        raw_players = metadata.get("PlayerStatistics", [])
        if not raw_players:
            print("❌ PlayerStatistics가 비어있음")
            return None

        def _safe_int(v, default=0):
            try:
                return int(v) if v is not None else default
            except (ValueError, TypeError):
                return default

        # 1차 패스: 데미지 합계 계산
        team_damage = {}
        temp_players = []

        for p in raw_players:
            kills   = _safe_int(p.get("CHAMPIONS_KILLED"))
            deaths  = _safe_int(p.get("NUM_DEATHS"))
            assists = _safe_int(p.get("ASSISTS"))

            won = str(p.get("WIN", "Fail")).lower() == "win"
            team = str(p.get("TEAM", "100"))

            dmg_champ = _safe_int(p.get("TOTAL_DAMAGE_DEALT_TO_CHAMPIONS"))
            team_damage[team] = team_damage.get(team, 0) + dmg_champ

            riot_name = p.get("RIOT_ID_GAME_NAME", "") or ""
            riot_tag  = p.get("RIOT_ID_TAG_LINE", "") or ""

            # 한글 깨짐 대응 — 인코딩 복원 시도
            # 일부 한글이 �로 깨져 나올 수 있음 (C# UTF-8 출력 시)
            try:
                if "\ufffd" in riot_name:
                    pass  # 깨진 글자는 그대로 두고, 비교는 puuid로
            except Exception:
                pass

            temp_players.append({
                "puuid":     p.get("PUUID", "") or "",  # puuid 별도 필드가 있을 수도, 없을 수도
                "riot_name": riot_name,
                "riot_tag":  riot_tag,
                "summoner_id": str(p.get("SUMMONER_ID", "")),
                "team":      team,
                "champion":  p.get("SKIN", "") or "",
                "position":  p.get("INDIVIDUAL_POSITION") or p.get("TEAM_POSITION") or "",
                "kills":     kills,
                "deaths":    deaths,
                "assists":   assists,
                "kda":       (kills + assists) / max(deaths, 1),
                "damage_to_champions": dmg_champ,
                "damage_taken":         _safe_int(p.get("TOTAL_DAMAGE_TAKEN")),
                "gold_earned":          _safe_int(p.get("GOLD_EARNED")),
                "vision_score":         _safe_int(p.get("VISION_SCORE")),
                "won":       won,
            })

        # 데미지 점유율
        for p in temp_players:
            team_total = team_damage.get(p["team"], 0)
            p["damage_share"] = (p["damage_to_champions"] / team_total) if team_total > 0 else 0.0

        # PUUID 없으면 SUMMONER_ID로 대체 (둘 다 없으면 닉네임으로 임시 ID 생성)
        for p in temp_players:
            if not p["puuid"]:
                if p["summoner_id"]:
                    p["puuid"] = f"summoner_{p['summoner_id']}"
                else:
                    p["puuid"] = f"name_{p['riot_name']}_{p['riot_tag']}"

        # 승리 팀
        winning_team = None
        for p in temp_players:
            if p["won"]:
                winning_team = p["team"]
                break

        # match_id 없으면 게임시간+버전으로 임시 ID
        if not match_id:
            match_id = f"v{game_version}_{game_length}_{len(temp_players)}"

        return {
            "match_id":       match_id,
            "game_version":   game_version,
            "game_length_ms": _safe_int(game_length),
            "winning_team":   winning_team,
            "players":        temp_players,
            "player_count":   len(temp_players),
        }
    except Exception as e:
        print(f"❌ 정보 추출 실패: {e}")
        import traceback
        traceback.print_exc()
        return None


def normalize_riot_position(rofl_position: str) -> str:
    """
    리플레이의 포지션 표기(TOP/JUNGLE/MIDDLE/BOTTOM/UTILITY)를
    봇에서 쓰는 표기로 변환
    """
    if not rofl_position:
        return ""
    mapping = {
        "TOP": "Top",
        "JUNGLE": "Jungle",
        "MIDDLE": "Middle", "MID": "Middle",
        "BOTTOM": "Bot", "BOT": "Bot", "ADC": "Bot",
        "UTILITY": "Supporter", "SUPPORT": "Supporter", "SUPPORTER": "Supporter",
    }
    return mapping.get(rofl_position.upper().strip(), "")


async def download_attachment(attachment, save_dir: Optional[str] = None) -> Optional[str]:
    """Discord 첨부파일 임시 다운로드"""
    try:
        if save_dir is None:
            save_dir = tempfile.gettempdir()
        os.makedirs(save_dir, exist_ok=True)

        safe_name = "".join(c for c in attachment.filename if c.isalnum() or c in "._-")[:100]
        if not safe_name.endswith(".rofl"):
            safe_name += ".rofl"
        file_path = os.path.join(save_dir, safe_name)
        await attachment.save(file_path)
        return file_path
    except Exception as e:
        print(f"❌ 다운로드 실패: {e}")
        return None


def cleanup_temp_file(file_path: str):
    """임시 파일 삭제"""
    try:
        if file_path and os.path.isfile(file_path):
            os.remove(file_path)
    except Exception:
        pass
