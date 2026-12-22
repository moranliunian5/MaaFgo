"""周常任务数据的 PC 端按需联网更新（Atlas Academy 导出）。

只写入当前进程内的 schedule；同时尽量原子更新
``agent/mission_solver/master_missions_<REGION>.json``，写入失败不影响本次规划。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import time
from urllib.request import Request, urlopen

from .data_loader import RESOURCE_DIR

ATLAS_API = "https://api.atlasacademy.io"

# Atlas API missionCondType 到内部匹配类型的映射（与 tools/update_quest_data.py 保持一致）。
_COND_TYPE_MAP = {
    1: "trait",
    2: "trait",
    6: "enemy",
    7: "enemy",
    9: "quest",
    10: "quest",
    13: "trait",
    14: "enemyClass",
    15: "servantClass",
    16: "enemyNotServantClass",
    24: "quest",
    28: "questTrait",
}


def _map_cond_type(mct: int) -> str | None:
    return _COND_TYPE_MAP.get(mct)


def _parse_event_mission(em: dict) -> dict | None:
    for cond in em.get("conds", []):
        if cond.get("missionProgressType") != "clear":
            continue
        if cond.get("condType") != "missionConditionDetail":
            continue
        details = cond.get("details", [])
        if not details:
            continue
        conds = []
        for detail in details:
            cond_type = _map_cond_type(detail.get("missionCondType", 0))
            if cond_type is None:
                continue
            target_ids = detail.get("targetIds", [])
            if cond_type == "quest" and target_ids == [0]:
                continue
            use_and = False
            if cond_type == "trait":
                use_and = detail.get("missionCondType", 0) in (1, 13)
            conds.append({"type": cond_type, "targetIds": target_ids, "useAnd": use_and})
        if conds:
            return {
                "description": cond.get("conditionMessage", em.get("name", "")) or "",
                "count": cond.get("targetNum", 0),
                "conds": conds,
                "condAnd": False,
            }
    return None


def convert_schedule(data) -> list[dict]:
    """Convert Atlas ``nice_master_mission`` entries to the local schedule format."""
    if not isinstance(data, list):
        raise ValueError("周常数据格式错误：期望列表")
    schedule = []
    for mm in data:
        if not isinstance(mm, dict):
            continue
        started_at = mm.get("startedAt", 0)
        ended_at = mm.get("endedAt", 0)
        try:
            started = time.strftime("%Y-%m-%d", time.gmtime(started_at)) if started_at else ""
            ended = time.strftime("%Y-%m-%d", time.gmtime(ended_at)) if ended_at else ""
        except (OSError, ValueError, TypeError):
            continue
        missions = []
        for em in mm.get("missions", []) or []:
            if isinstance(em, dict):
                parsed = _parse_event_mission(em)
                if parsed:
                    missions.append(parsed)
        if missions:
            schedule.append({
                "id": mm.get("id", 0),
                "startedAt": started,
                "endedAt": ended,
                "missions": missions,
            })
    schedule.sort(key=lambda item: item.get("startedAt", ""))
    return schedule


def fetch_schedule(region: str = "CN", *, timeout: float = 30.0, opener=None) -> list[dict]:
    region = region.upper()
    url = f"{ATLAS_API}/export/{region}/nice_master_mission.json"
    request = Request(url, headers={"User-Agent": "MaaFgo-WeeklyPlanner/1.0"})
    open_fn = opener or urlopen
    with open_fn(request, timeout=timeout) as response:
        raw = response.read()
    data = json.loads(raw.decode("utf-8"))
    schedule = convert_schedule(data)
    if not schedule:
        raise ValueError("周常数据为空或无法解析")
    return schedule


def save_schedule(region: str, schedule: list[dict]) -> Path:
    region = region.upper()
    directory = Path(RESOURCE_DIR)
    target = directory / f"master_missions_{region}.json"
    directory.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=".master_missions_", suffix=".json", dir=directory)
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
            json.dump(schedule, handle, ensure_ascii=False, indent=2)
        os.replace(temp_name, target)
    except Exception:
        try:
            os.unlink(temp_name)
        except OSError:
            pass
        raise
    return target


def refresh_missions(region: str = "CN", *, timeout: float = 30.0, opener=None) -> dict:
    """Fetch latest weekly mission schedule; return schedule and save status."""
    schedule = fetch_schedule(region, timeout=timeout, opener=opener)
    saved = ""
    save_error = ""
    try:
        saved = str(save_schedule(region, schedule))
    except OSError as exc:
        save_error = str(exc)
    return {"schedule": schedule, "saved": saved, "save_error": save_error}
